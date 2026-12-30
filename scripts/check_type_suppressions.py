"""Hold basedpyright suppressions to the locks ``pyproject.toml`` sets and the site ledger.

basedpyright can only be told whether ignore comments are read at all: it has no
per-rule switch, keeps no count, and a file-level ``pyright:`` comment can lower any
rule for a whole file, and a file no execution environment claims takes the root table's
levels. This gate closes all five over every git-tracked ``.py`` and ``.pyi`` file:

1. an ignore comment naming a rule ``[tool.basedpyright]`` marks ``# Locked``. Each
   locked rule is on and has no suppression in the tree, so its diagnostics are fixed
   at the root, never silenced;
2. any file-level ``pyright:`` directive (``basic``, ``reportFoo=false``, ...).
   ``[tool.basedpyright]`` owns every rule's level, file by file through its execution
   environments;
3. the ledger. ``scripts/type_suppressions.toml`` records, per site, how many
   ``typing.cast`` calls (``cast``) and how many ignore comments naming each unlocked
   rule the site holds. A site is the innermost symbol enclosing the suppression, keyed
   as a citation names it (``path::QualifiedName``, ``path`` alone at module level), so
   a suppression cannot move to new code by giving one up elsewhere. A count above its
   ledger entry, or at a site the ledger does not list, is a new suppression: fix the
   diagnostic instead. A count below it is a cleared one: ``--write`` lowers the entry
   so the cleared suppression cannot come back;
4. an ignore comment with no reason. Each one carries its ``# basedpyright: <why>`` line:
   in the contiguous comment lines directly above the ignore's own line, or directly above
   the statement it sits in (above its decorators, for a decorated definition), or after
   the ignore on its own line. A marker with no word after it is no reason, and neither is
   one above an enclosing ``with`` / ``try`` header. An inert
   ``# type: ignore``, which basedpyright is told never to read, is refused with them;
5. the environment layout. The root table turns every rule on, and the environments that
   relax one say so; the last environment, rooted at ``.``, relaxes the rules tests/ is
   exempt from and catches whatever no earlier environment claims. A ``.`` environment
   listed anywhere but last, a last one rooted elsewhere, and a tracked file outside
   ``tests/`` that only the ``.`` environment claims are refused, so a new file never takes
   the tests' leniency by falling through: give it an environment of its own;
6. a tracked file ``exclude`` hides from the checker, a rule outside :data:`RELAXED` that any
   table sets below ``"error"``, and a ``typeCheckingMode`` other than ``all``.

The ledger is generated, never edited by hand. ``--write`` rewrites it from the tree and
only ever lowers or drops an entry; it refuses to record a new or larger one unless
``--allow-new`` is passed, so every suppression a change adds or moves (a renamed symbol
moves its entries) is a deliberate, reviewable line in the ledger's diff. A rule whose
last suppression is cleared leaves the ledger and gains the ``# Locked`` marker once it
is on in every environment.

``--since REV`` (CI passes the pushed-over commit, or a pull request's base) also walks
the first-parent commits after ``REV`` up to ``--until`` (default ``HEAD``, an empty one
too) and refuses each one whose ledger raises the total of any kind (``cast`` or a rule)
over its parent's, unless its message carries a ``Suppression-Growth-Approved: <reason>``
trailer: the maintainer's consent, never written without it. ``--from-fork true`` (CI passes
it for a pull request from another repository) counts no trailer, since the contributor
wrote the message: the maintainer lands that growth. A suppression moved between sites keeps
the totals and needs no trailer. An empty ``REV`` (a scheduled or manual run) or one absent
from the history (a force push) has no range to walk.

Only comment tokens are read, so a docstring or string that quotes a comment is not a
suppression; a ``cast`` call is one the AST resolves to ``typing.cast`` or
``typing_extensions.cast`` under any import alias.

Usage::

    uv run python scripts/check_type_suppressions.py
    uv run python scripts/check_type_suppressions.py --write [--allow-new]
    uv run python scripts/check_type_suppressions.py --since REV [--until REV] [--from-fork true]

Exit code ``1`` (each violation listed) on any violation, ``2`` when a file cannot be
read or parsed, ``pyproject.toml`` locks no rule or lists an environment without a root,
the ledger is invalid, or git cannot read the ``--since`` range.
"""

from __future__ import annotations

import argparse
import ast
import io
import json
import posixpath
import re
import subprocess
import sys
import tokenize
from collections import Counter
from typing import TYPE_CHECKING, NamedTuple

import tomli

try:
    import _git
    import check_citations
except ModuleNotFoundError:  # imported as a ``scripts`` submodule (repo root on path)
    from scripts import _git, check_citations

if TYPE_CHECKING:
    from collections.abc import Callable, Iterable, Iterator, Sequence
    from pathlib import Path

    from typing_extensions import TypeIs

REPO_ROOT = _git.CHECKOUT_ROOT
#: The generated site ledger, repo-relative.
LEDGER = "scripts/type_suppressions.toml"
#: The commit trailer that carries the maintainer's consent to a ledger total rising.
TRAILER = "Suppression-Growth-Approved"

#: ``report<Rule> = "<level>"  # Locked`` in ``[tool.basedpyright]``.
_LOCKED_LINE = re.compile(r'^(report\w+)\s*=\s*"\w+"\s*#\s*Locked\b', re.MULTILINE)

#: The rules a table may set below ``error``; ``all`` mode has every other rule, listed or not, on.
RELAXED = frozenset(
    {
        "reportImplicitStringConcatenation",
        "reportImportCycles",
        "reportPrivateUsage",
        "reportUnannotatedClassAttribute",
        "reportUninitializedInstanceVariable",
        "reportUnusedCallResult",
        "reportUnusedFunction",
    },
)

# basedpyright reads a directive at the start of a comment or after a further ``#``
# inside one (a ruff suppression, then the ignore).
_PYRIGHT_COMMENT = re.compile(r"(?:^|#)\s*pyright:\s*(?P<body>.*)")
_IGNORE = re.compile(r"ignore\s*(?:\[(?P<rules>[^\]]*)\])?")
# The mypy-style ignore comment, which ``enableTypeIgnoreComments = false`` never reads.
_TYPE_IGNORE = re.compile(r"#\s*type:\s*ignore\b")

#: The root of the last, lenient execution environment, which only tests/ may fall through to.
CATCH_ALL = "."
#: The tree the ``.`` environment checks.
TESTS = "tests/"
_ENVIRONMENT_HEADER = re.compile(
    r"^\[\[tool\.basedpyright\.executionEnvironments\]\]",
    re.MULTILINE,
)

#: The modules whose ``cast`` the ledger counts.
_CAST_MODULES = frozenset({"typing", "typing_extensions"})
#: The ledger kind of a ``typing.cast`` call; every other kind is a rule name.
CAST = "cast"

_HEADER = (
    "# Generated by scripts/check_type_suppressions.py --write; never edited by hand.\n"
    "# Each site (`path::QualifiedName`, `path` at module level) lists the `typing.cast`\n"
    "# calls (`cast`) and the ignore comments per rule it holds; a count may only fall.\n"
)


class _Args(argparse.Namespace):
    """The parsed command line: one field per ``parse_args`` argument."""

    write: bool
    allow_new: bool
    since: str | None
    until: str
    from_fork: str


class LedgerError(ValueError):
    """An invalid ledger, or a ``pyproject.toml`` locking no rule or listing a rootless environment."""


class Environment(NamedTuple):
    """One ``[[tool.basedpyright.executionEnvironments]]`` table: its line and its root."""

    line: int
    root: str


class Violation(NamedTuple):
    """One suppression the locks or the ledger refuse: where it is and what it does."""

    path: str
    line: int
    message: str


#: A ledger key: the site and the suppression kind (a rule name or ``cast``).
Entry = tuple[str, str]


def _is_toml_table(value: object) -> TypeIs[dict[str, object]]:
    """Return whether a decoded TOML value is a table (TOML table keys are always strings)."""
    return isinstance(value, dict)


def _table(document: object) -> dict[str, object]:
    """Return a decoded TOML document as the table it always is."""
    if not _is_toml_table(document):
        raise LedgerError(f"the ledger must be a table, not {document!r}")
    return document


def load_locked(pyproject: Path) -> frozenset[str]:
    """Return the rules ``[tool.basedpyright]`` in ``pyproject`` marks ``# Locked``.

    Raises:
        LedgerError: No rule is locked.

    """
    text = pyproject.read_text(encoding="utf-8")
    start = text.index("\n[tool.basedpyright]\n")
    end = text.find("\n[", start + 1)
    locked = frozenset(_LOCKED_LINE.findall(text[start : end if end != -1 else None]))
    if not locked:
        raise LedgerError("`[tool.basedpyright]` marks no rule `# Locked`")
    return locked


def _is_toml_array(value: object) -> TypeIs[list[object]]:
    """Return whether a decoded TOML value is an array."""
    return isinstance(value, list)


def _checker_config(text: str) -> dict[str, object]:
    """Return ``[tool.basedpyright]`` of the ``pyproject.toml`` ``text``."""
    # ``tomli.loads`` returns ``dict[str, Any]``; this alias hands the walk an ``object``.
    toml_loads: Callable[[str], dict[str, object]] = tomli.loads
    tool = toml_loads(text).get("tool")
    config = tool.get("basedpyright") if _is_toml_table(tool) else None
    return config if _is_toml_table(config) else {}


def _array(config: dict[str, object], key: str) -> list[object]:
    """Return the array ``config`` holds under ``key``, or an empty one."""
    value = config.get(key)
    return value if _is_toml_array(value) else []


def level_violations(config: dict[str, object]) -> Iterator[Violation]:
    """Yield each rule the root table or an environment sets below ``error``, and a laxer mode."""
    if config.get("typeCheckingMode") != "all":
        yield Violation("pyproject.toml", 1, '`typeCheckingMode` must stay "all"')
    environments = filter(_is_toml_table, _array(config, "executionEnvironments"))
    for table in (config, *environments):
        for rule in sorted(table.keys() - RELAXED):
            if rule.startswith("report") and table[rule] != "error":
                where = (
                    f"the `{table['root']}` environment" if "root" in table else "the root table"
                )
                yield Violation(
                    "pyproject.toml",
                    1,
                    f"{where} lowers `{rule}`: fix its diagnostics",
                )


def excluded_violations(patterns: Iterable[object], paths: Sequence[str]) -> Iterator[Violation]:
    """Yield each of ``paths`` an ``exclude`` pattern covers (``**`` is any run of folders)."""
    for pattern in map(str, patterns):
        folders = re.escape(posixpath.normpath(pattern)).replace(r"\*\*/", "(?:[^/]+/)*")
        covered = re.compile(folders.replace(r"\*", "[^/]*") + "(?:/|$)")
        for path in filter(covered.match, paths):
            yield Violation(path, 1, f"`exclude` pattern `{pattern}` hides it from basedpyright")


def load_environments(pyproject: Path) -> list[Environment]:
    """Return the execution environments ``[tool.basedpyright]`` in ``pyproject`` lists, in order.

    Raises:
        LedgerError: An environment has no ``root`` (basedpyright reads it as the project
            root and logs the omission), or one is not spelled as its own table.

    """
    text = pyproject.read_text(encoding="utf-8")
    tables = _array(_checker_config(text), "executionEnvironments")
    headers = [text.count("\n", 0, m.start()) + 1 for m in _ENVIRONMENT_HEADER.finditer(text)]
    if len(tables) != len(headers):
        raise LedgerError(
            "spell each basedpyright execution environment as its own "
            "`[[tool.basedpyright.executionEnvironments]]` table",
        )
    environments: list[Environment] = []
    for line, table in zip(headers, tables, strict=True):
        root = table.get("root") if _is_toml_table(table) else None
        if not isinstance(root, str) or not root:
            raise LedgerError(f"pyproject.toml:{line}: the execution environment has no `root`")
        environments.append(Environment(line, posixpath.normpath(root)))
    return environments


def environment_of(path: str, roots: Sequence[str]) -> str | None:
    """Return the root of the environment checking ``path``; ``None`` is the root table.

    Mirrors pyright's ``ConfigOptions.findExecEnvironment`` (``configOptions.ts``) with
    ``Uri.startsWith``: the first root that is ``path`` itself or a folder above it, compared
    whole segment by whole segment, so ``lib`` claims ``lib/a.py`` but not ``library/a.py``.
    """
    for root in roots:
        if root in {CATCH_ALL, path} or path.startswith(f"{root}/"):
            return root
    return None


def environment_violations(
    environments: Sequence[Environment],
    paths: Iterable[str],
) -> Iterator[Violation]:
    """Refuse a misplaced ``.`` environment and a non-test file only the ``.`` one claims."""
    for environment in environments[:-1]:
        if environment.root == CATCH_ALL:
            yield Violation(
                "pyproject.toml",
                environment.line,
                "the environment rooted at `.` claims every file below it: list it last",
            )
    if not environments or environments[-1].root != CATCH_ALL:
        yield Violation(
            "pyproject.toml",
            environments[-1].line if environments else 1,
            "list an environment rooted at `.` last: the one tests/ falls through to",
        )
        return
    roots = [environment.root for environment in environments]
    for path in paths:
        if not path.startswith(TESTS) and environment_of(path, roots) == CATCH_ALL:
            yield Violation(
                path,
                1,
                "only the lenient `.` environment, kept for tests/, claims this file: give it "
                "an execution environment in pyproject.toml",
            )


def load_ledger(ledger: Path, locked: frozenset[str]) -> Counter[Entry]:
    """Read the site ledger; an absent file is an empty ledger.

    Raises:
        LedgerError: As :func:`parse_ledger`.

    """
    if not ledger.exists():
        return Counter()
    return parse_ledger(ledger.read_text(encoding="utf-8"), locked)


def parse_ledger(text: str, locked: frozenset[str]) -> Counter[Entry]:
    """Return the counts a ledger's ``text`` records.

    Raises:
        LedgerError: A site is not a table, a count is not a positive integer, or an
            entry names a locked rule.

    """
    # ``tomli.loads`` returns ``dict[str, Any]``; this alias hands the walk an ``object``.
    toml_loads: Callable[[str], dict[str, object]] = tomli.loads
    counts: Counter[Entry] = Counter()
    for site, kinds in _table(toml_loads(text)).items():
        if not _is_toml_table(kinds):
            raise LedgerError(f"`{site}` must be a table of counts, not {kinds!r}")
        for kind, count in kinds.items():
            if isinstance(count, bool) or not isinstance(count, int) or count < 1:
                raise LedgerError(f"`{site}` `{kind}` must be a positive integer, not {count!r}")
            if kind in locked:
                raise LedgerError(f"`{site}` lists `{kind}`, which is locked")
            counts[site, kind] = count
    return counts


def render_ledger(counts: Counter[Entry], header: str = _HEADER) -> str:
    """Return the ledger text for ``counts`` under ``header``: one sorted line per site."""
    sites: dict[str, dict[str, int]] = {}
    for (site, kind), count in sorted(counts.items()):
        if count:
            sites.setdefault(site, {})[kind] = count
    lines = [
        f"{json.dumps(site)} = {{ "
        + ", ".join(f"{kind} = {count}" for kind, count in kinds.items())
        + " }"
        for site, kinds in sites.items()
    ]
    return header + "\n" + "".join(f"{line}\n" for line in lines)


def _pyright_comments(source: str) -> Iterator[tuple[int, str]]:
    """Yield ``(line, body)`` for each ``pyright:`` directive among ``source``'s comments."""
    for token in tokenize.generate_tokens(io.StringIO(source).readline):
        if token.type != tokenize.COMMENT:
            continue
        for segment in token.string.split("#")[1:]:
            if (match := _PYRIGHT_COMMENT.match(f"#{segment}")) is not None:
                yield token.start[0], match.group("body").strip()


def ignored_rules(source: str) -> Iterator[tuple[int, str]]:
    """Yield ``(line, rule)`` for each rule an ignore comment in ``source`` names."""
    for line, body in _pyright_comments(source):
        if (ignore := _IGNORE.match(body)) is not None and ignore.group("rules"):
            for rule in ignore.group("rules").split(","):
                yield line, rule.strip()


def comment_violations(path: str, source: str, locked: frozenset[str]) -> Iterator[Violation]:
    """Yield every file-level directive and every ignore of a ``locked`` rule in ``source``."""
    for line, body in _pyright_comments(source):
        if _IGNORE.match(body) is None:
            yield Violation(
                path,
                line,
                f"file-level `# pyright: {body}` directive (pyproject.toml owns rule levels)",
            )
    for token in tokenize.generate_tokens(io.StringIO(source).readline):
        if token.type == tokenize.COMMENT and _TYPE_IGNORE.search(token.string):
            yield Violation(
                path,
                token.start[0],
                "`# type: ignore` is never read (`enableTypeIgnoreComments = false`): "
                "fix the diagnostic, or write a rule-scoped `# pyright: ignore[<rule>]`",
            )
    for line, rule in ignored_rules(source):
        if rule in locked:
            yield Violation(
                path,
                line,
                f"`{rule}` is locked: fix the diagnostic, never suppress it",
            )


REASON = "basedpyright:"
#: The marker with a word or an issue number after it, before any further comment.
_REASONED = re.compile(rf"{REASON}[^\n#]*(?:\w|#\d)")


def _header_start(tree: ast.Module, line: int) -> int | None:
    """Return the first line (decorators included) of the statement whose own text holds ``line``.

    The innermost statement spanning ``line`` whose nested body does not start at or above
    it, so a line inside a compound statement's body belongs to the body's statement, never
    to the ``with`` / ``try`` / ``def`` header above it; ``None`` outside every statement.
    """
    found: ast.stmt | None = None
    for node in ast.walk(tree):
        if not isinstance(node, ast.stmt) or not node.lineno <= line <= (node.end_lineno or 0):
            continue
        nested = [
            child.pattern.lineno if isinstance(child, ast.match_case) else child.lineno
            for child in ast.iter_child_nodes(node)
            if isinstance(child, ast.stmt | ast.excepthandler | ast.match_case)
        ]
        if nested and node.lineno < min(nested) <= line:
            continue
        # ``ast.walk`` is breadth-first: on a tie the outer statement (a one-line ``def``
        # rather than its ``...`` body) keeps its decorators.
        if found is None or node.lineno > found.lineno:
            found = node
    if found is None:
        return None
    if isinstance(found, ast.FunctionDef | ast.AsyncFunctionDef | ast.ClassDef):
        return min([found.lineno, *(decorator.lineno for decorator in found.decorator_list)])
    return found.lineno


def _comment_block_above(lines: Sequence[str], line: int) -> str:
    """Return the contiguous ``#`` lines directly above 1-based ``line``, joined."""
    block: list[str] = []
    index = line - 2
    while index >= 0 and lines[index].lstrip().startswith("#"):
        block.append(lines[index])
        index -= 1
    return "\n".join(block)


def reason_violations(path: str, source: str) -> Iterator[Violation]:
    """Yield each ignore comment in ``source`` that carries no ``# basedpyright:`` reason."""
    lines = source.splitlines()
    tree = ast.parse(source)
    seen: set[int] = set()
    for line, _rule in ignored_rules(source):
        if line in seen:
            continue
        seen.add(line)
        after = lines[line - 1].split("pyright:", 1)[1]
        start = _header_start(tree, line)
        candidates = [after, _comment_block_above(lines, line)]
        if start is not None:
            candidates.append(_comment_block_above(lines, start))
        if not any(map(_REASONED.search, candidates)):
            yield Violation(
                path,
                line,
                f"ignore with no reason: write a `# {REASON} <why>` line directly above it "
                "or above its statement",
            )


def cast_lines(source: str) -> Iterator[int]:
    """Yield the line of each call in ``source`` that resolves to ``typing.cast``, under any alias."""
    tree = ast.parse(source)
    names: set[str] = set()
    modules: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and node.module in _CAST_MODULES:
            names.update(
                alias.asname or alias.name for alias in node.names if alias.name == "cast"
            )
        elif isinstance(node, ast.Import):
            modules.update(
                alias.asname or alias.name for alias in node.names if alias.name in _CAST_MODULES
            )
    for node in ast.walk(tree):
        if isinstance(node, ast.Call) and (
            (isinstance(node.func, ast.Name) and node.func.id in names)
            or (
                isinstance(node.func, ast.Attribute)
                and node.func.attr == "cast"
                and isinstance(node.func.value, ast.Name)
                and node.func.value.id in modules
            )
        ):
            yield node.lineno


def suppressions(path: str, source: str) -> Iterator[tuple[int, Entry]]:
    """Yield ``(line, (site, kind))`` for every ignored rule and ``typing.cast`` call in ``source``."""
    found = [*ignored_rules(source), *((line, CAST) for line in cast_lines(source))]
    for line, kind in sorted(found):
        symbol = check_citations.enclosing_symbol(REPO_ROOT / path, line)
        yield line, (path if symbol is None else f"{path}::{symbol}", kind)


def _fix_the_diagnostic(_kind: str) -> str:
    """Return what to do about a new ignore or cast of any kind."""
    return "fix the new diagnostic instead of suppressing it"


def ledger_violations(
    measured: Iterable[tuple[str, int, Entry]],
    ledger: Counter[Entry],
    *,
    ledger_path: str = LEDGER,
    script: str = "scripts/check_type_suppressions.py",
    over_hint: Callable[[str], str] = _fix_the_diagnostic,
) -> Iterator[Violation]:
    """Yield each ``(site, kind)`` count, in site order, that differs from its ledger entry.

    ``measured`` holds one ``(path, line, entry)`` per suppression; an over-count points at
    the entry's first line in the tree with ``over_hint(kind)``, an under-count at
    ``ledger_path`` with the ``script --write`` that lowers it.
    """
    counts: Counter[Entry] = Counter()
    first: dict[Entry, tuple[str, int]] = {}
    for path, line, entry in measured:
        counts[entry] += 1
        _ = first.setdefault(entry, (path, line))
    for entry in sorted(counts.keys() | ledger.keys()):
        site, kind = entry
        count, allowed = counts[entry], ledger[entry]
        if count > allowed:
            path, line = first[entry]
            yield Violation(
                path,
                line,
                f"`{kind}` at `{site}`: {count}, ledger {allowed}: {over_hint(kind)}",
            )
        elif count < allowed:
            yield Violation(
                ledger_path,
                1,
                f"`{kind}` at `{site}`: {count}, ledger {allowed}: run `{script} --write`",
            )


def kind_totals(counts: Counter[Entry]) -> Counter[str]:
    """Return the ledger's total per kind (``cast`` and each rule) across every site."""
    totals: Counter[str] = Counter()
    for (_, kind), count in counts.items():
        totals[kind] += count
    return totals


def _ledger_at(rev: str, ledger_path: str = LEDGER) -> Counter[Entry]:
    """Return the ledger at ``ledger_path`` as commit ``rev`` recorded it; absent, it is empty.

    Locks are not applied: a rule locked since ``rev`` may still be listed there.
    """
    result = _git.run_git(REPO_ROOT, "show", f"{rev}:{ledger_path}")
    return Counter() if result.returncode else parse_ledger(result.stdout, frozenset())


def _ledger_birth(until: str, ledger_path: str) -> str:
    """Return the first-parent commit before ``until`` that first added ``ledger_path``; empty if none.

    That commit records the ledger's starting counts, so the growth walk does not read it as a
    rise from zero. A later re-add after a deletion is not the birth and is walked as usual.
    """
    result = _git.run_git(
        REPO_ROOT,
        "log",
        "--first-parent",
        "--diff-filter=A",
        "--format=%H",
        until,
        "--",
        ledger_path,
        check=True,
    )
    added = result.stdout.split()
    return added[-1] if added else ""


def _approved(commit: str) -> bool:
    """Return whether ``commit``'s message carries a non-empty consent trailer."""
    result = _git.run_git(
        REPO_ROOT,
        "log",
        "-1",
        f"--format=%(trailers:key={TRAILER},valueonly)",
        commit,
        check=True,
    )
    return bool(result.stdout.strip())


def raised_totals(before: Counter[Entry], after: Counter[Entry]) -> list[str]:
    """Return each kind whose total ``after`` raises over ``before``, with both totals."""
    old, new = kind_totals(before), kind_totals(after)
    return [
        f"`{kind}` from {old[kind]} to {new[kind]}"
        for kind in sorted(new)
        if new[kind] > old[kind]
    ]


def growth_violations(
    since: str,
    until: str,
    ledger_path: str = LEDGER,
    *,
    raised: Callable[[Counter[Entry], Counter[Entry]], list[str]] = raised_totals,
    from_fork: bool = False,
) -> Iterator[Violation]:
    """Yield one violation per rise each unapproved commit after ``since`` makes in ``ledger_path``.

    The walk follows ``until``'s first parents back to ``since``, comparing each
    commit's ledger with its parent's; the commit that first added the ledger sets its
    baseline and is skipped. ``since`` empty or not in the history yields nothing.
    ``raised(before, after)`` names what a commit raises. ``from_fork`` counts no trailer.

    Raises:
        subprocess.CalledProcessError: git cannot list the range.

    """
    if not since or _git.run_git(REPO_ROOT, "cat-file", "-e", f"{since}^{{commit}}").returncode:
        return
    commits = _git.run_git(
        REPO_ROOT,
        "rev-list",
        "--reverse",
        "--first-parent",
        f"{since}..{until}",
        check=True,
    ).stdout.split()
    birth = _ledger_birth(until, ledger_path)
    for commit in commits:
        if commit == birth:
            continue
        rises = raised(_ledger_at(f"{commit}^", ledger_path), _ledger_at(commit, ledger_path))
        if not rises or (not from_fork and _approved(commit)):
            continue
        missing = (
            f"in a fork's pull request, where a `{TRAILER}:` trailer is not the maintainer's consent"
            if from_fork
            else f"without a `{TRAILER}:` trailer (the maintainer's consent)"
        )
        for rise in rises:
            yield Violation(ledger_path, 1, f"{commit[:12]} raises {rise} {missing}")


def tracked_python_files() -> list[str]:
    """Every git-tracked ``.py`` and ``.pyi`` file, repo-relative.

    ``-z`` keeps a name with a non-ASCII byte or a space whole instead of C-quoting or
    splitting it; ``scripts/_git.py`` keeps ``GIT_INDEX_FILE`` (a hook's index) and drops the
    caller's global config and stray ``GIT_*`` variables such as ``GIT_LITERAL_PATHSPECS``.
    """
    result = _git.run_git(REPO_ROOT, "ls-files", "-z", "--", "*.py", "*.pyi", check=True)
    return [path for path in result.stdout.split("\0") if path]


def add_from_fork(parser: argparse.ArgumentParser) -> None:
    """Add the ``--from-fork`` option both suppression checks take."""
    _ = parser.add_argument(
        "--from-fork",
        default="",
        metavar="true|false",
        help=f"'true': --since counts no `{TRAILER}:` trailer (default false, also when empty)",
    )


def main(argv: Sequence[str] | None = None) -> int:
    """Check (or ``--write``) every tracked Python file: locks, environment layout, ledger."""
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0] if __doc__ else None)
    _ = parser.add_argument(
        "--write",
        action="store_true",
        help="rewrite the ledger from the tree, lowering or dropping cleared entries",
    )
    _ = parser.add_argument(
        "--allow-new",
        action="store_true",
        help="with --write, also record new or larger entries",
    )
    _ = parser.add_argument(
        "--since",
        help=f"also refuse each commit after REV that raises a ledger total without `{TRAILER}:`",
    )
    _ = parser.add_argument(
        "--until",
        default="HEAD",
        help="the last commit --since walks to (default HEAD, also when empty)",
    )
    add_from_fork(parser)
    args = parser.parse_args(argv, namespace=_Args())
    ledger_path = REPO_ROOT / LEDGER
    try:
        locked = load_locked(REPO_ROOT / "pyproject.toml")
        config = _checker_config((REPO_ROOT / "pyproject.toml").read_text(encoding="utf-8"))
        environments = load_environments(REPO_ROOT / "pyproject.toml")
        ledger = load_ledger(ledger_path, locked)
    except (OSError, ValueError, tomli.TOMLDecodeError) as error:
        print(f"{error}", file=sys.stderr)
        return 2
    paths = tracked_python_files()
    violations = [
        *environment_violations(environments, paths),
        *level_violations(config),
        *excluded_violations(_array(config, "exclude"), paths),
    ]
    measured: list[tuple[str, int, Entry]] = []
    for path in paths:
        try:
            source = (REPO_ROOT / path).read_text(encoding="utf-8")
            violations.extend(comment_violations(path, source, locked))
            violations.extend(reason_violations(path, source))
            # A locked rule's ignore is refused above; the ledger never lists one.
            measured.extend(
                (path, line, entry)
                for line, entry in suppressions(path, source)
                if entry[1] not in locked
            )
        except (
            OSError,
            UnicodeDecodeError,
            SyntaxError,
            tokenize.TokenError,
        ) as error:
            print(f"{path}: cannot check: {error}", file=sys.stderr)
            return 2
    drift = list(ledger_violations(measured, ledger))
    if args.write:
        growth = [v for v in drift if v.path != LEDGER]
        if growth and not args.allow_new:
            violations.extend(growth)
        elif not violations:
            _ = ledger_path.write_text(
                render_ledger(Counter(entry for _, _, entry in measured)),
                encoding="utf-8",
            )
    else:
        violations.extend(drift)
        try:
            violations.extend(
                growth_violations(
                    args.since or "",
                    args.until or "HEAD",
                    from_fork=args.from_fork == "true",
                ),
            )
        except (
            OSError,
            subprocess.CalledProcessError,
            ValueError,
            tomli.TOMLDecodeError,
        ) as error:
            print(f"cannot walk --since {args.since}: {error}", file=sys.stderr)
            return 2
    for violation in violations:
        print(f"{violation.path}:{violation.line}: {violation.message}")
    casts = sum(entry[1] == CAST for _, _, entry in measured)
    print(
        f"type-suppressions: checked {len(paths)} file(s); ignore comments "
        f"{len(measured) - casts}, casts {casts}; violations {len(violations)}",
    )
    return 1 if violations else 0


if __name__ == "__main__":
    sys.exit(main())

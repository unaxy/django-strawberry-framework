"""Refuse first-party source text that breaks one of the repo's standing text rules.

Every first-party ``.py`` file (``scripts/check_citations.py::iter_python_sources``) is parsed
once and read by each rule of ``SOURCE_RULES``, which holds what each asks for. Two more rules
read git's list of committable paths: ``corpus`` (every ``.py`` in it is read here) and
``archive-layout`` (``docs/SPECS/``). ``tests/test_ci_governance.py`` plants what each refuses
and what it leaves alone.

Usage::

    uv run python scripts/check_source_rules.py

Whole tree only, writes nothing. Each finding prints as ``path:line: [rule] detail`` and each
rule that found something with its remedy; exit ``1`` on any finding.
"""

from __future__ import annotations

import ast
import gc
import io
import os
import re
import sys
import tokenize
from concurrent.futures import ProcessPoolExecutor
from functools import cache, partial
from typing import TYPE_CHECKING, NamedTuple

try:
    import _git
    from _plan_common import package_version
    from check_citations import PACKAGE_ROOT, iter_python_sources, spec_files
    from check_trailing_commas import git_visible_scope, has_ruff_excluded_segment
except ModuleNotFoundError:  # imported as ``scripts.check_source_rules`` (repo root on path)
    from scripts import _git
    from scripts._plan_common import package_version
    from scripts.check_citations import PACKAGE_ROOT, iter_python_sources, spec_files
    from scripts.check_trailing_commas import git_visible_scope, has_ruff_excluded_segment

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator
    from pathlib import Path

REPO_ROOT = _git.CHECKOUT_ROOT
PACKAGE = REPO_ROOT / PACKAGE_ROOT
KANBAN_PATH = REPO_ROOT / "KANBAN.md"
#: The live test tier the raw-post rule reads: every ``.py`` directly under it.
LIVE_TIER = REPO_ROOT / "examples" / "fakeshop" / "test_query"


class Text(NamedTuple):
    """One piece of prose or one runtime string: its first line, its kind and its words."""

    line: int
    kind: str
    text: str


class Entry(NamedTuple):
    """One place a rule refuses: its line and what sits there."""

    line: int
    detail: str


class Source(NamedTuple):
    """One ``.py`` file as every rule reads it."""

    path: Path
    text: str
    nodes: list[ast.AST]
    #: Each comment that is alone on its line, by line.
    full_comments: dict[int, str]
    texts: list[Text]


def _code_texts(nodes: list[ast.AST], path: Path) -> Iterator[Text]:
    """Yield every def/class name and string statement, and a package file's other strings.

    A string statement counts wherever it sits. A name reads with its underscores as spaces,
    an f-string statement as its literal parts, a NUL between them. The value of the package's
    ``__version__`` is not read.
    """
    read: set[int] = set()
    for node in nodes:  # ``ast.walk`` order: a statement before the strings inside it
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            yield Text(node.lineno, "name", node.name.replace("_", " "))
        elif isinstance(node, ast.Expr) and isinstance(node.value, (ast.Constant, ast.JoinedStr)):
            read.update(id(part) for part in ast.walk(node.value))
            value = node.value
            parts = value.values if isinstance(value, ast.JoinedStr) else [value]
            literals = [part.value for part in parts if isinstance(part, ast.Constant)]
            words = [literal for literal in literals if isinstance(literal, str)]
            yield Text(node.lineno, "docstring", "\0".join(words))
        elif isinstance(node, ast.Assign) and path == PACKAGE / "__init__.py":
            if any(
                isinstance(each, ast.Name) and each.id == "__version__" for each in node.targets
            ):
                read.add(id(node.value))
        elif (
            isinstance(node, ast.Constant)
            and isinstance(node.value, str)
            and id(node) not in read
            and path.is_relative_to(PACKAGE)
        ):
            yield Text(node.lineno, "string", node.value)


def _comment_texts(comments: list[tuple[int, bool, str]]) -> Iterator[Text]:
    """Yield every comment; full-line comments on consecutive lines are one text."""
    block: list[str] = []
    start = last = 0
    for line, full, comment in comments:
        if not (full and block and line == last + 1):
            if block:
                yield Text(start, "comment", "\n".join(block))
            block, start = [], line
        block.append(comment.lstrip("#").lstrip(":").strip())
        last = line if full else 0
    if block:
        yield Text(start, "comment", "\n".join(block))


def source_of(text: str, path: Path) -> Source:
    """Parse ``text`` as the file at ``path``.

    Raises:
        SyntaxError: ``text`` is not Python.
        tokenize.TokenError: ``text`` does not tokenize.

    """
    nodes = list(ast.walk(ast.parse(text, filename=str(path))))
    comments = [
        (token.start[0], not token.line[: token.start[1]].strip(), token.string)
        for token in tokenize.generate_tokens(io.StringIO(text).readline)
        if token.type == tokenize.COMMENT
    ]
    full_comments = {line: comment for line, full, comment in comments if full}
    texts = [*_code_texts(nodes, path), *_comment_texts(comments)]
    return Source(
        path,
        text,
        nodes,
        full_comments,
        sorted(texts),
    )


def text_entries(
    source: Source,
    *,
    prose: re.Pattern[str],
    name: re.Pattern[str],
    exempt: re.Pattern[str] | None = None,
) -> list[Entry]:
    """Return each match of ``prose`` in the texts of ``source``, of ``name`` in its names.

    A span ``exempt`` matches is not read, unless its group ``kept`` matched.
    """

    def blank(span: re.Match[str]) -> str:
        return span[0] if span.lastgroup == "kept" else " " * len(span[0])

    found: list[Entry] = []
    for line, kind, text in source.texts:
        read = exempt.sub(blank, text) if exempt else text
        found.extend(
            Entry(line + text.count("\n", 0, match.start()), f"{kind}: {match[0]!r}")
            for match in (name if kind == "name" else prose).finditer(read)
        )
    return found


#: Phrases that read as the history of a change wherever they stand, so none has an exemption.
#: ``scripts/review_inspect.py::PROVENANCE_PATTERNS`` is the wider list a reviewer judges by hand.
PROVENANCE_PHRASES = re.compile(
    r"(?<![\w-])(?:(?:(?:pre|post)[-\s]+fix|(?:before|after)\s+the\s+fix|formerly|previously"
    r"|historically|used\s+to|exactly\s+as\s+before|the\s+hardening\s+pass|task\s+report"
    r"|the\s+(?:old|previous|original)\s+implementation|pre-(?:\d{3}|1\.0)"
    r"|back(?:wards?)?[-\s]+compat\w*|independently\s+grew|grew\s+separately"
    r"|byte[-\s]+unchanged|moved\s+verbatim|net[-\s]+new|now[-\s]+fixed)(?!\w)"
    r"|as\s+of\s+0\.0\.|pre-0\.0\.|\(harden(?:ed|ing)\)|finding-)",
    re.IGNORECASE,
)

PACKAGE_VERSION = package_version(PACKAGE)


def release_pattern(version: str, separator: str) -> str:
    """Return the pattern of every release up to ``version``'s series, any patch.

    No digit, and no separator beside a digit, may touch it: an IP address is no release.
    """
    major, minor = (int(part) for part in version.split(".")[:2])
    sep = re.escape(separator)
    earlier = [rf"{n}{sep}\d+" for n in range(major)]
    current = [rf"{major}{sep}{n}" for n in range(minor + 1)]
    return rf"(?<!\d)(?<!\d{sep})(?:{'|'.join([*earlier, *current])}){sep}\d+(?!{sep}?\d)"


#: A board card id carrying any release, or a release of this package.
RELEASE = re.compile(
    r"\b(?:DONE|WIP|TODO)-(?:[A-Z]+-)?\d+-\d+\.\d+\.\d+\b|"
    + release_pattern(PACKAGE_VERSION, "."),
)
RELEASE_NAME = re.compile(release_pattern(PACKAGE_VERSION, " "))

#: The labels specs give their own items: headings and guards (``B``, ``O``, ``G``), Helper-reuse
#: bullets (``D``, ``P``, ``D-N``, ``D-P``), work packages (``A``, ``C``, ``D``), requirements
#: (``R``) and review findings (``AR-H``, ``AR-M``). ``S<N>`` is judged by hand: storage backends
#: and shelf codes spell it too.
_LABEL = r"B[1-8]|O[1-6]|G[1-3]|[DPRAC]\d{1,2}"
_PROSE_LABEL = rf"{_LABEL}|D-\s*[NP]\d{{1,2}}|AR-\s*[HM]\d{{1,2}}"
PLAN_LABEL = re.compile(rf"(?<!\w)(?:{_PROSE_LABEL})(?!\w)")
#: In a name a camel-case boundary ends a word too (``TestB8Diffing``, not ``O2OField``).
_CAMEL = r"(?<=[a-z])(?=[A-Z])|(?<=\w)(?=[A-Z][a-z])"
PLAN_LABEL_NAME = re.compile(
    rf"(?:(?<!\w)|{_CAMEL})(?i:{_LABEL}|D ?[NP]\d{{1,2}}|AR ?[HM]\d{{1,2}})(?:(?!\w)|{_CAMEL})",
)
#: A code span quotes a value, unless it holds nothing but a label.
VALUE_SPAN = re.compile(rf"(``?)(?=[^`\n]+\1)(?:(?P<kept>{_PROSE_LABEL})|[^`\n]+)\1")

#: One position in a Decision's inner list; a lone letter only after the singular ``step``.
_POSITION = r"(?:\d+|\(\w\))"
_ITEM = (
    rf"(?:(?:steps?|stages?|layers?|ax[ie]s|rules?|subpass(?:es)?|reasons?)[-\s]+{_POSITION}"
    r"|step[-\s]+[a-z](?![\w'-])|R\d+\b)"
)
_ITEMS = rf"{_ITEM}(?:[ \t]*(?:[-/,]|\band\b|\bor\b|\bto\b)[ \t]*{_POSITION})*[`*]*"
_DECISION = r"Decisions?[-\s]+\d+[a-z]?(?:[ \t]*(?:[,/]|\band\b|\bor\b)[ \t]*\d+[a-z]?)*"
_LED_DECISION = rf"[`*]*(?:spec-\d{{3}}\s+[`*]*)?{_DECISION}"
SPEC_ORDINAL = re.compile(
    # A Definition of done item, a Goal or a Slice: ``DoD-N``, ``Goals item N``, ``Slice C.Na``.
    r"(?<![\w-])(?:(?:DoD|D\.o\.D\.?|Definition[-\s]+of[-\s]+done`{0,2}"
    r"|(?:Non-)?Goals?(?=[-\s#:])|Slices?(?=[-\s#:]))"
    r"(?:[-\s]+items?)?[-\s]*[#:]?[-\s]*(?:\(|[A-Z]\.)?\d"
    # ``Decision N, step N``
    rf"|{_DECISION}[`*]*(?:'s)?"
    rf"(?:[ \t]*(?:[,:;(/]|-{{1,3}}(?=\s))\s*|[ \t]+|[ \t]*\n\s*)[`*]*{_ITEM}"
    # ``steps N-M of the Decision N pipeline``
    rf"|{_ITEMS}\s+(?:of|in|under|from|per)\s+(?:the\s+)?{_LED_DECISION}"
    # ``step N (spec-NNN Decision N)``; a word after the pointer makes it a module's own step.
    rf"|{_ITEMS}\s+(?:of\s+the\s+(?:[^\s()]+\s+){{1,4}})?\({_LED_DECISION}"
    r"(?!\w)(?![`*]*\s+\w))",
    re.IGNORECASE,
)
#: A live staged-slice anchor, and a ``#"..."`` pinpoint, which quotes the cited text.
CITED_ORDINAL = re.compile(
    r'TODO\(spec-\d{3}\s+slice\s+\d+\w*\)|#"[^"\n]*"',
    re.IGNORECASE,
)

OPTIMIZER = "DjangoOptimizerExtension"


def optimizer_entries(source: Source) -> list[Entry]:
    """Return each ``extensions=`` entry that gives every operation a cold optimizer.

    Strawberry runs a non-instance entry once per operation, and the plan cache lives on the
    instance (spec-029 Decision 3). Refused by form: the bare class, qualified or imported
    under an alias, as an element of any list or tuple but a subscript's, and a lambda that
    constructs it. A subclass, a rebinding, a set literal and a named factory are not read.
    """
    aliases = {
        alias.asname
        for node in source.nodes
        if isinstance(node, ast.ImportFrom)
        for alias in node.names
        if alias.name == OPTIMIZER
    }

    def is_optimizer(node: ast.expr) -> bool:
        if isinstance(node, ast.Name):
            return node.id == OPTIMIZER or node.id in aliases
        return isinstance(node, ast.Attribute) and node.attr == OPTIMIZER

    type_arguments = {id(node.slice) for node in source.nodes if isinstance(node, ast.Subscript)}
    found: list[Entry] = []
    for node in source.nodes:
        if isinstance(node, ast.Lambda) and isinstance(node.body, ast.Call):
            built = node.body.func
            if OPTIMIZER in ast.unparse(built) or is_optimizer(built):
                found.append(Entry(node.lineno, f"constructing lambda: {ast.unparse(node.body)}"))
        elif (
            isinstance(node, (ast.List, ast.Tuple))
            and isinstance(node.ctx, ast.Load)
            and id(node) not in type_arguments
        ):
            found.extend(
                Entry(element.lineno, f"bare class in a sequence: {ast.unparse(element)}")
                for element in node.elts
                if is_optimizer(element)
            )
    return found


#: A staged slice's source anchor; the number is the spec's and its board card's.
STAGED_ANCHOR = re.compile(r"TODO\(spec-(\d{3})\b[^)\n]*\)", re.IGNORECASE)


@cache
def board_cards() -> dict[str, str]:
    """Return ``{card number: card id}`` for every row of the board's ``## Card index``."""
    row = re.compile(r"^\| \[`([A-Z]+(?:-[A-Z]+)?-(\d{3})-[0-9.]+)`\]", re.MULTILINE)
    return {match[2]: match[1] for match in row.finditer(KANBAN_PATH.read_text(encoding="utf-8"))}


def staged_anchor_entries(source: Source) -> list[Entry]:
    """Return each staged anchor whose spec does not exist, has no card, or has shipped."""
    found: list[Entry] = []
    for match in STAGED_ANCHOR.finditer(source.text):
        number = match[1]
        card = board_cards().get(number)
        if not spec_files(number):
            reason = f"no docs/spec-{number}-*.md or docs/SPECS/spec-{number}-*.md exists"
        elif card is None:
            reason = f"no card {number} is on the board"
        elif card.startswith("DONE-"):
            reason = f"card {card} is done"
        else:
            continue
        line = source.text.count("\n", 0, match.start()) + 1
        found.append(Entry(line, f"{match[0]}: {reason}"))
    return found


#: The declaration of a raw post, with its reason (spec-043 Decision 11).
RAW_POST_EXEMPTION = re.compile(r"^#\s*raw-envelope exemption:\s*\S")


def raw_posts(source: Source) -> list[Entry]:
    """Return each ``.post(`` / ``.generic(`` of a live-tier module that declares no exemption.

    The declaration stands in the block of full-line comments directly above the line the call
    starts on. Any receiver counts; a ``getattr(client, "post")`` lookup is not read.
    """
    found: list[Entry] = []
    for node in source.nodes if source.path.parent == LIVE_TIER else ():
        if (
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Attribute)
            and node.func.attr in {"generic", "post"}
        ):
            line = node.lineno - 1
            while line in source.full_comments:
                if RAW_POST_EXEMPTION.match(source.full_comments[line]):
                    break
                line -= 1
            else:
                found.append(Entry(node.lineno, f"{ast.unparse(node.func)}("))
    return found


_SCOPES = (
    ast.FunctionDef,
    ast.AsyncFunctionDef,
    ast.ClassDef,
    ast.Lambda,
)
#: What makes a claim conditional or repeated under one node id. An ``except`` that holds one
#: passes when nothing raises.
_PATHS = (
    ast.If,
    ast.Match,
    ast.For,
    ast.AsyncFor,
    ast.While,
    ast.ExceptHandler,
)


def _own_nodes(node: ast.AST) -> Iterator[ast.AST]:
    """Yield every node below ``node`` that belongs to its own scope."""
    for child in ast.iter_child_nodes(node):
        if not isinstance(child, _SCOPES):
            yield child
            yield from _own_nodes(child)


def _is_claim(node: ast.AST) -> bool:
    """Say whether ``node`` asserts: the statement, ``raises`` / ``warns``, or an ``assert*`` call.

    A ``return`` counts, since what follows it is claimed for some cases only.
    """
    if isinstance(node, ast.Call):
        name = ast.unparse(node.func).rpartition(".")[2]
        return name in {"raises", "warns"} or name.lstrip("_").startswith("assert")
    return isinstance(node, (ast.Assert, ast.Return))


def branched_claims(source: Source) -> list[Entry]:
    """Return each outermost branch or loop of a test's own body that holds a claim.

    One that only prepares the test holds none, and neither does one a helper or a
    comprehension runs, so neither is read.
    """
    found: list[Entry] = []
    for test in source.nodes:
        if not (
            isinstance(test, (ast.FunctionDef, ast.AsyncFunctionDef))
            and test.name.startswith("test_")
        ):
            continue
        inside: set[ast.AST] = set()
        for node in _own_nodes(test):  # an outer path before the ones inside it
            if isinstance(node, _PATHS) and node not in inside:
                below = set(_own_nodes(node))
                if any(map(_is_claim, below)):
                    inside |= below
                    found.append(Entry(node.lineno, f"{type(node).__name__} in {test.name}"))
    return found


_STYLE = "(START.md, 'Style the maintainer cares about')"
#: Each per-file rule and its remedy, by the name a finding carries.
SOURCE_RULES: dict[str, tuple[Callable[[Source], list[Entry]], str]] = {
    "optimizer-extensions": (
        optimizer_entries,
        (
            "use a factory over a singleton scoped to that construction site: "
            f"optimizer = {OPTIMIZER}(...) then extensions=[lambda: optimizer]"
        ),
    ),
    "staged-anchor": (
        staged_anchor_entries,
        (
            "remove the anchor with the slice that shipped it, or retarget it at the spec or "
            "BACKLOG entry that now owns the work"
        ),
    ),
    "provenance": (
        partial(text_entries, prose=PROVENANCE_PHRASES, name=PROVENANCE_PHRASES),
        (
            "restate each sentence as the behaviour it guards, or rephrase a non-historical "
            f"use {_STYLE}"
        ),
    ),
    "release": (
        partial(text_entries, prose=RELEASE, name=RELEASE_NAME),
        (
            "restate each site as the behaviour it describes; name a card by its spec or its "
            f"topic {_STYLE}"
        ),
    ),
    "plan-label": (
        partial(text_entries, prose=PLAN_LABEL, name=PLAN_LABEL_NAME, exempt=VALUE_SPAN),
        (
            "name the behaviour the label stood for, cite the one Decision that owns the claim as "
            f"'spec-NNN Decision N', or quote a data value as its literal in a code span {_STYLE}"
        ),
    ),
    "spec-ordinal": (
        partial(text_entries, prose=SPEC_ORDINAL, name=SPEC_ORDINAL, exempt=CITED_ORDINAL),
        (
            "state what the item says, or cite the owning decision as 'spec-NNN Decision N' "
            f"{_STYLE}"
        ),
    ),
    "raw-post": (
        raw_posts,
        (
            "route it through TestClient / AsyncTestClient, or declare the raw envelope with a "
            "'# raw-envelope exemption: <reason>' comment directly above the call"
        ),
    ),
    "branched-claim": (
        branched_claims,
        (
            "give each case its own parametrized row, a refusal its own test, a collection one "
            "equality, and a step that only prepares the test a helper "
            "(examples/fakeshop/test_query/README.md, 'Breaking a test up')"
        ),
    ),
}
REMEDIES = {
    **{name: remedy for name, (_, remedy) in SOURCE_RULES.items()},
    "unreadable": "make the file parse",
    "corpus": (
        "add the tree to check_citations.SOURCE_TREES or the file to its LOOSE_SOURCES; stage "
        "the deletion of a file no longer on disk"
    ),
    "archive-layout": (
        "docs/SPECS/ holds NEXT.md and specs, docs/SPECS/appx/ their -terms.csv and "
        "-rationale.md companions, and nothing else (docs/SPECS/NEXT.md)"
    ),
}


def check_file(path: Path) -> list[tuple[str, str]]:
    """Return ``(rule, "path:line: [rule] detail")`` for each finding in the file at ``path``."""
    display = path.relative_to(REPO_ROOT)
    try:
        source = source_of(path.read_text(encoding="utf-8"), path)
    except (
        OSError,
        SyntaxError,
        UnicodeDecodeError,
        tokenize.TokenError,
    ) as error:
        return [("unreadable", f"{display}: [unreadable] {error}")]
    return [
        (name, f"{display}:{line}: [{name}] {detail}")
        for name, (rule, _) in SOURCE_RULES.items()
        for line, detail in sorted(rule(source))
    ]


#: Where an archived spec, its companions and the process doc sit.
ARCHIVED = re.compile(
    r"docs/SPECS/(?:NEXT\.md|(?!.*-rationale\.md$)spec-\d{3}-[^/]+\.md"
    r"|appx/spec-\d{3}-[^/]+-(?:terms\.csv|rationale\.md))",
)


def tree_entries(committable: set[str], swept: set[str]) -> list[tuple[str, str]]:
    """Return the ``corpus`` and ``archive-layout`` findings of git's list of committable paths.

    Every other rule is green both on a clean corpus and on one that silently narrowed, so
    ``swept``, the files they read, must be git's own ``.py`` files. An answer without the
    archive's process doc or companions is not about this repository.
    """
    python = {path for path in committable if path.endswith(".py")}
    archive = sorted(path for path in committable if path.startswith("docs/SPECS/"))
    missing = [
        path
        for path in ("docs/SPECS/NEXT.md", "docs/SPECS/appx/")
        if not any(each.startswith(path) for each in archive)
    ]
    return [
        *(("corpus", f"{path}: no rule reads it") for path in sorted(python - swept)),
        *(("corpus", f"{path}: read, but git ignores it") for path in sorted(swept - python)),
        *(("archive-layout", f"{path}: git did not list it") for path in missing),
        *(
            ("archive-layout", f"{path}: out of place")
            for path in archive
            if not ARCHIVED.fullmatch(path)
        ),
    ]


def main() -> int:
    """Run every rule over the whole tree; return ``1`` for any finding."""
    scope = git_visible_scope()
    if scope is None:
        print(f"source-rules: git listed no file under {REPO_ROOT}", file=sys.stderr)
        return 1
    corpus = iter_python_sources()
    findings = tree_entries(
        {name for name in scope[0] if not has_ruff_excluded_segment(name.split("/"))},
        {path.relative_to(REPO_ROOT).as_posix() for path in corpus},
    )
    # A rule that lost what it reads would find nothing.
    if not any(path.parent == LIVE_TIER for path in corpus):
        findings.append(("raw-post", f"{LIVE_TIER}: holds no module"))
    if not board_cards():
        findings.append(("staged-anchor", f"{KANBAN_PATH}: no card was read"))
    # Parsing is the cost, and it splits by file; a parse tree holds no cycle to collect.
    workers = min(4, os.cpu_count() or 1)
    with ProcessPoolExecutor(workers, initializer=gc.disable) as pool:
        for found in pool.map(check_file, corpus, chunksize=4):
            findings.extend(found)
    for _, line in findings:
        print(line, file=sys.stderr)
    for rule in dict.fromkeys(rule for rule, _ in findings):
        print(f"{rule}: {REMEDIES[rule]}", file=sys.stderr)
    if not findings:
        print(f"source-rules: {len(SOURCE_RULES) + 2} rules hold over {len(corpus)} .py files")
    return 1 if findings else 0


if __name__ == "__main__":
    sys.exit(main())

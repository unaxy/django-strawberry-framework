"""Render the generated portion of ``docs/TREE.md`` from docstrings + kanban predictions.

Current trees come from module docstrings and folder ``__init__.py`` docstrings.
The target-layout sections additionally merge in the planned ``TrackedPath``
rows linked from WIP/TODO kanban cards (``examples/fakeshop/db.sqlite3``), so
the future package/test shape renders from the same DB the board exports use.

Each rendered module's tree comment is the FIRST non-empty physical line of its
module docstring (a folder row reads its ``__init__.py``). That line must be
present, be exactly one sentence, end with ``.`` (never ``!`` or ``?``), and
carry no ``e.g. `` / ``i.e. `` (a dot followed by a space reads as a sentence
break; interior dots such as ``Meta.cursor_field`` or ``1.2.3`` are fine). A
summary wrapped onto a second physical line therefore fails the render.

The trees render the files git tracks (``git ls-files --cached``: every
committed path plus every path staged with ``git add``), never the raw
directory listing. CI renders from a clean checkout, whose population is
exactly that index, so a file on disk that is untracked (another session's
work in progress, local scratch) or ignored would publish a row CI cannot
reproduce. Untracked-but-not-ignored files are deliberately excluded as well:
unlike a linter, which must read content a commit could still pick up, this
render must equal what the committed tree regenerates, so a new module appears
once it is staged. Dotfiles (``.DS_Store``, editor state) are never rendered,
tracked or not. When git cannot answer for the repository root (no ``.git``,
the root is not the checkout's top level, git absent), the trees fall back to
the filesystem listing, still skipping dotfiles. Paths outside the repository
root always use the filesystem listing.

``--list-docstrings [PATH ...]`` prints that line for every package module
(default; the same tracked population the render walks) or for the named
files/directories (read from disk, so an untracked module can be checked before
it is staged), flags each rule violation by rule name, and needs neither Django
nor the board database; ``--json`` emits the same rows as JSON. ``--check`` on
a stale file names every tree row that differs and prints a unified diff of
``docs/TREE.md`` (``--max-hunks`` bounds it).

Exit codes: ``0`` fresh / written / every listed line passes; ``1`` stale file
(``--check``) or a module whose description breaks the first-line rule (the
message names the module and the rule); ``2`` caller-correctable error (missing
``docs/TREE.md`` or its delimiter, a path that does not exist, a bad flag).
"""

from __future__ import annotations

import argparse
import ast
import difflib
import functools
import json
import re
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Protocol, TypeVar, cast

from django.db import transaction

if TYPE_CHECKING:
    from collections.abc import Iterable, Iterator, Sequence

try:
    import _git
except ModuleNotFoundError:  # imported as ``scripts.build_tree_md`` (repo root on path)
    from scripts import _git
try:
    from _kanban_lib import (
        REPO_ROOT,
        check_freshness,
        cli_exit,
        configure_django,
        render_parser,
    )
except ModuleNotFoundError:  # imported as ``scripts.build_tree_md`` (repo root on path)
    from scripts._kanban_lib import (
        REPO_ROOT,
        check_freshness,
        cli_exit,
        configure_django,
        render_parser,
    )
try:
    from check_trailing_commas import render_link_definitions
except ModuleNotFoundError:  # imported as ``scripts.build_tree_md`` (repo root on path)
    from scripts.check_trailing_commas import render_link_definitions

DEFAULT_MD_PATH = REPO_ROOT / "docs" / "TREE.md"
DEFAULT_PACKAGE_DIR = REPO_ROOT / "django_strawberry_framework"
DELIMITER = "## django_strawberry_framework (current source layout)"
COMMENT_COLUMN = 34
IGNORED_TREE_FILENAMES = frozenset(
    {
        "__init__.py",
    },
)
IGNORED_TREE_DIRNAMES = frozenset(
    {"__pycache__", "migrations"},
)
#: The default extra ``ignored_dirnames``: no directory beyond the standing set.
NO_EXTRA_IGNORED_DIRNAMES: frozenset[str] = frozenset()
#: Rendered nodes that cannot carry a docstring-derived description.
#:
#: Every OTHER rendered file and directory must resolve to a non-empty summary or
#: the render fails. A silent blank comment would let an undocumented module
#: reach TREE.md unnoticed, so the exemptions are enumerated here rather than
#: expressed as a bare ``return ""`` in the extractors:
#:
#: - ``py.typed`` is a zero-content PEP 561 marker file.
#: - Django template directories are not Python packages (no ``__init__.py``) and
#:   their ``.html`` leaves cannot hold a module docstring.
#:
#: ``examples/fakeshop/tests/`` and ``examples/fakeshop/test_query/`` are
#: deliberately NOT packages either (AGENTS.md), but they are rendered as tree
#: ROOTS and take their text from ``TEST_ROOT_DESCRIPTIONS``, so they never reach
#: ``folder_description`` and need no exemption here.
DESCRIPTIONLESS_FILENAMES = frozenset({"py.typed"})
TEMPLATE_DIRNAME = "templates"
#: A sentence terminator followed by whitespace, i.e. prose continuing into a
#: SECOND sentence. Counting raw ``.`` characters cannot express this rule: a
#: correct one-line summary routinely carries interior periods in module paths
#: (``utils/write_transaction.py``), versions (``1.2.3``), phase names
#: (``phase-2.5``) and attribute references (``Meta.cursor_field``). Those are
#: never followed by whitespace, so this pattern accepts them and still rejects
#: a genuine run-on summary.
SENTENCE_BREAK_RE = re.compile(r"[.!?]\s")
#: Abbreviations whose trailing ``. `` trips ``SENTENCE_BREAK_RE``; reported under
#: their own rule so the fix (spell it out) is named rather than "two sentences".
ABBREVIATION_RE = re.compile(r"\b(?:e\.g|i\.e)\.\s")
RULE_PRESENT = "present"
RULE_PARSES = "parses"
RULE_DESCRIBABLE = "describable"
RULE_ENDS_WITH_PERIOD = "ends-with-period"
RULE_NOT_BANG_OR_QUESTION = "not-bang-or-question"
RULE_NO_EG_IE = "no-eg-ie"
RULE_ONE_SENTENCE = "one-sentence"
#: Default ``--check`` diff bound; ``--max-hunks 0`` prints every hunk.
DEFAULT_MAX_HUNKS = 10
TREE_BRANCH = "\u251c\u2500\u2500 "
TREE_LAST = "\u2514\u2500\u2500 "
TREE_PIPE = "\u2502   "
TREE_SPACE = "    "


@dataclass(frozen=True)
class TrackedPaths:
    """Repo-relative posix paths of the tracked files and every directory above them."""

    files: frozenset[str]
    directories: frozenset[str]


def _run_git(repo_root: Path, *args: str) -> str | None:
    """Return the stdout of ``git -C repo_root <args>``, or ``None`` when git cannot answer.

    Run through ``scripts/_git.py``, which keeps ``GIT_INDEX_FILE``: a render from a hook or
    against a private index reads that index, never the caller's global config.
    """
    try:
        result = _git.run_git(repo_root, *args)
    except (OSError, ValueError):
        return None
    return result.stdout if result.returncode == 0 else None


@functools.cache
def git_tracked_paths(repo_root: Path) -> TrackedPaths | None:
    """Return the index population of the checkout rooted at ``repo_root``.

    ``None`` when git is absent, ``repo_root`` is not inside a checkout, or the
    checkout's top level is some other directory (a copy without ``.git`` placed
    inside an unrelated repository): the render then reads the filesystem. A
    checkout that answers with no tracked files is trusted as empty rather than
    treated as unavailable, so a misread index cannot silently widen the trees
    back to the raw directory listing.
    """
    toplevel = _run_git(repo_root, "rev-parse", "--show-toplevel")
    if toplevel is None or not _git.same_directory(toplevel.strip(), repo_root):
        return None
    listing = _run_git(repo_root, "ls-files", "-z", "--cached")
    if listing is None:
        return None
    files = frozenset(path for path in listing.split("\0") if path)
    directories = frozenset(
        "/".join(parts[:depth])
        for parts in (path.split("/") for path in files)
        for depth in range(1, len(parts))
    )
    return TrackedPaths(files, directories)


def is_tree_member(path: Path) -> bool:
    """Return whether ``path`` exists and belongs to the population the trees render.

    A dotfile never belongs. Inside the repository root, membership is the git
    index (``git_tracked_paths``); outside it, or when git cannot answer, it is
    presence on disk.
    """
    if path.name.startswith("."):
        return False
    tracked = git_tracked_paths(REPO_ROOT.resolve())
    if tracked is not None:
        try:
            relative = path.resolve().relative_to(REPO_ROOT.resolve()).as_posix()
        except ValueError:
            relative = None
        if relative is not None:
            if path.is_dir():
                return relative in tracked.directories
            return path.is_file() and relative in tracked.files
    return path.exists()


def fakeshop_app_names(apps_dir: Path) -> tuple[str, ...]:
    """Return the fakeshop app packages under ``apps_dir`` in rendered order.

    Discovered from the tree population (every rendered child directory carrying
    a rendered ``__init__.py``, minus the ignored tree names) rather than echoed
    from a curated tuple, so a newly installed app cannot be silently left out of
    the project tree while the freshness check stays green.
    """
    return tuple(
        sorted(
            child.name
            for child in apps_dir.iterdir()
            if child.is_dir()
            and child.name not in IGNORED_TREE_DIRNAMES
            and is_tree_member(child)
            and is_tree_member(child / "__init__.py")
        ),
    )


TEST_LAYOUT_INTRO = [
    "## Test layout",
    "",
    (
        "Tests live in four deliberate places, each chosen by what the test is proving. "
        "The root `tests/` tree protects package internals and repository tooling; its "
        "subsystem directories broadly mirror `django_strawberry_framework/`. "
        "`examples/fakeshop/apps/<app>/tests/` protects "
        "one Django app at a time without live HTTP. `examples/fakeshop/tests/` protects "
        "project-level fakeshop behavior that belongs to no single app. "
        "`examples/fakeshop/test_query/` is the live `/graphql/` acceptance surface."
    ),
    "",
    (
        "**Coverage priority.** If a package line can be covered by a real fakeshop "
        "GraphQL request, put that test in `examples/fakeshop/test_query/`. Use the "
        "non-live fakeshop trees for services, models, admin, commands, URLs, or "
        "in-process schema execution. Use root `tests/` for repository tooling, package "
        "internals, invalid configuration, registry/finalizer mechanics, and paths "
        "unreachable through a realistic GraphQL request. Mock only when the real path "
        "is impossible. These "
        "placement rules are pinned in [`AGENTS.md`][agents]."
    ),
    "",
    "### Current test trees",
]
LINK_DEFINITIONS = render_link_definitions(
    {
        "<!-- Root -->": (
            "[agents]: ../AGENTS.md",
            "[kanban]: ../KANBAN.md",
            "[readme]: ../README.md",
        ),
    },
)
T = TypeVar("T")


class TreeRenderError(ValueError):
    """A caller-correctable TREE.md rendering error."""


class ModuleDescriptionError(TreeRenderError):
    """A rendered node whose description breaks the first-line rule.

    Distinct from its base so the CLI reports it as a documentation failure that
    names the module and the rule (exit 1), not as a bad invocation (exit 2).
    """

    def __init__(
        self,
        path: Path,
        rule: str,
        detail: str,
    ) -> None:
        """Record the offending ``path``, the broken ``rule`` and a readable ``detail``."""
        self.path: Path = path
        self.rule: str = rule
        self.detail: str = detail
        super().__init__(f"{display_path(path)}: [{rule}] {detail}")


@dataclass(frozen=True)
class RuleViolation:
    """One broken first-line rule and the reason it applies."""

    rule: str
    detail: str


@dataclass(frozen=True)
class FirstLineReport:
    """The line TREE.md renders for one module, plus every rule it breaks."""

    path: Path
    is_folder_row: bool
    line: str | None
    violations: tuple[RuleViolation, ...]

    def as_dict(self) -> dict[str, object]:
        """Return the JSON shape emitted by ``--list-docstrings --json``."""
        return {
            "path": display_path(self.path),
            "row": "folder" if self.is_folder_row else "file",
            "line": self.line,
            "ok": not self.violations,
            "violations": [
                {"rule": violation.rule, "detail": violation.detail}
                for violation in self.violations
            ],
        }


@dataclass(frozen=True)
class TreePosition:
    """Connector state for one child inside a text tree."""

    line_prefix: str
    child_prefix: str


class Args(argparse.Namespace):
    """The parsed command line, typed field by field after ``parse_args``'s ``add_argument`` calls."""

    md: Path
    check: bool
    package_dir: Path
    list_docstrings: list[Path] | None
    json: bool
    max_hunks: int


def parse_args(argv: Sequence[str] | None = None) -> Args:
    """Parse CLI arguments."""
    parser = render_parser(
        "Render the dynamic django_strawberry_framework section of docs/TREE.md.",
        flag="--md",
        default=DEFAULT_MD_PATH,
    )
    _ = parser.add_argument(
        "--package-dir",
        type=Path,
        default=DEFAULT_PACKAGE_DIR,
        help="Package directory to render. Defaults to django_strawberry_framework/.",
    )
    _ = parser.add_argument(
        "--list-docstrings",
        nargs="*",
        type=Path,
        metavar="PATH",
        help=(
            "Print the first docstring line TREE.md renders for each module (every "
            "package .py incl. __init__.py by default, or the given files/directories) "
            "and flag first-line rule violations; no Django or database. Exit 1 on any "
            "violation."
        ),
    )
    _ = parser.add_argument(
        "--json",
        action="store_true",
        help="With --list-docstrings, emit the rows as JSON.",
    )
    _ = parser.add_argument(
        "--max-hunks",
        type=int,
        default=DEFAULT_MAX_HUNKS,
        help=(
            f"With --check, print at most this many diff hunks of a stale file "
            f"(default {DEFAULT_MAX_HUNKS}; 0 prints all)."
        ),
    )
    args = parser.parse_args(argv, namespace=Args())
    if args.json and args.list_docstrings is None:
        parser.error("--json requires --list-docstrings")
    if args.list_docstrings is not None and args.check:
        parser.error("--list-docstrings and --check are separate modes")
    if args.max_hunks < 0:
        parser.error("--max-hunks must be 0 or more")
    return args


def display_path(path: Path) -> str:
    """Return ``path`` relative to the repository root when it lives inside it."""
    try:
        return path.resolve().relative_to(REPO_ROOT).as_posix()
    except ValueError:
        return str(path)


@functools.cache
def python_docstring(path: Path) -> str:
    """Return the parsed module docstring for a Python source file."""
    try:
        module = ast.parse(path.read_text(encoding="utf-8"))
    except SyntaxError as error:
        raise ModuleDescriptionError(path, RULE_PARSES, f"cannot be parsed: {error}") from error

    docstring = ast.get_docstring(module)
    if not docstring:
        raise ModuleDescriptionError(path, RULE_PRESENT, "is missing a module docstring.")
    return docstring


def paragraphs_from_text(text: str) -> list[str]:
    """Collapse blank-line-separated prose paragraphs into single lines."""
    paragraphs: list[str] = []
    current: list[str] = []
    for raw_line in text.splitlines():
        line = raw_line.strip()
        if not line:
            if current:
                paragraphs.append(" ".join(current))
                current = []
            continue
        current.append(line)
    if current:
        paragraphs.append(" ".join(current))
    return paragraphs


def first_sentence_from_text(text: str, *, strip_markup: bool = False) -> str:
    """Return the first sentence from already-collapsed prose."""
    text = text.strip()
    if strip_markup:
        text = re.sub(r"\*\*(.*?)\*\*", r"\1", text)
        text = re.sub(r"``([^`]+)``", r"\1", text)
        text = re.sub(r"`([^`]+)`", r"\1", text)
    text = re.sub(r"\s+", " ", text)
    match = re.match(r"(.+?[.!?])(?:\s|$)", text)
    return match.group(1) if match else text


def python_docstring_paragraphs(path: Path) -> list[str]:
    """Return collapsed module-docstring paragraphs for a Python source file."""
    return paragraphs_from_text(python_docstring(path))


def first_line_violations(sentence: str) -> list[RuleViolation]:
    """Return every first-line rule ``sentence`` breaks, in reporting order.

    Accepts exactly what the render accepts: a line ending in ``.`` with no
    sentence terminator followed by whitespace before that final dot. The rules
    only split that one predicate into named causes.
    """
    violations: list[RuleViolation] = []
    if sentence.endswith(("!", "?")):
        violations.append(
            RuleViolation(
                RULE_NOT_BANG_OR_QUESTION,
                f"first docstring line must end with '.', not {sentence[-1]!r}; got {sentence!r}.",
            ),
        )
    elif not sentence.endswith("."):
        violations.append(
            RuleViolation(
                RULE_ENDS_WITH_PERIOD,
                f"first docstring line must end with '.'; got {sentence!r}. A summary "
                "wrapped onto a second line fails here: shorten it to one line.",
            ),
        )
    body = sentence[:-1] if sentence.endswith((".", "!", "?")) else sentence
    abbreviation_ends = {match.end() for match in ABBREVIATION_RE.finditer(body)}
    if abbreviation_ends:
        violations.append(
            RuleViolation(
                RULE_NO_EG_IE,
                f"first docstring line must not use 'e.g. ' or 'i.e. ' (the dot and "
                f"space read as a sentence break); spell it out in {sentence!r}.",
            ),
        )
    breaks = [
        match for match in SENTENCE_BREAK_RE.finditer(body) if match.end() not in abbreviation_ends
    ]
    if breaks:
        violations.append(
            RuleViolation(
                RULE_ONE_SENTENCE,
                f"first docstring line must be ONE sentence; found a second sentence "
                f"starting at offset {breaks[0].start()} of {sentence!r}. Move the trailing "
                "prose into the next paragraph.",
            ),
        )
    return violations


def assert_single_sentence(path: Path, sentence: str) -> None:
    """Raise unless ``sentence`` is exactly one period-terminated sentence.

    The tree comment is one aligned line, so a summary that runs into a second
    sentence either overflows the column or silently loses everything after the
    first clause. Enforced on the extracted line rather than on the raw
    docstring: later paragraphs are the file's detail prose and are free to be
    as long as they need.
    """
    violations = first_line_violations(sentence)
    if violations:
        raise ModuleDescriptionError(path, violations[0].rule, violations[0].detail)


def first_docstring_line(docstring: str) -> str:
    """Return the first non-empty physical line of a cleaned docstring, stripped."""
    return next((line.strip() for line in docstring.splitlines() if line.strip()), "")


def first_python_docstring_sentence(path: Path) -> str:
    """Return the first module-docstring line from a Python source file."""
    sentence = first_docstring_line(python_docstring(path))
    if not sentence:
        raise ModuleDescriptionError(path, RULE_PRESENT, "has an empty module docstring.")
    assert_single_sentence(path, sentence)
    return sentence


def first_line_report(path: Path) -> FirstLineReport:
    """Report the line TREE.md renders for ``path`` without raising on a violation."""
    is_folder_row = path.name == "__init__.py"
    try:
        sentence = first_docstring_line(python_docstring(path))
    except ModuleDescriptionError as error:
        return FirstLineReport(
            path,
            is_folder_row,
            None,
            (RuleViolation(error.rule, error.detail),),
        )
    if not sentence:
        return FirstLineReport(
            path,
            is_folder_row,
            None,
            (RuleViolation(RULE_PRESENT, "has an empty module docstring."),),
        )
    return FirstLineReport(path, is_folder_row, sentence, tuple(first_line_violations(sentence)))


def markdown_paragraphs(path: Path) -> list[str]:
    """Return collapsed prose paragraphs from markdown, ignoring headings and fences."""
    paragraphs: list[str] = []
    current: list[str] = []
    in_fence = False
    for raw_line in path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if line.startswith("```"):
            if current:
                paragraphs.append(" ".join(current))
                current = []
            in_fence = not in_fence
            continue
        if in_fence:
            continue
        if not line or line.startswith(("#", "<!--", "- ")):
            if current:
                paragraphs.append(" ".join(current))
                current = []
            continue
        current.append(line)
    if current:
        paragraphs.append(" ".join(current))
    return paragraphs


def is_description_exempt(path: Path) -> bool:
    """Return whether ``path`` is one of the documented description exemptions."""
    if path.name in DESCRIPTIONLESS_FILENAMES:
        return True
    try:
        parts = path.resolve().relative_to(REPO_ROOT).parts
    except ValueError:
        parts = path.parts
    return TEMPLATE_DIRNAME in parts


def first_non_python_sentence(path: Path) -> str:
    """Return the first sentence for a documented non-Python tree file.

    Non-Python leaves have no module docstring, so markdown prose is the only
    description source. Anything else rendered into the tree is undocumented by
    construction and fails here rather than emitting a blank comment.
    """
    if is_description_exempt(path):
        return ""
    if path.suffix != ".md":
        raise ModuleDescriptionError(
            path,
            RULE_DESCRIBABLE,
            "is rendered into the tree but cannot carry a description. Give it a "
            "module docstring, or add a documented exemption beside "
            "DESCRIPTIONLESS_FILENAMES.",
        )

    for paragraph in markdown_paragraphs(path):
        sentence = first_sentence_from_text(paragraph, strip_markup=True)
        assert_single_sentence(path, sentence)
        return sentence
    raise ModuleDescriptionError(path, RULE_PRESENT, "has no prose paragraph to describe it.")


def file_summary(path: Path) -> str:
    """Return the tree-comment summary for a file."""
    if path.suffix == ".py":
        return first_python_docstring_sentence(path)
    return first_non_python_sentence(path)


def prose_paragraphs(path: Path) -> list[str]:
    """Return prose paragraphs for files that contribute detail sections."""
    if path.suffix == ".py":
        return python_docstring_paragraphs(path)
    if path.suffix == ".md":
        return markdown_paragraphs(path)
    return []


def detail_paragraphs(path: Path) -> list[str]:
    """Return prose paragraphs after the summary sentence used by tree comments."""
    paragraphs = prose_paragraphs(path)
    if len(paragraphs) <= 1:
        return []
    return paragraphs[1:]


def command_summary(path: Path) -> str:
    """Return the role-section summary for one management command module."""
    summary = first_python_docstring_sentence(path)
    redundant_prefix = f"manage.py {path.stem} - "
    if summary.startswith(redundant_prefix):
        summary = summary.removeprefix(redundant_prefix)
    if summary:
        return f"{summary[0].upper()}{summary[1:]}"
    return summary


def management_command_files(app_dir: Path) -> list[Path]:
    """Return documented management command modules for one fakeshop app."""
    commands_dir = app_dir / "management" / "commands"
    if not commands_dir.is_dir():
        return []
    return [
        child
        for child in sorted_children(commands_dir)
        if child.is_file() and child.suffix == ".py"
    ]


def render_management_commands(app_dir: Path) -> list[str]:
    """Render management command summaries for one app role section."""
    command_files = management_command_files(app_dir)
    if not command_files:
        return []

    lines = ["Management commands:"]
    for command_file in command_files:
        lines.append(f"- `manage.py {command_file.stem}` - {command_summary(command_file)}")
    lines.append("")
    return lines


def folder_description(path: Path) -> str:
    """Return the folder description stored in ``path / "__init__.py"``.

    A rendered directory with no ``__init__.py`` has nowhere to state what it is,
    so it fails here instead of rendering an unlabelled row. Roots that are
    deliberately not packages pass an explicit ``root_description`` and never
    reach this function.
    """
    init_path = path / "__init__.py"
    if not is_tree_member(init_path):
        if is_description_exempt(path):
            return ""
        raise ModuleDescriptionError(
            path,
            RULE_DESCRIBABLE,
            "is rendered into the tree but has no __init__.py to describe it. Add one "
            "with a module docstring, pass an explicit root_description, or add a "
            "documented exemption beside DESCRIPTIONLESS_FILENAMES.",
        )
    return first_python_docstring_sentence(init_path)


def comment_line(
    prefix: str,
    label: str,
    description: str,
    *,
    align_comment: bool = True,
) -> str:
    """Render one tree line with an optional aligned description comment."""
    line = f"{prefix}{label}"
    if not description:
        return line
    if not align_comment:
        return f"{line}    # {description}"
    if len(line) >= COMMENT_COLUMN:
        return f"{line}  # {description}"
    return f"{line:<{COMMENT_COLUMN}}# {description}"


def file_entry(prefix: str, path: Path, *, label: str | None = None) -> str:
    """Render one file entry for a tree."""
    return comment_line(
        prefix,
        label or path.name,
        file_summary(path),
    )


def directory_entry(
    prefix: str,
    path: Path,
    *,
    label: str | None = None,
    description: str | None = None,
) -> str:
    """Render one directory entry for a tree."""
    summary = folder_description(path) if description is None else description
    return comment_line(
        prefix,
        label or f"{path.name}/",
        summary,
        align_comment=False,
    )


def tree_position(prefix: str, index: int, count: int) -> TreePosition:
    """Return connector prefixes for a child at ``index`` of ``count``."""
    is_last = index == count - 1
    connector = TREE_LAST if is_last else TREE_BRANCH
    child_indent = TREE_SPACE if is_last else TREE_PIPE
    return TreePosition(
        line_prefix=f"{prefix}{connector}",
        child_prefix=f"{prefix}{child_indent}",
    )


def iter_tree_positions(items: Sequence[T], prefix: str = "") -> Iterator[tuple[T, TreePosition]]:
    """Pair items with the connector state they need inside a tree."""
    count = len(items)
    for index, item in enumerate(items):
        yield item, tree_position(prefix, index, count)


def sorted_children(
    path: Path,
    *,
    ignored_dirnames: frozenset[str] = NO_EXTRA_IGNORED_DIRNAMES,
) -> list[Path]:
    """Return the rendered child paths of ``path`` in deterministic tree order.

    Only ``is_tree_member`` children qualify, so an untracked or ignored file,
    and any dotfile, never reaches a tree row or its description extractor.
    """
    excluded_dirnames = IGNORED_TREE_DIRNAMES | ignored_dirnames
    children = [
        child
        for child in path.iterdir()
        if is_tree_member(child)
        and (
            (child.is_dir() and child.name not in excluded_dirnames)
            or (child.is_file() and child.name not in IGNORED_TREE_FILENAMES)
        )
        and child.suffix != ".pyc"
    ]
    files = sorted((child for child in children if child.is_file()), key=lambda child: child.name)
    dirs = sorted((child for child in children if child.is_dir()), key=lambda child: child.name)
    return files + dirs


def render_children(
    path: Path,
    prefix: str = "",
    *,
    ignored_dirnames: frozenset[str] = NO_EXTRA_IGNORED_DIRNAMES,
) -> list[str]:
    """Render children under ``path`` using tree connector glyphs."""
    lines: list[str] = []
    children = sorted_children(path, ignored_dirnames=ignored_dirnames)
    for child, position in iter_tree_positions(children, prefix):
        if child.is_dir():
            lines.append(
                directory_entry(
                    position.line_prefix,
                    child,
                ),
            )
            lines.extend(
                render_children(
                    child,
                    position.child_prefix,
                    ignored_dirnames=ignored_dirnames,
                ),
            )
        else:
            lines.append(
                file_entry(
                    position.line_prefix,
                    child,
                ),
            )
    return lines


def render_tree(
    root_dir: Path,
    *,
    root_label: str | None = None,
    root_description: str | None = None,
) -> list[str]:
    """Render one filesystem tree from docstrings and folder descriptions."""
    root_dir = root_dir.resolve()
    if not root_dir.is_dir():
        raise TreeRenderError(f"Tree root does not exist: {root_dir}")

    label = root_label or f"{root_dir.name}/"
    description = folder_description(root_dir) if root_description is None else root_description
    tree_lines = [
        directory_entry(
            "",
            root_dir,
            label=label,
            description=description,
        ),
    ]
    tree_lines.extend(render_children(root_dir))
    return tree_lines


def fenced_tree(source: str, tree_lines: list[str]) -> list[str]:
    """Render one source label plus fenced tree block."""
    return [
        "",
        f"Source: `{source}`",
        "",
        "```text",
        *tree_lines,
        "```",
        "",
    ]


def render_layout_disclosure() -> list[str]:
    """Return the paragraph naming every node the current trees leave out.

    The rendered trees are a logical source layout, not a literal ``ls -R``: the
    exclusions are the module-level ``IGNORED_TREE_*`` sets, so the sentence is
    built from them and cannot drift from what the walker actually skips.
    """
    filenames = ", ".join(f"`{name}`" for name in sorted(IGNORED_TREE_FILENAMES))
    dirnames = ", ".join(f"`{name}/`" for name in sorted(IGNORED_TREE_DIRNAMES))
    return [
        "",
        (
            "A logical source layout rather than a literal directory listing: every "
            f"{filenames} file (including the package root's, which owns the public "
            f"exports) and every {dirnames} directory are omitted from the trees below, "
            "and each rendered directory is summarized from its own `__init__.py` "
            "docstring."
        ),
    ]


def render_package_tree(package_dir: Path) -> list[str]:
    """Render the current package tree as markdown lines."""
    package_dir = package_dir.resolve()
    return [
        *render_layout_disclosure(),
        *fenced_tree(
            f"{package_dir.relative_to(REPO_ROOT)}/",
            render_tree(package_dir),
        ),
    ]


# ---------------------------------------------------------------------------
# Target layouts (current filesystem merged with planned WIP/TODO card paths)
# ---------------------------------------------------------------------------

PACKAGE_ROOT_PREFIX = "django_strawberry_framework/"
TEST_ROOT_PREFIXES = ("tests/", "examples/fakeshop/test_query/", "examples/fakeshop/tests/")
APP_TESTS_ROOT_RE = re.compile(r"^examples/fakeshop/apps/[^/]+/tests/")
TEST_ROOT_DESCRIPTIONS = {
    "examples/fakeshop/tests/": (
        "Project/config-level fakeshop tests that belong to no single app and do not use "
        "live /graphql HTTP."
    ),
    "examples/fakeshop/test_query/": (
        "Live GraphQL HTTP tests for fakeshop's consumer-visible API."
    ),
}
PLANNED_PATH_DESCRIPTIONS = {
    "tests/aggregates/": "Mirrored package tests for the aggregates subsystem.",
    "tests/fieldset/": "Mirrored package tests for the fieldset subsystem.",
    "django_strawberry_framework/aggregates/": (
        "Declarative AggregateSet output types with related, permissioned, "
        "selection-aware sync/async statistics."
    ),
    "django_strawberry_framework/fieldset/": (
        "FieldSet computed fields, resolver overrides, field permissions, and "
        "optimizer dependencies."
    ),
    "django_strawberry_framework/permissions/": (
        "Cascade-permission package migration plus opt-in node-sentinel redaction "
        "(``Meta.redaction_mode``)."
    ),
}
TARGET_PATH_REPLACEMENTS = {
    "django_strawberry_framework/permissions/": ("django_strawberry_framework/permissions.py",),
}


@dataclass(frozen=True)
class PlannedPath:
    """One planned repository path owned by a WIP/TODO kanban card."""

    path: str
    is_directory: bool
    card_id: str
    card_title: str

    @property
    def description(self) -> str:
        """Return the tree-comment annotation for this planned entry.

        Curated and title-derived summaries pass the same one-sentence contract a
        docstring-derived summary does: a card title arrives without terminal
        punctuation, so it is normalized before the check rather than copied raw.
        """
        summary = PLANNED_PATH_DESCRIPTIONS.get(self.path)
        if summary is None:
            summary = self.card_title.strip()
            if not summary.endswith("."):
                summary = f"{summary}."
        assert_single_sentence(Path(self.path), summary)
        return f"planned by {self.card_id} - {summary}"


@dataclass
class TargetNode:
    """One entry of a merged current+planned tree."""

    name: str
    is_dir: bool
    description: str
    children: dict[str, TargetNode] = field(default_factory=dict)


class _PlannedCardStatus(Protocol):
    """The ``Status`` attribute ``_planned_paths_from_rows`` reads."""

    @property
    def key(self) -> str: ...


class _PlannedCard(Protocol):
    """The ``Card`` attributes ``_planned_paths_from_rows`` reads."""

    @property
    def status(self) -> _PlannedCardStatus: ...

    @property
    def number(self) -> int: ...

    @property
    def card_id(self) -> str: ...

    @property
    def title(self) -> str: ...


class _PlannedCards(Protocol):
    """A ``TrackedPath.cards`` related manager, reduced to ``all()``."""

    def all(self) -> Iterable[_PlannedCard]: ...


class _PlannedRow(Protocol):
    """The ``TrackedPath`` attributes ``_planned_paths_from_rows`` reads."""

    @property
    def path(self) -> str: ...

    @property
    def is_directory(self) -> bool: ...

    @property
    def cards(self) -> _PlannedCards: ...


def fetch_planned_paths() -> list[PlannedPath]:
    """Return planned TrackedPath rows linked from WIP/TODO kanban cards.

    Backlog cards and DONE-card historical paths never qualify: only
    non-``current`` rows with at least one ``wip``/``todo`` card link are
    planned, and the lowest-numbered linking card owns the annotation.
    """
    configure_django()
    from apps.kanban.models import TrackedPath

    queryset = (
        TrackedPath.objects.exclude(state="current")
        .filter(cards__status__key__in=("wip", "todo"))
        .distinct()
        .order_by("path")
        .prefetch_related(
            "cards__status",
            "cards__target_version__milestone",
        )
    )
    # The primary query and its prefetches are separate statements. Materializing
    # both inside one transaction reads them from one SQLite snapshot, so a
    # concurrent board writer cannot move a card between the two reads and leave a
    # row with no qualifying owner (``_planned_paths_from_rows`` takes ``min``).
    with transaction.atomic():
        rows = list(queryset)
    # Every row meets ``_PlannedRow`` at runtime, but the checker cannot see it: the stubs
    # type ``path`` / ``is_directory`` as field descriptors, which do not match a protocol
    # property, and ``TrackedPath`` declares no annotation for its reverse ``cards``.
    return _planned_paths_from_rows(cast("list[_PlannedRow]", rows))


def _planned_paths_from_rows(rows: Iterable[_PlannedRow]) -> list[PlannedPath]:
    """Build planned entries from TrackedPath rows, skipping paths already rendered.

    A row whose path is already in the tree population (``is_tree_member``) has
    effectively shipped - only its card status lags - so it must not be
    annotated as a planned entry. An untracked file at that path has not
    shipped: the clean checkout CI renders from does not carry it. The
    lowest-numbered ``wip``/``todo`` card owns each surviving entry.
    """
    planned: list[PlannedPath] = []
    for row in rows:
        if is_tree_member(REPO_ROOT / row.path):
            continue
        owner = min(
            (card for card in row.cards.all() if card.status.key in ("wip", "todo")),
            key=lambda card: card.number,
        )
        planned.append(
            PlannedPath(
                path=row.path,
                is_directory=row.is_directory,
                card_id=owner.card_id,
                card_title=owner.title,
            ),
        )
    return planned


def planned_path_root(path: str) -> str | None:
    """Return the package/test root that owns a planned path, or ``None``."""
    if path.startswith(PACKAGE_ROOT_PREFIX):
        return PACKAGE_ROOT_PREFIX
    for root in TEST_ROOT_PREFIXES:
        if path.startswith(root):
            return root
    match = APP_TESTS_ROOT_RE.match(path)
    return match.group(0) if match else None


def filesystem_target_node(path: Path, *, label: str, description: str) -> TargetNode:
    """Build the merged-tree node structure for one on-disk directory."""
    node = TargetNode(name=label, is_dir=True, description=description)
    for child in sorted_children(path):
        if child.is_dir():
            node.children[f"{child.name}/"] = filesystem_target_node(
                child,
                label=f"{child.name}/",
                description=folder_description(child),
            )
        else:
            node.children[child.name] = TargetNode(
                name=child.name,
                is_dir=False,
                description=file_summary(child),
            )
    return node


def insert_planned_path(root_node: TargetNode, root_prefix: str, planned: PlannedPath) -> None:
    """Graft one planned path into a filesystem-backed target tree.

    Intermediate directories that do not exist yet inherit the planned
    annotation; segments that already exist on disk keep their docstring
    description.
    """
    segments = planned.path.removeprefix(root_prefix).rstrip("/").split("/")
    node = root_node
    for index, segment in enumerate(segments):
        is_dir = planned.is_directory or index < len(segments) - 1
        name = f"{segment}/" if is_dir else segment
        child = node.children.get(name)
        if child is None:
            child = TargetNode(name=name, is_dir=is_dir, description=planned.description)
            node.children[name] = child
        node = child


def remove_target_replacements(
    root_node: TargetNode,
    root_prefix: str,
    planned: PlannedPath,
) -> None:
    """Remove current paths explicitly superseded by one planned target path."""
    for replaced_path in TARGET_PATH_REPLACEMENTS.get(planned.path, ()):
        segments = replaced_path.removeprefix(root_prefix).rstrip("/").split("/")
        node = root_node
        for segment in segments[:-1]:
            child = node.children.get(f"{segment}/")
            if child is None:
                break
            node = child
        else:
            _ = node.children.pop(segments[-1], None)


def render_target_children(node: TargetNode, prefix: str = "") -> list[str]:
    """Render merged-tree children using the same connector glyphs as render_children."""
    files = sorted(
        (child for child in node.children.values() if not child.is_dir),
        key=lambda child: child.name,
    )
    dirs = sorted(
        (child for child in node.children.values() if child.is_dir),
        key=lambda child: child.name,
    )
    lines: list[str] = []
    for child, position in iter_tree_positions(files + dirs, prefix):
        lines.append(
            comment_line(
                position.line_prefix,
                child.name,
                child.description,
                align_comment=not child.is_dir,
            ),
        )
        if child.is_dir:
            lines.extend(render_target_children(child, position.child_prefix))
    return lines


def render_target_tree(
    root_dir: Path,
    root_prefix: str,
    planned_paths: Sequence[PlannedPath],
    *,
    root_description: str | None = None,
) -> list[str]:
    """Render one merged current+planned tree rooted at ``root_prefix``."""
    root_dir = root_dir.resolve()
    if not root_dir.is_dir():
        raise TreeRenderError(f"Tree root does not exist: {root_dir}")

    description = folder_description(root_dir) if root_description is None else root_description
    root_node = filesystem_target_node(root_dir, label=root_prefix, description=description)
    for planned in planned_paths:
        remove_target_replacements(root_node, root_prefix, planned)
        insert_planned_path(root_node, root_prefix, planned)
    return [
        comment_line("", root_node.name, root_node.description, align_comment=False),
        *render_target_children(root_node),
    ]


def render_target_package_layout(
    package_dir: Path,
    planned_paths: Sequence[PlannedPath],
) -> list[str]:
    """Render the target package layout section (current tree + planned paths)."""
    package_planned = [
        planned
        for planned in planned_paths
        if planned_path_root(planned.path) == PACKAGE_ROOT_PREFIX
    ]
    return [
        "## django_strawberry_framework (target package layout)",
        "",
        (
            "The current package tree merged with every not-yet-existing path linked from "
            "a WIP/TODO card. Planned paths are `TrackedPath` rows in the board database "
            "(`examples/fakeshop/db.sqlite3`), which is the canonical source; "
            "[`KANBAN.md`][kanban] is another rendering of the same rows, so a correction "
            "belongs in the database, not in either document. Each planned entry names the "
            "card that introduces it; backlog cards and DONE-card historical paths are "
            "ignored."
        ),
        *fenced_tree(
            f"{PACKAGE_ROOT_PREFIX} (+ planned card paths)",
            render_target_tree(package_dir.resolve(), PACKAGE_ROOT_PREFIX, package_planned),
        ),
    ]


def render_target_test_shape(planned_paths: Sequence[PlannedPath]) -> list[str]:
    """Render the target test shape section for test roots with planned paths."""
    planned_by_root: dict[str, list[PlannedPath]] = {}
    for planned in planned_paths:
        root = planned_path_root(planned.path)
        if root and root != PACKAGE_ROOT_PREFIX:
            planned_by_root.setdefault(root, []).append(planned)

    lines = [
        "",
        "### Target test shape",
        "",
        (
            "The current test trees merged with the not-yet-existing test paths linked "
            "from WIP/TODO cards, annotated the same way as the target package layout. "
            "Test roots without planned additions match their current trees above."
        ),
    ]
    for root in sorted(planned_by_root):
        lines.extend(
            fenced_tree(
                f"{root} (+ planned card paths)",
                render_target_tree(
                    REPO_ROOT / root,
                    root,
                    planned_by_root[root],
                    root_description=TEST_ROOT_DESCRIPTIONS.get(root),
                ),
            ),
        )
    return lines


def render_app_test_tree(apps_dir: Path) -> list[str]:
    """Render every fakeshop per-app ``tests/`` package under one parent tree."""
    apps_dir = apps_dir.resolve()
    if not apps_dir.is_dir():
        raise TreeRenderError(f"Fakeshop apps directory does not exist: {apps_dir}")

    app_dirs = sorted(
        path
        for path in apps_dir.iterdir()
        if is_tree_member(path) and (path / "tests").is_dir() and is_tree_member(path / "tests")
    )
    root_lines = [
        directory_entry(
            "",
            apps_dir,
            label="examples/fakeshop/apps/",
            description="Per-Django-app, non-live tests that stay beside the app they protect.",
        ),
    ]
    for app_dir, position in iter_tree_positions(app_dirs):
        root_lines.append(directory_entry(position.line_prefix, app_dir, description=""))

        tests_dir = app_dir / "tests"
        root_lines.append(
            directory_entry(
                f"{position.child_prefix}{TREE_LAST}",
                tests_dir,
            ),
        )
        root_lines.extend(render_children(tests_dir, f"{position.child_prefix}{TREE_SPACE}"))
    return fenced_tree("examples/fakeshop/apps/*/tests/", root_lines)


def render_test_layout(planned_paths: Sequence[PlannedPath]) -> list[str]:
    """Render the generated test layout section."""
    examples_tests = REPO_ROOT / "examples" / "fakeshop" / "tests"
    examples_query_tests = REPO_ROOT / "examples" / "fakeshop" / "test_query"
    return [
        "",
        *TEST_LAYOUT_INTRO,
        *fenced_tree(
            "tests/",
            render_tree(REPO_ROOT / "tests"),
        ),
        *render_app_test_tree(REPO_ROOT / "examples" / "fakeshop" / "apps"),
        *fenced_tree(
            "examples/fakeshop/tests/",
            render_tree(
                examples_tests,
                root_label="examples/fakeshop/tests/",
                root_description=TEST_ROOT_DESCRIPTIONS["examples/fakeshop/tests/"],
            ),
        ),
        *fenced_tree(
            "examples/fakeshop/test_query/",
            render_tree(
                examples_query_tests,
                root_label="examples/fakeshop/test_query/",
                root_description=TEST_ROOT_DESCRIPTIONS["examples/fakeshop/test_query/"],
            ),
        ),
        *render_target_test_shape(planned_paths),
    ]


def render_fakeshop_project_tree(project_dir: Path) -> list[str]:
    """Render the high-level fakeshop project shape."""
    project_dir = project_dir.resolve()
    if not project_dir.is_dir():
        raise TreeRenderError(f"Fakeshop project directory does not exist: {project_dir}")

    config_dir = project_dir / "config"
    apps_dir = project_dir / "apps"
    root_files = [
        child
        for child in sorted_children(project_dir)
        if child.is_file() and child.suffix == ".py"
    ]
    tree_lines = [
        directory_entry(
            "",
            project_dir,
            label="examples/fakeshop/",
            description=first_non_python_sentence(project_dir / "README.md"),
        ),
    ]
    tree_lines.extend(file_entry(TREE_BRANCH, root_file) for root_file in root_files)
    tree_lines.extend(
        [
            directory_entry(
                TREE_BRANCH,
                config_dir,
            ),
            *render_children(config_dir, TREE_PIPE),
            directory_entry(
                TREE_LAST,
                apps_dir,
            ),
        ],
    )

    app_entries = fakeshop_app_names(apps_dir)
    for entry, position in iter_tree_positions(app_entries, TREE_SPACE):
        tree_lines.append(
            directory_entry(
                position.line_prefix,
                apps_dir / entry,
            ),
        )
        tree_lines.extend(
            render_children(
                apps_dir / entry,
                position.child_prefix,
                ignored_dirnames=frozenset({"tests"}),
            ),
        )

    return tree_lines


def render_fakeshop_app_details(project_dir: Path) -> list[str]:
    """Render app responsibility paragraphs from app package docstrings."""
    apps_dir = project_dir / "apps"
    lines = ["### App roles", ""]
    for paragraph in detail_paragraphs(apps_dir / "__init__.py"):
        lines.extend([paragraph, ""])

    for app_name in fakeshop_app_names(apps_dir):
        paragraphs = detail_paragraphs(apps_dir / app_name / "__init__.py")
        if not paragraphs:
            continue
        lines.extend([f"`apps.{app_name}/`", ""])
        for paragraph in paragraphs:
            lines.extend([paragraph, ""])
        lines.extend(render_management_commands(apps_dir / app_name))
    return lines


def render_fakeshop_project() -> list[str]:
    """Render the fakeshop example-project section."""
    project_dir = REPO_ROOT / "examples" / "fakeshop"
    return [
        "",
        "## Fakeshop example project",
        "",
        "### Project tree",
        *fenced_tree(
            "examples/fakeshop/",
            render_fakeshop_project_tree(project_dir),
        ),
        *render_fakeshop_app_details(project_dir),
    ]


def render_generated_tail(package_dir: Path) -> list[str]:
    """Render every section owned by this script after the package delimiter."""
    planned_paths = fetch_planned_paths()
    return [
        *render_package_tree(package_dir),
        *render_target_package_layout(package_dir, planned_paths),
        *render_test_layout(planned_paths),
        *render_fakeshop_project(),
        LINK_DEFINITIONS,
    ]


def render_tree_doc(md_path: Path, package_dir: Path) -> str:
    """Return a full ``docs/TREE.md`` document with a regenerated dynamic tail."""
    current = md_path.read_text(encoding="utf-8")
    marker_index = current.find(DELIMITER)
    if marker_index == -1:
        raise TreeRenderError(f"{md_path} is missing delimiter line: {DELIMITER}")

    marker_end = marker_index + len(DELIMITER)
    if marker_end < len(current) and current[marker_end] not in {"\n", "\r"}:
        raise TreeRenderError(f"{md_path} delimiter must be on its own line: {DELIMITER}")

    line_end = current.find("\n", marker_end)
    preserved = f"{current[:marker_end]}\n" if line_end == -1 else current[: line_end + 1]
    generated = "\n".join(render_generated_tail(package_dir)).rstrip()
    return f"{preserved}{generated}\n"


# ---------------------------------------------------------------------------
# --list-docstrings (no Django, no database)
# ---------------------------------------------------------------------------


def docstring_module_paths(targets: Sequence[Path], package_dir: Path) -> list[Path]:
    """Return the ``.py`` modules ``--list-docstrings`` reports, deduplicated and sorted.

    No targets means every package module the render walks, ``__init__.py``
    included (its first line is the folder row): the tracked population of
    ``is_tree_member``, minus dotted paths and the directories the tree walker
    skips. A named directory expands to every ``.py`` file on disk under it minus
    those same directories, and a named file must be a ``.py`` module, so an
    untracked module can be checked by naming it.
    """
    if not targets:
        package_dir = package_dir.resolve()
        return sorted(
            (
                module
                for module in package_dir.rglob("*.py")
                if not any(
                    part.startswith(".") or part in IGNORED_TREE_DIRNAMES
                    for part in module.relative_to(package_dir).parts
                )
                and is_tree_member(module)
            ),
            key=display_path,
        )
    modules: set[Path] = set()
    for target in targets:
        resolved = target.resolve()
        if resolved.is_file():
            if resolved.suffix != ".py":
                raise TreeRenderError(f"{target} is not a Python module.")
            modules.add(resolved)
        elif resolved.is_dir():
            modules.update(
                module
                for module in resolved.rglob("*.py")
                if not IGNORED_TREE_DIRNAMES.intersection(module.relative_to(resolved).parts)
            )
        else:
            raise TreeRenderError(f"{target} does not exist.")
    return sorted(modules, key=display_path)


def format_first_line_reports(reports: Sequence[FirstLineReport]) -> list[str]:
    """Render ``--list-docstrings`` text rows: one line per module, reasons indented."""
    lines: list[str] = []
    for report in reports:
        row = " (folder row)" if report.is_folder_row else ""
        status = "FAIL" if report.violations else "ok"
        text = "<no first line>" if report.line is None else report.line
        lines.append(f"{status:<4}  {display_path(report.path)}{row}: {text}")
        lines.extend(
            f"      [{violation.rule}] {violation.detail}" for violation in report.violations
        )
    return lines


def list_docstrings(targets: Sequence[Path], package_dir: Path, *, as_json: bool) -> int:
    """Print every module's rendered first line; ``1`` when any breaks the rule."""
    reports = [first_line_report(path) for path in docstring_module_paths(targets, package_dir)]
    failing = sum(1 for report in reports if report.violations)
    if as_json:
        payload = {
            "modules": [report.as_dict() for report in reports],
            "total": len(reports),
            "failing": failing,
        }
        print(json.dumps(payload, indent=2, ensure_ascii=False))
    else:
        for line in format_first_line_reports(reports):
            print(line)
        print(f"{len(reports)} modules, {failing} breaking the first-line rule.", file=sys.stderr)
    return 1 if failing else 0


# ---------------------------------------------------------------------------
# Stale --check report
# ---------------------------------------------------------------------------

TREE_ROW_PREFIXES = (
    TREE_BRANCH,
    TREE_LAST,
    TREE_PIPE,
    TREE_SPACE,
)


def tree_row_paths(lines: Sequence[str]) -> dict[int, str]:
    """Map each fenced tree row in ``lines`` to the repository path it renders.

    Reconstructed from the text alone (root label plus one four-column prefix
    per depth), so the on-disk file and the fresh render are read the same way
    and a row that exists on only one side is still named.
    """
    paths: dict[int, str] = {}
    stack: list[str] = []
    in_tree = False
    for index, line in enumerate(lines):
        if line == "```text":
            in_tree, stack = True, []
            continue
        if not in_tree:
            continue
        if line == "```":
            in_tree = False
            continue
        rest, depth = line, 0
        while rest.startswith(TREE_ROW_PREFIXES):
            rest, depth = rest[len(TREE_BRANCH) :], depth + 1
        label = rest.split(maxsplit=1)[0] if rest.strip() else ""
        if not label:
            continue
        stack = [*stack[:depth], label]
        paths[index] = "".join(stack)
    return paths


def stale_report(
    md_path: Path,
    existing: str,
    rendered: str,
    *,
    max_hunks: int,
) -> list[str]:
    """Name every tree row that differs and return a bounded unified diff of the file."""
    old_lines = existing.splitlines()
    new_lines = rendered.splitlines()
    old_paths = tree_row_paths(old_lines)
    new_paths = tree_row_paths(new_lines)
    changed: set[str] = set()
    matcher = difflib.SequenceMatcher(None, old_lines, new_lines, autojunk=False)
    for tag, old_start, old_end, new_start, new_end in matcher.get_opcodes():
        if tag == "equal":
            continue
        changed.update(old_paths[i] for i in range(old_start, old_end) if i in old_paths)
        changed.update(new_paths[j] for j in range(new_start, new_end) if j in new_paths)

    if changed:
        report = [f"Tree rows that differ ({len(changed)}):"]
        report.extend(f"  {path}" for path in sorted(changed))
    else:
        report = ["No tree row differs; the difference is in the generated prose."]

    diff = list(
        difflib.unified_diff(
            old_lines,
            new_lines,
            fromfile=f"{display_path(md_path)} (on disk)",
            tofile=f"{display_path(md_path)} (rendered)",
            lineterm="",
        ),
    )
    hunk_starts = [index for index, line in enumerate(diff) if line.startswith("@@")]
    if max_hunks and len(hunk_starts) > max_hunks:
        omitted = len(hunk_starts) - max_hunks
        diff = [
            *diff[: hunk_starts[max_hunks]],
            f"... {omitted} more hunk(s) omitted; --max-hunks 0 prints all.",
        ]
    return [*report, *diff]


def check_rendered(md_path: Path, rendered: str, *, max_hunks: int) -> int:
    """Compare ``md_path`` with ``rendered``; on stale, also print the report."""
    existing = md_path.read_text(encoding="utf-8") if md_path.is_file() else ""
    status = check_freshness(md_path, rendered, script="scripts/build_tree_md.py")
    if status:
        for line in stale_report(md_path, existing, rendered, max_hunks=max_hunks):
            print(line, file=sys.stderr)
    return status


def main(argv: Sequence[str] | None = None) -> int:
    """CLI entry point."""
    args = parse_args(argv)
    try:
        if args.list_docstrings is not None:
            return list_docstrings(args.list_docstrings, args.package_dir, as_json=args.json)
        rendered = render_tree_doc(args.md, args.package_dir)
    except ModuleDescriptionError as error:
        print(
            f"{display_path(args.md)} cannot render: module description rule broken in "
            f"{error}\nRun scripts/build_tree_md.py --list-docstrings <path> to list first "
            "lines.",
            file=sys.stderr,
        )
        return 1
    except TreeRenderError as error:
        print(error, file=sys.stderr)
        return 2
    if args.check:
        return check_rendered(args.md, rendered, max_hunks=args.max_hunks)

    _ = args.md.write_text(rendered, encoding="utf-8")
    print(f"Wrote {args.md}")
    return 0


if __name__ == "__main__":
    cli_exit(main)

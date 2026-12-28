"""Resolve every ``path::Symbol`` source reference against the tree it names.

AGENTS.md's source-refs rule requires source refs in code comments, docstrings and
standing docs to be symbol paths (``path::QualifiedName``) rather than line numbers,
and requires a rename to grep-sweep ``::OldName`` in the same change. Nothing enforced
the second half: a citation whose symbol was renamed or deleted stayed a plausible
sentence, and the rot was only ever found by hand during a spec reconciliation.

This gate resolves both halves. For every ``<path>.py::<Symbol>`` reference it
locates the file, parses it, and asserts the symbol is actually defined (or
imported, so re-export citations such as ``__init__.py::SomeName`` resolve).

``--substrings`` also checks the rule's pinpoints:
``path::Symbol #"unique substring"`` (the text must occur inside the symbol's
source span) and ``path #"substring"`` (anywhere in the file). A reflow or a reword
of the cited line kills a pinpoint with no edit to the citer. A pinpoint that
occurs more than once is a warning, not a failure. The pre-commit hook and CI pass
the flag.

What resolves: a name bound at module or class scope (``def``, ``class``,
assignment, import), bare or qualified by its enclosing classes, including one
bound inside a compound statement's block (``if``, ``try`` / ``except``, ``with``,
``for``, ``while``, ``match``), since a block opens no scope. Inside a function
body only nested ``def`` / ``class`` names are recorded, in any block (a closure
such as a resolver factory's inner function is a real citable callable); a
function-local variable is not a citable symbol. A
dunder (``Class.__init_subclass__``, ``__all__``) is one symbol and is resolved
like any other name; only a trailing ``_`` or ``.`` on a non-dunder names a
family of symbols by prefix and is skipped.

A ``spec-NNN Decision N`` citation (also ``spec-NNN-<stem>``, ``Decisions`` and a
comma before ``Decision``)
resolves when the spec numbered ``NNN`` (``docs/spec-NNN-*.md`` or
``docs/SPECS/spec-NNN-*.md``, rationale companions excluded) carries a heading
``Decision N`` at any level (``### Decision 8 ...``, ``### Decision 8: ...``,
``## [Decision 7a ...][ref]``). Only the numeral right after ``Decision`` is
checked: the second half of ``Decision 4 / Decision 5`` or ``Decisions 3 and 4``
is not.

A citation wrapped across two lines is joined and checked at the line it starts on.
A break may fall after ``path.py::``, before ``::Symbol``, after a ``/`` inside a
``path.py::Symbol`` or a pinpoint's path, between a pinpoint's head and its ``#"``,
and around ``Decision``; the continuation line may open with indentation, a ``#``
comment marker and code-span backticks. A split inside a name, or after a ``.``
inside a symbol (indistinguishable from a sentence's closing period), is not
joined.

A citation spelled so that no resolver can parse it is a finding on every run, in
every corpus and whatever it cites (``MALFORMED_FORMS``): a ``path #"text`` pinpoint
whose quote does not close on its line was wrapped across a line break, and would
otherwise read as no citation at all; a file path split after a ``/`` whose
continuation is no joinable citation is a bare path the gate cannot check and no
search for the whole path finds. Reflowing the citing text is the fix.

In every gated source (first-party ``.py``, ``KANBAN.md`` and the spec corpus) a
``#"text"`` pinpoint opening a word (after a blank, a ``(`` or a line start) with
its quote closed on its line must follow a head the gate reads: a ``path`` or
``path::Symbol`` the source-refs rule names. Any other head (``spec-NNN``, a
``Decision N`` or section label, a symbol with no path, a code span the gate does
not read, prose) leaves the quote unchecked, so its rot is silent; the gate reports
it as ``unread-head``. Restate it with the cited file's path (a spec by its file
name, ``spec-NNN-<topic>-<release>.md #"..."``), or drop the quote. A quote of the
citing file's own text is never unique (the citer holds it too): it stays a plain
quote beside the section link.

In ``KANBAN.md`` and the spec corpus a code span closed before the ``#"`` is a
head the gate reads (``CODE_SPAN_SUBSTRING_RE``): `` `path` #"text" `` (one or two
backticks, the span opening right at the path), a reference link
`` [`path`][ref] #"text" ``, and either followed by a `` `::Symbol` `` span (flush,
after blanks or on the next line), the quote resolved like any ``path #"..."``
pinpoint. The same head's `` `::Symbol` `` span with no pinpoint after it is a
``path::Symbol`` citation in two spans (`` [`path.py`][ref] `::Symbol` ``,
``CODE_SPAN_SYMBOL_RE``), resolved like one. A span opening before the path
(`` `upstream permissions.py` ``, `` [`::Symbol`][ref] ``) names no path: its
pinpoint is an ``unread-head``. In first-party ``.py`` no code-span head is
read. A quote a read head opens and leaves open at its line end is a
``wrapped-pinpoint`` finding.

In every gated source a code span opening with its ``::``, or with an ellipsis and
``::`` (`` `::Symbol` ``, the same with ``()``, in a reference link or not;
``PATHLESS_SYMBOL_RE``), leaves its file to the reader, so the symbol is
never checked and ``--cited-by`` never finds it: it fails as ``pathless-symbol``
unless it is the symbol half of a citation the gate reads (a ``.py`` path ending
the line above it, an absolute one included and then skipped like an upstream
path; or on the board and in specs the ``.py`` code-span head before it, an
upstream path included; an absolute-path code span on the span's own line is no
read head). Restate it as `` `path::Symbol` `` (in a link
`` [`path::Symbol`][ref] ``, or on the board and in specs
`` [`path.py`][ref] `::Symbol` ``). A span quoted inside a longer one (a
double-backtick example) and a span that names no symbol (``::integer[]``, a bare
``::``) are not refused; a cast naming one bare type is refused alone
(`` `::text` ``) and passes with its operand (`` `%s::jsonb` ``);
``path::QualifiedName`` names the form and is no citation. A span with a head the
gate cannot read as a ``.py`` path (``Class::test_x``, ``pkg.module::Symbol``) is
neither refused nor checked, and of ``path.py::Class::method`` only ``Class`` is
checked: write ``path.py::Class.method``.

Two corpora, deliberately different strictness:

* **First-party ``.py`` sources** (every tracked ``.py``: the trees ``SOURCE_TREES``
  names and the modules outside them, ``LOOSE_SOURCES``) are fail-closed: an unresolvable *file* (or spec
  number) is a violation too, because a bare upstream basename is exactly the
  ambiguity the source-refs rule exists to remove -- cite
  ``django_graphene_filters/connection_field.py::x``, not ``connection_field.py::x``.
* **``KANBAN.md`` and the spec corpus** (the in-flight ``docs/spec-*.md`` and every
  ``docs/SPECS/**/*.md``, ``appx/`` companions included) fail only on real rot -- a
  cited file that exists whose symbol does not. TODO cards and planned specs
  legitimately cite files that are not written yet, and parity notes cite upstream
  trees that are not vendored here, so an unresolvable file carries no signal there.
  Every spec describes the code as it is now, so a spec citing a symbol its file no
  longer defines is rot like any other, as is a ``Decision N`` its spec does not
  carry. ``docs/SPECS/NEXT.md`` is the spec-authoring process doc, not a spec: its
  ``e.g.`` citations illustrate the citation form over symbols that need not exist,
  so it is the one file under ``docs/SPECS/`` left out.

A citation inside an absolute path (``~/projects/...`` or ``/Users/...``) names a
file in a checkout outside this repo and is skipped like an upstream prefix.

The rest of ``docs/`` is out of the gate: per-cycle artifacts close with their cycle,
and standing docs are reconciled by hand. ``--cited-by`` reads the standing ``docs/``
markdown anyway, marked ungated, because a rename or a reword strands those citers
too.

The whole corpus is swept on every run (``pass_filenames: false``): a rename in the
file you are committing rots citations in files you are not, so a staged-paths-only
sweep would be blind to the failure this gate exists to catch. ``--paths`` exists for
a reviewer holding one file, never for the hook.

Reviewer flags (none changes what the hook and CI check):

* ``--paths PATH...`` checks only the citations found in the named files (any
  ``.py`` or ``.md``; resolution still runs against the whole tree). A named
  ``KANBAN.md`` or spec keeps its soft rule; every other named file is fail-closed.
* ``--json`` prints every checked citation with its file, line, kind (``symbol`` /
  ``dunder`` / ``decision`` / ``substring`` / ``wrapped-pinpoint`` /
  ``wrapped-path`` / ``unread-head`` / ``pathless-symbol``), resolved flag, target
  file and, for a failure, the "now lives in" hint. The summary line goes to stderr
  so stdout stays JSON.
* ``--cited-by PATH[::Symbol]`` lists every file and line that cites that path (or
  that symbol, or a member of it) across the gate corpus and the standing ``docs/``
  markdown (per-cycle ``rev-*`` / ``review-*`` / ``dry-*`` / ``bld-*`` /
  ``bug_hunt-*`` artifacts and scratch folders excluded; the spec corpus is in the
  gate corpus), each row marked ``gated`` or ``ungated``. Run it before renaming a
  symbol or rewording a cited line.

Usage::

    uv run python scripts/check_citations.py --substrings
    uv run python scripts/check_citations.py --paths <file>... --substrings --json
    uv run python scripts/check_citations.py --cited-by <path>::<Symbol>

Exit code ``0`` when every citation resolves, ``1`` when any does not, ``2`` on a
caller-correctable error. ``--cited-by`` is a query and exits ``0`` on any answer.
"""

from __future__ import annotations

import argparse
import ast
import fnmatch
import json
import re
import string
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Iterator, Sequence

try:
    import _git
    from check_trailing_commas import (
        git_visible_scope,
        git_visible_walk,
        has_ruff_excluded_segment,
        is_ruff_excluded_name,
    )
except ModuleNotFoundError:  # imported as ``scripts.check_citations`` (repo root on path)
    from scripts import _git
    from scripts.check_trailing_commas import (
        git_visible_scope,
        git_visible_walk,
        has_ruff_excluded_segment,
        is_ruff_excluded_name,
    )

REPO_ROOT = _git.CHECKOUT_ROOT

# The first-party trees. A citation's file half is resolved against these (plus the
# citing file's own directory), so `utils/querysets.py::visible_related_object`
# resolves from anywhere without spelling the package prefix every time.
SOURCE_TREES = (
    "django_strawberry_framework",
    "tests",
    "examples",
    "scripts",
    "docs/fleet/scripts",
)
# The first-party modules outside every tree. ``tests/test_ci_governance.py`` holds the two
# together to git's own list of committable ``.py`` files.
LOOSE_SOURCES = ("conftest.py", "docs/dry/export_dry_review.py", "line_count.py")
PACKAGE_ROOT = "django_strawberry_framework"

# Markdown files inside the gate, checked under the softer "real rot only" rule.
MARKDOWN_SOURCES = ("KANBAN.md",)

# The spec corpus, gated under the same "real rot only" rule as the board: the
# in-flight spec and its companions at `docs/` top level, and the whole archive.
SPEC_GLOBS = ("docs/spec-*.md", "docs/SPECS/**/*.md")
# The spec-authoring process doc that lives beside the archive. It is not a spec:
# its `e.g.` citations illustrate the citation form over symbols that need not exist.
SPEC_EXCLUDED = frozenset({"docs/SPECS/NEXT.md"})

# Characters a filesystem path token is spelled with, for finding where the path a
# citation sits in begins.
_PATH_TOKEN_CHARS = frozenset(string.ascii_letters + string.digits + "_./~-")

# Path prefixes naming a tree that is not vendored here. Citations under them are
# upstream references (graphene-django parity notes, Django internals) and can only
# be resolved against a checkout this repo does not own.
UPSTREAM_PREFIXES = (
    "channels/",
    "django/",
    "django_graphene_filters/",
    "graphene/",
    "graphene_django/",
    "graphql/",
    "main/",
    "packages/",
    "strawberry/",
    "strawberry_django/",
)

# Files whose citation strings (`path::Symbol`, `#"..."` pinpoints) are test fixtures
# or documentation examples rather than claims about this tree.
SYNTHETIC_SOURCES = frozenset(
    {
        "scripts/check_citations.py",
        "scripts/prove_failability.py",
        "scripts/review_inspect.py",
        "tests/test_check_annotation_subscripts.py",
        "tests/test_check_citations.py",
        "tests/test_check_noqa_suppressions.py",
        "tests/test_check_spec_glossary.py",
        "tests/test_check_type_suppressions.py",
        "tests/test_export_dry_review.py",
        "tests/test_prove_failability.py",
        "tests/test_review_changed_python_diffs.py",
        "tests/test_review_inspect.py",
        "tests/test_typing_delta.py",
    },
)

# `mutations/resolvers.py::resolve_` and `filters/sets.py::FilterSet.` name a family
# of symbols by prefix, not one symbol; they are outside what this gate can resolve.
# A dunder also ends in `_` but is one symbol (see `is_family`).
FAMILY_SUFFIXES = ("_", ".")
DUNDER_RE = re.compile(r"__[A-Za-z0-9]\w*?__")

CITATION_RE = re.compile(r"([\w][\w./]*\.py)::([A-Za-z_][\w.]*)")

# A line break inside a citation: the line's trailing blanks, the break, the next
# line's indentation and an optional comment marker.
_LINE_BREAK = r"[ \t]*\r?\n[ \t]*(?:#[ \t]*)?"
# The same break with optional code-span backticks closing and reopening around it.
_BREAK = r"`*" + _LINE_BREAK + r"`*"
_LINE_BREAK_RE = re.compile(_LINE_BREAK)

# `path.py::` closing one line, the symbol opening the next.
WRAPPED_SYMBOL_RE = re.compile(r"([\w][\w./]*\.py)::" + _BREAK + r"([A-Za-z_][\w.]*)")
# `path.py` closing one line, `::Symbol` opening the next: a line cannot open with
# `::` except as the rest of the citation the line above ends with.
WRAPPED_COLON_RE = re.compile(r"([\w][\w./]*\.py)" + _BREAK + r"::([A-Za-z_][\w.]*)")
# A path split after a `/`: `utils/` closing one line, `querysets.py::x` the next.
WRAPPED_PATH_RE = re.compile(
    r"([\w][\w./]*/)" + _LINE_BREAK + r"(([\w./]*\.py)::([A-Za-z_][\w.]*))",
)
_FILE_EXTENSIONS = r"\.(?:py|md|toml|ya?ml|json|html|csv|txt|cfg|ini)"
# The `path` or `path::Symbol` a `#"text"` pinpoint follows, on its line or ending
# the line above. The path may itself be split after a `/` (`_joined` removes the
# break).
_PINPOINT_PATH = r"((?:[\w][\w./-]*/" + _LINE_BREAK + r")?[\w][\w./-]*" + _FILE_EXTENSIONS + r")"
_PINPOINT_SYMBOL = r"(?:::([A-Za-z_][\w.]*))?"
_PINPOINT_GAP = r"(?:[ \t]+|" + _BREAK + r")"
_PINPOINT_HEAD = _PINPOINT_PATH + _PINPOINT_SYMBOL + _PINPOINT_GAP
_PINPOINT_QUOTE = r'#"([^"\n]+)"'
# `path::Symbol #"text"` and `path #"text"`, quoted text on one source line.
SUBSTRING_RE = re.compile(_PINPOINT_HEAD + _PINPOINT_QUOTE)
# The same pinpoint in board and spec markdown behind a head a code span closes
# before the `#"`: `` `path` #"text" `` (one or two backticks, the span opening
# right at the path), `` [`path`][ref] #"text" ``, and either followed by a
# `` `::Symbol` `` span. Group 1 opens the span; 2 the path, 3 or 4 the symbol, 5 the text.
_CODE_SPAN_PATH = r"(`{1,2})" + _PINPOINT_PATH + _PINPOINT_SYMBOL + r"\1(?:\]\[[^\]\n]*\])?"
# The `` `::Symbol` `` span after a code-span path head, flush, after blanks or on the
# next line.
_SYMBOL_SPAN = r"(?:[ \t]*|" + _LINE_BREAK + r")`::([A-Za-z_][\w.]*)`"
_CODE_SPAN_HEAD = _CODE_SPAN_PATH + r"(?:" + _SYMBOL_SPAN + r")?" + _PINPOINT_GAP
CODE_SPAN_SUBSTRING_RE = re.compile(_CODE_SPAN_HEAD + _PINPOINT_QUOTE)
# The same head's `` `::Symbol` `` span with no pinpoint after it: a `path::Symbol`
# citation in two spans (`` [`path.py`][ref] `::Symbol` ``), resolved like one.
# Group 2 is the path, 3 a symbol inside the path span (`` `widgets.py::build` `::gone` ``,
# whose `::gone` is then read by no citation and fails as pathless), 4 the symbol.
CODE_SPAN_SYMBOL_RE = re.compile(_CODE_SPAN_PATH + _SYMBOL_SPAN)
# A code span opening with its `::`: `` `::Symbol` ``, the same after an ellipsis (a
# path cut short) or with ``()``, in a reference link or not.
# A span is one or two backticks closed by a run of the same length; any other span
# matches with group 2 empty and is passed over whole, so a span quoted inside a
# longer one (a double-backtick example) is never read as its own.
_SPAN_CLOSE = r"(?=\1(?!`))"
PATHLESS_SYMBOL_RE = re.compile(
    r"(?<!`)(`{1,2})(?!`)(?:(?:\u2026)?::([A-Za-z_][\w.]*)(?:\(\))?"
    + _SPAN_CLOSE
    + r"|[^\n]+?(?<!`)"
    + _SPAN_CLOSE
    + r")\1",
)
# The `WRAPPED_PINPOINT_RE` twin behind the same markdown head: its quote left open
# at its line end is a `wrapped-pinpoint` finding on the board and in specs too.
CODE_SPAN_WRAPPED_PINPOINT_RE = re.compile(_CODE_SPAN_HEAD + r'#"([^"\n]*)$', re.MULTILINE)
# A pinpoint whose opening quote runs to the end of its line: the quoted text was
# wrapped across a line break, so `SUBSTRING_RE` never parses it.
WRAPPED_PINPOINT_RE = re.compile(_PINPOINT_HEAD + r'#"([^"\n]*)$', re.MULTILINE)
# A `#"text"` pinpoint opening a word, its quote closed on its line. In a gated source
# (first-party `.py`, the board, the spec corpus) every one must be the `#"` of a
# `SUBSTRING_RE` match, or on the board and in specs of a `CODE_SPAN_SUBSTRING_RE`
# match; any other is behind a head no resolver reads.
OPEN_PINPOINT_RE = re.compile(r'(?<![^\s(])#"([^"\n]+)"')
# A file path split after a `/` whose continuation is not a citation the scanner
# joins (`file.py::Symbol`, or a path a `#"` pinpoint follows): the gate reads no
# bare path, so a join has nothing to check, and the split hides the path from
# every grep a rename sweep runs.
WRAPPED_FILE_PATH_RE = re.compile(
    r"([\w][\w./-]*/" + _LINE_BREAK + r"`*[\w][\w./-]*" + _FILE_EXTENSIONS + r")"
    r"(?![\w/-])(?!`*::|(?:[ \t]+|" + _BREAK + r')#")',
)

# `spec-NNN Decision N` (also `spec-NNN-<stem>`, `Decisions` and a comma before
# `Decision`, either break wrapped): the spec found by number must carry a
# `Decision N` heading.
DECISION_RE = re.compile(
    r"\b[Ss]pec-(\d{3})(?:-[\w-]*?\d+_\d+_\d+)?(?:\.md)?`*,?"
    r"(?:[ \t]+|" + _BREAK + r")Decisions?(?:[ \t]+|" + _LINE_BREAK + r")(\d+[a-z]?)\b",
)
# A spec's decision heading at any level, its number then a dash, a colon or a
# link's closing bracket: `### Decision 8: ...`, `## [Decision 7a - ...][ref]`.
DECISION_HEADING_RE = re.compile(r"^#{1,6}[ \t]+\[?Decision[ \t]+(\d+[a-z]?)\b", re.MULTILINE)
# Where a spec is found by number: the in-flight spec beside `docs/`, the archive.
SPEC_FILE_GLOBS = ("docs/spec-{number}-*.md", "docs/SPECS/spec-{number}-*.md")
RATIONALE_SUFFIX = "-rationale.md"

# `--cited-by` reads standing docs but not the per-cycle artifacts that close with
# their cycle or untracked scratch folders; the spec archive is read as gate corpus
# (`NEXT.md`, the one non-spec file in it, is not read at all).
DOCS_ROOT = "docs"
PER_CYCLE_ARTIFACTS = (
    "rev-*.md",
    "review-*.md",
    "dry-*.md",
    "bld-*.md",
    "bug_hunt-*.md",
)
EXCLUDED_DOCS_DIRS = frozenset(
    {
        "SPECS",
        "shadow",
        "temp-tests",
        "worker-memory",
    },
)

# Directories never walked when resolving a non-`.py` pinpoint target by suffix.
PRUNED_DIRS = frozenset({"node_modules", "__pycache__", "htmlcov"})

KIND_SYMBOL = "symbol"
KIND_DUNDER = "dunder"
KIND_SUBSTRING = "substring"
KIND_WRAPPED_PINPOINT = "wrapped-pinpoint"
KIND_WRAPPED_PATH = "wrapped-path"
KIND_DECISION = "decision"
KIND_UNREAD_HEAD = "unread-head"
KIND_PATHLESS_SYMBOL = "pathless-symbol"
UNREAD_HEAD_FIX = (
    "the gate reads no head before this pinpoint, so its quote is never checked. Restate "
    'it as `path #"..."` or `path::Symbol #"..."` (AGENTS.md source-refs rule; a spec '
    "by its file name, `spec-NNN-<topic>-<release>.md`), path and quote on one line, or "
    "drop the quote."
)
PATHLESS_SYMBOL_FIX = (
    "the span names its symbol with no path, so the gate never checks it. Restate it as "
    "`path::Symbol` (in a link [`path::Symbol`][ref], or on the board and in specs "
    "[`path.py`][ref] `::Symbol`), the path naming the file that defines the symbol "
    "(AGENTS.md source-refs rule)."
)
# A spelling the gate refuses in every source it scans for it, whatever it cites.
REFUSAL_FIXES = {KIND_UNREAD_HEAD: UNREAD_HEAD_FIX, KIND_PATHLESS_SYMBOL: PATHLESS_SYMBOL_FIX}


class CitationCheckError(RuntimeError):
    """A caller-correctable citation-check error."""


@dataclass(frozen=True)
class Citation:
    """One citation found in a source text."""

    line: int
    cited: str
    symbol: str | None
    kind: str
    substring: str | None = None

    @property
    def text(self) -> str:
        """The citation as it would be written in a source."""
        if self.kind == KIND_DECISION:
            return f"{self.cited} Decision {self.symbol}"
        if self.kind == KIND_UNREAD_HEAD:
            return f'#"{self.substring}"'
        if self.kind == KIND_PATHLESS_SYMBOL:
            return f"::{self.symbol}"
        base = f"{self.cited}::{self.symbol}" if self.symbol else self.cited
        if self.substring is None:
            return base
        closing = '"' if self.kind == KIND_SUBSTRING else ""
        return f'{base} #"{self.substring}{closing}'


@dataclass(frozen=True)
class MalformedForm:
    """A citation spelling no resolver can parse, reported as a finding wherever it occurs.

    A malformed citation is a defect in the citing file whatever it cites, so it
    fails in every corpus, upstream and absolute-path targets included.
    """

    kind: str
    anchor: str
    pattern: re.Pattern[str]
    fix: str


# Every form is scanned on every run, independent of `--substrings`. A form's
# pattern captures the cited path, then the optional symbol and the text fragment
# when the form has them, in that group order. Each form's anchor sits on the line
# its match ends on or the one before.
MALFORMED_FORMS = (
    MalformedForm(
        KIND_WRAPPED_PINPOINT,
        '#"',
        WRAPPED_PINPOINT_RE,
        "the quoted text has no closing quote on its line, so the pinpoint is wrapped "
        "across a line break and never resolved. Reflow the citing text so the whole "
        "pinpoint sits on one line.",
    ),
    MalformedForm(
        KIND_WRAPPED_PATH,
        "/\n",
        WRAPPED_FILE_PATH_RE,
        "the path is split across a line break after a `/`, so no search for it finds "
        "this citer. Reflow the citing text so the whole path sits on one line.",
    ),
)
MALFORMED_KINDS = {form.kind: form for form in MALFORMED_FORMS}


@dataclass(frozen=True)
class Outcome:
    """The resolution verdict for one citation in one source file."""

    source: str
    citation: Citation
    resolved: bool
    violation: bool
    target: str | None
    candidates: tuple[str, ...]
    hint: tuple[str, ...] = ()
    message: str | None = None
    warning: str | None = None

    def as_json(self) -> dict[str, object]:
        """Return the JSON-ready record for ``--json``."""
        return {
            "file": self.source,
            "line": self.citation.line,
            "cite": self.citation.text,
            "path": self.citation.cited,
            "symbol": self.citation.symbol,
            "substring": self.citation.substring,
            "kind": self.citation.kind,
            "resolved": self.resolved,
            "violation": self.violation,
            "target": self.target,
            "candidates": list(self.candidates),
            "now_lives_in": list(self.hint),
            "message": self.message,
            "warning": self.warning,
        }


def iter_python_sources() -> tuple[Path, ...]:
    """Return every first-party ``.py`` file, in ``SOURCE_TREES`` or ``LOOSE_SOURCES``, sorted.

    A file under a ``[tool.ruff] extend-exclude`` name is an evidence copy of the repo,
    not first-party source, and is skipped; so is one git ignores, which is not repo
    content.
    """
    scope = git_visible_scope()
    found = [path for name in LOOSE_SOURCES if (path := REPO_ROOT / name).is_file()]
    for tree in SOURCE_TREES:
        for directory, subdirs, files in git_visible_walk(REPO_ROOT / tree, scope):
            subdirs[:] = sorted(name for name in subdirs if not is_ruff_excluded_name(name))
            found.extend(
                directory / name
                for name in files
                if name.endswith(".py")
                and not has_ruff_excluded_segment((directory / name).relative_to(REPO_ROOT).parts)
            )
    return tuple(sorted(found))


def iter_spec_sources() -> tuple[Path, ...]:
    """Return every gated spec-corpus markdown file, sorted."""
    found = {path for pattern in SPEC_GLOBS for path in REPO_ROOT.glob(pattern) if path.is_file()}
    return tuple(sorted(path for path in found if _relative(path) not in SPEC_EXCLUDED))


def iter_standing_docs() -> tuple[Path, ...]:
    """Return the standing ``docs/`` markdown ``--cited-by`` reads, sorted.

    The spec corpus is gated, so it is read as part of the gate corpus instead.
    """
    docs = REPO_ROOT / DOCS_ROOT
    specs = set(iter_spec_sources())
    found: list[Path] = []
    for path in docs.rglob("*.md"):
        parts = path.relative_to(docs).parts
        if EXCLUDED_DOCS_DIRS.intersection(parts[:-1]) or path in specs:
            continue
        if any(fnmatch.fnmatch(path.name, pattern) for pattern in PER_CYCLE_ARTIFACTS):
            continue
        found.append(path)
    return tuple(sorted(found))


def _add(names: set[str], prefix: str, name: str) -> None:
    """Record ``name`` both bare and qualified by its enclosing ``prefix``."""
    names.add(name)
    names.add(prefix + name)


def _bind(
    names: set[str],
    spans: dict[str, list[tuple[int, int, str]]] | None,
    prefix: str,
    name: str,
    node: ast.stmt,
) -> None:
    """Record ``name`` and, when spans are collected, the lines ``node`` covers."""
    _add(names, prefix, name)
    if spans is None:
        return
    start = node.lineno
    if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
        start = min([start, *(decorator.lineno for decorator in node.decorator_list)])
    span = (start, node.end_lineno or node.lineno, prefix + name)
    for key in {name, prefix + name}:
        spans.setdefault(key, []).append(span)


#: Compound statements whose blocks bind names in the enclosing scope.
_BLOCK_NODES: tuple[type[ast.AST], ...] = (
    ast.If,
    ast.Try,
    ast.ExceptHandler,
    ast.With,
    ast.AsyncWith,
    ast.For,
    ast.AsyncFor,
    ast.While,
    ast.Match,
    ast.match_case,
)


def _collect(
    node: ast.AST,
    names: set[str],
    prefix: str,
    *,
    in_function: bool = False,
    spans: dict[str, list[tuple[int, int, str]]] | None = None,
) -> None:
    """Walk one scope, recording every name it binds.

    Recurses into classes (so ``Class.method`` resolves), into every compound
    statement's blocks (``if`` / ``try`` / ``except`` / ``with`` / ``for`` /
    ``while`` / ``match``: a module-level soft-import fallback binds a real name,
    and a block does not open a scope), and into function bodies for nested
    ``def`` / ``class`` only (a closure is a citable callable). Any other binding
    inside a function body is a local and is not recorded.

    Args:
        node: The scope to walk.
        names: The set every bound name is added to, bare and qualified.
        prefix: The dotted qualifier of the enclosing classes and functions.
        in_function: Whether ``node`` sits inside a function body.
        spans: When given, maps each recorded name to its ``(start, end,
            qualified name)`` line spans.

    """
    for child in ast.iter_child_nodes(node):
        if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            _bind(names, spans, prefix, child.name, child)
            _collect(
                child,
                names,
                f"{prefix}{child.name}.",
                in_function=in_function or not isinstance(child, ast.ClassDef),
                spans=spans,
            )
        elif isinstance(child, _BLOCK_NODES):
            _collect(child, names, prefix, in_function=in_function, spans=spans)
        elif in_function:
            continue
        elif isinstance(child, ast.Assign):
            for target in child.targets:
                for inner in ast.walk(target):
                    if isinstance(inner, ast.Name):
                        _bind(names, spans, prefix, inner.id, child)
        elif isinstance(child, ast.AnnAssign):
            if isinstance(child.target, ast.Name):
                _bind(names, spans, prefix, child.target.id, child)
        elif isinstance(child, (ast.Import, ast.ImportFrom)):
            # A re-export is a real citable symbol: `types/__init__.py::DjangoType`
            # names the binding this module publishes, not where it was defined.
            for alias in child.names:
                bound = alias.asname or alias.name.split(".", 1)[0]
                _bind(names, spans, prefix, bound, child)


_SYMBOL_CACHE: dict[Path, frozenset[str]] = {}
_SPAN_CACHE: dict[Path, dict[str, tuple[tuple[int, int, str], ...]]] = {}
_OTHER_FILE_INDEX: dict[Path, dict[str, tuple[Path, ...]]] = {}


def _parse(path: Path) -> ast.Module | None:
    """Parse ``path``, or return ``None`` when it cannot vouch for any symbol."""
    try:
        return ast.parse(path.read_text(encoding="utf-8-sig"))
    except (SyntaxError, ValueError, OSError):
        return None


def module_symbols(path: Path) -> frozenset[str]:
    """Return every symbol ``path`` binds at module or class scope (cached)."""
    cached = _SYMBOL_CACHE.get(path)
    if cached is not None:
        return cached
    tree = _parse(path)
    # An unparsable module cannot vouch for a symbol; treat it as empty rather
    # than failing the run, so one broken file does not mask every real finding.
    collected: set[str] = set()
    if tree is not None:
        _collect(tree, collected, "")
    names = frozenset(collected)
    _SYMBOL_CACHE[path] = names
    return names


def module_spans(path: Path) -> dict[str, tuple[tuple[int, int, str], ...]]:
    """Return every recorded name's ``(start, end, qualified name)`` spans (cached)."""
    cached = _SPAN_CACHE.get(path)
    if cached is not None:
        return cached
    tree = _parse(path)
    spans: dict[str, list[tuple[int, int, str]]] = {}
    if tree is not None:
        _collect(tree, set(), "", spans=spans)
    frozen = {name: tuple(found) for name, found in spans.items()}
    _SPAN_CACHE[path] = frozen
    return frozen


def suffix_index(corpus: Sequence[Path]) -> dict[str, tuple[Path, ...]]:
    """Map every trailing sub-path of every corpus file to the files carrying it.

    Built once so resolving a bare ``querysets.py`` is a dict hit rather than a
    match against all several-hundred corpus paths per citation.
    """
    index: dict[str, list[Path]] = {}
    for path in corpus:
        parts = path.relative_to(REPO_ROOT).parts
        for start in range(len(parts)):
            index.setdefault("/".join(parts[start:]), []).append(path)
    return {suffix: tuple(paths) for suffix, paths in index.items()}


def candidate_paths(cited: str, source: Path, index: dict[str, tuple[Path, ...]]) -> list[Path]:
    """Return every file ``cited`` could name, nearest spelling first.

    A citation resolves if ANY candidate defines the symbol: two packages can hold a
    ``permissions.py``, and guessing one of them would invent rot that is not there.
    """
    ordered = [
        source.parent / cited,
        REPO_ROOT / cited,
        REPO_ROOT / PACKAGE_ROOT / cited,
        *(REPO_ROOT / tree / cited for tree in SOURCE_TREES),
    ]
    candidates = [path for path in ordered if path.is_file()]
    candidates.extend(index.get(cited, ()))
    unique: list[Path] = []
    for path in candidates:
        if path not in unique:
            unique.append(path)
    return unique


def _other_file_index() -> dict[str, tuple[Path, ...]]:
    """Map every trailing sub-path of every non-``.py`` repo file to its files (cached)."""
    cached = _OTHER_FILE_INDEX.get(REPO_ROOT)
    if cached is not None:
        return cached
    index: dict[str, list[Path]] = {}
    # A git-ignored or ruff-excluded tree holds scratch or evidence copies of the
    # repo, whose files would otherwise resolve a citation to a file the repo no
    # longer has.
    for directory, subdirs, files in git_visible_walk(REPO_ROOT, git_visible_scope()):
        subdirs[:] = sorted(
            name
            for name in subdirs
            if not name.startswith(".")
            and name not in PRUNED_DIRS
            and not is_ruff_excluded_name(name)
        )
        for name in sorted(files):
            if name.endswith(".py"):
                continue
            path = directory / name
            parts = path.relative_to(REPO_ROOT).parts
            for start in range(len(parts)):
                index.setdefault("/".join(parts[start:]), []).append(path)
    frozen = {suffix: tuple(paths) for suffix, paths in index.items()}
    _OTHER_FILE_INDEX[REPO_ROOT] = frozen
    return frozen


def candidate_files(cited: str, source: Path, index: dict[str, tuple[Path, ...]]) -> list[Path]:
    """Return every file a pinpoint's ``cited`` could name, ``.py`` or not."""
    if cited.endswith(".py"):
        return candidate_paths(cited, source, index)
    ordered = [
        source.parent / cited,
        REPO_ROOT / cited,
        REPO_ROOT / DOCS_ROOT / cited,
        REPO_ROOT / PACKAGE_ROOT / cited,
        *(REPO_ROOT / tree / cited for tree in SOURCE_TREES),
    ]
    candidates = [path for path in ordered if path.is_file()]
    if not candidates:
        candidates = list(_other_file_index().get(cited, ()))
    unique: list[Path] = []
    for path in candidates:
        if path not in unique:
            unique.append(path)
    return unique


def is_family(symbol: str) -> bool:
    """Return whether ``symbol`` names a family of symbols by prefix, not one symbol."""
    last = symbol.rsplit(".", 1)[-1]
    return symbol.endswith(FAMILY_SUFFIXES) and not DUNDER_RE.fullmatch(last)


def _symbol_kind(symbol: str) -> str:
    """Return ``dunder`` when the symbol's last segment is a dunder, else ``symbol``."""
    return KIND_DUNDER if DUNDER_RE.fullmatch(symbol.rsplit(".", 1)[-1]) else KIND_SYMBOL


def _inside_absolute_path(text: str, offset: int) -> bool:
    """Whether the citation starting at ``offset`` is the tail of an absolute path.

    ``CITATION_RE`` cannot start on ``~`` or ``/`` and stops at ``-``, so in
    ``~/projects/django-graphene-filters/examples/schema.py::Query`` it matches only
    ``filters/examples/schema.py``. Walking back over the path token it sits in finds
    the ``~`` / ``/`` that marks a checkout outside this repo.
    """
    start = offset
    while start > 0 and text[start - 1] in _PATH_TOKEN_CHARS:
        start -= 1
    return start < offset and text[start] in "~/"


def _joined(cited: str) -> str:
    """Return ``cited`` with the line break of a path split after a ``/`` removed."""
    return _LINE_BREAK_RE.sub("", cited).replace("`", "")


def _line_of(text: str, offset: int) -> int:
    """Return the 1-based line number of ``offset`` in ``text``."""
    return text.count("\n", 0, offset) + 1


def _scan_windows(text: str, anchor: str, *, wrap: bool) -> list[tuple[int, int]]:
    """Return merged line-aligned ``(start, end)`` spans of ``text`` around each ``anchor``.

    Every citation pattern contains a literal anchor (``.py::`` or ``#"``), so the
    patterns only need to run where one occurs; scanning the whole text pays the
    path-prefix backtracking at every word of every file. ``wrap`` widens the span
    by one line each side for the patterns that continue across a line break.
    """
    spans: list[tuple[int, int]] = []
    position = text.find(anchor)
    while position != -1:
        start = text.rfind("\n", 0, position) + 1
        line_end = text.find("\n", position)
        line_end = len(text) if line_end == -1 else line_end
        end = line_end
        if wrap:
            if start > 0:
                start = text.rfind("\n", 0, start - 1) + 1
            if end < len(text):
                following = text.find("\n", end + 1)
                end = len(text) if following == -1 else following
        if spans and start <= spans[-1][1]:
            spans[-1] = (spans[-1][0], max(spans[-1][1], end))
        else:
            spans.append((start, end))
        position = text.find(anchor, line_end + 1) if line_end < len(text) else -1
    return spans


def _finditer_in(
    pattern: re.Pattern[str],
    text: str,
    spans: list[tuple[int, int]],
) -> Iterator[re.Match[str]]:
    """Yield ``pattern`` matches inside ``spans`` only, positions relative to the whole ``text``."""
    for start, end in spans:
        yield from pattern.finditer(text, start, end)


def iter_citation_records(
    text: str,
    *,
    substrings: bool = False,
    unread_heads: bool = False,
    code_span_heads: bool = False,
) -> Iterator[Citation]:
    """Yield every checkable citation in ``text``, in source order.

    Args:
        text: The source text to scan.
        substrings: Also yield ``#"substring"`` pinpoints as ``substring`` records.
        unread_heads: Also yield every ``OPEN_PINPOINT_RE`` pinpoint no pinpoint
            pattern reads as an ``unread-head`` record, and every
            ``PATHLESS_SYMBOL_RE`` span no citation reads as ``pathless-symbol``
            (every gated source).
        code_span_heads: Also read ``CODE_SPAN_SUBSTRING_RE`` pinpoints and
            ``CODE_SPAN_SYMBOL_RE`` symbol citations and report a
            ``CODE_SPAN_WRAPPED_PINPOINT_RE`` match as ``wrapped-pinpoint`` (board
            and spec markdown).

    Yields:
        One ``Citation`` per checkable reference; upstream and family citations
        are skipped. A ``MALFORMED_FORMS`` match is yielded whatever its target.

    """
    found: list[tuple[int, Citation]] = []
    continuations: set[int] = set()
    path_spans = _scan_windows(text, ".py::", wrap=True)
    for match in _finditer_in(WRAPPED_PATH_RE, text, path_spans):
        continuations.add(match.start(2))
        cited = match.group(1) + match.group(3)
        found.append((match.start(), _symbol_citation(text, match.start(), cited, match.group(4))))
    for match in _finditer_in(WRAPPED_SYMBOL_RE, text, path_spans):
        found.append(
            (match.start(), _symbol_citation(text, match.start(), match.group(1), match.group(2))),
        )
    for match in _finditer_in(CITATION_RE, text, path_spans):
        if match.start() in continuations:
            continue
        found.append(
            (match.start(), _symbol_citation(text, match.start(), match.group(1), match.group(2))),
        )
    # The offset of every `::Symbol` span a symbol citation reads: never refused too.
    read_symbols: set[int] = set()
    symbol_spans = _scan_windows(text, "::", wrap=True)
    for match in _finditer_in(WRAPPED_COLON_RE, text, symbol_spans):
        read_symbols.add(match.start(2))
        found.append(
            (match.start(), _symbol_citation(text, match.start(), match.group(1), match.group(2))),
        )
    for match in _finditer_in(DECISION_RE, text, _scan_windows(text, "Decision", wrap=True)):
        record = Citation(
            _line_of(text, match.start()),
            f"spec-{match.group(1)}",
            match.group(2),
            KIND_DECISION,
        )
        found.append((match.start(), record))
    if code_span_heads:
        for match in _finditer_in(CODE_SPAN_SYMBOL_RE, text, symbol_spans):
            # A path span closing a line with the symbol span opening the next is
            # already a `WRAPPED_COLON_RE` citation: read it once.
            if match.start(4) in read_symbols:
                continue
            cited = _joined(match.group(2))
            if cited.endswith(".py") and match.group(3) is None:
                read_symbols.add(match.start(4))
                found.append(
                    (match.start(), _symbol_citation(text, match.start(), cited, match.group(4))),
                )
    pinpoint_spans = _scan_windows(text, '#"', wrap=True)
    read_quotes: set[int] = set()
    for match in _finditer_in(SUBSTRING_RE, text, pinpoint_spans):
        read_quotes.add(match.start(3))
        if substrings:
            record = Citation(
                _line_of(text, match.start()),
                _joined(match.group(1)),
                match.group(2),
                KIND_SUBSTRING,
                match.group(3),
            )
            found.append((match.start(), record))
    if code_span_heads:
        for match in _finditer_in(CODE_SPAN_SUBSTRING_RE, text, pinpoint_spans):
            if match.start(5) in read_quotes:
                continue
            read_quotes.add(match.start(5))
            if substrings:
                record = Citation(
                    _line_of(text, match.start()),
                    _joined(match.group(2)),
                    match.group(3) or match.group(4),
                    KIND_SUBSTRING,
                    match.group(5),
                )
                found.append((match.start(), record))
    if unread_heads:
        for match in _finditer_in(PATHLESS_SYMBOL_RE, text, symbol_spans):
            if match.group(2) and match.start(2) not in read_symbols:
                record = Citation(
                    _line_of(text, match.start()),
                    "",
                    match.group(2),
                    KIND_PATHLESS_SYMBOL,
                )
                found.append((match.start(), record))
        for match in _finditer_in(OPEN_PINPOINT_RE, text, pinpoint_spans):
            if match.start(1) not in read_quotes:
                record = Citation(
                    _line_of(text, match.start()),
                    "",
                    None,
                    KIND_UNREAD_HEAD,
                    match.group(1),
                )
                found.append((match.start(), record))
    open_quotes: set[int] = set()
    for form in MALFORMED_FORMS:
        spans = (
            pinpoint_spans if form.anchor == '#"' else _scan_windows(text, form.anchor, wrap=True)
        )
        for match in _finditer_in(form.pattern, text, spans):
            cited, symbol, fragment = (*match.groups(), None, None)[:3]
            if form.kind == KIND_WRAPPED_PINPOINT:
                open_quotes.add(match.start(3))
            record = Citation(
                _line_of(text, match.start()),
                _joined(cited or ""),
                symbol,
                form.kind,
                fragment,
            )
            found.append((match.start(), record))
    if code_span_heads:
        for match in _finditer_in(CODE_SPAN_WRAPPED_PINPOINT_RE, text, pinpoint_spans):
            if match.start(5) in open_quotes:
                continue
            record = Citation(
                _line_of(text, match.start()),
                _joined(match.group(2)),
                match.group(3) or match.group(4),
                KIND_WRAPPED_PINPOINT,
                match.group(5),
            )
            found.append((match.start(), record))
    found.sort(key=lambda item: (item[0], item[1].kind == KIND_SUBSTRING))
    for offset, citation in found:
        if citation.kind in MALFORMED_KINDS or citation.kind in REFUSAL_FIXES:
            yield citation
            continue
        if citation.cited.startswith(UPSTREAM_PREFIXES) or _inside_absolute_path(text, offset):
            continue
        if citation.kind != KIND_SUBSTRING and is_family(citation.symbol or ""):
            continue
        yield citation


def _symbol_citation(
    text: str,
    offset: int,
    cited: str,
    symbol: str,
) -> Citation:
    """Build a ``symbol`` or ``dunder`` record starting at ``offset``."""
    return Citation(_line_of(text, offset), cited, symbol, _symbol_kind(symbol))


def iter_citations(text: str) -> Iterator[tuple[int, str, str]]:
    """Yield ``(line number, cited path, symbol)`` for every checkable symbol citation."""
    for citation in iter_citation_records(text):
        if citation.kind in MALFORMED_KINDS or citation.kind == KIND_DECISION:
            continue
        yield citation.line, citation.cited, citation.symbol or ""


def symbol_homes(symbol: str, corpus: Sequence[Path]) -> list[str]:
    """Return the files that DO define ``symbol`` -- the fix hint for a rotted cite."""
    return [str(path.relative_to(REPO_ROOT)) for path in corpus if symbol in module_symbols(path)]


def _relative(path: Path) -> str:
    """Return ``path`` relative to the repo root."""
    return str(path.relative_to(REPO_ROOT))


def _symbol_outcome(
    citation: Citation,
    relative: str,
    source: Path,
    corpus: Sequence[Path],
    index: dict[str, tuple[Path, ...]],
    *,
    require_file: bool,
) -> Outcome:
    """Resolve one ``symbol`` or ``dunder`` citation."""
    cited, symbol = citation.cited, citation.symbol or ""
    candidates = candidate_paths(cited, source, index)
    names = tuple(_relative(path) for path in candidates)
    if not candidates:
        message = None
        if require_file:
            message = (
                f"{relative}:{citation.line}: cites `{cited}::{symbol}` -- no such file. "
                f"Prefix an upstream ref with its package (`django_graphene_filters/"
                f"{cited}`), or correct the path."
            )
        return Outcome(
            relative,
            citation,
            resolved=False,
            violation=require_file,
            target=None,
            candidates=names,
            message=message,
        )
    for path in candidates:
        if symbol in module_symbols(path):
            return Outcome(
                relative,
                citation,
                resolved=True,
                violation=False,
                target=_relative(path),
                candidates=names,
            )
    homes = symbol_homes(symbol, corpus)
    where = ", ".join(homes[:2]) if homes else "nowhere in the tree"
    message = (
        f"{relative}:{citation.line}: cites `{cited}::{symbol}` -- "
        f"`{cited}` defines no `{symbol}`. Now lives in: {where}."
    )
    return Outcome(
        relative,
        citation,
        resolved=False,
        violation=True,
        target=None,
        candidates=names,
        hint=tuple(homes),
        message=message,
    )


def enclosing_symbol(path: Path, line: int) -> str | None:
    """Return the qualified name of the innermost symbol whose lines hold ``line``.

    ``None`` for a module-level line no symbol spans. The name is the one a
    ``path::QualifiedName`` citation of that symbol uses.
    """
    spans = {span for found in module_spans(path).values() for span in found}
    # The name breaks a tie between spans sharing their lines (the aliases of one
    # import statement), so the answer never depends on set iteration order.
    holding = sorted(
        (span for span in spans if span[0] <= line <= span[1]),
        key=lambda span: (-span[0], span[1], span[2]),
    )
    return holding[0][2] if holding else None


def _enclosing_symbols(path: Path, substring: str) -> tuple[str, ...]:
    """Return ``path::Qualified`` for the innermost symbol holding ``substring``."""
    text = path.read_text(encoding="utf-8-sig", errors="replace")
    offset = text.find(substring)
    if offset < 0 or path.suffix != ".py":
        return ()
    symbol = enclosing_symbol(path, _line_of(text, offset))
    return (_relative(path) if symbol is None else f"{_relative(path)}::{symbol}",)


def _substring_outcome(
    citation: Citation,
    relative: str,
    source: Path,
    corpus: Sequence[Path],
    index: dict[str, tuple[Path, ...]],
    *,
    require_file: bool,
) -> Outcome:
    """Resolve one ``#"substring"`` pinpoint."""
    cited, symbol, substring = citation.cited, citation.symbol, citation.substring or ""
    at = f"{relative}:{citation.line}: cites `{citation.text}` --"
    candidates = candidate_files(cited, source, index)
    names = tuple(_relative(path) for path in candidates)
    if not candidates:
        message = f"{at} no such file." if require_file else None
        return Outcome(
            relative,
            citation,
            resolved=False,
            violation=require_file,
            target=None,
            candidates=names,
            message=message,
        )

    regions: list[tuple[Path, str]] = []
    for path in candidates:
        lines = path.read_text(encoding="utf-8-sig", errors="replace").splitlines()
        if symbol is None:
            regions.append((path, "\n".join(lines)))
            continue
        if path.suffix != ".py":
            continue
        for start, end, _ in module_spans(path).get(symbol, ()):
            regions.append((path, "\n".join(lines[start - 1 : end])))
    if not regions:
        homes = tuple(symbol_homes(symbol or "", corpus))
        where = ", ".join(homes[:2]) if homes else "nowhere in the tree"
        message = f"{at} `{cited}` defines no `{symbol}`. Now lives in: {where}."
        return Outcome(
            relative,
            citation,
            resolved=False,
            violation=True,
            target=None,
            candidates=names,
            hint=homes,
            message=message,
        )

    counts: dict[Path, int] = {}
    for path, region in regions:
        counts[path] = counts.get(path, 0) + region.count(substring)
    holding = [path for path, count in counts.items() if count]
    if not holding:
        scope = f"`{cited}::{symbol}`" if symbol else f"`{cited}`"
        hint = tuple(name for path in candidates for name in _enclosing_symbols(path, substring))
        where = ", ".join(hint[:2]) if hint else "nowhere in the cited file"
        message = f"{at} the quoted text does not occur in {scope}. Now lives in: {where}."
        return Outcome(
            relative,
            citation,
            resolved=False,
            violation=True,
            target=None,
            candidates=names,
            hint=hint,
            message=message,
        )
    warning = None
    if all(counts[path] > 1 for path in holding):
        warning = (
            f"{at} the quoted text occurs {counts[holding[0]]} times in "
            f"`{_relative(holding[0])}`; a pinpoint should be unique."
        )
    return Outcome(
        relative,
        citation,
        resolved=True,
        violation=False,
        target=_relative(holding[0]),
        candidates=names,
        warning=warning,
    )


_DECISION_CACHE: dict[Path, frozenset[str]] = {}


def spec_files(number: str) -> tuple[Path, ...]:
    """Return the spec files numbered ``number``, rationale companions excluded."""
    found = {
        path
        for pattern in SPEC_FILE_GLOBS
        for path in REPO_ROOT.glob(pattern.format(number=number))
        if path.is_file() and not path.name.endswith(RATIONALE_SUFFIX)
    }
    return tuple(sorted(found))


def spec_decisions(path: Path) -> frozenset[str]:
    """Return the ``N`` of every ``Decision N`` heading in the spec at ``path`` (cached)."""
    cached = _DECISION_CACHE.get(path)
    if cached is None:
        text = path.read_text(encoding="utf-8-sig", errors="replace")
        cached = frozenset(DECISION_HEADING_RE.findall(text))
        _DECISION_CACHE[path] = cached
    return cached


def _decision_outcome(
    citation: Citation,
    relative: str,
    source: Path,
    corpus: Sequence[Path],
    index: dict[str, tuple[Path, ...]],
    *,
    require_file: bool,
) -> Outcome:
    """Resolve one ``spec-NNN Decision N`` citation against the spec's headings."""
    del source, corpus, index
    number = citation.cited.removeprefix("spec-")
    at = f"{relative}:{citation.line}: cites `{citation.text}` --"
    specs = spec_files(number)
    names = tuple(_relative(path) for path in specs)
    if not specs:
        message = None
        if require_file:
            message = f"{at} no spec-{number} under docs/ or docs/SPECS/."
        return Outcome(
            relative,
            citation,
            resolved=False,
            violation=require_file,
            target=None,
            candidates=names,
            message=message,
        )
    for path in specs:
        if citation.symbol in spec_decisions(path):
            return Outcome(
                relative,
                citation,
                resolved=True,
                violation=False,
                target=_relative(path),
                candidates=names,
            )
    headings = sorted(
        {decision for path in specs for decision in spec_decisions(path)},
        key=lambda decision: (int(decision.rstrip(string.ascii_lowercase)), decision),
    )
    carries = (
        f"it carries Decision {', '.join(headings)}"
        if headings
        else "it has no numbered `Decision N` heading"
    )
    return Outcome(
        relative,
        citation,
        resolved=False,
        violation=True,
        target=None,
        candidates=names,
        message=f"{at} `{names[0]}` has no `Decision {citation.symbol}` heading; {carries}.",
    )


def _malformed_outcome(
    citation: Citation,
    relative: str,
    source: Path,
    corpus: Sequence[Path],
    index: dict[str, tuple[Path, ...]],
    *,
    require_file: bool,
) -> Outcome:
    """Report one ``MALFORMED_FORMS`` match: a violation in every corpus."""
    del corpus, require_file
    names = tuple(_relative(path) for path in candidate_files(citation.cited, source, index))
    form = MALFORMED_KINDS[citation.kind]
    return Outcome(
        relative,
        citation,
        resolved=False,
        violation=True,
        target=None,
        candidates=names,
        message=f"{relative}:{citation.line}: cites `{citation.text}` -- {form.fix}",
    )


def _refusal_outcome(
    citation: Citation,
    relative: str,
    source: Path,
    corpus: Sequence[Path],
    index: dict[str, tuple[Path, ...]],
    *,
    require_file: bool,
) -> Outcome:
    """Report one ``REFUSAL_FIXES`` spelling: a violation in every source that scans for it.

    An ``unread-head`` pinpoint and a ``pathless-symbol`` span are scanned for in
    first-party ``.py``, ``KANBAN.md`` and the spec corpus.
    """
    del source, corpus, index, require_file
    fix = REFUSAL_FIXES[citation.kind]
    return Outcome(
        relative,
        citation,
        resolved=False,
        violation=True,
        target=None,
        candidates=(),
        message=f"{relative}:{citation.line}: cites `{citation.text}` -- {fix}",
    )


def evaluate_source(
    source: Path,
    corpus: Sequence[Path],
    index: dict[str, tuple[Path, ...]],
    *,
    require_file: bool,
    substrings: bool = False,
) -> list[Outcome]:
    """Return one ``Outcome`` per citation found in ``source``.

    Args:
        source: The file whose citations are checked.
        corpus: Every first-party ``.py`` file, for the "now lives in" hint.
        index: ``suffix_index`` over ``corpus``.
        require_file: Fail a citation whose file half resolves to nothing.
            ``False`` (the board and the spec corpus) also reads a code-span or
            reference-link head before a pinpoint or a `` `::Symbol` `` span
            (``CODE_SPAN_SUBSTRING_RE``, ``CODE_SPAN_SYMBOL_RE``). A pinpoint
            behind a head no resolver reads, and a `` `::Symbol` `` span no
            citation reads (``pathless-symbol``), fail in a ``.py`` source and
            where this is ``False``; a fail-closed markdown file ``--paths`` names
            (a standing doc) is left unread.
        substrings: Also check ``#"substring"`` pinpoints.

    Returns:
        The outcomes in source order.

    Raises:
        CitationCheckError: ``source`` cannot be read.

    """
    relative = _relative(source)
    try:
        text = source.read_text(encoding="utf-8-sig")
    except (OSError, UnicodeDecodeError) as error:
        raise CitationCheckError(f"{relative}: {error}") from error
    resolve = {
        KIND_SUBSTRING: _substring_outcome,
        KIND_DECISION: _decision_outcome,
        **dict.fromkeys(REFUSAL_FIXES, _refusal_outcome),
        **dict.fromkeys(MALFORMED_KINDS, _malformed_outcome),
    }
    return [
        resolve.get(citation.kind, _symbol_outcome)(
            citation,
            relative,
            source,
            corpus,
            index,
            require_file=require_file,
        )
        for citation in iter_citation_records(
            text,
            substrings=substrings,
            unread_heads=source.suffix == ".py" or not require_file,
            code_span_heads=not require_file,
        )
    ]


def check_source(
    source: Path,
    corpus: Sequence[Path],
    index: dict[str, tuple[Path, ...]],
    *,
    require_file: bool,
) -> tuple[list[str], int]:
    """Return ``(violations, citations checked)`` for one file.

    ``require_file`` fails a citation whose file half resolves to nothing. It is on
    for first-party ``.py`` sources and off for the board, where a card may cite a
    file that is planned or upstream.
    """
    outcomes = evaluate_source(source, corpus, index, require_file=require_file)
    violations = [outcome.message for outcome in outcomes if outcome.message is not None]
    return violations, len(outcomes)


class _Args(argparse.Namespace):
    """The parsed command line: one field per ``parse_args`` argument."""

    check: bool
    paths: list[str] | None
    cited_by: str | None
    json: bool
    substrings: bool


def parse_args(argv: Sequence[str]) -> _Args:
    """Parse CLI arguments."""
    parser = argparse.ArgumentParser(
        description="Resolve every path::Symbol source reference against the tree.",
    )
    _ = parser.add_argument(
        "--check",
        action="store_true",
        help="Accepted for parity with the other gates; the run is always read-only.",
    )
    scope = parser.add_mutually_exclusive_group()
    _ = scope.add_argument(
        "--paths",
        nargs="+",
        metavar="PATH",
        help="Check only the citations in these files; resolution still uses the whole tree.",
    )
    _ = scope.add_argument(
        "--cited-by",
        metavar="PATH[::Symbol]",
        help="List every citer of this path or symbol, gate corpus plus standing docs/.",
    )
    _ = parser.add_argument(
        "--json",
        action="store_true",
        help="Print every citation as JSON on stdout; the summary line goes to stderr.",
    )
    _ = parser.add_argument(
        "--substrings",
        action="store_true",
        help='Also check `path::Symbol #"text"` and `path #"text"` pinpoints.',
    )
    return parser.parse_args(argv, namespace=_Args())


def _named_sources(paths: Sequence[str]) -> list[tuple[Path, bool]]:
    """Resolve ``--paths`` into ``(file, require_file)`` pairs.

    Raises:
        CitationCheckError: A named path is missing or outside the repo.

    """
    named: list[tuple[Path, bool]] = []
    specs = set(iter_spec_sources())
    for raw in paths:
        path = _repo_path(raw)
        if not path.is_file():
            raise CitationCheckError(f"{raw}: no such file.")
        entry = (path, _relative(path) not in MARKDOWN_SOURCES and path not in specs)
        if entry not in named:
            named.append(entry)
    return named


def _repo_path(raw: str) -> Path:
    """Return ``raw`` as an absolute path inside the repo.

    Raises:
        CitationCheckError: ``raw`` lies outside the repo.

    """
    given = Path(raw)
    if given.is_absolute():
        path = given.resolve()
    elif (REPO_ROOT / given).exists() or not (Path.cwd() / given).exists():
        path = (REPO_ROOT / given).resolve()
    else:
        path = (Path.cwd() / given).resolve()
    root = REPO_ROOT.resolve()
    if not path.is_relative_to(root):
        raise CitationCheckError(f"{raw}: outside the repository at {REPO_ROOT}.")
    return REPO_ROOT / path.relative_to(root)


def _gate_sources(corpus: Sequence[Path]) -> list[tuple[Path, bool]]:
    """Return the CI corpus as ``(file, require_file)`` pairs.

    Raises:
        CitationCheckError: A gated markdown source is missing, or the spec corpus
            is empty (a moved or renamed spec tree would otherwise pass by checking
            nothing).

    """
    sources = [(path, True) for path in corpus if _relative(path) not in SYNTHETIC_SOURCES]
    for name in MARKDOWN_SOURCES:
        markdown = REPO_ROOT / name
        if not markdown.is_file():
            raise CitationCheckError(f"{name} is missing; the citation gate expects it.")
        sources.append((markdown, False))
    specs = iter_spec_sources()
    if not specs:
        globs = " / ".join(SPEC_GLOBS)
        raise CitationCheckError(f"No spec sources match {globs}; the citation gate expects them.")
    sources.extend((path, False) for path in specs)
    return sources


def _report(outcomes: Sequence[Outcome], scope: str, *, as_json: bool) -> int:
    """Print the check result and return its exit code."""
    violations = [outcome.message for outcome in outcomes if outcome.violation and outcome.message]
    warnings = [outcome.warning for outcome in outcomes if outcome.warning]
    checked = len(outcomes)
    if violations:
        summary = (
            f"FAIL: {len(violations)} unresolvable citation(s) of {checked} checked ({scope}):"
        )
    else:
        summary = f"OK: {checked} citations resolve ({scope})."
    if as_json:
        payload = {
            "checked": checked,
            "violations": len(violations),
            "warnings": len(warnings),
            "scope": scope,
            "citations": [outcome.as_json() for outcome in outcomes],
        }
        print(json.dumps(payload, indent=2))
        print(summary.removesuffix(":"), file=sys.stderr)
        return 1 if violations else 0
    print(summary)
    for violation in violations:
        print(f"  - {violation}")
    if warnings:
        print(f"WARN: {len(warnings)} ambiguous pinpoint(s):")
        for warning in warnings:
            print(f"  - {warning}")
    if violations:
        print(
            "\nFix: repoint the citation at the symbol's current home, or delete it. "
            "AGENTS.md source-refs rule -- renaming a symbol means grep-sweeping `::OldName` in "
            "the same change.",
        )
        return 1
    return 0


def _parse_target(spec: str) -> tuple[Path, str, str | None]:
    """Split a ``--cited-by`` argument into ``(file, relative path, symbol)``.

    Raises:
        CitationCheckError: The symbol half is not a dotted identifier.

    """
    raw, separator, symbol = spec.partition("::")
    if separator and not re.fullmatch(r"[A-Za-z_][\w]*(\.[A-Za-z_][\w]*)*", symbol):
        raise CitationCheckError(f"{spec}: `::` must be followed by a dotted symbol name.")
    path = _repo_path(raw)
    return path, _relative(path), symbol or None


def _cites_target(
    citation: Citation,
    candidates: Sequence[Path],
    target: Path,
    relative: str,
    symbol: str | None,
) -> bool:
    """Return whether ``citation`` cites ``target`` (and ``symbol`` when given)."""
    if target.is_file():
        names_file = target in candidates
    else:
        # A deleted or moved target has no candidates; match its spelled path.
        names_file = relative == citation.cited or relative.endswith("/" + citation.cited)
    if not names_file:
        return False
    if symbol is None:
        return True
    if citation.symbol is not None:
        return citation.symbol == symbol or citation.symbol.startswith(symbol + ".")
    if citation.kind != KIND_SUBSTRING or target.suffix != ".py" or not target.is_file():
        return False
    lines = target.read_text(encoding="utf-8-sig", errors="replace").splitlines()
    return any(
        (citation.substring or "") in "\n".join(lines[start - 1 : end])
        for start, end, _ in module_spans(target).get(symbol, ())
    )


def cited_by(spec: str, *, as_json: bool) -> int:
    """Print every citer of ``spec`` (``PATH[::Symbol]``) and return ``0``.

    Args:
        spec: The cited path, optionally ``::`` and a dotted symbol.
        as_json: Print the rows as JSON on stdout, summary on stderr.

    Returns:
        ``0``; the listing is a query, not a gate.

    """
    target, relative, symbol = _parse_target(spec)
    corpus = iter_python_sources()
    index = suffix_index(corpus)
    sources = [(path, True, require) for path, require in _gate_sources(corpus)]
    sources.extend((path, False, True) for path in iter_standing_docs())
    rows: list[tuple[Outcome, bool]] = []
    for source, in_gate, require_file in sources:
        for outcome in evaluate_source(
            source,
            corpus,
            index,
            require_file=require_file,
            substrings=True,
        ):
            candidates = [REPO_ROOT / name for name in outcome.candidates]
            if _cites_target(outcome.citation, candidates, target, relative, symbol):
                rows.append((outcome, in_gate and outcome.citation.kind != KIND_SUBSTRING))
    gated = sum(1 for _, is_gated in rows if is_gated)
    unresolved = sum(1 for outcome, _ in rows if not outcome.resolved)
    summary = (
        f"{len(rows)} citing site(s) of `{spec}` ({gated} gated, {len(rows) - gated} "
        f"ungated, {unresolved} unresolved) across {len(sources)} file(s) searched."
    )
    if as_json:
        records = [{**outcome.as_json(), "gated": is_gated} for outcome, is_gated in rows]
        print(json.dumps({"target": spec, "citers": records}, indent=2))
        print(summary, file=sys.stderr)
        return 0
    for outcome, is_gated in rows:
        status = "resolved" if outcome.resolved else "unresolved"
        if len(outcome.candidates) > 1:
            status += f", ambiguous ({len(outcome.candidates)} candidates)"
        print(
            f"{outcome.source}:{outcome.citation.line}: `{outcome.citation.text}` "
            f"[{'gated' if is_gated else 'ungated'}] {status} ({outcome.citation.kind})",
        )
    print(summary)
    return 0


def main(argv: Sequence[str] | None = None) -> int:
    """Sweep the corpus and report every citation whose target no longer exists."""
    args = parse_args(sys.argv[1:] if argv is None else argv)
    if args.cited_by is not None:
        return cited_by(args.cited_by, as_json=args.json)
    corpus = iter_python_sources()
    if not corpus:
        raise CitationCheckError(f"No .py sources found under {REPO_ROOT}.")
    index = suffix_index(corpus)

    paths = args.paths
    named = paths is not None
    sources = _named_sources(paths) if paths is not None else _gate_sources(corpus)
    outcomes: list[Outcome] = []
    checked = {"py": 0, "board": 0, "spec": 0}
    for source, require_file in sources:
        found = evaluate_source(
            source,
            corpus,
            index,
            require_file=require_file,
            substrings=args.substrings,
        )
        outcomes.extend(found)
        if source.suffix == ".py":
            bucket = "py"
        elif _relative(source) in MARKDOWN_SOURCES:
            bucket = "board"
        else:
            bucket = "spec"
        checked[bucket] += sum(1 for item in found if item.citation.kind != KIND_SUBSTRING)

    pinpoints = sum(1 for item in outcomes if item.citation.kind == KIND_SUBSTRING)
    if named:
        scope = f"{len(outcomes)} in {len(sources)} named file(s)"
    else:
        spec_files = sum(
            1
            for source, _ in sources
            if source.suffix != ".py" and _relative(source) not in MARKDOWN_SOURCES
        )
        scope = (
            f"{checked['py']} in {len(corpus)} .py files, {checked['board']} in KANBAN.md, "
            f"{checked['spec']} in {spec_files} spec files"
        )
    if args.substrings:
        scope += f"; {pinpoints} of them substring pinpoints"
    return _report(outcomes, scope, as_json=args.json)


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except CitationCheckError as error:
        print(error, file=sys.stderr)
        raise SystemExit(2) from error

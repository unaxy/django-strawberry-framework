"""Script tests for the ``path::Symbol`` citation gate.

Repo tooling: these rows pin ``scripts/check_citations.py`` (symbol resolution,
the function-body, dunder and wrapped-line rules, the ``--paths`` / ``--json`` /
``--substrings`` / ``--cited-by`` reviewer flags, and the default gate's exit
codes). A CLI that reads source text has no ``/graphql/`` wire shape, so there is
no live sibling in ``examples/fakeshop/test_query/``.

``REPO_ROOT`` (here and in ``scripts/check_trailing_commas.py``, whose
``[tool.ruff] extend-exclude`` names the gate skips) is monkeypatched to a
``tmp_path`` fake tree with its own ``pyproject.toml``, so no row reads the real
repository. The fake tree is not a git checkout: ``git_visible_scope`` is
monkeypatched to ``None`` (no git) unless a row hands it a scope of its own.
"""

import textwrap
from collections.abc import Iterator
from pathlib import Path

import pytest

from scripts import check_citations, check_trailing_commas
from tests._idioms import json_at, json_list, json_loads, json_object

MODULE = '''\
"""Fixture module."""

import os as operating_system

LIMIT = 3
__all__ = ["Widget", "build"]


class Widget:
    """A widget."""

    size: int = 1

    def __init_subclass__(cls, **kwargs):
        super().__init_subclass__(**kwargs)

    def render(self):
        rendered_markup = "<widget/>"
        return rendered_markup


def build(count):
    scratch_total = count * 2

    def inner_factory():
        return scratch_total

    return inner_factory
'''


def _write(root: Path, relative: str, text: str) -> Path:
    path = root / relative
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(textwrap.dedent(text), encoding="utf-8")
    return path


@pytest.fixture
def tree(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Path]:
    """Build a fake repo with the four source trees, a board, an archived spec and docs.

    Its ``pyproject.toml`` names ``hunt-ws`` in ``[tool.ruff] extend-exclude``, read
    through ``scripts/check_trailing_commas.py::ruff_excluded_names`` from this tree.
    """
    monkeypatch.setattr(check_citations, "REPO_ROOT", tmp_path)
    monkeypatch.setattr(check_trailing_commas, "REPO_ROOT", tmp_path)
    monkeypatch.setattr(check_citations, "git_visible_scope", lambda: None)
    check_trailing_commas.git_visible_scope.cache_clear()
    check_citations._OTHER_FILE_INDEX.clear()
    _write(
        tmp_path,
        "pyproject.toml",
        '[tool.ruff]\nline-length = 99\nextend-exclude = ["hunt-ws"]\n',
    )
    for name in check_citations.SOURCE_TREES:
        (tmp_path / name).mkdir(parents=True)
    _write(tmp_path, "django_strawberry_framework/widgets.py", MODULE)
    _write(tmp_path, "KANBAN.md", "# Board\n")
    _write(tmp_path, "docs/SPECS/spec-000-fixture.md", "# Spec\n")
    check_trailing_commas.ruff_excluded_names.cache_clear()
    yield tmp_path
    check_trailing_commas.ruff_excluded_names.cache_clear()
    check_trailing_commas.git_visible_scope.cache_clear()
    check_citations._OTHER_FILE_INDEX.clear()


def _scope_ignoring(root: Path, *ignored: str) -> tuple[frozenset[str], frozenset[str]]:
    """The ``git_visible_scope`` answer for ``root`` were each ``ignored`` path git-ignored."""
    files = frozenset(
        relative
        for path in root.rglob("*")
        if path.is_file()
        for relative in (path.relative_to(root).as_posix(),)
        if not any(relative == name or relative.startswith(f"{name}/") for name in ignored)
    )
    directories = frozenset(
        "/".join(Path(path).parts[:depth])
        for path in files
        for depth in range(1, len(Path(path).parts))
    )
    return files, directories


def _cite(
    root: Path,
    text: str,
    name: str = "tests/test_citer.py",
) -> list[check_citations.Outcome]:
    """Write one citing source and return its checked outcomes."""
    source = _write(root, name, text)
    corpus = check_citations.iter_python_sources()
    index = check_citations.suffix_index(corpus)
    return check_citations.evaluate_source(
        source,
        corpus,
        index,
        require_file=True,
        substrings=True,
    )


def _verdicts(outcomes: list[check_citations.Outcome]) -> list[tuple[str, bool]]:
    return [(outcome.citation.text, outcome.resolved) for outcome in outcomes]


@pytest.mark.parametrize("name", check_citations.LOOSE_SOURCES)
def test_a_module_outside_every_tree_is_swept(
    tree: Path,
    name: str,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """A rotted citation in a first-party module no source tree holds fails the gate."""
    _write(tree, name, '"""See ``django_strawberry_framework/widgets.py::Gone``."""\n')
    assert check_citations.main(["--check"]) == 1
    assert f"{name}:1" in capsys.readouterr().out


def test_module_and_class_scope_bindings_resolve(tree: Path) -> None:
    outcomes = _cite(
        tree,
        """\
        # widgets.py::Widget widgets.py::Widget.render widgets.py::Widget.size
        # widgets.py::LIMIT widgets.py::operating_system widgets.py::build
        """,
    )
    assert all(resolved for _, resolved in _verdicts(outcomes))
    assert len(outcomes) == 6


def test_a_function_local_variable_is_not_citable(tree: Path) -> None:
    outcomes = _cite(
        tree,
        """\
        # widgets.py::scratch_total widgets.py::build.scratch_total
        # widgets.py::rendered_markup widgets.py::Widget.render.rendered_markup
        """,
    )
    assert _verdicts(outcomes) == [
        ("widgets.py::scratch_total", False),
        ("widgets.py::build.scratch_total", False),
        ("widgets.py::rendered_markup", False),
        ("widgets.py::Widget.render.rendered_markup", False),
    ]


def test_a_nested_def_inside_a_function_stays_citable(tree: Path) -> None:
    outcomes = _cite(tree, "# widgets.py::inner_factory widgets.py::build.inner_factory\n")
    assert _verdicts(outcomes) == [
        ("widgets.py::inner_factory", True),
        ("widgets.py::build.inner_factory", True),
    ]


BLOCKS_MODULE = """\
try:
    from fast_backend import accelerate
except ImportError:
    FALLBACK_LIMIT = 1


def outer(value):
    with open(value) as handle:
        def in_with():
            return handle
        block_local = 2
    for _ in range(value):
        class InFor:
            pass
    match value:
        case 1:
            def in_case():
                return block_local
"""


def test_a_name_bound_inside_a_compound_block_is_citable_and_a_local_still_is_not(
    tree: Path,
) -> None:
    _write(tree, "django_strawberry_framework/blocks.py", BLOCKS_MODULE)
    outcomes = _cite(
        tree,
        """\
        # blocks.py::FALLBACK_LIMIT blocks.py::outer.in_with blocks.py::outer.InFor
        # blocks.py::outer.in_case blocks.py::outer.block_local
        """,
    )
    assert _verdicts(outcomes) == [
        ("blocks.py::FALLBACK_LIMIT", True),
        ("blocks.py::outer.in_with", True),
        ("blocks.py::outer.InFor", True),
        ("blocks.py::outer.in_case", True),
        ("blocks.py::outer.block_local", False),
    ]


def test_a_dunder_is_resolved_as_one_symbol_not_skipped_as_a_family(tree: Path) -> None:
    outcomes = _cite(
        tree,
        """\
        # widgets.py::__all__ widgets.py::Widget.__init_subclass__
        # widgets.py::Widget.__post_init__ widgets.py::Widget.re_ widgets.py::Widget.
        """,
    )
    assert [(o.citation.text, o.citation.kind, o.resolved) for o in outcomes] == [
        ("widgets.py::__all__", "dunder", True),
        ("widgets.py::Widget.__init_subclass__", "dunder", True),
        ("widgets.py::Widget.__post_init__", "dunder", False),
    ]


def test_a_citation_wrapped_after_the_double_colon_is_joined(tree: Path) -> None:
    outcomes = _cite(
        tree,
        """\
        # See ``django_strawberry_framework/widgets.py::
        #   Widget.render`` and ``widgets.py::``
        #   ``missing_symbol`` for the contract.
        """,
    )
    assert [(o.citation.line, o.citation.text, o.resolved) for o in outcomes] == [
        (1, "django_strawberry_framework/widgets.py::Widget.render", True),
        (2, "widgets.py::missing_symbol", False),
    ]


def test_a_citation_wrapped_inside_its_path_is_joined_once(tree: Path) -> None:
    outcomes = _cite(
        tree,
        """\
        # the helper in django_strawberry_framework/
        #   widgets.py::build is shared.
        """,
    )
    assert [(o.citation.line, o.citation.text) for o in outcomes] == [
        (1, "django_strawberry_framework/widgets.py::build"),
    ]
    assert outcomes[0].resolved


@pytest.mark.usefixtures("tree")
def test_iter_citations_keeps_its_tuple_shape() -> None:
    text = "# widgets.py::build and widgets.py::\n#   LIMIT\n"
    assert list(check_citations.iter_citations(text)) == [
        (1, "widgets.py", "build"),
        (1, "widgets.py", "LIMIT"),
    ]


def test_default_run_gates_the_corpus_and_board(
    tree: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    _write(tree, "tests/test_citer.py", "# widgets.py::build\n")
    _write(tree, "KANBAN.md", "planned `later.py::Thing`, real `widgets.py::Widget`\n")
    assert check_citations.main([]) == 0
    assert capsys.readouterr().out == (
        "OK: 3 citations resolve (1 in 2 .py files, 2 in KANBAN.md, 0 in 1 spec files).\n"
    )
    _write(tree, "examples/broken.py", "# widgets.py::gone\n")
    assert check_citations.main(["--check"]) == 1
    out = capsys.readouterr().out
    assert out.startswith("FAIL: 1 unresolvable citation(s) of 4 checked")
    assert "examples/broken.py:1: cites `widgets.py::gone`" in out


def test_paths_checks_only_the_named_files(tree: Path, capsys: pytest.CaptureFixture[str]) -> None:
    _write(tree, "tests/test_good.py", "# widgets.py::build widgets.py::LIMIT\n")
    _write(tree, "tests/test_bad.py", "# widgets.py::gone\n")
    _write(tree, "docs/notes.md", "cites `widgets.py::Widget` and `nowhere.py::X`\n")

    assert check_citations.main(["--paths", "tests/test_good.py"]) == 0
    assert capsys.readouterr().out == "OK: 2 citations resolve (2 in 1 named file(s)).\n"

    assert check_citations.main(["--paths", "docs/notes.md"]) == 1
    out = capsys.readouterr().out
    assert out.startswith("FAIL: 1 unresolvable citation(s) of 2 checked (2 in 1 named file(s))")
    assert "nowhere.py::X` -- no such file" in out


@pytest.mark.usefixtures("tree")
def test_paths_refuses_a_missing_file() -> None:
    with pytest.raises(check_citations.CitationCheckError, match="no such file"):
        check_citations.main(["--paths", "tests/absent.py"])


def test_json_reports_every_citation_with_its_verdict(
    tree: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    _write(tree, "tests/test_citer.py", "# widgets.py::build widgets.py::Widget.gone\n")
    assert check_citations.main(["--paths", "tests/test_citer.py", "--json"]) == 1
    captured = capsys.readouterr()
    payload = json_object(json_loads(captured.out))
    assert captured.err.startswith("FAIL: 1 unresolvable citation(s) of 2 checked")
    assert (payload["checked"], payload["violations"]) == (2, 1)
    ok, bad = map(json_object, json_list(payload, "citations"))
    assert ok["file"] == "tests/test_citer.py"
    assert (ok["symbol"], ok["kind"], ok["resolved"]) == ("build", "symbol", True)
    assert ok["target"] == "django_strawberry_framework/widgets.py"
    assert (bad["resolved"], bad["violation"], bad["target"]) == (False, True, None)
    assert bad["now_lives_in"] == []


def test_json_hint_names_where_a_moved_symbol_now_lives(
    tree: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    _write(tree, "tests/helpers.py", "def relocated():\n    pass\n")
    _write(tree, "tests/test_citer.py", "# widgets.py::relocated\n")
    check_citations.main(["--paths", "tests/test_citer.py", "--json"])
    (record,) = map(json_object, json_list(json_loads(capsys.readouterr().out), "citations"))
    assert record["now_lives_in"] == ["tests/helpers.py"]


def test_substrings_are_off_by_default(tree: Path, capsys: pytest.CaptureFixture[str]) -> None:
    _write(tree, "tests/test_citer.py", '# widgets.py::build #"not in the body"\n')
    assert check_citations.main(["--paths", "tests/test_citer.py"]) == 0
    assert capsys.readouterr().out == "OK: 1 citations resolve (1 in 1 named file(s)).\n"


def test_substring_pinpoints_resolve_inside_the_symbol_or_the_file(tree: Path) -> None:
    _write(tree, "docs/guide.md", "## Coverage rule\nText.\n")
    outcomes = _cite(
        tree,
        """\
        # widgets.py::build #"scratch_total = count * 2"
        # widgets.py::Widget.render #"scratch_total = count * 2"
        # widgets.py #"LIMIT = 3"
        # docs/guide.md #"Coverage rule"
        # docs/guide.md #"Retired heading"
        # widgets.py::build #"return"
        """,
    )
    pinpoints = [o for o in outcomes if o.citation.kind == "substring"]
    assert [(o.citation.line, o.resolved) for o in pinpoints] == [
        (1, True),
        (2, False),
        (3, True),
        (4, True),
        (5, False),
        (6, True),
    ]
    outside, missing = pinpoints[1], pinpoints[4]
    assert outside.hint == ("django_strawberry_framework/widgets.py::build",)
    assert missing.hint == ()
    assert pinpoints[5].warning is not None
    assert all(o.warning is None for o in pinpoints[:5])


def test_a_pinpoint_never_resolves_through_a_ruff_excluded_tree(tree: Path) -> None:
    """A ``hunt-ws/`` copy of a doc the repo lacks resolves nothing; another tree's copy does."""
    _write(tree, "hunt-ws/copy/docs/guide.md", "## Coverage rule\n")
    _write(tree, "kept/copy/docs/guide.md", "## Kept heading\n")
    outcomes = _cite(
        tree,
        """\
        # docs/guide.md #"Coverage rule"
        # docs/guide.md #"Kept heading"
        """,
    )
    pinpoints = [o for o in outcomes if o.citation.kind == "substring"]
    assert [(o.citation.line, o.resolved) for o in pinpoints] == [(1, False), (2, True)]


def test_a_pinpoint_never_resolves_through_a_git_ignored_tree(
    tree: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """An ignored ``scratch/`` copy, or an ignored file in a visible directory, resolves nothing."""
    _write(tree, "scratch/copy/docs/guide.md", "## Coverage rule\n")
    _write(tree, "kept/copy/docs/guide.md", "## Kept heading\n")
    _write(tree, "kept/copy/docs/local.md", "## Local heading\n")
    monkeypatch.setattr(
        check_citations,
        "git_visible_scope",
        lambda: _scope_ignoring(tree, "scratch", "kept/copy/docs/local.md"),
    )
    outcomes = _cite(
        tree,
        """\
        # docs/guide.md #"Coverage rule"
        # docs/guide.md #"Kept heading"
        # docs/local.md #"Local heading"
        """,
    )
    pinpoints = [o for o in outcomes if o.citation.kind == "substring"]
    assert [(o.citation.line, o.resolved) for o in pinpoints] == [
        (1, False),
        (2, True),
        (3, False),
    ]


def test_without_git_every_unpruned_tree_is_indexed(tree: Path) -> None:
    """With no git answer (an unpacked sdist) the walk filters nothing it does not prune."""
    _write(tree, "scratch/copy/docs/guide.md", "## Coverage rule\n")
    _write(tree, "tests/lib/evidence.py", "def only_in_ignored():\n    return 1\n")
    outcomes = _cite(tree, '# docs/guide.md #"Coverage rule"\n')
    pinpoints = [o for o in outcomes if o.citation.kind == "substring"]
    assert [(o.citation.line, o.resolved) for o in pinpoints] == [(1, True)]
    assert tree / "tests/lib/evidence.py" in check_citations.iter_python_sources()


def test_a_python_file_under_a_git_ignored_tree_is_not_first_party_source(
    tree: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A ``.py`` git ignores, alone or under an ignored directory, is outside the corpus."""
    _write(tree, "tests/lib/evidence.py", "def only_in_ignored():\n    return 1\n")
    _write(tree, "tests/kept/evidence.py", "def kept_symbol():\n    return 1\n")
    _write(tree, "tests/kept/local.py", "def only_local():\n    return 1\n")
    monkeypatch.setattr(
        check_citations,
        "git_visible_scope",
        lambda: _scope_ignoring(tree, "tests/lib", "tests/kept/local.py"),
    )
    corpus = check_citations.iter_python_sources()

    assert tree / "tests/kept/evidence.py" in corpus
    assert tree / "tests/lib/evidence.py" not in corpus
    assert tree / "tests/kept/local.py" not in corpus


def test_a_python_file_under_a_ruff_excluded_tree_is_not_first_party_source(tree: Path) -> None:
    """A nested ``hunt-ws/`` copy is outside the corpus, so a symbol only it defines fails."""
    _write(tree, "tests/hunt-ws/copy/evidence.py", "def only_in_copy():\n    return 1\n")
    _write(tree, "tests/kept/evidence.py", "def kept_symbol():\n    return 1\n")
    corpus = check_citations.iter_python_sources()
    outcomes = _cite(
        tree,
        """\
        # evidence.py::only_in_copy
        # evidence.py::kept_symbol
        """,
    )

    assert tree / "tests/kept/evidence.py" in corpus
    assert not any("hunt-ws" in path.parts for path in corpus)
    assert [(o.citation.line, o.resolved) for o in outcomes] == [(1, False), (2, True)]


def test_substrings_flag_fails_the_run_and_warns_on_ambiguity(
    tree: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    _write(
        tree,
        "tests/test_citer.py",
        '# widgets.py::build #"return"\n# widgets.py::build #"retired text"\n',
    )
    assert check_citations.main(["--paths", "tests/test_citer.py", "--substrings"]) == 1
    out = capsys.readouterr().out
    assert out.startswith(
        "FAIL: 1 unresolvable citation(s) of 4 checked "
        "(4 in 1 named file(s); 2 of them substring pinpoints):",
    )
    assert 'widgets.py::build #"retired text"` -- the quoted text does not occur' in out
    assert "WARN: 1 ambiguous pinpoint(s):" in out


def test_a_pinpoint_wrapped_across_a_line_break_is_a_finding(tree: Path) -> None:
    outcomes = _cite(
        tree,
        """\
        # widgets.py::build #"scratch_total =
        #   count * 2" doubles the count; widgets.py #"LIMIT = 3" closes.
        # django/db/models/query.py #"reuse_all=
        #   True" wraps an upstream pinpoint.
        marker = '#"'  # widgets.py #"
        heading = '#"' + "x"
        """,
    )
    assert [(o.citation.line, o.citation.kind, o.citation.text) for o in outcomes] == [
        (1, "symbol", "widgets.py::build"),
        (1, "wrapped-pinpoint", 'widgets.py::build #"scratch_total ='),
        (2, "substring", 'widgets.py #"LIMIT = 3"'),
        (3, "wrapped-pinpoint", 'django/db/models/query.py #"reuse_all='),
        (5, "wrapped-pinpoint", 'widgets.py #"'),
    ]
    assert [o.citation.kind for o in outcomes if o.violation] == ["wrapped-pinpoint"] * 3
    assert "no closing quote on its line" in (outcomes[1].message or "")


def test_a_wrapped_pinpoint_fails_the_default_run_in_every_corpus(
    tree: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    _write(tree, "tests/test_citer.py", '# widgets.py::build #"scratch_total\n#   = count"\n')
    _write(tree, "KANBAN.md", 'planned `later.md #"Retired\nheading"`\n')
    assert check_citations.main(["--check"]) == 1
    out = capsys.readouterr().out
    assert out.startswith(
        "FAIL: 2 unresolvable citation(s) of 3 checked "
        "(2 in 2 .py files, 1 in KANBAN.md, 0 in 1 spec files):",
    )
    assert 'tests/test_citer.py:1: cites `widgets.py::build #"scratch_total` --' in out
    assert 'KANBAN.md:1: cites `later.md #"Retired` --' in out


def test_a_pinpoint_behind_a_head_the_gate_cannot_read_fails_in_first_party_python(
    tree: Path,
) -> None:
    outcomes = _cite(
        tree,
        """\
        # spec-000 #"Spec" is unread; spec-000-fixture.md #"Spec" resolves.
        # Decision 2 #"Spec" and ``widgets.py::build`` #"scratch_total" are unread too;
        # (#"LIMIT = 3") has no head at all, and widgets.py::build
        # #"scratch_total = count * 2" joins its head across the break.
        heading = "#" if True else "##"
        marker = '#"'  # a ``#"..."`` pinpoint names the form, ${x#"~/"} trims a path
        """,
    )
    assert [
        (
            o.citation.line,
            o.citation.kind,
            o.citation.text,
            o.resolved,
        )
        for o in outcomes
    ] == [
        (
            1,
            "unread-head",
            '#"Spec"',
            False,
        ),
        (
            1,
            "substring",
            'spec-000-fixture.md #"Spec"',
            True,
        ),
        (
            2,
            "unread-head",
            '#"Spec"',
            False,
        ),
        (
            2,
            "symbol",
            "widgets.py::build",
            True,
        ),
        (
            2,
            "unread-head",
            '#"scratch_total"',
            False,
        ),
        (
            3,
            "unread-head",
            '#"LIMIT = 3"',
            False,
        ),
        (
            3,
            "symbol",
            "widgets.py::build",
            True,
        ),
        (
            3,
            "substring",
            'widgets.py::build #"scratch_total = count * 2"',
            True,
        ),
    ]
    assert [o.violation for o in outcomes if o.citation.kind == "unread-head"] == [True] * 4
    assert "Restate it as `path #" in (outcomes[0].message or "")


UNREAD_MARKDOWN_HEADS = """\
spec-000 #"Spec" and [Decision 1](#decision-1) #"Spec" name no file;
[`::build`][widgets] #"scratch_total" names a symbol with no path;
[`upstream widgets.py`][up] #"LIMIT = 3" opens its span before the path;
the entry at #"Spec" is prose, and a `#"..."` span names the form.
[`widgets.py::build`][widgets] #"scratch_total" is read.
"""


@pytest.mark.parametrize("name", ["KANBAN.md", "docs/SPECS/spec-001-later.md"])
def test_a_pinpoint_behind_a_head_the_gate_cannot_read_fails_on_the_board_and_in_specs(
    tree: Path,
    name: str,
) -> None:
    source = _write(tree, name, UNREAD_MARKDOWN_HEADS)
    corpus = check_citations.iter_python_sources()
    outcomes = check_citations.evaluate_source(
        source,
        corpus,
        check_citations.suffix_index(corpus),
        require_file=False,
        substrings=True,
    )
    assert [
        (
            o.citation.line,
            o.citation.kind,
            o.citation.text,
            o.violation,
        )
        for o in outcomes
        if o.citation.kind != "symbol"
    ] == [
        (
            1,
            "unread-head",
            '#"Spec"',
            True,
        ),
        (
            1,
            "unread-head",
            '#"Spec"',
            True,
        ),
        (
            2,
            "pathless-symbol",
            "::build",
            True,
        ),
        (
            2,
            "unread-head",
            '#"scratch_total"',
            True,
        ),
        (
            3,
            "unread-head",
            '#"LIMIT = 3"',
            True,
        ),
        (
            4,
            "unread-head",
            '#"Spec"',
            True,
        ),
        (
            5,
            "substring",
            'widgets.py::build #"scratch_total"',
            False,
        ),
    ]


def test_an_unread_head_is_no_finding_in_a_synthetic_source_or_a_named_standing_doc(
    tree: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    _write(
        tree,
        "scripts/check_citations.py",
        '"""Cites `path #"<line text>"` and `::build`."""\n',
    )
    _write(tree, "docs/README.md", 'spec-000 #"Spec" and `::build` stay ungated prose.\n')
    _write(tree, "tests/test_citer.py", '# spec-000-fixture.md #"Spec" resolves.\n')
    assert check_citations.main(["--check", "--substrings"]) == 0
    assert capsys.readouterr().out.startswith("OK: 1 citations resolve")
    assert check_citations.main(["--paths", "docs/README.md", "--substrings"]) == 0
    assert capsys.readouterr().out.startswith("OK: 0 citations resolve")
    _write(tree, "KANBAN.md", 'planned work keeps spec-000 #"Spec" as written\n')
    assert check_citations.main(["--check", "--substrings"]) == 1
    out = capsys.readouterr().out
    assert 'KANBAN.md:1: cites `#"Spec"` -- the gate reads no head' in out


CODE_SPAN_HEADS = """\
`widgets.py` #"LIMIT = 3", ``widgets.py::build`` #"scratch_total" resolve;
[`widgets.py`][widgets]`::build` #"scratch_total" read flush;
[`widgets.py`][widgets] #"retired text" rots, and [`widgets.py`][widgets] `::build`
#"rendered_markup" quotes another symbol's text.
[`upstream widgets.py`][up] #"retired text" opens its span before the path: no head.
"""


@pytest.mark.parametrize("name", ["KANBAN.md", "docs/SPECS/spec-001-later.md"])
def test_a_code_span_or_reference_link_head_is_read_on_the_board_and_in_specs(
    tree: Path,
    name: str,
) -> None:
    source = _write(tree, name, CODE_SPAN_HEADS)
    corpus = check_citations.iter_python_sources()
    outcomes = check_citations.evaluate_source(
        source,
        corpus,
        check_citations.suffix_index(corpus),
        require_file=False,
        substrings=True,
    )
    assert [
        (
            o.citation.line,
            o.citation.text,
            o.resolved,
            o.violation,
        )
        for o in outcomes
        if o.citation.kind == "substring"
    ] == [
        (
            1,
            'widgets.py #"LIMIT = 3"',
            True,
            False,
        ),
        (
            1,
            'widgets.py::build #"scratch_total"',
            True,
            False,
        ),
        (
            2,
            'widgets.py::build #"scratch_total"',
            True,
            False,
        ),
        (
            3,
            'widgets.py #"retired text"',
            False,
            True,
        ),
        (
            3,
            'widgets.py::build #"rendered_markup"',
            False,
            True,
        ),
    ]
    assert "does not occur in `widgets.py::build`" in (outcomes[-2].message or "")
    assert (outcomes[-1].citation.kind, outcomes[-1].violation) == ("unread-head", True)
    assert "pathless-symbol" not in {o.citation.kind for o in outcomes}


def test_a_code_span_head_stays_unread_in_first_party_python(tree: Path) -> None:
    text = "".join(f"# {line}\n" for line in CODE_SPAN_HEADS.splitlines())
    outcomes = _cite(tree, text)
    assert [o.citation.text for o in outcomes if o.citation.kind != "symbol"] == [
        '#"LIMIT = 3"',
        '#"scratch_total"',
        "::build",
        '#"scratch_total"',
        '#"retired text"',
        "::build",
        '#"rendered_markup"',
        '#"retired text"',
    ]
    assert all(o.citation.kind == "unread-head" for o in outcomes if o.citation.substring)


def test_a_code_span_head_with_a_quote_left_open_fails_on_the_board_and_in_specs(
    tree: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    # Line 3's head ends the line above its `#"`, which `WRAPPED_PINPOINT_RE` reads too:
    # the quote is reported once.
    _write(
        tree,
        "KANBAN.md",
        '`widgets.py` #"LIMIT =\n3" wraps its quote.\n`widgets.py`\n#"LIMIT =\n3" wraps after it.\n',
    )
    _write(
        tree,
        "docs/SPECS/spec-001-later.md",
        '# Later\n\n[`widgets.py`][widgets] `::build` #"scratch_total =\ncount * 2" wraps too.\n',
    )
    assert check_citations.main(["--check", "--substrings"]) == 1
    out = capsys.readouterr().out
    assert out.startswith("FAIL: 3 unresolvable citation(s) of 4 checked")
    assert 'KANBAN.md:1: cites `widgets.py #"LIMIT =` -- the quoted text has no closing' in out
    assert 'KANBAN.md:3: cites `widgets.py #"LIMIT =` -- the quoted text has no closing' in out
    assert 'docs/SPECS/spec-001-later.md:3: cites `widgets.py::build #"scratch_total =` --' in out


CODE_SPAN_SYMBOLS = """\
[`widgets.py`][widgets] `::build` and [`widgets.py`][widgets]`::Widget.render` resolve;
[`widgets.py`][widgets] `::retired` rots, as does [`widgets.py`][widgets]
`::Widget.retired` on the next line, and `widgets.py` `::gone` with no link.
[`notes.md`][notes] `::build` and `upstream widgets.py` `::build` name no `.py` path,
and `::build` alone, [`::build`][widgets], [`::build()`][widgets] and the family
[`::build_`][widgets] name no path. A span pair wrapped with no link, `widgets.py`
`::gone`, reads once; [`widgets.py::build`][widgets] `::gone` and
`widgets.py::build` `::gone` read only the symbol inside the path span, and
[`strawberry_django/optimizer.py`][up] `::optimize` continues an upstream path;
`\u2026::Widget.render()` cuts its path short.
"""


@pytest.mark.parametrize("name", ["KANBAN.md", "docs/SPECS/spec-001-later.md"])
def test_a_symbol_span_after_a_path_head_is_read_and_a_pathless_symbol_span_fails(
    tree: Path,
    name: str,
) -> None:
    source = _write(tree, name, CODE_SPAN_SYMBOLS)
    corpus = check_citations.iter_python_sources()
    outcomes = check_citations.evaluate_source(
        source,
        corpus,
        check_citations.suffix_index(corpus),
        require_file=False,
        substrings=True,
    )
    assert [
        (
            o.citation.line,
            o.citation.text,
            o.resolved,
            o.violation,
        )
        for o in outcomes
    ] == [
        (
            1,
            "widgets.py::build",
            True,
            False,
        ),
        (
            1,
            "widgets.py::Widget.render",
            True,
            False,
        ),
        (
            2,
            "widgets.py::retired",
            False,
            True,
        ),
        (
            2,
            "widgets.py::Widget.retired",
            False,
            True,
        ),
        (
            3,
            "widgets.py::gone",
            False,
            True,
        ),
        (
            4,
            "::build",
            False,
            True,
        ),
        (
            4,
            "::build",
            False,
            True,
        ),
        (
            5,
            "::build",
            False,
            True,
        ),
        (
            5,
            "::build",
            False,
            True,
        ),
        (
            5,
            "::build",
            False,
            True,
        ),
        (
            6,
            "::build_",
            False,
            True,
        ),
        (
            6,
            "widgets.py::gone",
            False,
            True,
        ),
        (
            7,
            "widgets.py::build",
            True,
            False,
        ),
        (
            7,
            "::gone",
            False,
            True,
        ),
        (
            8,
            "widgets.py::build",
            True,
            False,
        ),
        (
            8,
            "::gone",
            False,
            True,
        ),
        (
            10,
            "::Widget.render",
            False,
            True,
        ),
    ]
    assert {o.citation.kind for o in outcomes if o.citation.text.startswith("::")} == {
        "pathless-symbol",
    }
    assert {o.citation.kind for o in outcomes if not o.citation.text.startswith("::")} == {
        "symbol",
    }
    assert "Restate it as `path::Symbol`" in (outcomes[5].message or "")


def test_a_pathless_symbol_span_fails_in_first_party_python(tree: Path) -> None:
    # No code-span head is read in `.py`, so each `::Symbol` span but the one a path
    # ending the line above reads (`WRAPPED_COLON_RE`) fails, the upstream pair's too.
    text = "".join(f"# {line}\n" for line in CODE_SPAN_SYMBOLS.splitlines())
    assert [(o.citation.line, o.citation.text) for o in _cite(tree, text)] == [
        (1, "::build"),
        (1, "::Widget.render"),
        (2, "::retired"),
        (3, "::Widget.retired"),
        (3, "::gone"),
        (4, "::build"),
        (4, "::build"),
        (5, "::build"),
        (5, "::build"),
        (5, "::build"),
        (6, "::build_"),
        (6, "widgets.py::gone"),
        (7, "widgets.py::build"),
        (7, "::gone"),
        (8, "widgets.py::build"),
        (8, "::gone"),
        (9, "::optimize"),
        (10, "::Widget.render"),
    ]


UNREFUSED_SPANS = """\
`` [`::build`][widgets] `` and `` `::build` `` quote the spelling inside a longer span;
a cast ``::integer[]``, `::type[]`, a bare `::` and a set `::{build, render}`;
``::build` opens no span, and neither closes in
`::build`` this line;
`path::QualifiedName` names the form and is no citation.
"""


@pytest.mark.parametrize(
    "name",
    ["KANBAN.md", "docs/SPECS/spec-001-later.md", "django_strawberry_framework/citer.py"],
)
def test_a_span_that_is_no_pathless_symbol_is_not_refused(tree: Path, name: str) -> None:
    text = UNREFUSED_SPANS
    if name.endswith(".py"):
        text = "".join(f"# {line}\n" for line in text.splitlines())
    source = _write(tree, name, text)
    corpus = check_citations.iter_python_sources()
    outcomes = check_citations.evaluate_source(
        source,
        corpus,
        check_citations.suffix_index(corpus),
        require_file=name.endswith(".py"),
        substrings=True,
    )
    assert outcomes == []


BACKTICK_RUNS = """\
`a`` and `::build` here
``` `::build` x``
"""


@pytest.mark.parametrize(
    "name",
    ["KANBAN.md", "docs/SPECS/spec-001-later.md", "django_strawberry_framework/citer.py"],
)
def test_a_span_closes_only_at_a_backtick_run_of_its_own_length(tree: Path, name: str) -> None:
    # A one-backtick span runs past a two-backtick run, and a three-backtick run opens
    # no one- or two-backtick span (CommonMark code spans).
    text = BACKTICK_RUNS
    if name.endswith(".py"):
        text = "".join(f"# {line}\n" for line in text.splitlines())
    source = _write(tree, name, text)
    corpus = check_citations.iter_python_sources()
    outcomes = check_citations.evaluate_source(
        source,
        corpus,
        check_citations.suffix_index(corpus),
        require_file=name.endswith(".py"),
        substrings=True,
    )
    assert [(o.citation.line, o.citation.text, o.citation.kind) for o in outcomes] == [
        (2, "::build", "pathless-symbol"),
    ]


def test_a_pathless_symbol_span_fails_the_default_run(
    tree: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    _write(tree, "KANBAN.md", "- `::build` builds.\n")
    _write(
        tree,
        "docs/SPECS/spec-001-later.md",
        "# Later\n\n[`::build`][widgets] builds, and `\u2026::Widget.render()` renders.\n",
    )
    _write(tree, "django_strawberry_framework/citer.py", '"""Cites ``::build``."""\n')
    assert check_citations.main(["--check"]) == 1
    out = capsys.readouterr().out
    assert out.startswith("FAIL: 4 unresolvable citation(s) of 4 checked")
    assert "KANBAN.md:1: cites `::build` -- the span names its symbol with no path" in out
    assert "docs/SPECS/spec-001-later.md:3: cites `::build` --" in out
    assert "docs/SPECS/spec-001-later.md:3: cites `::Widget.render` --" in out
    assert "django_strawberry_framework/citer.py:1: cites `::build` --" in out
    _write(tree, "KANBAN.md", "- `widgets.py::build` builds.\n")
    _write(
        tree,
        "docs/SPECS/spec-001-later.md",
        "# Later\n\n[`widgets.py::build`][widgets] builds, and `widgets.py::Widget.render()`"
        " renders.\n",
    )
    _write(tree, "django_strawberry_framework/citer.py", '"""Cites ``widgets.py::build``."""\n')
    assert check_citations.main(["--check"]) == 0


def test_a_citation_wrapped_before_its_double_colon_is_joined(tree: Path) -> None:
    outcomes = _cite(
        tree,
        """\
        # the proof is ``django_strawberry_framework/widgets.py``
        #   ``::Widget.render``; ``widgets.py``
        #   ``::retired`` is gone.
        """,
    )
    assert [(o.citation.line, o.citation.text, o.resolved) for o in outcomes] == [
        (1, "django_strawberry_framework/widgets.py::Widget.render", True),
        (2, "widgets.py::retired", False),
    ]


def test_a_pinpoint_opening_the_comment_line_below_its_path_is_joined(tree: Path) -> None:
    outcomes = _cite(
        tree,
        """\
        # the count doubles at widgets.py::build
        # #"scratch_total = count * 2", and widgets.py
        # #"retired text" is gone; widgets.py::build
        # #"scratch_total
        #   = count" never closes.
        """,
    )
    assert [
        (
            o.citation.line,
            o.citation.kind,
            o.citation.text,
            o.resolved,
        )
        for o in outcomes
    ] == [
        (
            1,
            "symbol",
            "widgets.py::build",
            True,
        ),
        (
            1,
            "substring",
            'widgets.py::build #"scratch_total = count * 2"',
            True,
        ),
        (
            2,
            "substring",
            'widgets.py #"retired text"',
            False,
        ),
        (
            3,
            "symbol",
            "widgets.py::build",
            True,
        ),
        (
            3,
            "wrapped-pinpoint",
            'widgets.py::build #"scratch_total',
            False,
        ),
    ]


def test_a_path_split_after_a_slash_is_joined_or_a_finding(tree: Path) -> None:
    _write(tree, "docs/guide.md", "## Coverage rule\n")
    outcomes = _cite(
        tree,
        """\
        # `django_strawberry_framework/
        # widgets.py` holds the residue; django_strawberry_framework/
        #   widgets.py::build and docs/
        #   guide.md #"Coverage rule" are joined.
        """,
    )
    assert [
        (
            o.citation.line,
            o.citation.kind,
            o.citation.text,
            o.resolved,
        )
        for o in outcomes
    ] == [
        (
            1,
            "wrapped-path",
            "django_strawberry_framework/widgets.py",
            False,
        ),
        (
            2,
            "symbol",
            "django_strawberry_framework/widgets.py::build",
            True,
        ),
        (
            3,
            "substring",
            'docs/guide.md #"Coverage rule"',
            True,
        ),
    ]
    assert "split across a line break after a `/`" in (outcomes[0].message or "")


SPEC_WITH_DECISIONS = """\
# spec-001

### Decision 1 \u2014 First

### Decision 2: second

## [Decision 7a \u2014 Third][spec-001-d7a]
"""


def test_a_spec_decision_citation_must_name_a_decision_heading(tree: Path) -> None:
    _write(tree, "docs/SPECS/spec-001-x-0_0_1.md", SPEC_WITH_DECISIONS)
    _write(tree, "docs/SPECS/appx/spec-001-x-0_0_1-rationale.md", "### Decision 9 \u2014 X\n")
    outcomes = _cite(
        tree,
        """\
        # spec-001 Decision 1, ``spec-001-x-0_0_1`` Decision 7a, Spec-001
        # Decision 2, spec-001 Decisions 3 and 4, spec-001 Decision 9,
        # spec-001 Decision 7, spec-002 Decision 1.
        """,
    )
    assert [
        (
            o.citation.line,
            o.citation.text,
            o.resolved,
            o.violation,
        )
        for o in outcomes
    ] == [
        (
            1,
            "spec-001 Decision 1",
            True,
            False,
        ),
        (
            1,
            "spec-001 Decision 7a",
            True,
            False,
        ),
        (
            1,
            "spec-001 Decision 2",
            True,
            False,
        ),
        (
            2,
            "spec-001 Decision 3",
            False,
            True,
        ),
        (
            2,
            "spec-001 Decision 9",
            False,
            True,
        ),
        (
            3,
            "spec-001 Decision 7",
            False,
            True,
        ),
        (
            3,
            "spec-002 Decision 1",
            False,
            True,
        ),
    ]
    assert outcomes[3].message == (
        "tests/test_citer.py:2: cites `spec-001 Decision 3` -- `docs/SPECS/spec-001-x-0_0_1.md` "
        "has no `Decision 3` heading; it carries Decision 1, 2, 7a."
    )
    assert "no spec-002 under docs/ or docs/SPECS/" in (outcomes[6].message or "")


@pytest.mark.parametrize(
    ("decision", "resolves"),
    [("1", True), ("9", False)],
    ids=["heading", "no-heading"],
)
@pytest.mark.parametrize(
    "text",
    [
        "# (spec-001, Decision {})\n",
        "# ``spec-001-x-0_0_1``, Decision {}\n",
        "# spec-001,\n# Decision {}\n",
    ],
    ids=["plain", "file-name", "wrapped"],
)
def test_a_decision_citation_with_a_comma_is_checked(
    tree: Path,
    text: str,
    decision: str,
    *,
    resolves: bool,
) -> None:
    _write(tree, "docs/SPECS/spec-001-x-0_0_1.md", SPEC_WITH_DECISIONS)
    [outcome] = _cite(tree, text.format(decision))
    assert outcome.citation.text == f"spec-001 Decision {decision}"
    assert outcome.resolved is resolves
    assert outcome.violation is not resolves


def test_a_decision_citation_on_the_board_fails_only_on_a_missing_heading(
    tree: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    _write(tree, "docs/spec-003-y-0_0_2.md", SPEC_WITH_DECISIONS)
    _write(tree, "KANBAN.md", "planned spec-004 Decision 1; spec-003 Decision 2\n")
    assert check_citations.main([]) == 0
    assert capsys.readouterr().out == (
        "OK: 2 citations resolve (0 in 1 .py files, 2 in KANBAN.md, 0 in 2 spec files).\n"
    )
    _write(tree, "KANBAN.md", "planned spec-004 Decision 1; spec-003 Decision 5\n")
    assert check_citations.main([]) == 1
    assert "KANBAN.md:1: cites `spec-003 Decision 5` --" in capsys.readouterr().out


def test_cited_by_marks_gated_and_ungated_citers(
    tree: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    _write(tree, "tests/test_citer.py", "# widgets.py::Widget.render widgets.py::build\n")
    _write(tree, "KANBAN.md", "board cites `widgets.py::Widget`\n")
    _write(tree, "docs/design.md", "design cites `widgets.py::Widget.size`\n")
    _write(tree, "docs/builder/bld-050-x.md", "cycle cites `widgets.py::Widget`\n")
    _write(tree, "docs/review/rev-widgets.comments.md", "cites `widgets.py::Widget`\n")
    _write(tree, "docs/SPECS/spec-001-x.md", "archive cites `widgets.py::Widget`\n")
    _write(tree, "docs/SPECS/NEXT.md", "e.g. `widgets.py::Widget`\n")
    _write(tree, "tests/test_pin.py", '# widgets.py #"size: int = 1"\n')

    target = "django_strawberry_framework/widgets.py::Widget"
    assert check_citations.main(["--cited-by", target]) == 0
    lines = capsys.readouterr().out.splitlines()
    assert lines[:-1] == [
        "tests/test_citer.py:1: `widgets.py::Widget.render` [gated] resolved (symbol)",
        'tests/test_pin.py:1: `widgets.py #"size: int = 1"` [ungated] resolved (substring)',
        "KANBAN.md:1: `widgets.py::Widget` [gated] resolved (symbol)",
        "docs/SPECS/spec-001-x.md:1: `widgets.py::Widget` [gated] resolved (symbol)",
        "docs/design.md:1: `widgets.py::Widget.size` [ungated] resolved (symbol)",
    ]
    assert lines[-1].startswith(
        f"5 citing site(s) of `{target}` (3 gated, 2 ungated, 0 unresolved)",
    )


def test_cited_by_json_carries_the_gated_flag(
    tree: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    _write(tree, "tests/test_citer.py", "# widgets.py::build\n")
    _write(tree, "docs/design.md", "cites `widgets.py::LIMIT`\n")
    check_citations.main(["--cited-by", "django_strawberry_framework/widgets.py", "--json"])
    captured = capsys.readouterr()
    payload = json_loads(captured.out)
    assert [
        (json_at(row, "file"), json_at(row, "gated")) for row in json_list(payload, "citers")
    ] == [("tests/test_citer.py", True), ("docs/design.md", False)]
    assert captured.err.startswith("2 citing site(s)")


def test_cited_by_matches_a_deleted_target_by_its_spelled_path(
    tree: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    _write(tree, "tests/test_citer.py", "# django_strawberry_framework/gone.py::Thing\n")
    check_citations.main(["--cited-by", "django_strawberry_framework/gone.py::Thing"])
    out = capsys.readouterr().out
    assert "tests/test_citer.py:1: `django_strawberry_framework/gone.py::Thing` [gated] " in out
    assert "(1 gated, 0 ungated, 1 unresolved)" in out


@pytest.mark.usefixtures("tree")
def test_cited_by_refuses_a_malformed_symbol() -> None:
    with pytest.raises(check_citations.CitationCheckError, match="dotted symbol"):
        check_citations.main(["--cited-by", "widgets.py::1bad"])


def test_every_spec_citing_a_symbol_its_file_defines_passes_the_gate(
    tree: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Archived specs, their companions and the in-flight spec are read, and all resolve."""
    _write(tree, "docs/SPECS/spec-001-x.md", "archive cites `widgets.py::Widget.render`\n")
    _write(
        tree,
        "docs/SPECS/appx/spec-001-x-rationale.md",
        "companion cites `widgets.py::build`\n",
    )
    _write(tree, "docs/spec-050-y.md", "in flight cites `widgets.py::LIMIT`\n")
    assert check_citations.main(["--check"]) == 0
    assert capsys.readouterr().out == (
        "OK: 3 citations resolve (0 in 1 .py files, 0 in KANBAN.md, 3 in 4 spec files).\n"
    )


@pytest.mark.parametrize(
    ("source", "missing"),
    [
        pytest.param("docs/SPECS/appx/spec-001-x-rationale.md", "gone", id="archived-companion"),
        pytest.param("docs/spec-050-y.md", "Widget.retired", id="in-flight-spec"),
    ],
)
def test_a_spec_citing_a_symbol_its_file_no_longer_defines_fails_the_gate(
    tree: Path,
    capsys: pytest.CaptureFixture[str],
    source: str,
    missing: str,
) -> None:
    """A spec file of either kind whose citation no longer resolves fails the gate, named."""
    _write(tree, "docs/SPECS/spec-001-x.md", "archive cites `widgets.py::Widget.render`\n")
    _write(
        tree,
        "docs/SPECS/appx/spec-001-x-rationale.md",
        "companion cites `widgets.py::build`\n",
    )
    _write(tree, "docs/spec-050-y.md", "in flight cites `widgets.py::LIMIT`\n")
    _write(tree, source, f"cites `widgets.py::{missing}`\n")
    assert check_citations.main(["--check"]) == 1
    assert capsys.readouterr().out == (
        "FAIL: 1 unresolvable citation(s) of 3 checked (0 in 1 .py files, 0 in KANBAN.md, "
        "3 in 4 spec files):\n"
        f"  - {source}:1: cites `widgets.py::{missing}` -- `widgets.py` defines no "
        f"`{missing}`. Now lives in: nowhere in the tree.\n"
        "\n"
        "Fix: repoint the citation at the symbol's current home, or delete it. AGENTS.md "
        "source-refs rule -- renaming a symbol means grep-sweeping `::OldName` in the same "
        "change.\n"
    )


def test_a_spec_may_cite_a_planned_file_and_next_md_is_not_a_spec(
    tree: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    _write(tree, "docs/SPECS/spec-001-x.md", "planned `extensions/graph.py::GraphExtension`\n")
    _write(tree, "docs/SPECS/NEXT.md", "cite as `widgets.py::Widget.resolve_fields`, e.g.\n")
    assert check_citations.main([]) == 0
    assert capsys.readouterr().out == (
        "OK: 1 citations resolve (0 in 1 .py files, 0 in KANBAN.md, 1 in 2 spec files).\n"
    )
    assert check_citations.main(["--paths", "docs/SPECS/spec-001-x.md"]) == 0
    capsys.readouterr()


def test_the_gate_refuses_an_empty_spec_corpus(tree: Path) -> None:
    (tree / "docs/SPECS/spec-000-fixture.md").unlink()
    with pytest.raises(check_citations.CitationCheckError, match="No spec sources match"):
        check_citations.main([])


def test_a_citation_inside_an_absolute_path_is_skipped(tree: Path) -> None:
    outcomes = _cite(
        tree,
        """\
        # ~/projects/django-graphene-filters/examples/schema.py::Query
        # /Users/someone/checkout/widgets.py::gone and widgets.py::gone
        """,
    )
    assert _verdicts(outcomes) == [("widgets.py::gone", False)]
    assert outcomes[0].citation.line == 2

"""Script tests for the ``check-type-suppressions`` gate in ``scripts/check_type_suppressions.py``.

Pins what the gate refuses (an ignore comment naming a locked rule, alone or beside other
rules or after another comment; every file-level ``pyright:`` directive; a site's ignore or
``typing.cast`` count off its ledger entry either way, including a suppression moved to a
site the ledger does not list), what it leaves alone (an unlocked rule's ignore, a bare
ignore, which basedpyright's own ``reportIgnoreCommentWithoutRule`` refuses, comment text
quoted in a string or docstring, a ``cast`` that is not ``typing``'s), how a suppression
is keyed to its site, the execution-environment layout (the lenient ``.`` environment
listed last and claiming tests/ alone, matched as basedpyright itself matches, which a run
of basedpyright pins), what ``pyproject.toml`` may not do (lower a locked rule, exclude a tracked
file, allow ``no_type_check``), how the ledger is read and written (``--write`` only lowers it;
``--allow-new`` records growth), the ``--since`` walk (a commit raising a kind's total needs
the consent trailer; a move between sites or a fall does not), the exit codes, the pre-commit
triggers, and that the tree itself passes. The
script inspects source files, not a GraphQL request, so there is no live sibling in
``examples/fakeshop/test_query/``.
"""

import re
import subprocess
import sys
from collections import Counter
from pathlib import Path

import pytest

from scripts import _git
from scripts import check_type_suppressions as cts
from tests._idioms import json_at, json_list, json_loads, json_object
from tests._workflows import load_workflow, yaml_mapping

_LOCKED = frozenset({"reportUnusedVariable", "reportRedeclaration"})

_PYPROJECT = """\
[tool.other]
reportOutside = "error"  # Locked

[tool.basedpyright]
typeCheckingMode = "all"
reportRedeclaration = "error"  # Locked
reportAny = "error"

[[tool.basedpyright.executionEnvironments]]
root = "bad.py"
reportAfter = "error"  # Locked

[[tool.basedpyright.executionEnvironments]]
root = "good.py"

[[tool.basedpyright.executionEnvironments]]
root = "more.py"

[[tool.basedpyright.executionEnvironments]]
root = "."
"""

_FIX = "fix the new diagnostic instead of suppressing it"
_WRITE = "run `scripts/check_type_suppressions.py --write`"


def _messages(source: str) -> list[tuple[int, str]]:
    return [(v.line, v.message) for v in cts.comment_violations("probe.py", source, _LOCKED)]


@pytest.mark.parametrize(
    "line",
    [
        "x = f()  # pyright: ignore[reportUnusedVariable]",
        "x = f()  # pyright: ignore[reportArgumentType, reportUnusedVariable]",
        "x = f()  # noqa: F841  # pyright: ignore[reportUnusedVariable]",
        "x = f()  #pyright:ignore[ reportUnusedVariable ]",
    ],
)
def test_an_ignore_naming_a_locked_rule_is_refused(line: str) -> None:
    """The locked rule is reported on the comment's line, whatever else the comment names."""
    assert _messages(f"import os\n{line}\n") == [
        (2, "`reportUnusedVariable` is locked: fix the diagnostic, never suppress it"),
    ]


@pytest.mark.parametrize(
    "directive",
    [
        "basic",
        "standard",
        "reportAttributeAccessIssue=false",
        "strict",
    ],
)
def test_every_file_level_directive_is_refused(directive: str) -> None:
    """pyproject.toml owns rule levels; no file may raise or lower one by comment."""
    assert _messages(f"# pyright: {directive}\nx = 1\n") == [
        (1, f"file-level `# pyright: {directive}` directive (pyproject.toml owns rule levels)"),
    ]


@pytest.mark.parametrize(
    "comment",
    [
        "# type: ignore",
        "# type: ignore[attr-defined]",
        "#type:ignore",
        "# noqa: F401  # type: ignore",
    ],
)
def test_an_inert_type_ignore_is_refused(comment: str) -> None:
    """``enableTypeIgnoreComments = false``: the comment silences nothing, so it is refused."""
    assert _messages(f"x = f()  {comment}\n") == [
        (
            1,
            (
                "`# type: ignore` is never read (`enableTypeIgnoreComments = false`): fix the "
                "diagnostic, or write a rule-scoped `# pyright: ignore[<rule>]`"
            ),
        ),
    ]


@pytest.mark.parametrize(
    "source",
    [
        "x = f()  # pyright: ignore[reportArgumentType]\n",
        "x = f()  # pyright: ignore\n",
        's = "# pyright: basic"\n',
        '"""Quote ``# pyright: ignore[reportUnusedVariable]`` in prose."""\n',
        "# basedpyright: the reason line above a suppression\n",
    ],
)
def test_what_the_comment_check_leaves_alone(source: str) -> None:
    """An unlocked rule's ignore, a bare ignore, and quoted comment text are not violations."""
    assert _messages(source) == []


_NO_REASON = (
    "ignore with no reason: write a `# basedpyright: <why>` line directly above it or above its "
    "statement"
)


@pytest.mark.parametrize(
    "source",
    [
        "# basedpyright: #1234 why\nx = f()  # pyright: ignore[reportArgumentType]\n",
        "x = f()  # pyright: ignore[reportArgumentType]  # basedpyright: why\n",
        "# basedpyright: why\n# more of why\nx = f(\n    a,  # pyright: ignore[reportArgumentType]\n)\n",
        "x = f(\n    # basedpyright: why\n    a,  # pyright: ignore[reportArgumentType]\n)\n",
        "# basedpyright: why\n@d\ndef g() -> None:  # pyright: ignore[reportArgumentType]\n    pass\n",
        "@d\n# basedpyright: why\ndef g() -> None:  # pyright: ignore[reportArgumentType]\n    pass\n",
        "# basedpyright: why\n@d\ndef g() -> None: ...  # pyright: ignore[reportArgumentType]\n",
        "with m():\n    # basedpyright: why\n    x = f()  # pyright: ignore[reportArgumentType]\n",
    ],
    ids=[
        "above-line",
        "after-ignore",
        "above-statement",
        "above-continuation-line",
        "above-decorators",
        "between-decorator-and-def",
        "one-line-def",
        "inside-a-with-body",
    ],
)
def test_an_ignore_with_its_reason_passes(source: str) -> None:
    """The reason sits above the ignore's line, above its statement (decorators first), or after it."""
    assert list(cts.reason_violations("probe.py", source)) == []


@pytest.mark.parametrize(
    ("source", "line"),
    [
        ("x = f()  # pyright: ignore[reportArgumentType, reportCallIssue]\n", 1),
        ("# a plain comment\nx = f()  # pyright: ignore[reportArgumentType]\n", 2),
        ("# basedpyright: why\n\nx = f()  # pyright: ignore[reportArgumentType]\n", 3),
        (
            "# basedpyright: why\nwith m():\n    x = f()  # pyright: ignore[reportArgumentType]\n",
            3,
        ),
        (
            (
                "# basedpyright: why\ntry:\n"
                "    x = f()  # pyright: ignore[reportArgumentType]\nfinally:\n    pass\n"
            ),
            3,
        ),
        ("# basedpyright:\nx = f()  # pyright: ignore[reportArgumentType]\n", 2),
        ("# basedpyright:  # noqa: F841\nx = f()  # pyright: ignore[reportArgumentType]\n", 2),
    ],
    ids=[
        "none",
        "no-basedpyright-line",
        "blank-line-between",
        "above-a-with",
        "above-a-try",
        "no-word",
        "another-comment-after-the-marker",
    ],
)
def test_an_ignore_without_its_reason_is_refused_once(source: str, line: int) -> None:
    """One refusal per ignore line, however many rules it names; an enclosing header's reason is not one."""
    assert [(v.line, v.message) for v in cts.reason_violations("probe.py", source)] == [
        (line, _NO_REASON),
    ]


def test_ruff_bans_every_spelling_of_no_type_check() -> None:
    """The decorator silences a whole function uncounted; each import path of it is TID251."""
    source = """\
import typing
import typing_extensions as te
from typing import no_type_check as quiet

a = typing.no_type_check_decorator
b = te.no_type_check
c = te.no_type_check_decorator
"""
    ruff = [
        sys.executable,
        "-m",
        "ruff",
        "check",
        "--select=TID251",
        "--output-format=concise",
        "-",
    ]
    report = subprocess.run(
        ruff,
        cwd=cts.REPO_ROOT,
        input=source,
        capture_output=True,
        text=True,
        check=False,
    )
    assert re.findall(r"^-:(\d+):.* is banned", report.stdout, re.MULTILINE) == [
        "3",
        "5",
        "6",
        "7",
    ]


def test_ignored_rules_names_each_rule_once_per_comment() -> None:
    """A comment naming two rules counts once for each; a bare ignore and a string count none."""
    source = (
        "a = f()  # pyright: ignore[reportArgumentType, reportCallIssue]\n"
        "b = f()  # noqa: F841  # pyright: ignore[reportArgumentType]\n"
        "c = f()  # pyright: ignore\n"
        's = "# pyright: ignore[reportCallIssue]"\n'
    )

    assert list(cts.ignored_rules(source)) == [
        (1, "reportArgumentType"),
        (1, "reportCallIssue"),
        (2, "reportArgumentType"),
    ]


def test_cast_lines_finds_typing_cast_under_every_alias() -> None:
    """``typing.cast`` counts however it is imported; a same-named function of another module does not."""
    source = (
        "import typing\n"
        "import typing_extensions as te\n"
        "from typing import cast\n"
        "from typing_extensions import cast as widen\n"
        "from mylib import cast as other\n"
        "a = cast(int, x)\n"
        "b = typing.cast(int, x)\n"
        "c = te.cast(int, x)\n"
        "d = widen(int, x)\n"
        "e = other(int, x)\n"
        "f = mylib.cast(int, x)\n"
    )

    assert sorted(cts.cast_lines(source)) == [
        6,
        7,
        8,
        9,
    ]


def test_suppressions_key_each_one_to_its_innermost_symbol(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A site is the citation key of the innermost symbol: method, nested function, attribute, module."""
    monkeypatch.setattr(cts, "REPO_ROOT", tmp_path)
    source = (
        "from typing import cast\n"
        "\n"
        "TOP = cast(int, 1)\n"
        "cast(int, 2)\n"
        "\n"
        "\n"
        "class Box:\n"
        "    size = f()  # pyright: ignore[reportAny]\n"
        "\n"
        "    @decorate  # pyright: ignore[reportUntypedFunctionDecorator]\n"
        "    def open(self) -> int:\n"
        "        def inner() -> int:\n"
        "            return cast(int, 3)\n"
        "\n"
        "        return cast(int, inner())  # pyright: ignore[reportCallIssue]\n"
    )
    _ = (tmp_path / "pkg").mkdir()
    _ = (tmp_path / "pkg" / "mod.py").write_text(source)

    assert list(cts.suppressions("pkg/mod.py", source)) == [
        (3, ("pkg/mod.py::TOP", "cast")),
        (4, ("pkg/mod.py", "cast")),
        (8, ("pkg/mod.py::Box.size", "reportAny")),
        (10, ("pkg/mod.py::Box.open", "reportUntypedFunctionDecorator")),
        (13, ("pkg/mod.py::Box.open.inner", "cast")),
        (15, ("pkg/mod.py::Box.open", "cast")),
        (15, ("pkg/mod.py::Box.open", "reportCallIssue")),
    ]


_SITE_A = ("a.py::f", "cast")
_SITE_B = ("b.py::g", "cast")


@pytest.mark.parametrize(
    ("measured", "ledger", "expected"),
    [
        ([("a.py", 3, _SITE_A)], {_SITE_A: 1}, []),
        (
            [("a.py", 3, _SITE_A), ("a.py", 4, _SITE_A)],
            {_SITE_A: 1},
            [("a.py", 3, f"`cast` at `a.py::f`: 2, ledger 1: {_FIX}")],
        ),
        (
            [("a.py", 3, _SITE_A)],
            {_SITE_A: 2},
            [(cts.LEDGER, 1, f"`cast` at `a.py::f`: 1, ledger 2: {_WRITE}")],
        ),
        (
            [("b.py", 7, _SITE_B)],
            {_SITE_A: 1},
            [
                (cts.LEDGER, 1, f"`cast` at `a.py::f`: 0, ledger 1: {_WRITE}"),
                ("b.py", 7, f"`cast` at `b.py::g`: 1, ledger 0: {_FIX}"),
            ],
        ),
    ],
    ids=[
        "even",
        "over",
        "under",
        "moved",
    ],
)
def test_ledger_violations_hold_every_site_to_its_entry(
    measured: list[tuple[str, int, cts.Entry]],
    ledger: dict[cts.Entry, int],
    expected: list[tuple[str, int, str]],
) -> None:
    """Over and under both fail per site, so a suppression cannot move by giving one up elsewhere."""
    violations = cts.ledger_violations(measured, Counter(ledger))

    assert [(v.path, v.line, v.message) for v in violations] == expected


def test_render_ledger_round_trips_through_load_ledger(tmp_path: Path) -> None:
    """The generated ledger sorts its sites and reads back as the counts it was written from."""
    counts: Counter[cts.Entry] = Counter(
        {
            ("z.py", "cast"): 1,
            ("a.py::f", "reportAny"): 2,
            ("a.py::f", "cast"): 1,
            ("m.py::g", "reportCallIssue"): 0,
        },
    )
    text = cts.render_ledger(counts)
    ledger = tmp_path / "ledger.toml"
    _ = ledger.write_text(text)

    assert text.splitlines()[-2:] == [
        '"a.py::f" = { cast = 1, reportAny = 2 }',
        '"z.py" = { cast = 1 }',
    ]
    assert cts.load_ledger(ledger, _LOCKED) == +counts


def test_load_ledger_reads_an_absent_file_as_empty(tmp_path: Path) -> None:
    """No ledger yet is an empty one: every suppression is new until ``--write --allow-new``."""
    assert cts.load_ledger(tmp_path / "missing.toml", _LOCKED) == Counter()


@pytest.mark.parametrize(
    ("text", "message"),
    [
        ('"a.py" = 1\n', "`a.py` must be a table of counts"),
        ('"a.py" = { cast = 0 }\n', "`a.py` `cast` must be a positive integer"),
        ('"a.py" = { cast = true }\n', "`a.py` `cast` must be a positive integer"),
        ('"a.py" = { reportRedeclaration = 1 }\n', "lists `reportRedeclaration`, which is locked"),
    ],
    ids=[
        "not-a-table",
        "zero",
        "boolean",
        "locked",
    ],
)
def test_load_ledger_refuses_an_invalid_entry(tmp_path: Path, text: str, message: str) -> None:
    """A site that is not a table, a count below one, or a locked rule is refused."""
    ledger = tmp_path / "ledger.toml"
    _ = ledger.write_text(text)

    with pytest.raises(cts.LedgerError, match=re.escape(message)):
        _ = cts.load_ledger(ledger, _LOCKED)


def test_load_locked_reads_only_the_marked_basedpyright_lines(tmp_path: Path) -> None:
    """A rule marked ``# Locked`` locks; every unmarked rule stays unlocked."""
    pyproject = tmp_path / "pyproject.toml"
    pyproject.write_text(_PYPROJECT)
    assert cts.load_locked(pyproject) == frozenset({"reportRedeclaration"})


def test_load_locked_refuses_a_table_that_marks_no_rule(tmp_path: Path) -> None:
    """Removing the only marker is a refusal, never an empty lock set."""
    pyproject = tmp_path / "pyproject.toml"
    pyproject.write_text(_PYPROJECT.replace('"error"  # Locked\nreportAny', '"error"\nreportAny'))
    with pytest.raises(cts.LedgerError) as refused:
        cts.load_locked(pyproject)
    assert refused.type is cts.LedgerError
    assert str(refused.value) == "`[tool.basedpyright]` marks no rule `# Locked`"


def _environments(*roots: str) -> list[cts.Environment]:
    return [cts.Environment(line, root) for line, root in enumerate(roots, start=1)]


def test_load_environments_reads_each_root_in_order(tmp_path: Path) -> None:
    """Each table's header line and its root, normalized as basedpyright resolves it."""
    pyproject = tmp_path / "pyproject.toml"
    _ = pyproject.write_text(_PYPROJECT.replace('root = "more.py"', 'root = "./lib/"'))
    assert cts.load_environments(pyproject) == [
        cts.Environment(9, "bad.py"),
        cts.Environment(13, "good.py"),
        cts.Environment(16, "lib"),
        cts.Environment(19, "."),
    ]


@pytest.mark.parametrize(
    ("text", "message"),
    [
        (
            '[tool.basedpyright]\n\n[[tool.basedpyright.executionEnvironments]]\nextraPaths = ["."]\n',
            "pyproject.toml:3: the execution environment has no `root`",
        ),
        (
            '[tool.basedpyright]\n\n[[tool.basedpyright.executionEnvironments]]\nroot = ""\n',
            "pyproject.toml:3: the execution environment has no `root`",
        ),
        (
            '[tool.basedpyright]\nexecutionEnvironments = [{ root = "." }]\n',
            "spell each basedpyright execution environment as its own",
        ),
    ],
    ids=["missing-root", "empty-root", "inline-array"],
)
def test_load_environments_refuses_an_unreadable_layout(
    tmp_path: Path,
    text: str,
    message: str,
) -> None:
    """A rootless table is basedpyright's project root in disguise; an inline array has no lines."""
    pyproject = tmp_path / "pyproject.toml"
    _ = pyproject.write_text(text)
    with pytest.raises(cts.LedgerError, match=re.escape(message)):
        _ = cts.load_environments(pyproject)


@pytest.mark.parametrize(
    ("path", "expected", "alone"),
    [
        ("lib/a.py", "lib", "lib"),
        ("lib/sub/b.py", "lib/sub", "lib"),
        ("library/a.py", ".", None),
        ("top.py", "top.py", None),
        ("top.pyx.py", ".", None),
        ("tests/test_a.py", ".", None),
    ],
)
def test_environment_of_takes_the_first_root_holding_the_path(
    path: str,
    expected: str,
    alone: str | None,
) -> None:
    """Whole segments only, first listed wins, a file root claims itself alone."""
    assert (
        cts.environment_of(
            path,
            [
                "lib/sub",
                "lib",
                "top.py",
                ".",
            ],
        )
        == expected
    )
    assert cts.environment_of(path, ["lib"]) == alone


def test_environment_violations_refuse_a_misplaced_catch_all_and_a_stray_file() -> None:
    """The ``.`` environment goes last and claims tests/ alone; a layout fault skips the files."""
    paths = ["lib/a.py", "tests/test_a.py", "docs/probe.py"]
    assert list(cts.environment_violations(_environments("lib", "."), paths)) == [
        cts.Violation(
            "docs/probe.py",
            1,
            "only the lenient `.` environment, kept for tests/, claims this file: give it "
            "an execution environment in pyproject.toml",
        ),
    ]
    assert list(cts.environment_violations(_environments("lib", "docs", "."), paths)) == []
    assert [v.message for v in cts.environment_violations(_environments(".", "lib"), paths)] == [
        "the environment rooted at `.` claims every file below it: list it last",
        "list an environment rooted at `.` last: the one tests/ falls through to",
    ]
    assert [(v.path, v.line) for v in cts.environment_violations([], paths)] == [
        ("pyproject.toml", 1),
    ]


def test_environment_of_matches_basedpyright(tmp_path: Path) -> None:
    """Basedpyright reports a probe rule exactly in the files the mirror gives a strict root.

    Every environment but ``.`` turns ``reportUnusedCallResult`` on; the decoys share a
    prefix with a root without sharing its segments.
    """
    roots = [
        "lib/sub",
        "lib",
        "pkg",
        "top.py",
        "examples/__init__.py",
        ".",
    ]
    files = [
        "lib/a.py",
        "lib/sub/b.py",
        "lib/other/c.py",
        "pkg/d.py",
        "pkgextra/e.py",
        "top.py",
        "top.pyx.py",
        "examples/__init__.py",
        "tests/test_f.py",
    ]
    tables = "".join(
        f'\n[[tool.basedpyright.executionEnvironments]]\nroot = "{root}"\n'
        + ("" if root == "." else 'reportUnusedCallResult = "error"\n')
        for root in roots
    )
    _ = (tmp_path / "pyproject.toml").write_text(
        '[tool.basedpyright]\ntypeCheckingMode = "off"\nreportUnusedCallResult = "none"\n'
        + tables,
    )
    for path in files:
        (tmp_path / path).parent.mkdir(parents=True, exist_ok=True)
        _ = (tmp_path / path).write_text("def f() -> int:\n    return 1\n\n\nf()\n")
    run = subprocess.run(
        [
            sys.executable,
            "-m",
            "basedpyright",
            "--outputjson",
        ],
        cwd=tmp_path,
        capture_output=True,
        text=True,
        check=False,
    )
    reported = {
        Path(str(json_at(diagnostic, "file"))).resolve().relative_to(tmp_path.resolve()).as_posix()
        for diagnostic in json_list(json_loads(run.stdout), "generalDiagnostics")
        if json_object(diagnostic).get("rule") == "reportUnusedCallResult"
    }
    assert reported == {path for path in files if cts.environment_of(path, roots) != "."}
    assert len(reported) == 6


def test_excluded_violations_read_each_kind_of_pattern() -> None:
    """A name at any depth, one folder's worth of ``*``, and a folder with all below it."""
    patterns = ["**/.*", "docs/*/temp", "gen"]
    hidden = [
        ".github/x.py",
        "a/b/.c/x.py",
        "docs/a/temp/x.py",
        "gen/a/x.py",
    ]
    read = [
        "a/b.c/x.py",
        "docs/a/b/temp/x.py",
        "docs/a/temper/x.py",
        "lib/gen/x.py",
    ]

    assert [v.path for v in cts.excluded_violations(patterns, [*hidden, *read])] == hidden


def _tree(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, files: dict[str, str]) -> Path:
    """Lay out a checkout of ``files`` with the fixture pyproject; return the ledger path."""
    monkeypatch.setattr(cts, "REPO_ROOT", tmp_path)
    monkeypatch.setattr(cts, "tracked_python_files", lambda: sorted(files))
    _ = (tmp_path / "pyproject.toml").write_text(_PYPROJECT)
    _ = (tmp_path / "scripts").mkdir()
    for path, source in files.items():
        _ = (tmp_path / path).write_text(source)
    return tmp_path / cts.LEDGER


_CASTING = "from typing import cast\n\n\ndef f() -> int:\n    return cast(int, 1)\n"


def test_main_exits_one_and_lists_each_violation(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """A violating tree fails the run with each ``path:line`` and the summary line."""
    ledger = _tree(
        tmp_path,
        monkeypatch,
        {"bad.py": "x = 1  # pyright: ignore[reportRedeclaration]\n", "good.py": _CASTING},
    )
    _ = ledger.write_text('"good.py::f" = { cast = 2 }\n')

    assert cts.main([]) == 1
    assert capsys.readouterr().out.splitlines() == [
        "bad.py:1: `reportRedeclaration` is locked: fix the diagnostic, never suppress it",
        f"bad.py:1: {_NO_REASON}",
        f"{cts.LEDGER}:1: `cast` at `good.py::f`: 1, ledger 2: {_WRITE}",
        "type-suppressions: checked 2 file(s); ignore comments 0, casts 1; violations 3",
    ]


def test_write_lowers_the_ledger_but_refuses_growth_without_allow_new(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """``--write`` drops a cleared entry; a new one fails and leaves the ledger as it was."""
    ledger = _tree(tmp_path, monkeypatch, {"good.py": _CASTING})
    _ = ledger.write_text('"good.py::f" = { cast = 2 }\n"gone.py" = { cast = 1 }\n')

    assert cts.main(["--write"]) == 0
    assert cts.load_ledger(ledger, _LOCKED) == Counter({("good.py::f", "cast"): 1})

    _ = (tmp_path / "more.py").write_text("from typing import cast\n\nTOP = cast(int, 2)\n")
    monkeypatch.setattr(cts, "tracked_python_files", lambda: ["good.py", "more.py"])
    before = ledger.read_text()
    assert cts.main(["--write"]) == 1
    assert ledger.read_text() == before

    assert cts.main(["--write", "--allow-new"]) == 0
    assert cts.load_ledger(ledger, _LOCKED) == Counter(
        {("good.py::f", "cast"): 1, ("more.py::TOP", "cast"): 1},
    )
    assert cts.main([]) == 0


@pytest.mark.parametrize(
    ("old", "new", "message"),
    [
        (
            'reportAny = "error"',
            'reportAny = "none"',
            "pyproject.toml:1: the root table lowers `reportAny`: fix its diagnostics",
        ),
        (
            'root = "good.py"',
            'root = "good.py"\nreportReturnType = "none"',
            "pyproject.toml:1: the `good.py` environment lowers `reportReturnType`: fix its diagnostics",
        ),
        (
            'typeCheckingMode = "all"',
            'typeCheckingMode = "basic"',
            'pyproject.toml:1: `typeCheckingMode` must stay "all"',
        ),
        (
            "reportAny =",
            'exclude = ["good.*"]\nreportAny =',
            "good.py:1: `exclude` pattern `good.*` hides it from basedpyright",
        ),
    ],
    ids=[
        "rule-in-the-table",
        "unlisted-rule-in-an-environment",
        "mode",
        "exclude",
    ],
)
def test_main_refuses_a_config_that_hides_code(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    old: str,
    new: str,
    message: str,
) -> None:
    """A rule holds in every table, listed or not, and every tracked file is read."""
    _ = _tree(tmp_path, monkeypatch, {"good.py": "X = 1\n"})
    assert cts.main([]) == 0
    _ = capsys.readouterr()

    _ = (tmp_path / "pyproject.toml").write_text(_PYPROJECT.replace(old, new))
    assert cts.main([]) == 1
    assert capsys.readouterr().out.splitlines()[0] == message


@pytest.mark.parametrize(
    ("files", "ledger"),
    [({"missing.py": None}, ""), ({}, '"a.py" = { cast = 0 }\n')],
    ids=["missing-file", "invalid-ledger"],
)
def test_main_exits_two_when_it_cannot_measure(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    files: dict[str, None],
    ledger: str,
) -> None:
    """A missing file or an invalid ledger is a measurement failure, not a pass."""
    monkeypatch.setattr(cts, "REPO_ROOT", tmp_path)
    monkeypatch.setattr(cts, "tracked_python_files", lambda: list(files))
    _ = (tmp_path / "pyproject.toml").write_text(_PYPROJECT)
    _ = (tmp_path / "scripts").mkdir()
    _ = (tmp_path / cts.LEDGER).write_text(ledger)

    assert cts.main([]) == 2


def _commit(root: Path, ledger: str, message: str) -> str:
    """Commit ``ledger`` as the ledger of ``root``'s repository; return the new commit."""
    _ = (root / cts.LEDGER).write_text(ledger)
    _ = _git.run_git(root, "add", cts.LEDGER, check=True)
    _ = _git.run_git(
        root,
        "-c",
        "user.name=probe",
        "-c",
        "user.email=probe@example.com",
        "commit",
        "-q",
        "--allow-empty",
        "-m",
        message,
        check=True,
    )
    return _git.run_git(root, "rev-parse", "HEAD", check=True).stdout.strip()


def _repository(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(cts, "REPO_ROOT", tmp_path)
    _ = _git.run_git(tmp_path, "init", "-q", check=True)
    _ = (tmp_path / "scripts").mkdir(exist_ok=True)


_APPROVED = f"grow\n\n{cts.TRAILER}: the maintainer consented\n"


def test_growth_walk_refuses_each_unapproved_rise_of_a_total(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A rise needs the trailer on its own commit; a move between sites or a fall needs none."""
    _repository(tmp_path, monkeypatch)
    base = _commit(tmp_path, '"a.py" = { cast = 1 }\n', "base")
    _ = _commit(tmp_path, '"b.py" = { cast = 1 }\n', "move")
    grown = _commit(tmp_path, '"b.py" = { cast = 2, reportAny = 1 }\n', "grow")
    _ = _commit(tmp_path, '"b.py" = { cast = 3, reportAny = 1 }\n', _APPROVED)
    _ = _commit(tmp_path, '"b.py" = { cast = 1 }\n', "fall")

    consent = f"without a `{cts.TRAILER}:` trailer (the maintainer's consent)"
    assert [v.message for v in cts.growth_violations(base, "HEAD")] == [
        f"{grown[:12]} raises `cast` from 1 to 2 {consent}",
        f"{grown[:12]} raises `reportAny` from 0 to 1 {consent}",
    ]


def test_growth_walk_takes_the_ledgers_first_commit_as_its_baseline(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The commit that creates the ledger records its counts; a re-add after a deletion is a rise."""
    _repository(tmp_path, monkeypatch)
    identity = (
        "-c",
        "user.name=probe",
        "-c",
        "user.email=probe@example.com",
    )
    _ = _git.run_git(
        tmp_path,
        *identity,
        "commit",
        "-q",
        "--allow-empty",
        "-m",
        "base",
        check=True,
    )
    base = _git.run_git(tmp_path, "rev-parse", "HEAD", check=True).stdout.strip()
    _ = _commit(tmp_path, '"a.py" = { cast = 2 }\n', "create")
    _ = _git.run_git(tmp_path, "rm", "-q", cts.LEDGER, check=True)
    _ = _git.run_git(tmp_path, *identity, "commit", "-q", "-m", "drop", check=True)
    _ = (tmp_path / "scripts").mkdir()  # git rm took the emptied directory with the ledger
    readded = _commit(tmp_path, '"a.py" = { cast = 2 }\n', "re-add")

    consent = f"without a `{cts.TRAILER}:` trailer (the maintainer's consent)"
    assert [v.message for v in cts.growth_violations(base, "HEAD")] == [
        f"{readded[:12]} raises `cast` from 0 to 2 {consent}",
    ]


@pytest.mark.parametrize("since", ["", "0" * 40], ids=["no-base", "unknown-base"])
def test_growth_walk_has_no_range_without_a_known_base(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    since: str,
) -> None:
    """A scheduled run passes no base; a force push leaves the old head out of the history."""
    _repository(tmp_path, monkeypatch)
    _ = _commit(tmp_path, '"a.py" = { cast = 9 }\n', "grow")

    assert list(cts.growth_violations(since, "HEAD")) == []


@pytest.mark.parametrize("until", [[], ["--until", ""]], ids=["default", "empty"])
def test_main_since_fails_on_an_unapproved_rise_and_passes_an_approved_one(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    until: list[str],
) -> None:
    """``--since`` adds the walk to the check; consent on the commit clears it.

    An empty ``--until`` (a shell exporting ``SINCE`` alone) walks to ``HEAD`` as the default does.
    """
    _ = _tree(tmp_path, monkeypatch, {"good.py": _CASTING})
    _repository(tmp_path, monkeypatch)
    base = _commit(tmp_path, "", "base")
    grown = _commit(tmp_path, '"good.py::f" = { cast = 1 }\n', "grow")

    assert cts.main(["--since", base, *until]) == 1
    assert capsys.readouterr().out.splitlines()[0] == (
        f"{cts.LEDGER}:1: {grown[:12]} raises `cast` from 0 to 1 without a "
        f"`{cts.TRAILER}:` trailer (the maintainer's consent)"
    )

    _ = _git.run_git(
        tmp_path,
        "-c",
        "user.name=probe",
        "-c",
        "user.email=probe@example.com",
        "commit",
        "-q",
        "--amend",
        "-m",
        _APPROVED,
        check=True,
    )
    assert cts.main(["--since", base, *until]) == 0


@pytest.mark.parametrize(
    ("from_fork", "code"),
    [("true", 1), ("false", 0), ("", 0)],
)
def test_main_since_counts_no_trailer_from_a_fork(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    from_fork: str,
    code: int,
) -> None:
    """A fork's contributor writes the commit message, so its trailer is not the consent."""
    _ = _tree(tmp_path, monkeypatch, {"good.py": _CASTING})
    _repository(tmp_path, monkeypatch)
    base = _commit(tmp_path, "", "base")
    grown = _commit(tmp_path, '"good.py::f" = { cast = 1 }\n', _APPROVED)

    assert (
        cts.main(
            [
                "--since",
                base,
                "--from-fork",
                from_fork,
            ],
        )
        == code
    )
    refused = f"{grown[:12]} raises `cast` from 0 to 1 in a fork's pull request"
    assert (refused in capsys.readouterr().out) is (code == 1)


@pytest.mark.parametrize(
    ("hook", "path"),
    [
        ("basedpyright", "scripts/probe.pyi"),
        ("basedpyright-floor", "scripts/probe.pyi"),
        ("check-type-suppressions", "scripts/probe.pyi"),
        ("check-public-types", "django_strawberry_framework/probe.pyi"),
        ("check-public-types", "django_strawberry_framework/py.typed"),
        ("check-public-types", "scripts/_git.py"),
    ],
)
def test_a_typing_hook_fires_on_each_file_its_gate_reads(hook: str, path: str) -> None:
    """A staged stub, or another input of the gate, starts it before CI does."""
    config = load_workflow(cts.REPO_ROOT / ".pre-commit-config.yaml")
    hooks = [yaml_mapping(entry) for entry in json_list(config, "repos", 0, "hooks")]
    [files] = [str(entry["files"]) for entry in hooks if entry["id"] == hook]
    assert re.search(files, path) is not None


def test_the_tracked_tree_matches_its_ledger() -> None:
    """Every git-tracked Python file passes and every site matches the ledger, as CI requires."""
    assert cts.main([]) == 0

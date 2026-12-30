"""Script tests for the package line limit in ``scripts/check_package_line_count.py``.

Pins what counts (every line of every package ``.py`` file, nested folders included,
nothing outside the package), the three verdicts (under, over, nothing counted), that a
function over a ``PACKAGE_LIMITS`` entry fails, suppressed or not, what counts as text and
as code for the ratio and that a package over it fails, and that the tree this test runs in
is itself under every limit.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from scripts import check_package_line_count as cplc


def _package(root: Path, files: dict[str, str]) -> Path:
    """Write ``files`` (relative path -> text) under ``root`` and return ``root``."""
    for relative, text in files.items():
        path = root / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        _ = path.write_text(text)
    return root


def test_every_line_of_every_package_python_file_counts(tmp_path: Path) -> None:
    """Code, comments, docstrings and blank lines count; other files and folders do not."""
    root = _package(
        tmp_path,
        {
            f"{cplc.PACKAGE}/a.py": '"""Doc."""\n\n# comment\nx = 1\n',
            f"{cplc.PACKAGE}/sub/b.py": "y = 2\nz = 3",
            f"{cplc.PACKAGE}/notes.txt": "one\ntwo\n",
            "tests/test_a.py": "assert True\n",
        },
    )

    assert cplc.package_line_count(root) == (2, 6)


def test_a_total_at_the_limit_passes_and_one_line_over_fails(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """The limit is inclusive: exactly the limit passes, one more line fails."""
    root = _package(tmp_path, {f"{cplc.PACKAGE}/a.py": "x = 1\n" * 3})
    monkeypatch.setattr(cplc, "MAX_PACKAGE_LINES", 3)

    assert cplc.main(root) == 0
    assert "3 of 3 lines in 1 file(s); 0 left" in capsys.readouterr().out

    monkeypatch.setattr(cplc, "MAX_PACKAGE_LINES", 2)

    assert cplc.main(root) == 1
    assert "3 of 2 lines in 1 file(s); 1 over the limit" in capsys.readouterr().err


def test_a_tree_with_no_package_file_fails(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """A run that counted nothing is not a pass."""
    assert cplc.main(tmp_path) == 1
    assert "no file was counted" in capsys.readouterr().err


def test_docstrings_and_whole_line_comments_are_text() -> None:
    """A comment after code, a ``#`` line inside a string and plain blank lines are not text."""
    source = (
        '"""Module.\n\nMore.\n"""\n\n'
        "# note\n"
        "class A:\n"
        '    """Doc."""\n\n'
        "    async def f(self):\n"
        '        """Doc."""\n'
        "        # note\n"
        "        return 1  # why\n\n"
        'TEMPLATE = """\n# not a comment\n"""\n'
    )

    assert cplc.text_and_code_lines(source) == (8, 6)


def test_text_at_the_ratio_passes_and_one_line_over_fails(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """The limit is inclusive and is read over the whole package, not file by file."""
    monkeypatch.setattr(cplc, "MAX_TEXT_PER_100_CODE", 50)
    files = {f"{cplc.PACKAGE}/a.py": "# note\n" * 2, f"{cplc.PACKAGE}/b.py": "x = 1\n" * 4}

    assert cplc.main(_package(tmp_path, files)) == 0

    files[f"{cplc.PACKAGE}/a.py"] = "# note\n" * 3

    assert cplc.main(_package(tmp_path, files)) == 1
    err = capsys.readouterr().err
    assert "3 docstring and comment lines for 4 lines of code; 1 over the limit of 50" in err
    assert "keep a warning that is written nowhere else" in err


@pytest.mark.parametrize(
    "comment",
    ["", "  # noqa: PLR0911", "  # ruff: ignore[PLR0911]"],
)
def test_a_package_function_over_a_size_limit_fails(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    comment: str,
) -> None:
    """The limit is inclusive, reads the package alone, and no suppression lifts it."""
    source = f"def f(x):{comment}\n    if x:\n        return 1\n    return 2\n"
    root = _package(tmp_path, {f"{cplc.PACKAGE}/a.py": source, "tests/b.py": source * 2})
    monkeypatch.setattr(cplc, "PACKAGE_LIMITS", (("PLR0911", "lint.pylint.max-returns", 2),))

    assert cplc.main(root) == 0

    monkeypatch.setattr(cplc, "PACKAGE_LIMITS", (("PLR0911", "lint.pylint.max-returns", 1),))

    assert cplc.main(root) == 1
    err = capsys.readouterr().err
    assert "Too many return statements (2 > 1)" in err
    assert "split the function or class at each line above" in err
    assert "b.py" not in err


def test_a_ruff_that_cannot_run_is_not_a_pass(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """A setting ruff does not know fails the check with ruff's own message."""
    root = _package(tmp_path, {f"{cplc.PACKAGE}/a.py": "x = 1\n"})
    monkeypatch.setattr(cplc, "PACKAGE_LIMITS", (("PLR0911", "lint.pylint.max-nothing", 1),))

    assert cplc.main(root) == 1
    err = capsys.readouterr().err
    assert "max-nothing" in err
    assert "ruff could not check the package" in err


def test_this_package_is_under_its_limits() -> None:
    """The tree under test is within the line limit, the text ratio and every size limit."""
    assert cplc.main() == 0

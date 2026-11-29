"""Script tests for the package line limit in ``scripts/check_package_line_count.py``.

Pins what counts (every line of every package ``.py`` file, nested folders included,
nothing outside the package), the three verdicts (under, over, nothing counted) and
that the tree this test runs in is itself under the limit.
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


def test_this_package_is_under_its_limit() -> None:
    """The tree under test is within the hard limit."""
    assert cplc.main() == 0

"""Script tests for the dead-code gate in ``scripts/check_dead_code.py``.

Pins which strings the gate hands vulture as code (each position where a type checker
reads a string as a type), which strings stay values, and the verdicts of a real
vulture run over a tree: an import named only in a quoted type expression is used, an
import named nowhere is still reported, vulture's own options pass through, and a
tree whose config names no path is refused. One row runs vulture alone over the same
tree: it reports the quoted names, which is the reason the gate exists.
"""

from __future__ import annotations

import ast
import subprocess
import sys
from pathlib import Path

import pytest

from scripts import check_dead_code as cdc

_CONFIG = '[tool.vulture]\npaths = ["pkg", "tool.py"]\nmin_confidence = 90\n'
# Each import is named only inside a string: an annotation, a ``cast`` target, a bound.
_QUOTED_ONLY = (
    "from typing import TYPE_CHECKING, TypeVar, cast\n"
    "\n"
    "if TYPE_CHECKING:\n"
    "    from decimal import Decimal\n"
    "    from fractions import Fraction\n"
    "    from numbers import Number\n"
    "\n"
    'NumberT = TypeVar("NumberT", bound="Number")\n'
    "\n"
    "\n"
    'def widen(value: "Decimal") -> object:\n'
    '    return cast("Fraction", value)\n'
)
_QUOTED_ONLY_IN_A_FILE_PATH = (
    "from typing import TYPE_CHECKING\n"
    "\n"
    "if TYPE_CHECKING:\n"
    "    from uuid import UUID\n"
    "\n"
    'IDENTIFIER: "UUID | None" = None\n'
)


def _tree(root: Path, files: dict[str, str]) -> Path:
    """Write ``files`` (relative path -> text) under ``root`` and return ``root``."""
    for relative, text in files.items():
        path = root / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        _ = path.write_text(text, encoding="utf-8")
    return root


@pytest.mark.parametrize(
    ("source", "expected"),
    [
        (
            'def f(x: "A", *args: "B", **kwargs: "C") -> "D": ...',
            {
                "A",
                "B",
                "C",
                "D",
            },
        ),
        ('async def f(*, x: "A") -> "B": ...', {"A", "B"}),
        ('x: "dict[str, A]" = {}', {"dict[str, A]"}),
        ('class C:\n    x: list["A"]', {"A"}),
        ('x: "A" | None', {"A"}),
        ('y = cast("A", x)', {"A"}),
        ('y = typing.cast("dict[str, A]", x)', {"dict[str, A]"}),
        ('T = TypeVar("T", bound="A")', {"A"}),
        ('T = TypeVar("T", "A", "B")', {"A", "B"}),
        ('T = TypeVar("T", default="A")', {"A"}),
        ('Key: TypeAlias = "Callable[[A], B]"', {"Callable[[A], B]"}),
        ('x: Annotated["A", strawberry.lazy("pkg.module")]', {"A"}),
        ("x: \"list['A']\"", {"list['A']", "A"}),
        ('x: "\\n    A\\n"', {"\n    A\n"}),
    ],
)
def test_a_string_a_type_checker_reads_as_a_type_is_yielded(
    source: str,
    expected: set[str],
) -> None:
    """Annotations, ``cast`` targets, ``TypeVar`` arguments and ``TypeAlias`` values are types."""
    assert set(cdc.type_expressions(ast.parse(source))) == expected


@pytest.mark.parametrize(
    "source",
    [
        'x: Literal["A"]',
        'x: Annotated[int, "A"]',
        'x: Annotated[int, Field(description="A")]',
        'x: int = "A"',
        'T = TypeVar("T")',
        'y = cast(int, "A")',
        'y = other("A", x)',
        'name = "A"',
        '"""A"""',
        'x: "not a type!"',
    ],
)
def test_a_string_that_is_a_value_is_not_yielded(source: str) -> None:
    """A literal value, call argument, metadata, default or unparsable string is not a type."""
    assert set(cdc.type_expressions(ast.parse(source))) == set()


def test_an_import_named_only_in_quoted_type_expressions_is_used(
    tmp_path: Path,
    capfd: pytest.CaptureFixture[str],
) -> None:
    """A folder path and a file path both pass at the configured floor with no finding."""
    root = _tree(
        tmp_path,
        {
            "pyproject.toml": _CONFIG,
            "pkg/a.py": _QUOTED_ONLY,
            "tool.py": _QUOTED_ONLY_IN_A_FILE_PATH,
        },
    )

    assert cdc.main([], root) == 0
    assert capfd.readouterr().out == ""


def test_vulture_alone_reports_the_quoted_names(tmp_path: Path) -> None:
    """Vulture reads no string, so without the gate each quoted import is a finding.

    When this fails, vulture reads quoted type expressions itself and the gate can
    become a plain ``vulture`` call.
    """
    root = _tree(
        tmp_path,
        {
            "pyproject.toml": _CONFIG,
            "pkg/a.py": _QUOTED_ONLY,
            "tool.py": _QUOTED_ONLY_IN_A_FILE_PATH,
        },
    )

    alone = subprocess.run(
        [sys.executable, "-m", "vulture"],
        cwd=root,
        capture_output=True,
        text=True,
        check=False,
    )

    assert alone.returncode == 3
    quoted = (
        "Decimal",
        "Fraction",
        "Number",
        "UUID",
    )
    assert [name for name in quoted if f"unused import '{name}'" not in alone.stdout] == []


def test_an_import_named_nowhere_is_still_reported(
    tmp_path: Path,
    capfd: pytest.CaptureFixture[str],
) -> None:
    """Reading the quoted expressions exempts nothing else: a dead import fails the gate."""
    root = _tree(
        tmp_path,
        {"pyproject.toml": _CONFIG, "pkg/a.py": "import os\n" + _QUOTED_ONLY, "tool.py": ""},
    )

    assert cdc.main([], root) == 3
    out = capfd.readouterr().out
    assert "unused import 'os'" in out
    assert out.count("unused") == 1


def test_options_pass_through_to_vulture(
    tmp_path: Path,
    capfd: pytest.CaptureFixture[str],
) -> None:
    """A lower ``--min-confidence`` reads the audit level the configured floor hides."""
    root = _tree(
        tmp_path,
        {"pyproject.toml": _CONFIG, "pkg/a.py": _QUOTED_ONLY, "tool.py": ""},
    )

    assert cdc.main(["--min-confidence", "60"], root) == 3
    out = capfd.readouterr().out
    assert "unused function 'widen'" in out
    assert "unused import" not in out


@pytest.mark.parametrize(
    "config",
    ["", "[tool.vulture]\nmin_confidence = 90\n", "[tool.vulture]\npaths = []\n"],
)
def test_a_config_naming_no_path_is_refused(
    config: str,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """A run that would scan only the gate's own module is not a pass."""
    root = _tree(tmp_path, {"pyproject.toml": config, "pkg/a.py": "import os\n"})

    assert cdc.main([], root) == 2
    assert "names nothing to scan" in capsys.readouterr().err

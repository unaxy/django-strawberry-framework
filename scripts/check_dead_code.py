"""Run vulture with the type expressions Python keeps as strings read as code.

Vulture counts a name as used where the syntax tree spells it, and a string stays a
string to it (jendrikseipp/vulture#216): a name spelled only inside a quoted
annotation, a ``typing.cast`` target, a ``TypeVar`` bound or a ``TypeAlias`` value is
reported unused, though ruff and basedpyright both read it there. Those strings are
required spellings here, not a style to refactor away: ruff quotes a
``TYPE_CHECKING``-only name in every module without ``from __future__ import
annotations`` (``quote-annotations``) and every ``cast`` target (``TC006``), a
stub-only bound has no runtime spelling, and ``Annotated["T", strawberry.lazy(...)]``
is Strawberry's own idiom.

So this gate hands vulture the code it cannot see through the seam vulture gives for
that, a Python module added to the scanned paths (its README, "Whitelists"): every
quoted type expression under ``[tool.vulture] paths``, written as code into a
temporary module scanned beside them. No name is exempted by hand and nothing is kept
between runs, so an expression that leaves the source leaves the module with it.

Usage::

    uv run python scripts/check_dead_code.py                      # the gate
    uv run python scripts/check_dead_code.py --min-confidence 60  # the audit, read by hand

Options pass through to vulture. ``[tool.vulture]`` in ``pyproject.toml`` owns the
paths and the gated confidence floor. The exit code is vulture's, and ``2`` when the table
names no path, holds any other key (``ignore_names``, ``ignore_decorators`` and ``exclude``
hide findings no ledger counts) or leaves a tracked module under none of its paths.
"""

from __future__ import annotations

import ast
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import TYPE_CHECKING

import tomli

try:
    import _git
except ModuleNotFoundError:  # imported as ``scripts.check_dead_code`` (repo root on path)
    from scripts import _git

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator, Sequence

    from typing_extensions import TypeIs

REPO_ROOT = Path(__file__).resolve().parent.parent


def _called(node: ast.expr) -> str | None:
    """Return the last name of a dotted reference: ``cast`` for ``typing.cast``."""
    if isinstance(node, ast.Name):
        return node.id
    return node.attr if isinstance(node, ast.Attribute) else None


def _type_positions(node: ast.AST) -> Iterator[ast.expr | None]:
    """Yield the expressions under ``node`` that a type checker reads as types."""
    if isinstance(node, ast.arg):
        yield node.annotation
    elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
        yield node.returns
    elif isinstance(node, ast.AnnAssign):
        yield node.annotation
        if _called(node.annotation) == "TypeAlias":
            yield node.value
    elif isinstance(node, ast.Call):
        name = _called(node.func)
        if name == "cast":
            yield from node.args[:1]
        elif name == "TypeVar":
            yield from node.args[1:]
            yield from (kw.value for kw in node.keywords if kw.arg in {"bound", "default"})


def _quoted(node: ast.AST) -> Iterator[str]:
    """Yield each string inside a type expression that is itself a type expression.

    A ``Literal``'s values and the metadata of an ``Annotated`` (``strawberry.lazy(
    "module")``) are values, not types. A string that does not parse is ruff's and
    basedpyright's to report.
    """
    subscripted = _called(node.value) if isinstance(node, ast.Subscript) else None
    if isinstance(node, ast.Constant):
        if isinstance(node.value, str):
            try:
                inner = ast.parse(f"({node.value})", mode="eval")
            except SyntaxError:
                return
            yield node.value
            yield from _quoted(inner)
    elif isinstance(node, ast.Subscript) and subscripted == "Annotated":
        for annotated in node.slice.elts[:1] if isinstance(node.slice, ast.Tuple) else ():
            yield from _quoted(annotated)
    elif subscripted != "Literal":
        for child in ast.iter_child_nodes(node):
            yield from _quoted(child)


def type_expressions(tree: ast.AST) -> Iterator[str]:
    """Yield every quoted type expression in ``tree``, as the source spells it."""
    for node in ast.walk(tree):
        for position in _type_positions(node):
            if position is not None:
                yield from _quoted(position)


def _is_table(value: object) -> TypeIs[dict[str, object]]:
    """Return whether ``value`` is a TOML table."""
    return isinstance(value, dict)


def _is_array(value: object) -> TypeIs[list[object]]:
    """Return whether ``value`` is a TOML array."""
    return isinstance(value, list)


def scanned_paths(root: Path) -> list[str]:
    """Return ``[tool.vulture] paths`` of ``root``'s ``pyproject.toml``.

    Raises:
        ValueError: The table names no path, holds a key that can hide a finding, or leaves
            a tracked module out.

    """
    # ``tomli.loads`` returns ``dict[str, Any]``; this alias hands the read an ``object``.
    toml_loads: Callable[[str], dict[str, object]] = tomli.loads
    table: object = toml_loads((root / "pyproject.toml").read_text(encoding="utf-8"))
    for key in ("tool", "vulture"):
        table = table.get(key) if _is_table(table) else None
    named = table.get("paths") if _is_table(table) else None
    paths = [path for path in named if isinstance(path, str)] if _is_array(named) else []
    if not _is_table(table) or not paths:
        raise ValueError("paths names nothing to scan")
    if hiding := sorted(table.keys() - {"paths", "min_confidence"}):
        raise ValueError(f"{', '.join(hiding)} may hide a finding: fix it at its source")
    tracked = _git.run_git(root, "ls-files", "-z", "--", "*.py", check=True).stdout.split("\0")
    for module in filter(None, tracked):
        if not any(Path(module).is_relative_to(path) for path in paths):
            raise ValueError(f"paths does not hold {module}")
    return paths


def main(argv: Sequence[str], root: Path = REPO_ROOT) -> int:
    """Run vulture over ``root``'s configured paths and their quoted type expressions."""
    try:
        paths = scanned_paths(root)
    except ValueError as error:
        print(f"check-dead-code: [tool.vulture] {error}", file=sys.stderr)
        return 2
    expressions: set[str] = set()
    for path in paths:
        target = root / path
        for module in [target] if target.is_file() else sorted(target.rglob("*.py")):
            tree = ast.parse(module.read_text(encoding="utf-8"), filename=str(module))
            expressions.update(type_expressions(tree))
    with tempfile.TemporaryDirectory() as folder:
        quoted = Path(folder, "quoted_type_expressions.py")
        code = "".join(f"({expression})\n" for expression in sorted(expressions))
        _ = quoted.write_text(code, encoding="utf-8")
        command = [
            sys.executable,
            "-m",
            "vulture",
            *paths,
            str(quoted),
            *argv,
        ]
        return subprocess.run(command, cwd=root, check=False).returncode


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))

"""Refuse a package past its line limit, its text ratio or its functions' size limits.

Every line of every ``.py`` file under ``django_strawberry_framework/`` counts: code,
docstrings, comments and blank lines alike, as ``wc -l`` reads them. The total may not
exceed ``MAX_PACKAGE_LINES``. The limit is a budget, not a target: code that leans on a
dependency (Django, django-filter, DRF, Strawberry, graphql-core) instead of restating
it, and that shares one helper instead of repeating a block, is how the package stays
under it (AGENTS.md).

``MAX_TEXT_PER_100_CODE`` limits the docstring and comment lines per 100 lines of code. A
docstring's own blank lines are text; other blank lines, and a comment after code, are not
text. The limit only falls: lower it when a change brings the ratio down.

``PACKAGE_LIMITS`` holds each package function and class to the package's own worst value
per ruff size rule, where ``[tool.ruff.lint.pylint]`` / ``mccabe`` in ``pyproject.toml``
allow what a script or a test needs. A limit only falls: split the function ruff names, and
lower the entry when a change shrinks the worst one (docs/ruffing.md "Measuring").

Usage::

    uv run python scripts/check_package_line_count.py

Exit code ``1`` when the total, the ratio or a function is over its limit, ruff cannot run, or
no file was counted.
"""

from __future__ import annotations

import ast
import io
import subprocess
import sys
import tokenize
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
PACKAGE = "django_strawberry_framework"
#: The hard limit on the package's total ``.py`` lines.
MAX_PACKAGE_LINES = 89_000
#: The most docstring and comment lines the package may hold per 100 lines of code.
MAX_TEXT_PER_100_CODE = 84
#: The syntax nodes that can hold a docstring.
DOCUMENTED_NODES = (
    ast.Module,
    ast.ClassDef,
    ast.FunctionDef,
    ast.AsyncFunctionDef,
)
#: ``(rule, ruff setting, limit)`` per size rule the package keeps below ``pyproject.toml``'s
#: value; a rule not listed is at its package maximum there.
PACKAGE_LIMITS = (
    ("C901", "lint.mccabe.max-complexity", 31),
    ("PLR0904", "lint.pylint.max-public-methods", 16),
    ("PLR0911", "lint.pylint.max-returns", 17),
    ("PLR0912", "lint.pylint.max-branches", 25),
    ("PLR0913", "lint.pylint.max-args", 13),
    ("PLR0914", "lint.pylint.max-locals", 41),
    ("PLR0915", "lint.pylint.max-statements", 86),
    ("PLR1702", "lint.pylint.max-nested-blocks", 5),
    ("PLW0717", "lint.pylint.max-statements-in-try", 12),
)


def package_line_count(root: Path) -> tuple[int, int]:
    """Return ``(files, lines)`` over every ``.py`` file under ``root``'s package."""
    files = sorted((root / PACKAGE).rglob("*.py"))
    return len(files), sum(len(path.read_bytes().splitlines()) for path in files)


def text_and_code_lines(source: str) -> tuple[int, int]:
    """Return ``(docstring and comment lines, code lines)`` of one module's ``source``."""
    text = {
        token.start[0]
        for token in tokenize.generate_tokens(io.StringIO(source).readline)
        if token.type == tokenize.COMMENT and token.line.lstrip().startswith("#")
    }
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, DOCUMENTED_NODES) and ast.get_docstring(node, clean=False) is not None:
            docstring = node.body[0]
            text.update(range(docstring.lineno, (docstring.end_lineno or docstring.lineno) + 1))
    lines = enumerate(source.splitlines(), start=1)
    return len(text), sum(bool(line.strip()) and number not in text for number, line in lines)


def over_text_limit(root: Path) -> str:
    """Return how ``root``'s package breaks ``MAX_TEXT_PER_100_CODE`` and the fix, else ``""``."""
    counts = [
        text_and_code_lines(path.read_text(encoding="utf-8"))
        for path in (root / PACKAGE).rglob("*.py")
    ]
    text = sum(text for text, _ in counts)
    code = sum(code for _, code in counts)
    if text * 100 <= code * MAX_TEXT_PER_100_CODE:
        return ""
    excess = text - code * MAX_TEXT_PER_100_CODE // 100
    return (
        f"package-text-ratio: {text:,} docstring and comment lines for {code:,} lines of code; "
        f"{excess:,} over the limit of {MAX_TEXT_PER_100_CODE} per 100. Remove text that repeats "
        "a spec, another docstring or the code itself; keep a warning that is written nowhere "
        "else. Never raise the limit."
    )


def over_size_limits(root: Path) -> str:
    """Return what in ``root``'s package breaks ``PACKAGE_LIMITS`` and the fix, else ``""``."""
    command = [
        sys.executable,
        "-m",
        "ruff",
        "check",
        "--quiet",
        "--ignore-noqa",
        "--output-format=concise",
        f"--select={','.join(rule for rule, _, _ in PACKAGE_LIMITS)}",
        *(f"--config={setting}={limit}" for _, setting, limit in PACKAGE_LIMITS),
        PACKAGE,
    ]
    result = subprocess.run(command, cwd=root, capture_output=True, text=True, check=False)
    if not result.returncode:
        return ""
    # ruff lists its findings on stdout and says why it could not run on stderr alone.
    advice = (
        "split the function or class at each line above into smaller ones; never raise its "
        "limit in PACKAGE_LIMITS."
        if result.stdout
        else "ruff could not check the package; fix the error above."
    )
    return f"{result.stdout}{result.stderr}package-size-limits: {advice}"


def main(root: Path = REPO_ROOT) -> int:
    """Print the package's line total and what is over a limit; ``1`` when anything is."""
    files, lines = package_line_count(root)
    summary = f"package-line-count: {lines:,} of {MAX_PACKAGE_LINES:,} lines in {files} file(s)"
    if not files:
        print(f"{summary}; no file was counted", file=sys.stderr)
        return 1
    if lines > MAX_PACKAGE_LINES:
        print(
            f"{summary}; {lines - MAX_PACKAGE_LINES:,} over the limit. Remove lines before "
            "adding more: call the dependency's own API, share one helper, delete what "
            "no caller reaches.",
            file=sys.stderr,
        )
        return 1
    if over := over_text_limit(root) or over_size_limits(root):
        print(over, file=sys.stderr)
        return 1
    print(f"{summary}; {MAX_PACKAGE_LINES - lines:,} left")
    return 0


if __name__ == "__main__":
    sys.exit(main())

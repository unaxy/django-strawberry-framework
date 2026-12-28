"""Refuse a package that grows past its line limit or its functions' size limits.

Every line of every ``.py`` file under ``django_strawberry_framework/`` counts: code,
docstrings, comments and blank lines alike, as ``wc -l`` reads them. The total may not
exceed ``MAX_PACKAGE_LINES``. The limit is a budget, not a target: code that leans on a
dependency (Django, django-filter, DRF, Strawberry, graphql-core) instead of restating
it, and that shares one helper instead of repeating a block, is how the package stays
under it (AGENTS.md).

``PACKAGE_LIMITS`` holds each package function and class to the package's own worst value
per ruff size rule, where ``[tool.ruff.lint.pylint]`` / ``mccabe`` in ``pyproject.toml``
allow what a script or a test needs. A limit only falls: split the function ruff names, and
lower the entry when a change shrinks the worst one (docs/ruffing.md "Measuring").

Usage::

    uv run python scripts/check_package_line_count.py

Exit code ``1`` when the total or a function is over its limit, ruff cannot run, or no file
was counted.
"""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
PACKAGE = "django_strawberry_framework"
#: The hard limit on the package's total ``.py`` lines.
MAX_PACKAGE_LINES = 95_000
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
    """Print the package's line total and oversized functions; ``1`` when either is over."""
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
    if oversized := over_size_limits(root):
        print(oversized, file=sys.stderr)
        return 1
    print(f"{summary}; {MAX_PACKAGE_LINES - lines:,} left")
    return 0


if __name__ == "__main__":
    sys.exit(main())

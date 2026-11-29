"""Refuse a package that grows past its hard line limit.

Every line of every ``.py`` file under ``django_strawberry_framework/`` counts: code,
docstrings, comments and blank lines alike, as ``wc -l`` reads them. The total may not
exceed ``MAX_PACKAGE_LINES``. The limit is a budget, not a target: code that leans on a
dependency (Django, django-filter, DRF, Strawberry, graphql-core) instead of restating
it, and that shares one helper instead of repeating a block, is how the package stays
under it (AGENTS.md).

Usage::

    uv run python scripts/check_package_line_count.py

Exit code ``1`` when the total is over the limit or no file was counted.
"""

from __future__ import annotations

import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
PACKAGE = "django_strawberry_framework"
#: The hard limit on the package's total ``.py`` lines.
MAX_PACKAGE_LINES = 100_000


def package_line_count(root: Path) -> tuple[int, int]:
    """Return ``(files, lines)`` over every ``.py`` file under ``root``'s package."""
    files = sorted((root / PACKAGE).rglob("*.py"))
    return len(files), sum(len(path.read_bytes().splitlines()) for path in files)


def main(root: Path = REPO_ROOT) -> int:
    """Print the package's line total against the limit; ``1`` when it is over."""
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
    print(f"{summary}; {MAX_PACKAGE_LINES - lines:,} left")
    return 0


if __name__ == "__main__":
    sys.exit(main())

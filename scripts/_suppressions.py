"""Read the comments that tell ruff to skip a rule, an import block or a layout.

ruff reads each ``#``-separated part of a comment on its own, isort's ``skip`` anywhere in
one. A part that names rule codes yields them; every other form is refused. The reading errs
toward yielding: a spelling ruff ignores may count, one it honours may not pass unread.
"""

from __future__ import annotations

import re
from typing import TYPE_CHECKING, NamedTuple

if TYPE_CHECKING:
    from collections.abc import Iterator

#: A ruff rule code.
CODE = r"[A-Z]+[0-9]+"
_FILE_LEVEL = re.compile(
    r"\s*(?:(?:ruff|flake8)\s*:\s*noqa|ruff\s*:\s*file-ignore)\b",
    re.IGNORECASE,
)
_LAYOUT = re.compile(
    r".*isort\s*:\s*(?:skip|(?:split|off)\b(?!-))"
    r"|\s*(?:fmt\s*:\s*(?:off|skip)|yapf\s*:\s*disable)\b",
    re.IGNORECASE | re.DOTALL,
)
#: A suppression that can name codes, then whatever the comment says after them.
_NOQA = re.compile(
    rf"\s*(?i:noqa)\b(?::\s*(?P<codes>{CODE}(?:[\s,]*{CODE})*))?(?P<rest>.*)",
    re.DOTALL,
)
_BRACKETED = re.compile(
    r"\s*(?i:ruff\s*:\s*(?:ignore|disable))\b"
    rf"(?:\s*\[\s*(?P<codes>{CODE}(?:\s*,\s*{CODE})*)\s*,?\s*\])?(?P<rest>.*)",
    re.DOTALL,
)
#: Separators a reason may open with; what is left must say something.
_REASON_LEAD = " \t-:;,."


class Suppression(NamedTuple):
    """One part of a comment that silences ruff: its rule ``codes``, or why it is refused."""

    codes: tuple[str, ...] = ()
    reasoned: bool = False
    refusal: str | None = None


def read(comment: str) -> Iterator[Suppression]:
    """Yield each suppression in ``comment``, a comment token's text."""
    for part in comment.split("#")[1:]:
        text = f"`#{part.rstrip()}`"
        if _FILE_LEVEL.match(part):
            why = f"file-level {text} (pyproject.toml owns which rules a file skips)"
            yield Suppression(refusal=why)
        elif _LAYOUT.match(part):
            why = f"{text} switches import sorting or the formatter off: drop it"
            yield Suppression(refusal=why)
        elif found := _NOQA.match(part) or _BRACKETED.match(part):
            if found["codes"]:
                codes = tuple(re.findall(CODE, found["codes"]))
                yield Suppression(codes, reasoned=bool(found["rest"].strip(_REASON_LEAD)))
            else:
                why = f"blanket or malformed {text}: name its codes as `# noqa: E501, F401`"
                yield Suppression(refusal=why)

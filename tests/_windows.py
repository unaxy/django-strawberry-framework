"""Planned connection windows built directly, for tests that run no optimizer.

The planner publishes every window with the fetch that fills its page. A test that hands a
resolver or a plan a window of its own varies the slice and the cursor vocabulary, so
``make_window`` supplies a counted fetch that loads nothing.
"""

from typing import TYPE_CHECKING

from apps.library.models import Book

from django_strawberry_framework.optimizer.plans import PlannedWindow, WindowFetch
from django_strawberry_framework.utils.connections import ConnectionWindowBounds, FetchMode

if TYPE_CHECKING:
    from django_strawberry_framework.keyset import CursorState


def make_window(
    *,
    offset: int = 0,
    limit: int,
    cursor_state: "CursorState | None" = None,
    to_attr: str = "_dst_books_connection",
) -> PlannedWindow:
    """Return the forward window ``[offset:offset + limit]``, its page under ``to_attr``."""
    return PlannedWindow(
        ConnectionWindowBounds(offset=offset, limit=limit, reverse=False),
        cursor_state,
        WindowFetch(to_attr, FetchMode.COUNTED, frozenset(), Book.objects.none()),
    )

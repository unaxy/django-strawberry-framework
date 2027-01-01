"""What one machine needs for the load test's work when this package has no part in it.

``load_test.py`` limits its slow answers by this, so the limits drop on a faster machine, and work
that the package does for a request cannot raise them. What it does to a whole server process, as a
busy thread would, slows this too, and only the seconds no machine may pass catch that. Django must
be set up before this is imported.
"""

from __future__ import annotations

from django.contrib.auth.models import User
from django.db import transaction

#: How often a request reads the shelf, which makes it cost about what one of the load's does.
SHELVES = 4
#: The users that every fourth request writes to, as the load's updates share a few items.
HOT_USERS = 5


def answer(turn: int) -> list[object]:
    """Read the shelf, and on every fourth turn hold a row that other clients want meanwhile."""
    if turn % 4:
        return [_shelf() for _ in range(SHELVES)]
    name = User.objects.order_by("pk")[turn // 4 % HOT_USERS].username
    with transaction.atomic():
        user = User.objects.select_for_update().get(username=name)
        user.last_name = f"{turn}"
        user.save()
        return [_shelf() for _ in range(SHELVES)]


def _shelf() -> list[object]:
    """Return ten items, each with its category and three of its entries."""
    from apps.products.models import Entry, Item

    items = list(Item.objects.select_related("category").order_by("pk")[:10])
    values: dict[int, list[tuple[str, str]]] = {}
    for entry in Entry.objects.select_related("property").filter(item__in=items).order_by("pk"):
        values.setdefault(entry.item_id, []).append((entry.value, entry.property.name))
    return [
        (
            item.pk,
            item.name,
            item.description,
            item.category.name,
            values.get(item.pk or 0, [])[:3],
        )
        for item in items
    ]

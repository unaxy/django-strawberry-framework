"""Live GraphQL HTTP sweep comparing every page of a connection with a slice of its rows.

Hand-picked pages elsewhere pin one rule each; these rows pin that the rules
compose. Each case fixes a connection and a page size, posts that size under
every ``after:`` / ``before:`` pair the first parent's own cursors make, in four
selections, and holds each answer to a page cut from a plain Python list:

- the offset engine and the keyset seek (``Meta.cursor_field``);
- a root connection, and one nested under several parents (one batched window)
  or a single parent (the plain ``LIMIT`` shortcut), over a foreign key and a
  many-to-many;
- a parent with several rows, one with a single row and one with none, all
  reading cursors minted on the first;
- a page that counts, one that only probes for a next page, one of edges alone
  and one of page flags alone, which the optimizer fetches differently.

The page rules are Relay's as each cursor kind documents them: an offset cursor
is a position in the parent's own list (Strawberry's slicing, spec-033
Decision 5), a keyset cursor a place in the order that every parent's rows are
compared with (spec-030 "Keyset cursors"). ``first`` with ``last`` is refused on
every connection and pinned in ``test_connection_pagination_api.py``.
"""

from collections.abc import Callable
from dataclasses import dataclass

import pytest
from apps.library import models as library
from apps.products.models import Category, Item
from apps.products.services import create_users, seed_data
from django.contrib.auth import get_user_model
from django.test import Client
from graphql_client import (
    JSONObject,
    assert_graphql_success,
    json_list,
    json_object,
    json_str,
    saved_pk,
)
from strawberry.relay.utils import SliceMetadata, to_base64

from tests._info import unread_info

#: The page size a connection serves when a request names none (``relay_max_results``).
_PAGE_CAP = 100

#: One row: the text its node answers, and what the connection orders it by.
_Row = tuple[str, tuple[int, ...]]

#: One page argument: ``("first", 2)``, ``("last", 2)``, or ``None`` for neither.
_Size = tuple[str, int] | None

#: A page's rows, ``hasPreviousPage`` and ``hasNextPage``.
_Page = tuple[list[_Row], bool, bool]


def _offset_page(
    rows: list[_Row],
    size: _Size,
    after: int | None,
    before: int | None,
) -> _Page:
    """Cut the page of an offset connection: both cursors are positions in ``rows``.

    A page holding ``before`` ends there, one without ends at the list's end. A page whose
    cursors cross is empty, and its flags are the installed engine's.
    """
    name, count = size or ("first", _PAGE_CAP)
    start = 0 if after is None else after + 1
    if name == "last" and count and before is None:
        left = rows[start:]
        return left[-count:], len(left) > count, False
    if name == "last" and count and before is not None:
        start, end = max(start, before - count), before
    else:
        end = start + count if before is None else min(start + count, before)
    if end < start:
        return [], *_crossed_flags(start, end)
    return rows[start:end], start > 0, len(rows) > end


def _crossed_flags(start: int, end: int) -> tuple[bool, bool]:
    """``hasPreviousPage`` and ``hasNextPage`` of the empty page from ``start`` back to ``end``.

    From strawberry-graphql 0.345.3 on the engine reads crossed cursors as the slice ``0:0``,
    with neither neighbour. Before it the page keeps its ``start``, and ``ListConnection`` reads
    a next page off ``expected + 1`` fetched rows, which no rows are when ``expected`` is ``-1``.
    """
    engine_slice = SliceMetadata.from_arguments(
        unread_info(),
        after=to_base64("arrayconnection", start - 1),
        before=to_base64("arrayconnection", end),
        max_results=_PAGE_CAP,
    )
    return engine_slice.start > 0, engine_slice.expected == -1


def _keyset_page(
    rows: list[_Row],
    size: _Size,
    after: _Row | None,
    before: _Row | None,
) -> _Page:
    """Cut the page of a keyset connection: the rows ordered strictly between both cursors.

    The flag in the page's own direction says whether the size left rows out; a supplied
    cursor answers the other one. ``before`` answers ``hasNextPage`` only where no size does.
    """
    name, count = size or ("first", _PAGE_CAP)
    left = [
        row
        for row in rows
        if (after is None or row[1] > after[1]) and (before is None or row[1] < before[1])
    ]
    if name == "last" and count:
        return left[-count:], len(left) > count, before is not None
    more = len(left) > count or (size is None and before is not None)
    return left[:count], after is not None, more


@dataclass(frozen=True)
class _Surface:
    """One connection the sweep pages.

    ``seed`` creates each parent's rows and returns them in the connection's order, the
    parent whose cursors every page uses first. ``document`` takes the aliased pages, and
    ``holders`` reads the object holding them back off the data, per parent.
    """

    field: str
    label: str
    keyset: bool
    counted: bool
    document: str
    holders: Callable[[JSONObject], dict[str, JSONObject]]
    seed: Callable[[], dict[str, list[_Row]]]


def _root(data: JSONObject) -> dict[str, JSONObject]:
    return {"root": data}


def _listed(field: str, name: str) -> Callable[[JSONObject], dict[str, JSONObject]]:
    """Read the parents of a plain list field, by ``name``."""
    return lambda data: {json_str(row, name): json_object(row) for row in json_list(data, field)}


def _connected(field: str, name: str) -> Callable[[JSONObject], dict[str, JSONObject]]:
    """Read the parents of a root connection, by ``name``."""
    return lambda data: {
        json_str(edge, "node", name): json_object(edge, "node")
        for edge in json_list(data, field, "edges")
    }


def _seed_genres() -> dict[str, list[_Row]]:
    genres = [library.Genre.objects.create(name=f"genre-{index}") for index in range(4)]
    return {"root": [(genre.name, (saved_pk(genre.pk),)) for genre in genres]}


def _seed_books(parents: int) -> Callable[[], dict[str, list[_Row]]]:
    """Books of four, one and no genres; the single genre is the first book's third."""

    def seed() -> dict[str, list[_Row]]:
        genres = _seed_genres()["root"]
        branch = library.Branch.objects.create(name="Central", city="Boston")
        shelf = library.Shelf.objects.create(code="A-1", topic="general", branch=branch)
        held = {"many": genres, "one": genres[2:3], "none": genres[:0]}
        kept = dict(list(held.items())[:parents])
        for title, rows in kept.items():
            book = library.Book.objects.create(title=title, shelf=shelf)
            book.genres.set(library.Genre.objects.filter(name__in=[name for name, _ in rows]))
        return kept

    return seed


def _seed_issues(parents: int) -> Callable[[], dict[str, list[_Row]]]:
    """Periodicals of four, one and no issues, newest number first.

    ``one``'s only issue shares its number with a ``many`` issue, so against that issue's
    cursor the ``id`` half of the order decides.
    """

    def seed() -> dict[str, list[_Row]]:
        numbers = {
            "many": (
                4,
                3,
                2,
                1,
            ),
            "one": (3,),
            "none": (),
        }
        kept: dict[str, list[_Row]] = {}
        for name, held in list(numbers.items())[:parents]:
            periodical = library.Periodical.objects.create(name=name)
            issues = [
                library.Issue.objects.create(
                    periodical=periodical,
                    number=number,
                    title=f"{name}-{index}",
                )
                for index, number in enumerate(held)
            ]
            kept[name] = [(issue.title, (-issue.number, saved_pk(issue.pk))) for issue in issues]
        return kept

    return seed


def _seed_root_issues() -> dict[str, list[_Row]]:
    """Every periodical's issues in one list, in the declared ``("-number", "id")`` order."""
    issues = [row for rows in _seed_issues(3)().values() for row in rows]
    return {"root": sorted(issues, key=lambda row: row[1])}


def _seed_items(parents: int) -> Callable[[], dict[str, list[_Row]]]:
    """Seeded categories narrowed to four, one and no items."""

    def seed() -> dict[str, list[_Row]]:
        _ = seed_data(4)
        kept: dict[str, list[_Row]] = {}
        categories = list(Category.objects.order_by("pk")[:parents])
        for category, width in zip(categories, (4, 1, 0), strict=False):
            items = list(Item.objects.filter(category=category).order_by("pk"))[:width]
            kept[category.name] = [(item.name, (saved_pk(item.pk),)) for item in items]
            held = [item.pk for item in items]
            _ = Item.objects.filter(category=category).exclude(pk__in=held).delete()
        _ = Category.objects.exclude(name__in=kept).delete()
        return kept

    return seed


def _genres_of_books(parents: int) -> _Surface:
    return _Surface(
        field="genresConnection",
        label="name",
        keyset=False,
        counted=True,
        document="{ allLibraryBooks { title %s } }",
        holders=_listed("allLibraryBooks", "title"),
        seed=_seed_books(parents),
    )


def _items_of_categories(parents: int) -> _Surface:
    return _Surface(
        field="itemsConnection",
        label="name",
        keyset=False,
        counted=False,
        document="{ allCategories { edges { node { name %s } } } }",
        holders=_connected("allCategories", "name"),
        seed=_seed_items(parents),
    )


def _issues_of_periodicals(parents: int) -> _Surface:
    return _Surface(
        field="issuesConnection",
        label="title",
        keyset=True,
        counted=True,
        document="{ allLibraryPeriodicalsConnection { edges { node { name %s } } } }",
        holders=_connected("allLibraryPeriodicalsConnection", "name"),
        seed=_seed_issues(parents),
    )


_SURFACES = {
    "offset-root": _Surface(
        field="allLibraryGenresConnection",
        label="name",
        keyset=False,
        counted=True,
        document="{ %s }",
        holders=_root,
        seed=_seed_genres,
    ),
    "offset-m2m-several-parents": _genres_of_books(3),
    "offset-m2m-one-parent": _genres_of_books(1),
    "offset-fk-several-parents": _items_of_categories(3),
    "offset-fk-one-parent": _items_of_categories(1),
    "keyset-root": _Surface(
        field="allLibraryIssuesConnection",
        label="title",
        keyset=True,
        counted=True,
        document="{ %s }",
        holders=_root,
        seed=_seed_root_issues,
    ),
    "keyset-fk-several-parents": _issues_of_periodicals(3),
    "keyset-fk-one-parent": _issues_of_periodicals(1),
}

#: Neither argument, then each of them empty, one row, two rows, and past every parent's end.
_SIZES: dict[str, _Size] = {
    "no-size": None,
    "first-0": ("first", 0),
    "first-1": ("first", 1),
    "first-2": ("first", 2),
    "first-9": ("first", 9),
    "last-0": ("last", 0),
    "last-1": ("last", 1),
    "last-2": ("last", 2),
    "last-9": ("last", 9),
}

_EDGES = "edges { cursor node { %s } }"
_PAGE_INFO = "pageInfo { hasPreviousPage hasNextPage startCursor endCursor }"


def _selections(surface: _Surface) -> dict[tuple[str, ...], str]:
    """The page keys each selection reads, and its GraphQL."""
    edges = _EDGES % surface.label
    probed = {
        ("edges", "pageInfo"): f"{edges} {_PAGE_INFO}",
        ("edges",): edges,
        ("pageInfo",): _PAGE_INFO,
    }
    counted = {("edges", "pageInfo", "totalCount"): f"{edges} {_PAGE_INFO} totalCount"}
    return {**probed, **counted} if surface.counted else probed


def _staff_client() -> Client:
    """A staff viewer, whom every hook on these types shows every row."""
    _ = create_users(1)
    client = Client()
    client.force_login(get_user_model().objects.get(username="staff_1"))
    return client


def _post(
    surface: _Surface,
    client: Client,
    pages: dict[str, str],
    selection: str,
) -> dict[str, JSONObject]:
    """Post every page under its alias in one document; return each parent's aliases."""
    aliased = " ".join(
        f"{alias}: {surface.field}{arguments} {{ {selection} }}"
        for alias, arguments in pages.items()
    )
    return surface.holders(assert_graphql_success(surface.document % aliased, client=client))


def _minted(surface: _Surface, client: Client, seeded: dict[str, list[_Row]]) -> dict[str, str]:
    """Every row's cursor, by parent and text, from one page holding them all."""
    holders = _post(surface, client, {"all": ""}, _EDGES % surface.label)
    assert set(holders) == set(seeded)
    return {
        f"{parent}/{json_str(edge, 'node', surface.label)}": json_str(edge, "cursor")
        for parent, holder in holders.items()
        for edge in json_list(holder, "all", "edges")
    }


def _payload(
    surface: _Surface,
    page: _Page,
    cursors: list[str],
    total: int,
) -> JSONObject:
    """The whole JSON page for ``page``, its rows' ``cursors`` beside them."""
    rows, previous, following = page
    return {
        "edges": [
            {"cursor": cursor, "node": {surface.label: text}}
            for cursor, (text, _) in zip(cursors, rows, strict=True)
        ],
        "pageInfo": {
            "hasPreviousPage": previous,
            "hasNextPage": following,
            "startCursor": cursors[0] if cursors else None,
            "endCursor": cursors[-1] if cursors else None,
        },
        "totalCount": total,
    }


def _mismatches(surface: _Surface, size: _Size) -> tuple[int, dict[str, object]]:
    """Page every cursor pair in every selection; return the pages compared and those unlike the list.

    ``None`` beside each of the first parent's cursors is the argument left out.
    """
    seeded = surface.seed()
    client = _staff_client()
    cursors = _minted(surface, client, seeded)
    source, rows = next(iter(seeded.items()))
    ends = [None, *range(len(rows))]
    pairs = {
        f"p{index}": pair
        for index, pair in enumerate((after, before) for after in ends for before in ends)
    }

    def arguments(after: int | None, before: int | None) -> str:
        """The page's arguments as GraphQL, or nothing where it has none."""
        given = [f"{size[0]}: {size[1]}"] if size else []
        given += [
            f'{name}: "{cursors[f"{source}/{rows[end][0]}"]}"'
            for name, end in (("after", after), ("before", before))
            if end is not None
        ]
        return f"({', '.join(given)})" if given else ""

    def expected(parent: str, after: int | None, before: int | None) -> JSONObject:
        held = seeded[parent]
        page = (
            _keyset_page(
                held,
                size,
                None if after is None else rows[after],
                None if before is None else rows[before],
            )
            if surface.keyset
            else _offset_page(held, size, after, before)
        )
        return _payload(
            surface,
            page,
            [cursors[f"{parent}/{text}"] for text, _ in page[0]],
            len(held),
        )

    documents = {alias: arguments(*pair) for alias, pair in pairs.items()}
    compared = 0
    unlike: dict[str, object] = {}
    for keys, selection in _selections(surface).items():
        holders = _post(surface, client, documents, selection)
        assert set(holders) == set(seeded)
        for parent, holder in holders.items():
            for alias, (after, before) in pairs.items():
                whole = expected(parent, after, before)
                wanted = {key: whole[key] for key in keys}
                compared += 1
                if holder[alias] != wanted:
                    case = f"{parent} after={after} before={before} {'+'.join(keys)}"
                    unlike[case] = {"served": holder[alias], "expected": wanted}
    return compared, unlike


@pytest.mark.django_db
@pytest.mark.parametrize("size", _SIZES)
@pytest.mark.parametrize("surface", _SURFACES)
def test_every_cursor_pair_serves_the_page_a_plain_slice_holds(surface: str, size: str) -> None:
    """Rows, cursors, page flags and ``totalCount`` equal the page cut from the rows.

    Every pair of the first parent's four cursors, each also left out, crossed and equal
    pairs included, whichever way the page is fetched.
    """
    compared, unlike = _mismatches(_SURFACES[surface], _SIZES[size])
    assert unlike == {}
    assert compared >= 75

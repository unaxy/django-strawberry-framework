"""A ``get_queryset`` hook may join the many-to-many link its own relation is read through.

``BookType.get_queryset`` is the hook under test: it keeps the books of one genre, counts a book's
genres, or orders by them, and a genre reads its ``books`` through that same link. The rows a
genre shows are the ones the hook returns for every book, kept where the genre holds the book:
the genre the hook joins and the genre the relation is read under are two different rows.
Expected rows are worked out in Python from the hook's own rows and the stored links. Each claim
holds for the list, the connection and a page of it, with and without the optimizer, sync and
async, at two sizes with one statement count.
"""

from collections.abc import Callable
from typing import TypeAlias

import pytest
import strawberry
from apps.library import models
from asgiref.sync import sync_to_async
from django.db import connection
from django.db.models import Count, F, Prefetch, Q, QuerySet
from django.test.utils import CaptureQueriesContext
from graphql_client import (
    JSONObject,
    SchemaMount,
    captured_sql,
    json_at,
    json_list,
    json_object,
    response_json,
    table_reads,
)
from strawberry import relay
from typing_extensions import override

from django_strawberry_framework import (
    DjangoListField,
    DjangoSchema,
    DjangoType,
    OptimizerHint,
    finalize_django_types,
    strawberry_config,
)
from django_strawberry_framework.optimizer import DjangoOptimizerExtension
from django_strawberry_framework.testing import AsyncTestClient

pytestmark = pytest.mark.usefixtures("private_registry")

_MOUNT = SchemaMount(
    __name__,
    "graphql-hook-links/",
    async_route="graphql-hook-links-async/",
)
urlpatterns = _MOUNT.urlpatterns

_Hook: TypeAlias = Callable[[QuerySet[models.Book]], QuerySet[models.Book]]

_PUBLIC = "public"


def _seed(books: int) -> None:
    """Store ``books`` books under four genres, two of every three of them ``public``."""
    shelf = models.Shelf.objects.create(
        code="S",
        topic="t",
        branch=models.Branch.objects.create(name="B", city="C"),
    )
    # ``public`` is neither the first nor the last genre a book is linked to.
    genres = [
        models.Genre.objects.create(name=name)
        for name in (
            "k",
            _PUBLIC,
            "c",
            "m",
        )
    ]
    for index in range(books):
        book = models.Book.objects.create(title=f"b{index:02d}", shelf=shelf)
        held = [genres[0], genres[2 + index % 2]] if index % 3 else genres[:2]
        book.genres.set([*held, genres[1]] if index % 3 == 1 else held)


def _one_genre(queryset: QuerySet[models.Book]) -> QuerySet[models.Book]:
    return queryset.filter(genres__name=_PUBLIC)


def _with_a_first_book(queryset: QuerySet[models.Book]) -> QuerySet[models.Book]:
    """Keep the books sharing a genre with ``b01``, a path crossing the link twice."""
    return queryset.filter(genres__books__title="b01")


def _either(queryset: QuerySet[models.Book]) -> QuerySet[models.Book]:
    return queryset.filter(Q(genres__name=_PUBLIC) | Q(title="b02", genres__name="k"))


def _repeating(queryset: QuerySet[models.Book]) -> QuerySet[models.Book]:
    return queryset.filter(genres__name__in=["k", _PUBLIC])


def _distinct(queryset: QuerySet[models.Book]) -> QuerySet[models.Book]:
    return _repeating(queryset).distinct()


def _counting(queryset: QuerySet[models.Book]) -> QuerySet[models.Book]:
    return queryset.annotate(told=Count("genres"))


def _counting_filter(queryset: QuerySet[models.Book]) -> QuerySet[models.Book]:
    return _counting(queryset).filter(told__gt=2)


def _ordering(queryset: QuerySet[models.Book]) -> QuerySet[models.Book]:
    """Repeat a book once per genre kept, tell which one, and order by it."""
    named = _repeating(queryset).annotate(told=F("genres__name"))
    return named.order_by("-genres__name", "title")


_PLANNED: list[_Hook] = [
    _one_genre,
    _with_a_first_book,
    _either,
    _repeating,
    _counting,
    _counting_filter,
    _ordering,
]
_HOOKS = pytest.mark.parametrize("hook", [*_PLANNED, _distinct])
_OPTIMIZER = pytest.mark.parametrize("optimizer", [True, False], ids=["optimized", "unoptimized"])
_SIZES = pytest.mark.parametrize("books", [6, 18])


def _schema(
    hook: _Hook,
    *,
    optimizer: bool,
    hints: dict[str, OptimizerHint] | None = None,
) -> DjangoSchema:
    """Genres publishing ``books`` as a list and a connection, books under ``hook``."""

    class BookType(DjangoType):
        class Meta:
            model = models.Book
            fields = ("title",)
            interfaces = (relay.Node,)
            connection = {"total_count": True}

        @strawberry.field
        def told(self) -> str:
            return str(getattr(self, "told", None))

        @classmethod
        @override
        def get_queryset(
            cls,
            queryset: QuerySet[models.Book],
            info: object,
            **kwargs: object,
        ) -> QuerySet[models.Book]:
            return hook(queryset)

    class GenreType(DjangoType):
        class Meta:
            model = models.Genre
            fields = ("name", "books")
            interfaces = (relay.Node,)
            relation_shapes = {"books": "both"}
            optimizer_hints = hints or {}

    @strawberry.type
    class Query:
        books: list[BookType] = DjangoListField(BookType)
        genres: list[GenreType] = DjangoListField(GenreType)

    finalize_django_types()
    # A connection over ``distinct()`` rows is read per parent, by design.
    extension = DjangoOptimizerExtension(strictness="off" if hook is _distinct else "raise")
    return DjangoSchema(
        query=Query,
        config=strawberry_config(),
        extensions=[lambda: extension] if optimizer else [],
        error_policy={"enabled": False},
    )


_QUERY = """{
  genres {
    name
    books { title told }
    booksConnection { totalCount edges { node { title told } } }
    page: booksConnection(first: 2) { edges { node { title told } } }
  }
}"""


def _expected(hook: _Hook) -> JSONObject:
    """Each genre's rows: the hook's rows over every book, kept where the genre holds the book.

    A hook that orders nothing leaves a connection its primary-key order.
    """
    rows_shown = hook(models.Book.objects.all())
    shown = list(rows_shown if rows_shown.ordered else rows_shown.order_by("pk"))
    genres: list[JSONObject] = []
    for genre in models.Genre.objects.order_by("pk"):
        held = genre.books.values_list("pk", flat=True)
        rows: list[JSONObject] = [
            {"title": row.title, "told": str(getattr(row, "told", None))}
            for row in shown
            if row.pk in held
        ]
        nodes: list[JSONObject] = [{"node": row} for row in rows]
        genres.append(
            {
                "name": genre.name,
                "books": rows,
                "booksConnection": {"totalCount": len(rows), "edges": nodes},
                "page": {"edges": nodes[:2]},
            },
        )
    return {"genres": genres}


def _listed(payload: JSONObject) -> JSONObject:
    """``payload`` with each ``books`` list by title where it tells no order (every row but one hook's)."""
    for genre in json_list(payload, "data", "genres"):
        rows = json_list(genre, "books")
        if not any(json_at(row, "told") == _PUBLIC for row in rows):
            rows.sort(key=lambda row: str(json_at(row, "title")))
    return payload


async def _post_async(schema: DjangoSchema) -> JSONObject:
    with _MOUNT.serving(schema):
        result = await AsyncTestClient().query(
            _QUERY,
            assert_no_errors=False,
            url="/graphql-hook-links-async/",
        )
    assert result.response.status_code == 200
    return response_json(result.response)


@pytest.mark.django_db
@_HOOKS
@_OPTIMIZER
@_SIZES
def test_a_relation_shows_the_rows_of_a_hook_joining_its_link(
    *,
    hook: _Hook,
    optimizer: bool,
    books: int,
) -> None:
    """Every genre shows each of its books the hook keeps, as often and in the order the hook has it.

    A shared join would leave a public book under ``public`` alone, count one genre for each
    book, or show a book under a genre it is not linked to.
    """
    _seed(books)
    schema = _schema(hook, optimizer=optimizer)

    payload = _MOUNT.payload(schema, _QUERY)

    assert _listed(payload) == {"data": _expected(hook)}


@pytest.mark.django_db
@pytest.mark.parametrize("hook", _PLANNED)
@_SIZES
def test_a_planned_relation_reads_its_rows_in_one_statement_a_field(
    *,
    hook: _Hook,
    books: int,
) -> None:
    """One statement serves the list, one the connection and one the page, whatever the size."""
    _seed(books)
    schema = _schema(hook, optimizer=True)

    with CaptureQueriesContext(connection) as captured:
        _ = _MOUNT.payload(schema, _QUERY)

    assert table_reads(captured_sql(captured), "library_book") == {"library_book": 3}


@pytest.mark.django_db(transaction=True)
@_HOOKS
@_OPTIMIZER
@_SIZES
async def test_async_a_relation_shows_the_rows_of_a_hook_joining_its_link(
    *,
    hook: _Hook,
    optimizer: bool,
    books: int,
) -> None:
    """The same rows on an async request."""
    await sync_to_async(_seed)(books)
    schema = await sync_to_async(_schema)(hook, optimizer=optimizer)

    payload = await _post_async(schema)

    assert _listed(payload) == {"data": await sync_to_async(_expected)(hook)}


@pytest.mark.django_db
@_OPTIMIZER
@_SIZES
@pytest.mark.parametrize("descending", [False, True])
def test_a_default_order_over_the_link_keeps_a_counting_hooks_rows(
    monkeypatch: pytest.MonkeyPatch,
    *,
    optimizer: bool,
    books: int,
    descending: bool,
) -> None:
    """A connection writes the default order out itself, so it reads the genre the books are read under.

    Read through the genres the hook counts, it would split a book into one row for each.
    """
    path = "-genres__name" if descending else "genres__name"
    monkeypatch.setattr(models.Book._meta, "ordering", (path, "title"))
    _seed(books)
    genres: list[JSONObject] = []
    for genre in models.Genre.objects.order_by("pk"):
        rows: list[JSONObject] = [
            {"node": {"title": book.title, "told": str(book.genres.count())}}
            for book in genre.books.order_by("title")
        ]
        genres.append(
            {
                "booksConnection": {"totalCount": len(rows), "edges": rows},
                "page": {"edges": rows[:2]},
            },
        )

    payload = _MOUNT.payload(
        _schema(_counting, optimizer=optimizer),
        """{
  genres {
    booksConnection { totalCount edges { node { title told } } }
    page: booksConnection(first: 2) { edges { node { title told } } }
  }
}""",
    )

    assert payload == {"data": {"genres": genres}}


@pytest.mark.django_db
@_HOOKS
@_SIZES
def test_a_hinted_prefetch_shows_the_rows_of_a_hook_joining_its_link(
    *,
    hook: _Hook,
    books: int,
) -> None:
    """A consumer ``Prefetch`` is scoped by the hook, whose joins stay apart from the prefetch's."""
    _seed(books)
    seed = Prefetch("books", queryset=models.Book.objects.exclude(title="b00"))
    schema = _schema(hook, optimizer=True, hints={"books": OptimizerHint.prefetch(seed)})

    payload = _MOUNT.payload(schema, "{ genres { name books { title told } } }")

    expected = _expected(hook)
    for genre in json_list(expected, "genres"):
        named = json_object(genre)
        del named["booksConnection"], named["page"]
        rows = json_list(named, "books")
        named["books"] = [row for row in rows if json_at(row, "title") != "b00"]
    assert _listed(payload) == {"data": expected}

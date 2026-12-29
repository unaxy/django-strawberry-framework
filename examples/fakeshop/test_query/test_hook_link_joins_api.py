"""A ``get_queryset`` hook may join the many-to-many link its own relation is read through.

``BookType.get_queryset`` is the hook under test: it keeps the books of one genre, counts a book's
genres, or orders by them, and a genre reads its ``books`` through that same link. The rows a
genre shows are the ones the hook returns for every book, kept where the genre holds the book:
the genre the hook joins and the genre the relation is read under are two different rows.
A join the default manager made belongs to the rows the hook is given, and the hook shares it.
So does every join of the rows a ``resolver=`` returns, rows an earlier run of the hook joined included.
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
from django.db.models.manager import BaseManager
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
    DjangoConnection,
    DjangoConnectionField,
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

_Rows = QuerySet[models.Book]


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


def _counting_by_genre(queryset: QuerySet[models.Book]) -> QuerySet[models.Book]:
    """Order the count by the genres it counts, which gives a book a row for each of them."""
    return _counting(queryset).order_by("-genres__name", "title")


def _both(queryset: QuerySet[models.Book]) -> QuerySet[models.Book]:
    """Keep the books of two genres, a query of its own on either side of ``&``."""
    return queryset.filter(genres__name="k") & queryset.filter(genres__name=_PUBLIC)


def _counting_the_shelf(queryset: QuerySet[models.Book]) -> QuerySet[models.Book]:
    """Count the genres of every book on the shelf, a path to the link through other rows."""
    return queryset.annotate(told=Count("shelf__books__genres"))


def _telling(queryset: QuerySet[models.Book]) -> QuerySet[models.Book]:
    return queryset.annotate(told=F("genres__name"))


def _merged(queryset: QuerySet[models.Book]) -> QuerySet[models.Book]:
    """Join two querysets with ``|``, which puts whatever filters them next one level up."""
    return queryset.filter(title__lt="b04") | queryset.filter(title="b05")


_PLANNED: list[_Hook] = [
    _one_genre,
    _with_a_first_book,
    _either,
    _repeating,
    _counting,
    _counting_filter,
    _ordering,
]
_MANAGED = pytest.mark.parametrize(
    "manager",
    [
        _counting,
        _counting_filter,
        _merged,
        _one_genre,
    ],
)
_UNDER_A_MANAGER = pytest.mark.parametrize(
    "hook",
    [
        _one_genre,
        _repeating,
        _counting,
        _counting_filter,
    ],
)
_HOOKS = pytest.mark.parametrize("hook", [*_PLANNED, _distinct])
_OPTIMIZER = pytest.mark.parametrize("optimizer", [True, False], ids=["optimized", "unoptimized"])
_SIZES = pytest.mark.parametrize("books", [6, 18])


def _schema(
    hook: _Hook,
    *,
    optimizer: bool,
    hints: dict[str, OptimizerHint] | None = None,
    kept: _Hook = _Rows.all,
    genres: Callable[[], QuerySet[models.Genre]] = models.Genre.objects.all,
) -> DjangoSchema:
    """Genres publishing ``books`` as a list and a connection, books under ``hook``.

    ``kept`` is what the resolver of ``kept`` and ``keptConnection`` does to a genre's books, and
    ``genres`` the rows of the root, by key.
    """

    def kept_books(root: models.Genre, _info: object) -> QuerySet[models.Book]:
        return kept(root.books.all())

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
            relation_shapes = {"books": "list" if hints else "both"}
            optimizer_hints = hints or {}

        kept: list[BookType] = DjangoListField(BookType, resolver=kept_books)
        kept_connection: DjangoConnection[BookType] = DjangoConnectionField(
            BookType,
            resolver=kept_books,
        )

    def root_genres(_root: object, _info: object) -> QuerySet[models.Genre]:
        return genres().order_by("pk")

    @strawberry.type
    class Query:
        books: list[BookType] = DjangoListField(BookType)
        genres: list[GenreType] = DjangoListField(GenreType, resolver=root_genres)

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
        links = models.Book.genres.through.objects.filter(genre=genre)
        held = links.values_list("book_id", flat=True)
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


def _sorted_rows(payload: JSONObject, *path: str) -> list[list[str]]:
    """The list and the connection of each genre as text, in one order."""
    return [
        sorted(map(str, json_list(genre, *field)))
        for genre in json_list(payload, *path, "genres")
        for field in (("books",), ("booksConnection", "edges"))
    ]


async def _post_async(schema: DjangoSchema, query: str = _QUERY) -> JSONObject:
    with _MOUNT.serving(schema):
        result = await AsyncTestClient().query(
            query,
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


@pytest.fixture
def _managed(monkeypatch: pytest.MonkeyPatch, manager: _Hook) -> None:
    """Make ``manager``'s rows the ones every manager of books starts from."""
    plain = BaseManager[models.Book].get_queryset

    def get_queryset(self: BaseManager[models.Book]) -> QuerySet[models.Book]:
        rows = plain(self)
        return manager(rows) if self.model is models.Book else rows

    monkeypatch.setattr(BaseManager, "get_queryset", get_queryset)


_MANAGED_QUERY = _QUERY.replace("{", "{ books { title told }", 1)


def _expected_managed(hook: _Hook) -> JSONObject:
    rows = [
        {"title": row.title, "told": str(getattr(row, "told", None))}
        for row in hook(models.Book.objects.all())
    ]
    return {"books": sorted(rows, key=lambda row: row["title"]), **_expected(hook)}


@pytest.mark.django_db
@_MANAGED
@_UNDER_A_MANAGER
@_OPTIMIZER
@pytest.mark.usefixtures("_managed")
def test_a_hook_shares_the_joins_its_default_manager_made(*, hook: _Hook, optimizer: bool) -> None:
    """A manager and a hook both counting genres count each once, at the root and under a genre.

    Held apart from the hook, the manager's join would multiply the counts of the two.
    """
    _seed(6)
    payload = _MOUNT.payload(_schema(hook, optimizer=optimizer), _MANAGED_QUERY)

    json_list(payload, "data", "books").sort(key=lambda row: str(json_at(row, "title")))
    assert _listed(payload) == {"data": _expected_managed(hook)}


@pytest.mark.django_db(transaction=True)
@_MANAGED
@_UNDER_A_MANAGER
@_OPTIMIZER
@pytest.mark.usefixtures("_managed")
async def test_async_a_hook_shares_the_joins_its_default_manager_made(
    *,
    hook: _Hook,
    optimizer: bool,
) -> None:
    """The same rows on an async request."""
    await sync_to_async(_seed)(6)
    schema = await sync_to_async(_schema)(hook, optimizer=optimizer)

    payload = await _post_async(schema, _MANAGED_QUERY)

    json_list(payload, "data", "books").sort(key=lambda row: str(json_at(row, "title")))
    assert _listed(payload) == {"data": await sync_to_async(_expected_managed)(hook)}


@pytest.mark.django_db
@pytest.mark.parametrize("manager", [_counting, _counting_filter, _one_genre])
@_OPTIMIZER
@pytest.mark.usefixtures("_managed")
def test_a_hook_orders_by_the_link_its_default_manager_joined(*, optimizer: bool) -> None:
    """The order reads the genres the manager and the hook joined, not the one of the parent."""
    _seed(6)
    expected = _expected(_counting_by_genre)
    for genre in json_list(expected, "genres"):
        del json_object(json_at(genre, "booksConnection"))["totalCount"]

    payload = _MOUNT.payload(
        _schema(_counting_by_genre, optimizer=optimizer),
        _QUERY.replace("totalCount ", ""),
    )

    assert payload == {"data": expected}


_KEPT_QUERY = """{
  genres { name books { title told } keptConnection { edges { node { title told } } } }
}"""


def _after_the_first(queryset: QuerySet[models.Book]) -> QuerySet[models.Book]:
    return queryset.filter(title__gt="b00")


def _expected_kept(hook: _Hook) -> JSONObject:
    """``_expected``'s lists, and the rows of each after ``b00``."""
    genres: list[JSONObject] = []
    for genre in json_list(_expected(hook), "genres"):
        rows = json_list(genre, "books")
        kept = [row for row in rows if json_at(row, "title") != "b00"]
        genres.append(
            {
                "name": json_at(genre, "name"),
                "books": rows,
                "keptConnection": {"edges": [{"node": row} for row in kept]},
            },
        )
    return {"genres": genres}


@pytest.mark.django_db
@pytest.mark.parametrize("hook", [_both, _counting_the_shelf, _one_genre])
@_OPTIMIZER
@_SIZES
def test_a_hook_runs_again_over_rows_it_already_narrowed(
    *,
    hook: _Hook,
    optimizer: bool,
    books: int,
) -> None:
    """A resolver narrowing ``root.books`` starts from the planned rows, which hold the hook's joins.

    An alias used twice would drop a join the first run made: no rows, another count or an error.
    """
    _seed(books)
    schema = _schema(hook, optimizer=optimizer, kept=_after_the_first)

    assert _listed(_MOUNT.payload(schema, _KEPT_QUERY)) == {"data": _expected_kept(hook)}


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("hook", [_both, _counting_the_shelf, _one_genre])
@_OPTIMIZER
async def test_async_a_hook_runs_again_over_rows_it_already_narrowed(
    *,
    hook: _Hook,
    optimizer: bool,
) -> None:
    """The same rows on an async request."""
    await sync_to_async(_seed)(6)
    schema = await sync_to_async(_schema)(hook, optimizer=optimizer, kept=_after_the_first)

    payload = await _post_async(schema, _KEPT_QUERY)

    assert _listed(payload) == {"data": await sync_to_async(_expected_kept)(hook)}


@pytest.mark.django_db
@_OPTIMIZER
def test_a_hook_reads_the_link_a_resolver_narrowed_last(*, optimizer: bool) -> None:
    """Rows a resolver joined to a second genre tell that one, as the hook does over them in Django."""
    _seed(6)

    def public(books: QuerySet[models.Book]) -> QuerySet[models.Book]:
        return books.order_by("title").filter(genres=models.Genre.objects.get(name=_PUBLIC))

    payload = _MOUNT.payload(
        _schema(_telling, optimizer=optimizer, kept=public),
        "{ genres { kept { title told } } }",
    )

    assert json_at(payload, "data", "genres") == [
        {"kept": [{"title": row.title, "told": _PUBLIC} for row in public(genre.books.all())]}
        for genre in models.Genre.objects.order_by("pk")
    ]


@pytest.mark.django_db
@pytest.mark.parametrize("hook", [_counting, _telling, _one_genre])
@_OPTIMIZER
def test_a_relation_the_root_prefetched_shows_the_rows_of_its_hook(
    *,
    hook: _Hook,
    optimizer: bool,
) -> None:
    """The hook's joins stay apart from the one a consumer's own prefetch was read by."""
    _seed(6)
    genres = models.Genre.objects.order_by("pk").prefetch_related("books")

    payload = _MOUNT.payload(_schema(hook, optimizer=optimizer, genres=genres.all), _QUERY)

    assert _sorted_rows(payload, "data") == _sorted_rows(_expected(hook))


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

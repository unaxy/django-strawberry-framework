"""A to-many ``orderBy`` term arranges the rows a ``get_queryset`` hook returned and changes none of them.

``BookType.get_queryset`` is the hook under test: it counts loans, keeps the books of one
genre by a join, repeats a book once per joined genre, or locks its rows. The client orders
by ``genres: { name: ... }``. Each term reads its ``Min`` / ``Max`` in a subquery of its own, so
the rows, their annotations and ``totalCount`` are the ones the hook made, and the order reads
every genre the viewer may see, whichever of them the hook or the enclosing genre joined. A row
the model's base manager drops is ordered by its related rows like any other.
Expected orders are worked out in Python from the stored links. Each claim holds for the list
and the connection, with and without the optimizer, sync and async, at two sizes with one
statement count.
"""

from collections.abc import Callable
from typing import TypeAlias

import pytest
import strawberry
from apps.library import models
from asgiref.sync import sync_to_async
from django.db import connection
from django.db.models import (
    BooleanField,
    CharField,
    Count,
    Manager,
    ManyToManyField,
    Model,
    QuerySet,
)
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
    finalize_django_types,
    strawberry_config,
)
from django_strawberry_framework.optimizer import DjangoOptimizerExtension
from django_strawberry_framework.orders import OrderSet, RelatedOrder
from django_strawberry_framework.testing import AsyncTestClient
from tests._idioms import model_tables

pytestmark = pytest.mark.usefixtures("private_registry")

_MOUNT = SchemaMount(
    __name__,
    "graphql-order-hooks/",
    async_route="graphql-order-hooks-async/",
)
urlpatterns = _MOUNT.urlpatterns

_Hook: TypeAlias = Callable[[QuerySet[models.Book]], QuerySet[models.Book]]

#: The genre ``GenreType`` hides; its name sorts before every other one.
_HIDDEN = "a-hidden"
_PUBLIC = "public"
#: Genres by position. ``_seed`` links them so that no book order below is the insertion order.
_GENRES = [
    "k",
    "c",
    "m",
    _PUBLIC,
    _HIDDEN,
]


def _seed(books: int) -> None:
    """Store ``books`` books of 0 to 3 loans, every other one ``public``.

    Every sixth book has the hidden genre alone, so it orders as a book with no genre.
    """
    shelf = models.Shelf.objects.create(
        code="S",
        topic="t",
        branch=models.Branch.objects.create(name="B", city="C"),
    )
    genres = [models.Genre.objects.create(name=name) for name in _GENRES]
    patrons = [models.Patron.objects.create(name=f"p{index}") for index in range(3)]
    for index in range(books):
        book = models.Book.objects.create(title=f"b{index:02d}", shelf=shelf)
        named = [genres[index * 2 % 3], genres[(index + 2) % 3], genres[3 + (index + 1) % 2]]
        book.genres.set(genres[4:] if index % 6 == 4 else named)
        for patron in patrons[: index % 4]:
            _ = models.Loan.objects.create(book=book, patron=patron)


def _counting(queryset: QuerySet[models.Book]) -> QuerySet[models.Book]:
    return queryset.annotate(loan_count=Count("loans"))


def _counting_filter(queryset: QuerySet[models.Book]) -> QuerySet[models.Book]:
    return _counting(queryset).filter(loan_count__lt=2)


def _one_genre(queryset: QuerySet[models.Book]) -> QuerySet[models.Book]:
    return queryset.filter(genres__name=_PUBLIC)


def _repeating(queryset: QuerySet[models.Book]) -> QuerySet[models.Book]:
    return queryset.filter(genres__name__in=["k", "c", "m"])


def _distinct(queryset: QuerySet[models.Book]) -> QuerySet[models.Book]:
    return _repeating(queryset).distinct()


def _locking(queryset: QuerySet[models.Book]) -> QuerySet[models.Book]:
    return queryset.select_for_update()


_HOOKS = pytest.mark.parametrize(
    "hook",
    [
        _counting,
        _counting_filter,
        _one_genre,
        _repeating,
        _distinct,
    ],
)
_OPTIMIZER = pytest.mark.parametrize("optimizer", [True, False], ids=["optimized", "unoptimized"])
_SIZES = pytest.mark.parametrize("books", [6, 18])


def _schema(hook: _Hook, *, optimizer: bool) -> DjangoSchema:
    """Books and genres whose sets order both ways across ``Book.genres``, books under ``hook``."""

    class GenreNameOrder(OrderSet):
        class Meta:
            model = models.Genre
            fields = ["name"]

    class BookGenreOrder(OrderSet):
        genres = RelatedOrder(GenreNameOrder, field_name="genres")

        class Meta:
            model = models.Book
            fields = ["title"]

    class GenreType(DjangoType):
        class Meta:
            model = models.Genre
            fields = ("name", "books")
            interfaces = (relay.Node,)

        @classmethod
        @override
        def get_queryset(
            cls,
            queryset: QuerySet[models.Genre],
            info: object,
            **kwargs: object,
        ) -> QuerySet[models.Genre]:
            return queryset.exclude(name=_HIDDEN)

    class BookType(DjangoType):
        class Meta:
            model = models.Book
            fields = ("title",)
            interfaces = (relay.Node,)
            orderset_class = BookGenreOrder
            connection = {"total_count": True}

        @strawberry.field
        def loan_count(self) -> int:
            return getattr(self, "loan_count", -1)

        @classmethod
        @override
        def get_queryset(
            cls,
            queryset: QuerySet[models.Book],
            info: object,
            **kwargs: object,
        ) -> QuerySet[models.Book]:
            return hook(queryset)

    @strawberry.type
    class Query:
        books: DjangoConnection[BookType] = DjangoConnectionField(BookType)
        book_list: list[BookType] = DjangoListField(BookType)
        genres: DjangoConnection[GenreType] = DjangoConnectionField(GenreType)

    finalize_django_types()
    extension = DjangoOptimizerExtension()
    return DjangoSchema(
        query=Query,
        config=strawberry_config(),
        extensions=[lambda: extension] if optimizer else [],
        error_policy={"enabled": False},
    )


#: The order under test, the title breaking its ties. ``%s`` is the direction.
_ORDER = "[{ genres: { name: %s } }, { title: ASC }]"
_DIRECTIONS = pytest.mark.parametrize("direction", ["ASC_NULLS_LAST", "DESC_NULLS_LAST"])


def _roots(direction: str) -> str:
    order = _ORDER % direction
    return f"""{{
      books(orderBy: {order}) {{ totalCount edges {{ node {{ title loanCount }} }} }}
      bookList(orderBy: {order}) {{ title loanCount }}
    }}"""


def _nested(direction: str) -> str:
    return f"""{{
      genres {{ edges {{ node {{
        name
        booksConnection(orderBy: {_ORDER % direction}) {{ totalCount edges {{ node {{ title }} }} }}
      }} }} }}
    }}"""


def _arranged(rows: list[models.Book], direction: str) -> list[models.Book]:
    """``rows`` by their smallest (largest, descending) visible genre name, books without one last."""
    names = {
        row.pk: sorted(genre.name for genre in row.genres.all() if genre.name != _HIDDEN)
        for row in rows
    }
    descending = direction.startswith("DESC")
    by_title = sorted(rows, key=lambda row: row.title)
    named = [row for row in by_title if names[row.pk]]
    named.sort(key=lambda row: names[row.pk][-1 if descending else 0], reverse=descending)
    return named + [row for row in by_title if not names[row.pk]]


def _expected_roots(hook: _Hook, direction: str) -> JSONObject:
    rows = [
        {"title": row.title, "loanCount": getattr(row, "loan_count", -1)}
        for row in _arranged(list(hook(models.Book.objects.all())), direction)
    ]
    return {
        "books": {"totalCount": len(rows), "edges": [{"node": row} for row in rows]},
        "bookList": rows,
    }


def _expected_nested(hook: _Hook, direction: str) -> JSONObject:
    visible = set(hook(models.Book.objects.all()).values_list("pk", flat=True))
    edges: list[JSONObject] = []
    for genre in models.Genre.objects.exclude(name=_HIDDEN).order_by("pk"):
        rows = _arranged([row for row in genre.books.all() if row.pk in visible], direction)
        page = {"totalCount": len(rows), "edges": [{"node": {"title": row.title}} for row in rows]}
        edges.append({"node": {"name": genre.name, "booksConnection": page}})
    return {"genres": {"edges": edges}}


async def _post_async(schema: DjangoSchema, query: str) -> JSONObject:
    with _MOUNT.serving(schema):
        result = await AsyncTestClient().query(
            query,
            assert_no_errors=False,
            url="/graphql-order-hooks-async/",
        )
    assert result.response.status_code == 200
    return response_json(result.response)


@pytest.mark.django_db
@_HOOKS
@_DIRECTIONS
@_OPTIMIZER
@_SIZES
def test_a_to_many_order_keeps_the_rows_and_counts_of_the_hook(
    *,
    hook: _Hook,
    direction: str,
    optimizer: bool,
    books: int,
) -> None:
    """The hook's rows, repeats and ``Count`` included, come back in the order of the visible genres.

    ``_counting_filter`` keeps books by their loans, which a genre join in the same statement would
    multiply; ``_one_genre`` joins the one genre it keeps, which is not the genre the book orders
    by; ``_repeating`` returns a book once per genre, as a ``title`` order returns it. One
    statement serves the count, one the page and one the list, whatever the size.
    """
    _seed(books)
    schema = _schema(hook, optimizer=optimizer)

    with CaptureQueriesContext(connection) as captured:
        payload = _MOUNT.payload(schema, _roots(direction))

    assert payload == {"data": _expected_roots(hook, direction)}
    assert table_reads(captured_sql(captured), "library_book") == {"library_book": 3}


@pytest.mark.django_db(transaction=True)
@_HOOKS
@_DIRECTIONS
@_OPTIMIZER
@_SIZES
async def test_async_a_to_many_order_keeps_the_rows_and_counts_of_the_hook(
    *,
    hook: _Hook,
    direction: str,
    optimizer: bool,
    books: int,
) -> None:
    """The same rows, counts and order through ``apply_async``."""
    await sync_to_async(_seed)(books)
    schema = await sync_to_async(_schema)(hook, optimizer=optimizer)

    payload = await _post_async(schema, _roots(direction))

    assert payload == {"data": await sync_to_async(_expected_roots)(hook, direction)}


@pytest.mark.django_db
@_DIRECTIONS
@_OPTIMIZER
@_SIZES
def test_a_nested_to_many_order_back_across_its_own_link_reads_every_genre(
    *,
    direction: str,
    optimizer: bool,
    books: int,
) -> None:
    """A genre's ``booksConnection`` orders its books as the root orders them.

    The related manager already joins ``Book.genres`` on the one enclosing genre, and the order
    still reads every visible genre of each book.
    """
    _seed(books)
    schema = _schema(_counting_filter, optimizer=optimizer)

    payload = _MOUNT.payload(schema, _nested(direction))

    assert payload == {"data": _expected_nested(_counting_filter, direction)}


@pytest.mark.django_db(transaction=True)
@_DIRECTIONS
@_OPTIMIZER
@_SIZES
async def test_async_a_nested_to_many_order_back_across_its_own_link_reads_every_genre(
    *,
    direction: str,
    optimizer: bool,
    books: int,
) -> None:
    """The nested order on an async request."""
    await sync_to_async(_seed)(books)
    schema = await sync_to_async(_schema)(_counting_filter, optimizer=optimizer)

    payload = await _post_async(schema, _nested(direction))

    assert payload == {"data": await sync_to_async(_expected_nested)(_counting_filter, direction)}


@pytest.mark.django_db
@_OPTIMIZER
def test_a_to_many_order_serves_rows_a_hook_locks(
    *,
    optimizer: bool,
) -> None:
    """A ``select_for_update()`` hook's rows are ordered; PostgreSQL locks no grouped statement."""
    _seed(6)
    schema = _schema(_locking, optimizer=optimizer)

    payload = _MOUNT.payload(schema, _roots("ASC_NULLS_LAST"))

    assert payload == {"data": _expected_roots(_locking, "ASC_NULLS_LAST")}


@pytest.mark.django_db
def test_a_to_many_order_pages_the_repeated_rows_of_a_hook() -> None:
    """Offset pages walk each repeated row once, and ``totalCount`` counts what the pages hold."""
    _seed(6)
    schema = _schema(_repeating, optimizer=True)
    page = "{ books(orderBy: %s first: 4 %s) { totalCount edges { cursor node { title } } } }"
    order = _ORDER % "ASC_NULLS_LAST"

    first = json_object(_MOUNT.payload(schema, page % (order, "")), "data", "books")
    cursor = json_at(json_list(first, "edges")[-1], "cursor")
    second = json_object(
        _MOUNT.payload(schema, page % (order, f'after: "{cursor}"')),
        "data",
        "books",
    )

    rows = _arranged(list(_repeating(models.Book.objects.all())), "ASC_NULLS_LAST")
    served = [
        json_at(edge, "node", "title")
        for edge in [*json_list(first, "edges"), *json_list(second, "edges")]
    ]
    assert served == [row.title for row in rows]
    assert first["totalCount"] == second["totalCount"] == len(rows) == 8


class _KeptFolders(Manager["_Folder"]):
    """The folders that are not archived."""

    @override
    def get_queryset(self) -> QuerySet["_Folder"]:
        return super().get_queryset().filter(archived=False)


class _Folder(Model):
    """A folder whose base manager drops the archived ones, as a soft delete does."""

    title: "CharField[str | int, str]" = CharField(max_length=20)
    archived: "BooleanField[bool, bool]" = BooleanField(default=False)
    genres: "ManyToManyField[models.Genre, Model]" = ManyToManyField(
        models.Genre,
        related_name="+",
    )

    objects = Manager["_Folder"]()
    kept = _KeptFolders()

    class Meta:
        app_label = "tests"
        managed = False
        base_manager_name = "kept"

    @override
    def __str__(self) -> str:
        return self.title


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize(
    ("direction", "titles"),
    [("ASC", ["first", "gone", "last"]), ("DESC", ["last", "gone", "first"])],
)
def test_a_to_many_order_reads_the_related_rows_of_a_row_the_base_manager_drops(
    direction: str,
    titles: list[str],
) -> None:
    """An archived folder the field returns is ordered by its genres, not as one without any."""

    class FolderOrder(OrderSet):
        class Meta:
            model = _Folder
            fields = ["genres__name"]

    class FolderType(DjangoType):
        class Meta:
            model = _Folder
            fields = ("title",)
            orderset_class = FolderOrder

    @strawberry.type
    class Query:
        folders: list[FolderType] = DjangoListField(FolderType)

    finalize_django_types()
    schema = DjangoSchema(query=Query, config=strawberry_config())
    with model_tables(_Folder):
        for title, genre in (("last", "c"), ("gone", "b"), ("first", "a")):
            folder = _Folder.objects.create(title=title, archived=title == "gone")
            folder.genres.add(models.Genre.objects.create(name=genre))
        payload = _MOUNT.payload(
            schema,
            f"{{ folders(orderBy: [{{ genresName: {direction} }}]) {{ title }} }}",
        )

    assert payload == {"data": {"folders": [{"title": title} for title in titles]}}

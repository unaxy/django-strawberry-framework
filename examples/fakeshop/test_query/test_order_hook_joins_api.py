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

The rows a hook repeats are paged here too. Offset pages, forward and backward, walk every copy
once. A keyset cursor is a row's ordering values, which its copies share, so its pages walk every
distinct row and skip the copies past a page's end.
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
    json_str,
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


def _seed(books: int, *, shelves: int = 1) -> None:
    """Store ``books`` books of 0 to 3 loans, every other one ``public``, dealt over ``shelves``.

    Every sixth book has the hidden genre alone, so it orders as a book with no genre.
    """
    branch = models.Branch.objects.create(name="B", city="C")
    held = [
        models.Shelf.objects.create(code=f"S{index}", topic="t", branch=branch)
        for index in range(shelves)
    ]
    genres = [models.Genre.objects.create(name=name) for name in _GENRES]
    patrons = [models.Patron.objects.create(name=f"p{index}") for index in range(3)]
    for index in range(books):
        book = models.Book.objects.create(title=f"b{index:02d}", shelf=held[index % shelves])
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


def _shelves_in_key_order(_root: object, _info: object) -> QuerySet[models.Shelf]:
    return models.Shelf.objects.order_by("pk")


def _schema(hook: _Hook, *, optimizer: bool, keyset: bool = False) -> DjangoSchema:
    """Books and genres whose sets order both ways across ``Book.genres``, books under ``hook``.

    ``keyset`` pages books by value cursors instead of offsets.
    """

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
            if keyset:
                cursor_field = ("title", "id")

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

    class ShelfType(DjangoType):
        class Meta:
            model = models.Shelf
            fields = ("code", "books")
            interfaces = (relay.Node,)

    @strawberry.type
    class Query:
        books: DjangoConnection[BookType] = DjangoConnectionField(BookType)
        book_list: list[BookType] = DjangoListField(BookType)
        genres: DjangoConnection[GenreType] = DjangoConnectionField(GenreType)
        # Ordered, since ``_read_page`` pages the books of the first shelf.
        shelves: list[ShelfType] = DjangoListField(ShelfType, resolver=_shelves_in_key_order)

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


#: Where a page of books is read: the root, planned under each shelf, and per shelf (a client
#: order leaves the relation unplanned).
_PAGES = {
    "root": "{ books(%s) { %s } }",
    "nested": "{ shelves { booksConnection(%s) { %s } } }",
    "per-shelf": "{ shelves { booksConnection(orderBy: [{ title: ASC }] %s) { %s } } }",
}
_BACKWARD = pytest.mark.parametrize("backward", [False, True], ids=["forward", "backward"])
_PLACES = pytest.mark.parametrize("place", list(_PAGES))
_CURSORS = pytest.mark.parametrize("keyset", [False, True], ids=["offset", "keyset"])
_SHELVES = pytest.mark.parametrize("shelves", [1, 3])
_PAGE_SIZES = pytest.mark.parametrize(
    ("size", "counted"),
    [(1, True), (2, False), (3, True)],
    ids=["one-counted", "two", "three-counted"],
)

#: One served page: its titles, whether more follow in the walk's direction, and ``totalCount``.
_Page: TypeAlias = tuple[list[object], object, object]


def _repeated_titles(place: str) -> list[str]:
    """The titles one page's connection holds, copies included, in title order."""
    books = _repeating(models.Book.objects.all())
    if place != "root":
        books = books.filter(shelf__code="S0")
    return sorted(book.title for book in books)


def _page_document(
    place: str,
    size: int,
    cursor: str | None,
    *,
    backward: bool,
    counted: bool,
) -> str:
    count, bound = ("last", "before") if backward else ("first", "after")
    page = f"{count}: {size}" + (f' {bound}: "{cursor}"' if cursor else "")
    total = "totalCount" if counted else ""
    flags = "pageInfo { hasNextPage hasPreviousPage }"
    return _PAGES[place] % (page, f"{total} edges {{ cursor node {{ title }} }} {flags}")


def _read_page(payload: JSONObject, place: str, *, backward: bool) -> tuple[_Page, str | None]:
    """The page of the root connection or the first shelf's, and the cursor to go on from."""
    path = (
        ("data", "books")
        if place == "root"
        else (
            "data",
            "shelves",
            0,
            "booksConnection",
        )
    )
    page = json_object(payload, *path)
    edges = json_list(page, "edges")
    more = json_at(page, "pageInfo", "hasPreviousPage" if backward else "hasNextPage")
    cursor = json_str(edges[0 if backward else -1], "cursor") if more and edges else None
    return (
        [json_at(edge, "node", "title") for edge in edges],
        more,
        page.get("totalCount"),
    ), cursor


def _walk(
    schema: DjangoSchema,
    place: str,
    size: int,
    *,
    backward: bool,
    counted: bool,
) -> tuple[list[_Page], list[int]]:
    """Every page until none follows, and the book statements each one cost."""
    pages: list[_Page] = []
    reads: list[int] = []
    cursor = None
    while cursor or not pages:
        document = _page_document(place, size, cursor, backward=backward, counted=counted)
        with CaptureQueriesContext(connection) as captured:
            payload = _MOUNT.payload(schema, document)
        page, cursor = _read_page(payload, place, backward=backward)
        pages.append(page)
        reads.append(table_reads(captured_sql(captured), "library_book")["library_book"])
    return pages, reads


def _expected_walk(
    titles: list[str],
    size: int,
    *,
    backward: bool,
    keyset: bool,
    counted: bool,
) -> list[_Page]:
    """The pages over ``titles``: an offset cursor passes one row, a keyset one every copy of it."""
    pages: list[_Page] = []
    left, more = titles, True
    while more:
        served = left[-size:] if backward else left[:size]
        more = len(left) > size
        pages.append(([*served], more, len(titles) if counted else None))
        if keyset and served:
            edge = served[0 if backward else -1]
            left = [title for title in left if (title < edge if backward else title > edge)]
        else:
            left = left[:-size] if backward else left[size:]
    return pages


@pytest.mark.django_db
@_PLACES
@_CURSORS
@_BACKWARD
@_OPTIMIZER
@_PAGE_SIZES
def test_pages_walk_the_rows_a_hook_repeats(
    *,
    place: str,
    keyset: bool,
    backward: bool,
    optimizer: bool,
    size: int,
    counted: bool,
) -> None:
    """Each page serves the next rows, whatever repeats, and its flag and ``totalCount`` agree.

    Under offsets the walk is every copy, once. Under keyset a page is never empty while a
    distinct row past the cursor remains, so every one is served; a walk whose last rows are
    copies of the cursor row ends on an empty page.
    """
    _seed(18, shelves=3)
    schema = _schema(_repeating, optimizer=optimizer, keyset=keyset)

    pages, _ = _walk(schema, place, size, backward=backward, counted=counted)

    assert pages == _expected_walk(
        _repeated_titles(place),
        size,
        backward=backward,
        keyset=keyset,
        counted=counted,
    )


@pytest.mark.django_db
@pytest.mark.parametrize(
    ("keyset", "backward"),
    [(False, False), (False, True), (True, False)],
    ids=["offset-forward", "offset-backward", "keyset-forward"],
)
@_SHELVES
def test_a_planned_page_of_repeated_rows_is_one_statement(
    *,
    keyset: bool,
    backward: bool,
    shelves: int,
) -> None:
    """A planned page reads the books of every shelf in one statement, however many shelves."""
    _seed(6 * shelves, shelves=shelves)
    schema = _schema(_repeating, optimizer=True, keyset=keyset)

    pages, reads = _walk(schema, "nested", 2, backward=backward, counted=True)

    assert reads == [1] * len(pages)


@pytest.mark.django_db
@pytest.mark.parametrize("hook", [_counting, _counting_filter])
@_BACKWARD
@_OPTIMIZER
def test_a_nested_page_under_a_counting_hook_is_served(
    *,
    hook: _Hook,
    backward: bool,
    optimizer: bool,
) -> None:
    """A hook's ``Count`` groups the page's statement, which its row numbers must not break."""
    _seed(18, shelves=3)
    schema = _schema(hook, optimizer=optimizer)
    titles = sorted(book.title for book in hook(models.Book.objects.filter(shelf__code="S0")))

    pages, _ = _walk(schema, "nested", 2, backward=backward, counted=True)

    assert pages == _expected_walk(titles, 2, backward=backward, keyset=False, counted=True)


@pytest.mark.django_db(transaction=True)
@_PLACES
@_CURSORS
@_BACKWARD
@_OPTIMIZER
async def test_async_pages_walk_the_rows_a_hook_repeats(
    *,
    place: str,
    keyset: bool,
    backward: bool,
    optimizer: bool,
) -> None:
    """The same walk on an async request, one row a page with ``totalCount``."""
    await sync_to_async(_seed)(18, shelves=3)
    schema = await sync_to_async(_schema)(_repeating, optimizer=optimizer, keyset=keyset)

    pages: list[_Page] = []
    cursor = None
    while cursor or not pages:
        document = _page_document(place, 1, cursor, backward=backward, counted=True)
        page, cursor = _read_page(await _post_async(schema, document), place, backward=backward)
        pages.append(page)

    assert pages == _expected_walk(
        await sync_to_async(_repeated_titles)(place),
        1,
        backward=backward,
        keyset=keyset,
        counted=True,
    )


@pytest.mark.django_db
@_OPTIMIZER
@pytest.mark.parametrize("size", [1, 2, 3])
def test_a_list_field_pages_the_rows_a_hook_repeats(*, optimizer: bool, size: int) -> None:
    """``limit`` / ``offset`` pages of a list field walk every copy once."""
    _seed(6)
    schema = _schema(_repeating, optimizer=optimizer)
    titles = _repeated_titles("root")
    page = "{ bookList(orderBy: [{ title: ASC }] limit: %d offset: %d) { title } }"

    walked = [
        json_at(row, "title")
        for offset in range(0, len(titles), size)
        for row in json_list(_MOUNT.payload(schema, page % (size, offset)), "data", "bookList")
    ]

    assert walked == titles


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

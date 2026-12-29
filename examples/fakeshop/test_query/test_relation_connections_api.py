"""Live HTTP tests for relation-connection windows, fallbacks, hints and strategy parity.

The holder graph omits the target visibility hook that fakeshop's BookType carries
unless a case names one: the cases compare a consumer's planned window with its
per-parent pipeline under the same published field names. A row one query reaches
twice serves each connection its own page, both planned on that row unless they ask for
unlike pages: the way back is then a JOIN or, behind a type's ``get_queryset``, a ``Prefetch``
that Django skips. One optimizer
instance installed on several schemas plans each schema's window under that
schema's own ``relay_max_results``, and the members of a union selecting differently
under one response path cache one plan each; a target hook that leaves the connection
unwindowed for one caller never answers the next caller from the plan cache. A relation the
type resolves itself is loaded by its hint whatever is selected below it. A resolver's or a
hook's own ``Prefetch`` queryset supplies a connection's rows as it does the list's. A
connection read per parent beside its relation's list starts from the relation's rows, not from
what the plan loaded for the list. Private
planted window records and exception identities remain in tests/test_relay_connection.py.
"""

import re
from collections.abc import Callable, Generator, Iterator
from contextlib import ExitStack, contextmanager
from typing import Annotated

import pytest
import strawberry
from apps.library.models import (
    Book,
    Branch,
    CirculationDesk,
    Genre,
    LendingDesk,
    Loan,
    MembershipCard,
    Patron,
    PatronProfile,
    RepairTicket,
    SelfServeDesk,
    Shelf,
    ShelfLabel,
    Venue,
    VenueBadge,
)
from apps.products.services import create_users
from asgiref.sync import sync_to_async
from django.contrib.auth import get_user_model
from django.db import connection as db_connection
from django.db import models as djmodels
from django.db.models import ForeignObjectRel, Prefetch
from django.db.models.functions import Lower
from django.test import override_settings
from django.test.utils import CaptureQueriesContext, isolate_apps
from graphql import GraphQLInputObjectType, GraphQLObjectType, GraphQLSchema, get_named_type
from graphql_client import (
    RecordCompiledSql,
    SchemaMount,
    captured_sql,
    completed_selects,
    json_str,
    lists_order_free,
    middleware_without_debug_toolbar,
    nested_order_free,
    order_free,
)
from strategy_schemas import make_django_type
from strategy_schemas import make_django_type as _make_type
from strawberry import relay
from strawberry.extensions import DisableValidation, SchemaExtension
from strawberry.schema.name_converter import NameConverter
from strawberry.test.client import Response as GraphQLResponse
from typing_extensions import override

from django_strawberry_framework import (
    DjangoConnectionField,
    DjangoListField,
    DjangoOptimizerExtension,
    DjangoSchema,
    DjangoType,
    OptimizerHint,
    ResourcePolicy,
    finalize_django_types,
    strawberry_config,
)
from django_strawberry_framework.connection import _connection_type_for
from django_strawberry_framework.extensions import DjangoResourcePolicyExtension
from django_strawberry_framework.filters import FilterSet
from django_strawberry_framework.orders import OrderSet
from django_strawberry_framework.registry import registry
from django_strawberry_framework.testing import AsyncTestClient, TestClient
from django_strawberry_framework.testing.relay import global_id_for
from django_strawberry_framework.utils._narrowing import read_attr
from django_strawberry_framework.utils.typing import (
    graphql_fields,
    graphql_input_fields,
    graphql_type_of,
    object_result,
)
from tests._idioms import declare_django_type, json_at, json_list
from tests._relation_connection_schemas import (
    _genres_distinct_book_schema,
    _genres_expression_ordered_schema,
    _genres_filterable_book_schema,
    _genres_list_schema,
    _ordered_genres,
    _schema_with_root,
    _seed_library_books,
    _shelves_with_consumer_books_schema,
)

pytestmark = pytest.mark.usefixtures("private_registry")


_MOUNT = SchemaMount(
    __name__,
    "graphql-relation-connections/",
    async_route="graphql-relation-connections-async/",
)
urlpatterns = _MOUNT.urlpatterns


@pytest.fixture(autouse=True)
def _pass_through_errors() -> Iterator[None]:
    """Keep the strictness message observable without installing the debug toolbar."""
    with override_settings(DEBUG=True, MIDDLEWARE=middleware_without_debug_toolbar()):
        yield


def _exec(
    schema: strawberry.Schema,
    query: str,
    variables: dict[str, object] | None = None,
    *,
    expect_errors: bool = False,
) -> GraphQLResponse:
    """Post the consumer operation against the function-scoped graph."""
    with _MOUNT.serving(schema):
        result = TestClient().query(
            query,
            variables=variables,
            assert_no_errors=False,
            url="/graphql-relation-connections/",
        )
    assert result.response.status_code == 200
    if not expect_errors:
        assert result.errors is None, result.errors
    return result


async def _exec_async(schema: strawberry.Schema, query: str) -> GraphQLResponse:
    """Post the same graph through the async view and client."""
    with _MOUNT.serving(schema):
        result = await AsyncTestClient().query(
            query,
            assert_no_errors=False,
            url="/graphql-relation-connections-async/",
        )
    assert result.response.status_code == 200
    return result


@contextmanager
def _capture_relations(
    *,
    parent_table: str = "library_genre",
    child_table: str = "library_book",
    windows: int = 1,
) -> Generator[CaptureQueriesContext]:
    """Count the parent read and batched child statements independently of auth SQL."""
    with CaptureQueriesContext(db_connection) as captured:
        yield captured
    parent_sql = _table_selects(captured, parent_table)
    child_sql = _table_selects(captured, child_table)
    assert len(parent_sql) == 1, parent_sql
    assert len(child_sql) == windows, child_sql
    assert all("ROW_NUMBER() OVER" in sql.upper() for sql in child_sql), child_sql


def _table_selects(captured: CaptureQueriesContext, table: str) -> list[str]:
    """Read statements for the model's exact FROM table, including window wrappers."""
    return [q["sql"] for q in captured.captured_queries if f'FROM "{table}"' in q["sql"]]


def _seed_window_books(titles: list[str]) -> None:
    """Use two populated partitions so a single-parent LIMIT cannot satisfy a window claim."""
    _, books = _seed_library_books(titles)
    other = Genre.objects.create(name="other")
    other.books.add(*books)


def _assert_same_partitions(data: object) -> None:
    """The paired fixture gives both parents exactly the same selected connection."""
    objects = json_list(data, "objs")
    assert len(objects) == 2
    assert objects[0] == objects[1]


@pytest.mark.django_db
def test_fast_path_single_query() -> None:
    """Parent page + one window query, zero per-parent queries (the cost contract).

    The optimizer-on mirror of the optimizer-less ``1 + N`` cost (live at
    ``test_products_visibility_api.py::test_nested_connection_costs_one_query_per_parent_without_the_optimizer``):
    a nested connection under a parent list pays parent list + one batched
    window query. Pinned at ONE cardinality, with the ABSOLUTE count that makes
    it distinguishing: 4 parent genres and exactly 2 queries, where a per-parent
    pipeline would pay 1 + 4. The two-cardinality form of the same property is
    earned live by
    ``examples/fakeshop/test_query/test_library_api.py::test_nested_books_connection_fixed_query_count``,
    which runs the identical shape at 3 and 10 genres.
    """
    branch = Branch.objects.create(name="central")
    shelf = Shelf.objects.create(code="A1", branch=branch)
    for gi in range(4):
        genre = Genre.objects.create(name=f"g{gi}")
        for title in ("a", "b", "c"):
            book = Book.objects.create(title=f"g{gi}-{title}", shelf=shelf)
            book.genres.add(genre)

    schema = _genres_list_schema(optimizer=True)
    with _capture_relations():
        result = _exec(
            schema,
            "{ objs { name booksConnection(first: 2) { edges { node { title } } } } }",
        )
    assert result.data is not None
    assert result.data == {
        "objs": [
            {
                "name": f"g{i}",
                "booksConnection": {
                    "edges": [{"node": {"title": f"g{i}-{suffix}"}} for suffix in ("a", "b")],
                },
            }
            for i in range(4)
        ],
    }


@pytest.mark.django_db
def test_fast_path_through_schema_connection_extension() -> None:
    """The fast path survives Strawberry's ``ConnectionExtension.resolve`` wrapper.

    MANDATORY (spec-033 Decision 5, the through-schema mandate): execute the real
    ``relay.connection(...)`` field end to end. The resolver returns a
    ``_WindowedConnectionRows`` node wrapper and the generated connection class builds the
    Relay object - a direct helper call would miss the ``ConnectionExtension`` layer boundary. The fixed query
    count (parent + one window, no per-parent query) proves the fast path fired
    rather than the per-parent pipeline.
    """
    _seed_window_books(["a", "b", "c"])
    schema = _genres_list_schema(optimizer=True)
    with _capture_relations():
        result = _exec(
            schema,
            "{ objs { booksConnection(first: 2) { edges { node { title } } } } }",
        )
    assert result.data is not None
    titles = [
        json_at(e, "node", "title")
        for e in json_list(result.data, "objs", 0, "booksConnection", "edges")
    ]
    assert titles == ["a", "b"]

    _assert_same_partitions(result.data)


@pytest.mark.django_db
def test_divergent_aliases_one_window_query_per_alias() -> None:
    """Divergent aliases cost parents + ONE window query per alias.

    ``a: booksConnection(first: 2)`` + ``b: booksConnection(first: 5)`` take no
    whole-relation fallback (O(parents x aliases) per-parent
    queries); the per-response-key scheme plans one window per key and the
    resolver reads each alias's ``_dst_books$<key>_connection`` attr by the name
    the plan published for it - so the cost is ONE window PER ALIAS on top of the parent
    list, and each alias serves ITS OWN page bound. Pinned at ONE cardinality,
    with the ABSOLUTE count that makes it distinguishing: 4 parent genres, two
    aliases, and exactly 3 queries (1 parent list + 2 windows), where a
    per-parent pipeline would pay 1 + 4 x 2. The two-cardinality form of the
    parent-count property is earned live by
    ``examples/fakeshop/test_query/test_library_api.py::test_nested_books_connection_fixed_query_count``.
    """
    branch = Branch.objects.create(name="central")
    shelf = Shelf.objects.create(code="A1", branch=branch)
    for gi in range(4):
        genre = Genre.objects.create(name=f"g{gi}")
        for title in ("a", "b", "c"):
            book = Book.objects.create(title=f"g{gi}-{title}", shelf=shelf)
            book.genres.add(genre)

    schema = _genres_list_schema(optimizer=True)
    with _capture_relations(windows=2):
        result = _exec(
            schema,
            "{ objs { name "
            "a: booksConnection(first: 2) { edges { node { title } } } "
            "b: booksConnection(first: 5) { edges { node { title } } } "
            "} }",
        )
    assert result.data is not None
    assert result.data == {
        "objs": [
            {
                "name": f"g{i}",
                **{
                    alias: {
                        "edges": [{"node": {"title": f"g{i}-{suffix}"}} for suffix in suffixes],
                    }
                    for alias, suffixes in (("a", ("a", "b")), ("b", ("a", "b", "c")))
                },
            }
            for i in range(4)
        ],
    }


@pytest.mark.django_db
def test_divergent_aliases_wire_parity() -> None:
    """Divergent aliases: per-key windows and the pipeline are byte-identical.

    Full page, short page, cursors, and page flags - the optimizer-on wire
    payload for both aliases must equal the optimizer-less per-parent
    pipeline's, exactly like the shared-window parity pins.
    """
    _seed_window_books(
        [
            "a",
            "b",
            "c",
            "d",
        ],
    )
    selection = (
        "a: booksConnection(first: 2) { edges { cursor node { title } } "
        "pageInfo { hasNextPage hasPreviousPage startCursor endCursor } } "
        "b: booksConnection(first: 9) { edges { cursor node { title } } "
        "pageInfo { hasNextPage hasPreviousPage startCursor endCursor } }"
    )
    query = f"{{ objs {{ {selection} }} }}"

    with _capture_relations(windows=2):
        fast = _exec(_genres_list_schema(optimizer=True), query)
    registry.clear()
    slow = _exec(_genres_list_schema(optimizer=False), query)
    assert fast.data == slow.data
    # And the fast payload is substantively right, not vacuously equal.
    assert fast.data is not None
    fast_obj = json_at(fast.data, "objs", 0)
    assert [json_at(e, "node", "title") for e in json_list(fast_obj, "a", "edges")] == ["a", "b"]
    assert json_at(fast_obj, "a", "pageInfo", "hasNextPage") is True
    assert [json_at(e, "node", "title") for e in json_list(fast_obj, "b", "edges")] == [
        "a",
        "b",
        "c",
        "d",
    ]
    assert json_at(fast_obj, "b", "pageInfo", "hasNextPage") is False

    _assert_same_partitions(fast.data)


#: One connection's page, every member a window answers but ``totalCount``.
_LOAN_EDGES = "edges { cursor node { note } }"
_LOAN_PAGE = f"{_LOAN_EDGES} pageInfo {{ hasNextPage hasPreviousPage }}"


#: What a resolver or a hook does to the queryset it returns.
_QuerysetShape = Callable[[djmodels.QuerySet[djmodels.Model]], djmodels.QuerySet[djmodels.Model]]


def _returning_patrons_schema(
    *,
    strategy: str | None = "windowed",
    hooked: bool = False,
    keyset: bool = False,
    strictness: str = "raise",
    lends: bool = True,
) -> DjangoSchema:
    """``patrons { loansConnection card { patron { loansConnection } } }``, a one-to-one back to the row.

    Django points a card's ``patron`` at the very patron it was reached from. ``hooked``
    gives the patron type a ``get_queryset``, whose mark the patrons then carry. Without
    ``lends`` the loan type has one that returns ``none()``.
    ``strategy=None`` installs no optimizer.
    """

    def get_queryset(
        _cls: type[DjangoType],
        queryset: djmodels.QuerySet[Patron],
        _info: strawberry.Info[object, object],
    ) -> djmodels.QuerySet[Patron]:
        return queryset.exclude(name="")

    def no_loans(
        _cls: type[DjangoType],
        queryset: djmodels.QuerySet[Loan],
        _info: strawberry.Info[object, object],
    ) -> djmodels.QuerySet[Loan]:
        return queryset.none()

    loan_meta: dict[str, object] = {"connection": {"total_count": True}}
    if keyset:
        loan_meta["cursor_field"] = ("id",)
    _ = _make_type(
        "LoanType",
        Loan,
        ("id", "note", "book"),
        namespace_extra=None if lends else {"get_queryset": classmethod(no_loans)},
        meta_extra=loan_meta,
    )
    _ = _make_type("BookType", Book, ("id", "loans"))
    _ = _make_type("CardType", MembershipCard, ("id", "patron"))
    patron_type = _make_type(
        "PatronType",
        Patron,
        (
            "id",
            "name",
            "card",
            "loans",
        ),
        namespace_extra={"get_queryset": classmethod(get_queryset)} if hooked else None,
    )
    return _strict_list_schema("patrons", patron_type, strategy, strictness=strictness)


def _strict_list_schema(
    root: str,
    root_type: type[DjangoType],
    strategy: str | None,
    *,
    strictness: str = "raise",
    shape: _QuerysetShape = lambda queryset: queryset,
) -> DjangoSchema:
    """A ``root`` list of ``root_type`` by key, planned by ``strategy`` under ``strictness``.

    ``shape`` is what the resolver does to its queryset.
    """
    model = root_type.__django_strawberry_definition__.model

    def ordered_rows(_root: object, _info: object) -> djmodels.QuerySet[djmodels.Model]:
        return shape(model._default_manager.order_by("pk"))

    finalize_django_types()
    query_cls = strawberry.type(
        type(
            "Query",
            (),
            {
                "__annotations__": {root: list[root_type]},
                root: DjangoListField(root_type, resolver=ordered_rows),
            },
        ),
    )
    optimizer = (
        None
        if strategy is None
        else DjangoOptimizerExtension(nested_connection_strategy=strategy, strictness=strictness)
    )
    return DjangoSchema(
        error_policy={"enabled": False},
        query=query_cls,
        config=strawberry_config(),
        extensions=[] if optimizer is None else [lambda: optimizer],
    )


def _seed_patrons_with_cards(patrons: int = 4) -> None:
    """Carded patrons with three loans each, the first with none."""
    shelf = Shelf.objects.create(code="A1", branch=Branch.objects.create(name="central"))
    books = [Book.objects.create(title=f"t{loan}", shelf=shelf) for loan in range(3)]
    for number in range(patrons):
        patron = Patron.objects.create(name=f"p{number}")
        _ = MembershipCard.objects.create(patron=patron, barcode=f"c{number}")
        for loan, book in enumerate(books if number else ()):
            _ = Loan.objects.create(book=book, patron=patron, note=f"p{number}-{loan}")


def _two_pages(outer: str, back: str, *, back_first: bool = False) -> str:
    """The patrons query reading ``outer`` on each row and ``back`` over its card."""
    pages = [outer, f"card {{ patron {{ {back} }} }}"]
    return f"{{ patrons {{ name {' '.join(reversed(pages) if back_first else pages)} }} }}"


#: Two reads of one patron's loans under different windows: the read on the row itself
#: and the one after ``card { patron }``. ``%s`` is the first loan's cursor.
_TWO_WINDOWS = {
    "first-first": (
        f"loansConnection(first: 1) {{ {_LOAN_PAGE} }}",
        f"loansConnection(first: 5) {{ {_LOAN_PAGE} }}",
    ),
    "first-last": (
        f"loansConnection(first: 1) {{ {_LOAN_EDGES} }}",
        f"loansConnection(last: 1) {{ {_LOAN_EDGES} }}",
    ),
    "first-after": (
        f"loansConnection(first: 1) {{ {_LOAN_PAGE} }}",
        f'loansConnection(first: 1, after: "%s") {{ {_LOAN_PAGE} }}',
    ),
    "none-zero": (
        f"loansConnection {{ {_LOAN_PAGE} totalCount }}",
        f"loansConnection(first: 0) {{ {_LOAN_PAGE} totalCount }}",
    ),
    "edges-then-page-info": (
        f"loansConnection(first: 2) {{ {_LOAN_EDGES} }}",
        "loansConnection(first: 2) { pageInfo { hasNextPage } }",
    ),
    "one-window-two-columns": (
        "loansConnection(first: 2) { edges { node { id } } }",
        "loansConnection(first: 2) { edges { node { note } } }",
    ),
    "aliases": (
        f"a: loansConnection(first: 1) {{ {_LOAN_EDGES} }} b: loansConnection(last: 1) {{ {_LOAN_EDGES} }}",
        f"a: loansConnection(first: 2) {{ {_LOAN_EDGES} }}",
    ),
}


def _first_cursor(schema: DjangoSchema) -> str:
    """The cursor ``schema`` mints for the first loan of the first patron holding one."""
    data = _exec(
        schema,
        "{ patrons { loansConnection(first: 1) { edges { cursor } } } }",
    ).data
    return json_str(data, "patrons", 1, "loansConnection", "edges", 0, "cursor")


def _two_windows(
    pages: str,
    *,
    back_first: bool,
    hooked: bool,
    strategy: str,
) -> tuple[object, object, list[str]]:
    """Both windows' planned pages, the per-parent pipeline's, and the planned loan reads."""
    _seed_patrons_with_cards()
    unplanned = _returning_patrons_schema(strategy=None, hooked=hooked)
    query = _two_pages(*_TWO_WINDOWS[pages], back_first=back_first)
    if "%s" in query:
        query %= _first_cursor(unplanned)
    expected = _exec(unplanned, query)
    registry.clear()

    planned = _returning_patrons_schema(
        strategy=strategy,
        hooked=hooked,
        strictness="warn" if hooked else "raise",
    )
    with CaptureQueriesContext(db_connection) as captured:
        result = _exec(planned, query)

    return (result.data, expected.data, _table_selects(captured, "library_loan"))


#: The loan batches each ``_TWO_WINDOWS`` pair takes over a JOIN: one per window, which
#: carries what both reads of it select.
_JOINED_LOAN_BATCHES = {
    "first-first": 2,
    "first-last": 2,
    "first-after": 2,
    "none-zero": 2,
    "edges-then-page-info": 1,
    "one-window-two-columns": 1,
    "aliases": 3,
}


@pytest.mark.django_db
@pytest.mark.parametrize("strategy", ["windowed", "auto", "lateral"])
@pytest.mark.parametrize("back_first", [False, True], ids=["row-first", "back-first"])
@pytest.mark.parametrize("pages", list(_TWO_WINDOWS))
def test_a_row_reached_twice_over_a_join_batches_each_connections_own_page(
    *,
    pages: str,
    back_first: bool,
    strategy: str,
) -> None:
    """Two windows of one relation on one row answer as the per-parent pipeline does.

    Each window is one batch, which connections of one window share.
    """
    planned, expected, loans = _two_windows(
        pages,
        back_first=back_first,
        hooked=False,
        strategy=strategy,
    )

    assert planned == expected
    assert len(loans) == _JOINED_LOAN_BATCHES[pages], loans


#: The loan reads each ``_TWO_WINDOWS`` pair takes behind a hooked patron, and the patrons
#: strictness names: a batch for each window on the row itself, and a read for each of the four
#: patrons on the way back (two where the page counts too, or asks ``last``), or none where
#: both reads are one window.
_HOOKED_LOAN_READS = {
    "first-first": (5, 4),
    "first-last": (9, 4),
    "first-after": (5, 4),
    "none-zero": (9, 4),
    "edges-then-page-info": (1, 0),
    "one-window-two-columns": (1, 0),
    "aliases": (6, 4),
}


@pytest.mark.django_db
@pytest.mark.parametrize("strategy", ["windowed", "auto", "lateral"])
@pytest.mark.parametrize("back_first", [False, True], ids=["row-first", "back-first"])
@pytest.mark.parametrize("pages", list(_TWO_WINDOWS))
def test_a_row_reached_twice_through_a_hook_serves_each_connection_its_own_page(
    caplog: pytest.LogCaptureFixture,
    *,
    pages: str,
    back_first: bool,
    strategy: str,
) -> None:
    """Two windows of one relation on one row answer as the per-parent pipeline does.

    With a hook on the patron, Django skips the ``Prefetch`` leading back, the second
    window with it, and that page reads per row unless the row's own batch covers it.
    Strictness names each row that reads its own page.
    """
    planned, expected, loans = _two_windows(
        pages,
        back_first=back_first,
        hooked=True,
        strategy=strategy,
    )

    assert planned == expected
    reads, reported = _HOOKED_LOAN_READS[pages]
    assert len(loans) == reads, loans
    assert [message for message in caplog.messages if "N+1" in message] == [
        "Potential N+1 on loans (planned window not loaded on this row; resolving per-parent)",
    ] * reported


@pytest.mark.django_db
def test_a_dropped_page_known_to_be_empty_is_answered_in_silence() -> None:
    """The page Django drops on the way back runs no statement for the rows of a ``none()``."""
    _seed_patrons_with_cards()

    result = _exec(
        _returning_patrons_schema(hooked=True, lends=False),
        f"{{ patrons {{ loansConnection(first: 1) {{ {_LOAN_EDGES} }} "
        f"card {{ patron {{ loansConnection(first: 2) {{ {_LOAN_EDGES} }} }} }} }} }}",
    )

    empty: dict[str, object] = {"loansConnection": {"edges": []}}
    assert json_at(result.data, "patrons") == [{**empty, "card": {"patron": empty}}] * 4


#: A genre both paths to a profile select, with another page of its books beneath each.
_UNLIKE_PAGES = (
    "{ profiles { favoriteGenre { booksConnection(first: 1) { edges { node { title } } } } "
    "patron { profile { favoriteGenre { booksConnection(first: 2) "
    "{ edges { node { title } } } } } } } }"
)


def _profiles_schema(*, strategy: str | None = "windowed") -> DjangoSchema:
    """``profiles { patron { profile } }``, a one-to-one back to the row, and a genre's books."""
    _ = _make_type("BookType", Book, ("id", "title"))
    _ = _make_type("GenreType", Genre, ("id", "name", "books"))
    _ = _make_type("PatronType", Patron, ("id", "name", "profile"))
    profile_type = _make_type("ProfileType", PatronProfile, ("patron", "favorite_genre"))
    return _strict_list_schema("profiles", profile_type, strategy)


def _seed_profiles_with_genres() -> None:
    """Three profiles, each with a favorite genre of its own that three books hold."""
    _seed_patrons_with_cards()
    for patron in Patron.objects.exclude(name="p0"):
        genre = Genre.objects.create(name=f"g-{patron.name}")
        genre.books.set(Book.objects.all())
        _ = PatronProfile.objects.create(patron=patron, favorite_genre=genre)


@pytest.mark.django_db
def test_unlike_pages_beneath_a_relation_two_paths_select_are_each_one_batch() -> None:
    """Each path loads genres of its own, whose page of books one statement fetches."""
    _seed_profiles_with_genres()
    expected = _exec(_profiles_schema(strategy=None), _UNLIKE_PAGES)
    registry.clear()

    planned = _profiles_schema()
    with CaptureQueriesContext(db_connection) as captured:
        result = _exec(planned, _UNLIKE_PAGES)

    assert result.data == expected.data
    books = [query["sql"] for query in captured if "library_book" in query["sql"]]
    assert len(books) == 2, books


@pytest.mark.django_db
def test_unlike_pages_below_a_connection_two_paths_select_are_each_one_batch() -> None:
    """Two paths to one connection keep apart, so each has a window for the page beneath it."""
    _seed_patrons_with_cards()
    first, second = (
        f"loansConnection {{ edges {{ node {{ book {{ loansConnection(first: {size}) "
        f"{{ {_LOAN_EDGES} }} }} }} }} }}"
        for size in (1, 2)
    )
    query = f"{{ patrons {{ name {first} card {{ patron {{ {second} }} }} }} }}"
    expected = _exec(_returning_patrons_schema(strategy=None), query)
    registry.clear()

    result = _exec(_returning_patrons_schema(), query)

    assert result.data == expected.data


@pytest.mark.django_db
@pytest.mark.parametrize("page", ["loansConnection", "loansConnection(first: 2)"])
def test_the_same_page_on_two_paths_leaves_what_the_way_back_selects_beside_it_one_plan(
    page: str,
) -> None:
    """Both paths ask for one page of loans, so the profile behind the way back is joined."""
    _seed_patrons_with_cards()
    for patron in Patron.objects.all():
        _ = PatronProfile.objects.create(patron=patron, postal_code=f"z-{patron.name}")

    def build(*, strategy: str | None = "windowed") -> DjangoSchema:
        _ = _make_type("LoanType", Loan, ("id", "note"))
        _ = _make_type("ProfileType", PatronProfile, ("postal_code",))
        _ = _make_type("CardType", MembershipCard, ("id", "patron"))
        patron_type = _make_type(
            "PatronType",
            Patron,
            (
                "name",
                "card",
                "profile",
                "loans",
            ),
        )
        return _strict_list_schema("patrons", patron_type, strategy)

    page = f"{page} {{ {_LOAN_EDGES} }}"
    query = (
        f"{{ patrons {{ name {page} card {{ patron {{ {page} profile {{ postalCode }} }} }} }} }}"
    )
    expected = _exec(build(strategy=None), query)
    registry.clear()

    planned = build()
    with CaptureQueriesContext(db_connection) as captured:
        result = _exec(planned, query)

    assert result.data == expected.data
    assert len(captured) == 2, captured.captured_queries


@strawberry.type
class _Mark:
    """What a loan's own field that takes an ``orderBy`` answers."""

    text: str


def _echoing_patrons_schema(*, strategy: str | None = "windowed") -> DjangoSchema:
    """``patrons`` whose loans repeat their note as often as the consumer's own argument says."""

    def echo(self: Loan, times: int) -> str:
        return self.note * times

    def since(self: Loan, after: list[int]) -> str:
        return f"{self.note} {after}"

    def marked(self: Loan, order_by: int) -> _Mark:
        return _Mark(text=f"{self.note} {order_by}")

    _ = _make_type(
        "LoanType",
        Loan,
        ("id", "note"),
        namespace_extra={
            "echo": strawberry.field(resolver=echo),
            "since": strawberry.field(resolver=since),
            "marked": strawberry.field(resolver=marked),
        },
    )
    _ = _make_type("CardType", MembershipCard, ("id", "patron"))
    _ = _make_type("ProfileType", PatronProfile, ("postal_code",))
    fields = (
        "name",
        "card",
        "loans",
        "profile",
    )
    patron_type = _make_type("PatronType", Patron, fields)
    return _strict_list_schema("patrons", patron_type, strategy)


@pytest.mark.django_db
@pytest.mark.parametrize(
    "own",
    ["echo(times: ${})", "since(after: [${}])", "marked(orderBy: ${}) {{ text }}"],
)
@pytest.mark.parametrize("order", [("alike", "unlike"), ("unlike", "alike")], ids="-then-".join)
def test_a_consumers_own_argument_decides_no_plan(own: str, order: tuple[str, str]) -> None:
    """Two paths ask for one page, so the profile behind the way back is joined.

    What the loans' own field is asked changes no statement, on a plan of the request's own
    or on the one the request before it cached.
    """
    _seed_patrons_with_cards()
    for patron in Patron.objects.all():
        _ = PatronProfile.objects.create(patron=patron, postal_code=f"z-{patron.name}")
    page = f"loansConnection(first: 2) {{{{ edges {{{{ node {{{{ note {own} }}}} }}}} }}}}"
    query = (
        "query($row: Int!, $back: Int!) { patrons { name "
        f"{page.format('row')} card {{ patron {{ "
        f"{page.format('back')} profile {{ postalCode }} }} }} }} }}"
    )
    asked: dict[str, dict[str, object]] = {
        "alike": {"row": 1, "back": 1},
        "unlike": {"row": 1, "back": 2},
    }
    unplanned = _echoing_patrons_schema(strategy=None)
    expected = [_exec(unplanned, query, asked[one]).data for one in order]
    registry.clear()

    planned = _echoing_patrons_schema()
    with CaptureQueriesContext(db_connection) as captured:
        served = [_exec(planned, query, asked[one]).data for one in order]

    assert served == expected
    assert len(captured) == 4, captured.captured_queries


@pytest.mark.django_db
def test_unlike_filters_below_a_connection_leave_the_page_beside_them_one_batch(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Only the filtered connection of each path is read per parent, never its unfiltered alias."""
    _seed_patrons_with_cards()
    paths = [
        f"loansConnection(first: 2) {{ edges {{ node {{ book {{ "
        f'x: loansConnection(filter: {{ note: {{ exact: "{note}" }} }}) {{ {_LOAN_EDGES} }} '
        f"y: loansConnection(first: 1) {{ {_LOAN_EDGES} }} }} }} }} }}"
        for note in ("p1-0", "p2-0")
    ]
    query = _two_pages(*paths)

    def build(*, strategy: str | None = "windowed") -> DjangoSchema:
        class LoanNoteFilter(FilterSet):
            class Meta:
                model = Loan
                fields = {"note": ["exact"]}

        _ = _make_type(
            "LoanType",
            Loan,
            ("id", "note", "book"),
            meta_extra={"filterset_class": LoanNoteFilter},
        )
        _ = _make_type("BookType", Book, ("id", "loans"))
        _ = _make_type("CardType", MembershipCard, ("id", "patron"))
        patron_type = _make_type("PatronType", Patron, ("name", "card", "loans"))
        return _strict_list_schema("patrons", patron_type, strategy, strictness="warn")

    expected = _exec(build(strategy=None), query)
    registry.clear()

    result = _exec(build(), query)

    assert result.data == expected.data
    reported = [message for message in caplog.messages if "N+1" in message]
    assert len(reported) == 12, reported


#: The tickets of a venue on two paths: below one, the badge leads back to the venue, below
#: the other, a desk extends it.
_TICKETS_ON_TWO_PATHS = (
    "{ venues { id repairticket { venue { venuebadge { venue { name } } } } "
    "venuebadge { venue { repairticket { venue { openedOn lendingdesk { windowCount } } } } } } }"
)


def _ticketed_venues_schema(
    *,
    strategy: str | None = "windowed",
    hooked: bool = True,
    strictness: str = "raise",
) -> DjangoSchema:
    """``venues`` with their tickets, their desk and a badge, whose type is ``hooked`` or not."""

    def get_queryset(
        _cls: type[DjangoType],
        queryset: djmodels.QuerySet[VenueBadge],
        _info: strawberry.Info[object, object],
    ) -> djmodels.QuerySet[VenueBadge]:
        return queryset.exclude(code="")

    _ = _make_type("TicketType", RepairTicket, ("code", "venue"))
    _ = _make_type("DeskType", LendingDesk, ("window_count",))
    _ = _make_type(
        "BadgeType",
        VenueBadge,
        ("code", "venue"),
        namespace_extra={"get_queryset": classmethod(get_queryset)} if hooked else None,
    )
    fields = (
        "id",
        "name",
        "opened_on",
        "lendingdesk",
        "venuebadge",
        "repairticket",
    )
    venue_type = _make_type(
        "VenueType",
        Venue,
        fields,
        meta_extra={"relation_shapes": {"repairticket": "list"}},
    )
    return _strict_list_schema("venues", venue_type, strategy, strictness=strictness)


def _seed_ticketed_venues() -> None:
    """Three venues, each with a badge and two tickets, the last of them a desk."""
    venues = [Venue.objects.create(name=f"v{number}") for number in range(2)]
    venues.append(LendingDesk.objects.create(name="d", window_count=2))
    for venue in venues:
        _ = VenueBadge.objects.create(code=f"b-{venue.name}", venue_id=venue.pk)
        for number in range(2):
            _ = RepairTicket.objects.create(code=f"t-{venue.name}-{number}", venue_id=venue.pk)


@pytest.mark.django_db(transaction=True)
async def test_a_relation_two_paths_select_is_shared_only_where_the_level_below_is(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """A desk below one path has the venues of the tickets keep apart, so the tickets do too.

    Django hands the last venue of each ticket back as the badge's, without the desk planned
    for it: each of the six tickets loads one, and strictness names each.
    """
    await sync_to_async(_seed_ticketed_venues)()
    expected = await sync_to_async(_exec)(
        _ticketed_venues_schema(strategy=None),
        _TICKETS_ON_TWO_PATHS,
    )
    registry.clear()

    result = await _exec_async(
        _ticketed_venues_schema(strictness="warn"),
        _TICKETS_ON_TWO_PATHS,
    )

    assert result.errors is None, result.errors
    assert result.data == expected.data
    reported = [message for message in caplog.messages if "N+1" in message]
    assert reported == ["Potential N+1 on lendingdesk"] * 6


@pytest.mark.django_db
def test_a_desk_no_path_comes_back_from_leaves_the_tickets_of_two_paths_one_batch() -> None:
    """A venue of a ticket is no way back, so its desk parts neither the tickets nor the venues."""
    query = (
        "{ venues { id repairticket { venue { lendingdesk { windowCount } } } "
        "venuebadge { venue { repairticket { venue { repairticket { code } } } } } } }"
    )
    _seed_ticketed_venues()
    expected = _exec(_ticketed_venues_schema(strategy=None, hooked=False), query)
    registry.clear()

    planned = _ticketed_venues_schema(hooked=False)
    with CaptureQueriesContext(db_connection) as captured:
        result = _exec(planned, query)

    assert nested_order_free(result.data) == nested_order_free(expected.data)
    tickets = [entry["sql"] for entry in captured if "library_repairticket" in entry["sql"]]
    assert len(tickets) == 2, tickets


@pytest.mark.django_db(transaction=True)
async def test_a_venue_beside_its_desk_holds_the_columns_its_badge_leads_back_to() -> None:
    """The desk has each path to the venue planned by itself; the venue still loads the name."""
    query = "{ venues { openedOn lendingdesk { windowCount } venuebadge { venue { name } } } }"
    await sync_to_async(_seed_ticketed_venues)()

    result = await _exec_async(_ticketed_venues_schema(hooked=False), query)

    assert result.errors is None, result.errors
    names = [
        json_at(venue, "venuebadge", "venue", "name") for venue in json_list(result.data, "venues")
    ]
    assert names == ["v0", "v1", "d"]


@pytest.mark.django_db(transaction=True)
async def test_a_desk_its_badge_leads_back_to_as_a_venue_holds_the_columns_of_the_venue() -> None:
    """The badge's venue is the desk itself, which loads the inherited name with its own row."""

    def build(strategy: str | None = "windowed") -> DjangoSchema:
        _ = _make_type("VenueType", Venue, ("name",))
        _ = _make_type("BadgeType", VenueBadge, ("venue",))
        desk_type = _make_type("DeskType", LendingDesk, ("window_count", "venuebadge"))
        return _strict_list_schema("desks", desk_type, strategy)

    query = "{ desks { windowCount venuebadge { venue { name } } } }"
    await sync_to_async(_seed_ticketed_venues)()
    expected = await sync_to_async(_exec)(build(strategy=None), query)
    registry.clear()

    result = await _exec_async(build(), query)

    assert result.errors is None, result.errors
    assert result.data == expected.data
    assert json_at(result.data, "desks", 0, "venuebadge", "venue", "name") == "d"


@pytest.mark.django_db
def test_one_page_two_paths_ask_for_with_a_page_beneath_it_is_planned_on_the_row() -> None:
    """Each path has a window of its own, so arguments beneath a connection part no paths."""
    _seed_patrons_with_cards()
    page = (
        "loansConnection(first: 2) { edges { node { book { "
        "loansConnection(first: 1) { edges { node { note } } } } } } }"
    )
    query = f"{{ patrons {{ {page} card {{ patron {{ name {page} }} }} }} }}"
    expected = _exec(_returning_patrons_schema(strategy=None), query)
    registry.clear()

    planned = _returning_patrons_schema()
    with CaptureQueriesContext(db_connection) as captured:
        result = _exec(planned, query)

    assert result.data == expected.data
    patrons = [entry["sql"] for entry in captured if 'FROM "library_patron"' in entry["sql"]]
    assert len(patrons) == 1, patrons


@pytest.mark.django_db
def test_a_row_whose_paths_keep_apart_leaves_the_rows_beside_it_one_plan() -> None:
    """The card hook's lookup has the patron plan each path by itself; the shelf does not."""
    _seed_patrons_with_cards()
    shelf = Shelf.objects.get()
    _ = CirculationDesk.objects.create(name="d", branch=shelf.branch, shelf=shelf)

    def get_queryset(
        _cls: type[DjangoType],
        queryset: djmodels.QuerySet[MembershipCard],
        _info: strawberry.Info[object, object],
    ) -> djmodels.QuerySet[MembershipCard]:
        return queryset.prefetch_related("patron")

    _ = _make_type("BranchType", Branch, ("name",))
    _ = _make_type("DeskType", CirculationDesk, ("shelf",))
    _ = _make_type("ShelfType", Shelf, ("code", "branch", "circulation_desk"))
    _ = _make_type("BookType", Book, ("shelf",))
    _ = _make_type("PatronType", Patron, ("name", "card"))
    _ = _make_type(
        "CardType",
        MembershipCard,
        ("patron",),
        namespace_extra={"get_queryset": classmethod(get_queryset)},
    )
    loan_type = _make_type("LoanType", Loan, ("patron", "book"))

    with CaptureQueriesContext(db_connection) as captured:
        result = _exec(
            _strict_list_schema("loans", loan_type, "windowed"),
            "{ loans { patron { card { patron { name } } } "
            "book { shelf { code circulationDesk { shelf { branch { name } } } } } } }",
        )

    assert json_at(
        result.data,
        "loans",
        0,
        "book",
        "shelf",
        "circulationDesk",
        "shelf",
        "branch",
    ) == {"name": "central"}
    statements = [entry["sql"] for entry in captured if "library_" in entry["sql"]]
    assert len(statements) == 2, statements


@pytest.mark.django_db
def test_unlike_pages_below_a_link_to_a_parent_are_reported() -> None:
    """The levels below the link plan each path by itself, so its badge loads for its own row."""
    desk = LendingDesk.objects.create(name="d")
    _ = VenueBadge.objects.create(code="b", venue=desk)
    _ = RepairTicket.objects.create(code="t", venue=desk)
    _ = _make_type("TicketType", RepairTicket, ("id", "code"))
    venue_type = _make_type("VenueType", Venue, ("lendingdesk", "venuebadge", "repairticket"))
    _ = _make_type("BadgeType", VenueBadge, ("venue",))
    _ = _make_type("DeskType", LendingDesk, ("venue_ptr",))
    first, last = (
        f"venuebadge {{ venue {{ repairticketConnection({page}: 1) {{ edges {{ node {{ code }} }} }} }} }}"
        for page in ("first", "last")
    )

    result = _exec(
        _strict_list_schema("venues", venue_type, "windowed"),
        f"{{ venues {{ lendingdesk {{ venuePtr {{ {first} other: {last} }} }} }} }}",
        expect_errors=True,
    )

    messages = [str(error.get("message")) for error in result.errors or []]
    assert messages, result.data
    assert all(message == "Unplanned N+1: venuebadge" for message in messages), messages


def _looking_back_schema(root: str, *, strategy: str | None = "windowed") -> DjangoSchema:
    """``cards`` or ``patrons``, one of whose one-to-ones has a hook looking over its patron.

    The hook of a listed card prefetches its patron's profile, that of a patron's profile
    the patron's card.
    """

    def hook(root_of_hook: str, lookup: str) -> dict[str, object] | None:
        def get_queryset(
            _cls: type[DjangoType],
            queryset: djmodels.QuerySet[djmodels.Model],
            _info: strawberry.Info[object, object],
        ) -> djmodels.QuerySet[djmodels.Model]:
            return queryset.prefetch_related(lookup)

        return {"get_queryset": classmethod(get_queryset)} if root == root_of_hook else None

    patron_fields = (
        "name",
        "card",
        "profile",
        "loans",
    )
    _ = _make_type("LoanType", Loan, ("id", "note"))
    _ = _make_type("GenreType", Genre, ("name",))
    _ = _make_type(
        "ProfileType",
        PatronProfile,
        ("patron", "favorite_genre"),
        namespace_extra=hook("patrons", "patron__card"),
    )
    types = {
        "patrons": _make_type("PatronType", Patron, patron_fields),
        "cards": _make_type(
            "CardType",
            MembershipCard,
            ("barcode", "patron"),
            namespace_extra=hook("cards", "patron__profile"),
        ),
    }
    return _strict_list_schema(root, types[root], strategy)


@pytest.mark.django_db
def test_a_profile_whose_hook_looks_over_its_patron_loads_what_a_way_back_selects() -> None:
    """Only the way back over the card selects the profile, whose genres load in one batch."""
    _seed_profiles_with_genres()
    query = "{ patrons { card { patron { profile { favoriteGenre { name } } } } } }"
    expected = _exec(_looking_back_schema("patrons", strategy=None), query)
    registry.clear()

    planned = _looking_back_schema("patrons")
    with CaptureQueriesContext(db_connection) as captured:
        result = _exec(planned, query)

    assert result.data == expected.data
    profiles = [entry["sql"] for entry in captured if "library_patronprofile" in entry["sql"]]
    assert len(profiles) == 1, profiles


@pytest.mark.django_db
def test_a_shelf_loaded_whole_stays_whole_beside_labels_a_way_back_selects() -> None:
    """The labels name the shelf by two of its columns; a resolver reads a third off its row."""
    branch = Branch.objects.create(name="central")
    for number in range(3):
        shelf = Shelf.objects.create(code=f"A{number}", topic=f"t{number}", branch=branch)
        _ = CirculationDesk.objects.create(name=f"d{number}", branch=branch, shelf=shelf)
        _ = ShelfLabel.objects.create(text=f"l{number}", branch=branch, shelf_code=shelf.code)

    def about(root: Shelf) -> str:
        return root.topic

    def get_queryset(
        _cls: type[DjangoType],
        queryset: djmodels.QuerySet[CirculationDesk],
        _info: strawberry.Info[object, object],
    ) -> djmodels.QuerySet[CirculationDesk]:
        return queryset.exclude(name="")

    _ = _make_type("LabelType", ShelfLabel, ("id", "text"))
    shelf_type = _make_type(
        "ShelfType",
        Shelf,
        ("circulation_desk", "shelf_labels"),
        namespace_extra={"about": strawberry.field(resolver=about)},
    )
    _ = _make_type(
        "DeskType",
        CirculationDesk,
        ("name", "shelf"),
        namespace_extra={"get_queryset": classmethod(get_queryset)},
    )
    schema = _strict_list_schema("shelves", shelf_type, "windowed", strictness="off")

    with CaptureQueriesContext(db_connection) as captured:
        result = _exec(
            schema,
            "{ shelves { about circulationDesk { shelf { "
            "shelfLabelsConnection { edges { node { text } } } } } } }",
        )

    labels = [
        json_at(shelf, "circulationDesk", "shelf", "shelfLabelsConnection", "edges", 0, "node")
        for shelf in json_list(result.data, "shelves")
    ]
    assert labels == [{"text": "l0"}, {"text": "l1"}, {"text": "l2"}]
    shelves = [entry["sql"] for entry in captured if 'FROM "library_shelf"' in entry["sql"]]
    assert len(shelves) == 1, shelves


@pytest.mark.django_db
def test_unlike_pages_two_ways_back_ask_for_are_reported_where_each_keeps_its_plan() -> None:
    """The hook's lookup keeps the ways back apart, so one window serves neither page."""
    _seed_patrons_with_cards()
    first, last = (
        f"patron {{ loansConnection({page}: 1) {{ {_LOAN_EDGES} }} }}"
        for page in ("first", "last")
    )

    result = _exec(
        _looking_back_schema("cards"),
        f"{{ cards {{ {first} other: {last} }} }}",
        expect_errors=True,
    )

    messages = [str(error.get("message")) for error in result.errors or []]
    assert messages, result.data
    assert all("Unplanned N+1: loans" in message for message in messages), messages


@pytest.mark.django_db
@pytest.mark.parametrize("hooked", [False, True], ids=["joined", "hooked"])
def test_a_row_reached_twice_serves_each_keyset_cursor_its_own_page(*, hooked: bool) -> None:
    """Two keyset seeks of equal size are two windows: a seek past all loans is empty.

    Both pages have the same bounds, and the page past the last loan holds no row that
    could tell the two apart.
    """
    _seed_patrons_with_cards()
    query = _two_pages(
        'loansConnection(first: 3, after: "%s") { edges { node { note } } }',
        "loansConnection(first: 3) { edges { cursor node { note } } }",
    )
    unplanned = _returning_patrons_schema(strategy=None, hooked=hooked, keyset=True)
    everything = _exec(unplanned, "{ patrons { loansConnection { edges { cursor } } } }").data
    last_cursor = json_str(everything, "patrons", 3, "loansConnection", "edges", 2, "cursor")
    query %= last_cursor
    expected = _exec(unplanned, query)
    registry.clear()

    result = _exec(
        _returning_patrons_schema(hooked=hooked, keyset=True, strictness="off"),
        query,
    )

    assert result.data == expected.data
    row = json_at(result.data, "patrons", 1)
    assert json_list(row, "loansConnection", "edges") == []
    assert len(json_list(row, "card", "patron", "loansConnection", "edges")) == 3


def _assert_one_loan_batch(
    outer: str,
    back: str,
    *,
    hooked: bool,
    back_first: bool = False,
) -> None:
    """Two ``first: 2`` reads of one row answer as the per-parent pipeline, in one loan query."""
    _seed_patrons_with_cards()
    query = _two_pages(
        f"loansConnection(first: 2) {{ {outer} }}",
        f"loansConnection(first: 2) {{ {back} }}",
        back_first=back_first,
    )
    expected = _exec(_returning_patrons_schema(strategy=None, hooked=hooked), query)
    registry.clear()

    planned = _returning_patrons_schema(hooked=hooked)
    with CaptureQueriesContext(db_connection) as captured:
        result = _exec(planned, query)

    assert result.data == expected.data
    loans = _table_selects(captured, "library_loan")
    assert len(loans) == 1, loans


@pytest.mark.django_db
@pytest.mark.parametrize("hooked", [False, True], ids=["joined", "hooked"])
@pytest.mark.parametrize(
    ("outer", "back"),
    [
        (_LOAN_EDGES, _LOAN_EDGES),
        (_LOAN_PAGE, _LOAN_PAGE),
        (_LOAN_PAGE, _LOAN_EDGES),
        (f"{_LOAN_PAGE} totalCount", _LOAN_EDGES),
        (f"{_LOAN_PAGE} totalCount", _LOAN_PAGE),
        ("edges { node { __typename } }", _LOAN_EDGES),
    ],
    ids=[
        "edges",
        "page",
        "page-edges",
        "total-edges",
        "total-page",
        "whole-rows-edges",
    ],
)
def test_a_row_reached_twice_shares_one_batch_for_one_window(
    *,
    outer: str,
    back: str,
    hooked: bool,
) -> None:
    """Equal arguments in both places are one window, fetched once for every patron.

    A page selecting no column loads whole rows, which hold any column the other selects.
    """
    _assert_one_loan_batch(outer, back, hooked=hooked)


@pytest.mark.django_db
def test_a_page_reached_on_another_path_runs_no_batch_of_a_larger_page() -> None:
    """Two paths to one window of different books' loans each fetch only what they select.

    The larger page holds a page of its own below its rows. The smaller one, on books of
    another path, asks for a column of the same window and takes one loan query.
    """
    _seed_patrons_with_cards()
    larger = f"{{ edges {{ node {{ note book {{ loansConnection(first: 3) {{ {_LOAN_EDGES} }} }} }} }} }}"
    by_book = "edges { node { book { loansConnection(first: 1) %s } } }"
    query = _two_pages(
        f"loansConnection(first: 2) {{ {by_book % larger} }}",
        f"loansConnection(first: 3) {{ {by_book % '{ edges { node { note } } }'} }}",
    )
    expected = _exec(_returning_patrons_schema(strategy=None), query)
    registry.clear()

    planned = _returning_patrons_schema()
    with CaptureQueriesContext(db_connection) as captured:
        result = _exec(planned, query)

    assert result.data == expected.data
    loans = _table_selects(captured, "library_loan")
    assert len(loans) == query.count("loansConnection"), loans


@pytest.mark.django_db
def test_a_page_without_page_info_is_served_by_the_window_fetched_to_answer_it() -> None:
    """The way back over a hooked patron reads the probed window the row's own page fetches."""
    _assert_one_loan_batch(_LOAN_PAGE, _LOAN_EDGES, hooked=True, back_first=True)


_ONE_LOAN_COUNT = "loansConnection(first: 1) { totalCount }"

#: Two reads of one patron's loans that agree on a window and observe or select it apart:
#: the outer read, the read after ``card { patron }``, and the loan queries they take, one per
#: window. ``%s`` is a cursor past the first loan-holding patron's last loan.
_ONE_WINDOW_TWICE = {
    "count-behind-aliases": (
        f"loansConnection(first: 2) {{ {_LOAN_PAGE} }}",
        f"a: loansConnection(first: 2) {{ totalCount }} b: {_ONE_LOAN_COUNT}",
        3,
    ),
    "count-past-the-end": (
        f'loansConnection(first: 3, after: "%s") {{ {_LOAN_PAGE} }}',
        'loansConnection(first: 3, after: "%s") { totalCount }',
        1,
    ),
    "count-past-the-end-beside-an-alias": (
        (
            f'a: loansConnection(first: 3, after: "%s") {{ {_LOAN_PAGE} }} '
            f"b: loansConnection(first: 1) {{ {_LOAN_EDGES} }}"
        ),
        'loansConnection(first: 3, after: "%s") { totalCount }',
        3,
    ),
    "columns": (
        f"a: loansConnection(first: 2) {{ totalCount }} b: {_ONE_LOAN_COUNT}",
        f"loansConnection(first: 2) {{ {_LOAN_EDGES} }}",
        3,
    ),
    "pages-below": (
        f"a: loansConnection(first: 2) {{ {_LOAN_EDGES} }} b: {_ONE_LOAN_COUNT}",
        f"loansConnection(first: 2) {{ edges {{ node {{ book {{ {_ONE_LOAN_COUNT} }} }} }} }}",
        4,
    ),
    "count-and-columns-beside-page-info": (
        "loansConnection(first: 2) { pageInfo { hasNextPage } }",
        f"loansConnection(first: 2) {{ {_LOAN_EDGES} totalCount }}",
        1,
    ),
    "count-beside-keys": (
        "loansConnection(first: 2) { edges { node { id } } }",
        "loansConnection(first: 2) { totalCount }",
        1,
    ),
}


@pytest.mark.django_db
@pytest.mark.parametrize("keyset", [False, True], ids=["offset", "keyset"])
@pytest.mark.parametrize("back_first", [False, True], ids=["row-first", "back-first"])
@pytest.mark.parametrize("pages", list(_ONE_WINDOW_TWICE))
def test_a_window_read_twice_answers_each_page_with_what_it_selects(
    *,
    pages: str,
    back_first: bool,
    keyset: bool,
) -> None:
    """Two pages of one window share a batch whose rows carry and count all both ask for.

    Rows fetched for less leave a count unanswered, which an empty page does not show, or
    load the missing column or page once per row. Strictness has nothing to report.
    """
    _seed_patrons_with_cards()
    outer, back, batches = _ONE_WINDOW_TWICE[pages]
    query = _two_pages(outer, back, back_first=back_first)
    unplanned = _returning_patrons_schema(strategy=None, keyset=keyset)
    everything = _exec(unplanned, "{ patrons { loansConnection { edges { cursor } } } }").data
    last_cursor = json_str(everything, "patrons", 1, "loansConnection", "edges", 2, "cursor")
    query = query.replace("%s", last_cursor)
    expected = _exec(unplanned, query)
    registry.clear()

    planned = _returning_patrons_schema(keyset=keyset)
    with CaptureQueriesContext(db_connection) as captured:
        result = _exec(planned, query)

    assert result.data == expected.data
    loans = _table_selects(captured, "library_loan")
    assert len(loans) == batches, loans


@pytest.mark.django_db
def test_a_page_only_the_way_back_over_a_hooked_patron_asks_for_is_one_batch() -> None:
    """Unlike pages part two paths to a relation, not the only one, whose page the row then holds."""
    _seed_patrons_with_cards()
    query = f"{{ patrons {{ card {{ patron {{ loansConnection(first: 1) {{ {_LOAN_EDGES} }} }} }} }} }}"
    expected = _exec(_returning_patrons_schema(strategy=None, hooked=True), query)
    registry.clear()

    planned = _returning_patrons_schema(hooked=True)
    with CaptureQueriesContext(db_connection) as captured:
        result = _exec(planned, query)

    assert result.data == expected.data
    loans = _table_selects(captured, "library_loan")
    assert len(loans) == 1, loans


@pytest.mark.django_db
def test_an_absent_window_is_served_by_a_covering_window_under_another_alias() -> None:
    """Behind a hooked patron the way back reads the row's own page.

    Alias ``a`` fetched the same window with its columns and more observers, so the row
    holds all the way back asks for, and no patron is read again.
    """
    _seed_patrons_with_cards()
    query = _two_pages(
        f"a: loansConnection(first: 2) {{ {_LOAN_PAGE} totalCount }} "
        f"b: loansConnection(first: 1) {{ {_LOAN_EDGES} }}",
        f"loansConnection(first: 2) {{ {_LOAN_PAGE} }}",
        back_first=True,
    )
    expected = _exec(_returning_patrons_schema(strategy=None, hooked=True), query)
    registry.clear()

    planned = _returning_patrons_schema(hooked=True)
    with CaptureQueriesContext(db_connection) as captured:
        result = _exec(planned, query)

    assert result.data == expected.data
    loans = _table_selects(captured, "library_loan")
    assert len(loans) == 2, loans


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("hooked", [False, True], ids=["joined", "hooked"])
@pytest.mark.parametrize(
    "pages",
    [
        "first-first",
        "first-last",
        "edges-then-page-info",
        "one-window-two-columns",
    ],
)
async def test_a_row_reached_twice_serves_each_connection_its_own_page_async(
    *,
    pages: str,
    hooked: bool,
) -> None:
    """The asynchronous view answers both windows of one row as the per-parent pipeline does."""
    await sync_to_async(_seed_patrons_with_cards)()
    query = _two_pages(*_TWO_WINDOWS[pages])
    unplanned = await sync_to_async(_returning_patrons_schema)(strategy=None, hooked=hooked)
    expected = await _exec_async(unplanned, query)
    await sync_to_async(registry.clear)()

    planned = await sync_to_async(_returning_patrons_schema)(hooked=hooked, strictness="off")
    result = await _exec_async(planned, query)

    assert (expected.errors, result.errors) == (None, None)
    assert result.data == expected.data


@pytest.mark.django_db
def test_an_inheritance_child_standing_for_its_parent_serves_each_connection_its_own_page() -> (
    None
):
    """A badge read from a desk leads back to that desk as its venue, a parent model's row.

    The two reads plan one relation name under two models, and land on one instance.
    """

    def schema(strategy: str | None) -> DjangoSchema:
        _ = _make_type("TicketType", RepairTicket, ("id", "code"))
        _ = _make_type("VenueType", Venue, ("id", "repairticket"))
        _ = _make_type("BadgeType", VenueBadge, ("id", "venue"))
        desk_type = _make_type("DeskType", SelfServeDesk, ("id", "venuebadge", "repairticket"))
        return _strict_list_schema("desks", desk_type, strategy)

    for number in range(2):
        desk = SelfServeDesk.objects.create(name=f"d{number}", kiosk_code=f"k{number}")
        _ = VenueBadge.objects.create(code=f"b{number}", venue=desk)
        for ticket in range(3):
            _ = RepairTicket.objects.create(code=f"t{number}-{ticket}", venue=desk)
    query = (
        "{ desks { repairticketConnection(first: 1) { edges { node { code } } } "
        "venuebadge { venue { repairticketConnection(last: 1) { edges { node { code } } } } } } }"
    )
    expected = _exec(schema(None), query)
    registry.clear()

    result = _exec(schema("windowed"), query)

    assert result.data == expected.data
    row = json_at(result.data, "desks", 0)
    assert json_str(row, "repairticketConnection", "edges", 0, "node", "code") == "t0-0"
    back = json_at(row, "venuebadge", "venue", "repairticketConnection")
    assert json_str(back, "edges", 0, "node", "code") == "t0-2"


class _LoanSidecarOrder(OrderSet):
    class Meta:
        model = Loan
        fields = ("note",)


def _loans_oldest_last(root: Patron, _info: object) -> djmodels.QuerySet[Loan]:
    """A consumer resolver starting from the relation the optimizer loaded."""
    return root.loans.order_by("-id")


@pytest.fixture
def loans_by_key(monkeypatch: pytest.MonkeyPatch) -> None:
    """Order a plain ``loans`` list by key through the model, leaving the types without a hook."""
    monkeypatch.setattr(Loan._meta, "ordering", ("pk",))


def _reread_loans_schema(*, strategy: str | None, fetched: bool) -> DjangoSchema:
    """Patrons whose loans are read as a list and again by a field that starts from the relation.

    ``fetched`` gives the book type a ``get_queryset``, so a loan's book is planned as a
    ``Prefetch`` holding the pages below it, not as a JOIN beside them. The patron type's
    own hook leaves the page of the way back over the card to the row's own.
    """

    def get_queryset(
        _cls: type[DjangoType],
        queryset: djmodels.QuerySet[djmodels.Model],
        _info: strawberry.Info[object, object],
    ) -> djmodels.QuerySet[djmodels.Model]:
        return queryset.exclude(pk=0)

    hook: dict[str, object] = {"get_queryset": classmethod(get_queryset)}
    loan_type = _make_type(
        "LoanType",
        Loan,
        ("id", "note", "book"),
        meta_extra={"orderset_class": _LoanSidecarOrder},
    )
    _ = _make_type("BookType", Book, ("id", "loans"), namespace_extra=hook if fetched else None)
    _ = _make_type("CardType", MembershipCard, ("id", "patron"))
    own_type = _connection_type_for(loan_type.__django_strawberry_definition__)
    patron_type = _make_type(
        "PatronType",
        Patron,
        ("id", "card", "loans"),
        meta_extra={"relation_shapes": {"loans": "both"}},
        namespace_extra={
            **hook,
            "__annotations__": {"newest": list[loan_type], "own": own_type},
            "newest": DjangoListField(loan_type, resolver=_loans_oldest_last),
            "own": DjangoConnectionField(loan_type, resolver=_loans_oldest_last),
        },
    )
    return _strict_list_schema("patrons", patron_type, strategy, strictness="off")


#: Fields that read a patron's loans from the relation itself, beside the planned list.
_RELATION_READS = {
    "ordered-connection": f"loansConnection(orderBy: [{{ note: DESC }}]) {{ {_LOAN_PAGE} }}",
    "window-on-the-way-back": f"card {{ patron {{ loansConnection(first: 2) {{ {_LOAN_PAGE} }} }} }}",
    "consumer-list": "newest { note }",
    "consumer-connection": f"own(first: 2) {{ {_LOAN_PAGE} }}",
    "own-pages-below": (
        "own(first: 1) { edges { node { book { loansConnection(last: 1) "
        f"{{ {_LOAN_EDGES} }} }} }} }} }}"
    ),
}


def _loans_with_book_pages(read: str) -> str:
    """The patrons query listing loans with a page below each one's book, and ``read`` beside."""
    listed = f"loans {{ note book {{ loansConnection(first: 1) {{ {_LOAN_PAGE} }} }} }}"
    return f"{{ patrons {{ {listed} {_RELATION_READS[read]} }} }}"


@pytest.mark.django_db
@pytest.mark.usefixtures("loans_by_key")
@pytest.mark.parametrize("strategy", ["windowed", "auto", "lateral"])
@pytest.mark.parametrize("fetched", [False, True], ids=["joined-book", "fetched-book"])
@pytest.mark.parametrize("read", list(_RELATION_READS))
def test_a_read_of_a_planned_relation_leaves_out_the_pages_planned_below_it(
    *,
    read: str,
    fetched: bool,
    strategy: str,
) -> None:
    """A field starting from the loaded loans answers as it does without the optimizer.

    The cached relation keeps the lookups that loaded it, the windowed page below each
    loan's book among them, and a window cannot be narrowed by another read.
    """
    _seed_patrons_with_cards()
    query = _loans_with_book_pages(read)
    expected = _exec(_reread_loans_schema(strategy=None, fetched=fetched), query)
    registry.clear()

    result = _exec(_reread_loans_schema(strategy=strategy, fetched=fetched), query)

    assert result.data == expected.data


@pytest.mark.django_db(transaction=True)
@pytest.mark.usefixtures("loans_by_key")
@pytest.mark.parametrize("read", list(_RELATION_READS))
async def test_a_read_of_a_planned_relation_leaves_out_the_pages_planned_below_it_async(
    read: str,
) -> None:
    """The asynchronous view reads the loaded loans as the view without the optimizer does."""
    await sync_to_async(_seed_patrons_with_cards)()
    query = _loans_with_book_pages(read)
    unplanned = await sync_to_async(_reread_loans_schema)(strategy=None, fetched=True)
    expected = await _exec_async(unplanned, query)
    await sync_to_async(registry.clear)()

    planned = await sync_to_async(_reread_loans_schema)(strategy="windowed", fetched=True)
    result = await _exec_async(planned, query)

    assert (expected.errors, result.errors) == (None, None)
    assert result.data == expected.data


def _hiding(suffix: str) -> dict[str, object]:
    """A ``get_queryset`` hiding the loans whose note ends in ``suffix``."""

    def get_queryset(
        _cls: type[DjangoType],
        queryset: djmodels.QuerySet[Loan],
        _info: strawberry.Info[object, object],
    ) -> djmodels.QuerySet[Loan]:
        return queryset.exclude(note__endswith=suffix)

    return {"get_queryset": classmethod(get_queryset)}


def _hooked(shape: _QuerysetShape) -> dict[str, object]:
    """A ``get_queryset`` that puts its queryset through ``shape``."""

    def get_queryset(
        _cls: type[DjangoType],
        queryset: djmodels.QuerySet[djmodels.Model],
        _info: strawberry.Info[object, object],
    ) -> djmodels.QuerySet[djmodels.Model]:
        return shape(queryset)

    return {"get_queryset": classmethod(get_queryset)}


def _kept_loans() -> djmodels.QuerySet[Loan]:
    """The loans a consumer's own ``Prefetch`` keeps: one of each patron's three is left out."""
    return Loan.objects.exclude(note__endswith="-1")


#: Consumer lookups on the patrons that supply the rows of ``loans``: on the relation itself,
#: with another order only, and through the card that leads back to the same patron.
_SUPPLIED_LOANS: dict[str, _QuerysetShape] = {
    "filtered": lambda patrons: patrons.prefetch_related(Prefetch("loans", _kept_loans())),
    "then-a-string": lambda patrons: patrons.prefetch_related(
        Prefetch("loans", _kept_loans()),
        "loans",
    ),
    "reordered": lambda patrons: patrons.prefetch_related(
        Prefetch("loans", Loan.objects.order_by("-pk")),
    ),
    "over-the-card": lambda patrons: patrons.prefetch_related(
        Prefetch("card__patron__loans", _kept_loans()),
    ),
    "in-the-cards-queryset": lambda patrons: patrons.prefetch_related(
        Prefetch(
            "card",
            MembershipCard.objects.prefetch_related(Prefetch("patron__loans", _kept_loans())),
        ),
    ),
}

#: Lookups that supply no rows of ``loans``, with the reads of the loan table they make themselves.
_UNSUPPLIED_LOANS: dict[str, tuple[_QuerysetShape, int]] = {
    "none": (lambda patrons: patrons, 0),
    "string": (lambda patrons: patrons.prefetch_related("loans"), 1),
    "bare-prefetch": (lambda patrons: patrons.prefetch_related(Prefetch("loans")), 1),
    "to-attr": (
        lambda patrons: patrons.prefetch_related(
            Prefetch("loans", _kept_loans(), to_attr="kept_loans"),
        ),
        1,
    ),
}

_COUNTED_LOAN_PAGE = f"{{ {_LOAN_PAGE} totalCount }}"

#: Every way a patron's row publishes its loans; each reads the one set of rows.
_LOAN_READS = {
    "whole": f"loansConnection {_COUNTED_LOAN_PAGE}",
    "first": f"loansConnection(first: 1) {_COUNTED_LOAN_PAGE}",
    "last": f"loansConnection(last: 1) {_COUNTED_LOAN_PAGE}",
    "zero": f"loansConnection(first: 0) {_COUNTED_LOAN_PAGE}",
    "count-alone": "loansConnection { totalCount }",
    "beside-the-list": f"loans {{ note }} loansConnection(first: 1) {_COUNTED_LOAN_PAGE}",
    "ordered-beside-the-list": (
        f"loans {{ note }} loansConnection(orderBy: [{{ note: DESC }}]) {_COUNTED_LOAN_PAGE}"
    ),
    "beside-an-ordered-page": (
        f"loansConnection(first: 1) {_COUNTED_LOAN_PAGE} "
        f"sorted: loansConnection(orderBy: [{{ note: DESC }}]) {_COUNTED_LOAN_PAGE}"
    ),
    "aliases": (
        f"a: loansConnection(first: 1) {_COUNTED_LOAN_PAGE} "
        f"b: loansConnection(first: 5) {_COUNTED_LOAN_PAGE}"
    ),
    "two-deep": (
        "loansConnection(first: 1) { edges { node { note book { title "
        f"loansConnection(first: 2) {_COUNTED_LOAN_PAGE} }} }} }} }}"
    ),
    "over-the-card": (
        f"loansConnection(first: 1) {_COUNTED_LOAN_PAGE} "
        f"card {{ patron {{ loansConnection(first: 2) {_COUNTED_LOAN_PAGE} }} }}"
    ),
}


def _supplied_loans_schema(
    root: str,
    shape: _QuerysetShape,
    *,
    strategy: str | None = "windowed",
    strictness: str = "off",
    target: str = "plain",
    patron_hook: _QuerysetShape | None = None,
    card_hook: _QuerysetShape | None = None,
) -> DjangoSchema:
    """``root`` (``patrons``, ``loans`` or ``cards``) by key, its resolver's queryset put through ``shape``.

    ``target="hooked"`` gives the loan type a ``get_queryset`` hiding each patron's first
    loan, ``"asking"`` one that reads the database to do so, ``"keyset"`` a ``cursor_field``,
    and ``patron_hook`` and ``card_hook`` are the patron and card types' own.
    ``strategy=None`` installs no optimizer.
    """
    loan_meta: dict[str, object] = {
        "connection": {"total_count": True},
        "orderset_class": _LoanSidecarOrder,
    }
    if target == "keyset":
        loan_meta["cursor_field"] = ("note", "id")
    both = {"relation_shapes": {"loans": "both"}}

    def asking(loans: djmodels.QuerySet[djmodels.Model]) -> djmodels.QuerySet[djmodels.Model]:
        return loans.exclude(note__endswith="-0") if Loan.objects.exists() else loans

    hooks = {"hooked": _hiding("-0"), "asking": _hooked(asking)}
    types = {
        "loans": _make_type(
            "LoanType",
            Loan,
            ("id", "note", "book"),
            meta_extra=loan_meta,
            namespace_extra=hooks.get(target),
        ),
        "books": _make_type("BookType", Book, ("id", "title", "loans"), meta_extra=both),
        "cards": _make_type(
            "CardType",
            MembershipCard,
            ("id", "patron"),
            namespace_extra=_hooked(card_hook) if card_hook is not None else None,
        ),
        "patrons": _make_type(
            "PatronType",
            Patron,
            ("id", "card", "loans"),
            meta_extra=both,
            namespace_extra=_hooked(patron_hook) if patron_hook is not None else None,
        ),
    }
    return _strict_list_schema(
        root,
        types[root],
        strategy,
        strictness=strictness,
        shape=shape,
    )


@pytest.mark.django_db
@pytest.mark.parametrize("target", ["plain", "hooked", "keyset"])
@pytest.mark.parametrize("read", list(_LOAN_READS))
@pytest.mark.parametrize("supplied", list(_SUPPLIED_LOANS))
def test_a_consumer_prefetch_supplies_the_rows_of_every_connection_on_its_relation(
    supplied: str,
    read: str,
    target: str,
) -> None:
    """A connection pages the rows a ``Prefetch`` of yours carries, as the list serves them.

    Its rows, order, ``totalCount``, cursors and page flags are the ones the schema
    gives without the optimizer, narrowed once by the loan type's hook where it has one.
    Only the ``reordered`` prefetch gives the plain list an order.
    """
    _seed_patrons_with_cards()
    query = f"{{ patrons {{ {_LOAN_READS[read]} }} }}"
    shape = _SUPPLIED_LOANS[supplied]
    expected = _exec(_supplied_loans_schema("patrons", shape, strategy=None, target=target), query)
    registry.clear()

    result = _exec(_supplied_loans_schema("patrons", shape, target=target), query)

    unordered = () if supplied == "reordered" else ("loans",)
    assert lists_order_free(result.data, *unordered) == lists_order_free(
        expected.data,
        *unordered,
    )


@pytest.mark.django_db
def test_a_consumer_prefetch_narrows_the_page_the_count_and_the_list_alike() -> None:
    """The literal rows: two of three loans are kept, and the loan type's hook hides one of them."""
    _seed_patrons_with_cards(2)
    query = "{ patrons { loans { note } loansConnection(first: 1) { totalCount edges { node { note } } } } }"

    plain = _exec(_supplied_loans_schema("patrons", _SUPPLIED_LOANS["filtered"]), query)
    registry.clear()
    hooked = _exec(
        _supplied_loans_schema("patrons", _SUPPLIED_LOANS["filtered"], target="hooked"),
        query,
    )

    assert order_free(json_at(plain.data, "patrons", 1)) == {
        "loans": [{"note": "p1-0"}, {"note": "p1-2"}],
        "loansConnection": {"totalCount": 2, "edges": [{"node": {"note": "p1-0"}}]},
    }
    assert json_at(hooked.data, "patrons", 1) == {
        "loans": [{"note": "p1-2"}],
        "loansConnection": {"totalCount": 1, "edges": [{"node": {"note": "p1-2"}}]},
    }


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("read", list(_LOAN_READS))
async def test_a_consumer_prefetch_supplies_the_rows_of_every_connection_async(read: str) -> None:
    """The asynchronous view pages the consumer's rows too, off the event loop."""
    await sync_to_async(_seed_patrons_with_cards)()
    query = f"{{ patrons {{ {_LOAN_READS[read]} }} }}"
    shape = _SUPPLIED_LOANS["filtered"]
    unplanned = await sync_to_async(_supplied_loans_schema)(
        "patrons",
        shape,
        strategy=None,
        target="hooked",
    )
    expected = await _exec_async(unplanned, query)
    await sync_to_async(registry.clear)()

    planned = await sync_to_async(_supplied_loans_schema)("patrons", shape, target="hooked")
    result = await _exec_async(planned, query)

    assert (expected.errors, result.errors) == (None, None)
    assert result.data == expected.data


@pytest.mark.django_db(transaction=True)
async def test_a_page_below_a_page_read_per_parent_is_planned_again_off_the_event_loop() -> None:
    """Every patron's ordered page plans the supplied page below it, under a hook that queries."""
    await sync_to_async(_seed_patrons_with_cards)()
    query = (
        "{ patrons { loansConnection(orderBy: [{ note: DESC }]) { edges { node { note book { "
        f"loansConnection {_COUNTED_LOAN_PAGE} }} }} }} }} }} }}"
    )
    nested = _kept_loans().prefetch_related(Prefetch("book__loans", _kept_loans()))

    def shape(patrons: djmodels.QuerySet[djmodels.Model]) -> djmodels.QuerySet[djmodels.Model]:
        return patrons.prefetch_related(Prefetch("loans", nested.all()))

    unplanned = await sync_to_async(_supplied_loans_schema)(
        "patrons",
        shape,
        strategy=None,
        target="asking",
    )
    expected = await _exec_async(unplanned, query)
    await sync_to_async(registry.clear)()

    planned = await sync_to_async(_supplied_loans_schema)("patrons", shape, target="asking")
    result = await _exec_async(planned, query)

    assert (expected.errors, result.errors) == (None, None)
    assert result.data == expected.data


@pytest.mark.django_db
def test_two_pages_of_one_row_from_two_sources_are_two_windows() -> None:
    """The card's hook supplies the patron's loans; the patron read above the card has none."""
    _seed_patrons_with_cards(3)
    page = f"loansConnection(first: 5) {_COUNTED_LOAN_PAGE}"
    query = f"{{ patrons {{ {page} card {{ patron {{ {page} }} }} }} }}"

    def schema(strategy: str | None) -> DjangoSchema:
        return _supplied_loans_schema(
            "patrons",
            _UNSUPPLIED_LOANS["none"][0],
            strategy=strategy,
            card_hook=lambda cards: cards.prefetch_related(
                Prefetch("patron__loans", _kept_loans()),
            ),
        )

    expected = _exec(schema(None), query)
    registry.clear()
    result = _exec(schema("windowed"), query)

    assert result.data == expected.data
    patron = json_at(result.data, "patrons", 1)
    assert json_at(patron, "loansConnection", "totalCount") == 3
    assert json_at(patron, "card", "patron", "loansConnection", "totalCount") == 2


@pytest.mark.django_db
@pytest.mark.parametrize("patrons", [3, 6])
@pytest.mark.parametrize("lookup", list(_UNSUPPLIED_LOANS))
def test_a_lookup_that_supplies_no_rows_keeps_the_window(lookup: str, patrons: int) -> None:
    """A string, a ``Prefetch`` without a queryset and a ``to_attr`` leave the connection planned.

    The page is one windowed statement at three patrons and at six, under
    ``strictness="raise"``, beside the read the consumer's lookup makes itself.
    """
    _seed_patrons_with_cards(patrons)
    shape, own_reads = _UNSUPPLIED_LOANS[lookup]
    schema = _supplied_loans_schema("patrons", shape, strictness="raise")

    with CaptureQueriesContext(db_connection) as captured:
        result = _exec(schema, "{ patrons { loansConnection(first: 2) { totalCount } } }")

    counts = [
        json_at(row, "loansConnection", "totalCount") for row in json_list(result.data, "patrons")
    ]
    assert counts == [0, *[3] * (patrons - 1)]
    reads = _table_selects(captured, "library_loan")
    assert len(reads) == own_reads + 1, reads
    assert sum("ROW_NUMBER() OVER" in sql.upper() for sql in reads) == 1, reads


@pytest.mark.django_db
@pytest.mark.parametrize("patrons", [3, 6])
@pytest.mark.parametrize("supplied", list(_SUPPLIED_LOANS))
def test_a_supplied_page_is_one_windowed_statement(supplied: str, patrons: int) -> None:
    """The window starts from the consumer's queryset, so the page stays planned.

    Beside the reads the ``Prefetch`` makes itself, one statement serves three patrons and
    six, under ``strictness="raise"``.
    """
    _seed_patrons_with_cards(patrons)
    schema = _supplied_loans_schema("patrons", _SUPPLIED_LOANS[supplied], strictness="raise")

    with CaptureQueriesContext(db_connection) as captured:
        result = _exec(schema, "{ patrons { loansConnection(first: 2) { totalCount } } }")

    kept = 3 if supplied == "reordered" else 2
    counts = [
        json_at(row, "loansConnection", "totalCount") for row in json_list(result.data, "patrons")
    ]
    assert counts == [0, *[kept] * (patrons - 1)]
    reads = _table_selects(captured, "library_loan")
    # Django reads the lookup in the cards' queryset for the cards and for their patrons.
    own_reads = 2 if supplied == "in-the-cards-queryset" else 1
    assert len(reads) == own_reads + 1, reads
    assert sum("ROW_NUMBER() OVER" in sql.upper() for sql in reads) == 1, reads


@pytest.mark.django_db
def test_a_routed_prefetch_supplies_the_window_on_its_own_alias() -> None:
    """With no hook to refuse the alias, the window reads where the consumer's queryset does."""
    _seed_patrons_with_cards(2)

    def shape(patrons: djmodels.QuerySet[djmodels.Model]) -> djmodels.QuerySet[djmodels.Model]:
        return patrons.using("default").prefetch_related(
            Prefetch("loans", _kept_loans().using("default")),
        )

    schema = _supplied_loans_schema("patrons", shape, strictness="raise")

    result = _exec(schema, "{ patrons { loansConnection(first: 1) { totalCount } } }")

    assert json_at(result.data, "patrons", 1, "loansConnection", "totalCount") == 2


@pytest.mark.django_db
def test_a_supplied_page_below_a_supplied_page_is_planned_too() -> None:
    """A ``Prefetch`` in the consumer's own queryset supplies the page below that queryset's rows."""
    _seed_patrons_with_cards(3)
    nested = _kept_loans().prefetch_related(Prefetch("book__loans", _kept_loans()))
    schema = _supplied_loans_schema(
        "patrons",
        lambda patrons: patrons.prefetch_related(Prefetch("loans", nested)),
        strictness="raise",
    )

    with CaptureQueriesContext(db_connection) as captured:
        result = _exec(
            schema,
            "{ patrons { loansConnection { edges { node { book { loansConnection { totalCount } } } } } } }",
        )

    # Each book is lent once to each of two patrons.
    assert [
        json_at(edge, "node", "book", "loansConnection", "totalCount")
        for edge in json_list(result.data, "patrons", 1, "loansConnection", "edges")
    ] == [2, 2]
    windows = [sql for sql in captured_sql(captured) if "ROW_NUMBER() OVER" in sql.upper()]
    assert len(windows) == 2, windows


@pytest.mark.django_db
def test_one_schema_serves_requests_with_and_without_a_supplied_page() -> None:
    """A kept plan never carries one request's ``Prefetch`` to the next, nor hides it."""
    _seed_patrons_with_cards(2)
    shapes = iter(
        [
            _UNSUPPLIED_LOANS["none"][0],
            _SUPPLIED_LOANS["filtered"],
            _UNSUPPLIED_LOANS["none"][0],
            _SUPPLIED_LOANS["reordered"],
        ],
    )

    def shape(patrons: djmodels.QuerySet[djmodels.Model]) -> djmodels.QuerySet[djmodels.Model]:
        return next(shapes)(patrons)

    schema = _supplied_loans_schema("patrons", shape)

    pages = [
        json_at(
            _exec(
                schema,
                "{ patrons { loansConnection(first: 1) { totalCount edges { node { note } } } } }",
            ).data,
            "patrons",
            1,
            "loansConnection",
        )
        for _ in range(4)
    ]

    assert [
        (json_at(page, "totalCount"), json_at(page, "edges", 0, "node", "note")) for page in pages
    ] == [
        (3, "p1-0"),
        (2, "p1-0"),
        (3, "p1-0"),
        (3, "p1-2"),
    ]


def _proxy_loans() -> djmodels.QuerySet[Loan]:
    """The kept loans as rows of a proxy model, which the loan type's window does not read."""
    meta = type("Meta", (), {"proxy": True, "app_label": "library"})
    with isolate_apps("apps.library"):
        proxy = type("ProxyLoan", (Loan,), {"Meta": meta, "__module__": __name__})
    return proxy.objects.exclude(note__endswith="-1")


#: Querysets no window can start from; the page is read per patron from the rows they load.
_UNWINDOWABLE_LOANS: dict[str, Callable[[], djmodels.QuerySet[Loan]]] = {
    "distinct": lambda: _kept_loans().distinct(),
    "proxy": _proxy_loans,
    "routed": lambda: _kept_loans().using("default"),
}


@pytest.mark.django_db
@pytest.mark.parametrize(
    ("loans", "target"),
    [
        ("distinct", "plain"),
        ("distinct", "hooked"),
        ("distinct", "keyset"),
        ("proxy", "plain"),
        ("proxy", "hooked"),
        # No hook refuses the alias on a type without one: that window stays planned.
        ("routed", "hooked"),
    ],
)
def test_a_queryset_no_window_starts_from_is_paged_per_parent(loans: str, target: str) -> None:
    """The page still holds the consumer's rows, and strictness reports it."""
    _seed_patrons_with_cards(3)
    query = f"{{ patrons {{ loansConnection(first: 1) {_COUNTED_LOAN_PAGE} }} }}"

    def shape(patrons: djmodels.QuerySet[djmodels.Model]) -> djmodels.QuerySet[djmodels.Model]:
        return patrons.using("default").prefetch_related(
            Prefetch("loans", _UNWINDOWABLE_LOANS[loans]()),
        )

    expected = _exec(_supplied_loans_schema("patrons", shape, strategy=None, target=target), query)
    registry.clear()
    result = _exec(_supplied_loans_schema("patrons", shape, target=target), query)
    registry.clear()
    refused = _exec(
        _supplied_loans_schema("patrons", shape, target=target, strictness="raise"),
        query,
        expect_errors=True,
    )

    assert result.data == expected.data
    assert json_at(result.data, "patrons", 1, "loansConnection", "totalCount") == (
        1 if target == "hooked" else 2
    )
    assert [
        (json_at(error, "message"), json_at(error, "path")) for error in refused.errors or ()
    ] == [
        (
            "Unplanned N+1: loans (not window-planned; resolving per-parent)",
            ["patrons", 0, "loansConnection"],
        ),
    ]


@pytest.mark.django_db
def test_a_consumer_prefetch_supplies_a_page_reached_back_over_a_planned_prefetch() -> None:
    """A hooked card is a ``Prefetch`` of its own; the patron it leads back to is the same row."""
    _seed_patrons_with_cards(3)
    schema = _supplied_loans_schema(
        "patrons",
        _SUPPLIED_LOANS["filtered"],
        strictness="raise",
        card_hook=lambda cards: cards,
    )

    result = _exec(
        schema,
        "{ patrons { card { patron { loans { note } "
        "loansConnection { totalCount edges { node { note } } } } } } }",
    )

    patron = json_at(result.data, "patrons", 1, "card", "patron")
    assert order_free(json_at(patron, "loans")) == [{"note": "p1-0"}, {"note": "p1-2"}]
    assert json_at(patron, "loansConnection") == {
        "totalCount": 2,
        "edges": [{"node": {"note": "p1-0"}}, {"node": {"note": "p1-2"}}],
    }


#: Lookups on loans reaching ``book``, a relation the optimizer joins, and whether they
#: supply that book's loans: Django skips a ``Prefetch`` onto a book the resolver joined.
_SUPPLIED_BOOK_LOANS: dict[str, tuple[_QuerysetShape, bool]] = {
    "longer-path": (
        lambda loans: loans.prefetch_related(Prefetch("book__loans", _kept_loans())),
        True,
    ),
    "in-the-books-queryset": (
        lambda loans: loans.prefetch_related(
            Prefetch("book", Book.objects.prefetch_related(Prefetch("loans", _kept_loans()))),
        ),
        True,
    ),
    "skipped-on-a-joined-book": (
        lambda loans: loans.select_related("book").prefetch_related(
            Prefetch("book", Book.objects.prefetch_related(Prefetch("loans", _kept_loans()))),
        ),
        False,
    ),
}


@pytest.mark.django_db
@pytest.mark.parametrize("lookup", list(_SUPPLIED_BOOK_LOANS))
def test_a_consumer_prefetch_supplies_a_connection_below_a_joined_relation(lookup: str) -> None:
    """The window below a joined book starts from the rows the consumer put on that book."""
    _seed_patrons_with_cards(3)
    shape, supplied = _SUPPLIED_BOOK_LOANS[lookup]
    query = f"{{ loans {{ note book {{ loansConnection(first: 1) {_COUNTED_LOAN_PAGE} }} }} }}"
    expected = _exec(_supplied_loans_schema("loans", shape, strategy=None), query)
    registry.clear()

    with CaptureQueriesContext(db_connection) as captured:
        result = _exec(_supplied_loans_schema("loans", shape), query)

    assert result.data == expected.data
    # The second loan's book is lent to two patrons, and neither loan of it is kept.
    assert json_at(result.data, "loans", 1, "book", "loansConnection", "totalCount") == (
        0 if supplied else 2
    )
    windows = [sql for sql in captured_sql(captured) if "ROW_NUMBER() OVER" in sql.upper()]
    assert len(windows) == 1, windows


@pytest.mark.django_db
def test_a_type_hooks_prefetch_supplies_the_connections_of_its_planned_rows() -> None:
    """A ``Prefetch`` the patron type's ``get_queryset`` adds counts below another type too."""
    _seed_patrons_with_cards(3)
    query = f"{{ cards {{ patron {{ loansConnection(first: 1) {_COUNTED_LOAN_PAGE} }} }} }}"

    def schema(strategy: str | None) -> DjangoSchema:
        return _supplied_loans_schema(
            "cards",
            lambda cards: cards,
            strategy=strategy,
            patron_hook=_SUPPLIED_LOANS["filtered"],
        )

    expected = _exec(schema(None), query)
    registry.clear()
    result = _exec(schema("windowed"), query)

    assert result.data == expected.data
    assert json_at(result.data, "cards", 1, "patron", "loansConnection", "totalCount") == 2


@pytest.fixture
def lent_books_by_key(monkeypatch: pytest.MonkeyPatch) -> None:
    """Order plain lists by key through the models, leaving the types without a hook."""
    for model in (Book, Genre, Loan):
        monkeypatch.setattr(model._meta, "ordering", ("pk",))


def _seed_lent_books(shelves: range) -> None:
    """Shelves of three books, their titles out of key order; each book has two loans and two genres."""
    branch = Branch.objects.create(name=f"branch {shelves}")
    genres = [Genre.objects.get_or_create(name=f"g{number}")[0] for number in range(3)]
    patrons = [Patron.objects.get_or_create(name=f"p{number}")[0] for number in range(2)]
    for number in shelves:
        shelf = Shelf.objects.create(code=f"s{number}", topic=f"t{number}", branch=branch)
        for title in ("b", "C", "a"):
            book = Book.objects.create(title=title, subtitle=f"of {title}", shelf=shelf)
            book.genres.add(*genres[:2] if title == "a" else genres[1:])
            for patron in patrons:
                _ = Loan.objects.create(book=book, patron=patron, note=f"{title}-{patron.name}")


def _lent_books_schema(
    *,
    strategy: str | None = "windowed",
    target: str = "plain",
    shape: _QuerysetShape = lambda shelves: shelves,
) -> DjangoSchema:
    """``shelves`` by key, each with its books as a list and as a connection.

    ``target="hooked"`` gives the book type a ``get_queryset`` hiding one book of each
    shelf, ``"keyset"`` a ``cursor_field``. ``shape`` is what the resolver does to its
    queryset, and ``strategy=None`` installs no optimizer.
    """

    def without_c(books: djmodels.QuerySet[djmodels.Model]) -> djmodels.QuerySet[djmodels.Model]:
        return books.exclude(title="C")

    book_meta: dict[str, object] = {
        "connection": {"total_count": True},
        "filterset_class": _BookSidecarFilter,
        "orderset_class": _BookSidecarOrder,
        "relation_shapes": {"loans": "both", "genres": "both"},
    }
    if target == "keyset":
        book_meta["cursor_field"] = ("title", "id")
    _ = _make_type("LoanType", Loan, ("id", "note", "patron"))
    _ = _make_type("PatronType", Patron, ("id", "name"))
    _ = _make_type("GenreType", Genre, ("id", "name"))
    _ = _make_type(
        "BookType",
        Book,
        (
            "id",
            "title",
            "subtitle",
            "shelf",
            "loans",
            "genres",
        ),
        meta_extra=book_meta,
        namespace_extra=_hooked(without_c) if target == "hooked" else None,
    )
    shelf_type = _make_type(
        "ShelfType",
        Shelf,
        (
            "id",
            "code",
            "topic",
            "books",
        ),
        meta_extra={"relation_shapes": {"books": "both"}},
    )
    return _strict_list_schema(
        "shelves",
        shelf_type,
        strategy,
        strictness="off",
        shape=shape,
    )


#: Pages of a shelf's books read per parent row: the arguments, whatever is listed beside them.
_PER_PARENT_PAGES = {
    "ordered": "(orderBy: [{ title: DESC }])",
    "ordered-first": "(orderBy: [{ title: ASC }], first: 2)",
    "filtered": '(filter: { title: { exact: "a" } })',
    "filtered-and-ordered": '(filter: { not: { title: { exact: "b" } } }, orderBy: [{ title: ASC }])',
    "backward-after": '(last: 1, after: "YXJyYXljb25uZWN0aW9uOjA=")',
}
#: The list beside the page: columns and relations of the books the page does not select.
_BOOK_LISTS = {
    "columns": "books { title }",
    "loans": "books { title loans { id } }",
    "joined": "books { shelf { code } }",
    "own-pages": "books { genres { id } genresConnection(first: 1) { edges { node { id } } } }",
}
_LENT_NODE = "subtitle shelf { topic } loans { note patron { name } } genres { name }"


def _book_page(arguments: str, node: str = _LENT_NODE) -> str:
    page_info = "pageInfo { hasNextPage hasPreviousPage }"
    edges = f"edges {{ cursor node {{ {node} }} }}"
    return f"booksConnection{arguments} {{ totalCount {page_info} {edges} }}"


def _shelf_statements(schema: DjangoSchema, selection: str) -> tuple[GraphQLResponse, int]:
    """``shelves { selection }``'s answer and the statements it took."""
    with CaptureQueriesContext(db_connection) as captured:
        result = _exec(schema, f"{{ shelves {{ {selection} }} }}")
    return result, len(captured)


#: The page arguments each target reads per parent: a keyset cursor is not an offset one.
_LISTED_PAGES = [
    (target, page)
    for target in ("plain", "hooked", "keyset")
    for page in _PER_PARENT_PAGES
    if (target, page) != ("keyset", "backward-after")
]


@pytest.mark.django_db
@pytest.mark.usefixtures("lent_books_by_key")
@pytest.mark.parametrize("listed", list(_BOOK_LISTS))
@pytest.mark.parametrize(("target", "page"), _LISTED_PAGES)
def test_a_list_beside_a_page_read_per_parent_leaves_the_page_alone(
    target: str,
    page: str,
    listed: str,
) -> None:
    """The page answers as it does without the optimizer, and as it does with no list beside it.

    It starts from the relation's rows, not from the list's: the columns and the relations
    the list selects are not taken for the project's own ``prefetch_related``.
    """
    _seed_lent_books(range(3))
    selection = _book_page(_PER_PARENT_PAGES[page])
    both = f"{_BOOK_LISTS[listed]} {selection}"
    unplanned, _count = _shelf_statements(_lent_books_schema(strategy=None, target=target), both)
    registry.clear()
    schema = _lent_books_schema(target=target)

    alone, _count = _shelf_statements(schema, selection)
    beside, _count = _shelf_statements(schema, both)

    assert beside.data == unplanned.data
    pages = [
        [json_at(row, "booksConnection") for row in json_list(result.data, "shelves")]
        for result in (alone, beside)
    ]
    assert pages[0] == pages[1]


@pytest.mark.django_db
@pytest.mark.usefixtures("lent_books_by_key")
@pytest.mark.parametrize("shelves", [2, 6])
@pytest.mark.parametrize("target", ["plain", "hooked", "keyset"])
@pytest.mark.parametrize("listed", list(_BOOK_LISTS))
def test_a_list_beside_an_ordered_page_adds_only_its_own_statements(
    listed: str,
    target: str,
    shelves: int,
) -> None:
    """The two together cost what each costs alone, whatever the number of shelves."""
    _seed_lent_books(range(shelves))
    schema = _lent_books_schema(target=target)
    page = _book_page(_PER_PARENT_PAGES["ordered"])

    _listed, listed_alone = _shelf_statements(schema, _BOOK_LISTS[listed])
    _page, page_alone = _shelf_statements(schema, page)
    _both, together = _shelf_statements(schema, f"{_BOOK_LISTS[listed]} {page}")

    # The root's own statement is in both.
    assert together == listed_alone + page_alone - 1


@pytest.mark.django_db(transaction=True)
@pytest.mark.usefixtures("lent_books_by_key")
@pytest.mark.parametrize("page", list(_PER_PARENT_PAGES))
async def test_a_list_beside_a_page_read_per_parent_leaves_the_page_alone_async(page: str) -> None:
    """The asynchronous view serves the page too: nothing it selects is left to load per row."""
    await sync_to_async(_seed_lent_books)(range(3))
    query = f"{{ shelves {{ {_BOOK_LISTS['loans']} {_book_page(_PER_PARENT_PAGES[page])} }} }}"
    unplanned = await sync_to_async(_lent_books_schema)(strategy=None)
    expected = await sync_to_async(_exec)(unplanned, query)
    await sync_to_async(registry.clear)()

    planned = await sync_to_async(_lent_books_schema)()
    result = await _exec_async(planned, query)

    assert result.errors is None, result.errors
    assert result.data == expected.data


@pytest.mark.django_db
@pytest.mark.usefixtures("lent_books_by_key")
@pytest.mark.parametrize("target", ["plain", "hooked"])
@pytest.mark.parametrize("supplied", ["filtered", "reordered", "distinct"])
def test_a_consumer_prefetch_supplies_the_page_beside_its_list(supplied: str, target: str) -> None:
    """A ``Prefetch`` of the resolver's own is the source of both, whatever the list selects."""
    books: dict[str, djmodels.QuerySet[Book]] = {
        "filtered": Book.objects.exclude(title="b"),
        "reordered": Book.objects.order_by("-pk"),
        "distinct": Book.objects.filter(genres__name__in=["g1", "g2"]).distinct(),
    }

    def shape(shelves: djmodels.QuerySet[djmodels.Model]) -> djmodels.QuerySet[djmodels.Model]:
        return shelves.prefetch_related(Prefetch("books", books[supplied]))

    _seed_lent_books(range(3))
    selection = " ".join(
        [
            _BOOK_LISTS["loans"],
            _book_page(_PER_PARENT_PAGES["backward-after"]),
            f"named: {_book_page(_PER_PARENT_PAGES['ordered'])}",
        ],
    )
    unplanned = _lent_books_schema(strategy=None, target=target, shape=shape)
    expected, _count = _shelf_statements(unplanned, selection)
    registry.clear()

    planned = _lent_books_schema(target=target, shape=shape)
    result, _count = _shelf_statements(planned, selection)

    assert result.data == expected.data


def _all_loans(root: Patron, _info: object) -> djmodels.QuerySet[Loan]:
    return root.loans.all()


def _second_type_schema(*, declared: bool) -> DjangoSchema:
    """Patrons whose card leads back to them as a second type, which publishes a second loan type.

    ``declared`` gives that second patron type a ``loansConnection`` of its own.
    """
    primary, secondary = {"primary": True}, {"primary": False}
    fields = ("id", "note")
    _ = _make_type(
        "LoanType",
        Loan,
        fields,
        meta_extra=primary,
        namespace_extra=_hiding("-0"),
    )
    desk_loan = _make_type(
        "DeskLoanType",
        Loan,
        fields,
        meta_extra=secondary,
        namespace_extra=_hiding("-1"),
    )
    annotations: dict[str, object] = {"loans": list[desk_loan]}
    namespace: dict[str, object] = {"__annotations__": annotations}
    if declared:
        annotations["loans_connection"] = _connection_type_for(
            desk_loan.__django_strawberry_definition__,
        )
        namespace["loans_connection"] = DjangoConnectionField(desk_loan, resolver=_all_loans)
    desk_patron = _make_type(
        "DeskPatronType",
        Patron,
        ("id", "loans"),
        meta_extra=secondary,
        namespace_extra=namespace,
    )
    _ = _make_type(
        "CardType",
        MembershipCard,
        ("id", "patron"),
        namespace_extra={"__annotations__": {"patron": desk_patron}},
    )
    patron = _make_type("PatronType", Patron, ("id", "card", "loans"), meta_extra=primary)
    return _strict_list_schema("patrons", patron, "windowed")


_FIRST_NOTE = "loansConnection(first: 1) { edges { node { note } } }"
_FIRST_NOTE_TWICE = f"{{ patrons {{ {_FIRST_NOTE} card {{ patron {{ {_FIRST_NOTE} }} }} }} }}"


def _first_notes(own: list[str], back: list[str]) -> dict[str, object]:
    """One patron's answer to ``_FIRST_NOTE_TWICE``: its own page's notes and the way back's."""

    def page(notes: list[str]) -> dict[str, object]:
        return {"loansConnection": {"edges": [{"node": {"note": note}} for note in notes]}}

    return {**page(own), "card": {"patron": page(back)}}


@pytest.mark.django_db
def test_a_relation_published_as_a_second_type_gets_no_generated_connection() -> None:
    """Only the related model's registered type is served by a generated connection."""
    refused = _exec(_second_type_schema(declared=False), _FIRST_NOTE_TWICE, expect_errors=True)

    assert refused.data is None
    assert refused.errors == [
        {
            "message": "Cannot query field 'loansConnection' on type 'DeskPatronType'.",
            "locations": [
                {"line": 1, "column": _FIRST_NOTE_TWICE.rindex("loansConnection") + 1},
            ],
        },
    ]


@pytest.mark.django_db
def test_a_connection_declared_over_a_second_type_shares_no_page_with_the_first() -> None:
    """A connection a type declares over a second loan type reads that type's rows.

    The generated connection reads its own page under the same arguments on the same row.
    """
    _seed_patrons_with_cards()

    result = _exec(_second_type_schema(declared=True), _FIRST_NOTE_TWICE)

    assert result.data == {
        "patrons": [
            _first_notes([], []),
            _first_notes(["p1-1"], ["p1-0"]),
            _first_notes(["p2-1"], ["p2-0"]),
            _first_notes(["p3-1"], ["p3-0"]),
        ],
    }


@pytest.mark.django_db
def test_divergent_mixed_sidecar_serves_each_alias_correctly() -> None:
    """A sidecar alias resolves per-parent while its divergent sibling is windowed.

    ``a`` (filtered) takes the per-parent pipeline and narrows correctly; ``b``
    (plain page) is served from its per-key window - one alias's refusal must
    not corrupt the other's rows.
    """
    _seed_window_books(["apple", "banana", "avocado"])
    schema = _genres_filterable_book_schema(strictness="off")
    with CaptureQueriesContext(db_connection) as captured:
        result = _exec(
            schema,
            "{ objs { "
            'a: booksConnection(filter: { title: { exact: "banana" } }) '
            "{ edges { node { title } } } "
            "b: booksConnection(first: 5) { edges { node { title } } } "
            "} }",
        )
    assert result.errors is None, result.errors
    assert result.data is not None
    obj = json_at(result.data, "objs", 0)
    assert [json_at(e, "node", "title") for e in json_list(obj, "a", "edges")] == ["banana"]
    assert [json_at(e, "node", "title") for e in json_list(obj, "b", "edges")] == [
        "apple",
        "banana",
        "avocado",
    ]

    _assert_same_partitions(result.data)
    assert len(_table_selects(captured, "library_genre")) == 1
    child_sql = _table_selects(captured, "library_book")
    assert len(child_sql) == 3, child_sql
    assert sum("ROW_NUMBER() OVER" in sql.upper() for sql in child_sql) == 1, child_sql
    fallback_sql = [sql for sql in child_sql if "ROW_NUMBER() OVER" not in sql.upper()]
    assert len(fallback_sql) == 2
    assert all("banana" in sql for sql in fallback_sql), fallback_sql


@pytest.mark.django_db
def test_divergent_aliases_strictness_raise_planned_keys_silent() -> None:
    """Plain divergent aliases are PLANNED - strictness ``"raise"`` stays silent."""
    _seed_library_books(["a", "b", "c"])
    schema = _genres_list_schema(optimizer=True, strictness="raise")
    result = _exec(
        schema,
        "{ objs { "
        "a: booksConnection(first: 2) { edges { node { title } } } "
        "b: booksConnection(first: 5) { edges { node { title } } } "
        "} }",
    )
    assert result.errors is None, result.errors
    assert result.data is not None
    obj = json_at(result.data, "objs", 0)
    assert [json_at(e, "node", "title") for e in json_list(obj, "a", "edges")] == ["a", "b"]
    assert [json_at(e, "node", "title") for e in json_list(obj, "b", "edges")] == ["a", "b", "c"]


@pytest.mark.django_db
def test_distinct_target_fallback_reports_correct_total_count() -> None:
    """A ``.distinct()`` target falls back per-parent AND reports the right ``totalCount``.

    Earns the executed second clause of the walker's plan-shape pin
    ``test_distinct_child_queryset_left_unplanned_for_correct_total_count``: the
    ``genres__isnull=False`` join fans each multi-genre book into several rows, so
    a window ``Count(1) OVER`` would report the inflated pre-DISTINCT total; the
    per-parent fallback instead counts ``.distinct()`` and reports the true book
    count. Run with the optimizer ON so the DISTINCT guard is what routes the
    selection to the counting fallback.
    """
    branch = Branch.objects.create(name="central")
    shelf = Shelf.objects.create(code="A1", branch=branch)
    fiction = Genre.objects.create(name="fiction")
    scifi = Genre.objects.create(name="scifi")
    # fiction holds {a, b, c} = 3 distinct books; a and c are ALSO in scifi, so the
    # genres-join fans fiction's rows out to a(2) + b(1) + c(2) = 5 pre-DISTINCT.
    for title, extra in (("a", scifi), ("b", None), ("c", scifi)):
        book = Book.objects.create(title=title, shelf=shelf)
        book.genres.add(fiction)
        if extra is not None:
            book.genres.add(extra)

    schema = _genres_distinct_book_schema(optimizer=True)
    result = _exec(schema, "{ objs { name booksConnection { totalCount } } }")
    assert result.data is not None
    by_name = {
        json_at(g, "name"): json_at(g, "booksConnection", "totalCount")
        for g in json_list(result.data, "objs")
    }
    # True distinct count (3), NOT the inflated 5 a pre-DISTINCT Count(1) OVER reports.
    assert by_name == {"fiction": 3, "scifi": 2}


#: An anonymous caller's ``Book`` target scope that leaves ``booksConnection`` unwindowed.
_ANONYMOUS_UNWINDOWED_SCOPES: dict[
    str,
    Callable[[djmodels.QuerySet[Book]], djmodels.QuerySet[Book]],
] = {
    "distinct": lambda queryset: queryset.distinct(),
    "random": lambda queryset: queryset.order_by("?"),
    "unanchorable_keyset": lambda queryset: queryset.order_by(Lower("title")),
}


@pytest.mark.django_db
@pytest.mark.parametrize("anonymous_scope", sorted(_ANONYMOUS_UNWINDOWED_SCOPES))
def test_a_refusal_the_target_hook_decides_is_not_replayed_for_another_caller(
    anonymous_scope: str,
) -> None:
    """A nested connection one caller's hook leaves unwindowed is planned afresh for the next.

    The ``Book`` target's ``get_queryset`` returns the queryset unchanged for staff and, for an
    anonymous caller, ``.distinct()``s it, orders it randomly, or orders a keyset
    target by an expression no cursor can anchor, so the anonymous request resolves
    ``booksConnection`` per parent. That verdict reads the queryset the hook built for
    that request, so through ONE optimizer under ``strictness="raise"`` a staff request
    after the anonymous one windows the page in one books statement with no error,
    exactly as the staff request before it did.
    """
    create_users(1)
    staff = get_user_model().objects.get(username="staff_1")
    shelf = Shelf.objects.create(code="A1", branch=Branch.objects.create(name="central"))
    for name in ("fiction", "scifi"):
        genre = Genre.objects.create(name=name)
        for title in ("a", "b"):
            Book.objects.create(title=f"{name}-{title}", shelf=shelf).genres.add(genre)

    def scope_by_caller(
        _cls: type[DjangoType],
        queryset: djmodels.QuerySet[Book],
        info: object,
    ) -> djmodels.QuerySet[Book]:
        request = read_attr(read_attr(info, "context", None), "request", None)
        if read_attr(read_attr(request, "user", None), "is_staff", False):
            return queryset
        return _ANONYMOUS_UNWINDOWED_SCOPES[anonymous_scope](queryset)

    _make_type(
        "CallerScopedBookType",
        Book,
        ("id", "title"),
        meta_extra={"cursor_field": ("id",)} if anonymous_scope == "unanchorable_keyset" else {},
        namespace_extra={"get_queryset": classmethod(scope_by_caller)},
    )
    genre_type = _make_type("GenreType", Genre, ("id", "name", "books"))
    finalize_django_types()
    query_cls = strawberry.type(
        type(
            "Query",
            (),
            {
                "__annotations__": {"objs": list[genre_type]},
                "objs": DjangoListField(genre_type, resolver=_ordered_genres),
            },
        ),
    )
    optimizer = DjangoOptimizerExtension(strictness="raise")
    schema = DjangoSchema(
        error_policy={"enabled": False},
        query=query_cls,
        config=strawberry_config(),
        extensions=[lambda: optimizer],
    )
    query = "{ objs { name booksConnection(first: 5) { edges { node { title } } } } }"

    def post(*, as_staff: bool) -> GraphQLResponse:
        client = TestClient()
        with _MOUNT.serving(schema), ExitStack() as stack:
            if as_staff:
                stack.enter_context(client.login(staff))
            return client.query(
                query,
                assert_no_errors=False,
                url="/graphql-relation-connections/",
            )

    with _capture_relations():
        cold = post(as_staff=True)
    assert cold.errors is None, cold.errors
    anonymous = post(as_staff=False)
    assert anonymous.errors is not None
    with _capture_relations():
        warm = post(as_staff=True)
    assert warm.errors is None, warm.errors
    assert warm.data == cold.data


@pytest.mark.django_db
@pytest.mark.parametrize(
    (
        "arguments",
        "expected_titles",
        "has_next",
        "has_previous",
    ),
    [
        pytest.param("first: 2", ["a", "b"], True, False, id="first-page"),
        pytest.param(
            "first: 10",
            [
                "a",
                "b",
                "c",
                "d",
            ],
            False,
            False,
            id="overrun",
        ),
        pytest.param('first: 2, after: "{cursor}"', ["b", "c"], True, True, id="continuation"),
    ],
)
def test_fast_path_wire_parity_with_pipeline(
    arguments: str,
    expected_titles: list[str],
    *,
    has_next: bool,
    has_previous: bool,
) -> None:
    """Identical edges / cursors / pageInfo for the same data, optimizer on vs off.

    The core parity matrix: the fast path (optimizer installed, window consumed)
    and the per-parent pipeline (no optimizer) must produce byte-identical wire
    results across forward windows, overruns, and ``after:`` continuation (whose
    ``{cursor}`` is the first page's minted ``endCursor``).
    """
    _seed_window_books(
        [
            "a",
            "b",
            "c",
            "d",
        ],
    )
    schema = _genres_list_schema(optimizer=True)
    prior = _exec(schema, "{ objs { booksConnection(first: 1) { pageInfo { endCursor } } } }")
    cursor = json_at(prior.data, "objs", 0, "booksConnection", "pageInfo", "endCursor")
    selection = (
        f"booksConnection({arguments.format(cursor=cursor)}) {{ edges {{ cursor node {{ title }} }} "
        f"pageInfo {{ hasNextPage hasPreviousPage startCursor endCursor }} }}"
    )
    query = f"{{ objs {{ {selection} }} }}"

    # The seeded rows persist across both schema builds in one test transaction;
    # only the registry / connection-cache need clearing between the two
    # ``DjangoType`` declarations (re-seeding would collide on unique fields).
    with _capture_relations(windows=1):
        fast = _exec(schema, query)
    registry.clear()
    slow = _exec(_genres_list_schema(optimizer=False), query)
    assert fast.data == slow.data

    assert fast.data is not None
    conn = json_at(fast.data, "objs", 0, "booksConnection")
    assert [json_at(e, "node", "title") for e in json_list(conn, "edges")] == expected_titles
    assert json_at(conn, "pageInfo", "hasNextPage") is has_next
    assert json_at(conn, "pageInfo", "hasPreviousPage") is has_previous

    _assert_same_partitions(fast.data)


@pytest.mark.django_db
def test_fast_path_wire_parity_last_only() -> None:
    """Reversed (``last``-only) window maps to the SAME cursors and page flags.

    The planner keeps ``_dst_row_number`` forward (a separate
    ``_dst_row_number_reversed`` drives only the plan-time row filter), so the
    fast path's positional cursor (``_dst_row_number - 1``) and forward page-flag
    comparisons land on the pipeline's values for a ``last``-only page too.
    """
    _seed_window_books(
        [
            "a",
            "b",
            "c",
            "d",
            "e",
        ],
    )
    selection = (
        "booksConnection(last: 2) { edges { cursor node { title } } "
        "pageInfo { hasNextPage hasPreviousPage startCursor endCursor } }"
    )
    query = f"{{ objs {{ {selection} }} }}"

    with _capture_relations(windows=1):
        fast = _exec(_genres_list_schema(optimizer=True), query)
    assert fast.data is not None
    fast_conn = json_at(fast.data, "objs", 0, "booksConnection")
    assert [json_at(e, "node", "title") for e in json_list(fast_conn, "edges")] == ["d", "e"]
    assert json_at(fast_conn, "pageInfo", "hasPreviousPage") is True
    assert json_at(fast_conn, "pageInfo", "hasNextPage") is False

    registry.clear()
    slow = _exec(_genres_list_schema(optimizer=False), query)
    assert fast.data == slow.data

    _assert_same_partitions(fast.data)


@pytest.mark.django_db
def test_windowed_last_page_reverses_a_bare_expression_ordering() -> None:
    """A ``last: N`` window under an EXPRESSION ordering serves the partition's TAIL.

    ``_dst_row_number_reversed`` counts back in the forward order, so a term with no
    ``descending`` slot (here ``Lower("title")``) needs no reversal of its own.
    Seeded in the inverse of title order so pk order and ``Lower(title)`` order
    disagree - otherwise the pk tiebreaker alone would mask a window that dropped
    the term.

    Pinned as an optimizer-on/off wire comparison AND a query-count assertion:
    without the count the test could pass by silently falling back to the
    per-parent pipeline instead of proving the WINDOW reverses correctly.
    """
    _seed_window_books(
        [
            "e",
            "d",
            "c",
            "b",
            "a",
        ],
    )
    selection = (
        "booksConnection(last: 2) { edges { cursor node { title } } "
        "pageInfo { hasNextPage hasPreviousPage } }"
    )
    query = f"{{ objs {{ {selection} }} }}"

    with _capture_relations():  # parents + ONE windowed prefetch.
        fast = _exec(_genres_expression_ordered_schema(optimizer=True), query)
    assert fast.data is not None
    fast_conn = json_at(fast.data, "objs", 0, "booksConnection")
    assert [json_at(e, "node", "title") for e in json_list(fast_conn, "edges")] == ["d", "e"]
    assert json_at(fast_conn, "pageInfo", "hasPreviousPage") is True
    assert json_at(fast_conn, "pageInfo", "hasNextPage") is False

    registry.clear()
    slow = _exec(_genres_expression_ordered_schema(optimizer=False), query)
    assert fast.data == slow.data

    _assert_same_partitions(fast.data)


@pytest.mark.django_db
def test_nested_window_count_observers_follow_a_non_camel_case_schema() -> None:
    """``auto_camel_case=False`` renames the count observers; the planner must follow.

    The observers are matched by the Python name each field was published from
    (``optimizer/selections.py::selection_python_name``). Matching camelCase
    wire literals made BOTH report absent on such a schema, so the window
    carried neither the partition count nor the n+1 probe: ``has_next_page``
    resolved ``False`` on a page that had one, and ``total_count`` raised
    ``AttributeError`` for an attribute ``resolve_connection`` never set.

    Asserted against the identical query on the default-converter schema so the
    two vocabularies are proven to agree, and with a query count so a silent
    per-parent fallback cannot green it.
    """
    _seed_window_books(
        [
            "a",
            "b",
            "c",
            "d",
            "e",
        ],
    )
    snake = (
        "books_connection(first: 2) { total_count "
        "page_info { has_next_page has_previous_page } edges { node { title } } }"
    )
    with _capture_relations():  # parents + ONE windowed prefetch.
        result = _exec(
            _genres_expression_ordered_schema(optimizer=True, auto_camel_case=False),
            f"{{ objs {{ {snake} }} }}",
        )
    assert result.data is not None
    conn = json_at(result.data, "objs", 0, "books_connection")
    assert json_at(conn, "total_count") == 5
    assert json_at(conn, "page_info", "has_next_page") is True
    assert json_at(conn, "page_info", "has_previous_page") is False
    assert [json_at(e, "node", "title") for e in json_list(conn, "edges")] == ["a", "b"]

    registry.clear()
    camel = (
        "booksConnection(first: 2) { totalCount "
        "pageInfo { hasNextPage hasPreviousPage } edges { node { title } } }"
    )
    default = _exec(
        _genres_expression_ordered_schema(optimizer=True, auto_camel_case=True),
        f"{{ objs {{ {camel} }} }}",
    )
    assert default.data is not None
    default_conn = json_at(default.data, "objs", 0, "booksConnection")
    assert json_at(default_conn, "totalCount") == json_at(conn, "total_count")
    assert json_at(default_conn, "pageInfo", "hasNextPage") == json_at(
        conn,
        "page_info",
        "has_next_page",
    )
    assert [json_at(e, "node", "title") for e in json_list(default_conn, "edges")] == ["a", "b"]

    _assert_same_partitions(result.data)

    assert default.data == {
        "objs": [
            {
                "booksConnection": {
                    "totalCount": 5,
                    "edges": [{"node": {"title": title}} for title in ("a", "b")],
                    "pageInfo": {"hasNextPage": True, "hasPreviousPage": False},
                },
            },
        ]
        * 2,
    }


@pytest.mark.django_db(transaction=True)
def test_fast_path_non_pk_ordering_applies_explicit_deterministic_order_by() -> None:
    """A non-pk-ordered child: the windowed prefetch's outer ORDER BY carries the pk tiebreaker.

    The pk-ordered parity tests order ``Book`` by pk, where DB-natural (rowid) order
    coincides with the window order and cannot expose a missing
    ``queryset.order_by``. Even here, where the child orders by a non-pk
    ``Meta.ordering`` (``title``), SQLite's window sort emits rows in title order
    and Django propagates ``Meta.ordering`` to the outer query on its own - so a
    wire comparison cannot catch a missing order on SQLite. What this row uniquely pins is
    the **deterministic order** applied to the queryset: the outer ORDER BY gains
    the pk tiebreaker (``ORDER BY <title>, <pk>``) instead of the single
    ``Meta.ordering`` column, which is what keeps fast-path cursors stable across
    rows that tie on ``title``. This asserts that two-column outer order directly
    on the prefetch SQL (the deterministic-order regression) and pins
    optimizer-on vs optimizer-off wire parity for the distinct-title case.

    ``OConnTag`` / ``OConnPost`` stay test-local models: the example child with a
    non-pk ``Meta.ordering`` (kanban ``Decision``) reads the same outer
    ``ORDER BY <order column>, pk`` live in
    ``examples/fakeshop/test_query/test_kanban_api.py``, and the clause only this
    row carries is the optimizer-off parity, which needs a second schema built
    without ``DjangoOptimizerExtension`` over one declared child type. The pair is a
    legal consumer shape is mounted over HTTP to compare the two strategies
    under the same non-pk order and exact page contract.
    """

    class OConnTag(djmodels.Model):
        name: "djmodels.TextField[str, str]" = djmodels.TextField()

        class Meta:
            app_label = "products"
            managed = False
            ordering = ["id"]

        @override
        def __str__(self) -> str:
            return self.name

    class OConnPost(djmodels.Model):
        title: "djmodels.TextField[str, str]" = djmodels.TextField()
        tag: "djmodels.ForeignKey[OConnTag, OConnTag]" = djmodels.ForeignKey(
            OConnTag,
            related_name="posts",
            on_delete=djmodels.CASCADE,
        )

        class Meta:
            app_label = "products"
            managed = False
            ordering = ["title"]

        @override
        def __str__(self) -> str:
            return self.title

    with db_connection.schema_editor() as schema_editor:
        schema_editor.create_model(OConnTag)
        schema_editor.create_model(OConnPost)
    try:
        tag = OConnTag.objects.create(name="t")
        for title in (
            "d",
            "a",
            "c",
            "b",
        ):  # pk order (d,a,c,b) != title order (a,b,c,d)
            OConnPost.objects.create(title=title, tag=tag)
        # A SECOND parent keeps the prefetch multi-parent so the windowed body
        # runs: the single-parent degenerate fast path
        # (optimizer/single_parent_fetch.py) would otherwise serve a plain
        # filtered LIMIT (no ROW_NUMBER) for a lone parent, which this test
        # cannot inspect for the outer ORDER BY tiebreaker. The fast path applies
        # the SAME deterministic order; here we pin the windowed path explicitly.
        other = OConnTag.objects.create(name="u")
        for title in ("z", "y"):
            OConnPost.objects.create(title=title, tag=other)

        query = (
            "{ objs { name postsConnection(first: 2) { edges { cursor node { title } } "
            "pageInfo { startCursor endCursor } } } }"
        )

        def _build(*, optimizer: bool) -> strawberry.Schema:
            declare_django_type(
                "OConnPostType",
                {
                    "Meta": type(
                        "Meta",
                        (),
                        {
                            "model": OConnPost,
                            "fields": ("id", "title"),
                            "interfaces": (relay.Node,),
                        },
                    ),
                },
            )
            tag_type = _make_type("OConnTagType", OConnTag, ("id", "name", "posts"))
            finalize_django_types()
            query_cls = strawberry.type(
                type(
                    "Query",
                    (),
                    {
                        "__annotations__": {"objs": list[tag_type]},
                        "objs": DjangoListField(tag_type),
                    },
                ),
            )
            extensions = []
            if optimizer:
                optimizer_ext = DjangoOptimizerExtension()
                extensions = [lambda: optimizer_ext]
            return DjangoSchema(
                error_policy={"enabled": False},
                query=query_cls,
                config=strawberry_config(),
                extensions=extensions,
            )

        with CaptureQueriesContext(db_connection) as ctx:
            fast = _exec(_build(optimizer=True), query)
        window_sql = next(
            q["sql"] for q in ctx.captured_queries if "ROW_NUMBER" in q["sql"].upper()
        )
        # The outer query (after the row-number filter) must order by the FULL
        # deterministic tuple - title AND the pk tiebreaker. Without the explicit
        # `queryset.order_by`, Django still propagates the single Meta.ordering
        # column. Resolve the selected aliases back to the model's own ``title`` and
        # ``id`` columns, then require title followed by the primary key rather than
        # any two terms.
        tail = window_sql.upper().split('"_DST_ROW_NUMBER" <=')[-1]
        assert "ORDER BY" in tail, window_sql
        outer_order = tail.split("ORDER BY", 1)[-1]
        table = db_connection.ops.quote_name(OConnPost._meta.db_table)
        matches = [
            re.search(
                re.escape(f"{table}.{db_connection.ops.quote_name(column)} AS ") + r'"([^"]+)"',
                window_sql,
            )
            for column in ("title", "id")
        ]
        aliases = [
            db_connection.ops.quote_name(match[1]).upper()
            for match in matches
            if match is not None
        ]
        assert len(aliases) == 2, window_sql
        assert outer_order.strip() == f"{aliases[0]} ASC, {aliases[1]} ASC", window_sql

        registry.clear()
        slow = _exec(_build(optimizer=False), query)
        assert fast.data == slow.data
        assert fast.data is not None
        titles = [
            json_at(e, "node", "title")
            for e in json_list(fast.data, "objs", 0, "postsConnection", "edges")
        ]
        assert titles == ["a", "b"]
        assert [json_at(g, "name") for g in json_list(fast.data, "objs")] == ["t", "u"]
        assert [
            json_at(e, "node", "title")
            for e in json_list(
                fast.data,
                "objs",
                1,
                "postsConnection",
                "edges",
            )
        ] == ["y", "z"]
    finally:
        with db_connection.schema_editor() as schema_editor:
            schema_editor.delete_model(OConnPost)
            schema_editor.delete_model(OConnTag)


@pytest.mark.django_db
def test_fast_path_cursor_round_trips_to_fallback_after() -> None:
    """A fast-path ``endCursor`` fed to ``after:`` on an optimizer-less execution continues.

    The cursor-parity invariant's observable proof (spec-033 Decision 4): the
    fast path's positional offset cursors are format-compatible with the
    pipeline's, so a page-1 ``endCursor`` captured under the optimizer drives a
    correct page-2 ``after:`` with the optimizer absent.
    """
    _seed_window_books(
        [
            "a",
            "b",
            "c",
            "d",
        ],
    )
    with _capture_relations():
        fast = _exec(
            _genres_list_schema(optimizer=True),
            "{ objs { booksConnection(first: 2) { pageInfo { endCursor } } } }",
        )
    assert fast.data is not None
    end_cursor = json_at(fast.data, "objs", 0, "booksConnection", "pageInfo", "endCursor")

    registry.clear()
    page_two = _exec(
        _genres_list_schema(optimizer=False),
        f'{{ objs {{ booksConnection(first: 2, after: "{end_cursor}") '
        f"{{ edges {{ node {{ title }} }} }} }} }}",
    )
    assert page_two.data is not None
    titles = [
        json_at(e, "node", "title")
        for e in json_list(page_two.data, "objs", 0, "booksConnection", "edges")
    ]
    assert titles == ["c", "d"]

    _assert_same_partitions(fast.data)
    _assert_same_partitions(page_two.data)


@pytest.mark.django_db
def test_fast_path_fires_for_reverse_fk_without_related_name() -> None:
    """The fast path fires for a reverse FK without ``related_name``.

    spec-033 Decision 5: the resolver receives the relation FIELD NAME
    (``repairticket``), not the accessor (``repairticket_set``), so its resolver
    key finds the window the walker published under the field name. The fixed query
    count (parent + one window) proves the fast path fired rather than silently
    falling back because the key missed.
    The shipped ``VenueType`` publishes no ``repairticketConnection``, so the
    window is planned here over test-local types on ``Venue`` / ``RepairTicket``.
    """
    repairticket_rel = Venue._meta.get_field("repairticket")
    assert isinstance(repairticket_rel, ForeignObjectRel)
    assert repairticket_rel.get_accessor_name() == "repairticket_set"

    declare_django_type(
        "RepairTicketNode",
        {
            "Meta": type(
                "Meta",
                (),
                {
                    "model": RepairTicket,
                    "fields": ("id", "code"),
                    "interfaces": (relay.Node,),
                },
            ),
        },
    )
    venue_type = _make_type("VenueNode", Venue, ("id", "name", "repairticket"))
    finalize_django_types()

    def ordered_venues(
        _root: object,
        _info: strawberry.Info[object, object],
    ) -> djmodels.QuerySet[Venue]:
        return Venue.objects.order_by("pk")

    query_cls = strawberry.type(
        type(
            "Query",
            (),
            {
                "__annotations__": {"objs": list[venue_type]},
                "objs": DjangoListField(venue_type, resolver=ordered_venues),
            },
        ),
    )
    optimizer = DjangoOptimizerExtension()
    schema = DjangoSchema(
        error_policy={"enabled": False},
        query=query_cls,
        config=strawberry_config(),
        extensions=[lambda: optimizer],
    )
    for vi in range(3):
        venue = Venue.objects.create(name=f"v{vi}")
        for ti in range(3):
            RepairTicket.objects.create(code=f"v{vi}-t{ti}", venue=venue)

    with _capture_relations(parent_table="library_venue", child_table="library_repairticket"):
        result = _exec(
            schema,
            "{ objs { name repairticketConnection(first: 2) { edges { node { code } } } } }",
        )
    assert result.data is not None
    assert result.data == {
        "objs": [
            {
                "name": f"v{i}",
                "repairticketConnection": {
                    "edges": [{"node": {"code": f"v{i}-t{j}"}} for j in range(2)],
                },
            }
            for i in range(3)
        ],
    }


@pytest.mark.django_db(transaction=True)
def test_fast_path_fires_for_a_relation_named_with_a_leading_underscore() -> None:
    """A relation whose name starts with ``_`` windows under a ``to_attr`` free of ``__``.

    Django accepts a leading underscore in a reverse query name, and the shared
    ``_dst_<field>_connection`` grammar escapes it to ``$``: ``_dst_`` meeting the
    underscore would spell ``__``, which Django's prefetch splits as a lookup path
    and fails on for the whole parent list. The shared window and the per-alias
    windows of divergent aliases each run one ``ROW_NUMBER`` query and serve the
    exact pages. ``UConnTag`` / ``UConnPost`` stay test-local: no fakeshop relation
    name starts with an underscore.
    """

    class UConnTag(djmodels.Model):
        name: "djmodels.TextField[str, str]" = djmodels.TextField()

        class Meta:
            app_label = "products"
            managed = False

        @override
        def __str__(self) -> str:
            return self.name

    class UConnPost(djmodels.Model):
        title: "djmodels.TextField[str, str]" = djmodels.TextField()
        tag: "djmodels.ForeignKey[UConnTag, UConnTag]" = djmodels.ForeignKey(
            UConnTag,
            related_name="_posts",
            on_delete=djmodels.CASCADE,
        )

        class Meta:
            app_label = "products"
            managed = False
            ordering = ["id"]

        @override
        def __str__(self) -> str:
            return self.title

    with db_connection.schema_editor() as schema_editor:
        schema_editor.create_model(UConnTag)
        schema_editor.create_model(UConnPost)
    try:
        for tag_index in range(3):
            tag = UConnTag.objects.create(name=f"t{tag_index}")
            for post_index in range(3):
                UConnPost.objects.create(title=f"t{tag_index}-p{post_index}", tag=tag)
        declare_django_type(
            "UConnPostType",
            {
                "Meta": type(
                    "Meta",
                    (),
                    {"model": UConnPost, "fields": ("id", "title"), "interfaces": (relay.Node,)},
                ),
            },
        )
        tag_type = _make_type("UConnTagType", UConnTag, ("id", "name", "_posts"))
        finalize_django_types()

        def ordered_tags(
            _root: object,
            _info: strawberry.Info[object, object],
        ) -> djmodels.QuerySet[UConnTag]:
            return UConnTag.objects.order_by("pk")

        query_cls = strawberry.type(
            type(
                "Query",
                (),
                {
                    "__annotations__": {"objs": list[tag_type]},
                    "objs": DjangoListField(tag_type, resolver=ordered_tags),
                },
            ),
        )
        optimizer = DjangoOptimizerExtension()
        schema = DjangoSchema(
            error_policy={"enabled": False},
            query=query_cls,
            config=strawberry_config(),
            extensions=[lambda: optimizer],
        )
        parent_table = UConnTag._meta.db_table
        child_table = UConnPost._meta.db_table

        with _capture_relations(parent_table=parent_table, child_table=child_table):
            shared = _exec(
                schema,
                "{ objs { name PostsConnection(first: 2) { edges { node { title } } } } }",
            )
        assert shared.data == {
            "objs": [
                {
                    "name": f"t{i}",
                    "PostsConnection": {
                        "edges": [{"node": {"title": f"t{i}-p{j}"}} for j in range(2)],
                    },
                }
                for i in range(3)
            ],
        }

        with _capture_relations(
            parent_table=parent_table,
            child_table=child_table,
            windows=2,
        ):
            aliased = _exec(
                schema,
                "{ objs { a: PostsConnection(first: 1) { edges { node { title } } } "
                "b: PostsConnection(first: 3) { edges { node { title } } } } }",
            )
        assert aliased.data == {
            "objs": [
                {
                    "a": {"edges": [{"node": {"title": f"t{i}-p0"}}]},
                    "b": {"edges": [{"node": {"title": f"t{i}-p{j}"}} for j in range(3)]},
                }
                for i in range(3)
            ],
        }
    finally:
        with db_connection.schema_editor() as schema_editor:
            schema_editor.delete_model(UConnPost)
            schema_editor.delete_model(UConnTag)


@pytest.mark.django_db
def test_fast_path_total_count_from_annotation_no_query() -> None:
    """A fast-path ``totalCount`` reads ``_dst_total_count`` - zero extra COUNT queries."""
    _seed_window_books(
        [
            "a",
            "b",
            "c",
            "d",
            "e",
        ],
    )
    schema = _genres_list_schema(optimizer=True, book_total_count=True)
    with _capture_relations():  # parent + window only; no per-relation COUNT
        result = _exec(
            schema,
            "{ objs { booksConnection(first: 2) { totalCount edges { node { title } } } } }",
        )
    assert result.data is not None
    assert result.data["objs"][0]["booksConnection"]["totalCount"] == 5

    _assert_same_partitions(result.data)

    assert result.data == {
        "objs": [
            {
                "booksConnection": {
                    "totalCount": 5,
                    "edges": [{"node": {"title": "a"}}, {"node": {"title": "b"}}],
                },
            },
        ]
        * 2,
    }


_COUNT_FRAGMENT = "fragment Count on BookTypeConnection { totalCount }"


@pytest.mark.django_db
@pytest.mark.parametrize(
    (
        "operation",
        "page",
        "fragments",
        "counted",
    ),
    [
        pytest.param("query", "totalCount", "", {"totalCount": 3}, id="direct"),
        pytest.param("query", "n: totalCount", "", {"n": 3}, id="aliased"),
        pytest.param(
            "query",
            "... on BookTypeConnection { totalCount }",
            "",
            {"totalCount": 3},
            id="inline-fragment",
        ),
        pytest.param("query", "...Count", _COUNT_FRAGMENT, {"totalCount": 3}, id="spread"),
        pytest.param(
            "query",
            "...Outer ...Count",
            f"fragment Outer on BookTypeConnection {{ ...Count }} {_COUNT_FRAGMENT}",
            {"totalCount": 3},
            id="spread-twice",
        ),
        pytest.param(
            "query($on: Boolean = true)",
            "totalCount @include(if: $on)",
            "",
            {"totalCount": 3},
            id="included",
        ),
        pytest.param(
            "query($on: Boolean = true)",
            "totalCount @skip(if: $on)",
            "",
            {},
            id="skipped",
        ),
        pytest.param(
            "query($on: Boolean = false)",
            "...Count @include(if: $on)",
            _COUNT_FRAGMENT,
            {},
            id="spread-left-out",
        ),
    ],
)
def test_the_plan_and_the_page_agree_on_a_selected_total_count(
    operation: str,
    page: str,
    fragments: str,
    counted: dict[str, int],
) -> None:
    """The page asks for ``totalCount`` where the query selects it, and its window was counted.

    The plan reads the merged converted selection and the page its own field nodes. A page
    that asks where the plan did not count refuses the window, and ``strictness="raise"``
    reports the per-parent query that follows. A page that does not ask for a selected
    count has none to answer with, and the field errors. A count the page does not ask
    for would show only in the SQL, which this test does not read.
    """
    _seed_window_books(["a", "b", "c"])
    schema = _genres_list_schema(optimizer=True, book_total_count=True, strictness="raise")
    connection_document = f"booksConnection(first: 2) {{ {page} edges {{ node {{ title }} }} }}"
    with _capture_relations():
        result = _exec(schema, f"{operation} {{ objs {{ {connection_document} }} }} {fragments}")
    assert result.data is not None
    edges = [{"node": {"title": "a"}}, {"node": {"title": "b"}}]
    assert result.data["objs"] == [{"booksConnection": {**counted, "edges": edges}}] * 2


@pytest.mark.django_db
def test_fast_path_has_next_page_without_edges_on_window() -> None:
    """``hasNextPage`` is correct on the WINDOW path even when ``edges`` is unrequested.

    The Relay invariant spec-032 Decision 9 pins (``hasNextPage`` is correct
    on a ``pageInfo``-only query that does not request ``edges``) asserted on
    the exact path spec-033 introduces - the others assert it only on
    the root field and the optimizer-less per-parent fallback. A nested
    ``booksConnection { pageInfo { hasNextPage } }`` with no ``edges`` is
    recognized by field name, window-planned as a scalar-only projection, and
    serves ``hasNextPage`` from the extra-row probe, without a count aggregate.
    It is correct WITHOUT ``edges`` AND WITHOUT the ``totalCount`` opt-in
    (``book_total_count=False`` here), and it costs one batched window query (no
    per-parent fallback, no per-relation COUNT).
    """
    _seed_window_books(
        [
            "a",
            "b",
            "c",
            "d",
            "e",
        ],
    )
    schema = _genres_list_schema(optimizer=True)  # NO totalCount opt-in
    with _capture_relations() as captured:  # parent + window only; no edges, no fallback
        result = _exec(
            schema,
            "{ objs { booksConnection(first: 2) { pageInfo { hasNextPage } } } }",
        )
    # 5 books, first: 2 -> a further page exists.
    assert result.data is not None
    assert result.data["objs"][0]["booksConnection"]["pageInfo"]["hasNextPage"] is True

    _assert_same_partitions(result.data)

    assert all("COUNT(" not in sql.upper() for sql in _table_selects(captured, "library_book"))


@pytest.mark.django_db
def test_fast_path_has_no_next_page_at_boundary_without_edges_on_window() -> None:
    """The boundary twin: ``first >= total`` -> ``hasNextPage`` False on the window path.

    Pins that the scalar-only window's ``hasNextPage`` is not hard-wired True: 5
    books with ``first: 5`` exhausts the window, so ``hasNextPage`` is False -
    still served from the annotation with no ``edges`` selected.
    """
    _seed_window_books(
        [
            "a",
            "b",
            "c",
            "d",
            "e",
        ],
    )
    schema = _genres_list_schema(optimizer=True)
    with _capture_relations():
        result = _exec(
            schema,
            "{ objs { booksConnection(first: 5) { pageInfo { hasNextPage } } } }",
        )
    assert result.data is not None
    assert result.data["objs"][0]["booksConnection"]["pageInfo"]["hasNextPage"] is False

    _assert_same_partitions(result.data)


@pytest.mark.django_db
def test_fast_path_total_count_without_edges_on_window() -> None:
    """``totalCount`` alone reads ``_dst_total_count`` on a window ordered by an alias.

    The totalCount-only sibling of the pageInfo-only pin: a nested
    ``booksConnection { totalCount }`` with no ``edges`` is the scalar-only window
    projection, served from the annotation in a single batched window query - the
    ordering alias is an SQL expression and does not need a model column in the projection.
    """
    _seed_window_books(
        [
            "a",
            "b",
            "c",
            "d",
            "e",
        ],
    )
    schema = _genres_expression_ordered_schema(order_by_alias=True)
    with _capture_relations(windows=1) as captured:
        result = _exec(
            schema,
            "{ objs { booksConnection(first: 2) { totalCount } } }",
        )
    assert result.data is not None
    assert result.data["objs"][0]["booksConnection"]["totalCount"] == 5
    assert any("LOWER(" in sql.upper() for sql in _table_selects(captured, "library_book"))

    _assert_same_partitions(result.data)


@pytest.mark.django_db
@pytest.mark.parametrize("overshot", [False, True], ids=["zero-bound", "overshot-cursor"])
def test_fast_path_ambiguous_empty_served_from_marker_row(
    *,
    overshot: bool,
) -> None:
    """``first: 0`` (``limit == 0``) and overshot ``after:`` (``offset > 0``) serve from markers.

    The marker-row disambiguation (spec-033 Decision 5):
    an empty window alone is ambiguous for these shapes, so the window keeps
    each partition's row 1, and the empty page
    is served with the TRUE ``totalCount`` / ``pageInfo`` - byte-identical to
    the pipeline - in the fixed two-query cost with NO per-parent fallback.
    """
    _seed_window_books(["a", "b", "c"])
    # Offset 99 deliberately lies beyond all rows and has no real prior page.
    cursor = relay.to_base64(relay.Edge.CURSOR_PREFIX, 99)
    args = f'first: 2, after: "{cursor}"' if overshot else "first: 0"
    selection = (
        f"booksConnection({args}) {{ edges {{ node {{ title }} }} totalCount "
        f"pageInfo {{ hasNextPage hasPreviousPage }} }}"
    )
    query = f"{{ objs {{ {selection} }} }}"

    with _capture_relations():  # parent + window; the fallback never fires.
        fast = _exec(_genres_list_schema(optimizer=True, book_total_count=True), query)
    registry.clear()
    slow = _exec(_genres_list_schema(optimizer=False, book_total_count=True), query)
    assert fast.data == slow.data
    # The marker carries the true totalCount (3), never a spurious 0 from
    # inferring "the window is empty so the parent is empty".
    assert fast.data is not None
    assert fast.data["objs"][0]["booksConnection"]["totalCount"] == 3

    _assert_same_partitions(fast.data)

    assert fast.data == {
        "objs": [
            {
                "booksConnection": {
                    "edges": [],
                    "totalCount": 3,
                    "pageInfo": {"hasNextPage": not overshot, "hasPreviousPage": overshot},
                },
            },
        ]
        * 2,
    }


@pytest.mark.django_db(transaction=True)
async def test_async_fast_path_last_zero_serves_the_first_zero_page(
    record_compiled_sql: RecordCompiledSql,
) -> None:
    """``last: 0`` under ASYNC execution is the ``first: 0`` page served from the window.

    Driven by the async HTTP view: empty ``edges``, the true
    ``totalCount`` and ``first: 0``'s ``pageInfo`` (a next page exists), the
    same payload ``first: 0`` returns on the same schema.
    """
    await sync_to_async(_seed_window_books)(["a", "b", "c"])
    schema = await sync_to_async(_genres_list_schema)(optimizer=True, book_total_count=True)
    page = (
        "{ edges { node { title } } totalCount "
        "pageInfo { hasNextPage hasPreviousPage startCursor endCursor } }"
    )
    parents = record_compiled_sql('FROM "library_genre"')
    children = record_compiled_sql('FROM "library_book"')
    last_zero = await _exec_async(schema, f"{{ objs {{ booksConnection(last: 0) {page} }} }}")
    first_zero = await _exec_async(schema, f"{{ objs {{ booksConnection(first: 0) {page} }} }}")
    assert last_zero.errors is None, last_zero.errors
    assert first_zero.errors is None, first_zero.errors
    assert last_zero.data is not None
    assert last_zero.data["objs"][0]["booksConnection"] == {
        "edges": [],
        "totalCount": 3,
        "pageInfo": {
            "hasNextPage": True,
            "hasPreviousPage": False,
            "startCursor": None,
            "endCursor": None,
        },
    }
    assert last_zero.data == first_zero.data

    _assert_same_partitions(last_zero.data)

    assert len(parents) == 2, parents
    assert len(children) == 2, children
    assert all("ROW_NUMBER() OVER" in sql.upper() for sql in children), children


@pytest.mark.django_db
def test_fast_path_last_zero_serves_the_first_zero_page() -> None:
    """``last: 0`` is the planned ``first: 0`` window, optimizer on and off alike.

    The walker plans the ``first: 0`` window for it, so the page is served from
    the marker row in the fixed two-query cost, and the payload is the one
    ``first: 0`` returns and the one the optimizer-off pipeline returns.
    """
    _seed_window_books(["a", "b", "c"])
    page = (
        "{ edges { node { title } } totalCount "
        "pageInfo { hasNextPage hasPreviousPage startCursor endCursor } }"
    )
    query = f"{{ objs {{ booksConnection(last: 0) {page} }} }}"

    schema = _genres_list_schema(optimizer=True, book_total_count=True)
    with CaptureQueriesContext(db_connection) as captured:
        fast = _exec(schema, query)
    assert len(_table_selects(captured, "library_genre")) == 1
    child_sql = _table_selects(captured, "library_book")
    assert len(child_sql) == 1
    assert "_dst_row_number" in child_sql[0]
    assert fast.data == _exec(schema, f"{{ objs {{ booksConnection(first: 0) {page} }} }}").data
    registry.clear()
    slow = _exec(_genres_list_schema(optimizer=False, book_total_count=True), query)
    assert fast.data == slow.data
    assert fast.data is not None
    assert fast.data["objs"][0]["booksConnection"]["edges"] == []
    assert fast.data["objs"][0]["booksConnection"]["pageInfo"]["hasNextPage"] is True

    _assert_same_partitions(fast.data)

    assert fast.data == {
        "objs": [
            {
                "booksConnection": {
                    "edges": [],
                    "totalCount": 3,
                    "pageInfo": {
                        "hasNextPage": True,
                        "hasPreviousPage": False,
                        "startCursor": None,
                        "endCursor": None,
                    },
                },
            },
        ]
        * 2,
    }


@pytest.mark.django_db
def test_fast_path_genuinely_empty_parent_serves_zero() -> None:
    """A parent with no related rows is fast-pathed: totalCount 0, no fallback query.

    Empty window with ``offset == 0`` and a positive bound proves the parent
    genuinely has none, so the fast path serves ``totalCount = 0`` / no cursors /
    both flags ``False`` without a per-parent fallback query.
    """
    branch = Branch.objects.create(name="central")
    Shelf.objects.create(code="A1", branch=branch)
    Genre.objects.create(name="empty")
    Genre.objects.create(name="also-empty")
    schema = _genres_list_schema(optimizer=True, book_total_count=True)
    with _capture_relations():  # parent + the (empty) window; no fallback
        result = _exec(
            schema,
            "{ objs { booksConnection(first: 2) { totalCount edges { node { title } } "
            "pageInfo { hasNextPage hasPreviousPage } } } }",
        )
    assert result.data is not None
    conn = json_at(result.data, "objs", 0, "booksConnection")
    assert json_at(conn, "edges") == []
    assert json_at(conn, "totalCount") == 0
    assert json_at(conn, "pageInfo") == {"hasNextPage": False, "hasPreviousPage": False}

    _assert_same_partitions(result.data)


@pytest.mark.django_db
@pytest.mark.parametrize("overshot", [False, True], ids=["zero-bound", "overshot-cursor"])
def test_fast_path_zero_children_parent_serves_under_ambiguous_shapes(
    *,
    overshot: bool,
) -> None:
    """A zero-children parent is served (not fallen back) under the marker shapes.

    The marker contract's serve side (spec-033 Decision 5): with markers
    planned, an EMPTY window under
    ``first: 0`` / overshot ``after:`` PROVES the parent has no children
    (a parent with children would have kept its row 1), so the fast path
    serves ``totalCount 0`` in the fixed two-query cost. Byte parity with the
    pipeline pins the flag arithmetic - notably ``hasPreviousPage`` is True
    for the overshot ``after:`` even with zero children, because upstream
    ``ListConnection`` computes ``start > 0`` before looking at the data.
    """
    branch = Branch.objects.create(name="central")
    Shelf.objects.create(code="A1", branch=branch)
    Genre.objects.create(name="empty")
    Genre.objects.create(name="also-empty")
    # Offset 99 deliberately lies beyond all rows and has no real prior page.
    cursor = relay.to_base64(relay.Edge.CURSOR_PREFIX, 99)
    args = f'first: 2, after: "{cursor}"' if overshot else "first: 0"
    selection = (
        f"booksConnection({args}) {{ totalCount edges {{ node {{ title }} }} "
        f"pageInfo {{ hasNextPage hasPreviousPage }} }}"
    )
    query = f"{{ objs {{ {selection} }} }}"
    with _capture_relations():  # parent + the (empty) window; no fallback
        fast = _exec(_genres_list_schema(optimizer=True, book_total_count=True), query)
    registry.clear()
    slow = _exec(_genres_list_schema(optimizer=False, book_total_count=True), query)
    assert fast.data == slow.data
    assert fast.data is not None
    conn = json_at(fast.data, "objs", 0, "booksConnection")
    assert json_at(conn, "edges") == []
    assert json_at(conn, "totalCount") == 0

    _assert_same_partitions(fast.data)

    assert fast.data == {
        "objs": [
            {
                "booksConnection": {
                    "edges": [],
                    "totalCount": 0,
                    "pageInfo": {"hasNextPage": False, "hasPreviousPage": overshot},
                },
            },
        ]
        * 2,
    }


@pytest.mark.django_db
def test_outer_total_count_predicate_ignores_nested_total_count() -> None:
    """A nested connection's ``totalCount`` does not fire the OUTER connection's count.

    Per spec-033 Edge cases (the outer-``totalCount`` direct-children-scoped
    rule), with nested ``totalCount`` a fast-path read: a two-level selection of
    the nested ``totalCount`` must not make the root connection's ``totalCount``
    predicate fire (no spurious outer COUNT, no outer non-queryset guard raise). The root here is a
    ``DjangoConnectionField`` (its own ``totalCount`` opt-in) whose ``totalCount``
    is NOT selected - only the nested one is.
    """
    _seed_library_books(["a", "b", "c"])
    make_django_type(
        "BookType",
        Book,
        ("id", "title"),
        meta_extra={"connection": {"total_count": True}},
    )
    genre_type = _make_type(
        "GenreType",
        Genre,
        ("id", "name", "books"),
        meta_extra={"connection": {"total_count": True}},
    )
    finalize_django_types()

    conn_type = _connection_type_for(genre_type.__django_strawberry_definition__)
    query_cls = strawberry.type(
        type(
            "Query",
            (),
            {"__annotations__": {"objs": conn_type}, "objs": DjangoConnectionField(genre_type)},
        ),
    )
    optimizer = DjangoOptimizerExtension()
    schema = DjangoSchema(
        error_policy={"enabled": False},
        query=query_cls,
        config=strawberry_config(),
        extensions=[lambda: optimizer],
    )
    # Only the NESTED totalCount is selected; the outer one is not. The outer
    # predicate must stay False (its direct children are edges + the nested
    # connection), so no spurious root COUNT fires and no outer non-queryset
    # guard raises.
    with CaptureQueriesContext(db_connection) as captured:
        result = _exec(
            schema,
            "{ objs { edges { node { name booksConnection(first: 2) "
            "{ totalCount edges { node { title } } } } } } }",
        )
    assert result.errors is None, result.errors
    assert result.data is not None
    genre_node = json_at(result.data, "objs", "edges", 0, "node")
    assert json_at(genre_node, "booksConnection", "totalCount") == 3

    root_statements = _table_selects(captured, "library_genre")
    assert len(root_statements) == 1, root_statements
    assert "COUNT(" not in root_statements[0].upper(), root_statements
    assert result.data == {
        "objs": {
            "edges": [
                {
                    "node": {
                        "name": "fiction",
                        "booksConnection": {
                            "totalCount": 3,
                            "edges": [{"node": {"title": "a"}}, {"node": {"title": "b"}}],
                        },
                    },
                },
            ],
        },
    }


@pytest.mark.django_db
def test_strictness_warn_logs_once_per_occurrence(caplog: pytest.LogCaptureFixture) -> None:
    """``"warn"`` + a fallback nested connection -> logged warning, execution CONTINUES.

    The query still resolves correctly (warn does not abort); the resolver
    logger emits a warning naming the field. Pinned via ``caplog``.
    """
    _seed_library_books(["apple", "banana", "avocado"])
    schema = _genres_filterable_book_schema(strictness="warn")
    caplog.set_level("WARNING", logger="django_strawberry_framework")
    result = _exec(
        schema,
        '{ objs { booksConnection(filter: { title: { exact: "banana" } }) '
        "{ edges { node { title } } } } }",
    )
    assert result.errors is None, result.errors
    # Warn continues: the filtered page is still served correctly.
    assert result.data is not None
    titles = [
        json_at(e, "node", "title")
        for e in json_list(result.data, "objs", 0, "booksConnection", "edges")
    ]
    assert titles == ["banana"]
    warnings = [
        r.getMessage() for r in caplog.records if r.name.startswith("django_strawberry_framework")
    ]
    assert warnings == [
        (
            "Potential N+1 on books (not window-planned: selection carries filter/orderBy; "
            "resolving per-parent)"
        ),
    ]


_SIDECAR_FALLBACK_REASON = (
    "not window-planned: selection carries filter/orderBy; resolving per-parent"
)


@pytest.mark.django_db
def test_strictness_raise_flags_a_filtered_nested_connection_with_its_field_and_reason() -> None:
    """``"raise"`` refuses a sidecar fallback with a message naming the relation and the reason.

    The flag names the relation field ``books`` the walker keyed the would-be
    plan under (not the generated ``booksConnection`` name), exactly as a plain
    list relation's flag reads, and carries the filter/orderBy wording so a
    consumer who legitimately filters a nested connection sees WHY it runs per
    parent rather than an optimizer defect. The refusal precedes the per-parent
    query: no book statement runs.
    """
    _seed_library_books(["apple", "banana", "avocado"])
    schema = _genres_filterable_book_schema(strictness="raise")
    with CaptureQueriesContext(db_connection) as captured:
        result = _exec(
            schema,
            '{ objs { booksConnection(filter: { title: { exact: "banana" } }) '
            "{ edges { node { title } } } } }",
            expect_errors=True,
        )
    assert result.errors is not None
    assert [(error.get("message"), error.get("path")) for error in result.errors] == [
        (f"Unplanned N+1: books ({_SIDECAR_FALLBACK_REASON})", ["objs", 0, "booksConnection"]),
    ]
    assert result.data is None
    assert _table_selects(captured, "library_book") == []


@pytest.mark.django_db
def test_strictness_raise_flags_only_the_sidecar_alias_beside_a_planned_sibling() -> None:
    """Under ``"raise"`` only the filtered alias flags; its window-planned sibling is silent.

    Strictness is per response key: the sidecar alias ``a`` is a real per-parent
    access and flags with the filter/orderBy reason, while ``b`` was planned as a
    window, so its identity is recorded and it never reaches the checker. ``b`` is
    selected first: ``booksConnection`` is non-null, so ``a``'s raise ends the
    field loop and a ``b`` placed after it would never resolve, leaving its
    silence unproven.
    """
    _seed_library_books(["apple", "banana", "avocado"])
    schema = _genres_filterable_book_schema(strictness="raise")
    result = _exec(
        schema,
        "{ objs { "
        "b: booksConnection(first: 5) { edges { node { title } } } "
        'a: booksConnection(filter: { title: { exact: "banana" } }) '
        "{ edges { node { title } } } "
        "} }",
        expect_errors=True,
    )
    assert result.errors is not None
    assert [(error.get("message"), error.get("path")) for error in result.errors] == [
        (f"Unplanned N+1: books ({_SIDECAR_FALLBACK_REASON})", ["objs", 0, "a"]),
    ]


class _BookSidecarFilter(FilterSet):
    class Meta:
        model = Book
        fields = {"title": ["exact"]}


class _BookSidecarOrder(OrderSet):
    class Meta:
        model = Book
        fields = ("title",)


def _sidecar_variable_schema(
    strictness: str,
    *,
    auto_camel_case: bool = True,
) -> tuple[DjangoOptimizerExtension, strawberry.Schema]:
    """A genres list whose ``BookType`` takes both sidecars, plus a root books connection."""
    book_type = make_django_type(
        "BookType",
        Book,
        ("id", "title"),
        meta_extra={"filterset_class": _BookSidecarFilter, "orderset_class": _BookSidecarOrder},
    )
    genre_type = _make_type("GenreType", Genre, ("id", "name", "books"))
    finalize_django_types()
    books_type = _connection_type_for(book_type.__django_strawberry_definition__)
    query_cls = strawberry.type(
        type(
            "Query",
            (),
            {
                "__annotations__": {"objs": list[genre_type], "books": books_type},
                "objs": DjangoListField(genre_type, resolver=_ordered_genres),
                "books": DjangoConnectionField(book_type),
            },
        ),
    )
    optimizer = DjangoOptimizerExtension(strictness=strictness)
    schema = DjangoSchema(
        error_policy={"enabled": False},
        query=query_cls,
        config=strawberry_config(auto_camel_case=auto_camel_case),
        extensions=[lambda: optimizer],
    )
    return optimizer, schema


#: An active value per sidecar: each puts ``banana`` first where pk order puts ``apple``.
_ACTIVE_SIDECARS = {"filter": {"title": {"exact": "banana"}}, "order_by": [{"title": "DESC"}]}


def _argument_type(
    schema: strawberry.Schema,
    type_name: str,
    field: str,
    argument: str,
) -> str:
    """The published type of ``type_name.field(argument:)``, for a variable definition."""
    graphql_schema: GraphQLSchema = schema._schema
    owner = graphql_schema.get_type(type_name)
    assert isinstance(owner, GraphQLObjectType)
    return str(graphql_type_of(graphql_fields(owner)[field].args[argument]))


def _sidecar_variable_document(
    schema: strawberry.Schema,
    kind: str,
    naming: str = "camel",
    *,
    fragment: bool = False,
) -> str:
    """Two aliases of one nested connection; only ``a`` takes the sidecar, from ``$s``.

    With ``fragment`` the ``a`` alias sits in a named fragment spread on the genre.
    """
    camel = naming == "camel"
    connection = "booksConnection" if camel else "books_connection"
    argument = "orderBy" if camel and kind == "order_by" else kind
    variable_type = _argument_type(schema, "GenreType", connection, argument)
    sidecar_alias = f"a: {connection}(first: 1, {argument}: $s) {{ edges {{ node {{ title }} }} }}"
    sibling = f"b: {connection}(first: 1) {{ edges {{ node {{ title }} }} }}"
    if fragment:
        return (
            f"query Q($s: {variable_type}) {{ objs {{ {sibling} ...A }} }} "
            f"fragment A on GenreType {{ {sidecar_alias} }}"
        )
    return f"query Q($s: {variable_type}) {{ objs {{ {sibling} {sidecar_alias} }} }}"


_OMITTED = object()


def _sidecar_variables(value: object) -> dict[str, object]:
    """``{"s": value}``, or no variables for ``_OMITTED``."""
    return {} if value is _OMITTED else {"s": value}


def _sidecar_outcome(result: GraphQLResponse) -> object:
    """The flagged alias's error path, or ``a``'s first title per genre (``b`` reads ``apple``)."""
    if result.errors is not None:
        assert [error.get("message") for error in result.errors] == [
            f"Unplanned N+1: books ({_SIDECAR_FALLBACK_REASON})",
        ]
        return result.errors[0].get("path")
    assert result.data is not None
    genres = json_list(result.data, "objs")
    assert {json_at(genre, "b", "edges", 0, "node", "title") for genre in genres} == {"apple"}
    return [json_at(genre, "a", "edges", 0, "node", "title") for genre in genres]


def _post_sidecar_variable(
    schema: strawberry.Schema,
    document: str,
    value: object,
) -> tuple[object, int]:
    """Post ``document`` with ``$s`` bound to ``value`` (or omitted).

    Returns the outcome and the number of book statements, each of which must be
    a window.
    """
    with CaptureQueriesContext(db_connection) as captured, _MOUNT.serving(schema):
        result = TestClient().query(
            document,
            _sidecar_variables(value),
            assert_no_errors=False,
            url="/graphql-relation-connections/",
        )
    book_sql = _table_selects(captured, "library_book")
    assert all("ROW_NUMBER() OVER" in sql.upper() for sql in book_sql), book_sql
    return _sidecar_outcome(result), len(book_sql)


_FLAGGED = (["objs", 0, "a"], 1)
_UNFILTERED = (["apple", "apple"], 1)
#: The sidecar-variable document's cache after three requests: one plan for a
#: supplied ``$s`` and one for an unsupplied one, the third request a hit.
_SUPPLIED_AND_UNSUPPLIED = (1, 2, 2)


@pytest.mark.django_db
@pytest.mark.parametrize("kind", ["filter", "order_by"])
@pytest.mark.parametrize("naming", ["camel", "snake"])
def test_a_nested_sidecar_variable_keys_the_plan_by_whether_it_is_supplied(
    kind: str,
    naming: str,
) -> None:
    """A nested sidecar variable keys the shared plan by whether it is supplied.

    One optimizer serves active, omitted, then null ``$s``: only the active
    request flags the sidecar alias, and ``b`` stays windowed throughout (every
    book statement is a window, and the inactive requests read one). The
    omitted and null requests share one cached plan; the active one has its own.
    """
    _seed_window_books(["apple", "banana", "avocado"])
    optimizer, schema = _sidecar_variable_schema("raise", auto_camel_case=naming == "camel")
    document = _sidecar_variable_document(schema, kind, naming)
    outcomes = [
        _post_sidecar_variable(schema, document, value)
        for value in (_ACTIVE_SIDECARS[kind], _OMITTED, None)
    ]
    assert outcomes == [_FLAGGED, _UNFILTERED, _UNFILTERED]
    assert optimizer.cache_info() == _SUPPLIED_AND_UNSUPPLIED


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("kind", ["filter", "order_by"])
async def test_a_nested_sidecar_variable_keys_the_plan_by_whether_it_is_supplied_async(
    record_compiled_sql: RecordCompiledSql,
    kind: str,
) -> None:
    """The asynchronous view keys a nested sidecar variable's plan the same way."""
    await sync_to_async(_seed_window_books)(["apple", "banana", "avocado"])
    optimizer, schema = await sync_to_async(_sidecar_variable_schema)("raise")
    document = _sidecar_variable_document(schema, kind)
    books = record_compiled_sql('FROM "library_book"')
    outcomes: list[object] = []
    with _MOUNT.serving(schema):
        for value in (_ACTIVE_SIDECARS[kind], _OMITTED, None):
            result = await AsyncTestClient().query(
                document,
                _sidecar_variables(value),
                assert_no_errors=False,
                url="/graphql-relation-connections-async/",
            )
            outcomes.append(_sidecar_outcome(result))
    assert outcomes == [_FLAGGED[0], _UNFILTERED[0], _UNFILTERED[0]]
    assert len(books) == 3, books
    assert all("ROW_NUMBER() OVER" in sql.upper() for sql in books), books
    assert optimizer.cache_info() == _SUPPLIED_AND_UNSUPPLIED


@pytest.mark.django_db
@pytest.mark.parametrize("kind", ["filter", "order_by"])
@pytest.mark.parametrize("spelling", ["inline", "fragment"])
def test_a_nested_sidecar_variable_flags_when_supplied_after_a_null_request(
    kind: str,
    spelling: str,
) -> None:
    """Null, active, then omitted ``$s``: the active request still flags its alias.

    A plan cached from the null request and served to the active one would window
    ``a`` and read it per parent with no strictness error. The ``fragment`` case
    selects ``a`` through a named fragment spread on the genre.
    """
    _seed_window_books(["apple", "banana", "avocado"])
    optimizer, schema = _sidecar_variable_schema("raise")
    document = _sidecar_variable_document(schema, kind, fragment=spelling == "fragment")
    outcomes = [
        _post_sidecar_variable(schema, document, value)
        for value in (None, _ACTIVE_SIDECARS[kind], _OMITTED)
    ]
    assert outcomes == [_UNFILTERED, _FLAGGED, _UNFILTERED]
    assert optimizer.cache_info() == _SUPPLIED_AND_UNSUPPLIED


_NESTED_SELECTION = "{ edges { node { title } } }"


def _nested_books(arguments: str) -> str:
    """A document selecting one nested ``booksConnection(arguments)`` per genre."""
    return f"{{ objs {{ booksConnection({arguments}) {_NESTED_SELECTION} }} }}"


#: Documents whose plan no variable decides: ``(document, $s per request)``.
_SHARED_PLAN_DOCUMENTS = {
    "nested-literal-filter": (
        _nested_books('first: 1, filter: { title: { exact: "banana" } }'),
        (_OMITTED, _OMITTED),
    ),
    "nested-literal-order": (
        _nested_books("first: 1, orderBy: [{ title: DESC }]"),
        (_OMITTED, _OMITTED),
    ),
    "no-sidecar": (_nested_books("first: 1"), (_OMITTED, _OMITTED)),
    "root-variable": (
        f"query Q($s: ROOT_ORDER) {{ books(first: 2, orderBy: $s) {_NESTED_SELECTION} }}",
        (_ACTIVE_SIDECARS["order_by"], None),
    ),
}


@pytest.mark.django_db
@pytest.mark.parametrize("case", list(_SHARED_PLAN_DOCUMENTS))
def test_documents_without_a_nested_sidecar_variable_share_the_plan_cache(case: str) -> None:
    """Literal nested sidecars, no sidecar, and a root sidecar variable reuse their cached plans.

    The second request builds nothing: every plan it needs (the root plan, and a
    literal sidecar's per-parent fallback plan) comes from the shared cache.
    """
    _seed_window_books(["apple", "banana", "avocado"])
    optimizer, schema = _sidecar_variable_schema("off")
    template, values = _SHARED_PLAN_DOCUMENTS[case]
    document = template.replace("ROOT_ORDER", _argument_type(schema, "Query", "books", "orderBy"))
    errors: list[object] = []
    infos: list[tuple[int, int, int]] = []
    with _MOUNT.serving(schema):
        for value in values:
            result = TestClient().query(
                document,
                _sidecar_variables(value),
                assert_no_errors=False,
                url="/graphql-relation-connections/",
            )
            errors.append(result.errors)
            infos.append(optimizer.cache_info())
    assert errors == [None, None]
    (first_hits, first_misses, first_size), (second_hits, second_misses, second_size) = infos
    assert first_misses == first_size >= 1
    assert (second_misses, second_size) == (first_misses, first_size)
    assert second_hits > first_hits


@pytest.mark.django_db
def test_a_variable_inside_a_nested_filter_literal_shares_one_plan() -> None:
    """A variable inside a nested ``filter:`` literal never keys the plan.

    The filter is supplied whatever ``$c`` holds, so three values share the plans
    the first request built; each request still reads its own rows.
    """
    _seed_window_books(["apple", "banana", "avocado"])
    optimizer, schema = _sidecar_variable_schema("off")
    document = (
        "query Q($c: String) { objs { "
        f"booksConnection(first: 1, filter: {{ title: {{ exact: $c }} }}) {_NESTED_SELECTION} "
        "} }"
    )
    pages: list[set[object]] = []
    infos: list[tuple[int, int, int]] = []
    with _MOUNT.serving(schema):
        for title in ("banana", "apple", "avocado"):
            result = TestClient().query(
                document,
                {"c": title},
                url="/graphql-relation-connections/",
            )
            pages.append(
                {
                    json_at(genre, "booksConnection", "edges", 0, "node", "title")
                    for genre in json_list(result.data, "objs")
                },
            )
            infos.append(optimizer.cache_info())
    assert pages == [{"banana"}, {"apple"}, {"avocado"}]
    (_, misses, size), *later = infos
    assert misses == size >= 1
    assert [(later_misses, later_size) for _, later_misses, later_size in later] == [
        (misses, size),
    ] * 2
    assert infos[0][0] < infos[1][0] < infos[2][0]


def _ordered_books(
    _root: object,
    _info: strawberry.Info[object, object],
) -> djmodels.QuerySet[Book]:
    """Order the root books so every request reads the parents in one order."""
    return Book.objects.order_by("pk")


def _ordered_branches(
    _root: object,
    _info: strawberry.Info[object, object],
) -> djmodels.QuerySet[Branch]:
    """Order the root branches so every request reads the parents in one order."""
    return Branch.objects.order_by("pk")


def _aliased_shelf_schema(
    strictness: str,
    *extensions: type[SchemaExtension],
) -> tuple[DjangoOptimizerExtension, strawberry.Schema]:
    """Root books and branches over filterable, orderable reverse books connections.

    A book reaches ``booksConnection`` through its forward ``shelf`` and through
    its ``genres`` list; a branch reaches it through the shelves' nodes.
    """
    book_type = make_django_type(
        "BookType",
        Book,
        (
            "id",
            "title",
            "shelf",
            "genres",
        ),
        meta_extra={
            "filterset_class": _BookSidecarFilter,
            "orderset_class": _BookSidecarOrder,
            "relation_shapes": {"genres": "list"},
        },
    )
    _make_type("ShelfType", Shelf, ("id", "code", "books"))
    _make_type("GenreType", Genre, ("id", "name", "books"))
    branch_type = _make_type("BranchType", Branch, ("id", "name", "shelves"))
    finalize_django_types()
    query_cls = strawberry.type(
        type(
            "Query",
            (),
            {
                "__annotations__": {"objs": list[book_type], "branches": list[branch_type]},
                "objs": DjangoListField(book_type, resolver=_ordered_books),
                "branches": DjangoListField(branch_type, resolver=_ordered_branches),
            },
        ),
    )
    optimizer = DjangoOptimizerExtension(strictness=strictness)
    schema = DjangoSchema(
        error_policy={"enabled": False},
        query=query_cls,
        extensions=[lambda: optimizer, *extensions],
    )
    return optimizer, schema


def _typed_document(schema: strawberry.Schema, template: str) -> str:
    """``template`` with ``<F>`` / ``<O>`` / ``<D>`` as the filter, order and direction types."""
    graphql_schema: GraphQLSchema = schema._schema
    order = _argument_type(schema, "ShelfType", "booksConnection", "orderBy")
    order_input = graphql_schema.get_type(order.strip("[]!"))
    assert isinstance(order_input, GraphQLInputObjectType)
    direction = graphql_type_of(graphql_input_fields(order_input)["title"])
    return (
        template.replace("<F>", _argument_type(schema, "ShelfType", "booksConnection", "filter"))
        .replace("<O>", order)
        .replace("<D>", str(get_named_type(direction)))
    )


def _aliased_shelf_answer(
    schema: strawberry.Schema,
    document: str,
    variables: dict[str, object],
) -> tuple[object, int, int]:
    """One request's response, its book statement count and its window count."""
    with CaptureQueriesContext(db_connection) as captured, _MOUNT.serving(schema):
        result = TestClient().query(
            document,
            variables,
            assert_no_errors=False,
            url="/graphql-relation-connections/",
        )
    book_sql = _table_selects(captured, "library_book")
    windows = sum("ROW_NUMBER() OVER" in sql.upper() for sql in book_sql)
    if result.errors is not None:
        response: object = [(error.get("message"), error.get("path")) for error in result.errors]
    else:
        response = result.data
    return response, len(book_sql), windows


def _seed_two_shelves() -> None:
    """Two shelves of books in two genres, so a per-parent read shows in the statement count."""
    branch = Branch.objects.create(name="central")
    genres = [Genre.objects.create(name=name) for name in ("fiction", "poetry")]
    for code, titles in (("A1", ("apple", "banana")), ("B2", ("avocado", "cherry"))):
        shelf = Shelf.objects.create(code=code, branch=branch)
        for title in titles:
            Book.objects.create(title=title, shelf=shelf).genres.set(genres)


_PAGE = "{ edges { node { title } } }"
_PLAIN = f"plain: booksConnection(first: 1) {_PAGE}"


def _obs(argument: str) -> str:
    """The ``obs`` page of ``booksConnection`` taking ``argument``."""
    return f"obs: booksConnection(first: 1, {argument}) {_PAGE}"


def _two(
    relation: str,
    first: str,
    second: str,
    variables: str,
) -> str:
    """Two aliases ``a`` / ``b`` of ``relation`` on each root book, selecting ``first`` / ``second``."""
    return (
        f"query Q({variables}) {{ objs {{ a: {relation} {{ {first} }} "
        f"b: {relation} {{ {second} }} }} }}"
    )


def _filters(first: str, second: str) -> dict[str, object]:
    """``$v`` / ``$w`` as title filters."""
    return {"v": {"title": {"exact": first}}, "w": {"title": {"exact": second}}}


_APPLE = 'filter: { title: { exact: "apple" } }'
_DESC = [{"title": "DESC"}]
_ASC = [{"title": "ASC"}]
_VARIABLE_PAIR = _two(
    "shelf",
    f"{_PLAIN} {_obs('filter: $v')}",
    f"{_PLAIN} {_obs('filter: $w')}",
    "$v: <F>, $w: <F>",
)
_LITERAL_PAIR = _two(
    "shelf",
    f"{_PLAIN} {_obs('filter: { title: { exact: $v } }')}",
    f"{_PLAIN} {_obs('filter: { title: { exact: $w } }')}",
    "$v: String, $w: String",
)
_NODE_PAIR = (
    "query Q($v: <F>, $w: <F>) { branches { "
    + " ".join(
        f"{alias}: shelvesConnection(first: 1) {{ edges {{ node {{ "
        f"{_PLAIN} {_obs(f'filter: {variable}')} }} }} }}"
        for alias, variable in (("x", "$v"), ("y", "$w"))
    )
    + " } }"
)

#: ``(document template, variables per request)``: each pair of requests answers
#: differently on a cold cache, and only a plan built for its own request answers it.
_WARM_COLD_CASES: dict[str, tuple[str, tuple[dict[str, object], ...]]] = {
    "variable-equal-first": (
        _VARIABLE_PAIR,
        (_filters("apple", "apple"), _filters("apple", "cherry")),
    ),
    "variable-unequal-first": (
        _VARIABLE_PAIR,
        (_filters("apple", "cherry"), _filters("apple", "apple")),
    ),
    "literal-equal-first": (
        _LITERAL_PAIR,
        ({"v": "apple", "w": "apple"}, {"v": "apple", "w": "cherry"}),
    ),
    "literal-unequal-first": (
        _LITERAL_PAIR,
        ({"v": "apple", "w": "cherry"}, {"v": "apple", "w": "apple"}),
    ),
    "order-variable": (
        _two(
            "shelf",
            f"{_PLAIN} {_obs('orderBy: $d')}",
            f"{_PLAIN} {_obs('orderBy: $e')}",
            "$d: <O>, $e: <O>",
        ),
        ({"d": _DESC, "e": _DESC}, {"d": _DESC, "e": _ASC}),
    ),
    "order-list-literal": (
        _two(
            "shelf",
            f"{_PLAIN} {_obs('orderBy: [{ title: $d }]')}",
            f"{_PLAIN} {_obs('orderBy: [{ title: $e }]')}",
            "$d: <D>, $e: <D>",
        ),
        ({"d": "DESC", "e": "DESC"}, {"d": "DESC", "e": "ASC"}),
    ),
    "node-level": (_NODE_PAIR, (_filters("apple", "apple"), _filters("apple", "cherry"))),
    "variable-then-literal": (
        _two(
            "shelf",
            f"{_obs('filter: $v')} {_PLAIN}",
            f"{_obs(_APPLE)} {_PLAIN}",
            "$v: <F>",
        ),
        ({"v": {"title": {"exact": "apple"}}}, {"v": {"title": {"exact": "cherry"}}}),
    ),
    "literal-then-variable": (
        _two(
            "shelf",
            f"{_obs(_APPLE)} {_PLAIN}",
            f"{_obs('filter: $v')} {_PLAIN}",
            "$v: <F>",
        ),
        ({"v": {"title": {"exact": "apple"}}}, {"v": {"title": {"exact": "cherry"}}}),
    ),
    "prefetch-list": (
        _two(
            "genres",
            f"{_PLAIN} {_obs('filter: $v')}",
            f"{_PLAIN} {_obs('filter: $w')}",
            "$v: <F>, $w: <F>",
        ),
        (_filters("apple", "apple"), _filters("apple", "cherry")),
    ),
}


@pytest.mark.django_db
@pytest.mark.parametrize("strictness", ["raise", "off"])
@pytest.mark.parametrize("case", list(_WARM_COLD_CASES))
def test_a_warm_plan_cache_answers_repeated_sidecar_keys_as_a_cold_one(
    strictness: str,
    case: str,
) -> None:
    """Each request answers as on a cold cache, whatever request warmed it.

    One response key arrives twice under two parent aliases (``shelf``, a
    ``genres`` list, or two ``shelvesConnection`` nodes), with differing
    ``filter`` / ``orderBy`` text that reads a variable. Equal values plan
    ``plain`` as one window and flag ``obs``; unequal ones leave the whole
    relation per parent (spec-033 Decision 6). The plan cache never keys the
    values (spec-033 Decision 7), so such a plan serves its own request alone:
    the error path under ``"raise"``, and the rows and the window count under
    ``"off"``, match the cold answer.
    """
    _seed_two_shelves()
    optimizer, schema = _aliased_shelf_schema(strictness)
    template, values = _WARM_COLD_CASES[case]
    document = _typed_document(schema, template)
    cold: list[tuple[object, int, int]] = []
    for variables in values:
        optimizer.cache_clear()
        cold.append(_aliased_shelf_answer(schema, document, variables))
    optimizer.cache_clear()
    warm = [_aliased_shelf_answer(schema, document, variables) for variables in values]
    assert warm == cold
    # The two cold answers differ, so a warm request served the other's plan would fail.
    assert cold[0] != cold[1]


#: ``(document template, variables per request)`` whose plans no variable value decides.
_CACHED_SIDECAR_CASES: dict[str, tuple[str, tuple[dict[str, object], ...]]] = {
    "single-occurrence-variable": (
        f"query Q($v: <F>) {{ objs {{ shelf {{ {_obs('filter: $v')} }} }} }}",
        ({"v": {"title": {"exact": "apple"}}}, {"v": {"title": {"exact": "cherry"}}}),
    ),
    "aliased-literal": (_two("shelf", _obs(_APPLE), _obs(_APPLE), ""), ({}, {})),
    "aliased-dollar-literal": (
        _two(
            "shelf",
            _obs('filter: { title: { exact: "$5" } }, orderBy: [{ title: ASC }]'),
            _obs('orderBy: [{ title: ASC }], filter: { title: { exact: "$5" } }'),
            "",
        ),
        ({}, {}),
    ),
    "aliased-same-variable": (
        _two(
            "shelf",
            f"{_PLAIN} {_obs('filter: $v')}",
            f"{_PLAIN} {_obs('filter: $v')}",
            "$v: <F>",
        ),
        ({"v": {"title": {"exact": "apple"}}}, {"v": {"title": {"exact": "cherry"}}}),
    ),
}


@pytest.mark.django_db
@pytest.mark.parametrize("case", list(_CACHED_SIDECAR_CASES))
def test_sidecar_plans_no_variable_value_decides_stay_cached(case: str) -> None:
    """A sidecar compared across no aliases, as literals, or as one variable reuses its plan.

    The second request (another ``$v`` value, or the same literal document)
    builds nothing, and each request answers as on a cold cache.
    """
    _seed_two_shelves()
    optimizer, schema = _aliased_shelf_schema("off")
    template, values = _CACHED_SIDECAR_CASES[case]
    document = _typed_document(schema, template).replace("query Q()", "query Q")
    cold: list[tuple[object, int, int]] = []
    for variables in values:
        optimizer.cache_clear()
        cold.append(_aliased_shelf_answer(schema, document, variables))
    optimizer.cache_clear()
    warm: list[tuple[object, int, int]] = []
    infos: list[tuple[int, int, int]] = []
    for variables in values:
        warm.append(_aliased_shelf_answer(schema, document, variables))
        infos.append(optimizer.cache_info())
    assert warm == cold
    (first_hits, first_misses, first_size), (second_hits, second_misses, second_size) = infos
    assert first_misses == first_size >= 1
    assert (second_misses, second_size) == (first_misses, first_size)
    assert second_hits > first_hits


@pytest.mark.django_db
def test_an_undeclared_nested_argument_is_ignored_without_validation() -> None:
    """With ``DisableValidation`` an argument the connection does not declare plans nothing.

    The sidecar reader skips it, so the request answers its rows.
    """
    _seed_two_shelves()
    _, schema = _aliased_shelf_schema("off", DisableValidation)
    result = _aliased_shelf_answer(
        schema,
        f"{{ objs {{ shelf {{ booksConnection(first: 1, bogus: 1) {_PAGE} }} }} }}",
        {},
    )
    page = {"booksConnection": {"edges": [{"node": {"title": "apple"}}]}}
    other = {"booksConnection": {"edges": [{"node": {"title": "avocado"}}]}}
    assert result[0] == {"objs": [{"shelf": page}] * 2 + [{"shelf": other}] * 2}


@pytest.mark.django_db
def test_an_undeclared_connection_field_is_ignored_without_validation() -> None:
    """With ``DisableValidation`` a field the connection does not declare selects nothing.

    GraphQL leaves it out of the response. An ordered connection fetches its own page, and
    reads past the field to the page selected after it.
    """
    _seed_two_shelves()
    _, schema = _aliased_shelf_schema("off", DisableValidation)
    result = _aliased_shelf_answer(
        schema,
        "{ objs { shelf { booksConnection(first: 1, orderBy: [{ title: ASC }]) "
        "{ bogus { title } edges { node { title } } } } } }",
        {},
    )
    page = {"booksConnection": {"edges": [{"node": {"title": "apple"}}]}}
    other = {"booksConnection": {"edges": [{"node": {"title": "avocado"}}]}}
    assert result[0] == {"objs": [{"shelf": page}] * 2 + [{"shelf": other}] * 2}


@pytest.mark.django_db
def test_strictness_raise_malformed_nested_cursor_reports_the_pagination_error() -> None:
    """A malformed nested ``after:`` reports the cursor error, not an unplanned-N+1 flag.

    A malformed cursor leaves the connection unwindowed so the per-parent
    pipeline raises its own cursor-validation error (spec-033's error shapes
    and Decision 8). The walker still records the resolver key for that fallback,
    so under ``"raise"`` the strictness check stays silent and the only error the
    client sees is the cursor's.
    """
    _seed_library_books(["a", "b", "c"])
    schema = _genres_list_schema(optimizer=True, strictness="raise")
    result = _exec(
        schema,
        '{ objs { booksConnection(first: 2, after: "not-a-valid-cursor") '
        "{ edges { node { title } } } } }",
        expect_errors=True,
    )
    assert result.errors is not None
    assert [(error.get("message"), error.get("path")) for error in result.errors] == [
        ("Argument 'after' contains a non-existing value.", ["objs", 0, "booksConnection"]),
    ]


@pytest.mark.django_db
def test_strictness_warn_nested_fallback_keeps_its_list_sibling_planned(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """A warn-mode fallback publishing its own plan leaves the parent's list sibling planned.

    The filtered connection resolves first, so its per-parent pipeline publishes
    before the ``books`` list sibling reads its rows. The sibling must still be
    served from the parent plan's prefetch: one warning (the connection's), the
    exact payload, and exactly two book statements - the prefetch and the one
    filtered fallback.
    """
    _seed_library_books(["apple", "banana", "avocado"])
    schema = _genres_filterable_book_schema(strictness="warn")
    caplog.set_level("WARNING", logger="django_strawberry_framework")
    with CaptureQueriesContext(db_connection) as captured:
        result = _exec(
            schema,
            '{ objs { booksConnection(filter: { title: { exact: "banana" } }) '
            "{ edges { node { title } } } books { title } } }",
        )
    assert order_free(result.data) == {
        "objs": [
            {
                "booksConnection": {"edges": [{"node": {"title": "banana"}}]},
                "books": [{"title": title} for title in ("apple", "avocado", "banana")],
            },
        ],
    }
    warnings = [
        r.getMessage() for r in caplog.records if r.name.startswith("django_strawberry_framework")
    ]
    assert warnings == [f"Potential N+1 on books ({_SIDECAR_FALLBACK_REASON})"]
    book_sql = _table_selects(captured, "library_book")
    assert len(book_sql) == 2, book_sql
    assert sum("banana" in sql for sql in book_sql) == 1, book_sql


@pytest.mark.django_db
def test_strictness_silent_when_window_served(caplog: pytest.LogCaptureFixture) -> None:
    """``"raise"`` + a WINDOW-PLANNED nested connection -> no raise, no warn.

    The fast path serves the rows under ``_dst_books_connection``, and the resolver
    reports only where it does not. Wire result correct.
    """
    _seed_window_books(["apple", "banana", "avocado"])
    caplog.set_level("WARNING", logger="django_strawberry_framework")
    schema = _genres_list_schema(optimizer=True, strictness="raise")
    with _capture_relations():
        result = _exec(
            schema,
            "{ objs { booksConnection(first: 2) { edges { node { title } } } } }",
        )
    assert result.errors is None, result.errors
    assert result.data is not None
    titles = [
        json_at(e, "node", "title")
        for e in json_list(result.data, "objs", 0, "booksConnection", "edges")
    ]
    assert titles == ["apple", "banana"]

    assert not [r for r in caplog.records if "Potential N+1" in r.getMessage()]

    _assert_same_partitions(result.data)


@pytest.mark.django_db
def test_strictness_silent_when_off(caplog: pytest.LogCaptureFixture) -> None:
    """``"off"`` (optimizer installed) -> neither raise nor warn on a fallback.

    The extension arms that value on the per-execution strictness ``ContextVar`` at
    ``on_execute`` entry, so ``types/resolvers.py::RelationRead`` says nothing even of
    the unplanned sidecar fallback.
    """
    _seed_library_books(["apple", "banana", "avocado"])
    caplog.set_level("WARNING", logger="django_strawberry_framework")
    schema = _genres_filterable_book_schema(strictness="off")
    result = _exec(
        schema,
        '{ objs { booksConnection(filter: { title: { exact: "banana" } }) '
        "{ edges { node { title } } } } }",
    )
    assert result.errors is None, result.errors
    assert result.data is not None
    titles = [
        json_at(e, "node", "title")
        for e in json_list(result.data, "objs", 0, "booksConnection", "edges")
    ]
    assert titles == ["banana"]

    assert not [r for r in caplog.records if "Potential N+1" in r.getMessage()]


@pytest.mark.django_db
def test_strictness_silent_no_optimizer(caplog: pytest.LogCaptureFixture) -> None:
    """No optimizer installed -> strictness reads ``"off"`` -> nothing is reported.

    The root-shaped no-op: with no extension nothing arms the per-execution
    strictness ``ContextVar`` and nothing stashes ``DST_OPTIMIZER_STRICTNESS``,
    so ``types/resolvers.py::RelationRead`` reads the stash's ``"off"`` default
    - the per-parent pipeline runs byte-identically to a tree with no optimizer
    installed, no flag.
    """
    _seed_library_books(["apple", "banana", "avocado"])
    # No-optimizer variant: the plain list schema installs no extension at all,
    # so nothing ever arms strictness (``strictness="raise"`` is inert here).
    caplog.set_level("WARNING", logger="django_strawberry_framework")
    schema = _genres_list_schema(optimizer=False, strictness="raise")
    result = _exec(schema, "{ objs { booksConnection(first: 2) { edges { node { title } } } } }")
    assert result.errors is None, result.errors
    assert result.data is not None
    titles = [
        json_at(e, "node", "title")
        for e in json_list(result.data, "objs", 0, "booksConnection", "edges")
    ]
    assert titles == ["apple", "banana"]

    assert not [r for r in caplog.records if "Potential N+1" in r.getMessage()]


@pytest.mark.django_db
def test_fast_path_count_less_window_serves_cheap_page() -> None:
    """A window planned WITHOUT the count still fast-paths the cheap page shape.

    ``edges`` + ``hasPreviousPage`` + cursors derive from ``_dst_row_number``
    alone, so the walker drops ``_dst_total_count`` (spec-033 Decision 4) and the
    resolver still hands the rows to the fast path - fixed two-query cost,
    correct page, no per-parent fallback. The window SQL carries no count aggregate.
    """
    _seed_window_books(["a", "b", "c"])
    schema = _genres_list_schema(optimizer=True)
    query = (
        "{ objs { booksConnection(first: 2) { "
        "edges { cursor node { title } } pageInfo { hasPreviousPage startCursor } } } }"
    )

    with _capture_relations() as captured:
        result = _exec(schema, query)
    assert result.data is not None
    conn = json_at(result.data, "objs", 0, "booksConnection")
    assert [json_at(e, "node", "title") for e in json_list(conn, "edges")] == ["a", "b"]
    assert json_at(conn, "pageInfo", "hasPreviousPage") is False
    assert json_at(conn, "pageInfo", "startCursor") == json_at(conn, "edges", 0, "cursor")
    # The SQL-negative pin: the count window never compiled.
    window_sql = _table_selects(captured, "library_book")[0]
    assert "_dst_row_number" in window_sql
    assert "_dst_total_count" not in window_sql

    _assert_same_partitions(result.data)

    assert "COUNT(" not in window_sql.upper()


@pytest.mark.django_db
def test_reverse_fk_without_related_name_resolves_list_and_connection() -> None:
    """A reverse FK with NO ``related_name`` resolves on both relation surfaces.

    ``apps/library/models.py::RepairTicket.venue`` declares no
    ``related_name``, so Django's ``ForeignObjectRel.name`` on ``Venue`` is the
    related QUERY name (``"repairticket"``) while the instance attribute is
    ``get_accessor_name()`` (``"repairticket_set"``). Both the Phase-2 list
    resolver and the synthesized connection resolver reach rows through
    ``utils.relations.instance_accessor``, never ``getattr(root, field.name)``,
    which raises ``AttributeError``; the GraphQL field names stay
    query-name-derived (``repairticket`` / ``repairticketConnection``). This
    schema installs no optimizer, so the list half reads the relation manager
    here; the optimized list half is live in
    ``examples/fakeshop/test_query/test_library_inheritance_api.py``. The
    HTTP holder publishes both relation shapes over the real models.
    """
    rel = Venue._meta.get_field("repairticket")
    assert isinstance(rel, ForeignObjectRel)
    assert rel.get_accessor_name() == "repairticket_set"  # the split this test pins

    _make_type("RepairTicketNode", RepairTicket, ("id", "code"))
    venue_type = _make_type(
        "VenueNode",
        Venue,
        ("id", "name", "repairticket"),
        meta_extra={"relation_shapes": {"repairticket": "both"}},
    )
    schema = _schema_with_root(venue_type)

    venue = Venue.objects.create(name="a1")
    RepairTicket.objects.create(code="b1", venue=venue)

    result = _exec(
        schema,
        "{ objs { name repairticket { code } "
        "repairticketConnection { edges { node { code } } } } }",
    )
    assert result.errors is None
    assert result.data is not None
    assert result.data["objs"] == [
        {
            "name": "a1",
            "repairticket": [{"code": "b1"}],
            "repairticketConnection": {"edges": [{"node": {"code": "b1"}}]},
        },
    ]


@pytest.mark.django_db
def test_consumer_assigned_relation_subtree_n1_visible_under_strictness() -> None:
    """The N+1 under a consumer-owned relation FIRES under strictness ``"raise"``.

    The consumer-assigned relation (strawberry-django #697): the walker records
    nothing for the consumer-owned relation's walked subtree, so the nested
    ``loans`` of the consumer resolver's FRESH instances load per book, which
    strictness refuses - the consumer's documented recourse is an explicit
    ``OptimizerHint`` (the sibling test).
    """
    branch = Branch.objects.create(name="central")
    shelf = Shelf.objects.create(code="A1", branch=branch)
    patron = Patron.objects.create(name="reader")
    for title in ("a", "b"):
        book = Book.objects.create(title=title, shelf=shelf)
        Loan.objects.create(book=book, patron=patron, note=f"loan-{title}")

    schema = _shelves_with_consumer_books_schema(strictness="raise")
    with completed_selects() as selects:
        result = _exec(
            schema,
            "{ objs { code books { title loans { note } } } }",
            expect_errors=True,
        )
    assert result.errors, "the unplanned subtree access must be strictness-visible"
    assert len(result.errors) == 1
    assert result.errors[0].get("message") == "Unplanned N+1: loans"
    assert result.errors[0].get("path") == [
        "objs",
        0,
        "books",
        0,
        "loans",
    ]
    assert result.data is None

    read = [re.findall(r'FROM "(library_\w+)"', sql) for sql in selects]
    assert read == [["library_shelf"], ["library_book"]]


@pytest.mark.django_db
def test_consumer_assigned_relation_with_hint_is_planned_and_silent() -> None:
    """``OptimizerHint.prefetch_related()`` opts the delegating resolver back in.

    With the hint declared, the walker plans the relation per the hint and
    records the resolver keys, so strictness stays silent - the documented
    migration for consumers whose resolver delegates to the relation.
    """
    branch = Branch.objects.create(name="central")
    shelf = Shelf.objects.create(code="A1", branch=branch)
    patron = Patron.objects.create(name="reader")
    for title in ("a", "b"):
        book = Book.objects.create(title=title, shelf=shelf)
        Loan.objects.create(book=book, patron=patron, note=f"loan-{title}")

    schema = _shelves_with_consumer_books_schema(
        strictness="raise",
        books_hint=OptimizerHint.prefetch_related(),
    )
    with CaptureQueriesContext(db_connection) as captured:
        result = _exec(schema, "{ objs { code books { title loans { note } } } }")
    assert result.errors is None, result.errors
    assert result.data is not None
    assert result.data == {
        "objs": [
            {
                "code": "A1",
                "books": [
                    {"title": title, "loans": [{"note": f"loan-{title}"}]} for title in ("a", "b")
                ],
            },
        ],
    }

    assert len(_table_selects(captured, "library_shelf")) == 1
    assert len(_table_selects(captured, "library_book")) == 1
    assert len(_table_selects(captured, "library_loan")) == 1


#: Relations a type resolves itself, by the parent model, the relation, its target and the
#: selection that reaches it below ``rows``. ``below-a-join`` reads one off a joined loan's book.
_OWN_RELATIONS: dict[str, tuple[type[djmodels.Model], str, type[djmodels.Model], str]] = {
    "foreign-key": (
        Book,
        "shelf",
        Shelf,
        "shelf { %s }",
    ),
    "one-to-one-key": (
        MembershipCard,
        "patron",
        Patron,
        "patron { %s }",
    ),
    "reverse-one-to-one": (
        Patron,
        "card",
        MembershipCard,
        "card { %s }",
    ),
    "to-field-key": (
        PatronProfile,
        "favorite_genre",
        Genre,
        "favoriteGenre { %s }",
    ),
    "below-a-join": (
        Book,
        "shelf",
        Shelf,
        "book { shelf { %s } }",
    ),
}
_EACH_OWN_RELATION = pytest.mark.parametrize("relation", list(_OWN_RELATIONS))


def _seed_own_relations(numbers: range) -> None:
    """One row of each parent of ``_OWN_RELATIONS`` per number, each on a target row of its own."""
    branch, _ = Branch.objects.get_or_create(name="central")
    for number in numbers:
        shelf = Shelf.objects.create(code=f"shelf {number}", topic=f"t{number}", branch=branch)
        book = Book.objects.create(title=f"book {number}", shelf=shelf)
        patron = Patron.objects.create(name=f"patron {number}")
        _ = MembershipCard.objects.create(patron=patron, barcode=f"card {number}")
        genre = Genre.objects.create(name=f"genre {number}")
        _ = PatronProfile.objects.create(patron=patron, favorite_genre=genre)
        _ = Loan.objects.create(book=book, patron=patron)


def _hide_the_hidden_shelf(
    _cls: type[DjangoType],
    queryset: djmodels.QuerySet[djmodels.Model],
    _info: strawberry.Info,
) -> djmodels.QuerySet[djmodels.Model]:
    return queryset.exclude(topic="hidden")


def _own_relation_schema(
    relation: str = "foreign-key",
    hint: OptimizerHint | None = None,
    *,
    owner: str = "resolver",
    optimizer: bool = True,
    hooked: bool = False,
    reads: str = "pk",
) -> DjangoSchema:
    """``rows`` of one ``_OWN_RELATIONS`` parent whose relation ``owner`` resolves.

    ``resolver`` and ``method`` are the two spellings of the type's own resolver, each reading
    ``reads`` off the related row before it returns it. ``base`` assigns the field on a mixin,
    which the generated resolver replaces, and ``generated`` assigns none. ``hooked`` gives the
    target a ``get_queryset`` that hides a shelf on the topic ``hidden``.
    """
    registry.clear()
    parent, name, target, reached = _OWN_RELATIONS[relation]
    target_type = make_django_type(
        "OwnTargetType",
        target,
        ("id",),
        node=False,
        namespace_extra={"get_queryset": classmethod(_hide_the_hidden_shelf)} if hooked else None,
    )

    def read(root: object) -> object:
        row = read_attr(root, name)
        _ = read_attr(row, reads)
        return row

    def method(self: object) -> object:
        return read(self)

    method.__annotations__["return"] = target_type
    own: object = strawberry.field(resolver=read, graphql_type=target_type)
    decorated: object = strawberry.field(method)
    fields = {"resolver": own, "method": decorated}
    base = type("OwnBase", (), {name: own})
    namespace: dict[str, object] = {name: fields[owner]} if owner in fields else {}
    meta = {
        "model": parent,
        "fields": (name,),
        "optimizer_hints": {} if hint is None else {name: hint},
    }
    namespace["Meta"] = type("Meta", (), meta)
    bases: tuple[type, ...] = (base, DjangoType) if owner == "base" else (DjangoType,)
    parent_type = object_result(type, "OwnParentType", bases, namespace)
    assert isinstance(parent_type, type)
    assert issubclass(parent_type, DjangoType)
    row_model, row_type = parent, parent_type
    if reached.startswith("book"):
        row_model, row_type = Loan, make_django_type("OwnLoanType", Loan, ("book",), node=False)
    finalize_django_types()

    @strawberry.type
    class Query:
        def _rows(self) -> djmodels.QuerySet[djmodels.Model]:
            return row_model._default_manager.order_by("pk")

        rows: object = strawberry.field(resolver=_rows, graphql_type=list[row_type])

    extension = DjangoOptimizerExtension(strictness="raise")
    return DjangoSchema(
        query=Query,
        config=strawberry_config(),
        extensions=[lambda: extension] if optimizer else [],
    )


def _own_rows(relation: str, below: str = "id") -> str:
    """The document reading ``below`` off the relation of every row."""
    return f"{{ rows {{ {_OWN_RELATIONS[relation][3] % below} }} }}"


def _own_answer(relation: str) -> list[object]:
    """Every row's key-only answer, in key order: row ``n`` links to target row ``n``."""
    _, _, target, reached = _OWN_RELATIONS[relation]
    steps = [step for step in reached.split() if step.isalpha()]

    def row(target_row: djmodels.Model) -> object:
        answer: object = {"id": read_attr(target_row, "pk")}
        for step in reversed(steps):
            answer = {step: answer}
        return answer

    return [row(target_row) for target_row in target._default_manager.order_by("pk")]


def _own_statements(statements: list[str], relation: str) -> tuple[int, int]:
    """How many statements ran, and how many of them name the target's table."""
    table = _OWN_RELATIONS[relation][2]._meta.db_table
    return len(statements), sum(f'"{table}"' in sql for sql in statements)


@pytest.mark.django_db
@_EACH_OWN_RELATION
def test_own_resolver_under_a_select_hint_reads_a_joined_row_when_only_the_key_is_selected(
    relation: str,
    record_compiled_sql: RecordCompiledSql,
) -> None:
    """``OptimizerHint.select_related()`` joins the row the type's own resolver reads.

    Only the generated resolver can answer ``{ id }`` from the key column. The type's own
    resolver reads the relation, so the hint's JOIN stays: one statement at two sizes, the
    answer the optimizer-off one, and ``strictness="raise"`` reports nothing.
    """
    schema = _own_relation_schema(relation, OptimizerHint.select_related())
    document = _own_rows(relation)
    _seed_own_relations(range(2))
    statements = record_compiled_sql("library_")

    small = _exec(schema, document)
    assert _own_statements(statements, relation) == (1, 1), statements
    assert json_at(small.data, "rows") == _own_answer(relation)
    _seed_own_relations(range(2, 6))
    statements.clear()
    large = _exec(schema, document)
    assert _own_statements(statements, relation) == (1, 1), statements

    assert json_at(large.data, "rows") == _own_answer(relation)
    plain = _own_relation_schema(relation, OptimizerHint.select_related(), optimizer=False)
    assert _exec(plain, document).data == large.data


@pytest.mark.django_db(transaction=True)
@_EACH_OWN_RELATION
async def test_own_resolver_under_a_select_hint_reads_a_joined_row_async(
    relation: str,
    record_compiled_sql: RecordCompiledSql,
) -> None:
    """The asynchronous view serves the joined row, with no lazy load inside the event loop."""
    await sync_to_async(_seed_own_relations)(range(3))
    schema = await sync_to_async(_own_relation_schema)(relation, OptimizerHint.select_related())
    expected = await sync_to_async(_own_answer)(relation)
    statements = record_compiled_sql("library_")

    result = await _exec_async(schema, _own_rows(relation))

    assert result.errors is None, result.errors
    assert json_at(result.data, "rows") == expected
    assert _own_statements(statements, relation) == (1, 1), statements


@pytest.mark.django_db
@pytest.mark.parametrize(
    "below",
    [
        pytest.param("id key: id", id="field-aliases"),
        pytest.param("... on OwnTargetType { id }", id="fragment"),
        pytest.param("id } again: shelf { id", id="relation-aliases"),
        pytest.param("__typename", id="no-column"),
    ],
)
@pytest.mark.parametrize("owner", ["resolver", "method"])
def test_own_resolver_reads_a_joined_row_however_the_key_is_selected(
    below: str,
    owner: str,
    record_compiled_sql: RecordCompiledSql,
) -> None:
    """Aliases, a fragment and a selection of no column join as the plain key does."""
    _seed_own_relations(range(3))
    schema = _own_relation_schema(hint=OptimizerHint.select_related(), owner=owner)
    statements = record_compiled_sql("library_")

    result = _exec(schema, _own_rows("foreign-key", below))

    assert len(json_list(result.data, "rows")) == 3
    assert _own_statements(statements, "foreign-key") == (1, 1), statements


@pytest.mark.django_db
@pytest.mark.parametrize(
    ("hint", "hooked", "ran"),
    [
        pytest.param(OptimizerHint(), False, (1, 1), id="empty-hint-joins"),
        pytest.param(OptimizerHint.prefetch_related(), False, (2, 1), id="prefetch"),
        pytest.param(
            OptimizerHint.prefetch(Prefetch("shelf", queryset=Shelf.objects.all())),
            False,
            (2, 1),
            id="prefetch-object",
        ),
        pytest.param(OptimizerHint.select_related(), True, (2, 1), id="select-on-a-hooked-target"),
        pytest.param(OptimizerHint.SKIP, False, (4, 3), id="skip-loads-per-row"),
        pytest.param(None, False, (4, 3), id="no-hint-loads-per-row"),
    ],
)
def test_own_resolver_reads_the_row_its_hint_loads(
    *,
    hint: OptimizerHint | None,
    hooked: bool,
    ran: tuple[int, int],
    record_compiled_sql: RecordCompiledSql,
) -> None:
    """Every hint but ``SKIP`` loads the relation's rows at once; without one each row loads its own.

    A target with a ``get_queryset`` is prefetched through that hook in place of the JOIN.
    """
    _seed_own_relations(range(3))
    schema = _own_relation_schema(hint=hint, hooked=hooked)
    statements = record_compiled_sql("library_")

    result = _exec(schema, _own_rows("foreign-key"))

    assert _own_statements(statements, "foreign-key") == ran, statements
    assert json_at(result.data, "rows") == _own_answer("foreign-key")


@pytest.mark.django_db
@pytest.mark.parametrize("owner", ["resolver", "generated"])
@pytest.mark.parametrize(
    "hint",
    [
        pytest.param(OptimizerHint.select_related(), id="select"),
        pytest.param(OptimizerHint(), id="empty-hint"),
    ],
)
def test_a_hint_never_answers_the_key_of_a_row_the_targets_hook_hides(
    hint: OptimizerHint,
    owner: str,
    record_compiled_sql: RecordCompiledSql,
) -> None:
    """The parent row holds a hidden shelf's key, and an id-only selection does not show it.

    The hinted target is prefetched through its hook, so the required relation of the row
    linking to the hidden shelf is an error at that row, whoever resolves the relation.
    """
    _seed_own_relations(range(3))
    _ = Shelf.objects.filter(code="shelf 1").update(topic="hidden")
    schema = _own_relation_schema(hint=hint, owner=owner, hooked=True)
    statements = record_compiled_sql("library_")

    result = _exec(schema, _own_rows("foreign-key"), expect_errors=True)

    assert _own_statements(statements, "foreign-key") == (2, 1), statements
    assert result.data is None
    assert result.errors is not None
    assert [error.get("path") for error in result.errors] == [["rows", 1, "shelf"]]


@pytest.mark.django_db
@pytest.mark.parametrize("owner", ["generated", "base"])
def test_generated_resolver_under_a_select_hint_answers_the_key_off_the_parent_row(
    owner: str,
    record_compiled_sql: RecordCompiledSql,
) -> None:
    """The same hint over the generated resolver still elides the JOIN.

    A field a base class assigns is no override, so its relation has the generated resolver.
    """
    _seed_own_relations(range(3))
    schema = _own_relation_schema(hint=OptimizerHint.select_related(), owner=owner)
    statements = record_compiled_sql("library_")

    result = _exec(schema, _own_rows("foreign-key"))

    assert _own_statements(statements, "foreign-key") == (1, 0), statements
    assert json_at(result.data, "rows") == _own_answer("foreign-key")


@pytest.mark.django_db
@pytest.mark.parametrize(
    ("hint", "ran"),
    [
        pytest.param(OptimizerHint.select_related(), (4, 4), id="joined-row"),
        pytest.param(OptimizerHint.prefetch_related(), (5, 4), id="prefetched-row"),
        pytest.param(
            OptimizerHint.prefetch(Prefetch("shelf", queryset=Shelf.objects.all())),
            (2, 1),
            id="prefetch-object",
        ),
    ],
)
def test_own_resolver_reading_an_unselected_column(
    hint: OptimizerHint,
    ran: tuple[int, int],
    record_compiled_sql: RecordCompiledSql,
) -> None:
    """A planned row holds the selected columns; a hinted ``Prefetch`` holds its queryset's.

    The resolver reads ``topic``, which the document does not select: a row without it loads
    it on its own, one statement per row.
    """
    _seed_own_relations(range(3))
    schema = _own_relation_schema(hint=hint, reads="topic")
    statements = record_compiled_sql("library_")

    result = _exec(schema, _own_rows("foreign-key"))

    assert _own_statements(statements, "foreign-key") == ran, statements
    assert json_at(result.data, "rows") == _own_answer("foreign-key")


@pytest.mark.django_db
def test_nested_fallback_preserves_a_sibling_fk_id_elision_over_http(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """A planned forward-FK sibling still elides after a nested fallback publishes.

    The ``DST_OPTIMIZER_FK_ID_ELISIONS`` union must survive the nested
    fallback pipeline's own publish: a query selecting an elided forward-FK
    (``shelf { id }`` on each book) alongside a fallback nested connection
    resolves with no spurious strictness flag on the FK-id resolver and no extra
    per-row query for the elided FK.
    """
    branch = Branch.objects.create(name="central")
    shelf = Shelf.objects.create(code="A1", branch=branch)
    genre = Genre.objects.create(name="fiction")
    for title in ("apple", "banana"):
        book = Book.objects.create(title=title, shelf=shelf)
        book.genres.add(genre)

    # ``BookType`` exposes its forward FK ``shelf`` (a ``{ id }``-only selection
    # elides it) and the M2M ``genres`` (the fallback nested connection target).
    declare_django_type(
        "ShelfType",
        {
            "Meta": type(
                "Meta",
                (),
                {"model": Shelf, "fields": ("id",), "interfaces": (relay.Node,)},
            ),
        },
    )

    class _GenreFilter(FilterSet):
        class Meta:
            model = Genre
            fields = {"name": ["exact"]}

    declare_django_type(
        "GenreType",
        {
            "Meta": type(
                "Meta",
                (),
                {
                    "model": Genre,
                    "fields": ("id", "name"),
                    "interfaces": (relay.Node,),
                    "filterset_class": _GenreFilter,
                },
            ),
        },
    )
    book_type = _make_type(
        "BookType",
        Book,
        (
            "id",
            "title",
            "shelf",
            "genres",
        ),
    )
    finalize_django_types()

    def _books_in_key_order(_root: object, _info: object) -> djmodels.QuerySet[Book]:
        return Book.objects.order_by("pk")

    query_cls = strawberry.type(
        type(
            "Query",
            (),
            {
                "__annotations__": {"objs": list[book_type]},
                "objs": DjangoListField(book_type, resolver=_books_in_key_order),
            },
        ),
    )
    optimizer = DjangoOptimizerExtension(strictness="warn")
    schema = DjangoSchema(
        query=query_cls,
        config=strawberry_config(),
        extensions=[lambda: optimizer],
    )
    shelf_type = registry.get(Shelf)
    assert shelf_type is not None
    shelf_id = global_id_for(shelf_type, shelf.pk, schema=schema)
    with CaptureQueriesContext(db_connection) as captured, caplog.at_level("WARNING"):
        result = _exec(
            schema,
            '{ objs { title genresConnection(filter: { name: { exact: "fiction" } }) '
            "{ edges { node { name } } } shelf { id } } }",
        )
    assert result.errors is None, result.errors
    assert result.data == {
        "objs": [
            {
                "title": title,
                "genresConnection": {"edges": [{"node": {"name": "fiction"}}]},
                "shelf": {"id": shelf_id},
            }
            for title in ("apple", "banana")
        ],
    }
    assert (
        caplog.messages
        == [
            (
                "Potential N+1 on genres "
                "(not window-planned: selection carries filter/orderBy; resolving per-parent)"
            ),
        ]
        * 2
    )
    assert len(_table_selects(captured, "library_book")) == 1
    shelf_sql = _table_selects(captured, "library_shelf")
    genre_sql = _table_selects(captured, "library_genre")
    assert shelf_sql == []
    assert len(genre_sql) == 2, genre_sql


#: Every genre's books as a nested connection with no ``first``: the planned window is
#: bounded by the executing schema's ``relay_max_results``.
_CAPPED_BOOKS = (
    "{ objs { booksConnection { edges { node { title } } pageInfo { hasNextPage } } } }"
)
_CAPPED_TITLES = [
    "apple",
    "banana",
    "avocado",
    "cherry",
    "date",
]


def _genres_schemas_sharing_one_optimizer(
    strictness: str,
    *caps: int,
    page_caps: bool = False,
) -> tuple[DjangoOptimizerExtension, list[strawberry.Schema]]:
    """One ``objs: [GenreType]`` schema per cap, every one installing the same optimizer.

    Each cap is the schema's ``relay_max_results``, or with ``page_caps`` its resource
    policy's ``max_page_size`` under the default ``relay_max_results``.
    """
    make_django_type("BookType", Book, ("id", "title"))
    genre_type = _make_type("GenreType", Genre, ("id", "name", "books"))
    finalize_django_types()
    query_cls = strawberry.type(
        type(
            "Query",
            (),
            {
                "__annotations__": {"objs": list[genre_type]},
                "objs": DjangoListField(genre_type, resolver=_ordered_genres),
            },
        ),
    )
    optimizer = DjangoOptimizerExtension(strictness=strictness)
    schemas: list[strawberry.Schema] = [
        DjangoSchema(
            error_policy={"enabled": False},
            query=query_cls,
            config=strawberry_config() if page_caps else strawberry_config(relay_max_results=cap),
            resource_policy=ResourcePolicy(max_page_size=cap) if page_caps else None,
            extensions=[lambda: optimizer],
        )
        for cap in caps
    ]
    return optimizer, schemas


def _capped_page(cap: int) -> dict[str, object]:
    """The ``booksConnection`` page a schema capped at ``cap`` serves each genre."""
    return {
        "edges": [{"node": {"title": title}} for title in _CAPPED_TITLES[:cap]],
        "pageInfo": {"hasNextPage": cap < len(_CAPPED_TITLES)},
    }


def _post_capped(schema: strawberry.Schema) -> object:
    """Post ``_CAPPED_BOOKS``: one parent read and ONE batched window, no per-parent read."""
    with _capture_relations():
        result = _exec(schema, _CAPPED_BOOKS)
    assert result.data is not None
    _assert_same_partitions(result.data)
    return json_at(result.data, "objs", 0, "booksConnection")


@pytest.mark.django_db
@pytest.mark.parametrize("strictness", ["off", "raise"])
@pytest.mark.parametrize(
    ("first_cap", "second_cap"),
    [(2, 4), (4, 2)],
    ids=["smaller-cap-first", "larger-cap-first"],
)
def test_one_optimizer_on_two_schemas_plans_each_schemas_own_window(
    strictness: str,
    first_cap: int,
    second_cap: int,
) -> None:
    """A plan cached for one schema's window never serves a schema with another cap.

    The nested connection carries no ``first``, so its planned window is the
    executing schema's ``relay_max_results``. Served from the other schema's plan
    the window would be unservable: one read per parent under ``"off"``, an
    "Unplanned N+1" refusal with no data under ``"raise"``. Each request instead
    reads its children in one window, answers its own cap and builds its own plan.
    """
    _seed_window_books(_CAPPED_TITLES)
    optimizer, (first, second) = _genres_schemas_sharing_one_optimizer(
        strictness,
        first_cap,
        second_cap,
    )

    assert _post_capped(first) == _capped_page(first_cap)
    assert _post_capped(second) == _capped_page(second_cap)
    assert (optimizer.cache_info().hits, optimizer.cache_info().misses) == (0, 2)
    assert optimizer.cache_info().size == 2


@pytest.mark.django_db
@pytest.mark.parametrize("strictness", ["off", "raise"])
@pytest.mark.parametrize(
    ("first_cap", "second_cap"),
    [(2, 4), (4, 2)],
    ids=["smaller-cap-first", "larger-cap-first"],
)
def test_one_optimizer_on_two_schemas_plans_each_resource_policies_own_window(
    strictness: str,
    first_cap: int,
    second_cap: int,
) -> None:
    """A plan cached under one schema's page cap never serves a schema with another.

    Both schemas keep the default ``relay_max_results``; their resource policies'
    ``max_page_size`` bounds the window instead, so the same plan-sharing would
    leave one schema's window unservable on the other.
    """
    _seed_window_books(_CAPPED_TITLES)
    optimizer, (first, second) = _genres_schemas_sharing_one_optimizer(
        strictness,
        first_cap,
        second_cap,
        page_caps=True,
    )

    assert _post_capped(first) == _capped_page(first_cap)
    assert _post_capped(second) == _capped_page(second_cap)
    assert (optimizer.cache_info().hits, optimizer.cache_info().misses) == (0, 2)
    assert optimizer.cache_info().size == 2


@pytest.mark.django_db
def test_one_optimizer_on_two_identically_configured_schemas_keeps_their_plans_apart() -> None:
    """Two schemas with the same settings still build one plan each, by design.

    A plan is keyed by the schema that executes it, not by a digest of its
    settings: the planner reads the schema's published names and type map as well
    as its caps, so no subset of settings can vouch that two schemas plan alike.
    """
    _seed_window_books(_CAPPED_TITLES)
    optimizer, (first, second) = _genres_schemas_sharing_one_optimizer("raise", 4, 4)

    assert _post_capped(first) == _post_capped(second) == _capped_page(4)
    assert (optimizer.cache_info().hits, optimizer.cache_info().misses) == (0, 2)
    assert optimizer.cache_info().size == 2


@pytest.mark.django_db
@pytest.mark.parametrize("strictness", ["off", "raise"])
def test_a_second_request_on_one_schema_reuses_its_cached_plan(strictness: str) -> None:
    """The executing schema keys its plans by an identity stable across its requests."""
    _seed_window_books(_CAPPED_TITLES)
    optimizer, (schema,) = _genres_schemas_sharing_one_optimizer(strictness, 2)

    assert _post_capped(schema) == _post_capped(schema) == _capped_page(2)
    assert (optimizer.cache_info().hits, optimizer.cache_info().misses) == (1, 1)
    assert optimizer.cache_info().size == 1


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize(
    ("first_cap", "second_cap"),
    [(2, 4), (4, 2)],
    ids=["smaller-cap-first", "larger-cap-first"],
)
async def test_one_optimizer_on_two_schemas_plans_each_schemas_own_window_async(
    record_compiled_sql: RecordCompiledSql,
    first_cap: int,
    second_cap: int,
) -> None:
    """The asynchronous view keys its cached plans by the executing schema too.

    Two guards keep the windows apart here, each alone: the plan-cache key holds the
    operation's connection cap and the executing schema's token
    (``django_strawberry_framework/optimizer/extension.py::DjangoOptimizerExtension._build_cache_key``),
    and the two schemas differ in both.
    """
    await sync_to_async(_seed_window_books)(_CAPPED_TITLES)
    optimizer, (first, second) = await sync_to_async(_genres_schemas_sharing_one_optimizer)(
        "raise",
        first_cap,
        second_cap,
    )
    children = record_compiled_sql('FROM "library_book"')

    first_result = await _exec_async(first, _CAPPED_BOOKS)
    second_result = await _exec_async(second, _CAPPED_BOOKS)

    assert (first_result.errors, second_result.errors) == (None, None)
    _assert_same_partitions(first_result.data)
    _assert_same_partitions(second_result.data)
    assert [
        json_at(first_result.data, "objs", 0, "booksConnection"),
        json_at(second_result.data, "objs", 0, "booksConnection"),
    ] == [_capped_page(first_cap), _capped_page(second_cap)]
    assert len(children) == 2, children
    assert all("ROW_NUMBER() OVER" in sql.upper() for sql in children), children
    assert (optimizer.cache_info().hits, optimizer.cache_info().misses) == (0, 2)


@pytest.mark.django_db
@pytest.mark.parametrize("strictness", ["off", "raise"])
def test_a_per_operation_resource_policy_plans_each_operations_window(strictness: str) -> None:
    """A policy a plain schema builds per operation keys the plan by its page cap.

    One plain ``strawberry.Schema`` installs the resource-policy extension through a
    factory whose ``max_page_size`` changes between two operations. The planned
    window bakes the operation's cap, so the second operation plans its own window
    instead of reusing the first's, which its cap could not serve.
    """
    _seed_window_books(_CAPPED_TITLES)
    page_cap = {"value": 2}
    make_django_type("BookType", Book, ("id", "title"))
    genre_type = _make_type("GenreType", Genre, ("id", "name", "books"))
    finalize_django_types()
    query_cls = strawberry.type(
        type(
            "Query",
            (),
            {
                "__annotations__": {"objs": list[genre_type]},
                "objs": DjangoListField(genre_type, resolver=_ordered_genres),
            },
        ),
    )
    optimizer = DjangoOptimizerExtension(strictness=strictness)
    schema = strawberry.Schema(
        query=query_cls,
        config=strawberry_config(),
        extensions=[
            lambda: DjangoResourcePolicyExtension(
                policy=ResourcePolicy(max_page_size=page_cap["value"]),
            ),
            lambda: optimizer,
        ],
    )

    assert _post_capped(schema) == _capped_page(2)
    page_cap["value"] = 4
    assert _post_capped(schema) == _capped_page(4)
    page_cap["value"] = 2
    assert _post_capped(schema) == _capped_page(2)
    assert (optimizer.cache_info().hits, optimizer.cache_info().misses) == (1, 2)
    assert optimizer.cache_info().size == 2


class _SwappedTitleConverter(NameConverter):
    """Publish ``title`` as ``subtitle`` and ``subtitle`` as ``title``."""

    @override
    def apply_naming_config(self, name: str) -> str:
        converted = super().apply_naming_config(name)
        return {"title": "subtitle", "subtitle": "title"}.get(converted, converted)


def _ordered_books_root(_root: object, _info: strawberry.Info) -> djmodels.QuerySet[Book]:
    """Every book in pk order."""
    return Book.objects.order_by("pk")


def _books_schemas_sharing_one_optimizer(
    strictness: str,
) -> tuple[DjangoOptimizerExtension, strawberry.Schema, strawberry.Schema]:
    """A ``books`` list published by the default converter and by a swapping one."""
    branch = Branch.objects.create(name="central")
    shelf = Shelf.objects.create(code="A1", branch=branch)
    for index in range(3):
        Book.objects.create(title=f"T{index}", subtitle=f"S{index}", shelf=shelf)
    book_type = make_django_type("BookType", Book, ("id", "title", "subtitle"), node=False)
    finalize_django_types()
    query_cls = strawberry.type(
        type(
            "Query",
            (),
            {
                "__annotations__": {"books": list[book_type]},
                "books": DjangoListField(book_type, resolver=_ordered_books_root),
            },
        ),
    )
    optimizer = DjangoOptimizerExtension(strictness=strictness)
    default, swapped = (
        DjangoSchema(
            error_policy={"enabled": False},
            query=query_cls,
            config=config,
            extensions=[lambda: optimizer],
        )
        for config in (
            strawberry_config(),
            strawberry_config(name_converter=_SwappedTitleConverter()),
        )
    )
    return optimizer, default, swapped


#: What each schema answers for each document: the swapped schema publishes the
#: ``subtitle`` column as ``title`` and the ``title`` column as ``subtitle``.
_PUBLISHED_COLUMNS = {
    ("default", "title"): "T",
    ("default", "subtitle"): "S",
    ("swapped", "title"): "S",
    ("swapped", "subtitle"): "T",
}


@pytest.mark.django_db
@pytest.mark.parametrize("strictness", ["off", "raise"])
@pytest.mark.parametrize("field", ["title", "subtitle"])
@pytest.mark.parametrize("order", [("default", "swapped"), ("swapped", "default")], ids="-".join)
def test_one_optimizer_on_two_schemas_reads_each_schemas_published_names(
    strictness: str,
    field: str,
    order: tuple[str, str],
) -> None:
    """A plan built under one schema's published names never answers another schema.

    The two schemas publish the same two columns under each other's names, so the
    same document selects a different column on each. Each request reads the
    column its own schema published, in one statement.
    """
    optimizer, default, swapped = _books_schemas_sharing_one_optimizer(strictness)
    schemas = {"default": default, "swapped": swapped}

    observed: list[tuple[object, int]] = []
    for name in order:
        with CaptureQueriesContext(db_connection) as captured:
            result = _exec(schemas[name], f"{{ books {{ {field} }} }}")
        observed.append((result.data, len(_table_selects(captured, "library_book"))))
    assert observed == [
        (
            {
                "books": [
                    {field: f"{_PUBLISHED_COLUMNS[name, field]}{index}"} for index in range(3)
                ],
            },
            1,
        )
        for name in order
    ]
    assert (optimizer.cache_info().hits, optimizer.cache_info().misses) == (0, 2)


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("order", [("default", "swapped"), ("swapped", "default")], ids="-".join)
async def test_one_optimizer_on_two_schemas_reads_each_schemas_published_names_async(
    record_compiled_sql: RecordCompiledSql,
    order: tuple[str, str],
) -> None:
    """The asynchronous view reads each schema's own published names too."""
    optimizer, default, swapped = await sync_to_async(_books_schemas_sharing_one_optimizer)(
        "raise",
    )
    schemas = {"default": default, "swapped": swapped}
    books = record_compiled_sql('FROM "library_book"')

    observed: list[tuple[object, object]] = []
    for name in order:
        result = await _exec_async(schemas[name], "{ books { title } }")
        observed.append((result.errors, result.data))
    assert observed == [
        (
            None,
            {
                "books": [
                    {"title": f"{_PUBLISHED_COLUMNS[name, 'title']}{index}"} for index in range(3)
                ],
            },
        )
        for name in order
    ]
    assert len(books) == 2, books
    assert (optimizer.cache_info().hits, optimizer.cache_info().misses) == (0, 2)


_LOANS_BY_PARENT_TYPE = """
query($kind: String!) {
  %s(kind: $kind) {
    ... on BookType { loansConnection { edges { node { note patron { id } } } } }
    ... on PatronType { loansConnection { edges { node { note patron { id name } } } } }
  }
}
"""


def _book_or_patron_schema() -> tuple[DjangoOptimizerExtension, strawberry.Schema]:
    """Build ``parent(kind:)`` / ``parentAsync(kind:)`` roots over a ``Book | Patron`` union.

    Both members reach one response path, ``parent.loansConnection``, with their own
    selections, and no type declares ``get_queryset``, so each plan is cacheable and
    the book's ``patron { id }`` selection is served by FK-id elision. ``parentAsync`` is
    the same root for the asynchronous view.
    """
    book_type = make_django_type("BookType", Book, ("id", "title", "loans"))
    patron_type = make_django_type("PatronType", Patron, ("id", "name", "loans"))
    make_django_type(
        "LoanType",
        Loan,
        (
            "id",
            "note",
            "book",
            "patron",
        ),
    )
    finalize_django_types()
    parent = Annotated[book_type | patron_type, strawberry.union("BookOrPatron")]

    def _parent(kind: str) -> object:
        return (Book if kind == "book" else Patron).objects.order_by("pk").first()

    async def _parent_async(kind: str) -> object:
        return await (Book if kind == "book" else Patron).objects.order_by("pk").afirst()

    query_cls = strawberry.type(
        type(
            "Query",
            (),
            {
                "__annotations__": {"parent": parent, "parent_async": parent},
                "parent": strawberry.field(resolver=_parent),
                "parent_async": strawberry.field(resolver=_parent_async),
            },
        ),
    )
    optimizer = DjangoOptimizerExtension()
    return optimizer, DjangoSchema(
        error_policy={"enabled": False},
        query=query_cls,
        config=strawberry_config(),
        extensions=[lambda: optimizer],
    )


def _seed_one_loan() -> None:
    """One ``Patron`` named ``Ada`` borrowing one book."""
    shelf = Shelf.objects.create(code="A1", branch=Branch.objects.create(name="central"))
    book = Book.objects.create(title="t1", shelf=shelf)
    Loan.objects.create(book=book, patron=Patron.objects.create(name="Ada"), note="n1")


def _loan_patron_names(result: GraphQLResponse, root: str, kind: str) -> object:
    """Return each loan's ``patron.name`` for a patron, the loan count for a book."""
    assert result.errors is None, result.errors
    patrons = [
        json_at(edge, "node", "patron")
        for edge in json_list(result.data, root, "loansConnection", "edges")
    ]
    return [json_at(patron, "name") for patron in patrons] if kind == "patron" else len(patrons)


@pytest.mark.django_db
def test_a_union_members_selections_under_one_path_never_share_a_cached_plan() -> None:
    """A plan cached for one union member is never served to the other under the same path.

    The book's plan elides ``patron { id }`` to the loan's key column; the patron
    branch selects ``patron { id name }``. Served the book's cached plan, the patron
    branch read a key-only stub and answered ``name: ""``. Each member caches its own
    plan, and a repeated patron request reuses the patron's.
    """
    _seed_one_loan()
    optimizer, schema = _book_or_patron_schema()
    query = _LOANS_BY_PARENT_TYPE % "parent"
    with _MOUNT.serving(schema):
        names = [
            _loan_patron_names(
                TestClient().query(
                    query,
                    {"kind": kind},
                    assert_no_errors=False,
                    url="/graphql-relation-connections/",
                ),
                "parent",
                kind,
            )
            for kind in ("book", "patron", "patron")
        ]
    assert names == [1, ["Ada"], ["Ada"]]
    assert (optimizer.cache_info().hits, optimizer.cache_info().misses) == (1, 2)


@pytest.mark.django_db(transaction=True)
async def test_a_union_members_selections_under_one_path_never_share_a_cached_plan_async() -> None:
    """The asynchronous view plans each union member's selection under one path for itself."""
    await sync_to_async(_seed_one_loan)()
    optimizer, schema = await sync_to_async(_book_or_patron_schema)()
    query = _LOANS_BY_PARENT_TYPE % "parentAsync"
    names: list[object] = []
    with _MOUNT.serving(schema):
        for kind in ("book", "patron", "patron"):
            result = await AsyncTestClient().query(
                query,
                {"kind": kind},
                assert_no_errors=False,
                url="/graphql-relation-connections-async/",
            )
            names.append(_loan_patron_names(result, "parentAsync", kind))
    assert names == [1, ["Ada"], ["Ada"]]
    assert (optimizer.cache_info().hits, optimizer.cache_info().misses) == (1, 2)

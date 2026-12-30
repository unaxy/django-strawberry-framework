"""Live ``/graphql/`` coverage for routed nested-fetch strategy selection.

Postgres-marked rows pin per-field ``OptimizerHint.strategy`` overrides over
HTTP: a windowed hint under a lateral extension default emits no
``CROSS JOIN LATERAL``, and a lateral hint under a windowed default emits one.
SQLite rows pin the auto fallback's window SQL, a per-field windowed hint
that wins over a refusing extension default (OVER cannot come from the
default), an extension's own strategy planning connections at every depth, a
``.distinct()`` child that refuses the window, a ``Prefetch`` hint on a
connection field refused instead of silently dropped, a default manager whose
rows change between requests, and an unhashable custom-scalar variable that
still shares one plan-cache identity across requests.
"""

import logging
from collections.abc import Callable, Iterator
from typing import NewType, TypeAlias

import pytest
import strawberry
from apps.library.models import (
    Annotation,
    AnnotationManager,
    Book,
    Branch,
    Genre,
    Patron,
    PatronProfile,
    Shelf,
)
from apps.products import services
from apps.products.models import Category
from debug_toolbar.toolbar import debug_toolbar_urls
from django.db import connection
from django.db.models import Manager, Prefetch, QuerySet
from django.test import override_settings
from django.test.utils import CaptureQueriesContext
from graphql_client import (
    JSONObject,
    SchemaMount,
    assert_graphql_success,
    json_list,
    json_str,
    middleware_without_debug_toolbar,
)
from strategy_schemas import build_strategy_schema, make_django_type
from strawberry import relay

from django_strawberry_framework import (
    DjangoListField,
    DjangoOptimizerExtension,
    DjangoSchema,
    DjangoType,
    OptimizerHint,
    finalize_django_types,
    strawberry_config,
)
from django_strawberry_framework.optimizer import logger as optimizer_logger
from django_strawberry_framework.optimizer.nested_fetch import (
    WINDOWED_STRATEGY,
    NestedConnectionRequest,
    StrategySelection,
)
from django_strawberry_framework.optimizer.nested_planner import _emit_index_advisory
from django_strawberry_framework.optimizer.plans import OptimizationPlan
from django_strawberry_framework.registry import registry
from django_strawberry_framework.testing import TestClient

pytestmark = pytest.mark.urls(__name__)

_MOUNT = SchemaMount(__name__, "graphql/")
urlpatterns = [*_MOUNT.urlpatterns, *debug_toolbar_urls()]


@pytest.fixture
def install_auto_strategy_schema(
    private_registry: None,
) -> Iterator[None]:
    """Install a minimal library graph whose nested queryset is lateral-capable."""
    del private_registry  # The dependency clears before holder declarations.
    registry.clear()
    make_django_type(
        "AutoBookType",
        Book,
        ("id", "title"),
        meta_extra={"connection": {"total_count": True}},
    )
    shelf_type = make_django_type("AutoShelfType", Shelf, ("id", "code", "books"))
    finalize_django_types()
    query_type = strawberry.type(
        type(
            "AutoStrategyQuery",
            (),
            {
                "__annotations__": {"shelves": list[shelf_type]},
                "shelves": DjangoListField(shelf_type),
            },
        ),
    )
    _MOUNT.schema = build_strategy_schema(
        query_type,
        "auto",
        schema_class=DjangoSchema,
    )
    yield
    _MOUNT.schema = None


def _auto_strategy_windowed_sql() -> str:
    """Page each shelf's books under the auto strategy; return the one windowed statement.

    The bookless shelf is the parent no window row partitions under: its page is
    empty with a zero count, never another parent's rows.
    """
    branch = Branch.objects.create(name="Auto strategy", city="Boston")
    shelf = Shelf.objects.create(code="AUTO", topic="Routing", branch=branch)
    Shelf.objects.create(code="EMPTY", topic="Routing", branch=branch)
    for title in ("a", "b", "c"):
        Book.objects.create(title=title, shelf=shelf)

    document = """
        query {
          shelves {
            code
            booksConnection(first: 2) {
              edges { node { title } }
              totalCount
              pageInfo { hasNextPage }
            }
          }
        }
        """
    with CaptureQueriesContext(connection) as captured:
        response = TestClient().query(document)

    assert response.data is not None
    assert sorted(json_list(response.data, "shelves"), key=lambda row: json_str(row, "code")) == [
        {
            "code": "AUTO",
            "booksConnection": {
                "edges": [{"node": {"title": "a"}}, {"node": {"title": "b"}}],
                "totalCount": 3,
                "pageInfo": {"hasNextPage": True},
            },
        },
        {
            "code": "EMPTY",
            "booksConnection": {"edges": [], "totalCount": 0, "pageInfo": {"hasNextPage": False}},
        },
    ]
    book_sql = [
        entry["sql"] for entry in captured.captured_queries if "library_book" in entry["sql"]
    ]
    windowed = [sql for sql in book_sql if "OVER (" in sql]
    assert len(windowed) == 1, book_sql
    return windowed[0]


@pytest.mark.pg
@pytest.mark.django_db
@pytest.mark.usefixtures("install_auto_strategy_schema")
@pytest.mark.usefixtures("private_registry")
def test_auto_strategy_runs_lateral_on_postgresql_and_pages_truthfully_over_http() -> None:
    """Auto runs the native lateral body on PostgreSQL, with truthful page metadata.

    One branch per parent id: the prefetch ``IN`` list became the lateral parent
    relation. Every other backend runs the windowed body:
    ``test_auto_strategy_windows_off_postgresql_and_pages_truthfully_over_http``.
    """
    windowed = _auto_strategy_windowed_sql()

    assert "CROSS JOIN LATERAL" in windowed, windowed
    assert '"library_book"."shelf_id" = ("__dst_parents"."shelf_id")' in windowed, windowed
    assert '"library_book"."shelf_id" IN (' not in windowed, windowed


@pytest.mark.skipif(
    connection.vendor == "postgresql",
    reason="PostgreSQL runs the lateral body its own row pins",
)
@pytest.mark.django_db
@pytest.mark.usefixtures("install_auto_strategy_schema")
@pytest.mark.usefixtures("private_registry")
def test_auto_strategy_windows_off_postgresql_and_pages_truthfully_over_http() -> None:
    """Auto runs the windowed body off PostgreSQL, with truthful page metadata.

    PostgreSQL runs the lateral body instead:
    ``test_auto_strategy_runs_lateral_on_postgresql_and_pages_truthfully_over_http``.
    """
    windowed = _auto_strategy_windowed_sql()

    assert "PARTITION BY" in windowed, windowed
    assert "LATERAL" not in windowed, windowed


@pytest.fixture
def install_unhashable_set_scalar_cache_schema(
    private_registry: None,
) -> Iterator[DjangoOptimizerExtension]:
    """Install a live schema whose custom scalar parser returns a ``set``."""
    del private_registry  # The dependency clears before holder declarations.
    registry.clear()

    class SetCacheCategoryType(DjangoType):
        class Meta:
            model = Category
            fields = ("id", "name")

    SetValue = NewType("SetValue", set[str])
    set_scalar = strawberry.scalar(
        name="SetValue",
        serialize=sorted,
        parse_value=set,
    )

    @strawberry.type
    class Misc:
        @strawberry.field
        def logs(self, after: SetValue) -> list[str]:
            return sorted(after)

    @strawberry.type
    class Query:
        objs: list[SetCacheCategoryType] = DjangoListField(SetCacheCategoryType)

        @strawberry.field
        def misc(self) -> Misc:
            return Misc()

    finalize_django_types()
    optimizer = DjangoOptimizerExtension()
    _MOUNT.schema = DjangoSchema(
        query=Query,
        config=strawberry_config(extra_scalar_map={SetValue: set_scalar}),
        extensions=[lambda: optimizer],
    )
    yield optimizer
    _MOUNT.schema = None


@pytest.mark.django_db
@pytest.mark.usefixtures("private_registry")
def test_repeated_live_query_shares_plan_cache_for_unhashable_set_scalar(
    install_unhashable_set_scalar_cache_schema: DjangoOptimizerExtension,
) -> None:
    """A ``set``-valued custom scalar is frozen structurally, so two requests share one plan.

    The sibling ``EqualityBomb`` row is the opaque-identity miss; this is the
    must-not: a library-owned container freeze still hits the cache. Returning
    the raw set from the freezer would ``TypeError`` inside the plan-key
    ``frozenset``.
    """
    services.seed_data(1)
    query = """
        query Q($x: SetValue!) {
          objs { name }
          misc { logs(after: $x) }
        }
    """

    first = TestClient().query(query, variables={"x": ["b", "a"]})
    second = TestClient().query(query, variables={"x": ["a", "b"]})

    assert first.data is not None
    assert second.data is not None
    assert first.data["misc"]["logs"] == ["a", "b"]
    assert second.data["misc"]["logs"] == ["a", "b"]
    assert install_unhashable_set_scalar_cache_schema.cache_info().misses == 1
    assert install_unhashable_set_scalar_cache_schema.cache_info().hits == 1
    assert install_unhashable_set_scalar_cache_schema.cache_info().size == 1


_HINT_PAGE_DOCUMENT = """
query {
  shelves {
    code
    booksConnection(first: 2) {
      edges { node { title } }
    }
  }
}
"""

#: One shelf's nested ``booksConnection`` window: ``edges`` of ``{"node": {"title": ...}}``.
_HintPage: TypeAlias = dict[str, list[dict[str, dict[str, str]]]]

_HINT_PAGE_DATA: dict[str, list[dict[str, str | _HintPage]]] = {
    "shelves": [
        {
            "code": "A",
            "booksConnection": {
                "edges": [{"node": {"title": "a0"}}, {"node": {"title": "a1"}}],
            },
        },
        {
            "code": "B",
            "booksConnection": {
                "edges": [{"node": {"title": "b0"}}],
            },
        },
        {
            "code": "C",
            "booksConnection": {
                "edges": [],
            },
        },
    ],
}


def _by_code(data: object) -> JSONObject:
    """``data`` with its shelves by code: their list declares no order, each page keeps its own."""
    shelves = json_list(data, "shelves")
    return {"shelves": sorted(shelves, key=lambda shelf: json_str(shelf, "code"))}


@pytest.fixture
def annotations_optimizer(
    private_registry: None,
) -> Iterator[DjangoOptimizerExtension]:
    """Install a live schema of patron profiles and their annotations."""
    del private_registry  # The dependency clears before holder declarations.
    registry.clear()
    make_django_type("ManagedAnnotationType", Annotation, ("id", "body"))
    profile_type = make_django_type(
        "ManagedProfileType",
        PatronProfile,
        ("annotations",),
        meta_extra={"relation_shapes": {"annotations": "both"}},
    )
    finalize_django_types()
    query_type = strawberry.type(
        type(
            "ManagedProfileQuery",
            (),
            {
                "__annotations__": {"profiles": list[profile_type]},
                "profiles": DjangoListField(profile_type),
            },
        ),
    )
    optimizer = DjangoOptimizerExtension()
    _MOUNT.schema = DjangoSchema(
        query=query_type,
        config=strawberry_config(),
        extensions=[lambda: optimizer],
    )
    yield optimizer
    _MOUNT.schema = None


def _listed_annotation(body: str) -> object:
    return {"annotations": [{"body": body}]}


def _paged_annotation(body: str) -> object:
    return {"annotationsConnection": {"edges": [{"node": {"body": body}}]}}


@pytest.mark.django_db
@pytest.mark.usefixtures("private_registry")
@pytest.mark.parametrize(
    ("selection", "answer"),
    [
        ("annotations { body }", _listed_annotation),
        ("annotationsConnection { edges { node { body } } }", _paged_annotation),
    ],
    ids=["list", "connection"],
)
def test_a_default_managers_rows_are_read_again_by_each_request(
    annotations_optimizer: DjangoOptimizerExtension,
    monkeypatch: pytest.MonkeyPatch,
    selection: str,
    answer: Callable[[str], object],
) -> None:
    """A nested relation answers the rows its default manager admits now, not at the last plan.

    The manager's ``get_queryset`` stands for one that reads the current tenant or the
    clock: it admits another annotation on the second request.
    """
    profile = PatronProfile.objects.create(patron=Patron.objects.create(name="Ada"))
    _ = Annotation.objects.create(profile=profile, body="first")
    _ = Annotation.objects.create(profile=profile, body="second")
    admitted = ["first"]

    def get_queryset(manager: Manager[Annotation]) -> QuerySet[Annotation]:
        return Manager[Annotation].get_queryset(manager).filter(body__in=admitted)

    monkeypatch.setattr(AnnotationManager, "get_queryset", get_queryset)
    document = f"{{ profiles {{ {selection} }} }}"

    before = TestClient().query(document)
    admitted[:] = ["second"]
    after = TestClient().query(document)

    assert before.data == {"profiles": [answer("first")]}
    assert after.data == {"profiles": [answer("second")]}
    assert annotations_optimizer.cache_info().size == 0


def _seed_hint_shelf() -> None:
    """Three shelves with 5, 1 and 0 books.

    More than one parent keeps the nested page off the single-parent fetch
    (``django_strawberry_framework/optimizer/single_parent_fetch.py``), whose
    SQL carries neither a window nor a lateral join, and the uneven counts make
    ``first: 2`` a real bounded page on one parent only.
    """
    branch = Branch.objects.create(name="Hint strategy", city="Boston")
    shelf_a = Shelf.objects.create(code="A", topic="Strategy", branch=branch)
    shelf_b = Shelf.objects.create(code="B", topic="Strategy", branch=branch)
    Shelf.objects.create(code="C", topic="Strategy", branch=branch)
    for index in range(5):
        Book.objects.create(title=f"a{index}", shelf=shelf_a)
    Book.objects.create(title="b0", shelf=shelf_b)


def _book_sql(captured: CaptureQueriesContext) -> list[str]:
    """Captured statements that touch ``library_book`` (the nested child table)."""
    return [entry["sql"] for entry in captured.captured_queries if "library_book" in entry["sql"]]


@pytest.fixture
def install_hinted_strategy_schema(
    private_registry: None,
) -> Iterator[Callable[[StrategySelection, OptimizerHint], None]]:
    """Install a library graph whose ``booksConnection`` carries a strategy hint."""
    del private_registry  # The dependency clears before holder declarations.

    def _install(default_strategy: StrategySelection, books_hint: OptimizerHint) -> None:
        registry.clear()
        make_django_type(
            "HintBookType",
            Book,
            ("id", "title"),
            meta_extra={"connection": {"total_count": True}},
        )
        shelf_type = make_django_type(
            "HintShelfType",
            Shelf,
            ("id", "code", "books"),
            meta_extra={"optimizer_hints": {"books": books_hint}},
        )
        finalize_django_types()
        query_type = strawberry.type(
            type(
                "HintStrategyQuery",
                (),
                {
                    "__annotations__": {"shelves": list[shelf_type]},
                    "shelves": DjangoListField(shelf_type),
                },
            ),
        )
        _MOUNT.schema = build_strategy_schema(
            query_type,
            default_strategy,
            schema_class=DjangoSchema,
        )

    yield _install
    _MOUNT.schema = None


class _RefusingNestedStrategy:
    """Extension default that never accepts a nested connection plan.

    A windowed per-field hint must still emit ``OVER (``; if the hint is
    ignored, the refusing default leaves per-parent fallback SQL with no window.
    """

    name = "refusing"

    def plan(self, _request: NestedConnectionRequest, _plan: OptimizationPlan) -> bool:
        return False


@pytest.mark.django_db
@pytest.mark.usefixtures("private_registry")
def test_per_field_strategy_hint_windowed_emits_over_when_the_default_refuses(
    install_hinted_strategy_schema: Callable[[StrategySelection, OptimizerHint], None],
) -> None:
    """``OptimizerHint.strategy("windowed")`` plans ``ROW_NUMBER() OVER`` on SQLite.

    Postgres HTTP rows pin the same branch against LATERAL; this row is the
    SQLite pin and the must-not (a refusing extension default cannot be the
    source of the window).
    """
    _seed_hint_shelf()
    install_hinted_strategy_schema(_RefusingNestedStrategy(), OptimizerHint.strategy("windowed"))

    with CaptureQueriesContext(connection) as captured:
        response = TestClient().query(_HINT_PAGE_DOCUMENT)

    assert _by_code(response.data) == _HINT_PAGE_DATA
    book_sql = _book_sql(captured)
    assert any("OVER (" in sql and "PARTITION BY" in sql for sql in book_sql), book_sql
    windowed = [sql for sql in book_sql if "OVER (" in sql]
    assert len(windowed) == 1, book_sql


class _RecordingStrategy:
    """A windowed extension default that names the relations it plans; its truth value is false."""

    name = "recording"

    def __init__(self) -> None:
        self.planned: list[str] = []

    def __bool__(self) -> bool:
        return False

    def plan(self, request: NestedConnectionRequest, plan: OptimizationPlan) -> bool:
        self.planned.append(request.relation_field_name)
        return WINDOWED_STRATEGY.plan(request, plan)


_PAGED_BOOKS = "booksConnection(first: 1) { edges { node { title } } }"


@pytest.mark.django_db
@pytest.mark.usefixtures("private_registry")
@pytest.mark.parametrize(
    ("selection", "lookups", "planned"),
    [
        (
            f"shelvesConnection(first: 1) {{ edges {{ node {{ code {_PAGED_BOOKS} }} }} }}",
            [],
            ["books", "shelves"],
        ),
        (f"shelves {{ code {_PAGED_BOOKS} }}", [], ["books"]),
        # The view's own ``Prefetch`` supplies the shelves, so the plan is walked a second time.
        (
            "shelvesConnection(first: 1) { edges { node { code } } }",
            [Prefetch("shelves", queryset=Shelf.objects.filter(topic="Strategy"))],
            ["shelves"] * 2,
        ),
    ],
    ids=["below-a-connection", "below-a-list", "over-a-supplied-relation"],
)
def test_the_extension_strategy_plans_every_nested_connection(
    monkeypatch: pytest.MonkeyPatch,
    selection: str,
    lookups: list[Prefetch[str]],
    planned: list[str],
) -> None:
    """The extension's strategy plans a connection at any depth, whatever its truth value."""
    for name in ("one", "two"):
        branch = Branch.objects.create(name=name, city="Boston")
        shelf = Shelf.objects.create(code=f"{name}-shelf", topic="Strategy", branch=branch)
        Book.objects.create(title=f"{name}-book", shelf=shelf)
    registry.clear()
    make_django_type("RecordedBookType", Book, ("id", "title"))
    make_django_type("RecordedShelfType", Shelf, ("id", "code", "books"))
    branch_type = make_django_type(
        "RecordedBranchType",
        Branch,
        ("id", "name", "shelves"),
        meta_extra={"relation_shapes": {"shelves": "both"}},
    )
    finalize_django_types()

    def resolve_branches(_root: object, _info: object) -> QuerySet[Branch]:
        return Branch.objects.order_by("pk").prefetch_related(*lookups)

    query_type = strawberry.type(
        type(
            "RecordedStrategyQuery",
            (),
            {
                "__annotations__": {"branches": list[branch_type]},
                "branches": DjangoListField(branch_type, resolver=resolve_branches),
            },
        ),
    )
    strategy = _RecordingStrategy()
    schema = build_strategy_schema(query_type, strategy, schema_class=DjangoSchema)
    monkeypatch.setattr(_MOUNT, "schema", schema)

    response = TestClient().query(f"{{ branches {{ name {selection} }} }}")

    assert [json_str(row, "name") for row in json_list(response.data, "branches")] == [
        "one",
        "two",
    ]
    assert strategy.planned == planned


@pytest.mark.django_db
@pytest.mark.pg
@pytest.mark.usefixtures("private_registry")
def test_per_field_strategy_hint_windowed_under_lateral_default_skips_lateral_over_http(
    install_hinted_strategy_schema: Callable[[StrategySelection, OptimizerHint], None],
) -> None:
    """``OptimizerHint.strategy("windowed")`` wins over a lateral extension default."""
    _seed_hint_shelf()
    install_hinted_strategy_schema("lateral", OptimizerHint.strategy("windowed"))

    with CaptureQueriesContext(connection) as captured:
        response = TestClient().query(_HINT_PAGE_DOCUMENT)

    assert _by_code(response.data) == _HINT_PAGE_DATA
    book_sql = _book_sql(captured)
    assert book_sql, captured.captured_queries
    assert any("OVER (" in sql and "PARTITION BY" in sql for sql in book_sql), book_sql
    assert all("LATERAL" not in sql for sql in book_sql), book_sql


@pytest.mark.django_db
@pytest.mark.pg
@pytest.mark.usefixtures("private_registry")
def test_per_field_strategy_hint_lateral_under_windowed_default_emits_lateral_over_http(
    install_hinted_strategy_schema: Callable[[StrategySelection, OptimizerHint], None],
) -> None:
    """``OptimizerHint.strategy("lateral")`` wins over a windowed extension default."""
    _seed_hint_shelf()
    install_hinted_strategy_schema("windowed", OptimizerHint.strategy("lateral"))

    with CaptureQueriesContext(connection) as captured:
        response = TestClient().query(_HINT_PAGE_DOCUMENT)

    assert _by_code(response.data) == _HINT_PAGE_DATA
    book_sql = _book_sql(captured)
    assert book_sql, captured.captured_queries
    assert any("CROSS JOIN LATERAL" in sql for sql in book_sql), book_sql
    assert any("LATERAL" in sql for sql in book_sql), book_sql


@pytest.fixture
def install_distinct_child_schema(
    private_registry: None,
) -> Iterator[None]:
    """Install a library graph whose nested book queryset is ``.distinct()``."""
    del private_registry  # The dependency clears before holder declarations.

    def _distinct(
        _cls: type[DjangoType],
        queryset: QuerySet[Book],
        _info: strawberry.Info[object, object],
        **_kwargs: object,
    ) -> QuerySet[Book]:
        return queryset.distinct()

    registry.clear()
    make_django_type(
        "DistinctBookType",
        Book,
        ("id", "title"),
        meta_extra={"connection": {"total_count": True}},
        namespace_extra={"get_queryset": classmethod(_distinct)},
    )
    shelf_type = make_django_type("DistinctShelfType", Shelf, ("id", "code", "books"))
    finalize_django_types()
    query_type = strawberry.type(
        type(
            "DistinctChildQuery",
            (),
            {
                "__annotations__": {"shelves": list[shelf_type]},
                "shelves": DjangoListField(shelf_type),
            },
        ),
    )
    _MOUNT.schema = build_strategy_schema(
        query_type,
        "windowed",
        schema_class=DjangoSchema,
    )
    yield
    _MOUNT.schema = None


@pytest.mark.django_db
@pytest.mark.usefixtures("install_distinct_child_schema")
@pytest.mark.usefixtures("private_registry")
def test_distinct_child_queryset_never_windows_over_http() -> None:
    """A target ``get_queryset`` returning ``.distinct()`` leaves the nested page unplanned.

    The nested planner refuses the whole relation (spec-033 Decision 6), so each parent
    pays its own child query and no ``ROW_NUMBER() OVER`` window is emitted.
    """
    _seed_hint_shelf()

    with CaptureQueriesContext(connection) as captured:
        response = TestClient().query(_HINT_PAGE_DOCUMENT)

    assert _by_code(response.data) == _HINT_PAGE_DATA
    book_sql = _book_sql(captured)
    assert book_sql, captured.captured_queries
    assert not any("OVER (" in sql for sql in book_sql), book_sql
    assert len(book_sql) > 1, book_sql


@pytest.mark.django_db
@pytest.mark.usefixtures("private_registry")
class TestAdvisoryDeferredUntilWindowAccepted:
    """A composite-index advisory needs an accepted window that one child-table index can serve."""

    _QUERY = "{ shelves { code booksConnection(first: 2) { edges { node { title } } } } }"

    class _RefuseEveryWindow:
        name = "refuse-all"

        def plan(self, _request: NestedConnectionRequest, _plan: OptimizationPlan) -> bool:
            return False

    @staticmethod
    def _warnings(caplog: pytest.LogCaptureFixture) -> list[logging.LogRecord]:
        return [
            record
            for record in caplog.records
            if record.levelname == "WARNING" and record.name == optimizer_logger.name
        ]

    @staticmethod
    def _reset_type_caches() -> None:
        registry.clear()
        _emit_index_advisory.cache_clear()

    @pytest.fixture(autouse=True)
    def _isolate_registry(self) -> Iterator[None]:
        """Each strategy gets its own registrations and empty advisory dedup state."""
        self._reset_type_caches()
        yield
        self._reset_type_caches()

    @staticmethod
    def _shelf_books_schema(strategy: StrategySelection) -> DjangoSchema:
        """A library holder whose public strategy decides whether its window is accepted."""

        class BookNode(DjangoType):
            class Meta:
                model = Book
                fields = ("id", "title")
                interfaces = (relay.Node,)

        assert registry.get(Book) is BookNode

        class ShelfNode(DjangoType):
            class Meta:
                model = Shelf
                fields = ("id", "code", "books")
                interfaces = (relay.Node,)

        @strawberry.type
        class Query:
            shelves: list[ShelfNode] = DjangoListField(ShelfNode)

        finalize_django_types()
        extension = DjangoOptimizerExtension(nested_connection_strategy=strategy)
        return DjangoSchema(
            query=Query,
            config=strawberry_config(),
            extensions=[lambda: extension],
        )

    @staticmethod
    def _subtitle_ordered_books_schema() -> strawberry.Schema:
        """Shelves and genres page the same books, which ``get_queryset`` orders by subtitle."""

        def _by_subtitle(
            _cls: type[DjangoType],
            queryset: QuerySet[Book],
            _info: strawberry.Info[object, object],
            **_kwargs: object,
        ) -> QuerySet[Book]:
            return queryset.order_by("subtitle")

        make_django_type(
            "OrderedBookNode",
            Book,
            ("id", "title"),
            namespace_extra={"get_queryset": classmethod(_by_subtitle)},
        )
        shelf_type = make_django_type("OrderedShelfNode", Shelf, ("id", "books"))
        genre_type = make_django_type("OrderedGenreNode", Genre, ("id", "books"))
        finalize_django_types()
        query_type = strawberry.type(
            type(
                "OrderedBooksQuery",
                (),
                {
                    "__annotations__": {"shelves": list[shelf_type], "genres": list[genre_type]},
                    "shelves": DjangoListField(shelf_type),
                    "genres": DjangoListField(genre_type),
                },
            ),
        )
        return build_strategy_schema(query_type, "windowed", schema_class=DjangoSchema)

    @staticmethod
    def _post(schema: strawberry.Schema, query: str) -> JSONObject:
        _MOUNT.schema = schema
        try:
            return assert_graphql_success(query)
        finally:
            _MOUNT.schema = None

    @override_settings(DEBUG=True, MIDDLEWARE=middleware_without_debug_toolbar())
    def test_refusing_strategy_emits_no_advisory_but_windowed_does(
        self,
        caplog: pytest.LogCaptureFixture,
    ) -> None:
        """A refusing strategy advises no index; the accepting control advises its actual window."""
        shelf = Shelf.objects.create(code="A", branch=Branch.objects.create(name="c"))
        for index in range(3):
            Book.objects.create(title=f"t{index}", shelf=shelf)
        caplog.set_level("WARNING", logger=optimizer_logger.name)
        expected = {
            "shelves": [
                {
                    "code": "A",
                    "booksConnection": {
                        "edges": [{"node": {"title": "t0"}}, {"node": {"title": "t1"}}],
                    },
                },
            ],
        }

        self._reset_type_caches()
        assert (
            self._post(self._shelf_books_schema(self._RefuseEveryWindow()), self._QUERY)
            == expected
        )
        assert not self._warnings(caplog)

        caplog.clear()
        self._reset_type_caches()
        assert self._post(self._shelf_books_schema("windowed"), self._QUERY) == expected
        (warning,) = self._warnings(caplog)
        assert "composite index" in warning.getMessage()

    @pytest.mark.parametrize(
        ("parents", "partition", "advised"),
        [
            pytest.param(
                "genres",
                '"library_book_genres"."genre_id"',
                [],
                id="m2m-through-table-partition",
            ),
            pytest.param(
                "shelves",
                '"library_book"."shelf_id"',
                ["shelf_id, subtitle, id"],
                id="reverse-fk-child-table-partition",
            ),
        ],
    )
    @override_settings(DEBUG=True, MIDDLEWARE=middleware_without_debug_toolbar())
    def test_window_advises_only_an_index_the_child_table_can_hold(
        self,
        parents: str,
        partition: str,
        advised: list[str],
        caplog: pytest.LogCaptureFixture,
    ) -> None:
        """An M2M page partitions on its through table, so no index on the books can serve it."""
        branch = Branch.objects.create(name="c")
        shelves = [Shelf.objects.create(code=code, branch=branch) for code in ("A", "B")]
        genres = [Genre.objects.create(name=name) for name in ("G", "H")]
        for shelf, genre in zip(shelves, genres, strict=True):
            for title, subtitle in (("t0", "z"), ("t1", "y"), ("t2", "x")):
                book = Book.objects.create(title=title, subtitle=subtitle, shelf=shelf)
                book.genres.add(genre)
        schema = self._subtitle_ordered_books_schema()
        caplog.set_level("WARNING", logger=optimizer_logger.name)

        with CaptureQueriesContext(connection) as captured:
            data = self._post(
                schema,
                "{ %s { booksConnection(first: 2) { edges { node { title } } } } }" % parents,
            )

        page = {"edges": [{"node": {"title": "t2"}}, {"node": {"title": "t1"}}]}
        assert data == {parents: [{"booksConnection": page}, {"booksConnection": page}]}
        _parent_sql, window_sql = [entry["sql"] for entry in captured.captured_queries]
        assert (
            f'OVER (PARTITION BY {partition} ORDER BY "library_book"."subtitle"' in window_sql
        ), window_sql
        messages = [record.getMessage() for record in self._warnings(caplog)]
        assert [
            message.partition("a composite index on (")[2].partition(")")[0]
            for message in messages
        ] == advised, messages

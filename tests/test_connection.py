"""DjangoConnection construction, window internals, exception identity and optimizer short-circuit tests.

Request-shaped source, count, sidecar, cursor and root-planning behavior lives in
``examples/fakeshop/test_query/test_connection_fields_api.py``. These rows keep
construction-time type identity, window state, original exception classes and
the cooperation point's no-optimizer short-circuits, none of which a response
exposes. Shared consumer declarations live in ``tests/_connection_field_schemas.py``.
"""

import asyncio
import functools
import gc
import warnings
from collections.abc import AsyncIterator, Awaitable, Iterable
from typing import NoReturn, get_origin

import pytest
import strawberry
from apps.kanban.models import Status
from apps.products import services
from apps.products.models import Category, Item
from django.db import models
from graphql import GraphQLError
from strawberry import relay
from strawberry.exceptions import DuplicatedTypeName
from strawberry.schema.name_converter import NameConverter
from strawberry.types import get_object_definition
from strawberry.types.base import StrawberryObjectDefinition
from typing_extensions import override

from django_strawberry_framework import (
    DjangoSchema,
    DjangoType,
    finalize_django_types,
    strawberry_config,
)
from django_strawberry_framework.connection import (
    DjangoConnection,
    DjangoConnectionField,
    _attach_count_async,
    _connection_field_requested,
    _connection_type_cache,
    _connection_type_for,
    _finalize_queryset,
    _pipeline_async,
    _pipeline_sync,
    _window_edge_class,
    _WindowedConnectionRows,
)
from django_strawberry_framework.exceptions import ConfigurationError
from django_strawberry_framework.filters import _helper_referenced_filtersets
from django_strawberry_framework.optimizer.extension import apply_connection_optimization
from django_strawberry_framework.optimizer.plans import (
    WINDOW_ROW_NUMBER,
)
from django_strawberry_framework.optimizer.selections import connection_total_count_selected
from django_strawberry_framework.orders import _helper_referenced_ordersets
from django_strawberry_framework.registry import registry
from django_strawberry_framework.utils._narrowing import read_attr
from django_strawberry_framework.utils.connections import guard_first_and_last
from django_strawberry_framework.utils.input_values import UNSET
from django_strawberry_framework.utils.querysets import SyncMisuseError
from tests._connection_field_schemas import (
    _PLANNED_CONNECTION_DOCUMENT,
    _PLANNED_LIST_DOCUMENT,
    _capture_info,
    _CategoryFilter,
    _CategoryOrder,
    _field_schema,
    _info_with_selection,
    _make_node_type,
    _make_sidecar_node_type,
    _node_over,
    _planned_relation_request,
    _planned_relation_schema,
    _schema_for,
)
from tests._idioms import declare_django_type
from tests._info import make_info

pytestmark = pytest.mark.usefixtures("isolate_global_registry")


# =============================================================================
# DjangoConnection base shape + first/last guard
# =============================================================================


def test_django_connection_is_listconnection_subclass() -> None:
    """``DjangoConnection`` is a ``ListConnection`` subclass with no ``total_count`` field."""
    assert issubclass(DjangoConnection, relay.ListConnection)
    assert "total_count" not in getattr(DjangoConnection, "__annotations__", {})

    # The parametrized form is a generic alias whose origin is ``DjangoConnection``.
    node_type = _make_node_type("GuardNode", total_count=None)
    specialized = DjangoConnection[node_type]
    assert get_origin(specialized) is DjangoConnection


def test_first_and_last_guard_on_generated_subclass(monkeypatch: pytest.MonkeyPatch) -> None:
    """The guard answers before the deadline check runs.

    The wire answer is live (``test_connection_pagination_api.py::
    test_live_first_and_last_together_is_graphql_error``); the order has no wire shape. The
    later step raises here if reached, so the guard's ``GraphQLError`` proves it ran first.
    """

    def _ran_ahead_of_the_guard(*_args: object, **_kwargs: object) -> NoReturn:
        raise AssertionError("ran ahead of the first + last guard")

    monkeypatch.setattr(
        "django_strawberry_framework.connection.check_deadline",
        _ran_ahead_of_the_guard,
    )
    node_type = _make_node_type("GuardCountNode", total_count=True)
    connection_type = _connection_type_for(node_type, node_type.__django_strawberry_definition__)

    with pytest.raises(GraphQLError, match="mutually exclusive"):
        connection_type.resolve_connection([], info=make_info(), first=1, last=1)


def test_first_and_last_guard_with_unset() -> None:
    """``guard_first_and_last`` ignores ``strawberry.UNSET`` correctly."""
    # Omitted args arriving as UNSET do not trigger the mutual exclusivity error
    guard_first_and_last(UNSET, UNSET)
    guard_first_and_last(5, UNSET)
    guard_first_and_last(UNSET, 5)

    with pytest.raises(GraphQLError, match="mutually exclusive"):
        guard_first_and_last(5, 5)


# =============================================================================
# _connection_type_for: generation + caching + presence-by-opt-in
# =============================================================================


def test_connection_type_for_caches_per_target() -> None:
    """``_connection_type_for`` returns one cached class object per node type."""
    node_type = _make_node_type("CacheNode", total_count=True)

    first = _connection_type_for(node_type, node_type.__django_strawberry_definition__)
    second = _connection_type_for(node_type, node_type.__django_strawberry_definition__)
    assert first is second


def test_connection_type_for_generates_named_subclass_when_opted_in() -> None:
    """A ``total_count``-enabled type yields ``<TypeName>Connection`` declaring ``total_count``."""
    node_type = _make_node_type("OptedNode", total_count=True)

    connection_type = _connection_type_for(node_type, node_type.__django_strawberry_definition__)
    assert connection_type.__name__ == "OptedNodeConnection"
    count_field = get_object_definition(connection_type, strict=True).get_field("total_count")
    # Each generated connection owns the declaration: a consumer name converter reads ``origin``.
    assert read_attr(count_field, "origin") is connection_type
    assert issubclass(connection_type, DjangoConnection)


def test_generated_connection_name_uses_graphql_type_name_not_python_name() -> None:
    """Generated ``<Type>Connection`` names derive from ``graphql_type_name``, not ``__name__``.

    Two DjangoType classes can share a Python ``__name__`` while declaring distinct
    ``Meta.name`` values. Naming the generated connection from ``__name__`` produces two classes with the SAME
    SDL type name, which Strawberry collapses into one - corrupting both root
    fields' ``edges`` / node types. Deriving from ``graphql_type_name`` (the
    canonical surface name, ``Meta.name`` when set) keeps them distinct.
    """

    def _dup_named_node(meta_name: str, model: type[models.Model]) -> type[DjangoType]:
        # Identical Python ``__name__`` ("NodeType") for BOTH; distinct Meta.name.
        return declare_django_type(
            "NodeType",
            {
                "Meta": type(
                    "Meta",
                    (),
                    {
                        "model": model,
                        "fields": ("id", "name"),
                        "interfaces": (relay.Node,),
                        "name": meta_name,
                        "connection": {"total_count": True},
                    },
                ),
            },
        )

    category_node = _dup_named_node("PublicCategory", Category)
    item_node = _dup_named_node("PublicItem", Item)

    cat_conn = _connection_type_for(category_node, category_node.__django_strawberry_definition__)
    item_conn = _connection_type_for(item_node, item_node.__django_strawberry_definition__)

    # Distinct classes, each named from its ``graphql_type_name`` (Meta.name) -
    # not a single colliding ``NodeTypeConnection``.
    assert cat_conn.__name__ == "PublicCategoryConnection"
    assert item_conn.__name__ == "PublicItemConnection"
    assert cat_conn is not item_conn

    def _categories() -> Iterable[Category]:
        return Category.objects.all().order_by("pk")

    def _items() -> Iterable[Item]:
        return Item.objects.all().order_by("pk")

    query_cls = strawberry.type(
        type(
            "Query",
            (),
            {
                "__annotations__": {"categories": cat_conn, "items": item_conn},
                "categories": relay.connection(cat_conn, resolver=_categories),
                "items": relay.connection(item_conn, resolver=_items),
            },
        ),
    )
    finalize_django_types()
    sdl = str(strawberry.Schema(query=query_cls, config=strawberry_config()))

    # Both connection types present and distinct; no collapsed collision.
    assert "PublicCategoryConnection" in sdl
    assert "PublicItemConnection" in sdl
    assert "NodeTypeConnection" not in sdl
    # Each connection exposes its own edge type - no cross-wiring of node edges.
    assert "PublicCategoryEdge" in sdl
    assert "PublicItemEdge" in sdl


def _same_named_connections(*, total_count: bool = False) -> type[object]:
    """A ``Query`` serving two ``CatalogNode`` types, one per model, through connections."""
    roots = {
        root: DjangoConnectionField(
            declare_django_type(
                "CatalogNode",
                {
                    "Meta": type(
                        "Meta",
                        (),
                        {
                            "model": model,
                            "fields": ("id", "name"),
                            "interfaces": (relay.Node,),
                            "connection": {"total_count": True} if total_count else None,
                        },
                    ),
                    "tag": root.capitalize(),
                },
            ),
        )
        for root, model in (("categories", Category), ("items", Item))
    }
    finalize_django_types()
    return strawberry.type(type("Query", (), roots))


@pytest.mark.parametrize("schema_class", [strawberry.Schema, DjangoSchema])
@pytest.mark.parametrize("total_count", [False, True], ids=["bare", "total_count"])
def test_two_node_types_of_one_name_behind_connections_are_refused(
    schema_class: type[strawberry.Schema],
    *,
    total_count: bool,
) -> None:
    """Strawberry's duplicate-name check sees both connections, never one merged pair.

    Merged, the second field would serve its rows as the first field's node type.
    """
    query = _same_named_connections(total_count=total_count)
    with pytest.raises(
        DuplicatedTypeName,
        match=r"^Type CatalogNodeConnection is defined multiple times in the schema$",
    ):
        schema_class(query=query, config=strawberry_config())


class _NodeAndConnectionNames(NameConverter):
    """Prefix a tagged node type, and its connection, with the type's ``tag``."""

    @override
    def from_object(self, object_type: StrawberryObjectDefinition) -> str:
        name = super().from_object(object_type)
        origin = object_type.origin
        for target, generated in _connection_type_cache.items():
            if origin in (target, generated):
                return f"{read_attr(target, 'tag')}{name}"
        return name


def test_a_converter_leaving_two_node_types_edges_one_name_is_refused() -> None:
    """Types and connections named apart still share ``CatalogNodeEdge``, which holds one node."""
    query = _same_named_connections()
    with pytest.raises(ConfigurationError) as raised:
        DjangoSchema(
            query=query,
            config=strawberry_config(name_converter=_NodeAndConnectionNames()),
        )
    assert str(raised.value) == (
        "ItemsCatalogNodeConnection: the connection of tests._idioms.CatalogNode publishes "
        "CatalogNodeEdge edges of CategoriesCatalogNode, because this schema's name converter "
        "(_NodeAndConnectionNames) gives the edges of two node types one name, so one type's "
        "rows would be served as the other. Give the node types different Meta.name values, or "
        "name their relay.Edge specialisations apart."
    )


@pytest.mark.parametrize("total_count", [None, True], ids=["bare", "total_count"])
def test_generated_connection_name_keeps_an_underscore_in_meta_name(
    *,
    total_count: bool | None,
) -> None:
    """A ``Meta.name`` carrying an underscore publishes ``<Name>Connection`` verbatim.

    Strawberry names a type given no ``name=`` ``to_camel_case(__name__)``, which
    re-cases ``Cat_NodeConnection`` to ``CatNodeconnection``; the generator pins
    ``name=`` so the SDL carries the spec-030 ``<TypeName>Connection`` beside the
    ``<TypeName>Edge`` Strawberry already names from the node's GraphQL name.
    """
    node_type = _make_node_type("Cat_Node", total_count=total_count)
    sdl = _schema_for(node_type).as_str()

    assert "type Cat_NodeConnection " in sdl
    assert "type Cat_NodeEdge " in sdl
    assert "CatNodeconnection" not in sdl


def test_generated_connection_name_follows_an_unnamed_underscore_class() -> None:
    """An unnamed ``Cat_Node`` publishes ``CatNode``, and its connection ``CatNodeConnection``.

    Strawberry re-cases an unnamed class's ``__name__``; the connection name is
    derived from the same published name, not the raw class name, so node, edge
    and connection agree.
    """
    meta = type(
        "Meta",
        (),
        {"model": Category, "fields": ("id", "name"), "interfaces": (relay.Node,)},
    )
    node_type = declare_django_type("Cat_Node", {"Meta": meta})
    sdl = _schema_for(node_type).as_str()

    assert "type CatNode implements Node " in sdl
    assert "type CatNodeEdge " in sdl
    assert "type CatNodeConnection " in sdl
    assert "Cat_Node" not in sdl


def test_connection_type_for_returns_concrete_subclass_without_opt_in() -> None:
    """A non-opted Relay-Node type yields a generated concrete subclass without ``total_count``.

    Never the ``DjangoConnection[T]`` generic alias: Strawberry specializes an
    alias into a subclass that mints offset cursors whatever the node type's
    ``cursor_field`` (spec-032). The non-opted path is a concrete
    class too, just with no ``total_count`` members.
    """
    node_type = _make_node_type("BareNode", total_count=None)

    connection_type = _connection_type_for(node_type, node_type.__django_strawberry_definition__)
    assert issubclass(connection_type, DjangoConnection)
    assert connection_type is not DjangoConnection
    assert connection_type.__name__ == "BareNodeConnection"
    assert get_object_definition(connection_type, strict=True).get_field("total_count") is None


def test_connection_type_for_returns_concrete_subclass_when_total_count_false() -> None:
    """``connection = {"total_count": False}`` yields the concrete subclass, no ``totalCount`` variant."""
    node_type = _make_node_type("FalseNode", total_count=False)

    connection_type = _connection_type_for(node_type, node_type.__django_strawberry_definition__)
    assert issubclass(connection_type, DjangoConnection)
    assert connection_type is not DjangoConnection
    assert connection_type.__name__ == "FalseNodeConnection"
    assert get_object_definition(connection_type, strict=True).get_field("total_count") is None


# =============================================================================
# totalCount selection-gating (unit)
# Live COUNT SQL / skip / fragment gating is ``test_library_api.py``
# (``test_genre_connection_total_count_omitted_no_count``,
# ``test_genre_connection_total_count_skip_include_no_count``,
# ``test_anonymous_inline_fragment_with_total_count_resolves``). These rows pin
# the helper's AST walk: a nested ``totalCount`` under ``edges.node`` must not
# fire, and fragment wrappers at the connection's own level must.
# =============================================================================


def test_total_count_requested_true_when_selected() -> None:
    """The ``totalCount`` observer is True when ``totalCount`` is in the selection set."""
    assert (
        _connection_field_requested(
            _info_with_selection("edges", "totalCount"),
            connection_total_count_selected,
        )
        is True
    )


def test_total_count_requested_false_when_absent() -> None:
    """The ``totalCount`` observer is False when ``totalCount`` is not selected."""
    assert (
        _connection_field_requested(
            _info_with_selection("edges", "pageInfo"),
            connection_total_count_selected,
        )
        is False
    )


def test_total_count_requested_scoped_to_direct_children() -> None:
    """A ``totalCount`` nested in ``edges { node { ... } }`` does NOT fire the predicate.

    The ``totalCount`` observer checks only the connection's DIRECT children, so a
    (future) node-level ``totalCount`` deep in the subtree must not make the OUTER
    connection count spuriously. A direct-child ``totalCount`` still counts.
    """
    # Direct-child ``totalCount`` still counts.
    assert (
        _connection_field_requested(
            _info_with_selection("edges", "totalCount"),
            connection_total_count_selected,
        )
        is True
    )
    # ``totalCount`` ONLY nested inside ``edges { node { ... } }`` must NOT count:
    # the predicate does not descend into a regular field's selections.
    nested = make_info(
        field_name="connectionField",
        selections="{ edges { node { totalCount } } pageInfo }",
    )
    assert _connection_field_requested(nested, connection_total_count_selected) is False


def test_total_count_requested_recurses_through_fragments() -> None:
    """The ``totalCount`` observer recurses THROUGH fragment wrappers to find ``totalCount``.

    A ``totalCount`` reached only via a ``FragmentSpread`` / ``InlineFragment`` on
    the connection's direct selection set still counts -- the predicate descends
    into fragment ``.selections`` (but not into regular fields).
    """
    # ``totalCount`` reached only via a FragmentSpread on the connection's selections.
    info = make_info(
        field_name="connectionField",
        selections="{ edges ...ConnFields }",
        fragments="fragment ConnFields on XConnection { totalCount }",
    )
    assert _connection_field_requested(info, connection_total_count_selected) is True

    # An InlineFragment WITHOUT totalCount stays False (recursion returns nothing).
    info_no_count = make_info(
        field_name="connectionField",
        selections="{ ... on XConnection { pageInfo } }",
    )
    assert _connection_field_requested(info_no_count, connection_total_count_selected) is False


# =============================================================================
# DjangoConnectionField factory + pipeline + sidecar args
# =============================================================================


# --- Constructor guards ------------------------------------------------------


def test_connection_field_requires_djangotype() -> None:
    """A non-class target raises ``ConfigurationError``."""
    with pytest.raises(ConfigurationError, match="requires a DjangoType class"):
        # basedpyright: the non-class value is the hostile input under test; DjangoConnectionField
        # types the parameter as type[object]
        DjangoConnectionField(42)  # pyright: ignore[reportArgumentType]


def test_connection_field_requires_djangotype_subclass() -> None:
    """A non-``DjangoType`` class raises ``ConfigurationError``."""

    class Plain:
        pass

    with pytest.raises(ConfigurationError, match="requires a DjangoType subclass"):
        DjangoConnectionField(Plain)


def test_connection_field_rejects_non_callable_resolver() -> None:
    """A non-callable ``resolver=`` raises ``ConfigurationError``."""
    node_type = _make_sidecar_node_type("NonCallableResolverNode")
    with pytest.raises(ConfigurationError, match="resolver must be callable"):
        # basedpyright: the non-callable resolver is the hostile input under test;
        # DjangoConnectionField types the parameter as a callable
        DjangoConnectionField(node_type, resolver="not callable")  # pyright: ignore[reportArgumentType]


def test_connection_field_requires_relay_node() -> None:
    """A non-Relay ``DjangoType`` raises ``ConfigurationError`` naming ``relay.Node``."""
    non_relay = declare_django_type(
        "NonRelayNode",
        {"Meta": type("Meta", (), {"model": Category, "fields": ("id", "name"), "name": "NRN"})},
    )
    with pytest.raises(ConfigurationError, match=r"relay\.Node"):
        DjangoConnectionField(non_relay)


def test_connection_field_accepts_direct_relay_node_inheritance() -> None:
    """A direct ``class Foo(DjangoType, relay.Node)`` (no ``Meta.interfaces``) is accepted.

    ``spec-030-connection_field-0_0_9`` Decision 5: direct ``relay.Node``
    inheritance is a supported, fully-finalizable Relay shape (the finalizer keys
    Relay wiring off ``implements_relay_node``, not a non-empty
    ``Meta.interfaces``). The connection guard reuses the canonical
    ``_is_relay_shaped`` predicate, so it accepts this Strawberry-native spelling
    without a ``ConfigurationError`` - even though ``definition.interfaces`` is empty.
    """

    class DirectRelayNode(DjangoType, relay.Node):
        class Meta:
            model = Category
            fields = ("id", "name")
            name = "DirectRelayNode"

    # ``relay.Node`` is NOT in the declared Meta-tuple; acceptance comes purely
    # from the direct MRO inheritance (``issubclass(target_type, relay.Node)``).
    assert relay.Node not in DirectRelayNode.__django_strawberry_definition__.interfaces
    # Does not raise; produces a connection field over the bare connection shape.
    field = DjangoConnectionField(DirectRelayNode)
    assert field is not None


def test_connection_type_for_generates_total_count_for_direct_relay_inheritance() -> None:
    """Direct ``relay.Node`` inheritance can use the per-type ``totalCount`` opt-in.

    Once ``Meta.connection`` validation accepts direct inheritance, the ``totalCount``
    surface works for it too - ``_connection_type_for`` generates the concrete ``<Name>Connection`` carrying
    ``total_count`` exactly as it does for the ``Meta.interfaces`` spelling.
    """

    class DirectCountNode(DjangoType, relay.Node):
        class Meta:
            model = Category
            fields = ("id", "name")
            name = "DirectCount"
            connection = {"total_count": True}

    assert relay.Node not in DirectCountNode.__django_strawberry_definition__.interfaces
    connection_type = _connection_type_for(
        DirectCountNode,
        DirectCountNode.__django_strawberry_definition__,
    )
    assert connection_type.__name__ == "DirectCountConnection"
    assert get_object_definition(connection_type, strict=True).get_field("total_count")

    # Schema-level: ``totalCount`` is exposed in the SDL for the direct-inheritance type.
    sdl = str(_schema_for(DirectCountNode))
    assert "totalCount" in sdl


# --- Orphan-ledger registration ----------------------------------------------


def test_connection_field_registers_sidecars_against_orphan_ledgers() -> None:
    """Constructing the field records the FilterSet / OrderSet in the orphan ledgers."""
    node_type = _make_sidecar_node_type("LedgerNode")
    _helper_referenced_filtersets.discard(_CategoryFilter)
    _helper_referenced_ordersets.discard(_CategoryOrder)

    DjangoConnectionField(node_type)

    assert _CategoryFilter in _helper_referenced_filtersets
    assert _CategoryOrder in _helper_referenced_ordersets


# --- Four consumer-resolver cases --------------------------------------------


async def test_attach_count_async_awaits_before_guard_raises() -> None:
    """``_attach_count_async`` awaits the connection coroutine BEFORE the non-queryset guard can raise.

    Regression guard for the await-before-raise discipline (Decision 10, mirroring
    ``utils/querysets.py::apply_type_visibility_sync``'s close-before-raise). Were the
    guard to run first, a guard-raise on the non-queryset + ``totalCount``
    path would leave the queued connection coroutine unawaited -> ``RuntimeWarning: coroutine
    ... was never awaited`` (a hard failure under ``-W error``). Deterministic: assert
    the coroutine was actually awaited (``consumed``) AND that no unawaited-coroutine
    ``RuntimeWarning`` leaks even after a forced GC.
    """
    consumed = {"flag": False}

    async def make_conn() -> DjangoConnection[object]:
        consumed["flag"] = True
        return DjangoConnection[object](
            page_info=relay.PageInfo(
                has_previous_page=False,
                has_next_page=False,
                start_cursor=None,
                end_cursor=None,
            ),
            edges=[],
        )

    coro = make_conn()
    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")
        with pytest.raises(GraphQLError, match="totalCount"):
            await _attach_count_async(coro, ["not", "a", "queryset"], want_count=True)
        gc.collect()
        leaked = [
            w
            for w in caught
            if issubclass(w.category, RuntimeWarning) and "never awaited" in str(w.message)
        ]

    assert consumed["flag"], "the connection coroutine must be awaited before the guard raises"
    assert not leaked, (
        f"unawaited-coroutine RuntimeWarning leaked: {[str(w.message) for w in leaked]}"
    )


# --- Default deterministic ordering ------------------------------------------


@pytest.mark.django_db
def test_default_ordering_applied_when_unordered() -> None:
    """An unordered base + no ``orderBy`` gets ``order_by(pk)`` applied."""
    services.seed_data(1)
    node_type = _make_sidecar_node_type("DefaultOrderNode")
    info = _capture_info(node_type)

    qs = _pipeline_sync(
        node_type,
        Category.objects.all(),
        info,
        definition=node_type.__django_strawberry_definition__,
        filter_input=None,
        order_by_input=None,
    )
    assert isinstance(qs, models.QuerySet)
    assert qs.ordered
    assert qs.query.order_by == (Category._meta.pk.attname,)


@pytest.mark.django_db
@pytest.mark.parametrize(
    ("node_name", "order"),
    [
        # A pre-ordered source stands in for a supplied ``orderBy`` / model
        # ``Meta.ordering`` - both mark ``qs.ordered`` True before the default step.
        pytest.param("PreservedOrderNode", "name", id="supplied_orderby"),
        # ``qs.ordered`` is the property the default-ordering step branches on; a
        # descending pre-order stands in for a model ``Meta.ordering`` - the pk default
        # must not fire because ``qs.ordered`` is already True.
        pytest.param("MetaOrderNode", "-name", id="meta_ordering"),
    ],
)
def test_default_ordering_preserves_existing_ordering(node_name: str, order: str) -> None:
    """An already-ordered queryset (``orderBy`` / ``Meta.ordering``) is NOT pk-overridden."""
    services.seed_data(1)
    node_type = _make_sidecar_node_type(node_name)
    info = _capture_info(node_type)

    qs = _pipeline_sync(
        node_type,
        Category.objects.order_by(order),
        info,
        definition=node_type.__django_strawberry_definition__,
        filter_input=None,
        order_by_input=None,
    )
    assert isinstance(qs, models.QuerySet)
    assert qs.query.order_by == (order,)


# --- Composition order -------------------------------------------------------


# --- Sync + async dispatch + SyncMisuseError ---------------------------------


@pytest.mark.django_db
def test_connection_async_generator_resolver_refusal_is_a_sync_misuse_error() -> None:
    """The sync refusal of an async-generator resolver raises ``SyncMisuseError``.

    The message and the null ``data`` are pinned live by
    ``examples/fakeshop/test_query/test_connection_fields_api.py::test_sync_http_refuses_an_async_only_connection_source``.
    """
    services.seed_data(1)
    rows = list(Category.objects.all())

    async def resolver(_root: object, _info: object) -> AsyncIterator[Category]:
        for row in rows:
            yield row

    schema = _field_schema(
        _make_sidecar_node_type("AsyncGeneratorNode"),
        resolver=resolver,
    )
    result = schema.execute_sync("{ items(first: 1) { edges { node { id } } } }")
    assert result.errors is not None
    assert len(result.errors) == 1
    assert isinstance(result.errors[0].original_error, SyncMisuseError)


@pytest.mark.django_db
def test_connection_partial_async_generator_resolver_refusal_is_a_sync_misuse_error() -> None:
    """The sync refusal of a ``partial`` around an async-gen callable raises ``SyncMisuseError``.

    The message and the null ``data`` are pinned live by
    ``examples/fakeshop/test_query/test_connection_fields_api.py::test_sync_http_refuses_an_async_only_connection_source``.
    """
    services.seed_data(1)
    rows = list(Category.objects.all())

    class _Resolver:
        async def __call__(
            self,
            _prefix: str,
            root: object,
            info: object,
        ) -> AsyncIterator[Category]:
            del root, info  # Strawberry passes both by keyword; the stream reads neither
            for row in rows:
                yield row

    resolver = functools.partial(_Resolver(), "ignored")

    schema = _field_schema(
        _make_sidecar_node_type("PartialAsyncGeneratorNode"),
        resolver=resolver,
    )
    result = schema.execute_sync("{ items(first: 1) { edges { node { id } } } }")
    assert result.errors is not None
    assert len(result.errors) == 1
    assert isinstance(result.errors[0].original_error, SyncMisuseError)


@pytest.mark.django_db
def test_connection_sync_resolver_returning_async_iterable_refusal_is_a_sync_misuse_error() -> (
    None
):
    """The refusal of a plain ``def``'s async-only return raises ``SyncMisuseError``.

    The message and the null ``data`` are pinned live by
    ``examples/fakeshop/test_query/test_connection_fields_api.py::test_sync_http_refuses_an_async_only_connection_source``.
    """
    services.seed_data(1)
    rows = list(Category.objects.order_by("pk"))

    def resolver(_root: object, _info: object) -> AsyncIterator[Category]:
        async def stream() -> AsyncIterator[Category]:
            for row in rows:
                yield row

        return stream()

    schema = _field_schema(
        _make_sidecar_node_type("SyncReturnAsyncIterableNode"),
        resolver=resolver,
    )
    result = schema.execute_sync("{ items(first: 1) { edges { node { id } } } }")

    assert result.errors is not None
    assert len(result.errors) == 1
    assert isinstance(result.errors[0].original_error, SyncMisuseError)


@pytest.mark.django_db
def test_sync_context_async_get_queryset_refusal_is_a_sync_misuse_error() -> None:
    """An async ``get_queryset`` invoked from the sync resolver path raises ``SyncMisuseError``.

    The message and the null ``data`` are pinned live by
    ``examples/fakeshop/test_query/test_connection_fields_api.py::test_sync_http_refuses_an_async_get_queryset_on_the_connection``.
    """
    services.seed_data(1)

    async def get_queryset(
        _cls: type[DjangoType],
        qs: models.QuerySet[Category],
        _info: object,
    ) -> models.QuerySet[Category]:
        return qs

    node_type = _make_sidecar_node_type(
        "AsyncVisibilitySyncNode",
        get_queryset=get_queryset,
    )
    schema = _field_schema(node_type)
    result = schema.execute_sync("{ items { edges { node { id } } } }")
    assert result.errors is not None
    (error,) = result.errors
    assert isinstance(error.original_error, SyncMisuseError)


async def test_connection_sync_resolver_returning_coroutine_refusal_is_a_sync_misuse_error() -> (
    None
):
    """The refusal of a plain ``def`` returning a coroutine raises ``SyncMisuseError``.

    The message, the null ``data`` and the coroutine's disposal are pinned live by
    ``examples/fakeshop/test_query/test_connection_fields_api.py::test_async_http_refuses_a_sync_connection_resolver_returning_a_coroutine``.
    """
    node_type = _make_sidecar_node_type("CoroSyncConnNode")

    async def _inner() -> list[object]:
        return []

    def _sync_resolver_returning_coroutine(
        _root: object,
        _info: object,
    ) -> Awaitable[list[object]]:
        return _inner()

    schema = _field_schema(
        node_type,
        resolver=_sync_resolver_returning_coroutine,
    )
    result = await schema.execute("{ items { edges { node { id } } } }")

    assert result.errors is not None
    assert len(result.errors) == 1
    assert isinstance(result.errors[0].original_error, SyncMisuseError)


async def test_connection_residual_awaitable_refusal_is_a_configuration_error() -> None:
    """An async resolver resolving to a SECOND awaitable is refused with ``ConfigurationError``.

    The message, the null ``data`` and the inner awaitable's disposal are pinned live by
    ``examples/fakeshop/test_query/test_connection_fields_api.py::test_async_http_refuses_a_connection_resolver_resolving_to_another_awaitable``.
    """
    node_type = _make_sidecar_node_type("ResidualAsyncConnNode")

    async def _inner() -> Iterable[object]:
        return []

    async def _async_resolver_returning_awaitable(
        _root: object,
        _info: object,
    ) -> Awaitable[Iterable[object]]:
        return _inner()  # resolves (after one await) to ANOTHER coroutine

    schema = _field_schema(node_type, resolver=_async_resolver_returning_awaitable)
    result = await schema.execute("{ items { edges { node { id } } } }")

    assert result.errors is not None
    assert len(result.errors) == 1
    assert isinstance(result.errors[0].original_error, ConfigurationError)


# =============================================================================
# Deterministic-total-order tiebreaker (``spec-030-connection_field-0_0_9``)
# =============================================================================


def test_finalize_queryset_appends_pk_tiebreaker_to_non_unique_ordering() -> None:
    """A queryset ordered by a NON-UNIQUE column gets the pk appended.

    Otherwise the connection's positional offset cursors are unstable across
    requests when ties exist (rows silently skipped / duplicated across pages).
    No DB query runs - ``_finalize_queryset`` only shapes the lazy queryset and
    the optimizer cooperation point short-circuits with no optimizer installed.
    """
    node = _node_over(Item, "P1ItemNode")
    result = _finalize_queryset(
        node,
        Item.objects.order_by("name"),
        make_info(),
        definition=node.__django_strawberry_definition__,
    )
    assert tuple(result.query.order_by) == ("name", "id")


def test_finalize_queryset_skips_pk_when_terminal_already_unique() -> None:
    """An ordering already ending in a UNIQUE column is left alone (no double pk)."""
    node = _node_over(Category, "P1CatNode")
    # Category.name is unique=True -> already a deterministic total order.
    by_name = _finalize_queryset(
        node,
        Category.objects.order_by("name"),
        make_info(),
        definition=node.__django_strawberry_definition__,
    )
    assert tuple(by_name.query.order_by) == ("name",)
    # Ordering by the pk itself is not doubled into ``("id", "id")``.
    by_pk = _finalize_queryset(
        node,
        Category.objects.order_by("id"),
        make_info(),
        definition=node.__django_strawberry_definition__,
    )
    assert tuple(by_pk.query.order_by) == ("id",)


def test_finalize_queryset_preserves_meta_ordering_and_appends_pk() -> None:
    """A model ``Meta.ordering`` is PRESERVED + pk appended, not clobbered to pk-only.

    ``qs.query.order_by`` is empty when the order comes from ``Meta.ordering``
    even though ``qs.ordered`` is True; ``_finalize_queryset`` resolves the
    effective ordering from ``_meta.ordering`` so ``ORDER BY order`` becomes
    ``ORDER BY order, pk`` rather than dropping to ``ORDER BY pk``
    (``spec-030-connection_field-0_0_9``). ``Status`` (kanban)
    declares ``Meta.ordering = ["order"]`` over a non-unique ``PositiveIntegerField``.
    """
    node = _node_over(Status, "P1StatusNode", fields=("id",))
    qs = Status.objects.all()
    assert qs.ordered is True
    assert tuple(qs.query.order_by) == ()  # order comes implicitly from Meta.ordering
    result = _finalize_queryset(
        node,
        qs,
        make_info(),
        definition=node.__django_strawberry_definition__,
    )
    assert tuple(result.query.order_by) == ("order", "id")


# =============================================================================
# Optimizer cooperation short-circuit + connection-type-cache reset
# =============================================================================


def test_apply_connection_optimization_short_circuits_without_optimizer() -> None:
    """With no optimizer installed, the cooperation point returns the qs unchanged.

    The connection field does NOT fabricate a throwaway optimizer to
    self-optimize; outside an execution no execution frame is open, so
    ``active_optimizer()`` returns ``None`` and the helper short-circuits
    (``spec-030-connection_field-0_0_9`` Decision 11).
    """
    node = _make_node_type("NoOptimizerNode", total_count=None)
    qs = Category.objects.all()
    assert apply_connection_optimization(node, qs, make_info()) is qs


def test_apply_connection_optimization_short_circuits_when_target_has_no_model() -> None:
    """An unregistered target type has no model to plan, so the qs is returned.

    Hits the ``target_model is None`` guard before the optimizer lookup: a type the
    registry does not know maps to no Django model, so there is nothing to optimize.
    """

    class _UnregisteredNode(DjangoType):
        class Meta:
            model = Category
            fields = ("id", "name")

    registry.unregister(_UnregisteredNode)  # the registry no longer maps it to a model
    assert registry.model_for_type(_UnregisteredNode) is None

    qs = Category.objects.all()
    result = apply_connection_optimization(_UnregisteredNode, qs, make_info())
    assert result is qs


@pytest.mark.django_db
def test_pipeline_async_coerces_manager_source_and_finalizes() -> None:
    """``_pipeline_async`` coerces a Manager to a queryset and applies the default pk ordering.

    Async twin of the sync default-ordering path: a ``Manager`` source is run through
    ``.all()``, the async ``get_queryset`` hook, then the async pipeline tail (which
    appends the pk tiebreaker to the otherwise-unordered base).
    """
    node_type = _make_sidecar_node_type("AsyncManagerNode")
    info = _capture_info(node_type)
    qs = asyncio.run(
        _pipeline_async(
            node_type,
            Category.objects,
            info,
            definition=node_type.__django_strawberry_definition__,
            filter_input=None,
            order_by_input=None,
        ),
    )
    assert isinstance(qs, models.QuerySet)
    assert qs.ordered
    assert qs.query.order_by == (Category._meta.pk.attname,)


def test_registry_clear_also_clears_connection_type_cache() -> None:
    """``registry.clear()`` resets the connection-type cache too."""
    node_type = _make_node_type("CacheClearRegistryNode", total_count=True)
    _connection_type_for(node_type, node_type.__django_strawberry_definition__)
    assert _connection_type_cache
    registry.clear()
    assert not _connection_type_cache


def test_registry_clear_also_clears_window_edge_class_cache() -> None:
    """``registry.clear()`` drops the resolved edge classes with the connection classes."""
    node_type = _make_node_type("EdgeClassCacheNode", total_count=None)
    _window_edge_class(
        _connection_type_for(node_type, node_type.__django_strawberry_definition__),
    )
    assert _window_edge_class.cache_info().currsize
    registry.clear()
    assert not _window_edge_class.cache_info().currsize


@pytest.mark.parametrize("total_count", [None, True], ids=["bare", "total-count"])
def test_generated_connections_decode_under_the_stock_edge_prefix(
    *,
    total_count: bool | None,
) -> None:
    """Generated offset connections resolve the stock Relay edge prefix.

    The nested planner derives window bounds under ``relay.Edge.CURSOR_PREFIX``
    without holding the connection class, which is exact only because it plans
    generated connections alone and each inherits the stock edge class.
    """
    node_type = _make_node_type(f"StockPrefix{total_count}Node", total_count=total_count)
    connection_type = _connection_type_for(node_type, node_type.__django_strawberry_definition__)
    assert _window_edge_class(connection_type).CURSOR_PREFIX == relay.Edge.CURSOR_PREFIX


# The spec-033 root-connection fence. The root-connection planning pins here
# (edges { node } extraction -> select_related / Prefetch on the pre-slice
# queryset) hold the ROOT half; the shared helper (Decision 9) and the fast path
# (Decision 5) touch only the NESTED half (spec-033 keeps root-connection
# planning's coverage green).


# =============================================================================
# Exception containment and directive validation
# =============================================================================


def test_connection_field_directives_string_rejected() -> None:
    """A string ``directives=`` is rejected as ``ConfigurationError`` (not iterated char-wise)."""
    node = _make_node_type("DirStringNode", total_count=None)
    with pytest.raises(ConfigurationError, match="directives must be a sequence"):
        DjangoConnectionField(node, directives="not-a-sequence")


def test_connection_field_directives_bytes_rejected() -> None:
    """Bytes ``directives=`` is rejected as ``ConfigurationError``."""
    node = _make_node_type("DirBytesNode", total_count=None)
    with pytest.raises(ConfigurationError, match="directives must be a sequence"):
        DjangoConnectionField(node, directives=b"not-a-sequence")


def test_connection_field_directives_iteration_error_propagates() -> None:
    """A ``directives=`` iterable whose ``__iter__`` raises lets that error through.

    Only a ``TypeError`` from ``iter()`` becomes the typed ``ConfigurationError``; any
    other error the iterable's ``__iter__`` raises is its behaviour.
    """

    class HostileIter(tuple[object, ...]):
        @override
        def __iter__(self) -> NoReturn:
            raise ValueError("hostile iter")

    class HostileAttr(tuple[object, ...]):
        @override
        def __iter__(self) -> NoReturn:
            raise AttributeError("hostile attr")

    node = _make_node_type("DirHostileNode", total_count=None)
    with pytest.raises(ValueError, match="hostile iter"):
        DjangoConnectionField(node, directives=HostileIter())
    with pytest.raises(AttributeError, match="hostile attr"):
        DjangoConnectionField(node, directives=HostileAttr())


def test_consume_window_malformed_pagination_is_graphql_error() -> None:
    """A windowed ``_WindowedConnectionRows`` with ``first: -1`` is ``GraphQLError`` (not ``ValueError``)."""
    node = _make_sidecar_node_type("WindowMalformedNode")
    finalize_django_types()
    conn_type = _connection_type_for(node, node.__django_strawberry_definition__)
    # Create a window marker with one annotated row

    row = Category(id=1, name="a")
    setattr(row, WINDOW_ROW_NUMBER, 1)
    window = _WindowedConnectionRows(rows=[row], fallback=Category.objects.all)
    info = make_info(
        context={},
        field_name="items",
        selections="{ edges }",
        config=strawberry_config(),
    )
    with pytest.raises(GraphQLError, match="non-negative"):
        conn_type.resolve_connection(window, info=info, first=-1)


# =============================================================================
# The captured definition: one read at construction, none at runtime
# =============================================================================


#: One relation, two vocabularies. Planning them from separate documents keeps a
#: regression in one from hiding behind the other's rows in the same response.


@pytest.mark.django_db
@pytest.mark.parametrize(
    ("vocabulary", "document"),
    [("List", _PLANNED_LIST_DOCUMENT), ("Connection", _PLANNED_CONNECTION_DOCUMENT)],
    ids=["list", "connection"],
)
@pytest.mark.parametrize(
    (
        "custom_hook",
        "cold_cache",
        "warm_cache",
        "expected_hook_calls",
    ),
    [
        (
            False,
            (0, 1, 1),
            (1, 1, 1),
            None,
        ),
        (
            True,
            (0, 1, 0),
            (0, 2, 0),
            [Item, Item],
        ),
    ],
    ids=["default-hook", "custom-hook"],
)
def test_the_optimizer_plans_a_relation_without_reading_the_target_class(
    vocabulary: str,
    document: str,
    cold_cache: tuple[int, int, int],
    warm_cache: tuple[int, int, int],
    expected_hook_calls: list[type[models.Model]] | None,
    *,
    custom_hook: bool,
) -> None:
    """Planning a nested relation spends the walker's resolution, not a fresh read.

    The optimizer plans the same field the finalizer already resolved, and every
    decision it makes about the TARGET - whether the visibility hook runs over the
    child queryset, which model that queryset's seal validates against, and which
    cursor vocabulary the window derives through - comes from the child definition
    ``related_target_for`` handed back. The target's definition attribute is
    replaced by a decoy over a DIFFERENT MODEL once the schema is built, so a
    residual read would move the planned prefetch to another table.

    Both hook flavours run because they need different halves of the capture: a
    hook-less target never enters the visibility runner, while a hook-bearing one
    does and must find the captured model already there. Both plan states are
    covered too, and the cold and warm requests are asserted apart, each against
    the cache counters that say which state it ran in. Calling a second request
    "warm" without reading those counters would pass just as well if caching had
    stopped altogether.

    Package-side because the claim is which definition the plan was built from,
    which no response names; the decoy makes a residual read consequential. The
    consequence has live siblings -
    ``examples/fakeshop/test_query/test_products_visibility_api.py``'s
    planned-relation rows and
    ``examples/fakeshop/test_query/test_keyset_api.py::test_nested_keyset_window_hides_embargoed_rows_and_counts_them_out``
    pin the rows a mis-answered plan would serve.
    """
    services.seed_data(3)
    hook_calls: list[type[models.Model]] | None = [] if custom_hook else None
    suffix = f"{vocabulary}{'Hooked' if custom_hook else 'Bare'}"

    schema, optimizer = _planned_relation_schema(suffix, hook_calls=hook_calls)
    assert optimizer.cache_info().size == 0, optimizer.cache_info()

    item_names = set(Item.objects.values_list("name", flat=True))
    # A hook-less plan is cacheable, so its second request is a hit on the stored
    # entry (``cold_cache`` / ``warm_cache``); a plan carrying a hook is
    # deliberately not cached and is rebuilt.

    cold_rows, cold_counters = _planned_relation_request(schema, optimizer, document, vocabulary)
    assert cold_counters == cold_cache, cold_counters
    assert cold_rows, cold_rows
    assert cold_rows <= item_names, cold_rows

    warm_rows, warm_counters = _planned_relation_request(schema, optimizer, document, vocabulary)
    assert warm_counters == warm_cache, warm_counters
    assert warm_rows == cold_rows, (warm_rows, cold_rows)

    # The hook has to have RUN for its request to say anything about the model
    # the runner was handed; a hook-less target records nothing.
    assert hook_calls == expected_hook_calls, hook_calls


# --- Post-FilterSet seal at the connection field -----------------------------


#: The post-``FilterSet`` seal at the connection field, one row per defect shape.
#: ``(id, override, expected message start, required substrings)``. The filter
#: step runs BEFORE ordering and the Relay window, so an unsealed return would
#: hand every later step a widened, re-routed or already-evaluated queryset.

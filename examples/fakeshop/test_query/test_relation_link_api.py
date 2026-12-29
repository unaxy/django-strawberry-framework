"""Live HTTP execution over relation links beyond a plain pk ``ForeignKey`` onto the row's own model.

A child joins its parent through a ``ForeignObject`` (one or two carrier
columns), a ``ForeignKey`` bound on a non-pk ``to_field``, or an M2M whose
through model's foreign keys bind on non-pk ``to_field`` columns. The optimizer
derives every column of such a link from
``django_strawberry_framework/utils/relations.py::relation_link``: the child's
carrier columns load under the prefetch ``.only()`` and partition the window
when there is exactly one, and the parent's target columns beyond its own key load
under the parent ``.only()``, so no row refetches a deferred link column. A multi-table
child's relation onto its second parent targets that parent's key, which the child
row reaches only through a non-key parent link, so the child ``.only()`` loads it
too. A two-column link has no single partition expression and resolves per parent.
A forward hop loads its own carriers and, on the Prefetch path, every target column
of the link.

A child of such a child reaches that key behind its first parent link, and Django's prefetch
stops at the first link: it matches a reverse foreign key or one-to-one by the row's own key,
another parent's. The optimizer leaves such a relation to the per-parent read, unless a JOIN
serves it, also where a one-to-one leads back to the child's row; a many-to-many, which Django
matches by the column, stays batched. A filter over such a relation, on the child or on its own
children, compares that parent's key too.

A multi-table child can hold a one-to-one onto a model it shares inherited columns with.
Django's JOIN reads those columns off the source row, or not at all, for every such link but
the parent link, so the optimizer prefetches the related row and keeps the parent link's JOIN.
Down that JOIN a column both rows hold is loaded with the parent row, where Django reads it. Up
the parent link Django joins nothing, so the parent row is prefetched.

Fakeshop does not publish every link direction and cardinality exercised here, so
the test-local models of
``tests/optimizer/_link_models.py`` stand in on a holder HTTP mount. Each row compares
the optimized wire against the optimizer-off wire and pins the optimized query count.

A raw JSON filter holder deliberately registers no parent type, so a two-column
relation's ``isnull`` filter tests the stored carriers instead of joining a parent.

A serializer create over fakeshop's ``ShelfLabel`` writes such a link through its carriers.
"""

import datetime as dt
from collections.abc import Callable, Iterator
from typing import Literal

import pytest
import strawberry
from apps.library import models
from asgiref.sync import sync_to_async
from django.db import connection
from django.db.models import QuerySet
from django.test.utils import CaptureQueriesContext
from graphql_client import (
    JSONObject,
    RecordCompiledSql,
    SchemaMount,
    assert_graphql_success,
    captured_sql,
    json_str,
    order_free,
    response_json,
    statement_counts,
)
from rest_framework import serializers
from strategy_schemas import make_django_type
from strawberry import relay
from strawberry.scalars import JSON
from typing_extensions import override

from django_strawberry_framework import (
    DjangoConnection,
    DjangoConnectionField,
    DjangoListField,
    DjangoMutation,
    DjangoMutationField,
    DjangoOptimizerExtension,
    DjangoSchema,
    DjangoType,
    OptimizerHint,
    SerializerMutation,
    finalize_django_types,
    strawberry_config,
)
from django_strawberry_framework.filters import FilterSet, RelatedFilter
from django_strawberry_framework.registry import registry
from django_strawberry_framework.testing import AsyncTestClient
from django_strawberry_framework.utils._narrowing import is_dict, is_list, is_str, require
from tests._idioms import ModelSerializerBase, PingQuery, is_object_dict, is_object_list, saved_pk
from tests.optimizer._link_models import (
    LnkAnnex,
    LnkBoth,
    LnkColumnChild,
    LnkGrand,
    LnkHall,
    LnkKiosk,
    LnkLeft,
    LnkLeftKin,
    LnkLeftNote,
    LnkOptionalPairChild,
    LnkOwnKeyChild,
    LnkPairChild,
    LnkParent,
    LnkRight,
    LnkRightBadge,
    LnkRightNote,
    LnkRightTag,
    LnkSite,
    LnkSlugChild,
    LnkTag,
    add_grandchildren,
    add_linked_sites,
    grandchild_tables,
    link_fixture_tables,
    second_link_tables,
    second_parent_tables,
)

pytestmark = pytest.mark.usefixtures("private_registry")


_MOUNT = SchemaMount(__name__, "graphql-link/", async_route="graphql-link-async/")
urlpatterns = _MOUNT.urlpatterns


def _post(schema: DjangoSchema, query: str) -> JSONObject:
    """Send the operation through the package view using the current holder schema."""
    with _MOUNT.serving(schema):
        return assert_graphql_success(query, url="/graphql-link/")


def _link_statements(captured: CaptureQueriesContext) -> list[str]:
    """The statements over the synthetic link graph, excluding middleware queries."""
    return [
        sql for sql in captured_sql(captured) if '"products_lnk' in sql or "`products_lnk" in sql
    ]


#: The child table each one-column relation or root reads.
_CHILD_TABLES = {
    "columnChildren": "products_lnkcolumnchild",
    "slugChildren": "products_lnkslugchild",
    "columnChildrenConnection": "products_lnkcolumnchild",
    "slugChildrenConnection": "products_lnkslugchild",
}


@pytest.fixture
def link_tables() -> Iterator[None]:
    """Materialize and seed the link fixture tables for one row."""
    with link_fixture_tables(connection):
        yield


def _parent_visibility(
    _cls: type[DjangoType],
    queryset: QuerySet[LnkParent],
    _info: object,
    **_kwargs: object,
) -> QuerySet[LnkParent]:
    """An identity ``get_queryset`` hook: forces every hop onto the parent into a ``Prefetch``."""
    return queryset


def _schema(*, optimizer: bool, parent_hook: bool) -> DjangoSchema:
    registry.clear()
    make_django_type("LnkPairChildType", LnkPairChild, ("id", "name"))
    column_type = make_django_type("LnkColumnChildType", LnkColumnChild, ("id", "name", "parent"))
    slug_type = make_django_type("LnkSlugChildType", LnkSlugChild, ("id", "name", "parent"))
    tag_type = make_django_type(
        "LnkTagType",
        LnkTag,
        ("id", "name", "parents"),
        meta_extra={"relation_shapes": {"parents": "both"}},
    )
    relations = (
        "pair_children",
        "column_children",
        "slug_children",
        "tags",
    )
    parent_type = make_django_type(
        "LnkParentType",
        LnkParent,
        ("id", "label", *relations),
        meta_extra={"relation_shapes": dict.fromkeys(relations, "both")},
        namespace_extra=(
            {"get_queryset": classmethod(_parent_visibility)} if parent_hook else None
        ),
    )
    finalize_django_types()
    query_cls = strawberry.type(
        type(
            "Query",
            (),
            {
                "__annotations__": {
                    "parents": list[parent_type],
                    "parents_connection": DjangoConnection[parent_type],
                    "column_children": list[column_type],
                    "slug_children": list[slug_type],
                    "tags": list[tag_type],
                },
                "parents": DjangoListField(parent_type),
                "parents_connection": DjangoConnectionField(parent_type),
                "column_children": DjangoListField(column_type),
                "slug_children": DjangoListField(slug_type),
                "tags": DjangoListField(tag_type),
            },
        ),
    )
    extensions = []
    if optimizer:
        extension = DjangoOptimizerExtension()
        extensions = [lambda: extension]
    return DjangoSchema(query=query_cls, config=strawberry_config(), extensions=extensions)


def _run(query: str, *, parent_hook: bool = False) -> tuple["_WireData", dict[str, int]]:
    """Execute ``query`` optimized; return its data and per-table reads after the oracle agrees."""
    expected = _post(_schema(optimizer=False, parent_hook=parent_hook), query)
    schema = _schema(optimizer=True, parent_hook=parent_hook)
    with CaptureQueriesContext(connection) as ctx:
        data = _post(schema, query)
    assert data == expected
    return require(data, is_object_dict), statement_counts(_link_statements(ctx))


#: One decoded GraphQL wire object; each member is narrowed where a test reads it.
_WireData = dict[object, object]


def _at(value: object, *keys: str) -> object:
    """The member of wire value ``value`` at the object-key path ``keys``."""
    for key in keys:
        assert is_object_dict(value), value
        value = value[key]
    return value


def _list_at(value: object, *keys: str) -> list[object]:
    """The wire list member of ``value`` at the object-key path ``keys``."""
    return require(_at(value, *keys), is_object_list)


def _names(rows: list[object], key: str) -> list[list[object]]:
    return [[_at(child, "name") for child in _list_at(row, key)] for row in rows]


def _edge_names(rows: list[object], key: str) -> list[list[object]]:
    return [[_at(edge, "node", "name") for edge in _list_at(row, key, "edges")] for row in rows]


_EXPECTED_ROWS = [["a1", "a2", "a3"], ["b1"], []]
_EXPECTED_PAGE = [["a1", "a2"], ["b1"], []]


@pytest.mark.django_db(transaction=True)
@pytest.mark.usefixtures("link_tables")
def test_two_column_link_list_prefetch_loads_every_carrier() -> None:
    """A plain list over the two-column link is one parent query plus one prefetch.

    The prefetch ``.only()`` carries both ``p_tenant`` and ``p_code`` (the
    attach key), and the parent ``.only()`` carries ``tenant`` and ``code`` (the
    link targets the selection never names), so no row refetches either.
    """
    data, queries = _run("{ parents { label pairChildren { name } } }")
    assert _names(_list_at(data, "parents"), "pairChildren") == _EXPECTED_ROWS
    assert queries == {"products_lnkparent": 1, "products_lnkpairchild": 1}


_LINK_CONNECTION_ROOT_ROWS: list[tuple[str, Callable[[_WireData], list[object]]]] = [
    (
        "{ parents { label pairChildrenConnection(first: 2) { edges { node { name } } } } }",
        lambda data: _list_at(data, "parents"),
    ),
    (
        (
            "{ parentsConnection(first: 10) { edges { node { label "
            "pairChildrenConnection(first: 2) { edges { node { name } } } } } } }"
        ),
        lambda data: [_at(edge, "node") for edge in _list_at(data, "parentsConnection", "edges")],
    ),
]


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize(
    ("query", "rows_of"),
    _LINK_CONNECTION_ROOT_ROWS,
    ids=["list_root", "connection_root"],
)
@pytest.mark.usefixtures("link_tables")
def test_two_column_link_connection_resolves_per_parent(
    query: str,
    rows_of: Callable[[_WireData], list[object]],
) -> None:
    """A nested connection over the two-column link has no partition and resolves per parent.

    The window is left unplanned (one page query per parent after the root
    query), the parent rows still carry the link targets, and the pages match
    the optimizer-off wire exactly.
    """
    data, queries = _run(query)
    assert _edge_names(rows_of(data), "pairChildrenConnection") == _EXPECTED_PAGE
    assert queries == {"products_lnkparent": 1, "products_lnkpairchild": 3}


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize(
    ("relation", "query"),
    [
        ("columnChildren", "{ parents { label columnChildren { name } } }"),
        ("slugChildren", "{ parents { label slugChildren { name } } }"),
    ],
    ids=["one_column_foreign_object", "to_field_foreign_key"],
)
@pytest.mark.usefixtures("link_tables")
def test_one_column_link_list_prefetch_is_batched(relation: str, query: str) -> None:
    """A plain list over a one-column link is one parent query plus one prefetch.

    The child carrier (``p_id`` / the ``slug`` FK column) and, for the
    ``to_field`` link, the parent's ``slug`` load in the projections, so
    neither side refetches per row.
    """
    data, queries = _run(query)
    assert _names(_list_at(data, "parents"), relation) == _EXPECTED_ROWS
    assert queries == {"products_lnkparent": 1, _CHILD_TABLES[relation]: 1}


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize(
    ("relation", "query"),
    [
        (
            "columnChildrenConnection",
            "{ parents { label columnChildrenConnection(first: 2) { edges { node { name } } } } }",
        ),
        (
            "slugChildrenConnection",
            "{ parents { label slugChildrenConnection(first: 2) { edges { node { name } } } } }",
        ),
    ],
    ids=["one_column_foreign_object", "to_field_foreign_key"],
)
@pytest.mark.usefixtures("link_tables")
def test_one_column_link_connection_is_one_window(relation: str, query: str) -> None:
    """A nested connection over a one-column link is one root query plus one window.

    The window partitions by the lone carrier column, and both projections load
    the link columns, so no page row and no parent refetches a deferred column.
    """
    data, queries = _run(query)
    assert _edge_names(_list_at(data, "parents"), relation) == _EXPECTED_PAGE
    assert queries == {"products_lnkparent": 1, _CHILD_TABLES[relation]: 1}


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize(
    "root",
    ["columnChildren", "slugChildren"],
    ids=["one_column_foreign_object", "to_field_foreign_key"],
)
@pytest.mark.usefixtures("link_tables")
def test_forward_link_prefetch_loads_the_child_carrier(root: str) -> None:
    """A forward hop downgraded to a ``Prefetch`` is one child query plus one parent query.

    The parent type's ``get_queryset`` forces the ``Prefetch``, whose attach reads
    the child row's carrier (``p_id``, or the ``slug`` FK column): the child
    ``.only()`` carries it, so no child row refetches it.
    """
    data, queries = _run(f"{{ {root} {{ name parent {{ label }} }} }}", parent_hook=True)
    assert [_at(row, "parent", "label") for row in _list_at(data, root)] == [
        "pa",
        "pa",
        "pa",
        "pb",
    ]
    assert queries == {_CHILD_TABLES[root]: 1, "products_lnkparent": 1}


@pytest.mark.django_db(transaction=True)
@pytest.mark.usefixtures("link_tables")
def test_conflicting_alias_connection_loads_the_parent_link_columns() -> None:
    """A connection refused for conflicting alias arguments still loads the parent ``slug``.

    Two aliases of one parent hop select the nested connection with different
    ``first:`` under one response key, so the planner leaves it to per-parent
    resolution; that resolution reads each parent's ``slug``, which the
    ``select_related`` projection (``parent__label`` selected, ``slug`` not)
    still carries, so no parent row refetches it: one root query plus one page
    query per child row and alias.
    """
    query = (
        "{ slugChildren { name "
        "a: parent { label slugChildrenConnection(first: 1) { edges { node { name } } } } "
        "b: parent { label slugChildrenConnection(first: 2) { edges { node { name } } } } } }"
    )
    data, queries = _run(query)
    first_child = _list_at(data, "slugChildren")[0]
    assert [
        _at(edge, "node", "name")
        for edge in _list_at(first_child, "a", "slugChildrenConnection", "edges")
    ] == [
        "a1",
    ]
    assert [
        _at(edge, "node", "name")
        for edge in _list_at(first_child, "b", "slugChildrenConnection", "edges")
    ] == ["a1", "a2"]
    assert queries == {"products_lnkslugchild": 1 + 4 * 2}


def _leaf(node: object) -> str:
    assert is_dict(node)
    leaf = node.get("name", node.get("label"))
    assert isinstance(leaf, str)
    return leaf


def _related_nodes(related: object) -> list[object]:
    """One wire row's related rows: a list field's items, or a connection's edge nodes."""
    if is_list(related):
        return related
    assert is_dict(related)
    edges = related["edges"]
    assert is_list(edges)
    nodes: list[object] = []
    for edge in edges:
        assert is_dict(edge)
        nodes.append(edge["node"])
    return nodes


def _m2m_rows(data: _WireData) -> list[list[str]]:
    """Each root row's related leaves, from a list field or a connection's edges."""
    root = require(data.get("parents", data.get("tags")), is_object_list)
    rows: list[list[str]] = []
    for row in root:
        assert is_object_dict(row)
        related = next(value for key, value in row.items() if key not in {"label", "name"})
        rows.append([_leaf(node) for node in _related_nodes(related)])
    return rows


_M2M_ROWS = {
    "forward_list": ("{ parents { label tags { name } } }", [["t1", "t2", "t3"], ["t1"], []]),
    "forward_connection": (
        "{ parents { label tagsConnection(first: 2) { edges { node { name } } } } }",
        [["t1", "t2"], ["t1"], []],
    ),
    "reverse_list": ("{ tags { name parents { label } } }", [["pa", "pb"], ["pa"], ["pa"]]),
    "reverse_connection": (
        "{ tags { name parentsConnection(first: 1) { edges { node { label } } } } }",
        [["pa"], ["pa"], ["pa"]],
    ),
}


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("row", list(_M2M_ROWS), ids=list(_M2M_ROWS))
@pytest.mark.usefixtures("link_tables")
def test_m2m_through_to_field_link_loads_the_source_key(row: str) -> None:
    """An M2M hop whose through FK targets a non-pk column loads that column on the source.

    Django matches through rows to source rows by the through FK's target
    (``LnkParent.slug`` forward, ``LnkTag.code`` reverse), reading it off every
    source row; the source ``.only()`` carries it, so a list or a window is one
    root query plus one batched query, with the optimizer-off wire's rows.
    """
    query, expected_rows = _M2M_ROWS[row]
    data, queries = _run(query)
    assert _m2m_rows(data) == expected_rows
    assert queries == {"products_lnkparent": 1, "products_lnktag": 1}


def _pair_parent_schema(*, optimizer: bool, route: str) -> DjangoSchema:
    """Expose the two-column forward ``ForeignObject`` through a consumer-authored field.

    ``"annotation"`` annotates ``parent`` over a target whose ``get_queryset``
    forces a ``Prefetch``; ``"hint"`` assigns a resolver and opts back into
    planning with ``OptimizerHint.prefetch_related()``.
    """
    registry.clear()
    parent_namespace: dict[str, object] = {
        "Meta": type("Meta", (), {"model": LnkParent, "fields": ("id", "label")}),
    }
    if route == "annotation":
        parent_namespace["get_queryset"] = classmethod(_parent_visibility)
    parent_type = type("LnkParentType", (DjangoType,), parent_namespace)
    child_meta: dict[str, object] = {"model": LnkPairChild, "fields": ("id", "name", "parent")}
    child_namespace: dict[str, object] = {"__annotations__": {"parent": parent_type | None}}
    if route == "hint":
        child_meta["optimizer_hints"] = {"parent": OptimizerHint.prefetch_related()}

        def _parent(root: LnkPairChild) -> LnkParent | None:
            return root.parent

        child_namespace["parent"] = strawberry.field(
            resolver=_parent,
            graphql_type=parent_type | None,
        )
    child_namespace["Meta"] = type("Meta", (), child_meta)
    child_type = type("LnkPairChildType", (DjangoType,), child_namespace)
    finalize_django_types()
    query_cls = strawberry.type(
        type(
            "Query",
            (),
            {"__annotations__": {"pairs": list[child_type]}, "pairs": DjangoListField(child_type)},
        ),
    )
    extensions = []
    if optimizer:
        extension = DjangoOptimizerExtension()
        extensions = [lambda: extension]
    return DjangoSchema(query=query_cls, config=strawberry_config(), extensions=extensions)


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("route", ["annotation", "hint"], ids=["visibility_hook", "prefetch_hint"])
@pytest.mark.usefixtures("link_tables")
def test_consumer_authored_two_column_forward_link_prefetch_loads_every_target(
    route: str,
) -> None:
    """A prefetched two-column forward link is one child query plus one parent query.

    Django attaches each prefetched parent by the link's targets (``tenant``,
    ``code``), which ``relation_link`` names and the parent ``.only()`` carries,
    alongside the child's two carriers, so no row on either side refetches.
    """
    query = "{ pairs { name parent { label } } }"
    expected = _post(_pair_parent_schema(optimizer=False, route=route), query)
    schema = _pair_parent_schema(optimizer=True, route=route)
    with CaptureQueriesContext(connection) as ctx:
        data = _post(schema, query)
    assert data == expected
    assert [
        (_at(row, "name"), _at(row, "parent", "label")) for row in _list_at(data, "pairs")
    ] == [
        ("a1", "pa"),
        ("a2", "pa"),
        ("a3", "pa"),
        ("b1", "pb"),
    ]
    assert statement_counts(_link_statements(ctx)) == {
        "products_lnkpairchild": 1,
        "products_lnkparent": 1,
    }


def _generated_pair_schema(
    *,
    optimizer: bool,
    parent_hook: bool,
    child_model: type = LnkPairChild,
) -> DjangoSchema:
    """Expose a two-column forward ``ForeignObject`` as the generated ``parent`` field.

    The child type names ``parent`` in ``Meta.fields``; the parent type exposes
    the reverse ``pair_children`` of ``LnkPairChild`` as a list and a
    connection, so a selection can walk the link forward and back. ``parent_hook`` gives the
    parent type an identity ``get_queryset``, which turns the forward hop into a
    ``Prefetch``.
    """
    registry.clear()
    reverse = ("pair_children",) if child_model is LnkPairChild else ()
    make_django_type(
        "LnkParentType",
        LnkParent,
        ("id", "label", *reverse),
        meta_extra={"relation_shapes": dict.fromkeys(reverse, "both")} if reverse else None,
        namespace_extra=(
            {"get_queryset": classmethod(_parent_visibility)} if parent_hook else None
        ),
    )
    child_type = make_django_type(
        f"{child_model.__name__}Type",
        child_model,
        ("id", "name", "parent"),
    )
    finalize_django_types()
    query_cls = strawberry.type(
        type(
            "Query",
            (),
            {
                "__annotations__": {
                    "pairs": list[child_type],
                    "pairs_connection": DjangoConnection[child_type],
                },
                "pairs": DjangoListField(child_type),
                "pairs_connection": DjangoConnectionField(child_type),
            },
        ),
    )
    extensions = []
    if optimizer:
        extension = DjangoOptimizerExtension()
        extensions = [lambda: extension]
    return DjangoSchema(query=query_cls, config=strawberry_config(), extensions=extensions)


def _run_generated(
    query: str,
    *,
    parent_hook: bool = False,
    child_model: type = LnkPairChild,
) -> tuple[_WireData, list[str]]:
    """Execute ``query`` optimized over the generated link; return its data and SQL.

    The optimizer-off wire is the oracle: the optimized data must equal it.
    """
    expected = _post(
        _generated_pair_schema(
            optimizer=False,
            parent_hook=parent_hook,
            child_model=child_model,
        ),
        query,
    )
    schema = _generated_pair_schema(
        optimizer=True,
        parent_hook=parent_hook,
        child_model=child_model,
    )
    with CaptureQueriesContext(connection) as ctx:
        data = _post(schema, query)
    assert data == expected
    return require(data, is_object_dict), _link_statements(ctx)


def _pair_rows(data: _WireData) -> list[object]:
    """The child rows of a ``pairs`` list or a ``pairsConnection`` page."""
    if "pairs" in data:
        return _list_at(data, "pairs")
    return [_at(edge, "node") for edge in _list_at(data, "pairsConnection", "edges")]


_PAIR_PARENTS = [
    ("a1", "pa"),
    ("a2", "pa"),
    ("a3", "pa"),
    ("b1", "pb"),
]


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize(
    "query",
    [
        "{ pairs { name parent { label } } }",
        "{ pairsConnection(first: 10) { edges { node { name parent { label } } } } }",
    ],
    ids=["list_root", "connection_root"],
)
@pytest.mark.parametrize(
    ("parent_hook", "queries"),
    [
        (False, {"products_lnkpairchild": 1}),
        (True, {"products_lnkpairchild": 1, "products_lnkparent": 1}),
    ],
    ids=["select_related", "prefetch"],
)
@pytest.mark.usefixtures("link_tables")
def test_generated_two_column_forward_link_resolves_every_parent(
    query: str,
    *,
    parent_hook: bool,
    queries: dict[str, int],
) -> None:
    """The generated forward field over a two-column link joins on both columns.

    ``pa`` and ``pb`` share ``code="A"`` under different tenants, so a link that
    joined on one column would hand ``b1`` the wrong parent. Without a parent
    ``get_queryset`` the hop is one ``select_related`` join; with one it is a
    ``Prefetch`` matched on ``(tenant, code)``, one query more.
    """
    data, sql = _run_generated(query, parent_hook=parent_hook)
    assert [
        (_at(row, "name"), _at(row, "parent", "label")) for row in _pair_rows(data)
    ] == _PAIR_PARENTS
    assert statement_counts(sql) == queries


@pytest.mark.django_db(transaction=True)
@pytest.mark.usefixtures("link_tables")
def test_generated_two_column_forward_link_id_selection_joins_the_parent() -> None:
    """An id-only selection over the link reads the parent row, never one carrier column.

    FK-id elision answers an id-only hop from the source row's one link column;
    a two-column link has no such column, so the hop stays a join and every
    child gets its own parent's pk.
    """
    data, sql = _run_generated("{ pairs { name parent { id } } }")
    parent_ids = dict(LnkParent.objects.values_list("label", "id"))
    assert [
        (_at(row, "name"), int(relay.from_base64(require(_at(row, "parent", "id"), is_str))[1]))
        for row in _list_at(data, "pairs")
    ] == [(name, parent_ids[label]) for name, label in _PAIR_PARENTS]
    assert statement_counts(sql) == {"products_lnkpairchild": 1}
    assert 'JOIN "products_lnkparent"' in sql[0]


def _parent_children(row: object) -> tuple[object, list[str]]:
    """One pair row's parent label and the leaves its parent's reverse relation returns."""
    parent = require(_at(row, "parent"), is_object_dict)
    related = next(value for key, value in parent.items() if key != "label")
    return parent["label"], [_leaf(node) for node in _related_nodes(related)]


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize(
    ("relation", "queries", "siblings"),
    [
        ("pairChildren { name }", 2, {"pa": ["a1", "a2", "a3"], "pb": ["b1"]}),
        (
            "pairChildrenConnection(first: 2) { edges { node { name } } }",
            1 + 4,
            {"pa": ["a1", "a2"], "pb": ["b1"]},
        ),
    ],
    ids=["reverse_list", "reverse_connection"],
)
@pytest.mark.usefixtures("link_tables")
def test_generated_two_column_forward_link_round_trips_through_the_reverse_side(
    relation: str,
    queries: int,
    siblings: dict[str, list[str]],
) -> None:
    """Forward over the link and back through its reverse side returns each parent's children.

    The reverse list prefetches on both carriers (one query after the join);
    the reverse connection has no single partition column and pages per
    parent row.
    """
    data, sql = _run_generated(f"{{ pairs {{ name parent {{ label {relation} }} }} }}")
    assert [_parent_children(row) for row in _list_at(data, "pairs")] == [
        (label, siblings[label]) for _name, label in _PAIR_PARENTS
    ]
    assert statement_counts(sql) == {"products_lnkpairchild": queries}


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize(
    ("parent_hook", "queries", "joined"),
    [
        (False, {"products_lnkoptionalpairchild": 1}, True),
        (True, {"products_lnkoptionalpairchild": 1, "products_lnkparent": 1}, False),
    ],
    ids=["select_related", "prefetch"],
)
@pytest.mark.usefixtures("link_tables")
def test_generated_nullable_two_column_forward_link_resolves_absent_parents_to_null(
    *,
    parent_hook: bool,
    queries: dict[str, int],
    joined: bool,
) -> None:
    """A ``null=True`` link over nullable carriers is null wherever no parent matches.

    Both carriers ``NULL``, one carrier ``NULL`` and carriers matching no parent
    all resolve ``null`` and keep their row: the join is an outer join, and the
    prefetch, which joins no parent into the child query, leaves the unmatched rows
    without a parent.
    """
    data, sql = _run_generated(
        "{ pairs { name parent { label } } }",
        parent_hook=parent_hook,
        child_model=LnkOptionalPairChild,
    )
    assert [
        (_at(row, "name"), _at(row, "parent") and _at(row, "parent", "label"))
        for row in _list_at(data, "pairs")
    ] == [
        ("o1", "pa"),
        ("o2", None),
        ("o3", None),
        ("o4", None),
    ]
    assert statement_counts(sql) == queries
    assert ('LEFT OUTER JOIN "products_lnkparent"' in sql[0]) is joined, sql


def _unregistered_pair_filter_schema() -> DjangoSchema:
    class PairFilter(FilterSet):
        class Meta:
            model = LnkOptionalPairChild
            fields = {"parent": ["isnull"]}

    class PairOutput(DjangoType):
        class Meta:
            model = LnkOptionalPairChild
            fields = ("name",)

    def resolve_rows(
        root: object,
        info: strawberry.Info[object, object],
        where: JSON,
    ) -> QuerySet[LnkOptionalPairChild]:
        del root
        return PairFilter.apply_sync(where, LnkOptionalPairChild.objects.order_by("id"), info)

    def resolve_all(root: object) -> QuerySet[LnkOptionalPairChild]:
        del root
        return LnkOptionalPairChild.objects.order_by("id")

    @strawberry.type
    class Query:
        rows: QuerySet[LnkOptionalPairChild] = strawberry.field(
            resolver=resolve_rows,
            graphql_type=list[PairOutput],
        )
        all_rows: QuerySet[LnkOptionalPairChild] = strawberry.field(
            resolver=resolve_all,
            graphql_type=list[PairOutput],
        )

    finalize_django_types()
    optimizer = DjangoOptimizerExtension()
    return DjangoSchema(
        query=Query,
        config=strawberry_config(),
        extensions=[lambda: optimizer],
    )


@pytest.mark.django_db(transaction=True)
@pytest.mark.usefixtures("link_tables")
@pytest.mark.parametrize(
    ("is_null", "names"),
    [(True, ["o2", "o3"]), (False, ["o1", "o4"])],
    ids=["null-carrier", "set-carriers"],
)
def test_unregistered_two_column_relation_filters_test_null_carriers_without_joining_a_parent(
    *,
    is_null: bool,
    names: list[str],
) -> None:
    """A dangling pair with two set carriers stays nonnull; either null carrier answers null."""
    schema = _unregistered_pair_filter_schema()
    literal = "true" if is_null else "false"
    query = "{ rows(where: { parent: { is_null: " + literal + " } }) { name } allRows { name } }"
    with CaptureQueriesContext(connection) as captured:
        payload = _post(schema, query)
    assert payload == {
        "rows": [{"name": name} for name in names],
        "allRows": [
            {"name": name}
            for name in (
                "o1",
                "o2",
                "o3",
                "o4",
            )
        ],
    }, payload
    statements = _link_statements(captured)
    assert statement_counts(statements) == {"products_lnkoptionalpairchild": 2}, statements
    assert all(" JOIN " not in statement.upper() for statement in statements), statements
    assert all('"products_lnkparent"' not in statement for statement in statements), statements


def _second_parent_prefetch(
    _cls: type[DjangoType],
    queryset: QuerySet[LnkBoth],
    _info: object,
    **_kwargs: object,
) -> QuerySet[LnkBoth]:
    """A hook prefetching the second parent's notes itself, with none of them selected."""
    return queryset.prefetch_related("notes")


def _second_parent_schema(*, optimizer: bool, hook: bool) -> DjangoSchema:
    registry.clear()
    make_django_type("LnkRightNoteType", LnkRightNote, ("id", "name"))
    make_django_type("LnkRightTagType", LnkRightTag, ("id", "name"))
    both_type = make_django_type(
        "LnkBothType",
        LnkBoth,
        ("name", "notes", "tags"),
        meta_extra={"relation_shapes": {"notes": "both", "tags": "both"}},
        namespace_extra=({"get_queryset": classmethod(_second_parent_prefetch)} if hook else None),
    )
    finalize_django_types()
    query_cls = strawberry.type(
        type(
            "Query",
            (),
            {"__annotations__": {"rows": list[both_type]}, "rows": DjangoListField(both_type)},
        ),
    )
    extensions = []
    if optimizer:
        extension = DjangoOptimizerExtension()
        extensions = [lambda: extension]
    return DjangoSchema(query=query_cls, config=strawberry_config(), extensions=extensions)


def _second_parent_rows(data: object) -> list[list[str]]:
    """Each child's related leaves; ``[]`` for a child whose selection reads only its name."""
    rows: list[list[str]] = []
    for child in _list_at(data, "rows"):
        assert is_object_dict(child)
        related = [value for key, value in child.items() if key != "name"]
        rows.append([_leaf(node) for node in _related_nodes(related[0])] if related else [])
    return rows


_SECOND_PARENT_ROWS: dict[str, tuple[str, list[list[str]]]] = {
    "reverse_fk_list": ("{ rows { name notes { name } } }", [["n1", "n2"], ["n3"], []]),
    "reverse_fk_connection": (
        "{ rows { name notesConnection(first: 1) { edges { node { name } } } } }",
        [["n1"], ["n3"], []],
    ),
    "reverse_m2m_list": ("{ rows { name tags { name } } }", [["t1", "t2"], ["t1"], []]),
    "hook_prefetch": ("{ rows { name } }", [[], [], []]),
}
#: The table each second-parent row's one batched query reads.
_SECOND_PARENT_BATCH = {
    "reverse_fk_list": "products_lnkrightnote",
    "reverse_fk_connection": "products_lnkrightnote",
    "reverse_m2m_list": "products_lnkrighttag",
    "hook_prefetch": "products_lnkrightnote",
}


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("row", list(_SECOND_PARENT_ROWS), ids=list(_SECOND_PARENT_ROWS))
def test_second_parent_link_loads_its_key_with_the_child_row(row: str) -> None:
    """A relation onto a multi-table child's second parent reads that parent's key per row.

    Django reads the key off each child row as ``right_key``, which the child reaches only
    through its non-key ``lnkright_ptr`` link; the child ``.only()`` carries it, so a list, a
    window or a hook's own prefetch is one root query plus one batched query, with the
    optimizer-off wire's rows.
    """
    query, expected_rows = _SECOND_PARENT_ROWS[row]
    hook = row == "hook_prefetch"
    with second_parent_tables(connection):
        expected = _post(_second_parent_schema(optimizer=False, hook=hook), query)
        schema = _second_parent_schema(optimizer=True, hook=hook)
        with CaptureQueriesContext(connection) as captured:
            data = _post(schema, query)
    assert data == expected
    assert [_at(child, "name") for child in _list_at(data, "rows")] == ["a", "b", "c"]
    assert _second_parent_rows(data) == expected_rows
    statements = _link_statements(captured)
    assert statement_counts(statements) == {"products_lnkboth": 1, _SECOND_PARENT_BATCH[row]: 1}, (
        statements
    )


def _first_notes_hidden(
    _cls: type[DjangoType],
    queryset: QuerySet[LnkRightNote],
    _info: object,
    **_kwargs: object,
) -> QuerySet[LnkRightNote]:
    """A visibility hook hiding the first grandchild's note."""
    return queryset.exclude(name="note 0")


def _grandchild_schema(
    *,
    optimizer: bool = True,
    strictness: Literal["off", "raise"] = "off",
    hook: bool = False,
    hint: OptimizerHint | None = None,
) -> DjangoSchema:
    """Mount the grandchildren; ``hook`` narrows the notes, ``hint`` plans them by hand."""
    registry.clear()
    make_django_type(
        "LnkRightNoteType",
        LnkRightNote,
        ("id", "name", "right"),
        namespace_extra={"get_queryset": classmethod(_first_notes_hidden)} if hook else None,
    )
    make_django_type("LnkRightTagType", LnkRightTag, ("id", "name"))
    make_django_type("LnkRightType", LnkRight, ("right_key", "notes"), node=False)
    make_django_type("LnkRightBadgeType", LnkRightBadge, ("name", "right"), node=False)
    make_django_type("LnkLeftKinType", LnkLeftKin, ("name",), node=False)
    make_django_type("LnkLeftNoteType", LnkLeftNote, ("name",), node=False)
    make_django_type("LnkLeftType", LnkLeft, ("id", "name", "left_notes"), node=False)
    grand_type = make_django_type(
        "LnkGrandType",
        LnkGrand,
        (
            "name",
            "right_key",
            "notes",
            "tags",
            "badge",
            "kin",
            "lnkboth_ptr",
        ),
        meta_extra={
            "relation_shapes": {"notes": "both", "tags": "both"},
            "optimizer_hints": {"notes": hint} if hint is not None else {},
        },
    )
    both_type = make_django_type(
        "LnkBothType",
        LnkBoth,
        (
            "id",
            "name",
            "right_key",
            "notes",
            "lnkgrand",
        ),
        node=False,
    )
    own_type = make_django_type(
        "LnkOwnKeyChildType",
        LnkOwnKeyChild,
        ("name", "left_notes", "left"),
        node=False,
    )
    finalize_django_types()

    @strawberry.type
    class Query:
        def _doubles(self) -> QuerySet[LnkBoth]:
            return LnkBoth.objects.order_by("pk")

        def _grands(self) -> QuerySet[LnkGrand]:
            return LnkGrand.objects.order_by("pk")

        def _owns(self) -> QuerySet[LnkOwnKeyChild]:
            return LnkOwnKeyChild.objects.order_by("pk")

        doubles: object = strawberry.field(resolver=_doubles, graphql_type=list[both_type])
        grands: object = strawberry.field(resolver=_grands, graphql_type=list[grand_type])
        owns: object = strawberry.field(resolver=_owns, graphql_type=list[own_type])

    extension = DjangoOptimizerExtension(strictness=strictness)
    return DjangoSchema(
        query=Query,
        config=strawberry_config(),
        extensions=[lambda: extension] if optimizer else [],
        error_policy={"enabled": strictness == "off"},
    )


def _right_key(number: int) -> int:
    """The key the ``number``-th grandchild holds of its second parent."""
    return LnkGrand.objects.get(name=f"grand {number}").right_key


#: One document per relation of a grandchild: the row it answers for one number, the statements
#: that read the relation for each row, and those that read it once for all.
_GRANDCHILD_LINKS: dict[
    str,
    tuple[str, Callable[[int], JSONObject], dict[str, int], list[str]],
] = {
    "reverse_fk": (
        "{ rows: grands { name notes { name } } }",
        lambda n: {"name": f"grand {n}", "notes": [{"name": f"note {n}"}]},
        {"products_lnkrightnote": 1},
        [],
    ),
    "connection": (
        "{ rows: grands { notesConnection(first: 1) { edges { node { name } } } } }",
        lambda n: {"notesConnection": {"edges": [{"node": {"name": f"note {n}"}}]}},
        {"products_lnkrightnote": 1},
        [],
    ),
    "through_the_parent_link": (
        "{ rows: grands { name lnkbothPtr { notes { name } } } }",
        lambda n: {"name": f"grand {n}", "lnkbothPtr": {"notes": [{"name": f"note {n}"}]}},
        {},
        ["products_lnkboth", "products_lnkrightnote"],
    ),
    "one_to_one_from_a_relative": (
        "{ rows: grands { name kin { name } } }",
        lambda n: {"name": f"grand {n}", "kin": {"name": f"kin {n}"}},
        {"products_lnkleftkin": 1},
        [],
    ),
    "one_to_one_joined": (
        "{ rows: grands { name badge { name } } }",
        lambda n: {"name": f"grand {n}", "badge": {"name": f"badge {n}"}},
        {},
        [],
    ),
    "back_over_a_one_to_one": (
        "{ rows: grands { badge { right { notes { name } } } } }",
        lambda n: {"badge": {"right": {"notes": [{"name": f"note {n}"}]}}},
        {"products_lnkrightnote": 1},
        [],
    ),
    "many_to_many": (
        "{ rows: grands { name tags { name } } }",
        lambda n: {"name": f"grand {n}", "tags": [{"name": f"tag {n}"}]},
        {},
        ["products_lnkrighttag"],
    ),
    "many_to_many_connection": (
        "{ rows: grands { tagsConnection(first: 1) { edges { node { name } } } } }",
        lambda n: {"tagsConnection": {"edges": [{"node": {"name": f"tag {n}"}}]}},
        {},
        ["products_lnkrighttag"],
    ),
    "down_a_shared_column": (
        "{ rows: doubles { lnkgrand { name } } }",
        lambda n: {"lnkgrand": {"name": f"grand {n}"}},
        {},
        [],
    ),
    "down_the_second_parents_key": (
        "{ rows: doubles { name lnkgrand { rightKey } } }",
        lambda n: {"name": f"grand {n}", "lnkgrand": {"rightKey": _right_key(n)}},
        {},
        [],
    ),
    "down_and_on_by_that_key": (
        "{ rows: doubles { lnkgrand { notes { name } } } }",
        lambda n: {"lnkgrand": {"notes": [{"name": f"note {n}"}]}},
        {"products_lnkrightnote": 1},
        [],
    ),
    "down_and_back_up": (
        "{ rows: doubles { lnkgrand { lnkbothPtr { rightKey notes { name } } } } }",
        lambda n: {
            "lnkgrand": {
                "lnkbothPtr": {"rightKey": _right_key(n), "notes": [{"name": f"note {n}"}]},
            },
        },
        {},
        ["products_lnkrightnote"],
    ),
    "up_a_shared_column": (
        "{ rows: grands { lnkbothPtr { name } } }",
        lambda n: {"lnkbothPtr": {"name": f"grand {n}"}},
        {},
        ["products_lnkboth"],
    ),
    "up_an_inherited_key": (
        "{ rows: grands { lnkbothPtr { id } } }",
        lambda n: {"lnkbothPtr": {"id": saved_pk(LnkGrand.objects.get(name=f"grand {n}"))}},
        {},
        ["products_lnkboth"],
    ),
    "up_the_key_alone": (
        "{ rows: owns { left { id } } }",
        lambda n: {"left": {"id": saved_pk(LnkOwnKeyChild.objects.get(name=f"own {n}").left)}},
        {},
        [],
    ),
    "up_past_an_own_key": (
        "{ rows: owns { left { name leftNotes { name } } } }",
        lambda n: {"left": {"name": f"own {n}", "leftNotes": [{"name": f"left note {n}"}]}},
        {},
        ["products_lnkleft", "products_lnkleftnote"],
    ),
    "behind_an_own_key": (
        "{ rows: owns { name leftNotes { name } } }",
        lambda n: {"name": f"own {n}", "leftNotes": [{"name": f"left note {n}"}]},
        {"products_lnkleftnote": 1},
        [],
    ),
}
_EACH_GRANDCHILD_LINK = pytest.mark.parametrize("link", list(_GRANDCHILD_LINKS))


def _statements_over(count: int, link: str) -> dict[str, int]:
    """The statements a relation of ``count`` grandchildren takes, by the table each reads."""
    document, _row, per_row, batched = _GRANDCHILD_LINKS[link]
    roots = {"owns": "lnkownkeychild", "grands": "lnkgrand", "doubles": "lnkboth"}
    root = f"products_{roots[document.split()[2]]}"
    return {
        root: 1,
        **{table: number * count for table, number in per_row.items()},
        **dict.fromkeys(batched, 1),
    }


@pytest.mark.django_db(transaction=True)
@_EACH_GRANDCHILD_LINK
def test_a_grandchild_reads_the_key_behind_its_first_parent_link(link: str) -> None:
    """Each row answers its own relatives, as with the optimizer off, never another row's.

    The key is loaded with the row, so a relation Django cannot batch costs one statement per
    row and nothing for the key, back over a one-to-one that hands the grandchild itself back
    too; a JOIN, a many-to-many and the way over the parent link, whose
    rows hold the key right, stay as cheap at any size. So does the JOIN down to the grandchild,
    whose shared columns Django copies from the row it is joined from.
    """
    document, row, _per_row, _batched = _GRANDCHILD_LINKS[link]
    with grandchild_tables(connection):
        schema = _grandchild_schema()
        add_grandchildren(range(2))
        with CaptureQueriesContext(connection) as captured:
            data = _post(schema, document)
        assert data == {"rows": [row(0), row(1)]}
        assert statement_counts(_link_statements(captured)) == _statements_over(2, link)

        add_grandchildren(range(2, 6))
        with CaptureQueriesContext(connection) as captured:
            data = _post(schema, document)
        assert data == {"rows": [row(number) for number in range(6)]}
        assert statement_counts(_link_statements(captured)) == _statements_over(6, link)
        assert data == _post(_grandchild_schema(optimizer=False), document)


@pytest.mark.django_db(transaction=True)
@_EACH_GRANDCHILD_LINK
async def test_async_grandchild_reads_the_key_behind_its_first_parent_link(link: str) -> None:
    """The async view answers the same rows, the per-row reads off the event loop."""
    document, row, _per_row, _batched = _GRANDCHILD_LINKS[link]
    family = grandchild_tables(connection)
    await sync_to_async(family.__enter__)()
    try:
        await sync_to_async(add_grandchildren)(range(3))
        schema = await sync_to_async(_grandchild_schema)()
        with _MOUNT.serving(schema):
            result = await AsyncTestClient().query(document, url="/graphql-link-async/")
        data = response_json(result.response)["data"]
        expected = await sync_to_async(lambda: [row(0), row(1), row(2)])()
    finally:
        await sync_to_async(family.__exit__)(None, None, None)
    assert data == {"rows": expected}


@pytest.mark.django_db(transaction=True)
def test_a_grandchilds_unbatched_relation_is_read_through_the_hook_and_the_hint() -> None:
    """The per-row read runs the target's hook, and a prefetch hint asks for what Django misreads."""
    document = "{ rows: grands { notes { name right { rightKey } } } }"
    with grandchild_tables(connection):
        add_grandchildren(range(3))
        keys = [grand.right_key for grand in LnkGrand.objects.order_by("pk")]
        hooked = _post(_grandchild_schema(hook=True), document)
        hinted = _post(_grandchild_schema(hint=OptimizerHint.prefetch_related()), document)
    notes: list[JSONObject] = [
        {"notes": [{"name": f"note {number}", "right": {"rightKey": key}}]}
        for number, key in enumerate(keys)
    ]
    assert hinted == {"rows": notes}
    assert hooked == {"rows": [{"notes": []}, *notes[1:]]}


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize(
    ("link", "relation"),
    [("reverse_fk", "notes"), ("connection", "notes"), ("one_to_one_from_a_relative", "kin")],
)
def test_strictness_reports_a_grandchilds_unbatched_relation(link: str, relation: str) -> None:
    """``strictness="raise"`` names the relation read once per row."""
    document, *_rest = _GRANDCHILD_LINKS[link]
    with grandchild_tables(connection):
        add_grandchildren(range(2))
        payload = _MOUNT.payload(_grandchild_schema(strictness="raise"), document)
    assert f"Unplanned N+1: {relation}" in json_str(payload, "errors", 0, "message")


def _second_parent_filter_schema(model: type[LnkBoth]) -> DjangoSchema:
    """Mount a connection over ``model`` filtered across both relations onto its second parent."""
    registry.clear()

    class NoteFilter(FilterSet):
        class Meta:
            model = LnkRightNote
            fields = {"name": ["exact"]}

    class TagFilter(FilterSet):
        class Meta:
            model = LnkRightTag
            fields = {"name": ["exact"]}

    row_model = model

    class RowFilter(FilterSet):
        notes = RelatedFilter(NoteFilter, field_name="notes")
        tags = RelatedFilter(TagFilter, field_name="tags")

        class Meta:
            model = row_model
            fields = {"notes__name": ["exact"]}

    make_django_type("LnkRightNoteType", LnkRightNote, ("name",), node=False)
    make_django_type("LnkRightTagType", LnkRightTag, ("name",), node=False)
    row_type = make_django_type(
        "LnkRowType",
        model,
        ("name",),
        meta_extra={"filterset_class": RowFilter},
    )
    finalize_django_types()
    query_cls = strawberry.type(
        type(
            "Query",
            (),
            {
                "__annotations__": {"rows": DjangoConnection[row_type]},
                "rows": DjangoConnectionField(row_type),
            },
        ),
    )
    extension = DjangoOptimizerExtension()
    return DjangoSchema(
        query=query_cls,
        config=strawberry_config(),
        extensions=[lambda: extension],
    )


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("model", [LnkBoth, LnkGrand], ids=["child", "grandchild"])
@pytest.mark.parametrize(
    ("where", "names"),
    [
        ('{ notesName: { exact: "note 1" } }', ["grand 1"]),
        ('{ notes: { some: { name: { exact: "note 1" } } } }', ["grand 1"]),
        ('{ notes: { none: { name: { exact: "note 1" } } } }', ["grand 0", "grand 2"]),
        ('{ notes: { every: { name: { exact: "note 1" } } } }', ["grand 1"]),
        ('{ tags: { some: { name: { exact: "tag 1" } } } }', ["grand 1"]),
    ],
    ids=[
        "flat",
        "some",
        "none",
        "every",
        "many_to_many",
    ],
)
def test_a_filter_over_a_second_parents_relation_compares_that_parents_key(
    model: type[LnkBoth],
    where: str,
    names: list[str],
) -> None:
    """The rows kept are those whose own relatives match, never the ones numbered like them."""
    document = "{ rows(filter: " + where + ") { edges { node { name } } } }"
    with grandchild_tables(connection):
        add_grandchildren(range(3))
        data = _post(_second_parent_filter_schema(model), document)
    assert _edge_names([data], "rows") == [names]


@pytest.mark.django_db(transaction=True)
def test_a_create_of_a_two_parent_child_makes_its_own_row_in_each_parent() -> None:
    """The second parent's link is no create input, so a create adds a row to that parent too.

    A document naming the link is refused before anything is written.
    """
    make_django_type("LnkBothType", LnkBoth, ("name",), node=False)

    class CreateBoth(DjangoMutation):
        class Meta:
            model = LnkBoth
            operation = "create"
            permission_classes = []

    @strawberry.type
    class Mutation:
        create_both = DjangoMutationField(CreateBoth)

    finalize_django_types()
    schema = DjangoSchema(query=PingQuery, mutation=Mutation)
    document = (
        "mutation {{ createBoth(data: {{ {} }}) {{ result {{ name }} errors {{ field }} }} }}"
    )
    with second_parent_tables(connection):
        taken = set(LnkRight.objects.values_list("pk", flat=True))
        data = _post(schema, document.format('name: "d"'))
        assert data == {"createBoth": {"result": {"name": "d"}, "errors": []}}
        assert LnkBoth.objects.get(name="d").right_key not in taken
        assert LnkRight.objects.count() == len(taken) + 1

        linked = document.format(f'name: "e", lnkrightPtrId: {min(taken)}')
        refused = _MOUNT.payload(schema, linked)
        assert "lnkrightPtrId" in json_str(refused, "errors", 0, "message")
        assert not LnkBoth.objects.filter(name="e").exists()


_SiteSource = Callable[[QuerySet[LnkSite]], QuerySet[LnkSite]]


def _plain_rows(rows: QuerySet[LnkSite]) -> QuerySet[LnkSite]:
    return rows


def _own_join(rows: QuerySet[LnkSite]) -> QuerySet[LnkSite]:
    return rows.select_related("twin_hall")


def _own_join_through_it(rows: QuerySet[LnkSite]) -> QuerySet[LnkSite]:
    return rows.select_related("twin_hall__kiosk")


def _site_family_schema(
    *,
    optimizer: bool = True,
    source: _SiteSource = _plain_rows,
    hints: dict[str, OptimizerHint] | None = None,
) -> DjangoSchema:
    """Mount the site family; ``source`` is the consumer's own shaping of the ``sites`` rows."""
    registry.clear()
    site_type = make_django_type(
        "LnkSiteType",
        LnkSite,
        (
            "id",
            "name",
            "twin_hall",
            "far_annex",
            "lnkhall",
        ),
        node=False,
        meta_extra={"optimizer_hints": hints or {}},
    )
    hall_type = make_django_type(
        "LnkHallType",
        LnkHall,
        (
            "id",
            "name",
            "note",
            "twin",
            "kiosk",
        ),
        node=False,
    )
    make_django_type(
        "LnkAnnexType",
        LnkAnnex,
        (
            "id",
            "name",
            "note",
            "twin",
        ),
        node=False,
    )
    make_django_type("LnkKioskType", LnkKiosk, ("id", "name", "stock"), node=False)
    finalize_django_types()

    @strawberry.type
    class Query:
        def _sites(self) -> QuerySet[LnkSite]:
            return source(LnkSite.objects.filter(name__startswith="site"))

        def _hall_sites(self) -> QuerySet[LnkSite]:
            return LnkSite.objects.filter(name__startswith="hall")

        def _halls(self) -> QuerySet[LnkHall]:
            return LnkHall.objects.filter(name__startswith="hall")

        sites: object = strawberry.field(resolver=_sites, graphql_type=list[site_type])
        hall_sites: object = strawberry.field(resolver=_hall_sites, graphql_type=list[site_type])
        halls: object = strawberry.field(resolver=_halls, graphql_type=list[hall_type])

    extension = DjangoOptimizerExtension(strictness="raise")
    return DjangoSchema(
        query=Query,
        config=strawberry_config(),
        extensions=[lambda: extension] if optimizer else [],
    )


#: One document per link between relatives: the tables its statements read from, in order, and
#: the row it answers for one number. ``second_link`` and ``grandparent`` read a subclass of
#: the row's model over a link that is not its parent link, ``sibling`` a model that is no
#: subclass of it, ``below_a_join`` and ``below_a_prefetch`` the same links one level down, and
#: ``way_back`` the site again, whose name is loaded with it.
_FAMILY_LINKS: dict[str, tuple[str, list[str], Callable[[int], JSONObject]]] = {
    "second_link": (
        "{ rows: sites { name twinHall { name note } } }",
        ["products_lnksite", "products_lnkhall"],
        lambda n: {"name": f"site {n}", "twinHall": {"name": f"hall {n}", "note": f"note {n}"}},
    ),
    "grandparent": (
        "{ rows: sites { name farAnnex { name note twin { name } } } }",
        ["products_lnksite", "products_lnkannex"],
        lambda n: {
            "name": f"site {n}",
            "farAnnex": {
                "name": f"annex {n}",
                "note": f"annex note {n}",
                "twin": {"name": f"spare {n}"},
            },
        },
    ),
    "sibling": (
        "{ rows: halls { name kiosk { name stock } } }",
        ["products_lnkhall", "products_lnkkiosk"],
        lambda n: {"name": f"hall {n}", "kiosk": {"name": f"kiosk {n}", "stock": f"stock {n}"}},
    ),
    "below_a_join": (
        "{ rows: halls { twin { name farAnnex { name } } } }",
        ["products_lnkhall", "products_lnkannex"],
        lambda n: {"twin": {"name": f"site {n}", "farAnnex": {"name": f"annex {n}"}}},
    ),
    "below_a_prefetch": (
        "{ rows: sites { twinHall { name kiosk { name } } } }",
        ["products_lnksite", "products_lnkhall", "products_lnkkiosk"],
        lambda n: {"twinHall": {"name": f"hall {n}", "kiosk": {"name": f"kiosk {n}"}}},
    ),
    "way_back": (
        "{ rows: sites { twinHall { note twin { name } } } }",
        ["products_lnksite", "products_lnkhall"],
        lambda n: {"twinHall": {"note": f"note {n}", "twin": {"name": f"site {n}"}}},
    ),
    "parent_link": (
        "{ rows: hallSites { name lnkhall { name note } } }",
        ["products_lnksite"],
        lambda n: {"name": f"hall {n}", "lnkhall": {"name": f"hall {n}", "note": f"note {n}"}},
    ),
}
_EACH_FAMILY_LINK = pytest.mark.parametrize("link", list(_FAMILY_LINKS))


def _tables_read(statements: list[str]) -> list[str]:
    """The table each statement over the family reads its rows from, in statement order."""
    return [
        sql.split(" FROM ", 1)[1].split('"')[1] for sql in statements if '"products_lnk' in sql
    ]


def _linked_rows(data: object) -> list[object]:
    """The answered rows, without the site no other row links to."""
    lone = [{"name": "site alone", "twinHall": None}, {"name": "site alone", "farAnnex": None}]
    return [row for row in _list_at(data, "rows") if row not in [*lone, {"twinHall": None}]]


@pytest.mark.django_db(transaction=True)
@_EACH_FAMILY_LINK
def test_a_link_between_multi_table_relatives_answers_the_related_row(link: str) -> None:
    """Each link serves the related row's own inherited columns, in as many statements at any size.

    The parent link keeps its JOIN: there the two rows are one object. Every other link is one
    batched prefetch, and the answers are the optimizer-off ones. ``strictness="raise"`` reports
    nothing.
    """
    document, tables, row = _FAMILY_LINKS[link]
    with second_link_tables(connection):
        schema = _site_family_schema()
        add_linked_sites(range(2))
        with CaptureQueriesContext(connection) as captured:
            data = _post(schema, document)
            assert _tables_read(captured_sql(captured)) == tables
        assert _linked_rows(data) == [row(0), row(1)]

        add_linked_sites(range(2, 6))
        with CaptureQueriesContext(connection) as captured:
            data = _post(schema, document)
            assert _tables_read(captured_sql(captured)) == tables
        assert _linked_rows(data) == [row(number) for number in range(6)]
        assert data == _post(_site_family_schema(optimizer=False), document)


@pytest.mark.django_db(transaction=True)
@_EACH_FAMILY_LINK
async def test_async_link_between_multi_table_relatives_answers_the_related_row(
    link: str,
    record_compiled_sql: RecordCompiledSql,
) -> None:
    """The async view serves the same rows in the same statements, with no lazy load in the loop."""
    document, tables, row = _FAMILY_LINKS[link]
    family = second_link_tables(connection)
    await sync_to_async(family.__enter__)()
    try:
        await sync_to_async(add_linked_sites)(range(3))
        schema = await sync_to_async(_site_family_schema)()
        statements = record_compiled_sql()
        with _MOUNT.serving(schema):
            result = await AsyncTestClient().query(document, url="/graphql-link-async/")
        data = response_json(result.response)["data"]
    finally:
        await sync_to_async(family.__exit__)(None, None, None)
    assert _linked_rows(data) == [row(number) for number in range(3)]
    assert _tables_read(statements) == tables


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize(
    ("source", "hints"),
    [
        pytest.param(_own_join, None, id="own-join"),
        pytest.param(_own_join_through_it, None, id="own-join-through-it"),
        pytest.param(_plain_rows, {"twin_hall": OptimizerHint.select_related()}, id="hint"),
    ],
)
def test_a_join_asked_for_on_a_second_link_is_served_by_the_prefetch(
    source: _SiteSource,
    hints: dict[str, OptimizerHint] | None,
) -> None:
    """A consumer's own ``select_related`` and the hint give way to the prefetch of the row."""
    document, tables, row = _FAMILY_LINKS["second_link"]
    with second_link_tables(connection):
        add_linked_sites(range(3))
        with CaptureQueriesContext(connection) as captured:
            data = _post(_site_family_schema(source=source, hints=hints), document)
    assert _linked_rows(data) == [row(0), row(1), row(2)]
    assert _tables_read(captured_sql(captured)) == tables


@pytest.mark.django_db
def test_a_parent_link_off_a_proxy_loads_the_inherited_columns_with_the_child() -> None:
    """Off a proxy of the parent Django's JOIN leaves the inherited columns out, so it is prefetched."""
    make_django_type("LendingDeskType", models.LendingDesk, ("name", "window_count"), node=False)
    open_venue_type = make_django_type(
        "OpenVenueType",
        models.OpenVenue,
        ("name", "lendingdesk"),
        node=False,
    )
    finalize_django_types()
    query_cls = strawberry.type(
        type(
            "Query",
            (),
            {
                "__annotations__": {"rows": list[open_venue_type]},
                "rows": DjangoListField(open_venue_type),
            },
        ),
    )
    extension = DjangoOptimizerExtension()
    schema = DjangoSchema(
        query=query_cls,
        config=strawberry_config(),
        extensions=[lambda: extension],
    )
    for number in range(3):
        models.LendingDesk.objects.create(
            name=f"desk {number}",
            window_count=number,
            opened_on=dt.date(2024, 1, 1),
        )
    with CaptureQueriesContext(connection) as captured:
        data = _post(schema, "{ rows { name lendingdesk { name windowCount } } }")
    assert order_free(data) == {
        "rows": [
            {
                "name": f"desk {number}",
                "lendingdesk": {"name": f"desk {number}", "windowCount": number},
            }
            for number in range(3)
        ],
    }
    assert len([sql for sql in captured_sql(captured) if '"library_venue"' in sql]) == 2


class _ShelfLabelSerializer(ModelSerializerBase[models.ShelfLabel]):
    shelf_code: serializers.CharField = serializers.CharField(required=False)

    class Meta:
        model = models.ShelfLabel
        fields = ("text", "branch", "shelf_code")


def _label_schema() -> DjangoSchema:
    """``ShelfLabel`` creates over a serializer; the shelf primary hides secret shelves."""

    class ShelfType(DjangoType):
        class Meta:
            model = models.Shelf
            fields = ("id", "code")

        @classmethod
        @override
        def get_queryset(
            cls,
            queryset: QuerySet[models.Shelf],
            info: strawberry.Info,
            **kwargs: object,
        ) -> QuerySet[models.Shelf]:
            return queryset.exclude(topic="secret")

    make_django_type("BranchType", models.Branch, ("id",), node=False)
    make_django_type("ShelfLabelType", models.ShelfLabel, ("id", "text"), node=False)

    class CreateLabel(SerializerMutation):
        class Meta:
            serializer_class = _ShelfLabelSerializer
            operation = "create"
            permission_classes = []

    @strawberry.type
    class Mutation:
        create_label = DjangoMutationField(CreateLabel)

    finalize_django_types()
    return DjangoSchema(query=PingQuery, mutation=Mutation, types=(ShelfType,))


def _create_label(code: str | None, topic: str) -> tuple[JSONObject, models.Shelf]:
    """Create a label naming the one shelf, by ``shelfCode`` or by that column's default.

    ``code`` ``None`` leaves ``shelfCode`` unsent and stores the shelf under the default.
    """
    branch = models.Branch.objects.create(name="Central", city="Boston")
    shelf = models.Shelf.objects.create(code=code or "", topic=topic, branch=branch)
    sent = "" if code is None else f', shelfCode: "{code}"'
    data = _post(
        _label_schema(),
        f'mutation {{ createLabel(data: {{ text: "L", branchId: {saved_pk(branch)}{sent} }}) '
        "{ result { text } errors { field path messages codes } } }",
    )
    return data, shelf


@pytest.mark.django_db
@pytest.mark.parametrize("code", ["A-1", None], ids=["sent", "default"])
def test_serializer_create_stores_the_link_its_carriers_complete(code: str | None) -> None:
    """The row a relation input names and an unsent column's default both complete the link."""
    data, shelf = _create_label(code, "")

    assert data == {"createLabel": {"result": {"text": "L"}, "errors": []}}
    assert [label.shelf for label in models.ShelfLabel.objects.all()] == [shelf]


@pytest.mark.django_db
@pytest.mark.parametrize(
    ("code", "refused"),
    [("A-1", ["branchId", "shelfCode"]), (None, ["branchId"])],
    ids=["sent", "default"],
)
def test_serializer_create_refuses_each_sent_carrier_of_a_hidden_link(
    code: str | None,
    refused: list[str],
) -> None:
    """A link completed to a hidden shelf refuses each carrier sent and stores no label."""
    data, _shelf = _create_label(code, "secret")

    assert data == {
        "createLabel": {
            "result": None,
            "errors": [
                {
                    "field": name,
                    "path": [name],
                    "messages": [f"Invalid id for relation '{name}'."],
                    "codes": ["invalid"],
                }
                for name in refused
            ],
        },
    }
    assert not models.ShelfLabel.objects.exists()

"""Native HTTP Relay refetch contracts requiring consumer declarations.

The shipped library schema owns ordinary model-label refetch, mixed model batches,
hidden/missing holes, and default hook fetch modes. These holders add type-name
routing over two types for one model (a refetched row reached again through a relation,
whatever type the relation returns, answers as the same walk from a root field does,
the id routes a type declaring its own ``is_type_of`` too, and under ``type+model`` a
secondary's type-name id runs that type's ``get_queryset`` while the model-label id it
emits runs the primary's), shared-row consumer overrides, a model whose rows take no
new attribute, custom NodeID columns, canonical key spellings, iterable override
returns and deferred-column peer loads. A ``type`` secondary keyed by another column than
its primary refetches, updates and deletes the row that emitted its id. Every valid
ordinary id is emitted over HTTP or minted with global_id_for; alternate spellings and
uncoercible literals are deliberate input probes.
Two NodeID limits are pinned as they answer: the id emitted for a blank NodeID column value
is refused ``GLOBALID_INVALID`` like any empty node id, and a NodeID naming a model property
is emitted while the default refetch's filter on that name raises Django's ``FieldError``,
answered as the unexpected-error message. A NodeID value two rows share names the same
row, the later by pk, for ``node(id:)`` and for an update by that id.

The unconstrained decimal and datetime primary keys have no shipped equivalent.
Their function-local models use real temporary tables and native HTTP requests.
Both equal-value alternate spellings and different existing-type keys cross the
same public refetch fields, as do a comma-list key whose Python value is an
unhashable list, a decimal key SQLite stores as a float, a zero decimal key spelled at
PostgreSQL ``numeric``'s exponent endpoint (sync and async views), and naive datetime
keys read in the default time zone (including a DST fold or gap wall clock). A text key
under SQLite's ``NOCASE`` collation answers only its stored value, never a spelling
the collation alone matches.

An id naming a Relay type the executing schema does not publish (one another schema
over the same registry emitted, or a model-label id whose primary type the schema omits)
is ``GLOBALID_INVALID`` before any query or consumer resolver, sync and async; the typed
form reports its mismatch first. So is an id for a published type the field's annotation
cannot hold (a bare field annotated with a union, a narrower interface or one type, a
union holding a secondary but not the model's primary, a typed field annotated with
another type under a plain ``strawberry.Schema``), for its visible, hidden and missing
rows and an uncoercible literal alike, before any key read, read routing or hook.

An ``async def`` consumer ``resolve_node`` / ``resolve_nodes`` or ``get_queryset``
under the sync view is refused with its sync-misuse message, never a ``null`` without an
error or an invalid-id error; the exception classes stay in ``tests/test_relay_node_field.py``.
``node(id:)`` reads one id through a type's ``resolve_nodes`` under the batch field's
guards (a return not 1:1 with the id is the named configuration error, an ``async def``
override under the sync view is refused naming ``resolve_nodes``), unless the type
overrides ``resolve_node``, which then answers. An error a generator override raises
stays its own, and a batch override left with no key its column can hold is not called.
"""

import asyncio
import contextlib
import datetime
import gc
import logging
import warnings
import zoneinfo
from collections.abc import Awaitable, Callable, Generator, Iterable, Iterator, Mapping
from decimal import Decimal
from types import UnionType
from typing import TYPE_CHECKING, Annotated

import django
import pytest
import strawberry
from apps.glossary import models as glossary_models
from apps.library.schema import Named
from apps.products import services
from apps.products.models import Category, Item, Property
from asgiref.sync import async_to_sync, sync_to_async
from django.core.exceptions import FieldError
from django.db import connection, connections, models, router
from django.db.models import Model, QuerySet
from django.db.models.functions import Length
from django.test import override_settings
from django.test.utils import CaptureQueriesContext
from django.utils.functional import SimpleLazyObject
from graphql_client import (
    JSONObject,
    SchemaMount,
    app_tables,
    captured_sql,
    json_at,
    json_list,
    json_object,
    json_str,
    response_json,
    table_reads,
    tables_named,
)
from strategy_schemas import make_django_type
from strawberry import relay
from strawberry.types.base import StrawberryObjectDefinition
from strawberry.types.cast import get_strawberry_type_cast
from typing_extensions import override

from django_strawberry_framework import (
    DjangoListField,
    DjangoMutation,
    DjangoMutationField,
    DjangoNodeField,
    DjangoNodesField,
    DjangoSchema,
    DjangoType,
    ErrorPolicy,
    finalize_django_types,
    strawberry_config,
)
from django_strawberry_framework.registry import registry
from django_strawberry_framework.testing import AsyncTestClient
from django_strawberry_framework.testing.relay import global_id_for
from django_strawberry_framework.utils._narrowing import is_list, read_attr
from django_strawberry_framework.utils.typing import object_result
from tests._idioms import (
    FETCH_MODES,
    ClaimsClass,
    model_tables,
    pickle_roundtrip,
    requires_fetch_modes,
    saved_pk,
)

if TYPE_CHECKING:
    from typing import TypeAlias

    from django.db.backends.base.base import BaseDatabaseWrapper

    _AwareStamp: TypeAlias = models.DateTimeField[
        str | datetime.datetime | datetime.date,
        datetime.datetime,
    ]

# The stubs make ``TextField`` generic; the runtime class takes no subscript.
if TYPE_CHECKING:
    _CommaListBase = models.TextField[str | list[str], list[str]]
    _RoutedKeyBase = models.CharField[str, str]
else:
    _CommaListBase = models.TextField
    _RoutedKeyBase = models.CharField

pytestmark = pytest.mark.usefixtures("private_registry")


_MOUNT = SchemaMount(__name__, "graphql-refetch/", async_route="graphql-refetch-async/")
urlpatterns = _MOUNT.urlpatterns


_post = _MOUNT.payload


async def _post_async(
    schema: strawberry.Schema,
    query: str,
    *,
    variables: Mapping[str, object] | None = None,
) -> JSONObject:
    with _MOUNT.serving(schema):
        result = await AsyncTestClient().query(
            query,
            variables=variables,
            assert_no_errors=False,
            url="/graphql-refetch-async/",
        )
    assert result.response.status_code == 200
    return response_json(result.response)


def _category_type(name: str, **meta_extra: object) -> type[DjangoType]:
    return make_django_type(name, Category, ("id", "name"), meta_extra=meta_extra)


def _schema_with(
    field_name: str,
    annotation: object,
    field_value: object,
    *,
    extra_types: Iterable[type] = (),
    expose_errors: bool = False,
) -> DjangoSchema:
    query = strawberry.type(
        type("Query", (), {"__annotations__": {field_name: annotation}, field_name: field_value}),
    )
    finalize_django_types()
    return DjangoSchema(
        query=query,
        config=strawberry_config(),
        types=list(extra_types),
        error_policy=ErrorPolicy(enabled=False) if expose_errors else None,
    )


def _multi_type_schema(row: Category, *, lazy_override: bool | None = None) -> DjangoSchema:
    primary_type = _category_type("PrimaryNode", primary=True, globalid_strategy="type")
    namespace: dict[str, object] = {}
    if lazy_override is not None:

        def _resolve_node(
            _cls: type[DjangoType],
            node_id: str,
            *,
            info: strawberry.Info[object, object],
            required: bool = False,
        ) -> Category | SimpleLazyObject[Category]:
            del node_id, info, required
            return SimpleLazyObject(lambda: row) if lazy_override else row

        namespace["resolve_node"] = classmethod(_resolve_node)
    secondary_type = make_django_type(
        "SecondaryNode",
        Category,
        ("id", "name"),
        meta_extra={"globalid_strategy": "type"},
        namespace_extra=namespace,
    )

    @strawberry.type
    class Query:
        node: relay.Node | None = DjangoNodeField()
        nodes: list[relay.Node | None] = DjangoNodesField()
        primary: Category = strawberry.field(graphql_type=primary_type, resolver=lambda: row)
        secondary: Category = strawberry.field(graphql_type=secondary_type, resolver=lambda: row)

    finalize_django_types()
    return DjangoSchema(
        query=Query,
        config=strawberry_config(),
        types=[primary_type, secondary_type],
    )


_EMIT_TYPES = "{ primary { id name __typename } secondary { id name __typename } }"


def _emitted_type_ids(schema: DjangoSchema, row: Category) -> tuple[str, str]:
    emitted = _post(schema, _EMIT_TYPES)
    primary_id = json_str(emitted, "data", "primary", "id")
    secondary_id = json_str(emitted, "data", "secondary", "id")
    assert emitted == {
        "data": {
            "primary": {"id": primary_id, "name": row.name, "__typename": "PrimaryNode"},
            "secondary": {"id": secondary_id, "name": row.name, "__typename": "SecondaryNode"},
        },
    }
    assert primary_id != secondary_id
    return primary_id, secondary_id


def _published_type(schema: DjangoSchema, name: str) -> type[DjangoType]:
    """The ``DjangoType`` class ``schema`` publishes under the GraphQL name ``name``."""
    definition = schema.get_type_by_name(name)
    assert isinstance(definition, StrawberryObjectDefinition), name
    origin: type[object] = definition.origin
    assert issubclass(origin, DjangoType), origin
    return origin


@pytest.mark.django_db
@pytest.mark.parametrize(
    ("root", "type_name"),
    [("primary", "PrimaryNode"), ("secondary", "SecondaryNode")],
)
def test_global_id_for_mints_the_type_name_id_each_type_emits(root: str, type_name: str) -> None:
    """Under ``globalid_strategy="type"`` the helper mints exactly the id the type emits over HTTP.

    The payload slot is the emitting type's GraphQL name, so the two types over one
    model row emit, and mint, two different ids.
    """
    services.seed_data(1)
    row = Category.objects.order_by("pk").first()
    assert row is not None
    schema = _multi_type_schema(row)
    primary_id, secondary_id = _emitted_type_ids(schema, row)
    emitted = {"primary": primary_id, "secondary": secondary_id}[root]
    assert emitted == global_id_for(_published_type(schema, type_name), saved_pk(row))
    assert relay.GlobalID.from_id(emitted).type_name == type_name


@pytest.mark.django_db
@pytest.mark.parametrize(
    ("root", "expected_type"),
    [("primary", "PrimaryNode"), ("secondary", "SecondaryNode")],
)
def test_type_name_ids_refetch_as_the_concrete_type_that_emitted_them(
    root: str,
    expected_type: str,
) -> None:
    """Two types for one model round-trip their distinct emitted type-name IDs."""
    services.seed_data(1)
    row = Category.objects.order_by("pk").first()
    assert row is not None
    schema = _multi_type_schema(row)
    primary_id, secondary_id = _emitted_type_ids(schema, row)
    expected_id = {"primary": primary_id, "secondary": secondary_id}[root]
    payload = _post(
        schema,
        """
        query ($id: ID!) {
          node(id: $id) {
            id
            __typename
            ... on PrimaryNode { name }
            ... on SecondaryNode { name }
          }
        }
        """,
        variables={"id": expected_id},
    )
    assert payload == {
        "data": {"node": {"id": expected_id, "__typename": expected_type, "name": row.name}},
    }


def _type_model_category_nodes(hidden_pk: object) -> tuple[type[DjangoType], type[DjangoType]]:
    """A primary ``type+model`` Category node hiding ``hidden_pk`` and a hookless secondary."""

    def get_queryset(
        cls: type[DjangoType],
        queryset: QuerySet[Category],
        info: strawberry.Info[object, object],
    ) -> QuerySet[Category]:
        del cls, info
        return queryset.exclude(pk=hidden_pk)

    hiding = make_django_type(
        "HidingCategoryNode",
        Category,
        ("id", "name"),
        meta_extra={"primary": True, "globalid_strategy": "type+model"},
        namespace_extra={"get_queryset": classmethod(get_queryset)},
    )
    hookless = make_django_type(
        "HooklessCategoryNode",
        Category,
        ("id", "name"),
        meta_extra={"globalid_strategy": "type+model"},
    )
    return hiding, hookless


_TYPE_MODEL_SELECTION = (
    "__typename ... on HooklessCategoryNode { name } ... on HidingCategoryNode { name }"
)


@pytest.mark.django_db
def test_a_type_model_secondary_type_name_id_runs_its_own_hook_not_the_primarys() -> None:
    """Under ``type+model`` a type-name id reads its named type's hook; the emitted id the primary's.

    The primary hides one row; the hookless secondary declares none. The secondary's
    type-name id of that row (an accepted alternate spelling, sent as an input probe)
    decodes to the secondary and ``node`` serves it, while the model-label id the
    secondary emits decodes to the primary and answers ``null``.
    """
    services.seed_data(1)
    hidden = Category.objects.order_by("pk").first()
    assert hidden is not None
    hidden_pk = saved_pk(hidden)
    hiding, hookless = _type_model_category_nodes(hidden_pk)
    schema = _schema_with(
        "node",
        relay.Node | None,
        DjangoNodeField(),
        extra_types=(hiding, hookless),
    )
    emitted = global_id_for(hookless, hidden_pk)
    named = str(relay.GlobalID("HooklessCategoryNode", str(hidden_pk)))

    payload = _post(
        schema,
        f"query ($named: ID!, $emitted: ID!) {{ named: node(id: $named) "
        f"{{ {_TYPE_MODEL_SELECTION} }} emitted: node(id: $emitted) "
        f"{{ {_TYPE_MODEL_SELECTION} }} }}",
        variables={"named": named, "emitted": emitted},
    )

    assert relay.GlobalID.from_id(emitted) == relay.GlobalID("products.category", str(hidden_pk))
    assert payload == {
        "data": {
            "named": {"__typename": "HooklessCategoryNode", "name": hidden.name},
            "emitted": None,
        },
    }


@pytest.mark.django_db
def test_a_type_model_secondary_type_name_id_in_a_nodes_batch_runs_its_own_hook() -> None:
    """In one ``nodes`` batch a type-name id reads its named type's hook; the emitted id the primary's.

    The same two ids as ``test_a_type_model_secondary_type_name_id_runs_its_own_hook_not_the_primarys``
    in one batch: the secondary's type-name id serves the hidden row, the model-label id
    it emits answers ``null`` at its position.
    """
    services.seed_data(1)
    hidden = Category.objects.order_by("pk").first()
    assert hidden is not None
    hidden_pk = saved_pk(hidden)
    hiding, hookless = _type_model_category_nodes(hidden_pk)
    schema = _schema_with(
        "nodes",
        list[relay.Node | None],
        DjangoNodesField(),
        extra_types=(hiding, hookless),
    )
    emitted = global_id_for(hookless, hidden_pk)
    named = str(relay.GlobalID("HooklessCategoryNode", str(hidden_pk)))

    payload = _post(
        schema,
        f"query ($ids: [ID!]!) {{ nodes(ids: $ids) {{ {_TYPE_MODEL_SELECTION} }} }}",
        variables={"ids": [named, emitted]},
    )

    assert relay.GlobalID.from_id(emitted) == relay.GlobalID("products.category", str(hidden_pk))
    assert payload == {
        "data": {
            "nodes": [{"__typename": "HooklessCategoryNode", "name": hidden.name}, None],
        },
    }


def _category_of(root: Item) -> Category:
    """A consumer resolver handing back an item's category without a cast."""
    return root.category


def _declared_isinstance(cls: type, obj: object, _info: object) -> bool:
    """A consumer ``is_type_of`` accepting every ``Category`` row."""
    return isinstance(obj, (cls, Category))


def _declared_cast_aware(cls: type, obj: object, _info: object) -> bool:
    """A consumer ``is_type_of`` in strawberry-django's form: a cast mark first, then isinstance."""
    type_cast = get_strawberry_type_cast(obj)
    if type_cast is not None:
        return type_cast is cls
    return isinstance(obj, (cls, Category))


_DECLARED_IS_TYPE_OF: dict[str, Callable[[type, object, object], bool]] = {
    "isinstance": _declared_isinstance,
    "cast-aware": _declared_cast_aware,
}


def _walk_back_schema(
    row: Category,
    category: str,
    *,
    declared: tuple[str, str] | None = None,
) -> DjangoSchema:
    """``Category`` under a primary and a ``type``-strategy secondary that lists its items.

    ``ItemRow.category`` leads back to the secondary's own row. ``category`` spells
    that field: ``"primary"`` publishes the relation as the model's primary,
    ``"union"`` and ``"node"`` annotate it as a union of both types or as
    ``relay.Node``, and ``"resolver"`` replaces it with a consumer resolver typed
    as that union. ``declared`` names the type (``"primary"`` or ``"secondary"``)
    declaring its own ``is_type_of`` classmethod and that method's spelling; that
    type is then the first candidate the interface and the union ask.
    """
    own: dict[str, dict[str, object]] = {"primary": {}, "secondary": {}}
    if declared is not None:
        own[declared[0]] = {"is_type_of": classmethod(_DECLARED_IS_TYPE_OF[declared[1]])}
    primary_type = make_django_type(
        "PrimaryNode",
        Category,
        ("id", "name"),
        meta_extra={"primary": True, "globalid_strategy": "type"},
        namespace_extra=own["primary"],
    )
    secondary_type = make_django_type(
        "SecondaryNode",
        Category,
        ("id", "name", "items"),
        meta_extra={"globalid_strategy": "type"},
        namespace_extra=own["secondary"],
    )
    candidates = (primary_type, secondary_type)
    if declared is not None and declared[0] == "secondary":
        candidates = (secondary_type, primary_type)
    both = Annotated[candidates[0] | candidates[1], strawberry.union("CategoryNodes")]
    spellings: dict[str, dict[str, object]] = {
        "primary": {},
        "union": {"__annotations__": {"category": both}},
        "node": {"__annotations__": {"category": relay.Node}},
        "resolver": {"category": strawberry.field(resolver=_category_of, graphql_type=both)},
    }
    item_type = make_django_type(
        "ItemRow",
        Item,
        ("id", "name", "category"),
        node=False,
        namespace_extra=spellings[category],
    )
    query = strawberry.type(
        type(
            "Query",
            (),
            {
                "__annotations__": {
                    "node": relay.Node | None,
                    "nodes": list[relay.Node | None],
                    "typed": secondary_type | None,
                    "either": both,
                    "primary": Category,
                    "secondary": Category,
                },
                "node": DjangoNodeField(),
                "nodes": DjangoNodesField(),
                "typed": DjangoNodeField(secondary_type),
                "either": DjangoNodeField(),
                "primary": strawberry.field(graphql_type=primary_type, resolver=lambda: row),
                "secondary": strawberry.field(graphql_type=secondary_type, resolver=lambda: row),
            },
        ),
    )
    finalize_django_types()
    return DjangoSchema(
        query=query,
        config=strawberry_config(),
        types=[*candidates, item_type],
    )


_WALK_BACK = "id name items { name category { __typename ... on Node { id } } }"
_CATEGORY_SPELLINGS = [
    "primary",
    "union",
    "node",
    "resolver",
]


def _walk_back_query(field: str) -> tuple[str, Callable[[str], dict[str, object]]]:
    """The refetch document for ``field`` and the ``variables`` builder for its id."""
    if field == "nodes":
        return (
            "query ($ids: [ID!]!) { nodes(ids: $ids) { ... on SecondaryNode { "
            + _WALK_BACK
            + " } } }",
            lambda gid: {"ids": [gid]},
        )
    selection = _WALK_BACK if field == "typed" else "... on SecondaryNode { " + _WALK_BACK + " }"
    return (
        "query ($id: ID!) { " + field + "(id: $id) { " + selection + " } }",
        lambda gid: {"id": gid},
    )


def _walk_back_oracle(payload: JSONObject) -> JSONObject:
    """The ``secondary`` root walk, each item's ``category`` answering the primary."""
    oracle = json_object(payload, "data", "secondary")
    assert json_list(oracle, "items"), oracle
    assert {json_str(item, "category", "__typename") for item in json_list(oracle, "items")} == {
        "PrimaryNode",
    }
    return oracle


@pytest.mark.django_db
@pytest.mark.parametrize("category", _CATEGORY_SPELLINGS)
@pytest.mark.parametrize("field", ["node", "nodes", "typed"])
def test_a_relation_leading_back_to_a_refetched_row_answers_as_a_root_walk_does(
    field: str,
    category: str,
) -> None:
    """A secondary's refetched row reached again through ``items { category }`` is not rerouted.

    The refetch fields route the row to the type its id named at their own position.
    Each listed item's ``category`` leads back to that row through a field returning
    the model's primary, a union of both types, ``relay.Node`` or a consumer resolver
    typed as the union, and answers what the same walk from a root field answers.
    """
    services.seed_data(1)
    row = Category.objects.order_by("pk").first()
    assert row is not None
    schema = _walk_back_schema(row, category)
    oracle = _walk_back_oracle(_post(schema, "{ secondary { " + _WALK_BACK + " } }"))
    query, variables = _walk_back_query(field)
    payload = _post(schema, query, variables=variables(json_str(oracle, "id")))
    expected: object = [oracle] if field == "nodes" else oracle
    assert payload == {"data": {field: expected}}


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("category", _CATEGORY_SPELLINGS)
async def test_a_relation_leading_back_to_a_refetched_row_answers_as_a_root_walk_does_async(
    category: str,
) -> None:
    """Under the async view the secondary's refetched row is not rerouted either."""
    await sync_to_async(services.seed_data)(1)
    row = await Category.objects.order_by("pk").afirst()
    assert row is not None
    schema = _walk_back_schema(row, category)
    oracle = _walk_back_oracle(
        await _post_async(schema, "{ secondary { " + _WALK_BACK + " } }"),
    )
    query, variables = _walk_back_query("node")
    payload = await _post_async(schema, query, variables=variables(json_str(oracle, "id")))
    assert payload == {"data": {"node": oracle}}


_DECLARING_TYPES = ["primary", "secondary"]
_DECLARED_SPELLINGS = ["isinstance", "cast-aware"]
_ROUTED_ROOTS = (
    "query ($s: ID!, $p: ID!) {"
    " a: node(id: $s) { __typename ... on SecondaryNode { " + _WALK_BACK + " } }"
    " b: node(id: $p) { __typename }"
    " c: nodes(ids: [$s, $p, $s]) { __typename }"
    " d: either(id: $s) { __typename ... on SecondaryNode { " + _WALK_BACK + " } }"
    " e: either(id: $p) { __typename }"
    " t: typed(id: $s) { __typename " + _WALK_BACK + " } }"
)


def _routed_roots_expected(oracle: JSONObject) -> JSONObject:
    """Every root field answering the type its id named, each walk back as ``oracle``."""
    secondary = {"__typename": "SecondaryNode", **oracle}
    return {
        "data": {
            "a": secondary,
            "b": {"__typename": "PrimaryNode"},
            "c": [
                {"__typename": "SecondaryNode"},
                {"__typename": "PrimaryNode"},
                {"__typename": "SecondaryNode"},
            ],
            "d": secondary,
            "e": {"__typename": "PrimaryNode"},
            "t": secondary,
        },
    }


_ROUTED_ROOTS_ORACLE = "{ secondary { " + _WALK_BACK + " } primary { id } }"


def _routed_roots_oracle(payload: JSONObject) -> tuple[JSONObject, dict[str, object]]:
    """The ``secondary`` root walk, and the variables naming the secondary's and primary's ids."""
    oracle = json_object(payload, "data", "secondary")
    assert json_list(oracle, "items"), oracle
    return oracle, {"s": json_str(oracle, "id"), "p": json_str(payload, "data", "primary", "id")}


@pytest.mark.django_db
@pytest.mark.parametrize("spelling", _DECLARED_SPELLINGS)
@pytest.mark.parametrize("declaring", _DECLARING_TYPES)
@pytest.mark.parametrize("category", ["primary", "union"])
def test_root_fields_route_by_the_id_when_a_type_declares_its_own_is_type_of(
    category: str,
    declaring: str,
    spelling: str,
) -> None:
    """A consumer-declared ``is_type_of`` on either type leaves the id picking ``__typename``.

    ``node``, ``nodes``, the typed form and a root field annotated with a union of both
    types answer the type each id named, whichever type declares its own ``is_type_of``
    (an isinstance check accepting every ``Category`` row, or strawberry-django's
    cast-aware form), and the secondary's row walked back through
    ``items { category }`` answers what the same walk from a root field answers.
    """
    services.seed_data(1)
    row = Category.objects.order_by("pk").first()
    assert row is not None
    schema = _walk_back_schema(row, category, declared=(declaring, spelling))
    oracle, variables = _routed_roots_oracle(_post(schema, _ROUTED_ROOTS_ORACLE))
    payload = _post(schema, _ROUTED_ROOTS, variables=variables)
    assert payload == _routed_roots_expected(oracle)


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("spelling", _DECLARED_SPELLINGS)
@pytest.mark.parametrize("declaring", _DECLARING_TYPES)
async def test_root_fields_route_by_the_id_when_a_type_declares_its_own_is_type_of_async(
    declaring: str,
    spelling: str,
) -> None:
    """Under the async view a consumer-declared ``is_type_of`` leaves the id routing too."""
    await sync_to_async(services.seed_data)(1)
    row = await Category.objects.order_by("pk").afirst()
    assert row is not None
    schema = _walk_back_schema(row, "primary", declared=(declaring, spelling))
    oracle, variables = _routed_roots_oracle(await _post_async(schema, _ROUTED_ROOTS_ORACLE))
    payload = await _post_async(schema, _ROUTED_ROOTS, variables=variables)
    assert payload == _routed_roots_expected(oracle)


@pytest.mark.django_db
def test_a_batch_preserves_each_emitting_type_for_the_same_model_row() -> None:
    """A repeated model key remains secondary/primary/secondary in input order."""
    services.seed_data(1)
    row = Category.objects.order_by("pk").first()
    assert row is not None
    schema = _multi_type_schema(row)
    primary_id, secondary_id = _emitted_type_ids(schema, row)
    payload = _post(
        schema,
        """
        query ($ids: [ID!]!) {
          nodes(ids: $ids) {
            id
            __typename
            ... on PrimaryNode { name }
            ... on SecondaryNode { name }
          }
        }
        """,
        variables={"ids": [secondary_id, primary_id, secondary_id]},
    )
    assert payload == {
        "data": {
            "nodes": [
                {"id": secondary_id, "__typename": "SecondaryNode", "name": row.name},
                {"id": primary_id, "__typename": "PrimaryNode", "name": row.name},
                {"id": secondary_id, "__typename": "SecondaryNode", "name": row.name},
            ],
        },
    }


@pytest.mark.django_db
@pytest.mark.parametrize("lazy", [False, True], ids=["shared-row", "lazy-proxy"])
def test_refetch_type_hints_leave_a_shared_primary_row_dispatchable(*, lazy: bool) -> None:
    """Secondary refetch followed by the primary field succeeds for a shared row or its proxy."""
    services.seed_data(1)
    row = Category.objects.order_by("pk").first()
    assert row is not None
    schema = _multi_type_schema(row, lazy_override=lazy)
    _primary_id, secondary_id = _emitted_type_ids(schema, row)
    payload = _post(
        schema,
        "query ($id: ID!) { node(id: $id) { __typename } primary { name __typename } }",
        variables={"id": secondary_id},
    )
    assert payload == {
        "data": {
            "node": {"__typename": "SecondaryNode"},
            "primary": {"name": row.name, "__typename": "PrimaryNode"},
        },
    }


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("executor", ["sync", "async"])
async def test_one_row_two_overrides_return_answers_as_each_id_names(executor: str) -> None:
    """One object two types' ``resolve_nodes`` overrides return answers as the type each id names.

    Both types' ids stand in one ``nodes`` field, so the two answers are read from the same
    object's copies, and the object itself is left as the overrides hold it.
    """
    await sync_to_async(services.seed_data)(1)
    row = await Category.objects.order_by("pk").afirst()
    assert row is not None
    held = dict(vars(row))

    def _resolve_nodes(
        _cls: type[DjangoType],
        *,
        info: strawberry.Info[object, object],
        node_ids: Iterable[str],
        required: bool = False,
    ) -> list[Category]:
        del info, required
        return [row for _ in node_ids]

    primary, secondary = (
        make_django_type(
            name,
            Category,
            ("id", "name"),
            meta_extra={"globalid_strategy": "type", "primary": name == "PrimaryNode"},
            namespace_extra={"resolve_nodes": classmethod(_resolve_nodes)},
        )
        for name in ("PrimaryNode", "SecondaryNode")
    )
    schema = await sync_to_async(_schema_with)(
        "nodes",
        list[relay.Node | None],
        DjangoNodesField(),
        extra_types=(primary, secondary),
    )
    primary_id = global_id_for(primary, saved_pk(row))
    secondary_id = global_id_for(secondary, saved_pk(row))
    payload = await _post_for(executor)(
        schema,
        "query ($ids: [ID!]!) { nodes(ids: $ids) { id __typename } }",
        variables={"ids": [secondary_id, primary_id, secondary_id]},
    )
    assert payload == {
        "data": {
            "nodes": [
                {"id": secondary_id, "__typename": "SecondaryNode"},
                {"id": primary_id, "__typename": "PrimaryNode"},
                {"id": secondary_id, "__typename": "SecondaryNode"},
            ],
        },
    }
    assert vars(row) == held


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("executor", ["sync", "async"])
async def test_a_model_whose_rows_refuse_new_attributes_still_refetches(executor: str) -> None:
    """A row the default ``resolve_nodes`` loads is answered though it takes no route.

    The proxy's rows accept their columns and Django's state alone, so the route is refused
    under ``node`` and ``nodes`` alike and the type's own ``is_type_of`` names the row.
    """
    await sync_to_async(services.seed_data)(1)
    row = await Category.objects.order_by("pk").afirst()
    assert row is not None
    own = {"_state", *(field.attname for field in Category._meta.concrete_fields)}
    refused: list[str] = []

    def _refuse_new(self: Model, name: str, value: object) -> None:
        if name not in own:
            refused.append(name)
            raise AttributeError(name)
        Model.__setattr__(self, name, value)

    closed_category = type(
        "ClosedCategory",
        (Category,),
        {
            "__module__": __name__,
            "__setattr__": _refuse_new,
            "Meta": type("Meta", (), {"app_label": "products", "proxy": True}),
        },
    )
    closed_node = make_django_type("ClosedNode", closed_category, ("id", "name"))

    @strawberry.type
    class Query:
        node: relay.Node | None = DjangoNodeField()
        nodes: list[relay.Node | None] = DjangoNodesField()

    finalize_django_types()
    schema = DjangoSchema(query=Query, config=strawberry_config(), types=[closed_node])
    payload = await _post_for(executor)(
        schema,
        """
        query ($id: ID!) {
          node(id: $id) { __typename ... on ClosedNode { name } }
          nodes(ids: [$id, $id]) { __typename ... on ClosedNode { name } }
        }
        """,
        variables={"id": global_id_for(closed_node, saved_pk(row))},
    )
    answer = {"__typename": "ClosedNode", "name": row.name}
    assert payload == {"data": {"node": answer, "nodes": [answer, answer]}}
    assert len(refused) == 3, refused


@pytest.mark.django_db
def test_a_custom_string_node_id_round_trips_the_emitted_id_field() -> None:
    """The custom nonnumeric name slot is emitted and refetched as the identical ID."""
    services.seed_data(1)
    row = Category.objects.order_by("pk").first()
    assert row is not None

    class CategoryNode(DjangoType):
        name: relay.NodeID[str]

        class Meta:
            model = Category
            fields = ("id", "name")
            interfaces = (relay.Node,)

    @strawberry.type
    class Query:
        node: relay.Node | None = DjangoNodeField()
        category: Category = strawberry.field(graphql_type=CategoryNode, resolver=lambda: row)

    finalize_django_types()
    schema = DjangoSchema(query=Query, config=strawberry_config(), types=[CategoryNode])
    emitted = _post(schema, "{ category { id __typename } }")
    gid = json_str(emitted, "data", "category", "id")
    assert emitted == {
        "data": {
            "category": {
                "id": global_id_for(CategoryNode, row.name),
                "__typename": "CategoryNode",
            },
        },
    }
    payload = _post(
        schema,
        "query ($id: ID!) { node(id: $id) { id __typename } }",
        variables={"id": gid},
    )
    assert payload == {"data": {"node": {"id": gid, "__typename": "CategoryNode"}}}


@pytest.mark.django_db
def test_the_id_emitted_for_a_blank_custom_node_id_is_refused_as_an_empty_node_id() -> None:
    """A NodeID column holding ``""`` emits an empty node-id slot, which ``node(id:)`` refuses."""
    services.seed_data(1)
    row = Category.objects.order_by("pk").first()
    assert row is not None
    _ = Category.objects.filter(pk=row.pk).update(name="")
    row.refresh_from_db()

    class CategoryNode(DjangoType):
        name: relay.NodeID[str]

        class Meta:
            model = Category
            fields = ("id", "name")
            interfaces = (relay.Node,)

    @strawberry.type
    class Query:
        node: relay.Node | None = DjangoNodeField()
        category: Category = strawberry.field(graphql_type=CategoryNode, resolver=lambda: row)

    finalize_django_types()
    schema = DjangoSchema(query=Query, config=strawberry_config(), types=[CategoryNode])
    emitted = _post(schema, "{ category { id } }")
    gid = json_str(emitted, "data", "category", "id")
    assert gid == global_id_for(CategoryNode, "")
    payload = _post(schema, "query ($id: ID!) { node(id: $id) { id } }", variables={"id": gid})
    assert payload["data"] == {"node": None}
    error = json_object(json_list(payload, "errors")[0])
    assert json_object(error, "extensions") == {"code": "GLOBALID_INVALID"}


def _shared_key_schema() -> tuple[DjangoSchema, type[DjangoType]]:
    """Serve ``node`` and ``updateItem`` over an ``Item`` type keyed by its non-unique name."""

    class ItemNode(DjangoType):
        name: relay.NodeID[str]

        class Meta:
            model = Item
            fields = ("id", "name", "description")
            interfaces = (relay.Node,)

    class UpdateItem(DjangoMutation):
        class Meta:
            model = Item
            operation = "update"
            fields = ("description",)
            permission_classes = []

    @strawberry.type
    class Query:
        node: relay.Node | None = DjangoNodeField()

    @strawberry.type
    class Mutation:
        update_item = DjangoMutationField(UpdateItem)

    finalize_django_types()
    schema = DjangoSchema(
        query=Query,
        mutation=Mutation,
        config=strawberry_config(),
        types=[ItemNode],
    )
    return schema, ItemNode


def _name_keyed_secondary_schema() -> DjangoSchema:
    """Serve ``Item`` by a pk-keyed primary and a ``type``-strategy secondary keyed by ``name``."""

    class PrimaryItem(DjangoType):
        class Meta:
            model = Item
            fields = ("id", "description")
            interfaces = (relay.Node,)
            primary = True

    class NamedItem(DjangoType):
        name: relay.NodeID[str]

        class Meta:
            model = Item
            fields = ("name", "description")
            interfaces = (relay.Node,)
            globalid_strategy = "type"

    class UpdateItem(DjangoMutation):
        class Meta:
            model = Item
            operation = "update"
            fields = ("description",)
            permission_classes = []

    class DeleteItem(DjangoMutation):
        class Meta:
            model = Item
            operation = "delete"
            permission_classes = []

    @strawberry.type
    class Query:
        node: relay.Node | None = DjangoNodeField()
        items: list[NamedItem] = DjangoListField(NamedItem)

    @strawberry.type
    class Mutation:
        update_item = DjangoMutationField(UpdateItem)
        delete_item = DjangoMutationField(DeleteItem)

    finalize_django_types()
    return DjangoSchema(
        query=Query,
        mutation=Mutation,
        config=strawberry_config(),
        types=[PrimaryItem],
    )


@pytest.mark.django_db
@pytest.mark.parametrize(
    ("document", "answer", "remaining"),
    [
        pytest.param(
            "query ($id: ID!) { node(id: $id) { ... on NamedItem { description } } }",
            {"node": {"description": "emitter"}},
            ["emitter", "bystander"],
            id="node",
        ),
        pytest.param(
            'mutation ($id: ID!) { updateItem(id: $id, data: { description: "written" }) '
            "{ node { description } errors { field } } }",
            {"updateItem": {"node": {"description": "written"}, "errors": []}},
            ["written", "bystander"],
            id="update",
        ),
        pytest.param(
            "mutation ($id: ID!) { deleteItem(id: $id) "
            "{ node { description } errors { field } } }",
            {"deleteItem": {"node": {"description": "emitter"}, "errors": []}},
            ["bystander"],
            id="delete",
        ),
    ],
)
def test_a_type_strategy_secondary_keyed_by_another_column_names_its_own_row(
    document: str,
    answer: JSONObject,
    remaining: list[str],
) -> None:
    """An id a ``type`` secondary emits from its ``NodeID`` column reaches the row it came from.

    The row's name is the text of another row's primary key, so a decode through the pk-keyed
    primary would read, write or delete the bystander.
    """
    services.seed_data(1)
    emitter, bystander = Item.objects.order_by("pk")[:2]
    _ = Item.objects.exclude(pk__in=[emitter.pk, bystander.pk]).delete()
    _ = Item.objects.filter(pk=emitter.pk).update(name=str(bystander.pk), description="emitter")
    _ = Item.objects.filter(pk=bystander.pk).update(description="bystander")
    schema = _name_keyed_secondary_schema()
    listed = _post(schema, "{ items { id description } }")
    ids = {
        json_str(json_object(item), "description"): json_str(json_object(item), "id")
        for item in json_list(listed, "data", "items")
    }

    assert _post(schema, document, variables={"id": ids["emitter"]}) == {"data": answer}
    assert list(Item.objects.order_by("pk").values_list("description", flat=True)) == remaining


@pytest.mark.django_db
@pytest.mark.parametrize(
    ("key", "read", "stored"),
    [
        ("dup", "second-row", ["first-row", "written", "only-row"]),
        ("uniq", "only-row", ["first-row", "second-row", "written"]),
    ],
    ids=["shared-key", "unique-key"],
)
def test_a_node_id_value_names_the_same_row_for_reads_and_writes(
    key: str,
    read: str,
    stored: list[str],
) -> None:
    """``node(id:)`` and an update by the same NodeID value read and write one row.

    Two rows hold ``dup`` in the non-unique ``name`` column the type keys by. Both
    lookups order an unordered queryset by pk
    (``django_strawberry_framework/types/relay.py::_node_lookup_order``) and take the
    last matching row (``django_strawberry_framework/types/relay.py::_order_nodes`` for
    the read, ``django_strawberry_framework/types/relay.py::_resolve_real_pks_batched`` for the
    write's id), so the read answers the later row and the write changes only that row.
    A value one row holds names that row on both paths.
    """
    services.seed_data(1)
    first, second, only = Item.objects.order_by("pk")[:3]
    for row, name, description in (
        (first, "dup", "first-row"),
        (second, "dup", "second-row"),
        (only, "uniq", "only-row"),
    ):
        _ = Item.objects.filter(pk=row.pk).update(name=name, description=description)
    schema, node_type = _shared_key_schema()
    gid = global_id_for(node_type, key)

    refetched = _post(
        schema,
        "query ($id: ID!) { node(id: $id) { ... on ItemNode { description } } }",
        variables={"id": gid},
    )
    written = _post(
        schema,
        'mutation ($id: ID!) { updateItem(id: $id, data: { description: "written" }) '
        "{ node { id description } errors { field } } }",
        variables={"id": gid},
    )

    assert refetched == {"data": {"node": {"description": read}}}
    assert written == {
        "data": {"updateItem": {"node": {"id": gid, "description": "written"}, "errors": []}},
    }
    assert (
        list(
            Item.objects.filter(pk__in=[first.pk, second.pk, only.pk])
            .order_by("pk")
            .values_list("description", flat=True),
        )
        == stored
    )


@pytest.mark.django_db
def test_a_node_id_naming_a_model_property_is_emitted_but_not_filterable_on_refetch(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """The property's value is the emitted id; the default refetch filters on the name and fails."""
    status = glossary_models.GlossaryStatus.objects.create(key="shipped", label="Shipped")
    term = glossary_models.GlossaryTerm.objects.create(
        title="Term",
        title_sort="term",
        anchor="term",
        status=status,
        status_text="shipped",
    )
    mention = glossary_models.GlossarySpecMention.objects.create(
        term=term,
        spec_path="docs/spec-001-x.md",
        term_text="term",
    )

    class MentionNode(DjangoType):
        spec_name: relay.NodeID[str]

        class Meta:
            model = glossary_models.GlossarySpecMention
            fields = ("id", "spec_path")
            interfaces = (relay.Node,)

    @strawberry.type
    class Query:
        node: relay.Node | None = DjangoNodeField()
        mention: glossary_models.GlossarySpecMention = strawberry.field(
            graphql_type=MentionNode,
            resolver=lambda: mention,
        )

    finalize_django_types()
    schema = DjangoSchema(query=Query, config=strawberry_config(), types=[MentionNode])
    emitted = _post(schema, "{ mention { id } }")
    gid = json_str(emitted, "data", "mention", "id")
    assert gid == global_id_for(MentionNode, "spec-001-x.md")
    with caplog.at_level(logging.ERROR, logger="django_strawberry_framework"):
        payload = _post(schema, "query ($id: ID!) { node(id: $id) { id } }", variables={"id": gid})
    assert payload["data"] == {"node": None}
    message = json_str(json_object(json_list(payload, "errors")[0]), "message")
    assert message == "An unexpected error occurred.", message
    logged = [record.exc_info[1] for record in caplog.records if record.exc_info]
    assert any(
        isinstance(exc, FieldError) and "Cannot resolve keyword 'spec_name'" in str(exc)
        for exc in logged
    ), logged


def _created_date_node_schema(row: Category) -> tuple[DjangoSchema, type[DjangoType]]:
    """``CategoryNode`` keyed by its ``created_date`` column, publishing ``row`` as ``category``."""

    class CategoryNode(DjangoType):
        created_date: relay.NodeID[str]

        class Meta:
            model = Category
            fields = ("id", "name")
            interfaces = (relay.Node,)

    @strawberry.type
    class Query:
        node: relay.Node | None = DjangoNodeField()
        category: Category = strawberry.field(graphql_type=CategoryNode, resolver=lambda: row)

    finalize_django_types()
    return DjangoSchema(
        query=Query,
        config=strawberry_config(),
        types=[CategoryNode],
    ), CategoryNode


def _created_date_refetch(schema: DjangoSchema, gid: str) -> tuple[JSONObject, list[str]]:
    """Refetch ``gid`` through ``node``; the payload and the ``products_category`` reads."""
    with CaptureQueriesContext(connection) as captured:
        payload = _post(
            schema,
            "query ($id: ID!) { node(id: $id) { __typename } }",
            variables={"id": gid},
        )
    category_reads = [
        entry["sql"]
        for entry in captured.captured_queries
        if 'FROM "products_category"' in entry["sql"]
    ]
    return payload, category_reads


@pytest.mark.django_db
def test_a_datetime_node_id_resolves_its_emitted_literal() -> None:
    """The actual datetime NodeID refetches the row from the id its type emitted, in one read."""
    services.seed_data(1)
    row = Category.objects.order_by("pk").first()
    assert row is not None
    schema, _node_type = _created_date_node_schema(row)
    emitted = _post(schema, "{ category { id } }")
    assert "errors" not in emitted, emitted

    payload, category_reads = _created_date_refetch(
        schema,
        json_str(emitted, "data", "category", "id"),
    )

    assert payload == {"data": {"node": {"__typename": "CategoryNode"}}}
    assert len(category_reads) == 1, category_reads


@pytest.mark.django_db
def test_a_datetime_node_id_answers_an_uncoercible_literal_null_before_sql() -> None:
    """An id whose datetime NodeID text no datetime parses is ``null`` with no category read."""
    services.seed_data(1)
    row = Category.objects.order_by("pk").first()
    assert row is not None
    schema, node_type = _created_date_node_schema(row)

    payload, category_reads = _created_date_refetch(
        schema,
        global_id_for(node_type, "not-a-datetime"),
    )

    assert payload == {"data": {"node": None}}
    assert category_reads == []


@pytest.mark.django_db
def test_consumer_resolvers_receive_decoded_strings_and_serve_each_position() -> None:
    """Single and batch consumer overrides receive strings and return the selected row per position."""
    services.seed_data(1)
    row = Category.objects.order_by("pk").first()
    assert row is not None
    received: list[str | list[str]] = []

    class CategoryNode(DjangoType):
        class Meta:
            model = Category
            fields = ("id", "name")
            interfaces = (relay.Node,)

        @classmethod
        def resolve_node(
            cls,
            node_id: str,
            *,
            info: strawberry.Info[object, object],
            required: bool = False,
        ) -> Category | None:
            del cls, info, required
            received.append(node_id)
            return None if node_id.startswith("legacy-") else row

        @classmethod
        def resolve_nodes(
            cls,
            *,
            info: strawberry.Info[object, object],
            node_ids: Iterable[str],
            required: bool = False,
        ) -> list[Category]:
            del cls, info, required
            ids = list(node_ids)
            received.append(ids)
            return [row for _ in ids]

    @strawberry.type
    class Query:
        node: relay.Node | None = DjangoNodeField()
        nodes: list[relay.Node | None] = DjangoNodesField()

    finalize_django_types()
    schema = DjangoSchema(query=Query, config=strawberry_config(), types=[CategoryNode])
    gid = global_id_for(CategoryNode, saved_pk(row))
    invalid = global_id_for(CategoryNode, "legacy-key")
    payload = _post(
        schema,
        """
        query ($id: ID!, $invalid: ID!) {
          node(id: $id) { ... on CategoryNode { name } }
          invalid: node(id: $invalid) { ... on CategoryNode { name } }
          nodes(ids: [$id, $invalid, $id]) { ... on CategoryNode { name } }
        }
        """,
        variables={"id": gid, "invalid": invalid},
    )
    assert payload == {
        "data": {
            "node": {"name": row.name},
            "invalid": None,
            "nodes": [{"name": row.name}, None, {"name": row.name}],
        },
    }
    assert received == [str(saved_pk(row)), [str(saved_pk(row)), str(saved_pk(row))]]


@pytest.mark.django_db
def test_default_refetch_resolves_a_padded_integer_key_by_value() -> None:
    """Single and batch defaults find the same row when the integer ID has a leading zero."""
    services.seed_data(1)
    category_type = _category_type("CategoryNode")

    @strawberry.type
    class Query:
        node: relay.Node | None = DjangoNodeField()
        nodes: list[relay.Node | None] = DjangoNodesField()

    finalize_django_types()
    schema = DjangoSchema(query=Query, config=strawberry_config(), types=[category_type])
    row = Category.objects.order_by("pk").first()
    assert row is not None
    padded = global_id_for(category_type, f"0{saved_pk(row)}")
    payload = _post(
        schema,
        """
        query ($id: ID!) {
          node(id: $id) { ... on CategoryNode { name } }
          nodes(ids: [$id]) { ... on CategoryNode { name } }
        }
        """,
        variables={"id": padded},
    )
    assert payload == {"data": {"node": {"name": row.name}, "nodes": [{"name": row.name}]}}


class _CommaListField(_CommaListBase):
    """A consumer column holding a list of words, stored as their comma-joined text."""

    @override
    def to_python(self, value: object) -> object:
        return value.split(",") if isinstance(value, str) else value

    def from_db_value(self, value: object, *_context: object) -> object:
        """Read the stored text back as the list it holds; Django passes two more arguments."""
        return self.to_python(value)

    @override
    def get_prep_value(self, value: object) -> object:
        return (
            ",".join(str(word) for word in value)
            if is_list(value) and type(value) is list
            else value
        )


def _spelled_model(kind: str) -> type[Model]:
    if kind == "list":

        class RefetchListRow(Model):
            code: "_CommaListField" = _CommaListField(primary_key=True)
            name: "models.TextField[str, str]" = models.TextField()

            class Meta:
                app_label = "products"
                managed = False
                db_table = "refetch_list_row"

            @override
            def __str__(self) -> str:
                return self.name

        return RefetchListRow
    if kind == "decimal":

        class RefetchDecimalRow(Model):
            code: "models.DecimalField[str | float | Decimal, Decimal]" = models.DecimalField(
                primary_key=True,
                max_digits=None,
                decimal_places=None,
            )
            name: "models.TextField[str, str]" = models.TextField()

            class Meta:
                app_label = "products"
                managed = False
                db_table = "refetch_decimal_row"

            @override
            def __str__(self) -> str:
                return self.name

        return RefetchDecimalRow
    if kind == "nocase":

        class RefetchNocaseRow(Model):
            code: "models.TextField[str, str]" = models.TextField(
                primary_key=True,
                db_collation="NOCASE",
            )
            name: "models.TextField[str, str]" = models.TextField()

            class Meta:
                app_label = "products"
                managed = False
                db_table = "refetch_nocase_row"

            @override
            def __str__(self) -> str:
                return self.name

        return RefetchNocaseRow

    class RefetchStampRow(Model):
        stamp: "_AwareStamp" = models.DateTimeField(
            primary_key=True,
        )
        name: "models.TextField[str, str]" = models.TextField()

        class Meta:
            app_label = "products"
            managed = False
            db_table = "refetch_stamp_row"

        @override
        def __str__(self) -> str:
            return self.name

    return RefetchStampRow


@contextlib.contextmanager
def _key_table(model: type[Model], key: object) -> Generator[None, None, None]:
    with model_tables(model):
        _ = model._default_manager.create(pk=key, name="stored")
        yield


def _spelled_request(
    model: type[Model],
    spelled: str,
    root: str,
) -> tuple[DjangoSchema, str, dict[str, object]]:
    node_type = make_django_type("SpelledNode", model, ("name",))

    @strawberry.type
    class Query:
        node: relay.Node | None = DjangoNodeField()
        nodes: list[relay.Node | None] = DjangoNodesField()

    finalize_django_types()
    schema = DjangoSchema(query=Query, config=strawberry_config(), types=[node_type])
    selection = "node(id: $id)" if root == "node" else "nodes(ids: [$id])"
    return (
        schema,
        f"query ($id: ID!) {{ {selection} {{ ... on SpelledNode {{ name }} }} }}",
        {"id": global_id_for(node_type, spelled)},
    )


def _spelled_answer(model: type[Model], spelled: str, root: str) -> JSONObject:
    schema, query, variables = _spelled_request(model, spelled, root)
    return _post(schema, query, variables=variables)


@pytest.mark.skipif(connection.vendor != "sqlite", reason="SQLite NOCASE collation")
@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize(
    ("spelled", "answer"),
    [("abc", {"name": "stored"}), ("ABC", None), ("Abc", None)],
    ids=["stored", "upper", "title"],
)
@pytest.mark.parametrize("root", ["node", "nodes"])
def test_refetch_finds_a_text_key_by_its_value_not_its_collation(
    root: str,
    spelled: str,
    answer: JSONObject | None,
) -> None:
    """Only the stored value answers; a match the column's collation adds is ``null``.

    Django's own ``filter(pk=...)`` finds the row for every spelling, so the ``null``
    is the documented identity rule, not a missed row.
    """
    model = _spelled_model("nocase")
    with _key_table(model, "abc"):
        assert model._default_manager.filter(pk=spelled).exists()
        payload = _spelled_answer(model, spelled, root)
    assert payload == {"data": {root: answer if root == "node" else [answer]}}


@pytest.mark.skipif(
    connection.vendor != "postgresql",
    reason="PostgreSQL numeric preserves written scale",
)
@pytest.mark.skipif(
    django.VERSION < (6, 1),
    reason="Django below 6.1 cannot create an unconstrained DecimalField on PostgreSQL",
)
@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("required", [False, True], ids=["optional", "required"])
def test_refetch_matches_a_decimal_row_stored_at_another_scale(*, required: bool) -> None:
    """Numeric rows stored as 1.50 fill optional and required batch slots requested as 1.5."""
    model = _spelled_model("decimal")
    with _key_table(model, Decimal("1.50")):
        stored_key = read_attr(model._default_manager.get(), "pk")
        assert isinstance(stored_key, Decimal)
        assert stored_key.as_tuple().exponent == -2
        node_type = make_django_type("StoredScaleNode", model, ("name",))
        nodes_annotation = list[relay.Node] if required else list[relay.Node | None]
        schema = _schema_with(
            "nodes",
            nodes_annotation,
            DjangoNodesField(),
            extra_types=[node_type],
        )
        payload = _post(
            schema,
            "query ($id: ID!) { nodes(ids: [$id]) { ... on StoredScaleNode { name } } }",
            variables={"id": global_id_for(node_type, "1.5", schema=schema)},
        )
    assert payload == {"data": {"nodes": [{"name": "stored"}]}}, payload


@pytest.mark.pg
@pytest.mark.skipif(
    django.VERSION < (6, 1),
    reason="Django below 6.1 cannot create an unconstrained DecimalField on PostgreSQL",
)
@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("executor", ["sync", "async"])
async def test_refetch_finds_a_zero_decimal_key_spelled_at_the_numeric_exponent_endpoint(
    executor: str,
) -> None:
    """A zero key spelled at ``numeric``'s exponent endpoint answers sync and async alike.

    Whether the server parses ``0E+1073741823`` depends on its version, which Django reads
    over a connection of its own when the wrapper has none. The async view decodes the id
    on the event loop, whose connection wrapper is its own and never connected, so a
    version read there opens ``temporary_connection()``, which Django refuses on the loop
    (``SynchronousOnlyOperation``). The decode reads no version for a zero: it binds ``0``.
    """
    model = _spelled_model("decimal")
    table = _key_table(model, Decimal(0))
    await sync_to_async(table.__enter__)()
    try:
        schema, query, variables = _spelled_request(model, "0E+1073741823", "node")
        payload = (
            await sync_to_async(_post)(schema, query, variables=variables)
            if executor == "sync"
            else await _post_async(schema, query, variables=variables)
        )
    finally:
        await sync_to_async(table.__exit__)(None, None, None)
    assert payload == {"data": {"node": {"name": "stored"}}}, payload


@pytest.mark.skipif(connection.vendor != "sqlite", reason="SQLite stores the value it is bound")
@pytest.mark.skipif(
    django.VERSION < (6, 1),
    reason="Django below 6.1 cannot read an unconstrained DecimalField",
)
@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize(
    ("stored", "spelled"),
    [
        pytest.param(Decimal("2.5"), "2.50", id="trailing-zero"),
        pytest.param(Decimal(7), "7.0", id="one-fractional-zero"),
        pytest.param(Decimal(7), "7.00", id="two-fractional-zeros"),
        pytest.param(Decimal(70), "7E+1", id="exponent"),
        pytest.param(Decimal(0), "0.00", id="zero"),
    ],
)
@pytest.mark.parametrize("root", ["node", "nodes"])
def test_refetch_matches_an_alternate_decimal_primary_key_spelling(
    stored: Decimal,
    spelled: str,
    root: str,
) -> None:
    """A scalar decimal key is matched by numeric value, including scale and exponent spellings."""
    model = _spelled_model("decimal")
    with _key_table(model, stored):
        payload = _spelled_answer(model, spelled, root)
    expected: object = {"name": "stored"} if root == "node" else [{"name": "stored"}]
    assert payload == {"data": {root: expected}}


@pytest.mark.skipif(connection.vendor != "sqlite", reason="SQLite stores the value it is bound")
@pytest.mark.skipif(
    django.VERSION < (6, 1),
    reason="Django below 6.1 cannot read an unconstrained DecimalField",
)
@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("root", ["node", "nodes"])
def test_refetch_does_not_substitute_a_row_for_a_different_decimal_key(root: str) -> None:
    """A valid decimal key with a different numeric value remains a null, never the stored row."""
    model = _spelled_model("decimal")
    with _key_table(model, Decimal(7)):
        payload = _spelled_answer(model, "8.00", root)
    assert payload == {"data": {root: None if root == "node" else [None]}}


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("root", ["node", "nodes"])
def test_refetch_matches_a_datetime_primary_key_at_another_offset(root: str) -> None:
    """An aware key written at UTC is refetched by the same instant at another offset."""
    model = _spelled_model("datetime")
    with _key_table(model, datetime.datetime(2024, 1, 1, 8, tzinfo=datetime.timezone.utc)):
        payload = _spelled_answer(model, "2024-01-01T10:00:00+02:00", root)
    expected: object = {"name": "stored"} if root == "node" else [{"name": "stored"}]
    assert payload == {"data": {root: expected}}


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("root", ["node", "nodes"])
def test_refetch_does_not_substitute_a_row_for_a_different_datetime_key(root: str) -> None:
    """A valid datetime key for another instant remains a null, never the stored row."""
    model = _spelled_model("datetime")
    with _key_table(model, datetime.datetime(2024, 1, 1, 8, tzinfo=datetime.timezone.utc)):
        payload = _spelled_answer(model, "2024-01-01T11:00:00+02:00", root)
    assert payload == {"data": {root: None if root == "node" else [None]}}


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("root", ["node", "nodes"])
def test_refetch_finds_a_row_whose_key_value_is_unhashable(root: str) -> None:
    """A key column whose Python value is a list keys the reorder by its ``str``.

    ``to_python`` turns the id and the row's key into lists, which cannot key the
    reorder's index (``utils/querysets.py::identity_key``), so both sides key by the
    list's ``str`` and ``node`` and ``nodes`` get the row instead of an error.
    """
    model = _spelled_model("list")
    with _key_table(model, ["ab", "cd"]):
        payload = _spelled_answer(model, "ab,cd", root)
    expected: object = {"name": "stored"} if root == "node" else [{"name": "stored"}]
    assert payload == {"data": {root: expected}}


@pytest.mark.skipif(
    connection.vendor != "sqlite",
    reason="SQLite stores such a decimal as a float",
)
@pytest.mark.skipif(
    django.VERSION < (6, 1),
    reason="Django below 6.1 cannot read an unconstrained DecimalField",
)
@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize(
    "stored",
    [
        pytest.param(Decimal("1234567890.1234567"), id="non-integral-past-15-digits"),
        pytest.param(Decimal(123456789012345678901), id="integral-past-64-bits"),
    ],
)
@pytest.mark.parametrize("spelling", ["written", "read-back"])
@pytest.mark.parametrize("root", ["node", "nodes"])
def test_refetch_cannot_address_a_decimal_key_sqlite_stores_as_a_float(
    stored: Decimal,
    spelling: str,
    root: str,
) -> None:
    """On SQLite a decimal key past 15 significant digits is stored as a float.

    Django reads it back rounded to 15 digits, so neither the written value nor the
    rounded one the row reads back as (the value its emitted id carries) equals the
    stored float: both spellings answer null.
    """
    model = _spelled_model("decimal")
    with _key_table(model, stored):
        read_back = read_attr(model._default_manager.get(), "pk")
        assert read_back != stored
        payload = _spelled_answer(model, str(stored if spelling == "written" else read_back), root)
    assert payload == {"data": {root: None if root == "node" else [None]}}


#: A non-UTC default time zone, so a naive id read in UTC would name another instant.
_NAIVE_ZONE = "America/New_York"


@override_settings(TIME_ZONE=_NAIVE_ZONE)
@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize(
    ("spelled", "row"),
    [
        pytest.param("2024-01-01T08:00:00", {"name": "stored"}, id="naive-iso-t"),
        pytest.param("2024-01-01 08:00:00", {"name": "stored"}, id="naive-iso-space"),
        pytest.param("2024-01-01", None, id="date-only-is-midnight"),
        pytest.param("2024-01-01T13:00:00", None, id="naive-utc-wall-clock"),
    ],
)
@pytest.mark.parametrize("root", ["node", "nodes"])
def test_refetch_reads_a_naive_datetime_key_in_the_default_time_zone(
    spelled: str,
    root: str,
    row: JSONObject | None,
) -> None:
    """A naive datetime id names the instant Django's lookup binds: its wall clock in ``TIME_ZONE``.

    The id is made aware in the default zone without Django's naive-datetime warning, so
    ``node`` and ``nodes`` get the row stored at that instant; a date-only spelling is its
    midnight and the same wall clock read as UTC is another instant, so both answer null.
    """
    model = _spelled_model("datetime")
    stored = datetime.datetime(2024, 1, 1, 8, tzinfo=zoneinfo.ZoneInfo(_NAIVE_ZONE))
    with _key_table(model, stored):
        payload = _spelled_answer(model, spelled, root)
    assert payload == {"data": {root: row if root == "node" else [row]}}


@override_settings(TIME_ZONE=_NAIVE_ZONE)
@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize(
    ("stored", "spelled"),
    [
        pytest.param(
            datetime.datetime(2024, 11, 3, 5, 30, tzinfo=datetime.timezone.utc),
            "2024-11-03T01:30:00",
            id="dst-fold",
        ),
        pytest.param(
            datetime.datetime(2024, 3, 10, 7, 30, tzinfo=datetime.timezone.utc),
            "2024-03-10T02:30:00",
            id="dst-gap",
        ),
    ],
)
@pytest.mark.parametrize("root", ["node", "nodes"])
def test_refetch_reads_a_naive_datetime_key_the_default_zone_repeats_or_skips(
    stored: datetime.datetime,
    spelled: str,
    root: str,
) -> None:
    """A naive id on a DST fold or gap wall clock names the instant Django's lookup binds.

    Django makes the wall clock aware at its first offset; the row it matches reads back
    in UTC, and the reorder keys both as that instant, so ``node`` and ``nodes`` get it.
    """
    model = _spelled_model("datetime")
    with _key_table(model, stored):
        payload = _spelled_answer(model, spelled, root)
    expected: object = {"name": "stored"} if root == "node" else [{"name": "stored"}]
    assert payload == {"data": {root: expected}}


class _KeyPrefixedOneToOneField(models.OneToOneField["Category", "Category"]):
    """A consumer one-to-one key whose ``to_python`` also reads the ``key:<pk>`` spelling."""

    @override
    def to_python(self, value: object) -> object:
        if isinstance(value, str):
            value = value.removeprefix("key:")
        return object_result(super().to_python, value)


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("root", ["node", "nodes"])
def test_refetch_casts_an_emitted_id_through_a_custom_key_fields_to_python(root: str) -> None:
    """A one-to-one primary key's own ``to_python`` decodes the ``key:<pk>`` id its type emitted.

    The id slot is coerced through the declared key field (spec-032 Decision 5), whose
    ``to_python`` a consumer subclass overrides, never through the column the key references,
    which reads ``key:<pk>`` as no integer.
    """
    services.seed_data(1)
    category = Category.objects.order_by("pk").first()
    assert category is not None

    class RefetchKeyedRow(Model):
        category: "_KeyPrefixedOneToOneField" = _KeyPrefixedOneToOneField(
            Category,
            on_delete=models.CASCADE,
            primary_key=True,
        )
        name: "models.TextField[str, str]" = models.TextField()

        class Meta:
            app_label = "products"
            managed = False
            db_table = "refetch_keyed_row"

        @override
        def __str__(self) -> str:
            return self.name

    class KeyedNode(DjangoType):
        class Meta:
            model = RefetchKeyedRow
            fields = ("name",)
            interfaces = (relay.Node,)

        @classmethod
        def resolve_id(cls, root: RefetchKeyedRow, *, info: object) -> str:
            del cls, info
            return f"key:{saved_pk(root)}"

    with connection.schema_editor() as editor:
        editor.create_model(RefetchKeyedRow)
    try:
        row = RefetchKeyedRow.objects.create(category=category, name="stored")

        @strawberry.type
        class Query:
            node: relay.Node | None = DjangoNodeField()
            nodes: list[relay.Node | None] = DjangoNodesField()
            keyed: RefetchKeyedRow = strawberry.field(graphql_type=KeyedNode, resolver=lambda: row)

        finalize_django_types()
        schema = DjangoSchema(query=Query, config=strawberry_config(), types=[KeyedNode])
        emitted = _post(schema, "{ keyed { id } }")
        gid = json_str(emitted, "data", "keyed", "id")
        assert gid == global_id_for(KeyedNode, f"key:{saved_pk(category)}")
        selection = "node(id: $id)" if root == "node" else "nodes(ids: [$id])"
        payload = _post(
            schema,
            f"query ($id: ID!) {{ {selection} {{ ... on KeyedNode {{ name }} }} }}",
            variables={"id": gid},
        )
    finally:
        with connection.schema_editor() as editor:
            editor.delete_model(RefetchKeyedRow)
    expected: object = {"name": "stored"} if root == "node" else [{"name": "stored"}]
    assert payload == {"data": {root: expected}}


class _KeyPrefixedModelKeyField(models.OneToOneField[Model, Model]):
    """A consumer one-to-one key, to any column, whose ``to_python`` also reads ``key:<value>``."""

    @override
    def to_python(self, value: object) -> object:
        if isinstance(value, str):
            value = value.removeprefix("key:")
        return object_result(super().to_python, value)


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("root", ["node", "nodes"])
def test_refetch_casts_through_a_custom_key_to_a_generated_column_and_then_the_column(
    root: str,
) -> None:
    """A key subclass whose ``to_field`` is a unique generated column keeps its own cast.

    The key's ``to_python`` reads the ``key:<value>`` id its type emitted, and the integer
    column the generated field computes casts the rest: ``key:3`` refetches the row whose
    source is three characters long, and ``key:<2**70>``, past the column's range, names
    no row. Neither cast replaces the other.
    """

    class RefetchGeneratedTarget(Model):
        source: "models.TextField[str, str]" = models.TextField()
        # Unannotated: django-stubs declares ``GeneratedField`` without type parameters.
        size = models.GeneratedField(
            expression=Length("source"),
            output_field=models.BigIntegerField(),
            db_persist=True,
            unique=True,
        )

        class Meta:
            app_label = "products"
            managed = False
            db_table = "refetch_generated_target"

        @override
        def __str__(self) -> str:
            return self.source

    class RefetchGeneratedKeyedRow(Model):
        target: "_KeyPrefixedModelKeyField" = _KeyPrefixedModelKeyField(
            RefetchGeneratedTarget,
            on_delete=models.CASCADE,
            primary_key=True,
            to_field="size",
        )
        name: "models.TextField[str, str]" = models.TextField()

        class Meta:
            app_label = "products"
            managed = False
            db_table = "refetch_generated_keyed_row"

        @override
        def __str__(self) -> str:
            return self.name

    class GeneratedKeyedNode(DjangoType):
        class Meta:
            model = RefetchGeneratedKeyedRow
            fields = ("name",)
            interfaces = (relay.Node,)

        @classmethod
        def resolve_id(cls, root: RefetchGeneratedKeyedRow, *, info: object) -> str:
            del cls, info
            return f"key:{read_attr(root, 'pk')}"

    with connection.schema_editor() as editor:
        editor.create_model(RefetchGeneratedTarget)
        editor.create_model(RefetchGeneratedKeyedRow)
    try:
        target = RefetchGeneratedTarget.objects.create(source="abc")
        target.refresh_from_db()
        row = RefetchGeneratedKeyedRow.objects.create(target=target, name="stored")

        @strawberry.type
        class Query:
            node: relay.Node | None = DjangoNodeField()
            nodes: list[relay.Node | None] = DjangoNodesField()
            keyed: RefetchGeneratedKeyedRow = strawberry.field(
                graphql_type=GeneratedKeyedNode,
                resolver=lambda: row,
            )

        finalize_django_types()
        schema = DjangoSchema(query=Query, config=strawberry_config(), types=[GeneratedKeyedNode])
        emitted = _post(schema, "{ keyed { id } }")
        gid = json_str(emitted, "data", "keyed", "id")
        assert gid == global_id_for(GeneratedKeyedNode, "key:3")
        selection = "node(id: $id)" if root == "node" else "nodes(ids: [$id])"
        query = f"query ($id: ID!) {{ {selection} {{ ... on GeneratedKeyedNode {{ name }} }} }}"
        payload = _post(schema, query, variables={"id": gid})
        past_range = _post(
            schema,
            query,
            variables={"id": global_id_for(GeneratedKeyedNode, f"key:{2**70}")},
        )
    finally:
        with connection.schema_editor() as editor:
            editor.delete_model(RefetchGeneratedKeyedRow)
            editor.delete_model(RefetchGeneratedTarget)
    expected: object = {"name": "stored"} if root == "node" else [{"name": "stored"}]
    assert payload == {"data": {root: expected}}
    assert past_range == {"data": {root: None if root == "node" else [None]}}


def _upstream_node_schema() -> tuple[DjangoSchema, type[DjangoType]]:
    category_type = _category_type("CategoryNode", globalid_strategy="type")

    @strawberry.type
    class Query:
        node: relay.Node | None = relay.node()
        nodes: list[relay.Node | None] = relay.node()

    finalize_django_types()
    return DjangoSchema(
        query=Query,
        config=strawberry_config(),
        types=[category_type],
    ), category_type


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("executor", ["sync", "async"])
async def test_default_resolvers_under_upstream_fields_keep_uncoercible_id_holes(
    executor: str,
) -> None:
    """Strawberry's own root fields hand raw IDs to the ``resolve_nodes`` default, sync and async."""
    await sync_to_async(services.seed_data)(1)
    schema, node_type = _upstream_node_schema()
    row = await Category.objects.order_by("pk").afirst()
    assert row is not None
    variables = {
        "bad": global_id_for(node_type, "abc", schema=schema),
        "good": global_id_for(node_type, saved_pk(row), schema=schema),
    }
    query = """
    query ($bad: ID!, $good: ID!) {
      node(id: $bad) { __typename }
      nodes(ids: [$bad, $good]) { ... on CategoryNode { name } }
    }
    """
    payload = (
        await sync_to_async(_post)(schema, query, variables=variables)
        if executor == "sync"
        else await _post_async(schema, query, variables=variables)
    )
    assert payload == {"data": {"node": None, "nodes": [None, {"name": row.name}]}}


class _RoutedRefetchKey(_RoutedKeyBase):
    """A key whose storage adapter accepts the library shard's encoding."""

    @override
    def get_db_prep_value(
        self,
        value: object,
        connection: "BaseDatabaseWrapper",
        prepared: bool = False,
    ) -> object:
        if connection.alias != "shard_b":
            raise ValueError("The key's encoding belongs to shard_b.")
        return object_result(super().get_db_prep_value, value, connection, prepared=prepared)


@pytest.fixture(scope="module")
def routed_refetch_model() -> type[Model]:
    """Declare a test-only model whose key preparation depends on the database."""

    class RefetchRow(Model):
        code: _RoutedRefetchKey = _RoutedRefetchKey(primary_key=True, max_length=24)
        name: "models.CharField[str | int, str]" = models.CharField(max_length=24)

        class Meta:
            app_label = "library"
            managed = False
            db_table = "refetch_routed_row"

        @override
        def __str__(self) -> str:
            return self.name

    return RefetchRow


@pytest.fixture
def routed_refetch_row(routed_refetch_model: type[Model]) -> Iterator[Model]:
    """Store a row with a connection-dependent key in a temporary shard table."""
    shard = connections["shard_b"]
    with shard.schema_editor() as editor:
        editor.create_model(routed_refetch_model)
    try:
        yield routed_refetch_model._default_manager.using(shard.alias).create(
            code="a-17",
            name="Atlas",
        )
    finally:
        with shard.schema_editor() as editor:
            editor.delete_model(routed_refetch_model)


@pytest.mark.skipif("shard_b" not in connections, reason="requires the sharded database layout")
@pytest.mark.django_db(transaction=True, databases=["default", "shard_b"])
@pytest.mark.parametrize("executor", ["sync", "async"])
@pytest.mark.parametrize("root", ["node", "nodes", "native"])
def test_refetch_coerces_on_the_visibility_queryset_alias(
    root: str,
    executor: str,
    routed_refetch_row: Model,
) -> None:
    """An emitted id round-trips through the database its visibility hook selects."""
    model = type(routed_refetch_row)
    shard = connections["shard_b"]
    assert router.db_for_read(model) == "default"
    pk = read_attr(routed_refetch_row, "pk")
    assert model._default_manager.using(shard.alias).get(pk=pk) == (routed_refetch_row)
    hook_calls: list[str] = []

    def get_queryset(
        cls: type[DjangoType],
        queryset: QuerySet[Model],
        info: strawberry.Info[object, object],
    ) -> QuerySet[Model]:
        del cls, info
        hook_calls.append(shard.alias)
        return queryset.using(shard.alias)

    node_type = make_django_type(
        "RoutedRefetchNode",
        model,
        ("name",),
        meta_extra={"globalid_strategy": "type"},
        namespace_extra={"get_queryset": classmethod(get_queryset)},
    )

    @strawberry.type
    class Query:
        node: relay.Node | None = DjangoNodeField()
        nodes: list[relay.Node | None] = DjangoNodesField()
        native: relay.Node | None = relay.node()
        stored: Model = strawberry.field(
            graphql_type=node_type,
            resolver=lambda: routed_refetch_row,
        )

    finalize_django_types()
    schema = DjangoSchema(query=Query, config=strawberry_config())
    emitted = _post(schema, "{ stored { id name } }")
    assert json_str(emitted, "data", "stored", "name") == "Atlas"
    gid = json_str(emitted, "data", "stored", "id")
    selection = "nodes(ids: [$id])" if root == "nodes" else f"{root}(id: $id)"
    document = f"query ($id: ID!) {{ {selection} {{ ... on RoutedRefetchNode {{ name }} }} }}"
    post = _post if executor == "sync" else async_to_sync(_post_async)
    with (
        CaptureQueriesContext(connection) as default_queries,
        CaptureQueriesContext(shard) as shard_queries,
    ):
        payload = post(schema, document, variables={"id": gid})

    answer = {"name": "Atlas"}
    assert payload == {"data": {root: [answer] if root == "nodes" else answer}}
    assert hook_calls == [shard.alias]
    assert not any('"refetch_routed_row"' in entry["sql"] for entry in default_queries)
    assert sum('FROM "refetch_routed_row"' in entry["sql"] for entry in shard_queries) == 1


@pytest.mark.django_db(transaction=True)
async def test_async_refetch_accepts_a_synchronous_consumer_batch_override() -> None:
    """The async HTTP gatherer accepts a sync list, preserving duplicate positions and missing holes."""
    await sync_to_async(services.seed_data)(2)
    rows = {str(saved_pk(row)): row async for row in Category.objects.order_by("pk")[:2]}
    assert len(rows) == 2

    class CategoryNode(DjangoType):
        class Meta:
            model = Category
            fields = ("id", "name")
            interfaces = (relay.Node,)

        @classmethod
        def resolve_nodes(
            cls,
            *,
            info: strawberry.Info[object, object],
            node_ids: Iterable[str],
            required: bool = False,
        ) -> list[Category | None]:
            del cls, info, required
            return [rows.get(node_id) for node_id in node_ids]

    schema = _schema_with(
        "nodes",
        list[relay.Node | None],
        DjangoNodesField(),
        extra_types=[CategoryNode],
    )
    first, second = list(rows.values())
    missing = max(saved_pk(first), saved_pk(second)) + 1000
    gids = [
        global_id_for(CategoryNode, key)
        for key in [
            saved_pk(second),
            saved_pk(first),
            saved_pk(second),
            missing,
        ]
    ]
    payload = await _post_async(
        schema,
        "query ($ids: [ID!]!) { nodes(ids: $ids) { __typename ... on CategoryNode { name } } }",
        variables={"ids": gids},
    )
    assert payload == {
        "data": {
            "nodes": [
                {"__typename": "CategoryNode", "name": second.name},
                {"__typename": "CategoryNode", "name": first.name},
                {"__typename": "CategoryNode", "name": second.name},
                None,
            ],
        },
    }


@pytest.mark.django_db
def test_a_wrong_length_consumer_batch_has_one_named_configuration_error() -> None:
    """A consumer returning no rows for two IDs gets the named cardinality error at its field."""
    services.seed_data(2)

    class CategoryNode(DjangoType):
        class Meta:
            model = Category
            fields = ("id", "name")
            interfaces = (relay.Node,)

        @classmethod
        def resolve_nodes(
            cls,
            *,
            info: strawberry.Info[object, object],
            node_ids: Iterable[str],
            required: bool = False,
        ) -> list[Category]:
            del cls, info, node_ids, required
            return []

    schema = _schema_with(
        "categories",
        list[CategoryNode | None],
        DjangoNodesField(CategoryNode),
        expose_errors=True,
    )
    rows = list(Category.objects.order_by("pk")[:2])
    payload = _post(
        schema,
        "query ($ids: [ID!]!) { categories(ids: $ids) { name } }",
        variables={"ids": [global_id_for(CategoryNode, saved_pk(row)) for row in rows]},
    )
    assert payload["data"] is None, payload
    assert len(json_list(payload, "errors")) == 1
    assert json_at(payload, "errors", 0, "path") == ["categories"]
    assert json_str(payload, "errors", 0, "message") == (
        "CategoryNode.resolve_nodes returned 0 row(s) for 2 requested id(s); "
        "a resolve_nodes override must return a list input-ordered and 1:1 with node_ids "
        "(None for missing) - the _resolve_nodes_default / _order_nodes shape."
    )


@pytest.mark.django_db
def test_a_consumer_batch_generator_preserves_reverse_order_and_duplicates() -> None:
    """An ordered generator is materialized and keeps all requested positions."""
    services.seed_data(2)

    class CategoryNode(DjangoType):
        class Meta:
            model = Category
            fields = ("id", "name")
            interfaces = (relay.Node,)

        @classmethod
        def resolve_nodes(
            cls,
            *,
            info: strawberry.Info[object, object],
            node_ids: Iterable[str],
            required: bool = False,
        ) -> Iterator[Category | None]:
            del cls, info, required
            ids = list(node_ids)
            rows = {str(saved_pk(row)): row for row in Category.objects.filter(pk__in=ids)}
            return (rows.get(node_id) for node_id in ids)

    schema = _schema_with("categories", list[CategoryNode | None], DjangoNodesField(CategoryNode))
    first, second = Category.objects.order_by("pk")[:2]
    payload = _post(
        schema,
        "query ($ids: [ID!]!) { categories(ids: $ids) { name } }",
        variables={
            "ids": [global_id_for(CategoryNode, saved_pk(row)) for row in [second, first, second]],
        },
    )
    assert payload == {
        "data": {
            "categories": [{"name": second.name}, {"name": first.name}, {"name": second.name}],
        },
    }


def _lazy(row: Category) -> SimpleLazyObject[Category]:
    """A lazy proxy standing for ``row``."""
    return SimpleLazyObject(lambda: row)


@pytest.mark.django_db
def test_a_lazy_proxy_repeated_in_a_consumer_batch_leaves_its_row_unrouted() -> None:
    """One proxy at two positions answers both, and the row it stands for gains no attribute."""
    services.seed_data(1)
    row = Category.objects.order_by("pk").first()
    assert row is not None
    held = dict(vars(row))

    def _resolve_nodes(
        _cls: type[DjangoType],
        *,
        info: strawberry.Info[object, object],
        node_ids: Iterable[str],
        required: bool = False,
    ) -> list[SimpleLazyObject[Category]]:
        del info, required
        return [_lazy(row)] * len(list(node_ids))

    category = make_django_type(
        "CategoryNode",
        Category,
        ("id", "name"),
        namespace_extra={"resolve_nodes": classmethod(_resolve_nodes)},
    )
    schema = _schema_with(
        "nodes",
        list[relay.Node | None],
        DjangoNodesField(),
        extra_types=[category],
    )
    gid = global_id_for(category, saved_pk(row))
    payload = _post(schema, _ONE_NODES, variables={"ids": [gid, gid]})
    assert payload == {"data": {"nodes": [{"__typename": "CategoryNode"}] * 2}}
    assert vars(row) == held


@requires_fetch_modes
@pytest.mark.django_db
@pytest.mark.parametrize(
    ("mode_name", "source", "name_statements"),
    [
        pytest.param("FETCH_PEERS", "queryset", 1, id="queryset-rows"),
        pytest.param("project", "queryset", 1, id="project-mode-rows"),
        pytest.param("FETCH_PEERS", "proxied", 1, id="proxied-rows"),
        pytest.param("FETCH_PEERS", "unpickled", 3, id="unpickled-rows"),
    ],
)
def test_consumer_override_rows_keep_their_deferred_column_fetch_mode(
    mode_name: str,
    source: str,
    name_statements: int,
) -> None:
    """Stamping preserves peer batches for deferred names and the no-peers pickle fallback.

    A lazy proxy answers as the row it stands for, a peer of its batch included.
    """
    services.seed_data(3)

    class CategoryNode(DjangoType):
        class Meta:
            model = Category
            fields = ("id", "name")
            interfaces = (relay.Node,)

        @classmethod
        def resolve_nodes(
            cls,
            *,
            info: strawberry.Info[object, object],
            node_ids: Iterable[str],
            required: bool = False,
        ) -> list[Category | SimpleLazyObject[Category] | None]:
            del cls, info, required
            ids = list(node_ids)
            queryset = (
                Category.objects.filter(pk__in=ids).only("id").fetch_mode(FETCH_MODES[mode_name])
            )
            loaded = list(queryset)
            if source == "unpickled":
                loaded = pickle_roundtrip(loaded)
            rows = {str(saved_pk(row)): row for row in loaded}
            if source == "proxied":
                return [_lazy(rows[node_id]) for node_id in ids]
            return [rows.get(node_id) for node_id in ids]

    schema = _schema_with("categories", list[CategoryNode | None], DjangoNodesField(CategoryNode))
    rows = list(Category.objects.order_by("pk")[:3])
    with CaptureQueriesContext(connection) as captured:
        payload = _post(
            schema,
            "query ($ids: [ID!]!) { categories(ids: $ids) { name } }",
            variables={"ids": [global_id_for(CategoryNode, saved_pk(row)) for row in rows]},
        )
    assert payload == {"data": {"categories": [{"name": row.name} for row in rows]}}
    category_sql = [
        entry["sql"]
        for entry in captured.captured_queries
        if 'FROM "products_category"' in entry["sql"]
    ]
    name_sql = [sql for sql in category_sql if '"name"' in sql.split(" FROM ", 1)[0]]
    assert len(category_sql) == 1 + name_statements, category_sql
    assert len(name_sql) == name_statements, name_sql


@requires_fetch_modes
@pytest.mark.django_db
def test_rows_of_two_querysets_in_a_consumer_batch_stay_peers_of_their_own() -> None:
    """A deferred column loads once per queryset an override read, for that queryset's rows alone."""
    services.seed_data(4)
    rows = list(Category.objects.order_by("pk")[:4])
    assert len(rows) == 4

    def _resolve_nodes(
        _cls: type[DjangoType],
        *,
        info: strawberry.Info[object, object],
        node_ids: Iterable[str],
        required: bool = False,
    ) -> list[Category]:
        del info, required
        ids = list(node_ids)
        found: dict[str, Category] = {}
        for half in (ids[::2], ids[1::2]):
            queryset = Category.objects.filter(pk__in=half).only("id")
            found |= {
                str(saved_pk(row)): row for row in queryset.fetch_mode(FETCH_MODES["FETCH_PEERS"])
            }
        return [found[node_id] for node_id in ids]

    category = make_django_type(
        "CategoryNode",
        Category,
        ("id", "name"),
        namespace_extra={"resolve_nodes": classmethod(_resolve_nodes)},
    )
    schema = _schema_with("categories", _annotated("nodes", category), DjangoNodesField(category))
    with CaptureQueriesContext(connection) as captured:
        payload = _post(
            schema,
            "query ($ids: [ID!]!) { categories(ids: $ids) { name } }",
            variables={"ids": [global_id_for(category, saved_pk(row)) for row in rows]},
        )
    assert payload == {"data": {"categories": [{"name": row.name} for row in rows]}}
    name_sql = [
        entry["sql"]
        for entry in captured.captured_queries
        if '"products_category"."name"' in entry["sql"].split(" FROM ", 1)[0]
    ]
    assert len(name_sql) == 2, name_sql


@pytest.mark.django_db
@pytest.mark.parametrize("field", ["node", "nodes"])
def test_a_stand_in_a_consumer_batch_returns_is_served_as_a_copy(field: str) -> None:
    """An object passing ``isinstance`` for the model is copied like a row, and has no peers."""
    stand_in = ClaimsClass(Category)
    held = dict(vars(stand_in))

    def _resolve_nodes(
        _cls: type[DjangoType],
        *,
        info: strawberry.Info[object, object],
        node_ids: Iterable[str],
        required: bool = False,
    ) -> list[ClaimsClass]:
        del info, required
        return [stand_in for _ in node_ids]

    category = make_django_type(
        "CategoryNode",
        Category,
        ("id", "name"),
        namespace_extra={"resolve_nodes": classmethod(_resolve_nodes)},
    )
    schema = _schema_with(field, _annotated(field, category), _bare(field))
    payload = _post(schema, *_refetch_document(field, global_id_for(category, 1)))
    row = {"__typename": "CategoryNode"}
    assert payload == {"data": {field: row if field == "node" else [row]}}
    assert vars(stand_in) == held


@pytest.mark.django_db(transaction=True)
async def test_an_async_batch_reads_one_type_after_another() -> None:
    """A type's ``resolve_nodes`` is called once the type before it has answered (spec-032).

    Django's async database work shares one connection, so two types are never read at once.
    """
    steps: list[tuple[str, str]] = []

    def _resolve_nodes(
        cls: type[DjangoType],
        *,
        info: strawberry.Info[object, object],
        node_ids: Iterable[str],
        required: bool = False,
    ) -> Awaitable[list[None]]:
        del info, required
        steps.append(("called", cls.__name__))

        async def _answer() -> list[None]:
            await asyncio.sleep(0)
            steps.append(("answered", cls.__name__))
            return [None for _ in node_ids]

        return _answer()

    override: dict[str, object] = {"resolve_nodes": classmethod(_resolve_nodes)}
    category = make_django_type("CatNode", Category, ("id",), namespace_extra=override)
    item = make_django_type("ItemNode", Item, ("id",), namespace_extra=override)
    schema = await sync_to_async(_schema_with)(
        "nodes",
        list[relay.Node | None],
        DjangoNodesField(),
        extra_types=[category, item],
    )
    ids = [global_id_for(category, 1), global_id_for(item, 1), global_id_for(category, 2)]
    payload = await _post_with("async", schema, _ONE_NODES, {"ids": ids})
    assert payload == {"data": {"nodes": [None, None, None]}}
    assert steps == [
        ("called", "CatNode"),
        ("answered", "CatNode"),
        ("called", "ItemNode"),
        ("answered", "ItemNode"),
    ]


@pytest.mark.django_db
def test_sync_refetch_refuses_an_async_consumer_resolve_node() -> None:
    """A sync ``node`` refetch refuses an ``async def`` consumer ``resolve_node``, naming it.

    The sync view cannot await the override, so its coroutine is a server
    misconfiguration reported against the override, never a silent null row.
    """
    services.seed_data(1)

    class CategoryNode(DjangoType):
        class Meta:
            model = Category
            fields = ("id", "name")
            interfaces = (relay.Node,)

        @classmethod
        async def resolve_node(
            cls,
            node_id: str,
            *,
            info: strawberry.Info,
            required: bool = False,
        ) -> None:
            del cls, node_id, info, required

    schema = _schema_with(
        "category",
        CategoryNode | None,
        DjangoNodeField(CategoryNode),
        expose_errors=True,
    )
    row = Category.objects.order_by("pk").first()
    assert row is not None
    payload = _post(
        schema,
        "query ($id: ID!) { category(id: $id) { name } }",
        variables={"id": global_id_for(CategoryNode, saved_pk(row))},
    )
    assert payload["data"] == {"category": None}, payload
    assert len(json_list(payload, "errors")) == 1
    assert json_at(payload, "errors", 0, "path") == ["category"]
    assert json_str(payload, "errors", 0, "message") == (
        "CategoryNode.resolve_node returned a coroutine in a sync Relay refetch context. "
        "DjangoNodeField and DjangoNodesField execute resolve_node(s) synchronously under "
        "schema.execute_sync(); make the consumer override synchronous or run the schema "
        "asynchronously."
    )


@pytest.mark.django_db
def test_sync_batch_refetch_refuses_an_async_consumer_resolve_nodes() -> None:
    """A sync ``nodes`` refetch refuses an ``async def`` consumer ``resolve_nodes``, naming it."""
    services.seed_data(1)

    class CategoryNode(DjangoType):
        class Meta:
            model = Category
            fields = ("id", "name")
            interfaces = (relay.Node,)

        @classmethod
        async def resolve_nodes(
            cls,
            *,
            info: strawberry.Info,
            node_ids: Iterable[str],
            required: bool = False,
        ) -> list[None]:
            del cls, info, required
            return [None for _ in node_ids]

    schema = _schema_with(
        "categories",
        list[CategoryNode | None],
        DjangoNodesField(CategoryNode),
        expose_errors=True,
    )
    row = Category.objects.order_by("pk").first()
    assert row is not None
    payload = _post(
        schema,
        "query ($ids: [ID!]!) { categories(ids: $ids) { name } }",
        variables={"ids": [global_id_for(CategoryNode, saved_pk(row))]},
    )
    assert payload["data"] is None, payload
    assert len(json_list(payload, "errors")) == 1
    assert json_at(payload, "errors", 0, "path") == ["categories"]
    assert json_str(payload, "errors", 0, "message") == (
        "CategoryNode.resolve_nodes returned a coroutine in a sync Relay refetch context. "
        "DjangoNodeField and DjangoNodesField execute resolve_node(s) synchronously under "
        "schema.execute_sync(); make the consumer override synchronous or run the schema "
        "asynchronously."
    )


def _batch_override_type(
    rows: Callable[[list[str]], list[Category | None] | None],
    *,
    flavor: str,
    single: Category | None = None,
    single_flavor: str = "sync",
) -> type[DjangoType]:
    """A ``CategoryNode`` whose ``resolve_nodes`` answers ``rows(node_ids)``, sync or async.

    ``single`` adds a ``resolve_node`` override (``single_flavor``: sync or ``async def``)
    answering that row for every id.
    """
    if flavor == "sync":

        def _resolve_nodes(
            _cls: type[DjangoType],
            *,
            info: strawberry.Info[object, object],
            node_ids: Iterable[str],
            required: bool = False,
        ) -> list[Category | None] | None:
            del info, required
            return rows(list(node_ids))

        namespace: dict[str, object] = {"resolve_nodes": classmethod(_resolve_nodes)}
    else:

        async def _aresolve_nodes(
            _cls: type[DjangoType],
            *,
            info: strawberry.Info[object, object],
            node_ids: Iterable[str],
            required: bool = False,
        ) -> list[Category | None] | None:
            del info, required
            return rows(list(node_ids))

        namespace = {"resolve_nodes": classmethod(_aresolve_nodes)}
    if single is not None and single_flavor == "sync":

        def _resolve_node(
            _cls: type[DjangoType],
            node_id: str,
            *,
            info: strawberry.Info[object, object],
            required: bool = False,
        ) -> Category | None:
            del node_id, info, required
            return single

        namespace["resolve_node"] = classmethod(_resolve_node)
    elif single is not None:

        async def _aresolve_node(
            _cls: type[DjangoType],
            node_id: str,
            *,
            info: strawberry.Info[object, object],
            required: bool = False,
        ) -> Category | None:
            del node_id, info, required
            return single

        namespace["resolve_node"] = classmethod(_aresolve_node)
    return make_django_type("CategoryNode", Category, ("id", "name"), namespace_extra=namespace)


async def _post_with(
    executor: str,
    schema: strawberry.Schema,
    query: str,
    variables: Mapping[str, object],
) -> JSONObject:
    if executor == "sync":
        return await sync_to_async(_post)(schema, query, variables=variables)
    return await _post_async(schema, query, variables=variables)


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize(
    ("flavor", "executor"),
    [("sync", "sync"), ("sync", "async"), ("async", "async")],
)
@pytest.mark.parametrize("batch", [False, True], ids=["node", "nodes"])
async def test_a_refetch_names_a_consumer_batch_that_returns_nothing(
    *,
    batch: bool,
    flavor: str,
    executor: str,
) -> None:
    """A ``resolve_nodes`` override with no ``return`` is named at ``node`` and ``nodes`` alike."""
    await sync_to_async(services.seed_data)(1)
    row = await Category.objects.order_by("pk").afirst()
    assert row is not None
    node_type = _batch_override_type(lambda _ids: None, flavor=flavor)
    schema = await sync_to_async(_schema_with)(
        "refetched",
        list[node_type | None] if batch else node_type | None,
        DjangoNodesField(node_type) if batch else DjangoNodeField(node_type),
        expose_errors=True,
    )
    argument = "ids: [$id]" if batch else "id: $id"
    payload = await _post_with(
        executor,
        schema,
        f"query ($id: ID!) {{ refetched({argument}) {{ name }} }}",
        {"id": global_id_for(node_type, saved_pk(row))},
    )
    assert payload["data"] == (None if batch else {"refetched": None}), payload
    assert len(json_list(payload, "errors")) == 1
    assert json_at(payload, "errors", 0, "path") == ["refetched"]
    assert json_str(payload, "errors", 0, "message") == (
        "CategoryNode.resolve_nodes returned a non-iterable NoneType; "
        "a resolve_nodes override must return a list input-ordered and 1:1 with node_ids "
        "(None for missing) - the _resolve_nodes_default / _order_nodes shape."
    )


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize(
    ("flavor", "executor"),
    [("sync", "sync"), ("sync", "async"), ("async", "async")],
)
@pytest.mark.parametrize("returned", [0, 2])
async def test_node_refetch_names_a_wrong_length_consumer_batch(
    flavor: str,
    executor: str,
    returned: int,
) -> None:
    """``node`` reads one id through ``resolve_nodes`` and names a return not 1:1 with it.

    The override never queries, so the sync flavor runs under the async view too.
    """
    await sync_to_async(services.seed_data)(1)
    row = await Category.objects.order_by("pk").afirst()
    assert row is not None
    node_type = _batch_override_type(lambda _ids: [None for _ in range(returned)], flavor=flavor)
    schema = await sync_to_async(_schema_with)(
        "category",
        node_type | None,
        DjangoNodeField(node_type),
        expose_errors=True,
    )
    payload = await _post_with(
        executor,
        schema,
        "query ($id: ID!) { category(id: $id) { name } }",
        {"id": global_id_for(node_type, saved_pk(row))},
    )
    assert payload["data"] == {"category": None}, payload
    assert len(json_list(payload, "errors")) == 1
    assert json_at(payload, "errors", 0, "path") == ["category"]
    assert json_str(payload, "errors", 0, "message") == (
        f"CategoryNode.resolve_nodes returned {returned} row(s) for 1 requested id(s); "
        "a resolve_nodes override must return a list input-ordered and 1:1 with node_ids "
        "(None for missing) - the _resolve_nodes_default / _order_nodes shape."
    )


@pytest.mark.django_db
def test_sync_node_refetch_refuses_an_async_consumer_resolve_nodes_and_closes_it() -> None:
    """A sync ``node`` refetch over an ``async def`` ``resolve_nodes`` names that method.

    The refused coroutine is closed, so no never-awaited warning follows the request.
    """
    services.seed_data(1)
    row = Category.objects.order_by("pk").first()
    assert row is not None
    node_type = _batch_override_type(lambda ids: [None for _ in ids], flavor="async")
    schema = _schema_with(
        "category",
        node_type | None,
        DjangoNodeField(node_type),
        expose_errors=True,
    )
    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")
        payload = _post(
            schema,
            "query ($id: ID!) { category(id: $id) { name } }",
            variables={"id": global_id_for(node_type, saved_pk(row))},
        )
        gc.collect()
    assert [str(entry.message) for entry in caught if "never awaited" in str(entry.message)] == []
    assert payload["data"] == {"category": None}, payload
    assert len(json_list(payload, "errors")) == 1
    assert json_at(payload, "errors", 0, "path") == ["category"]
    assert json_str(payload, "errors", 0, "message") == (
        "CategoryNode.resolve_nodes returned a coroutine in a sync Relay refetch context. "
        "DjangoNodeField and DjangoNodesField execute resolve_node(s) synchronously under "
        "schema.execute_sync(); make the consumer override synchronous or run the schema "
        "asynchronously."
    )


async def _refetch_through_a_contract_keeping_batch(
    flavor: str,
    executor: str,
    shown: Category,
    row: Category,
) -> JSONObject:
    """Refetch ``row`` through ``category(id:)`` on a type whose batch override shows ``shown`` only."""
    visible = {str(saved_pk(shown)): shown}
    node_type = _batch_override_type(
        lambda ids: [visible.get(node_id) for node_id in ids],
        flavor=flavor,
    )
    schema = await sync_to_async(_schema_with)(
        "category",
        node_type | None,
        DjangoNodeField(node_type),
    )
    return await _post_with(
        executor,
        schema,
        "query ($id: ID!) { category(id: $id) { __typename name } }",
        {"id": global_id_for(node_type, saved_pk(row))},
    )


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize(
    ("flavor", "executor"),
    [("sync", "sync"), ("async", "async")],
)
async def test_node_refetch_serves_a_contract_keeping_consumer_batch(
    flavor: str,
    executor: str,
) -> None:
    """An override returning one row per id answers ``node`` with that row, both executors."""
    await sync_to_async(services.seed_data)(2)
    shown, _withheld = [row async for row in Category.objects.order_by("pk")[:2]]

    payload = await _refetch_through_a_contract_keeping_batch(flavor, executor, shown, shown)

    assert payload == {"data": {"category": {"__typename": "CategoryNode", "name": shown.name}}}


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize(
    ("flavor", "executor"),
    [("sync", "sync"), ("async", "async")],
)
async def test_node_refetch_answers_null_where_a_contract_keeping_consumer_batch_returns_none(
    flavor: str,
    executor: str,
) -> None:
    """An override returning ``None`` for an id answers ``node`` with ``null``, both executors."""
    await sync_to_async(services.seed_data)(2)
    shown, withheld = [row async for row in Category.objects.order_by("pk")[:2]]

    payload = await _refetch_through_a_contract_keeping_batch(flavor, executor, shown, withheld)

    assert payload == {"data": {"category": None}}


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize(
    ("single_flavor", "executor"),
    [("sync", "sync"), ("sync", "async"), ("async", "async")],
)
async def test_node_refetch_calls_a_consumer_resolve_node_over_its_resolve_nodes(
    single_flavor: str,
    executor: str,
) -> None:
    """A type overriding ``resolve_node`` is answered by it; ``nodes`` still checks the batch."""
    await sync_to_async(services.seed_data)(1)
    row = await Category.objects.order_by("pk").afirst()
    assert row is not None
    node_type = _batch_override_type(
        lambda _ids: [],
        flavor="sync",
        single=row,
        single_flavor=single_flavor,
    )

    @strawberry.type
    class Query:
        node: relay.Node | None = DjangoNodeField()
        nodes: list[relay.Node | None] = DjangoNodesField()

    await sync_to_async(finalize_django_types)()
    schema = DjangoSchema(
        query=Query,
        config=strawberry_config(),
        types=[node_type],
        error_policy=ErrorPolicy(enabled=False),
    )
    variables = {"id": global_id_for(node_type, saved_pk(row))}
    single = await _post_with(
        executor,
        schema,
        "query ($id: ID!) { node(id: $id) { ... on CategoryNode { name } } }",
        variables,
    )
    assert single == {"data": {"node": {"name": row.name}}}
    batch = await _post_with(
        executor,
        schema,
        "query ($id: ID!) { nodes(ids: [$id]) { ... on CategoryNode { name } } }",
        variables,
    )
    assert batch["data"] is None, batch
    assert len(json_list(batch, "errors")) == 1
    assert json_at(batch, "errors", 0, "path") == ["nodes"]
    assert json_str(batch, "errors", 0, "message").startswith(
        "CategoryNode.resolve_nodes returned 0 row(s) for 1 requested id(s);",
    )


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("executor", ["sync", "async"])
@pytest.mark.parametrize("batch", [False, True], ids=["node", "nodes"])
async def test_an_error_a_consumer_generator_raises_is_answered_as_its_own(
    *,
    batch: bool,
    executor: str,
) -> None:
    """A ``TypeError`` raised after a generator's first row is not named a non-iterable return."""
    await sync_to_async(services.seed_data)(1)
    row = await Category.objects.order_by("pk").afirst()
    assert row is not None

    def _resolve_nodes(
        _cls: type[DjangoType],
        *,
        info: strawberry.Info[object, object],
        node_ids: Iterable[str],
        required: bool = False,
    ) -> Iterator[Category]:
        del info, node_ids, required
        yield row
        raise TypeError("the generator's own")

    node_type = make_django_type(
        "CategoryNode",
        Category,
        ("id", "name"),
        namespace_extra={"resolve_nodes": classmethod(_resolve_nodes)},
    )
    field = "nodes" if batch else "node"
    schema = await sync_to_async(_schema_with)(
        field,
        _annotated(field, node_type),
        _bare(field),
        expose_errors=True,
    )
    document, variables = _refetch_document(field, global_id_for(node_type, saved_pk(row)))
    payload = await _post_with(executor, schema, document, variables)
    assert [
        (json_at(error, "path"), json_at(error, "message"))
        for error in json_list(payload, "errors")
    ] == [([field], "the generator's own")], payload


@pytest.mark.django_db
@pytest.mark.parametrize("field", ["node", "nodes"])
def test_a_consumer_batch_is_not_called_for_a_key_its_column_cannot_hold(field: str) -> None:
    """An uncoercible key alone is ``null`` without a ``resolve_nodes`` call, not even of no ids."""
    calls: list[list[str]] = []

    def _record(node_ids: list[str]) -> list[Category | None]:
        calls.append(node_ids)
        return [None for _ in node_ids]

    node_type = _batch_override_type(_record, flavor="sync")
    schema = _schema_with(field, _annotated(field, node_type), _bare(field))
    uncoercible = str(relay.GlobalID("products.category", "abc"))
    payload = _post(schema, *_refetch_document(field, uncoercible))
    assert payload == {"data": {field: None if field == "node" else [None]}}
    assert calls == []


@pytest.mark.django_db
def test_sync_refetch_reports_an_async_get_queryset_as_misuse_not_an_invalid_id() -> None:
    """An ``async def`` ``get_queryset`` under a sync refetch is a server error, not a client id error.

    ``SyncMisuseError`` is a ``ConfigurationError``, so a blanket catch-convert around the
    resolver body would mislabel this misconfiguration ``GLOBALID_INVALID``; the decode
    boundary keeps every dispatch out of the id-error conversion (spec-032 Decision 5).
    """
    services.seed_data(1)

    async def _async_get_queryset(
        _cls: type[DjangoType],
        queryset: QuerySet[Category],
        _info: object,
        **_kwargs: object,
    ) -> QuerySet[Category]:
        return queryset

    category_node = make_django_type(
        "CategoryNode",
        Category,
        ("id", "name"),
        namespace_extra={"get_queryset": classmethod(_async_get_queryset)},
    )
    schema = _schema_with(
        "category",
        category_node | None,
        DjangoNodeField(category_node),
        expose_errors=True,
    )
    row = Category.objects.order_by("pk").first()
    assert row is not None
    payload = _post(
        schema,
        "query ($id: ID!) { category(id: $id) { name } }",
        variables={"id": global_id_for(category_node, saved_pk(row))},
    )
    assert payload["data"] == {"category": None}, payload
    assert len(json_list(payload, "errors")) == 1
    error = json_object(payload, "errors", 0)
    assert json_at(error, "path") == ["category"]
    assert json_str(error, "message") == (
        "CategoryNode.get_queryset returned a coroutine in a sync resolver context. The Relay "
        "node defaults only await async get_queryset hooks on the async branch; either invoke "
        "the Relay node default from an async resolver, or redefine get_queryset as a sync method."
    )
    assert error.get("extensions") is None, error


def _unpublished_refusal(slot: str, field: str, column: int) -> JSONObject:
    """One ``GLOBALID_INVALID`` entry refusing an id whose slot names no type the schema publishes."""
    message = (
        f"Invalid GlobalID: model label {slot!r} decodes to no Relay-Node DjangoType "
        "published in this schema"
        if "." in slot
        else f"Invalid GlobalID: No Relay-Node DjangoType is published as GraphQL type "
        f"{slot!r} in this schema"
    )
    return {
        "message": message,
        "locations": [{"line": 1, "column": column}],
        "path": [field],
        "extensions": {"code": "GLOBALID_INVALID"},
    }


_TWO_NODES = "query ($id: ID!, $bad: ID!) { node(id: $id) { __typename } bad: node(id: $bad) { __typename } }"
_ONE_NODES = "query ($ids: [ID!]!) { nodes(ids: $ids) { __typename } }"


def _two_schemas_over_one_registry(
    row: Category,
    calls: list[str | list[str]],
) -> tuple[DjangoSchema, DjangoSchema]:
    """Schema A publishes ``ShownNode``; schema B publishes ``OtherNode``, whose resolvers record calls.

    Both types are registered and finalized in one registry, so A's decode resolves
    B's type-name id to ``OtherNode``, a type A publishes nowhere.
    """
    shown = _category_type("ShownNode", primary=True, globalid_strategy="type")

    def _resolve_node(
        _cls: type[DjangoType],
        node_id: str,
        *,
        info: strawberry.Info[object, object],
        required: bool = False,
    ) -> Category:
        del info, required
        calls.append(node_id)
        return row

    def _resolve_nodes(
        _cls: type[DjangoType],
        *,
        info: strawberry.Info[object, object],
        node_ids: Iterable[str],
        required: bool = False,
    ) -> list[Category]:
        del info, required
        ids = list(node_ids)
        calls.append(ids)
        return [row for _ in ids]

    other = make_django_type(
        "OtherNode",
        Category,
        ("id", "name"),
        meta_extra={"globalid_strategy": "type"},
        namespace_extra={
            "resolve_node": classmethod(_resolve_node),
            "resolve_nodes": classmethod(_resolve_nodes),
        },
    )

    def _query(emitted: type[DjangoType]) -> type[object]:
        @strawberry.type
        class Query:
            node: relay.Node | None = DjangoNodeField()
            nodes: list[relay.Node | None] = DjangoNodesField()
            emitted_row: Category = strawberry.field(graphql_type=emitted, resolver=lambda: row)

        return Query

    finalize_django_types()
    return (
        DjangoSchema(query=_query(shown), config=strawberry_config(), types=[shown]),
        DjangoSchema(query=_query(other), config=strawberry_config(), types=[other]),
    )


def _post_for(executor: str) -> Callable[..., Awaitable[JSONObject]]:
    """The awaitable ``_post`` for ``executor``: the async view, or the sync view in a thread."""
    return _post_async if executor == "async" else sync_to_async(_post)


async def _emitted_row_id(executor: str, schema: DjangoSchema) -> str:
    """The id ``schema``'s ``emittedRow`` emits."""
    emitted = await _post_for(executor)(schema, "{ emittedRow { id } }")
    return json_str(emitted, "data", "emittedRow", "id")


async def _assert_schema_b_serves_its_own_id(
    executor: str,
    schema_b: DjangoSchema,
    other_id: str,
    row: Category,
    calls: list[str | list[str]],
) -> None:
    """Schema B serves its id through the recording ``resolve_nodes``, so the record can fill."""
    served = await _post_for(executor)(schema_b, _ONE_NODES, variables={"ids": [other_id]})
    assert served == {"data": {"nodes": [{"__typename": "OtherNode"}]}}, served
    assert calls == [[str(saved_pk(row))]]


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("executor", ["sync", "async"])
async def test_an_id_another_schema_emitted_is_refused_before_any_resolver_runs(
    executor: str,
) -> None:
    """Schema B's id posted to schema A's ``node`` is ``GLOBALID_INVALID``; no resolver runs.

    ``node`` refuses the id and its uncoercible spelling alike. B itself serves the id
    through the recording overrides, so an empty record on A means A never dispatched.
    """
    await sync_to_async(services.seed_data)(1)
    row = await Category.objects.order_by("pk").afirst()
    assert row is not None
    calls: list[str | list[str]] = []
    schema_a, schema_b = _two_schemas_over_one_registry(row, calls)
    other_id = await _emitted_row_id(executor, schema_b)
    assert relay.GlobalID.from_id(other_id).type_name == "OtherNode"

    payload = await _post_for(executor)(
        schema_a,
        _TWO_NODES,
        variables={"id": other_id, "bad": str(relay.GlobalID("OtherNode", "abc"))},
    )

    assert payload == {
        "data": {"node": None, "bad": None},
        "errors": [
            _unpublished_refusal("OtherNode", "node", 31),
            _unpublished_refusal("OtherNode", "bad", 60),
        ],
    }, payload
    assert calls == []
    await _assert_schema_b_serves_its_own_id(executor, schema_b, other_id, row, calls)


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("executor", ["sync", "async"])
async def test_a_batch_holding_an_id_another_schema_emitted_is_refused_before_any_resolver_runs(
    executor: str,
) -> None:
    """Schema A's ``nodes`` refuses a batch holding B's id beside A's own as a whole field.

    The refusal is ``GLOBALID_INVALID`` and no ``OtherNode`` resolver runs; B itself serves
    the id through the recording overrides, so an empty record on A means A never dispatched.
    """
    await sync_to_async(services.seed_data)(1)
    row = await Category.objects.order_by("pk").afirst()
    assert row is not None
    calls: list[str | list[str]] = []
    schema_a, schema_b = _two_schemas_over_one_registry(row, calls)
    other_id = await _emitted_row_id(executor, schema_b)
    assert relay.GlobalID.from_id(other_id).type_name == "OtherNode"
    shown_id = await _emitted_row_id(executor, schema_a)

    payload = await _post_for(executor)(
        schema_a,
        _ONE_NODES,
        variables={"ids": [shown_id, other_id]},
    )

    assert payload == {
        "data": None,
        "errors": [_unpublished_refusal("OtherNode", "nodes", 24)],
    }, payload
    assert calls == []
    await _assert_schema_b_serves_its_own_id(executor, schema_b, other_id, row, calls)


@pytest.mark.django_db
@pytest.mark.parametrize("field", ["node", "nodes"])
def test_a_model_label_id_decoding_to_an_unpublished_primary_is_refused(field: str) -> None:
    """A model-label id resolves to the model's primary type, refused when the schema omits it.

    The published ``SecondaryNode`` shares the primary's model-label spelling, so its own
    emitted id, and an uncoercible id under the same label, decode to the unpublished
    ``PrimaryNode`` and name no type ``node`` can return; the label route never picks a
    published secondary.
    """
    services.seed_data(1)
    row = Category.objects.order_by("pk").first()
    assert row is not None
    primary = _category_type("PrimaryNode", primary=True)
    secondary = _category_type("SecondaryNode")

    @strawberry.type
    class Query:
        node: relay.Node | None = DjangoNodeField()
        nodes: list[relay.Node | None] = DjangoNodesField()
        emitted_row: Category = strawberry.field(graphql_type=secondary, resolver=lambda: row)

    finalize_django_types()
    assert registry.get(Category) is primary
    schema = DjangoSchema(query=Query, config=strawberry_config(), types=[secondary])
    gid = json_str(_post(schema, "{ emittedRow { id } }"), "data", "emittedRow", "id")
    assert relay.GlobalID.from_id(gid).type_name == "products.category"
    if field == "node":
        uncoercible = str(relay.GlobalID("products.category", "abc"))
        payload = _post(schema, _TWO_NODES, variables={"id": gid, "bad": uncoercible})
        expected: JSONObject = {
            "data": {"node": None, "bad": None},
            "errors": [
                _unpublished_refusal("products.category", "node", 31),
                _unpublished_refusal("products.category", "bad", 60),
            ],
        }
    else:
        payload = _post(schema, _ONE_NODES, variables={"ids": [gid]})
        expected = {
            "data": None,
            "errors": [_unpublished_refusal("products.category", "nodes", 24)],
        }
    assert payload == expected, payload


@pytest.mark.django_db
def test_a_malformed_id_in_a_batch_is_reported_before_an_unpublished_one() -> None:
    """Every id decodes before any published-type check, so the malformed one answers."""
    services.seed_data(1)
    row = Category.objects.order_by("pk").first()
    assert row is not None
    calls: list[str | list[str]] = []
    schema_a, schema_b = _two_schemas_over_one_registry(row, calls)
    other_id = json_str(_post(schema_b, "{ emittedRow { id } }"), "data", "emittedRow", "id")
    payload = _post(schema_a, _ONE_NODES, variables={"ids": [other_id, "!!!"]})
    assert payload == {
        "data": None,
        "errors": [
            {
                "message": (
                    "Invalid GlobalID: decode_global_id: '!!!' is not a valid GlobalID "
                    "(malformed base64 or not a 'type_name:node_id' shape)."
                ),
                "locations": [{"line": 1, "column": 24}],
                "path": ["nodes"],
                "extensions": {"code": "GLOBALID_INVALID"},
            },
        ],
    }, payload
    assert calls == []


@pytest.mark.django_db
@pytest.mark.parametrize("field", ["node", "nodes"])
def test_typed_refetch_reports_an_unpublished_types_id_as_a_mismatch(field: str) -> None:
    """The typed form checks its target before publication, so the id reads as a mismatch.

    ``OtherNode`` is registered but published by no root of this schema; its id is not
    the typed field's target, so the wrong-node-type text names it by its own spelling.
    """
    services.seed_data(1)
    row = Category.objects.order_by("pk").first()
    assert row is not None
    shown = _category_type("ShownNode", primary=True, globalid_strategy="type")
    other = _category_type("OtherNode", globalid_strategy="type")
    if field == "node":
        schema = _schema_with("shown", shown | None, DjangoNodeField(shown))
        document = "query ($id: ID!) { shown(id: $id) { name } }"
        variables: dict[str, object] = {"id": global_id_for(other, saved_pk(row))}
        data: object = {"shown": None}
        column = 20
    else:
        schema = _schema_with("shown", list[shown | None], DjangoNodesField(shown))
        document = "query ($ids: [ID!]!) { shown(ids: $ids) { name } }"
        variables = {"ids": [global_id_for(other, saved_pk(row))]}
        data = None
        column = 24
    payload = _post(schema, document, variables=variables)
    assert payload == {
        "data": data,
        "errors": [
            {
                "message": "Wrong node type: expected a ShownNode id, received a OtherNode id.",
                "locations": [{"line": 1, "column": column}],
                "path": ["shown"],
            },
        ],
    }, payload


@pytest.mark.django_db
@pytest.mark.parametrize("field", ["node", "nodes"])
def test_a_typed_mismatch_quotes_an_unpublished_types_model_label(field: str) -> None:
    """A model-label id of an unpublished type is named by the label the client sent.

    The label decodes to ``UnpublishedItemNode``, which no root publishes, so the
    wrong-node-type text does not tell the client that name.
    """
    services.seed_data(1)
    shown = _category_type("ShownNode")
    unpublished = make_django_type("UnpublishedItemNode", Item, ("id", "name"))
    assert registry.get(Item) is unpublished
    target_field = DjangoNodeField(shown) if field == "node" else DjangoNodesField(shown)
    schema = _schema_with("shown", _annotated(field, shown), target_field)
    label_id = relay.to_base64("products.item", saved_pk(Item.objects.earliest("pk")))
    if field == "node":
        document = "query ($id: ID!) { shown(id: $id) { name } }"
        variables: dict[str, object] = {"id": label_id}
    else:
        document = "query ($ids: [ID!]!) { shown(ids: $ids) { name } }"
        variables = {"ids": [label_id]}
    payload = _post(schema, document, variables=variables)
    assert [json_at(error, "message") for error in json_list(payload, "errors")] == [
        "Wrong node type: expected a ShownNode id, received a products.item id.",
    ], payload


_ROUTED_READS: list[str] = []


class _RecordingRouter:
    """A ``DATABASE_ROUTERS`` entry recording each model it is asked to route a read for."""

    def db_for_read(self, model: type[Model], **_hints: object) -> None:
        _ROUTED_READS.append(model._meta.label)


def _id_attr_recording_schema(
    calls: list[str],
) -> tuple[DjangoSchema, type[DjangoType], type[DjangoType]]:
    """``nodes`` publishing ``ShownNode`` but not ``OtherNode``; both record ``resolve_id_attr``."""

    def _resolve_id_attr(cls: type[DjangoType]) -> str:
        calls.append(cls.__name__)
        return "pk"

    namespace = {"resolve_id_attr": classmethod(_resolve_id_attr)}
    shown = make_django_type(
        "ShownNode",
        Category,
        ("id", "name"),
        meta_extra={"primary": True, "globalid_strategy": "type"},
        namespace_extra=namespace,
    )
    other = make_django_type(
        "OtherNode",
        Category,
        ("id", "name"),
        meta_extra={"globalid_strategy": "type"},
        namespace_extra=namespace,
    )
    schema = _schema_with(
        "nodes",
        list[relay.Node | None],
        DjangoNodesField(),
        extra_types=[shown],
    )
    return schema, shown, other


@pytest.mark.django_db
@pytest.mark.parametrize("order", ["published-first", "unpublished-first"])
def test_nodes_refuses_an_unpublished_id_before_reading_any_id_slot(order: str) -> None:
    """The refusal precedes the batch's id-slot coercion, so no consumer ``resolve_id_attr`` runs.

    Either position of the unpublished id refuses the whole field with neither type's
    ``resolve_id_attr`` called; a served batch of the published id alone does call it.
    """
    services.seed_data(1)
    row = Category.objects.order_by("pk").first()
    assert row is not None
    calls: list[str] = []
    schema, shown, other = _id_attr_recording_schema(calls)
    ids = [global_id_for(shown, saved_pk(row)), global_id_for(other, saved_pk(row))]
    if order == "unpublished-first":
        ids.reverse()
    calls.clear()
    payload = _post(schema, _ONE_NODES, variables={"ids": ids})
    assert payload == {"data": None, "errors": [_unpublished_refusal("OtherNode", "nodes", 24)]}
    assert calls == []
    served = _post(schema, _ONE_NODES, variables={"ids": [global_id_for(shown, saved_pk(row))]})
    assert served == {"data": {"nodes": [{"__typename": "ShownNode"}]}}, served
    assert "ShownNode" in calls
    assert "OtherNode" not in calls


@pytest.mark.django_db
def test_nodes_refuses_an_unpublished_id_before_routing_any_read() -> None:
    """The refusal precedes the batch's read-alias lookup, so no ``DATABASE_ROUTERS`` call runs.

    A served batch of the published id routes its ``Category`` read through the same router.
    """
    services.seed_data(1)
    row = Category.objects.order_by("pk").first()
    assert row is not None
    schema, shown, other = _id_attr_recording_schema([])
    ids = [global_id_for(shown, saved_pk(row)), global_id_for(other, saved_pk(row))]
    _ROUTED_READS.clear()
    with override_settings(DATABASE_ROUTERS=[f"{__name__}.{_RecordingRouter.__qualname__}"]):
        payload = _post(schema, _ONE_NODES, variables={"ids": ids})
        refused_reads = list(_ROUTED_READS)
        served = _post(schema, _ONE_NODES, variables={"ids": ids[:1]})
    assert payload == {"data": None, "errors": [_unpublished_refusal("OtherNode", "nodes", 24)]}
    assert refused_reads == []
    assert served == {"data": {"nodes": [{"__typename": "ShownNode"}]}}, served
    assert "products.Category" in _ROUTED_READS


def _unreturnable_refusal(slot: str, field: str, column: int) -> JSONObject:
    """One ``GLOBALID_INVALID`` entry refusing an id whose type the field's annotation cannot hold."""
    message = (
        f"Invalid GlobalID: model label {slot!r} decodes to a Relay-Node DjangoType this "
        "field does not return"
        if "." in slot
        else f"Invalid GlobalID: GraphQL type {slot!r} is not a type this field returns"
    )
    return {
        "message": message,
        "locations": [{"line": 1, "column": column}],
        "path": [field],
        "extensions": {"code": "GLOBALID_INVALID"},
    }


_ONE_NODE = "query ($id: ID!) { node(id: $id) { __typename } }"


def _hiding_type(
    name: str,
    model: type[Model],
    calls: list[str],
    *,
    interfaces: tuple[type, ...] = (relay.Node,),
    **meta_extra: object,
) -> type[DjangoType]:
    """A primary Relay type whose ``get_queryset`` records its name and hides private rows."""

    def _get_queryset(
        _cls: type[DjangoType],
        queryset: QuerySet[Model],
        _info: object,
        **_kwargs: object,
    ) -> QuerySet[Model]:
        calls.append(name)
        return queryset.filter(is_private=False)

    return make_django_type(
        name,
        model,
        ("id", "name"),
        meta_extra={"interfaces": interfaces, "primary": True, **meta_extra},
        namespace_extra={"get_queryset": classmethod(_get_queryset)},
    )


def _row_ids(type_cls: type[DjangoType], model: type[Model]) -> dict[str, str]:
    """Ids of a visible (public), a hidden (private) and a missing ``model`` row of ``type_cls``."""
    rows = model._default_manager.order_by("pk")
    visible = rows.filter(is_private=False).first()
    hidden = rows.filter(is_private=True).first()
    last = rows.last()
    assert visible is not None
    assert hidden is not None
    assert last is not None
    return {
        "visible": global_id_for(type_cls, saved_pk(visible)),
        "hidden": global_id_for(type_cls, saved_pk(hidden)),
        "missing": global_id_for(type_cls, saved_pk(last) + 1000),
    }


#: The tables a refetch over the products node types can read.
_REFETCH_TABLES = (Category._meta.db_table, Item._meta.db_table, Property._meta.db_table)


def _one_statement_on(model: type[Model]) -> dict[str, int]:
    """One statement on ``model``'s table, none on another refetchable table."""
    return dict.fromkeys(_REFETCH_TABLES, 0) | {model._meta.db_table: 1}


def _counted_post(
    schema: strawberry.Schema,
    query: str,
    variables: Mapping[str, object],
) -> tuple[JSONObject, list[str]]:
    """``_post`` plus the statements the request ran."""
    with CaptureQueriesContext(connection) as captured:
        payload = _post(schema, query, variables=variables)
    return payload, captured_sql(captured)


async def _refetch(
    executor: str,
    schema: strawberry.Schema,
    field: str,
    gid: str,
) -> tuple[JSONObject, list[str] | None]:
    """Refetch ``gid`` through ``node`` or a one-id ``nodes``; statements are captured sync only."""
    document, variables = (
        (_ONE_NODE, {"id": gid}) if field == "node" else (_ONE_NODES, {"ids": [gid]})
    )
    if executor == "async":
        return await _post_async(schema, document, variables=variables), None
    return await sync_to_async(_counted_post)(schema, document, variables)


async def _assert_refused_and_held(
    executor: str,
    schema: strawberry.Schema,
    field: str,
    *,
    refused: tuple[type[DjangoType], type[Model]],
    held: tuple[type[DjangoType], type[Model]],
    calls: list[str],
) -> None:
    """Every row of ``refused`` is refused before any statement or hook; ``held``'s visible row answers."""
    refused_type, refused_model = refused
    slot = relay.GlobalID.from_id(global_id_for(refused_type, 1)).type_name
    refused_data: object = {"node": None} if field == "node" else None
    refused_ids = await sync_to_async(_row_ids)(refused_type, refused_model)
    answers = {
        row: await _refetch(executor, schema, field, gid) for row, gid in refused_ids.items()
    }
    expected = _unreturnable_refusal(slot, field, 20 if field == "node" else 24)
    # Every row (visible, hidden, missing) is refused alike, each before any statement.
    assert {row: payload for row, (payload, _statements) in answers.items()} == {
        row: {"data": refused_data, "errors": [expected]} for row in refused_ids
    }, answers
    # The sync route's statements name no table; the async route's are not captured.
    assert {
        row: statements if statements is None else tables_named(statements, *app_tables())
        for row, (_payload, statements) in answers.items()
    } == {row: None if executor == "async" else [] for row in refused_ids}, answers
    assert calls == []
    held_type, held_model = held
    held_ids = await sync_to_async(_row_ids)(held_type, held_model)
    payload, statements = await _refetch(executor, schema, field, held_ids["visible"])
    answer: JSONObject = {"__typename": held_type.__name__}
    assert payload == {"data": {"node": answer} if field == "node" else {"nodes": [answer]}}
    assert statements is None or table_reads(statements, *_REFETCH_TABLES) == _one_statement_on(
        held_model,
    ), statements
    assert calls == [held_type.__name__]


def _annotated(field: str, held: type | UnionType) -> object:
    """The ``node`` annotation ``held | None``, or the ``nodes`` one ``list[held | None]``."""
    optional = held | None
    return optional if field == "node" else list[optional]


def _bare(field: str) -> object:
    """A bare ``DjangoNodeField()`` or ``DjangoNodesField()``."""
    return DjangoNodeField() if field == "node" else DjangoNodesField()


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("field", ["node", "nodes"])
@pytest.mark.parametrize("executor", ["sync", "async"])
async def test_bare_node_annotated_with_a_union_refuses_a_type_outside_it(
    executor: str,
    field: str,
) -> None:
    """A bare field annotated ``CatNode | PropertyNode`` refuses a published ``ItemNode`` id.

    ``types=`` publishes ``ItemNode``, yet its visible, hidden and missing rows are
    ``GLOBALID_INVALID`` with no statement and no ``ItemNode.get_queryset`` call; a union
    member's visible row answers through its own hook.
    """
    await sync_to_async(services.seed_data)(1)
    calls: list[str] = []
    cat = _hiding_type("CatNode", Category, calls)
    prop = _hiding_type("PropertyNode", Property, calls)
    item = _hiding_type("ItemNode", Item, calls)
    schema = _schema_with(
        field,
        _annotated(field, cat | prop),
        _bare(field),
        extra_types=[item],
    )
    await _assert_refused_and_held(
        executor,
        schema,
        field,
        refused=(item, Item),
        held=(cat, Category),
        calls=calls,
    )


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("field", ["node", "nodes"])
@pytest.mark.parametrize("executor", ["sync", "async"])
async def test_bare_node_annotated_with_a_narrower_interface_refuses_a_type_outside_it(
    executor: str,
    field: str,
) -> None:
    """A bare field annotated ``Named`` refuses the id of a published type not implementing it.

    ``CatNode`` implements ``relay.Node`` and ``Named``; ``ItemNode`` only ``relay.Node``.
    """
    await sync_to_async(services.seed_data)(1)
    calls: list[str] = []
    cat = _hiding_type("CatNode", Category, calls, interfaces=(relay.Node, Named))
    item = _hiding_type("ItemNode", Item, calls)
    schema = _schema_with(field, _annotated(field, Named), _bare(field), extra_types=[cat, item])
    await _assert_refused_and_held(
        executor,
        schema,
        field,
        refused=(item, Item),
        held=(cat, Category),
        calls=calls,
    )


def _refetch_document(field: str, gid: str) -> tuple[str, dict[str, object]]:
    """The one-id ``node`` or ``nodes`` document and its variables."""
    return (_ONE_NODE, {"id": gid}) if field == "node" else (_ONE_NODES, {"ids": [gid]})


@pytest.mark.django_db
@pytest.mark.parametrize("field", ["node", "nodes"])
def test_node_annotated_with_one_type_refuses_another_published_types_id(field: str) -> None:
    """A bare field annotated ``CatNode`` refuses an ``ItemNode`` model-label id, every row.

    Its hidden ``CatNode`` row is null, read in one category statement.
    """
    services.seed_data(1)
    calls: list[str] = []
    cat = _hiding_type("CatNode", Category, calls)
    item = _hiding_type("ItemNode", Item, calls)
    one_type = _schema_with(field, _annotated(field, cat), _bare(field), extra_types=[item])
    async_to_sync(_assert_refused_and_held)(
        "sync",
        one_type,
        field,
        refused=(item, Item),
        held=(cat, Category),
        calls=calls,
    )
    cat_ids = _row_ids(cat, Category)
    hidden, statements = _counted_post(one_type, *_refetch_document(field, cat_ids["hidden"]))
    assert hidden == {"data": {"node": None} if field == "node" else {"nodes": [None]}}, hidden
    assert table_reads(statements, *_REFETCH_TABLES) == _one_statement_on(Category), statements


@pytest.mark.django_db
@pytest.mark.parametrize("annotation", ["CatNode", "relay.Node"])
@pytest.mark.parametrize("field", ["node", "nodes"])
def test_an_annotated_field_refetches_its_types_id_as_the_relay_node_field_does(
    field: str,
    annotation: str,
) -> None:
    """A ``CatNode`` id refetches in one category statement, annotated ``CatNode`` or ``relay.Node``."""
    services.seed_data(1)
    calls: list[str] = []
    cat = _hiding_type("CatNode", Category, calls)
    item = _hiding_type("ItemNode", Item, calls)
    annotations = {"CatNode": (cat, [item]), "relay.Node": (relay.Node, [cat, item])}
    held, extra_types = annotations[annotation]
    schema = _schema_with(field, _annotated(field, held), _bare(field), extra_types=extra_types)
    visible = _row_ids(cat, Category)["visible"]
    payload, statements = _counted_post(schema, *_refetch_document(field, visible))
    answer: JSONObject = {"__typename": "CatNode"}
    assert payload == {"data": {"node": answer} if field == "node" else {"nodes": [answer]}}
    assert table_reads(statements, *_REFETCH_TABLES) == _one_statement_on(Category), statements


@pytest.mark.django_db
@pytest.mark.parametrize("field", ["node", "nodes"])
def test_a_type_name_id_outside_the_annotation_quotes_its_slot(field: str) -> None:
    """A ``type``-strategy id is refused quoting the GraphQL type name the client sent."""
    services.seed_data(1)
    calls: list[str] = []
    cat = _hiding_type("CatNode", Category, calls)
    item = _hiding_type("ItemNode", Item, calls, globalid_strategy="type")
    schema = _schema_with(field, _annotated(field, cat), _bare(field), extra_types=[item])
    async_to_sync(_assert_refused_and_held)(
        "sync",
        schema,
        field,
        refused=(item, Item),
        held=(cat, Category),
        calls=calls,
    )


@pytest.mark.django_db
@pytest.mark.parametrize("held", ["secondary", "primary"])
def test_a_union_without_the_primary_refuses_its_model_label_id(held: str) -> None:
    """A model-label id routes to the model's primary, refused by a union holding only a secondary.

    ``CatSecondary | ItemNode`` refuses the primary ``CatNode``'s model-label id and serves
    the secondary's own ``type``-strategy id as ``CatSecondary``; ``CatNode | ItemNode``
    refuses the secondary's id and serves the primary's.
    """
    services.seed_data(1)
    calls: list[str] = []
    primary = _hiding_type("CatNode", Category, calls)
    secondary = _hiding_type(
        "CatSecondary",
        Category,
        calls,
        primary=False,
        globalid_strategy="type",
    )
    item = _hiding_type("ItemNode", Item, calls)
    held_type, refused_type = (secondary, primary) if held == "secondary" else (primary, secondary)
    schema = _schema_with(
        "node",
        _annotated("node", held_type | item),
        DjangoNodeField(),
        extra_types=[refused_type],
    )
    async_to_sync(_assert_refused_and_held)(
        "sync",
        schema,
        "node",
        refused=(refused_type, Category),
        held=(held_type, Category),
        calls=calls,
    )


def _dispatch_recording_schema(
    field: str,
    calls: list[str],
) -> tuple[DjangoSchema, type[DjangoType], type[DjangoType], Category]:
    """``field`` annotated ``ShownNode``; ``OtherNode`` published by ``types=``; both record dispatch."""
    row = Category.objects.order_by("pk").first()
    assert row is not None

    def _resolve_id_attr(cls: type[DjangoType]) -> str:
        calls.append(f"{cls.__name__}.resolve_id_attr")
        return "pk"

    def _resolve_node(
        cls: type[DjangoType],
        node_id: str,
        *,
        info: strawberry.Info[object, object],
        required: bool = False,
    ) -> Category:
        del node_id, info, required
        calls.append(f"{cls.__name__}.resolve_node")
        return row

    def _resolve_nodes(
        cls: type[DjangoType],
        *,
        info: strawberry.Info[object, object],
        node_ids: Iterable[str],
        required: bool = False,
    ) -> list[Category]:
        del info, required
        calls.append(f"{cls.__name__}.resolve_nodes")
        return [row for _ in node_ids]

    namespace = {
        "resolve_id_attr": classmethod(_resolve_id_attr),
        "resolve_node": classmethod(_resolve_node),
        "resolve_nodes": classmethod(_resolve_nodes),
    }
    shown = make_django_type(
        "ShownNode",
        Category,
        ("id", "name"),
        meta_extra={"primary": True, "globalid_strategy": "type"},
        namespace_extra=namespace,
    )
    other = make_django_type(
        "OtherNode",
        Category,
        ("id", "name"),
        meta_extra={"globalid_strategy": "type"},
        namespace_extra=namespace,
    )
    schema = _schema_with(field, _annotated(field, shown), _bare(field), extra_types=[other])
    return schema, shown, other, row


@pytest.mark.django_db
@pytest.mark.parametrize(
    ("field", "order"),
    [("node", "alone"), ("nodes", "held-first"), ("nodes", "refused-first")],
)
def test_nodes_refuses_a_batch_holding_an_unreturnable_id_before_any_read(
    field: str,
    order: str,
) -> None:
    """The refusal precedes the id-slot read, the read routing and dispatch, in either position.

    No ``resolve_id_attr``, ``resolve_node(s)`` or ``DATABASE_ROUTERS`` read runs for a refused
    request, and a ``nodes`` batch holding the refused id anywhere fails the whole field; the
    held id alone runs all three.
    """
    services.seed_data(1)
    calls: list[str] = []
    schema, shown, other, row = _dispatch_recording_schema(field, calls)
    held_id = global_id_for(shown, saved_pk(row))
    refused_id = global_id_for(other, saved_pk(row))
    ids = {"alone": [refused_id], "held-first": [held_id, refused_id]}.get(
        order,
        [refused_id, held_id],
    )
    document, variables = (
        (_ONE_NODE, {"id": refused_id}) if field == "node" else (_ONE_NODES, {"ids": ids})
    )
    _ROUTED_READS.clear()
    with override_settings(DATABASE_ROUTERS=[f"{__name__}.{_RecordingRouter.__qualname__}"]):
        payload = _post(schema, document, variables=variables)
        refused_reads = list(_ROUTED_READS)
        document, variables = _refetch_document(field, held_id)
        served = _post(schema, document, variables=variables)
    refused_data: object = {"node": None} if field == "node" else None
    column = 20 if field == "node" else 24
    assert payload == {
        "data": refused_data,
        "errors": [_unreturnable_refusal("OtherNode", field, column)],
    }, payload
    assert refused_reads == []
    answer: JSONObject = {"__typename": "ShownNode"}
    assert served == {"data": {"node": answer} if field == "node" else {"nodes": [answer]}}, served
    assert calls == ["ShownNode.resolve_id_attr", f"ShownNode.resolve_{field}"]
    assert "products.Category" in _ROUTED_READS


@pytest.mark.django_db
@pytest.mark.parametrize("first", ["unpublished", "unreturnable"])
def test_a_batch_of_two_refused_types_answers_for_its_first_id(first: str) -> None:
    """The first offending id names the refusal, whichever of the two checks refuses its type.

    The type named first is named again at the end of the batch by its other id spelling, which
    the refusal does not quote.
    """
    services.seed_data(1)
    calls: list[str] = []
    cat = _hiding_type("CatNode", Category, calls)
    item = _hiding_type("ItemNode", Item, calls, globalid_strategy="type+model")
    prop = _hiding_type("PropertyNode", Property, calls, globalid_strategy="type+model")
    schema = _schema_with("nodes", _annotated("nodes", cat), _bare("nodes"), extra_types=[item])
    ids = [_row_ids(prop, Property)["visible"], _row_ids(item, Item)["visible"]]
    refusal = _unpublished_refusal("products.property", "nodes", 24)
    if first == "unreturnable":
        ids.reverse()
        refusal = _unreturnable_refusal("products.item", "nodes", 24)
    again = str(relay.GlobalID("PropertyNode" if first == "unpublished" else "ItemNode", "1"))
    payload = _post(schema, _ONE_NODES, variables={"ids": [*ids, again]})
    assert payload == {"data": None, "errors": [refusal]}, payload
    assert calls == []


@pytest.mark.django_db
def test_an_aliased_node_refuses_at_its_alias() -> None:
    """The return type is the field definition's, so an aliased ``node`` refuses at the alias."""
    services.seed_data(1)
    calls: list[str] = []
    cat = _hiding_type("CatNode", Category, calls)
    item = _hiding_type("ItemNode", Item, calls)
    schema = _schema_with("node", _annotated("node", cat), DjangoNodeField(), extra_types=[item])
    gid = _row_ids(item, Item)["visible"]
    payload = _post(
        schema,
        "query ($id: ID!) { n: node(id: $id) { __typename } }",
        variables={"id": gid},
    )
    assert payload == {
        "data": {"n": None},
        "errors": [_unreturnable_refusal("products.item", "n", 20)],
    }
    assert calls == []


def _typed_query(field: str, annotation: object, target: type[DjangoType]) -> type[object]:
    """A ``Query`` whose ``field`` is ``DjangoNodeField(target)`` / ``DjangoNodesField(target)``."""
    value = DjangoNodeField(target) if field == "node" else DjangoNodesField(target)
    return strawberry.type(
        type("Query", (), {"__annotations__": {field: annotation}, field: value}),
    )


def _typed_field_annotated_item_schema(
    field: str,
    calls: list[str],
) -> tuple[strawberry.Schema, type[DjangoType], type[DjangoType]]:
    """A plain ``strawberry.Schema`` whose ``field`` targets ``CatNode`` but is annotated ``ItemNode``."""
    cat = _hiding_type("CatNode", Category, calls)
    item = _hiding_type("ItemNode", Item, calls)
    query = _typed_query(field, _annotated(field, item), cat)
    finalize_django_types()
    return strawberry.Schema(query=query, config=strawberry_config(), types=[cat]), cat, item


@pytest.mark.django_db
@pytest.mark.parametrize(
    ("field", "column", "refused_data"),
    [("node", 20, {"node": None}), ("nodes", 24, None)],
    ids=["node", "nodes"],
)
def test_strawberry_schema_typed_field_annotated_with_another_type_refuses_its_targets_ids(
    field: str,
    column: int,
    refused_data: JSONObject | None,
) -> None:
    """Under a plain ``strawberry.Schema`` a typed field annotated ``ItemNode`` answers only refusals.

    ``DjangoSchema`` refuses ``DjangoNodeField(CatNode)`` annotated ``ItemNode`` at
    construction; ``strawberry.Schema`` builds it. An ``ItemNode`` id is then the typed
    mismatch, with no statement or hook.
    """
    services.seed_data(1)
    calls: list[str] = []
    schema, _cat, item = _typed_field_annotated_item_schema(field, calls)
    item_id = _row_ids(item, Item)["visible"]
    payload, statements = _counted_post(schema, *_refetch_document(field, item_id))
    assert payload == {
        "data": refused_data,
        "errors": [
            {
                "message": "Wrong node type: expected a CatNode id, received a ItemNode id.",
                "locations": [{"line": 1, "column": column}],
                "path": [field],
            },
        ],
    }, payload
    assert tables_named(statements, *app_tables()) == [], statements
    assert calls == []


@pytest.mark.django_db
def test_strawberry_schema_typed_nodes_refuses_a_batch_holding_its_targets_id_at_the_target() -> (
    None
):
    """A ``nodes`` batch holding a ``CatNode`` id beside an ``ItemNode`` id fails the whole field.

    Under a plain ``strawberry.Schema`` the typed ``DjangoNodesField(CatNode)`` annotated
    ``ItemNode`` refuses at the target's id (``GLOBALID_INVALID``), with no hook.
    """
    services.seed_data(1)
    calls: list[str] = []
    schema, cat, item = _typed_field_annotated_item_schema("nodes", calls)
    cat_id = _row_ids(cat, Category)["visible"]
    item_id = _row_ids(item, Item)["visible"]

    batch = _post(schema, _ONE_NODES, variables={"ids": [cat_id, item_id]})

    assert batch == {
        "data": None,
        "errors": [_unreturnable_refusal("products.category", "nodes", 24)],
    }, batch
    assert calls == []


@pytest.mark.django_db
@pytest.mark.parametrize("row", ["visible", "hidden", "missing"])
@pytest.mark.parametrize("field", ["node", "nodes"])
def test_strawberry_schema_typed_field_refuses_each_of_its_targets_ids_before_any_statement(
    field: str,
    row: str,
) -> None:
    """Annotated ``ItemNode``, ``DjangoNodeField(CatNode)`` refuses each ``CatNode`` row's id.

    Under a plain ``strawberry.Schema`` (``DjangoSchema`` refuses the field at
    construction) a visible, hidden or missing ``CatNode`` row is ``GLOBALID_INVALID``
    with no statement and no hook.
    """
    services.seed_data(1)
    calls: list[str] = []
    cat = _hiding_type("CatNode", Category, calls)
    item = _hiding_type("ItemNode", Item, calls)
    query = _typed_query(field, _annotated(field, item), cat)
    finalize_django_types()
    schema = strawberry.Schema(query=query, config=strawberry_config(), types=[cat])
    gid = _row_ids(cat, Category)[row]
    payload, statements = _counted_post(schema, *_refetch_document(field, gid))
    column = 20 if field == "node" else 24
    assert payload == {
        "data": {"node": None} if field == "node" else None,
        "errors": [_unreturnable_refusal("products.category", field, column)],
    }, payload
    assert tables_named(statements, *app_tables()) == [], statements
    assert calls == []


@pytest.mark.django_db
@pytest.mark.parametrize("field", ["node", "nodes"])
def test_an_uncoercible_literal_outside_the_annotation_is_refused_not_null(field: str) -> None:
    """The refusal runs before the key coercion that nulls an uncoercible literal.

    ``products.item:abc`` under a ``CatNode`` annotation is refused before any hook;
    ``products.category:abc`` is the documented null, coerced on the alias of the hook's
    queryset with no query.
    """
    services.seed_data(1)
    calls: list[str] = []
    cat = _hiding_type("CatNode", Category, calls)
    item = _hiding_type("ItemNode", Item, calls)
    schema = _schema_with(field, _annotated(field, cat), _bare(field), extra_types=[item])
    refused, statements = _counted_post(
        schema,
        *_refetch_document(field, str(relay.GlobalID("products.item", "abc"))),
    )
    column = 20 if field == "node" else 24
    refused_data: object = {"node": None} if field == "node" else None
    assert refused == {
        "data": refused_data,
        "errors": [_unreturnable_refusal("products.item", field, column)],
    }, refused
    assert tables_named(statements, *app_tables()) == [], statements
    assert calls == []
    held, statements = _counted_post(
        schema,
        *_refetch_document(field, str(relay.GlobalID("products.category", "abc"))),
    )
    assert held == {"data": {"node": None} if field == "node" else {"nodes": [None]}}, held
    assert tables_named(statements, *app_tables()) == [], statements
    assert calls == ["CatNode"]

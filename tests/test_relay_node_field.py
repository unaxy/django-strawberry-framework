"""Package Relay refetch construction, identity, write-decode and exception-class contracts.

Consumer refetch over HTTP lives in
``examples/fakeshop/test_query/test_library_api.py`` (shipped model-label
refetch) and ``examples/fakeshop/test_query/test_node_refetch_api.py`` (consumer
type-name routing, the hook a ``type+model`` type-name id reads, shared rows, lazy
proxies, rows that take no new attribute, custom NodeID columns, alternate
primary-key spellings and override return contracts).

This module owns construction/finalize refusal (``DjangoSchema``'s check of a
typed field's annotation against its target included), the write-side id decode's
statuses, stamp identity, original_error exception classes, helper return
shapes, what the fields answer under ``execute_sync`` inside a running loop, and
public-export identity. The private stamping tests ask the type's
Strawberry ``is_type_of`` about the stamped copy, at the stamp's response path and at
another one, and about the original ORM row; the required-node test inspects the
original model exception hidden by the GraphQL error envelope. Refetch over key
shapes no fakeshop model carries (an unhashable comma-list key, a decimal key
SQLite stores as a float, naive datetime keys in the default time zone) runs
over HTTP on function-local models in ``test_node_refetch_api.py``, as do the
sync-misuse messages whose exception classes stay here. The NodeID over a
queryset annotation refetches live on ``SeriesType``
(``test_library_api.py::test_library_series_node_refetches_by_its_annotated_handle``).
"""

import re
from collections.abc import Awaitable, Callable, Iterable
from types import SimpleNamespace, UnionType

import pytest
import strawberry
from apps.glossary.models import GlossarySpecMention
from apps.products import services
from apps.products.models import Category, Item
from asgiref.sync import sync_to_async
from django.db import DEFAULT_DB_ALIAS, connection
from django.db.models import Model, QuerySet
from django.test.utils import CaptureQueriesContext
from django.utils.functional import SimpleLazyObject
from strategy_schemas import make_django_type
from strawberry import relay
from strawberry.schema_directive import Location as DirectiveLocation
from strawberry.schema_directive import schema_directive
from strawberry.types.base import get_object_definition
from strawberry.types.cast import TYPE_CAST_ATTRIBUTE

import django_strawberry_framework
import django_strawberry_framework.relay as relay_module
from django_strawberry_framework import (
    DjangoNodeField,
    DjangoNodesField,
    DjangoSchema,
    DjangoType,
    ErrorPolicy,
    finalize_django_types,
    strawberry_config,
)
from django_strawberry_framework.exceptions import ConfigurationError
from django_strawberry_framework.registry import registry
from django_strawberry_framework.relay import _stamp_nodes
from django_strawberry_framework.testing.relay import global_id_for
from django_strawberry_framework.types.relay import (
    GlobalIDDecode,
    _coerce_pk_or_none,
    _node_fields_declared,
    decode_model_global_id,
    implements_relay_node,
)
from django_strawberry_framework.utils import introspection as real_introspection
from django_strawberry_framework.utils._narrowing import call_method, read_attr
from django_strawberry_framework.utils.querysets import SyncMisuseError
from tests._idioms import (
    saved_pk,
)

pytestmark = pytest.mark.usefixtures("isolate_global_registry")


def _gid(type_name: str, node_id: object) -> str:
    """Encode a ``GlobalID`` payload string the way the framework emits it."""
    return str(relay.GlobalID(type_name, str(node_id)))


def _make_node_type(
    name: str,
    *,
    model: type[Model] = Category,
    strategy: str | None = None,
    interfaces: tuple[type, ...] = (relay.Node,),
) -> type[DjangoType]:
    """Build a Relay-Node-shaped ``DjangoType`` over ``model`` for a test."""
    meta_attrs = {
        "model": model,
        "fields": ("id", "name"),
        "interfaces": interfaces,
        "name": name,
    }
    if strategy is not None:
        meta_attrs["globalid_strategy"] = strategy
    node_type = type(name, (DjangoType,), {"Meta": type("Meta", (), meta_attrs)})
    assert issubclass(node_type, DjangoType)
    return node_type


def _schema_with(field_name: str, annotation: object, field_value: object) -> strawberry.Schema:
    """Build an in-process schema exposing one root field built by a factory."""
    namespace = {"__annotations__": {field_name: annotation}, field_name: field_value}
    query_cls = strawberry.type(type("Query", (), namespace))
    finalize_django_types()
    return strawberry.Schema(query=query_cls, config=strawberry_config())


_CATEGORY_QUERY = "query ($id: ID!) { category(id: $id) { name } }"
_CATEGORIES_QUERY = "query ($ids: [ID!]!) { categories(ids: $ids) { name } }"


@pytest.mark.parametrize("factory", [DjangoNodeField, DjangoNodesField], ids=["node", "nodes"])
def test_an_unannotated_assignment_fails_the_schema_build_on_the_resolver_any(
    factory: Callable[[], object],
) -> None:
    """An assignment with no annotation takes the resolver's ``Any`` return and fails the build.

    Strawberry falls back to the resolver's return annotation when the assignment
    carries none; the factories' resolvers carry ``Any`` there, so graphql-core
    refuses the field with the message the module docstring documents as
    "annotate the assignment", rather than building a field of some other type.
    """
    category_node = _make_node_type("CategoryNode")
    query_cls = strawberry.type(type("Query", (), {"node": factory()}))
    finalize_django_types()
    with pytest.raises(TypeError, match=re.escape("Unexpected type 'typing.Any'")):
        strawberry.Schema(query=query_cls, config=strawberry_config(), types=[category_node])


# ---------------------------------------------------------------------------
# Type-name strategy + multi-type-over-one-model routing
# ---------------------------------------------------------------------------


def _make_multi_type_category_nodes() -> tuple[type, type]:
    """Two Relay-Node types over ``Category`` - the multi-type-over-one-model shape.

    Both carry ``globalid_strategy = "type"`` so each type is addressable by
    its own GraphQL-type-name gid (under the default model-label strategy a
    secondary type's gid would decode to the primary).
    """

    class CategoryNode(DjangoType):
        class Meta:
            model = Category
            fields = ("id", "name")
            interfaces = (relay.Node,)
            primary = True
            globalid_strategy = "type"

    class CategoryAdminNode(DjangoType):
        class Meta:
            model = Category
            fields = ("id", "name")
            interfaces = (relay.Node,)
            globalid_strategy = "type"

    finalize_django_types()
    return CategoryNode, CategoryAdminNode


def _answers(type_cls: type, obj: object, path: object) -> bool:
    """What ``type_cls``'s Strawberry ``is_type_of`` answers for ``obj`` completing at ``path``."""
    definition = get_object_definition(type_cls, strict=True)
    answer = call_method(definition, "is_type_of", obj, SimpleNamespace(path=path))
    assert isinstance(answer, bool)
    return answer


_STAMP_PATH = object()


@pytest.mark.django_db
def test_node_type_hint_does_not_poison_reused_model_instance() -> None:
    """Stamp a distinct copy routed at the stamp's path alone, leaving the original row unrouted.

    The copy answers only its routed type at the path it was stamped for, and both
    types (the isinstance behavior) at any other path; a consumer cast on the original
    row is removed from the copy and stays on the row.
    """
    services.seed_data(1)
    row = Category.objects.order_by("pk").first()
    assert row is not None
    primary, secondary = _make_multi_type_category_nodes()
    row = strawberry.cast(primary, row)

    [stamped] = _stamp_nodes(secondary, [row], _STAMP_PATH)

    assert stamped is not row
    assert (
        _answers(primary, stamped, _STAMP_PATH),
        _answers(secondary, stamped, _STAMP_PATH),
    ) == (False, True)
    assert (_answers(primary, stamped, object()), _answers(secondary, stamped, object())) == (
        True,
        True,
    )
    assert TYPE_CAST_ATTRIBUTE not in vars(stamped)
    assert (_answers(primary, row, _STAMP_PATH), _answers(secondary, row, _STAMP_PATH)) == (
        True,
        False,
    )


@pytest.mark.django_db
def test_node_type_hint_from_a_lazy_resolve_node_return_does_not_poison_the_row() -> None:
    """Unwrap a lazy proxy before copying, leaving its original row unrouted."""
    services.seed_data(1)
    row = Category.objects.order_by("pk").first()
    assert row is not None
    primary, secondary = _make_multi_type_category_nodes()
    proxy = SimpleLazyObject(lambda: row)

    [stamped] = _stamp_nodes(secondary, [proxy], _STAMP_PATH)

    assert stamped is not row
    assert _answers(secondary, stamped, _STAMP_PATH)
    assert (_answers(primary, stamped, _STAMP_PATH), _answers(primary, row, _STAMP_PATH)) == (
        False,
        True,
    )


def test_stamp_nodes_passes_through_none_and_unstampable_objects() -> None:
    """``None`` rides through; an attribute-rejecting return stays unstamped.

    ``None`` is an override's answer for a row it does not have; a bare
    ``object()`` stands in for a consumer ``resolve_node(s)`` override
    returning a ``__slots__``-style object that rejects attribute writes -
    the stamp is best-effort and each type's own ``is_type_of`` answers for such returns.
    """

    class CategoryNode(DjangoType):
        class Meta:
            model = Category
            fields = ("id", "name")
            interfaces = (relay.Node,)

    finalize_django_types()
    assert implements_relay_node(CategoryNode)
    unstampable = object()
    missing, returned = _stamp_nodes(CategoryNode, [None, unstampable], _STAMP_PATH)
    assert missing is None
    assert returned is unstampable
    assert not _answers(CategoryNode, unstampable, _STAMP_PATH)


# ---------------------------------------------------------------------------
# Custom relay.NodeID[...] id attribute (coercion must key on resolve_id_attr())
# ---------------------------------------------------------------------------


@pytest.mark.django_db
def test_decode_model_global_id_resolves_custom_node_id_to_real_pk() -> None:
    """Write-side decode maps a custom NodeID value to the REAL pk, not the attr value.

    ``decode_model_global_id`` reads an update's or delete's ``id`` and a form's or
    serializer's single relation id, and both callers treat ``result.pk`` as an actual
    primary key. (Every other GlobalID relation id takes the same decode with its real-pk
    lookups batched, in ``utils/write_values.py::decode_visible_relation_ids``.)
    For a consumer ``id: relay.NodeID[str]`` over the non-pk ``name`` column,
    the decoded value is the ``name`` string; handing that to a ``pk=`` lookup
    targets the wrong column. The value resolves to ``row.pk`` here.
    """
    services.seed_data(1)

    class CategoryNode(DjangoType):
        name: relay.NodeID[str]

        class Meta:
            model = Category
            fields = ("id", "name")
            interfaces = (relay.Node,)
            name = "CategoryNode"

    assert registry.get(Category) is CategoryNode

    finalize_django_types()
    row = Category.objects.order_by("pk").first()
    assert row is not None
    result = decode_model_global_id(_gid("products.category", row.name), Category)
    assert result.status is GlobalIDDecode.OK
    # The REAL integer pk, NOT the ``name`` string the GlobalID carried.
    assert result.pk == saved_pk(row)
    assert result.pk != row.name


@pytest.mark.django_db
def test_decode_model_global_id_custom_node_id_no_row_is_uncoercible() -> None:
    """A custom NodeID value matching no row decodes as UNCOERCIBLE_PK, never a phantom pk.

    A ``name`` that exists on no row resolves to ``None`` in ``_resolve_real_pks_batched``,
    which the caller maps to the same not-found surface a hidden row yields (no
    existence leak) - rather than passing the literal through as a fake pk.
    """
    services.seed_data(1)

    class CategoryNode(DjangoType):
        name: relay.NodeID[str]

        class Meta:
            model = Category
            fields = ("id", "name")
            interfaces = (relay.Node,)
            name = "CategoryNode"

    assert registry.get(Category) is CategoryNode

    finalize_django_types()
    result = decode_model_global_id(_gid("products.category", "no-such-category-name"), Category)
    assert result.status is GlobalIDDecode.UNCOERCIBLE_PK
    assert result.pk is None


def test_decode_model_global_id_refuses_a_property_node_id_without_a_query() -> None:
    """A NodeID over a model property is refused on the write side before any database read.

    A write finds its row by a column, and a property names none: the id's text is never
    handed on as a primary key.
    """

    class SpecMentionNode(DjangoType):
        spec_name: relay.NodeID[str]

        class Meta:
            model = GlossarySpecMention
            fields = ("id", "spec_path")
            interfaces = (relay.Node,)

    finalize_django_types()
    result = decode_model_global_id(global_id_for(SpecMentionNode, "1"), GlossarySpecMention)
    assert result == (GlobalIDDecode.UNCOERCIBLE_PK, None, SpecMentionNode)


def test_coerce_pk_or_none_passes_raw_string_for_non_field_node_id() -> None:
    """A NodeID over a non-model-field attr skips coercion and passes the raw string.

    ``_coerce_pk_or_none`` keys on ``resolve_id_attr()``; when that names no
    model field (``FieldDoesNotExist``) it cannot coerce, so it returns the
    literal unchanged rather than crashing.
    """

    class SlugNode(DjangoType):
        slug: relay.NodeID[str]

        class Meta:
            model = Category
            fields = ("id", "name")
            interfaces = (relay.Node,)
            name = "SlugNode"

    finalize_django_types()
    assert implements_relay_node(SlugNode)
    assert _coerce_pk_or_none(SlugNode, "abc-123", alias=DEFAULT_DB_ALIAS) == "abc-123"


# ---------------------------------------------------------------------------
# The exception behind an uncoercible id at Strawberry's own required node field
# ---------------------------------------------------------------------------


def _strawberry_node_schema() -> strawberry.Schema:
    """A schema whose root fields are Strawberry's own ``relay.node()`` over the package default."""

    class CategoryNode(DjangoType):
        class Meta:
            model = Category
            fields = ("id", "name")
            interfaces = (relay.Node,)
            name = "CategoryNode"
            globalid_strategy = "type"

    @strawberry.type
    class Query:
        node: relay.Node | None = relay.node()
        required_node: relay.Node = relay.node()
        nodes: list[relay.Node | None] = relay.node()

    finalize_django_types()
    return strawberry.Schema(query=Query, config=strawberry_config(), types=[CategoryNode])


@pytest.mark.django_db
def test_required_default_resolver_keeps_the_uncoercible_id_cause() -> None:
    """An upstream required Node field preserves the model's original DoesNotExist cause."""
    services.seed_data(1)
    schema = _strawberry_node_schema()

    required = schema.execute_sync(
        "query ($bad: ID!) { requiredNode(id: $bad) { __typename } }",
        variable_values={"bad": _gid("CategoryNode", "abc")},
    )

    assert required.errors is not None
    assert len(required.errors) == 1
    assert isinstance(required.errors[0].original_error, Category.DoesNotExist)
    assert "no row matching pk='abc'" in str(required.errors[0])


# ---------------------------------------------------------------------------
# Construction-time guards + finalize-time ledger check
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("factory", [DjangoNodeField, DjangoNodesField])
def test_node_field_target_guards(factory: Callable[..., object]) -> None:
    """The typed form runs the four shared guards plus the Relay-Node-shaped fifth."""
    with pytest.raises(
        ConfigurationError,
        match=rf"{factory.__name__} requires a DjangoType class",
    ):
        factory(42)

    class NotADjangoType:
        pass

    with pytest.raises(
        ConfigurationError,
        match=rf"{factory.__name__} requires a DjangoType subclass",
    ):
        factory(NotADjangoType)

    class NoMetaType(DjangoType):
        pass

    with pytest.raises(ConfigurationError, match="is not a registered DjangoType"):
        factory(NoMetaType)

    class PlainCategoryType(DjangoType):
        class Meta:
            model = Category
            fields = ("id", "name")

    with pytest.raises(
        ConfigurationError,
        match=rf"{factory.__name__} requires a Relay-Node-shaped DjangoType target",
    ):
        factory(PlainCategoryType)


@pytest.mark.parametrize("factory", [DjangoNodeField, DjangoNodesField])
@pytest.mark.parametrize("bare", ["@deprecated", b"@deprecated"])
def test_node_field_rejects_bare_string_directives(
    factory: Callable[..., object],
    bare: str | bytes,
) -> None:
    """A bare string or bytes is refused before Strawberry builds the field.

    The factory validates directive instances before forwarding the sequence. A
    string or bytes would otherwise be iterated into characters or integers.
    """
    with pytest.raises(
        ConfigurationError,
        match=rf"{factory.__name__} directives must be a sequence of directive instances",
    ):
        factory(directives=bare)


@pytest.mark.parametrize("factory", [DjangoNodeField, DjangoNodesField])
def test_node_field_passes_real_directive_instances_through(
    factory: Callable[..., object],
) -> None:
    """Positive control: a genuine directive instance still constructs and declares."""

    @schema_directive(locations=[DirectiveLocation.FIELD_DEFINITION], name="probeTag")
    class ProbeTag:
        marker: str = "probe"

    assert factory(directives=(ProbeTag(),)) is not None
    assert _node_fields_declared == [factory.__name__]


@pytest.mark.parametrize("factory", [DjangoNodeField, DjangoNodesField])
def test_a_refused_construction_is_no_declared_node_field(factory: Callable[..., object]) -> None:
    """A registry with no Node type still finalizes after a factory call that raised."""
    with pytest.raises(ConfigurationError, match="directives must be a sequence"):
        factory(directives="@deprecated")

    class PlainCategoryType(DjangoType):
        class Meta:
            model = Category
            fields = ("id", "name")

    finalize_django_types()
    assert registry.get(Category) is PlainCategoryType


def test_node_field_without_node_types_raises_at_finalize() -> None:
    """The ledger check fires with the documented message; ``registry.clear()`` resets it."""

    class PlainCategoryType(DjangoType):
        class Meta:
            model = Category
            fields = ("id", "name")

    assert registry.get(Category) is PlainCategoryType

    DjangoNodeField()  # bare declaration appends the ledger
    with pytest.raises(
        ConfigurationError,
        match=r"node lookup configured but no Node types registered\.",
    ):
        finalize_django_types()

    # The ledger-reset half: clear() co-clears the ledger, and a Node-shaped
    # registration with a fresh declaration finalizes cleanly.
    registry.clear()
    _make_node_type("CategoryNode")
    DjangoNodesField()
    finalize_django_types()


# ---------------------------------------------------------------------------
# DjangoSchema construction check of a typed field's annotation
# ---------------------------------------------------------------------------


@strawberry.interface
class Labelled:
    """A narrower interface than ``relay.Node`` that ``CatNode`` implements."""

    name: str


def _node_query(
    field: str,
    annotation: object,
    value: object,
    *,
    nested: bool = False,
) -> type[object]:
    """A ``Query`` holding ``field``, or a ``Query.viewer: Viewer`` whose ``Viewer`` holds it."""
    namespace: dict[str, object] = {"__annotations__": {field: annotation}, field: value}
    if not nested:
        return strawberry.type(type("Query", (), namespace))
    viewer = strawberry.type(type("Viewer", (), namespace))
    root: dict[str, object] = {"__annotations__": {"viewer": viewer | None}, "viewer": None}
    return strawberry.type(
        type("Query", (), root),
    )


def _optional(field: str, held: type | UnionType) -> object:
    """``held | None`` for ``node``, ``list[held | None]`` for ``nodes``."""
    optional = held | None
    return optional if field == "node" else list[optional]


def _typed(field: str, target: type[DjangoType]) -> object:
    """``DjangoNodeField(target)`` or ``DjangoNodesField(target)``."""
    return DjangoNodeField(target) if field == "node" else DjangoNodesField(target)


_FACTORY = {"node": "DjangoNodeField", "nodes": "DjangoNodesField"}


@pytest.mark.parametrize(
    ("nested", "owner"),
    [(False, "Query"), (True, "Viewer")],
    ids=["root", "nested"],
)
@pytest.mark.parametrize("field", ["node", "nodes"])
def test_djangoschema_refuses_a_typed_field_annotated_with_a_type_that_cannot_hold_its_target(
    field: str,
    owner: str,
    *,
    nested: bool,
) -> None:
    """``DjangoNodeField(CatNode)`` annotated ``ItemNode`` is refused naming the field, at any depth."""
    cat = _make_node_type("CatNode")
    item = _make_node_type("ItemNode", model=Item)
    query = _node_query(field, _optional(field, item), _typed(field, cat), nested=nested)
    finalize_django_types()
    message = (
        f"{owner}.{field}: {_FACTORY[field]}(CatNode) returns ItemNode, which cannot return a "
        "CatNode row; annotate the field with CatNode, or an interface or union CatNode "
        "belongs to."
    )
    with pytest.raises(ConfigurationError, match=f"^{re.escape(message)}$"):
        DjangoSchema(query=query, config=strawberry_config(), types=[cat])


@pytest.mark.parametrize("field", ["node", "nodes"])
def test_djangoschema_refuses_a_typed_field_whose_target_it_does_not_publish(field: str) -> None:
    """A ``relay.Node`` annotation does not publish the target, so the typed field is refused."""
    cat = _make_node_type("CatNode")
    item = _make_node_type("ItemNode", model=Item)
    query = _node_query(field, _optional(field, relay.Node), _typed(field, cat))
    finalize_django_types()
    message = (
        f"Query.{field}: {_FACTORY[field]}(CatNode) targets a type this schema does not "
        "publish; reach it from a root or relation field, or list it in the schema's types=."
    )
    with pytest.raises(ConfigurationError, match=f"^{re.escape(message)}$"):
        DjangoSchema(query=query, config=strawberry_config(), types=[item])


@pytest.mark.parametrize(
    "annotation",
    [
        "node",
        "union",
        "target",
        "interface",
    ],
)
@pytest.mark.parametrize("field", ["node", "nodes"])
def test_djangoschema_builds_typed_fields_annotated_with_a_holding_type(
    field: str,
    annotation: str,
) -> None:
    """``relay.Node``, a union holding the target, the target and its narrower interface build."""
    cat = _make_node_type("CatNode", interfaces=(relay.Node, Labelled))
    item = _make_node_type("ItemNode", model=Item)
    held = {
        "node": relay.Node,
        "union": cat | item,
        "target": cat,
        "interface": Labelled,
    }
    query = _node_query(field, _optional(field, held[annotation]), _typed(field, cat))
    finalize_django_types()
    schema = DjangoSchema(query=query, config=strawberry_config(), types=[cat, item])
    assert schema.get_type_by_name("CatNode") is not None


@pytest.mark.parametrize("annotation", ["union", "interface"])
@pytest.mark.parametrize("field", ["node", "nodes"])
def test_djangoschema_builds_bare_fields_annotated_with_a_restriction(
    field: str,
    annotation: str,
) -> None:
    """A bare field restricted to a union or narrower interface is no configuration error."""
    cat = _make_node_type("CatNode", interfaces=(relay.Node, Labelled))
    item = _make_node_type("ItemNode", model=Item)
    held = {"union": cat | item, "interface": Labelled}
    bare = DjangoNodeField() if field == "node" else DjangoNodesField()
    query = _node_query(field, _optional(field, held[annotation]), bare)
    finalize_django_types()
    schema = DjangoSchema(query=query, config=strawberry_config(), types=[cat, item])
    assert schema.get_type_by_name("CatNode") is not None


@strawberry.type
class Plain:
    """A Strawberry object type no ``DjangoType`` declares, so it carries no ``is_type_of``."""

    name: str


@pytest.mark.django_db
def test_a_plain_object_annotation_holds_no_relay_type() -> None:
    """An object return holds only itself, though the engine would complete any row as it.

    A bare ``node: Plain | None`` refuses a ``CatNode`` id with no statement rather than
    serving the row with ``__typename: "Plain"``; ``DjangoSchema`` refuses
    ``DjangoNodeField(CatNode)`` annotated ``Plain`` at construction.
    """
    services.seed_data(1)
    row = Category.objects.order_by("pk").first()
    assert row is not None
    cat = _make_node_type("CatNode")
    bare = _node_query("node", Plain | None, DjangoNodeField())
    typed = _node_query("node", Plain | None, DjangoNodeField(cat))
    finalize_django_types()
    schema = strawberry.Schema(query=bare, config=strawberry_config(), types=[cat])
    with CaptureQueriesContext(connection) as captured:
        result = schema.execute_sync(
            "query ($id: ID!) { node(id: $id) { __typename } }",
            variable_values={"id": global_id_for(cat, saved_pk(row))},
        )
    assert result.data == {"node": None}
    assert result.errors is not None
    refusal = (
        "Invalid GlobalID: model label 'products.category' decodes to a Relay-Node "
        "DjangoType this field does not return"
    )
    assert [(error.message, error.extensions) for error in result.errors] == [
        (refusal, {"code": "GLOBALID_INVALID"}),
    ]
    assert captured.captured_queries == []
    message = (
        "Query.node: DjangoNodeField(CatNode) returns Plain, which cannot return a CatNode "
        "row; annotate the field with CatNode, or an interface or union CatNode belongs to."
    )
    with pytest.raises(ConfigurationError, match=f"^{re.escape(message)}$"):
        DjangoSchema(query=typed, config=strawberry_config(), types=[cat])


@pytest.mark.parametrize("field", ["node", "nodes"])
def test_strawberry_schema_builds_a_typed_field_that_djangoschema_refuses(field: str) -> None:
    """The construction check is ``DjangoSchema``'s; a plain ``strawberry.Schema`` builds the field."""
    cat = _make_node_type("CatNode")
    item = _make_node_type("ItemNode", model=Item)
    query = _node_query(field, _optional(field, item), _typed(field, cat))
    finalize_django_types()
    schema = strawberry.Schema(query=query, config=strawberry_config(), types=[cat])
    assert schema.get_type_by_name("CatNode") is not None
    with pytest.raises(
        ConfigurationError,
        match=r"returns ItemNode, which cannot return a CatNode row",
    ):
        DjangoSchema(query=query, config=strawberry_config(), types=[cat])


# ---------------------------------------------------------------------------
# Consumer resolve_nodes override + SyncMisuseError pass-through
# ---------------------------------------------------------------------------


@pytest.mark.django_db
def test_sync_refetch_async_resolve_node_error_is_a_sync_misuse_error() -> None:
    """The error a sync refetch raises for an async ``resolve_node`` is a ``SyncMisuseError``.

    The message naming the override, its path and the null row are pinned live by
    ``examples/fakeshop/test_query/test_node_refetch_api.py::test_sync_refetch_refuses_an_async_consumer_resolve_node``;
    this row keeps the exception class the wire envelope does not carry.
    """
    services.seed_data(1)

    class AsyncCategoryNode(DjangoType):
        class Meta:
            model = Category
            fields = ("id", "name")
            interfaces = (relay.Node,)
            name = "CategoryNode"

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
        AsyncCategoryNode | None,
        DjangoNodeField(AsyncCategoryNode),
    )
    row = Category.objects.order_by("pk").first()
    assert row is not None
    result = schema.execute_sync(
        _CATEGORY_QUERY,
        variable_values={"id": _gid("products.category", saved_pk(row))},
    )
    assert result.errors is not None
    assert isinstance(result.errors[0].original_error, SyncMisuseError)


@pytest.mark.django_db(transaction=True)
async def test_node_sync_operation_inside_an_event_loop_never_calls_async_resolve_node() -> None:
    """``execute_sync`` under a running loop refuses before the override is called.

    Masking is off because the subject is the typed error itself.
    """
    await sync_to_async(services.seed_data)(1)
    calls: list[str] = []

    async def _no_row() -> None:
        return None

    class AsyncCategoryNode(DjangoType):
        class Meta:
            model = Category
            fields = ("id", "name")
            interfaces = (relay.Node,)
            name = "CategoryNode"

        @classmethod
        def resolve_node(
            cls,
            node_id: str,
            *,
            info: strawberry.Info,
            required: bool = False,
        ) -> Awaitable[None]:
            del cls, info, required
            calls.append(node_id)
            return _no_row()

    @strawberry.type
    class Query:
        category: AsyncCategoryNode | None = DjangoNodeField(AsyncCategoryNode)

    await sync_to_async(finalize_django_types)()
    schema = DjangoSchema(query=Query, error_policy=ErrorPolicy(enabled=False))
    row = await Category.objects.order_by("pk").afirst()
    assert row is not None

    result = schema.execute_sync(
        _CATEGORY_QUERY,
        variable_values={"id": _gid("products.category", saved_pk(row))},
    )

    assert result.errors is not None
    assert isinstance(result.errors[0].original_error, SyncMisuseError)
    assert "await schema.execute" in str(result.errors[0])
    assert result.data == {"category": None}
    assert calls == []


def _recording_category(hook: str, calls: list[object]) -> type[DjangoType]:
    """A ``CategoryNode`` whose synchronous ``hook`` override records its ids and answers rows."""

    def _resolve_node(
        _cls: type[DjangoType],
        node_id: str,
        *,
        info: strawberry.Info,
        required: bool = False,
    ) -> Category:
        del info, required
        calls.append(node_id)
        return Category(pk=int(node_id), name="own")

    def _resolve_nodes(
        _cls: type[DjangoType],
        *,
        info: strawberry.Info,
        node_ids: Iterable[str],
        required: bool = False,
    ) -> list[Category]:
        del info, required
        calls.append(list(node_ids))
        return [Category(pk=int(node_id), name="own") for node_id in node_ids]

    override = {
        "resolve_node": classmethod(_resolve_node),
        "resolve_nodes": classmethod(_resolve_nodes),
    }[hook]
    return make_django_type(
        "CategoryNode",
        Category,
        ("id", "name"),
        namespace_extra={hook: override},
    )


@pytest.mark.parametrize("hook", ["resolve_node", "resolve_nodes"])
async def test_node_under_a_plain_sync_operation_inside_an_event_loop_answers_a_value(
    hook: str,
) -> None:
    """``node`` returns a synchronous override's answer itself, not a coroutine of it.

    ``strawberry.Schema.execute_sync`` binds no mode, so inside a running loop the field reads
    the operation as asynchronous, yet the executor awaits nothing it returns.
    """
    calls: list[object] = []
    category = _recording_category(hook, calls)
    schema = await sync_to_async(_schema_with)(
        "category",
        category | None,
        DjangoNodeField(category),
    )

    result = schema.execute_sync(
        _CATEGORY_QUERY,
        variable_values={"id": _gid("products.category", 1)},
    )

    assert result.errors is None
    assert result.data == {"category": {"name": "own"}}
    assert calls == ["1" if hook == "resolve_node" else ["1"]]


def _recording_root_schema(hook: str, calls: list[object]) -> DjangoSchema:
    """``category`` / ``categories`` over a ``_recording_category``, with masking off.

    Unmasked because the subject is the typed error itself.
    """
    category = _recording_category(hook, calls)

    @strawberry.type
    class Query:
        category: relay.Node | None = DjangoNodeField()
        categories: list[relay.Node | None] = DjangoNodesField()

    finalize_django_types()
    return DjangoSchema(
        query=Query,
        types=[category],
        error_policy=ErrorPolicy(enabled=False),
    )


@pytest.mark.parametrize("root", ["category(id: $id)", "categories(ids: [$id])"])
def test_a_refused_id_keeps_the_configuration_error_that_refused_it(root: str) -> None:
    """The ``GLOBALID_INVALID`` error's cause is the ``ConfigurationError`` whose text it carries."""
    schema = _recording_root_schema("resolve_nodes", [])

    result = schema.execute_sync(
        f"query ($id: ID!) {{ {root} {{ id }} }}",
        variable_values={"id": "not-base64"},
    )

    assert result.errors is not None
    refusal = result.errors[0].original_error
    assert refusal is not None
    cause = refusal.__cause__
    assert isinstance(cause, ConfigurationError)
    assert str(refusal) == f"Invalid GlobalID: {cause}"


@pytest.mark.parametrize("hook", ["resolve_node", "resolve_nodes"])
async def test_a_key_its_column_cannot_hold_is_null_without_asking_the_execution_mode(
    hook: str,
) -> None:
    """Inside a running loop ``DjangoSchema.execute_sync`` still answers what calls no override."""
    calls: list[object] = []
    schema = await sync_to_async(_recording_root_schema)(hook, calls)

    result = schema.execute_sync(
        "query ($id: ID!) { category(id: $id) { id } }",
        variable_values={"id": _gid("products.category", "abc")},
    )

    assert (result.data, result.errors) == ({"category": None}, None)
    assert calls == []


@pytest.mark.parametrize("hook", ["resolve_node", "resolve_nodes"])
@pytest.mark.parametrize("root", ["category(id: $id)", "categories(ids: [$id])"])
async def test_a_sync_operation_inside_an_event_loop_never_calls_a_synchronous_override(
    root: str,
    hook: str,
) -> None:
    """The mode is asked, and the operation refused, before an override that needs no loop."""
    calls: list[object] = []
    schema = await sync_to_async(_recording_root_schema)(hook, calls)

    result = schema.execute_sync(
        f"query ($id: ID!) {{ {root} {{ id }} }}",
        variable_values={"id": _gid("products.category", 1)},
    )

    assert result.errors is not None
    assert isinstance(result.errors[0].original_error, SyncMisuseError)
    assert "await schema.execute" in str(result.errors[0])
    assert calls == []


@pytest.mark.django_db
def test_sync_batch_refetch_async_resolve_nodes_error_is_a_sync_misuse_error() -> None:
    """The error a sync batch refetch raises for an async ``resolve_nodes`` is a ``SyncMisuseError``.

    The message naming the override, its path and the null ``data`` are pinned live by
    ``examples/fakeshop/test_query/test_node_refetch_api.py::test_sync_batch_refetch_refuses_an_async_consumer_resolve_nodes``;
    this row keeps the exception class the wire envelope does not carry.
    """
    services.seed_data(1)

    class AsyncCategoryNode(DjangoType):
        class Meta:
            model = Category
            fields = ("id", "name")
            interfaces = (relay.Node,)
            name = "CategoryNode"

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
        list[AsyncCategoryNode | None],
        DjangoNodesField(AsyncCategoryNode),
    )
    row = Category.objects.order_by("pk").first()
    assert row is not None
    result = schema.execute_sync(
        _CATEGORIES_QUERY,
        variable_values={"ids": [_gid("products.category", saved_pk(row))]},
    )
    assert result.errors is not None
    assert isinstance(result.errors[0].original_error, SyncMisuseError)


@pytest.mark.django_db
def test_sync_refetch_async_get_queryset_error_is_a_sync_misuse_error() -> None:
    """The error an async ``get_queryset`` raises under a sync refetch is a ``SyncMisuseError``.

    The message, the null row and the absent ``GLOBALID_INVALID`` code (spec-032
    Decision 5: no dispatch runs inside the id-error conversion) are
    pinned live by
    ``examples/fakeshop/test_query/test_node_refetch_api.py::test_sync_refetch_reports_an_async_get_queryset_as_misuse_not_an_invalid_id``;
    this row keeps the exception class the wire envelope does not carry.
    """
    services.seed_data(1)

    async def _async_get_queryset(
        _cls: type[DjangoType],
        queryset: QuerySet[Category],
        _info: object,
        **_kwargs: object,
    ) -> QuerySet[Category]:
        return queryset

    async_category_node = make_django_type(
        "AsyncCategoryNode",
        Category,
        ("id", "name"),
        meta_extra={"name": "CategoryNode"},
        namespace_extra={"get_queryset": classmethod(_async_get_queryset)},
    )
    schema = _schema_with(
        "category",
        async_category_node | None,
        DjangoNodeField(async_category_node),
    )
    row = Category.objects.order_by("pk").first()
    assert row is not None
    result = schema.execute_sync(
        _CATEGORY_QUERY,
        variable_values={"id": _gid("products.category", saved_pk(row))},
    )
    assert result.errors is not None
    assert isinstance(result.errors[0].original_error, SyncMisuseError)


@pytest.mark.django_db
def test_sync_node_path_builds_no_owner_name(monkeypatch: pytest.MonkeyPatch) -> None:
    """Sync node(s) success paths skip the error-only owner-name build.

    ``reject_async_in_sync_context`` reads ``owner`` only on the raise path, so
    ``relay.py::_settled``, which both fields run, hands it the type's own ``__name__``:
    one sync single refetch plus one sync batch refetch build zero owner names.
    The spy replaces ``relay.py``'s ``introspection`` reference alone (other subsystems
    name eagerly on their own paths), and the ``SyncMisuseError`` rows still pin
    the raise path.
    """
    services.seed_data(1)
    category_node = _make_node_type("CategoryNode")
    single_schema = _schema_with(
        "category",
        category_node | None,
        DjangoNodeField(category_node),
    )
    batch_schema = _schema_with(
        "categories",
        list[category_node | None],
        DjangoNodesField(category_node),
    )
    row = Category.objects.order_by("pk").first()
    assert row is not None
    gid = _gid("products.category", row.pk)

    calls: list[object] = []

    class _CountingIntrospection:
        """Delegate every introspection read while counting ``name`` calls."""

        def __getattr__(self, attr: str) -> object:
            return read_attr(real_introspection, attr)

        def name(self, obj: object) -> str:
            calls.append(obj)
            return real_introspection.name(obj)

    monkeypatch.setattr(relay_module, "introspection", _CountingIntrospection())
    single = single_schema.execute_sync(_CATEGORY_QUERY, variable_values={"id": gid})
    assert single.errors is None
    batch = batch_schema.execute_sync(_CATEGORIES_QUERY, variable_values={"ids": [gid, gid]})
    assert batch.errors is None
    assert calls == []


# ---------------------------------------------------------------------------
# Public surface
# ---------------------------------------------------------------------------


def test_public_exports() -> None:
    """``DjangoNodeField`` / ``DjangoNodesField`` are importable package-root exports."""
    assert django_strawberry_framework.DjangoNodeField is DjangoNodeField
    assert django_strawberry_framework.DjangoNodesField is DjangoNodesField
    assert "DjangoNodeField" in django_strawberry_framework.__all__
    assert "DjangoNodesField" in django_strawberry_framework.__all__

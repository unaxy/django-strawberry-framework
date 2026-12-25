"""Public Relay helper tests for global_id_for and decode_global_id.

Construction-time and throwaway-strategy residue of
``django_strawberry_framework/testing/relay.py``. Live siblings:

- default ``model``-strategy mint equals the wire id:
  ``examples/fakeshop/test_query/test_library_api.py::test_library_relay_node_global_id_round_trips``
- secondary model-label emit + ``node(id:)`` refetch as the primary:
  ``examples/fakeshop/test_query/test_library_api.py::test_secondary_book_global_id_refetches_as_primary_book_type_over_http``
- ``type``-strategy mint equals the id each holder type emits:
  ``examples/fakeshop/test_query/test_node_refetch_api.py::test_global_id_for_mints_the_type_name_id_each_type_emits``
- ``type+model``-strategy mint equals the emitted id:
  ``examples/fakeshop/test_query/test_globalid_filter_strategies_api.py::test_global_id_for_mints_the_type_plus_model_id_the_type_emits``
- Minting IDs under a type-renaming converter:
  ``examples/fakeshop/test_query/test_globalid_naming_api.py::test_connection_edge_and_nested_relation_ids_carry_the_published_name``

What stays here has no fakeshop wire: the schema-less spelling beside the
``schema=`` one under a renaming converter, ``callable`` / ``custom`` /
unfinalized / non-Node / stale-registry / non-class refusals, the
stamped-but-unfinalized gate, the schema-less decode of a GraphQL name two
Relay types share, the ``decode_global_id`` identity re-export,
and int/str/UUID round-trips through the helper (kanban UUID types are
non-Relay).
"""

import uuid
from collections.abc import Callable
from typing import TYPE_CHECKING, NoReturn

import pytest
import strawberry
from apps.products import services
from apps.products.models import Category, Item
from django.db import models
from strawberry import relay
from strawberry.schema.name_converter import NameConverter

from django_strawberry_framework import DjangoType, finalize_django_types, strawberry_config
from django_strawberry_framework.exceptions import ConfigurationError
from django_strawberry_framework.registry import registry
from django_strawberry_framework.testing import relay as testing_relay
from django_strawberry_framework.testing.relay import decode_global_id, global_id_for
from django_strawberry_framework.types import relay as types_relay
from tests._idioms import ApiPrefix, json_at, saved_pk

if TYPE_CHECKING:
    from django_strawberry_framework.types.definition import GlobalIDStrategy


pytestmark = pytest.mark.usefixtures("isolate_global_registry")


def _make_node_type(
    name: str,
    *,
    model: type[models.Model] = Category,
    strategy: "GlobalIDStrategy | None" = None,
    interfaces: tuple[type, ...] = (relay.Node,),
    primary: bool = False,
) -> type[DjangoType]:
    """Build a (by default Relay-Node-shaped) ``DjangoType`` over ``model``."""
    meta_attrs: dict[str, object] = {"model": model, "fields": ("id", "name"), "name": name}
    if interfaces:
        meta_attrs["interfaces"] = interfaces
    if strategy is not None:
        meta_attrs["globalid_strategy"] = strategy
    if primary:
        meta_attrs["primary"] = True
    node_type = type(name, (DjangoType,), {"Meta": type("Meta", (), meta_attrs)})
    assert issubclass(node_type, DjangoType)
    return node_type


def _schema_with_row(
    node_type: type,
    model: type[models.Model],
    *,
    converter: NameConverter | None = None,
) -> strawberry.Schema:
    """Finalize, then build a schema exposing ``row`` -> the lowest-pk instance."""

    def row() -> models.Model | None:
        return model._default_manager.order_by("pk").first()

    query_cls = strawberry.type(
        type("Query", (), {"row": strawberry.field(resolver=row, graphql_type=node_type)}),
    )
    finalize_django_types()
    config = strawberry_config(name_converter=converter or NameConverter())
    return strawberry.Schema(query=query_cls, config=config)


_ROW_ID_QUERY = "{ row { id } }"


# ---------------------------------------------------------------------------
# global_id_for - the ``schema=`` mint under a type-renaming converter
# ---------------------------------------------------------------------------


@pytest.mark.django_db
def test_global_id_for_type_strategy_with_schema_mints_the_published_name() -> None:
    """Under a renaming converter, ``schema=`` mints the live id; schema-less keeps the default spelling."""
    services.seed_data(1)
    category_node = _make_node_type("CategoryNode", strategy="type")
    schema = _schema_with_row(category_node, Category, converter=ApiPrefix())
    row = Category.objects.order_by("pk").first()
    assert row is not None
    result = schema.execute_sync(_ROW_ID_QUERY)
    assert result.errors is None
    assert result.data is not None
    live_id = json_at(result.data, "row", "id")
    assert isinstance(live_id, str)

    assert live_id == global_id_for(category_node, saved_pk(row), schema=schema)
    assert relay.GlobalID.from_id(live_id).type_name == "ApiCategoryNode"
    assert global_id_for(category_node, saved_pk(row)) == str(
        relay.GlobalID("CategoryNode", str(saved_pk(row))),
    )
    assert decode_global_id(live_id, schema=schema) == (category_node, str(saved_pk(row)))


def test_global_id_for_model_label_strategy_ignores_the_schema() -> None:
    """A model-label payload is the same with or without ``schema=``."""
    category_node = _make_node_type("CategoryNode", strategy="type+model")
    schema = _schema_with_row(category_node, Category, converter=ApiPrefix())
    assert global_id_for(category_node, 5, schema=schema) == global_id_for(category_node, 5)


def test_global_id_for_type_strategy_refuses_a_schema_not_publishing_the_type() -> None:
    """``schema=`` must publish the type; a schema that does not is a ``ConfigurationError``."""
    category_node = _make_node_type("CategoryNode", strategy="type")
    item_node = _make_node_type("ItemNode", model=Item, strategy="type")
    schema = _schema_with_row(category_node, Category, converter=ApiPrefix())
    with pytest.raises(
        ConfigurationError,
        match="ItemNode is not published as a Relay-Node object type by the given schema",
    ):
        global_id_for(item_node, 1, schema=schema)


# ---------------------------------------------------------------------------
# global_id_for - the four raise branches
# ---------------------------------------------------------------------------


def _callable_strategy_type() -> type[DjangoType]:
    """A Relay type whose ``Meta.globalid_strategy`` is a consumer callable."""

    def _encoder(_type_cls: type[DjangoType], _model: type[models.Model], _root: object) -> str:
        return "products.category"

    return _make_node_type("CategoryNode", strategy=_encoder)


def _custom_override_type() -> type[DjangoType]:
    """A Relay type with a consumer ``resolve_typename`` override (stamped ``custom``)."""

    class CategoryNode(DjangoType):
        class Meta:
            model = Category
            fields = ("id", "name")
            interfaces = (relay.Node,)

        @classmethod
        def resolve_typename(cls, _root: object, _info: strawberry.Info[object, object]) -> str:
            return "ConsumerOwned"

    return CategoryNode


@pytest.mark.parametrize(
    ("build_type", "expected_classification"),
    [(_callable_strategy_type, "callable"), (_custom_override_type, "custom")],
    ids=["callable", "custom"],
)
def test_global_id_for_callable_or_custom_raises(
    build_type: Callable[[], type[DjangoType]],
    expected_classification: str,
) -> None:
    """``callable`` / ``custom`` encoders need a live root -> raise."""
    type_cls = build_type()
    finalize_django_types()
    definition = type_cls.__django_strawberry_definition__
    assert definition.effective_globalid_strategy == expected_classification
    with pytest.raises(ConfigurationError) as excinfo:
        global_id_for(type_cls, 1)
    message = str(excinfo.value)
    assert "global_id_for" in message
    assert "live root" in message
    assert repr(expected_classification) in message


def test_global_id_for_unfinalized_raises() -> None:
    """A Relay-shaped type defined but never finalized raises finalize-first."""
    type_cls = _make_node_type("CategoryNode")
    with pytest.raises(ConfigurationError) as excinfo:
        global_id_for(type_cls, 1)
    message = str(excinfo.value)
    assert "CategoryNode" in message
    assert "finalize_django_types()" in message
    assert "first (directly, or by importing a schema module that calls it)" in message


def test_global_id_for_non_node_raises() -> None:
    """A finalized non-Relay DjangoType receives its own typed refusal."""
    type_cls = _make_node_type("CategoryType", interfaces=())
    finalize_django_types()
    assert type_cls.__django_strawberry_definition__.finalized is True
    with pytest.raises(ConfigurationError) as excinfo:
        global_id_for(type_cls, 1)
    assert excinfo.type is ConfigurationError
    assert str(excinfo.value) == (
        "global_id_for: CategoryType requires a Relay-Node-shaped type; "
        "add `relay.Node` to `Meta.interfaces` or inherit `relay.Node` directly."
    )


def test_global_id_for_a_plain_class_raises() -> None:
    """A plain class, no ``DjangoType`` at all, receives its own typed refusal."""
    with pytest.raises(ConfigurationError) as excinfo:
        global_id_for(object, 1)
    assert excinfo.type is ConfigurationError
    assert str(excinfo.value) == (
        "global_id_for: <class 'object'> is not a registered DjangoType subclass; "
        "pass the DjangoType class whose emitted id you want to mint."
    )


def test_global_id_for_instance_probe_raises_typed_refusal() -> None:
    """An instance passed where its class belongs refuses typed, never via its repr.

    A bare instance (fields never set) carries a dataclass ``repr`` that reads the
    unset fields and raises ``AttributeError``; the refusal must name the probe by
    kind instead of detonating on its representation.
    """
    # Probe through untyped aliases: the runtime refusal for values the annotations
    # rightly exclude is the point; no suppression growth buys that here.
    mint_untyped: Callable[..., str] = global_id_for
    node_type = _make_node_type("CategoryNode", primary=True)
    finalize_django_types()
    bare = object.__new__(node_type)
    with pytest.raises(ConfigurationError) as excinfo:
        mint_untyped(bare, 1)
    assert excinfo.type is ConfigurationError
    assert "a CategoryNode instance is not a registered DjangoType subclass" in str(excinfo.value)


@pytest.mark.parametrize(
    "bad_schema",
    [
        "nope",
        7,
        object(),
        type("Query", (), {}),
    ],
    ids=[
        "str",
        "int",
        "object",
        "class",
    ],
)
def test_global_id_for_non_schema_schema_raises_typed_refusal(bad_schema: object) -> None:
    """``schema=`` that is no strawberry Schema publishes nothing and refuses typed."""
    mint_untyped: Callable[..., str] = global_id_for
    node_type = _make_node_type("CategoryNode", strategy="type")
    finalize_django_types()
    with pytest.raises(
        ConfigurationError,
        match="is not published as a Relay-Node object type by the given schema",
    ):
        mint_untyped(node_type, 1, schema=bad_schema)


@pytest.mark.parametrize(
    "bad_schema",
    ["nope", type("Query", (), {})],
    ids=["str", "class"],
)
def test_decode_global_id_non_schema_schema_raises_typed_refusal(bad_schema: object) -> None:
    """``schema=`` that is no strawberry Schema refuses typed on the decode side too.

    ``decode_global_id`` reaches this refusal through
    ``types/relay.py::node_definition_for_published_name`` (its ``schema``
    parameter is widened to ``object`` for exactly this probe), so the guard is
    pinned at that owner seam.
    """
    _make_node_type("CategoryNode", strategy="type")
    finalize_django_types()
    with pytest.raises(ConfigurationError, match="schema= must be a strawberry Schema"):
        types_relay.node_definition_for_published_name(bad_schema, "CategoryNode")


def test_global_id_for_rejects_stale_definitions() -> None:
    """Only a type the active registry holds may mint a GlobalID."""
    type_cls = _make_node_type("CategoryNode")
    finalize_django_types()
    registry.clear()
    with pytest.raises(ConfigurationError, match="not a registered DjangoType subclass"):
        global_id_for(type_cls, 1)


def test_global_id_for_strategy_stamped_but_unfinalized_raises(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A strategy stamp alone does not let an unfinalized type mint an ID."""
    category_node = _make_node_type("CategoryNode")

    def _boom(*_args: object, **_kwargs: object) -> NoReturn:
        raise RuntimeError("phase-3 boom")

    monkeypatch.setattr(strawberry, "type", _boom)
    with pytest.raises(RuntimeError, match="phase-3 boom"):
        finalize_django_types()

    definition = category_node.__django_strawberry_definition__
    assert definition.effective_globalid_strategy == "model"
    assert definition.finalized is False

    with pytest.raises(ConfigurationError) as excinfo:
        global_id_for(category_node, 1)
    message = str(excinfo.value)
    assert "CategoryNode" in message
    assert "finalize_django_types()" in message


# ---------------------------------------------------------------------------
# Public decoder identity and ID round-trips
# ---------------------------------------------------------------------------


def test_public_decode_round_trip_primary_and_type_name() -> None:
    """Round-trip identity for a lone model-label type and a ``type``-strategy type."""
    model_type = _make_node_type("CategoryNode")
    type_type = _make_node_type("ItemNode", model=Item, strategy="type")
    finalize_django_types()
    assert decode_global_id(global_id_for(model_type, 7)) == (model_type, "7")
    assert decode_global_id(global_id_for(type_type, 7)) == (type_type, "7")
    # The public name IS the internal dispatch (re-export, not a wrapper).
    assert testing_relay.decode_global_id is types_relay.decode_global_id


def test_schema_less_type_name_decode_of_a_shared_name_is_ambiguous() -> None:
    """Two Relay types sharing one GraphQL name: only the publishing schema decodes the id back."""
    item_node = _make_node_type("SharedNode", model=Item, strategy="type")
    _make_node_type("SharedNode", strategy="type")
    schema = _schema_with_row(item_node, Item)
    gid = global_id_for(item_node, 4)
    assert gid == global_id_for(item_node, 4, schema=schema)
    assert decode_global_id(gid, schema=schema) == (item_node, "4")
    with pytest.raises(ConfigurationError, match="ambiguous across multiple Relay-Node"):
        decode_global_id(gid)


@pytest.mark.parametrize(
    "pk",
    [10, "slug-abc-123", uuid.UUID("12345678-1234-5678-1234-567812345678")],
    ids=["int", "str", "uuid"],
)
def test_global_id_for_accepts_various_id_types_and_round_trips(pk: int | str | uuid.UUID) -> None:
    """Each supported id type round-trips through both text and parsed GlobalID decoders."""
    category_node = _make_node_type("CategoryNode")
    finalize_django_types()
    gid = global_id_for(category_node, pk)
    assert decode_global_id(gid) == (category_node, str(pk))
    assert decode_global_id(relay.GlobalID.from_id(gid)) == (category_node, str(pk))

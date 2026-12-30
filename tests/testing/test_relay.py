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

This module holds the rest: the schema-less spelling beside the ``schema=``
one under a renaming converter, a model label unchanged by ``schema=`` and
minted for a class name GraphQL does not allow, every refusal of
``global_id_for``, a model-label and a type-name round trip, str and UUID ids,
and the identity of the re-exported ``decode_global_id``.
The decoder's own rows are in ``tests/types/test_relay_interfaces.py``.
"""

import uuid
from collections.abc import Callable
from typing import TYPE_CHECKING, NoReturn

import pytest
import strawberry
from apps.products.models import Category, Item
from django.db import models
from strawberry import relay

from django_strawberry_framework import DjangoType, finalize_django_types, strawberry_config
from django_strawberry_framework.exceptions import ConfigurationError
from django_strawberry_framework.registry import registry
from django_strawberry_framework.testing import relay as testing_relay
from django_strawberry_framework.testing.relay import decode_global_id, global_id_for
from django_strawberry_framework.types import relay as types_relay
from tests._idioms import ApiPrefix

if TYPE_CHECKING:
    from django_strawberry_framework.types.definition import GlobalIDStrategy


pytestmark = pytest.mark.usefixtures("isolate_global_registry")


def _make_node_type(
    name: str,
    *,
    model: type[models.Model] = Category,
    strategy: "GlobalIDStrategy | None" = None,
    interfaces: tuple[type, ...] = (relay.Node,),
) -> type[DjangoType]:
    """Build a (by default Relay-Node-shaped) ``DjangoType`` over ``model``."""
    meta_attrs: dict[str, object] = {"model": model, "fields": ("id", "name"), "name": name}
    if interfaces:
        meta_attrs["interfaces"] = interfaces
    if strategy is not None:
        meta_attrs["globalid_strategy"] = strategy
    node_type = type(name, (DjangoType,), {"Meta": type("Meta", (), meta_attrs)})
    assert issubclass(node_type, DjangoType)
    return node_type


def _prefixed_schema(node_type: type) -> strawberry.Schema:
    """Finalize, then build a schema publishing ``node_type`` as ``Api<name>``."""
    finalize_django_types()
    field: object = strawberry.field(resolver=lambda: None, graphql_type=node_type | None)
    query_cls = strawberry.type(type("Query", (), {"row": field}))
    return strawberry.Schema(query=query_cls, config=strawberry_config(name_converter=ApiPrefix()))


# ---------------------------------------------------------------------------
# global_id_for - published names and model labels
# ---------------------------------------------------------------------------


def test_global_id_for_type_strategy_with_schema_mints_the_published_name() -> None:
    """Under a renaming converter, ``schema=`` mints the published name; schema-less keeps the default."""
    category_node = _make_node_type("CategoryNode", strategy="type")
    # A second type of that name, which the schema does not publish, changes no answer below.
    _make_node_type("CategoryNode", model=Item, strategy="type")
    schema = _prefixed_schema(category_node)
    published_id = global_id_for(category_node, 7, schema=schema)
    assert published_id == str(relay.GlobalID("ApiCategoryNode", "7"))
    assert global_id_for(category_node, 7) == str(relay.GlobalID("CategoryNode", "7"))
    assert decode_global_id(published_id, schema=schema) == (category_node, "7")


def test_global_id_for_model_label_strategy_ignores_the_schema() -> None:
    """A model-label payload is the same with or without ``schema=``."""
    category_node = _make_node_type("CategoryNode", strategy="type+model")
    schema = _prefixed_schema(category_node)
    label_id = str(relay.GlobalID("products.category", "5"))
    assert global_id_for(category_node, 5, schema=schema) == label_id
    assert global_id_for(category_node, 5) == label_id


def test_global_id_for_model_label_needs_no_graphql_class_name() -> None:
    """A model-label id is minted for a type whose class name GraphQL does not allow."""

    class _Meta:
        model = Category
        fields = ("id", "name")
        interfaces = (relay.Node,)

    category_node = type("Cat\u00e9gorieNode", (DjangoType,), {"Meta": _Meta})
    finalize_django_types()
    assert global_id_for(category_node, 5) == str(relay.GlobalID("products.category", "5"))


def test_global_id_for_type_strategy_refuses_a_schema_not_publishing_the_type() -> None:
    """``schema=`` must publish the type; a schema that does not is a ``ConfigurationError``."""
    category_node = _make_node_type("CategoryNode", strategy="type")
    item_node = _make_node_type("ItemNode", model=Item, strategy="type")
    schema = _prefixed_schema(category_node)
    with pytest.raises(
        ConfigurationError,
        match="ItemNode is not published as a Relay-Node object type by the given schema",
    ):
        global_id_for(item_node, 1, schema=schema)


# ---------------------------------------------------------------------------
# global_id_for - refusals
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


@pytest.mark.parametrize(
    "pk",
    ["slug-abc-123", uuid.UUID("12345678-1234-5678-1234-567812345678")],
    ids=["str", "uuid"],
)
def test_global_id_for_accepts_various_id_types_and_round_trips(pk: str | uuid.UUID) -> None:
    """A string and a UUID id are minted as their text."""
    category_node = _make_node_type("CategoryNode")
    finalize_django_types()
    assert decode_global_id(global_id_for(category_node, pk)) == (category_node, str(pk))

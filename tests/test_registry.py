"""TypeRegistry and finalization tests for lookups, primaries, lifecycle callbacks, retries, and reset.

Package-side TypeRegistry / finalize lifecycle. A live ``/graphql/`` request
cannot observe map identity, ``clear`` teardown order, pending sentinels,
what a phase-1 or phase-3 failure leaves, or a ``ConfigurationError`` raised before any
schema exists. Rungs 1-3 would only wrap those internals in a GraphQL type,
which is not a consumer contract.

Wire-reachable consequences live elsewhere:

- composed type publication:
  ``examples/fakeshop/test_query/test_schema_composition_api.py``;
- Relay ``node(id:)`` / ``nodes(ids:)`` refetch:
  ``examples/fakeshop/test_query/test_library_api.py``
  (``test_node_refetch_genre``, ``test_nodes_batch_mixed_types_order_and_null``,
  ``test_node_malformed_id_live``). None of those ids reaches
  ``definition_for_graphql_name``, which a request asks only for a type name
  its schema publishes nothing under; its definition-object identity,
  Relay-only scan, ``Meta.name`` key, miss, and ambiguity stay here;
- ``Meta.name`` on a published type (SDL, not the registry lookup):
  ``test_library_api.py::test_public_patron_exclude_deny_list_shapes_type_and_resolves``.

DjangoType-wrapper collision and enum-caching through
``convert_choices_to_enum`` live in ``tests/types/test_base.py`` and
``tests/types/test_converters.py``. Finalize audit-success lives in
``tests/types/test_definition_order.py``.
"""

import functools
from collections.abc import Callable, Iterator
from enum import Enum
from types import SimpleNamespace
from typing import TYPE_CHECKING, NoReturn, ParamSpec, TypeVar

import pytest
import strawberry
from apps.products.models import Category, Item, Property
from django.db import models
from strawberry import relay
from strawberry.exceptions import StrawberryException

from django_strawberry_framework import DjangoType, finalize_django_types
from django_strawberry_framework.connection import _connection_type_for
from django_strawberry_framework.exceptions import ConfigurationError
from django_strawberry_framework.registry import (
    TypeRegistry,
    _subsystem_clears,
    iter_subsystem_clears,
    register_subsystem_clear,
    registry,
)
from django_strawberry_framework.types import finalizer as finalizer_module
from django_strawberry_framework.types.relations import PendingRelationAnnotation
from django_strawberry_framework.types.resolvers import _attach_generated_resolvers
from tests._connection_field_schemas import _make_node_type
from tests._idioms import as_django_type, definition_raises
from tests._soft_dependency import blocked_modules

if TYPE_CHECKING:
    from django_strawberry_framework.types.definition import DjangoTypeDefinition


def _as_definition(stand_in: object) -> "DjangoTypeDefinition":
    """Hand a stand-in definition to ``register``, which takes a ``DjangoTypeDefinition``."""
    # basedpyright: a namespace holding ``origin`` and ``model``, the two attributes ``register``
    # and the lookups read; ``register`` types the parameter as DjangoTypeDefinition
    return stand_in  # pyright: ignore[reportReturnType]


def _register(
    target: TypeRegistry,
    model: type[models.Model],
    type_cls: type[DjangoType],
    *,
    primary: bool = False,
) -> "DjangoTypeDefinition":
    """Register a stand-in definition of ``type_cls`` for ``model`` and return it."""
    definition = _as_definition(SimpleNamespace(origin=type_cls, model=model))
    target.register(definition, primary=primary)
    return definition


def _stub_type(name: str) -> type[DjangoType]:
    """Return a fresh bare stand-in class named ``name``."""
    return as_django_type(type(name, (), {}))


def _category_type() -> type[DjangoType]:
    """Declare a fresh ``CategoryType`` over ``Category`` with ``id`` and ``name``."""

    class CategoryType(DjangoType):
        class Meta:
            model = Category
            fields = ("id", "name")

    return CategoryType


@pytest.fixture
def fresh_registry() -> TypeRegistry:
    """Return a fresh registry instance per test (the global one is shared)."""
    return TypeRegistry()


@pytest.fixture(autouse=True)
def _isolate_global_registry() -> Iterator[None]:
    """Clear the global registry on entry/exit so tests touching it don't leak."""
    registry.clear()
    yield
    registry.clear()


@pytest.fixture
def item_type() -> type[DjangoType]:
    """Return a fresh bare ``ItemType`` stand-in per test."""
    return _stub_type("ItemType")


@pytest.fixture
def category_type() -> type[DjangoType]:
    """Return a fresh bare ``CategoryType`` stand-in per test."""
    return _stub_type("CategoryType")


# ---------------------------------------------------------------------------
# ``definition_for_graphql_name`` (spec-031 Decision 8): a unique
# ``graphql_type_name`` lookup over Relay-Node definitions only, raising
# ``ConfigurationError`` on miss / ambiguity.
# ---------------------------------------------------------------------------


def test_definition_for_graphql_name_returns_match() -> None:
    """A registered Relay-Node type's ``graphql_type_name`` resolves to its definition.

    Registry lifecycle: definition-object identity, which no live request can show. Live sibling, an
    id decoded through this lookup because its schema does not publish the type:
    ``examples/fakeshop/test_query/test_globalid_naming_api.py::test_typed_mismatch_names_an_unpublished_type_by_its_own_spelling``
    """

    class ItemNode(DjangoType):
        class Meta:
            model = Item
            fields = ("id", "name")
            interfaces = (relay.Node,)

    finalize_django_types()
    definition = ItemNode.__django_strawberry_definition__
    assert registry.definition_for_graphql_name("ItemNode") is definition


def test_definition_for_graphql_name_honors_meta_name() -> None:
    """The lookup keys on ``graphql_type_name`` (``Meta.name``), not ``type_cls.__name__``.

    Registry lifecycle: the decode key is ``graphql_type_name``, not ``__name__``. SDL
    ``Meta.name`` is live as
    ``test_library_api.py::test_public_patron_exclude_deny_list_shapes_type_and_resolves``;
    this row pins the registry lookup the wire cannot name.
    """

    class ItemNode(DjangoType):
        class Meta:
            model = Item
            fields = ("id", "name")
            interfaces = (relay.Node,)
            name = "Item"

    finalize_django_types()
    definition = ItemNode.__django_strawberry_definition__
    assert registry.definition_for_graphql_name("Item") is definition
    # The class name is NOT a valid key - only ``graphql_type_name`` is.
    with pytest.raises(ConfigurationError):
        registry.definition_for_graphql_name("ItemNode")


def test_definition_for_graphql_name_ignores_non_relay_definitions() -> None:
    """A non-Relay-Node DjangoType with a matching name is ignored (Relay-only scan).

    Registry lifecycle: Relay-only scan. A non-Node type is invisible to this lookup even when the
    GraphQL name matches. Live, an id naming the non-Relay ``BranchType`` is refused in the words an
    unknown name gets, so ``GLOBALID_INVALID`` would not distinguish the two.
    """

    class ItemPlain(DjangoType):
        class Meta:
            model = Item
            fields = ("id", "name")

    assert registry.get(Item) is ItemPlain

    finalize_django_types()
    # The only candidate named ``ItemPlain`` is non-Relay, so the lookup misses.
    with pytest.raises(ConfigurationError, match="ItemPlain"):
        registry.definition_for_graphql_name("ItemPlain")


def test_definition_for_graphql_name_unknown_raises() -> None:
    """An unregistered GraphQL type name raises ``ConfigurationError`` naming it.

    Registry lifecycle: over the wire this miss is ``GLOBALID_INVALID``, the code a malformed
    ``node(id:)`` id gets too.
    """

    class ItemNode(DjangoType):
        class Meta:
            model = Item
            fields = ("id", "name")
            interfaces = (relay.Node,)

    assert registry.get(Item) is ItemNode

    finalize_django_types()
    with pytest.raises(ConfigurationError, match="Nonexistent"):
        registry.definition_for_graphql_name("Nonexistent")


def test_definition_for_graphql_name_ambiguous_raises() -> None:
    """Two Relay-Node definitions sharing one ``graphql_type_name`` raise, naming the collision.

    Registry lifecycle: two Relay-Node types sharing one ``graphql_type_name``. A live schema
    cannot publish that collision (Strawberry duplicate-name). No live sibling.
    """

    class CategoryDup(DjangoType):
        class Meta:
            model = Category
            fields = ("id", "name")
            interfaces = (relay.Node,)
            name = "Dup"

    assert registry.get(Category) is CategoryDup

    class ItemDup(DjangoType):
        class Meta:
            model = Item
            fields = ("id", "name")
            interfaces = (relay.Node,)
            name = "Dup"

    assert registry.get(Item) is ItemDup

    finalize_django_types()
    with pytest.raises(ConfigurationError, match="ambiguous") as excinfo:
        registry.definition_for_graphql_name("Dup")
    message = str(excinfo.value)
    assert "CategoryDup" in message
    assert "ItemDup" in message


def test_get_returns_none_for_unregistered_model(fresh_registry: TypeRegistry) -> None:
    """``get`` returns ``None`` rather than raising when the model is unknown.

    Registry lifecycle: isolated ``TypeRegistry`` maps. A live request cannot show map identity. No
    live sibling.
    """
    assert fresh_registry.get(Category) is None


def test_model_for_type_returns_none_for_none(fresh_registry: TypeRegistry) -> None:
    """``None`` is a probe like any other: no registered type, so no model and no raise.

    Registry lifecycle: isolated ``TypeRegistry`` maps. A live request cannot show map identity. No
    live sibling.
    """
    assert fresh_registry.model_for_type(None) is None


def test_model_for_type_returns_none_for_unregistered_class(fresh_registry: TypeRegistry) -> None:
    """An unregistered class also returns ``None`` (no exception).

    Registry lifecycle: isolated ``TypeRegistry`` maps. A live request cannot show map identity. No
    live sibling.
    """

    class NotRegistered:
        pass

    assert fresh_registry.model_for_type(NotRegistered) is None


def test_register_enum_caches_by_model_field(fresh_registry: TypeRegistry) -> None:
    """``register_enum`` keys on ``(model, field_name)`` and ``get_enum`` retrieves it.

    Registry lifecycle: enum cache keyed on ``(model, field_name)``. Converter acceptance is live
    via choice fields; this cache contract has no wire shape. No live sibling.
    """

    class Status(Enum):
        ACTIVE = "active"

    fresh_registry.register_enum(Category, "status", Status)
    assert fresh_registry.get_enum(Category, "status") is Status
    # Distinct ``(model, field_name)`` keys do not collide.
    assert fresh_registry.get_enum(Category, "other_field") is None
    assert fresh_registry.get_enum(Item, "status") is None


def test_register_enum_same_class_is_idempotent(fresh_registry: TypeRegistry) -> None:
    """Re-registering the *same* enum class for the same key is a no-op.

    A contract of direct registry calls: ``convert_choices_to_enum`` reads ``get_enum`` first and
    never registers one enum twice.

    Registry lifecycle: enum cache keyed on ``(model, field_name)``. Converter acceptance is live
    via choice fields; this cache contract has no wire shape. No live sibling.
    """

    class Status(Enum):
        ACTIVE = "active"

    fresh_registry.register_enum(Category, "status", Status)
    fresh_registry.register_enum(Category, "status", Status)
    assert fresh_registry.get_enum(Category, "status") is Status


def test_register_enum_different_class_for_same_key_raises(fresh_registry: TypeRegistry) -> None:
    """Registering a *different* enum class for an existing key raises.

    Registry lifecycle: enum cache keyed on ``(model, field_name)``. Converter acceptance is live
    via choice fields; this cache contract has no wire shape. No live sibling.
    """

    class StatusA(Enum):
        ACTIVE = "active"

    class StatusB(Enum):
        ACTIVE = "active"

    fresh_registry.register_enum(Category, "status", StatusA)
    with pytest.raises(
        ConfigurationError,
        match=r"Category\.status is already registered as StatusA",
    ):
        fresh_registry.register_enum(Category, "status", StatusB)
    # Original cache is preserved.
    assert fresh_registry.get_enum(Category, "status") is StatusA


def test_clear_drops_all_state(
    fresh_registry: TypeRegistry,
    category_type: type[DjangoType],
) -> None:
    """``clear()`` empties the type, enum, and definition stores in one call.

    Registry lifecycle: ``clear`` and its teardown callbacks. A live request cannot show LIFO order,
    retry, or a blocked import. No live sibling.
    """

    class Status(Enum):
        ACTIVE = "active"

    definition = _register(fresh_registry, Category, category_type)
    fresh_registry.register_enum(Category, "status", Status)
    assert fresh_registry.get(Category) is category_type
    assert fresh_registry.get_enum(Category, "status") is Status
    assert fresh_registry.get_definition(category_type) is definition

    fresh_registry.clear()

    assert fresh_registry.get(Category) is None
    assert fresh_registry.model_for_type(category_type) is None
    assert fresh_registry.get_enum(Category, "status") is None
    assert fresh_registry.get_definition(category_type) is None


def test_clear_runs_owner_registered_subsystem_callback(fresh_registry: TypeRegistry) -> None:
    """Subsystem teardown is resolved at registration, not by a drifting string lookup.

    Registry lifecycle: ``clear`` and its teardown callbacks. A live request cannot show LIFO order,
    retry, or a blocked import. No live sibling.
    """
    callbacks = dict(_subsystem_clears)
    _subsystem_clears.clear()
    calls: list[str] = []

    def clear_probe() -> None:
        calls.append("cleared")

    try:
        register_subsystem_clear(clear_probe, owner="test.probe")
        fresh_registry.clear()
        assert calls == ["cleared"]
    finally:
        _subsystem_clears.clear()
        _subsystem_clears.update(callbacks)


def test_type_teardowns_run_in_reverse_order_once_before_registration_drops(
    fresh_registry: TypeRegistry,
    category_type: type[DjangoType],
    item_type: type[DjangoType],
) -> None:
    """Type teardowns see every registration, run LIFO across types, and run exactly once.

    Registry lifecycle: ``clear`` and its teardown callbacks. A live request cannot show LIFO order,
    retry, or a blocked import. No live sibling.
    """
    calls: list[str] = []
    _register(fresh_registry, Category, category_type)
    _register(fresh_registry, Item, item_type)

    def record(label: str) -> Callable[[], None]:
        def teardown() -> None:
            assert fresh_registry.model_for_type(category_type) is Category
            assert fresh_registry.model_for_type(item_type) is Item
            calls.append(label)

        return teardown

    fresh_registry.register_type_teardown(record("category first"))
    fresh_registry.register_type_teardown(record("category second"))
    fresh_registry.register_type_teardown(record("item"))

    fresh_registry.clear()
    assert calls == ["item", "category second", "category first"]
    assert fresh_registry.model_for_type(category_type) is None

    fresh_registry.clear()
    assert calls == ["item", "category second", "category first"]


def test_failed_type_teardown_remains_registered_for_retry(
    fresh_registry: TypeRegistry,
    category_type: type[DjangoType],
) -> None:
    """A failing teardown stops ``clear()`` with every type registered; the next call resumes there.

    Registry lifecycle: ``clear`` and its teardown callbacks. A live request cannot show LIFO order,
    retry, or a blocked import. No live sibling.
    """
    calls: list[str] = []
    _register(fresh_registry, Category, category_type)

    def failing_once() -> None:
        calls.append("failing")
        if calls.count("failing") == 1:
            raise RuntimeError("retry teardown")

    fresh_registry.register_type_teardown(lambda: calls.append("earlier"))
    fresh_registry.register_type_teardown(failing_once)
    fresh_registry.register_type_teardown(lambda: calls.append("later"))

    with pytest.raises(RuntimeError, match="retry teardown"):
        fresh_registry.clear()

    assert calls == ["later", "failing"]
    assert fresh_registry.model_for_type(category_type) is Category
    fresh_registry.clear()
    assert calls == [
        "later",
        "failing",
        "failing",
        "earlier",
    ]
    assert fresh_registry.model_for_type(category_type) is None


def test_before_bind_iteration_excludes_full_clear_only_callbacks() -> None:
    """The finalizer cannot erase declaration registries before binding them.

    Registry lifecycle: ``clear`` and its teardown callbacks. A live request cannot show LIFO order,
    retry, or a blocked import. No live sibling.
    """
    callbacks = dict(_subsystem_clears)
    _subsystem_clears.clear()

    def clear_emit_namespace() -> None:
        pass

    def clear_declarations() -> None:
        pass

    try:
        register_subsystem_clear(
            clear_emit_namespace,
            owner="test.emit_namespace",
            before_bind=True,
        )
        register_subsystem_clear(clear_declarations, owner="test.declarations")
        assert iter_subsystem_clears(before_bind=True) == (clear_emit_namespace,)
        assert iter_subsystem_clears() == (clear_emit_namespace, clear_declarations)
    finally:
        _subsystem_clears.clear()
        _subsystem_clears.update(callbacks)


def test_register_rejects_different_definition_for_same_type(
    fresh_registry: TypeRegistry,
    category_type: type[DjangoType],
) -> None:
    """A type class cannot be rebound to a different collected definition, nor to another model.

    A refused call leaves the original definition, model and ``types_for`` entries in place, so
    ``model_for_type`` keeps answering for the original registration.

    Registry lifecycle: isolated ``TypeRegistry`` maps. A live request cannot show map identity. No
    live sibling.
    """
    original_definition = _register(fresh_registry, Category, category_type)
    fresh_registry.register(original_definition)

    with pytest.raises(
        ConfigurationError,
        match="CategoryType already has a registered DjangoTypeDefinition",
    ):
        _register(fresh_registry, Item, category_type)

    assert fresh_registry.get_definition(category_type) is original_definition
    assert fresh_registry.model_for_type(category_type) is Category
    assert fresh_registry.types_for(Item) == ()


def test_global_registry_is_a_type_registry_instance() -> None:
    """The ``registry`` module-level singleton is a ``TypeRegistry``.

    Registry lifecycle: isolated ``TypeRegistry`` maps. A live request cannot show map identity. No
    live sibling.
    """
    assert isinstance(registry, TypeRegistry)


_P = ParamSpec("_P")
_R = TypeVar("_R")


def _recording_first_argument(fn: Callable[_P, _R], calls: list[object]) -> Callable[_P, _R]:
    """Wrap ``fn`` so each call appends its first positional argument to ``calls``."""

    @functools.wraps(fn)
    def spy(*args: _P.args, **kwargs: _P.kwargs) -> _R:
        calls.append(args[0])
        return fn(*args, **kwargs)

    return spy


def test_finalize_is_idempotent(monkeypatch: pytest.MonkeyPatch) -> None:
    """Calling finalize twice mutates type classes only once.

    Registry lifecycle: finalize-time class mutation, pending sentinels, and phase failure atomicity.
    A live request never sees a half-finalized registry. Live sibling for a successful compose:
    ``examples/fakeshop/test_query/test_schema_composition_api.py``.
    """
    calls: list[object] = []
    monkeypatch.setattr(strawberry, "type", _recording_first_argument(strawberry.type, calls))

    CategoryType = _category_type()

    finalize_django_types()
    finalize_django_types()

    assert calls == [CategoryType]


def test_finalize_skips_definitions_marked_finalized_when_registry_is_unfinalized(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Definition-level finalized flags prevent duplicate resolver and Strawberry mutation.

    The first finalize decorates ``CategoryType``, then Strawberry refuses ``ItemType``. The
    second, run once ``ItemType`` is repaired, leaves the decorated type alone.

    Registry lifecycle: finalize-time class mutation, pending sentinels, and phase failure atomicity.
    A live request never sees a half-finalized registry. Live sibling for a successful compose:
    ``examples/fakeshop/test_query/test_schema_composition_api.py``.
    """
    attach_calls: list[object] = []
    type_calls: list[object] = []
    monkeypatch.setattr(
        finalizer_module,
        "_attach_generated_resolvers",
        _recording_first_argument(_attach_generated_resolvers, attach_calls),
    )
    monkeypatch.setattr(strawberry, "type", _recording_first_argument(strawberry.type, type_calls))

    def label_text() -> str:
        return "x"

    # Strawberry refuses a resolver with no return annotation before it converts the class.
    del label_text.__annotations__["return"]
    CategoryType = _category_type()

    class ItemType(DjangoType):
        class Meta:
            model = Item
            fields = ("id", "name")

        label = strawberry.field(resolver=label_text)

    with pytest.raises(StrawberryException, match='field "label"'):
        finalize_django_types()

    definition = registry.get_definition(CategoryType)
    assert definition is not None
    assert definition.finalized is True
    assert registry.is_finalized() is False
    assert attach_calls == [CategoryType, ItemType]
    assert type_calls == [CategoryType, ItemType]

    label_text.__annotations__["return"] = str
    monkeypatch.setattr(ItemType, "label", strawberry.field(resolver=label_text))
    attach_calls.clear()
    type_calls.clear()

    finalize_django_types()

    assert attach_calls == [ItemType]
    assert type_calls == [ItemType]
    assert registry.is_finalized() is True


def test_registering_concrete_type_after_finalization_raises() -> None:
    """A finalized registry rejects new concrete DjangoType classes.

    Registry lifecycle: finalize-time class mutation, pending sentinels, and phase failure atomicity.
    A live request never sees a half-finalized registry. Live sibling for a successful compose:
    ``examples/fakeshop/test_query/test_schema_composition_api.py``.
    """
    CategoryType = _category_type()

    assert registry.get(Category) is CategoryType

    finalize_django_types()

    with pytest.raises(ConfigurationError, match=r"finalize_django_types\(\) already ran"):

        @definition_raises
        class ItemType(DjangoType):
            class Meta:
                model = Item
                fields = ("id", "name")


def test_registry_clear_allows_fresh_type_classes_to_finalize_again() -> None:
    """clear() resets registry state for newly declared type classes.

    Registry lifecycle: finalize-time class mutation, pending sentinels, and phase failure atomicity.
    A live request never sees a half-finalized registry. Live sibling for a successful compose:
    ``examples/fakeshop/test_query/test_schema_composition_api.py``.
    """
    CategoryType = _category_type()

    assert registry.get(Category) is CategoryType

    finalize_django_types()
    registry.clear()

    class FreshCategoryType(DjangoType):
        class Meta:
            model = Category
            fields = ("id", "name")

    finalize_django_types()

    assert registry.is_finalized() is True
    assert registry.get(Category) is FreshCategoryType


def test_registry_clear_allows_fresh_relay_declared_type_to_finalize() -> None:
    """``registry.clear()`` lets a fresh Relay-declared ``DjangoType`` finalize cleanly.

    Pins the lifecycle contract that the same model can be re-bound to a fresh Relay-declared type
    after the previous one was dropped via ``clear()``. The fresh class must end up with
    ``relay.Node`` in its MRO plus the three ``resolve_*`` classmethods injected.

    Registry lifecycle: ``clear()`` then a fresh Relay ``DjangoType`` must finalize and inject
    ``resolve_*``. ``strawberry.Schema(...)`` here is construction, not a GraphQL execute. Live
    sibling for those methods on shipped types:
    ``examples/fakeshop/test_query/test_library_api.py::test_node_refetch_genre``.
    """

    class CategoryNode(DjangoType):
        class Meta:
            model = Category
            fields = ("id", "name")
            interfaces = (relay.Node,)

    @strawberry.type
    class Query:
        @strawberry.field
        def all_categories(self) -> list[CategoryNode]:
            return []

    finalize_django_types()
    strawberry.Schema(query=Query)
    registry.clear()

    class FreshCategoryNode(DjangoType):
        class Meta:
            model = Category
            fields = ("id", "name")
            interfaces = (relay.Node,)

    @strawberry.type
    class Query2:
        @strawberry.field
        def all_categories(self) -> list[FreshCategoryNode]:
            return []

    finalize_django_types()
    strawberry.Schema(query=Query2)
    assert registry.is_finalized() is True
    assert registry.get(Category) is FreshCategoryNode
    assert relay.Node in FreshCategoryNode.__mro__
    assert [
        attr
        for attr in ("resolve_id", "resolve_id_attr", "resolve_nodes")
        if attr not in FreshCategoryNode.__dict__
    ] == []


def test_phase_1_failure_is_atomic_and_retryable_after_missing_target_registers() -> None:
    """Unresolved targets fail before class mutation and can retry after the target appears.

    Registry lifecycle: finalize-time class mutation, pending sentinels, and phase failure atomicity.
    A live request never sees a half-finalized registry. Live sibling for a successful compose:
    ``examples/fakeshop/test_query/test_schema_composition_api.py``.
    """

    class ItemType(DjangoType):
        class Meta:
            model = Item
            fields = ("id", "name", "category")

    with pytest.raises(ConfigurationError):
        finalize_django_types()

    definition = registry.get_definition(ItemType)
    assert registry.is_finalized() is False
    assert definition is not None
    assert definition.finalized is False
    assert not hasattr(ItemType, "__strawberry_definition__")
    assert ItemType.__annotations__["category"] is PendingRelationAnnotation

    CategoryType = _category_type()

    finalize_django_types()

    assert registry.is_finalized() is True
    assert ItemType.__annotations__["category"] is CategoryType


def test_phase_1_failure_does_not_rewrite_any_pending_annotations_when_one_target_is_missing() -> (
    None
):
    """A mixed pending set stays untouched until every relation target resolves.

    Registry lifecycle: finalize-time class mutation, pending sentinels, and phase failure atomicity.
    A live request never sees a half-finalized registry. Live sibling for a successful compose:
    ``examples/fakeshop/test_query/test_schema_composition_api.py``.
    """

    class CategoryType(DjangoType):
        class Meta:
            model = Category
            fields = (
                "id",
                "name",
                "items",
                "properties",
            )

    class ItemType(DjangoType):
        class Meta:
            model = Item
            fields = ("id", "name")

    assert CategoryType.__annotations__["items"] is PendingRelationAnnotation
    assert CategoryType.__annotations__["properties"] is PendingRelationAnnotation

    with pytest.raises(ConfigurationError, match=r"Category\.properties -> Property"):
        finalize_django_types()

    category_definition = registry.get_definition(CategoryType)
    item_definition = registry.get_definition(ItemType)
    assert registry.is_finalized() is False
    assert category_definition is not None
    assert item_definition is not None
    assert category_definition.finalized is False
    assert item_definition.finalized is False
    assert not hasattr(CategoryType, "__strawberry_definition__")
    assert not hasattr(ItemType, "__strawberry_definition__")
    assert CategoryType.__annotations__["items"] is PendingRelationAnnotation
    assert CategoryType.__annotations__["properties"] is PendingRelationAnnotation

    class PropertyType(DjangoType):
        class Meta:
            model = Property
            fields = ("id", "name")

    finalize_django_types()

    assert registry.is_finalized() is True
    assert CategoryType.__annotations__["items"] == list[ItemType]
    assert CategoryType.__annotations__["properties"] == list[PropertyType]


def test_unresolved_relations_of_one_type_are_reported_in_model_field_order() -> None:
    """The unresolved-target error lists one type's relations in model-field order.

    ``Meta.fields`` names ``properties`` before ``items``; the selection walks the model's
    fields, where ``items`` comes first, and the error lines follow that order.

    Registry lifecycle: finalize-time class mutation, pending sentinels, and phase failure atomicity.
    A live request never sees a half-finalized registry. Live sibling for a successful compose:
    ``examples/fakeshop/test_query/test_schema_composition_api.py``.
    """

    class CategoryType(DjangoType):
        class Meta:
            model = Category
            fields = (
                "id",
                "name",
                "properties",
                "items",
            )

    with pytest.raises(ConfigurationError) as exc_info:
        finalize_django_types()

    assert str(exc_info.value) == (
        "Cannot finalize Django types: the following relation targets are unresolved.\n"
        "  - Category.items -> Item (no registered DjangoType)\n"
        "  - Category.properties -> Property (no registered DjangoType)\n\n"
        "Declare a DjangoType for each unresolved target model, or exclude these "
        "relation fields via Meta.exclude / Meta.fields."
    )
    assert CategoryType.__annotations__["items"] is PendingRelationAnnotation


def test_phase_3_failure_leaves_registry_unfinalized_and_fresh_classes_recover(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A Strawberry-side failure is recoverable by clear() plus fresh class recreation.

    The other recovery, repairing the cause and finalizing the same classes again, is not run here.

    Registry lifecycle: finalize-time class mutation, pending sentinels, and phase failure atomicity.
    A live request never sees a half-finalized registry. Live sibling for a successful compose:
    ``examples/fakeshop/test_query/test_schema_composition_api.py``.
    """
    original_type = strawberry.type
    reached_by_strawberry: list[type] = []

    def failing_type(type_cls: type, **_kwargs: object) -> NoReturn:
        reached_by_strawberry.append(type_cls)
        raise TypeError("simulated Strawberry failure")

    monkeypatch.setattr(strawberry, "type", failing_type)

    class BrokenCategoryType(DjangoType):
        class Meta:
            model = Category
            fields = ("id", "name")

    with pytest.raises(TypeError):
        finalize_django_types()

    definition = registry.get_definition(BrokenCategoryType)
    assert registry.is_finalized() is False
    assert definition is not None
    assert definition.finalized is False
    assert reached_by_strawberry == [BrokenCategoryType]

    registry.clear()
    monkeypatch.setattr(strawberry, "type", original_type)

    class FreshCategoryType(DjangoType):
        class Meta:
            model = Category
            fields = ("id", "name")

    finalize_django_types()

    assert registry.get(Category) is FreshCategoryType
    assert registry.is_finalized() is True


def test_mutators_reject_calls_after_mark_finalized(
    fresh_registry: TypeRegistry,
    category_type: type[DjangoType],
) -> None:
    """After ``mark_finalized``, every guarded mutator raises ``ConfigurationError``.

    Defense-in-depth: ``DjangoType.__init_subclass__`` already rejects new subclasses
    post-finalization, but the registry boundary itself must also fail loud so out-of-band mutators
    (late imports, manual test harnesses) cannot silently corrupt the finalized snapshot.

    Registry lifecycle: isolated ``TypeRegistry`` maps. A live request cannot show map identity. No
    live sibling.
    """

    class Status(Enum):
        ACTIVE = "active"

    fresh_registry.mark_finalized()

    with pytest.raises(ConfigurationError, match="finalized"):
        _register(fresh_registry, Category, category_type)
    with pytest.raises(ConfigurationError, match="finalized"):
        fresh_registry.register_enum(Category, "status", Status)
    with pytest.raises(ConfigurationError, match="finalized"):
        fresh_registry.register_type_teardown(lambda: None)


def test_clear_does_not_remove_mutation_from_already_finalized_classes() -> None:
    """clear() leaves an already finalized class its Strawberry and Django definitions.

    Registry lifecycle: finalize-time class mutation, pending sentinels, and phase failure atomicity.
    A live request never sees a half-finalized registry. Live sibling for a successful compose:
    ``examples/fakeshop/test_query/test_schema_composition_api.py``.
    """
    CategoryType = _category_type()

    finalize_django_types()
    definition = CategoryType.__django_strawberry_definition__
    registry.clear()

    assert registry.is_finalized() is False
    assert hasattr(CategoryType, "__strawberry_definition__")
    assert CategoryType.__django_strawberry_definition__ is definition


# ---------------------------------------------------------------------------
# Multi-type storage + primary tracking (spec-018 Decision 3).
# Tests below exercise the contract through ``register`` directly with
# plain test classes and stand-in definitions (no ``DjangoType`` subclasses).
# ---------------------------------------------------------------------------


def test_register_two_types_same_model_without_primary_allows_both_in_types_for(
    fresh_registry: TypeRegistry,
) -> None:
    """Two types for one model without ``primary`` co-exist; both appear in ``types_for``.

    Registry lifecycle: primary / multi-type maps. A live request cannot show ``types_for`` order
    or atomicity. Live sibling for shipped multi-type with a primary:
    ``test_library_api.py::test_public_patron_exclude_deny_list_shapes_type_and_resolves``.
    Ambiguity at finalize cannot ship.
    """
    ItemTypeA = _stub_type("ItemTypeA")
    ItemTypeB = _stub_type("ItemTypeB")

    _register(fresh_registry, Item, ItemTypeA)
    _register(fresh_registry, Item, ItemTypeB)
    assert fresh_registry.types_for(Item) == (ItemTypeA, ItemTypeB)
    assert fresh_registry.primary_for(Item) is None


def test_register_second_type_for_same_model_does_not_raise(fresh_registry: TypeRegistry) -> None:
    """A second type for an existing model registers without raising.

    Registry lifecycle: primary / multi-type maps. A live request cannot show ``types_for`` order
    or atomicity. Live sibling for shipped multi-type with a primary:
    ``test_library_api.py::test_public_patron_exclude_deny_list_shapes_type_and_resolves``.
    Ambiguity at finalize cannot ship.
    """
    ItemTypeA = _stub_type("ItemTypeA")
    ItemTypeB = _stub_type("ItemTypeB")

    _register(fresh_registry, Item, ItemTypeA)
    try:
        _register(fresh_registry, Item, ItemTypeB)
    except ConfigurationError:
        pytest.fail("second registration without primary must not raise")


def test_register_same_type_twice_is_idempotent(
    fresh_registry: TypeRegistry,
    item_type: type[DjangoType],
) -> None:
    """Registering the same definition twice is a no-op for the second call.

    Registry lifecycle: isolated ``TypeRegistry`` maps. A live request cannot show map identity. No
    live sibling.
    """
    definition = _register(fresh_registry, Item, item_type)
    fresh_registry.register(definition)
    assert fresh_registry.types_for(Item) == (item_type,)


def test_register_primary_flag_sets_primary_for(
    fresh_registry: TypeRegistry,
    item_type: type[DjangoType],
) -> None:
    """``primary=True`` populates ``_primaries`` and ``primary_for`` reads it back.

    Registry lifecycle: primary / multi-type maps. A live request cannot show ``types_for`` order
    or atomicity. Live sibling for shipped multi-type with a primary:
    ``test_library_api.py::test_public_patron_exclude_deny_list_shapes_type_and_resolves``.
    Ambiguity at finalize cannot ship.
    """
    _register(fresh_registry, Item, item_type, primary=True)
    assert fresh_registry.primary_for(Item) is item_type
    assert fresh_registry.get(Item) is item_type
    assert fresh_registry.types_for(Item) == (item_type,)


def test_register_two_primaries_for_same_model_raises_configuration_error(
    fresh_registry: TypeRegistry,
    item_type: type[DjangoType],
) -> None:
    """Second ``primary=True`` on the same model raises naming attempt, model, and incumbent primary.

    Pins all three load-bearing identifiers in the error message so a future cosmetic refactor
    can't silently drop the attempt name (``AdminItemType``), the model name (``Item``), or the
    incumbent primary (``ItemType``) - the grep-from-a-stack-trace triage path needs each one.

    Registry lifecycle: primary / multi-type maps. A live request cannot show ``types_for`` order
    or atomicity. Live sibling for shipped multi-type with a primary:
    ``test_library_api.py::test_public_patron_exclude_deny_list_shapes_type_and_resolves``.
    Ambiguity at finalize cannot ship.
    """
    AdminItemType = _stub_type("AdminItemType")

    _register(fresh_registry, Item, item_type, primary=True)
    with pytest.raises(
        ConfigurationError,
        match=r"Cannot register AdminItemType as primary for Item;.*ItemType is already the primary type",
    ):
        _register(fresh_registry, Item, AdminItemType, primary=True)
    # The duplicate-primary attempt stored nothing for AdminItemType.
    assert fresh_registry.types_for(Item) == (item_type,)
    assert fresh_registry.primary_for(Item) is item_type
    assert fresh_registry.get_definition(AdminItemType) is None
    assert [type_cls for type_cls, _ in fresh_registry.iter_definitions()] == [item_type]


def test_register_same_type_re_register_with_flipped_primary_false_raises(
    fresh_registry: TypeRegistry,
    item_type: type[DjangoType],
) -> None:
    """Flip of stored ``primary=True`` to ``primary=False`` raises.

    Registry lifecycle: primary / multi-type maps. A live request cannot show ``types_for`` order
    or atomicity. Live sibling for shipped multi-type with a primary:
    ``test_library_api.py::test_public_patron_exclude_deny_list_shapes_type_and_resolves``.
    Ambiguity at finalize cannot ship.
    """
    definition = _register(fresh_registry, Item, item_type, primary=True)
    with pytest.raises(ConfigurationError, match="primary flag cannot be flipped"):
        fresh_registry.register(definition, primary=False)


def test_register_same_type_re_register_with_flipped_primary_true_raises(
    fresh_registry: TypeRegistry,
    item_type: type[DjangoType],
) -> None:
    """Flip of stored ``primary=False`` to ``primary=True`` raises (symmetric guard).

    Registry lifecycle: primary / multi-type maps. A live request cannot show ``types_for`` order
    or atomicity. Live sibling for shipped multi-type with a primary:
    ``test_library_api.py::test_public_patron_exclude_deny_list_shapes_type_and_resolves``.
    Ambiguity at finalize cannot ship.
    """
    definition = _register(fresh_registry, Item, item_type)
    with pytest.raises(ConfigurationError, match="primary flag cannot be flipped"):
        fresh_registry.register(definition, primary=True)


def test_register_refused_primary_definition_sets_no_primary(
    fresh_registry: TypeRegistry,
    item_type: type[DjangoType],
) -> None:
    """A different definition for a non-primary type, sent with ``primary=True``, sets no primary.

    Registry lifecycle: primary / multi-type maps. A live request cannot show ``types_for`` order
    or atomicity. No live sibling.
    """
    original_definition = _register(fresh_registry, Item, item_type)

    with pytest.raises(ConfigurationError, match="already has a registered DjangoTypeDefinition"):
        _register(fresh_registry, Item, item_type, primary=True)

    assert fresh_registry.primary_for(Item) is None
    assert fresh_registry.get_definition(item_type) is original_definition
    assert fresh_registry.types_for(Item) == (item_type,)


def test_register_refused_definition_preserves_primary(
    fresh_registry: TypeRegistry,
    item_type: type[DjangoType],
) -> None:
    """Primary-preservation corollary: the pre-existing primary survives a re-register failure.

    Registry lifecycle: primary / multi-type maps. A live request cannot show ``types_for`` order
    or atomicity. Live sibling for shipped multi-type with a primary:
    ``test_library_api.py::test_public_patron_exclude_deny_list_shapes_type_and_resolves``.
    Ambiguity at finalize cannot ship.
    """
    _register(fresh_registry, Item, item_type, primary=True)
    assert fresh_registry.primary_for(Item) is item_type

    with pytest.raises(ConfigurationError, match="already has a registered DjangoTypeDefinition"):
        _register(fresh_registry, Item, item_type, primary=True)

    assert fresh_registry.primary_for(Item) is item_type
    assert fresh_registry.types_for(Item) == (item_type,)


def test_get_returns_primary_when_multiple_and_primary_declared(
    fresh_registry: TypeRegistry,
    item_type: type[DjangoType],
) -> None:
    """``get(Model)`` returns the explicit primary when multiple types are registered.

    Registry lifecycle: primary / multi-type maps. A live request cannot show ``types_for`` order
    or atomicity. Live sibling for shipped multi-type with a primary:
    ``test_library_api.py::test_public_patron_exclude_deny_list_shapes_type_and_resolves``.
    Ambiguity at finalize cannot ship.
    """
    AdminItemType = _stub_type("AdminItemType")

    _register(fresh_registry, Item, item_type, primary=True)
    _register(fresh_registry, Item, AdminItemType)
    assert fresh_registry.get(Item) is item_type


def test_get_returns_none_when_multiple_and_no_primary(
    fresh_registry: TypeRegistry,
    item_type: type[DjangoType],
) -> None:
    """``get(Model)`` returns ``None`` when multi-type and no primary declared.

    Registry lifecycle: primary / multi-type maps. A live request cannot show ``types_for`` order
    or atomicity. Live sibling for shipped multi-type with a primary:
    ``test_library_api.py::test_public_patron_exclude_deny_list_shapes_type_and_resolves``.
    Ambiguity at finalize cannot ship.
    """
    AdminItemType = _stub_type("AdminItemType")

    _register(fresh_registry, Item, item_type)
    _register(fresh_registry, Item, AdminItemType)
    assert fresh_registry.get(Item) is None
    # Distinguishing path: types_for still surfaces the registered pair.
    assert fresh_registry.types_for(Item) == (item_type, AdminItemType)


def test_primary_for_returns_none_when_only_implicit_single_type(
    fresh_registry: TypeRegistry,
    item_type: type[DjangoType],
) -> None:
    """``primary_for`` is strictly ``_primaries``; the single-type convenience lives on ``get``.

    Registry lifecycle: primary / multi-type maps. A live request cannot show ``types_for`` order
    or atomicity. Live sibling for shipped multi-type with a primary:
    ``test_library_api.py::test_public_patron_exclude_deny_list_shapes_type_and_resolves``.
    Ambiguity at finalize cannot ship.
    """
    _register(fresh_registry, Item, item_type)
    assert fresh_registry.primary_for(Item) is None
    assert fresh_registry.get(Item) is item_type


def test_types_for_preserves_registration_order(fresh_registry: TypeRegistry) -> None:
    """``types_for`` returns registrations in the order they happened.

    Registry lifecycle: primary / multi-type maps. A live request cannot show ``types_for`` order
    or atomicity. Live sibling for shipped multi-type with a primary:
    ``test_library_api.py::test_public_patron_exclude_deny_list_shapes_type_and_resolves``.
    Ambiguity at finalize cannot ship.
    """
    A = _stub_type("A")
    B = _stub_type("B")
    C = _stub_type("C")

    _register(fresh_registry, Item, A)
    _register(fresh_registry, Item, B)
    _register(fresh_registry, Item, C)
    assert fresh_registry.types_for(Item) == (A, B, C)


def test_iter_definitions_yields_each_type_once_when_multiple_registered_for_same_model(
    fresh_registry: TypeRegistry,
) -> None:
    """``iter_definitions`` yields one pair per registered type, a model's secondary types too.

    Registry lifecycle: primary / multi-type maps. A live request cannot show ``types_for`` order
    or atomicity. Live sibling for shipped multi-type with a primary:
    ``test_library_api.py::test_public_patron_exclude_deny_list_shapes_type_and_resolves``.
    Ambiguity at finalize cannot ship.
    """
    A = _stub_type("A")
    B = _stub_type("B")

    definition_a = _register(fresh_registry, Item, A, primary=True)
    definition_b = _register(fresh_registry, Item, B)
    pairs = list(fresh_registry.iter_definitions())
    assert pairs == [(A, definition_a), (B, definition_b)]


def test_clear_resets_primaries(fresh_registry: TypeRegistry, item_type: type[DjangoType]) -> None:
    """``clear()`` wipes ``_primaries`` alongside the other registry maps.

    Registry lifecycle: ``clear`` and its teardown callbacks. A live request cannot show LIFO order,
    retry, or a blocked import. No live sibling.
    """
    _register(fresh_registry, Item, item_type, primary=True)
    fresh_registry.clear()
    assert fresh_registry.primary_for(Item) is None
    assert fresh_registry.types_for(Item) == ()


def test_models_with_multiple_types_yields_only_models_with_two_or_more(
    fresh_registry: TypeRegistry,
    category_type: type[DjangoType],
) -> None:
    """``models_with_multiple_types`` reports only models with ``>= 2`` registered types.

    Registry lifecycle: primary / multi-type maps. A live request cannot show ``types_for`` order
    or atomicity. Live sibling for shipped multi-type with a primary:
    ``test_library_api.py::test_public_patron_exclude_deny_list_shapes_type_and_resolves``.
    Ambiguity at finalize cannot ship.
    """
    ItemTypeA = _stub_type("ItemTypeA")
    ItemTypeB = _stub_type("ItemTypeB")
    PropertyTypeA = _stub_type("PropertyTypeA")
    PropertyTypeB = _stub_type("PropertyTypeB")
    PropertyTypeC = _stub_type("PropertyTypeC")

    _register(fresh_registry, Category, category_type)
    _register(fresh_registry, Item, ItemTypeA)
    _register(fresh_registry, Item, ItemTypeB)
    _register(fresh_registry, Property, PropertyTypeA)
    _register(fresh_registry, Property, PropertyTypeB)
    _register(fresh_registry, Property, PropertyTypeC)
    multi = sorted(fresh_registry.models_with_multiple_types(), key=lambda m: m.__name__)
    assert multi == [Item, Property]


# ---------------------------------------------------------------------------
# Finalize-time ambiguity audit (spec-018 Decision 5).
# Tests below cover ``_audit_primary_ambiguity()`` running inside
# ``finalize_django_types()``. The audit-success and audit-vs-unresolved
# tests live in ``tests/types/test_definition_order.py``; this file hosts
# the raise-at-finalize and once-per-build regression coverage.
# ---------------------------------------------------------------------------


def test_finalize_raises_when_model_has_multiple_types_no_primary() -> None:
    """``finalize_django_types`` raises when a model has 2+ types and no primary.

    Registry lifecycle: ``_audit_primary_ambiguity`` inside ``finalize_django_types``. A live
    schema with two types and no primary never builds. No live sibling for the raise; composition
    success is ``examples/fakeshop/test_query/test_schema_composition_api.py``.
    """

    class ItemTypeA(DjangoType):
        class Meta:
            model = Item
            fields = ("id", "name")

    assert registry.get(Item) is ItemTypeA

    class ItemTypeB(DjangoType):
        class Meta:
            model = Item
            fields = ("id", "name")

    assert registry.model_for_type(ItemTypeB) is Item

    with pytest.raises(ConfigurationError) as exc_info:
        finalize_django_types()

    msg = str(exc_info.value)
    assert "Models with multiple registered DjangoType subclasses and no primary" in msg
    assert "Item" in msg
    assert "ItemTypeA" in msg
    assert "ItemTypeB" in msg


def test_finalize_ambiguity_error_message_contains_actionable_fix() -> None:
    """The ambiguity error message ends with the actionable ``Declare Meta.primary`` sentence.

    Registry lifecycle: ``_audit_primary_ambiguity`` inside ``finalize_django_types``. A live
    schema with two types and no primary never builds. No live sibling for the raise; composition
    success is ``examples/fakeshop/test_query/test_schema_composition_api.py``.
    """

    class ItemTypeA(DjangoType):
        class Meta:
            model = Item
            fields = ("id", "name")

    assert registry.get(Item) is ItemTypeA

    class ItemTypeB(DjangoType):
        class Meta:
            model = Item
            fields = ("id", "name")

    assert registry.model_for_type(ItemTypeB) is Item

    with pytest.raises(ConfigurationError) as exc_info:
        finalize_django_types()

    assert (
        "Declare Meta.primary = True on exactly one of the registered DjangoType subclasses."
    ) in str(
        exc_info.value,
    )


def test_audit_runs_once_per_build(monkeypatch: pytest.MonkeyPatch) -> None:
    """After a finalize that succeeds, a second call does not run the ambiguity audit again.

    Counts the walk the audit reads, ``models_with_multiple_types``. Pins that the walk and
    ``_audit_primary_ambiguity`` sit *below* the ``registry.is_finalized()`` short-circuit in
    ``finalize_django_types``.

    Registry lifecycle: ``_audit_primary_ambiguity`` inside ``finalize_django_types``. A live
    schema with two types and no primary never builds. No live sibling for the raise; composition
    success is ``examples/fakeshop/test_query/test_schema_composition_api.py``.
    """
    calls: list[None] = []
    original = registry.models_with_multiple_types

    def spy() -> Iterator[type[models.Model]]:
        calls.append(None)
        return original()

    monkeypatch.setattr(registry, "models_with_multiple_types", spy)

    CategoryType = _category_type()

    assert registry.get(Category) is CategoryType

    finalize_django_types()
    finalize_django_types()  # second call must hit the is_finalized() guard

    assert len(calls) == 1


# ---------------------------------------------------------------------------
# What ``registry.clear()`` does beyond the type maps: it empties the
# generated-connection cache, and a blocked import cannot stop it.
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("finalized", [False, True], ids=["unregistered", "finalized"])
def test_registry_clear_evicts_a_generated_connection(*, finalized: bool) -> None:
    """A connection is built once until ``clear()``, in a finalized registry and for a dropped type.

    Registry lifecycle: ``clear`` and its teardown callbacks. A live request cannot show LIFO order,
    retry, or a blocked import. No live sibling.
    """
    node_type = _make_node_type("FullClearNode", total_count=None)
    definition = node_type.__django_strawberry_definition__
    if finalized:
        registry.mark_finalized()
    else:
        registry.clear()

    connection = _connection_type_for(node_type, definition)
    assert _connection_type_for(node_type, definition) is connection

    registry.clear()
    assert _connection_type_for(node_type, definition) is not connection


@pytest.mark.parametrize(
    "package",
    [
        # spec-027 Decision 9.
        pytest.param("filters", id="filter"),
        # spec-028 Decision 9: the order side registers ``clear_order_input_namespace`` and the
        # bound ``_helper_referenced_ordersets.clear``.
        pytest.param("orders", id="order"),
    ],
)
def test_clear_tolerates_unimportable_submodules(
    fresh_registry: TypeRegistry,
    package: str,
    category_type: type[DjangoType],
) -> None:
    """``clear()`` itself imports nothing, so a broken ``sys.modules`` cannot break it.

    A subsystem with state to reset binds its own callback at ITS import time via
    ``register_subsystem_clear``, and ``clear()`` replays the already-resolved callables. A set
    family that is loaded looks up its own ``factories`` and ``sets`` modules there, best-effort
    (``utils/imports.py::import_attr_if_importable``). So neither the poisoned package nor the
    poisoned ``inputs`` module can make ``clear()`` raise: the registry's own state is dropped
    either way.

    Registry lifecycle: ``clear`` and its teardown callbacks. A live request cannot show LIFO order,
    retry, or a blocked import. No live sibling.
    """
    package_name = f"django_strawberry_framework.{package}"
    inputs_name = f"{package_name}.inputs"

    # ``None`` in ``sys.modules`` makes an import of either module raise ImportError.
    with blocked_modules(inputs_name, package_name):
        _register(fresh_registry, Category, category_type)
        # Must not raise even though neither submodule can be imported.
        fresh_registry.clear()
        assert fresh_registry.get(Category) is None

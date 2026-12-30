"""Declaration-order traps and Relay id-annotation rules no GraphQL request observes.

SDL of annotation-only scalar overrides and ``field: auto`` lives in
``examples/fakeshop/test_query/test_scalars_api.py``
(``test_override_specimen_consumer_field_overrides_resolve_over_http``). This
module keeps declaration-order traps, collision guards, Relay id-annotation
rules, and ``_build_annotations`` internals that no request observes.

The synthetic models declared here carry shapes the package refuses
to expose (two columns camel-casing to one GraphQL name, a Strawberry
``name=`` colliding with a column, an empty ``Meta.fields``, an unsupported
field class, grouped choices, a Relay type selecting an ``id`` that is not the
row's key), so no fakeshop model can carry them; they alone
reach the empty-surface raise in
``django_strawberry_framework/types/finalizer.py::_audit_field_surface``, the
schema-build collision raise in
``django_strawberry_framework/schema.py::_refuse_field_name_collisions``, the
non-key ``id`` refusal in ``django_strawberry_framework/types/base.py::DjangoType.__init_subclass__``
and the consumer-annotation bypass of those converter raises in
``django_strawberry_framework/types/base.py::_build_annotations``.
"""

import enum
import importlib
import operator
import sys
import types
import typing
import uuid
from collections.abc import Callable, Mapping
from typing import TYPE_CHECKING, Annotated, ClassVar, NamedTuple, get_args

import pytest
import strawberry
from apps.library.models import (
    Book,
    Branch,
    BranchSignage,
    Genre,
    KioskFault,
    LendingDesk,
    MembershipCard,
    OpenVenue,
    Patron,
    ProxyBranch,
    RepairTicket,
    SelfServeDesk,
    Shelf,
    Venue,
    VisibleBranch,
)
from apps.products.models import Category, Entry, Item, Property
from django.db import models
from strategy_schemas import make_django_type
from strawberry import relay
from strawberry.exceptions import FieldWithResolverAndDefaultValueError
from strawberry.permission import BasePermission
from strawberry.schema.config import StrawberryConfig
from strawberry.schema.name_converter import NameConverter
from strawberry.schema_directive import Location
from strawberry.types import get_object_definition
from strawberry.types.base import StrawberryObjectDefinition
from strawberry.types.field import StrawberryField
from strawberry.types.lazy_type import StrawberryLazyReference
from typing_extensions import override

from django_strawberry_framework import (
    DjangoConnection,
    DjangoConnectionField,
    DjangoSchema,
    DjangoType,
    auto,
    finalize_django_types,
    strawberry_config,
)
from django_strawberry_framework.exceptions import ConfigurationError
from django_strawberry_framework.filters import FilterSet
from django_strawberry_framework.orders import OrderSet
from django_strawberry_framework.registry import registry
from django_strawberry_framework.types.base import resolves_itself
from django_strawberry_framework.types.converters import convert_field_output
from django_strawberry_framework.utils._narrowing import (
    class_namespace,
    dict_of,
    is_str,
    is_tuple,
    read_attr,
    require,
    require_class,
)
from django_strawberry_framework.utils.typing import object_result
from tests._idioms import (
    LAZY_TARGET_MODULE,
    declare_lazy_category_type,
    definition_raises,
    is_object_dict,
    is_object_list,
    resolver_function,
)
from tests.optimizer._link_models import LnkBoth, LnkLeft, LnkRight, LnkRightNote
from tests.types import fixtures

if TYPE_CHECKING:
    from strawberry.types.execution import ExecutionResult


class _KeyUnmanaged(models.Model):
    """The ``Meta`` the multi-table chain models inherit: unmanaged, outside every app's schema.

    Inherited rather than declared per class: a multi-table child that declared its own
    ``Meta`` would override its parent's ``Meta`` in a way the type checker refuses.
    """

    class Meta:
        abstract = True
        app_label = "test_field_surface"
        managed = False


class KeyRoot(_KeyUnmanaged):
    """The root of the test-local multi-table chains, keyed by the default ``id``."""


class OwnKeyChild(KeyRoot):
    """A child keyed by a column of its own; its parent link to ``KeyRoot`` is not its key."""

    own: "models.AutoField[int | str, int]" = models.AutoField(primary_key=True)
    link: "models.OneToOneField[KeyRoot, KeyRoot]" = models.OneToOneField(
        KeyRoot,
        parent_link=True,
        on_delete=models.CASCADE,
        related_name="+",
    )


class UnderOwnKeyChild(OwnKeyChild):
    """Keyed by its link to ``OwnKeyChild``, whose own link to ``KeyRoot`` is not that key."""


class RenamedKeyRoot(_KeyUnmanaged):
    """A root keyed by ``left_key``, the first parent of ``SecondIdChild``."""

    left_key: "models.AutoField[int | str, int]" = models.AutoField(primary_key=True)


class SecondIdChild(RenamedKeyRoot, KeyRoot):
    """Two parents: the first's key is the child's key; the second keeps the default ``id``."""


class Leaflet(_KeyUnmanaged):
    """The model of the types that extend a concrete type: each kind of field one generates."""

    title: "models.TextField[str, str]" = models.TextField()
    kind: "models.TextField[str, str]" = models.TextField(choices=[("a", "A")])
    scan = models.FileField()
    shelf: "models.ForeignKey[Shelf, Shelf]" = models.ForeignKey(
        Shelf,
        on_delete=models.CASCADE,
        related_name="+",
    )
    genres: "models.ManyToManyField[Genre, models.Model]" = models.ManyToManyField(
        Genre,
        related_name="+",
    )


class ProxyLeaflet(Leaflet):
    """A proxy of ``Leaflet``."""

    class Meta(_KeyUnmanaged.Meta):
        abstract = False
        proxy = True


class FoldedLeaflet(Leaflet):
    """A multi-table child of ``Leaflet``."""

    folds: "models.IntegerField[float | int | str, int]" = models.IntegerField()


class NonKeyId(_KeyUnmanaged):
    """A scalar column named ``id`` beside a different primary key."""

    code: "models.IntegerField[float | int | str, int]" = models.IntegerField(
        primary_key=True,
    )
    id: "models.IntegerField[float | int | str, int]" = models.IntegerField()


class CompositeId(_KeyUnmanaged):
    """A column named ``id`` participating in a composite primary key."""

    pk = models.CompositePrimaryKey("id", "code")
    id: "models.IntegerField[float | int | str, int]" = models.IntegerField()
    code: "models.IntegerField[float | int | str, int]" = models.IntegerField()


class RelationIdKeyed(_KeyUnmanaged):
    """Keyed by a one-to-one relation to ``KeyRoot`` named ``id``."""

    id: "models.OneToOneField[KeyRoot, KeyRoot]" = models.OneToOneField(
        KeyRoot,
        primary_key=True,
        on_delete=models.CASCADE,
        related_name="+",
    )


def _lazy_reference(type_cls: type, name: str) -> object:
    """The first ``Annotated`` metadata of ``type_cls``'s own annotation for ``name``."""
    annotations: dict[str, object] = type_cls.__annotations__
    args: tuple[object, ...] = get_args(annotations[name])
    metadata = require(read_attr(args[0], "__metadata__"), is_tuple)
    return metadata[0]


def _introspected_field_types(
    result: "ExecutionResult",
    alias: str,
) -> dict[object, dict[object, object]]:
    """``{field name: type}`` from the ``__type`` introspection the query aliased ``alias``."""
    assert result.data is not None
    data: dict[str, object] = result.data
    type_payload = require(data[alias], is_object_dict)
    fields = require(type_payload["fields"], is_object_list)
    by_name: dict[object, dict[object, object]] = {}
    for field in fields:
        entry = require(field, is_object_dict)
        by_name[entry["name"]] = require(entry["type"], is_object_dict)
    return by_name


class _FakeUnsupportedField(models.Field[object, object]):
    """One-line Django Field subclass with no SCALAR_MAP match.

    Pins the unsupported-field-type bypass test for spec-019 Decision 7a -
    the consumer's annotation override is a recourse parallel to
    ``Meta.exclude`` for unsupported scalar field types.
    """


pytestmark = pytest.mark.usefixtures("isolate_global_registry")


def _strawberry_field(type_cls: type[object], field_name: str) -> StrawberryField:
    """Return a finalized Strawberry field by Python name.

    Tests intentionally inspect Strawberry internals such as
    ``base_resolver.wrapped_func`` to pin resolver attachment; if Strawberry
    changes this field shape, these tests should fail loudly.
    """
    return next(
        field
        for field in get_object_definition(type_cls, strict=True).fields
        if field.python_name == field_name
    )


def test_reverse_fk_resolves_when_parent_declared_before_child() -> None:
    """Category.items starts pending and resolves to list[ItemType] at finalization."""

    class CategoryType(DjangoType):
        class Meta:
            model = Category
            fields = ("id", "name", "items")

    class ItemType(DjangoType):
        class Meta:
            model = Item
            fields = ("id", "name", "category")

    # Pre-finalize: every auto-synthesized relation is the pending sentinel
    # under the spec-010 collection-phase always-defer contract
    # (spec-010-foundation-0_0_4.md #"The unconditional deferral at step 7 is the load-bearing"),
    # regardless of whether the target type happens to already be registered.
    assert isinstance(CategoryType.__annotations__["items"], type)
    assert CategoryType.__annotations__["items"].__name__ == "PendingRelationAnnotation"
    assert isinstance(ItemType.__annotations__["category"], type)
    assert ItemType.__annotations__["category"].__name__ == "PendingRelationAnnotation"

    finalize_django_types()

    assert CategoryType.__annotations__["items"] == list[ItemType]
    assert ItemType.__annotations__["category"] is CategoryType


def test_reverse_fk_resolves_when_child_declared_before_parent() -> None:
    """Item.category starts pending and resolves once CategoryType exists."""

    class ItemType(DjangoType):
        class Meta:
            model = Item
            fields = ("id", "name", "category")

    class CategoryType(DjangoType):
        class Meta:
            model = Category
            fields = ("id", "name", "items")

    # Pre-finalize: every auto-synthesized relation is the pending sentinel
    # under the spec-010 collection-phase always-defer contract.
    assert isinstance(ItemType.__annotations__["category"], type)
    assert ItemType.__annotations__["category"].__name__ == "PendingRelationAnnotation"
    assert isinstance(CategoryType.__annotations__["items"], type)
    assert CategoryType.__annotations__["items"].__name__ == "PendingRelationAnnotation"

    finalize_django_types()

    assert ItemType.__annotations__["category"] is CategoryType
    assert CategoryType.__annotations__["items"] == list[ItemType]


def test_one_to_one_forward_and_reverse_relations_resolve() -> None:
    """Forward OneToOne and reverse OneToOne get concrete final annotations."""

    class MembershipCardType(DjangoType):
        class Meta:
            model = MembershipCard
            fields = ("id", "barcode", "patron")

    class PatronType(DjangoType):
        class Meta:
            model = Patron
            fields = ("id", "name", "card")

    finalize_django_types()

    assert MembershipCardType.__annotations__["patron"] is PatronType
    assert PatronType.__annotations__["card"] == (MembershipCardType | None)


def test_many_to_many_forward_and_reverse_relations_resolve() -> None:
    """Forward/reverse M2M and an adjacent FK resolve across declaration order."""

    class BookType(DjangoType):
        class Meta:
            model = Book
            fields = (
                "id",
                "title",
                "shelf",
                "genres",
            )

    class GenreType(DjangoType):
        class Meta:
            model = Genre
            fields = ("id", "name", "books")

    class ShelfType(DjangoType):
        class Meta:
            model = Shelf
            fields = ("id", "code", "books")

    finalize_django_types()

    assert BookType.__annotations__["shelf"] is ShelfType
    assert BookType.__annotations__["genres"] == list[GenreType]
    assert GenreType.__annotations__["books"] == list[BookType]
    assert ShelfType.__annotations__["books"] == list[BookType]


def test_multi_cycle_finalizes_every_edge() -> None:
    """A fakeshop multi-cycle resolves every pending FK and reverse FK edge."""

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
            fields = (
                "id",
                "name",
                "category",
                "entries",
            )

    class EntryType(DjangoType):
        class Meta:
            model = Entry
            fields = (
                "id",
                "value",
                "item",
                "property",
            )

    class PropertyType(DjangoType):
        class Meta:
            model = Property
            fields = (
                "id",
                "name",
                "category",
                "entries",
            )

    finalize_django_types()

    assert CategoryType.__annotations__["items"] == list[ItemType]
    assert CategoryType.__annotations__["properties"] == list[PropertyType]
    assert ItemType.__annotations__["category"] is CategoryType
    assert ItemType.__annotations__["entries"] == list[EntryType]
    assert EntryType.__annotations__["item"] is ItemType
    assert EntryType.__annotations__["property"] is PropertyType
    assert PropertyType.__annotations__["category"] is CategoryType
    assert PropertyType.__annotations__["entries"] == list[EntryType]


def test_unresolved_target_raises_with_source_field_and_target() -> None:
    """Finalization fails loudly when a selected relation target was never registered."""

    class ItemType(DjangoType):
        class Meta:
            model = Item
            fields = ("id", "name", "category")

    assert registry.get(Item) is ItemType

    with pytest.raises(ConfigurationError) as exc_info:
        finalize_django_types()

    msg = str(exc_info.value)
    assert "Cannot finalize Django types" in msg
    assert "Item.category -> Category" in msg
    assert "no registered DjangoType" in msg


def test_annotation_only_relation_override_keeps_generated_resolver() -> None:
    """Annotation-only overrides keep the generated many-side resolver."""

    class ItemType(DjangoType):
        class Meta:
            model = Item
            fields = ("id", "name")

    class CategoryType(DjangoType):
        items: list[ItemType]

        class Meta:
            model = Category
            fields = ("id", "name", "items")

    definition = CategoryType.__django_strawberry_definition__
    assert definition.consumer_authored_fields == frozenset({"items"})
    assert definition.consumer_annotated_relation_fields == frozenset({"items"})
    assert definition.consumer_assigned_relation_fields == frozenset()

    finalize_django_types()

    items_field = _strawberry_field(CategoryType, "items")
    assert resolver_function(items_field).__name__ == "many_resolver"


def test_assigned_relation_field_override_keeps_consumer_resolver() -> None:
    """Assigned Strawberry relation fields suppress generated relation resolvers."""

    class ItemType(DjangoType):
        class Meta:
            model = Item
            fields = ("id", "name")

    class CategoryType(DjangoType):
        @strawberry.field
        def items(self) -> list[ItemType]:
            return []

        class Meta:
            model = Category
            fields = ("id", "name", "items")

    definition = CategoryType.__django_strawberry_definition__
    assert definition.consumer_authored_fields == frozenset({"items"})
    assert definition.consumer_annotated_relation_fields == frozenset()
    assert definition.consumer_assigned_relation_fields == frozenset({"items"})

    finalize_django_types()

    items_field = _strawberry_field(CategoryType, "items")
    assert resolver_function(items_field).__qualname__.endswith("CategoryType.items")


def test_assigned_relation_field_resolver_kwarg_override_keeps_consumer_resolver() -> None:
    """An ``= strawberry.field(resolver=...)`` relation assignment keeps its resolver.

    Spec-010's third listed manual-annotation shape, distinct from the
    ``@strawberry.field`` decorator form above: the annotated assignment puts
    the name in both relation sets, and finalization neither rewrites the
    annotation nor attaches a generated resolver over the assigned field.
    """

    class ItemType(DjangoType):
        class Meta:
            model = Item
            fields = ("id", "name")

    def category_items() -> list[ItemType]:
        return []

    class CategoryType(DjangoType):
        items: list[ItemType] = strawberry.field(resolver=category_items)

        class Meta:
            model = Category
            fields = ("id", "name", "items")

    definition = CategoryType.__django_strawberry_definition__
    assert definition.consumer_authored_fields == frozenset({"items"})
    # The annotated assignment is the one shape that lands in BOTH relation
    # sets; each line pins one of them and neither substitutes for the other.
    assert definition.consumer_annotated_relation_fields == frozenset({"items"})
    assert definition.consumer_assigned_relation_fields == frozenset({"items"})
    assert definition.consumer_assigned_scalar_fields == frozenset()

    # The consumer's annotation survives collection unrewritten: a rewrite
    # would leave ``PendingRelationAnnotation`` or a synthesized class here.
    assert CategoryType.__annotations__["items"] == list[ItemType]

    finalize_django_types()

    items_field = _strawberry_field(CategoryType, "items")
    # The pin for the consumer-assigned relation skip that
    # ``types/finalizer.py::finalize_django_types`` hands to
    # ``types/resolvers.py::_attach_generated_resolvers``: identity with the
    # consumer's own function, which flips to the generated relation resolver
    # the moment that skip stops holding. The SDL below is byte-identical
    # either way, so it corroborates the shape and never pins it.
    assert resolver_function(items_field) is category_items

    @strawberry.type
    class Query:
        @strawberry.field
        def categories(self) -> list[CategoryType]:
            return []

    schema = strawberry.Schema(query=Query)
    assert "items: [ItemType!]!" in schema.as_str()


def test_relation_field_without_a_resolver_keeps_its_options_on_a_copy() -> None:
    """One field object on two types is copied for each: no resolver reaches it or the other type.

    The options no response carries (``directives``, ``metadata``) are read off the published
    fields. ``graphql_type=`` types the field on one type as the annotation does on the other.
    """

    @strawberry.schema_directive(locations=[Location.FIELD_DEFINITION])
    class Audited:
        by: str

    class CategoryType(DjangoType):
        class Meta:
            model = Category
            fields = ("id", "name")

    owner = object_result(
        strawberry.field,
        name="owner",
        description="The owning category.",
        directives=[Audited(by="ops")],
        metadata={"tier": 1},
        graphql_type=CategoryType,
    )
    assert isinstance(owner, StrawberryField)
    fields = ("id", "category")
    item_type = make_django_type(
        "ItemType",
        Item,
        fields,
        node=False,
        namespace_extra={"category": owner},
    )
    property_type = make_django_type(
        "PropertyType",
        Property,
        fields,
        node=False,
        namespace_extra={"__annotations__": {"category": CategoryType}, "category": owner},
    )
    definitions = [registry.get_definition(cls) for cls in (item_type, property_type)]
    assert [
        (
            d.relation_options,
            d.consumer_annotated_relation_fields,
            d.consumer_assigned_relation_fields,
        )
        for d in definitions
        if d is not None
    ] == [({"category": owner}, frozenset({"category"}), frozenset())] * 2

    finalize_django_types()

    assert not resolves_itself(owner)
    published = [_strawberry_field(cls, "category") for cls in (item_type, property_type)]
    resolvers = [resolver_function(field) for field in published]
    assert [resolver.__name__ for resolver in resolvers] == ["forward_resolver"] * 2
    assert resolvers[0] is not resolvers[1]
    assert [
        (
            f.graphql_name,
            f.description,
            f.directives,
            f.metadata,
        )
        for f in published
    ] == [
        (
            "owner",
            "The owning category.",
            [Audited(by="ops")],
            {"tier": 1},
        ),
    ] * 2


def test_relation_field_with_a_default_and_no_resolver_is_refused_by_strawberry() -> None:
    """Strawberry lets no field have both a default and a resolver, the generated one included."""

    class CategoryType(DjangoType):
        class Meta:
            model = Category
            fields = ("id", "name")

    _ = make_django_type(
        "ItemType",
        Item,
        ("id", "category"),
        node=False,
        namespace_extra={
            "category": object_result(
                strawberry.field,
                default=None,
                graphql_type=CategoryType,
            ),
        },
    )

    with pytest.raises(FieldWithResolverAndDefaultValueError, match="category"):
        finalize_django_types()


def test_cross_module_lazy_relation_override_types_the_field_as_the_referenced_class() -> None:
    """A hand-written ``Annotated[..., strawberry.lazy(...)]`` relation override wins.

    The second shape of spec-010's manual annotation contract: the consumer's
    annotation reaches the class unrewritten, the field never carries the
    pending sentinel, the generated many-side resolver is still attached, and a
    real schema builds with the field typed as the class the lazy reference
    names - resolved through the module path, never through this module's
    namespace.
    """
    lazy_relation_target_module, category_type = declare_lazy_category_type()

    definition = category_type.__django_strawberry_definition__
    assert definition.consumer_annotated_relation_fields == frozenset({"items"})
    assert definition.consumer_assigned_relation_fields == frozenset()

    # The consumer's annotation object survives collection: a rewrite would
    # leave ``PendingRelationAnnotation`` or a concrete class here instead.
    lazy_reference = _lazy_reference(category_type, "items")
    assert isinstance(lazy_reference, StrawberryLazyReference)
    assert lazy_reference.module == LAZY_TARGET_MODULE

    finalize_django_types()

    items_field = _strawberry_field(category_type, "items")
    assert resolver_function(items_field).__name__ == "many_resolver"

    @strawberry.type
    class Query:
        def _categories(self) -> list[Category]:
            return []

        categories: list[Category] = strawberry.field(
            resolver=_categories,
            graphql_type=list[category_type],
        )

    schema = strawberry.Schema(query=Query)
    lazy_item_type = schema.get_type_by_name("LazyItemType")
    assert lazy_item_type is not None
    assert isinstance(lazy_item_type, StrawberryObjectDefinition)
    assert lazy_item_type.origin is read_attr(lazy_relation_target_module, "LazyItemType")
    assert "items: [LazyItemType!]!" in schema.as_str()


def test_cross_module_lazy_relation_override_wins_over_the_registered_primary_type() -> None:
    """The lazily referenced type wins even when another type is the model's primary.

    Discriminates the override from the auto-synthesis path: with a
    ``Meta.primary = True`` type registered for the same Django model,
    synthesis and the consumer's annotation name different classes, so a
    regression that dropped the override would type the field as the primary.
    """

    class PrimaryItemType(DjangoType):
        class Meta:
            model = Item
            fields = ("id", "name")
            primary = True

    assert registry.get(Item) is PrimaryItemType

    lazy_relation_target_module, category_type = declare_lazy_category_type()

    definition = category_type.__django_strawberry_definition__
    assert definition.consumer_annotated_relation_fields == frozenset({"items"})
    assert definition.consumer_assigned_relation_fields == frozenset()

    lazy_reference = _lazy_reference(category_type, "items")
    assert isinstance(lazy_reference, StrawberryLazyReference)
    assert lazy_reference.module == LAZY_TARGET_MODULE

    finalize_django_types()

    items_field = _strawberry_field(category_type, "items")
    assert resolver_function(items_field).__name__ == "many_resolver"

    @strawberry.type
    class Query:
        def _categories(self) -> list[Category]:
            return []

        categories: list[Category] = strawberry.field(
            resolver=_categories,
            graphql_type=list[category_type],
        )

    schema = strawberry.Schema(query=Query)
    lazy_item_type = schema.get_type_by_name("LazyItemType")
    assert lazy_item_type is not None
    assert isinstance(lazy_item_type, StrawberryObjectDefinition)
    assert lazy_item_type.origin is read_attr(lazy_relation_target_module, "LazyItemType")
    assert "items: [LazyItemType!]!" in schema.as_str()
    assert "PrimaryItemType" not in schema.as_str()


def test_relation_field_class_attribute_shadowing_raises() -> None:
    """Unsupported class attributes cannot silently shadow relation fields.

    The error is attributed to the consumer's ``DjangoType`` subclass
    (``CategoryType``), not the underlying Django model - the shadow lives on
    the class attribute, which is the consumer-visible site, so a stack-trace
    grep for the offending site lands on the right class.
    """
    with pytest.raises(
        ConfigurationError,
        match=r"CategoryType\.items shadows a Django relation field",
    ):

        @definition_raises
        class CategoryType(DjangoType):
            items = None

            class Meta:
                model = Category
                fields = ("id", "name", "items")


def test_assigned_scalar_field_override_keeps_consumer_resolver() -> None:
    """A ``strawberry.field(resolver=...)`` assigned to a scalar column wins.

    Were ``_consumer_assigned_relation_fields`` to collect relation names
    only, a consumer assigning a ``StrawberryField`` to a scalar column
    (e.g. ``name``) would be silently overwritten by the
    auto-synthesized ``str`` annotation. The guard collects scalar
    assignments too and ``_build_annotations`` skips them.
    """

    class CategoryType(DjangoType):
        @strawberry.field
        def name(self) -> str:
            return "overridden"

        class Meta:
            model = Category
            fields = ("id", "name")

    definition = CategoryType.__django_strawberry_definition__
    assert definition.consumer_assigned_scalar_fields == frozenset({"name"})
    assert "name" in definition.consumer_authored_fields
    # The synthesized scalar annotation must not shadow the consumer
    # assignment - the field name does not appear in the generated
    # annotations dict.
    assert "name" not in CategoryType.__annotations__

    finalize_django_types()
    name_field = _strawberry_field(CategoryType, "name")
    assert resolver_function(name_field).__qualname__.endswith("CategoryType.name")


# ---------------------------------------------------------------------------
# Field-surface audits. The empty surface fails at finalize
# (``types/finalizer.py::_audit_field_surface``); two distinct fields one
# schema's ``NameConverter`` names alike fail at that schema's build
# (``schema.py::_refuse_field_name_collisions``), since Strawberry would keep
# one and SILENTLY drop the other, and the name is the schema's, not the
# definition's.
# ---------------------------------------------------------------------------


class _UnderscoreBlindConverter(NameConverter):
    """A converter that drops underscores and lowercases: ``foo_bar`` and ``foobar`` are one name."""

    @override
    def apply_naming_config(self, name: str) -> str:
        return name.replace("_", "").lower()


def _schema_over(
    type_cls: type[DjangoType],
    config: StrawberryConfig | None = None,
) -> DjangoSchema:
    """Finalize, then build a ``DjangoSchema`` whose one root field returns ``type_cls``."""
    finalize_django_types()
    query = strawberry.type(
        type("Query", (), {"__annotations__": {"node": type_cls | None}, "node": None}),
    )
    return DjangoSchema(query=query, config=config)


@strawberry.interface
class _Titled:
    title: str


def _camel_collide_type() -> type[DjangoType]:
    """A DjangoType over two columns, ``foo_bar`` and ``fooBar``."""

    class CamelCollide(models.Model):
        foo_bar: "models.IntegerField[float | int | str, int]" = models.IntegerField()
        fooBar: "models.IntegerField[float | int | str, int]" = models.IntegerField()  # noqa: N815 - intentional collision fixture

        class Meta:
            managed = False
            app_label = "test_field_surface"

    class CamelCollideType(DjangoType):
        class Meta:
            model = CamelCollide
            fields = ("foo_bar", "fooBar")

    return CamelCollideType


def test_camel_case_field_collision_raises_at_default_schema_build() -> None:
    """Two columns the default converter names alike fail the schema build, naming both.

    ``foo_bar`` and ``fooBar`` both publish ``fooBar`` under the default
    ``auto_camel_case=True``; Strawberry keeps one and SILENTLY drops the other.
    """
    type_cls = _camel_collide_type()

    with pytest.raises(ConfigurationError) as exc:
        _ = _schema_over(type_cls)
    message = str(exc.value)
    assert message.startswith("CamelCollideType: fields 'foo_bar' and 'fooBar' both publish ")
    assert "'fooBar'" in message
    # Two declared fields keep the consumer's own levers.
    assert message.endswith("Rename one, give one an explicit name=, or drop one from the type.")


def test_camel_case_field_pair_is_two_fields_without_auto_camel_case() -> None:
    """Under ``auto_camel_case=False`` the same definition publishes both columns."""
    type_cls = _camel_collide_type()

    schema = _schema_over(type_cls, strawberry_config(auto_camel_case=False))

    result = schema.execute_sync(
        '{ t: __type(name: "CamelCollideType") { fields { name type { name } } } }',
    )
    assert result.errors is None, result.errors
    assert set(_introspected_field_types(result, "t")) == {"foo_bar", "fooBar"}


def _camel_collide_set_schema(
    model: type[models.Model],
    family: str,
    config: StrawberryConfig,
) -> DjangoSchema:
    """A schema whose one type over ``model`` filters or orders by ``foo_bar`` and ``fooBar``."""
    registry.clear()
    set_meta = type("Meta", (), {"model": model, "fields": ["foo_bar", "fooBar"]})
    set_base = FilterSet if family == "filter" else OrderSet
    set_cls = type(f"CamelCollide{family.title()}", (set_base,), {"Meta": set_meta})
    node_meta = type(
        "Meta",
        (),
        {
            "model": model,
            "fields": ("id",),
            "interfaces": (relay.Node,),
            "filterset_class" if family == "filter" else "orderset_class": set_cls,
        },
    )
    node_cls = type("CamelCollideSetNode", (DjangoType,), {"Meta": node_meta})
    finalize_django_types()

    @strawberry.type
    class Query:
        nodes: DjangoConnection[node_cls] = DjangoConnectionField(node_cls)

    return DjangoSchema(query=Query, config=config)


@pytest.mark.parametrize(
    ("family", "input_type", "family_label"),
    [
        ("filter", "CamelCollideFilterInputType", "FilterSet"),
        ("order", "CamelCollideOrderInputType", "OrderSet"),
    ],
)
def test_generated_set_input_pair_is_refused_only_where_the_schema_names_it_alike(
    family: str,
    input_type: str,
    family_label: str,
) -> None:
    """A filter / order input field pair the converter names alike is refused per schema.

    Generated input fields carry no ``name=``, so ``foo_bar`` and ``fooBar`` both
    publish ``fooBar`` under the default config and the build names the generated
    input type, the set and the two members; under ``auto_camel_case=False`` they
    are two fields.
    """

    class CamelCollideSetModel(models.Model):
        foo_bar: "models.IntegerField[float | int | str, int]" = models.IntegerField()
        fooBar: "models.IntegerField[float | int | str, int]" = models.IntegerField()  # noqa: N815 - intentional collision fixture

        class Meta:
            managed = False
            app_label = "test_field_surface"

    with pytest.raises(ConfigurationError) as exc:
        _ = _camel_collide_set_schema(CamelCollideSetModel, family, strawberry_config())
    assert exc.type is ConfigurationError
    assert str(exc.value) == (
        f"{input_type}: fields 'foo_bar' and 'fooBar' both publish the GraphQL field name "
        "'fooBar' under this schema's name converter, so one would silently replace the "
        f"other. {family_label} 'CamelCollide{family.title()}' generates them from members "
        "'foo_bar' and 'fooBar'. Drop one via Meta.fields / Meta.exclude."
    )

    schema = _camel_collide_set_schema(
        CamelCollideSetModel,
        family,
        strawberry_config(auto_camel_case=False),
    )
    result = schema.execute_sync(
        f'{{ t: __type(name: "{input_type}") {{ inputFields {{ name }} }} }}',
    )
    assert result.errors is None, result.errors
    assert result.data is not None
    data: dict[str, object] = result.data
    input_fields = require(require(data["t"], is_object_dict)["inputFields"], is_object_list)
    names = {require(field, is_object_dict)["name"] for field in input_fields}
    assert {"foo_bar", "fooBar"} <= names


def test_custom_name_converter_collision_raises_at_schema_build() -> None:
    """A collision only a custom ``NameConverter`` creates fails that schema's build.

    ``foo_bar`` and ``foobar`` are distinct under the default config and under
    ``auto_camel_case=False``; the converter names both ``foobar``.
    """

    class ConverterCollide(models.Model):
        foo_bar: "models.IntegerField[float | int | str, int]" = models.IntegerField()
        foobar: "models.IntegerField[float | int | str, int]" = models.IntegerField()

        class Meta:
            managed = False
            app_label = "test_field_surface"

    class ConverterCollideType(DjangoType):
        class Meta:
            model = ConverterCollide
            fields = ("foo_bar", "foobar")

    with pytest.raises(ConfigurationError) as exc:
        _ = _schema_over(
            ConverterCollideType,
            strawberry_config(name_converter=_UnderscoreBlindConverter()),
        )
    message = str(exc.value)
    assert message.startswith(
        "ConverterCollideType: fields 'foo_bar' and 'foobar' both publish the GraphQL "
        "field name 'foobar'",
    )
    # The default config publishes both, so the refusal is the converter's.
    assert _schema_over(ConverterCollideType).get_type_by_name("ConverterCollideType") is not None


def test_explicit_graphql_field_name_collision_raises_at_schema_build() -> None:
    """An explicit Strawberry ``name=`` collides with the column the converter names alike."""

    class ExplicitNameCollision(models.Model):
        foo_bar: "models.IntegerField[float | int | str, int]" = models.IntegerField()

        class Meta:
            app_label = "test_field_surface"
            managed = False

    class ExplicitNameCollisionType(DjangoType):
        def _custom(self) -> int:
            return 1

        custom: int = strawberry.field(resolver=_custom, name="fooBar")

        class Meta:
            model = ExplicitNameCollision
            fields = ("foo_bar",)

    with pytest.raises(ConfigurationError) as exc:
        _ = _schema_over(ExplicitNameCollisionType)
    message = str(exc.value)
    assert message.startswith("ExplicitNameCollisionType: fields ")
    assert "'custom'" in message
    assert "'foo_bar'" in message


def test_str_enum_graphql_field_name_collision_raises_naming_the_wire_text() -> None:
    """A ``(str, Enum)`` member given as ``name=`` collides as the text it publishes.

    The StrEnum idiom on the 3.10 floor: ``str()`` of the member renders
    ``Spelling.FOO_BAR``, but the schema publishes ``fooBar``, so the refusal
    names the wire text.
    """

    class Spelling(str, enum.Enum):
        FOO_BAR = "fooBar"

    class EnumNameCollision(models.Model):
        foo_bar: "models.IntegerField[float | int | str, int]" = models.IntegerField()

        class Meta:
            app_label = "test_field_surface"
            managed = False

    class EnumNameCollisionType(DjangoType):
        def _custom(self) -> int:
            return 1

        custom: int = strawberry.field(resolver=_custom, name=Spelling.FOO_BAR)

        class Meta:
            model = EnumNameCollision
            fields = ("foo_bar",)

    with pytest.raises(ConfigurationError) as exc:
        _ = _schema_over(EnumNameCollisionType)
    assert "the GraphQL field name 'fooBar' under" in str(exc.value)


def test_relay_suppressed_pk_does_not_collide_with_real_consumer_field() -> None:
    """A selected pk removed by Relay is not part of the settled GraphQL surface."""

    class RenamedPrimaryKey(models.Model):
        legacy_id: "models.AutoField[int | str, int]" = models.AutoField(
            primary_key=True,
        )

        class Meta:
            app_label = "test_field_surface"
            managed = False

    class RenamedPrimaryKeyType(DjangoType):
        @strawberry.field
        def legacyId(self) -> str:  # noqa: N802 - the camelCase attribute is the wire name, not shadowing legacy_id
            return "visible"

        class Meta:
            model = RenamedPrimaryKey
            fields = ("legacy_id",)
            interfaces = (relay.Node,)

    finalize_django_types()

    field_names = {
        field.graphql_name or field.python_name
        for field in get_object_definition(RenamedPrimaryKeyType, strict=True).fields
    }
    assert field_names == {"id", "legacyId"}


def test_relation_connection_does_not_collide_with_relay_suppressed_pk() -> None:
    """A generated connection may reuse the Python name of a suppressed pk column."""

    class Target(models.Model):
        name: "models.CharField[str | int, str]" = models.CharField(max_length=20)

        class Meta:
            app_label = "test_field_surface"
            managed = False

    class Source(models.Model):
        items_connection: "models.AutoField[int | str, int]" = models.AutoField(
            primary_key=True,
        )
        items: "models.ManyToManyField[Target, models.Model]" = models.ManyToManyField(Target)

        class Meta:
            app_label = "test_field_surface"
            managed = False

    class TargetType(DjangoType):
        class Meta:
            model = Target
            fields = ("id", "name")
            interfaces = (relay.Node,)

    assert registry.get(Target) is TargetType

    class SourceType(DjangoType):
        class Meta:
            model = Source
            fields = ("items_connection", "items")
            interfaces = (relay.Node,)

    finalize_django_types()

    field_names = {
        field.graphql_name or field.python_name
        for field in get_object_definition(SourceType, strict=True).fields
    }
    assert field_names == {"id", "items_connection"}


def test_relay_interface_field_prevents_false_empty_surface() -> None:
    """The inherited Relay id is a real field even when no model field is selected."""

    class RelayOnlyModel(models.Model):
        class Meta:
            app_label = "test_field_surface"
            managed = False

    class RelayOnlyType(DjangoType):
        class Meta:
            model = RelayOnlyModel
            fields = ()
            interfaces = (relay.Node,)

    finalize_django_types()

    field_names = {
        field.graphql_name or field.python_name
        for field in get_object_definition(RelayOnlyType, strict=True).fields
    }
    assert field_names == {"id"}


def test_empty_field_surface_raises() -> None:
    """A DjangoType with no GraphQL fields (``Meta.fields = ()``) fails loud at finalize.

    Strawberry would otherwise raise the generic ``Type <X> must define one or more
    fields`` with no DjangoType attribution; the audit names the type and its model.
    """

    class EmptySurface(models.Model):
        name: "models.CharField[str | int, str]" = models.CharField(max_length=10)

        class Meta:
            managed = False
            app_label = "test_field_surface"

    class EmptySurfaceType(DjangoType):
        class Meta:
            model = EmptySurface
            fields = ()

    assert registry.get(EmptySurface) is EmptySurfaceType

    with pytest.raises(ConfigurationError) as exc:
        finalize_django_types()
    message = str(exc.value)
    assert "EmptySurfaceType" in message
    assert "no GraphQL fields" in message


def test_child_type_inherits_parent_field_surface() -> None:
    """A child with ``Meta.fields = ()`` publishes its concrete parent's consumer field.

    The parent is a registered ``DjangoType`` the same finalize decorates first, so
    Strawberry's dataclass inheritance carries ``extra`` onto the child even though
    the child selects no model field of its own.
    """

    class InheritedSurface(models.Model):
        name: "models.CharField[str | int, str]" = models.CharField(max_length=10)

        class Meta:
            managed = False
            app_label = "test_field_surface"

    class InheritedParentType(DjangoType):
        def _extra(self) -> int:
            return 7

        extra: int = strawberry.field(resolver=_extra)

        class Meta:
            model = InheritedSurface
            fields = ()
            primary = True

    child_meta = type("Meta", (), {"model": InheritedSurface, "fields": ()})
    InheritedChildType = type(
        "InheritedChildType",
        (InheritedParentType,),
        {"Meta": child_meta, "__module__": __name__},
    )

    finalize_django_types()

    child_fields = {
        field.python_name
        for field in get_object_definition(InheritedChildType, strict=True).fields
    }
    assert child_fields == {"extra"}


def _extending(
    parents: tuple[type[object], ...],
    fields: tuple[str, ...] | None,
    *,
    model: type[models.Model] = Leaflet,
    meta: Mapping[str, object] | None = None,
    **namespace: object,
) -> type[DjangoType]:
    """A ``ChildType`` over ``model`` that extends ``parents``; ``fields=None`` leaves the key out."""
    declared = {"model": model, **({} if fields is None else {"fields": fields}), **(meta or {})}
    body = {"Meta": type("Meta", (), declared), "__module__": __name__, **namespace}
    return require_class(type("ChildType", parents, body), DjangoType)


def _parent(
    fields: tuple[str, ...],
    *,
    base: type[DjangoType] = DjangoType,
    meta: Mapping[str, object] | None = None,
    **namespace: object,
) -> type[DjangoType]:
    """The primary ``ParentType`` over ``Leaflet``, with the types its relations reach."""
    node = "interfaces" in (meta or {})
    _ = make_django_type("GenreType", Genre, ("id", "name"), node=node)
    _ = make_django_type("ShelfType", Shelf, ("id", "code"), node=node)
    declared = {
        "model": Leaflet,
        "fields": fields,
        "primary": True,
        **(meta or {}),
    }
    body = {"Meta": type("Meta", (), declared), "__module__": __name__, **namespace}
    return require_class(type("ParentType", (base,), body), DjangoType)


def _published(type_cls: type[DjangoType]) -> set[str]:
    """The Python names ``type_cls`` publishes after ``finalize_django_types()``."""
    finalize_django_types()
    return {field.python_name for field in get_object_definition(type_cls, strict=True).fields}


def _fixed_text() -> str:
    return "by hand"


_NODE = {"interfaces": (relay.Node,)}
_LIST = {**_NODE, "relation_shapes": {"genres": "list"}}
_BOTH = {**_NODE, "relation_shapes": {"genres": "both"}}


@pytest.mark.parametrize(
    ("child", "leaked"),
    [
        (lambda: _extending((_parent(("id", "title")),), ("id",)), "title"),
        (
            lambda: _extending(
                (_parent(("id", "title", "kind")),),
                None,
                meta={
                    "exclude": (
                        "kind",
                        "scan",
                        "shelf",
                        "genres",
                    ),
                },
            ),
            "kind",
        ),
        (lambda: _extending((_parent(("id", "title", "kind")),), ("id", "title")), "kind"),
        (lambda: _extending((_parent(("id", "scan")),), ("id",)), "scan"),
        (lambda: _extending((_parent(("id", "shelf", "genres")),), ("id",)), "genres shelf"),
        (
            lambda: _extending(
                (_parent(("id", "title"), __annotations__={"title": auto}),),
                ("id",),
            ),
            "title",
        ),
        (
            lambda: _extending((_parent(("id", "genres"), meta=_NODE),), ("id",), meta=_NODE),
            "genres_connection",
        ),
        (
            lambda: _extending(
                (_parent(("id", "genres"), meta=_LIST),),
                ("id", "genres"),
                meta=_NODE,
            ),
            "genres",
        ),
        (
            lambda: _extending(
                (_parent(("id", "genres"), meta=_NODE),),
                ("id", "genres"),
                meta=_LIST,
            ),
            "genres_connection",
        ),
        (
            lambda: _extending(
                (_parent(("id", "title")),),
                ("id", "title"),
                meta={**_NODE, "globalid_strategy": "type"},
            ),
            "id",
        ),
        (lambda: _extending((_parent(("id", "title")),), ("id",), model=ProxyLeaflet), "title"),
        (
            lambda: _extending(
                (_parent(("id", "title")),),
                ("id", "folds"),
                model=FoldedLeaflet,
            ),
            "title",
        ),
        (lambda: _extending((_parent(("id", "title")),), ("id",), title=None), "title"),
        (
            lambda: _extending(
                (_parent(("id", "title")),),
                ("id",),
                __annotations__={"title": strawberry.Private[str]},
            ),
            "title",
        ),
        (
            lambda: _extending(
                (_parent(("id", "title")),),
                ("id",),
                __annotations__={"title": ClassVar[str]},
            ),
            "title",
        ),
        (
            lambda: _extending(
                (
                    type("Mixin", (), {"title": strawberry.field(resolver=_fixed_text)}),
                    _parent(("id", "title")),
                ),
                ("id",),
            ),
            "title",
        ),
    ],
    ids=[
        "fields",
        "exclude",
        "choice-enum",
        "file-column",
        "relations",
        "auto-on-the-parent",
        "connection",
        "list-form",
        "connection-form",
        "relay-key",
        "proxy",
        "multi-table-child",
        "none-on-the-child",
        "private-on-the-child",
        "classvar-on-the-child",
        "plain-mixin-over-the-parent",
    ],
)
def test_a_field_only_a_concrete_parents_meta_generates_is_refused(
    child: Callable[[], type[DjangoType]],
    leaked: str,
) -> None:
    """Strawberry would publish it on the child, so finalization names both types and the field.

    Nothing the child writes over the name takes it away.
    """
    _ = child()
    names = ", ".join(f"ParentType.{name}" for name in leaked.split())

    with pytest.raises(ConfigurationError) as exc:
        finalize_django_types()
    assert str(exc.value) == (
        "ChildType would publish fields that only the Meta of a type it extends generates: "
        f"{names}. Name each in Meta.fields on ChildType, with that type's Meta.interfaces "
        "and Meta.relation_shapes form, or move what the types share to a Meta-less "
        "DjangoType base and extend that."
    )


@pytest.mark.parametrize(
    ("child", "leaked", "unnamed"),
    [
        (
            lambda: _extending(
                (_parent(("id", "genres"), meta=_NODE),),
                ("id", "genres"),
                meta={**_NODE, "globalid_strategy": "type"},
                __annotations__={"genres": list[registry.get(Genre)]},
            ),
            "ParentType.genres_connection",
            "genres_connection",
        ),
        (
            lambda: _extending(
                (
                    make_django_type(
                        "VenueType",
                        Venue,
                        ("id", "lendingdesk"),
                        node=False,
                    ),
                    make_django_type("DeskType", LendingDesk, ("id",), node=False),
                )[:1],
                ("id",),
                model=LendingDesk,
                meta={"primary": True},
            ),
            "VenueType.lendingdesk",
            "lendingdesk",
        ),
    ],
    ids=["connection-of-an-annotated-relation", "link-down-to-the-child-model"],
)
def test_a_field_the_child_cannot_select_is_refused_with_the_base_alone_as_the_remedy(
    child: Callable[[], type[DjangoType]],
    leaked: str,
    unnamed: str,
) -> None:
    """``Meta.fields`` has no name for it, so the refusal does not send the reader there."""
    _ = child()

    with pytest.raises(ConfigurationError) as exc:
        finalize_django_types()
    assert str(exc.value) == (
        "ChildType would publish fields that only the Meta of a type it extends generates: "
        f"{leaked}. Meta.fields on ChildType cannot generate {unnamed}: move what the types share "
        "to a Meta-less DjangoType base and extend that."
    )


@pytest.mark.parametrize(
    "mark",
    [strawberry.Private[str], ClassVar[str]],
    ids=["private", "classvar"],
)
@pytest.mark.parametrize(
    "parent",
    [
        lambda: _parent(("id", "title")),
        lambda: _parent(("id", "title"), __annotations__={"title": str}),
        lambda: _parent(
            ("id", "title"),
            title=strawberry.field(resolver=lambda: "", graphql_type=str),
        ),
    ],
    ids=["generated", "annotated", "assigned"],
)
def test_a_selected_field_the_child_marks_private_is_refused_over_the_parents(
    parent: Callable[[], type[DjangoType]],
    mark: object,
) -> None:
    """Strawberry drops the child's mark and publishes the parent's field, column and all."""
    _ = _extending(
        (parent(),),
        ("id", "title"),
        __annotations__={"title": mark},
    )

    with pytest.raises(ConfigurationError) as exc:
        finalize_django_types()
    assert str(exc.value) == (
        "ChildType marks strawberry.Private or ClassVar fields that a type it extends publishes: "
        "ParentType.title. Strawberry would publish them on ChildType all the same. Remove the "
        "annotation, or move what the types share to a Meta-less DjangoType base and extend that."
    )


def test_a_selected_field_the_child_marks_private_is_refused_over_an_interfaces() -> None:
    """The interface publishes it too, and no private field can implement it."""
    _ = _extending(
        (DjangoType,),
        ("id", "title"),
        meta={"interfaces": (_Titled,)},
        __annotations__={"title": strawberry.Private[str]},
    )

    with pytest.raises(ConfigurationError, match=r"extends publishes: _Titled\.title\."):
        finalize_django_types()


def test_a_second_finalize_refuses_the_type_with_the_parents_field() -> None:
    """The refusal comes after decoration, so a rerun refuses the type whose class it converted."""
    _ = _extending((_parent(("id", "title")),), ("id",))
    with pytest.raises(ConfigurationError, match=r"ParentType\.title"):
        finalize_django_types()

    with pytest.raises(ConfigurationError, match="failed while decorating ChildType, after"):
        finalize_django_types()
    assert not registry.is_finalized()


def test_each_concrete_type_whose_meta_generates_a_left_out_field_is_named() -> None:
    """Two parents answer for a field each; a grandchild answers for the nearest type's."""
    near = _extending((_parent(("id", "title")),), ("id", "title", "kind"), meta={"name": "Near"})
    side = make_django_type("SideType", Leaflet, ("id", "shelf"), node=False)
    _ = _extending((near, side), ("id",))

    with pytest.raises(ConfigurationError) as exc:
        finalize_django_types()
    assert "generates: ChildType.kind, ChildType.title, SideType.shelf. Name" in str(exc.value)


@pytest.mark.parametrize(
    ("child", "published"),
    [
        (lambda: _extending((_parent(("id", "title")),), ("id", "title")), "id title"),
        (lambda: _extending((_parent(("id",)),), ("id", "title")), "id title"),
        (
            lambda: _extending((_parent(("title", "id"), meta=_NODE),), ("title",), meta=_NODE),
            "_id title",
        ),
        (
            lambda: _extending(
                (_parent(("id", "genres"), meta=_BOTH),),
                ("id", "genres"),
                meta=_BOTH,
            ),
            "_id genres genres_connection",
        ),
        (
            lambda: _extending(
                (_parent(("id", "title"), __annotations__={"title": str}),),
                ("id",),
            ),
            "id title",
        ),
        (
            lambda: _extending(
                (_parent(("id", "title"), title=strawberry.field(resolver=_fixed_text)),),
                ("id",),
            ),
            "id title",
        ),
        (
            lambda: _extending(
                (_parent(("id", "genres"), __annotations__={"genres": list[int]}),),
                ("id",),
            ),
            "genres id",
        ),
        (
            lambda: _extending(
                (_parent(("id", "title"), meta=_NODE),),
                ("id", "title"),
                meta={**_NODE, "globalid_strategy": "type"},
                __annotations__={"title": relay.NodeID[str]},
            ),
            "_id title",
        ),
        (
            lambda: _extending(
                (_parent(("id", "title")),),
                ("id",),
                title=strawberry.field(resolver=_fixed_text),
            ),
            "id title",
        ),
        (
            lambda: _extending(
                (
                    _parent(
                        ("id", "title"),
                        base=type("Base", (DjangoType,), {"title": strawberry.field(default="")}),
                    ),
                ),
                ("id",),
            ),
            "id title",
        ),
        (
            lambda: _extending(
                (_parent(("id",), meta={"interfaces": (_Titled,)}),),
                ("id",),
                meta={"interfaces": (_Titled,)},
            ),
            "id title",
        ),
    ],
    ids=[
        "the-same-names",
        "more-names",
        "relay-id",
        "both-forms",
        "annotated-on-the-parent",
        "assigned-on-the-parent",
        "relation-annotated-on-the-parent",
        "node-id-on-the-child",
        "assigned-on-the-child",
        "assigned-on-a-shared-base",
        "interface",
    ],
)
def test_a_child_publishes_its_own_fields_and_those_declared_by_hand(
    child: Callable[[], type[DjangoType]],
    published: str,
) -> None:
    """A field written in a parent's class body, a shared base or an interface is inherited."""
    assert _published(child()) == set(published.split())


def test_types_sharing_a_meta_less_base_publish_their_own_selections() -> None:
    """The refusal's second remedy: nothing one type's ``Meta`` generates reaches the other."""
    base = type("Base", (DjangoType,), {"title": strawberry.field(default="")})
    wide = _parent(("id", "title", "kind"), base=base)
    narrow = _extending((base,), ("id",))
    titled = _extending((base,), ("id", "title"), meta={"name": "Titled"})

    assert _published(narrow) == {"id"}
    assert _published(titled) == {"id", "title"}
    assert _published(wide) == {"id", "title", "kind"}


class _Guard(BasePermission):
    """A permission class no test here asks."""

    @override
    def has_permission(
        self,
        source: object,
        info: strawberry.Info[object, object],
        **kwargs: object,
    ) -> bool:
        raise NotImplementedError


def _guarded() -> object:
    return object_result(strawberry.field, permission_classes=[_Guard])


@strawberry.interface
class Coded:
    """An interface a shelf's type implements."""

    code: str


def _shelved(shelf: object = None) -> type[object]:
    """An interface that declares the leaflet's shelf, assigned ``shelf`` when there is one."""
    declared = {} if shelf is None else {"shelf": shelf}
    body = {"__annotations__": {"shelf": registry.get(Shelf)}, **declared}
    return strawberry.interface(type("Shelved", (), body))


def _leaflet(
    declare: Callable[[], Mapping[str, object]],
    *,
    interface: Callable[[], type[object]] | None = None,
) -> type[DjangoType]:
    """A type over ``Leaflet`` that selects ``id`` alone and declares the rest by hand."""
    _ = make_django_type("GenreType", Genre, ("id", "name"), node=False)
    _ = make_django_type("ShelfType", Shelf, ("id", "code"), node=False)
    meta = {} if interface is None else {"interfaces": (interface(),)}
    declared = {"model": Leaflet, "fields": ("id",), **meta}
    body = {"Meta": type("Meta", (), declared), "__module__": __name__, **declare()}
    return require_class(type("ChildType", (DjangoType,), body), DjangoType)


@pytest.mark.parametrize(
    ("declare", "interface", "named"),
    [
        (lambda: {"__annotations__": {"shelf": registry.get(Shelf)}}, None, "shelf"),
        (
            lambda: {
                "__annotations__": {
                    "shelf": registry.get(Shelf),
                    "genres": list[registry.get(Genre)],
                },
            },
            None,
            "genres, shelf",
        ),
        (
            lambda: {
                "__annotations__": {"shelf": registry.get(Shelf)},
                "shelf": strawberry.field(description="Where it stands."),
            },
            None,
            "shelf",
        ),
        (
            lambda: {"__annotations__": {"shelf": registry.get(Shelf)}, "shelf": _guarded()},
            None,
            "shelf",
        ),
        (dict, _shelved, "shelf"),
    ],
    ids=[
        "annotated",
        "two",
        "assigned-options",
        "assigned-guard",
        "interface",
    ],
)
def test_a_published_relation_meta_fields_leaves_out_is_refused(
    declare: Callable[[], Mapping[str, object]],
    interface: Callable[[], type[object]] | None,
    named: str,
) -> None:
    """Strawberry would read it off the row, past the target type's ``get_queryset``."""
    _ = _leaflet(declare, interface=interface)

    with pytest.raises(ConfigurationError) as exc:
        finalize_django_types()
    assert str(exc.value) == (
        "ChildType publishes relations of Leaflet that Meta.fields leaves out and no resolver "
        f"answers: {named}. Their rows would skip the target type's get_queryset and the "
        "optimizer. Name each in Meta.fields, or give the field a resolver."
    )


def test_a_reverse_relation_is_refused_under_the_name_the_row_holds_it_by() -> None:
    """Strawberry reads ``repairticket_set``; ``Meta.fields`` and its field go by the query name."""
    ticket_type = make_django_type("TicketType", RepairTicket, ("id",), node=False)
    _ = _extending(
        (DjangoType,),
        ("id",),
        model=Venue,
        __annotations__={"repairticket_set": list[ticket_type]},
    )

    with pytest.raises(
        ConfigurationError,
        match="no resolver answers: repairticket_set\\.",
    ) as exc:
        finalize_django_types()
    assert str(exc.value).endswith(
        "Name each in Meta.fields, declaring repairticket_set as repairticket, or give the field a "
        "resolver.",
    )


@pytest.mark.parametrize("quoted", [True, False])
def test_a_private_relation_meta_fields_leaves_out_is_no_field(*, quoted: bool) -> None:
    """A quoted mark is still among Strawberry's fields at finalization, and no schema has it."""
    mark = "strawberry.Private[object]" if quoted else strawberry.Private[object]
    child = _leaflet(lambda: {"__annotations__": {"shelf": mark}})
    finalize_django_types()

    query = strawberry.type(type("Query", (), {"__annotations__": {"leaflet": child}}))
    assert "shelf" not in DjangoSchema(query=query, config=strawberry_config()).as_str()


def test_the_list_form_a_relay_type_replaced_points_to_relation_shapes() -> None:
    """The relation is selected, so naming it in ``Meta.fields`` would change nothing."""
    genre_type = make_django_type("GenreType", Genre, ("id", "name"))
    listed = strawberry.interface(
        type("Listed", (), {"__annotations__": {"genres": list[genre_type]}}),
    )
    _ = _extending(
        (DjangoType,),
        ("id", "genres"),
        meta={"interfaces": (relay.Node, listed)},
    )

    with pytest.raises(ConfigurationError) as exc:
        finalize_django_types()
    assert str(exc.value) == (
        "ChildType publishes the list form of genres, which only a base or an interface declares: "
        'a Relay type generates a connection in its place. Set Meta.relation_shapes to "both" or '
        '"list" for each.'
    )


def test_a_query_name_only_an_interface_declares_points_to_relation_shapes() -> None:
    """A venue holds ``repairticket_set`` and no ``repairticket``: only a generated list reads it."""
    ticket_type = make_django_type("TicketType", RepairTicket, ("id", "code"))
    listed = strawberry.interface(
        type("Ticketed", (), {"__annotations__": {"repairticket": list[ticket_type]}}),
    )
    _ = _extending(
        (DjangoType,),
        ("id", "repairticket"),
        model=Venue,
        meta={"interfaces": (relay.Node, listed)},
    )

    with pytest.raises(
        ConfigurationError,
        match=r'the list form of repairticket, .* Set Meta\.relation_shapes to "both" or "list"',
    ):
        finalize_django_types()


def test_a_query_name_the_model_answers_itself_is_published(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The row's own ``repairticket`` is read, as any attribute an interface declares."""
    monkeypatch.setattr(Venue, "repairticket", None, raising=False)
    ticket_type = make_django_type("TicketType", RepairTicket, ("id", "code"))
    latest = strawberry.interface(
        type("Ticketed", (), {"__annotations__": {"repairticket": ticket_type | None}}),
    )
    child = _extending(
        (DjangoType,),
        ("id", "repairticket"),
        model=Venue,
        meta={"interfaces": (relay.Node, latest)},
    )

    assert "repairticket" in _published(child)


def _shelf_types(*, secondary_hook: bool) -> tuple[type[DjangoType], type[DjangoType]]:
    """The primary type over a shelf, with a hook, and a secondary with one if asked."""

    def get_queryset(
        _cls: type[DjangoType],
        queryset: models.QuerySet[Shelf],
        _info: object,
    ) -> models.QuerySet[Shelf]:
        return queryset

    hook = {"get_queryset": classmethod(get_queryset)}
    first, second = (
        make_django_type(
            name,
            Shelf,
            ("id", "code"),
            node=False,
            meta_extra={"interfaces": (Coded,), "primary": name == "ShelfType"},
            namespace_extra=hook if name == "ShelfType" or secondary_hook else None,
        )
        for name in ("ShelfType", "OtherShelfType")
    )
    return first, second


#: The module the lazy spellings below name, filled by each as it declares its types.
_LAZY_SHELVES = "lazy_shelves"


@pytest.fixture
def lazy_shelves(monkeypatch: pytest.MonkeyPatch) -> None:
    """An importable module for ``strawberry.lazy`` to read."""
    monkeypatch.setitem(sys.modules, _LAZY_SHELVES, types.ModuleType(_LAZY_SHELVES))


def _lazy(name: str, held: object) -> object:
    """``held`` by a lazy reference to ``name``, where the module holds it."""
    setattr(sys.modules[_LAZY_SHELVES], name, held)
    return Annotated[name, strawberry.lazy(_LAZY_SHELVES)]


def _union(*members: object) -> object:
    """A union of ``members``, which a type checker cannot read as types."""
    either = object_result(operator.getitem, read_attr(typing, "Union"), members)
    return Annotated[either, strawberry.union("Holder")]


def _lazy_members(first: type[DjangoType], second: type[DjangoType]) -> object:
    return _union(_lazy("First", first), _lazy("Second", second))


def _one_lazy_member(first: type[DjangoType], second: type[DjangoType]) -> object:
    return _union(first, _lazy("Second", second))


def _lazy_union(first: type[DjangoType], second: type[DjangoType]) -> object:
    return _lazy("Holder", _union(first, second))


def _lazy_union_member(first: type[DjangoType], second: type[DjangoType]) -> object:
    """Strawberry merges a union named by a union's member into it."""
    return Annotated[_lazy("Holder", _union(first, second)) | first, strawberry.union("Outer")]


def _quoted_union(first: type[DjangoType], second: type[DjangoType]) -> object:
    """The whole annotation as text, as ``from __future__ import annotations`` leaves it."""
    _ = _lazy_union(first, second)
    return f"sys.modules['{_LAZY_SHELVES}'].Holder"


def _interface(_first: type[DjangoType], _second: type[DjangoType]) -> object:
    return Coded


def _lazy_interface(_first: type[DjangoType], _second: type[DjangoType]) -> object:
    return Annotated["Coded", strawberry.lazy(__name__)]


_ABSTRACT = pytest.mark.parametrize(
    "abstract",
    [
        _union,
        _lazy_members,
        _one_lazy_member,
        _lazy_union,
        _lazy_union_member,
        _quoted_union,
        _interface,
        _lazy_interface,
    ],
)


@_ABSTRACT
@pytest.mark.usefixtures("lazy_shelves")
def test_a_relation_published_past_a_members_own_hook_is_refused(
    abstract: Callable[[type[DjangoType], type[DjangoType]], object],
) -> None:
    """One type's ``get_queryset`` scopes a relation, and the member a row becomes may hide it."""
    declared = {"shelf": abstract(*_shelf_types(secondary_hook=True))}
    _ = _extending((DjangoType,), ("id", "shelf"), __annotations__=declared)

    with pytest.raises(ConfigurationError) as exc:
        finalize_django_types()
    assert str(exc.value) == (
        "ChildType.shelf would publish rows of Shelf past the get_queryset of OtherShelfType: a "
        "relation is scoped by the hook of one type over Shelf. Annotate one DjangoType over "
        "Shelf, or give the field a resolver that calls each hook itself."
    )


@_ABSTRACT
@pytest.mark.usefixtures("lazy_shelves")
def test_a_relation_whose_members_have_no_other_hook_is_published(
    abstract: Callable[[type[DjangoType], type[DjangoType]], object],
) -> None:
    """The hook asked is the registered type's, the only one there is."""
    declared = {"shelf": abstract(*_shelf_types(secondary_hook=False))}
    child = _extending((DjangoType,), ("id", "shelf"), __annotations__=declared)

    assert _published(child) == {"id", "shelf"}


def _one(member: object) -> object:
    return member


def _one_lazily(member: object) -> object:
    return _lazy("Only", member)


def _one_quoted(member: object) -> object:
    _ = _lazy("Only", member)
    return f"sys.modules['{_LAZY_SHELVES}'].Only | None"


def _place(*_members: object) -> object:
    return Coded


def test_an_annotated_relation_with_a_resolver_of_its_own_is_published() -> None:
    """The resolver serves the rows, so it is what asks each member's hook."""
    child = _extending(
        (DjangoType,),
        ("id", "shelf"),
        model=Book,
        __annotations__={"shelf": _union(*_shelf_types(secondary_hook=True))},
        shelf=strawberry.field(resolver=lambda: None),
    )

    assert _published(child) == {"id", "shelf"}


@pytest.mark.usefixtures("lazy_shelves")
def test_a_refused_relation_takes_the_type_its_name_is_bound_to_next() -> None:
    """The refusal leaves no target behind, so the next finalize reads the name afresh."""
    first, second = _shelf_types(secondary_hook=True)
    child = _extending(
        (DjangoType,),
        ("id", "shelf"),
        model=Book,
        __annotations__={"shelf": _lazy("Only", _union(first, second))},
    )
    with pytest.raises(ConfigurationError, match="past the get_queryset of OtherShelfType: "):
        finalize_django_types()

    _ = _lazy("Only", second)
    finalize_django_types()

    assert child.__django_strawberry_definition__.published_relation_target("shelf") is (
        second.__django_strawberry_definition__
    )


class _Answering(NamedTuple):
    """The types over a relation's model and the models around it, and those its field names.

    A name ending in ``*`` has a ``get_queryset``, and one beginning with ``!`` an ``is_type_of``
    of its own. ``field`` spells the annotation from the ``members``.
    """

    relation: tuple[type[models.Model], str]
    declared: str
    field: Callable[..., object]
    members: str
    skipped: str = ""


_ANSWERING_MODELS: dict[str, type[models.Model]] = {
    "Venue": Venue,
    "Open": OpenVenue,
    "Desk": LendingDesk,
    "Kiosk": SelfServeDesk,
    "Branch": Branch,
    "Visible": VisibleBranch,
    "Signed": ProxyBranch,
    "Left": LnkLeft,
    "Right": LnkRight,
}
_KIOSK = (KioskFault, "kiosk")
_VENUE = (RepairTicket, "venue")
_BRANCH = (BranchSignage, "branch")
_RIGHT = (LnkRightNote, "right")


def _answering(shape: _Answering) -> type[DjangoType]:
    """A ``ChildType`` publishing ``shape``'s relation as its field."""

    def get_queryset(
        _cls: type[DjangoType],
        queryset: models.QuerySet[models.Model],
        _info: object,
    ) -> models.QuerySet[models.Model]:
        return queryset

    def is_type_of(_row: object, _info: object) -> bool:
        return True

    made: dict[str, type[DjangoType]] = {}
    for spelled in shape.declared.split():
        name = spelled.strip("!*")
        made[name] = make_django_type(
            f"{name}Type",
            _ANSWERING_MODELS[name],
            ("right_key",) if name == "Right" else ("id",),
            node=False,
            meta_extra={"interfaces": (Coded,)},
            namespace_extra={
                "code": strawberry.field(resolver=_fixed_text),
                **({"get_queryset": classmethod(get_queryset)} if "*" in spelled else {}),
                **({"is_type_of": staticmethod(is_type_of)} if "!" in spelled else {}),
            },
        )
    model, name = shape.relation
    declared = {name: shape.field(*(made[member] for member in shape.members.split()))}
    return _extending((DjangoType,), ("id", name), model=model, __annotations__=declared)


@pytest.mark.usefixtures("lazy_shelves")
@pytest.mark.parametrize(
    "shape",
    [
        pytest.param(_Answering(_KIOSK, "Kiosk* Desk*", _one, "Desk", "Desk"), id="parent"),
        pytest.param(
            _Answering(_KIOSK, "Kiosk Desk*", _one_quoted, "Desk", "Desk"),
            id="parent-quoted",
        ),
        pytest.param(
            _Answering(_KIOSK, "Desk*", _one_lazily, "Desk", "Desk"),
            id="parent-lazy-and-no-type-over-the-model",
        ),
        pytest.param(
            _Answering(_KIOSK, "Kiosk* Desk*", _place, "", "Desk"),
            id="parent-beside-the-child-under-an-interface",
        ),
        pytest.param(
            _Answering(_KIOSK, "Kiosk* Venue* Desk*", _union, "Venue Desk", "Desk"),
            id="nearest-of-two-parents",
        ),
        pytest.param(
            _Answering(_KIOSK, "!Kiosk* Desk*", _union, "Desk Kiosk", "Desk"),
            id="the-nearer-can-turn-a-row-away",
        ),
        pytest.param(
            _Answering(_KIOSK, "Kiosk* !Desk*", _union, "Kiosk Desk", "Desk"),
            id="the-parent-can-take-any-row",
        ),
        pytest.param(
            _Answering(
                _VENUE,
                "Venue Desk* Open*",
                _union,
                "Venue Desk Open",
                "Desk, Open",
            ),
            id="models-below-an-unhooked-one",
        ),
        pytest.param(_Answering(_VENUE, "Venue Desk*", _one, "Desk", "Desk"), id="child"),
        pytest.param(
            _Answering(_VENUE, "Venue Kiosk*", _union, "Venue Kiosk", "Kiosk"),
            id="a-child-two-levels-down",
        ),
        pytest.param(
            _Answering(_VENUE, "Desk*", _one, "Desk", "Desk"),
            id="child-and-no-type-over-the-model",
        ),
        pytest.param(
            _Answering(_VENUE, "Venue* !Open*", _union, "Venue Open", "Open"),
            id="a-proxy-that-can-take-any-row",
        ),
        pytest.param(
            _Answering(_BRANCH, "Visible* Branch*", _place, "", "Branch"),
            id="concrete-model-of-a-proxy-under-an-interface",
        ),
        pytest.param(
            _Answering(_BRANCH, "Visible Branch*", _union, "Branch Visible", "Branch"),
            id="concrete-model-of-an-unhooked-proxy",
        ),
        pytest.param(
            _Answering(_BRANCH, "Visible Signed*", _union, "Visible Signed", "Signed"),
            id="another-proxy-beside-an-unhooked-one",
        ),
        pytest.param(
            _Answering(_BRANCH, "Visible Signed*", _place, "", "Signed"),
            id="another-proxy-beside-an-unhooked-one-under-an-interface",
        ),
        pytest.param(
            _Answering(_RIGHT, "Right Left*", _union, "Right Left", "Left"),
            id="the-first-parent-of-a-child-of-two",
        ),
    ],
)
def test_a_relation_published_past_the_hook_of_a_type_over_another_model_is_refused(
    shape: _Answering,
) -> None:
    """A row of the relation, or one it was reached back from, can answer as the type named."""
    _ = _answering(shape)

    skipped = ", ".join(f"{name}Type" for name in shape.skipped.split(", "))
    with pytest.raises(ConfigurationError, match=f"past the get_queryset of {skipped}: "):
        finalize_django_types()


@pytest.mark.usefixtures("lazy_shelves")
@pytest.mark.parametrize(
    "shape",
    [
        pytest.param(
            _Answering(_KIOSK, "Kiosk* Venue* Desk*", _union, "Venue Desk Kiosk"),
            id="a-union-with-the-relations-model",
        ),
        pytest.param(
            _Answering(_VENUE, "Venue* Open* Desk*", _union, "Desk Open Venue"),
            id="models-below-a-hooked-one",
        ),
        pytest.param(
            _Answering(_VENUE, "Venue* Open* Desk*", _place, ""),
            id="models-below-a-hooked-one-under-an-interface",
        ),
        pytest.param(
            _Answering(_BRANCH, "Visible* Branch*", _union, "Branch Visible"),
            id="a-union-with-the-relations-proxy",
        ),
        pytest.param(
            _Answering(_BRANCH, "Visible* Signed*", _union, "Visible Signed"),
            id="another-proxy-beside-a-hooked-one",
        ),
    ],
)
def test_a_relation_no_row_of_which_skips_a_hook_is_published(shape: _Answering) -> None:
    """The hook asked is that of the one type every row answers as."""
    assert _published(_answering(shape)) == {"id", shape.relation[1]}


def test_an_abstract_child_of_two_models_is_no_row_of_a_relation() -> None:
    """No installed model derives from both, so no row of the relation is a venue."""
    options = type("Meta", (), {"app_label": "library", "abstract": True})
    shared = type("Shared", (Venue, LnkRight), {"Meta": options, "__module__": __name__})
    assert shared in Venue.__subclasses__()
    child = _answering(_Answering(_RIGHT, "Right Venue*", _union, "Right Venue"))

    assert _published(child) == {"id", "right"}


@pytest.mark.parametrize(
    ("declare", "interface", "published"),
    [
        (
            lambda: {
                "__annotations__": {"shelf": registry.get(Shelf)},
                "shelf": strawberry.field(resolver=lambda: None),
            },
            None,
            "id shelf",
        ),
        (lambda: {"__annotations__": {"shelf": strawberry.Private[object]}}, None, "id"),
        (lambda: {"__annotations__": {"shelf_id": int}}, None, "id shelf_id"),
        (dict, lambda: _shelved(_guarded()), "id shelf"),
        (dict, lambda: _shelved(strawberry.field(resolver=lambda: None)), "id shelf"),
    ],
    ids=[
        "own-resolver",
        "private",
        "key-column",
        "guarded-interface",
        "interface-resolver",
    ],
)
def test_a_left_out_relation_with_an_answer_of_its_own_is_published(
    declare: Callable[[], Mapping[str, object]],
    interface: Callable[[], type[object]] | None,
    published: str,
) -> None:
    """A resolver, or the guard of an inherited field, is the consumer's; a column has no hook."""
    assert _published(_leaflet(declare, interface=interface)) == set(published.split())


def test_classvar_only_field_surface_raises() -> None:
    """A ``ClassVar`` annotation is not a GraphQL field, so the surface is empty.

    Strawberry excludes ``ClassVar`` annotations from the type's fields; counting
    one would let finalize mark a zero-field type finalized and defer to
    Strawberry's generic schema-build error.
    """

    class ClassVarSurface(models.Model):
        name: "models.CharField[str | int, str]" = models.CharField(max_length=10)

        class Meta:
            managed = False
            app_label = "test_field_surface"

    class ClassVarSurfaceType(DjangoType):
        helper: ClassVar[int] = 3

        class Meta:
            model = ClassVarSurface
            fields = ()

    assert registry.get(ClassVarSurface) is ClassVarSurfaceType

    with pytest.raises(ConfigurationError) as exc:
        finalize_django_types()
    assert "ClassVarSurfaceType" in str(exc.value)
    assert "no GraphQL fields" in str(exc.value)


@pytest.mark.parametrize("spelling", ["ClassVar[int]", "typing_alias.ClassVar[int]"])
def test_string_classvar_only_field_surface_raises(
    monkeypatch: pytest.MonkeyPatch,
    spelling: str,
) -> None:
    """The string spelling of ``ClassVar`` (a PEP 563 module) is not a field either.

    The name is resolved in the declaring module, so an aliased ``typing`` counts too.
    """
    monkeypatch.setitem(globals(), "typing_alias", importlib.import_module("typing"))

    class StringClassVarSurface(models.Model):
        name: "models.CharField[str | int, str]" = models.CharField(max_length=10)

        class Meta:
            managed = False
            app_label = "test_field_surface"

    meta = type("Meta", (), {"model": StringClassVarSurface, "fields": ()})
    _ = type(
        "StringClassVarSurfaceType",
        (DjangoType,),
        {"__annotations__": {"helper": spelling}, "helper": 3, "Meta": meta},
    )

    with pytest.raises(ConfigurationError) as exc:
        finalize_django_types()
    assert "StringClassVarSurfaceType" in str(exc.value)
    assert "no GraphQL fields" in str(exc.value)


def test_parent_field_connection_name_collision_raises() -> None:
    """A synthesized connection may not reuse a name its concrete parent publishes.

    The parent selects a column named ``items_connection``; the child selects the
    ``items`` relation a connection is synthesized for, and the generated name
    would shadow the parent field the child inherits.
    """

    class CollideTarget(models.Model):
        name: "models.CharField[str | int, str]" = models.CharField(max_length=10)

        class Meta:
            managed = False
            app_label = "test_field_surface"

    class CollideSource(models.Model):
        items_connection: "models.CharField[str | int, str]" = models.CharField(max_length=10)
        items: "models.ManyToManyField[CollideTarget, models.Model]" = models.ManyToManyField(
            CollideTarget,
        )

        class Meta:
            managed = False
            app_label = "test_field_surface"

    class CollideTargetType(DjangoType):
        class Meta:
            model = CollideTarget
            fields = ("id", "name")
            interfaces = (relay.Node,)

    class CollideParentType(DjangoType):
        class Meta:
            model = CollideSource
            fields = ("items_connection",)
            primary = True
            interfaces = (relay.Node,)

    assert registry.get(CollideTarget) is CollideTargetType

    child_meta = type(
        "Meta",
        (),
        {"model": CollideSource, "fields": ("items",), "interfaces": (relay.Node,)},
    )
    CollideChildType = type(
        "CollideChildType",
        (CollideParentType,),
        {"Meta": child_meta, "__module__": __name__},
    )
    assert registry.get_definition(CollideChildType) is not None

    with pytest.raises(ConfigurationError) as exc:
        finalize_django_types()
    message = str(exc.value)
    assert "'items_connection'" in message
    assert 'relation_shapes = {"items": "list"}' in message


def test_annotation_only_scalar_field_override_wins_over_synthesized() -> None:
    """A consumer ``description: int`` annotation survives __init_subclass__ and finalize."""

    class CategoryType(DjangoType):
        description: int

        class Meta:
            model = Category
            fields = ("id", "name", "description")

    assert CategoryType.__annotations__["description"] is int

    finalize_django_types()

    assert CategoryType.__annotations__["description"] is int
    assert _strawberry_field(CategoryType, "description").type is int


def test_annotation_only_scalar_override_populates_definition_metadata() -> None:
    """A scalar annotation belongs to the annotated and authored sets."""

    class CategoryType(DjangoType):
        description: int

        class Meta:
            model = Category
            fields = ("id", "name", "description")

    definition = CategoryType.__django_strawberry_definition__
    assert definition.consumer_annotated_scalar_fields == frozenset({"description"})
    assert definition.consumer_authored_fields >= frozenset({"description"})
    assert definition.consumer_assigned_scalar_fields == frozenset()


def test_annotation_only_scalar_override_does_not_emit_synthesized_annotation(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """``_build_annotations`` never converts the overridden column.

    The consumer's annotation is merged last, so the class's own annotations read the same
    whether the conversion was skipped or overwritten: the conversions are recorded.
    """
    converted: list[str] = []

    def recording(
        field: models.Field[object, object],
        type_name: str,
        **options: object,
    ) -> object:
        converted.append(field.name)
        return object_result(convert_field_output, field, type_name, **options)

    monkeypatch.setattr(
        "django_strawberry_framework.types.base.convert_field_output",
        recording,
    )

    class CategoryType(DjangoType):
        description: int

        class Meta:
            model = Category
            fields = ("id", "name", "description")

    assert CategoryType.__annotations__["description"] is int
    assert converted == ["id", "name"]


# ---------------------------------------------------------------------------
# ``field: auto`` - declare-but-infer (the fifth corner of the override surface).
# ---------------------------------------------------------------------------


def test_auto_annotation_synthesizes_model_inferred_scalar_type() -> None:
    """``name: auto`` keeps the field selected but infers its type from the model."""

    class CategoryType(DjangoType):
        name: auto

        class Meta:
            model = Category
            fields = ("id", "name", "description")

    finalize_django_types()

    # Resolved to the model-inferred scalar, not the ``auto`` sentinel / ``Any``.
    assert CategoryType.__annotations__["name"] is str
    assert _strawberry_field(CategoryType, "name").type is str


def test_auto_annotation_is_not_a_consumer_override() -> None:
    """An ``auto`` field routes back into synthesis, not the consumer-authored union."""

    class CategoryType(DjangoType):
        name: auto

        class Meta:
            model = Category
            fields = ("id", "name", "description")

    definition = CategoryType.__django_strawberry_definition__
    assert "name" not in definition.consumer_annotated_scalar_fields
    assert "name" not in definition.consumer_authored_fields


def test_auto_annotation_emits_synthesized_annotation() -> None:
    """Unlike a real override, an ``auto`` field IS present in the synthesized dict."""

    class CategoryType(DjangoType):
        name: auto

        class Meta:
            model = Category
            fields = ("id", "name", "description")

    assert CategoryType.__annotations__["name"] is str


def test_auto_annotation_on_relation_field_synthesizes_relation() -> None:
    """``items: auto`` defers the reverse-FK relation to finalization like bare selection."""

    class CategoryType(DjangoType):
        items: auto

        class Meta:
            model = Category
            fields = ("id", "name", "items")

    class ItemType(DjangoType):
        class Meta:
            model = Item
            fields = ("id", "name")

    definition = CategoryType.__django_strawberry_definition__
    assert "items" not in definition.consumer_annotated_relation_fields
    assert "items" not in definition.consumer_authored_fields

    finalize_django_types()

    assert CategoryType.__annotations__["items"] == list[ItemType]


def test_auto_annotation_on_unselected_field_raises() -> None:
    """``auto`` never adds a field: an unselected ``auto`` name is rejected at creation."""
    with pytest.raises(ConfigurationError, match=r"annotated `auto` but not selected"):

        @definition_raises
        class CategoryType(DjangoType):
            description: auto

            class Meta:
                model = Category
                fields = ("id", "name")


def test_auto_annotation_combined_with_assigned_field_raises() -> None:
    """``auto`` (infer type) cannot coexist with an assigned resolver/type."""

    def _zero() -> int:
        return 0

    with pytest.raises(ConfigurationError, match="cannot combine with an assigned resolver"):

        @definition_raises
        class CategoryType(DjangoType):
            description: auto = strawberry.field(resolver=_zero)

            class Meta:
                model = Category
                fields = ("id", "name", "description")


# ---------------------------------------------------------------------------
# Converter-bypass regressions (Decision 7a).
# ---------------------------------------------------------------------------


def test_annotation_override_of_unsupported_scalar_field_type_is_allowed() -> None:
    """A consumer ``myfield: str`` annotation lets an unsupported scalar build."""

    class UnsupportedFieldOwner(models.Model):
        myfield = _FakeUnsupportedField()

        class Meta:
            app_label = "test_spec015_unsupported"

    # Baseline: without the override, convert_scalar's MRO walk fails.
    with pytest.raises(ConfigurationError):

        @definition_raises
        class BaselineType(DjangoType):
            class Meta:
                model = UnsupportedFieldOwner
                fields = ("myfield",)

    class UnsupportedOwnerType(DjangoType):
        myfield: str

        class Meta:
            model = UnsupportedFieldOwner
            fields = ("myfield",)

    definition = UnsupportedOwnerType.__django_strawberry_definition__
    assert "myfield" in definition.consumer_annotated_scalar_fields
    finalize_django_types()


def test_annotation_override_of_grouped_choices_field_is_allowed() -> None:
    """A consumer ``status: str`` annotation bypasses grouped-choices rejection."""

    class GroupedChoiceOwner(models.Model):
        status: "models.CharField[str | int, str]" = models.CharField(
            max_length=32,
            choices=[("group1", [("a", "A"), ("b", "B")])],
        )

        class Meta:
            app_label = "test_spec015_grouped_choices"

    class GroupedChoiceOwnerType(DjangoType):
        status: str

        class Meta:
            model = GroupedChoiceOwner
            fields = ("status",)

    assert registry.get(GroupedChoiceOwner) is GroupedChoiceOwnerType

    finalize_django_types()
    assert registry.get_enum(GroupedChoiceOwner, "status") is None


def test_annotation_override_does_not_populate_shared_enum_cache_for_co_resident_types() -> None:
    """One overriding + one non-overriding type share enum from the non-overriding side alone."""

    class CoResidentChoiceOwner(models.Model):
        status: "models.CharField[str | int, str]" = models.CharField(
            max_length=32,
            choices=[("a", "A"), ("b", "B")],
        )

        class Meta:
            app_label = "test_spec015_co_resident"

    class OverrideType(DjangoType):
        status: str

        class Meta:
            model = CoResidentChoiceOwner
            primary = True
            fields = ("status",)

    class NonOverrideType(DjangoType):
        class Meta:
            model = CoResidentChoiceOwner
            fields = ("status",)

    finalize_django_types()

    cached = registry.get_enum(CoResidentChoiceOwner, "status")
    assert cached is not None

    @strawberry.type
    class Query:
        def _override(self) -> CoResidentChoiceOwner:
            return CoResidentChoiceOwner(status="a")

        override: CoResidentChoiceOwner = strawberry.field(
            resolver=_override,
            graphql_type=OverrideType,
        )

        def _non_override(self) -> CoResidentChoiceOwner:
            return CoResidentChoiceOwner(status="a")

        non_override: CoResidentChoiceOwner = strawberry.field(
            resolver=_non_override,
            graphql_type=NonOverrideType,
        )

    schema = strawberry.Schema(query=Query)
    query = (
        '{ __type(name: "OverrideType") { fields { name type { kind name '
        "ofType { kind name } } } } "
        '__overrideTwo: __type(name: "NonOverrideType") { fields { name type '
        "{ kind name ofType { kind name } } } } }"
    )
    result = schema.execute_sync(query)
    assert result.errors is None, result.errors

    override_status = _introspected_field_types(result, "__type")["status"]
    assert override_status["kind"] == "NON_NULL"
    assert require(override_status["ofType"], is_object_dict)["name"] == "String"

    non_override_status = _introspected_field_types(result, "__overrideTwo")["status"]
    assert non_override_status["kind"] == "NON_NULL"
    assert require(non_override_status["ofType"], is_object_dict)["name"] == cached.__name__


# ---------------------------------------------------------------------------
# Relay collision tests (Decision 7) - five reject + six accept.
# ---------------------------------------------------------------------------


def test_consumer_id_annotation_on_relay_node_type_raises() -> None:
    """``id: int`` on a ``Meta.interfaces = (relay.Node,)`` type raises at class creation."""
    with pytest.raises(ConfigurationError) as exc_info:

        @definition_raises
        class CategoryNode(DjangoType):
            id: int

            class Meta:
                model = Category
                fields = ("id", "name")
                interfaces = (relay.Node,)

    msg = str(exc_info.value)
    assert "relay.NodeID" in msg
    assert "supplies id: ID! -" in msg


def test_consumer_id_annotation_on_direct_relay_node_subclass_raises() -> None:
    """``id: int`` on a direct ``relay.Node`` subclass raises (no ``Meta.interfaces``)."""
    with pytest.raises(ConfigurationError) as exc_info:

        @definition_raises
        class DirectRelayChild(DjangoType, relay.Node):
            id: int

            class Meta:
                model = Category
                fields = ("id", "name")

    msg = str(exc_info.value)
    assert "relay.NodeID" in msg
    assert "supplies id: ID! -" in msg


def test_consumer_id_assigned_strawberry_field_on_relay_node_type_raises() -> None:
    """Assigned ``id = strawberry.field(resolver=...)`` raises; message names the workarounds."""

    def _constant_id() -> str:
        return "x"

    with pytest.raises(ConfigurationError) as exc_info:

        @definition_raises
        class CategoryNode(DjangoType):
            id = strawberry.field(resolver=_constant_id)

            class Meta:
                model = Category
                fields = ("id", "name")
                interfaces = (relay.Node,)

    msg = str(exc_info.value)
    assert "resolve_id" in msg
    assert "relay.NodeID" in msg
    assert ("display_id" in msg) or ("sibling field" in msg)


def test_consumer_id_unresolved_non_nodeid_string_on_relay_node_type_raises() -> None:
    """``id: "MissingType"`` (unresolved, non-NodeID) raises: the string-form token regex rejects it."""
    with pytest.raises(ConfigurationError) as exc_info:

        @definition_raises
        class CategoryNode(DjangoType):
            # basedpyright: the unresolvable id annotation is the rejected input
            id: "MissingType"  # noqa: F821 - the unresolvable annotation is under test  # pyright: ignore[reportUndefinedVariable]

            class Meta:
                model = Category
                fields = ("id", "name")
                interfaces = (relay.Node,)

    msg = str(exc_info.value)
    assert "relay.NodeID" in msg
    assert "supplies id: ID! -" in msg


def test_consumer_id_typo_lookalike_nodeid_string_on_relay_node_type_raises() -> None:
    """Prefixed-substring lookalikes (e.g. ``"NotNodeID[int]"``) are rejected by the token regex."""
    with pytest.raises(ConfigurationError) as exc_info:

        @definition_raises
        class CategoryNodeNot(DjangoType):
            # basedpyright: the NodeID lookalike is the input the regex rejects
            id: "NotNodeID[int]"  # noqa: F821 - the unresolvable annotation is under test  # pyright: ignore[reportUndefinedVariable]

            class Meta:
                model = Category
                fields = ("id", "name")
                interfaces = (relay.Node,)

    msg = str(exc_info.value)
    assert "relay.NodeID" in msg
    assert "supplies id: ID! -" in msg

    with pytest.raises(ConfigurationError) as exc_info:

        @definition_raises
        class CategoryNodeMy(DjangoType):
            # basedpyright: the NodeID lookalike is the input the regex rejects
            id: "MyNodeID[int]"  # noqa: F821 - the unresolvable annotation is under test  # pyright: ignore[reportUndefinedVariable]

            class Meta:
                model = Category
                fields = ("id", "name")
                interfaces = (relay.Node,)

    msg = str(exc_info.value)
    assert "relay.NodeID" in msg
    assert "supplies id: ID! -" in msg


def test_consumer_id_relay_nodeid_annotation_on_relay_node_type_is_accepted() -> None:
    """``id: relay.NodeID[int]`` (direct form) is the documented escape hatch."""

    class CategoryNode(DjangoType):
        id: relay.NodeID[int]

        class Meta:
            model = Category
            fields = ("id", "name")
            interfaces = (relay.Node,)

    finalize_django_types()

    @strawberry.type
    class Query:
        def _category(self) -> Category:
            return Category(id=1, name="x")

        category: Category = strawberry.field(resolver=_category, graphql_type=CategoryNode)

    strawberry.Schema(query=Query)


def test_consumer_id_resolved_string_relay_nodeid_annotation_on_relay_node_type_is_accepted_end_to_end() -> (
    None
):
    """``id: "relay.NodeID[int]"`` with ``relay`` importable in module scope succeeds end-to-end."""

    class CategoryNode(DjangoType):
        id: "relay.NodeID[int]"

        class Meta:
            model = Category
            fields = ("id", "name")
            interfaces = (relay.Node,)

    finalize_django_types()

    @strawberry.type
    class Query:
        def _category(self) -> Category:
            return Category(id=1, name="x")

        category: Category = strawberry.field(resolver=_category, graphql_type=CategoryNode)

    schema = strawberry.Schema(query=Query)
    query = '{ __type(name: "CategoryNode") { fields { name type { kind name ofType { kind name } } } } }'
    result = schema.execute_sync(query)
    assert result.errors is None, result.errors
    id_type = _introspected_field_types(result, "__type")["id"]
    assert id_type["kind"] == "NON_NULL"
    assert require(id_type["ofType"], is_object_dict)["name"] == "ID"


def test_consumer_id_unresolved_nodeid_shaped_string_on_relay_node_type_passes_guard_only(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Unresolved-but-NodeID-shaped string passes the guard; downstream resolution is consumer's."""
    stub_name = f"spec015_unresolved_relay_stub_{uuid.uuid4().hex}"
    monkeypatch.setitem(sys.modules, stub_name, types.ModuleType(stub_name))
    assert "relay" not in sys.modules[stub_name].__dict__

    def _body(ns: dict[str, object]) -> None:
        ns["__module__"] = stub_name
        ns["__annotations__"] = {"id": "relay.NodeID[int]"}

        class _Meta:
            model = Category
            interfaces = (relay.Node,)

        ns["Meta"] = _Meta

    types.new_class("UnresolvedRelayChild", (DjangoType,), {}, _body)


def test_consumer_id_resolved_relay_nodeid_with_unresolved_sibling_annotation_is_accepted() -> (
    None
):
    """Resolved ``id: relay.NodeID[int]`` + unresolved sibling annotation is accepted."""

    class CategoryNode(DjangoType):
        id: relay.NodeID[int]
        # basedpyright: an unresolvable sibling must not mask the resolved id
        items: list["AdminItemType"]  # noqa: F821 - the unresolvable annotation is under test  # pyright: ignore[reportUndefinedVariable]

        class Meta:
            model = Category
            fields = ("id", "name", "items")
            interfaces = (relay.Node,)

    # Class creation succeeded - the id check reads ``cls.__annotations__["id"]``
    # directly, so an unresolvable sibling annotation on the same class cannot
    # mask the directly-resolved NodeID-marked id.
    assert CategoryNode is not None


def test_consumer_non_id_scalar_override_on_relay_node_type_is_accepted() -> None:
    """A non-``id`` scalar override on a Relay-Node-shaped type does not collide with ``Node.id``."""

    class CategoryNode(DjangoType):
        description: int

        class Meta:
            model = Category
            fields = ("id", "name", "description")
            interfaces = (relay.Node,)

    assert CategoryNode.__annotations__["description"] is int


def test_inherited_id_annotation_on_relay_node_subclass_is_handled_by_pk_suppression() -> None:
    """Inherited ``id: int`` slips past the guard; pk-suppression keeps Strawberry happy."""

    class BaseWithId(DjangoType):
        id: int

    class ChildRelayType(BaseWithId):
        class Meta:
            model = Category
            fields = ("id", "name")
            interfaces = (relay.Node,)

    # Guard did not fire - the child's own __annotations__ has no "id" key
    # because Python does not promote inherited annotations into the
    # subclass's dict.
    # Raw ``__dict__`` on purpose: the subclass's OWN dict is the subject here.
    assert "id" not in dict_of(class_namespace(ChildRelayType).get("__annotations__", {}))

    finalize_django_types()

    @strawberry.type
    class Query:
        def _category(self) -> Category:
            return Category(id=1, name="x")

        category: Category = strawberry.field(resolver=_category, graphql_type=ChildRelayType)

    schema = strawberry.Schema(query=Query, types=[ChildRelayType])
    query = '{ __type(name: "ChildRelayType") { fields { name type { kind name ofType { kind name } } } } }'
    result = schema.execute_sync(query)
    assert result.errors is None, result.errors
    id_type = _introspected_field_types(result, "__type")["id"]
    assert id_type["kind"] == "NON_NULL"
    assert require(id_type["ofType"], is_object_dict)["name"] == "ID"


@pytest.mark.parametrize("model", [LendingDesk, SelfServeDesk], ids=["child", "grandchild"])
def test_relay_multi_table_child_drops_the_inherited_parent_key(
    model: type[LendingDesk],
) -> None:
    """A multi-table child's inherited ``id`` stores its key, so Relay suppresses it.

    The child's primary key is its parent link, whose value is the root parent's ``id``: a
    selected ``id`` is the column the interface's ``id: GlobalID!`` stands for, and the type
    builds with the interface's ``id`` alone, carrying the row's key.
    """
    desk_model = model

    class DeskNode(DjangoType):
        class Meta:
            model = desk_model
            fields = ("id", "name", "window_count")
            interfaces = (relay.Node,)

    assert "id" not in DeskNode.__annotations__

    def _desk() -> object:
        return model(pk=7, id=7, name="front")

    @strawberry.type
    class Query:
        desk: object = strawberry.field(resolver=_desk, graphql_type=DeskNode)

    finalize_django_types()
    schema = DjangoSchema(query=Query)
    result = schema.execute_sync(
        '{ desk { id name } t: __type(name: "DeskNode") { fields { name type { kind name '
        "ofType { kind name } } } } }",
    )
    assert result.errors is None, result.errors
    id_type = _introspected_field_types(result, "t")["id"]
    assert require(id_type["ofType"], is_object_dict)["name"] == "ID"
    desk = require(require(result.data, is_object_dict)["desk"], is_object_dict)
    assert relay.GlobalID.from_id(require(desk["id"], is_str)).node_id == "7"


def test_relay_multi_table_child_keeps_a_second_parent_key() -> None:
    """A second concrete parent's key is not the row's key, so it stays a published column."""

    class BothNode(DjangoType):
        class Meta:
            model = LnkBoth
            fields = ("id", "right_key", "name")
            interfaces = (relay.Node,)

    assert "id" not in BothNode.__annotations__
    assert BothNode.__annotations__["right_key"] is int


@pytest.mark.parametrize(
    "model",
    [
        OwnKeyChild,
        UnderOwnKeyChild,
        SecondIdChild,
        NonKeyId,
        RelationIdKeyed,
    ],
    ids=[
        "own_key",
        "behind_own_key",
        "second_parent",
        "non_key_id",
        "relation_key",
    ],
)
def test_relay_type_refuses_an_inherited_id_that_is_not_the_row_key(
    model: type[models.Model],
) -> None:
    """A selected ``id`` the Relay suppression keeps cannot publish beside Node.id.

    ``OwnKeyChild`` is keyed by its own column, ``UnderOwnKeyChild`` reaches ``KeyRoot`` through
    that child's non-key link, ``SecondIdChild`` inherits ``id`` from its second parent, and
    ``RelationIdKeyed``'s ``id`` is a relation primary key.
    """
    root_model = model
    with pytest.raises(
        ConfigurationError,
        match=r"\.id is a relation or holds another value than the row's primary key.*\(id: ID!\)",
    ):

        @definition_raises
        class InheritedIdNode(DjangoType):
            class Meta:
                model = root_model
                fields = ("id",)
                interfaces = (relay.Node,)


def test_relay_composite_id_keeps_the_finalization_error() -> None:
    """An ``id`` component gets the composite key remedy at finalization."""

    class CompositeNode(DjangoType):
        class Meta:
            model = CompositeId
            fields = ("id", "code")
            interfaces = (relay.Node,)

    assert registry.get(CompositeId) is CompositeNode
    with pytest.raises(ConfigurationError, match="composite primary key") as error:
        finalize_django_types()
    assert "NodeID" in str(error.value)


def test_relay_type_excluding_a_non_key_id_builds() -> None:
    """The refusal's ``Meta.exclude`` remedy builds with the interface's ``id`` alone."""

    class OwnKeyExcludeNode(DjangoType):
        class Meta:
            model = OwnKeyChild
            # ``link`` leaves too: its target registers no type here.
            exclude = ("id", "link")
            interfaces = (relay.Node,)

    schema = _schema_over(OwnKeyExcludeNode)
    result = schema.execute_sync(
        '{ t: __type(name: "OwnKeyExcludeNode") { fields { name type { name } } } }',
    )
    assert result.errors is None, result.errors
    assert set(_introspected_field_types(result, "t")) == {"id"}


def test_relay_type_publishes_a_non_key_id_through_a_resolver_backed_field() -> None:
    """The refusal's remedy builds: leave ``id`` unselected and publish it under another name."""

    class OwnKeyNode(DjangoType):
        @strawberry.field
        def root_id(self) -> int:
            return 1

        class Meta:
            model = OwnKeyChild
            fields = ("own",)
            interfaces = (relay.Node,)

    schema = _schema_over(OwnKeyNode)
    result = schema.execute_sync(
        '{ t: __type(name: "OwnKeyNode") { fields { name type { name } } } }',
    )
    assert result.errors is None, result.errors
    assert set(_introspected_field_types(result, "t")) == {"id", "rootId"}


def test_override_on_a_multi_table_child_inherited_key_reports_relay_reason() -> None:
    """A nullability override naming a Relay child's inherited key raises the Relay reason."""
    with pytest.raises(ConfigurationError, match="Relay-Node-suppressed pk 'id'"):

        @definition_raises
        class DeskNodeOverride(DjangoType):
            class Meta:
                model = LendingDesk
                fields = ("id", "name")
                interfaces = (relay.Node,)
                nullable_overrides = ("id",)


def test_scalar_field_class_attribute_shadowing_raises() -> None:
    """Unsupported class attributes cannot silently shadow scalar fields either.

    Pins the same ``cls.__name__`` attribution as the relation case so a
    cosmetic refactor of the message can't silently switch back to the Django
    model's name.
    """
    with pytest.raises(
        ConfigurationError,
        match=r"CategoryType\.name shadows a Django scalar field",
    ):

        @definition_raises
        class CategoryType(DjangoType):
            name = 42

            class Meta:
                model = Category
                fields = ("id", "name")


def test_same_module_string_forward_reference_annotation_survives_finalization() -> None:
    """A same-module string relation override is resolved by Strawberry after finalization."""

    class StringItemType(DjangoType):
        class Meta:
            model = Item
            fields = ("id", "name")

    globals()["StringItemType"] = StringItemType
    try:

        class StringCategoryType(DjangoType):
            items: list["StringItemType"]

            class Meta:
                model = Category
                fields = ("id", "name", "items")

        globals()["StringCategoryType"] = StringCategoryType
        finalize_django_types()

        items_field = _strawberry_field(StringCategoryType, "items")
        assert resolver_function(items_field).__name__ == "many_resolver"
    finally:
        globals().pop("StringCategoryType", None)
        globals().pop("StringItemType", None)


# ---------------------------------------------------------------------------
# Ambiguity-audit interaction (spec-018-meta_primary-0_0_6.md)
# with relation resolution. The raise-at-finalize and once-per-build
# regression tests live in ``tests/test_registry.py``; this file hosts the
# audit-success paths and the audit-vs-unresolved-target ordering test.
# ---------------------------------------------------------------------------


def test_finalize_succeeds_when_model_has_multiple_types_one_primary() -> None:
    """``finalize_django_types`` succeeds when one of the multi-type entries is primary."""

    class ItemType(DjangoType):
        class Meta:
            model = Item
            fields = ("id", "name")

    assert registry.get(Item) is ItemType

    class AdminItemType(DjangoType):
        class Meta:
            model = Item
            fields = ("id", "name")
            primary = True

    finalize_django_types()

    assert registry.is_finalized() is True
    assert registry.primary_for(Item) is AdminItemType


def test_finalize_succeeds_when_model_has_single_type_no_primary() -> None:
    """A single registered type with no primary finalizes cleanly."""

    class ItemType(DjangoType):
        class Meta:
            model = Item
            fields = ("id", "name")

    finalize_django_types()

    assert registry.is_finalized() is True
    assert registry.primary_for(Item) is None
    assert registry.get(Item) is ItemType


def test_finalize_ambiguity_error_fires_before_unresolved_target_error() -> None:
    """The ambiguity audit runs before pending-relation resolution.

    Sets up both conditions in one test: two ``DjangoType`` subclasses on
    ``Item`` (neither primary) AND a relation to ``Category`` whose
    ``DjangoType`` is not registered (would otherwise raise the
    unresolved-target error). The audit MUST raise first.
    """

    class ItemTypeA(DjangoType):
        class Meta:
            model = Item
            fields = ("id", "name", "category")

    assert registry.get(Item) is ItemTypeA

    class ItemTypeB(DjangoType):
        class Meta:
            model = Item
            fields = ("id", "name", "category")

    assert registry.model_for_type(ItemTypeB) is Item

    with pytest.raises(ConfigurationError) as exc_info:
        finalize_django_types()

    msg = str(exc_info.value)
    assert "Models with multiple registered DjangoType subclasses and no primary" in msg
    assert "Cannot finalize Django types" not in msg
    assert "no registered DjangoType" not in msg


def test_filterset_class_resolves_across_module_boundary() -> None:
    """``Meta.filterset_class`` from two sibling modules resolves under one finalize call.

    Imports both fixture modules under fresh ``sys.modules`` keys so the
    module bodies (which declare ``DjangoType`` plus ``FilterSet`` and
    register them against the global registry) run inside this test
    after the ``isolate_global_registry`` ``registry.clear()``. Pins the spec-027
    contract that the finalizer's filter-binding pass works across
    module boundaries without ``ImportError``.
    """
    # Each module may already be imported, registered into a registry since cleared:
    # put it there, then drop it from ``sys.modules`` and from its package, whose
    # attribute alone satisfies ``from ... import``, so the import below executes it
    # afresh. ``importlib.reload`` would leak the prior module's registered classes.
    for name in ("shelf_module", "branch_module"):
        stem = f"{fixtures.__name__}.{name}"
        importlib.import_module(stem)
        sys.modules.pop(stem)
        delattr(fixtures, name)
    registry.clear()

    from tests.types.fixtures import branch_module, shelf_module  # noqa: PLC0415 - fresh execution

    finalize_django_types()

    assert registry.is_finalized() is True
    branch_def = branch_module.BranchType.__django_strawberry_definition__
    shelf_def = shelf_module.ShelfType.__django_strawberry_definition__
    assert branch_def.filterset_class is branch_module.BranchFilter
    assert shelf_def.filterset_class is shelf_module.ShelfFilter
    # Owner binding from finalize phase 2.5 wires the back-reference.
    assert branch_module.BranchFilter._owner_definition is branch_def
    assert shelf_module.ShelfFilter._owner_definition is shelf_def

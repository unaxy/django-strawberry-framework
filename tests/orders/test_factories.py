"""Order factory tests for traversal, input annotations, cache identity, and validation.

The factory walks reachable ``RelatedOrder`` declarations and builds fields
from the expanded set. The fakeshop list introspection test checks the published
``orderBy`` argument type in
``examples/fakeshop/test_query/test_list_field_api.py::test_shipped_branches_introspection_arguments``.
"""

from __future__ import annotations

from collections import OrderedDict
from typing import get_args

import pytest
from apps.library import models as library_models
from strawberry.types.base import get_object_definition
from strawberry.types.lazy_type import StrawberryLazyReference
from typing_extensions import override

from django_strawberry_framework.exceptions import ConfigurationError
from django_strawberry_framework.orders import (
    OrderSet,
    RelatedOrder,
)
from django_strawberry_framework.orders.factories import OrderArgumentsFactory
from django_strawberry_framework.orders.inputs import Ordering
from django_strawberry_framework.utils import introspection
from django_strawberry_framework.utils._narrowing import read_attr
from tests._idioms import canonical_order, scrambled, type_args

pytestmark = pytest.mark.usefixtures("isolate_global_registry")


# ---------------------------------------------------------------------------
# OrderArgumentsFactory BFS
# ---------------------------------------------------------------------------


def test_factory_visits_every_reachable_relatedorder_target_via_bfs() -> None:
    """A ``Book -> Shelf`` + ``Book -> Genre`` graph -> all three classes built."""

    class ShelfOrderBfs(OrderSet):
        class Meta:
            model = library_models.Shelf
            fields = ["code"]

    class GenreOrderBfs(OrderSet):
        class Meta:
            model = library_models.Genre
            fields = ["name"]

    class BookOrderBfs(OrderSet):
        shelf = RelatedOrder(ShelfOrderBfs, field_name="shelf")
        genres = RelatedOrder(GenreOrderBfs, field_name="genres")

        class Meta:
            model = library_models.Book
            fields = ["title"]

    factory = OrderArgumentsFactory(BookOrderBfs)
    _ = factory.arguments  # trigger build
    built = {
        "BookOrderBfsInputType": BookOrderBfs,
        "ShelfOrderBfsInputType": ShelfOrderBfs,
        "GenreOrderBfsInputType": GenreOrderBfs,
    }
    assert set(OrderArgumentsFactory.input_object_types) == set(built)
    assert OrderArgumentsFactory._type_orderset_registry == built


def test_factory_handles_cycles_via_seen_set() -> None:
    """Mutually related ordersets both register their input classes."""

    class AOrderCycle(OrderSet):
        # A zero-arg factory target closes the cycle onto the class declared below.
        b = RelatedOrder(lambda: BOrderCycle, field_name="b")

        class Meta:
            model = library_models.Shelf
            fields = ["code"]

    class BOrderCycle(OrderSet):
        a = RelatedOrder(AOrderCycle, field_name="a")

        class Meta:
            model = library_models.Book
            fields = ["title"]

    factory = OrderArgumentsFactory(AOrderCycle)
    _ = factory.arguments
    assert "AOrderCycleInputType" in OrderArgumentsFactory.input_object_types
    assert "BOrderCycleInputType" in OrderArgumentsFactory.input_object_types
    assert OrderArgumentsFactory._type_orderset_registry["AOrderCycleInputType"] is AOrderCycle
    assert OrderArgumentsFactory._type_orderset_registry["BOrderCycleInputType"] is BOrderCycle


def test_factory_builds_leaf_fields_with_ordering_or_none_annotation() -> None:
    """Leaf fields land typed as ``Ordering | None``."""

    class BookOrderLeaf(OrderSet):
        class Meta:
            model = library_models.Book
            fields = ["title"]

    factory = OrderArgumentsFactory(BookOrderLeaf)
    input_cls = factory.arguments
    fields = {f.python_name: f for f in get_object_definition(input_cls, strict=True).fields}
    title_field = fields["title"]
    assert title_field.type_annotation is not None
    annotation = title_field.type_annotation.annotation
    # ``Ordering | None`` produces a ``Union[Ordering, NoneType]`` shape.
    args = get_args(annotation)
    assert Ordering in args
    assert type(None) in args


def test_factory_builds_relatedorder_fields_with_annotated_strawberry_lazy_forward_reference() -> (
    None
):
    """``RelatedOrder`` fields produce ``Annotated[ForwardRef, strawberry.lazy(...)] | None``.

    The annotation read is the one the factory built, before Strawberry evaluates it.
    """

    class ShelfOrderRel(OrderSet):
        class Meta:
            model = library_models.Shelf
            fields = ["code"]

    class BookOrderRel(OrderSet):
        shelf = RelatedOrder(ShelfOrderRel, field_name="shelf")

        class Meta:
            model = library_models.Book
            fields = ["title"]

    factory = OrderArgumentsFactory(BookOrderRel)
    input_cls = factory.arguments
    fields = {f.python_name: f for f in get_object_definition(input_cls, strict=True).fields}
    shelf_field = fields["shelf"]
    assert shelf_field.type_annotation is not None
    annotation = shelf_field.type_annotation.raw_annotation
    annotated, none_type = type_args(annotation)
    forward, reference = type_args(annotated)
    assert (
        none_type,
        read_attr(forward, "__forward_arg__"),
        type(reference),
        read_attr(reference, "module"),
    ) == (
        type(None),
        "ShelfOrderRelInputType",
        StrawberryLazyReference,
        "django_strawberry_framework.orders.inputs",
    ), annotation


def test_factory_raises_on_two_distinct_ordersets_sharing_classname() -> None:
    """Two distinct ``OrderSet`` classes with the same ``__name__`` -> ``ConfigurationError``."""

    class DupOrder(OrderSet):
        class Meta:
            model = library_models.Branch
            fields = ["name"]

    factory = OrderArgumentsFactory(DupOrder)
    _ = factory.arguments  # build the first one

    # Synthesize a second class with the same ``__name__``.
    DupOrder2 = type(
        "DupOrder",
        (OrderSet,),
        {
            "Meta": type(
                "Meta",
                (),
                {"model": library_models.Shelf, "fields": ["code"]},
            ),
        },
    )
    factory2 = OrderArgumentsFactory(DupOrder2)
    with pytest.raises(ConfigurationError) as excinfo:
        _ = factory2.arguments
    message = str(excinfo.value)
    assert "DupOrderInputType" in message
    # The shared BFS substrate keeps family-specific wording: the message
    # still names OrderArgumentsFactory / OrderSet (not the filter twin).
    assert "OrderArgumentsFactory" in message
    assert "OrderSet" in message


def test_factory_arguments_is_idempotent() -> None:
    """Repeated reads of ``.arguments`` return the same input class instance."""

    class IdempotentOrder(OrderSet):
        class Meta:
            model = library_models.Branch
            fields = ["name"]

    factory = OrderArgumentsFactory(IdempotentOrder)
    first = factory.arguments
    second = factory.arguments
    assert first is second


def test_factory_input_object_types_shared_across_factory_instances() -> None:
    """``input_object_types`` is a class-level dict shared across instances."""

    class SharedOrderA(OrderSet):
        class Meta:
            model = library_models.Branch
            fields = ["name"]

    class SharedOrderB(OrderSet):
        class Meta:
            model = library_models.Shelf
            fields = ["code"]

    factory_a = OrderArgumentsFactory(SharedOrderA)
    _ = factory_a.arguments
    factory_b = OrderArgumentsFactory(SharedOrderB)
    _ = factory_b.arguments
    assert "SharedOrderAInputType" in OrderArgumentsFactory.input_object_types
    assert "SharedOrderBInputType" in OrderArgumentsFactory.input_object_types


def test_factory_skips_related_order_with_none_target() -> None:
    """The factory builds the root input with a ``RelatedOrder(None, ...)`` placeholder."""

    class BookOrderNone(OrderSet):
        ghost = RelatedOrder(None, field_name="ghost")

        class Meta:
            model = library_models.Book
            fields = ["title"]

    factory = OrderArgumentsFactory(BookOrderNone)
    _ = factory.arguments
    assert "BookOrderNoneInputType" in OrderArgumentsFactory.input_object_types


def test_factory_raises_on_orderset_with_no_orderable_fields() -> None:
    """The factory rejects an empty order input and names the generated type in the error."""

    class EmptyOrder(OrderSet):
        class Meta:
            model = library_models.Book

    factory = OrderArgumentsFactory(EmptyOrder)
    with pytest.raises(ConfigurationError) as excinfo:
        _ = factory.arguments
    message = str(excinfo.value)
    assert "EmptyOrderInputType" in message
    assert "no fields" in message
    assert "OrderArgumentsFactory" in message
    assert "OrderSet" in message


def test_factory_raises_on_orderset_with_empty_fields_list() -> None:
    """An explicit empty ``Meta.fields`` list yields a named input error."""

    class EmptyListOrder(OrderSet):
        class Meta:
            model = library_models.Book
            fields = []

    factory = OrderArgumentsFactory(EmptyListOrder)
    with pytest.raises(ConfigurationError) as excinfo:
        _ = factory.arguments
    assert "EmptyListOrderInputType" in str(excinfo.value)


def test_factory_raises_when_reachable_related_orderset_is_empty() -> None:
    """The factory rejects an empty related target and names its input type."""

    class EmptyChildOrder(OrderSet):
        class Meta:
            model = library_models.Shelf
            fields = []

    class ParentOrder(OrderSet):
        shelf = RelatedOrder(EmptyChildOrder, field_name="shelf")

        class Meta:
            model = library_models.Book
            fields = ["title"]

    factory = OrderArgumentsFactory(ParentOrder)
    with pytest.raises(ConfigurationError) as excinfo:
        _ = factory.arguments
    message = str(excinfo.value)
    assert "EmptyChildOrderInputType" in message
    assert "no fields" in message


def test_factory_dedupes_double_enqueued_target_via_seen_check(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A shared target's declarations are read once when two branches reach it."""

    class ChildOrderDedup(OrderSet):
        class Meta:
            model = library_models.Shelf
            fields = ["code"]

    class ParentOrderDedup(OrderSet):
        child_a = RelatedOrder(ChildOrderDedup, field_name="shelves")
        child_b = RelatedOrder(ChildOrderDedup, field_name="alt_shelves")

        class Meta:
            model = library_models.Branch
            fields = ["name"]

    # Count declaration reads outside class construction to observe scheduler
    # visits even when the input cache prevents a second build.
    visits: list[object] = []
    building = False
    build = OrderArgumentsFactory._build_class_type
    read = introspection.mro_attr

    def tracked_build(factory: OrderArgumentsFactory, set_class: type[OrderSet]) -> None:
        nonlocal building
        building = True
        try:
            build(factory, set_class)
        finally:
            building = False

    def tracked_read(obj: object, attr: str, default: object = None) -> object:
        if not building and obj is ChildOrderDedup and attr == "related_orders":
            visits.append(obj)
        return read(obj, attr, default)

    monkeypatch.setattr(OrderArgumentsFactory, "_build_class_type", tracked_build)
    monkeypatch.setattr(introspection, "mro_attr", tracked_read)

    factory = OrderArgumentsFactory(ParentOrderDedup)
    _ = factory.arguments
    assert visits == [ChildOrderDedup]
    assert (
        OrderArgumentsFactory._type_orderset_registry["ChildOrderDedupInputType"]
        is ChildOrderDedup
    )


# ---------------------------------------------------------------------------
# Meta.fields expansion order
# ---------------------------------------------------------------------------


_BOOK_COLUMNS = (
    "title",
    "subtitle",
    "circulation_status",
    "shelf",
    "id",
)


def test_orderset_set_shaped_meta_fields_expand_in_canonical_order() -> None:
    """Class-declared set-shaped ``Meta.fields`` expand in ``canonical_sort_key`` order.

    The set iterates out of canonical order in this process, so the row fails
    under every ``PYTHONHASHSEED`` when the expansion follows the hash order.
    """
    declared = scrambled(set, _BOOK_COLUMNS)
    snapshot = set(declared)

    class BookOrderSetFields(OrderSet):
        class Meta:
            model = library_models.Book
            fields = declared

    assert list(BookOrderSetFields.get_fields()) == canonical_order(declared)
    assert BookOrderSetFields.Meta.fields == snapshot


def test_factory_handles_diamond_dependency_graph() -> None:
    """The diamond builds all four input classes and maps the shared name to its orderset."""

    class DOrder(OrderSet):
        class Meta:
            model = library_models.Branch
            fields = ["name"]

    class BOrder(OrderSet):
        d = RelatedOrder(DOrder, field_name="branch")

        class Meta:
            model = library_models.Shelf
            fields = ["code"]

    class COrder(OrderSet):
        d = RelatedOrder(DOrder, field_name="branch")

        class Meta:
            model = library_models.Genre
            fields = ["name"]

    class AOrder(OrderSet):
        b = RelatedOrder(BOrder, field_name="shelf")
        c = RelatedOrder(COrder, field_name="genres")

        class Meta:
            model = library_models.Book
            fields = ["title"]

    factory = OrderArgumentsFactory(AOrder)
    input_cls = factory.arguments
    assert input_cls.__name__ == "AOrderInputType"
    built = {
        "AOrderInputType": AOrder,
        "BOrderInputType": BOrder,
        "COrderInputType": COrder,
        "DOrderInputType": DOrder,
    }
    assert set(OrderArgumentsFactory.input_object_types) == set(built)
    assert OrderArgumentsFactory._type_orderset_registry == built


def test_factory_handles_4_tier_deep_chain() -> None:
    """A four-level related chain registers all four input classes."""

    class DOrder(OrderSet):
        class Meta:
            model = library_models.TaggedItem
            fields = ["tag"]

    class COrder(OrderSet):
        d = RelatedOrder(DOrder, field_name="tags")

        class Meta:
            model = library_models.Branch
            fields = ["name"]

    class BOrder(OrderSet):
        c = RelatedOrder(COrder, field_name="branch")

        class Meta:
            model = library_models.Shelf
            fields = ["code"]

    class AOrder(OrderSet):
        b = RelatedOrder(BOrder, field_name="shelf")

        class Meta:
            model = library_models.Book
            fields = ["title"]

    factory = OrderArgumentsFactory(AOrder)
    _ = factory.arguments
    assert set(OrderArgumentsFactory.input_object_types) == {
        "AOrderInputType",
        "BOrderInputType",
        "COrderInputType",
        "DOrderInputType",
    }


def test_factory_handles_related_order_targeting_callable_factory() -> None:
    """RelatedOrder targeting a callable factory is resolved and enqueued properly in BFS."""

    class TargetOrder(OrderSet):
        class Meta:
            model = library_models.Shelf
            fields = ["code"]

    class RootOrder(OrderSet):
        shelf = RelatedOrder(lambda: TargetOrder, field_name="shelf")

        class Meta:
            model = library_models.Book
            fields = ["title"]

    factory = OrderArgumentsFactory(RootOrder)
    _ = factory.arguments
    assert "RootOrderInputType" in OrderArgumentsFactory.input_object_types
    assert "TargetOrderInputType" in OrderArgumentsFactory.input_object_types


def test_member_lever_for_a_member_the_override_removes_falls_back_to_the_expansion() -> None:
    """A member the ``get_fields()`` override does not publish keeps its expansion lever.

    The override removes ``title`` and publishes ``shelf`` itself over its listed leaf:
    ``title``'s lever stays the listed one, an unpublished name falls back to the listed
    lever, and ``shelf`` names the override with the listed entry it stands over.
    """

    class ShelfOrderLever(OrderSet):
        class Meta:
            model = library_models.Shelf
            fields = ["code"]

    class RemovingOverrideOrder(OrderSet):
        class Meta:
            model = library_models.Book
            fields = ["title", "shelf"]

        @classmethod
        @override
        def get_fields(cls) -> OrderedDict[str, RelatedOrder | None]:
            fields = OrderedDict(super().get_fields())
            del fields["title"]
            fields["shelf"] = RelatedOrder(ShelfOrderLever, field_name="shelf")
            return fields

    factory = OrderArgumentsFactory(RemovingOverrideOrder)
    title_lever = factory._member_lever(RemovingOverrideOrder, "title")
    assert (title_lever.kind, title_lever.also) == ("listed", ())
    unknown_lever = factory._member_lever(RemovingOverrideOrder, "no_such_member")
    assert (unknown_lever.kind, unknown_lever.also) == ("listed", ())
    shelf_lever = factory._member_lever(RemovingOverrideOrder, "shelf")
    assert shelf_lever.kind == "constructed"
    assert shelf_lever.via == f"{RemovingOverrideOrder.__qualname__}.get_fields()"
    assert shelf_lever.member == "shelf"
    assert [(lever.kind, lever.also) for lever in shelf_lever.also] == [("listed", ())]

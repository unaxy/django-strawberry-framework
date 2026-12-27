"""FilterArgumentsFactory tests for BFS input generation.

Covers `FilterArgumentsFactory`'s BFS walk and per-class collision check.

Shipped filter argument types are introspected live via ``*FilterInputType``.
This file keeps the BFS walk and name-collision refusal -- construction
internals a request cannot name.
"""

from __future__ import annotations

from collections import OrderedDict
from collections.abc import Callable

import pytest
import strawberry
from apps.library import models as library_models
from apps.products.models import Category
from django.db.models import Model, TextField
from django_filters import CharFilter, Filter
from strawberry import relay
from strawberry.types.base import get_object_definition
from typing_extensions import override

from django_strawberry_framework import DjangoType, finalize_django_types
from django_strawberry_framework.exceptions import ConfigurationError
from django_strawberry_framework.filters import (
    FilterSet,
    GlobalIDMultipleChoiceFilter,
    RangeFilter,
    RelatedFilter,
)
from django_strawberry_framework.filters.base import RelationPkFilter, RelationPkMultipleFilter
from django_strawberry_framework.filters.factories import FilterArgumentsFactory
from django_strawberry_framework.registry import registry
from django_strawberry_framework.types.relay import apply_interfaces
from django_strawberry_framework.utils import introspection
from django_strawberry_framework.utils._narrowing import is_tuple, read_attr, require
from django_strawberry_framework.utils.typing import peel_strawberry_containers
from tests._idioms import declare_django_type, type_args
from tests.filters.fixtures.filtersets import SelfReferentialBranchFilter

pytestmark = pytest.mark.usefixtures("isolate_global_registry")


# ---------------------------------------------------------------------------
# FilterArgumentsFactory BFS
# ---------------------------------------------------------------------------


def test_filter_arguments_factory_visits_every_reachable_filterset() -> None:
    """A `Branch -> Shelf` `RelatedFilter` -> both classes appear in `input_object_types`."""

    class ShelfFilterA(FilterSet):
        class Meta:
            model = library_models.Shelf
            fields = {"code": ["exact"]}

    class BranchFilterA(FilterSet):
        shelves = RelatedFilter(ShelfFilterA, field_name="shelves")

        class Meta:
            model = library_models.Branch
            fields = {"name": ["exact"]}

    factory = FilterArgumentsFactory(BranchFilterA)
    _ = factory.arguments  # trigger build
    assert "BranchFilterAInputType" in FilterArgumentsFactory.input_object_types
    assert "ShelfFilterAInputType" in FilterArgumentsFactory.input_object_types


def test_filter_arguments_factory_builds_an_override_added_branch_target() -> None:
    """A ``get_filters()`` override's added ``RelatedFilter`` target is BFS-built.

    The branch is in no declaration map, so the walk once never built its
    input while the emitted field named it -- the schema build then died on
    the dangling lazy type (orders) or served a leaf bag (filters). The
    published entry is reachable, so its target's input is built.
    """

    class OverrideAddedShelfFilter(FilterSet):
        class Meta:
            model = library_models.Shelf
            fields = {"code": ["exact"]}

    class OverrideAddedBookFilter(FilterSet):
        class Meta:
            model = library_models.Book
            fields = {"title": ["exact"]}

        @classmethod
        @override
        def get_filters(cls) -> OrderedDict[str, Filter]:
            filters = super().get_filters()
            filters["shelf"] = RelatedFilter(OverrideAddedShelfFilter, field_name="shelf")
            return filters

    factory = FilterArgumentsFactory(OverrideAddedBookFilter)
    _ = factory.arguments  # trigger build
    assert "OverrideAddedShelfFilterInputType" in FilterArgumentsFactory.input_object_types


def test_filter_arguments_factory_builds_an_override_replaced_branch_target() -> None:
    """A ``get_filters()`` override replacing a branch's target builds the replacement.

    The declaration names the old target, so the walk once built only the old
    input while the emitted branch named the replacement's.
    """

    class OverrideReplacedOldShelfFilter(FilterSet):
        class Meta:
            model = library_models.Shelf
            fields = {"code": ["exact"]}

    class OverrideReplacedNewShelfFilter(FilterSet):
        class Meta:
            model = library_models.Shelf
            fields = {"code": ["exact"]}

    class OverrideReplacedBookFilter(FilterSet):
        shelf = RelatedFilter(OverrideReplacedOldShelfFilter, field_name="shelf")

        class Meta:
            model = library_models.Book
            fields = {"title": ["exact"]}

        @classmethod
        @override
        def get_filters(cls) -> OrderedDict[str, Filter]:
            filters = super().get_filters()
            filters["shelf"] = RelatedFilter(OverrideReplacedNewShelfFilter, field_name="shelf")
            return filters

    factory = FilterArgumentsFactory(OverrideReplacedBookFilter)
    _ = factory.arguments  # trigger build
    assert "OverrideReplacedNewShelfFilterInputType" in FilterArgumentsFactory.input_object_types


def test_filter_arguments_factory_bfs_handles_cycle() -> None:
    """A self-referential ``RelatedFilter`` builds its input class."""
    factory = FilterArgumentsFactory(SelfReferentialBranchFilter)
    _ = factory.arguments
    assert "SelfReferentialBranchFilterInputType" in FilterArgumentsFactory.input_object_types


def test_filter_arguments_factory_dedupes_target_enqueued_twice(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Both parents enqueue the shared child before its first visit.

    The pop-time seen check skips its second queue entry.
    """

    class DFilter(FilterSet):
        class Meta:
            model = library_models.Loan
            fields = {"note": ["exact"]}

    class BFilter(FilterSet):
        d = RelatedFilter(DFilter, field_name="books__loans")

        class Meta:
            model = library_models.Shelf
            fields = {"code": ["exact"]}

    class CFilter(FilterSet):
        d = RelatedFilter(DFilter, field_name="loans")

        class Meta:
            model = library_models.Book
            fields = {"title": ["exact"]}

    class AFilter(FilterSet):
        b = RelatedFilter(BFilter, field_name="shelves")
        c = RelatedFilter(CFilter, field_name="alt_shelves__books")

        class Meta:
            model = library_models.Branch
            fields = {"name": ["exact"]}

    # Count the BFS's map reads, delegating every real build and read. The
    # input cache also prevents duplicate builds, so final registry cardinality
    # alone cannot prove that a twice-enqueued target was visited only once.
    visits: list[object] = []
    building = False
    build = FilterArgumentsFactory._build_class_type
    read = introspection.mro_attr

    def tracked_build(factory: FilterArgumentsFactory, set_class: type[FilterSet]) -> None:
        nonlocal building
        building = True
        try:
            build(factory, set_class)
        finally:
            building = False

    def tracked_read(obj: object, attr: str, default: object = None) -> object:
        if not building and obj is DFilter and attr == "related_filters":
            visits.append(obj)
        return read(obj, attr, default)

    monkeypatch.setattr(FilterArgumentsFactory, "_build_class_type", tracked_build)
    monkeypatch.setattr(introspection, "mro_attr", tracked_read)

    factory = FilterArgumentsFactory(AFilter)
    _ = factory.arguments  # BFS: D is enqueued by both B and C, deduped at pop.
    assert visits == [DFilter]
    assert {
        "AFilterInputType",
        "BFilterInputType",
        "CFilterInputType",
        "DFilterInputType",
    } <= set(FilterArgumentsFactory.input_object_types)


def test_filter_arguments_factory_collision_raises_on_distinct_class_with_same_name() -> None:
    """Distinct ``FilterSet`` classes can claim one generated name.

    The factory raises ``ConfigurationError`` for the second ``DupFilterInputType`` claim.
    """

    class DupFilter(FilterSet):
        class Meta:
            model = library_models.Branch
            fields = {"name": ["exact"]}

    factory = FilterArgumentsFactory(DupFilter)
    _ = factory.arguments  # build the first one

    # Synthesize a second class with the same `__name__`.
    DupFilter2 = type(
        "DupFilter",
        (FilterSet,),
        {
            "Meta": type(
                "Meta",
                (),
                {"model": library_models.Shelf, "fields": {"code": ["exact"]}},
            ),
        },
    )
    factory2 = FilterArgumentsFactory(DupFilter2)
    with pytest.raises(ConfigurationError) as excinfo:
        _ = factory2.arguments
    # The shared BFS substrate keeps family-specific wording (not the order twin's).
    assert str(excinfo.value) == (
        "FilterArgumentsFactory: input type name 'DupFilterInputType' is claimed by two "
        f"distinct FilterSet classes: {DupFilter.__module__}.{DupFilter.__qualname__} vs "
        f"{DupFilter2.__module__}.{DupFilter2.__qualname__}. Rename one filterset so its "
        "class-derived input type name is unique."
    )


def test_filter_arguments_factory_rejects_flattened_field_collision() -> None:
    """The factory refuses two members that flatten to one input name.

    A declared ``branch_name`` filter and a ``branch__name`` lookup in ``Meta.fields``
    generate the same input attribute. The factory raises ``ConfigurationError`` naming
    both members.
    """

    class ShelfFlattenCollide(FilterSet):
        # Declared filter literally named ``branch_name``.
        branch_name = CharFilter(field_name="branch__name", lookup_expr="icontains")

        class Meta:
            model = library_models.Shelf
            # Relation-traversal path that flattens to the SAME python attr.
            fields = {"branch__name": ["exact"]}

    # Both members are distinct entries at the django-filter layer ...
    assert {"branch__name", "branch_name"} <= set(ShelfFlattenCollide.get_filters())

    # ... but they collapse onto one generated input attribute, so the build
    # must fail loud instead of silently dropping one.
    factory = FilterArgumentsFactory(ShelfFlattenCollide)
    with pytest.raises(ConfigurationError) as excinfo:
        _ = factory.arguments
    message = str(excinfo.value)
    assert "branch__name" in message
    assert "branch_name" in message
    assert "ShelfFlattenCollide" in message


def test_filter_arguments_factory_idempotent_repeated_arguments() -> None:
    """Repeated reads of `.arguments` return the same input class object."""

    class IdempotentFilter(FilterSet):
        class Meta:
            model = library_models.Branch
            fields = {"name": ["exact"]}

    factory = FilterArgumentsFactory(IdempotentFilter)
    first = factory.arguments
    second = factory.arguments
    assert first is second


def test_filter_arguments_factory_input_shape_matches_runtime_filter_for_relay_target() -> None:
    """The Relay M2M field infers a ``GlobalIDMultipleChoiceFilter``.

    The declared ``RelatedFilter`` gives ``genres`` its quantifier wrapper, whose ``some``
    is a lazy reference to ``GenreFilterInputType``.
    """

    class GenreType(DjangoType):
        class Meta:
            model = library_models.Genre
            interfaces = (strawberry.relay.Node,)

    apply_interfaces(GenreType, GenreType.__django_strawberry_definition__)

    class GenreFilter(FilterSet):
        class Meta:
            model = library_models.Genre
            fields = {"name": ["exact"]}

    class BookFilterRelay(FilterSet):
        genres = RelatedFilter(GenreFilter, field_name="genres")

        class Meta:
            model = library_models.Book
            fields = {"title": ["exact"]}

    # Confirm runtime filter resolves to the Relay multi-value primitive.
    field = library_models.Book._meta.get_field("genres")
    runtime_filter = BookFilterRelay.filter_for_field(field, "genres")
    assert isinstance(runtime_filter, GlobalIDMultipleChoiceFilter)

    # Build the input class and assert the annotation of the `some` field of the
    # `genres` wrapper is a lazy reference to GenreFilterInputType.
    factory = FilterArgumentsFactory(BookFilterRelay)
    input_cls = factory.arguments
    fields = {f.python_name: f for f in get_object_definition(input_cls, strict=True).fields}
    assert fields["genres"].type_annotation is not None
    wrapper_annotation = fields["genres"].type_annotation.annotation
    (wrapper,) = [arg for arg in type_args(wrapper_annotation) if arg is not type(None)]
    operators = {f.python_name: f for f in get_object_definition(wrapper, strict=True).fields}
    genres_field = operators["some"]
    # Strawberry resolves the `Annotated[..., strawberry.lazy(...)]` form
    # into a `LazyType` at field-collection time; both shapes are
    # accepted here so the test is robust to Strawberry version changes.
    assert genres_field.type_annotation is not None
    type_annotation = genres_field.type_annotation.annotation
    non_none = [arg for arg in type_args(type_annotation) if arg is not type(None)]
    assert non_none, type_annotation
    inner = non_none[0]
    if hasattr(inner, "__metadata__"):
        forward = require(read_attr(inner, "__args__"), is_tuple)[0]
        forward_name = read_attr(forward, "__forward_arg__", forward)
    else:
        # `LazyType` carries `.type_name` after Strawberry has resolved
        # the Annotated wrapper.
        forward_name = read_attr(inner, "type_name")
    assert forward_name == "GenreFilterInputType"


def test_filter_arguments_factory_input_shape_matches_runtime_filter_for_non_relay_target() -> (
    None
):
    """A non-Relay target -> raw-pk runtime filters and a pk-typed input bag.

    ``Shelf`` is exposed by a non-Relay ``DjangoType``, so the ``shelf`` key filters by
    the shelf's primary key: ``RelationPkFilter`` for ``exact`` and
    ``RelationPkMultipleFilter`` for ``in``, and the built input types them from the
    target's ``AutoField`` column (``Int`` / ``[Int!]``), never a model-choice shape.
    """

    class ShelfTypeNon(DjangoType):
        class Meta:
            model = library_models.Shelf

    assert registry.get(library_models.Shelf) is ShelfTypeNon

    class BookFilterNon(FilterSet):
        class Meta:
            model = library_models.Book
            fields = {"title": ["exact"], "shelf": ["exact", "in"]}

    field = library_models.Book._meta.get_field("shelf")
    assert isinstance(BookFilterNon.filter_for_field(field, "shelf"), RelationPkFilter)
    assert isinstance(
        BookFilterNon.filter_for_field(field, "shelf", "in"),
        RelationPkMultipleFilter,
    )

    input_cls = FilterArgumentsFactory(BookFilterNon).arguments
    fields = {f.python_name: f for f in get_object_definition(input_cls, strict=True).fields}
    assert fields["shelf"].type_annotation is not None
    bag_annotation = fields["shelf"].type_annotation.annotation
    (bag_cls,) = [arg for arg in type_args(bag_annotation) if arg is not type(None)]
    bag = {f.python_name: f for f in get_object_definition(bag_cls, strict=True).fields}
    exact_annotation = bag["exact"].type_annotation
    in_annotation = bag["in_"].type_annotation
    assert exact_annotation is not None
    assert in_annotation is not None
    assert exact_annotation.annotation == (int | None)
    assert in_annotation.annotation == (list[int] | None)


def test_filter_arguments_factory_empty_filterset_emits_logic_fields() -> None:
    """A FilterSet with empty fields still emits the and_/or_/not_ logic fields."""

    class EmptyFilter(FilterSet):
        class Meta:
            model = Category
            fields = []

    factory = FilterArgumentsFactory(EmptyFilter)
    input_cls = factory.arguments
    field_names = {f.python_name for f in get_object_definition(input_cls, strict=True).fields}
    assert field_names == {"and_", "or_", "not_"}


def test_filter_arguments_factory_skips_placeholder_related_filter_target() -> None:
    """A RelatedFilter(None, ...) placeholder is skipped during BFS traversal."""

    class BranchFilterPlaceholder(FilterSet):
        shelves = RelatedFilter(None, field_name="shelves")

        class Meta:
            model = library_models.Branch
            fields = {"name": ["exact"]}

    factory = FilterArgumentsFactory(BranchFilterPlaceholder)
    _ = factory.arguments
    assert "BranchFilterPlaceholderInputType" in FilterArgumentsFactory.input_object_types


# ---------------------------------------------------------------------------
# Generated type-name claims reached from one set
# ---------------------------------------------------------------------------


def _node_over(model: type[Model], filterset: type[FilterSet], *fields: str) -> None:
    """Declare a relay ``DjangoType`` over ``model`` serving ``filterset``."""
    declare_django_type(
        f"{model.__name__}Node",
        {
            "Meta": type(
                "Meta",
                (),
                {
                    "model": model,
                    "fields": ("id", *fields),
                    "filterset_class": filterset,
                    "interfaces": (relay.Node,),
                },
            ),
        },
    )


def _case_variant_members() -> type[FilterSet]:
    """``Price`` and ``price`` mint one bag name: a ``CharFilter`` bag and a range bag."""

    class CaseFilter(FilterSet):
        Price = CharFilter(field_name="name")
        price = RangeFilter(field_name="city")

        class Meta:
            model = library_models.Branch
            fields = []

    _node_over(library_models.Branch, CaseFilter, "name")
    return CaseFilter


def _range_case_variant_members() -> type[FilterSet]:
    """``Price`` and ``price`` mint one bag name over an ``Int`` and a ``String`` range."""

    class RangeCaseFilter(FilterSet):
        Price = RangeFilter(field_name="id")
        price = RangeFilter(field_name="name")

        class Meta:
            model = library_models.Branch
            fields = []

    _node_over(library_models.Branch, RangeCaseFilter, "name")
    return RangeCaseFilter


def _prefix_case_variant_members() -> type[FilterSet]:
    """Build the set whose two ``CharFilter`` lookups claim the same bag name."""

    class PrefixCaseFilter(FilterSet):
        MY_price = CharFilter(field_name="name")
        my_price = CharFilter(field_name="name", lookup_expr="icontains")

        class Meta:
            model = library_models.Branch
            fields = []

    _node_over(library_models.Branch, PrefixCaseFilter, "name")
    return PrefixCaseFilter


def _digit_segment_members() -> type[FilterSet]:
    """``code_2_x`` and ``CODE_2X`` mint one bag name though they differ by more than case."""

    class DigitSegmentFilter(FilterSet):
        code_2_x = CharFilter(field_name="name")
        CODE_2X = CharFilter(field_name="name", lookup_expr="icontains")

        class Meta:
            model = library_models.Branch
            fields = []

    _node_over(library_models.Branch, DigitSegmentFilter, "name")
    return DigitSegmentFilter


def _declared_and_flat_members() -> type[FilterSet]:
    """A declared ``Branch_name`` and the flat ``branch__name`` path mint one bag name."""

    class BranchNameFilter(FilterSet):
        class Meta:
            model = library_models.Branch
            fields = {"name": ["exact"]}

    class FlatShelfFilter(FilterSet):
        branch = RelatedFilter(BranchNameFilter, field_name="branch")
        Branch_name = CharFilter(field_name="code", lookup_expr="icontains")

        class Meta:
            model = library_models.Shelf
            fields = []

    _node_over(library_models.Branch, BranchNameFilter, "name")
    _node_over(library_models.Shelf, FlatShelfFilter, "code")
    return FlatShelfFilter


def test_two_members_of_one_bag_name_and_one_lookup_set_in_any_order_finalize() -> None:
    """Case-variant members whose lookups match in another order mint one shape, not a clash."""

    class _CaseVariantRow(Model):
        Price: TextField[str, str] = TextField(db_column="price_upper")
        price: TextField[str, str] = TextField()

        class Meta:
            app_label = "library"
            managed = False

    class CaseOrderFilter(FilterSet):
        class Meta:
            model = _CaseVariantRow
            fields = {"Price": ["exact", "icontains"], "price": ["icontains", "exact"]}

    _node_over(_CaseVariantRow, CaseOrderFilter)
    finalize_django_types()
    root = get_object_definition(
        FilterArgumentsFactory.input_object_types["CaseOrderFilterInputType"],
        strict=True,
    )
    bags = {field.python_name: peel_strawberry_containers(field.type)[1] for field in root.fields}
    assert (bags["Price"]).__qualname__ == (bags["price"]).__qualname__


def test_case_variant_members_ranging_one_axis_share_one_bag() -> None:
    """``Price`` and ``price`` over two ``Int`` ranges mint one shape, not a clash."""

    class SameAxisFilter(FilterSet):
        Price = RangeFilter(field_name="id")
        price = RangeFilter(field_name="id")

        class Meta:
            model = library_models.Branch
            fields = []

    _node_over(library_models.Branch, SameAxisFilter, "name")
    finalize_django_types()
    root = get_object_definition(
        FilterArgumentsFactory.input_object_types["SameAxisFilterInputType"],
        strict=True,
    )
    bags = {field.python_name: peel_strawberry_containers(field.type)[1] for field in root.fields}
    assert (bags["Price"]).__qualname__ == (bags["price"]).__qualname__


_STEM_CAUSE = "Both member names convert to one PascalCase stem."


@pytest.mark.parametrize(
    (
        "build",
        "type_name",
        "first",
        "second",
        "cause",
    ),
    [
        pytest.param(
            _case_variant_members,
            "CaseFilterPriceFilterInputType",
            "member 'Price'",
            "member 'price'",
            _STEM_CAUSE,
            id="case-variant",
        ),
        pytest.param(
            _prefix_case_variant_members,
            "PrefixCaseFilterMyPriceFilterInputType",
            "member 'MY_price'",
            "member 'my_price'",
            _STEM_CAUSE,
            id="prefix-case-variant",
        ),
        pytest.param(
            _range_case_variant_members,
            "RangeCaseFilterPriceFilterInputType",
            "member 'Price'",
            "member 'price'",
            _STEM_CAUSE,
            id="range-case-variant",
        ),
        pytest.param(
            _declared_and_flat_members,
            "FlatShelfFilterBranchNameFilterInputType",
            "member 'Branch_name'",
            "member 'branch_name'",
            _STEM_CAUSE,
            id="declared-and-flat",
        ),
        pytest.param(
            _digit_segment_members,
            "DigitSegmentFilterCode_2XFilterInputType",
            "member 'code_2_x'",
            "member 'CODE_2X'",
            _STEM_CAUSE,
            id="digit-segment",
        ),
    ],
)
def test_two_shapes_of_one_generated_name_in_one_set_raise_at_finalize(
    build: Callable[[], type[FilterSet]],
    type_name: str,
    first: str,
    second: str,
    cause: str,
) -> None:
    """Every schema serving the set would serve both shapes, so finalize refuses the set.

    The message names both members and how their names met.
    """
    filterset = build()
    owner = f"FilterSet {filterset.__module__}.{filterset.__qualname__}"
    with pytest.raises(ConfigurationError) as raised:
        finalize_django_types()
    assert str(raised.value) == (
        f"Generated GraphQL type {type_name!r} is claimed with different fields by "
        f"{owner} {first} and by {owner} {second}; a schema serves one input "
        f"type per name, so it cannot serve both. {cause} Rename one so its generated "
        "type name is unique."
    )


def test_filter_over_non_ascii_name_raises_at_finalize() -> None:
    """A filter name outside GraphQL's Name grammar cannot mint its operator bag.

    Finalize refuses naming the set and the field path instead of the schema
    build escaping a raw ``GraphQLError`` from graphql-core's name check.
    """
    unicode_filter = type(
        "UnicodeNameFilter",
        (FilterSet,),
        {
            "a_\u0663b": CharFilter(field_name="name"),
            "Meta": type(
                "Meta",
                (),
                {"model": library_models.Branch, "fields": []},
            ),
        },
    )
    _node_over(library_models.Branch, unicode_filter, "name")
    with pytest.raises(ConfigurationError) as raised:
        finalize_django_types()
    assert str(raised.value) == (
        "Generated type name for UnicodeNameFilter from field path 'a_\u0663b' must be a valid "
        "GraphQL name; got 'UnicodeNameFilterA_\u0663bFilterInputType'."
    )

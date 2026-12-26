"""Order input tests for Ordering enum, input materialization, reset, and normalization.

Covers ``INPUTS_MODULE_PATH``, the ``Ordering`` enum (members +
bare ``ASC`` / ``DESC`` ``resolve`` into ``OrderBy`` flags),
and ``materialize_input_class`` (write-to-module-global, idempotent
re-write on the same pair, ``ConfigurationError`` on collision against
a different class). Consumer ``NULLS_*`` payload order lives in
``examples/fakeshop/test_query/test_library_api.py::
test_library_books_order_by_subtitle_null_positioning``.

The sections below cover ``normalize_input_value`` / ``clear_order_input_namespace`` /
``order_input_type`` / ``OrderInput``.
"""

from __future__ import annotations

import dataclasses
import sys
from collections import OrderedDict
from collections.abc import Callable, Iterator
from types import MappingProxyType

import pytest
import strawberry
from apps.glossary.models import TimeStampedModel
from apps.library.models import Book, Branch, Edition, Publisher, Shelf
from django.db.models import F, Model
from django.db.models.expressions import OrderBy
from typing_extensions import override

from django_strawberry_framework import (
    DjangoListField,
    DjangoSchema,
    DjangoType,
    strawberry_config,
)
from django_strawberry_framework.exceptions import ConfigurationError
from django_strawberry_framework.orders import (
    Ordering,
    OrderInput,
    OrderSet,
    RelatedOrder,
    _helper_referenced_ordersets,
    order_input_type,
)
from django_strawberry_framework.orders.factories import OrderArgumentsFactory
from django_strawberry_framework.orders.inputs import (
    INPUTS_MODULE_PATH,
    _build_input_fields,
    _field_specs,
    _get_concrete_field_names_for_order,
    _materialized_names,
    clear_order_input_namespace,
    materialize_input_class,
    normalize_input_value,
)
from django_strawberry_framework.registry import registry
from django_strawberry_framework.types.finalizer import finalize_django_types
from django_strawberry_framework.utils._narrowing import read_attr
from django_strawberry_framework.utils.input_values import UNSET
from django_strawberry_framework.utils.inputs import (
    GeneratedInputFieldSpec,
    build_strawberry_input_class,
)
from tests._definition import make_definition
from tests._generated_inputs import keyword_constructor as _keyword_constructor
from tests._idioms import RaisingRepr, consumer_module, consumer_query
from tests._soft_dependency import blocked_modules
from tests._subprocess import run_in_fresh_process

# The module declares function-scope ``OrderSet`` subclasses whose class-derived
# input type names (``BookOrderInputType``, ``ShelfOrderInputType``) are the same
# names the shipped fakeshop ordersets claim. Without the registry clear, a test
# that runs after anything that built the fakeshop schema on the same worker meets
# a registry where those names are already owned, and the collision guard fires.
pytestmark = pytest.mark.usefixtures("isolate_global_registry")


# ---------------------------------------------------------------------------
# Module-path constant
# ---------------------------------------------------------------------------


def test_inputs_module_path_constant() -> None:
    """The module constant matches the actual dotted path of ``inputs.py``."""
    assert INPUTS_MODULE_PATH == "django_strawberry_framework.orders.inputs"


# ---------------------------------------------------------------------------
# Ordering enum
# ---------------------------------------------------------------------------


def test_ordering_enum_has_six_members() -> None:
    """All six members from spec-028 Decision 5 are present."""
    assert {m.name for m in Ordering} == {
        "ASC",
        "DESC",
        "ASC_NULLS_FIRST",
        "ASC_NULLS_LAST",
        "DESC_NULLS_FIRST",
        "DESC_NULLS_LAST",
    }


def test_ordering_member_values_are_string_names() -> None:
    """Members carry string values matching their names (spec-028 Decision 5)."""
    assert Ordering.ASC.value == "ASC"
    assert Ordering.DESC.value == "DESC"
    assert Ordering.ASC_NULLS_FIRST.value == "ASC_NULLS_FIRST"
    assert Ordering.ASC_NULLS_LAST.value == "ASC_NULLS_LAST"
    assert Ordering.DESC_NULLS_FIRST.value == "DESC_NULLS_FIRST"
    assert Ordering.DESC_NULLS_LAST.value == "DESC_NULLS_LAST"


def test_ordering_is_ascending_classifies_all_six_members() -> None:
    """``is_ascending`` is the single ASC/DESC discriminator (resolve + to-many Min/Max)."""
    assert Ordering.ASC.is_ascending is True
    assert Ordering.ASC_NULLS_FIRST.is_ascending is True
    assert Ordering.ASC_NULLS_LAST.is_ascending is True
    assert Ordering.DESC.is_ascending is False
    assert Ordering.DESC_NULLS_FIRST.is_ascending is False
    assert Ordering.DESC_NULLS_LAST.is_ascending is False


def test_ordering_resolve_asc_returns_orderby_with_no_nulls_clause() -> None:
    """Bare ``ASC`` leaves both ``nulls_first`` and ``nulls_last`` as ``None``."""
    expr = Ordering.ASC.resolve("name")
    assert isinstance(expr, OrderBy)
    assert expr.descending is False
    assert expr.nulls_first is None
    assert expr.nulls_last is None


def test_ordering_resolve_desc_returns_orderby_with_descending_true() -> None:
    """Bare ``DESC`` produces ``descending=True`` with no nulls clause."""
    expr = Ordering.DESC.resolve("name")
    assert isinstance(expr, OrderBy)
    assert expr.descending is True
    assert expr.nulls_first is None
    assert expr.nulls_last is None


def test_ordering_resolve_wraps_value_in_f_expression() -> None:
    """``resolve(value)`` produces ``F(value)``-backed expressions."""
    expr = Ordering.ASC.resolve("shelf__code")
    # ``OrderBy.expression`` holds the wrapped ``F("shelf__code")``.
    assert isinstance(expr.expression, F)
    # ``F`` compares equal by class and name, so this reads the wrapped name.
    assert expr.expression == F("shelf__code")


# ---------------------------------------------------------------------------
# materialize_input_class
# ---------------------------------------------------------------------------


@pytest.fixture
def _namespace_cleanup() -> Iterator[None]:
    """Restore the input module globals after the test."""
    module = sys.modules[INPUTS_MODULE_PATH]
    namespace_before: dict[str, object] = dict(vars(module))
    try:
        yield
    finally:
        for name in set(vars(module)) - namespace_before.keys():
            delattr(module, name)
        for name, value in namespace_before.items():
            if vars(module).get(name) is not value:
                setattr(module, name, value)


@pytest.mark.usefixtures("_namespace_cleanup")
def test_materialize_input_class_writes_to_module_global() -> None:
    """Materialization pins the class in ``sys.modules[INPUTS_MODULE_PATH]``."""

    class Foo:
        pass

    materialize_input_class("FooInputType", Foo)
    module = sys.modules[INPUTS_MODULE_PATH]
    assert read_attr(module, "FooInputType") is Foo
    assert _materialized_names["FooInputType"] is Foo


@pytest.mark.usefixtures("_namespace_cleanup")
def test_materialize_input_class_is_idempotent_on_same_pair() -> None:
    """Re-publishing the same pair keeps the recorded class."""

    class Foo:
        pass

    materialize_input_class("FooInputType", Foo)
    materialize_input_class("FooInputType", Foo)  # idempotent.
    assert _materialized_names["FooInputType"] is Foo


@pytest.mark.usefixtures("_namespace_cleanup")
def test_materialize_input_class_raises_on_collision() -> None:
    """A second class under the same name raises ``ConfigurationError``."""

    class FooA:
        pass

    class FooB:
        pass

    materialize_input_class("FooInputType", FooA)
    with pytest.raises(ConfigurationError) as exc_info:
        materialize_input_class("FooInputType", FooB)
    message = str(exc_info.value)
    assert "FooA" in message
    assert "FooB" in message


# ---------------------------------------------------------------------------
# normalize_input_value
# ---------------------------------------------------------------------------


def test_normalize_input_value_walks_nested_relatedorder_into_flat_field_paths() -> None:
    """Nested ``RelatedOrder`` input produces ``shelf__code`` flat paths."""

    class ShelfOrder(OrderSet):
        class Meta:
            model = Shelf
            fields = ["code"]

    class BookOrder(OrderSet):
        shelf = RelatedOrder(ShelfOrder, field_name="shelf")

        class Meta:
            model = Book
            fields = ["title"]

    factory = OrderArgumentsFactory(BookOrder)
    BookInput = _keyword_constructor(factory.arguments)
    ShelfInput = _keyword_constructor(
        OrderArgumentsFactory.input_object_types["ShelfOrderInputType"],
    )
    input_value = BookInput(shelf=ShelfInput(code=Ordering.ASC))
    flat = normalize_input_value(BookOrder, input_value)
    assert flat == [("shelf__code", Ordering.ASC)]


def test_normalize_input_value_passes_through_empty_list() -> None:
    """An empty top-level list yields an empty flat list."""

    class BookOrderEmpty(OrderSet):
        class Meta:
            model = Book
            fields = ["title"]

    _ = OrderArgumentsFactory(BookOrderEmpty).arguments  # populate _field_specs.
    assert normalize_input_value(BookOrderEmpty, []) == []


def test_normalize_input_value_skips_null_direction_leaves() -> None:
    """A leaf with ``direction=None`` is skipped (active-input-only)."""

    class BookOrderNull(OrderSet):
        class Meta:
            model = Book
            fields = ["title", "subtitle"]

    factory = OrderArgumentsFactory(BookOrderNull)
    BookInput = _keyword_constructor(factory.arguments)
    flat = normalize_input_value(
        BookOrderNull,
        [BookInput(title=None, subtitle=Ordering.ASC)],
    )
    # ``title=None`` -> skipped; ``subtitle=Ordering.ASC`` -> emitted.
    assert flat == [("subtitle", Ordering.ASC)]


def test_normalize_input_value_handles_top_level_list_of_dataclass_elements() -> None:
    """A top-level list emits its populated terms in list-element order."""

    class BookOrderMulti(OrderSet):
        class Meta:
            model = Book
            fields = ["title", "subtitle"]

    factory = OrderArgumentsFactory(BookOrderMulti)
    BookInput = _keyword_constructor(factory.arguments)
    flat = normalize_input_value(
        BookOrderMulti,
        [BookInput(title=Ordering.ASC), BookInput(subtitle=Ordering.DESC_NULLS_LAST)],
    )
    assert flat == [("title", Ordering.ASC), ("subtitle", Ordering.DESC_NULLS_LAST)]


def test_normalize_input_value_returns_empty_for_none_input() -> None:
    """``None`` input -> ``[]``."""
    assert normalize_input_value(OrderSet, None) == []


def test_normalize_input_value_builds_field_specs_for_direct_mapping_input() -> None:
    """Direct mapping callers must not silently lose an active order field."""

    class DirectBookOrder(OrderSet):
        class Meta:
            model = Book
            fields = ["title"]

    assert normalize_input_value(DirectBookOrder, {"title": Ordering.ASC}) == [
        ("title", Ordering.ASC),
    ]


def test_normalize_input_value_raw_dict_matches_dataclass_form() -> None:
    """A raw-dict order input flattens identically to the dataclass form.

    ``normalize_input_value`` routes through the shared
    ``utils/input_values.py::iter_active_fields`` classifier, whose
    ``iter_input_items`` walk accepts the dict shape as well as the Strawberry
    input dataclass. Both forms (including a nested ``RelatedOrder`` branch)
    must produce the same flattened ``(field_path, direction)`` tuples.
    """

    class ShelfOrderDictEq(OrderSet):
        class Meta:
            model = Shelf
            fields = ["code"]

    class BookOrderDictEq(OrderSet):
        shelf = RelatedOrder(ShelfOrderDictEq, field_name="shelf")

        class Meta:
            model = Book
            fields = ["title"]

    factory = OrderArgumentsFactory(BookOrderDictEq)
    BookInput = _keyword_constructor(factory.arguments)
    ShelfInput = _keyword_constructor(
        OrderArgumentsFactory.input_object_types["ShelfOrderDictEqInputType"],
    )

    dataclass_form = normalize_input_value(
        BookOrderDictEq,
        BookInput(title=Ordering.ASC, shelf=ShelfInput(code=Ordering.DESC)),
    )
    dict_form = normalize_input_value(
        BookOrderDictEq,
        {"title": Ordering.ASC, "shelf": {"code": Ordering.DESC}},
    )
    assert dataclass_form == dict_form == [("title", Ordering.ASC), ("shelf__code", Ordering.DESC)]


# ---------------------------------------------------------------------------
# build_strawberry_input_class
# ---------------------------------------------------------------------------


def test_build_strawberry_input_class_decorates_with_strawberry_input() -> None:
    """The Strawberry definition contains the generated title field."""
    cls = build_strawberry_input_class("FooOrderInputType", [("title", Ordering | None, None)])
    assert hasattr(cls, "__strawberry_definition__")
    fields = {f.python_name: f for f in cls.__strawberry_definition__.fields}
    assert "title" in fields


def test_build_strawberry_input_class_handles_python_attr_to_graphql_alias_mapping() -> None:
    """``name=`` is preserved through the decorator so ``shelf_code`` -> ``shelfCode``."""
    cls = build_strawberry_input_class(
        "AliasOrderInputType",
        [("shelf_code", Ordering | None, {"name": "shelfCode"})],
    )
    fields = {f.python_name: f for f in cls.__strawberry_definition__.fields}
    assert fields["shelf_code"].graphql_name == "shelfCode"


# ---------------------------------------------------------------------------
# _build_input_fields populates _field_specs
# ---------------------------------------------------------------------------


def test_field_specs_populated_by_build_input_fields_for_leaf() -> None:
    """Leaf field -> ``GeneratedInputFieldSpec(python_attr, django_source_path, member)``."""

    class BookOrderLeafSpec(OrderSet):
        class Meta:
            model = Book
            fields = ["title"]

    _build_input_fields(BookOrderLeafSpec, None)
    spec = _field_specs[BookOrderLeafSpec, "title"]
    assert isinstance(spec, GeneratedInputFieldSpec)
    assert spec.python_attr == "title"
    assert spec.django_source_path == "title"
    assert spec.member == "title"


def test_field_specs_populated_by_build_input_fields_for_flat_shorthand() -> None:
    """``Meta.fields = ["shelf__code"]`` -> python attr ``shelf_code`` over ``shelf__code``."""

    class BookOrderFlat(OrderSet):
        class Meta:
            model = Book
            fields = ["shelf__code"]

    _build_input_fields(BookOrderFlat, None)
    spec = _field_specs[BookOrderFlat, "shelf_code"]
    assert spec.python_attr == "shelf_code"
    assert spec.django_source_path == "shelf__code"


def test_field_specs_populated_by_build_input_fields_for_relatedorder() -> None:
    """``RelatedOrder`` -> ``GeneratedInputFieldSpec.django_source_path`` is the relation name."""

    class ShelfOrderRelSpec(OrderSet):
        class Meta:
            model = Shelf
            fields = ["code"]

    class BookOrderRelSpec(OrderSet):
        shelf = RelatedOrder(ShelfOrderRelSpec, field_name="shelf")

        class Meta:
            model = Book
            fields = ["title"]

    _build_input_fields(BookOrderRelSpec, None)
    spec = _field_specs[BookOrderRelSpec, "shelf"]
    assert spec.django_source_path == "shelf"


# ---------------------------------------------------------------------------
# clear_order_input_namespace
# ---------------------------------------------------------------------------


@pytest.mark.usefixtures("_namespace_cleanup")
def test_clear_order_input_namespace_resets_materialized_names_ledger() -> None:
    """``_materialized_names`` is emptied."""

    class FooBar:
        pass

    materialize_input_class("FooBarOrderInputType", FooBar)
    assert "FooBarOrderInputType" in _materialized_names
    clear_order_input_namespace()
    assert _materialized_names == {}


@pytest.mark.usefixtures("_namespace_cleanup")
def test_clear_order_input_namespace_leaves_module_globals_parked() -> None:
    """The materialized class stays on the module dict per spec-028 Decision 9."""

    class FooParked:
        pass

    materialize_input_class("FooParkedOrderInputType", FooParked)
    module = sys.modules[INPUTS_MODULE_PATH]
    assert read_attr(module, "FooParkedOrderInputType") is FooParked
    clear_order_input_namespace()
    # Class object stays parked -- parking is load-bearing for the lazy
    # Strawberry annotation that still resolves this name.
    assert read_attr(module, "FooParkedOrderInputType") is FooParked


@pytest.mark.usefixtures("_namespace_cleanup")
def test_clear_order_input_namespace_clears_factory_class_level_caches() -> None:
    """``OrderArgumentsFactory`` class-level caches are emptied."""

    class _FakeOrder(OrderSet):
        pass

    class _FakeInput:
        pass

    OrderArgumentsFactory.input_object_types["FakeOrderInputType"] = _FakeInput
    OrderArgumentsFactory._type_orderset_registry["FakeOrderInputType"] = _FakeOrder
    clear_order_input_namespace()
    assert OrderArgumentsFactory.input_object_types == {}
    assert OrderArgumentsFactory._type_orderset_registry == {}


@pytest.mark.usefixtures("_namespace_cleanup")
def test_clear_order_input_namespace_resets_orderset_subclass_binding_state() -> None:
    """Clearing removes the subclass's own binding attributes."""

    class BindStateOrder(OrderSet):
        pass

    BindStateOrder._owner_definition = make_definition(Book)
    BindStateOrder._expanded_fields = OrderedDict([("title", None)])
    BindStateOrder._is_expanding_fields = True
    assert "_owner_definition" in BindStateOrder.__dict__
    assert "_expanded_fields" in BindStateOrder.__dict__
    assert "_is_expanding_fields" in BindStateOrder.__dict__
    clear_order_input_namespace()
    assert "_owner_definition" not in BindStateOrder.__dict__
    assert "_expanded_fields" not in BindStateOrder.__dict__
    assert "_is_expanding_fields" not in BindStateOrder.__dict__
    # Inherited default restored.
    assert BindStateOrder._owner_definition is None


# ---------------------------------------------------------------------------
# order_input_type consumer helper
# ---------------------------------------------------------------------------


def test_order_input_type_returns_element_annotation_for_orderset_subclass() -> None:
    """``order_input_type(MyOrder)`` returns the element ``LazyType("MyOrderInputType", ...)``."""

    class HelperOrderA(OrderSet):
        pass

    result = order_input_type(HelperOrderA)
    assert isinstance(result, strawberry.LazyType)
    assert result.type_name == "HelperOrderAInputType"
    assert result.module == INPUTS_MODULE_PATH
    assert result.package is None


def test_order_input_type_raises_typeerror_for_non_orderset() -> None:
    """Passing a non-``OrderSet`` argument raises ``TypeError``."""
    with pytest.raises(TypeError):
        # basedpyright: the non-OrderSet class is the hostile input under test; order_input_type
        # types the parameter as type[OrderSet]
        order_input_type(int)  # pyright: ignore[reportArgumentType]


def test_order_input_type_records_orderset_into_helper_referenced_set() -> None:
    """The helper writes its argument into ``_helper_referenced_ordersets``."""

    class HelperOrderB(OrderSet):
        pass

    _helper_referenced_ordersets.discard(HelperOrderB)
    order_input_type(HelperOrderB)
    assert HelperOrderB in _helper_referenced_ordersets
    # Cleanup.
    _helper_referenced_ordersets.discard(HelperOrderB)


def test_order_input_type_is_idempotent_under_repeated_calls() -> None:
    """Repeated calls keep one ledger entry and return equal ``LazyType`` annotations."""

    class HelperOrderC(OrderSet):
        pass

    _helper_referenced_ordersets.discard(HelperOrderC)
    initial_size = len(_helper_referenced_ordersets)
    first = order_input_type(HelperOrderC)
    second = order_input_type(HelperOrderC)
    third = order_input_type(HelperOrderC)
    assert HelperOrderC in _helper_referenced_ordersets
    assert isinstance(first, strawberry.LazyType)
    assert first == second
    assert second == third
    # The set grew by exactly 1 (set semantics dedup repeat adds).
    assert len(_helper_referenced_ordersets) == initial_size + 1
    _helper_referenced_ordersets.discard(HelperOrderC)


# ---------------------------------------------------------------------------
# OrderInput[...] (the type-checkable spelling of order_input_type)
# ---------------------------------------------------------------------------


def test_order_input_subscript_returns_the_order_input_type_element_annotation() -> None:
    """``OrderInput[MyOrder]`` is the same ``LazyType`` element the call form returns."""

    class HelperOrderD(OrderSet):
        pass

    subscripted = OrderInput[HelperOrderD]
    called = order_input_type(HelperOrderD)
    assert isinstance(subscripted, strawberry.LazyType)
    assert subscripted.type_name == "HelperOrderDInputType"
    assert subscripted.module == INPUTS_MODULE_PATH
    assert subscripted == called


def test_order_input_subscript_records_orderset_into_helper_referenced_set() -> None:
    """The subscript feeds the one ledger the finalizer's orphan check reads."""

    class HelperOrderE(OrderSet):
        pass

    initial = set(_helper_referenced_ordersets)
    annotation = OrderInput[HelperOrderE]
    assert annotation is not None
    assert _helper_referenced_ordersets == initial | {HelperOrderE}
    order_input_type(HelperOrderE)
    assert _helper_referenced_ordersets == initial | {HelperOrderE}
    _helper_referenced_ordersets.discard(HelperOrderE)


def test_order_input_subscript_rejects_non_orderset_naming_the_subscript() -> None:
    """A non-``OrderSet`` raises ``TypeError`` worded with the spelling the consumer wrote."""
    initial = set(_helper_referenced_ordersets)
    with pytest.raises(TypeError) as excinfo:
        # basedpyright: a non-OrderSet subscript is the bad input this test proves is rejected
        OrderInput[int]  # pyright: ignore[reportInvalidTypeArguments]
    assert str(excinfo.value) == "OrderInput[...] requires an OrderSet subclass; got <class 'int'>"
    with pytest.raises(TypeError) as excinfo:
        # basedpyright: the non-OrderSet class is the hostile input under test; order_input_type
        # types the parameter as type[OrderSet]
        order_input_type(int)  # pyright: ignore[reportArgumentType]
    assert str(excinfo.value) == (
        "order_input_type() requires an OrderSet subclass; got <class 'int'>"
    )
    assert _helper_referenced_ordersets == initial


def _order_input_call_form(value: object) -> object:
    # basedpyright: the hostile value is the input under test; order_input_type types the
    # parameter as type[OrderSet]
    return order_input_type(value)  # pyright: ignore[reportArgumentType]


def _order_input_subscript_form(value: object) -> object:
    # basedpyright: the hostile value is the input under test; OrderInput types its
    # subscript as an OrderSet subclass
    return OrderInput[value]  # pyright: ignore[reportInvalidTypeArguments]


@pytest.mark.parametrize(
    "spell",
    [
        pytest.param(_order_input_call_form, id="call-form"),
        pytest.param(_order_input_subscript_form, id="subscript-form"),
    ],
)
def test_order_input_helpers_propagate_a_rejected_value_whose_repr_raises(
    spell: Callable[[object], object],
) -> None:
    """A rejected value's own ``__repr__`` runs to quote it, and what it raises propagates.

    The class test reads the real class and never runs a hook, but the message quotes the
    argument through its own ``repr``, which is the value's consumer ``__repr__``.
    """
    initial = set(_helper_referenced_ordersets)
    with pytest.raises(RuntimeError, match="hostile __repr__"):
        spell(RaisingRepr())
    assert _helper_referenced_ordersets == initial


# ---------------------------------------------------------------------------
# order_input_type / OrderInput[...] under PEP 563 deferred annotations
# ---------------------------------------------------------------------------

_PEP563_ORDER_PROGRAM = """
from __future__ import annotations

import strawberry
from apps.library.models import Branch

from django_strawberry_framework import DjangoType
from django_strawberry_framework.orders import OrderInput, OrderSet, order_input_type


class Pep563BranchOrder(OrderSet):
    class Meta:
        model = Branch
        fields = ["name"]


class Pep563BranchType(DjangoType):
    class Meta:
        model = Branch
        fields = ("id", "name")
        orderset_class = Pep563BranchOrder


@strawberry.type
class Query:
    @strawberry.field
    def by_call(self, order_by: list[order_input_type(Pep563BranchOrder)]) -> list[Pep563BranchType]:
        return []

    @strawberry.field
    def by_optional_call(
        self,
        order_by: list[order_input_type(Pep563BranchOrder)] | None = None,
    ) -> list[Pep563BranchType]:
        return []

    @strawberry.field
    def by_subscript(
        self,
        order_by: list[OrderInput[Pep563BranchOrder]] | None = None,
    ) -> list[Pep563BranchType]:
        return []
"""


def test_order_input_helpers_resolve_under_pep563_deferred_annotations() -> None:
    """Every helper spelling in a ``from __future__ import annotations`` module builds its input.

    Strawberry evaluates the annotation STRING in the consumer module's globals, where the
    generated ``Pep563BranchOrderInputType`` is not a name; the helper's return must resolve
    against the inputs module, not the consumer's globals.
    """
    with consumer_module("tests_orders_pep563_consumer", _PEP563_ORDER_PROGRAM) as namespace:
        finalize_django_types()
        sdl = str(strawberry.Schema(query=consumer_query(namespace)))
    assert "byCall(orderBy: [Pep563BranchOrderInputType!]!): [Pep563BranchType!]!" in sdl
    assert "byOptionalCall(orderBy: [Pep563BranchOrderInputType!] = null)" in sdl
    assert "bySubscript(orderBy: [Pep563BranchOrderInputType!] = null)" in sdl
    assert _helper_referenced_ordersets == {namespace["Pep563BranchOrder"]}
    assert sdl.count("input Pep563BranchOrderInputType {") == 1


def test_order_input_type_needs_its_orderset_in_module_globals_under_pep563() -> None:
    """A ``TYPE_CHECKING``-only OrderSet import is the one name the build cannot resolve.

    The deferred annotation is the helper CALL, evaluated in the consumer's globals at schema
    build, so the OrderSet the call names must be a runtime global there. The generated input
    name never needs to be: the field declared first, over a runtime OrderSet, resolves, and
    the build fails only at the field whose OrderSet is a type-checking import.
    """
    program = """
from __future__ import annotations

from typing import TYPE_CHECKING

import strawberry
from apps.library.models import Branch

from django_strawberry_framework import DjangoType
from django_strawberry_framework.orders import OrderSet, order_input_type

if TYPE_CHECKING:
    from apps.library.orders import ShelfOrder


class Pep563GuardOrder(OrderSet):
    class Meta:
        model = Branch
        fields = ["name"]


class Pep563GuardType(DjangoType):
    class Meta:
        model = Branch
        fields = ("id", "name")
        orderset_class = Pep563GuardOrder


@strawberry.type
class Query:
    @strawberry.field
    def branches(self, order_by: list[order_input_type(Pep563GuardOrder)] | None = None) -> list[str]:
        return []

    @strawberry.field
    def shelves(self, order_by: list[order_input_type(ShelfOrder)] | None = None) -> list[str]:
        return []
"""
    with consumer_module("tests_orders_pep563_type_checking", program) as namespace:
        finalize_django_types()
        with pytest.raises(
            TypeError,
            match=r"^Query fields cannot be resolved\. name 'ShelfOrder' is not defined$",
        ):
            strawberry.Schema(query=consumer_query(namespace))
    assert _helper_referenced_ordersets == {namespace["Pep563GuardOrder"]}


def test_order_input_type_resolves_each_repeated_pep563_evaluation() -> None:
    """Two resolvers re-evaluating one helper call share one input and one ledger entry."""
    program = """
from __future__ import annotations

import strawberry
from apps.library.models import Branch

from django_strawberry_framework import DjangoType
from django_strawberry_framework.orders import OrderSet, order_input_type


class Pep563RepeatOrder(OrderSet):
    class Meta:
        model = Branch
        fields = ["name"]


class Pep563RepeatType(DjangoType):
    class Meta:
        model = Branch
        fields = ("id", "name")
        orderset_class = Pep563RepeatOrder


@strawberry.type
class Query:
    @strawberry.field
    def first(self, order_by: list[order_input_type(Pep563RepeatOrder)] | None = None) -> list[str]:
        return []

    @strawberry.field
    def second(self, order_by: list[order_input_type(Pep563RepeatOrder)] | None = None) -> list[str]:
        return []
"""
    with consumer_module("tests_orders_pep563_repeat", program) as namespace:
        finalize_django_types()
        sdl = str(strawberry.Schema(query=consumer_query(namespace)))
    assert "first(orderBy: [Pep563RepeatOrderInputType!] = null): [String!]!" in sdl
    assert "second(orderBy: [Pep563RepeatOrderInputType!] = null): [String!]!" in sdl
    assert sdl.count("input Pep563RepeatOrderInputType {") == 1
    assert _helper_referenced_ordersets == {namespace["Pep563RepeatOrder"]}


# ---------------------------------------------------------------------------
# registry.clear() integration
# ---------------------------------------------------------------------------


def test_registry_clear_invokes_clear_order_input_namespace() -> None:
    """``registry.clear()`` co-clears the order-input namespace ledgers."""

    class _LedgerStub:
        pass

    class _LedgerOrder(OrderSet):
        pass

    materialize_input_class("LedgerStubOrderInputType", _LedgerStub)
    OrderArgumentsFactory.input_object_types["LedgerStubOrderInputType"] = _LedgerStub
    OrderArgumentsFactory._type_orderset_registry["LedgerStubOrderInputType"] = _LedgerOrder
    _field_specs[_LedgerOrder, "title"] = GeneratedInputFieldSpec("title", "title", "title")

    registry.clear()

    # Ledgers cleared.
    assert _materialized_names == {}
    assert _field_specs == {}
    assert OrderArgumentsFactory.input_object_types == {}
    assert OrderArgumentsFactory._type_orderset_registry == {}

    # Module global is left parked (parking is load-bearing per spec-028 Decision 9).
    module = sys.modules[INPUTS_MODULE_PATH]
    assert hasattr(module, "LedgerStubOrderInputType")
    delattr(module, "LedgerStubOrderInputType")


def test_registry_clear_clears_helper_referenced_ordersets() -> None:
    """``registry.clear()`` empties ``_helper_referenced_ordersets`` (separate block)."""

    class HelperLedgerOrder(OrderSet):
        pass

    order_input_type(HelperLedgerOrder)
    assert HelperLedgerOrder in _helper_referenced_ordersets

    registry.clear()

    assert _helper_referenced_ordersets == set()


def test_registry_clear_works_without_orders_imported() -> None:
    """``registry.clear()`` must not raise when orders package was never imported."""
    run_in_fresh_process(
        "import django_strawberry_framework.registry as r; "
        "assert 'django_strawberry_framework.orders' not in sys.modules; "
        "r.registry.clear()",
    )


# ---------------------------------------------------------------------------
# inputs.py edge-case branches
# ---------------------------------------------------------------------------


def test_build_strawberry_input_class_threads_description_through_strawberry_field() -> None:
    """The generated Strawberry input field retains its description."""
    cls = build_strawberry_input_class(
        "DescribedOrderInputType",
        [("foo", Ordering | None, {"description": "the foo direction"})],
    )
    fields = {f.python_name: f for f in cls.__strawberry_definition__.fields}
    assert fields["foo"].description == "the foo direction"


_NON_WALKABLE_ORDER_INPUTS: dict[str, tuple[Callable[[], object], str]] = {
    "object": (object, "object"),
    "str": (lambda: "title", "str"),
    "int": (lambda: 7, "int"),
    "tuple of criteria": (lambda: ({"title": Ordering.DESC},), "tuple"),
    "mappingproxy": (lambda: MappingProxyType({"title": Ordering.DESC}), "mappingproxy"),
    "generator": (lambda: (row for row in [{"title": Ordering.DESC}]), "generator"),
    "branch direction": (lambda: {"shelf": Ordering.DESC}, "Ordering"),
    "branch tuple": (lambda: {"shelf": ({"code": Ordering.DESC},)}, "tuple"),
}


@pytest.mark.parametrize("shape", list(_NON_WALKABLE_ORDER_INPUTS))
def test_normalize_input_value_refuses_an_input_that_is_no_list_dict_or_dataclass(
    shape: str,
) -> None:
    """A value that is no list, dict or dataclass instance is refused, top-level or in a branch.

    It would order nothing, as a non-walkable element of the top-level list would.
    """
    clear_order_input_namespace()

    class ChildOrder(OrderSet):
        class Meta:
            model = Shelf
            fields = ["code"]

    class ParentOrder(OrderSet):
        shelf = RelatedOrder(ChildOrder, field_name="shelf")

        class Meta:
            model = Book
            fields = ["title"]

    build, kind = _NON_WALKABLE_ORDER_INPUTS[shape]
    with pytest.raises(ConfigurationError) as refused:
        normalize_input_value(ParentOrder, build())
    assert str(refused.value) == (
        f"Order input must be a dict or dataclass value, or a list of them; received {kind}."
    )


@dataclasses.dataclass
class _StubInputWithExtraAttr:
    title: Ordering | None = None
    unmapped_extra_attr: Ordering | None = None


def test_normalize_input_value_refuses_a_dataclass_attribute_no_order_field_declares() -> None:
    """A dataclass input's attribute that names no order input field is refused, not dropped.

    Rung 5, not live: a request's JSON criteria decode to a ``dict``, and only Python builds
    a dataclass carrying an attribute the generated input never declares. The ``dict`` keys,
    including a declared path member's GraphQL name and Django path, are refused over HTTP in
    ``examples/fakeshop/test_query/test_order_apply_arguments_api.py``
    (``test_assembled_json_criteria_that_order_nothing_are_refused``).
    """
    clear_order_input_namespace()

    class _OrderWithSpecificFields(OrderSet):
        class Meta:
            model = Book
            fields = ["title"]

    with pytest.raises(ConfigurationError) as refused:
        normalize_input_value(
            _OrderWithSpecificFields,
            _StubInputWithExtraAttr(unmapped_extra_attr=Ordering.ASC),
        )
    assert str(refused.value) == (
        f"OrderSet {_OrderWithSpecificFields.__qualname__}: 'unmapped_extra_attr' is not an "
        "order input field; it would apply nothing."
    )


def test_normalize_input_value_builds_field_specs_for_model_free_orderset() -> None:
    """Model-free OrderSet direct callers must lazily build specs and normalize."""
    clear_order_input_namespace()

    class ModelFreeOrder(OrderSet):
        class Meta:
            fields = ["title", "shelf__code"]

    data = {"title": Ordering.ASC, "shelf_code": Ordering.DESC}
    normalized = normalize_input_value(ModelFreeOrder, data)
    assert ("title", Ordering.ASC) in normalized
    assert ("shelf__code", Ordering.DESC) in normalized


def test_normalize_input_value_ignores_unset_sentinel_in_mappings_and_lists() -> None:
    """strawberry.UNSET values in dicts, lists, and nested structures are inactive."""
    clear_order_input_namespace()

    class ChildOrder(OrderSet):
        class Meta:
            model = Shelf
            fields = ["code"]

    class ParentOrder(OrderSet):
        shelf = RelatedOrder(ChildOrder, field_name="shelf")

        class Meta:
            model = Book
            fields = ["title", "subtitle"]

    assert normalize_input_value(ParentOrder, UNSET) == []
    assert normalize_input_value(ParentOrder, [UNSET]) == []
    assert normalize_input_value(ParentOrder, [None, UNSET, None]) == []
    assert normalize_input_value(ParentOrder, {"title": UNSET, "subtitle": Ordering.ASC}) == [
        ("subtitle", Ordering.ASC),
    ]
    assert normalize_input_value(ParentOrder, {"shelf": {"code": UNSET}}) == []
    assert normalize_input_value(ParentOrder, {"shelf": {"code": Ordering.ASC}}) == [
        ("shelf__code", Ordering.ASC),
    ]


def test_normalize_input_value_rejects_invalid_direction_type() -> None:
    """Invalid non-Ordering direction values raise ConfigurationError."""
    clear_order_input_namespace()

    class BookOrder(OrderSet):
        class Meta:
            model = Book
            fields = ["title"]

    with pytest.raises(ConfigurationError, match="received invalid order direction 'ASC'"):
        normalize_input_value(BookOrder, {"title": "ASC"})

    with pytest.raises(ConfigurationError, match="received invalid order direction 123"):
        normalize_input_value(BookOrder, {"title": 123})


@pytest.mark.usefixtures("_namespace_cleanup")
def test_normalize_input_value_skips_related_branch_when_child_orderset_is_none() -> None:
    """A related branch with no target contributes no prefixed term."""

    class _TargetNoneChildOrder(OrderSet):
        class Meta:
            model = Book
            fields = ["title"]

    class _ParentNoneChildOrder(OrderSet):
        shelf = RelatedOrder(_TargetNoneChildOrder, field_name="shelf")

        class Meta:
            model = Book
            fields = ["title"]

    # Populate ``_field_specs`` for both ordersets.
    _ = OrderArgumentsFactory(_ParentNoneChildOrder).arguments

    # Force the related order's target to ``None`` so the
    # ``child_orderset is None`` guard fires.
    _ParentNoneChildOrder.related_orders["shelf"]._orderset = None

    @dataclasses.dataclass
    class _ChildStub:
        title: Ordering | None = None

    @dataclasses.dataclass
    class _ParentStub:
        title: Ordering | None = None
        shelf: object = None

    parent = _ParentStub(shelf=_ChildStub(title=Ordering.ASC))
    result = normalize_input_value(_ParentNoneChildOrder, parent)
    assert all(not path.startswith("shelf") for path, _ in result)


def test_clear_order_input_namespace_tolerates_unimportable_submodules() -> None:
    """Clearing succeeds when both optional submodules are unavailable.

    ``clear_order_input_namespace`` is a thin wrapper over
    ``utils/inputs.py::make_set_input_namespace``'s clear, which resolves
    the arguments factory and the set root through two independent
    ``utils/imports.py::import_attr_if_importable`` calls. Setting
    ``sys.modules[name] = None`` makes each lookup return ``None``, so
    the ``if factory_cls is not None:`` and ``if set_root is not None:``
    blocks are both skipped while the reachable ledger reset still runs.
    Mirror of
    ``tests/filters/test_inputs.py::test_clear_filter_input_namespace_tolerates_unimportable_submodules``.
    """
    factories_name = "django_strawberry_framework.orders.factories"
    sets_name = "django_strawberry_framework.orders.sets"
    # A ``None`` entry makes the ``import_attr_if_importable`` lookup return ``None``,
    # so both ``is not None`` blocks are skipped.
    with blocked_modules(factories_name, sets_name):
        # Must not raise even though neither submodule can be imported.
        clear_order_input_namespace()


def test_get_concrete_field_names_for_order_direct() -> None:
    """_get_concrete_field_names_for_order extracts the orderable fields and rejects non-models."""
    names = _get_concrete_field_names_for_order(Book)
    assert "id" in names
    assert "title" in names
    assert "shelf" in names  # ForeignKey has column shelf_id on Book table

    with pytest.raises(ConfigurationError) as excinfo:
        _get_concrete_field_names_for_order("InvalidModel")
    assert str(excinfo.value) == (
        "Expected a Django Model class with '_meta.fields'; got str ('InvalidModel')."
    )

    with pytest.raises(ConfigurationError, match="Expected a Django Model class"):
        _get_concrete_field_names_for_order(None)


def test_get_concrete_field_names_for_order_rejects_the_model_root() -> None:
    """The abstract Django root is a model class carrying no ``_meta`` to sweep.

    Refused with the same typed wording as every other non-sweepable model
    shape, instead of an ``AttributeError`` reading the missing ``_meta``.
    An abstract subclass does carry ``_meta`` and still sweeps.
    """
    with pytest.raises(ConfigurationError) as excinfo:
        _get_concrete_field_names_for_order(Model)
    assert str(excinfo.value).startswith(
        "Expected a Django Model class with '_meta.fields'; got Model (",
    )
    assert str(excinfo.value).endswith(").")

    assert _get_concrete_field_names_for_order(TimeStampedModel) == [
        "created_date",
        "updated_date",
    ]


def test_orderset_all_sweep_over_the_model_root_refuses_typed() -> None:
    """``Meta.model = Model`` with ``"__all__"`` refuses at expansion, naming the guard."""

    class RootSweepH59Order(OrderSet):
        class Meta:
            model = Model
            fields = "__all__"

    with pytest.raises(ConfigurationError, match="Expected a Django Model class"):
        RootSweepH59Order.get_fields()


@pytest.mark.parametrize("name", ["genres", "archive_genres", "loans"])
def test_get_concrete_field_names_for_order_excludes_many_valued_relations(name: str) -> None:
    """A forward M2M and a reverse FK publish no ``"__all__"`` order leaf on every supported Django.

    ``Options.fields`` holds no many-to-many field and no reverse relation, so neither
    ``genres`` / ``archive_genres`` nor a reverse FK accessor reaches the walk.
    """
    assert name not in _get_concrete_field_names_for_order(Book)


def test_normalize_input_value_handles_3_tier_deep_related_order_chain() -> None:
    """Normalize walks deeply nested (3 tiers) RelatedOrder hierarchies."""

    class Tier3Order(OrderSet):
        class Meta:
            fields = ["room"]

    class Tier2Order(OrderSet):
        tier3 = RelatedOrder(Tier3Order, field_name="tier3")

        class Meta:
            model = Shelf
            fields = ["code"]

    class Tier1Order(OrderSet):
        tier2 = RelatedOrder(Tier2Order, field_name="shelf")

        class Meta:
            model = Book
            fields = ["title"]

    factory = OrderArgumentsFactory(Tier1Order)
    Tier1Input = _keyword_constructor(factory.arguments)
    Tier2Input = _keyword_constructor(
        OrderArgumentsFactory.input_object_types["Tier2OrderInputType"],
    )
    Tier3Input = _keyword_constructor(
        OrderArgumentsFactory.input_object_types["Tier3OrderInputType"],
    )

    val = Tier1Input(
        title=Ordering.ASC,
        tier2=Tier2Input(
            code=Ordering.DESC,
            tier3=Tier3Input(room=Ordering.ASC_NULLS_LAST),
        ),
    )

    flat = normalize_input_value(Tier1Order, [val])
    assert flat == [
        ("title", Ordering.ASC),
        ("shelf__code", Ordering.DESC),
        ("shelf__tier3__room", Ordering.ASC_NULLS_LAST),
    ]


# ---------------------------------------------------------------------------
# Member names a schema's converter publishes alike (refused at DjangoSchema build)
# ---------------------------------------------------------------------------


def _list_query(field: str, node_type: type[DjangoType]) -> type:
    """A ``Query`` publishing ``field`` as a ``DjangoListField`` of ``node_type``.

    Annotated at runtime: this module's postponed annotations would name a function-local
    type the schema cannot resolve.
    """
    namespace = {"__annotations__": {field: list[node_type]}, field: DjangoListField(node_type)}
    return strawberry.type(type("Query", (), namespace))


def _related_order_pair_schema() -> DjangoSchema:
    """A schema ordering branches by two ``RelatedOrder`` members, ``foo_bar`` / ``fooBar``.

    ``foo_bar`` orders through ``shelves``, ``fooBar`` through ``alt_shelves``; the
    default converter names both ``fooBar``.
    """

    class PairShelfOrder(OrderSet):
        class Meta:
            model = Shelf
            fields = ["code"]

    pair_branch_order = type(
        "PairBranchOrder",
        (OrderSet,),
        {
            "__module__": __name__,
            "foo_bar": RelatedOrder(PairShelfOrder, field_name="shelves"),
            "fooBar": RelatedOrder(PairShelfOrder, field_name="alt_shelves"),
            "Meta": type("Meta", (), {"model": Branch, "fields": ["name"]}),
        },
    )

    class PairBranchType(DjangoType):
        class Meta:
            model = Branch
            fields = ("id", "name")
            orderset_class = pair_branch_order
            name = "PairBranchType"

    finalize_django_types()
    return DjangoSchema(query=_list_query("branches", PairBranchType), config=strawberry_config())


def test_related_order_members_the_default_converter_names_alike_refuse_the_schema() -> None:
    """``RelatedOrder`` members ``foo_bar`` and ``fooBar`` both publish ``fooBar`` by default.

    Generated order fields carry no ``name=``, so the schema's ``NameConverter`` names
    each and ``DjangoSchema(...)`` refuses the pair, naming the order input type, the set
    and both members. The refusal is raised while the schema is built, before any view
    can serve a request, so no request expresses it; the same pair publishing and
    ordering apart under ``auto_camel_case=False`` is
    ``examples/fakeshop/test_query/test_library_api.py::test_related_order_members_publish_and_order_apart_without_auto_camel_case_over_http``.
    """
    with pytest.raises(ConfigurationError) as exc:
        _ = _related_order_pair_schema()

    assert str(exc.value) == (
        "PairBranchOrderInputType: fields 'foo_bar' and 'fooBar' both publish the GraphQL "
        "field name 'fooBar' under this schema's name converter, so one would silently "
        "replace the other. OrderSet 'PairBranchOrder' "
        "generates them from members 'foo_bar' and 'fooBar'. Rename or remove one of the "
        "declarations (disable an inherited one with `<name> = None`)."
    )


def _declared_beside_listed_order_schema(exclude: list[str] | None) -> DjangoSchema:
    """A schema whose branch order set declares ``shelvesCode`` and lists ``shelves__code``."""
    registry.clear()

    class ListedShelfOrder(OrderSet):
        class Meta:
            model = Shelf
            fields = ["code"]

    meta_attrs: dict[str, object] = {"model": Branch, "fields": ["name", "shelves__code"]}
    if exclude is not None:
        meta_attrs["exclude"] = exclude
    listed_branch_order = type(
        "ListedBranchOrder",
        (OrderSet,),
        {
            "shelvesCode": RelatedOrder(ListedShelfOrder, field_name="alt_shelves"),
            "Meta": type("Meta", (), meta_attrs),
        },
    )

    class ListedBranchType(DjangoType):
        class Meta:
            model = Branch
            fields = ("id", "name")
            orderset_class = listed_branch_order
            name = "ListedBranchType"

    finalize_django_types()
    return DjangoSchema(
        query=_list_query("branches", ListedBranchType),
        config=strawberry_config(),
    )


def test_a_declared_member_beside_a_listed_one_names_each_members_own_lever() -> None:
    """A declared ``RelatedOrder`` and a ``Meta.fields`` path the converter names alike.

    ``Meta.exclude`` refuses a declared name, so the remedy names a declaration's
    rename or removal and the listed path's ``Meta.fields`` / ``Meta.exclude``; the
    listed lever builds the schema. Each refusal is raised by the set's class creation
    or by ``DjangoSchema(...)``, before any view can serve a request, so no request
    expresses it; a declared ``RelatedOrder`` ordering over HTTP is
    ``examples/fakeshop/test_query/test_library_api.py::test_related_order_members_publish_and_order_apart_without_auto_camel_case_over_http``.
    """
    with pytest.raises(ConfigurationError) as exc:
        _ = _declared_beside_listed_order_schema(None)

    assert str(exc.value).endswith(
        "generates them from members 'shelves__code' and 'shelvesCode'. Drop "
        "'shelves__code' via Meta.fields / Meta.exclude, or rename or remove the "
        "declaration 'shelvesCode' (disable an inherited one with `shelvesCode = None`).",
    )
    with pytest.raises(ConfigurationError, match=r"Meta\.exclude names declared RelatedOrder"):
        _ = _declared_beside_listed_order_schema(["shelvesCode"])
    schema = _declared_beside_listed_order_schema(["shelves__code"])
    assert "shelvesCode" in str(schema)


def _overriding_order_schema(
    fields: object,
    *,
    declare: bool,
    exclude: list[str] | None = None,
) -> DjangoSchema:
    """An edition order set whose ``publisher_2`` declaration overrides its listed column leaf.

    ``publisher2`` orders through ``publisher``; the default converter names it like
    ``publisher_2``.
    """
    registry.clear()

    class OverridePublisherOrder(OrderSet):
        class Meta:
            model = Publisher
            fields = ["name"]

    meta_attrs: dict[str, object] = {"model": Edition, "fields": fields}
    if exclude is not None:
        meta_attrs["exclude"] = exclude
    attrs: dict[str, object] = {
        "publisher2": RelatedOrder(OverridePublisherOrder, field_name="publisher"),
        "Meta": type("Meta", (), meta_attrs),
    }
    if declare:
        attrs["publisher_2"] = RelatedOrder(OverridePublisherOrder, field_name="publisher_2")
    edition_order = type("OverrideEditionOrder", (OrderSet,), attrs)

    class OverrideEditionType(DjangoType):
        class Meta:
            model = Edition
            fields = ("isbn_13",)
            orderset_class = edition_order
            name = "OverrideEditionType"

    finalize_django_types()
    return DjangoSchema(
        query=_list_query("editions", OverrideEditionType),
        config=strawberry_config(),
    )


@pytest.mark.parametrize("fields", ["__all__", ["isbn_13", "publisher_2"]])
def test_a_declaration_overriding_a_listed_member_names_both_changes(fields: object) -> None:
    """A ``RelatedOrder`` named like a ``Meta.fields`` entry overrides that entry's leaf.

    Removing the declaration alone leaves the listed leaf under the same name, so the
    remedy for that member names the declaration's change and the ``Meta.fields`` /
    ``Meta.exclude`` drop together; making both builds the schema. The refusal is raised
    by ``DjangoSchema(...)``, before any view can serve a request, so no request expresses
    it; a declared ``RelatedOrder`` ordering over HTTP is
    ``examples/fakeshop/test_query/test_library_api.py::test_related_order_members_publish_and_order_apart_without_auto_camel_case_over_http``.
    """
    with pytest.raises(ConfigurationError) as exc:
        _ = _overriding_order_schema(fields, declare=True)

    assert str(exc.value).endswith(
        "generates them from members 'publisher_2' and 'publisher2'. (Rename or remove the "
        "declaration 'publisher_2' (disable an inherited one with `publisher_2 = None`)) and "
        "(drop 'publisher_2' via Meta.fields / Meta.exclude), or rename or remove the "
        "declaration 'publisher2' (disable an inherited one with `publisher2 = None`).",
    )
    with pytest.raises(ConfigurationError, match="generates them from members 'publisher_2'"):
        _ = _overriding_order_schema(fields, declare=False)
    schema = _overriding_order_schema(fields, declare=False, exclude=["publisher_2"])
    assert "publisher2: OverridePublisherOrderInputType" in str(schema)


def _override_leaf_branch_order(*, declare: bool, override_adds: bool) -> type[OrderSet]:
    """A branch order set whose ``get_fields()`` override adds the ``shelves__code`` leaf."""

    class OverrideLeafShelfOrder(OrderSet):
        class Meta:
            model = Shelf
            fields = ["code"]

    class OverrideLeafBaseOrder(OrderSet):
        class Meta:
            model = Branch
            fields = ["name"]

        @classmethod
        @override
        def get_fields(cls) -> OrderedDict[str, RelatedOrder | None]:
            fields = OrderedDict(super().get_fields())
            if override_adds:
                fields["shelves__code"] = None
            return fields

    attrs: dict[str, object] = {"__module__": __name__}
    if declare:
        attrs["shelvesCode"] = RelatedOrder(OverrideLeafShelfOrder, field_name="alt_shelves")
    return type("OverrideLeafBranchOrder", (OverrideLeafBaseOrder,), attrs)


def _branch_order_schema(order: type[OrderSet]) -> DjangoSchema:
    """The schema serving ``order`` on branches, finalized as a schema build finalizes it."""
    registry.clear()

    class OverrideBranchType(DjangoType):
        class Meta:
            model = Branch
            fields = ("id", "name")
            orderset_class = order
            name = "OverrideBranchType"

    finalize_django_types()
    return DjangoSchema(
        query=_list_query("branches", OverrideBranchType),
        config=strawberry_config(),
    )


def test_an_order_member_an_override_adds_names_the_override() -> None:
    """A leaf only a consumer ``get_fields()`` override publishes names that override.

    The member is in neither ``Meta.fields`` nor the declarations, so a ``Meta.fields`` /
    ``Meta.exclude`` remedy cannot remove it (``Meta.exclude`` refuses it as unknown); the
    remedy names what the override returns the member in, and not making the override add it
    builds the schema. The refusal is raised by ``DjangoSchema(...)``, before any view can
    serve a request, so no request expresses it.
    """
    order = _override_leaf_branch_order(declare=True, override_adds=True)

    with pytest.raises(ConfigurationError) as exc:
        _ = _branch_order_schema(order)

    assert str(exc.value).endswith(
        "generates them from members 'shelvesCode' and 'shelves__code'. Rename or remove the "
        "declaration 'shelvesCode' (disable an inherited one with `shelvesCode = None`), or "
        f"rename or remove 'shelves__code' in what {order.__qualname__}.get_fields() returns.",
    )
    schema = _branch_order_schema(_override_leaf_branch_order(declare=True, override_adds=False))
    assert "shelvesCode: OverrideLeafShelfOrderInputType" in str(schema)
    schema = _branch_order_schema(_override_leaf_branch_order(declare=False, override_adds=True))
    assert "shelvesCode: Ordering" in str(schema)


def test_an_order_override_returning_super_unchanged_names_no_override() -> None:
    """An override that returns ``super().get_fields()`` publishes no member of its own.

    Its members keep their declaration / ``Meta.fields`` levers and no ``get_fields()``
    remedy is named for them. The refusal is raised by ``DjangoSchema(...)``, before any
    view can serve a request, so no request expresses it.
    """

    class ListedShelfOrder(OrderSet):
        class Meta:
            model = Shelf
            fields = ["code"]

    class SuperUnchangedBaseOrder(OrderSet):
        @classmethod
        @override
        def get_fields(cls) -> OrderedDict[str, RelatedOrder | None]:
            return super().get_fields()

    listed_order = type(
        "SuperUnchangedBranchOrder",
        (SuperUnchangedBaseOrder,),
        {
            "__module__": __name__,
            "shelvesCode": RelatedOrder(ListedShelfOrder, field_name="alt_shelves"),
            "Meta": type("Meta", (), {"model": Branch, "fields": ["name", "shelves__code"]}),
        },
    )

    with pytest.raises(ConfigurationError) as exc:
        _ = _branch_order_schema(listed_order)

    assert str(exc.value).endswith(
        "generates them from members 'shelves__code' and 'shelvesCode'. Drop "
        "'shelves__code' via Meta.fields / Meta.exclude, or rename or remove the "
        "declaration 'shelvesCode' (disable an inherited one with `shelvesCode = None`).",
    )
    assert ".get_fields() returns" not in str(exc.value)


def _replacing_branch_order(*, declare_replaced: bool, override_replaces: bool) -> type[OrderSet]:
    """A branch set whose override replaces its ``shelves_code`` declaration's branch object."""

    class ReplacingShelfOrder(OrderSet):
        class Meta:
            model = Shelf
            fields = ["code"]

    replacement = RelatedOrder(ReplacingShelfOrder, field_name="shelves")

    class ReplacingBaseOrder(OrderSet):
        class Meta:
            model = Branch
            fields = ["name"]

        @classmethod
        @override
        def get_fields(cls) -> OrderedDict[str, RelatedOrder | None]:
            fields = OrderedDict(super().get_fields())
            if override_replaces:
                fields["shelves_code"] = replacement
            return fields

    attrs: dict[str, object] = {
        "__module__": __name__,
        "shelvesCode": RelatedOrder(ReplacingShelfOrder, field_name="alt_shelves"),
    }
    if declare_replaced:
        attrs["shelves_code"] = RelatedOrder(ReplacingShelfOrder, field_name="shelves")
    return type("ReplacingBranchOrder", (ReplacingBaseOrder,), attrs)


def test_an_order_member_an_override_replaces_names_both_changes() -> None:
    """A branch an override replaces names the override and the declaration it stands over.

    Removing the declaration alone leaves the override publishing its replacement branch,
    and removing the replacement alone republishes the declaration, so the remedy names
    both changes; making both builds the schema. The refusal is raised by
    ``DjangoSchema(...)``, before any view can serve a request, so no request expresses it.
    """
    order = _replacing_branch_order(declare_replaced=True, override_replaces=True)

    with pytest.raises(ConfigurationError) as exc:
        _ = _branch_order_schema(order)

    message = str(exc.value)
    assert "generates them from members 'shelvesCode' and 'shelves_code'." in message
    assert (
        f"rename or remove 'shelves_code' in what {order.__qualname__}.get_fields() returns"
        in message
    )
    assert (
        "rename or remove the declaration 'shelves_code' "
        "(disable an inherited one with `shelves_code = None`)" in message
    )
    with pytest.raises(ConfigurationError, match="generates them from members 'shelvesCode'"):
        _ = _branch_order_schema(
            _replacing_branch_order(declare_replaced=True, override_replaces=False),
        )
    with pytest.raises(ConfigurationError, match="generates them from members 'shelvesCode'"):
        _ = _branch_order_schema(
            _replacing_branch_order(declare_replaced=False, override_replaces=True),
        )
    schema = _branch_order_schema(
        _replacing_branch_order(declare_replaced=False, override_replaces=False),
    )
    assert "shelvesCode: ReplacingShelfOrderInputType" in str(schema)


def test_an_order_override_over_refused_meta_names_the_override() -> None:
    """An override publishing over a ``Meta`` the expansion refuses still names itself.

    The override never calls ``super().get_fields()``, so its members have no listed source
    to name alongside it; the declaration it does not replace keeps its own lever. The
    refusal is raised by ``DjangoSchema(...)``, before any view can serve a request, so no
    request expresses it.
    """

    class RefusedMetaShelfOrder(OrderSet):
        class Meta:
            model = Shelf
            fields = ["code"]

    def get_fields(cls: type[OrderSet]) -> OrderedDict[str, RelatedOrder | None]:
        return OrderedDict(
            [
                ("name", None),
                ("shelvesCode", cls.related_orders["shelvesCode"]),
                ("shelves__code", None),
            ],
        )

    refused_meta_branch_order = type(
        "RefusedMetaBranchOrder",
        (OrderSet,),
        {
            "__module__": __name__,
            "get_fields": classmethod(get_fields),
            "shelvesCode": RelatedOrder(RefusedMetaShelfOrder, field_name="alt_shelves"),
            "Meta": type("Meta", (), {"model": Branch, "fields": ["no_such_path"]}),
        },
    )

    with pytest.raises(ConfigurationError) as exc:
        _ = _branch_order_schema(refused_meta_branch_order)

    message = str(exc.value)
    assert (
        f"rename or remove 'shelves__code' in what {refused_meta_branch_order.__qualname__}"
        ".get_fields() returns" in message
    )
    assert (
        "Rename or remove the declaration 'shelvesCode' "
        "(disable an inherited one with `shelvesCode = None`)" in message
    )


def _override_branch_book_order(*, replace_target: bool) -> type[OrderSet]:
    """A book order set whose ``get_fields()`` override publishes the shelf branch.

    With ``replace_target`` the branch stands over a declaration naming the old
    shelf set; without it the override adds the branch no declaration names.
    """

    class OverrideBranchOldShelfOrder(OrderSet):
        class Meta:
            model = Shelf
            fields = ["code"]

    class OverrideBranchNewShelfOrder(OrderSet):
        class Meta:
            model = Shelf
            fields = ["code"]

    class OverrideBranchBaseOrder(OrderSet):
        class Meta:
            model = Book
            fields = ["title"]

        @classmethod
        @override
        def get_fields(cls) -> OrderedDict[str, RelatedOrder | None]:
            fields = OrderedDict(super().get_fields())
            target = OverrideBranchNewShelfOrder if replace_target else OverrideBranchOldShelfOrder
            fields["shelf"] = RelatedOrder(target, field_name="shelf")
            return fields

    if not replace_target:
        return OverrideBranchBaseOrder
    return type(
        "OverrideBranchBookOrder",
        (OverrideBranchBaseOrder,),
        {
            "__module__": __name__,
            "shelf": RelatedOrder(OverrideBranchOldShelfOrder, field_name="shelf"),
        },
    )


def _override_branch_book_schema(order: type[OrderSet]) -> DjangoSchema:
    """The schema serving ``order`` on books, finalized as a schema build finalizes it."""
    registry.clear()

    class OverrideBranchBookType(DjangoType):
        class Meta:
            model = Book
            fields = ("id", "title")
            orderset_class = order
            name = "OverrideBranchBookType"

    finalize_django_types()
    return DjangoSchema(
        query=_list_query("books", OverrideBranchBookType),
        config=strawberry_config(),
    )


def test_an_order_override_added_branch_is_built_and_orders() -> None:
    """A branch only a ``get_fields()`` override publishes is built and orders.

    The branch's target is in no declaration map, so the BFS once never built
    its input and the schema build died with a raw ``TypeError`` naming the
    dangling lazy type; normalization likewise classified the branch as a
    leaf direction. The published entry is the set's own: its input is built,
    served, and orders by the nested path.
    """
    order = _override_branch_book_order(replace_target=False)
    schema = _override_branch_book_schema(order)
    assert "shelf: OverrideBranchOldShelfOrderInputType" in str(schema)

    book_input = _keyword_constructor(OrderArgumentsFactory(order).arguments)
    shelf_input = _keyword_constructor(
        OrderArgumentsFactory.input_object_types["OverrideBranchOldShelfOrderInputType"],
    )
    flat = normalize_input_value(order, book_input(shelf=shelf_input(code=Ordering.ASC)))
    assert flat == [("shelf__code", Ordering.ASC)]


def test_an_order_override_replaced_branch_target_is_served() -> None:
    """A branch whose target an override replaces serves the replacement's input.

    The declaration names the old shelf set, so the BFS once built only the
    old input while the emitted lazy annotation named the replacement's --
    again a dangling ``TypeError`` at schema build. The published entry wins:
    the schema serves the replacement branch.
    """
    order = _override_branch_book_order(replace_target=True)
    schema = _override_branch_book_schema(order)
    assert "shelf: OverrideBranchNewShelfOrderInputType" in str(schema)
    assert "shelf: OverrideBranchOldShelfOrderInputType" not in str(schema)


def test_an_order_override_replaced_branch_leaf_is_served_and_orders() -> None:
    """A branch an override replaces with a leaf is served leaf and orders.

    The declaration names a ``RelatedOrder`` branch, so normalization once
    classified the published leaf value (a ``None`` entry) as that branch and
    refused the ordering direction as a branch input. The published entry
    is the set's own: the schema serves the leaf direction and it orders.
    """

    class OverrideLeafShelfOrder(OrderSet):
        class Meta:
            model = Shelf
            fields = ["code"]

    class OverrideLeafBookOrder(OrderSet):
        shelf = RelatedOrder(OverrideLeafShelfOrder, field_name="shelf")

        class Meta:
            model = Book
            fields = ["title"]

        @classmethod
        @override
        def get_fields(cls) -> OrderedDict[str, RelatedOrder | None]:
            fields = OrderedDict(super().get_fields())
            fields["shelf"] = None
            return fields

    schema = _override_branch_book_schema(OverrideLeafBookOrder)
    assert "shelf: Ordering" in str(schema)

    book_input = _keyword_constructor(OrderArgumentsFactory(OverrideLeafBookOrder).arguments)
    flat = normalize_input_value(OverrideLeafBookOrder, book_input(shelf=Ordering.ASC))
    assert flat == [("shelf", Ordering.ASC)]

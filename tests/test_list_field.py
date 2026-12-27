"""Package-side DjangoListField tests for construction-time validation, helper mechanics and internals.

These cover the mechanics a live request cannot express.

Specs: ``docs/SPECS/spec-020-list_field-0_0_7.md`` for the field itself and
``docs/SPECS/spec-050-list_field_arguments-0_0_15.md`` for its ``offset`` / ``limit`` /
``orderBy`` argument surface.

Package tests; system-under-test is ``django_strawberry_framework``
(``AGENTS.md #"Package source in"``). Wire-reachable behavior lives in
``examples/fakeshop/test_query/test_list_field_api.py`` (sync HTTP) and
``examples/fakeshop/test_query/test_list_field_async_api.py`` (async HTTP),
under ``examples/fakeshop/test_query/README.md #"Live-first, both verdicts, and the must-not."``

What stays here, and why no live request can express it:

Construction-time ``ConfigurationError`` never reaches a schema: non-class /
non-DjangoType / unregistered / directives / ``max_rows`` /
``trusted_max_rows``.

Helper mechanics GraphQL ``Int`` coercion never supplies: exact-int rejection of
subclasses, pickle round trip of ``ListArgumentError``,
``_ListArguments`` immutability, the omitted-args policy-free path, signature
synthesis, and wire-name fallback without an executable schema. The consumer
argument matrix is the live sync suite.

Cleanup protocol: declined sync generator suspension, iterator ``aclose`` counts,
Future cancellation (the JSON error cannot show ``Future.cancelled()``). Live async
HTTP covers exotic resolver classification, safe completion, and ``aclose`` on a
rejected window.

Live HTTP pins the offset-guard verdicts, including a grouped source, an ``OrderSet``
override returning a ``QuerySet`` subclass, and list-degrading Managers.

The pre-fetch ``check_deadline`` call site, and whether the async offset guard takes a
worker. Root list-field SQL is
``examples/fakeshop/test_query/test_library_api.py::
test_library_branches_via_djangolistfield_optimized_nested_selection``.
"""

import asyncio
import dataclasses
import gc
import inspect
import warnings
from collections.abc import Callable, Generator
from types import GenericAlias, SimpleNamespace
from typing import NoReturn, TypeVar

import pytest
import strawberry
from apps.library.models import Branch
from apps.products import services
from apps.products.models import Category, Item
from asgiref.sync import sync_to_async
from django.db import models
from django.db.models import QuerySet
from django.db.models.functions import Lower
from django.test import RequestFactory
from graphql import (
    GraphQLError,
)
from strawberry.schema_directive import Location as _DirectiveLocation
from strawberry.schema_directive import schema_directive as _schema_directive
from strawberry.types import Info
from strawberry.types.arguments import StrawberryArgument
from strawberry.types.field import StrawberryField
from typing_extensions import Self, override

import django_strawberry_framework.resource_policy as rp
from django_strawberry_framework import (
    DjangoConnectionField,
    DjangoListField,
    DjangoNodeField,
    DjangoNodesField,
    DjangoSchema,
    DjangoType,
    ErrorPolicy,
    ListArgumentError,
    finalize_django_types,
)
from django_strawberry_framework.exceptions import (
    ConfigurationError,
    DjangoStrawberryFrameworkError,
)
from django_strawberry_framework.list_field import (
    _build_non_queryset_rejection_error,
    _check_nonzero_offset_guard,
    _execute_queryset_pipeline_sync,
    _handle_non_queryset_rejections_async,
    _ListArguments,
    _normalize_list_arguments,
    _validate_djangotype_target,
)
from django_strawberry_framework.orders import (
    OrderSet,
    _helper_referenced_ordersets,
    order_input_type,
)
from django_strawberry_framework.registry import registry
from django_strawberry_framework.resource_policy import (
    ResourcePolicy,
    _windowed_rows,
)
from django_strawberry_framework.types.definition import DjangoTypeDefinition
from django_strawberry_framework.utils._narrowing import read_attr, require_instance
from django_strawberry_framework.utils._queryset_private import (
    set_queryset_hints,
)
from django_strawberry_framework.utils.input_values import UNSET
from django_strawberry_framework.utils.querysets import (
    SyncMisuseError,
    _snapshot_routing_intent,
    _validate_post_orderset_result,
    require_orderset_class,
)
from tests._idioms import (
    ClaimsClassBase,
    ClassReadRaisesBase,
    json_at,
    json_list,
    pickle_roundtrip,
)
from tests._info import make_info

_M = TypeVar("_M", bound=models.Model)


def _as_strawberry_info(stand_in: object) -> Info[object, object]:
    """Hand a list-field helper an info shape no execution builds.

    Every caller passes a direct-call stub (no ``schema`` / no ``_raw_info``), a hostile or
    hand-built argument-metadata reader, or a spy on the name converter: the shape itself
    is the input under test, so ``tests/_info.py::make_info`` cannot stand in for it.
    """
    # basedpyright: a deliberately partial or hostile info shape is the input under test; the
    # list-field helpers type info as a concrete Strawberry Info
    return stand_in  # pyright: ignore[reportReturnType]


pytestmark = pytest.mark.usefixtures("isolate_global_registry")


# =============================================================================
# Validation tests (Decision 5).
# =============================================================================
#
# The constructor raises ``ConfigurationError`` with the documented message shape.


@pytest.mark.parametrize(
    "non_class",
    [
        "BranchType",
        42,
        DjangoType(),
        None,
    ],
)
def test_djangolistfield_rejects_non_class_argument(non_class: object) -> None:
    """Non-class arguments trip the first guard.

    Pins spec-020-list_field-0_0_7.md #"DjangoListField requires a DjangoType class; got <repr>".
    """
    with pytest.raises(
        ConfigurationError,
        match=r"DjangoListField requires a DjangoType class; got",
    ):
        # basedpyright: the non-class value is the hostile input under test; DjangoListField types
        # the parameter as type[object]
        DjangoListField(non_class)  # pyright: ignore[reportArgumentType]


def test_djangolistfield_rejects_non_djangotype_class() -> None:
    """A plain class that doesn't subclass ``DjangoType`` is rejected.

    Pins spec-020-list_field-0_0_7.md #"requires a DjangoType subclass; got <name>".
    """

    class NotADjangoType:
        pass

    with pytest.raises(
        ConfigurationError,
        match=r"DjangoListField requires a DjangoType subclass; got NotADjangoType",
    ):
        DjangoListField(NotADjangoType)


def test_djangolistfield_rejects_djangotype_without_definition() -> None:
    """An abstract ``DjangoType`` base without ``Meta`` is rejected.

    spec-020 Decision 5, spec-020-list_field-0_0_7.md #"is not a registered DjangoType. This".
    Per
    ``django_strawberry_framework/types/base.py::DjangoType.__init_subclass__ #"if meta is None:"``,
    the absence of a ``Meta`` makes
    ``__init_subclass__`` return early WITHOUT setting
    ``__django_strawberry_definition__`` (assigned by the
    ``cls.__django_strawberry_definition__ = definition`` line of the same method), so the
    registry holds no definition for it and the target is rejected as not
    registered.
    """

    class AbstractBase(DjangoType):
        pass

    with pytest.raises(
        ConfigurationError,
        match=r"DjangoListField target AbstractBase is not a registered DjangoType",
    ):
        DjangoListField(AbstractBase)


def test_djangolistfield_rejects_non_callable_resolver() -> None:
    """A non-callable ``resolver=`` is rejected after target-type guards pass.

    Pins spec-020-list_field-0_0_7.md #"DjangoListField resolver must be callable".
    """

    class _T(DjangoType):
        class Meta:
            model = Category

    with pytest.raises(
        ConfigurationError,
        match=r"DjangoListField resolver must be callable\.",
    ):
        # basedpyright: the non-callable resolver is the hostile input under test; DjangoListField
        # types the parameter as a callable
        DjangoListField(_T, resolver="not callable")  # pyright: ignore[reportArgumentType]


# ---------------------------------------------------------------------------
# The ``directives=`` forward: every field factory shares
# ``utils/directives.py::validated_field_directives``.
# ---------------------------------------------------------------------------


@_schema_directive(locations=[_DirectiveLocation.FIELD_DEFINITION], name="probeTag")
class _ProbeTag:
    """A REAL directive instance for the pass-through positive control."""

    marker: str = "probe"


class _RaisingClassTarget(ClassReadRaisesBase):
    """A non-class target whose ``__class__`` read raises (so a bare ``isinstance`` raises)."""

    @override
    def __repr__(self) -> str:
        return "<hostile target>"


class _ClaimsTypeTarget(ClaimsClassBase):
    """A non-class target whose ``__class__`` claims ``type`` (so ``isinstance(x, type)`` is True)."""

    claimed = type

    @override
    def __repr__(self) -> str:
        return "<forged target>"


@pytest.mark.parametrize(
    ("target", "tail"),
    [
        pytest.param(
            _RaisingClassTarget(RuntimeError),
            "<hostile target>",
            id="class-read-raises",
        ),
        pytest.param(
            _RaisingClassTarget(TypeError),
            "<hostile target>",
            id="class-read-raises-typeerror",
        ),
        pytest.param(
            _RaisingClassTarget(KeyboardInterrupt),
            "<hostile target>",
            id="class-read-raises-keyboardinterrupt",
        ),
        pytest.param(_ClaimsTypeTarget(), "<forged target>", id="class-read-claims-type"),
    ],
)
def test_djangolistfield_rejects_a_target_whose_class_cannot_be_trusted(
    target: object,
    tail: str,
) -> None:
    """The class test asks the value's real type, so its ``__class__`` cannot decide it.

    ``inspect.isclass`` is ``isinstance(x, type)``, which falls back to reading
    ``x.__class__``: a property that raises would escape raw, and one that claims
    ``type`` would carry the non-class into ``issubclass``, whose own ``TypeError``
    would replace the typed rejection. Neither value is a class, so both are the
    first guard's rejection.
    """
    with pytest.raises(ConfigurationError) as exc_info:
        # basedpyright: the non-class value is the hostile input under test; DjangoListField types
        # the parameter as type[object]
        DjangoListField(target)  # pyright: ignore[reportArgumentType]
    assert str(exc_info.value) == f"DjangoListField requires a DjangoType class; got {tail}."


_FIELD_FACTORIES = (DjangoConnectionField, DjangoNodeField, DjangoNodesField)


@pytest.mark.parametrize(
    "factory",
    _FIELD_FACTORIES,
    ids=[factory.__name__ for factory in _FIELD_FACTORIES],
)
def test_every_field_factory_shares_the_class_test_of_the_target_guard(
    factory: Callable[[type[object]], object],
) -> None:
    """The connection and node fields run the same single-sited target guard."""
    with pytest.raises(ConfigurationError) as exc_info:
        # basedpyright: the non-class value is the hostile input under test; the factories type
        # the parameter as type[object]
        factory(_RaisingClassTarget(RuntimeError))  # pyright: ignore[reportArgumentType]
    assert str(exc_info.value) == (
        f"{factory.__name__} requires a DjangoType class; got <hostile target>."
    )


def test_djangolistfield_rejects_bare_string_directives() -> None:
    """A bare str is iterated element-wise by Strawberry - rejected typed instead."""
    with pytest.raises(
        ConfigurationError,
        match=r"DjangoListField directives must be a sequence of directive instances",
    ):
        DjangoListField(_directive_holder_type(), directives="not-a-directive-list")


def test_djangolistfield_rejects_bare_bytes_directives() -> None:
    """A bare bytes iterates into ints downstream - rejected typed instead."""
    with pytest.raises(
        ConfigurationError,
        match=r"DjangoListField directives must be a sequence of directive instances",
    ):
        DjangoListField(_directive_holder_type(), directives=b"\x01\x02")


def test_djangolistfield_rejects_non_iterable_directives() -> None:
    """A non-iterable ``directives=`` is a typed rejection, not a raw ``TypeError``."""
    with pytest.raises(
        ConfigurationError,
        match=r"DjangoListField directives could not be read",
    ):
        # basedpyright: the non-iterable directives value is the hostile input under test;
        # DjangoListField types the parameter as Sequence[object]
        DjangoListField(_directive_holder_type(), directives=42)  # pyright: ignore[reportArgumentType]


def test_djangolistfield_passes_real_directive_instances_through() -> None:
    """Positive control: a real directive instance tuple constructs unchanged."""
    field = DjangoListField(_directive_holder_type(), directives=(_ProbeTag(),))
    assert field is not None


def test_djangolistfield_default_directives_omitted_constructs() -> None:
    """Positive control: a field built without ``directives=`` constructs."""
    field = DjangoListField(_directive_holder_type())
    assert field is not None


def _directive_holder_type() -> type[DjangoType]:
    """A concrete DjangoType the directives rows can bind (guards run first)."""

    class DirectiveHolderType(DjangoType):
        class Meta:
            model = Category
            fields = ("id", "name")

    return DirectiveHolderType


@pytest.mark.django_db(transaction=True)
async def test_djangolistfield_sync_resolver_returning_future_cancels_it() -> None:
    """A rejected asyncio Future is cancelled rather than left pending.

    The JSON error cannot show ``Future.cancelled()``. Live sibling:
    ``test_list_field_async_api.py::test_async_http_rejects_a_sync_resolver_that_returns_a_custom_awaitable``.
    """
    await sync_to_async(services.seed_data)(1)
    captured: dict[str, asyncio.Future[object]] = {}

    class CategoryType(DjangoType):
        class Meta:
            model = Category
            fields = ("id", "name")

    def _sync_resolver_returning_future(_root: object, _info: Info) -> asyncio.Future[object]:
        future = asyncio.get_running_loop().create_future()
        captured["future"] = future
        return future

    @strawberry.type
    class Query:
        all_categories: list[CategoryType] = DjangoListField(
            CategoryType,
            resolver=_sync_resolver_returning_future,
        )

    finalize_django_types()
    schema = strawberry.Schema(query=Query)
    result = await schema.execute("{ allCategories { id } }")

    assert result.errors is not None
    assert isinstance(result.errors[0].original_error, SyncMisuseError)
    assert captured["future"].cancelled() is True


@pytest.mark.django_db
def test_djangolistfield_rejects_a_non_positive_max_rows_at_construction() -> None:
    """A bad ``max_rows`` fails at the line that wrote the field, not on a request.

    The row bound is a security boundary, so a typo in it must not be discovered
    by a client (spec-047 Decision 6).
    """

    class CategoryType(DjangoType):
        class Meta:
            model = Category
            fields = ("id", "name")

    with pytest.raises(ConfigurationError, match="DjangoListField max_rows must be a positive"):
        DjangoListField(CategoryType, max_rows=0)


def test_list_argument_error_rejects_an_unknown_reason_and_renders_bools() -> None:
    """``ListArgumentError`` is a GraphQLError; unknown reasons fail closed; bools render as ``bool``.

    Negative / over-ceiling / order-required / queryset-required envelopes are
    the live argument matrix. GraphQL ``Int`` never supplies a bool, so the
    ``bool True`` rendering is only a direct-call fact.
    """
    assert issubclass(ListArgumentError, GraphQLError)
    assert issubclass(ListArgumentError, DjangoStrawberryFrameworkError)
    err = ListArgumentError("items", "offset", "non_integer", value=True)
    assert err.field == "items"
    assert err.argument == "offset"
    assert err.reason == "non_integer"
    assert err.value == "bool True"
    assert err.ceiling is None
    assert err.extensions == {
        "code": "LIST_ARGUMENT_INVALID",
        "argument": "offset",
        "reason": "non_integer",
        "value": "bool True",
    }
    assert (
        "Invalid argument 'offset' on items: expected a non-negative integer, got bool True."
        in str(err)
    )
    with pytest.raises(ValueError, match="Unknown ListArgumentError reason 'custom_reason'"):
        # basedpyright: the unknown reason is the hostile input under test; ListArgumentError types
        # the parameter as _ListArgumentReason
        ListArgumentError("items", "arg", "custom_reason", value=42)  # pyright: ignore[reportArgumentType]


def _named_argument(name: str) -> SimpleNamespace:
    """An argument definition carrying only its ``name``."""
    return SimpleNamespace(name=name)


def test_published_page_argument_name_never_runs_the_schema_name_converter(
    arm_resource_budget: Callable[[object, ResourcePolicy], None],
) -> None:
    """Neither a valid normalization nor a rejection invokes ``name_converter``.

    The converter is consumer code that Strawberry already ran while building
    the schema; the error path reads the published argument map instead. A
    direct-call stub carries no executable-schema metadata, so the rejection
    reports the default spelling.
    """

    class DummyConverter:
        def __init__(self) -> None:
            self.calls = 0

        def from_argument(self, arg: StrawberryArgument) -> str:
            self.calls += 1
            return arg.python_name

    converter = DummyConverter()
    schema_config = SimpleNamespace(name_converter=converter)
    context: dict[str, object] = {}
    info = SimpleNamespace(
        context=context,
        schema=SimpleNamespace(config=schema_config),
        get_argument_definition=_named_argument,
    )
    arm_resource_budget(context, ResourcePolicy(max_list_rows=100))

    record = _normalize_list_arguments(
        "items",
        _as_strawberry_info(info),
        None,
        trusted_max_rows=False,
        offset=10,
        limit=20,
    )
    assert record.offset == 10
    assert record.limit == 20
    assert converter.calls == 0

    with pytest.raises(ListArgumentError) as exc_info:
        _normalize_list_arguments(
            "items",
            _as_strawberry_info(info),
            None,
            trusted_max_rows=False,
            offset=-1,
        )
    assert exc_info.value.reason == "negative"
    assert exc_info.value.extensions is not None
    assert exc_info.value.extensions["argument"] == "offset"
    assert converter.calls == 0


@pytest.mark.parametrize("argument", ["offset", "limit"])
def test_normalize_list_arguments_rejects_int_subclasses_before_their_hooks_can_run(
    argument: str,
    arm_resource_budget: Callable[[object, ResourcePolicy], None],
) -> None:
    """``offset`` / ``limit`` must be EXACT ints, so no subclass hook reaches the boundary.

    GraphQL's own ``Int`` coercion always supplies a plain ``int``, so this is
    the direct-call boundary the argument surface also promises to keep typed.
    An ``int`` subclass would otherwise reach the range comparisons and the
    error rendering, running its ``__lt__`` / ``__gt__`` / ``__repr__`` inside
    the boundary and replacing the typed ``ListArgumentError`` with whatever the
    consumer hook raised. Each hostile value is rejected as ``non_integer``
    without firing anything.
    """
    fired: list[str] = []

    class HostileInt(int):
        @override
        def __lt__(self, other: object) -> bool:
            fired.append("__lt__")
            raise RuntimeError("hostile comparison ran")

        @override
        def __gt__(self, other: object) -> bool:
            fired.append("__gt__")
            raise RuntimeError("hostile comparison ran")

        @override
        def __repr__(self) -> str:
            fired.append("__repr__")
            raise RuntimeError("hostile rendering ran")

    info = make_info(context={})
    arm_resource_budget(info.context, ResourcePolicy(max_list_rows=100))

    with pytest.raises(ListArgumentError) as exc:
        _normalize_list_arguments(
            "items",
            info,
            None,
            trusted_max_rows=False,
            **{argument: HostileInt(5)},
        )
    assert exc.value.argument == argument
    assert exc.value.reason == "non_integer"
    assert isinstance(exc.value.value, str)
    assert exc.value.value.startswith("HostileInt")
    assert fired == []


@pytest.mark.parametrize(
    ("argument", "value", "rendered"),
    [
        ("offset", True, "bool True"),
        ("offset", False, "bool False"),
        ("offset", "ten", "str 'ten'"),
        ("offset", 3.14, "float 3.14"),
        ("limit", True, "bool True"),
        ("limit", False, "bool False"),
        ("limit", "twenty", "str 'twenty'"),
        ("limit", 3.14, "float 3.14"),
    ],
    ids=[
        "offset-true",
        "offset-false",
        "offset-str",
        "offset-float",
        "limit-true",
        "limit-false",
        "limit-str",
        "limit-float",
    ],
)
def test_normalize_list_arguments_rejects_values_graphql_int_never_supplies(
    argument: str,
    value: object,
    rendered: str,
    arm_resource_budget: Callable[[object, ResourcePolicy], None],
) -> None:
    """GraphQL ``Int`` coercion never hands ``_normalize_list_arguments`` a bool, str, or float.

    Those shapes are a direct-call contract: the helper must still reject them as
    ``non_integer`` rather than reaching the range comparisons.
    """
    info = make_info(context={})
    arm_resource_budget(info.context, ResourcePolicy(max_list_rows=100))

    with pytest.raises(ListArgumentError) as exc:
        _normalize_list_arguments(
            "items",
            info,
            None,
            trusted_max_rows=False,
            **{argument: value},
        )
    assert exc.value.argument == argument
    assert exc.value.reason == "non_integer"
    assert exc.value.value == rendered


def test_normalize_list_arguments_names_offset_before_limit_on_direct_call_non_integers(
    arm_resource_budget: Callable[[object, ResourcePolicy], None],
) -> None:
    """A direct call that GraphQL ``Int`` cannot assemble still names ``offset`` first."""
    info = make_info(context={})
    arm_resource_budget(info.context, ResourcePolicy(max_list_rows=100))

    with pytest.raises(ListArgumentError) as exc:
        _normalize_list_arguments(
            "items",
            info,
            None,
            trusted_max_rows=False,
            offset="bad",
            limit=101,
        )
    assert exc.value.argument == "offset"
    assert exc.value.reason == "non_integer"


def test_list_field_signature_without_orderset() -> None:
    """Target without Meta.orderset_class publishes offset and limit; the resolver has no return."""

    class NoOrderType(DjangoType):
        class Meta:
            model = Item
            fields = ("id", "name")

    assert registry.get(Item) is NoOrderType

    finalize_django_types()
    field = require_instance(DjangoListField(NoOrderType), StrawberryField)

    assert [
        (argument.python_name, argument.type_annotation.annotation, argument.default)
        for argument in field.arguments
    ] == [("offset", int | None, None), ("limit", int | None, None)]
    signature = read_attr(read_attr(field, "base_resolver"), "signature")
    assert read_attr(signature, "return_annotation") is inspect.Signature.empty


def test_list_field_signature_with_orderset() -> None:
    """Target with Meta.orderset_class adds an order_by argument registered in the orphan ledger."""

    class ItemOrder(OrderSet):
        class Meta:
            model = Item
            fields = ["name"]

    class WithOrderType(DjangoType):
        class Meta:
            model = Item
            fields = ("id", "name")
            orderset_class = ItemOrder

    assert registry.get(Item) is WithOrderType

    finalize_django_types()
    field = require_instance(DjangoListField(WithOrderType), StrawberryField)

    order_annotation = GenericAlias(list, (order_input_type(ItemOrder),)) | None
    assert [
        (argument.python_name, argument.type_annotation.annotation, argument.default)
        for argument in field.arguments
    ] == [
        ("offset", int | None, None),
        ("limit", int | None, None),
        ("order_by", order_annotation, None),
    ]
    assert ItemOrder in _helper_referenced_ordersets
    signature = read_attr(read_attr(field, "base_resolver"), "signature")
    assert read_attr(signature, "return_annotation") is inspect.Signature.empty


@pytest.mark.django_db
def test_list_field_reads_the_target_definition_once_and_dispatches_through_it() -> None:
    """The field's ONE definition read is at construction; nothing re-reads it afterwards.

    The target's definition attribute is replaced by a DECOY the moment the
    field is constructed, before schema construction and a real request. The
    decoy names a different model and a different ``OrderSet``, so any later
    read would be visible as rows of the wrong table or a dispatch through the
    wrong sidecar.

    That matters concretely: the seed, both visibility seals, the published
    ``orderBy`` argument, and the class the resolver dispatches through all come
    from one object, so a later answer cannot move the field to another table or
    quietly change which ordering ran.
    """

    class PublishedOrder(OrderSet):
        class Meta:
            model = Item
            fields = ["name"]

        applies = 0

        @classmethod
        @override
        def apply_sync(
            cls,
            input_value: object,
            queryset: QuerySet[_M],
            info: object,
        ) -> QuerySet[_M]:
            PublishedOrder.applies += 1
            return super().apply_sync(input_value, queryset, info)

    class DecoyOrder(OrderSet):
        class Meta:
            model = Category
            fields = ["name"]

        @classmethod
        @override
        def apply_sync(
            cls,
            input_value: object,
            queryset: QuerySet[_M],
            info: object,
        ) -> NoReturn:
            raise AssertionError("the field dispatched through a re-read OrderSet")

    class CountedType(DjangoType):
        class Meta:
            model = Item
            fields = ("id", "name")
            orderset_class = PublishedOrder

    class DecoyTargetType(DjangoType):
        class Meta:
            model = Category
            fields = ("id", "name")
            orderset_class = DecoyOrder
            primary = False

    finalize_django_types()
    target_item = services.seed_decoy_and_target_rows()["item"]
    decoy_names = set(Category.objects.values_list("name", flat=True))

    field = DjangoListField(CountedType)

    # From here the target answers with a definition for ANOTHER MODEL carrying
    # another OrderSet: every later read is consequential.
    CountedType.__django_strawberry_definition__ = DecoyTargetType.__django_strawberry_definition__

    @strawberry.type
    class Query:
        items: list[CountedType] = field

    schema = strawberry.Schema(query=Query)
    assert "orderBy" in str(schema)

    result = schema.execute_sync(
        "{ items(orderBy: [{name: ASC}]) { id name } }",
        context_value={"request": RequestFactory().get("/")},
    )
    assert result.errors is None, result.errors
    assert result.data is not None
    returned = {json_at(row, "name") for row in json_list(result.data, "items")}
    assert target_item.name in returned
    # Rows of the decoy definition's table never appear: the seed and both seals
    # stayed on the captured model.
    assert not returned & decoy_names
    assert PublishedOrder.applies == 1


@pytest.mark.django_db
def test_a_consumer_resolver_list_field_also_reads_the_definition_only_at_construction() -> None:
    """The ``resolver=`` coloring takes the same one read, and no request-time read.

    A consumer resolver supplies the source, so the seed is not the field's; what
    the field still owns are the two visibility seals and the sidecar dispatch,
    and each of those must run on the construction-time read rather than asking
    the target again mid-request.
    """

    class ResolverOrder(OrderSet):
        class Meta:
            model = Item
            fields = ["name"]

    class ResolverDecoyOrder(OrderSet):
        class Meta:
            model = Category
            fields = ["name"]

        @classmethod
        @override
        def apply_sync(
            cls,
            input_value: object,
            queryset: QuerySet[_M],
            info: object,
        ) -> NoReturn:
            raise AssertionError("the field dispatched through a re-read OrderSet")

    class ResolverCountedType(DjangoType):
        class Meta:
            model = Item
            fields = ("id", "name")
            orderset_class = ResolverOrder

    class ResolverDecoyTargetType(DjangoType):
        class Meta:
            model = Category
            fields = ("id", "name")
            orderset_class = ResolverDecoyOrder
            primary = False

    finalize_django_types()
    target_item = services.seed_decoy_and_target_rows()["item"]
    decoy_names = set(Category.objects.values_list("name", flat=True))

    def _all_items(_root: object, _info: object) -> QuerySet[Item]:
        return Item.objects.all()

    field = DjangoListField(ResolverCountedType, resolver=_all_items)
    ResolverCountedType.__django_strawberry_definition__ = (
        ResolverDecoyTargetType.__django_strawberry_definition__
    )

    @strawberry.type
    class Query:
        items: list[ResolverCountedType] = field

    schema = strawberry.Schema(query=Query)
    result = schema.execute_sync(
        "{ items(orderBy: [{name: ASC}]) { id name } }",
        context_value={"request": RequestFactory().get("/")},
    )
    assert result.errors is None, result.errors
    assert result.data is not None
    returned = {json_at(row, "name") for row in json_list(result.data, "items")}
    assert target_item.name in returned
    assert not returned & decoy_names


@pytest.mark.django_db
def test_the_default_seed_and_both_visibility_seals_use_the_captured_model() -> None:
    """The seed queries the captured model's table and the seals validate against it.

    A target whose definition later names another model must not be able to move
    the query, and must not be able to make the source seal and the result seal
    disagree about which table this resolution is over - the two seals of one
    call take one model by construction.
    """
    seen_models: list[type] = []

    class SealCountedType(DjangoType):
        class Meta:
            model = Item
            fields = ("id", "name")

        @classmethod
        @override
        def get_queryset(cls, queryset: QuerySet[_M], info: object) -> QuerySet[_M]:
            seen_models.append(queryset.model)
            # Narrow to the two probe rows, one per table, so the answer names
            # which table the seed and the seals were over.
            return queryset.filter(
                name__in=(services.TARGET_ITEM_NAME, services.DECOY_CATEGORY_NAME),
            )

    class SealDecoyType(DjangoType):
        class Meta:
            model = Category
            fields = ("id", "name")
            primary = False

    finalize_django_types()
    target_item = services.seed_decoy_and_target_rows()["item"]
    decoy_names = set(Category.objects.values_list("name", flat=True))

    field = DjangoListField(SealCountedType)
    SealCountedType.__django_strawberry_definition__ = (
        SealDecoyType.__django_strawberry_definition__
    )

    @strawberry.type
    class Query:
        items: list[SealCountedType] = field

    schema = strawberry.Schema(query=Query)
    result = schema.execute_sync(
        "{ items(limit: 5) { id name } }",
        context_value={"request": RequestFactory().get("/")},
    )
    assert result.errors is None, result.errors
    assert seen_models == [Item]
    assert result.data is not None
    assert [json_at(row, "name") for row in json_list(result.data, "items")] == [target_item.name]
    assert services.DECOY_CATEGORY_NAME in decoy_names


@pytest.mark.parametrize(
    "value",
    [
        "false",
        "True",
        1,
        0,
        None,
    ],
)
def test_a_list_field_trusted_max_rows_opt_in_must_be_exactly_boolean(value: object) -> None:
    """A misspelled trusted opt-in fails at the line that wrote the field.

    ``trusted_max_rows`` is the one field option whose effect is to let a
    field-declared ``max_rows`` exceed the request's own policy, so it is
    validated where it is declared rather than discovered as a silently widened
    ceiling on every request the field serves.
    """

    class TrustedFlagType(DjangoType):
        class Meta:
            model = Item
            fields = ("id", "name")
            primary = False

    with pytest.raises(
        ConfigurationError,
        match="DjangoListField trusted_max_rows must be exactly True or False",
    ):
        # basedpyright: each non-bool opt-in is the hostile input under test; DjangoListField types
        # the parameter as bool
        DjangoListField(TrustedFlagType, max_rows=50, trusted_max_rows=value)  # pyright: ignore[reportArgumentType]


@pytest.mark.parametrize("value", [True, False])
def test_an_exact_boolean_trusted_max_rows_builds_the_field(*, value: bool) -> None:
    class ExactFlagType(DjangoType):
        class Meta:
            model = Item
            fields = ("id", "name")
            primary = False

    assert DjangoListField(ExactFlagType, max_rows=50, trusted_max_rows=value) is not None


def test_list_field_direct_call_safe_non_integer_rendering(
    arm_resource_budget: Callable[[object, ResourcePolicy], None],
) -> None:
    """Safe rendering of non-integer values in ListArgumentError message."""
    info = make_info(context={})
    arm_resource_budget(info.context, ResourcePolicy(max_list_rows=10))

    with pytest.raises(ListArgumentError) as exc_info:
        _normalize_list_arguments(
            "test_field",
            info,
            None,
            trusted_max_rows=False,
            offset="<script>alert(1)</script>",
        )
    assert exc_info.value.reason == "non_integer"
    assert "Invalid argument 'offset' on test_field" in str(exc_info.value)


class _TaggedListArgumentError(ListArgumentError):
    """A ``ListArgumentError`` carrying the extra instance state a roundtrip must keep."""

    custom_tag: str


def test_list_field_error_pickle_round_trip() -> None:
    """ListArgumentError preserves constructor args, extensions, and state across pickle."""
    err = _TaggedListArgumentError(
        "books",
        "offset",
        reason="negative",
        value=-5,
        ceiling=10,
        order_argument="sort",
    )
    err.custom_tag = "tagged"

    restored = pickle_roundtrip(err)

    assert restored.field == "books"
    assert restored.argument == "offset"
    assert restored.reason == "negative"
    assert restored.value == -5
    assert restored.ceiling == 10
    assert restored.order_argument == "sort"
    assert restored.extensions == err.extensions
    assert getattr(restored, "custom_tag", None) == "tagged"


def test_list_field_direct_call_schema_name_fallback_and_definition_lookup(
    arm_resource_budget: Callable[[object, ResourcePolicy], None],
) -> None:
    """A definition alone is not a name: a direct-call stub reports the default spelling."""

    class ArgDef:
        name = "order_by"
        python_name = "order_by"
        graphql_name = None

    # A definition but no ``_raw_info``: no executable schema published a name, so
    # the default spelling is the only truthful answer.

    def _order_by_definition(_name: str) -> ArgDef:
        return ArgDef()

    stub_context: dict[str, object] = {}
    info_stub = SimpleNamespace(
        schema=SimpleNamespace(config=SimpleNamespace(name_converter=object())),
        get_argument_definition=_order_by_definition,
        context=stub_context,
    )
    arm_resource_budget(stub_context, ResourcePolicy(max_list_rows=10))
    _normalize_list_arguments(
        "field",
        _as_strawberry_info(info_stub),
        None,
        trusted_max_rows=False,
        offset=1,
        limit=2,
    )
    with pytest.raises(ListArgumentError) as exc_info:
        _normalize_list_arguments(
            "field",
            _as_strawberry_info(info_stub),
            None,
            trusted_max_rows=False,
            offset=-1,
        )
    assert exc_info.value.extensions is not None
    assert exc_info.value.extensions["argument"] == "offset"


def test_list_field_record_independence(
    arm_resource_budget: Callable[[object, ResourcePolicy], None],
) -> None:
    """_ListArguments fields operate independently without proxy conflation."""
    info = make_info(context={})
    arm_resource_budget(info.context, ResourcePolicy(max_list_rows=10))

    # Omitted arguments
    rec_empty = _normalize_list_arguments("f", info, None, trusted_max_rows=False)
    assert rec_empty.offset is None
    assert rec_empty.limit is None
    assert rec_empty.order_by_supplied is False

    # offset=0 with no limit produces omission-identical window
    rec_zero = _normalize_list_arguments("f", info, None, trusted_max_rows=False, offset=0)
    assert rec_zero.offset == 0
    assert rec_zero.limit is None

    # order_by_supplied drives queryset_required even when order_by=[]
    rec_order_empty = _normalize_list_arguments(
        "f",
        info,
        None,
        trusted_max_rows=False,
        order_by=[],
    )
    assert rec_order_empty.order_by_supplied is True
    assert rec_order_empty.order_by == []

    rejection = _build_non_queryset_rejection_error(rec_order_empty, info)
    assert isinstance(rejection, ListArgumentError)
    assert rejection.reason == "queryset_required"


def test_omitted_list_arguments_do_not_resolve_policy(monkeypatch: pytest.MonkeyPatch) -> None:
    """The no-argument normalization path is allocation-only and policy-free."""

    def _policy_must_not_resolve(_info: object) -> None:
        pytest.fail("omitted arguments must not resolve policy")

    monkeypatch.setattr(
        "django_strawberry_framework.list_field.policy_from_info",
        _policy_must_not_resolve,
    )

    record = _normalize_list_arguments(
        "items",
        make_info(),
        None,
        trusted_max_rows=False,
    )

    assert record == _ListArguments(
        offset=None,
        limit=None,
        order_by=None,
        order_by_supplied=False,
    )


async def test_list_field_rejected_async_iterator_cleanup() -> None:
    """Rejected async-only iterator witnesses 0 anext calls and 1 aclose call."""

    class InstrumentedAsyncSource:
        def __init__(self, *, fail_close: bool = False) -> None:
            self.fail_close = fail_close
            self.anext_calls = 0
            self.aclose_calls = 0

        def __aiter__(self) -> Self:
            return self

        async def __anext__(self) -> NoReturn:
            self.anext_calls += 1
            raise StopAsyncIteration

        async def aclose(self) -> None:
            self.aclose_calls += 1
            if self.fail_close:
                raise RuntimeError("aclose error")

    info = make_info(context={})
    args_record = _ListArguments(
        offset=None,
        limit=None,
        order_by=[{"name": "ASC"}],
        order_by_supplied=True,
    )

    # Clean close
    src_clean = InstrumentedAsyncSource(fail_close=False)
    with pytest.raises(ListArgumentError) as exc_clean:
        await _handle_non_queryset_rejections_async(
            src_clean,
            args_record,
            info,
        )
    assert exc_clean.value.reason == "queryset_required"
    assert src_clean.anext_calls == 0
    assert src_clean.aclose_calls == 1

    # A cleanup error raises in place of the ListArgumentError
    src_fail = InstrumentedAsyncSource(fail_close=True)
    with pytest.raises(RuntimeError, match="aclose error"):
        await _handle_non_queryset_rejections_async(
            src_fail,
            args_record,
            info,
        )
    assert src_fail.anext_calls == 0
    assert src_fail.aclose_calls == 1


def test_list_field_deadline_check_position(
    monkeypatch: pytest.MonkeyPatch,
    arm_resource_budget: Callable[[object, ResourcePolicy], None],
) -> None:
    """check_deadline is invoked in pre-fetch position for argument-bearing requests."""
    check_calls = 0
    orig_check = rp.check_deadline

    def spy_check(info: object) -> None:
        nonlocal check_calls
        check_calls += 1
        return orig_check(info)

    monkeypatch.setattr(rp, "check_deadline", spy_check)

    info = make_info(context={})
    arm_resource_budget(info.context, ResourcePolicy(max_list_rows=10))

    args_record = _ListArguments(
        offset=1,
        limit=2,
        order_by=None,
        order_by_supplied=False,
    )

    class ItemDeadType(DjangoType):
        class Meta:
            model = Item
            fields = ("id", "name")

    check_calls = 0

    monkeypatch.setattr(Item._meta, "ordering", ("name",))
    res = _execute_queryset_pipeline_sync(
        require_instance(registry.get_definition(ItemDeadType), DjangoTypeDefinition),
        Item.objects.all(),
        info,
        args_record,
        window=lambda rows, info, record: _windowed_rows(
            rows,
            info,
            10,
            offset=record.offset,
            requested_limit=record.limit,
        ),
    )
    assert res is not None
    assert check_calls == 1


def test_list_field_seal_axis_subclass_and_routing_intent() -> None:
    """A subclass result keeps its class as a fresh clone, and routing intent is enforced."""

    class CustomQuerySetSubclass(models.QuerySet[Item]):
        pass

    base_qs = Item.objects.all()
    sub_qs = CustomQuerySetSubclass(model=Item)

    # 1. A subclass result comes back as a clone of its own class
    sealed = _validate_post_orderset_result(
        _snapshot_routing_intent(base_qs),
        sub_qs,
        "Custom.apply",
        model=Item,
    )
    assert type(sealed) is CustomQuerySetSubclass
    assert sealed is not sub_qs

    # 2. Routing intent: _db is None accepted when _hints match, rejected when _hints differ
    qs_match = Item.objects.all()
    set_queryset_hints(qs_match, {"shard": "a"})
    base_with_hints = Item.objects.all()
    set_queryset_hints(base_with_hints, {"shard": "a"})
    sealed_hints = _validate_post_orderset_result(
        _snapshot_routing_intent(base_with_hints),
        qs_match,
        "Custom.apply",
        model=Item,
    )
    assert type(sealed_hints) is models.QuerySet

    qs_mismatch = Item.objects.all()
    set_queryset_hints(qs_mismatch, {"shard": "b"})
    with pytest.raises(ConfigurationError, match="changed database routing intent"):
        _validate_post_orderset_result(
            _snapshot_routing_intent(base_with_hints),
            qs_mismatch,
            "Custom.apply",
            model=Item,
        )


def test_list_field_declined_sync_cleanup_generator_suspended(
    arm_resource_budget: Callable[[object, ResourcePolicy], None],
) -> None:
    """Declined sync cleanup: generator truncated by client window stays suspended and resumable."""
    finally_ran = False

    def sync_numbers() -> Generator[int, None, None]:
        nonlocal finally_ran
        try:
            yield from range(10)
        finally:
            finally_ran = True

    context: dict[str, object] = {}
    info = SimpleNamespace(context=context, schema=None)
    arm_resource_budget(context, ResourcePolicy(max_list_rows=10))

    g = sync_numbers()
    args_record = _ListArguments(
        offset=2,
        limit=3,
        order_by=None,
        order_by_supplied=False,
    )

    res = _windowed_rows(g, info, offset=args_record.offset, requested_limit=args_record.limit)
    assert res == [2, 3, 4]
    assert finally_ran is False

    assert next(g) == 5
    assert finally_ran is False
    g.close()
    assert finally_ran is True


def test_list_field_constructor_validation_precedence() -> None:
    """Constructor validates collection bound before target_type or directives."""
    # Negative bound raises collection bound error even if target_type is invalid
    with pytest.raises(
        ConfigurationError,
        match=r"DjangoListField max_rows must be a positive integer; got int -1\.",
    ):
        DjangoListField(object, max_rows=-1)

    # Zero bound raises collection bound error even if target_type is invalid
    with pytest.raises(
        ConfigurationError,
        match=r"DjangoListField max_rows must be a positive integer; got int 0\.",
    ):
        DjangoListField(object, max_rows=0)

    # Valid bound proceeds to target_type validation
    with pytest.raises(
        ConfigurationError,
        match=r"DjangoListField requires a DjangoType subclass; got object\.",
    ):
        DjangoListField(object, max_rows=10)


def test_list_arguments_immutability() -> None:
    """_ListArguments is an immutable frozen dataclass."""
    args = _ListArguments(
        offset=0,
        limit=10,
        order_by=None,
        order_by_supplied=False,
    )
    with pytest.raises(dataclasses.FrozenInstanceError):
        # basedpyright: the write to the frozen dataclass field is the mutation under test; the
        # checker rejects assignment to a frozen field
        args.offset = 5  # pyright: ignore[reportAttributeAccessIssue]
    with pytest.raises(dataclasses.FrozenInstanceError):
        # basedpyright: the write to the frozen dataclass field is the mutation under test; the
        # checker rejects assignment to a frozen field
        args.limit = 20  # pyright: ignore[reportAttributeAccessIssue]
    with pytest.raises(dataclasses.FrozenInstanceError):
        # basedpyright: the undeclared attribute write is the rejected operation under test
        args.extra_attribute = "disallowed"  # pyright: ignore[reportAttributeAccessIssue]


def test_require_orderset_class_rejects_a_target_without_one() -> None:
    """Ordering a target that declares no ``orderset_class`` is a configuration error.

    Both colorings of the ordering step route through this one requirement, so
    the message names the target rather than failing later with an attribute
    error inside the ordering call.
    """

    class Orderless(DjangoType):
        class Meta:
            model = Category
            fields = ("id", "name")

    assert Orderless.__django_strawberry_definition__.orderset_class is None
    with pytest.raises(
        ConfigurationError,
        match=r"Field target Orderless has no orderset_class configured\.",
    ):
        require_orderset_class(Orderless, None)


# =============================================================================
# The registry is the one canonical metadata source every factory reads
# =============================================================================


def test_djangolistfield_rejects_a_target_the_registry_has_never_seen() -> None:
    """A target the registry does not hold is unregistered, and says so.

    The error text promises a REGISTERED target, and registration is a fact
    about the registry rather than about a class attribute that survives
    ``registry.clear()``. Construction is the point at which the consumer can still
    do something about it, so that is where the rejection lands. Package-side
    because a target with no registration reaches no schema and therefore no
    request.
    """

    class DroppedTargetType(DjangoType):
        class Meta:
            model = Category
            fields = ("id", "name")

    registry.clear()
    assert registry.get_definition(DroppedTargetType) is None
    with pytest.raises(
        ConfigurationError,
        match=r"DjangoListField target DroppedTargetType is not a registered DjangoType",
    ):
        DjangoListField(DroppedTargetType)


def test_djangolistfield_accepts_and_captures_the_registries_exact_object() -> None:
    """The accepted definition IS the registry's object, not an equal one."""

    class CanonicalTargetType(DjangoType):
        class Meta:
            model = Category
            fields = ("id", "name")

    definition = _validate_djangotype_target(
        CanonicalTargetType,
        None,
        field="DjangoListField",
    )
    assert definition is registry.get_definition(CanonicalTargetType)
    assert definition is CanonicalTargetType.__django_strawberry_definition__


# ---------------------------------------------------------------------------
# Executor mode versus the ambient event loop


def _execution_mode_schema() -> DjangoSchema:
    """One schema carrying both list-field flavors over the same rows.

    Both reach a queryset representation, by different call sites: the default
    resolver picks its pipeline, and the synchronous consumer wrapper picks the
    final representation of what the consumer returned. Each reads the executor
    for itself, so the matrix repeats over both.
    """

    class CategoryType(DjangoType):
        class Meta:
            model = Category
            fields = ("id", "name")

    def _sync_consumer(_root: object, _info: Info) -> QuerySet[Category]:
        """A plain ``def`` returning a queryset, which is the committed sync wrapper."""
        return Category.objects.all()

    @strawberry.type
    class Query:
        default_rows: list[CategoryType] = DjangoListField(CategoryType)
        consumer_rows: list[CategoryType] = DjangoListField(
            CategoryType,
            resolver=_sync_consumer,
        )

    finalize_django_types()
    # Masking off, because the subject of these rows is the typed error itself.
    # Under the default policy every unexpected exception reaches the wire as one
    # stable string with ``original_error`` stripped, so a row asserting the
    # misuse would be asserting the mask instead.
    return DjangoSchema(query=Query, error_policy=ErrorPolicy(enabled=False))


_EXECUTION_MODE_FIELDS = ["defaultRows", "consumerRows"]
_EXECUTION_MODE_FIELD_IDS = ["default-resolver", "sync-consumer-resolver"]


@pytest.mark.asyncio
@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("field", _EXECUTION_MODE_FIELDS, ids=_EXECUTION_MODE_FIELD_IDS)
async def test_a_list_field_refuses_a_synchronous_operation_inside_an_event_loop(
    field: str,
) -> None:
    """The third state, which is a misuse rather than a branch.

    ``execute_sync`` under a running loop holds the operation with the
    synchronous executor while the ambient loop says otherwise. A field that
    read the loop there would build the async pipeline's coroutine, hand it to the
    executor that cancels top-level awaitables, and answer with Strawberry's
    generic "failed to complete synchronously" while the inner coroutines went
    unawaited. The field refuses at the call that caused it, with the two
    recourses that actually work.

    Both halves are asserted: the public contract, and that nothing awaitable
    was constructed to be abandoned. A control query proves the failure belongs
    to list-field dispatch rather than to ``execute_sync`` being called under a
    loop at all.
    """
    await sync_to_async(services.seed_data)(1)
    schema = await sync_to_async(_execution_mode_schema)()

    assert schema.execute_sync("{ __typename }").data == {"__typename": "Query"}

    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")
        result = schema.execute_sync(f"{{ {field} {{ name }} }}")
        gc.collect()

    assert result.data is None
    assert result.errors is not None
    assert isinstance(result.errors[0].original_error, SyncMisuseError)
    assert "await schema.execute" in str(result.errors[0])
    assert [str(warning.message) for warning in caught] == []


@pytest.mark.asyncio
@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("parents", [1, 5])
@pytest.mark.parametrize(
    ("ordering", "workers"),
    [(("name",), 0), ((Lower("name"),), 1)],
    ids=["own-column", "function"],
)
async def test_an_async_offset_over_own_columns_takes_no_worker_for_its_guard(
    monkeypatch: pytest.MonkeyPatch,
    ordering: tuple[str | Lower, ...],
    workers: int,
    parents: int,
) -> None:
    """The offset guard runs in a worker only for an order it has to compile.

    Compiling can open a cursor, which the event loop may not do. An order made only of
    the model's own columns is not compiled, so its guard answers on the loop.
    """
    monkeypatch.setattr(Branch._meta, "ordering", ordering)
    for name in ("Alpha", "Bravo", "Charlie"):
        await Branch.objects.acreate(name=name)

    class BranchType(DjangoType):
        class Meta:
            model = Branch
            fields = ("name",)

    @strawberry.type
    class Parent:
        branches: list[BranchType] = DjangoListField(BranchType)

    def _parents() -> list[Parent]:
        return [Parent() for _ in range(parents)]

    @strawberry.type
    class Query:
        parents: list[Parent] = strawberry.field(resolver=_parents)

    finalize_django_types()
    schema = DjangoSchema(query=Query)
    sent: list[object] = []

    def counted(function: Callable[..., object]) -> object:
        sent.append(function)
        return sync_to_async(function)

    monkeypatch.setattr("django_strawberry_framework.list_field.sync_to_async", counted)

    result = await schema.execute(
        "{ parents { branches(offset: 1, limit: 1) { name } } }",
        context_value=RequestFactory().get("/"),
    )

    assert result.errors is None
    assert result.data == {"parents": [{"branches": [{"name": "Bravo"}]}] * parents}
    assert sent == [_check_nonzero_offset_guard] * (workers * parents)


@pytest.mark.parametrize("argument", ["offset", "limit", "order_by"])
def test_normalize_list_arguments_treats_unset_as_omitted(
    argument: str,
    arm_resource_budget: Callable[[object, ResourcePolicy], None],
) -> None:
    """UNSET is inactive for the argument, exactly like None."""
    context: dict[str, object] = {}
    info = SimpleNamespace(context=context, schema=None)
    arm_resource_budget(context, ResourcePolicy(max_list_rows=10))

    record = _normalize_list_arguments(
        "f",
        _as_strawberry_info(info),
        None,
        trusted_max_rows=False,
        **{argument: UNSET},
    )

    assert record == _ListArguments(
        offset=None,
        limit=None,
        order_by=None,
        order_by_supplied=False,
    )

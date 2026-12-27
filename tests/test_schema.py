"""Behavioral tests for ``DjangoSchema`` and its mutation execution context.

Construction and its refusals (extension entries, policies, incremental delivery,
generated names and name converters that clash), how a window locates an error, and
the chain-resolution rows a request cannot express.
The stream runner comparison needs a schema subclass that replaces the runner.
Consumer-visible policy enforcement and masking live in
``examples/fakeshop/test_query/test_resource_policy_api.py`` and
``examples/fakeshop/test_query/test_error_policy_api.py``.
"""

from __future__ import annotations

import asyncio
import inspect
from collections.abc import AsyncIterator, Callable, Iterator
from dataclasses import dataclass, field
from decimal import Decimal
from enum import Enum
from typing import TYPE_CHECKING, NoReturn, TypedDict
from unittest.mock import MagicMock, patch

import pytest
import strawberry
from apps.library.models import Branch, Shelf
from apps.scalars.models import ScalarSpecimen
from django import forms
from django.conf import settings as django_settings
from django.db.models import Model
from django_filters import CharFilter
from graphql import FieldNode, GraphQLError, NameNode, located_error
from graphql.execution import Executor
from graphql.execution.collect_fields import FieldDetails
from graphql.execution.executor import CollectedErrors
from graphql.pyutils import Path
from rest_framework import serializers
from strawberry import relay
from strawberry.exceptions import DuplicatedTypeName
from strawberry.extensions.base_extension import SchemaExtension
from strawberry.extensions.runner import SchemaExtensionsRunner
from strawberry.schema.config import StrawberryConfig
from strawberry.schema.name_converter import NameConverter
from strawberry.tools import merge_types
from strawberry.types import ExecutionContext as StrawberryExecutionContext
from strawberry.types import ExecutionResult
from strawberry.types.base import StrawberryObjectDefinition, StrawberryType
from typing_extensions import override

from django_strawberry_framework import (
    DjangoConnection,
    DjangoConnectionField,
    DjangoFormMutation,
    DjangoModelFormMutation,
    DjangoMutation,
    DjangoMutationField,
    DjangoType,
    SerializerMutation,
    finalize_django_types,
    strawberry_config,
)
from django_strawberry_framework.error_policy import ErrorPolicy
from django_strawberry_framework.exceptions import ConfigurationError
from django_strawberry_framework.extensions.error_policy import DjangoErrorPolicyExtension
from django_strawberry_framework.extensions.operation_state import operation_scope
from django_strawberry_framework.extensions.resource_policy import DjangoResourcePolicyExtension
from django_strawberry_framework.filters import FilterSet, RangeFilter
from django_strawberry_framework.filters.inputs import RangeInput
from django_strawberry_framework.management.commands.inspect_django_type import (
    _converter_type_name,
)
from django_strawberry_framework.optimizer import DjangoOptimizerExtension
from django_strawberry_framework.orders import OrderSet
from django_strawberry_framework.resource_policy import ResourcePolicy, bounded_rows
from django_strawberry_framework.schema import (
    DjangoMutationExecutionContext,
    DjangoSchema,
    _consumer_extension_entries,
)
from django_strawberry_framework.utils._narrowing import read_attr
from tests._idioms import (
    ModelSerializerBase,
    declare_django_type,
)

if TYPE_CHECKING:
    from strawberry.directive import StrawberryDirective


def _unchecked_entries(*entries: object) -> list[SchemaExtension]:
    """Hand ``DjangoSchema(extensions=...)`` entries its annotation refuses, for the refusal under test."""
    # basedpyright: trust boundary: hostile entries the schema's construction-time check refuses
    return list(entries)  # pyright: ignore[reportReturnType]


class CustomErrorPolicyExtension(DjangoErrorPolicyExtension):
    """A consumer subclass of the masking authority, which is not one."""


class CustomResourcePolicyExtension(DjangoResourcePolicyExtension):
    """A consumer subclass of the bounding authority, which is not one."""


#: Every marker extension that ran, in order, since a test last cleared it.
_MARKS: list[str] = []


class _MarkerExtension(SchemaExtension):
    """A consumer extension that records itself when its operation begins.

    The mark is the observation of which extensions ran the operation; neither
    enforcement authority is an entry.
    """

    mark = "accepted"

    @override
    def on_operation(self) -> Iterator[None]:
        """Record that this entry ran the operation."""
        _MARKS.append(self.mark)
        yield


@pytest.fixture(autouse=True)
def _clear_marks() -> Iterator[None]:
    """Start every test with no marks recorded."""
    _MARKS.clear()
    yield
    _MARKS.clear()


@strawberry.type
class DummyQuery:
    """A one-field root query the schema tests build their schemas around."""

    @strawberry.field
    def hello(self) -> str:
        return "world"


@strawberry.type
class _RowQuery:
    @strawberry.field
    def rows(self, info: strawberry.Info) -> list[str]:
        return list(bounded_rows(["a", "b", "c"], info, None))


@strawberry.type
class DummyMutation:
    """A one-field root mutation, for schemas that need a mutation type."""

    @strawberry.mutation
    def plain_mutation(self) -> str:
        return "plain"


def test_schema_init_with_none_and_iterable_extensions() -> None:
    schema_none = DjangoSchema(query=DummyQuery, extensions=None)
    assert schema_none.extensions == ()

    schema_tuple = DjangoSchema(query=DummyQuery, extensions=(_MarkerExtension,))
    assert schema_tuple.extensions == (_MarkerExtension,)

    def ext_gen() -> Iterator[type[_MarkerExtension]]:
        yield _MarkerExtension

    schema_gen = DjangoSchema(query=DummyQuery, extensions=ext_gen())
    assert schema_gen.extensions == (_MarkerExtension,)


def test_schema_init_with_none_execution_context_class_falls_back() -> None:
    schema = DjangoSchema(query=DummyQuery, execution_context_class=None)
    assert read_attr(schema, "execution_context_class") is DjangoMutationExecutionContext


def test_consumer_extension_entries_shapes() -> None:
    """What travels as configuration, and what is read once and folded into the schema's policy."""
    assert _consumer_extension_entries(None) == ([], None)
    assert _consumer_extension_entries([]) == ([], None)
    assert _consumer_extension_entries([_MarkerExtension]) == ([_MarkerExtension], None)
    assert _consumer_extension_entries([DjangoResourcePolicyExtension]) == ([], None)
    assert _consumer_extension_entries([DjangoErrorPolicyExtension]) == ([], None)
    assert _consumer_extension_entries([DjangoErrorPolicyExtension()]) == ([], None)
    assert _consumer_extension_entries([CustomResourcePolicyExtension]) == (
        [CustomResourcePolicyExtension],
        None,
    )

    entries, declared = _consumer_extension_entries(
        [_MarkerExtension, DjangoResourcePolicyExtension(policy=ResourcePolicy(max_list_rows=4))],
    )
    assert entries == [_MarkerExtension]
    assert declared == ResourcePolicy(max_list_rows=4)


@pytest.mark.parametrize(
    "entry",
    [CustomErrorPolicyExtension, CustomResourcePolicyExtension],
    ids=["error-subclass-class", "resource-subclass-class"],
)
def test_a_subclass_of_an_enforcement_extension_is_an_ordinary_entry(entry: object) -> None:
    """Only the exact class, or an exact instance of it, is read as configuration."""
    schema = DjangoSchema(query=DummyQuery, extensions=_unchecked_entries(entry))

    assert schema.extensions == (entry,)
    assert schema.execute_sync("{ hello }").data == {"hello": "world"}


def _field_node(name: str) -> FieldNode:
    """A selection of the root field ``name``."""
    return FieldNode(name=NameNode(value=name))


def test_marked_mutation_class_is_none_off_a_marked_root_mutation_field() -> None:
    schema = DjangoSchema(query=DummyQuery)
    graphql_schema = schema._schema

    ctx = DjangoMutationExecutionContext.__new__(DjangoMutationExecutionContext)
    ctx.schema = graphql_schema

    # A query field carries no marker
    query_type = graphql_schema.query_type
    assert query_type is not None
    assert (
        ctx._marked_mutation_class(query_type, [FieldDetails(_field_node("hello"), None)]) is None
    )

    # Schema with mutation
    schema_with_mut = DjangoSchema(query=DummyQuery, mutation=DummyMutation)
    ctx_mut = DjangoMutationExecutionContext.__new__(DjangoMutationExecutionContext)
    ctx_mut.schema = schema_with_mut._schema
    mut_type = schema_with_mut._schema.mutation_type
    assert mut_type is not None

    # Introspection field (__typename)
    assert (
        ctx_mut._marked_mutation_class(
            mut_type,
            [FieldDetails(_field_node("__typename"), None)],
        )
        is None
    )

    # Plain strawberry mutation (unmarked)
    assert (
        ctx_mut._marked_mutation_class(
            mut_type,
            [FieldDetails(_field_node("plainMutation"), None)],
        )
        is None
    )

    # A name the mutation root does not define
    assert (
        ctx_mut._marked_mutation_class(
            mut_type,
            [FieldDetails(_field_node("doesNotExist"), None)],
        )
        is None
    )


def test_schema_policy_resolution_and_validation() -> None:
    s1 = DjangoSchema(
        query=DummyQuery,
        resource_policy={"max_depth": 10},
        error_policy={"enabled": False},
    )
    assert s1.resource_policy.max_depth == 10
    assert s1.error_policy.enabled is False

    rp = ResourcePolicy(max_depth=12)
    ep = ErrorPolicy(enabled=True, message="Custom error")
    s2 = DjangoSchema(query=DummyQuery, resource_policy=rp, error_policy=ep)
    assert s2.resource_policy.max_depth == 12
    assert s2.error_policy.message == "Custom error"

    with pytest.raises(ConfigurationError):
        DjangoSchema(query=DummyQuery, resource_policy={"max_depth": -5})

    with pytest.raises(ConfigurationError):
        DjangoSchema(query=DummyQuery, error_policy={"enabled": "invalid"})


class _RaisingResolutionFactory:
    """An extension factory that fails when an operation resolves its entries."""

    def __call__(self) -> SchemaExtension:
        """Fail resolution the way consumer code fails."""
        raise RuntimeError("resolution-secret")


class _RaisingInitExtension(SchemaExtension):
    """An extension class whose construction fails at resolution."""

    def __init__(self) -> None:
        """Fail before any hook can run."""
        super().__init__()
        raise RuntimeError("init-secret")


class _FlakyResolutionFactory:
    """A factory that resolves once, then fails from the next operation on."""

    def __init__(self) -> None:
        """Start with a clean resolution record."""
        self.calls = 0

    def __call__(self) -> SchemaExtension:
        """Resolve the first operation, then fail like a runtime state change."""
        self.calls += 1
        if self.calls > 1:
            raise RuntimeError("resolution-secret")
        return SchemaExtension()


def _assert_masked_resolution(result: ExecutionResult) -> None:
    """Name the one masked shape a resolution failure reaches the client as."""
    assert result.data is None
    assert result.errors is not None
    assert len(result.errors) == 1
    error = result.errors[0]
    assert error.message == "An unexpected error occurred."
    assert set(error.extensions or {}) == {"correlationId"}
    assert "secret" not in str(error)


def test_a_raising_extension_factory_is_masked_on_execute_sync() -> None:
    """Strawberry resolves entries before its lifecycle, so the schema masks the escape."""
    schema = DjangoSchema(query=DummyQuery, extensions=[_RaisingResolutionFactory()])
    result = schema.execute_sync("{ hello }")
    _assert_masked_resolution(result)


def test_a_raising_extension_class_init_is_masked_on_execute_sync() -> None:
    """A class entry is constructed at resolution, on the same masked seam."""
    schema = DjangoSchema(query=DummyQuery, extensions=[_RaisingInitExtension])
    result = schema.execute_sync("{ hello }")
    _assert_masked_resolution(result)
    assert "init-secret" not in str(result.errors)


@pytest.mark.asyncio
async def test_a_raising_extension_factory_is_masked_on_execute() -> None:
    """The async entry point masks a resolution escape exactly as the sync one does."""
    schema = DjangoSchema(query=DummyQuery, extensions=[_RaisingResolutionFactory()])
    result = await schema.execute("{ hello }")
    _assert_masked_resolution(result)


@pytest.mark.asyncio
async def test_a_raising_extension_factory_is_one_masked_stream_frame() -> None:
    """A stream setup escape becomes one masked frame, never a bare exception."""
    schema = DjangoSchema(query=DummyQuery, extensions=[_RaisingResolutionFactory()])
    frames = [frame async for frame in await schema.stream("{ hello }")]
    assert len(frames) == 1
    frame = frames[0]
    assert isinstance(frame, ExecutionResult)
    _assert_masked_resolution(frame)


@pytest.mark.asyncio
async def test_a_raising_extension_factory_is_one_masked_subscribe_frame() -> None:
    """``subscribe`` rides ``stream``, so its setup escape is the same one frame."""

    @strawberry.type
    class _Subscription:
        @strawberry.subscription
        async def count(self) -> AsyncIterator[int]:
            yield 1

    schema = DjangoSchema(
        query=DummyQuery,
        subscription=_Subscription,
        extensions=[_RaisingResolutionFactory()],
    )
    frames = [frame async for frame in await schema.subscribe("subscription { count }")]
    assert len(frames) == 1
    _assert_masked_resolution(frames[0])


def test_a_factory_that_fails_only_at_runtime_is_masked_from_that_operation_on() -> None:
    """A factory that resolved one operation is masked, not escaped, once it starts failing."""
    schema = DjangoSchema(query=DummyQuery, extensions=[_FlakyResolutionFactory()])
    first = schema.execute_sync("{ hello }")
    assert first.data == {"hello": "world"}
    assert not first.errors
    _assert_masked_resolution(schema.execute_sync("{ hello }"))


def test_resolution_failure_still_escapes_under_debug(monkeypatch: pytest.MonkeyPatch) -> None:
    """``DEBUG`` is the documented pass-through: development keeps the real exception."""
    monkeypatch.setattr(django_settings, "DEBUG", True)
    schema = DjangoSchema(query=DummyQuery, extensions=[_RaisingResolutionFactory()])
    with pytest.raises(RuntimeError, match="resolution-secret"):
        schema.execute_sync("{ hello }")


def test_resolution_failure_still_escapes_when_the_policy_is_disabled() -> None:
    """An opted-out deployment owns its masking, so the escape stays an escape."""
    schema = DjangoSchema(
        query=DummyQuery,
        extensions=[_RaisingResolutionFactory()],
        error_policy={"enabled": False},
    )
    with pytest.raises(RuntimeError, match="resolution-secret"):
        schema.execute_sync("{ hello }")


@pytest.mark.asyncio
@pytest.mark.parametrize("entry_point", ["execute", "stream"])
async def test_resolution_failure_still_escapes_async_when_the_policy_is_disabled(
    entry_point: str,
) -> None:
    """The opt-out holds on both async entry points; ``stream`` raises before any frame."""
    schema = DjangoSchema(
        query=DummyQuery,
        extensions=[_RaisingResolutionFactory()],
        error_policy={"enabled": False},
    )
    run = schema.execute if entry_point == "execute" else schema.stream
    with pytest.raises(RuntimeError, match="resolution-secret"):
        _ = await run("{ hello }")


@pytest.mark.asyncio
@pytest.mark.parametrize("entry_point", ["execute_sync", "execute", "stream"])
async def test_an_escaping_resolution_failure_keeps_the_cause_it_was_raised_with(
    entry_point: str,
) -> None:
    """The pass-through hands on the entry's own exception, chain included, as upstream does."""
    missing = KeyError("TRACING_URL")

    def _factory() -> SchemaExtension:
        raise RuntimeError("tracing is not configured") from missing

    schema = DjangoSchema(
        query=DummyQuery,
        extensions=[_factory],
        error_policy={"enabled": False},
    )

    async def _run() -> object:
        if entry_point == "execute_sync":
            return schema.execute_sync("{ hello }")
        return await (schema.execute if entry_point == "execute" else schema.stream)("{ hello }")

    with pytest.raises(RuntimeError, match="tracing is not configured") as raised:
        _ = await _run()

    assert raised.value.__cause__ is missing


def test_a_deliberate_graphql_error_from_resolution_still_escapes() -> None:
    """A ``GraphQLError`` is written for the client and travels unchanged."""

    class _DeliberateFactory:
        def __call__(self) -> SchemaExtension:
            raise GraphQLError("written for the client")

    schema = DjangoSchema(query=DummyQuery, extensions=[_DeliberateFactory()])
    with pytest.raises(GraphQLError, match="written for the client"):
        schema.execute_sync("{ hello }")


@pytest.mark.asyncio
async def test_cancellation_of_execute_is_not_masked_as_a_resolution_failure() -> None:
    """A cancelled operation stays cancelled; the escape seam never answers it."""

    @strawberry.type
    class _ParkingQuery:
        @strawberry.field
        async def park(self) -> str:
            await asyncio.Event().wait()
            return "unreachable"  # pragma: no cover

    schema = DjangoSchema(query=_ParkingQuery)
    task = asyncio.create_task(schema.execute("{ park }"))
    await asyncio.sleep(0.05)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task


#: A root mutation field's execution path, for the windows that forward it upstream.
_MUTATION_ROOT_PATH = Path(None, "mutation", "Mutation")


def _assert_located_crash(error: GraphQLError, message: str) -> None:
    """``error`` is the plain exception that crashed the window, located at its field."""
    assert error.path == ["mutation"]
    assert error.message == message
    assert isinstance(error.original_error, RuntimeError)
    assert error.__cause__ is error.original_error


@pytest.mark.django_db
def test_an_exception_escaping_the_sync_window_is_located_at_its_field() -> None:
    """An exception graphql-core did not locate leaves the sync window located at its field."""

    class DummyMutationCls:
        _mutation_meta = MagicMock(model=None)

    ctx = DjangoMutationExecutionContext.__new__(DjangoMutationExecutionContext)
    mutation_type = MagicMock()
    ctx.schema = MagicMock(mutation_type=mutation_type)
    ctx.collected_errors = CollectedErrors()

    with (
        patch.object(ctx, "_marked_mutation_class", return_value=DummyMutationCls),
        patch.object(
            Executor,
            "execute_field",
            side_effect=RuntimeError("sync field crash"),
        ),
        pytest.raises(GraphQLError) as raised,
    ):
        ctx.execute_field(
            mutation_type,
            None,
            [FieldDetails(_field_node("mutation"), None)],
            _MUTATION_ROOT_PATH,
            None,
        )

    _assert_located_crash(raised.value, "sync field crash")


@pytest.mark.django_db
def test_an_error_located_inside_the_window_leaves_it_as_itself() -> None:
    """The window adds nothing to an error naming its field: no new path and no new cause."""

    class DummyMutationCls:
        _mutation_meta = MagicMock(model=None)

    ctx = DjangoMutationExecutionContext.__new__(DjangoMutationExecutionContext)
    mutation_type = MagicMock()
    ctx.schema = MagicMock(mutation_type=mutation_type)
    ctx.collected_errors = CollectedErrors()
    crash = RuntimeError("nested field crash")
    located = located_error(crash, [_field_node("name")], ["mutation", "node", "name"])

    with (
        patch.object(ctx, "_marked_mutation_class", return_value=DummyMutationCls),
        patch.object(Executor, "execute_field", side_effect=located),
        pytest.raises(GraphQLError) as raised,
    ):
        ctx.execute_field(
            mutation_type,
            None,
            [FieldDetails(_field_node("mutation"), None)],
            _MUTATION_ROOT_PATH,
            None,
        )

    assert raised.value is located
    assert located.path == ["mutation", "node", "name"]
    assert located.original_error is crash
    assert located.__cause__ is None


@pytest.mark.asyncio
@pytest.mark.django_db(transaction=True)
async def test_an_exception_escaping_the_async_window_is_located_at_its_field() -> None:
    """An exception graphql-core did not locate leaves the async window located at its field."""

    class DummyMutationCls:
        _mutation_meta = MagicMock(model=None)

    ctx = DjangoMutationExecutionContext.__new__(DjangoMutationExecutionContext)
    mutation_type = MagicMock()
    ctx.schema = MagicMock(mutation_type=mutation_type)
    ctx.collected_errors = CollectedErrors()

    async def async_failing_resolve(*_args: object, **_kwargs: object) -> NoReturn:
        raise RuntimeError("async field crash")

    with (
        patch.object(ctx, "_marked_mutation_class", return_value=DummyMutationCls),
        patch.object(
            Executor,
            "execute_field",
            return_value=async_failing_resolve(),
        ),
    ):
        pending = ctx.execute_field(
            mutation_type,
            None,
            [FieldDetails(_field_node("mutation"), None)],
            _MUTATION_ROOT_PATH,
            None,
        )
        assert inspect.isawaitable(pending)
        with pytest.raises(GraphQLError) as raised:
            await pending

    _assert_located_crash(raised.value, "async field crash")


def test_get_extensions_gives_an_unrelated_factory_both_package_authorities() -> None:
    """The control: an ordinary consumer factory runs between the two authorities."""

    def unrelated_factory() -> _MarkerExtension:
        return _MarkerExtension()

    schema = DjangoSchema(query=DummyQuery, extensions=[unrelated_factory])
    resolved = schema.get_extensions(sync=True)

    assert [type(entry).__name__ for entry in resolved] == [
        "DjangoErrorPolicyExtension",
        "_MarkerExtension",
        "DjangoResourcePolicyExtension",
        "_OperationModeMarker",
    ]


def test_get_extensions_resolves_one_authority_of_each_kind_for_a_bare_class_entry() -> None:
    """A bare class entry declares the automatic extension, so it is not a second one."""
    schema = DjangoSchema(query=DummyQuery, extensions=[DjangoResourcePolicyExtension])
    resolved = schema.get_extensions(sync=True)

    assert schema.extensions == ()
    assert sum(isinstance(e, DjangoResourcePolicyExtension) for e in resolved) == 1
    assert sum(isinstance(e, DjangoErrorPolicyExtension) for e in resolved) == 1


def test_get_extensions_sync_and_async() -> None:
    schema = DjangoSchema(query=DummyQuery)
    sync_exts = schema.get_extensions(sync=True)
    async_exts = schema.get_extensions(sync=False)
    assert sum(isinstance(e, DjangoErrorPolicyExtension) for e in sync_exts) == 1
    assert sum(isinstance(e, DjangoResourcePolicyExtension) for e in sync_exts) == 1
    assert sum(isinstance(e, DjangoErrorPolicyExtension) for e in async_exts) == 1
    assert sum(isinstance(e, DjangoResourcePolicyExtension) for e in async_exts) == 1


class _PolicyKeyword(TypedDict, total=False):
    """The one policy keyword a row hands ``DjangoSchema``, keyed by the attribute it lands on."""

    resource_policy: ResourcePolicy
    error_policy: ErrorPolicy


@pytest.mark.parametrize(
    "row",
    [
        {"resource_policy": ResourcePolicy(max_list_rows=7)},
        {"error_policy": ErrorPolicy(message="masked")},
    ],
    ids=["resource", "error"],
)
def test_a_schema_policy_attribute_is_read_only(row: _PolicyKeyword) -> None:
    """The attribute answers the resolved policy and refuses assignment."""
    [(attribute, policy)] = row.items()
    schema = DjangoSchema(query=DummyQuery, **row)

    assert read_attr(schema, attribute) == policy
    with pytest.raises(AttributeError):
        setattr(schema, attribute, policy)


@strawberry.type
class _BoundedRowQuery:
    """One field whose rows are bounded by whatever policy the operation armed."""

    @strawberry.field
    def rows(self, info: strawberry.Info) -> list[str]:
        return list(bounded_rows(["a", "b", "c"], info, None))


def test_a_policy_declared_by_an_entry_and_by_the_argument_is_refused() -> None:
    """Two declarations of one ceiling are a configuration with two answers."""
    with pytest.raises(ConfigurationError, match="declared twice"):
        DjangoSchema(
            query=DummyQuery,
            extensions=[DjangoResourcePolicyExtension(policy=ResourcePolicy(max_list_rows=5))],
            resource_policy=ResourcePolicy(max_list_rows=3),
        )


def test_two_entries_declaring_a_policy_of_their_own_are_refused() -> None:
    """Two entries carrying a policy are the same two answers, spelled differently."""
    with pytest.raises(ConfigurationError, match="two resource-policy"):
        DjangoSchema(
            query=DummyQuery,
            extensions=[
                DjangoResourcePolicyExtension(policy=ResourcePolicy(max_list_rows=5)),
                DjangoResourcePolicyExtension(policy=ResourcePolicy(max_list_rows=3)),
            ],
        )


@pytest.mark.parametrize(
    "config_factory",
    [StrawberryConfig, strawberry_config],
    ids=["StrawberryConfig", "strawberry_config"],
)
@pytest.mark.parametrize("with_mutation", [False, True], ids=["query-only", "with-mutation"])
def test_incremental_execution_is_refused_at_construction(
    config_factory: Callable[..., StrawberryConfig],
    *,
    with_mutation: bool,
) -> None:
    """Incremental delivery serves frames outside the one response every guarantee holds for.

    Refused for every schema shape, not only one exposing mutations: a deferred
    query payload escapes masking and the resource bounds as surely as a
    deferred mutation payload escapes its transaction. Both spellings of the
    config are refused, since ``strawberry_config()`` forwards the flag verbatim.
    """
    config = config_factory(enable_experimental_incremental_execution=True)
    with pytest.raises(ConfigurationError, match="enable_experimental_incremental_execution"):
        DjangoSchema(
            query=DummyQuery,
            mutation=DummyMutation if with_mutation else None,
            config=config,
        )


@pytest.mark.parametrize(
    "config",
    [None, strawberry_config(), StrawberryConfig(enable_experimental_incremental_execution=False)],
    ids=["no-config", "strawberry_config", "flag-off"],
)
def test_a_config_without_incremental_execution_constructs(
    config: StrawberryConfig | None,
) -> None:
    """The refusal reads the flag alone: an omitted config or one with the flag off is accepted."""
    schema = DjangoSchema(query=DummyQuery, config=config)

    assert not schema.config.enable_experimental_incremental_execution


def test_a_policy_declared_by_an_entry_becomes_the_schemas_own() -> None:
    """An entry declaring a policy is read once, where it is accepted, and folded in.

    Keeping the entry would leave the object a resolver reaches through
    ``info.schema.extensions`` deciding what the next request is bounded by;
    dropping what it declared would answer the deployment with a ceiling it did
    not choose. The schema's policy takes the declaration and the entry does not travel.
    """
    schema = DjangoSchema(
        query=_BoundedRowQuery,
        extensions=[DjangoResourcePolicyExtension(policy=ResourcePolicy(max_list_rows=1))],
    )

    assert schema.extensions == ()
    assert schema.resource_policy.max_list_rows == 1
    assert schema.execute_sync("{ rows }").data == {"rows": ["a"]}


class _SlottedFactory:
    """A valid extension factory whose layout admits no weak reference.

    ``__slots__`` without ``__weakref__`` is an ordinary, supported way to write
    a callable, and Strawberry runs one exactly as it runs any other factory.
    Refusing it would be refusing a memory layout rather than a configuration.
    """

    __slots__ = ()

    def __call__(self) -> _MarkerExtension:
        return _MarkerExtension()


class _WeakReferenceableFactory:
    """The control: the same factory, with the layout a weak reference can be taken of."""

    def __call__(self) -> _MarkerExtension:
        return _MarkerExtension()


@pytest.mark.parametrize(
    "factory",
    [_SlottedFactory, _WeakReferenceableFactory],
    ids=["slotted-callable", "weak-referenceable-control"],
)
def test_a_slotted_callable_factory_is_accepted_and_runs(
    factory: type[_SlottedFactory | _WeakReferenceableFactory],
) -> None:
    """A callable factory works whatever its object layout is.

    Strawberry accepts either one, so a schema that refused the slotted form
    would be refusing a configuration for a reason that has nothing to do with
    what runs the operation. Both build the extension per operation and both
    run it.
    """
    schema = DjangoSchema(
        query=_RowQuery,
        resource_policy=ResourcePolicy(max_list_rows=1),
        extensions=[factory()],
    )

    assert schema.execute_sync("{ rows }").data == {"rows": ["a"]}
    assert _MARKS == ["accepted"]


@pytest.mark.parametrize(
    "entry",
    [(), "DjangoResourcePolicyExtension", 7],
    ids=["a-tuple", "a-name", "a-number"],
)
def test_an_extension_entry_strawberry_could_not_resolve_is_refused(entry: object) -> None:
    """Acceptance is per entry, and the one reason to refuse one is resolution.

    Strawberry resolves an entry as itself when it is an extension instance and
    by CALLING it otherwise, so a class, an instance and a factory are the three
    shapes that work. A builtin value is none of them and fails at the first
    operation, deep inside the engine, on a schema the deployment already
    started; the refusal names it where it was supplied instead.
    """
    with pytest.raises(ConfigurationError, match="is none of those"):
        DjangoSchema(query=DummyQuery, extensions=_unchecked_entries(entry))


# ---------------------------------------------------------------------------
# The resolved chain
# ---------------------------------------------------------------------------


def _narrow_resource_factory() -> DjangoResourcePolicyExtension:
    """A factory producing a resource extension with a bound of its own."""
    return DjangoResourcePolicyExtension(policy=ResourcePolicy(max_aliases=1))


_SHARED_MARKER_EXTENSION = _MarkerExtension()


def _first_error_factory() -> DjangoErrorPolicyExtension:
    """A factory producing a masking extension for the operation."""
    return DjangoErrorPolicyExtension()


def _fresh_marker_factory() -> _MarkerExtension:
    """The supported consumer spelling: a new extension per operation."""
    return _MarkerExtension()


def _singleton_marker_factory() -> _MarkerExtension:
    """The documented shared-instance spelling: one object, returned every time."""
    return _SHARED_MARKER_EXTENSION


class _BoundMethodMarkerFactory:
    """The bound-method spelling, for an extension that is not an authority."""

    def build(self) -> _MarkerExtension:
        """Build this owner's consumer extension, fresh per operation."""
        return _MarkerExtension()


_SHARED_OPTIMIZER_EXTENSION = DjangoOptimizerExtension()


def _optimizer_singleton_factory() -> DjangoOptimizerExtension:
    """The optimizer's own documented spelling, whose cache is deliberately shared."""
    return _SHARED_OPTIMIZER_EXTENSION


def test_a_factory_entries_own_policy_configures_nothing_under_a_django_schema() -> None:
    """Every pass, the pre-parse token scan included, runs under the schema's policy.

    A six-token document passes the schema's wider bound although the entry's own
    policy admits five; on a plain ``strawberry.Schema`` the same entry refuses it.
    """
    document = "{ hello hello hello hello }"

    def narrow_entry() -> DjangoResourcePolicyExtension:
        return DjangoResourcePolicyExtension(policy=ResourcePolicy(max_document_tokens=5))

    schema = DjangoSchema(
        query=DummyQuery,
        resource_policy=ResourcePolicy(max_document_tokens=50),
        extensions=[narrow_entry],
    )
    plain = strawberry.Schema(query=DummyQuery, extensions=[narrow_entry])

    assert schema.execute_sync(document).data == {"hello": "world"}
    refused = plain.execute_sync(document)
    assert refused.data is None
    assert refused.errors is not None
    assert [error.extensions for error in refused.errors] == [
        {
            "code": "RESOURCE_LIMIT_EXCEEDED",
            "bound": "max_document_tokens",
            "limit": 5,
            "charged": 6,
        },
    ]


def test_a_resource_policy_that_is_no_policy_is_refused_at_construction() -> None:
    """``resource_policy=`` takes a ``ResourcePolicy`` or a mapping, nothing else."""
    with pytest.raises(ConfigurationError, match="resource policy must be a ResourcePolicy"):
        DjangoSchema(query=DummyQuery, resource_policy=MagicMock())


def test_an_error_policy_that_is_no_policy_is_refused_at_construction() -> None:
    """``error_policy=`` takes an ``ErrorPolicy`` or a mapping, nothing else."""
    with pytest.raises(ConfigurationError, match="error policy must be an ErrorPolicy"):
        DjangoSchema(query=DummyQuery, error_policy=MagicMock())


@pytest.mark.parametrize(
    "entry",
    [_narrow_resource_factory, _first_error_factory],
    ids=["resource-factory", "error-factory"],
)
def test_a_factory_producing_an_enforcement_extension_is_an_ordinary_entry(
    entry: object,
) -> None:
    """A factory's member runs between the schema's own two authorities."""
    schema = DjangoSchema(query=DummyQuery, extensions=_unchecked_entries(entry))

    assert len(schema.get_extensions(sync=True)) == 4
    assert schema.execute_sync("{ hello }").data == {"hello": "world"}


@pytest.mark.parametrize(
    "entry",
    [
        _MarkerExtension,
        _fresh_marker_factory,
        _singleton_marker_factory,
        _BoundMethodMarkerFactory().build,
        _optimizer_singleton_factory,
    ],
    ids=[
        "class",
        "fresh-factory",
        "singleton-factory",
        "bound-method",
        "optimizer-singleton-factory",
    ],
)
def test_every_supported_entry_spelling_still_resolves_into_one_chain(entry: object) -> None:
    """Every supported consumer spelling still runs.

    A class, a module-level function, a factory handing back one shared object
    and the optimizer's own documented singleton-in-a-factory are configurations
    rather than defects.
    Each resolves between exactly one masking authority and exactly one resource
    authority, both of which are the schema's.
    """
    schema = DjangoSchema(query=DummyQuery, extensions=_unchecked_entries(entry))
    resolved = schema.get_extensions(sync=True)

    assert schema.execute_sync("{ hello }").data == {"hello": "world"}
    assert sum(isinstance(e, DjangoErrorPolicyExtension) for e in resolved) == 1
    assert sum(isinstance(e, DjangoResourcePolicyExtension) for e in resolved) == 1
    assert len(resolved) == 4


class _UpstreamRunnerSchema(DjangoSchema):
    """A subclass that opts out of the package's runner, and of what depends on it.

    Both overrides are needed together. Every extension ``DjangoSchema`` installs
    reads its request through the operation state the package's runner binds, so
    a subclass that swapped only the runner would have stripped those extensions
    of their context while still running them; a subclass that meant to use
    upstream's machinery replaces both halves.
    """

    @override
    def create_extensions_runner(
        self,
        execution_context: StrawberryExecutionContext,
        extensions: list[SchemaExtension],
    ) -> SchemaExtensionsRunner:
        """Build the plain upstream runner, as such a subclass may."""
        return SchemaExtensionsRunner(
            execution_context=execution_context,
            extensions=extensions,
        )

    @override
    def get_extensions(self, sync: bool = False) -> list[SchemaExtension]:
        """Run no extension, so nothing in the operation needs the package's runner."""
        return []


@pytest.mark.asyncio
@pytest.mark.parametrize("managed", [True, False])
async def test_only_the_package_runner_binds_a_stream_operation(*, managed: bool) -> None:
    """A foreign runner has no package operation to bind on resume."""

    @strawberry.type
    class Query:
        @strawberry.field
        def bound(self) -> bool:
            return operation_scope() is not None

    schema = (DjangoSchema if managed else _UpstreamRunnerSchema)(query=Query)
    stream = await schema.stream("{ bound }")
    frames = [frame async for frame in stream]
    assert len(frames) == 1
    assert isinstance(frames[0], ExecutionResult)
    assert frames[0].errors is None
    assert frames[0].data == {"bound": managed}
    assert operation_scope() is None


# ---------------------------------------------------------------------------
# Generated type-name clashes are per schema; DjangoSchema names their sources.
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class _ClashSide:
    """One declaration's half of a generated type-name clash: its root fields.

    ``query`` maps a root field name to its ``(annotation, field)`` pair (the root is
    built with ``type(...)`` because ``from __future__ import annotations`` would leave a
    class-body annotation naming a function local unresolved); ``mutation`` maps a root
    mutation name to its field.
    """

    query: dict[str, tuple[object, object]]
    mutation: dict[str, object] = field(default_factory=dict[str, object])


def _roots(*sides: _ClashSide) -> tuple[type, type | None]:
    """Return the query root, and the mutation root when any, serving every side given."""
    query_fields = {name: pair for side in sides for name, pair in side.query.items()}
    query = strawberry.type(
        type(
            "Query",
            (),
            {
                "__annotations__": {name: pair[0] for name, pair in query_fields.items()},
                **{name: pair[1] for name, pair in query_fields.items()},
            },
        ),
    )
    mutation_fields = {name: value for side in sides for name, value in side.mutation.items()}
    if not mutation_fields:
        return query, None
    return query, strawberry.type(type("Mutation", (), mutation_fields))


def _node(
    name: str,
    model: type[Model],
    fields: tuple[str, ...],
    **meta: object,
) -> type[DjangoType]:
    """Declare a relay ``DjangoType`` over ``model`` with ``meta`` added to its ``Meta``."""
    body = {
        "model": model,
        "fields": fields,
        "interfaces": (relay.Node,),
        **meta,
    }
    return declare_django_type(name, {"Meta": type("Meta", (), body)})


def _connection(name: str, node: type[DjangoType]) -> dict[str, tuple[object, object]]:
    """Return one connection root field over ``node``."""
    return {name: (DjangoConnection[node], DjangoConnectionField(node))}


def _set_member_split() -> tuple[_ClashSide, _ClashSide]:
    """``BookFilter`` + ``set_code`` and ``BookFilterSet`` + ``code`` spell one bag name."""

    class BookFilter(FilterSet):
        set_code = CharFilter(field_name="name")

        class Meta:
            model = Branch
            fields = []

    class BookFilterSet(FilterSet):
        code = RangeFilter(field_name="topic")

        class Meta:
            model = Shelf
            fields = []

    branches = _node("BranchNode", Branch, ("id", "name"), filterset_class=BookFilter)
    shelves = _node("ShelfNode", Shelf, ("id", "code"), filterset_class=BookFilterSet)
    return (
        _ClashSide(_connection("branches", branches)),
        _ClashSide(_connection("shelves", shelves)),
    )


def _range_split() -> tuple[_ClashSide, _ClashSide]:
    """The ``set_code`` / ``code`` split, its bags embedding an ``Int`` and a ``String`` range."""

    class BookFilter(FilterSet):
        set_code = RangeFilter(field_name="id")

        class Meta:
            model = Branch
            fields = []

    class BookFilterSet(FilterSet):
        code = RangeFilter(field_name="code")

        class Meta:
            model = Shelf
            fields = []

    branches = _node("BranchNode", Branch, ("id", "name"), filterset_class=BookFilter)
    shelves = _node("ShelfNode", Shelf, ("id", "code"), filterset_class=BookFilterSet)
    return (
        _ClashSide(_connection("branches", branches)),
        _ClashSide(_connection("shelves", shelves)),
    )


def _root_and_bag() -> tuple[_ClashSide, _ClashSide]:
    """FilterSet ``BookFilterSetFilter``'s root and ``BookFilter.set``'s bag share a name."""

    class BookFilter(FilterSet):
        set = CharFilter(field_name="name")

        class Meta:
            model = Branch
            fields = []

    class BookFilterSetFilter(FilterSet):
        code = CharFilter(field_name="code")

        class Meta:
            model = Shelf
            fields = []

    branches = _node("BranchNode", Branch, ("id", "name"), filterset_class=BookFilter)
    shelves = _node("ShelfNode", Shelf, ("id", "code"), filterset_class=BookFilterSetFilter)
    return (
        _ClashSide(_connection("branches", branches)),
        _ClashSide(_connection("shelves", shelves)),
    )


def _filter_and_order_root() -> tuple[_ClashSide, _ClashSide]:
    """A FilterSet and an OrderSet both named ``Foo`` both mint ``FooInputType``."""

    class Foo(FilterSet):
        name = CharFilter(field_name="name")

        class Meta:
            model = Branch
            fields = []

    # The order side's class is declared under the very name the filter side's holds.
    foo_order = type(
        "Foo",
        (OrderSet,),
        {
            "__module__": Foo.__module__,
            "__qualname__": Foo.__qualname__,
            "Meta": type("Meta", (), {"model": Shelf, "fields": ["code"]}),
        },
    )
    branches = _node("BranchNode", Branch, ("id", "name"), filterset_class=Foo)
    shelves = _node("ShelfNode", Shelf, ("id", "code"), orderset_class=foo_order)
    return (
        _ClashSide(_connection("branches", branches)),
        _ClashSide(_connection("shelves", shelves)),
    )


def _model_input_mutation() -> dict[str, object]:
    """Return a ``DjangoMutation`` creating a ``Shelf`` from ``code`` and ``topic``."""

    class CreateShelfFromCodeAndTopic(DjangoMutation):
        class Meta:
            model = Shelf
            operation = "create"
            fields = ("code", "topic")
            permission_classes = []

    return {"create_shelf": DjangoMutationField(CreateShelfFromCodeAndTopic)}


def _write_roots() -> dict[str, tuple[object, object]]:
    """Declare the primary types the write flavors resolve, and a query root over them."""
    shelves = _node("ShelfNode", Shelf, ("id", "code", "topic"))
    _node("BranchNode", Branch, ("id", "name", "city"))
    return _connection("shelves", shelves)


def _model_and_form_input() -> tuple[_ClashSide, _ClashSide]:
    """A model input narrowed to ``(code, topic)`` and a ``ModelForm`` named ``ShelfCodeTopic``."""
    query = _write_roots()

    class ShelfCodeTopic(forms.ModelForm[Branch]):
        class Meta:
            model = Branch
            fields = ("name", "city")

    class CreateBranchViaForm(DjangoModelFormMutation):
        class Meta:
            form_class = ShelfCodeTopic
            operation = "create"
            permission_classes = []

    return (
        _ClashSide(query, _model_input_mutation()),
        _ClashSide(query, {"create_branch": DjangoMutationField(CreateBranchViaForm)}),
    )


def _model_and_serializer_input() -> tuple[_ClashSide, _ClashSide]:
    """A model input narrowed to ``(code, topic)`` and a serializer named ``ShelfCodeTopic``."""
    query = _write_roots()

    class ShelfCodeTopic(ModelSerializerBase[Branch]):
        class Meta:
            model = Branch
            fields = ("name", "city")

    class CreateBranchViaSerializer(SerializerMutation):
        class Meta:
            serializer_class = ShelfCodeTopic
            operation = "create"
            permission_classes = []

    return (
        _ClashSide(query, _model_input_mutation()),
        _ClashSide(query, {"create_branch": DjangoMutationField(CreateBranchViaSerializer)}),
    )


_LOCALS = "tests.test_schema.{}.<locals>.{}"

# One row per way two declarations derive one generated input name: the builder, the
# clashing name, and the message ``DjangoSchema`` restates Strawberry's refusal with.
_GENERATED_NAME_CLASHES = [
    pytest.param(
        _set_member_split,
        "BookFilterSetCodeFilterInputType",
        "by FilterSet {} member 'set_code' and by FilterSet {} member 'code'".format(
            _LOCALS.format("_set_member_split", "BookFilter"),
            _LOCALS.format("_set_member_split", "BookFilterSet"),
        ),
        "A member's nested input name joins the set name and the member's PascalCase stem, "
        "so another set/member split, or one set name in two modules, spells the same name.",
        id="set-member-split",
    ),
    pytest.param(
        _range_split,
        "BookFilterSetCodeFilterInputType",
        "by FilterSet {} member 'set_code' and by FilterSet {} member 'code'".format(
            _LOCALS.format("_range_split", "BookFilter"),
            _LOCALS.format("_range_split", "BookFilterSet"),
        ),
        "A member's nested input name joins the set name and the member's PascalCase stem, "
        "so another set/member split, or one set name in two modules, spells the same name.",
        id="range-split",
    ),
    pytest.param(
        _root_and_bag,
        "BookFilterSetFilterInputType",
        "by FilterSet {} and by FilterSet {} member 'set'".format(
            _LOCALS.format("_root_and_bag", "BookFilterSetFilter"),
            _LOCALS.format("_root_and_bag", "BookFilter"),
        ),
        "A root input's name (its declaration's name plus a suffix) equals a nested input's "
        "name (a set name, a member stem and a suffix).",
        id="root-and-bag",
    ),
    pytest.param(
        _filter_and_order_root,
        "FooInputType",
        "by FilterSet {} and by OrderSet {}".format(
            _LOCALS.format("_filter_and_order_root", "Foo"),
            _LOCALS.format("_filter_and_order_root", "Foo"),
        ),
        "Both are root inputs, each named from its declaration's name (a set, model, form or "
        "serializer class) plus a suffix, and the two derivations meet.",
        id="filter-and-order-root",
    ),
    pytest.param(
        _model_and_form_input,
        "ShelfCodeTopicInput",
        "by the input of {} and by the input of {}".format(
            _LOCALS.format("_model_input_mutation", "CreateShelfFromCodeAndTopic"),
            _LOCALS.format("_model_and_form_input", "CreateBranchViaForm"),
        ),
        "Both are root inputs, each named from its declaration's name (a set, model, form or "
        "serializer class) plus a suffix, and the two derivations meet.",
        id="model-and-form-input",
    ),
    pytest.param(
        _model_and_serializer_input,
        "ShelfCodeTopicInput",
        "by the input of {} and by the input of {}".format(
            _LOCALS.format("_model_input_mutation", "CreateShelfFromCodeAndTopic"),
            _LOCALS.format("_model_and_serializer_input", "CreateBranchViaSerializer"),
        ),
        "Both are root inputs, each named from its declaration's name (a set, model, form or "
        "serializer class) plus a suffix, and the two derivations meet.",
        id="model-and-serializer-input",
    ),
]


# The same rows with only the builder and the clashing name.
_GENERATED_NAMES = [
    pytest.param(*clash.values[:2], id=clash.id) for clash in _GENERATED_NAME_CLASHES
]


@pytest.mark.usefixtures("isolate_global_registry")
@pytest.mark.parametrize(("build", "name"), _GENERATED_NAMES)
def test_a_generated_name_clash_in_one_strawberry_schema_is_refused(
    build: Callable[[], tuple[_ClashSide, _ClashSide]],
    name: str,
) -> None:
    """A plain ``strawberry.Schema`` serving both refuses them with Strawberry's own error."""
    sides = build()
    finalize_django_types()
    query, mutation = _roots(*sides)
    with pytest.raises(DuplicatedTypeName) as raised:
        strawberry.Schema(query=query, mutation=mutation, config=strawberry_config())
    assert str(raised.value) == f"Type {name} is defined multiple times in the schema"


@pytest.mark.usefixtures("isolate_global_registry")
@pytest.mark.parametrize(
    (
        "build",
        "name",
        "sources",
        "cause",
    ),
    _GENERATED_NAME_CLASHES,
)
def test_django_schema_names_the_declarations_behind_a_generated_name_clash(
    build: Callable[[], tuple[_ClashSide, _ClashSide]],
    name: str,
    sources: str,
    cause: str,
) -> None:
    """``DjangoSchema`` restates the refusal naming both declarations and the cause."""
    sides = build()
    finalize_django_types()
    query, mutation = _roots(*sides)
    with pytest.raises(ConfigurationError) as raised:
        DjangoSchema(query=query, mutation=mutation, config=strawberry_config())
    assert str(raised.value) == (
        f"Generated GraphQL type {name!r} is claimed with different fields {sources}; a "
        f"schema serves one input type per name, so it cannot serve both. {cause} Rename "
        "one so its generated type name is unique."
    )
    assert isinstance(raised.value.__cause__, DuplicatedTypeName)


def _described_shared_inputs(*, serializer_first: bool) -> tuple[_ClashSide, _ClashSide]:
    """A form and a serializer both named ``Shared`` whose ``name`` fields differ by description.

    The serializer's ``help_text`` describes its ``name``; the form's carries none.
    """
    query = _write_roots()

    class Shared(forms.Form):
        name = forms.CharField()

    class LibrarySerializers:
        class Shared(ModelSerializerBase[Branch]):
            name = serializers.CharField(help_text="The library branch name.")

            class Meta:
                model = Branch
                fields = ("name",)

    class Submit(DjangoFormMutation):
        class Meta:
            form_class = Shared

    class Save(SerializerMutation):
        class Meta:
            serializer_class = LibrarySerializers.Shared
            operation = "create"

    form_side = _ClashSide(query, {"submit": DjangoMutationField(Submit)})
    serializer_side = _ClashSide(query, {"save": DjangoMutationField(Save)})
    if serializer_first:
        return serializer_side, form_side
    return form_side, serializer_side


@pytest.mark.usefixtures("isolate_global_registry")
@pytest.mark.parametrize(
    ("serializer_first", "first", "second"),
    [(False, "Submit", "Save"), (True, "Save", "Submit")],
    ids=["form-first", "serializer-first"],
)
def test_a_form_and_a_serializer_input_named_alike_with_differing_descriptions_are_refused(
    *,
    serializer_first: bool,
    first: str,
    second: str,
) -> None:
    """Same-named form and serializer inputs whose fields differ cannot share one schema.

    Both generate ``SharedInput``; the serializer's ``help_text`` gives its ``name`` field
    a description the form's lacks, so ``DjangoSchema(...)`` refuses the pair in either
    order, naming both mutations. The refusal is raised while the schema is built, before
    any view can serve a request, so no request expresses it; the agreeing pair sharing
    one input over HTTP is
    ``examples/fakeshop/test_query/test_form_construction_api.py::test_same_named_form_and_serializer_inputs_whose_fields_agree_share_one_input``.
    """
    sides = _described_shared_inputs(serializer_first=serializer_first)
    finalize_django_types()
    query, mutation = _roots(*sides)

    with pytest.raises(ConfigurationError) as raised:
        DjangoSchema(query=query, mutation=mutation, config=strawberry_config())

    assert str(raised.value) == (
        "Generated GraphQL type 'SharedInput' is claimed with different fields by the input "
        f"of {_LOCALS.format('_described_shared_inputs', first)} and by the input of "
        f"{_LOCALS.format('_described_shared_inputs', second)}; a schema serves one input "
        "type per name, so it cannot serve both. Both are root inputs, each named from its "
        "declaration's name (a set, model, form or serializer class) plus a suffix, and the "
        "two derivations meet. Rename one so its generated type name is unique."
    )
    assert isinstance(raised.value.__cause__, DuplicatedTypeName)


@pytest.mark.usefixtures("isolate_global_registry")
def test_a_consumer_input_named_like_a_range_specialisation_is_a_duplicate_type() -> None:
    """A consumer input spelled ``IntRangeInput`` collides with ``RangeInput[int]``.

    Strawberry names each range specialisation from its axis type alone, so the consumer's
    class and the generated range share one name; the build raises Strawberry's own error.
    """

    class IntRangeRowFilter(FilterSet):
        span = RangeFilter(field_name="id")

        class Meta:
            model = Branch
            fields = []

    @strawberry.input
    class IntRangeInput:
        low: int

    def probe(bounds: object) -> object:
        return read_attr(bounds, "low")

    # The module defers annotations, which a class local to this test cannot resolve.
    probe.__annotations__ = {"bounds": IntRangeInput, "return": int}
    consumer_query = strawberry.type(
        type("ConsumerQuery", (), {"probe": strawberry.field(resolver=probe)}),
    )

    branches = _node("RangeRowNode", Branch, ("id",), filterset_class=IntRangeRowFilter)
    finalize_django_types()
    query, _mutation = _roots(_ClashSide(_connection("branches", branches)))
    merged = merge_types("Query", (query, consumer_query))
    with pytest.raises(DuplicatedTypeName, match=r"^Type IntRangeInput is defined multiple times"):
        DjangoSchema(query=merged, config=strawberry_config())


class _UnsuffixedInputNames(NameConverter):
    """Names every input object from its own name alone, generic specialisations alike."""

    @override
    def from_input_object(self, input_type: StrawberryObjectDefinition) -> str:
        return f"{input_type.name}Gql"


_DEFAULT_NAMES = NameConverter()


class _AlikeTypeNames(NameConverter):
    """Publishes every generic input specialisation under one name through ``from_type``."""

    @override
    def from_type(self, type_: StrawberryType | StrawberryDirective[object]) -> str:
        assert isinstance(type_, StrawberryType), "no directive reaches this schema"
        if isinstance(type_, StrawberryObjectDefinition) and type_.concrete_of is not None:
            return "AnyRangeInput"
        return _converter_type_name(_DEFAULT_NAMES, type_)


def _int_and_decimal_ranges() -> type:
    """A query root over a set with an ``Int`` range and a ``Decimal`` range."""

    class SpecimenRangeFilter(FilterSet):
        ids = RangeFilter(field_name="id")
        prices = RangeFilter(field_name="price")

        class Meta:
            model = ScalarSpecimen
            fields = []

    specimens = _node(
        "SpecimenRangeNode",
        ScalarSpecimen,
        ("id",),
        filterset_class=SpecimenRangeFilter,
    )
    finalize_django_types()
    query, _mutation = _roots(_ClashSide(_connection("specimens", specimens)))
    return query


@pytest.mark.usefixtures("isolate_global_registry")
def test_a_name_converter_naming_range_specialisations_alike_is_refused() -> None:
    """A converter giving ``RangeInput[int]`` and ``RangeInput[Decimal]`` one name is refused.

    Strawberry would serve the first specialisation's axes under that name for both, so
    ``DjangoSchema`` refuses the schema naming the converter.
    """
    query = _int_and_decimal_ranges()
    with pytest.raises(ConfigurationError) as raised:
        DjangoSchema(query=query, config=strawberry_config(name_converter=_UnsuffixedInputNames()))
    assert "(_UnsuffixedInputNames) publishes as 'RangeInputGql'" in str(raised.value)
    assert str(raised.value).endswith(
        "Name generic specialisations apart, as Strawberry's NameConverter.from_generic does.",
    )


@pytest.mark.usefixtures("isolate_global_registry")
def test_a_from_type_converter_naming_range_specialisations_alike_is_refused() -> None:
    """The ``from_type`` dispatcher naming two specialisations alike fails the build.

    Strawberry asks ``from_type`` for each specialisation it converts and refuses the
    second under the first's name itself, with ``DuplicatedTypeName``.
    """
    query = _int_and_decimal_ranges()
    with pytest.raises(DuplicatedTypeName, match=r"^Type AnyRangeInput is defined multiple times"):
        DjangoSchema(query=query, config=strawberry_config(name_converter=_AlikeTypeNames()))


def _range_argument_query() -> type:
    """A query root whose fields take each range specialisation directly."""

    @strawberry.type
    class RangeArgumentQuery:
        @strawberry.field
        def by_int(self, bounds: RangeInput[int]) -> str:
            return f"int:{bounds.start!r}"

        @strawberry.field
        def by_decimal(self, bounds: RangeInput[Decimal]) -> str:
            return f"decimal:{bounds.start!r}"

    return RangeArgumentQuery


@pytest.mark.usefixtures("isolate_global_registry")
def test_a_name_converter_naming_range_argument_specialisations_alike_is_refused() -> None:
    """A converter giving two direct range arguments one name is refused.

    Strawberry would serve the first specialisation's axes under that name for
    both arguments, so ``DjangoSchema`` refuses the schema naming the converter;
    under the default converter each argument keeps its own specialisation.
    """
    query = _range_argument_query()
    with pytest.raises(ConfigurationError) as raised:
        DjangoSchema(query=query, config=strawberry_config(name_converter=_UnsuffixedInputNames()))
    message = str(raised.value)
    assert "(_UnsuffixedInputNames) publishes as 'RangeInputGql'" in message
    assert "argument 'bounds'" in message
    assert "<class 'int'>" in message
    assert "<class 'decimal.Decimal'>" in message
    assert message.endswith(
        "Name generic specialisations apart, as Strawberry's NameConverter.from_generic does.",
    )
    sdl = str(DjangoSchema(query=query, config=strawberry_config()))
    assert "IntRangeInput" in sdl
    assert "DecimalRangeInput" in sdl


def _same_named_enums() -> list[type]:
    """Two enums both published as ``Shade``."""

    @strawberry.enum(name="Shade")
    class Light(Enum):
        PALE = "pale"

    @strawberry.enum(name="Shade")
    class Dark(Enum):
        DEEP = "deep"

    return [Light, Dark]


def _same_named_object_types() -> list[type]:
    """Two object types both published as ``Shade``."""

    @strawberry.type(name="Shade")
    class Light:
        pale: str

    @strawberry.type(name="Shade")
    class Dark:
        deep: int

    return [Light, Dark]


@pytest.mark.parametrize(
    "build",
    [
        pytest.param(_same_named_enums, id="enums"),
        pytest.param(_same_named_object_types, id="object-types"),
    ],
)
def test_django_schema_passes_any_other_duplicate_name_through(
    build: Callable[[], list[object]],
) -> None:
    """A duplicate name the package did not generate keeps Strawberry's own error."""
    shade = build()
    query = strawberry.type(
        type(
            "Query",
            (),
            {
                "__annotations__": {"first": shade[0], "second": shade[1]},
            },
        ),
    )
    with pytest.raises(DuplicatedTypeName) as plain:
        strawberry.Schema(query=query)
    with pytest.raises(DuplicatedTypeName) as package:
        DjangoSchema(query=query)
    assert (
        str(package.value)
        == str(plain.value)
        == "Type Shade is defined multiple times in the schema"
    )


@strawberry.type
class _PostponedPrivateSurface:
    """``fooBar`` is a ``strawberry.Private`` whose type is defined only below this class.

    Under postponed annotations decoration cannot resolve it, so the field stays in
    the definition until the schema build resolves it as private.
    """

    foo_bar: int
    fooBar: strawberry.Private[_PostponedSecret]  # noqa: N815 - the camel spelling of foo_bar


class _PostponedSecret:
    """The type ``_PostponedPrivateSurface.fooBar`` names before it exists."""


@strawberry.type
class _PostponedPrivateQuery:
    surface: _PostponedPrivateSurface | None = None


def test_postponed_private_field_does_not_collide_with_the_name_it_spells() -> None:
    """A private field the schema build resolves late publishes no name, so none collides.

    ``fooBar`` reaches the build as a field and is skipped as Strawberry's conversion
    skips it; only ``foo_bar`` publishes ``fooBar``.
    """
    sdl = str(DjangoSchema(query=_PostponedPrivateQuery, config=strawberry_config()))

    assert "type Postponedprivatesurface {\n  fooBar: Int!\n}" in sdl

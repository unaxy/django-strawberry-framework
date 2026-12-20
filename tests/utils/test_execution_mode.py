"""``utils/execution_mode.py`` - which GraphQL executor is driving this resolver.

The fact a field factory has to have before it decides what to hand back, and
the one question the ambient event loop is not allowed to answer. The rows here
drive the readers directly, because the disagreement they exist for is invisible
from either surface on its own: ``execute_sync`` and ``await schema.execute``
each look correct until a synchronous operation is started while an event loop
is running in its thread - most directly from inside an asynchronous one - and
then the loop says "async" while the synchronous executor holds the operation.

What the readers are worth to a field is ``tests/test_list_field.py``'s
three-state matrix, and live in
``examples/fakeshop/test_query/test_list_field_async_api.py``. How long the
binding lives - across nesting, streamed frames and teardown -
is ``tests/extensions/test_operation_state.py``.
"""

from __future__ import annotations

import pytest
import strawberry
from asgiref.sync import sync_to_async
from strawberry.types import ExecutionResult

from django_strawberry_framework import DjangoSchema, ErrorPolicy, SyncMisuseError
from django_strawberry_framework.utils.execution_mode import (
    OperationMode,
    async_execution,
    current_operation_mode,
    operation_is_async,
)


@strawberry.type
class _Query:
    """Query fields that report executor mode and dispatch."""

    @strawberry.field
    def readings(self) -> str:
        """``mode|operation_is_async()|async_execution()``, as the operation sees them."""
        return f"{current_operation_mode()}|{operation_is_async()}|{async_execution()}"

    @strawberry.field
    def fact(self) -> str:
        """Only the reader that never refuses, for the case where the other does."""
        return f"{current_operation_mode()}|{operation_is_async()}"


def _schema() -> DjangoSchema:
    """A schema whose masking is off, so the refusal is assertable as itself.

    The default policy answers every unexpected exception with one stable string
    and strips ``original_error``, which would leave the misuse rows asserting
    the mask rather than the typed error they are about.
    """
    return DjangoSchema(query=_Query, error_policy=ErrorPolicy(enabled=False))


def test_nothing_is_bound_outside_every_operation() -> None:
    """Read the raw mode with no enclosing operation."""
    assert current_operation_mode() is None


def test_a_synchronous_operation_is_synchronous_all_the_way_down() -> None:
    """``execute_sync`` is the one entry point that declares the synchronous executor."""
    assert _schema().execute_sync("{ readings }").data == {
        "readings": "OperationMode.SYNC|False|False",
    }


@pytest.mark.asyncio
async def test_an_awaited_operation_is_asynchronous_all_the_way_down() -> None:
    """``execute`` leaves upstream's ``sync`` flag false, and the chain says so."""
    result = await _schema().execute("{ readings }")

    assert result.data == {"readings": "OperationMode.ASYNC|True|True"}


@pytest.mark.asyncio
async def test_a_streamed_operation_is_asynchronous_too() -> None:
    """``stream`` and ``subscribe`` come through the same flag as ``execute``."""
    stream = await _schema().stream("{ readings }")
    frames = [frame async for frame in stream]

    # An operation without ``@defer``/``@stream`` yields whole results, never patch frames.
    assert [frame for frame in frames if not isinstance(frame, ExecutionResult)] == []
    assert [frame.data for frame in frames if isinstance(frame, ExecutionResult)] == [
        {"readings": "OperationMode.ASYNC|True|True"},
    ]


@pytest.mark.asyncio
async def test_a_synchronous_operation_inside_a_running_loop_stays_synchronous() -> None:
    """The disagreement, read at the seam that owns it.

    ``Schema.execute_sync`` is callable while an event loop is running - most
    directly from a resolver inside an asynchronous operation - so on that path
    the loop is running while the synchronous executor holds the operation. The
    mode is the entry point's and does not change; the reader that has to choose
    a return value refuses instead of guessing, and the reader that only states
    the fact still states it.
    """
    schema = _schema()

    assert schema.execute_sync("{ fact }").data == {"fact": "OperationMode.SYNC|False"}

    refused = schema.execute_sync("{ readings }")

    assert refused.data is None
    assert refused.errors is not None
    assert isinstance(refused.errors[0].original_error, SyncMisuseError)
    assert "await schema.execute" in str(refused.errors[0])
    assert "worker thread" in str(refused.errors[0])


@pytest.mark.asyncio
async def test_a_plain_strawberry_schema_falls_back_to_the_ambient_loop() -> None:
    """Observe ambient loop dispatch on a plain schema with no enclosing binding."""
    plain = strawberry.Schema(query=_Query)

    assert plain.execute_sync("{ readings }").data == {"readings": "None|True|True"}
    assert (await plain.execute("{ readings }")).data == {"readings": "None|True|True"}


def test_a_plain_strawberry_schema_outside_a_loop_reads_the_loop_it_has() -> None:
    """The other half of the fallback: no loop, no mode, and a synchronous answer."""
    plain = strawberry.Schema(query=_Query)

    assert plain.execute_sync("{ readings }").data == {"readings": "None|False|False"}


@pytest.mark.asyncio
async def test_a_plain_strawberry_schema_reads_an_enclosing_operations_mode() -> None:
    """A plain schema binds no mode, so an enclosing ``DjangoSchema`` binding stays visible.

    Its synchronous operation runs in a worker thread with no running loop, where
    ambient dispatch would answer synchronous, yet its field reads the asynchronous
    mode of the operation whose context the worker inherited.
    """
    plain = strawberry.Schema(query=_Query)

    @strawberry.type
    class _Outer:
        @strawberry.field
        async def nested(self) -> str:
            """Run the plain schema's synchronous operation in a worker thread."""
            result = await sync_to_async(plain.execute_sync)("{ readings }")
            return str(result.data)

    result = await DjangoSchema(query=_Outer, error_policy=ErrorPolicy(enabled=False)).execute(
        "{ nested }",
    )

    assert result.data == {"nested": str({"readings": "OperationMode.ASYNC|True|True"})}


def test_the_two_modes_are_distinct_members() -> None:
    """The enum is the one definition of execution color both readers derive from."""
    assert OperationMode.SYNC is not OperationMode.ASYNC
    assert {mode.value for mode in OperationMode} == {"sync", "async"}

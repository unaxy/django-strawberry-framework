"""The operation-state boundary: what one operation reads, writes, and leaves behind.

``extensions/operation_state.py`` is the package's answer to an engine that
resolves an extension entry into the SAME object for every operation. What it
has to be true of is narrow and hard to see from a response, so the rows here
drive the seams directly:

- the engine's assignment records nothing for a ``DjangoSchema``, so no failure
  and no resolver can leave a request behind in front of the runner;
- one operation's state is bound for the operation, for result collection and
  for every streaming frame, and reset afterwards;
- a failure anywhere in front of the operation - inside the engine's assignment
  loop, inside runner construction, between the runner and ``operation()`` -
  leaves nothing bound and nothing retained;
- a task that copied a binding and outlived the runner reads no state at all.

The disclosure these prevent is asserted where a client can see it -
``examples/fakeshop/test_query/test_resource_policy_api.py`` and
``test_error_policy_api.py`` carry the shared-entry matrices over both view colors, and
``test_extension_isolation_api.py`` the shared optimizer. The tests here control which task
resumes each frame and inspect the bindings between frames. The live
``graphql-sse`` mount in ``test_extension_isolation_api.py`` checks which row
bound the client sees after a resolver runs a nested operation.
"""

from __future__ import annotations

import asyncio
import contextvars
import gc
import weakref
from collections.abc import (
    AsyncGenerator,
    AsyncIterator,
    Awaitable,
    Callable,
    Generator,
    Iterable,
    Iterator,
)
from types import SimpleNamespace
from typing import NoReturn, TypedDict

import pytest
import strawberry
from strawberry.extensions.base_extension import SchemaExtension
from strawberry.types import ExecutionContext, ExecutionResult
from strawberry.types.execution import PreExecutionError
from typing_extensions import override

from django_strawberry_framework import DjangoSchema
from django_strawberry_framework.exceptions import ConfigurationError
from django_strawberry_framework.extensions.operation_state import (
    DjangoExtensionsRunner,
    OperationState,
    _OperationBoundExtension,
    operation_is_nested,
)
from django_strawberry_framework.optimizer import DjangoOptimizerExtension
from django_strawberry_framework.optimizer._context import optimizer_value
from django_strawberry_framework.resource_policy import (
    ResourcePolicy,
    _active_budget,
    policy_from_info,
)
from django_strawberry_framework.utils.execution_mode import (
    OperationMode,
    current_operation_mode,
)
from tests._execution import make_execution_context
from tests._idioms import is_object_list


class _NestingSeen(TypedDict):
    """The nesting answer of each operation run, and whether the inner one has run."""

    nested_rows: list[bool]
    ran: bool


@strawberry.type
class _Query:
    """One field, so an operation exists to bind state for."""

    @strawberry.field
    def hello(self) -> str:
        return "hi"


class _Probe(_OperationBoundExtension[OperationState]):
    """An operation-bound extension that records what it saw, per hook."""

    def __init__(self) -> None:
        super().__init__()
        self.seen: list[ExecutionContext | tuple[str, ExecutionContext | None] | None] = []

    @override
    def on_operation(self) -> Iterator[None]:
        """Record the context bound for this operation, on both halves."""
        self.seen.append(self.execution_context)
        yield
        self.seen.append(self.execution_context)

    @override
    def get_results(self) -> dict[str, object]:
        """Record the context available during extension result collection."""
        self.seen.append(("results", self.execution_context))
        return {}


class _SilentProbe(_OperationBoundExtension[OperationState]):
    """An operation-bound extension that holds the hook without holding the operation.

    The retention rows take a weak reference to a request context and assert it
    is collected once the operation is over. ``_Probe`` appends every
    ``execution_context`` it is handed to a list, so using it there would make
    the instrument itself the strong reference the row is looking for - the
    assertion could never pass, and its failure would say nothing about the
    runner. This one binds and records nothing.
    """

    @override
    def on_operation(self) -> Iterator[None]:
        """Bind for the operation and keep no part of it."""
        yield


def test_a_hook_context_read_outside_an_operation_is_refused() -> None:
    """``execution_context`` answers ``None`` outside an operation; a hook's read refuses instead.

    A hook only runs inside an operation, so the read it makes is the one place
    ``None`` is not an answer: it would surface as a bare ``AttributeError`` on
    whatever the hook reached for next.
    """
    extension = _SilentProbe()

    assert extension.execution_context is None
    with pytest.raises(ConfigurationError, match="outside an operation"):
        _ = extension._hook_context()


def test_an_assignment_under_a_django_schema_records_nothing_to_be_read_later() -> None:
    """The engine's assignment is compatibility glue, not a source of state.

    Upstream assigns on every resolved member and then hands the runner the same
    context, so a record of the assignment would carry nothing the runner is not
    given - and would be a place for a request to be left when something between
    the two raises. Nothing is written, so the window in front of the runner
    reads as what it is: no operation.
    """
    extension = _Probe()
    context = make_execution_context(schema=DjangoSchema(query=_Query))

    extension.execution_context = context

    assert extension.execution_context is None
    assert extension._operation_state() is None
    assert extension.__dict__.get("_compatibility_state") is None


def test_the_runner_builds_every_state_from_the_context_it_is_handed() -> None:
    """No assignment is needed for the runner to answer for the operation.

    The runner's argument is the same object upstream assigned, so an extension
    that was never assigned at all still gets this operation's state - and what
    the state names is that context and nothing a previous operation left.
    """
    schema = DjangoSchema(query=_Query, extensions=[_Probe])
    context = make_execution_context(schema=schema, context=_RequestContext(), query="{ hello }")
    extensions = schema.get_extensions(sync=True)
    probe = next(entry for entry in extensions if isinstance(entry, _Probe))

    runner = schema.create_extensions_runner(context, extensions)

    assert probe.execution_context is None  # nothing is bound outside a scope
    with runner.operation():
        assert probe.execution_context is context
    assert probe.execution_context is None


def test_result_collection_reads_the_operations_own_state() -> None:
    """Upstream collects results after the synchronous operation teardown unwound.

    Without a binding around collection, an extension whose payload is operation
    state would answer for no operation - and the way back from that is to leave
    the payload on the shared extension, which is the stale-payload disclosure.
    """
    probe_holder: list[_Probe] = []

    class _Recording(_Probe):
        def __init__(self) -> None:
            super().__init__()
            probe_holder.append(self)

    schema = DjangoSchema(query=_Query, extensions=[_Recording])
    result = schema.execute_sync("{ hello }")

    assert result.errors is None
    probe = probe_holder[-1]
    collected = [entry for entry in probe.seen if isinstance(entry, tuple)]
    assert len(collected) == 1
    assert collected[0][1] is not None
    assert probe.execution_context is None  # and nothing survives the operation


@pytest.mark.asyncio
async def test_result_collection_reads_the_operations_own_state_on_the_async_path() -> None:
    """Record result collection for a successful async query.

    The probe has no bound context after the operation returns.
    """
    probe_holder: list[_Probe] = []

    class _Recording(_Probe):
        def __init__(self) -> None:
            super().__init__()
            probe_holder.append(self)

    schema = DjangoSchema(query=_Query, extensions=[_Recording])
    result = await schema.execute("{ hello }")

    assert result.errors is None
    probe = probe_holder[-1]
    assert [entry for entry in probe.seen if isinstance(entry, tuple)]
    assert probe.execution_context is None


def test_a_failure_between_the_runner_and_the_operation_retains_nothing() -> None:
    """A failure after the runner is built and before ``operation()`` leaves nothing behind.

    A consumer extension whose middleware capability check raises fails there, and no
    operation scope exists to unwind. The request's context must still be collectable, and
    the shared extension must have no current state.
    """

    class _HostileCapability(SchemaExtension):
        """Refuse the capability probe upstream makes while building the middleware."""

        @classmethod
        @override
        def _implements_resolve(cls) -> bool:
            raise RuntimeError("capability probe failed")

    class _RequestContext:
        """A context object a weak reference can be taken of, so reachability is askable."""

    shared = _Probe()
    sentinel = _RequestContext()
    schema = DjangoSchema(query=_Query, extensions=[lambda: shared, _HostileCapability])
    sentinel_ref = weakref.ref(sentinel)

    with pytest.raises(RuntimeError, match="capability probe failed"):
        schema.execute_sync("{ hello }", context_value=sentinel)

    del sentinel
    gc.collect()
    assert sentinel_ref() is None
    assert shared.execution_context is None
    assert shared._operation_state() is None

    schema_without_the_hostile_entry = DjangoSchema(query=_Query, extensions=[lambda: shared])
    assert schema_without_the_hostile_entry.execute_sync("{ hello }").errors is None


def test_a_hook_that_raises_while_setting_up_still_resets_every_binding() -> None:
    """A failing ``on_operation`` setup leaves the shared extension with no bound state."""

    class _RaisingSetup(SchemaExtension):
        @override
        def on_operation(self) -> Generator[None, None, None]:
            yield from ()  # a generator hook that fails before its first yield
            raise RuntimeError("setup refused")

    shared = _Probe()
    schema = DjangoSchema(query=_Query, extensions=[lambda: shared, _RaisingSetup])

    result = schema.execute_sync("{ hello }")

    assert result.errors is not None
    assert shared.execution_context is None
    assert shared._operation_state() is None


@pytest.mark.asyncio
async def test_a_hook_that_raises_while_setting_up_resets_on_the_async_path_too() -> None:
    """The same under the asynchronous executor, with an async generator hook."""

    class _RaisingSetup(SchemaExtension):
        @override
        async def on_operation(self) -> AsyncIterator[None]:
            for _ in ():  # an async generator hook that fails before its first yield
                yield
            raise RuntimeError("setup refused")

    shared = _Probe()
    schema = DjangoSchema(query=_Query, extensions=[lambda: shared, _RaisingSetup])

    result = await schema.execute("{ hello }")

    assert result.errors is not None
    assert shared.execution_context is None
    assert shared._operation_state() is None


@pytest.mark.parametrize("sync", [True, False], ids=["execute_sync", "execute"])
@pytest.mark.asyncio
async def test_a_refusal_in_on_execute_outranks_an_earlier_hooks_failing_teardown(
    caplog: pytest.LogCaptureFixture,
    *,
    sync: bool,
) -> None:
    """The hook entered before the refusal is torn down, and its own failure is only logged."""

    class _RaisingCleanup(SchemaExtension):
        @override
        def on_execute(self) -> Iterator[None]:
            try:
                yield
            except RuntimeError as refusal:
                raise RuntimeError("cleanup failed") from refusal

    class _Refusing(SchemaExtension):
        @override
        def on_execute(self) -> Generator[None, None, None]:
            yield from ()  # a generator hook that fails before its first yield
            raise RuntimeError("refused")

    schema = DjangoSchema(
        query=_Query,
        extensions=[_RaisingCleanup, _Refusing],
        error_policy={"enabled": False},
    )

    result = schema.execute_sync("{ hello }") if sync else await schema.execute("{ hello }")

    assert result.errors is not None
    assert [error.message for error in result.errors] == ["refused"]
    assert "on_execute teardown failed after a later one's setup did" in caplog.text
    assert "cleanup failed" in caplog.text


@pytest.mark.asyncio
async def test_a_closed_stream_leaves_no_state_bound_and_the_next_operation_is_clean() -> None:
    """A stream closed after its first frame leaves the shared extension with no bound state.

    The next operation on the extension answers, and leaves none either.
    """
    shared = _Probe()
    schema = DjangoSchema(query=_Query, extensions=[lambda: shared])

    stream = await schema.stream("{ hello }")
    first = await anext(stream)
    assert isinstance(first, ExecutionResult)
    assert first.errors is None
    await stream.aclose()

    assert shared.execution_context is None
    assert shared._operation_state() is None

    after = await schema.execute("{ hello }")
    assert after.errors is None
    assert shared.execution_context is None


@pytest.mark.asyncio
async def test_a_cancelled_stream_leaves_no_state_bound_either() -> None:
    """A driving task cancelled between frames holds no binding of the suspended stream.

    A transport that drops a subscription cancels the task driving it rather than
    closing it politely. The generator stays suspended at its ``yield`` and unwinds
    nothing, so the task has to be free of the operation already; so does the NEXT
    operation.
    """
    shared = _Probe()
    schema = DjangoSchema(query=_Query, extensions=[lambda: shared])
    started = asyncio.Event()
    bound: list[object] = []

    async def _drive() -> None:
        stream = await schema.stream("{ hello }")
        try:
            async for _frame in stream:
                started.set()
                await asyncio.sleep(3600)
        finally:
            bound.append(shared._operation_state())

    task = asyncio.create_task(_drive())
    await asyncio.wait_for(started.wait(), timeout=60)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task

    assert bound == [None]
    assert shared.execution_context is None
    assert shared._operation_state() is None

    after = await schema.execute("{ hello }")
    assert after.errors is None
    assert shared.execution_context is None


def test_a_plain_strawberry_schema_gets_operation_local_state_from_the_instance() -> None:
    """No package runner, so the fresh instance itself is the operation.

    A class entry and a fresh factory build one extension per operation on any
    schema, so holding the state on the instance is operation-local for exactly
    the entries a raw schema is documented to use.
    """
    extension = _Probe()
    context = make_execution_context(schema=strawberry.Schema(query=_Query))

    extension.execution_context = context

    assert extension.execution_context is context
    state = extension._operation_state()
    assert isinstance(state, OperationState)
    assert state.execution_context is context

    extension.execution_context = None
    assert extension.execution_context is None
    assert extension._operation_state() is None


def test_nested_execution_restores_the_outer_operations_state() -> None:
    """The inner operation binds its own state and the outer one gets its own back."""
    shared = _Probe()
    outer_during: list[tuple[object, object]] = []

    @strawberry.type
    class NestingQuery:
        @strawberry.field
        def nested(self, info: strawberry.Info) -> str:
            before = shared.execution_context
            inner = info.schema.execute_sync("{ hello }")
            assert inner.errors is None, inner.errors
            outer_during.append((before, shared.execution_context))
            return "done"

        @strawberry.field
        def hello(self) -> str:
            return "hi"

    schema = DjangoSchema(query=NestingQuery, extensions=[lambda: shared])
    result = schema.execute_sync("{ nested }")

    assert result.errors is None
    before, after = outer_during[0]
    assert before is after
    assert isinstance(after, ExecutionContext)
    assert after.query == "{ nested }"


def test_an_operation_inside_a_nested_one_reads_its_own_state() -> None:
    """Each level of nesting reads its own document, the levels alike in every other way."""
    shared = _SilentProbe()
    read: list[str | None] = []

    @strawberry.type
    class NestingQuery:
        @strawberry.field
        def down(self, info: strawberry.Info, depth: int) -> str:
            """Run the level below, then record the document this level reads."""
            if depth:
                inner = info.schema.execute_sync(f"{{ down(depth: {depth - 1}) }}")
                assert inner.errors is None, inner.errors
            read.append(shared._hook_context().query)
            return "done"

    schema = DjangoSchema(query=NestingQuery, extensions=[lambda: shared])
    result = schema.execute_sync("{ down(depth: 2) }")

    assert result.errors is None, result.errors
    assert read == ["{ down(depth: 0) }", "{ down(depth: 1) }", "{ down(depth: 2) }"]


# ---------------------------------------------------------------------------
# Failures in front of the operation, where no package teardown exists yet.
# ---------------------------------------------------------------------------


class _RefusingAssignment(SchemaExtension):
    """A consumer entry whose ``execution_context`` setter raises, as one may."""

    armed = True

    @property
    @override
    def execution_context(self) -> ExecutionContext | None:
        """Whatever this extension was last given, which is nothing while armed."""
        return self.__dict__.get("_context")

    @execution_context.setter
    # basedpyright: the hostile shape under test, an ``execution_context`` property whose setter
    # refuses assignment while armed; the checker rejects any property overriding a base class
    # attribute
    def execution_context(self, value: ExecutionContext | None) -> None:  # pyright: ignore[reportIncompatibleVariableOverride]
        if type(self).armed:
            raise RuntimeError("assignment refused")
        self.__dict__["_context"] = value


class _RequestContext:
    """A request context value a weak reference can be taken of."""


async def _run_execute_sync(schema: DjangoSchema, context_value: object) -> None:
    """Run one synchronous operation, awaited like its two siblings."""
    schema.execute_sync("{ hello }", context_value=context_value)


async def _run_execute(schema: DjangoSchema, context_value: object) -> None:
    """Run one asynchronous operation."""
    await schema.execute("{ hello }", context_value=context_value)


async def _run_stream(schema: DjangoSchema, context_value: object) -> None:
    """Run one streamed operation; its assignment loop runs in ``stream``, before any frame."""
    stream = await schema.stream("{ hello }", context_value=context_value)
    async for _frame in stream:
        pass


@pytest.mark.parametrize(
    "run",
    [_run_execute_sync, _run_execute, _run_stream],
    ids=["execute_sync", "execute", "stream"],
)
@pytest.mark.asyncio
async def test_a_setter_raising_in_the_engines_assignment_loop_leaves_no_request_behind(
    run: Callable[[DjangoSchema, object], Awaitable[None]],
) -> None:
    """Upstream spells the assignment loop three times, and all three run before the runner.

    A later entry's setter raising there is a failure with no operation teardown
    to run and no runner to own one: whatever the loop had already handed out
    would be held for as long as the task lived, and the shared extension would
    go on answering with the refused request's context. Nothing is handed out,
    so there is nothing to leave behind.
    """
    shared = _Probe()
    schema = DjangoSchema(query=_Query, extensions=[lambda: shared, _RefusingAssignment])
    sentinel = _RequestContext()
    reference = weakref.ref(sentinel)

    with pytest.raises(RuntimeError, match="assignment refused"):
        await run(schema, sentinel)

    assert shared.execution_context is None
    assert shared._operation_state() is None

    del sentinel
    gc.collect()
    assert reference() is None

    unrefused = DjangoSchema(query=_Query, extensions=[lambda: shared])
    assert unrefused.execute_sync("{ hello }").errors is None
    assert shared.execution_context is None


def test_a_state_constructor_that_raises_retains_neither_the_context_nor_a_partial_set() -> None:
    """Runner construction is in the same window, and fails the same way.

    A subclass may build its own operation state, so its constructor is consumer
    code running while the runner is built. What must not survive it is the
    request it was building state for, or a half-built set of bindings for the
    extensions that came before it.
    """

    class _RefusingState(_OperationBoundExtension[OperationState]):
        """An operation-bound extension whose state constructor refuses."""

        @override
        def _new_operation_state(self, execution_context: ExecutionContext) -> NoReturn:
            raise RuntimeError("state refused")

    shared = _Probe()
    schema = DjangoSchema(query=_Query, extensions=[lambda: shared, _RefusingState])
    sentinel = _RequestContext()
    reference = weakref.ref(sentinel)

    with pytest.raises(RuntimeError, match="state refused"):
        schema.execute_sync("{ hello }", context_value=sentinel)

    assert shared.execution_context is None
    assert shared._operation_state() is None

    del sentinel
    gc.collect()
    assert reference() is None


@pytest.mark.asyncio
async def test_result_collection_is_inside_the_operation_it_collects_for() -> None:
    """The latest scope a runner owns, and an operation started there is still inside.

    Upstream collects an async operation's extension results after the operation
    scope has unwound, so this is the one place where "the outer operation's
    hooks have all returned" and "the outer operation is over" come apart.
    """
    seen: _NestingSeen = {"nested_rows": [], "ran": False}

    class _Collecting(SchemaExtension):
        """A consumer extension that runs its own operation while results are collected."""

        @override
        async def get_results(self) -> dict[str, object]:
            """Run one inner operation from the outer operation's collection scope."""
            if seen["ran"]:
                return {}
            seen["ran"] = True
            await self.execution_context.schema.execute("{ hello }")
            return {}

    class _Inner(SchemaExtension):
        """Records the nesting answer of whichever operation it runs in."""

        @override
        def on_operation(self) -> Iterator[None]:
            """Record what the operation about to run answers, once per operation."""
            seen["nested_rows"].append(operation_is_nested())
            yield

    schema = DjangoSchema(query=_Query, extensions=[_Collecting, _Inner])
    result = await schema.execute("{ hello }")

    assert result.errors is None, result.errors
    assert seen["nested_rows"] == [False, True]


def test_a_nested_runner_knows_it_is_inside_another_operation() -> None:
    """Whether an operation is "nested" is a fact about runners, not about which hook is running.

    The optimizer reads this to decide whether the request's context object is
    its own to clear and publish to
    (``optimizer/_context.py::begin_execution_frame``). An operation started
    from a consumer extension's teardown begins after every optimizer hook of
    the outer operation has already returned, and is still inside it.
    """
    seen: _NestingSeen = {"nested_rows": [], "ran": False}

    class _Teardown(SchemaExtension):
        """A consumer extension that runs its own operation at teardown."""

        @override
        def on_operation(self) -> Iterator[None]:
            """Run one inner operation once the outer operation's hooks are done."""
            yield
            if seen["ran"]:
                return
            seen["ran"] = True
            self.execution_context.schema.execute_sync("{ hello }")

    class _Inner(SchemaExtension):
        """Records the nesting answer of whichever operation it runs in."""

        @override
        def on_operation(self) -> Iterator[None]:
            """Record what the operation about to run answers, once per operation."""
            seen["nested_rows"].append(operation_is_nested())
            yield

    schema = DjangoSchema(query=_Query, extensions=[_Teardown, _Inner])
    assert schema.execute_sync("{ hello }").errors is None

    assert seen["nested_rows"] == [False, True]
    assert operation_is_nested() is False


# ---------------------------------------------------------------------------
# A streamed operation belongs to whichever task drives it.
# ---------------------------------------------------------------------------


#: The documented optimizer spelling: one instance behind a factory, so its plan
#: cache is shared across operations while its state is not.
_STREAM_OPTIMIZER = DjangoOptimizerExtension()


def _armed_rows() -> int | None:
    """The ``max_list_rows`` armed in this task right now, or ``None``."""
    armed = _active_budget.get()
    return None if armed is None else armed.policy.max_list_rows


def _ticking_schema(
    seen: dict[str, object],
    frames: int = 3,
    extensions: Iterable[Callable[[], SchemaExtension]] = (),
    rows: int | None = None,
    held: asyncio.Event | None = None,
    *,
    masked: bool = True,
) -> DjangoSchema:
    """A subscription whose resolver records what each frame is bound to.

    ``seen["ceilings"]`` collects the ``max_list_rows`` armed for each frame, then the one
    armed as the resolver ends.

    With ``held``, every frame after the first waits for that event first, so a
    pull of the second frame stays pending until the event is set. ``masked=False``
    opts out of the error policy, which masks each streamed frame's errors.
    """
    ceilings: list[int | None] = []
    seen["ceilings"] = ceilings

    @strawberry.type
    class TickingSubscription:
        @strawberry.subscription
        async def ticks(self) -> AsyncGenerator[str, None]:
            """Record one row per frame, then yield it."""
            try:
                for index in range(frames):
                    if held is not None and index:
                        _ = await held.wait()
                    frame_rows = seen["rows"]
                    assert is_object_list(frame_rows)
                    frame_rows.append(
                        (
                            operation_is_nested(),
                            _active_budget.get() is not None,
                            optimizer_value(None, "probe") is None,
                        ),
                    )
                    ceilings.append(_armed_rows())
                    yield f"tick-{index}"
            finally:
                ceilings.append(_armed_rows())
                seen["closed"] = True

    return DjangoSchema(
        query=_Query,
        subscription=TickingSubscription,
        extensions=list(extensions),
        resource_policy=None if rows is None else ResourcePolicy(max_list_rows=rows),
        error_policy=None if masked else {"enabled": False},
    )


async def _frame_in_its_own_task(stream: AsyncIterator[ExecutionResult]) -> ExecutionResult:
    """Pull one frame from ``stream`` in a task of its own."""
    return await asyncio.ensure_future(stream.__anext__())


@pytest.mark.asyncio
async def test_a_stream_frame_produced_in_another_task_is_bound_to_its_operation() -> None:
    """Python resumes an async generator in the CALLER's context, not the producer's.

    A transport advances the iterator from whatever task holds it, so every
    binding made while the first frame was produced is absent for the second -
    and the operation's own resolvers would then run with no armed budget and no
    runner scope, enforcing the fallback rather than the policy the request was
    admitted under. The runner rebinds around each resumption, so a frame
    produced in a second task is the same operation as the frame before it.
    """
    seen: dict[str, object] = {"rows": []}
    schema = _ticking_schema(seen, extensions=[lambda: _STREAM_OPTIMIZER])
    stream = await schema.subscribe("subscription { ticks }")

    first = await _frame_in_its_own_task(stream)
    second = await _frame_in_its_own_task(stream)

    assert first.data == {"ticks": "tick-0"}
    assert second.data == {"ticks": "tick-1"}
    assert seen["rows"] == [(False, True, True), (False, True, True)]
    await stream.aclose()


@pytest.mark.asyncio
async def test_a_stream_resumed_with_asend_from_another_task_is_bound_the_same_way() -> None:
    """``asend`` resumes a started async generator as ``__anext__`` does, and is bound too.

    Upstream's stream discards the value sent, so the frame is the next one either way.
    """
    seen: dict[str, object] = {"rows": []}
    schema = _ticking_schema(seen, extensions=[lambda: _STREAM_OPTIMIZER])
    stream = await schema.subscribe("subscription { ticks }")

    first = await _frame_in_its_own_task(stream)
    # basedpyright: the sent value is discarded by the stream under test; strawberry types the
    # subscription stream's send type as None
    second = await asyncio.ensure_future(stream.asend("discarded"))  # pyright: ignore[reportArgumentType]

    assert first.data == {"ticks": "tick-0"}
    assert second.data == {"ticks": "tick-1"}
    assert seen["rows"] == [(False, True, True), (False, True, True)]
    await stream.aclose()


@pytest.mark.asyncio
async def test_a_stream_closed_from_another_task_leaves_every_scope_terminal() -> None:
    """The close is the operation's teardown, and it runs wherever the closer is.

    A cancelled subscription is closed by the connection rather than by the task
    that produced its last frame, and a token belongs to the context that
    created it. Closing has to end the operation regardless: the budget
    disarmed, nothing bound, the resolver's own ``finally`` run, and the request
    released even if a child keeps a copy of the first frame's context.
    """
    copies: list[contextvars.Context] = []

    class _CopyingProbe(_SilentProbe):
        """Keep the bindings a child task inherits while the first frame runs."""

        @override
        def on_operation(self) -> Iterator[None]:
            copies.append(contextvars.copy_context())
            yield

    seen: dict[str, object] = {"rows": []}
    shared = _CopyingProbe()
    schema = _ticking_schema(seen, extensions=[lambda: shared, lambda: _STREAM_OPTIMIZER])
    context = _RequestContext()
    reference = weakref.ref(context)
    stream = await schema.subscribe("subscription { ticks }", context_value=context)

    await _frame_in_its_own_task(stream)
    await asyncio.ensure_future(stream.aclose())

    assert seen["closed"] is True
    assert shared.execution_context is None
    del stream, context
    seen.clear()
    gc.collect()
    assert copies
    assert reference() is None


@pytest.mark.asyncio
async def test_a_stream_cancelled_in_one_task_is_closable_from_another() -> None:
    """Cancelling a pending pull unwinds the stream there; the close still has to work.

    The cancellation is thrown into the generator where it waits for the next frame
    - the ordinary shape of a client disconnect - so the resolver's ``finally`` has
    run by the time the connection closes the stream from its own task. Neither the
    unwinding nor that close may raise a token error.
    """
    seen: dict[str, object] = {"rows": []}
    schema = _ticking_schema(seen, held=asyncio.Event())
    stream = await schema.subscribe("subscription { ticks }")

    await _frame_in_its_own_task(stream)
    pending = asyncio.ensure_future(stream.__anext__())
    await asyncio.sleep(0)
    pending.cancel()
    with pytest.raises(asyncio.CancelledError):
        await pending
    assert seen["closed"] is True

    await asyncio.ensure_future(stream.aclose())


@pytest.mark.asyncio
async def test_a_stream_thrown_into_from_another_task_tears_down_its_own_operation() -> None:
    """``athrow`` is the other way a transport ends a stream, and it binds the same.

    Upstream renders the thrown exception as the stream's last frame rather than
    re-raising it - the shape a transport turns into an error entry - which
    means the operation is still open when that frame is produced, and the close
    that follows is what ends it. Both halves run in the throwing task here, and
    both have to be the operation's own: the resolver's ``finally``, and the
    teardown that disarms what the operation armed.
    """
    seen: dict[str, object] = {"rows": []}
    schema = _ticking_schema(seen, masked=False)
    stream = await schema.subscribe("subscription { ticks }")
    await _frame_in_its_own_task(stream)

    async def _throw_and_close() -> PreExecutionError | ExecutionResult:
        final = await stream.athrow(RuntimeError("dropped"))
        await stream.aclose()
        return final

    final = await asyncio.ensure_future(_throw_and_close())

    assert final.errors is not None
    assert [error.message for error in final.errors] == ["dropped"]
    assert seen["closed"] is True


@pytest.mark.asyncio
async def test_a_paused_stream_leaves_no_binding_in_the_task_that_drove_it() -> None:
    """A frame is handed over, and the operation is not.

    The budget is armed DURING the first frame, so a resume that bound only what
    was registered before it started would have no token for it and would leave
    it set in the driving task. Between frames that task is not driving any
    operation, and an unrelated call made there has to be answered by the
    context it was handed rather than by a paused stream's ceiling.
    """
    seen: dict[str, object] = {"rows": []}
    schema = _ticking_schema(seen, rows=7)
    stream = await schema.subscribe("subscription { ticks }")
    strict = SimpleNamespace(context={})

    assert _armed_rows() is None
    first = await stream.__anext__()
    assert first.data == {"ticks": "tick-0"}
    assert _armed_rows() is None
    assert operation_is_nested() is False
    assert policy_from_info(strict).max_list_rows == ResourcePolicy().max_list_rows

    second = await stream.__anext__()
    assert second.data == {"ticks": "tick-1"}
    assert _armed_rows() is None
    assert seen["rows"] == [(False, True, True), (False, True, True)]

    await stream.aclose()
    assert _armed_rows() is None


@pytest.mark.asyncio
async def test_two_streams_interleaved_in_one_task_each_keep_their_own_budget() -> None:
    """Frames from two operations alternate in one task, and each reads its own ceiling.

    The caller reads none between any two frames. A close made in another task runs under
    the ceiling of the stream it closes, and leaves the other stream its own.
    """
    narrow: dict[str, object] = {"rows": []}
    wide: dict[str, object] = {"rows": []}
    narrow_stream = await _ticking_schema(narrow, rows=3).subscribe("subscription { ticks }")
    wide_stream = await _ticking_schema(wide, rows=9).subscribe("subscription { ticks }")

    await narrow_stream.__anext__()
    assert _armed_rows() is None
    await wide_stream.__anext__()
    assert _armed_rows() is None
    await narrow_stream.__anext__()
    assert _armed_rows() is None

    await asyncio.ensure_future(wide_stream.aclose())
    third = await narrow_stream.__anext__()

    assert third.data == {"ticks": "tick-2"}
    assert _armed_rows() is None
    await narrow_stream.aclose()
    assert narrow["ceilings"] == [3] * 4
    assert wide["ceilings"] == [9, 9]


@pytest.mark.asyncio
async def test_a_second_task_pulling_a_busy_stream_leaves_the_first_tasks_resume_in_charge() -> (
    None
):
    """The refused pull takes back only what it bound, so the frame's owner still resets it all.

    Python refuses to resume a running async generator. The first task is still producing the
    frame then: what its hook arms afterwards belongs to its own resume, which takes it back
    before the frame is handed over and binds it again for the next one.
    """
    armed: contextvars.ContextVar[str | None] = contextvars.ContextVar("armed", default=None)
    entered, release = asyncio.Event(), asyncio.Event()
    taken_over: list[bool] = []
    during: list[str | None] = []

    class _ArmingProbe(_OperationBoundExtension[OperationState]):
        """Arm a variable for the operation once another task has pulled the stream."""

        @override
        async def on_operation(self) -> AsyncGenerator[None, None]:
            entered.set()
            _ = await release.wait()
            state = self._operation_state()
            assert state is not None
            taken_over.append(state.rebind_on_resume(armed, "armed", armed.set("armed")))
            yield

    @strawberry.type
    class ArmedSubscription:
        @strawberry.subscription
        async def ticks(self) -> AsyncGenerator[str, None]:
            """Record what is armed while each frame is produced."""
            for index in range(2):
                during.append(armed.get())
                yield f"tick-{index}"

    schema = DjangoSchema(
        query=_Query,
        subscription=ArmedSubscription,
        extensions=[_ArmingProbe],
    )
    stream = await schema.subscribe("subscription { ticks }")

    async def _pull() -> tuple[object, str | None]:
        """Return one frame's data, and what is armed in this task afterwards."""
        frame = await stream.__anext__()
        return frame.data, armed.get()

    first = asyncio.ensure_future(_pull())
    _ = await entered.wait()
    refused = await _frame_in_its_own_task(stream)
    release.set()

    assert refused.data is None
    assert refused.errors is not None
    assert await first == ({"ticks": "tick-0"}, None)
    assert taken_over == [True]
    assert await asyncio.ensure_future(_pull()) == ({"ticks": "tick-1"}, None)
    assert during == ["armed", "armed"]
    await stream.aclose()


@pytest.mark.asyncio
async def test_a_stream_driven_inside_an_operation_restores_the_outer_budget() -> None:
    """Between inner frames the caller gets its enclosing operation back, not nothing.

    Clearing the variable on the way out of a resume would lose the outer
    operation's budget for the rest of the outer request; leaving the inner
    one bound would answer the outer request with the inner ceiling. The resume
    restores the exact predecessor in the task it is running in.
    """
    inner: dict[str, object] = {"rows": []}
    inner_schema = _ticking_schema(inner, rows=7)
    between: list[object] = []

    @strawberry.type
    class DrivingQuery:
        @strawberry.field
        async def drive(self) -> str:
            """Drive an inner stream and record what this task reads between frames."""
            stream = await inner_schema.subscribe("subscription { ticks }")
            for _ in range(2):
                await stream.__anext__()
                between.append(_armed_rows())
            await stream.aclose()
            between.append(_armed_rows())
            return "driven"

    outer = DjangoSchema(query=DrivingQuery, resource_policy=ResourcePolicy(max_list_rows=9))
    result = await outer.execute("{ drive }")

    assert result.errors is None
    assert between == [9, 9, 9]


@pytest.mark.asyncio
async def test_a_stream_built_inside_an_operation_and_driven_after_it_is_not_nested() -> None:
    """Whether a stream is nested is settled where it first runs, not where it was built."""
    seen: dict[str, object] = {"rows": []}
    inner_schema = _ticking_schema(seen)
    built: list[AsyncGenerator[PreExecutionError | ExecutionResult, None]] = []

    @strawberry.type
    class BuildingQuery:
        @strawberry.field
        async def build(self) -> str:
            """Build a stream and leave it unstarted."""
            built.append(await inner_schema.subscribe("subscription { ticks }"))
            return "built"

    assert (await DjangoSchema(query=BuildingQuery).execute("{ build }")).errors is None
    (stream,) = built
    await stream.__anext__()
    await stream.aclose()

    assert seen["rows"] == [(False, True, True)]


@pytest.mark.asyncio
async def test_a_child_started_after_a_frame_was_yielded_copies_no_live_budget() -> None:
    """Transport code between frames is where a background job is started from.

    Its context is a copy of the driving task's, so anything the resume left
    bound there travels with it - and a job that outlived nothing at all would
    be bounded by a request still in flight.
    """
    seen: dict[str, object] = {"rows": []}
    schema = _ticking_schema(seen, rows=7)
    stream = await schema.subscribe("subscription { ticks }")

    await stream.__anext__()
    copied = contextvars.copy_context()

    assert copied.run(_armed_rows) is None
    assert copied.run(operation_is_nested) is False
    await stream.aclose()


# ---------------------------------------------------------------------------
# The operation's executor mode


def _mode_schema(seen: dict[str, object]) -> tuple[DjangoSchema, type]:
    """A schema whose resolver records the mode, and its query type."""

    @strawberry.type
    class ModeQuery:
        @strawberry.field
        def mode(self) -> str:
            rows = seen.setdefault("rows", [])
            assert is_object_list(rows)
            rows.append(current_operation_mode())
            return "read"

    return DjangoSchema(query=ModeQuery), ModeQuery


def test_a_chain_that_declares_no_mode_binds_none() -> None:
    """A chain with no mode marker leaves the mode unchanged.

    This fixture has no enclosing mode, so the read returns ``None``.
    """
    runner = DjangoExtensionsRunner(
        execution_context=make_execution_context(),
        extensions=[SchemaExtension()],
    )

    with runner.operation():
        assert current_operation_mode() is None


@pytest.mark.asyncio
async def test_a_nested_operation_restores_the_outer_mode_on_the_way_out() -> None:
    """Mode is a token, so the enclosing operation gets its own answer back.

    A synchronous operation started on the event-loop thread from inside an
    asynchronous one is the most direct shape the binding exists for: while it
    runs, the loop and the executor disagree, and every field factory in it must
    read SYNC. The moment it returns, the outer operation is asynchronous again -
    and nothing about the inner one may survive into it.
    """
    seen: dict[str, object] = {}
    inner_schema, _ = _mode_schema(seen)

    @strawberry.type
    class OuterQuery:
        @strawberry.field
        def outer(self) -> str:
            """Read, nest a synchronous operation, then read again."""
            before = current_operation_mode()
            assert inner_schema.execute_sync("{ mode }").data == {"mode": "read"}
            after = current_operation_mode()
            return f"{before}->{after}"

    outer_schema = DjangoSchema(query=OuterQuery)

    result = await outer_schema.execute("{ outer }")

    assert result.data == {"outer": "OperationMode.ASYNC->OperationMode.ASYNC"}
    assert seen["rows"] == [OperationMode.SYNC]
    assert current_operation_mode() is None


@pytest.mark.asyncio
async def test_every_frame_of_a_stream_carries_the_operations_mode() -> None:
    """A frame produced in another task is the same operation as the one before it.

    Python resumes an async generator in the caller's context, so the mode bound
    while frame one was produced is simply absent for frame two. The resume
    wrapper rebinds it in the driving task, which is what keeps a subscription's
    resolvers from falling back to the ambient loop halfway through.
    """
    seen: dict[str, object] = {"rows": []}

    @strawberry.type
    class TickingSubscription:
        @strawberry.subscription
        async def ticks(self) -> AsyncGenerator[str, None]:
            """Record the mode this frame is produced under, then yield it."""
            for index in range(2):
                rows = seen["rows"]
                assert is_object_list(rows)
                rows.append(current_operation_mode())
                yield f"tick-{index}"

    schema = DjangoSchema(query=_Query, subscription=TickingSubscription)
    stream = await schema.subscribe("subscription { ticks }")

    first = await _frame_in_its_own_task(stream)
    second = await _frame_in_its_own_task(stream)

    assert [first.data, second.data] == [{"ticks": "tick-0"}, {"ticks": "tick-1"}]
    assert seen["rows"] == [OperationMode.ASYNC, OperationMode.ASYNC]
    await stream.aclose()
    assert current_operation_mode() is None


@pytest.mark.asyncio
async def test_a_cancelled_stream_leaves_no_mode_bound() -> None:
    """A driving task cancelled between frames holds no mode of the suspended stream.

    A transport that drops a subscription cancels the task driving it, which leaves
    the generator suspended at its ``yield``. A mode still bound there would start
    the next operation in that task with one that belongs to a request nobody is
    serving.
    """
    seen: dict[str, object] = {"rows": []}

    @strawberry.type
    class TickingSubscription:
        @strawberry.subscription
        async def ticks(self) -> AsyncGenerator[str, None]:
            """Yield forever, so cancellation is the only way out."""
            while True:
                rows = seen["rows"]
                assert is_object_list(rows)
                rows.append(current_operation_mode())
                yield "tick"

    schema = DjangoSchema(query=_Query, subscription=TickingSubscription)
    started = asyncio.Event()
    bound: list[object] = []

    async def _drive() -> None:
        stream = await schema.subscribe("subscription { ticks }")
        try:
            async for _frame in stream:
                started.set()
                await asyncio.sleep(3600)
        finally:
            bound.append(current_operation_mode())

    task = asyncio.create_task(_drive())
    await asyncio.wait_for(started.wait(), timeout=60)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task

    assert bound == [None]
    assert seen["rows"] == [OperationMode.ASYNC]
    assert current_operation_mode() is None
    assert (await schema.execute("{ hello }")).errors is None
    assert current_operation_mode() is None


@pytest.mark.asyncio
async def test_an_operation_that_fails_in_front_of_its_hooks_binds_no_mode_either() -> None:
    """An extension that fails in its setup leaves the mode unbound.

    The mode is bound with the rest of what the runner owns before any extension's hook is
    entered, and is reset with it when the operation scope unwinds.
    """

    class _RaisingSetup(SchemaExtension):
        @override
        def on_operation(self) -> Generator[None, None, None]:
            """Fail in setup, with the runner's bindings already made."""
            yield from ()  # a generator hook that fails before its first yield
            raise RuntimeError("setup")

    seen: dict[str, object] = {}
    _, mode_query = _mode_schema(seen)
    failing = DjangoSchema(query=mode_query, extensions=[_RaisingSetup])

    result = await failing.execute("{ mode }")

    assert result.errors is not None
    assert current_operation_mode() is None

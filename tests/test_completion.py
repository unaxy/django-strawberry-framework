"""Completion source audits and window ownership that a wire response cannot inspect.

HTTP behavior belongs to examples/fakeshop/test_query/test_completion_lifecycle.py.
Here source refusal, metadata preservation, owner non-retention, settled-work
cancellation and coroutine closing are driven through the private adapter and the
owning execution context.
"""

import ast
import asyncio
import functools
import gc
import inspect
import textwrap
import weakref
from collections.abc import Callable, Iterator
from types import FunctionType
from unittest.mock import patch

import pytest
from graphql.pyutils import AwaitableOrValue, gather_with_cancel
from strawberry.schema.schema import StrawberryGraphQLCoreExecutionContext

from django_strawberry_framework import _completion as completion
from django_strawberry_framework.utils._narrowing import read_attr
from tests._subprocess import run_in_fresh_process


@pytest.fixture(autouse=True)
def clear_completion_audit_cache() -> Iterator[None]:
    completion._completion_method.cache_clear()
    yield
    completion._completion_method.cache_clear()


#: The three installed methods that join siblings, adapted for an owned mutation window.
SITES = ("execute_fields", "complete_async_iterator_value", "complete_iterable_value")


def execution_context() -> StrawberryGraphQLCoreExecutionContext:
    return object.__new__(StrawberryGraphQLCoreExecutionContext)


def owning_context() -> completion.CompletionExecutionContext:
    """Return a bare context that can own a window and track settled work."""
    context = object.__new__(completion.CompletionExecutionContext)
    context.background_futures = set()
    return context


async def cancel_a_window(
    context: completion.CompletionExecutionContext,
    run: Callable[[], AwaitableOrValue[object]],
) -> None:
    """Complete ``run`` inside its window, cancel it once under way, and wait for the window."""
    completing = asyncio.create_task(completion.complete_owned(context, run))
    for _ in range(3):
        await asyncio.sleep(0)
    _ = completing.cancel()
    # ``wait_for`` awaits what it cancels, so it would not end on a window that never closes.
    done, _pending = await asyncio.wait((completing,), timeout=15)
    assert done, "the cancelled window never closed"
    with pytest.raises(asyncio.CancelledError):
        await completing


def test_owned_context_is_nested_and_not_retained() -> None:
    outer = execution_context()
    inner = execution_context()
    reference = weakref.ref(inner)
    assert completion._owner.get() is None
    with completion.owned_completion(outer):
        assert completion._owner.get() is outer
        with completion.owned_completion(inner):
            assert completion._owner.get() is inner
        assert completion._owner.get() is outer
        del inner
        gc.collect()
        assert reference() is None
    assert completion._owner.get() is None


@pytest.mark.parametrize("site", SITES)
def test_adapted_method_preserves_code_metadata_and_private_globals(site: str) -> None:
    original = read_attr(StrawberryGraphQLCoreExecutionContext, site)
    assert isinstance(original, FunctionType)
    adapted = completion._completion_method(original)
    assert isinstance(adapted, FunctionType)
    assert adapted.__code__ is original.__code__
    assert adapted.__defaults__ is original.__defaults__
    assert adapted.__kwdefaults__ is original.__kwdefaults__
    assert adapted.__closure__ is original.__closure__
    assert adapted.__annotations__ == original.__annotations__
    assert adapted.__name__ == original.__name__
    assert adapted.__qualname__ == original.__qualname__
    assert adapted.__module__ == original.__module__
    assert adapted.__doc__ == original.__doc__
    assert inspect.signature(adapted) == inspect.signature(original)
    assert adapted.__globals__ is not original.__globals__
    assert adapted.__globals__["gather_with_cancel"] is completion._gather_with_cancel
    assert original.__globals__["gather_with_cancel"] is gather_with_cancel
    adapted_globals: dict[str, object] = dict(adapted.__globals__)
    original_globals: dict[str, object] = dict(original.__globals__)
    swapped = "gather_with_cancel"
    assert {key: value for key, value in adapted_globals.items() if key != swapped} == {
        key: value for key, value in original_globals.items() if key != swapped
    }


@pytest.mark.parametrize(
    ("side_effect", "message"),
    [
        pytest.param(
            None,
            "Cannot start async generated-mutation completion: unaudited graphql-core "
            "execute_fields implementation. Use a supported release or audit its completion "
            "implementation",
            id="unknown",
        ),
        pytest.param(
            OSError("source unavailable"),
            "Cannot start async generated-mutation completion without graphql-core source; "
            "install a supported source-bearing release. Queries and synchronous execution do "
            "not require this adapter",
            id="unreadable",
        ),
    ],
)
def test_unknown_or_unreadable_body_refuses_adaptation(
    side_effect: OSError | None,
    message: str,
) -> None:
    with (
        patch.object(
            inspect,
            "getsource",
            side_effect=side_effect,
            return_value="def execute_fields(self): pass",
        ),
        pytest.raises(RuntimeError) as excinfo,
    ):
        completion._completion_method(StrawberryGraphQLCoreExecutionContext.execute_fields)

    assert excinfo.type is RuntimeError
    assert str(excinfo.value) == message


@pytest.mark.parametrize("site", SITES)
def test_docstring_and_formatting_changes_preserve_the_audited_syntax(site: str) -> None:
    original = read_attr(StrawberryGraphQLCoreExecutionContext, site)
    assert isinstance(original, FunctionType)
    function = ast.parse(textwrap.dedent(inspect.getsource(original.__code__))).body[0]
    assert isinstance(function, (ast.FunctionDef, ast.AsyncFunctionDef))
    for node in ast.walk(function):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            documentation = ast.Expr(value=ast.Constant(value="Revised private documentation."))
            if ast.get_docstring(node) is None:
                node.body.insert(0, documentation)
            else:
                node.body[0] = documentation
    source = ast.unparse(function) + "\n# Local packaging comment.\n"
    with patch.object(inspect, "getsource", return_value=source) as read_source:
        adapted = completion._completion_method(original)
    read_source.assert_called_once_with(original.__code__)
    assert isinstance(adapted, FunctionType)
    assert adapted.__code__ is original.__code__


def test_wrapped_method_is_refused_instead_of_auditing_its_wrapped_body() -> None:
    @functools.wraps(StrawberryGraphQLCoreExecutionContext.execute_fields)
    def instrumented() -> None:
        """An APM wrapper is a different function even with upstream metadata."""

    with (
        patch.object(inspect, "getsource") as read_source,
        pytest.raises(RuntimeError, match="wrapped graphql-core method"),
    ):
        completion._completion_method(instrumented)
    read_source.assert_not_called()


@pytest.mark.parametrize("change", ["unreadable", "different"])
def test_package_import_does_not_audit_mutation_completion(change: str) -> None:
    run_in_fresh_process(
        textwrap.dedent(
            f"""
            import inspect
            from unittest.mock import patch
            original = inspect.getsource
            def source(value):
                if getattr(value, "co_name", getattr(value, "__name__", None)) in {{
                    "execute_fields", "complete_async_iterator_value", "complete_iterable_value"
                }}:
                    if {change!r} == "unreadable":
                        raise OSError("sourceless deployment")
                    return "def execute_fields(self): pass"
                return original(value)
            with patch.object(inspect, "getsource", side_effect=source):
                from django_strawberry_framework import DjangoType, DjangoSchema
                assert DjangoType is not None and DjangoSchema is not None
            """,
        ),
        fakeshop=False,
        timeout=30,
    )


async def test_closing_a_suspended_gather_does_not_await_during_generator_exit() -> None:
    loop = asyncio.get_running_loop()
    first: asyncio.Future[object] = loop.create_future()
    second: asyncio.Future[object] = loop.create_future()
    coroutine = completion._gather_with_cancel(first, second)
    assert coroutine.send(None) is not None
    try:
        coroutine.close()
        assert not first.cancelled()
        assert not second.cancelled()
    finally:
        for future in (first, second):
            if not future.done():
                future.set_result(None)
        await asyncio.sleep(0)


def test_non_python_callable_refuses_adaptation() -> None:
    with pytest.raises(TypeError, match="Python function"):
        completion._completion_method(len)


async def test_overlapping_owners_keep_distinct_owners() -> None:
    ready = asyncio.Event()
    release = asyncio.Event()
    first = execution_context()
    second = execution_context()

    async def other() -> None:
        with completion.owned_completion(second):
            assert completion._owner.get() is second
            ready.set()
            await release.wait()
            assert completion._owner.get() is second
        assert completion._owner.get() is first

    with completion.owned_completion(first):
        task = asyncio.create_task(other())
        await ready.wait()
        assert completion._owner.get() is first
        release.set()
        await task
        assert completion._owner.get() is first
    assert completion._owner.get() is None


async def test_drain_cancels_every_settled_sibling_and_outlasts_its_owner_cancellation() -> None:
    release = asyncio.Event()
    ended: list[str] = []

    async def sibling(name: str) -> list[object]:
        try:
            _ = await release.wait()
        finally:
            ended.append(name)
        return []

    context = owning_context()

    def run() -> None:
        for name in ("first", "second"):
            context.settle_in_background([sibling(name)])

    await cancel_a_window(context, run)
    assert sorted(ended) == ["first", "second"]


async def test_work_settled_during_a_cancelled_wait_is_cancelled_and_waited_for() -> None:
    """Work a cancelled sibling's cleanup settles is cancelled too, before the window closes."""
    context = owning_context()
    ended: list[str] = []

    async def settled_late() -> None:
        try:
            _ = await asyncio.Event().wait()
        finally:
            ended.append("late")

    async def sibling() -> None:
        try:
            _ = await asyncio.Event().wait()
        finally:
            context.settle_in_background([settled_late()])
            await asyncio.sleep(0)
            ended.append("sibling")

    await cancel_a_window(context, lambda: context.settle_in_background([sibling()]))
    assert ended == ["sibling", "late"]


async def test_settling_outside_an_owned_window_stays_upstream_background_work() -> None:
    context = owning_context()
    ran: list[bool] = []

    async def sibling() -> None:
        ran.append(True)

    with completion.owned_completion(execution_context()) as settling:
        context.settle_in_background([sibling()])
        assert settling == []
    assert len(context.background_futures) == 1
    await asyncio.gather(*context.background_futures)
    assert ran == [True]


async def test_work_tracked_from_a_thread_without_a_loop_is_closed_and_not_recorded() -> None:
    """A thread without a running loop hands over nothing the window could wait for."""
    context = owning_context()

    async def work() -> None:
        """Never started."""

    tracked = work()
    with completion.owned_completion(context) as settling:
        await asyncio.to_thread(context.settle_in_background, [tracked])
        assert settling == []
    assert inspect.getcoroutinestate(tracked) == inspect.CORO_CLOSED


async def logged_by_a_cancelled_window(
    context: completion.CompletionExecutionContext,
    run: Callable[[], AwaitableOrValue[object]],
) -> list[dict[str, object]]:
    """Cancel ``run`` inside its window; return what asyncio logs once it is collected."""
    loop = asyncio.get_running_loop()
    reported: list[dict[str, object]] = []
    loop.set_exception_handler(lambda _loop, report: reported.append(report))
    try:
        await cancel_a_window(context, run)
        # Whatever nobody read is reported when it is collected.
        _ = gc.collect()
        await asyncio.sleep(0)
    finally:
        loop.set_exception_handler(None)
    return reported


async def test_a_cancelled_drain_reads_the_settled_gather_it_cancelled() -> None:
    """A cancelled window leaves asyncio no settled work to log as unretrieved."""
    context = owning_context()
    assert (
        await logged_by_a_cancelled_window(
            context,
            lambda: context.settle_in_background([asyncio.Event().wait()]),
        )
        == []
    )


async def test_a_cancelled_join_leaves_no_gather_unretrieved() -> None:
    """A cancelled join leaves asyncio no gather to log as unretrieved."""
    assert (
        await logged_by_a_cancelled_window(
            owning_context(),
            lambda: completion._gather_with_cancel(asyncio.Event().wait()),
        )
        == []
    )

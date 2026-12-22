"""Join graphql-core-owned concurrent completion before returning to its owner."""

import asyncio
import functools
from contextlib import contextmanager
from contextvars import ContextVar
from types import FunctionType, MappingProxyType
from typing import TYPE_CHECKING, ParamSpec, TypeVar

from strawberry.schema.schema import StrawberryGraphQLCoreExecutionContext
from typing_extensions import override

from .utils import introspection

if TYPE_CHECKING:
    from collections.abc import AsyncIterator, Awaitable, Callable, Generator, Iterable
    from typing import Protocol, TypeAlias

    from graphql import (
        GraphQLEnumType,
        GraphQLInterfaceType,
        GraphQLList,
        GraphQLNonNull,
        GraphQLObjectType,
        GraphQLResolveInfo,
        GraphQLScalarType,
        GraphQLType,
        GraphQLUnionType,
    )
    from graphql.execution.collect_fields import FieldDetailsList, GroupedFieldSet
    from graphql.execution.incremental.incremental_executor import DeliveryGroupMap
    from graphql.pyutils import AwaitableOrValue, Path

    _GraphQLNullableOutputType: TypeAlias = (
        GraphQLScalarType
        | GraphQLObjectType
        | GraphQLInterfaceType
        | GraphQLUnionType
        | GraphQLEnumType
        | GraphQLList[GraphQLType]
    )
    #: graphql-core's ``GraphQLOutputType``, with the list member it leaves bare
    #: parametrized by ``GraphQLList``'s own bound.
    _GraphQLOutputType: TypeAlias = (
        _GraphQLNullableOutputType | GraphQLNonNull[_GraphQLNullableOutputType]
    )
    #: What graphql-core settles in the background during the open window: the pending fields
    #: or list items a failed completion left, awaited (``drain_settling``) before it closes.
    _Settling: TypeAlias = list[asyncio.Future[list[object]]]

    class _ListCompletion(Protocol):
        """The two list-completion methods of Strawberry's execution context.

        graphql-core declares their ``item_type`` as ``GraphQLOutputType``, whose list
        member is the bare generic ``GraphQLList``; read through this view the methods
        carry ``_GraphQLOutputType`` instead and nothing Unknown.
        """

        async def complete_async_iterator_value(
            self,
            item_type: _GraphQLOutputType,
            field_details_list: FieldDetailsList,
            info: GraphQLResolveInfo[object],
            path: Path,
            async_iterator: AsyncIterator[object],
            position_context: DeliveryGroupMap | None,
        ) -> list[object]: ...

        def complete_iterable_value(
            self,
            item_type: _GraphQLOutputType,
            field_details_list: FieldDetailsList,
            info: GraphQLResolveInfo[object],
            path: Path,
            items: Iterable[object],
            position_context: DeliveryGroupMap | None,
        ) -> AwaitableOrValue[list[object]]: ...

    _ExecuteFields = Callable[
        [
            StrawberryGraphQLCoreExecutionContext,
            GraphQLObjectType,
            object,
            Path | None,
            GroupedFieldSet,
            DeliveryGroupMap | None,
        ],
        AwaitableOrValue[dict[str, object]],
    ]
    _CompleteAsyncIteratorValue = Callable[
        [
            StrawberryGraphQLCoreExecutionContext,
            _GraphQLOutputType,
            FieldDetailsList,
            GraphQLResolveInfo[object],
            Path,
            AsyncIterator[object],
            DeliveryGroupMap | None,
        ],
        Awaitable[list[object]],
    ]
    _CompleteIterableValue = Callable[
        [
            StrawberryGraphQLCoreExecutionContext,
            _GraphQLOutputType,
            FieldDetailsList,
            GraphQLResolveInfo[object],
            Path,
            Iterable[object],
            DeliveryGroupMap | None,
        ],
        AwaitableOrValue[list[object]],
    ]

#: The execution context whose generated-mutation window is open; read by identity only.
_owner: ContextVar[object | None] = ContextVar("completion_owner", default=None)

#: The open window's settle list.
_settling: "ContextVar[_Settling | None]" = ContextVar("completion_settling", default=None)

#: Strawberry's execution context, read as ``_ListCompletion``: where the two audited
#: list-completion methods are read from.
_LIST_COMPLETION: "type[_ListCompletion]" = StrawberryGraphQLCoreExecutionContext


def _as_list_completion(view: "_ListCompletion") -> "_ListCompletion":
    """Return ``view`` - a ``super()`` proxy - read as ``_ListCompletion``.

    A declared parameter is the one read the checker keeps at the declared type; an
    annotated assignment narrows back to the proxy's own class, whose two methods
    carry graphql-core's bare list.
    """
    return view


@contextmanager
def owned_completion(context: object) -> "Generator[_Settling]":
    """Mark only this generated-mutation context's async completion window.

    Auditing the three upstream methods first refuses an unsupported body before any
    completion work starts. Yields the window's settle list, which the owner drains
    (``drain_settling``) before the window closes.
    """
    _ = _completion_method(StrawberryGraphQLCoreExecutionContext.execute_fields)
    _ = _completion_method(_LIST_COMPLETION.complete_async_iterator_value)
    _ = _completion_method(_LIST_COMPLETION.complete_iterable_value)
    settling: _Settling = []
    token = _owner.set(context)
    settling_token = _settling.set(settling)
    try:
        yield settling
    finally:
        _settling.reset(settling_token)
        _owner.reset(token)


async def drain_settling(settling: "_Settling", *, cancelled: bool = False) -> None:
    """Await the background futures recorded during this completion window.

    When collection raises, graphql-core can settle pending fields or list items in the
    background. The owner waits for that work before the transaction exits. The owner's
    own cancellation (``cancelled``), or one arriving during the drain, cancels each
    recorded future once; one arriving during the drain is re-raised once the recorded
    work finishes.
    """
    interrupted = False
    while settling:
        future = settling.pop()
        if cancelled:
            _ = future.cancel()
        while not future.done():
            try:
                _ = await asyncio.wait((future,))
            except asyncio.CancelledError:  # noqa: PERF203 - cleanup must outlast repeated cancellation
                interrupted = True
                if not cancelled:
                    cancelled = True
                    _ = future.cancel()
        if not future.cancelled():
            # A cancelled gather ends holding ``CancelledError``: read it, so asyncio
            # does not log it as never retrieved.
            _ = future.exception()
    if interrupted:
        raise asyncio.CancelledError


async def _gather_with_cancel(*awaitables: "Awaitable[object]") -> list[object]:
    """Join siblings before propagating failure; cancel them only on cancellation.

    graphql-core's own ``gather_with_cancel`` cancels every sibling on the first
    failure; this join cancels none on an ordinary failure, which must not cancel a
    shared DataLoader future that a surviving branch also awaits. A ``CancelledError``
    that ends the join first, the caller's or a child's own, cancels the pending ones.
    The shielded drain
    keeps repeated caller cancellation from ending the owning mutation window before
    cleanup finishes. GeneratorExit is deliberately outside this handler: closing a
    coroutine cannot await cleanup.
    """
    futures = [asyncio.ensure_future(value) for value in awaitables]
    running = asyncio.gather(*futures)
    try:
        return await asyncio.shield(running)
    except (Exception, asyncio.CancelledError) as error:
        cancelled = isinstance(error, asyncio.CancelledError)
        if cancelled:
            for future in futures:
                if not future.done():
                    _ = future.cancel()
        # Also observe the original gather if cancellation reached its shield
        # before it delivered its own exception.
        remaining: list[Awaitable[object]] = [running, *futures]
        drain = asyncio.gather(*remaining, return_exceptions=True)
        while not drain.done():
            try:
                _ = await asyncio.shield(drain)
            except asyncio.CancelledError:  # noqa: PERF203 - cleanup must outlast repeated cancellation
                if not cancelled:
                    for future in futures:
                        if not future.done():
                            _ = future.cancel()
                cancelled = True
        if cancelled:
            raise asyncio.CancelledError from None
        raise


# Each accepted body is keyed by its docstring-free syntax digest. graphql-core 3.3.1
# and 3.3.2 share these bodies. Formatting and comments do not affect the digest.
_AUDITED = MappingProxyType(
    {
        "execute_fields": frozenset(
            {
                "ffacf6dd0fb4c965f6580b17059bd7ef16d91481cba02a89fbbe0cefd966a3e3",
            },
        ),
        "complete_async_iterator_value": frozenset(
            {
                "c84708d97b2c7fb397f313c52b17d3b4488c429cf43984477b14acb0c76ee347",
            },
        ),
        "complete_iterable_value": frozenset(
            {
                "7a51dcb90237e6258d6ffec70e7179d5bb0e798b89201edec67bb4c0322613bc",
            },
        ),
    },
)

_P = ParamSpec("_P")
_R = TypeVar("_R")


@functools.lru_cache(maxsize=8)
def _completion_method(method: "Callable[_P, _R]") -> "Callable[_P, _R]":
    """Rebuild the installed upstream method with only its gather dependency replaced.

    The selected body retains upstream field ordering, error paths and the release's
    error-collection protocol. No global in graphql-core is changed. The rebuilt
    function runs the installed method's own code object.
    """
    if not isinstance(method, FunctionType):
        raise TypeError(
            "Cannot start async generated-mutation completion: expected a Python function",
        )
    if hasattr(method, "__wrapped__"):
        raise RuntimeError(
            "Cannot start async generated-mutation completion with a wrapped graphql-core method; "
            "instrument the execution-context subclass instead of replacing the upstream method",
        )
    try:
        digest = introspection.source_digest(method.__code__)
    except (OSError, TypeError) as error:
        raise RuntimeError(
            "Cannot start async generated-mutation completion without graphql-core source; "
            "install a supported source-bearing release. Queries and synchronous execution "
            "do not require this adapter",
        ) from error
    method_name = introspection.name(method)
    if digest not in _AUDITED.get(method_name, frozenset()):
        raise RuntimeError(
            f"Cannot start async generated-mutation completion: unaudited graphql-core "
            f"{method_name} implementation. Use a supported release or audit its completion "
            "implementation",
        )
    namespace = dict(method.__globals__, gather_with_cancel=_gather_with_cancel)
    adapted = FunctionType(
        method.__code__,
        namespace,
        method_name,
        method.__defaults__,
        method.__closure__,
    )
    adapted.__kwdefaults__ = method.__kwdefaults__
    _ = functools.update_wrapper(adapted, method)
    # FunctionType preserves the audited callable code and call signature exactly, so the
    # rebuilt function takes the method's parameters and returns its result.
    return adapted


class CompletionExecutionContext(StrawberryGraphQLCoreExecutionContext):
    """Use the installed engine's completion with owned concurrent-child cleanup."""

    def _owns_completion(self) -> bool:
        return _owner.get() is self

    @override
    def execute_fields(
        self,
        parent_type: "GraphQLObjectType",
        source_value: object,
        path: "Path | None",
        grouped_field_set: "GroupedFieldSet",
        position_context: "DeliveryGroupMap | None",
    ) -> "AwaitableOrValue[dict[str, object]]":
        """Supervise concurrent completion only inside its generated mutation owner."""
        if self._owns_completion():
            execute_fields: _ExecuteFields = _completion_method(
                StrawberryGraphQLCoreExecutionContext.execute_fields,
            )
            return execute_fields(
                self,
                parent_type,
                source_value,
                path,
                grouped_field_set,
                position_context,
            )
        return super().execute_fields(
            parent_type,
            source_value,
            path,
            grouped_field_set,
            position_context,
        )

    @override
    async def complete_async_iterator_value(
        self,
        item_type: "_GraphQLOutputType",
        field_details_list: "FieldDetailsList",
        info: "GraphQLResolveInfo[object]",
        path: "Path",
        async_iterator: "AsyncIterator[object]",
        position_context: "DeliveryGroupMap | None",
    ) -> list[object]:
        """Join an async iterator's items under the sibling rule, only inside its owner."""
        if not self._owns_completion():
            return await _as_list_completion(super()).complete_async_iterator_value(
                item_type,
                field_details_list,
                info,
                path,
                async_iterator,
                position_context,
            )
        complete_async_iterator: _CompleteAsyncIteratorValue = _completion_method(
            _LIST_COMPLETION.complete_async_iterator_value,
        )
        return await complete_async_iterator(
            self,
            item_type,
            field_details_list,
            info,
            path,
            async_iterator,
            position_context,
        )

    @override
    def complete_iterable_value(
        self,
        item_type: "_GraphQLOutputType",
        field_details_list: "FieldDetailsList",
        info: "GraphQLResolveInfo[object]",
        path: "Path",
        items: "Iterable[object]",
        position_context: "DeliveryGroupMap | None",
    ) -> "AwaitableOrValue[list[object]]":
        """Join an iterable's items under the sibling rule, only inside its owner."""
        if self._owns_completion():
            complete_iterable: _CompleteIterableValue = _completion_method(
                _LIST_COMPLETION.complete_iterable_value,
            )
            return complete_iterable(
                self,
                item_type,
                field_details_list,
                info,
                path,
                items,
                position_context,
            )
        return _as_list_completion(super()).complete_iterable_value(
            item_type,
            field_details_list,
            info,
            path,
            items,
            position_context,
        )

    @override
    def settle_in_background(self, awaitables: "list[Awaitable[object]]") -> None:
        """Record what the owned window settles in the background, so the window awaits it."""
        settling = _settling.get() if self._owns_completion() else None
        if settling is None:
            super().settle_in_background(awaitables)
            return
        known = set(self.background_futures)
        super().settle_in_background(awaitables)
        settling.extend(self.background_futures - known)

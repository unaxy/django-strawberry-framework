"""Window that joins a generated mutation's async payload completion before its atomic exits."""

import asyncio
import functools
from contextlib import contextmanager
from contextvars import ContextVar
from types import FunctionType, MappingProxyType
from typing import TYPE_CHECKING, ParamSpec, TypeVar

from strawberry.schema.schema import StrawberryGraphQLCoreExecutionContext
from strawberry.utils.await_maybe import await_maybe
from strawberry.utils.inspect import in_async_context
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
    #: What graphql-core settles in the background during the open window, which waits for it
    #: before closing: the pending fields or list items of a failed completion, and work a
    #: resolver hands to ``info.async_helpers.track``.
    _Settling: TypeAlias = list[asyncio.Future[object]]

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
    """Open the async completion window of ``context``, a generated mutation's execution.

    Auditing the three upstream methods first refuses an unsupported body before any
    completion work starts. Yields the window's settle list, which ``complete_owned``
    waits for before the window closes.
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


async def complete_owned(context: object, run: "Callable[[], AwaitableOrValue[object]]") -> object:
    """Complete one generated mutation field inside its own window, and return its value.

    The window waits for everything graphql-core settles in the background before it
    closes. The completion's own cancellation, or one arriving during the wait, cancels
    all of that work still pending, each future once.
    """
    with owned_completion(context) as settling:
        cancelled = False
        try:
            return await await_maybe(run())
        except asyncio.CancelledError:
            cancelled = True
            raise
        finally:
            if await _outlast(settling, cancelled=cancelled) and not cancelled:
                raise asyncio.CancelledError


async def _outlast(futures: "_Settling", *, cancelled: bool) -> bool:
    """Wait until every one of ``futures`` is done; return whether a cancellation was seen.

    ``cancelled`` on entry, or a cancellation arriving during the wait, cancels the
    pending futures together, each once; a repeated cancellation only waits on.
    ``futures`` may grow during the wait: a late entry is waited for, and is cancelled
    too once a cancellation was seen.
    """
    told = 0
    while pending := [future for future in futures if not future.done()]:
        if cancelled:
            for future in futures[told:]:
                _ = future.cancel()
            told = len(futures)
        try:
            _ = await asyncio.wait(pending)
        except asyncio.CancelledError:
            cancelled = True
    return cancelled


async def _gather_with_cancel(*awaitables: "Awaitable[object]") -> list[object]:
    """Join siblings before propagating failure; cancel them only on cancellation.

    graphql-core's own ``gather_with_cancel`` cancels every sibling on the first
    failure; this join cancels none on an ordinary failure, which must not cancel a
    shared DataLoader future that a surviving branch also awaits. A ``CancelledError``
    that ends the join first, the caller's or a child's own, cancels the pending ones,
    and so does a caller cancellation arriving while a failed join waits for them.
    Repeated cancellation does not end the wait, so the owning window cannot close
    before their cleanup finishes. GeneratorExit is deliberately outside this handler:
    closing a coroutine cannot await cleanup.
    """
    futures: _Settling = [asyncio.ensure_future(value) for value in awaitables]
    running = asyncio.gather(*futures)
    try:
        return await asyncio.shield(running)
    except (Exception, asyncio.CancelledError) as error:
        # A cancellation reaches the shield before the gather has its own outcome: read
        # that outcome when it comes, so asyncio does not log it as never retrieved.
        running.add_done_callback(lambda joined: joined.exception())
        if await _outlast(futures, cancelled=isinstance(error, asyncio.CancelledError)):
            raise asyncio.CancelledError from None
        raise


# The accepted bodies of each method, as docstring-free syntax digests. graphql-core 3.3.1
# and 3.3.2 share these bodies. Formatting and comments do not affect a digest.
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

    Refuses a method that is not a plain Python function, is wrapped, has no readable
    source, or whose body is not in ``_AUDITED``. The rebuilt function runs the installed
    method's own code object, so its signature, field ordering, error paths and error
    collection stay upstream's. No global in graphql-core is changed.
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
    return adapted


class CompletionExecutionContext(StrawberryGraphQLCoreExecutionContext):
    """Strawberry's execution context, with sibling joins owned by an open mutation window.

    Outside its own window every method is ``super()``'s. Inside it the three completion
    methods run the audited bodies read from Strawberry's class, so a class placed after
    this one in a subclass's bases is not consulted for them.
    """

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
        """Execute the fields, joining siblings by ``_gather_with_cancel`` inside the window."""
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
        """Complete the iterator's items, joined as in ``execute_fields``."""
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
        """Complete the items, joined as in ``execute_fields``."""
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
        """Record what the owned window settles in the background, so the window awaits it.

        In a thread without a running loop the work can never run: graphql-core closes it
        and nothing is recorded.
        """
        settling = _settling.get() if self._owns_completion() and in_async_context() else None
        if settling is None:
            super().settle_in_background(awaitables)
            return
        futures: _Settling = [asyncio.ensure_future(value) for value in awaitables]
        super().settle_in_background([*futures])
        settling.extend(futures)

"""Which GraphQL executor is driving this resolver, as a fact rather than a guess.

A field factory that can serve both execution surfaces has to know which one is
running, because the two want different return values: the asynchronous executor
awaits a coroutine and consumes an ``AsyncIterable``, and the synchronous one
completes neither - it cancels the top-level awaitable, answers with its own
generic completion failure, and leaves every inner coroutine unawaited.

**Execution mode and ambient-loop presence are two facts, and they disagree.**
``strawberry.utils.inspect.in_async_context`` answers whether a loop is running
in this thread, which is the right question for "may I touch the ORM here" and
the wrong one for "which executor is driving me". ``Schema.execute_sync`` is
callable while a loop is running - most directly from a resolver inside an
asynchronous operation, which is a nesting shape this package supports - and on
that path the loop is running while the synchronous executor holds the
operation. A field that read the loop there would build exactly the value that
executor cannot complete.

``schema.py::DjangoSchema.get_extensions`` receives the executor's ``sync``
flag at the managed entry points and places a mode marker in the chain.
``extensions/operation_state.py::DjangoExtensionsRunner`` binds that mode for
the operation scope, around result collection, and around each stream resume.
Resetting the token restores the caller's mode when a nested scope exits. An
async operation's binding can also be inherited by a worker thread with no
running loop.

Two questions are asked of that one fact, and they are different questions:

- :func:`operation_is_async` reads the executor mode for code that handles its
  own dispatch.
- :func:`async_execution` decides whether a resolver may hand back a value
  that requires asynchronous completion. It refuses a bound sync mode when
  the current thread has a running loop.

A plain ``strawberry.Schema`` or a markerless runner installs no mode.
An enclosing binding remains visible.
With no binding, both readers use the current thread's running-loop state.
"""

from __future__ import annotations

from contextvars import ContextVar, Token
from enum import Enum

from strawberry.utils.inspect import in_async_context

from .querysets import SyncMisuseError

__all__ = (
    "OperationMode",
    "async_execution",
    "bind_operation_mode",
    "current_operation_mode",
    "operation_is_async",
)


class OperationMode(Enum):
    """The GraphQL executor an operation is being driven by.

    Settled by the entry point the caller chose - ``execute_sync`` is
    :attr:`SYNC`, ``execute``, ``stream`` and ``subscribe`` are :attr:`ASYNC` -
    and never by anything about the thread the operation happens to run in.
    """

    SYNC = "sync"
    ASYNC = "async"


#: The executor mode bound in the current context, or ``None`` if there is no binding.
_OPERATION_MODES: ContextVar[OperationMode | None] = ContextVar(
    "django_strawberry_framework_operation_mode",
    default=None,
)


def bind_operation_mode(
    mode: OperationMode,
) -> tuple[ContextVar[OperationMode | None], Token[OperationMode | None]]:
    """Bind ``mode`` here and hand the owner back the variable and token that undo it.

    The scope owner resets the token in the context where it bound the mode.
    """
    return _OPERATION_MODES, _OPERATION_MODES.set(mode)


def current_operation_mode() -> OperationMode | None:
    """Return the executor mode bound in this context, or ``None`` if there is no binding."""
    return _OPERATION_MODES.get()


def operation_is_async() -> bool:
    """Return whether the bound mode is asynchronous, with an ambient fallback.

    An existing mode binding takes precedence. Without a binding, use the
    current thread's running-loop state.
    """
    mode = current_operation_mode()
    if mode is None:
        return in_async_context()
    return mode is OperationMode.ASYNC


def async_execution() -> bool:
    """Return whether this resolver may hand back a value that requires asynchronous completion.

    A bound async mode returns true. A bound sync mode returns false when the
    current thread has no running loop and raises ``SyncMisuseError`` when it
    does. With no bound mode, dispatch follows the ambient loop.

    The synchronous executor cannot complete an awaitable or an async-only
    iterable.
    """
    if current_operation_mode() is OperationMode.SYNC and in_async_context():
        raise SyncMisuseError(
            "This operation is running under the synchronous GraphQL executor "
            "while an event loop is running in this thread, so a field cannot "
            "return a value only the asynchronous executor can complete. Use "
            "`await schema.execute(...)` for this operation, or run the "
            "synchronous call in a worker thread.",
        )
    return operation_is_async()

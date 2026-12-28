"""The WebSocket Host boundary, the GraphQL consumer, and its two revalidation checkpoints.

**The consumer.** ``build_revalidating_consumer_class(GraphQLWSConsumer)`` returns
``GraphQLWebSocketConsumer``, which revalidates the session actor at two checkpoints
(spec-046 Decisions 11 and 16) and writes the refreshed actor back onto ``scope["user"]``:

1. **operation admission** - ``handle_subscribe`` (``graphql-transport-ws``) and
   ``handle_start`` (legacy ``graphql-ws``): may a NEW operation start;
2. **the outbound information-bearing frame** - the adapter's ``send_json``, which every
   frame of both protocols goes through: may an ALREADY-ADMITTED operation still send
   ``next`` / ``data`` / an operation-scoped ``error``. A running subscription never
   returns through admission, so without this one it would outlive a revocation.

``complete``, ``connection_ack``, ``ping`` / ``pong``, ``ka`` and every other control frame
take no actor validation, but wait on the same lease and stop at a decided revocation.

**Revocation is connection-scoped.** The first failed validation suppresses the pending
frame, closes the socket with ``4403`` / ``"Forbidden"`` and sends no operation error: the
close IS the rejection. From the DECISION on, no JSON frame reaches the socket. The actor is
never downgraded to anonymous. A same-connection ``logout`` is a revocation too (legacy
``graphql-ws`` runs no mutation): its own reply is suppressed like any other frame, and a
client that wants to keep working opens a new socket. ``_ConnectionRevocation`` holds the
close's states.

**A revoked operation is ended, not cancelled.** ``_StopAwareSchema`` replaces the protocol
handler's own ``self.schema``, and its ``subscribe`` and ``stream`` return
``_stop_aware_results``, a generator that returns once the connection is revoked, so
upstream's result loop ends normally. ``asyncio.Task.cancel()`` cannot do this: it is
delivered at an await that yields to the loop, and an operation whose next value is always
ready has none. The two names are every schema read the supported handlers make; any other
raises ``AttributeError`` instead of running unstoppable.
``tests/test_routers.py::test_the_stop_aware_schema_covers_every_upstream_schema_read``
re-derives that set from the installed Strawberry.

**One lease per connection, held through the send** (``utils/sessions.py::actor_lease``): it
spans the validation or cache decision, the revoked transition and the send, and the auth
layer's ``logout`` takes the same lease. Released any earlier, a sibling task could see the
revocation while an authorized frame was still unsent. The cost is that one connection's
frames, control frames included, wait for each other and for a session read.

**Sizing a deployment.** ``channels.auth.get_user`` is thread-sensitive, so every
connection's actor read in a process shares ONE executor thread: the ceiling on revalidated
frames is per PROCESS, and one stalled read stalls every connection. Two settings move it. A
positive ``websocket_revalidation_window`` removes reads: it is the maximum age of a
successful validation that may authorize an admission or an information-bearing frame, and
``0.0`` (the default) reads at every checkpoint. A positive ``CONN_MAX_AGE`` keeps the
database connection, which makes each read cheaper and removes none; it needs
``CONN_HEALTH_CHECKS``, or the first read after a dropped connection closes a valid socket.
A faster session backend does not help. The session database's own timeouts bound a stalled
read; this module sets none. An idle socket reads nothing, and a revoked one stays open until
its next checkpoint. Decision 16 has the measurements.

**A frame the protocol cannot dispatch** closes the connection rather than leaving it open
with nothing reading it (``_contain_message_loop_failure``).

**The Host boundary** (spec-046 Decision 19). ``DjangoWebSocketHostValidator`` is the
outermost wrapper ``routers.py`` composes. Channels' ``AllowedHostsOriginValidator`` reads the
``Origin`` header alone and Django never sees the handshake, so nothing else checks its
``Host``. The validator calls Django's own ``HttpRequest.get_host()``; only
``DisallowedHost`` becomes a denial, and any other exception propagates, since a bug that
denied every handshake would look like correct enforcement. Host and Origin stay two checks,
neither standing in for the other. Later supported Strawberry releases check the Origin again
in the consumer: the package consumer answers that hook ``True``
(``is_websocket_origin_allowed``), and an injected one keeps upstream's answer, so it may
refuse a handshake the router admitted and never admit one the router refused.

Importing this module is ``channels``-free, which lets ``routers.py`` import it above its own
guard, and nothing here imports the opt-in ``django_strawberry_framework.auth``; a test
asserts both. The consumer class is function-local, so there is nothing to import: a project
takes the default or injects its own ``websocket_consumer_class``.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import math
import time
from io import BytesIO
from typing import TYPE_CHECKING, TypeVar, get_origin

from django.core.exceptions import DisallowedHost
from django.core.handlers.asgi import ASGIRequest
from typing_extensions import override

from . import logger
from ._json_decode import decode_json
from .exceptions import ConfigurationError
from .utils import introspection
from .utils._narrowing import (
    is_class,
    optional_instance,
    read_attr,
    require,
)
from .utils.sessions import (
    actor_lease,
    connection_was_authenticated,
    is_authenticated_actor,
    note_authenticated_actor,
    scope_key,
    session_store_class,
)
from .utils.typing import call_forwarded

if TYPE_CHECKING:
    from collections.abc import AsyncGenerator, Awaitable, Callable, Mapping, MutableMapping
    from typing import Protocol

    from asgiref.typing import (
        ASGI3Application,
        ASGIReceiveCallable,
        ASGISendCallable,
        WebSocketScope,
    )
    from strawberry.channels import GraphQLWSConsumer
    from strawberry.schema import BaseSchema
    from typing_extensions import TypeIs

    class _RevocationOwner(Protocol):
        """The consumer as the stop-aware result source reads it: its revocation state."""

        @property
        def _revocation(self) -> _ConnectionRevocation: ...

    class _RevalidatedConsumer(_RevocationOwner, Protocol):
        """The consumer as the revalidation decision reads it.

        ``scope`` is the connection's ASGI scope, a plain ``dict`` that Channels'
        middleware and the package both write to, hence the open value type.
        """

        @property
        def scope(self) -> MutableMapping[str, object]: ...

        @property
        def revalidation_window(self) -> float: ...

    class _ClosableSocket(Protocol):
        """The WebSocket adapter's close, the one write every refusal makes."""

        async def close(self, *, code: int, reason: str) -> None:
            """Close the socket with the WebSocket close ``code`` and ``reason``."""

    class _SocketClose(Protocol):
        """An adapter's bound ``close``: the WebSocket close ``code`` and ``reason``, by keyword."""

        async def __call__(self, *, code: int, reason: str) -> None:
            """Close the socket with the WebSocket close ``code`` and ``reason``."""

    class _GatedSocket(_ClosableSocket, Protocol):
        """The WebSocket adapter as the checkpoints read it: its close and its consumer."""

        @property
        def ws_consumer(self) -> _RevalidatedConsumer: ...

    # The three upstream classes ``build_revalidating_consumer_class`` derives from, as the
    # subclasses it builds use them. The factory reads each off the base consumer at run
    # time and proves the hooks it overrides are there (``_declares_hooks``) before
    # deriving from it; these shapes are what that proof lets the checker assume.
    class _HandlerShape:
        """An upstream protocol handler: its consumer, its socket, its schema and its loop."""

        view: _RevalidatedConsumer
        websocket: _GatedSocket
        connection_acknowledged: bool

        def __init__(self, *args: object, **kwargs: object) -> None:
            """Upstream's handler initializer, forwarded verbatim."""

        @property
        def schema(self) -> BaseSchema: ...

        # basedpyright: the slot is read as upstream's schema and overwritten with the wrapper
        @schema.setter
        def schema(self, _value: _StopAwareSchema, /) -> None: ...  # pyright: ignore[reportPropertyTypeMismatch]

        async def handle(self) -> None:
            """Upstream's message loop."""

    class _TransportWSHandlerShape(_HandlerShape):
        """The ``graphql-transport-ws`` handler's admission hook."""

        async def handle_subscribe(self, _message: Mapping[str, object], /) -> None:
            """Upstream's ``subscribe`` frame handler (upstream passes the frame positionally)."""

    class _GraphQLWSHandlerShape(_HandlerShape):
        """The legacy ``graphql-ws`` handler's admission hook."""

        async def handle_start(self, _message: Mapping[str, object], /) -> None:
            """Upstream's ``start`` frame handler (upstream passes the frame positionally)."""

    class WebSocketAdapterShape:
        """The WebSocket adapter a package consumer installs: its consumer, its sends, its close."""

        ws_consumer: _RevalidatedConsumer

        def __init__(self, *args: object, **kwargs: object) -> None:
            """Upstream's adapter initializer, forwarded verbatim."""

        async def send_json(self, _message: Mapping[str, object], /) -> None:
            """Write one protocol frame (upstream passes the frame positionally)."""

        close: _SocketClose


#: The outgoing frame a revalidated send hands to the transport unchanged.
_MessageT = TypeVar("_MessageT")

#: The default revalidation window, in seconds: ``0.0`` revalidates at every
#: security checkpoint. Spelled ONCE here and imported by ``routers.py`` for its
#: ``websocket_revalidation_window=`` keyword default, so the number cannot
#: drift between the constructor and the consumer (spec-046 Decision 11).
_DEFAULT_REVALIDATION_WINDOW = 0.0

#: The ONE close the package uses for a revoked connection, at BOTH checkpoints
#: and on both protocols: upstream's own ``4403`` / ``"Forbidden"``, byte-identical
#: to what ``graphql-transport-ws``'s ``handle_connection_init`` sends when
#: ``on_ws_connect`` raises ``ConnectionRejectionError``. Reusing it verbatim is the
#: non-disclosure property, by construction: every revocation closes identically, so the wire
#: cannot tell "your session was revoked" from "your session was flushed", from
#: "the user was disabled", from "the revalidation read failed", or, on
#: ``graphql-transport-ws``, from a connect-time rejection (legacy ``graphql-ws``
#: answers that one with ``connection_error`` and a ``1011`` close). The
#: neighbouring codes upstream spends (4400 invalid message, 4401 unauthorized,
#: 4408 init timeout, 4409 duplicate id, 4429 repeated init) all describe
#: something else, and a bespoke code was considered and rejected: it would be a
#: package-specific signal announcing exactly which refusal fired.
_REVOCATION_CLOSE_CODE = 4403
_REVOCATION_CLOSE_REASON = "Forbidden"

#: The bounded number of close attempts one connection's revocation may spend:
#: the first attempt plus exactly ONE retry. Checkpoints are client-driven, so an
#: unbounded retry would hand a client an amplification lever - one attempted
#: close per frame it chooses to provoke - and the realistic raise set is not
#: transient (a disconnected transport, a server state assertion, an ``OSError``),
#: so a third attempt cannot succeed where the first two did not. Past the bound
#: the connection is ABANDONED: no further attempt, and the outbound gate stays
#: fail-closed for every information-bearing frame, which is the property that
#: does not depend on the close reaching the wire.
_MAX_REVOCATION_CLOSE_ATTEMPTS = 2

#: The five states of one connection's revocation. ``PERMITTED`` is the only one
#: in which a checkpoint may authorize anything; the other four all deny, and
#: differ only in what they say about the close. Spelled as module constants
#: rather than derived from a set of booleans so that "revoked but no close in
#: flight and a retry permitted" is a state with a name instead of a conjunction
#: a future reader has to reconstruct.
_REVOCATION_PERMITTED = "permitted"
_REVOCATION_DECIDED = "decided"
_REVOCATION_CLOSING = "closing"
_REVOCATION_CLOSED = "closed"
_REVOCATION_ABANDONED = "abandoned"

#: The frame types that carry operation information, and therefore the ones the
#: outbound checkpoint gates: ``next`` (graphql-transport-ws), ``data`` (legacy
#: graphql-ws), and the operation-scoped ``error`` both protocols use for
#: pre-execution and other operation errors. Every other frame type either belongs
#: to connection control (``connection_ack``, ``connection_error``, ``ping``,
#: ``pong``, ``ka``) or announces an ending rather than a payload (``complete``).
#: Their payloads remain upstream-owned; the adapter still serializes their writes
#: with the connection's revocation decision.
_INFORMATION_BEARING_FRAME_TYPES = frozenset({"next", "data", "error"})

#: Both protocols use the transport-ws invalid-message close for exceptions in
#: the frame-shape family. Revocation has its own close path.
_INVALID_MESSAGE_CLOSE_CODE = 4400
_INVALID_FRAME_CLOSE_REASON = "Failed to parse message"

#: Other ordinary loop exceptions use RFC 6455's ``1011``. The client gets a
#: fixed reason and the server log gets the traceback.
_INTERNAL_ERROR_CLOSE_CODE = 1011
_INTERNAL_ERROR_CLOSE_REASON = "Internal error"

#: The exception classes a hostile or malformed FRAME actually raises out of
#: a dispatch loop, and therefore the ones the invalid-message close speaks
#: for: ``TypeError`` (indexing or hashing a value that is not the object the
#: dispatcher assumes - a JSON scalar or array frame, an unhashable operation id,
#: a non-mapping payload), ``KeyError`` (a legacy frame missing a field the
#: dispatcher reads unconditionally - no ``type``, no ``payload``, no ``id``;
#: transport-ws closes ``4400`` on its own ``KeyError``), and
#: ``RecursionError`` (a document nested past the parser's stack budget, raised
#: inside the ``async for`` over ``iter_json``).
#: The type determines the refusal. A server-side exception in the frame-shape
#: family receives the invalid-message refusal too.
_CLIENT_FRAME_SHAPE_ESCAPES = (TypeError, KeyError, RecursionError)

#: The private scope key holding the last successful revalidation's monotonic
#: timestamp, written only when a window is configured. Namespaced with the
#: distribution name exactly like ``auth/sessions.py::_SCOPE_LOCK_KEY``, so it
#: can never collide with an ASGI key set by Channels, Django, or consumer
#: middleware.
_REVALIDATED_AT_SCOPE_KEY = scope_key("ws_revalidated_at")


def _monotonic() -> float:
    """Return the monotonic clock, in seconds.

    A monotonic reading, never a wall clock: a system clock step must not be
    able to widen or collapse a revalidation window. It is a named module-level
    function because it is also the documented test seam - the window tests
    advance the clock by monkeypatching this name rather than sleeping through a
    real interval, which keeps them deterministic under ``-W error`` / ``-n
    auto``.
    """
    return time.monotonic()


def _unusable_window_error(value: object) -> ConfigurationError:
    """Build the ONE rejection every unusable-window arm raises.

    A single message for a single domain: the arms below differ in *how* they
    detect an unusable value, not in what the deployment has to change. The
    value's tail goes through ``utils/introspection.py::describe``, which renders an
    integer through the builtin ``int`` slot, so an integer too large for
    CPython to render reads as unprintable instead of raising (see
    ``resolved_revalidation_window``).
    """
    return ConfigurationError(
        "websocket_revalidation_window must be a finite number of seconds >= 0.0 that "
        "converts to a float (0.0 revalidates the session actor at every operation "
        "admission and before every information-bearing operation frame); got "
        f"{introspection.describe(value)}.",
    )


def resolved_revalidation_window(value: object) -> float:
    """Validate ``websocket_revalidation_window`` and return it as a ``float``.

    Accepts a finite built-in ``int`` or ``float`` at or above ``0.0`` and raises
    ``ConfigurationError`` for anything else, when the router is constructed (spec-046
    Decision 11 has the domain and why it has no upper bound).

    The type test is exact because a subclass can override ``__float__``, and its exception
    would escape in place of the ``ConfigurationError``; ``bool`` is refused by the same
    test. The conversion runs before the sign and finiteness tests because an ``int`` such
    as ``10**10000`` has no ``float`` image, and ``math.isfinite`` would raise
    ``OverflowError`` on it.
    """
    if type(value) is not int and type(value) is not float:
        raise _unusable_window_error(value)
    try:
        window = float(value)
    except OverflowError as exc:
        # Chained, not swallowed: the cause names WHY the number is unusable
        # ("int too large to convert to float") under the package's own error.
        raise _unusable_window_error(value) from exc
    if window < 0 or not math.isfinite(window):
        raise _unusable_window_error(value)
    return window


if TYPE_CHECKING:

    class RevalidatingGraphQLWSConsumer(GraphQLWSConsumer):
        """The class ``build_revalidating_consumer_class`` returns, as checkers see it.

        The runtime class is function-local to the factory, so this declaration
        names what it adds to upstream's consumer: the ``revalidation_window``
        initkwarg and the per-connection revocation state.
        """

        revalidation_window: float
        _revocation: _ConnectionRevocation
        # basedpyright: channels-stubs types the scope as its closed ``_ChannelScope``
        # TypedDict; Channels' scope is a plain dict that its middleware and the package
        # both extend with their own keys (the actor lease, the session lock)
        scope: MutableMapping[str, object]  # pyright: ignore[reportIncompatibleVariableOverride]
        # The three gated classes the package consumer installs over upstream's.
        # basedpyright: upstream types each slot over its own handler / adapter classes; the
        # package consumer installs the subclasses these shapes describe
        graphql_transport_ws_handler_class: type[_TransportWSHandlerShape]  # pyright: ignore[reportIncompatibleVariableOverride]
        # basedpyright: as above, upstream's legacy handler slot
        graphql_ws_handler_class: type[_GraphQLWSHandlerShape]  # pyright: ignore[reportIncompatibleVariableOverride]
        websocket_adapter_class: type[WebSocketAdapterShape]

        # basedpyright: a checker-only declaration whose body never runs; the factory's
        # function-local ``GraphQLWebSocketConsumer.__init__`` is the one that calls the base
        def __init__(self, *args: object, **kwargs: object) -> None:  # pyright: ignore[reportMissingSuperCall]
            """Upstream's initializer, forwarded verbatim.

            The generated consumer's own ``__init__`` takes the ``revalidation_window``
            initkwarg before forwarding the rest here, so this level declares none.
            """


def _is_attempt_task(value: object, /) -> TypeIs[asyncio.Task[object]]:
    """Return whether ``value`` is an ``asyncio.Task``: a close attempt."""
    return isinstance(value, asyncio.Task)


class _ConnectionRevocation:
    """One connection's revocation decision and the state of its ``4403`` close.

    Five states, and every transition between them (spec-046 Decision 16):

    * ``PERMITTED`` - nothing has failed validation. The ONLY state in which a
      checkpoint may authorize an operation or a frame. ``decide()`` moves it to
      ``DECIDED``.
    * ``DECIDED`` - revocation is published, no close attempt is in flight, and one is
      still permitted. Reached from ``PERMITTED`` by ``decide()``, and from ``CLOSING``
      when an attempt RAISED with the attempt bound not yet spent. ``close()`` moves it
      to ``CLOSING``.
    * ``CLOSING`` - a connection-owned attempt is in flight, and every checkpoint that
      arrives here awaits THAT attempt. The attempt itself moves it to ``CLOSED``,
      ``DECIDED`` or ``ABANDONED``; one cancelled before its body starts cannot, so
      ``settle()`` or the next ``close()`` moves it to ``ABANDONED``.
    * ``CLOSED`` - terminal. An attempt's own ``await`` on the adapter's ``close``
      returned, so a ``4403`` was committed to the transport.
    * ``ABANDONED`` - terminal. No close ever completed and none ever will: either the
      attempt bound (``_MAX_REVOCATION_CLOSE_ATTEMPTS``) is spent, or the connection's
      final teardown cancelled the attempt in flight.

    ``decide()`` is synchronous and runs before any await, so every checkpoint refuses on
    ``revoked`` without a session read.

    ``settle()`` runs once, from the connection's ``disconnect``. A cancellation delivered
    there cancels the attempt, awaits it to completion and is then re-raised, so no attempt
    outlives its connection.
    """

    __slots__: tuple[str, ...] = ("attempt", "attempts", "state")

    def __init__(self) -> None:
        self.state: str = _REVOCATION_PERMITTED
        self.attempt: asyncio.Task[None] | None = None
        self.attempts: int = 0

    @property
    def revoked(self) -> bool:
        """Whether this connection has been revoked, whatever its close has done.

        The read-free denial every checkpoint - and the stop-aware result source -
        consults. It is a latch in meaning: ``PERMITTED`` is never re-entered.
        """
        return self.state != _REVOCATION_PERMITTED

    def decide(self) -> None:
        """Publish the revocation decision, synchronously and before any await."""
        if self.state == _REVOCATION_PERMITTED:
            self.state = _REVOCATION_DECIDED

    async def close(self, websocket: _ClosableSocket) -> None:
        """Start a close attempt if one is permitted, or await the one already in flight.

        Callers hold the connection's actor lease, so the state read and the task
        creation below cannot interleave with another checkpoint's - which is what
        makes "at most one attempt in flight" true by construction rather than by
        a second lock.

        The attempt is a task the CONNECTION owns, and ``asyncio.shield`` is what
        makes that ownership real rather than nominal: a plain ``await`` on a task
        installs it as the awaiter's ``_fut_waiter``, so cancelling the awaiter
        cancels the awaited task too, and the close a client-cancellable operation
        happened to start would die with that operation. Shielding costs one future per
        waiting caller, and it takes nothing away from the outcome record:
        ``_attempt_close`` is the task that awaits the transport, so it is the one that
        records what happened. An attempt cancelled before that body starts records
        nothing, so its state is set here.
        """
        if self.state == _REVOCATION_DECIDED:
            self.attempts += 1
            self.state = _REVOCATION_CLOSING
            self.attempt = asyncio.create_task(self._attempt_close(websocket))
        if self.state == _REVOCATION_CLOSING:
            # ``CLOSING`` is entered only together with the ``create_task`` store above,
            # so an attempt task is always held here; a state without one is a defect,
            # refused before anything is sent.
            attempt = require(self.attempt, _is_attempt_task)
            if attempt.done() and attempt.cancelled():
                self.state = _REVOCATION_ABANDONED
                return
            _ = await asyncio.shield(attempt)

    async def settle(self) -> None:
        """End this connection's close attempt, if it ever started one.

        The connection's own teardown hook, so an attempt whose starting checkpoint
        was cancelled is still finished by somebody before the ASGI application
        returns - a task the connection owns must not outlive the connection. It
        never STARTS an attempt: teardown is not a security checkpoint, and a
        socket that is already being disconnected has nothing left to refuse.

        This is the attempt's TERMINAL owner, which is what makes the ownership
        claim true rather than nominal. The wait is shielded for the reason ``close``
        shields - a bystander's cancellation must not kill a close that is nearly
        committed - but a cancellation delivered HERE is not a bystander's: nobody
        comes after. Shielding alone would let the caller return while the task it
        was settling stayed suspended on a transport that is going away, so the
        cancellation is instead answered by cancelling the attempt, awaiting it to
        completion, and re-raising - the caller's cancellation is honoured, and no
        task retains this connection past it.
        """
        if self.attempt is None:
            return
        if self.attempt.done():
            if self.attempt.cancelled():
                self.state = _REVOCATION_ABANDONED
            return
        try:
            await asyncio.shield(self.attempt)
        except asyncio.CancelledError:
            _ = self.attempt.cancel()
            # Suppressed, not swallowed: the attempt answers a cancellation it was
            # handed with ``CancelledError`` of its own, and re-raising the caller's
            # below is what propagates the one that matters.
            with contextlib.suppress(asyncio.CancelledError):
                await self.attempt
            raise

    async def _attempt_close(self, websocket: _ClosableSocket) -> None:
        """Commit one ``4403`` close, and record what actually happened.

        Runs as the connection's own task and records the outcome AFTER its own await
        returns. The close goes through the adapter, the path every close in upstream's
        protocol handlers takes.

        A cancellation is terminal, because only the connection's final teardown cancels
        this task: the state moves to ``ABANDONED`` and the ``CancelledError`` is re-raised.
        A task cancelled before this body starts records nothing; ``settle`` or the next
        ``close`` does. Any other ``Exception`` is recorded and NOT re-raised, so an attempt
        whose awaiter was cancelled leaves no unretrieved exception behind (spec-046
        Decision 16).
        """
        try:
            await websocket.close(code=_REVOCATION_CLOSE_CODE, reason=_REVOCATION_CLOSE_REASON)
        except asyncio.CancelledError:
            self.state = _REVOCATION_ABANDONED
            raise
        except Exception:
            self.state = (
                _REVOCATION_DECIDED
                if self.attempts < _MAX_REVOCATION_CLOSE_ATTEMPTS
                else _REVOCATION_ABANDONED
            )
            logger.exception(
                "GraphQLWebSocketConsumer: the revoked connection's close could not be "
                "committed to the transport (attempt %s of %s). Information-bearing frames "
                "stay refused on this connection either way; the next security checkpoint "
                "retries the close while the attempt bound allows it.",
                self.attempts,
                _MAX_REVOCATION_CLOSE_ATTEMPTS,
            )
            return
        self.state = _REVOCATION_CLOSED


async def revalidate_operation_actor(handler: _HandlerShape) -> bool:
    """Admission checkpoint: return whether a NEW operation may start on this connection.

    ``True`` lets upstream run the operation. ``False`` means the connection was revoked
    and its socket closed, so the caller only skips its ``super()`` delegation. Nothing is
    sent on the way out: the close IS the rejection (spec-046 Decision 16).

    ``handler`` is duck-typed. It needs upstream's ``connection_acknowledged`` flag (both
    handlers set it in ``__init__`` and flip it in ``handle_connection_init``), ``view``
    (which IS the consumer, so the ASGI scope is ``handler.view.scope``), and ``websocket``
    (the adapter instance, which is where the close lives).

    The session load and the user load each resolve their alias through Django's own
    ``router.db_for_read``, the authority ``utils/permissions.py::resolve_auth_aliases``
    reads. The load is not always a pure read: once the password hash no longer matches,
    ``get_user`` deletes the stored session record. It holds the connection's actor lease
    and takes no *session* lock: ``auth/sessions.py::scope_session_lock`` serializes
    ``login`` / ``logout`` on the connection's own session object, and this loads a private
    store.

    With ``SESSION_ENGINE`` set to Django's signed-cookie engine there is no server-side
    record, so a logout made elsewhere is not observable here and the socket stays open. A
    disabled or deleted user, a rotated password and a cookie older than
    ``SESSION_COOKIE_AGE`` remain observable there.
    """
    # The handshake is not complete, so upstream's own ``4401 Unauthorized``
    # close must be what the client sees. No session read.
    if not handler.connection_acknowledged:
        return True

    async with actor_lease(handler.view.scope):
        return await _authorized_or_revoked(handler.websocket)


async def send_revalidated_operation_frame(
    websocket: _GatedSocket,
    message: _MessageT,
    send: Callable[[_MessageT], Awaitable[None]],
) -> None:
    """Outbound checkpoint: send one information-bearing frame, or revoke.

    The connection's actor lease spans the validation or cache decision, the revoked-state
    transition, and ``send`` itself. ``send`` is the LAST thing inside the lease because it
    is asynchronous: a same-connection ``logout`` could otherwise complete between the
    authorization and the write. ``send`` is the adapter's own ``super().send_json``, so the
    delegation is upstream's serialize-and-write path, unchanged.

    This function suppresses and revokes; it does NOT end the operation.
    ``_stop_aware_results`` ends it, at its result loop's next iteration. The protocols'
    subscription-limit ``error`` frame has no operation to end: both handlers emit it from
    the connection's own message-loop task, and the close alone is the rejection there
    (spec-046 Decision 16).
    """
    async with actor_lease(websocket.ws_consumer.scope):
        if await _authorized_or_revoked(websocket):
            await send(message)


async def _authorized_or_revoked(websocket: _GatedSocket) -> bool:
    """Return whether the connection may proceed **now**, revoking it when it may not.

    The ONE decision both checkpoints await, with the one response to a refusal, which
    is what keeps admission and the outbound gate from drifting apart. The caller holds
    the connection's actor lease, because the outbound checkpoint must still hold it
    while it sends.
    """
    consumer = websocket.ws_consumer
    # The left arm short-circuits, so an already-revoked connection denies without a
    # session read of its own. A client can still have pipelined this frame before the
    # close reached it, so that arm is reachable rather than defensive - and it must stay
    # read-free, which is what makes the denial stable at no further database cost. It
    # still routes through ``_revoke_connection``, because "revoked" does not imply
    # "closed": an earlier attempt may have raised, and this checkpoint is the next
    # permitted one.
    if not consumer._revocation.revoked and await _actor_is_current(consumer):
        return True
    await _revoke_connection(websocket)
    return False


async def _actor_is_current(consumer: _RevalidatedConsumer) -> bool:
    """Return whether the connection's scope actor is valid **now**.

    Window expiry, session reload and actor write-back live here. It never sends, closes
    or cancels.

    Callers hold the connection's actor lease, so the provenance test, the window
    comparison, the reload, and the cache write below are atomic against every
    sibling checkpoint on the same socket AND against a package-owned actor
    transition on the same connection - ``utils/sessions.py::actor_transition``
    holds that same lease for the whole teardown. Every arm below therefore runs
    on a connection whose actor identity cannot change underneath it, which is
    what licenses the one arm that authorizes without reading anything: the
    positive-window cache hit is an authorization decision, so it must not be
    reachable outside the lease that every other arm holds.
    """
    scope = consumer.scope
    actor = scope.get("user")
    # The anonymous carve-out, keyed on PROVENANCE rather than on the current
    # actor: a connection that has never carried an authenticated actor has no
    # session actor to revalidate, so only an authenticated connection pays the
    # cost. An authenticated -> anonymous change is the opposite of a free pass:
    # it is the package's own ``logout`` having replaced the scope actor, which
    # is a connection-scoped revocation event, so it is refused here and the
    # caller closes the socket.
    if not is_authenticated_actor(actor):
        return not connection_was_authenticated(scope)
    note_authenticated_actor(scope)

    # Plain attribute access, deliberately: ``GraphQLWebSocketConsumer.__init__``
    # always assigns ``revalidation_window`` BEFORE ``super().__init__``, and the
    # class is function-local to the factory, so no third party can construct one
    # without it. A ``getattr`` default here would be unreachable defensiveness on
    # the one line that decides whether a session read happens - and if a future
    # refactor did drop the attribute, the default would silently switch the
    # deployment to "revalidate at every checkpoint" (a performance cliff that
    # lives in an expression, where statement coverage cannot see it) instead of
    # failing loudly.
    window = consumer.revalidation_window
    # The key is package-private and written below only as a monotonic float; a
    # missing stamp (never revalidated) or anything that is not exactly a float
    # authorizes nothing and falls through to the session re-read. With the
    # default window of ``0.0`` the stamp is neither read here nor written below.
    if (
        window > 0.0
        and type(stamped := scope.get(_REVALIDATED_AT_SCOPE_KEY)) is float
        and _monotonic() - stamped < window
    ):
        return True

    try:
        refreshed = await _refreshed_actor(scope)
    except Exception:
        # Fail closed: a store or auth failure denies the checkpoint - and so
        # terminates the connection - and is never a fall back to the cached actor
        # (spec-046-transport_security-0_0_14.md #"database error must fail closed").
        # ``Exception``, not ``BaseException`` - an ``asyncio.CancelledError``
        # from task teardown must propagate rather than be converted into a
        # denial.
        logger.exception(
            "GraphQLWebSocketConsumer: the WebSocket session revalidation failed; the "
            "connection is revoked and closed (fail-closed) rather than continuing on "
            "the connection's cached actor.",
        )
        refreshed = None

    if not is_authenticated_actor(refreshed):
        # The stale actor stays on the scope. Downgrading it to ``AnonymousUser``
        # would let anything still holding this scope read an anonymous session
        # instead of a revoked one (spec-046 Decision 11); the connection is
        # about to be closed either way.
        return False

    # The write-back (spec-046 Decision 11): ``channels.auth``'s own ``login`` /
    # ``logout`` replace ``scope["user"]`` the same way, and the Channels request
    # adapter reads that key - so every surface reached through
    # ``request_from_info`` observes the fresh actor with no new plumbing.
    scope["user"] = refreshed
    if window > 0.0:
        scope[_REVALIDATED_AT_SCOPE_KEY] = _monotonic()
    return True


async def _revoke_connection(websocket: _GatedSocket) -> None:
    """Publish the revocation decision, then drive the connection's close.

    Publishing revocation is idempotent and precedes the first await. A later
    checkpoint skips session revalidation once the decision is set. It can await
    an in-flight close or start the single permitted retry after an ordinary
    failure.
    """
    revocation = websocket.ws_consumer._revocation
    revocation.decide()
    await revocation.close(websocket)


async def _stop_aware_results(
    source: AsyncGenerator[object, None],
    consumer: _RevocationOwner,
) -> AsyncGenerator[object, None]:
    """Yield ``source``'s results until the connection is revoked, then end.

    Upstream's result loops iterate whatever ``schema.subscribe`` / ``schema.stream``
    handed back, so ending this generator ends them normally (spec-046 Decision 16). The
    revocation state is read before each pull, so the suppressed frame's own value is the
    last one the resolver is ever asked for. The read needs no lease: a stale ``False``
    costs one more value, which the outbound checkpoint then refuses.

    ``finally`` closes the inner source, which neither upstream handler does: each closes
    only the source it was handed, which is this generator. The subscription's own
    ``finally`` therefore runs at the revocation and not whenever the interpreter's
    asyncgen finalizer reaches it.
    """
    try:
        while not consumer._revocation.revoked:
            try:
                result = await anext(source)
            except StopAsyncIteration:
                return
            yield result
    finally:
        await source.aclose()


class _StopAwareSchema:
    """One connection's schema, with subscription results made stoppable.

    Installed on the two handler subclasses' own ``self.schema`` by
    ``_install_stop_aware_schema``, never on the consumer's, so the substitution
    reaches exactly the two upstream call sites that build an operation's result
    source and nothing else. spec-046 Decision 16 has why the substitution is
    transparent to upstream and invisible to execution itself.

    BOTH result-source names are defined, because which one a handler reads depends
    on its protocol. Nothing else is defined or forwarded (see the module docstring):
    ``__slots__`` holds the two fields, so any other read - an upstream name this
    wrapper does not cover, or a misspelled internal one - is an ``AttributeError``
    rather than a delegation to the real schema.

    The wrapper awaits the real schema method before returning the result generator.
    Both methods forward the supplied arguments.
    """

    __slots__: tuple[str, ...] = ("_consumer", "_schema")

    def __init__(self, schema: BaseSchema, consumer: _RevocationOwner) -> None:
        self._schema: BaseSchema = schema
        self._consumer: _RevocationOwner = consumer

    async def subscribe(self, *args: object, **kwargs: object) -> AsyncGenerator[object, None]:
        """Return the real schema's subscription results, wrapped so they can stop.

        The seam the legacy ``graphql-ws`` handler reads. Forwarded verbatim, so
        a parameter an uncapped Strawberry adds passes through.
        """
        return _stop_aware_results(
            await call_forwarded(self._schema.subscribe, args, kwargs),
            self._consumer,
        )

    async def stream(self, *args: object, **kwargs: object) -> AsyncGenerator[object, None]:
        """Return the real schema's streamed results, wrapped so they can stop.

        The seam ``graphql-transport-ws`` reads, for EVERY operation type rather
        than subscriptions alone. Forwarded verbatim, as ``subscribe`` is.
        """
        return _stop_aware_results(
            await call_forwarded(self._schema.stream, args, kwargs),
            self._consumer,
        )


def _install_stop_aware_schema(handler: _HandlerShape) -> None:
    """Give one protocol handler the connection's stop-aware schema.

    Called by both handler subclasses after ``super().__init__`` has stored
    upstream's ``schema=`` keyword, so the wrapper wraps whatever the view handed
    over. ``handler.view`` IS the consumer under the Channels integration, which
    is where the revocation state lives.
    """
    handler.schema = _StopAwareSchema(handler.schema, handler.view)


async def _contain_message_loop_failure(
    handler: _HandlerShape,
    loop: Callable[[], Awaitable[None]],
    protocol: str,
) -> None:
    """Run a handler's message ``loop``; refuse the connection if it escapes, saying whose fault.

    Upstream's ``handle_message`` dispatches client-supplied values straight into indexing
    and mapping lookups; transport-ws's catches a ``KeyError`` alone and legacy's nothing.
    A frame that is not the object the dispatcher assumes (a JSON scalar or array, an
    unhashable operation id, a non-mapping payload, a missing legacy field) therefore
    raises out of the loop. The handler cancels its operations on the way out, but the
    socket would stay OPEN with nothing reading it until the client leaves or a server
    timeout ends it.

    On either protocol an exception in ``_CLIENT_FRAME_SHAPE_ESCAPES`` closes ``4400`` /
    ``"Failed to parse message"``. Any other ``Exception`` closes ``1011`` /
    ``"Internal error"``, because a server failure reported as a parse failure would blame the
    client's frame. The traceback is logged with the protocol name.

    A pathologically nested frame lands here as a ``RecursionError``: the WebSocket never
    enters ``views.py::_RequestBodyBoundaryMixin.parse_json``, which answers it on HTTP. It
    is safe to respond to, because it has already unwound the deep parse frames.

    Two upstream exceptions do NOT reach here: transport-ws closes ``4400`` on a
    ``NonTextMessageReceived`` / ``NonJsonMessageReceived``, while legacy closes ``1002`` on
    the former and never raises the latter (``ignore_parsing_errors=True`` drops a
    malformed-JSON frame outright).

    A close that raises an ordinary ``Exception`` is logged and swallowed: the connection is
    already ending, and unlike a revocation no security state depends on this close.
    Cancellation and the other process-level exceptions propagate, from the loop and from
    the close, so a shutdown still unwinds.
    """
    try:
        await loop()
    except Exception as exc:
        if isinstance(exc, _CLIENT_FRAME_SHAPE_ESCAPES):
            code = _INVALID_MESSAGE_CLOSE_CODE
            reason = _INVALID_FRAME_CLOSE_REASON
            logger.exception(
                "GraphQLWebSocketConsumer: a client-supplied frame escaped the %s message loop "
                "with a raw exception; the connection is refused with the protocol's own "
                "invalid-message close (fail-closed) rather than left open with a message loop "
                "that can never run again.",
                protocol,
            )
        else:
            code = _INTERNAL_ERROR_CLOSE_CODE
            reason = _INTERNAL_ERROR_CLOSE_REASON
            logger.exception(
                "GraphQLWebSocketConsumer: a server-side failure escaped the %s message loop; "
                "the connection is refused with the transport's internal-error close, which "
                "tells the client nothing about the failure. This is a package or consumer bug "
                "rather than a malformed frame, and the traceback recorded here is the only "
                "place it is reported.",
                protocol,
            )
        try:
            await handler.websocket.close(code=code, reason=reason)
        except Exception:
            # ``Exception`` for the same reason the loop's guard does: an ordinary
            # failure is contained, while a process-level exception (cancellation
            # included) bypasses by inheritance and unwinds the teardown.
            logger.exception(
                "GraphQLWebSocketConsumer: the %s message loop was contained, but the refusal "
                "close could not be committed to the transport; the connection is ending "
                "without a close frame rather than staying open with a message loop that can "
                "never run again.",
                protocol,
            )


async def _refreshed_actor(scope: Mapping[str, object]) -> object:
    """Reload the connection's session and resolve its actor, or ``AnonymousUser``.

    ``channels.auth.get_user`` is reused verbatim rather than reimplemented: it
    owns the ``AUTHENTICATION_BACKENDS`` allow-list check, the
    ``backend.get_user()`` load (where ``ModelBackend.user_can_authenticate``
    rejects a disabled user), and the constant-time ``get_session_auth_hash``
    comparison, and it answers ``AnonymousUser()`` for every invalid shape - one
    call therefore covers the revoked, flushed, disabled, and password-rotated
    cases together.

    It is already decorated ``@database_sync_to_async``, so this crosses
    **exactly one** sync boundary and must not be wrapped again
    (a ``sync_to_async`` wrap would add a second one and
    discard ``database_sync_to_async``'s ``close_old_connections``). The store is
    constructed outside that boundary, which is IO-free - a session store defers
    ``load()`` to first item access, and that access happens inside ``get_user``.

    The synthetic one-key mapping is deliberate: ``get_user`` reads
    ``scope["session"]`` and nothing else, and handing it the connection's own
    session object would let its hash-mismatch ``session.flush()`` land on the
    live store the Channels session middleware re-reads at send time. The
    connection's scope contributes only ``session_key``, an attribute read.
    """
    from channels.auth import get_user  # noqa: PLC0415 - channels is optional

    # ``AuthMiddlewareStack``'s ``SessionMiddleware`` stores the engine's lazy
    # ``SessionStore`` under ``"session"`` (channels-stubs: ``_ChannelScope.session``).
    store = session_store_class()(
        optional_instance(read_attr(scope["session"], "session_key"), str),
    )
    # basedpyright: channels-stubs types ``get_user``'s argument as a full ``_ChannelScope``
    # holding a lazy session, so it rejects a ``SessionBase`` where it types ``_LazySession``;
    # ``get_user`` reads only ``scope["session"]`` (see above).
    return await get_user({"session": store})  # pyright: ignore[reportArgumentType]


def _declares_hooks(base: object, hooks: tuple[str, ...]) -> bool:
    """Return whether a class or its generic origin provides each named callable hook.

    Upstream's handler attributes are subscripted generic aliases
    (``BaseGraphQLTransportWSHandler[Context, RootValue]``); a class statement derives
    from one through ``__mro_entries__``, so the proof reads the alias's origin class.
    """
    origin: object = get_origin(base) or base
    return is_class(origin) and all(callable(getattr(origin, hook, None)) for hook in hooks)


def _is_consumer_base(base: object) -> TypeIs[type[RevalidatingGraphQLWSConsumer]]:
    """Whether ``base`` can be the consumer's base (its teardown, mount and decode exist).

    What the factory's subclass adds - the revalidation window, the revocation state
    and the three gated classes - is declared by that subclass itself, so the base
    only has to bring the hooks it extends.
    """
    return _declares_hooks(base, ("disconnect", "as_asgi", "decode_json"))


def _is_transport_ws_handler_base(base: object) -> TypeIs[type[_TransportWSHandlerShape]]:
    """Whether ``base`` can be the ``graphql-transport-ws`` handler base (its hooks exist)."""
    return _declares_hooks(base, ("handle", "handle_subscribe"))


def _is_graphql_ws_handler_base(base: object) -> TypeIs[type[_GraphQLWSHandlerShape]]:
    """Whether ``base`` can be the legacy ``graphql-ws`` handler base (its hooks exist)."""
    return _declares_hooks(base, ("handle", "handle_start"))


def _is_websocket_adapter_base(base: object) -> TypeIs[type[WebSocketAdapterShape]]:
    """Whether ``base`` can be the WebSocket adapter base (its send and close exist)."""
    return _declares_hooks(base, ("send_json", "close"))


def build_revalidating_consumer_class(
    base_consumer_cls: type[GraphQLWSConsumer],
) -> type[RevalidatingGraphQLWSConsumer]:
    """Return a ``base_consumer_cls`` subclass that revalidates at both checkpoints.

    The router imports Channels and Strawberry before building the package consumer.
    The router owns the optional-dependency diagnostics. This factory checks the
    required callable hooks and derives the classes without importing or caching
    their bases.

    All three bases are read off ``base_consumer_cls`` - the two handler classes
    from ``graphql_transport_ws_handler_class`` / ``graphql_ws_handler_class``,
    and the adapter from ``websocket_adapter_class``, the attribute upstream's
    ``AsyncBaseHTTPView.run`` instantiates by name. The two handler attributes
    are *subscripted generic aliases* (``BaseGraphQLTransportWSHandler[Context,
    RootValue]``), not plain classes; deriving from them works through
    ``__mro_entries__`` and is the correct shape here - it imports none of the
    three modules and tracks an upstream re-point automatically.
    """
    # Each base is read off ``base_consumer_cls`` at run time (see above) and proven to
    # carry the hooks its subclass overrides before anything derives from it. The
    # attributes are read by name: upstream declares the two handlers as instance
    # variables typed over the view's own ``Context`` / ``RootValue`` type variables,
    # which a read through the class leaves unbound, and the adapter as a factory.
    consumer_base: object = base_consumer_cls
    # Read with a ``None`` default, like ``_declares_hooks`` reads its hooks: an absent
    # attribute is the same non-conforming base as a present-but-bogus one, and must reach
    # the typed refusal below instead of escaping as a bare ``AttributeError``.
    transport_ws_handler_base = read_attr(
        base_consumer_cls,
        "graphql_transport_ws_handler_class",
        None,
    )
    graphql_ws_handler_base = read_attr(base_consumer_cls, "graphql_ws_handler_class", None)
    websocket_adapter_base = read_attr(base_consumer_cls, "websocket_adapter_class", None)
    if not (
        _is_consumer_base(consumer_base)
        and _is_transport_ws_handler_base(transport_ws_handler_base)
        and _is_graphql_ws_handler_base(graphql_ws_handler_base)
        and _is_websocket_adapter_base(websocket_adapter_base)
    ):
        raise ConfigurationError(
            f"{introspection.describe(base_consumer_cls)} is not a Strawberry Channels GraphQLWSConsumer: "
            "its graphql_transport_ws_handler_class, graphql_ws_handler_class and "
            "websocket_adapter_class must be the classes whose hooks the revalidating "
            "consumer overrides.",
        )

    class _RevalidatingTransportWSHandler(transport_ws_handler_base):
        """``graphql-transport-ws``: revalidated admission, stoppable results."""

        def __init__(self, *args: object, **kwargs: object) -> None:
            super().__init__(*args, **kwargs)
            _install_stop_aware_schema(self)

        # ``message`` is upstream's ``SubscribeMessage`` TypedDict; annotated as
        # the client-supplied mapping it is at run time, so the factory keeps
        # importing nothing from upstream's deep protocol-types modules.
        @override
        async def handle_subscribe(self, message: Mapping[str, object]) -> None:
            if not await revalidate_operation_actor(self):
                return
            await super().handle_subscribe(message)

        @override
        async def handle(self) -> None:
            """Contain a message-loop escape, closing under the code that fits its cause.

            The dispatch loop above this method is upstream's, and a frame the
            dispatcher cannot shape (a non-object message, an unhashable id, a
            hostile payload) raises straight out of it. Contained here rather
            than in ``handle_message`` because the one exception class that
            cannot be shaped per-message - the ``RecursionError`` a nested
            document raises inside ``iter_json`` - unwinds the loop from the
            ``async for`` itself, where no per-message wrapper runs.
            """
            await _contain_message_loop_failure(self, super().handle, "graphql-transport-ws")

    class _RevalidatingGraphQLWSHandler(graphql_ws_handler_base):
        """Legacy ``graphql-ws``: revalidated admission, stoppable results."""

        def __init__(self, *args: object, **kwargs: object) -> None:
            super().__init__(*args, **kwargs)
            _install_stop_aware_schema(self)

        # ``message`` is upstream's ``StartMessage`` TypedDict; see above.
        @override
        async def handle_start(self, message: Mapping[str, object]) -> None:
            if not await revalidate_operation_actor(self):
                return
            await super().handle_start(message)

        @override
        async def handle(self) -> None:
            """Run the legacy handler's identical loop containment.

            Upstream's legacy loop is THINNER than transport-ws's, not sturdier:
            its dispatcher catches nothing. The legacy protocol therefore needs
            the guard at least as much, and gets the identical one, including the
            client-shape / server-side close split - see the transport-ws
            override above for the full rationale.
            """
            await _contain_message_loop_failure(self, super().handle, "legacy graphql-ws")

    class _RevocationGatedWebSocketAdapter(websocket_adapter_base):
        """The outbound checkpoint, on the seam both protocols share.

        One class-level ``send_json`` override, installed on the generated
        consumer by the factory - the same mechanism as the two handler classes
        above, and never a rebound instance attribute, so there is no per-socket
        patching step that a future refactor could forget to perform.
        """

        # ``message`` is a protocol frame mapping on either protocol, annotated
        # the way the handler hooks above annotate theirs.
        @override
        async def send_json(self, message: Mapping[str, object]) -> None:
            """Revalidate an information-bearing frame; send no frame once revoked.

            An information-bearing frame goes to the outbound checkpoint, which validates the
            connection's actor under its lease. Every other frame is upstream's own to write
            until this connection's revocation has been DECIDED. After that this method
            writes nothing, the ``complete`` upstream sends when a revoked operation's result
            loop ends included: it would otherwise follow the ``4403``.

            The cut-off is the decision and not the committed close, because a close may
            never commit. Closes do not pass through this method and are not gated.

            **Delegated control frames use the same lease as protected sends**, so the revoked
            read and the send are one critical section and no other task can publish a
            revocation between them. A ping or keep-alive can therefore wait behind one
            session read or protected send (spec-046 Decision 16).
            """
            if message.get("type") not in _INFORMATION_BEARING_FRAME_TYPES:
                async with actor_lease(self.ws_consumer.scope):
                    if self.ws_consumer._revocation.revoked:
                        return
                    await super().send_json(message)
                return
            await send_revalidated_operation_frame(self, message, super().send_json)

    class GraphQLWebSocketConsumer(consumer_base):
        """The package's WebSocket GraphQL consumer: upstream plus revalidation.

        Three ``super()``-delegating hooks revalidate the actor: one per protocol for
        operation admission, and one on the shared adapter seam for outbound
        information-bearing frames. Strawberry owns negotiation, dispatch and operation
        execution; the package adds message-loop containment, the stop-aware result sources,
        the close settle on disconnect, the over-long-integer refusal in ``decode_json`` and
        the answer to upstream's Origin hook.

        ``revalidation_window`` is an ``as_asgi()`` initkwarg, so one cached consumer class
        serves routers with different windows. The revocation state is per INSTANCE, because
        one consumer instance is exactly one connection. The lock that guards it is on the
        ASGI scope (``utils/sessions.py::actor_lease``), where the auth layer's ``logout``
        can take it too.

        **Maximum connection lifetime** (spec-046 Decision 12). The package imposes none:
        there is no correct default, and a framework-imposed disconnect would be a visible
        behavior change for every subscription consumer. The enforcement seam is
        ``DjangoGraphQLProtocolRouter(..., websocket_consumer_class=...)``: an injected class
        can set upstream's ``connection_init_wait_timeout`` and ``keep_alive`` constructor
        knobs and can close the socket on its own schedule. A hard lifetime bound belongs to
        the ASGI server or the reverse proxy, which own the connection.

        What revalidation does and does not buy: **a revoked actor cannot admit another
        operation or emit another information-bearing operation frame**.
        Detection is event-boundary-driven, not an asynchronous promise to interrupt an idle
        resolver at the instant of the revocation - so the security-relevant bound is the
        revalidation window plus the wait for the connection's next protected checkpoint.
        Socket lifetime, idle timeout, and connection count stay transport-resource policy
        the layers above own.
        """

        graphql_transport_ws_handler_class: type[_TransportWSHandlerShape] = (
            _RevalidatingTransportWSHandler
        )
        graphql_ws_handler_class: type[_GraphQLWSHandlerShape] = _RevalidatingGraphQLWSHandler
        websocket_adapter_class: type[WebSocketAdapterShape] = _RevocationGatedWebSocketAdapter

        def __init__(
            self,
            *args: object,
            revalidation_window: float = _DEFAULT_REVALIDATION_WINDOW,
            **kwargs: object,
        ) -> None:
            # ``revalidation_window`` is the package's own initkwarg, so it is not
            # forwarded. The checkpoints read both of these off the view / adapter's
            # consumer.
            self.revalidation_window: float = revalidation_window
            self._revocation: _ConnectionRevocation = _ConnectionRevocation()
            super().__init__(*args, **kwargs)

        @override
        def decode_json(self, data: str | bytes) -> object:
            """Decode a frame through upstream, refusing an over-long integer literal as non-JSON.

            The Channels adapter's ``iter_json`` decodes every text frame through this
            method (a binary or empty one is refused before the decode) and answers only
            a ``json.JSONDecodeError`` (``NonJsonMessageReceived``: ``4400`` /
            "WebSocket message must be valid JSON" on ``graphql-transport-ws``, the
            frame dropped on legacy ``graphql-ws``). An integer literal past CPython's
            integer string conversion limit raises a plain ``ValueError`` instead, which
            would unwind the message loop into the internal-error close as though the
            server had failed; ``_json_decode.py::decode_json`` re-raises any exact
            ``ValueError`` as the ``JSONDecodeError`` upstream answers, the same seam
            ``views.py::_RequestBodyBoundaryMixin.decode_json`` overrides on HTTP.
            """
            return decode_json(super().decode_json, data)

        @override
        def is_websocket_origin_allowed(self, request: GraphQLWSConsumer, origin: str) -> bool:
            """Admit the handshake: its ``Origin`` was decided before this consumer existed.

            A supported Strawberry release without the hook never asks. One with it asks
            only for a handshake whose ``Origin`` is not the same origin as its raw
            ``Host`` header, and every handshake reaching the package consumer has
            passed Channels' ``AllowedHostsOriginValidator``, the one Origin check of
            the router's composition (spec-046 Decision 19), so nothing is left to
            decide. Answering here rather than through upstream's ``allowed_origins``
            keeps a host Django's ``get_host()`` admits - a trailing dot,
            ``X-Forwarded-Host``, a server-supplied name - from being refused by a
            second, raw-header comparison.
            """
            return True

        @override
        async def disconnect(self, code: int) -> None:
            """Let upstream tear the connection down, then settle its close attempt.

            After ``super()``, deliberately: upstream's own ``disconnect`` awaits
            the connection's message-loop task, which is what cancels and awaits
            every registered operation, and this connection's close attempt is a
            task it owns and must not outlive. Settling it here is what makes the
            attempt survivable in the first place - a client may cancel the
            operation that started it (``complete`` / ``stop``) at any point,
            including while the transport has the close back-pressured, and the
            close must still be finished and recorded by somebody.

            ``finally`` and not a second statement: upstream's teardown is the part
            that can be cancelled (an ASGI server shutting the application down) or
            raise, and settlement is the connection's last chance to end a task it
            owns. Sequencing it after an unguarded ``await`` would skip it in exactly
            the cases that produce an orphan.
            """
            try:
                await super().disconnect(code)
            finally:
                await self._revocation.settle()

    return GraphQLWebSocketConsumer


# ---------------------------------------------------------------------------
# The WebSocket Host boundary (spec-046 Decision 19). Independent of everything
# above: it runs once per handshake, before authentication and before any
# consumer exists, and knows nothing about GraphQL, sessions or revalidation.
# ---------------------------------------------------------------------------

#: The handshake headers Django's Host decision reads: ``HttpRequest._get_raw_host``
#: consults ``X-Forwarded-Host`` (under ``USE_X_FORWARDED_HOST``) and ``Host``. Matched
#: on the case-folded header name, never on the ``META`` key Django derives from it: an
#: adapter that maps ``x_forwarded_host`` to that key too (Django 6.0.0's has no
#: underscore skip) never receives the underscore spelling.
_HOST_HEADER_NAMES = frozenset({"host", "x-forwarded-host"})

#: The logger Django's HTTP handler reports a ``DisallowedHost`` on
#: (``django/core/handlers/exception.py::response_for_exception`` names it
#: ``"django.security."`` plus the exception's class name). Reusing it, rather than
#: this package's logger, means a deployment that already routes or silences that
#: logger for HTTP gets the same treatment for a refused handshake.
_DISALLOWED_HOST_LOGGER = logging.getLogger("django.security.DisallowedHost")


def _host_validation_request(scope: WebSocketScope) -> ASGIRequest:
    """Django's own ASGI request over the handshake's Host inputs, and nothing else.

    ``ASGIRequest`` is the request Django's ASGI handler builds for every HTTP request, so
    ``get_host()`` reads the same header mapping as on HTTP (spec-046 Decision 19).

    The adapter gets a fresh scope, never the handshake's. Its constructor parses
    client-controlled fields eagerly (``Content-Type``, a non-UTF-8 ``query_string``), and
    only ``DisallowedHost`` may become a denial. ``method`` and ``path`` are there because
    the constructor reads them.

    ``X-Forwarded-Port`` and the ``SECURE_PROXY_SSL_HEADER`` header stay out. They move only
    a hostless handshake's reconstructed port, and carrying them would let a client-supplied
    port admit a handshake the server's own address fails (a ``scope["server"]`` port of
    ``None``).
    """
    return ASGIRequest(
        {
            "method": "GET",
            "path": "/",
            "headers": [
                (name, value)
                for name, value in scope.get("headers", ())
                if name.decode("latin1").lower() in _HOST_HEADER_NAMES
            ],
            "server": scope.get("server"),
        },
        BytesIO(),
    )


class DjangoWebSocketHostValidator:
    """An ASGI middleware denying the handshakes Django's own boundary refuses.

    ``routers.py`` composes it as the OUTERMOST WebSocket wrapper (spec-046 Decision 19), so
    a denial lands before the session middleware runs, before ``scope["user"]`` is resolved,
    and before any consumer, an injected one included, is constructed. The Host policy is
    Django's ``ALLOWED_HOSTS``; there is no package setting.

    It is private, which here means **unsupported to import or subclass**: neither
    ``routers.py::__all__`` nor the package root names it. The name still has no leading
    underscore, because the router's error text names it
    (``routers.py::_UNUSABLE_WEBSOCKET_CONSUMER_HINT`` / ``_FACTORY_CONTRACT_HINT``) and a
    consumer must be able to grep for the spelling they read there. The missing underscore is
    not a promise of stability.
    """

    def __init__(self, application: ASGI3Application) -> None:
        """Wrap ``application`` so a handshake is host-checked before it reaches it."""
        self.application: ASGI3Application = application

    async def __call__(
        self,
        scope: WebSocketScope,
        receive: ASGIReceiveCallable,
        send: ASGISendCallable,
    ) -> None:
        """Validate the handshake's ``Host`` through Django, then delegate or deny."""
        try:
            _ = _host_validation_request(scope).get_host()
        except DisallowedHost as exc:
            # Recorded the way Django records the same refusal on HTTP: the
            # exception's own message at ``ERROR`` with the exception attached, on
            # ``django.security.DisallowedHost``. Server-side only; the wire below
            # is unchanged.
            _DISALLOWED_HOST_LOGGER.exception(str(exc))  # noqa: TRY401 - Django's HTTP message
            # The ONLY exception normalized into a denial, and the denial is
            # Channels' own consumer rather than a package-authored close, so a
            # refused ``Host`` is byte-identical on the wire to a refused
            # ``Origin`` - the wire cannot tell which of the two checks fired.
            # Import Channels' denier only when the refusal runs. The router can
            # import this module before its optional-dependency checks.
            from channels.security.websocket import WebsocketDenier  # noqa: PLC0415 - channels is optional

            # basedpyright: channels-stubs types every channels application's scope as its private
            # ``_ChannelScope``, which asgiref's ``WebSocketScope`` does not satisfy.
            await WebsocketDenier()(scope, receive, send)  # pyright: ignore[reportArgumentType]
            return
        # Every other exception propagates deliberately: a projection bug that
        # denied every handshake would be indistinguishable from correct
        # ``ALLOWED_HOSTS`` enforcement
        # (spec-046-transport_security-0_0_14.md #"must not swallow its own bugs").
        await self.application(scope, receive, send)

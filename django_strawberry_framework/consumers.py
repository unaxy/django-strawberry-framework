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
client that wants to keep working opens a new socket. The close's task, on the consumer, is
the record of the refusal and of the close.

**A revoked operation ends itself.** Its own refused frame ends it: ``graphql-transport-ws``
leaves its result loop at ``send_message``, legacy ``graphql-ws`` closes the operation's source
at ``send_data_message``. ``asyncio.Task.cancel()`` from outside cannot do this: it is
delivered at an await that yields to the loop, and an operation whose next value is always
ready has none. An operation admitted before the revocation whose task has not run yet never
starts (``run_operation`` / ``handle_async_results``), so its mutation does not either.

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
import logging
import math
from io import BytesIO
from time import monotonic as _monotonic
from typing import TYPE_CHECKING, get_origin

from django.core.exceptions import DisallowedHost
from django.core.handlers.asgi import ASGIRequest
from typing_extensions import override

from . import logger
from ._json_decode import decode_json
from .exceptions import ConfigurationError
from .utils import introspection
from .utils._narrowing import is_class, optional_instance, read_attr
from .utils.sessions import (
    actor_lease,
    connection_actor_state,
    is_authenticated_actor,
    session_store_class,
)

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
    from typing_extensions import TypeIs

    class _RevalidatedConsumer(Protocol):
        """The consumer as the revalidation decision reads it.

        ``scope`` is the connection's ASGI scope, a plain ``dict`` that Channels'
        middleware and the package both write to, hence the open value type.
        """

        revocation_close: asyncio.Task[None] | None
        revocation_closes_left: int

        @property
        def scope(self) -> MutableMapping[str, object]: ...

        @property
        def revalidation_window(self) -> float: ...

    class _GatedSocket(Protocol):
        """The WebSocket adapter as the checkpoints read it: its close and its consumer."""

        @property
        def ws_consumer(self) -> _RevalidatedConsumer: ...

        async def close(self, *, code: int, reason: str) -> None:
            """Close the socket with the WebSocket close ``code`` and ``reason``."""

    # The three upstream classes ``build_revalidating_consumer_class`` derives from, as the
    # subclasses it builds use them. The factory reads each off the base consumer at run
    # time and proves the hooks it overrides are there (``_declares_hooks``) before
    # deriving from it; these shapes are what that proof lets the checker assume.
    class _HandlerShape:
        """An upstream protocol handler: its consumer, its socket and its loop."""

        view: _RevalidatedConsumer
        websocket: _GatedSocket
        connection_acknowledged: bool

        async def handle(self) -> None:
            """Upstream's message loop."""

    class _TransportWSHandlerShape(_HandlerShape):
        """The ``graphql-transport-ws`` handler's admission, operation and send hooks."""

        async def handle_subscribe(self, _message: Mapping[str, object], /) -> None:
            """Upstream's ``subscribe`` frame handler (upstream passes the frame positionally)."""

        async def run_operation(self, _operation: object, /) -> None:
            """Run one admitted operation, as its own task."""

        async def send_message(self, _message: Mapping[str, object], /) -> None:
            """Send one protocol frame."""

    class _GraphQLWSHandlerShape(_HandlerShape):
        """The legacy ``graphql-ws`` handler's admission, operation and send hooks."""

        subscriptions: MutableMapping[str, AsyncGenerator[object, None]]

        async def handle_start(self, _message: Mapping[str, object], /) -> None:
            """Upstream's ``start`` frame handler (upstream passes the frame positionally)."""

        async def handle_async_results(self, *_args: object) -> None:
            """Run one admitted operation, as its own task."""

        async def send_data_message(self, _result: object, _operation_id: str, /) -> None:
            """Send one result of an operation."""

    class WebSocketAdapterShape:
        """The WebSocket adapter a package consumer installs: its consumer, its sends, its close."""

        ws_consumer: _RevalidatedConsumer

        def __init__(self, *args: object, **kwargs: object) -> None:
            """Upstream's adapter initializer, forwarded verbatim."""

        async def send_json(self, _message: Mapping[str, object], /) -> None:
            """Write one protocol frame (upstream passes the frame positionally)."""

        async def close(self, **_code_and_reason: object) -> None:
            """Close the socket with the WebSocket close ``code`` and ``reason``."""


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
#: the connection is abandoned: no further attempt, and the outbound gate stays
#: fail-closed for every information-bearing frame, which is the property that
#: does not depend on the close reaching the wire.
_MAX_REVOCATION_CLOSE_ATTEMPTS = 2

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


def resolved_revalidation_window(value: object) -> float:
    """Validate ``websocket_revalidation_window`` and return it as a ``float``.

    Accepts a finite built-in ``int`` or ``float`` at or above ``0.0`` and raises
    ``ConfigurationError`` for anything else, when the router is constructed (spec-046
    Decision 11 has the domain and why it has no upper bound).

    The type test is exact because a subclass can override ``__float__``, and its exception
    would escape in place of the ``ConfigurationError``; ``bool`` is refused by the same
    test. The conversion runs before the range test because an ``int`` such as ``10**10000``
    has no ``float`` image; its ``OverflowError`` is chained.
    """
    cause = None
    if type(value) is int or type(value) is float:
        try:
            window = float(value)
        except OverflowError as exc:
            cause = exc
        else:
            if 0.0 <= window < math.inf:
                return window
    raise ConfigurationError(
        "websocket_revalidation_window must be a finite number of seconds >= 0.0 that "
        "converts to a float (0.0 revalidates the session actor at every operation "
        "admission and before every information-bearing operation frame); got "
        f"{introspection.describe(value)}.",
    ) from cause


if TYPE_CHECKING:

    class RevalidatingGraphQLWSConsumer(GraphQLWSConsumer):
        """The class ``build_revalidating_consumer_class`` returns, as checkers see it.

        The runtime class is function-local to the factory, so this declaration
        names what it adds to upstream's consumer: the ``revalidation_window``
        initkwarg and the per-connection revocation state.
        """

        revalidation_window: float
        revocation_close: asyncio.Task[None] | None
        revocation_closes_left: int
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


async def _authorized_or_revoked(websocket: _GatedSocket) -> bool:
    """Return whether the connection may proceed **now**, closing it when it may not.

    The ONE decision both checkpoints await, with the one response to a refusal. The caller
    holds the connection's actor lease, so no other checkpoint reads or stores the close
    between the lines below.

    ``revocation_close`` IS the refusal: ``None`` permits, any task refuses for good, without
    a session read. It is stored before anything is awaited. A close in flight is waited for,
    never doubled; one that raised leaves the next checkpoint the retry that is left; one that
    was cancelled is final, because ASGI cannot say whether it was sent. The task belongs to
    the connection: ``asyncio.wait`` leaves it running when a client stops the operation that
    found the refusal.
    """
    consumer = websocket.ws_consumer
    close = consumer.revocation_close
    if close is None and await _actor_is_current(consumer):
        return True
    if close is None or (
        close.done() and not close.cancelled() and consumer.revocation_closes_left
    ):
        close = consumer.revocation_close = asyncio.create_task(_close_revoked(websocket))
    if not close.done():
        _ = await asyncio.wait({close})
    return False


async def _close_revoked(websocket: _GatedSocket) -> None:
    """Spend one attempt on the ``4403`` close; an attempt that raises leaves the rest.

    The failure is logged and not raised: the attempt may have no waiter left to retrieve it.
    """
    consumer = websocket.ws_consumer
    consumer.revocation_closes_left -= 1
    try:
        await websocket.close(code=_REVOCATION_CLOSE_CODE, reason=_REVOCATION_CLOSE_REASON)
    except Exception:
        logger.exception(
            "GraphQLWebSocketConsumer: the revoked connection's close could not be "
            "committed to the transport (attempt %s of %s). Information-bearing frames "
            "stay refused on this connection either way; the next security checkpoint "
            "retries the close while the attempt bound allows it.",
            _MAX_REVOCATION_CLOSE_ATTEMPTS - consumer.revocation_closes_left,
            _MAX_REVOCATION_CLOSE_ATTEMPTS,
        )
    else:
        consumer.revocation_closes_left = 0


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
    state = connection_actor_state(scope)
    # The anonymous carve-out, keyed on PROVENANCE rather than on the current
    # actor: a connection that has never carried an authenticated actor has no
    # session actor to revalidate, so only an authenticated connection pays the
    # cost. An authenticated -> anonymous change is the opposite of a free pass:
    # it is the package's own ``logout`` having replaced the scope actor, which
    # is a connection-scoped revocation event, so it is refused here and the
    # caller closes the socket.
    if not is_authenticated_actor(scope.get("user")):
        return not state.authenticated_provenance
    state.authenticated_provenance = True

    # A successful read authorizes strictly less than ``revalidation_window`` seconds. With
    # the default ``0.0`` this is never true, so every checkpoint reads.
    if _monotonic() < state.fresh_until:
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
    state.fresh_until = _monotonic() + consumer.revalidation_window
    return True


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
    return _declares_hooks(
        base,
        (
            "handle",
            "handle_subscribe",
            "run_operation",
            "send_message",
        ),
    )


def _is_graphql_ws_handler_base(base: object) -> TypeIs[type[_GraphQLWSHandlerShape]]:
    """Whether ``base`` can be the legacy ``graphql-ws`` handler base (its hooks exist)."""
    return _declares_hooks(
        base,
        (
            "handle",
            "handle_start",
            "handle_async_results",
            "send_data_message",
        ),
    )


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
    transport_ws_handler_base = read_attr(base_consumer_cls, "graphql_transport_ws_handler_class")
    graphql_ws_handler_base = read_attr(base_consumer_cls, "graphql_ws_handler_class")
    websocket_adapter_base = read_attr(base_consumer_cls, "websocket_adapter_class")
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
        """``graphql-transport-ws``: revalidated admission, operations a revocation ends."""

        # ``message`` is upstream's ``SubscribeMessage`` TypedDict; annotated as
        # the client-supplied mapping it is at run time, so the factory keeps
        # importing nothing from upstream's deep protocol-types modules.
        @override
        async def handle_subscribe(self, message: Mapping[str, object]) -> None:
            if await revalidate_operation_actor(self):
                await super().handle_subscribe(message)

        @override
        async def run_operation(self, operation: object) -> None:
            """Run the operation unless the connection was revoked since its admission."""
            if self.view.revocation_close is None:
                await super().run_operation(operation)

        @override
        async def send_message(self, message: Mapping[str, object]) -> None:
            """Send the frame, then end an operation whose result a revocation refused.

            Only an operation's own task sends ``next``, so the raise unwinds that task
            alone, through upstream's ``aclosing`` around the result source.
            """
            await super().send_message(message)
            if message["type"] == "next" and self.view.revocation_close is not None:
                raise asyncio.CancelledError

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
        """Legacy ``graphql-ws``: revalidated admission, operations a revocation ends."""

        # ``message`` is upstream's ``StartMessage`` TypedDict; see above.
        @override
        async def handle_start(self, message: Mapping[str, object]) -> None:
            if await revalidate_operation_actor(self):
                await super().handle_start(message)

        @override
        async def handle_async_results(self, *args: object) -> None:
            """Run the operation unless the connection was revoked since its admission."""
            if self.view.revocation_close is None:
                await super().handle_async_results(*args)

        @override
        async def send_data_message(self, execution_result: object, operation_id: str) -> None:
            """Send the result, then close the source of an operation a revocation refused.

            Upstream's loop then ends as it does for an exhausted source. A client's
            ``stop`` may already have taken the source, and closes it itself.
            """
            await super().send_data_message(execution_result, operation_id)
            if self.view.revocation_close is not None:
                source = self.subscriptions.pop(operation_id, None)
                if source is not None:
                    await source.aclose()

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

            The lease spans the decision and the send, for every frame. ``send`` is
            asynchronous: released any earlier, a same-connection ``logout`` or a sibling
            checkpoint could decide the revocation between the authorization and the write. A
            ping or keep-alive can therefore wait behind one session read (spec-046
            Decision 16).

            A frame that carries no information is upstream's own to write until the revocation
            has been decided; the ``complete`` upstream sends when a revoked legacy operation's
            loop ends is not written, or it would follow the ``4403``. The cut-off is the
            decision and not the committed close, because a close may never commit. Closes do
            not pass through this method and are not gated.

            This method suppresses and revokes; the handler's own send override ends the
            operation. The subscription-limit ``error`` frame comes from the message loop and
            has no operation to end.
            """
            consumer = self.ws_consumer
            async with actor_lease(consumer.scope):
                if message["type"] in _INFORMATION_BEARING_FRAME_TYPES:
                    allowed = await _authorized_or_revoked(self)
                else:
                    allowed = consumer.revocation_close is None
                if allowed:
                    await super().send_json(message)

    class GraphQLWebSocketConsumer(consumer_base):
        """The package's WebSocket GraphQL consumer: upstream plus revalidation.

        Three ``super()``-delegating hooks revalidate the actor: one per protocol for
        operation admission, and one on the shared adapter seam for outbound
        information-bearing frames. Strawberry owns negotiation, dispatch and operation
        execution; the package adds message-loop containment, the end of a revoked operation,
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
            self.revocation_close: asyncio.Task[None] | None = None
            self.revocation_closes_left: int = _MAX_REVOCATION_CLOSE_ATTEMPTS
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
            """Let upstream tear the connection down, then leave no close in flight behind.

            The close is the connection's task and must not outlive it, so ``finally``: upstream's
            teardown can raise or be cancelled. A disconnect starts no close, since nothing is
            left to refuse. A cancellation delivered to the wait ends the close too, because
            nobody comes after to finish it.
            """
            try:
                await super().disconnect(code)
            finally:
                close = self.revocation_close
                if close is not None and not close.done():
                    try:
                        _ = await asyncio.wait({close})
                    except asyncio.CancelledError:
                        _ = close.cancel()
                        _ = await asyncio.wait({close})
                        raise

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

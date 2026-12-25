"""The WebSocket Host boundary, the GraphQL consumer, and its two revalidation checkpoints.

This is the package's WebSocket-transport module, and it owns two independent
things: the handshake-time **Host** boundary
(``DjangoWebSocketHostValidator``, spec-046 Decision 19) and the package's
**consumer** with its two actor-revalidation checkpoints (Decisions 11 and 16).
The consumer is described first; the Host boundary's own section is at the end of
this docstring.

``build_revalidating_consumer_class(GraphQLWSConsumer)`` returns
``GraphQLWebSocketConsumer`` - a thin ``strawberry.channels.GraphQLWSConsumer``
subclass that revalidates the session actor at **two** security checkpoints and
writes the refreshed actor back onto ``scope["user"]`` (spec-046 Decision 11):

1. **operation admission** - the two protocol handlers' per-operation entry
   points (``handle_subscribe`` for ``graphql-transport-ws``, ``handle_start``
   for legacy ``graphql-ws``), which decide whether a NEW operation may start;
2. **the outbound information-bearing frame** - the protocol-neutral
   ``websocket_adapter_class`` seam, which decides whether an ALREADY-ADMITTED
   operation may still put ``next`` / ``data`` / an operation-scoped ``error``
   on the wire.

The second checkpoint is what makes the contract true for a **running**
subscription. Admission alone can never see one again: both protocols park an
admitted operation in their own ``async for result in result_source`` loop
(upstream's ``run_operation`` / ``handle_async_results``) and keep sending from
there without returning through the admission method, so an operation admitted
one second before a revocation would keep emitting results for as long as it lived.

**The seam, and why it is the right one.** ``AsyncBaseHTTPView.run`` instantiates
``self.websocket_adapter_class(self, request, websocket_response)`` **by name**
off the class attribute, and every frame both protocols emit funnels through that
instance's ``send_json`` (``Operation.send_next`` -> ``handler.send_message`` on
graphql-transport-ws, ``send_data_message`` -> ``handler.send_message`` on legacy
graphql-ws, and both protocols' operation-scoped errors on the same path). It is a
designed class-level extension seam, so the factory derives ONE private adapter
from the base consumer's own attribute and installs it on the generated consumer
exactly as it already installs the two handler classes - never a per-instance
patch, and never an import of upstream's adapter module.

**What is gated, and what is deliberately not.** ``next``, ``data``, and
operation-scoped ``error`` frames. Runtime resolver errors normally ride inside
``next`` / ``data``, but pre-execution and other operation errors travel as
``error`` frames and can still disclose schema, validation, extension, or
consumer-authored information, so gating them avoids an unnecessary disclosure
distinction. ``complete``, ``connection_ack``, ``ping`` / ``pong``, the legacy
keep-alive ``ka``, and every other connection-control frame use upstream's own
payload and protocol semantics: they carry no operation information, and one of
them (``complete``) is what upstream emits once an operation's results run out. Their
writes still pass through the adapter's revocation latch and shared actor lease,
so a control frame cannot overtake a concurrent revocation decision.

Delegation is not unconditional, though, and the condition is the connection's
own state rather than the frame's type: **once the revocation is DECIDED the
adapter's ``send_json`` writes no further frame**, delegated frames included.
Ending a revoked operation's result loop normally means upstream proceeds to its
own ``complete``, which would otherwise be delegated straight through and land
AFTER this module's ``4403`` - a control frame on a socket the package says it
terminated. Closes are not gated by revocation: a close the connection's message
handling issues afterwards still passes the adapter's ``close``, and what the
client observes then depends on the server. The adapter's ``send_json`` carries
the whole ruling, including why
the cut-off is the decision rather than the committed close. The information-bearing
path performs the actor validation; the delegated control path only uses the same
lease to serialize its state check with the asynchronous write.

**Revocation is connection-scoped.** The first failed validation - at either
checkpoint - atomically marks the connection revoked, suppresses the pending
frame, closes the whole socket with upstream's own ``4403`` / ``"Forbidden"``,
ends the revoked operation's own result loop through the stop-aware result source
described below, and lets upstream's existing disconnect / shutdown path cancel
and await every remaining registered operation.
No protocol-specific operation error is sent first, at EITHER checkpoint: the
actor is connection-scoped so the close IS the rejection, an error-then-close
sequence would only add protocol asymmetry and another race, and - decisively -
an admission-time error frame is itself one of the gated frame types, so it would
be validated against the same already-revoked actor, suppressed, and replaced by
this close anyway. Exempting that one frame from the gate to let it through would
be precisely the disclosure distinction the gated set exists to avoid.
``scope["user"]`` is never downgraded to anonymous - a revoked session must not
quietly become an anonymous one. Which events revoke depends on the session engine;
``revalidate_operation_actor`` states the signed-cookie limit.

**How a revoked operation stops: the stop-aware result source.**
``_StopAwareSchema`` wraps the ONE object both protocol handlers reach an
operation's results through - their own ``self.schema`` - and is installed
per connection by the two handler subclasses the factory below already generates,
so a single mechanism serves both protocols. Its ``subscribe`` and ``stream`` both
delegate to the real schema and return ``_stop_aware_results``, a generator that
consults the connection's revocation state before pulling each value and simply
RETURNS once the connection is revoked. Upstream's ``async for result in
result_source`` loop therefore ends NORMALLY, at its own next iteration, and the
wrapper closes the inner source in its own ``finally`` - so the subscription
generator's ``finally`` runs deterministically, at the revocation, rather than
whenever the interpreter's asyncgen finalizer gets to it.

Termination is the mechanism, and cancellation is deliberately not: a revoked
operation must be stopped even when every subsequent value is already available.
``asyncio.Task.cancel()`` only requests cancellation, and the request is consumed
when the task is next rescheduled - which needs an await that actually yields to
the loop. Once the close is done the suppressed-frame path has none: an uncontended
``asyncio.Lock.acquire()`` does not suspend, the revoked short-circuit takes no session
read, a completed close returns immediately, and an immediate-yield generator supplies
the next value without suspending either. A cancel request issued from there is never
delivered, so the operation keeps producing values the gate keeps suppressing. Nothing
is disclosed - the frames stay suppressed - but nothing else on the loop runs, so on
either protocol the socket's teardown cannot begin until the values run out. Repeating
the request adds no suspension point. An ``await asyncio.sleep(0)`` after it does, and
stops the values, but the cancellation then lands in the ``async for`` BODY:
transport-ws closes its source on the way out (``aclosing``), while legacy leaves it
suspended until the interpreter's asyncgen finalizer gets to it.

**Two names, because the seam is one attribute read and the two protocols read
different ones.** The legacy ``graphql-ws`` handler reads ``schema.subscribe``,
while the ``graphql-transport-ws`` handler reads ``schema.stream`` for EVERY
operation. Both names are wrapped, so both protocols get the same seam; the name a
given handler does not read is simply never called by it.

``stream`` is WIDER than ``subscribe``: it also runs queries and mutations, so the
wrapper covers those operations too.

**The substitution is transparent by the only measure that matters.** ONLY the
handler's own ``self.schema`` is replaced, and only ever with the connection's
wrapper - ``AsyncBaseHTTPView.run`` reads the CONSUMER's ``self.schema``, passes
it to the handler as an ordinary keyword, and never sees the wrapper at all. Across
the supported range the two handler modules read exactly two attributes off the
schema they were handed - ``subscribe`` and ``stream``, the two the wrapper
defines - and perform no ``isinstance`` or ``type`` test on it. The wrapper is
invisible to execution itself: the real schema builds the execution context, so
``info.schema`` and every extension see the real object.

The wrapper defines nothing else and forwards nothing, so a THIRD name would be a
new seam it does not cover, and reading it off the wrapper raises
``AttributeError`` rather than reaching the real schema: a protocol whose results
moved to an uncovered name fails instead of running unstoppable. The
read set is re-derived from the INSTALLED handler modules by
``tests/test_routers.py::test_the_stop_aware_schema_covers_every_upstream_schema_read``
rather than trusted, so the next upstream rename is a failing test before it is a
failing connection.

**The close is a state machine, not a flag** (``_ConnectionRevocation``). Three
facts have to stay separable - that revocation was DECIDED, that a close is IN
FLIGHT, and that a close COMPLETED - because one boolean standing for all three
records a close that raised, or one that was abandoned, as a close that was
committed, and then no later checkpoint ever tries again. Information-bearing
frames stay fail-closed either way, but the promised ``4403`` would silently
never reach the client, leaving it holding a socket this module has stopped
writing to and will never explain. The states and the transitions between them are on
``_ConnectionRevocation``; the two properties worth naming here are that the
DECIDED transition is published before any await (so every checkpoint refuses on
it read-free) and that the close attempt is a task the CONNECTION owns, so
cancelling whichever operation first observed the revocation - which both
protocols let a client do, with ``complete`` / ``stop`` - cannot abandon the
close. Ownership binds at both ends: the connection's ``disconnect`` settles that
task from a ``finally``, and settlement is its TERMINAL owner, so a cancelled or
failing teardown can neither skip it nor leave it running past the connection.

**A same-connection ``logout`` is a revocation event, and the socket ends.** The
package's own ``auth/mutations.py::logout_mutation`` mutation runs on the connection it is
sent over, and it both flushes the durable session and replaces ``scope["user"]``
with ``AnonymousUser``. That is an actor transition, not a downgrade to an
anonymous socket, so the connection's next protected checkpoint - which is
normally the ``logout`` payload's own ``next`` frame, since legacy ``graphql-ws`` runs
no mutation - refuses and the socket closes with the same ``4403`` / ``"Forbidden"``.
The pinned consequences, stated because a client observes them: the ``logout``
mutation's own reply is suppressed like every other post-revocation frame (the teardown
has already completed durably, so the close is the answer, and exempting that one frame
would be exactly the disclosure distinction the gated set exists to avoid), and every
operation admitted before the logout is cancelled and awaited by upstream's own
disconnect path rather than left emitting against an anonymous scope. A client that
wants to keep working after logging out opens a new socket, which is also the only way
it can present a different session.

Two properties make that true (see ``utils/sessions.py``'s connection-actor-lease
section for both, and for the order the two locks involved observe).
**Provenance**: the anonymous carve-out below is keyed on whether the connection
has EVER carried an authenticated actor, not on whether it carries one now, so an
authenticated -> anonymous change cannot buy the read-free path a genuinely
anonymous socket gets - which is also what makes the refusal after a logout cost
no session read at all. **The shared actor lease**: a transition and a
checkpoint's whole critical section are mutually exclusive, so a stale read cannot
be overtaken by a logout, a logout cannot complete underneath a protected send
that was authorized before it, and no checkpoint can authorize anything while a
transition owns the connection.

**One lease, held through the send, shared with the auth layer.** The connection's
actor lease (``utils/sessions.py::actor_lease``) spans the validation / cache
decision, the revoked-state transition, AND the actual information-bearing send.
Releasing it after validation would let one sibling task pass validation, another
detect revocation and begin closing, and the first then emit its already
authorized payload - and, because an ASGI send is asynchronous, it would equally
let a same-connection ``logout`` run to completion inside the window between
"authorized" and "written". The lease is deliberately NOT private to this module
for exactly that second reason: a lock the auth layer cannot acquire gives no
ordering against the one revocation the package itself performs.

The cost is stated rather than hidden: this is a per-connection serialization
point on the outbound hot path, so when a validation needs a session-store read
every concurrent operation waiting to emit on that socket waits for that read,
and a same-connection ``logout`` waits behind an in-flight protected frame (as
that frame's successor waits behind the ``logout``). That head-of-line behavior is
accepted because it is the mechanism that makes "no payload escapes after
revocation is observed" true. The lease serializes one connection only; that
connection's control sends (which read no session) wait on it too.

**The lock's scope is not the whole blocking story**, which matters when sizing a
deployment. ``channels.auth.get_user`` is thread-sensitive, so every connection's
actor read in a process runs on ONE shared executor thread: the revalidated-frame
ceiling is per PROCESS rather than per connection, and a session store that stalls
one connection's read stalls every other connection's protected frames behind it.
A positive ``websocket_revalidation_window`` is the lever that removes reads: a
connection then makes at most one per window instead of one per checkpoint, and only
that one meets the shared thread. A faster session backend is not, because the actor
read is the shared cost. Opening the database connection is part of that cost:
``get_user`` closes an expired connection on both sides of its body, so under Django's
default ``CONN_MAX_AGE`` of ``0`` every read opens one. A positive ``CONN_MAX_AGE``
keeps the connection, which makes each read cheaper and leaves every revalidation in
place. It needs ``CONN_HEALTH_CHECKS``: without it, the first read after the database
drops the connection fails, and the checkpoint closes a valid socket. The bound on a
stalled read is the session database's own connect / statement timeouts, and this module
deliberately imposes none of its own: abandoning a half-read executor thread would queue
the next frame behind that same thread, making a stalled store worse rather than
bounded. Spec-046 Decision 16 carries the measured budget.

**The window's meaning, expanded consistently.** ``websocket_revalidation_window``
is the maximum age of a successful actor validation that may authorize a new
operation **or** an information-bearing outbound operation frame. ``0.0`` (the
default) therefore revalidates at every operation admission and every ``next`` /
``data`` / operation-scoped ``error`` frame; a positive value permits reuse only
while the last successful validation is younger than it. There is no artificial
minimum interval, no second setting, and no background task, so an idle
authenticated socket performs ZERO database reads.

**What that costs, stated as a consequence rather than left emergent.** Detection
is event-boundary-driven. A revoked subscription that produces no further events
may stay physically open indefinitely, holding its socket, its subscription task,
its session object, and a stale actor reference - because nothing polls. That is
accepted: while idle it has no authorization capability at all, and its next
operation or information-bearing frame must pass the gate, fail validation, and
close the connection. Idle timeout, maximum socket lifetime, and aggregate
connection limits are transport-resource policy owned by the ASGI server, the
reverse proxy, or a deliberately injected consumer (Decision 12).

The class is built by ``routers.py::_build_router_class_uncached`` inside the same
soft-``channels`` guard and the same ``_router_class`` cache the router itself
lives in, so its lifetime is exactly the router class's; this module caches
nothing. It is deliberately **not** exported, and unreachable by import rather
than merely private by convention: the class statement is FUNCTION-LOCAL to
``build_revalidating_consumer_class``, so ``from
django_strawberry_framework.consumers import GraphQLWebSocketConsumer`` raises
``ImportError`` and there is no module attribute for a consumer to bind (the same
is true of the three private classes beside it). The supported choices are the
package default or an injected consumer, passed as
``DjangoGraphQLProtocolRouter(..., websocket_consumer_class=...)``.

**A frame the protocol cannot dispatch ends the connection, not just its message loop.**
Both handlers' message loops are upstream's own: transport-ws's ``handle_message``
closes ``4400`` on a ``KeyError`` (a frame missing a field it reads) and catches nothing
else, and legacy ``graphql-ws``'s catches nothing. A frame that is not the object the
dispatcher assumes - a JSON scalar or array, an unhashable operation id, a non-mapping
payload, and on legacy a missing field - raises a raw ``TypeError``/``KeyError`` out of
the loop and ends the message-loop task. The handler cancels its operations on the way
out, but the socket then stays OPEN with nothing reading it until the client leaves or a
server timeout ends it. Both generated handler subclasses therefore override ``handle``
(not ``handle_message``: the ``RecursionError`` a pathologically nested document raises
inside ``iter_json`` unwinds the loop itself, where no per-message wrapper can run) to
contain every ``Exception`` escape. The guard is a general exception boundary, not a
list of confirmed shapes: whatever it catches is refused and the connection ends,
fail-closed. The close it spends is ``_contain_message_loop_failure``'s. Cancellation
and the other process-level exceptions propagate untouched. The HTTP views'
``RecursionError`` translation does not reach this path - it lives in
``views.py::_RequestBodyBoundaryMixin.parse_json``, and the WebSocket decodes through
``view.decode_json`` inside the message loop - which is why the containment is here.
That ``decode_json`` is the package consumer's own override: an integer literal past the
interpreter's digit limit raises a plain ``ValueError`` from ``json.loads``, which would
otherwise reach the containment as a server-side failure, so the override re-raises it
as the ``json.JSONDecodeError`` upstream's ``iter_json`` answers (``_json_decode.py``).

Importing this module is ``channels``-free, which is what lets ``routers.py`` import
it above its own guard: the module level reaches only for the standard library,
``typing_extensions``, Django's own ``ASGIRequest`` / ``DisallowedHost`` (a HARD
dependency, and the whole point of the Host boundary below), this package's logger,
the decode helper in ``_json_decode.py`` (standard library only),
``exceptions.ConfigurationError``, the helpers in ``utils/introspection.py``,
``utils/_narrowing.py`` and ``utils/typing.py``, and the connection-actor helpers from
``utils/sessions.py``. The session utilities can be imported independently of Channels
and the opt-in auth package. The transport imports the session-store resolver from shared
session utilities. The revalidation coroutine imports Channels' actor reader on demand.
The Host validator imports Channels' denier in its denial arm. The factory reads the two
protocol handler bases and the WebSocket adapter from its base consumer class.
``views.py`` does not import this module, so the package's Django GraphQL view stays
adoptable without the soft dependency.

The session-store resolver the revalidation reaches - like the connection actor
lease it shares with the auth layer - is
``utils/sessions.py``'s and deliberately NOT
``auth/sessions.py``'s re-export of it: ``auth`` is structurally opt-in
(spec-040 Decision 3) and its ``__init__`` eagerly imports ``.mutations`` /
``.queries``, so importing that submodule would register the whole GraphQL auth
subsystem on the event loop the first time an authenticated socket ran an
operation - for a resolver that only reads ``SESSION_ENGINE``. Nothing on this module's
revalidation path imports ``django_strawberry_framework.auth``, and a test asserts exactly
that.

**The Host boundary** (spec-046 Decision 19). ``DjangoWebSocketHostValidator`` is
the outermost WebSocket wrapper ``routers.py`` composes, and it exists because
``channels.security.websocket.OriginValidator.__call__`` reads the ``Origin``
header and NOTHING else - ``AllowedHostsOriginValidator`` is only a factory for
``OriginValidator(settings.ALLOWED_HOSTS)``, so its name was never evidence that a
``Host`` was checked. Django never sees the handshake at all, so unlike HTTP there
was no other owner for the question: a handshake carrying an allowed ``Origin`` and
a hostile ``Host`` connected.

It is a boundary that **calls Django** rather than a second implementation of one.
``_host_validation_request`` builds Django's own ``ASGIRequest`` over the
handshake's ``Host`` / ``X-Forwarded-Host`` headers and server address, and the
validator calls the public ``HttpRequest.get_host()``; syntax checking, port
removal, IPv4 / IPv6 handling, trailing-dot behavior, ``ALLOWED_HOSTS`` matching,
wildcards and the ``DEBUG``-with-empty-``ALLOWED_HOSTS`` localhost defaults all
stay exclusively Django's. The package parses and matches no hostnames, adds no
setting, and leaves Channels' validator untouched - WebSocket simply follows the
same Django configuration HTTP already follows.

Host and Origin stay **two separate checks**, in that order: Host answers which
server authority the client addressed, Origin answers which browser origin
initiated the socket, and passing one never substitutes for passing the other.
Only Django's ``DisallowedHost`` becomes a denial, and the denial is Channels' own
``WebsocketDenier`` so a refused ``Host`` is byte-identical on the wire to a
refused ``Origin``. The refusal is logged where Django logs the same refusal on
HTTP, on ``django.security.DisallowedHost`` at ``ERROR``, so the deployment's
existing handling of that logger covers the handshake too; the record stays
server-side. Every other exception propagates: a projection bug that
silently denied every handshake would be indistinguishable from correct
``ALLOWED_HOSTS`` enforcement, which is the worst available failure mode for a
check whose entire value is that it rejects.

Later supported Strawberry releases run an Origin check of their own in the consumer,
inside the handshake and after both wrappers
(``AsyncBaseHTTPView._check_websocket_origin``: a missing ``Origin``, one matching the
raw ``Host`` header, or a handshake carrying ``Sec-Fetch-Site: same-origin`` is
admitted, anything else is put to the ``is_websocket_origin_allowed`` hook). The package
consumer answers that hook ``True``: Channels has admitted the ``Origin`` and Django the
``Host`` by then, and a raw-header comparison would refuse a host ``get_host()`` admits
(a trailing dot, ``X-Forwarded-Host``, a server-supplied name). An injected consumer
keeps upstream's hook, so it may refuse a cross-origin handshake the router admitted and
can never admit one the router refused.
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

    Shaped after ``views.py::_resolved_max_request_body_bytes``: the same typed
    ``ConfigurationError``, the same EXACT-type admission, and the same
    ``got {type} {value!r}`` tail. Only the built-in ``int`` and ``float``
    themselves are admitted - never a subclass, and therefore never ``bool``
    (``isinstance(True, int)`` is ``True``, so an ``isinstance`` gate needed a
    second clause to say so; an exact-type gate says it once). The exactness is
    what makes the arithmetic below trustworthy: a subclass may override
    ``__float__`` to raise or to return an unrelated number, so an admitted
    subclass would evaluate consumer code INSIDE this boundary and escape it with
    a raw exception in place of the promised ``ConfigurationError``.

    A non-finite value (``nan`` / ``inf``) is rejected too, and the reason
    is unusability rather than a ceiling: ``nan`` loses every comparison, so a
    window spelled that way would silently never expire and never say why, and
    ``inf`` is the saturation sentinel a failed computation produces rather than
    a number of seconds any deployment chose. Both are far better as a loud
    construction-time failure. The router calls this, so an unusable window is a
    construction error and never a per-operation one.

    What is deliberately NOT rejected, so that rationale is not read as more than
    it is: a finite but astronomical window. ``10**300`` and ``1e308`` are
    accepted, and a window that large is operationally "never revalidate again". The package
    imposes no upper bound, for the same reason ``GraphQLWebSocketConsumer`` imposes no
    maximum connection lifetime (Decision 12): there is no correct default, any constant would
    be invented here rather than derived from anything, and a positive window is a deliberate
    consumer trade-off - one session read per authenticated checkpoint against a named
    revocation delay - that the deployment can compute and this function has no standing to
    second-guess. The guard is about values the package cannot
    *use*, not about values it disapproves of.

    The ``float`` conversion is a GUARDED step of its own, and it happens BEFORE
    any numeric predicate runs. A sufficiently large ``int`` (``10**10000``) is a
    perfectly ordinary Python object that no ``isinstance`` check rejects, yet it
    has no ``float`` image: ``math.isfinite`` and ``float()`` both raise
    ``OverflowError`` on it. Reading the domain first would therefore have let a
    hostile or fat-fingered configuration escape the typed boundary with a raw
    ``OverflowError`` instead of the promised ``ConfigurationError``. Converting first also means the sign and
    finiteness checks below run on a real ``float``, which is the value the
    consumer will actually compare against.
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

    Five states, and every transition between them:

    * ``PERMITTED`` - nothing has failed validation. The ONLY state in which a
      checkpoint may authorize an operation or a frame. ``decide()`` moves it to
      ``DECIDED``.
    * ``DECIDED`` - revocation is published and no close attempt is in flight, and
      one is still permitted. Reached from ``PERMITTED`` by ``decide()``, and from
      ``CLOSING`` when an attempt RAISED with the attempt bound not yet spent.
      ``close()`` moves it to ``CLOSING``.
    * ``CLOSING`` - a connection-owned attempt is in flight. Every checkpoint that
      arrives here awaits THAT attempt rather than starting its own. The attempt
      itself moves it to ``CLOSED``, ``DECIDED`` or ``ABANDONED``; one cancelled before
      its body starts cannot, so ``settle()`` or the next ``close()`` moves it to
      ``ABANDONED``.
    * ``CLOSED`` - terminal. An attempt's own ``await`` on the adapter's ``close``
      returned, so a ``4403`` was committed to the transport.
    * ``ABANDONED`` - terminal. No close ever completed and none ever will: either
      the attempt bound (``_MAX_REVOCATION_CLOSE_ATTEMPTS``) is spent, or the
      connection's final teardown cancelled the attempt in flight.

    ``decide()`` is synchronous and runs before any await, which is what lets every
    checkpoint refuse on ``revoked`` **read-free** - the refusal costs no session
    read at all, at either checkpoint, however many frames a client pipelines
    behind the close.

    The connection-owned attempt records its outcome. It records success after the
    adapter's close returns. An ordinary failure returns the state to ``DECIDED``
    only while another attempt remains available. Otherwise the state becomes
    ``ABANDONED``.

    A cancelled checkpoint can leave the wait while the shielded attempt continues.
    A later checkpoint can wait for that attempt. The connection permits one
    in-flight attempt at a time and retries only after an ordinary failure.

    ``settle()`` runs once from the connection's ``disconnect`` and owns the
    attempt through final teardown,
    so a cancellation delivered there (an ASGI server shutting the application
    down, or an application-close timeout) cannot be answered by leaving the task
    running: an attempt that outlived its connection would hold the adapter, the
    consumer, the scope and a stale actor, possibly suspended on a ``send`` after
    the ASGI application had already returned. So the terminal owner cancels the
    attempt, awaits it to completion, and re-raises the cancellation it was given.
    The socket is being disconnected at that point, so no later attempt could reach a
    client: a cancelled attempt ends ``ABANDONED`` rather than resting in ``CLOSING``,
    and ``ABANDONED`` permits no further attempt.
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

        Runs as the connection's own task, and records the outcome AFTER its own
        await returns. The close goes through the adapter (upstream's own
        ``ChannelsWebSocketAdapter.close`` -> ``consumer.close``) rather than
        around it, the path every close in upstream's protocol handlers takes.

        A cancellation is a separate arm from ``Exception``, and it is terminal: only
        the connection's final teardown cancels this task, so the socket is already
        going away and no later attempt can reach a client. The state moves to
        ``ABANDONED`` before the ``CancelledError`` is re-raised, which is what keeps
        a cancelled attempt from resting in ``CLOSING`` - a state that claims an
        attempt is in flight. Recorded by the task itself rather than by its awaiter
        because the task is the only party that knows whether the cancellation
        arrived before or after its own ``await`` returned. A task cancelled before this
        body starts records nothing; ``settle`` or the next ``close`` does.

        ``Exception`` and not ``BaseException`` for the other arm: the realistic raise
        set is a disconnected transport, a server state assertion and an ``OSError``,
        all of which are failures this connection can still answer for. The failure
        itself is recorded and NOT re-raised out of the task: an awaiting
        checkpoint's job is to know the attempt finished, not to inherit its
        exception, and an attempt whose awaiter was cancelled must not leave an
        unretrieved one behind either.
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

    Returns ``True`` to let upstream run the operation. Returns ``False`` after
    revoking the connection - which closes the socket - so the caller's only job
    is to skip its ``super()`` delegation. Nothing is sent on the way out: the
    close IS the rejection, and it is byte-identical to the outbound checkpoint's.
    That symmetry is forced rather than chosen - an admission-time operation
    ``error`` frame would be gated by the outbound checkpoint, validated against
    the same already-revoked actor, and suppressed - which is why this function has
    no operation id, no per-protocol payload shape, and no error message left to
    format (see the module docstring).

    Why here and not elsewhere (spec-046 Decision 11's rejected alternatives):
    ``get_context`` runs once per connection, before either protocol's message
    loop, so it is not a per-operation seam; the consumer's ``receive()`` sees
    every frame including keep-alives and can only close the socket rather than
    decide about one operation.

    ``handler`` is duck-typed on purpose - all this needs is upstream's
    ``connection_acknowledged`` flag (both handlers set it in ``__init__`` and
    flip it in ``handle_connection_init``), ``view`` (which IS the consumer, so
    the ASGI scope is ``handler.view.scope``), and ``websocket`` (the adapter
    instance, which is where the close lives).

    The read is alias-explicit **by delegation** (spec-046 Edge cases): the
    session load and the user load both resolve their alias through Django's own
    ``router.db_for_read`` - the deployment's explicit routing decision, never a
    hardcoded ``"default"`` - which is the same authority
    ``utils/permissions.py::resolve_auth_aliases`` reads. It takes no *session* lock:
    ``auth/sessions.py::scope_session_lock`` serializes ``login`` / ``logout`` on the
    connection's own session object, and this loads a private store. The load is not
    always a pure read: once the password hash no longer matches, ``get_user`` deletes
    the stored session record. What it does take is the connection's shared actor lease,
    which serves both purposes at once - it makes the validate-transition-send sequence
    atomic against sibling operations on the same socket, AND, because
    ``utils/sessions.py::actor_transition`` holds the same lease, against the one
    revocation the package performs itself. A read that suspends inside the lease cannot
    be overtaken by a same-connection ``logout``, because that ``logout`` is waiting for
    it.

    With ``SESSION_ENGINE`` set to Django's signed-cookie engine there is no
    server-side record, so a logout made elsewhere is not observable here and the
    socket stays open - which is also why ``auth/sessions.py::logout_supported``
    refuses a same-socket logout on that combination. A disabled or deleted user
    and a rotated password remain observable there, because they are read off the
    user row, and so does a cookie older than ``SESSION_COOKIE_AGE``, which the
    engine itself refuses.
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

    The ENTIRE critical section lives here rather than in the adapter, which is
    what lets the derived adapter stay a thin delegation (the shape the two handler
    subclasses already have) and what puts the lock discipline in one place: the
    connection's actor lease spans the validation / cache decision, the
    revoked-state transition, and ``send`` itself. See the module docstring for why
    holding it through the send - and the per-connection head-of-line blocking that
    buys - is the point rather than an oversight. ``send`` is the LAST thing inside
    the lease deliberately: it is asynchronous, so any window left open after the
    authorization and before the bytes are committed is a window a
    same-connection ``logout`` can complete inside, and a generation compared
    after ``send`` returns would be checked against a frame that has already gone
    out.

    ``send`` is the adapter's own ``super().send_json`` bound method, so the
    delegation is upstream's serialize-and-write path, unchanged.

    This function suppresses and revokes; it does NOT unwind the operation, and beyond
    the wait for the close adds no suspension point of its own. The revoked operation
    ends itself, deterministically, at its result loop's next iteration - see the module
    docstring's stop-aware-result-source section for why termination rather than
    cancellation is the mechanism, and why an operation whose next value is already
    available could never be stopped by a cancellation request issued from here. The one
    path that arrives with no operation of the package's to end at all is the protocols'
    subscription-limit ``error`` frame, which both handlers emit from the connection's
    own message-loop task; the close alone is the whole rejection there, and it needs no
    carve-out because nothing is cancelled. Upstream's own ``shutdown()`` /
    ``cleanup()`` still cancels and awaits every sibling operation on disconnect.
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

    This is the package-owned half of the operation-stop protocol. Upstream's
    two result loops (``run_operation`` / ``handle_async_results``) iterate whatever
    ``schema.subscribe`` / ``schema.stream`` handed back, so ending THIS generator
    ends that loop - normally, at its own next iteration, with no cancellation involved
    and no further value produced. The revocation state is read before each pull rather
    than after it, which is what makes the number of values a revoked subscription still
    produces bounded and deterministic: the suppressed frame's own value is the last one
    the resolver is ever asked for.

    The state read needs no lease. It is a latch, and reading a stale ``False``
    costs exactly one more value - which the outbound checkpoint then refuses
    under the lease, like any other frame. Taking the lease here would instead
    serialize the connection's result production behind its own sends.

    ``finally`` closes the inner source, so the subscription's own ``finally`` runs at
    the revocation and before teardown rather than whenever the interpreter's asyncgen
    finalizer reaches it. Both upstream handlers close only the source they were
    handed, which is this generator: legacy's ``cleanup_operation`` closes whatever is
    registered, and transport-ws wraps its loop in ``aclosing``. Closing this generator
    is what closes the real one underneath, an already-finished generator's
    ``aclose`` being a no-op. ``source`` is an async generator on every seam that
    reaches here, because ``BaseSchema.subscribe`` and ``BaseSchema.stream`` are
    declared to return one.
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
    source and nothing else. See the module docstring for the transparency
    argument, and for why the wrapper is invisible to execution itself.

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

    The wire boundary for what a frame can BE: a client-supplied frame is
    untrusted input, and this is where its shape failures end. Upstream's
    ``handle_message`` dispatches client-supplied values straight into indexing
    and mapping lookups; transport-ws's catches a ``KeyError`` alone and legacy's
    nothing, so a frame that is not the object the protocol's dispatcher assumes
    (a JSON scalar or array instead of an object, an unhashable operation id, a
    non-mapping payload, a missing legacy field) raises a raw ``TypeError`` /
    ``KeyError`` out of the loop and ends the message-loop task. The handler cancels its
    operations on the way out, but the socket then stays OPEN with nothing reading it
    until the client leaves or a server timeout ends it.

    An exception in ``_CLIENT_FRAME_SHAPE_ESCAPES`` receives ``4400`` /
    ``"Failed to parse message"`` on either protocol. Other ordinary exceptions
    receive ``1011`` / ``"Internal error"``. The close reason is fixed and the
    traceback is logged with the protocol name. A server failure reported as a
    parse failure would blame the client's frame.

    Two upstream exceptions do NOT reach here because neither handler lets
    them escape: transport-ws closes ``4400`` on a ``NonTextMessageReceived`` /
    ``NonJsonMessageReceived``, while legacy closes ``1002`` on the former and
    never raises the latter (``ignore_parsing_errors=True`` drops a
    malformed-JSON frame outright).

    These close codes report message-loop failures. Actor revocation has its own
    close path. Cancellation and the other process-level exceptions
    never arrive at all - the arm is ``except Exception``, so
    ``CancelledError``, ``KeyboardInterrupt``, ``SystemExit``, and
    ``GeneratorExit`` all bypass BY INHERITANCE rather than by a hard-coded name
    list that a future ``BaseException`` subclass would fall through, and a
    shutdown delivered mid-guard still unwinds (containing a ``CancelledError`` would
    spend a ``1011`` close on it and hide it from the task awaiting the loop).

    The close goes through the handler's ``websocket`` adapter, the same object
    upstream's ``handle_invalid_message`` closes with, so the refusal is on the
    same wire path as every other protocol refusal. A close that raises an
    ordinary ``Exception`` is logged and swallowed: the connection is already
    ending (the loop is gone), and a refusal that cannot be written has no
    second refusal to retry with - unlike a revocation, no security state
    depends on this close being observed. A close that raises a process-level
    exception propagates, for the same reason the guard itself catches only
    ``Exception``: a teardown unwinding through this frame must still unwind.

    Why this is not the HTTP views' job: ``views.py::_RequestBodyBoundaryMixin.parse_json``
    translates the ``RecursionError`` that upstream's ``except
    json.JSONDecodeError`` misses on the HTTP tier.
    The WebSocket never enters ``parse_json`` - upstream's Channels adapter
    iterates ``view.decode_json`` directly - so a pathologically nested frame
    overflows the interpreter's stack INSIDE the ``async for`` over
    ``iter_json``, unwinds the whole loop, and lands here. A stack overflow
    unwound to THIS frame is safe to respond to: the exception has already
    unwound the deep parse frames, and the refusal below runs from this
    shallow frame.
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

            Two arms, and only the first is an authorization decision. An
            information-bearing frame goes to the outbound checkpoint, which
            validates the connection's actor under its lease. Every other frame is
            upstream's own to write - until this connection's revocation has been
            DECIDED, after which this method writes nothing at all.

            **The invariant the second arm enforces: once the revocation is
            decided, no JSON frame reaches this socket.** A revoked
            operation's result loop ends NORMALLY (the stop-aware result source
            returns rather than cancelling), so upstream proceeds to its own
            end-of-operation frame - ``run_operation``'s ``complete`` on
            graphql-transport-ws, ``handle_async_results``' ``complete`` on legacy
            graphql-ws. That frame is not information-bearing, so without this arm
            it would be delegated straight through and committed AFTER the
            ``4403``: a control frame arriving on a socket this module says it
            terminated, which is the connection contract the revocation close
            exists to provide. It is also not merely untidy on a real server - an
            ASGI send past the protocol's open state raises, and the raise
            surfaces inside upstream's own operation task, which on
            graphql-transport-ws logs it and re-raises and on legacy graphql-ws
            lets it escape uncaught - so every revoked subscription would end in a
            failed task.

            **DECIDED, not "close committed"**, deliberately. Between the decision
            and the commit the socket is still physically open, so a frame written
            in that window is a frame written to a connection the package has
            already refused; and the close is not guaranteed to commit at all - an
            attempt may raise, and a connection whose attempt bound is spent stays
            ``ABANDONED`` - so a cut-off keyed on the commit would leave exactly
            the connections that could not be closed still emitting. ``revoked``
            is the latch that covers all four post-decision states.

            The close itself is unaffected: ``_ConnectionRevocation`` reaches the
            transport through the adapter's ``close``, never through ``send_json``.
            Closes are not gated by revocation: a close the connection's message
            handling issues afterwards still passes ``close``, which this method
            never sees.

            **Delegated control frames use the same lease as protected sends.** The
            revoked read and the actual ``send_json`` must be one critical section:
            without the lease, a control frame can pass the read, suspend in
            upstream's asynchronous send, and then commit after another task has
            published the revocation decision. That violates the connection-wide
            cut-off even though control frames carry no operation payload. The
            lease makes the decision and the send mutually exclusive; a ping or
            keep-alive can therefore wait behind one session read or protected
            send, which is the deliberate head-of-line cost of the stronger
            "no JSON frame after revocation" invariant.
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

        Three ``super()``-delegating hooks - one per protocol for operation
        admission, one on the shared adapter seam for outbound
        information-bearing frames - all resolving through the module's shared
        decision function. Strawberry owns negotiation, dispatch and operation execution;
        the package adds message-loop containment, the stop-aware result sources, the
        close settle on disconnect, the over-long-integer refusal in ``decode_json`` and
        the answer to upstream's Origin hook. This is deliberately not a second GraphQL
        protocol engine (spec-046 Decision 11).

        ``revalidation_window`` rides as an ``as_asgi()`` initkwarg rather than a
        class attribute, so one cached consumer class serves every router
        instance and two routers may carry two different windows. The revocation
        state machine is per-INSTANCE for the same structural reason: revocation
        is connection-scoped, and one consumer instance is exactly one connection
        - which is also what makes the close attempt it owns a connection-lifetime
        task rather than an operation-lifetime one. The lock that guards it is NOT
        an instance attribute, and the asymmetry is the point: exclusion has to
        reach a second state machine this class cannot see, so it lives on the ASGI
        scope (``utils/sessions.py::actor_lease``) - which is the same
        one-object-per-connection lifetime, reachable from the auth layer's own
        ``logout`` without either layer importing the other.

        **Maximum connection lifetime** (spec-046 Decision 12). The package
        imposes none, and that is a decision rather than an omission: there is no
        correct default - the right lifetime for a dashboard subscription and for
        a short-lived request-response socket differ by orders of magnitude - and
        a framework-imposed disconnect would be a visible behavior change for
        every subscription consumer. The enforcement seam is
        ``DjangoGraphQLProtocolRouter(..., websocket_consumer_class=...)``: an
        injected class can set upstream's ``connection_init_wait_timeout`` and
        ``keep_alive`` constructor knobs and can close the socket on its own
        schedule. A hard lifetime bound belongs to the ASGI server or the
        reverse proxy, which own the connection.

        What revalidation does and does not buy: **a revoked actor cannot admit another
        operation or emit another information-bearing operation frame**.
        Detection is event-boundary-driven, not an asynchronous promise to
        interrupt an idle resolver at the instant of the revocation - so
        the security-relevant bound is the revalidation window plus the wait for
        the connection's next protected checkpoint, while socket lifetime, idle
        timeout, and connection count stay transport-resource policy the layers
        above own.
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

    ``ASGIRequest`` is the request Django's ASGI handler builds for every HTTP
    request, so the header-to-``META`` mapping ``get_host()`` reads is HTTP's own:
    name casing, the comma-join that makes two ``Host`` headers an invalid host, the
    Latin-1 codec, and the ``"unknown"`` / ``"0"`` pair a scope without ``server``
    reconstructs to.

    The adapter gets a fresh scope, never the handshake's. Its constructor parses
    client-controlled fields eagerly - ``Content-Type`` (``BadRequest`` or
    ``ValueError``, by Django release) and a non-UTF-8 ``query_string``
    (``UnicodeDecodeError``) - and only ``DisallowedHost`` may become a denial. The
    fresh scope carries every ``Host`` / ``X-Forwarded-Host`` header in order and
    ``scope["server"]``; ``method`` and ``path`` are there because the constructor
    reads them, and ``get_host()`` reads neither. No ``scheme``: the adapter then
    answers ``"http"``, and ``is_secure()`` is ``False`` for a ``ws`` or ``wss``
    scope as well, so a hostless handshake's reconstructed port is unchanged.

    ``X-Forwarded-Port`` and the ``SECURE_PROXY_SSL_HEADER`` header stay out. They
    move only a hostless handshake's reconstructed port, and carrying them would let a
    client-supplied port admit a handshake the server's own address fails (a
    ``scope["server"]`` port of ``None``).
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

    A package-owned, UNSUPPORTED-to-import ASGI middleware (spec-046 Decision 19),
    composed by
    ``routers.py`` as the OUTERMOST WebSocket wrapper:
    ``DjangoWebSocketHostValidator(AllowedHostsOriginValidator(AuthMiddlewareStack(
    URLRouter(...))))``. Outermost is what makes the denial land before the session
    middleware runs, before ``scope["user"]`` is resolved, and before any consumer
    is constructed - a handshake addressed to a host this deployment never allowed
    must not reach the machinery that authenticates it.

    Its contract is "adapt the ASGI handshake and invoke Django's Host boundary",
    never "reimplement Django Host validation": the projection is
    ``_host_validation_request`` and the decision is ``HttpRequest.get_host()``. A
    consumer who wants a different Host policy configures ``ALLOWED_HOSTS``,
    exactly as they would for HTTP; there is no package setting to learn.

    Not exported (not documented as public here, and named by neither
    ``routers.py::__all__`` nor the package root). The name is deliberately NOT
    underscore-prefixed the way this module's other importable classes are: it is named
    in the router's own construction-time hint text
    (``routers.py::_UNUSABLE_WEBSOCKET_CONSUMER_HINT`` / ``_FACTORY_CONTRACT_HINT``) and
    in ``routers.py``'s composition docstrings, so a consumer reads this exact spelling
    in an error message and must be able to grep for it. "Private" here therefore means
    **unsupported to import or subclass** - a documentation contract, not an import-time
    one - and an absent underscore is not a promise of stability.

    It is applied by the router, so an injected ``websocket_consumer_class`` sits
    inside it by construction and cannot escape Host validation (spec-046
    Decision 11).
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

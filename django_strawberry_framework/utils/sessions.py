"""The session-engine resolver and the connection actor lease, shared across the opt-in boundary.

Two subjects, and one reason for this module to hold both: each is state or an
expression that the **transport** layer (``consumers.py``) and the **auth** layer
(``auth/sessions.py`` / ``auth/mutations.py``) must agree on exactly, while
neither may drag the other in.

The first subject is the ``SESSION_ENGINE``
expression that resolves a deployment's ``SessionStore`` class, which has two
callers on opposite sides of the package's opt-in boundary.

* ``auth/sessions.py::logout_supported`` asks a *capability* question
  about the resolved class (can a WebSocket ``logout`` truthfully invalidate a
  session, or is there no server-side record to delete?).
* ``consumers.py::_refreshed_actor`` *instantiates* it to reload a WebSocket
  connection's session during the per-operation actor revalidation (spec-046
  Decision 11).

**Why it lives here and not in ``auth/sessions.py``.** The ``auth`` package is
structurally opt-in (spec-040 Decision 3): ``auth/__init__.py`` eagerly imports
``.mutations`` and ``.queries``, which pull the generated-mutation, declaration
registry, permission and Strawberry type machinery. Importing a submodule
executes its package's ``__init__`` first, so
``from .auth.sessions import session_store_class`` made the FIRST authenticated
WebSocket operation in a process that never opted into the GraphQL auth fields
import and register the entire auth subsystem on the event loop just to read one
settings string. Hosting the resolver in ``utils`` - which the transport layer and
the auth layer both already depend on - keeps one expression for the engine while
leaving ``auth`` opt-in, and keeps this module cycle-neutral: nothing here imports
``auth``, ``consumers``, ``routers``, or ``channels``, and both Django imports are
function-local, so importing this module costs nothing that is not already loaded.

The second subject is the **connection actor lease**: the ONE synchronization
primitive a Channels connection's actor transitions and the WebSocket
revalidation share (spec-046 Decision 11). It is scope-keyed rather than owned by
either side, because the two sides are structurally forbidden from importing each
other and a lock private to one of them is not a contract at all:
``consumers.py``'s revalidation checkpoints only ever serialized against each
other, ``auth/sessions.py::scope_session_lock`` only ever serializes session
mutations against each other, and two independent locks give no ordering AT ALL
between the two state machines - so a same-connection ``logout`` and an in-flight
revalidation could interleave freely, including in the one ordering no
after-the-fact check can repair: a checkpoint that has already authorized a frame
and whose asynchronous ASGI send has not yet committed the bytes. A generation
compared after ``send`` is too late, because by then the frame is on the wire.
``ConnectionActorState`` therefore carries two facts, and the first of them IS
the missing lock:

* ``lock`` - the connection's actor lease, reached through ``actor_lease``. A
  revalidation checkpoint holds it across its ENTIRE validate / commit / send
  sequence, and ``actor_transition`` holds it across the whole native teardown
  that changes the actor, so the two are mutually exclusive **by construction**:
  a transition cannot begin while a protected frame is still being written, and
  no checkpoint can authorize anything - from a session read OR from a
  positive-window cache hit - while a transition owns the connection. Both
  directions are load-bearing, and the cache hit is the half a lease-free design
  silently omits: reusing a timestamp is an authorization decision like any
  other, so it happens under the same lease an uncached validation holds.
* ``authenticated_provenance`` - whether this connection has EVER carried an
  authenticated actor. Immutable once latched, because the question the
  revalidation asks is "was this socket ever authenticated", and the current
  ``scope["user"]`` cannot answer it: a package-owned ``logout`` replaces that
  value with ``AnonymousUser``, so reading the live actor would classify a
  logged-out authenticated socket as a socket that was always anonymous - and let
  the anonymous carve-out skip the revalidation of every frame an
  already-admitted operation still wants to send. The latch keeps the carve-out
  (a genuinely anonymous socket still performs zero session reads) while denying
  it to an identity change, and it is what makes the post-transition refusal
  READ-FREE.

The classification that latch records - who counts as an authenticated actor -
is this subject's too (``is_authenticated_actor``): the revalidation applies it
to the scope actor and the reloaded actor, the auth layer to the request actor
behind ``logout``'s ``ok`` and ``current_user``, so the two layers cannot
disagree about it.

**Lock order: the scope session lock is OUTER, the actor lease is INNER.** Exactly
one site holds both - ``auth/mutations.py::_channels_logout``, which enters
``actor_transition`` while already holding
``auth/sessions.py::scope_session_lock`` - and nothing that holds the lease ever
asks for the session lock, because the revalidation checkpoints are pure
transport and never enter the auth layer. The order is therefore total and
acyclic with one rule to remember, which is precisely why the lease had to be
this state's own lock rather than a third independent primitive beside the two
that already exist.

**What the lease costs, stated rather than left emergent.** It is a
per-connection serialization point that spans a session read on one side and a
native ``channels.auth.logout`` teardown on the other, so a same-connection
``logout`` waits for an in-flight protected send and a protected send waits for a
running ``logout``. That waiting is not overhead around the guarantee, it IS the
guarantee; ``consumers.py``'s module docstring carries the head-of-line
consequence for the outbound hot path, and it is bounded by the same session
backend the read already depends on.

The lazy get-or-create below has NO ``await`` between the read and the store, so
it is atomic on the single event loop the scope's operations share - the same
argument ``auth/sessions.py::scope_session_lock``'s own lazy get-or-create rests
on, and the reason one scope can never end up with two leases.
"""

from __future__ import annotations

import asyncio
import contextlib
from dataclasses import dataclass, field
from importlib import import_module
from typing import TYPE_CHECKING, TypeVar, cast

from django_strawberry_framework.conf import django_setting
from django_strawberry_framework.exceptions import ConfigurationError

from . import introspection
from ._narrowing import is_str, read_attr, require_instance

if TYPE_CHECKING:
    from collections.abc import AsyncGenerator

    from django.contrib.sessions.backends.base import SessionBase

    from .permissions import MutableChannelsScope

_ScopedT = TypeVar("_ScopedT")

__all__ = (
    "ConnectionActorState",
    "actor_lease",
    "actor_transition",
    "connection_actor_state",
    "connection_was_authenticated",
    "is_authenticated_actor",
    "note_authenticated_actor",
    "scope_key",
    "scope_singleton",
    "session_store_class",
)


def scope_key(name: str) -> str:
    """Build the collision-resistant ASGI scope key for ``name``.

    An ASGI scope is a shared namespace: Channels, Django, and any consumer
    middleware write into the same mapping, so every key this package stores is
    namespaced with the distribution name. Built here rather than hand-spelled at
    each key, since a convention nothing enforces fails open - one key written without
    the prefix collides silently, and the collision surfaces as corrupted state
    on a security path rather than as an error.
    """
    return f"__django_strawberry_framework_{name}__"


def scope_singleton(scope: MutableChannelsScope, key: str, *, factory: type[_ScopedT]) -> _ScopedT:
    """Return the scope's ``factory`` instance under ``key``, creating it on first use.

    The per-scope lazy singleton, once. Nothing the package owns runs early
    enough to seed a scope (it arrives from Channels' middleware stack), and a
    connection that never reaches the feature must not pay for one, so every
    per-scope object is created on first use.

    There is no ``await`` between the read and the store, so the get-or-create
    is atomic on the event loop, and two operations multiplexed on one
    connection cannot each create their own object - which for a lock would
    mean no serialization at all. The key is namespaced (:func:`scope_key`), so
    the slot holds what this function stored.
    """
    value = scope.get(key)
    if value is None:
        created = factory()
        scope[key] = created
        return created
    return require_instance(value, factory)


def session_store_class() -> type[SessionBase]:
    """Resolve the configured ``SESSION_ENGINE``'s ``SessionStore`` class.

    The ONE expression that reads the deployment's session engine for both
    callers named in the module docstring: the one Django's
    ``SessionMiddleware.__init__`` uses (``import_module(SESSION_ENGINE).SessionStore``),
    so a consumer-authored engine resolves exactly as Django resolves it. An
    engine whose real class is not ``str`` (a lazy proxy of one included) is
    refused before any import. ``settings`` is read at CALL time, never
    captured, so ``override_settings(SESSION_ENGINE=...)`` is honored.
    """
    engine = django_setting("SESSION_ENGINE")
    if not is_str(engine):
        raise ConfigurationError(
            f"SESSION_ENGINE must be a string; got {introspection.describe(engine)}.",
        )
    try:
        store = read_attr(import_module(engine), "SessionStore")
    except (
        ImportError,
        AttributeError,
        ValueError,
        TypeError,
        KeyError,
        IndexError,
    ) as exc:
        raise ConfigurationError(
            f"Could not resolve SESSION_ENGINE {engine!r}'s SessionStore "
            f"({introspection.name(type(exc))}); check settings.SESSION_ENGINE.",
        ) from exc
    # Django's session-engine contract: the module exports a ``SessionBase`` subclass.
    return cast("type[SessionBase]", store)


#: The private scope key one connection's ``ConnectionActorState`` is stored
#: under, namespaced through the shared :func:`scope_key` builder alongside
#: ``auth/sessions.py::_SCOPE_LOCK_KEY`` and
#: ``consumers.py::_REVALIDATED_AT_SCOPE_KEY``.
_ACTOR_STATE_SCOPE_KEY = scope_key("connection_actor_state")


@dataclass(slots=True, eq=False)
class ConnectionActorState:
    """One connection's actor lease and its authentication provenance.

    A tiny mutable record rather than two separate scope keys, so the lease and
    the fact it protects arrive together in ONE lookup and cannot be created
    independently - a caller holding a lease from one scope key while reading
    provenance from another is not a synchronization contract. ``__slots__``
    keeps it a fixed shape: an actor-state field is a security contract between
    two modules, so a typo must be an ``AttributeError`` rather than a silently
    ignored attribute nobody reads. It starts unauthenticated, with a fresh lock.

    ``asyncio.Lock()`` is constructed here rather than lazily beside the first
    ``await``, which is safe because it binds its loop on first use rather than at
    construction (Python 3.10+, the package's floor) - the same property
    ``consumers.py``'s per-connection lock already relied on. Constructing it
    eagerly is what keeps ``connection_actor_state``'s get-or-create a single
    ``await``-free step, and therefore atomic. It inherits
    ``auth/sessions.py::scope_session_lock``'s loop caveat verbatim, for the same
    reason and with the same resolution: an ``asyncio.Lock`` binds to the loop that
    first contends it, so only a scope that lives on ONE loop may reuse it - which
    is exactly what a WebSocket connection is, while the ``async_to_sync`` bridge
    only ever sees a per-request scope whose lease is created and awaited on that
    request's own loop.
    """

    authenticated_provenance: bool = False
    lock: asyncio.Lock = field(default_factory=asyncio.Lock)


def connection_actor_state(scope: MutableChannelsScope) -> ConnectionActorState:
    """Return the scope's ``ConnectionActorState``, creating it on first use.

    Lazily created for the same reason the per-scope lock is: a scope arrives
    from Channels' middleware stack, so nothing the package owns runs early
    enough to seed it, and an HTTP scope that never reaches a checkpoint must not
    pay for one. The get-or-create has no ``await`` between the read and the
    store, so it is atomic on the event loop.
    """
    return scope_singleton(scope, _ACTOR_STATE_SCOPE_KEY, factory=ConnectionActorState)


def is_authenticated_actor(actor: object) -> bool:
    """Whether ``actor`` counts as an authenticated user, for every package reader.

    The ONE classification the transport and auth layers share: the WebSocket
    revalidation applies it to the scope actor and to the reloaded actor
    (``consumers.py::_actor_is_current``), the session-auth surfaces to the request
    actor (``auth/mutations.py::_authenticated_actor_or_none``). Each caller keeps
    what it does with the answer: the provenance latch and the never-downgrade rule
    stay in the transport, the returned actor in the auth layer.

    Authenticated iff ``is_authenticated`` - Django's ``AbstractBaseUser`` /
    ``AnonymousUser`` property - is truthy, the test Django's own ``login_required``
    applies. Anonymous: ``None`` (no auth middleware), an actor with no such
    attribute, and a falsy flag; ``getattr``'s default reads an ``AttributeError``
    from the read as the attribute being absent. Anything else the read or the
    truthiness test raises propagates and never classifies the actor.

    Not callers: ``views.py::_evaluate_request_user`` reads the flag only to force the
    lazy proxy, and ``mutations/permissions.py::DjangoModelPermission`` leaves an
    anonymous user to ``has_perm``; a reader that must branch on anonymity calls this.

    Hosted here, not in ``utils/permissions.py`` beside the Channels request adapter:
    that module imports the type-definition stack, which the channels-free transport
    import would then carry, while this one imports neither layer.
    """
    return bool(read_attr(actor, "is_authenticated", False))


def note_authenticated_actor(scope: MutableChannelsScope) -> None:
    """Latch that this connection has carried an authenticated actor.

    Write-once in meaning: the flag is only ever set, never cleared, which is
    what makes it *provenance* instead of a second copy of ``scope["user"]``.
    """
    connection_actor_state(scope).authenticated_provenance = True


def connection_was_authenticated(scope: MutableChannelsScope) -> bool:
    """Whether an authenticated actor has ever been observed on this connection."""
    return connection_actor_state(scope).authenticated_provenance


def actor_lease(scope: MutableChannelsScope) -> asyncio.Lock:
    """Return the connection's actor lease, to be held with ``async with``.

    The transport side of the shared primitive: ``consumers.py``'s two
    revalidation checkpoints wrap their whole critical section in this - the
    revoked-state read, the window decision, the session read, the actor
    write-back, the revoked-state transition AND the information-bearing send -
    so an actor transition can neither start inside that sequence nor complete
    across it. Holding it through the send is the load-bearing part: an ASGI send
    is asynchronous, so releasing the lease after validation would leave a window
    in which a same-connection ``logout`` runs to completion and the
    already-authorized frame is then committed to the socket behind it.

    The lease is handed back rather than wrapped in an ``asynccontextmanager``,
    which reads the same at every call site and costs strictly less at the one
    place per-acquisition cost multiplies: an ``asyncio.Lock`` IS an async context
    manager, so wrapping it would build an async generator and an
    ``_AsyncGeneratorContextManager`` per acquisition, and drive that generator
    once on the way in and once on the way out - on the outbound hot path, per
    protected frame, inside the serialization point this whole design accepts. It
    also keeps the lease usable as a plain object where that is what a caller
    needs, the shape ``auth/sessions.py::scope_session_lock`` hands its own lock
    back in too.

    Deliberately NOT re-entrant (an ``asyncio.Lock`` never is): a checkpoint that
    reached a second checkpoint on the same connection in the same task would be
    a control-flow bug, and deadlocking on it is a better outcome than silently
    authorizing a nested send. See the module docstring for the one site that
    holds this together with ``auth/sessions.py::scope_session_lock`` and for the
    order the two observe.
    """
    return connection_actor_state(scope).lock


@contextlib.asynccontextmanager
async def actor_transition(
    scope: MutableChannelsScope,
    *,
    was_authenticated: bool,
) -> AsyncGenerator[None, None]:
    """Own the connection's actor lease across a package-owned actor transition.

    The auth side of the same primitive, named for what it means there. Wrapped
    around the native teardown / establishment itself rather than recorded at one
    of its edges: the transition is an interval during which the durable session
    and the scope actor disagree with each other, and no revalidation checkpoint
    may authorize anything - by a read or from the positive-window cache -
    anywhere inside it. Because the lease is exclusive, the wait runs in both
    directions: entering here also blocks until any protected frame already being
    written has left, so this teardown cannot complete underneath one.

    ``was_authenticated`` latches the provenance of the actor being transitioned
    AWAY from, and must be read before the body replaces it. It is latched INSIDE
    the lease and before the body runs, so the first checkpoint to acquire the
    lease after this block sees a connection that was authenticated even when the
    teardown failed part way - which is the fail-closed direction, and is why the
    latch is not conditional on the body returning.
    """
    async with actor_lease(scope):
        if was_authenticated:
            note_authenticated_actor(scope)
        yield

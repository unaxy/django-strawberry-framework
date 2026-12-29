"""Channels router tests: the protocol split, WebSocket wrappers and consumer seam, lazy imports.

Package-tier because fakeshop has no ``config/asgi.py`` and no WebSocket
mount: a live ``/graphql/`` HTTP request cannot present a Channels scope,
drive ``WebsocketCommunicator``, or reach either actor-revalidation
checkpoint. That fixture gap is recorded in
``examples/fakeshop/test_query/README.md``; this file does not add the mount.

The HTTP transport boundary is earned over fakeshop's real ``/graphql/``
in ``examples/fakeshop/test_query/test_transport_api.py``. Router HTTP
delegation stays here: fakeshop does not mount
``DjangoGraphQLProtocolRouter``, so live ``/graphql/`` proves Django's
view, not ``ProtocolTypeRouter`` dispatch.

Both dependency states are exercised (spec-041 Decision 8, as amended by
spec-046 Decision 2):

- **channels-present** - construction / composition (the WebSocket middleware
  wrapping order behind intent-named unwrap helpers, and the ``"http"`` value's
  object identity with the supplied Django application), real execution through
  Channels' in-process communicators, the package-realistic request contract (a
  resolver reading the actor through ``request_from_info()``), and the
  authenticated-session round trip;
- **channels-absent** - simulated via the shared ``sys.modules[...] = None``
  sentinel (``tests/_soft_dependency.py``) + strict ``sys.modules`` eviction with
  the TWO-SIDED restore (the parent package's ``routers`` attribute is
  saved/restored alongside the module entries, so the attribute path and the
  import path never end up holding two live module objects with independent class
  caches);
- **channels-present-but-degraded** - the same eviction discipline with one
  builder submodule set to a ``None`` sentinel, pinning the split actionable error
  shapes.

Transport ownership (spec-046): the router serves no GraphQL over
HTTP, so ``HttpCommunicator`` here proves *delegation* - every HTTP path reaches
the supplied Django ASGI application untouched. The request contract, the
schema pass-through with extensions intact, and the authenticated-session round
trip are all proven over the **WebSocket** branch, which is where the package's
own Channels composition (and therefore ``AuthMiddlewareStack``) still lives.

The WebSocket consumer-injection seam and the actor revalidation matrix (spec-046
Decision 11 and Decision 16) also live here: the composition rows are
structural, and the revalidation rows drive real sockets through
``WebsocketCommunicator`` on BOTH subprotocols. Decision 13
(spec-046-transport_security-0_0_14.md #"Placement") pins them at this tier.

Revalidation has **two** checkpoints, and the rows are organized around that
split:

- **admission** - a NEW operation on a revoked session never starts; and
- **the outbound information-bearing frame** - an ALREADY-ADMITTED operation
  (a running subscription, and equally a slow query) can no longer put ``next``
  / ``data`` / an operation-scoped ``error`` on the wire.

Both failures are connection-scoped: the socket is CLOSED with ``4403`` and one
non-disclosing reason, no operation-level error frame is emitted first, and the
rows assert the close rather than a rejection frame.

A third group composes the revalidation with the package's OWN ``logout``
mutation, run on the socket it is sent over rather than through a separate
request. That is the only revocation shape which also replaces ``scope["user"]``
with ``AnonymousUser``, and the only one that runs IN this process against the
very connection a checkpoint is validating, so it is the only one that can
exercise the two things a separate request cannot reach: the connection's
authentication provenance, and the actor lease that keeps a transition and a
checkpoint's whole validate/commit/send sequence mutually exclusive - in both
directions, which is why the group carries a parked-send row and a
parked-transition row rather than one of them. Those rows build their schema per
test, behind a registry-clearing fixture.

The execution schema is module-local and ORM-free: the async consumers execute
on the event loop, where sync ORM would raise ``SynchronousOnlyOperation`` -
router behavior is schema-agnostic, so deterministic scalar fields (plus one
one-shot subscription, the only operation type the legacy ``graphql-ws``
protocol can execute) are sufficient (spec-041 Test plan). Every out-of-band
session / user mutation the revalidation rows need therefore rides
``database_sync_to_async``, and so does the session the authenticated round trip
mints.

The outbound-checkpoint rows additionally need an operation whose *timeline* the
test body owns - one that has been admitted, has produced a payload, and is
holding it - so the schema carries a controlled multi-yield subscription, a
controlled query, and (on a second schema) a gated ``SchemaExtension``. All three
are driven through ``_OperationController``: no wall-clock sleeps, no polling on
real time, and every release is an explicit ``asyncio.Event``.

The WebSocket **Host** boundary (spec-046 Decision 19) is
the module's third subject, and it is deliberately proven by DELEGATION: every
row that asks "which hosts are allowed" asserts the socket's verdict against
Django's own answer for the same value over HTTP - ``_django_http_host_verdict``
builds a real ``WSGIRequest`` through ``RequestFactory`` and calls
``HttpRequest.get_host()`` on it - rather than against a second expectation typed
out here. A hand-written expectation would pass just as happily against a
package-local reimplementation of ``ALLOWED_HOSTS`` matching, which is the exact
thing Decision 19 refuses to write.

One row - the real-second-request logout - additionally needs a *real second
HTTP request* against the socket's own session, so this module doubles as a
probe URLConf: a single
logout view plus ``urlpatterns``, reached through
``override_settings(ROOT_URLCONF=__name__)`` and ``django.test.AsyncClient``.
The socket stays package-tier on the router either way - the probe serves no
GraphQL and exists only to run Django's session lifecycle.
"""

from __future__ import annotations

import ast
import asyncio
import contextlib
import datetime
import functools
import gc
import importlib
import inspect
import json
import logging
import re
import sys
import threading
import time
from collections import defaultdict
from collections.abc import (
    AsyncGenerator,
    AsyncIterator,
    Awaitable,
    Callable,
    Coroutine,
    Iterable,
    Iterator,
    Mapping,
)
from io import BytesIO
from logging import LogRecord
from pathlib import Path
from types import CoroutineType, ModuleType, SimpleNamespace
from typing import TYPE_CHECKING, NoReturn, Protocol, TypeAlias, TypeGuard
from urllib.parse import urlparse

import channels.auth
import pytest
import strawberry
from asgiref.sync import sync_to_async
from asgiref.typing import (
    ASGIReceiveCallable,
    ASGIReceiveEvent,
    ASGISendCallable,
    ASGISendEvent,
    HTTPScope,
    WebSocketScope,
)
from channels.auth import AuthMiddleware
from channels.consumer import AsyncConsumer, SyncConsumer
from channels.db import database_sync_to_async
from channels.generic.websocket import AsyncWebsocketConsumer
from channels.routing import ProtocolTypeRouter, URLRouter
from channels.security.websocket import AllowedHostsOriginValidator, OriginValidator
from channels.sessions import CookieMiddleware, SessionMiddleware
from channels.testing import HttpCommunicator, WebsocketCommunicator
from django.conf import settings
from django.contrib.auth import (
    BACKEND_SESSION_KEY,
    HASH_SESSION_KEY,
    SESSION_KEY,
    get_user_model,
    logout,
)
from django.contrib.auth.base_user import AbstractBaseUser
from django.contrib.auth.hashers import make_password
from django.contrib.auth.models import AbstractUser, AnonymousUser, UserManager
from django.contrib.sessions.backends.base import SessionBase
from django.contrib.sessions.backends.db import SessionStore as DatabaseSessionStore
from django.contrib.sessions.models import Session
from django.core.exceptions import DisallowedHost
from django.core.handlers.asgi import ASGIRequest
from django.db import OperationalError
from django.db.models import TextChoices
from django.http import HttpRequest, JsonResponse
from django.http.request import HttpHeaders
from django.test import AsyncClient, RequestFactory, override_settings
from django.urls import URLPattern, path
from django.utils import timezone
from django.utils.functional import SimpleLazyObject
from strawberry.channels import GraphQLWSConsumer
from strawberry.channels.handlers.ws_handler import ChannelsWebSocketAdapter
from strawberry.extensions import SchemaExtension
from typing_extensions import override

import django_strawberry_framework
import django_strawberry_framework.consumers as consumers_module
import django_strawberry_framework.resource_policy as resource_policy_module
import django_strawberry_framework.routers as routers_module
from django_strawberry_framework import (
    DjangoSchema,
    finalize_django_types,
    strawberry_config,
)
from django_strawberry_framework.auth import logout_mutation
from django_strawberry_framework.auth.sessions import _SCOPE_LOCK_KEY
from django_strawberry_framework.error_policy import DEFAULT_ERROR_POLICY
from django_strawberry_framework.exceptions import ConfigurationError
from django_strawberry_framework.registry import registry
from django_strawberry_framework.resource_policy import bounded_rows
from django_strawberry_framework.utils import sessions as session_store_module
from django_strawberry_framework.utils._narrowing import (
    read_attr,
    require_class,
)
from django_strawberry_framework.utils.permissions import ChannelsRequestAdapter, request_from_info
from django_strawberry_framework.utils.typing import call_forwarded, object_result
from tests._idioms import (
    is_object_dict,
    is_object_list,
    json_at,
    json_list,
    json_loads,
    json_object,
    receive_json,
    run_capturing,
    saved_pk,
    stub_module,
    websocket_scope,
)
from tests._soft_dependency import blocked_modules, evicted_modules, simulated_absence

if TYPE_CHECKING:
    from channels.consumer import _ChannelScope

# The hint floors are deliberately RE-TYPED literals, matching
# ``tests/rest_framework/test_soft_dependency.py``'s ``_HINT_SUBSTRING``
# discipline: importing the router constants and asserting them against
# themselves could never catch the hint drifting from the dev-group floor.
_HINT_SUBSTRING = "channels>=4.3.2"
# The Strawberry floor the hint recommends must be the floor the package METADATA
# accepts: ``pyproject.toml`` requires ``strawberry-graphql>=0.328.0`` and the
# minimum CI matrix node pins exactly ``0.328.0``, so an older floor here would be
# advice to install a version the install would reject.
_STRAWBERRY_FLOOR_SUBSTRING = "strawberry-graphql>=0.328.0"

# Same discipline for the revocation close and the two new construction hints: a
# RE-TYPED literal, never the imported constant, so a drift fails a test instead
# of asserting itself. ``4403`` / ``"Forbidden"`` is upstream's own
# authorization-refusal close, reused verbatim so a revocation is indistinguishable
# from any other refusal to authorize the socket.
_REVOKED_CLOSE_CODE = 4403
_REVOKED_CLOSE_REASON = "Forbidden"
_UNUSABLE_CONSUMER_SUBSTRING = "GraphQLWSConsumer"
_WINDOW_WITH_CLASS_SUBSTRING = "injected consumer class owns its own revalidation policy"
_FACTORY_CONTRACT_SUBSTRING = "factory(schema=schema)"
_FACTORY_CONVENTION_SUBSTRING = "cannot accept that call"
_ASYNC_FACTORY_SUBSTRING = "make it a plain `def`"

# The two opt-in auth submodules ``auth/__init__`` imports eagerly (spec-040
# Decision 3). The WebSocket revalidation must resolve its session store without
# either of them entering ``sys.modules``, which the import-boundary row asserts.
_AUTH_SUBSYSTEM_PREFIX = "django_strawberry_framework.auth"
_AUTH_SUBSYSTEM_MODULES = (
    f"{_AUTH_SUBSYSTEM_PREFIX}.mutations",
    f"{_AUTH_SUBSYSTEM_PREFIX}.queries",
)

# The two subprotocols the package's mount negotiates, and the per-protocol
# frame names one operation round trip uses: (client operation frame, server
# success frame). The rejection frame is ``"error"`` on both - only its payload
# shape differs, which is what the two rejection rows measure.
_TRANSPORT_WS = "graphql-transport-ws"
_LEGACY_WS = "graphql-ws"
_PROTOCOL_FRAMES = {_TRANSPORT_WS: ("subscribe", "next"), _LEGACY_WS: ("start", "data")}

# Django's session engines, split by where the session lives. A server-side engine
# keeps a record a logout deletes; the signed-cookie engine keeps none, so a logout
# there only expires the browser's cookie.
_DB_ENGINE = "django.contrib.sessions.backends.db"
_SERVER_SIDE_ENGINES = (
    _DB_ENGINE,
    "django.contrib.sessions.backends.cached_db",
    "django.contrib.sessions.backends.cache",
    "django.contrib.sessions.backends.file",
)
_SIGNED_COOKIE_ENGINE = "django.contrib.sessions.backends.signed_cookies"

#: The frame types the outbound checkpoint gates. RE-TYPED, like every other
#: contract literal in this module, so a drift fails a row instead of asserting
#: itself; the structural row that pins the production set against these same three
#: names reads the constant itself.
_GATED_FRAME_TYPES = frozenset({"next", "data", "error"})

#: The frame each protocol gives a CLIENT to cancel one of its own operations
#: (``handle_complete`` / ``handle_stop``, both reaching ``cleanup_operation``).
#: A client can therefore cancel the operation that happened to observe a
#: revocation, at any moment including while the close is still being written -
#: which is why the close attempt is owned by the connection rather than by that
#: operation.
_PROTOCOL_CANCEL_FRAMES = {_TRANSPORT_WS: "complete", _LEGACY_WS: "stop"}

#: Per protocol, a client frame that provokes a DELEGATED (non-information-bearing)
#: reply on an open socket, and the type of the reply upstream writes for it.
#:
#: ``graphql-transport-ws`` has ``ping`` -> ``pong`` (``handle_ping``). The legacy
#: protocol has no ping this router can reach - its ``ka`` keep-alive needs a
#: ``keep_alive`` knob the router does not expose - so the equivalent there is
#: ``stop``, which cancels the named operation's task, whose own
#: ``except asyncio.CancelledError`` answers with ``complete``. Both replies take
#: the adapter's delegated path, which is the one the suppression rows are about;
#: an ``id`` rides both frames because the legacy one needs it and neither
#: protocol's dispatcher rejects an extra key.
_PROTOCOL_PROVOKED_CONTROL = {_TRANSPORT_WS: ("ping", "pong"), _LEGACY_WS: ("stop", "complete")}


# ---------------------------------------------------------------------------
# Module-local execution schema (ORM-free; see module docstring)
# ---------------------------------------------------------------------------


class _OperationController:
    """Own one in-flight operation's timeline from the test body.

    The outbound-checkpoint rows all need the same three-step shape: admit an
    operation while the session is valid, hold it while the session is revoked
    out of band, then release it and watch what the socket does with the payload
    it now holds. That is impossible with a resolver that returns immediately,
    and unreliable with a resolver that sleeps, so the controlled resolvers below
    take every step from an ``asyncio.Event`` this object hands them.

    ``emitted`` is the load-bearing half of the proof: it records what the
    RESOLVER produced. A row asserting only "the wire stayed quiet" cannot tell a
    suppressed payload from a payload that was never generated; asserting that
    result 2 exists in ``emitted`` and never appeared on the wire is what pins the
    gate. ``finalized`` records that the subscription generator's ``finally`` ran,
    i.e. that the operation was really unwound rather than abandoned to the
    interpreter's asyncgen finalizer.

    There is deliberately no operation-task handle here. ``asyncio.current_task()``
    inside a subscription resolver is NOT the operation's task - graphql-core drives
    each value through its own short-lived ``asend`` task, so a handle captured in
    the resolver is already ``done()`` by the time the value reaches the wire, and a
    row waiting on it would prove nothing. ``_OutboundGateProbe.tasks`` is where the
    operation's real task is observable.
    """

    def __init__(self) -> None:
        self.started = asyncio.Event()
        self.gates: defaultdict[int, asyncio.Event] = defaultdict(asyncio.Event)
        self.emitted: list[str] = []
        self.finalized = False

    def release(self, index: int) -> None:
        """Let the operation produce its ``index``-th (0-based) result."""
        self.gates[index].set()


#: How many results the burst subscription below offers. Large enough that an
#: implementation which cannot stop a revoked operation whose next value is already
#: available drives thousands of suppressed frames instead of one, and small enough
#: that the row stays under a second either way. The number itself pins nothing -
#: the rows assert that exactly ONE value was ever produced.
_BURST_RESULTS = 2000

#: Live controllers, keyed by the ``channel`` argument the controlled resolvers
#: receive. A module-level registry rather than a resolver closure because the
#: schema is built once at import time; every row uses its own channel name, and
#: the autouse fixture clears the registry so no Event outlives its event loop.
_CONTROLLERS: dict[str, _OperationController] = {}


@pytest.fixture(autouse=True)
def _clear_operation_controllers() -> Iterator[None]:
    yield
    _CONTROLLERS.clear()


def _controller(channel: str) -> _OperationController:
    """Register and return a fresh controller for ``channel``."""
    controller = _OperationController()
    _CONTROLLERS[channel] = controller
    return controller


def _controlled_subscription(channel: str) -> str:
    return f'subscription {{ controlled(channel: "{channel}") }}'


def _burst_subscription(channel: str, count: int = _BURST_RESULTS) -> str:
    return f'subscription {{ burst(channel: "{channel}", count: {count}) }}'


def _controlled_query(channel: str) -> str:
    return f'{{ controlledPing(channel: "{channel}") }}'


def _ws_request(info: strawberry.Info) -> ChannelsRequestAdapter:
    """The request ``request_from_info`` resolves for a WebSocket operation: the scope adapter."""
    request = request_from_info(info, family_label="FilterSet")
    assert isinstance(request, ChannelsRequestAdapter), type(request)
    return request


def _scope_actor(request: ChannelsRequestAdapter) -> AbstractUser | AnonymousUser:
    """The adapter's scope actor: the ``AuthMiddlewareStack`` user or a revalidated refresh."""
    actor = request.user
    assert isinstance(actor, (AbstractUser, AnonymousUser)), type(actor)
    return actor


@strawberry.type
class Query:
    """The root query the router rows mount: a ping plus the session-actor probes."""

    @strawberry.field
    def ping(self) -> str:
        return "pong"

    @strawberry.field
    def username(self, info: strawberry.Info) -> str:
        """The authenticated-session probe: the session actor's username."""
        return _scope_actor(_ws_request(info)).username

    @strawberry.field
    def actor(self, info: strawberry.Info) -> str:
        """Read the scope-backed actor without requiring HTTP-only attributes."""
        request = _ws_request(info)
        return f"{type(request).__name__}|{_scope_actor(request).is_anonymous}"

    @strawberry.field
    def handshake(self, info: strawberry.Info) -> str:
        """The Django request attributes a permission hook may read, off a real handshake."""
        request = _ws_request(info)
        assert isinstance(request.headers, HttpHeaders)
        consumer = type(request.consumer).__name__
        host = request.headers["Host"]
        return f"{request.method}|{request.path}|{host}|{request.COOKIES}|{consumer}"

    @strawberry.field
    def actor_identity(self, info: strawberry.Info) -> str:
        """The revalidation-freshness probe (spec-046 Decision 11): two identity reads.

        A field of its own rather than an extension of ``actor`` (whose exact
        string the request-contract row asserts). Both values are attribute reads
        off whatever object ``scope["user"]`` currently holds, so a stale
        connect-time actor and a revalidation-refreshed one are distinguishable
        without any ORM work in the resolver.
        """
        actor = _scope_actor(_ws_request(info))
        return f"{actor.username}|{actor.is_staff}"

    @strawberry.field
    async def controlled_ping(self, channel: str) -> str:
        """A query whose RESPONSE is held until the test body releases it.

        The non-subscription half of the outbound checkpoint: upstream's
        ``run_operation`` sends a query's single result through the very same
        ``Operation.send_next`` a subscription's results take, so a slow query
        revoked between admission and response must be gated identically. Only
        ``graphql-transport-ws`` can execute it (see ``Subscription.tick``).
        """
        controller = _CONTROLLERS[channel]
        controller.started.set()
        await controller.gates[0].wait()
        controller.emitted.append(f"{channel}-1")
        return "pong"


#: The string a masked subscription event must not carry. Shaped like something a
#: real exception would say by accident - a tenant identifier and a server path -
#: so "it appears nowhere in the frame" is a statement about disclosure rather
#: than about a token chosen to be easy to find.
_EVENT_SENSITIVE = "subscription internal secret /srv/private/tenant-7.key"


@strawberry.type
class EmittedRow:
    """One subscription event's payload, with one field that always raises.

    The shape a per-event masking row needs and no other subscription here has:
    an event whose ``data`` is partially resolved AND whose ``errors`` carry a
    plain Python exception's own message. Yielding a scalar cannot produce one -
    a subscription's errors have to come from resolving something the event
    carried.
    """

    @strawberry.field
    def label(self) -> str:
        """Succeed, so a masked event still proves ``data`` survived masking."""
        return "ok"

    @strawberry.field
    def boom(self) -> str | None:
        """Raise a plain exception carrying a sensitive string.

        Nullable, so the error stays attributed to this field's own ``path`` instead of
        nulling the whole event.
        """
        raise ValueError(_EVENT_SENSITIVE)


@strawberry.type
class Subscription:
    """The subscription root the router rows drive: one stream per timeline a row needs."""

    @strawberry.subscription
    async def leaky(self, count: int = 2) -> AsyncIterator[EmittedRow]:
        """Emit ``count`` events, each of which fails one of its own fields.

        Deliberately more than one: the per-event error policy seam has to hold
        for EVERY event, and a one-event subscription cannot tell per-event
        masking from the operation-teardown masking that only ever sees the last
        result.
        """
        for _ in range(count):
            yield EmittedRow()

    @strawberry.subscription
    async def tick(self) -> AsyncIterator[str]:
        """One value, then completion.

        The legacy ``graphql-ws`` protocol reaches Strawberry through
        ``Schema.subscribe``, whose ``allowed_operation_types`` is
        ``(SUBSCRIPTION,)`` - a query sent as ``start`` never runs and is
        answered with an ``error`` frame ("queries are not allowed"). So the
        legacy protocol's success baseline has to be a real subscription; this
        is the smallest ORM-free one.
        """
        yield "tock"

    @strawberry.subscription
    async def controlled(self, channel: str) -> AsyncIterator[str]:
        """An unbounded subscription whose every result is released by the test.

        The shape ``tick`` could not be: it stays inside upstream's
        ``async for result in result_source`` loop across several results, which
        is exactly the state the admission checkpoint cannot see again. The loop
        is deliberately unbounded rather than two-shot - after the last released
        result the generator parks on the NEXT gate, so a row can prove the
        ``finally`` ran because the operation was unwound and not because the
        generator happened to be exhausted.
        """
        controller = _CONTROLLERS[channel]
        controller.started.set()
        index = 0
        try:
            while True:
                await controller.gates[index].wait()
                index += 1
                value = f"{channel}-{index}"
                controller.emitted.append(value)
                yield value
        finally:
            controller.finalized = True

    @strawberry.subscription
    async def burst(self, channel: str, count: int) -> AsyncIterator[str]:
        """A subscription whose every later result is ALREADY available.

        The shape ``controlled`` cannot be. Every gate in ``controlled`` is an
        ``await`` that suspends, so a revoked operation there always reaches a
        suspension point on its own. This resolver has none between its yields, so
        the whole loop - resolve, gate, suppress, ask for the next value - can run
        without ever handing control back to the event loop. That is the state a
        revoked operation has to be stopped in, and the one a cancellation REQUEST
        can never reach: the request is only consumed when the task is rescheduled.

        Bounded rather than infinite so that a regressed implementation reports the
        defect instead of hanging the suite.
        """
        controller = _CONTROLLERS[channel]
        controller.started.set()
        try:
            for index in range(1, count + 1):
                value = f"{channel}-{index}"
                controller.emitted.append(value)
                yield value
        finally:
            controller.finalized = True


SCHEMA = strawberry.Schema(query=Query, subscription=Subscription)
_TICK_SUBSCRIPTION = "subscription { tick }"

#: The one channel the gated extension below watches, and the operation it holds.
#: An unknown field, so the operation fails VALIDATION - which is what makes
#: Strawberry answer with a ``PreExecutionError`` and both protocols emit an
#: operation-scoped ``error`` frame rather than a ``next`` / ``data`` payload.
_GATED_EXTENSION_CHANNEL = "extension-gate"
_INVALID_SUBSCRIPTION = "subscription { nope }"


class _GatedOperationExtension(SchemaExtension):
    """Hold every operation on its schema between admission and its first frame.

    Both ``Schema.execute`` and ``Schema._subscribe`` wrap parsing and validation
    inside ``extensions_runner.operation()``, so an async ``on_operation`` that
    awaits before yielding delays even an operation that will FAIL validation.
    That is the only seam a test can use to put a real revocation between an
    operation's admission and the operation-scoped ``error`` frame it is about to
    emit: a validation error is otherwise produced with no await the test body
    could interleave with.
    """

    @override
    async def on_operation(self) -> AsyncIterator[None]:
        controller = _CONTROLLERS.get(_GATED_EXTENSION_CHANNEL)
        if controller is not None:
            controller.started.set()
            await controller.gates[0].wait()
        yield


GATED_SCHEMA = strawberry.Schema(
    query=Query,
    subscription=Subscription,
    extensions=[_GatedOperationExtension],
)


# ---------------------------------------------------------------------------
# Probe URLConf for the real secondary-request revocation row.
#
# The holder-free variant of the ``override_settings(ROOT_URLCONF=__name__)``
# pattern ``examples/fakeshop/test_query/test_multi_db.py`` established: this
# module IS the URLConf, so a second REAL HTTP request can run Django's own
# session lifecycle - ``SessionMiddleware`` load, ``django.contrib.auth.logout``,
# the flush, and the ``Set-Cookie`` expiry - against the same session the open
# socket is holding. Nothing GraphQL is served here; the socket stays
# package-tier on the router (spec-046 Decision 13,
# spec-046-transport_security-0_0_14.md #"Placement").
# ---------------------------------------------------------------------------

_LOGOUT_PROBE_PATH = "probe/logout/"


def _logout_probe(request: HttpRequest) -> JsonResponse:
    """Log the request's session out, reporting what it saw before and after.

    Django's own ``logout`` - not an ORM stand-in: it flushes the session record
    through the configured engine, rotates ``request.session`` to a fresh empty
    store, and lets ``SessionMiddleware`` expire the cookie on the response. The
    before-values are returned so the caller can prove this request really
    resolved the SAME session key and the SAME actor as the open socket, which is
    what makes it a *separate request* rather than a second fixture.
    """
    session_key_before = request.session.session_key
    username_before = request.user.get_username()
    authenticated_before = request.user.is_authenticated
    logout(request)
    return JsonResponse(
        {
            "session_key_before": session_key_before,
            "username_before": username_before,
            "authenticated_before": authenticated_before,
            "session_key_after": request.session.session_key,
        },
    )


urlpatterns = [path(_LOGOUT_PROBE_PATH, _logout_probe)]


def _router_class() -> type[routers_module.DjangoGraphQLProtocolRouter]:
    # Each call re-resolves the lazy module ``__getattr__`` name; the cache tests depend on it.
    from django_strawberry_framework.routers import DjangoGraphQLProtocolRouter  # noqa: PLC0415 - re-resolves the lazy module __getattr__ name

    return DjangoGraphQLProtocolRouter


# ---------------------------------------------------------------------------
# Construction seam: ``django_application`` is REQUIRED (spec-046 Decision 3), so
# ``_router`` supplies one, and a test whose subject is something else does not
# spell it.
# ---------------------------------------------------------------------------


class _RecordingDjangoApplication:
    """A stand-in for Django's ASGI handler: records paths, answers ``418``.

    ``418`` is deliberately un-Django-like, so a response carrying it proves the
    router delegated the request rather than answering it from a package route.
    An instance (not a function) so a test can assert both object identity on the
    ``"http"`` value and, separately, which paths reached it.
    """

    def __init__(self) -> None:
        self.paths: list[str] = []

    async def __call__(
        self,
        scope: HTTPScope,
        _receive: ASGIReceiveCallable,
        send: ASGISendCallable,
    ) -> None:
        self.paths.append(scope["path"])
        await send(
            {
                "type": "http.response.start",
                "status": 418,
                "headers": [],
                "trailers": False,
            },
        )
        await send(
            {"type": "http.response.body", "body": b"django-application", "more_body": False},
        )


async def _unreachable_application(
    _scope: WebSocketScope,
    _receive: ASGIReceiveCallable,
    _send: ASGISendCallable,
) -> None:
    """An ASGI application a row wraps but never reaches: a call fails the test."""
    raise AssertionError("the wrapped application must not run")


class _ConsumerState:
    """The state the revalidation helpers read off a consumer: its close, scope and window."""

    def __init__(self, scope: dict[str, object] | None = None, window: float = 0.0) -> None:
        self.revocation_close: asyncio.Task[None] | None = None
        self.revocation_closes_left = 2
        self.scope: dict[str, object] = {} if scope is None else scope
        self.revalidation_window = window


def _router(
    schema: strawberry.Schema = SCHEMA,
    **kwargs: object,
) -> routers_module.DjangoGraphQLProtocolRouter:
    """Build the router, supplying the required ``django_application`` once.

    A caller that cares about the HTTP value passes its own instance; a caller
    testing the failure matrix passes the unusable value explicitly.
    """
    kwargs.setdefault("django_application", _RecordingDjangoApplication())
    # Rows pass deliberately unusable values, so the forward is verbatim.
    return call_forwarded(_router_class(), (schema,), kwargs)


# ---------------------------------------------------------------------------
# Structural unwrap helpers (spec-041 Test plan): the Channels internals walk
# lives behind these two intent names so a future Channels reshape changes one
# helper, not several tests.
# ---------------------------------------------------------------------------


def unwrap_host_validator(ws_app: object) -> object:
    """Assert the OUTERMOST WS layer is the package's Host validator; return its child.

    The layer spec-046 Decision 19 adds outside Channels' origin check. Asserted by
    class identity against ``consumers.py``'s own object, because the whole
    composition claim is that this specific package-owned middleware - not merely
    "something" - owns the handshake before authentication can start.
    """
    assert isinstance(ws_app, consumers_module.DjangoWebSocketHostValidator)
    return ws_app.application


def unwrap_origin_validator(ws_app: object) -> object:
    """Assert the WS layer is the ``OriginValidator`` instance; return its child.

    ``AllowedHostsOriginValidator`` is a factory FUNCTION - the isinstance
    target is the ``OriginValidator`` it returns, whose wrapped app is
    ``.application``.
    """
    assert isinstance(ws_app, OriginValidator)
    return ws_app.application


def unwrap_auth_stack(app: object) -> object:
    """Assert the ``AuthMiddlewareStack`` layers in order; return the inner application.

    The stack is ``CookieMiddleware(SessionMiddleware(AuthMiddleware(inner)))``;
    only ``AuthMiddleware`` subclasses ``BaseMiddleware``, so the walk names the
    three layers explicitly (each carries ``.inner``).
    """
    assert isinstance(app, CookieMiddleware)
    assert isinstance(app.inner, SessionMiddleware)
    assert isinstance(app.inner.inner, AuthMiddleware)
    return app.inner.inner.inner


def _route_patterns(url_router: object) -> list[str]:
    assert isinstance(url_router, URLRouter)
    patterns: list[str] = []
    for route in url_router.routes:
        assert isinstance(route, URLPattern)
        patterns.append(route.pattern.regex.pattern)
    return patterns


def _ws_url_router(router: ProtocolTypeRouter) -> URLRouter:
    """Walk all three router-applied WS wrappers, in order; return the ``URLRouter``.

    Host outside Origin outside the auth stack (spec-046 Decision 19). One walk, so
    the composition's shape is spelled once; the three unwrap helpers stay
    separately callable for the rows whose subject IS the nesting.
    """
    inner = unwrap_auth_stack(
        unwrap_origin_validator(unwrap_host_validator(router.application_mapping["websocket"])),
    )
    assert isinstance(inner, URLRouter)
    return inner


# ---------------------------------------------------------------------------
# Communicator plumbing
# ---------------------------------------------------------------------------


def _graphql_post(application: ProtocolTypeRouter, query: str) -> HttpCommunicator:
    """Build a GraphQL POST communicator for the HTTP branch.

    The full request envelope checks that GraphQL-shaped traffic reaches the
    supplied Django application.
    """
    body = json.dumps({"query": query}).encode()
    headers = [
        (b"content-type", b"application/json"),
        (b"content-length", str(len(body)).encode()),
        (b"host", b"testserver"),
    ]
    return HttpCommunicator(application, "POST", "/graphql", body=body, headers=headers)


def _ws_communicator(
    application: ProtocolTypeRouter,
    *,
    cookie: str | None = None,
    subprotocol: str = _TRANSPORT_WS,
    path: str = "/graphql",
) -> WebsocketCommunicator:
    """Build a handshake-ready ``WebsocketCommunicator`` for the WS branch.

    An optional ``cookie`` rides the handshake headers, which is how a real
    session reaches ``AuthMiddlewareStack``; the HTTP branch carries
    none. Separate from ``_open_ws`` because the pre-``connection_init``
    row must drive the socket without the init/ack exchange.

    Both a ``Host`` and an ``Origin`` header are supplied, because the branch
    carries two independent handshake checks (spec-046 Decision 19) and
    ``WebsocketCommunicator`` synthesizes neither header nor a ``scope["server"]``.
    ``testserver`` satisfies both: pytest-django's test environment appends it to
    ``ALLOWED_HOSTS``, which is the one list ``HttpRequest.get_host()`` and
    ``AllowedHostsOriginValidator`` both read.
    """
    headers = [(b"host", b"testserver"), (b"origin", b"http://testserver")]
    if cookie is not None:
        headers.append((b"cookie", cookie.encode()))
    return WebsocketCommunicator(application, path, headers=headers, subprotocols=[subprotocol])


async def _receive_json(communicator: WebsocketCommunicator) -> dict[object, object]:
    """The next ``websocket.send`` frame, decoded; every GraphQL WS server message is an object."""
    return json_object(await receive_json(communicator))


@contextlib.asynccontextmanager
async def _open_ws(
    application: ProtocolTypeRouter,
    *,
    cookie: str | None = None,
    subprotocol: str = _TRANSPORT_WS,
) -> AsyncGenerator[WebsocketCommunicator, None]:
    """Open ONE acknowledged GraphQL socket and yield the communicator.

    handshake -> connection_init -> connection_ack, then the caller runs as many
    operations as it likes on the SAME socket (which is what the revalidation
    rows need: "denied without reconnecting" is only provable if nothing
    reconnects). Disconnects in ``finally`` so a failing assertion still tears
    the application task down.
    """
    communicator = _ws_communicator(application, cookie=cookie, subprotocol=subprotocol)
    connected, protocol = await communicator.connect(timeout=10)
    try:
        assert connected, "websocket handshake failed"
        assert protocol == subprotocol
        await communicator.send_json_to({"type": "connection_init"})
        ack = await _receive_json(communicator)
        assert ack["type"] == "connection_ack", ack
        yield communicator
    finally:
        await communicator.disconnect()


def _offered_protocol(communicator: WebsocketCommunicator) -> str:
    """The first subprotocol the communicator's handshake offered."""
    subprotocols = communicator.scope.get("subprotocols")
    assert subprotocols is not None, "the communicator offered no subprotocol"
    return next(iter(subprotocols))


async def _send_operation(
    communicator: WebsocketCommunicator,
    query: str,
    *,
    op_id: str = "1",
) -> None:
    """Send ONE operation frame and return without reading anything back.

    The half of ``_ws_operation`` the outbound-checkpoint rows need: their
    operations are deliberately still in flight when the test body does its next
    step, so nothing may be read yet.
    """
    protocol = _offered_protocol(communicator)
    operation_frame, _success_frame = _PROTOCOL_FRAMES[protocol]
    await communicator.send_json_to(
        {"type": operation_frame, "id": op_id, "payload": {"query": query}},
    )


async def _ws_operation(
    communicator: WebsocketCommunicator,
    query: str,
    *,
    op_id: str = "1",
) -> dict[object, object]:
    """Run ONE operation round trip on an open socket; return its first frame.

    The protocol is read back off the communicator's own scope, so a caller
    never spells it twice. A successful single-result operation is followed by
    ``complete`` on both protocols, and that frame is drained here: leaving it
    queued would make the NEXT operation read the PREVIOUS operation's tail.
    Draining it is also the only safe shape - ``receive_output``'s timeout
    CANCELS the application task, so a speculative "is anything left?" read
    would destroy the socket under test.
    """
    protocol = _offered_protocol(communicator)
    operation_frame, success_frame = _PROTOCOL_FRAMES[protocol]
    await communicator.send_json_to(
        {"type": operation_frame, "id": op_id, "payload": {"query": query}},
    )
    message = await _receive_json(communicator)
    if message["type"] == success_frame:
        completion = await _receive_json(communicator)
        assert completion == {"type": "complete", "id": op_id}, completion
    return message


async def _ws_graphql_data(
    application: ProtocolTypeRouter,
    query: str,
    cookie: str | None = None,
) -> object:
    """Run one graphql-transport-ws operation on its own socket; return ``data``.

    The single-operation shape (open, one operation, close), expressed over
    ``_open_ws`` + ``_ws_operation`` so they stay the one place that shape is built.
    """
    async with _open_ws(application, cookie=cookie) as communicator:
        message = await _ws_operation(communicator, query)
    assert message["type"] == "next", message
    payload = json_object(message, "payload")
    assert payload.get("errors") is None, payload
    return payload["data"]


_JSONFrame: TypeAlias = dict[object, object]


async def _drain_until_close(
    communicator: WebsocketCommunicator,
    *,
    timeout: float = 10,
) -> tuple[dict[str, object], list[_JSONFrame]]:
    """Read raw output until the socket closes; return (close message, JSON frames).

    Raw ``receive_output`` rather than ``receive_json_from``, because the frame
    under test is a ``websocket.close`` - which ``receive_json_from`` would reject
    as a non-``websocket.send`` message. Everything the socket emitted before the
    close is decoded and handed back so a row can assert what did *not* appear
    there, which is the actual security property.

    Draining stops AT the close, so this helper says nothing about what came after
    it - and something always tries to: a revoked operation's result loop ends
    normally, so both protocols carry on to their own ``complete``. That nothing is
    written for it is a separate contract, measured against the ordered transport
    log by ``_record_the_transport``'s rows rather than from this queue.
    """
    frames: list[_JSONFrame] = []
    while True:
        message = await communicator.receive_output(timeout=timeout)
        if message["type"] == "websocket.close":
            return message, frames
        assert message["type"] == "websocket.send", message
        frames.append(json_object(json_loads(_sent_text(message))))


def _assert_revoked_close(closed: dict[str, object]) -> None:
    """Assert the ONE documented connection-level revocation close.

    Connection-scoped revocation means there is no per-protocol rejection shape
    left to measure: both protocols get upstream's own ``4403`` / ``"Forbidden"``,
    and no operation-level ``error`` frame precedes it. Asserting the exact reason
    is asserting the non-disclosure property itself - a revocation close must be
    byte-identical to every other refusal to authorize this socket, so a
    package-specific reason string (which is what this row would catch) would be a
    signal announcing which refusal fired. Both values are RE-TYPED rather than
    imported, the discipline the hint constants at the top of this module follow.
    """
    assert closed["type"] == "websocket.close", closed
    assert closed["code"] == _REVOKED_CLOSE_CODE, closed
    assert closed["reason"] == _REVOKED_CLOSE_REASON, closed


# ---------------------------------------------------------------------------
# Session / actor fixtures-as-functions for the revalidation rows. Every ORM
# touch rides ``database_sync_to_async`` (the resolver side runs on the event
# loop, where sync ORM raises ``SynchronousOnlyOperation``), and every row that
# needs the executor thread to SEE these writes carries
# ``django_db(transaction=True)`` - the authenticated round trip's shape.
# ---------------------------------------------------------------------------


def _str_setting(name: str) -> str:
    """One string-valued Django setting, read by name."""
    value = read_attr(settings, name)
    assert isinstance(value, str), (name, value)
    return value


def _session_store_class() -> type[SessionBase]:
    """The ``SessionStore`` class of the configured ``SESSION_ENGINE``."""
    engine = importlib.import_module(_str_setting("SESSION_ENGINE"))
    store = read_attr(engine, "SessionStore")
    assert isinstance(store, type), store
    assert issubclass(store, SessionBase), store
    return store


@database_sync_to_async
def _make_user_and_session(
    username: str,
    password: str = "pw-9x-strong",
    *,
    expiry: int | None = None,
) -> tuple[AbstractBaseUser, str, str]:
    """Create a user plus a real logged-in session row; return (user, cookie, key).

    The session holds the three keys Django's ``login`` writes and is saved through
    the configured engine. The session key is returned too, because the revocation
    rows revoke the row out of band. ``expiry`` is the session's own ``set_expiry()``
    in seconds; ``None`` leaves ``SESSION_COOKIE_AGE``.
    """
    users = get_user_model().objects
    assert isinstance(users, UserManager)
    user = users.create_user(username=username, password=password)
    session = _session_store_class()()
    session[SESSION_KEY] = str(saved_pk(user))
    session[BACKEND_SESSION_KEY] = "django.contrib.auth.backends.ModelBackend"
    session[HASH_SESSION_KEY] = user.get_session_auth_hash()
    if expiry is not None:
        session.set_expiry(expiry)
    session.save()
    session_key = session.session_key
    assert session_key is not None
    return user, f"{_str_setting('SESSION_COOKIE_NAME')}={session_key}", session_key


@database_sync_to_async
def _flush_the_session(_user: AbstractBaseUser, session_key: str) -> None:
    """Revoke the session out of band: clear it and DELETE its row.

    What ``logout`` does on any server-side engine, so this single mutator covers
    both of the spec's "revoke" and "flush" shapes - the stored record is gone,
    and ``channels.auth.get_user`` then finds no ``_auth_user_id``.
    """
    _session_store_class()(session_key).flush()


@database_sync_to_async
def _session_row_still_exists(session_key: str) -> bool:
    """Whether the configured engine still holds a record for ``session_key``.

    The durability half of the same-socket logout rows: they assert what the wire
    did NOT carry, which is only meaningful alongside proof that the teardown
    itself completed. Asked through the engine's own ``exists`` rather than the
    ``Session`` model, so the question stays true for any server-side engine.
    """
    return _session_store_class()().exists(session_key)


@database_sync_to_async
def _disable_the_user(user: AbstractBaseUser, _session_key: str) -> None:
    """Disable the actor out of band; the session row itself stays valid.

    ``ModelBackend.user_can_authenticate`` then rejects the load, so
    ``get_user`` answers ``AnonymousUser`` even though the session is intact.
    """
    user.is_active = False
    user.save(update_fields=["is_active"])


@database_sync_to_async
def _delete_the_user(user: AbstractBaseUser, _session_key: str) -> None:
    """Delete the actor's row out of band; the session still names its primary key."""
    user.delete()


@database_sync_to_async
def _rotate_the_password(user: AbstractBaseUser, _session_key: str) -> None:
    """Rotate the actor's password out of band, invalidating the session auth hash.

    The shape a password change produces: ``get_session_auth_hash`` no longer
    matches the value stored in the session, which ``get_user`` compares in
    constant time.
    """
    user.set_password("pw-rotated-4k-strong")
    user.save(update_fields=["password"])


@database_sync_to_async
def _rename_and_promote_the_user(user: AbstractBaseUser, username: str) -> None:
    """Change two identity fields the next operation can read back.

    Neither field feeds ``get_session_auth_hash`` (that is derived from the
    password), so the session stays VALID - which is what makes this a freshness
    probe rather than a second revocation.
    """
    assert isinstance(user, AbstractUser)
    user.username = username
    user.is_staff = True
    user.save(update_fields=["username", "is_staff"])


def _advance_the_session_clock(monkeypatch: pytest.MonkeyPatch, seconds: int) -> None:
    """Move the clock Django's session engines read ``seconds`` ahead.

    The database engine compares ``expire_date`` with ``timezone.now()``; the
    signed-cookie engine compares the cookie's signing time with the ``time`` module
    of ``django.core.signing``. The event loop's clock is neither.
    """
    later = timezone.now() + datetime.timedelta(seconds=seconds)
    monkeypatch.setattr("django.utils.timezone.now", lambda: later)
    monkeypatch.setattr("django.core.signing.time", SimpleNamespace(time=later.timestamp))


def _poison_the_session_store(monkeypatch: pytest.MonkeyPatch) -> None:
    """Make the revalidation's fresh-store resolver raise on every call.

    One poisoning target, two uses: it proves the fail-closed degrade when
    the revalidation DOES run (no fallback to the cached actor), and it proves the two early
    returns skipped the session read entirely when they do NOT - a swallowed
    exception would surface as a denied operation, so "the operation succeeded"
    is only possible if the read never happened.

    The target is ``consumers.py``'s module-level ``session_store_class`` binding,
    which is what ``consumers.py::_refreshed_actor`` calls.
    """

    def _raise() -> NoReturn:
        raise RuntimeError("poisoned session store")

    monkeypatch.setattr(consumers_module, "session_store_class", _raise)


def _package_logger_records(caplog: pytest.LogCaptureFixture) -> list[LogRecord]:
    return [record for record in caplog.records if record.name == "django_strawberry_framework"]


def _actor_lease(consumer: AsyncConsumer) -> asyncio.Lock:
    """The ``asyncio.Lock`` object serving as this connection's actor lease.

    Literally the expression the production checkpoints acquire, not a second one
    spelled here from a scope key and an attribute name: a row asserting "these
    two sockets hold two different leases", or "the lease is held right now", is
    then asserting it about the object the production code locks, and cannot drift
    from it.
    """
    # basedpyright: channels-stubs types the consumer's scope as its private ``_ChannelScope``
    # TypedDict; actor_lease reads and writes the scope as the plain dict it is at run time
    return session_store_module.actor_lease(consumer.scope)  # pyright: ignore[reportArgumentType]


def _actor_lease_held(consumer: AsyncConsumer) -> bool:
    """Whether ANYONE holds this connection's shared actor lease.

    The lease lives on the ASGI scope rather than on the consumer instance, which
    is the structural point of it: the auth layer's own ``logout`` has to be able
    to acquire the very lock the revalidation checkpoints hold, and it can only
    reach the scope. Which object that is comes from :func:`_actor_lease`.

    Its ONE stated limit, recorded so it is never "strengthened" into something
    weaker: ``asyncio.Lock.locked()`` is a property of the LOCK, not of the holder,
    so this reads "someone holds this connection's lease" rather than "this task
    does". It discriminates in the rows that read it because those rows have no
    contender at that instant, or because they name the contender independently.
    """
    return _actor_lease(consumer).locked()


def _connection_scope(consumer: AsyncConsumer) -> Mapping[str, object]:
    """The connection's ASGI scope as the plain mapping the package reads and writes.

    channels-stubs types it as the ``_ChannelScope`` TypedDict, which names neither the
    package's own scope keys nor the ``AnonymousUser`` a logout installs.
    """
    return consumer.scope


def _connection_actor(consumer: AsyncConsumer) -> AbstractBaseUser | AnonymousUser:
    """The actor the connection's scope holds right now (connect-time, refreshed or logged out)."""
    actor = _connection_scope(consumer).get("user")
    assert isinstance(actor, (AbstractBaseUser, AnonymousUser)), type(actor)
    return actor


def _message_loop_task(consumer: GraphQLWSConsumer) -> asyncio.Task[object] | None:
    """The consumer's message-loop task, which ``websocket_connect`` creates and never clears."""
    task = read_attr(consumer, "run_task")
    if task is None:
        return None
    assert isinstance(task, asyncio.Task)
    return task


class _RevalidationProbe:
    """Count the revalidation's session reads, and optionally hold or poison one."""

    def __init__(self) -> None:
        self.reads = 0
        self.entered = asyncio.Event()
        self.hold: asyncio.Event | None = None
        self.hold_key: str | None = None
        self.invalidate_after: int | None = None


def _scope_session_key(scope: Mapping[str, object]) -> str | None:
    """The session key of the connection's session, as the revalidation reads it."""
    session = scope["session"]
    assert isinstance(session, SessionBase)
    return session.session_key


def _instrument_revalidation(monkeypatch: pytest.MonkeyPatch) -> _RevalidationProbe:
    """Count every session read the revalidation performs; return the probe.

    The read is the whole cost of the feature, so several rows assert its exact
    count rather than its consequences: "one read per security checkpoint" at
    window ``0.0``, "zero reads" for an anonymous or idle socket, and "no second
    read" once the connection is revoked. ``_refreshed_actor`` is the narrowest
    seam that counts a read and nothing else - it is the single coroutine that
    crosses into the database - and patching the module attribute is what the
    production code resolves, because ``_actor_is_current`` looks the name up as a
    module global per call (the ``_monotonic`` seam's discipline).

    ``probe.hold``, when set to an ``Event``, additionally parks the read inside
    the critical section, which is how the sibling-payload row gets a validation
    boundary it can hold a task at. ``probe.hold_key`` narrows that to ONE
    connection's session key, which is what lets the blast-radius row hold socket 1
    inside its critical section while socket 2 runs to completion - the probe is a
    module-level patch, so without the narrowing it would park every connection's
    reads and prove the opposite of what the row is for.

    ``probe.invalidate_after = N`` makes read ``N + 1`` and every later read answer
    ``AnonymousUser`` without touching the database, which is how a row revokes
    between two *specific* checkpoints rather than out of band. The out-of-band
    mutators (``_flush_the_session`` and friends) are the right tool whenever the
    revocation can land between two things the test body itself sequences; counting is
    the only tool when the two checkpoints belong to ONE upstream call the test body
    cannot interleave with - the subscription-limit row's admission and its
    ``error`` frame both happen inside a single ``handle_subscribe``.
    """
    probe = _RevalidationProbe()
    original = consumers_module._refreshed_actor

    async def counting_refreshed_actor(scope: Mapping[str, object]) -> AnonymousUser | object:
        probe.reads += 1
        probe.entered.set()
        if probe.hold is not None and probe.hold_key in (None, _scope_session_key(scope)):
            await probe.hold.wait()
        if probe.invalidate_after is not None and probe.reads > probe.invalidate_after:
            return AnonymousUser()
        return await original(scope)

    monkeypatch.setattr(consumers_module, "_refreshed_actor", counting_refreshed_actor)
    return probe


class _CloseProbe:
    """What reached the transport's own close, and whether it may complete.

    ``calls`` records every ``(code, reason)`` that reached Channels' own
    ``AsyncWebsocketConsumer.close`` - the call the adapter's ``close`` delegates
    to, and the last package-visible point before the ASGI ``send``. Nothing
    upstream records that a close was sent (not the consumer, not the adapter,
    not either handler), so this list is the only place "how many closes actually
    reached the transport" is observable, and it is what separates "a close was
    decided" from "a close was committed".

    ``park``, when set to an ``Event``, holds the close open with its bytes
    uncommitted - the state a back-pressured socket write occupies and the one an
    in-process queue otherwise never produces. ``failures`` makes the first N
    attempts raise ``OSError`` instead, which is the realistic transport failure
    (beside a disconnected socket and a server state assertion) and the shape that
    must not be recorded as a completed close.
    """

    def __init__(self) -> None:
        self.calls: list[tuple[int | None, str | None]] = []
        self.entered = asyncio.Event()
        self.park: asyncio.Event | None = None
        self.failures = 0


def _instrument_consumer_close(monkeypatch: pytest.MonkeyPatch) -> _CloseProbe:
    """Observe - and optionally park or break - the close the revocation performs.

    Patched on Channels' own ``AsyncWebsocketConsumer.close`` rather than on any
    package seam: the package's close path is
    ``_close_revoked`` -> the adapter's ``close`` -> ``consumer.close``, so
    this is the real production chain with only its final ASGI hop replaced. The
    rows that use it are about what the package does when that hop misbehaves,
    which is unobservable from any other vantage point - what a second close does
    depends on the server, it is a second output message under
    ``channels.testing``, and neither tells the caller anything.
    """
    probe = _CloseProbe()
    native = AsyncWebsocketConsumer.close

    async def recording_close(
        consumer: AsyncWebsocketConsumer,
        code: int | None = None,
        reason: str | None = None,
    ) -> None:
        probe.calls.append((code, reason))
        probe.entered.set()
        if probe.park is not None:
            await probe.park.wait()
        if len(probe.calls) <= probe.failures:
            raise OSError("the transport refused the close frame")
        await native(consumer, code=code, reason=reason)

    monkeypatch.setattr(AsyncWebsocketConsumer, "close", recording_close)
    return probe


def _sent_text(message: dict[str, object]) -> str:
    """The text payload of one committed ``websocket.send`` message."""
    text = message["text"]
    assert isinstance(text, str), message
    return text


class _TransportLog:
    """Every ASGI message this connection committed to the transport, in order.

    ``_CloseProbe`` records the closes and the communicator's own queue can be
    drained up to one; neither can answer what the package wrote AFTER a close.
    A frame committed past the ``4403`` is invisible to any assertion that stops
    draining at the close, and ``receive_nothing`` cannot say whether what it found
    arrived before the close or after it. This is the ordered log, so the close's
    position in it is the only reference point the rows need.
    """

    def __init__(self) -> None:
        self.messages: list[dict[str, object]] = []

    @property
    def frame_types(self) -> list[str]:
        """The type of every JSON frame committed, in order."""
        return [
            json.loads(_sent_text(message))["type"]
            for message in self.messages
            if message["type"] == "websocket.send"
        ]

    def after_the_revocation_close(self) -> list[dict[str, object]]:
        """Every message committed AFTER the ``4403``; fails if there was no close.

        Failing loudly is the point: "nothing followed the close" is trivially
        true of a connection that never closed, which is the one way an assertion
        on this tail could pass while proving nothing at all.
        """
        for index, message in enumerate(self.messages):
            if message["type"] == "websocket.close" and message.get("code") == (
                _REVOKED_CLOSE_CODE
            ):
                return self.messages[index + 1 :]
        raise AssertionError(
            f"no {_REVOKED_CLOSE_CODE} close reached the transport at all: {self.messages}",
        )


def _record_the_transport(monkeypatch: pytest.MonkeyPatch) -> _TransportLog:
    """Record every ASGI message the consumer commits; return the log.

    Patched on Channels' own ``AsyncConsumer.send`` - the one call every outbound
    message funnels through whatever wrote it, since
    ``AsyncWebsocketConsumer.send`` (where upstream's serialized frames arrive)
    and ``AsyncWebsocketConsumer.close`` both delegate to it. One seam therefore
    yields the frames and the closes interleaved in the order the transport saw
    them, which is what a contract about "after the close" is measured against;
    ``_instrument_consumer_close``'s narrower seam is the right one whenever the
    subject is the close alone.
    """
    log = _TransportLog()
    native = AsyncConsumer.send

    async def recording_send(consumer: AsyncConsumer, message: dict[str, object]) -> None:
        log.messages.append(message)
        await native(consumer, message)

    monkeypatch.setattr(AsyncConsumer, "send", recording_send)
    return log


class _LoopSentinel:
    """A tick count from a task nobody involved in the operation under test knows about."""

    def __init__(self) -> None:
        self.ticks = 0


@contextlib.asynccontextmanager
async def _loop_sentinel() -> AsyncGenerator[_LoopSentinel, None]:
    """Run an independent ticking task for the duration of the block.

    The liveness half of the stop-protocol rows. A revoked operation that cannot be
    stopped does not merely misbehave locally - it holds the event loop, so nothing
    else on that loop runs, including the connection's own teardown. A task that
    only ever ``await asyncio.sleep(0)``s advances once per loop pass, so a nonzero
    count means the loop kept scheduling while the revoked operation was being
    stopped. Cancelled and awaited on the way out, so it cannot outlive the block
    under a suite that treats a lingering task as an error.
    """
    sentinel = _LoopSentinel()

    async def tick() -> None:
        while True:
            await asyncio.sleep(0)
            sentinel.ticks += 1

    task = asyncio.create_task(tick())
    try:
        yield sentinel
    finally:
        task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await task


class _OutboundGateProbe:
    """What the outbound checkpoint did: who entered, whose lease, and when it sent."""

    def __init__(self) -> None:
        self.entries: list[object] = []
        self.frame_types: list[object] = []
        self.from_run_task: list[bool] = []
        self.tasks: list[asyncio.Task[object]] = []
        self.consumers: list[GraphQLWSConsumer] = []
        self.sends_under_lease: list[bool] = []
        self.reached_send = asyncio.Event()
        self.hold_before_send: asyncio.Event | None = None


def _record_outbound_gate(monkeypatch: pytest.MonkeyPatch) -> _OutboundGateProbe:
    """Observe the outbound checkpoint from the outside; return the probe.

    Every observation is of the real production objects at the real moments the
    production code reaches them.

    ``entries`` records gate entry. The gate's first act is to acquire the
    connection's actor lease, so "operation B entered the gate while operation
    A holds the lease" is exactly the observation "B is queued at the lease" - the
    contention the design accepts, and otherwise invisible from outside.

    ``sends_under_lease`` records whether the lease was still held at the instant
    the checkpoint called ``send``. That is the one thing no wire assertion can
    show: releasing the lease after validation instead of after the send is
    indistinguishable in-process here, because ``channels.testing``'s ``base_send``
    puts onto an unbounded queue and never suspends, so no sibling can interleave
    into the window that mutation opens (a real ASGI server's socket write does
    suspend, which is precisely why the design closes the window). It is read inside
    upstream's own ``send_json``, which the package's override calls to write, so what is
    measured is the production lease at the production call site. See
    ``_actor_lease_held`` for what ``locked()`` can and cannot say.

    ``probe.hold_before_send``, when set to an ``Event``, additionally parks the
    checkpoint's own send delegate at exactly that point - authorization granted,
    bytes not yet committed - which is the state a real socket write occupies and
    the state the ``base_send`` queue otherwise never leaves the process in. It is
    the only park point from which "a same-connection logout cannot complete
    across an authorized send" is observable at all, and ``reached_send`` is how
    the row knows the park was reached rather than skipped.

    ``frame_types`` and ``from_run_task`` record which frame reached the checkpoint
    and whether it arrived on the connection's own message-loop task - the two facts
    the subscription-limit row needs, and the only place either is observable.

    ``tasks`` records the task each frame arrived ON, which for every frame but the
    subscription-limit one IS the operation's own task: upstream awaits
    ``send_next`` / ``send_data_message`` directly inside ``run_operation`` /
    ``handle_async_results``, i.e. inside the task it created for that operation. It
    is the only handle on that object a test can get - the one place a resolver
    could look is misleading (see ``_OperationController``) - and the rows that need
    it are asserting that a revoked operation FINISHED rather than merely fell
    silent.
    """
    probe = _OutboundGateProbe()
    adapter_class = _mounted_ws_callback(_router()).consumer_class.websocket_adapter_class
    assert isinstance(adapter_class, type)
    assert issubclass(adapter_class, ChannelsWebSocketAdapter)
    checked_send = adapter_class.send_json
    upstream_send = ChannelsWebSocketAdapter.send_json
    gated = consumers_module._INFORMATION_BEARING_FRAME_TYPES

    async def recording_send(
        websocket: ChannelsWebSocketAdapter,
        message: Mapping[str, object],
    ) -> None:
        if message["type"] in gated:
            consumer = websocket.ws_consumer
            probe.entries.append(message["id"])
            probe.frame_types.append(message["type"])
            operation_task = asyncio.current_task()
            assert operation_task is not None
            probe.from_run_task.append(operation_task is _message_loop_task(consumer))
            probe.tasks.append(operation_task)
            probe.consumers.append(consumer)
        await checked_send(websocket, message)

    async def observing_send(
        websocket: ChannelsWebSocketAdapter,
        message: Mapping[str, object],
    ) -> None:
        if message["type"] in gated:
            probe.sends_under_lease.append(_actor_lease_held(websocket.ws_consumer))
            probe.reached_send.set()
            if probe.hold_before_send is not None:
                await probe.hold_before_send.wait()
        await upstream_send(websocket, message)

    monkeypatch.setattr(adapter_class, "send_json", recording_send)
    monkeypatch.setattr(ChannelsWebSocketAdapter, "send_json", observing_send)
    return probe


async def _reached(event: asyncio.Event, message: str, *, timeout: float = 10) -> None:
    """Await one controller/probe ``Event``, failing loudly instead of hanging.

    Every wait in these rows is for a state the production code is about to
    produce, so the timeout is a FAILURE BOUND rather than a timing assumption -
    the same role ``timeout=10`` plays on every communicator read in this module.
    Bare ``await event.wait()`` would be correct on a green tree and a hang on a
    regressed one: if the outbound checkpoint stopped running, the probe's event
    would simply never be set, and the suite would sit there forever instead of
    reporting which contract broke.
    """
    try:
        await asyncio.wait_for(event.wait(), timeout)
    except asyncio.TimeoutError as exc:
        raise AssertionError(message) from exc


async def _wait_until(
    predicate: Callable[[], object],
    describe: Callable[[], str],
    *,
    tries: int = 2500,
    delay: float = 0.002,
) -> None:
    """Yield to the event loop until ``predicate()`` holds, or fail loudly.

    Used only where the awaited state is something the production code appends to
    or counts up (gate entries, admission reads), which carries no Event of its
    own. The awaited state is one the production code is about to produce, so
    ``tries * delay`` is a FAILURE BOUND: it only bounds how long a genuinely
    stuck run takes to report which contract broke, and a run that satisfies the
    predicate returns as soon as it does. The bound is not free of real time
    though - a predicate over session reads waits on one database round trip per
    read through an executor thread, which on a networked vendor costs ~0.65s for
    a hundred reads against ~0.1s on local SQLite, so the 5s ceiling here keeps
    an order of magnitude of headroom over the slowest measured vendor.

    ``describe`` is called only on failure, and must therefore be a callable so
    the message reports the state AT failure time; an eagerly formatted string
    would report the state before the wait began.
    """
    for _ in range(tries):
        if predicate():
            return
        await asyncio.sleep(delay)
    raise AssertionError(describe())


async def _logout_through_a_real_second_request(session_key: str, username: str) -> None:
    """Revoke the socket's session through a REAL second HTTP request.

    Django's own ``logout``, reached over ``AsyncClient`` against this module's
    probe URLConf, asserting on the way that the request resolved the SAME session
    key and the SAME actor as the open socket - which is what makes it a separate
    request rather than a second fixture.
    """
    cookie_name = _str_setting("SESSION_COOKIE_NAME")
    with override_settings(ROOT_URLCONF=__name__):
        client = AsyncClient()
        client.cookies[cookie_name] = session_key
        response = await client.post(f"/{_LOGOUT_PROBE_PATH}")

    assert response.status_code == 200, response.content
    body = json_object(object_result(response.json))
    assert body["session_key_before"] == session_key
    assert body["username_before"] == username
    assert body["authenticated_before"] is True
    # Django's logout flushed the request's session and expired the browser cookie.
    assert body["session_key_after"] is None
    assert response.cookies[cookie_name].value == ""


# ---------------------------------------------------------------------------
# Channels-present: construction and composition
# ---------------------------------------------------------------------------


def test_router_is_a_protocol_type_router_mapping_exactly_http_and_websocket() -> None:
    """A true ``ProtocolTypeRouter`` whose mapping carries exactly the two protocols.

    Framed as a current-shape parity assertion (upstream maps exactly these
    two); the behavior tests below are what the mapping must actually deliver.

    Fakeshop has no ``config/asgi.py`` or WebSocket mount (rungs 1-3). Live HTTP
    sibling: ``examples/fakeshop/test_query/test_transport_api.py``.
    """
    router = _router()
    assert isinstance(router, ProtocolTypeRouter)
    assert set(router.application_mapping) == {"http", "websocket"}


def test_http_branch_is_the_supplied_django_application_by_identity() -> None:
    """Spec-046 Decision 2: ``"http"`` IS the supplied object, with no wrapper.

    Object identity, not structural equality: the router adds nothing to the HTTP
    branch, so there is nothing of its own to introspect there. The negative
    assertions name the three wrappers a composed HTTP branch would interpose
    (``AuthMiddlewareStack``'s outermost layer, a ``URLRouter``
    holding the GraphQL route, and the origin validator WS still carries).

    Fakeshop has no ``config/asgi.py`` and does not mount this router, so rungs
    1-3 cannot observe ``ProtocolTypeRouter`` HTTP dispatch. Live HTTP sibling:
    ``examples/fakeshop/test_query/test_transport_api.py``
    (``test_routing_policy_is_djangos_urlconf_not_the_routers``,
    ``test_the_package_view_serves_an_ordinary_graphql_response``).
    """
    django_application = _RecordingDjangoApplication()
    router = _router(django_application=django_application)
    http_branch = router.application_mapping["http"]

    assert http_branch is django_application
    assert not isinstance(http_branch, (CookieMiddleware, URLRouter, OriginValidator))


def test_construction_requires_the_django_application_argument() -> None:
    """Omitting the required Django application fails at Python signature binding."""
    with pytest.raises(TypeError, match="django_application"):
        # basedpyright: the missing required argument is the signature refusal under test.
        _router_class()(SCHEMA)  # pyright: ignore[reportCallIssue]


@pytest.mark.parametrize("unusable", [None, object()], ids=["explicit-none", "non-callable"])
def test_construction_rejects_an_unusable_django_application(unusable: object) -> None:
    """An unusable HTTP application receives the actionable deployment configuration error.

    This constructor-time refusal names the middleware stack the HTTP branch must
    run inside and both halves of the setup. Fakeshop has no WebSocket mount (rungs 1-3); HTTP behavior
    lives in ``examples/fakeshop/test_query/test_transport_api.py``.
    """
    with pytest.raises(ConfigurationError) as exc_info:
        _router(django_application=unusable)
    message = str(exc_info.value)
    assert "ALLOWED_HOSTS" in message
    assert "CSRF" in message
    assert "get_asgi_application" in message
    # Both mounts, each by its resolver shape; a word boundary keeps the async view's
    # name from satisfying the sync view's row.
    assert re.findall(
        r"\b(\w*DjangoGraphQLView)\.as_view\(schema=schema\)\)` when",
        message,
    ) == ["AsyncDjangoGraphQLView", "DjangoGraphQLView"]


def test_the_router_module_never_names_the_http_consumer() -> None:
    """Spec-046 Decision 2: ``GraphQLHTTPConsumer`` is nowhere in ``routers.py``.

    Read the module's own SOURCE, not ``dir(routers_module)``: the builder imports
    its consumers inside a function, so ``dir()`` would not show one.

    Fakeshop has no ``config/asgi.py`` and does not mount this router, so rungs
    1-3 cannot observe ``ProtocolTypeRouter`` HTTP dispatch. Live HTTP sibling:
    ``examples/fakeshop/test_query/test_transport_api.py``
    (``test_routing_policy_is_djangos_urlconf_not_the_routers``,
    ``test_the_package_view_serves_an_ordinary_graphql_response``).
    """
    source = Path(routers_module.__file__).read_text(encoding="utf-8")
    assert "GraphQLHTTPConsumer" not in source


def _source_of(node: ast.AST | None) -> str | None:
    """``ast.unparse`` of ``node``, or ``None`` where the source spells nothing."""
    return None if node is None else ast.unparse(node)


def _parameter_row(
    parameter: ast.arg,
    kind: str,
    default: ast.expr | None = None,
) -> tuple[str, str, str | None, str | None]:
    """One parameter as ``(name, kind, annotation, default)``, each spelled as source."""
    return (
        parameter.arg,
        kind,
        _source_of(parameter.annotation),
        _source_of(default),
    )


def _constructor_parameters(
    init: ast.FunctionDef,
) -> list[tuple[str, str, str | None, str | None]]:
    """Every parameter of ``init`` as a ``_parameter_row``, in declaration order."""
    arguments = init.args
    positional = [*arguments.posonlyargs, *arguments.args]
    defaults = [None] * (len(positional) - len(arguments.defaults)) + arguments.defaults
    rows = [
        _parameter_row(
            parameter,
            "positional-only" if index < len(arguments.posonlyargs) else "positional",
            default,
        )
        for index, (parameter, default) in enumerate(zip(positional, defaults, strict=True))
    ]
    if arguments.vararg is not None:
        rows.append(_parameter_row(arguments.vararg, "var-positional"))
    rows += [
        _parameter_row(parameter, "keyword-only", default)
        for parameter, default in zip(arguments.kwonlyargs, arguments.kw_defaults, strict=True)
    ]
    if arguments.kwarg is not None:
        rows.append(_parameter_row(arguments.kwarg, "var-keyword"))
    return rows


def _router_constructor_definitions() -> tuple[ast.FunctionDef, ast.FunctionDef]:
    """The declared and the runtime ``DjangoGraphQLProtocolRouter.__init__``, parsed from source.

    The declaration is the one inside a module-level ``if TYPE_CHECKING:`` block;
    the runtime class is the one ``_build_router_class_uncached`` defines. Each
    must be found exactly once, so a moved or duplicated class fails here rather
    than comparing whichever definition happened to be found.
    """
    module = ast.parse(Path(routers_module.__file__).read_text(encoding="utf-8"))
    found: dict[str, list[ast.FunctionDef]] = {"declared": [], "runtime": []}
    for statement in module.body:
        if isinstance(statement, ast.If) and ast.unparse(statement.test) == "TYPE_CHECKING":
            owner = "declared"
        elif (
            isinstance(statement, ast.FunctionDef)
            and statement.name == "_build_router_class_uncached"
        ):
            owner = "runtime"
        else:
            continue
        found[owner] += [
            member
            for candidate in statement.body
            if isinstance(candidate, ast.ClassDef)
            and candidate.name == "DjangoGraphQLProtocolRouter"
            for member in candidate.body
            if isinstance(member, ast.FunctionDef) and member.name == "__init__"
        ]
    assert {owner: len(inits) for owner, inits in found.items()} == {"declared": 1, "runtime": 1}
    return found["declared"][0], found["runtime"][0]


def test_the_declared_router_constructor_matches_the_runtime_one() -> None:
    """The ``TYPE_CHECKING`` router declaration carries the runtime constructor exactly.

    Checkers and downstream imports only ever see the declaration: the real class
    exists once the module ``__getattr__`` runs ``_build_router_class_uncached``
    behind the soft channels guard. Parameter names, kinds (positional /
    keyword-only), annotations and defaults are compared as source, read with
    ``ast`` so the comparison needs no channels import. A signature edit made to
    one of the two classes alone fails here instead of type-checking every
    consumer against a constructor that does not exist.

    A property of the module's source, so no live query can observe it.
    """
    declared, runtime = _router_constructor_definitions()
    assert _constructor_parameters(declared) == _constructor_parameters(runtime)


def test_websocket_branch_wraps_origin_validator_outside_the_auth_stack() -> None:
    """``AllowedHostsOriginValidator`` OUTSIDE ``AuthMiddlewareStack`` on WS only.

    The origin validator sits outside the auth stack, and the ``"http"`` value
    is no ``OriginValidator``; the walk crosses ONE outer layer, the package's own
    Host validator (spec-046 Decision 19, Decision 13,
    spec-046-transport_security-0_0_14.md #"gains an outer layer"). The
    middle unwrap asserts the origin validator's position relative to the auth
    stack.

    Fakeshop has no ``config/asgi.py`` or WebSocket mount (rungs 1-3). Live HTTP
    sibling: ``examples/fakeshop/test_query/test_transport_api.py``.
    """
    router = _router()
    inner = unwrap_origin_validator(
        unwrap_host_validator(router.application_mapping["websocket"]),
    )
    ws_router = unwrap_auth_stack(inner)
    assert _route_patterns(ws_router) == [r"^graphql/?$"]
    # The HTTP branch carries no origin validator - it is the bare Django
    # application, which is not an ``OriginValidator``.
    assert not isinstance(router.application_mapping["http"], OriginValidator)


class _WebSocketPaths(TextChoices):
    """A project that keeps its WebSocket route in a ``TextChoices``."""

    GRAPHQL = "^api/graphql"


@pytest.mark.parametrize("pattern", ["^api/graphql", _WebSocketPaths.GRAPHQL])
def test_custom_websocket_url_pattern_reaches_only_the_websocket_re_path(pattern: str) -> None:
    """Spec-046 Decision 4, structural half: the pattern is WebSocket-only.

    ``websocket_url_pattern=`` governs one branch; the HTTP value stays the
    identical supplied object, because HTTP path matching belongs entirely to
    the consumer's Django URLconf (Decision 4).

    Fakeshop has no ``config/asgi.py`` or WebSocket mount (rungs 1-3). Live HTTP
    sibling: ``examples/fakeshop/test_query/test_transport_api.py``.
    """
    django_application = _RecordingDjangoApplication()
    router = _router(
        django_application=django_application,
        websocket_url_pattern=pattern,
    )
    ws_router = _ws_url_router(router)
    assert _route_patterns(ws_router) == ["^api/graphql"]
    assert router.application_mapping["http"] is django_application


@pytest.mark.parametrize(
    "pattern",
    [
        pytest.param(None, id="none"),
        pytest.param(7, id="integer"),
        pytest.param(b"graphql", id="bytes"),
        pytest.param(object(), id="arbitrary-object"),
        pytest.param("[", id="invalid-regex"),
    ],
)
def test_malformed_websocket_url_pattern_fails_at_construction(pattern: object) -> None:
    """A malformed route value cannot silently install a never-matching WebSocket route.

    Fakeshop has no ``config/asgi.py`` or WebSocket mount (rungs 1-3). Live HTTP
    sibling: ``examples/fakeshop/test_query/test_transport_api.py``.
    """
    with pytest.raises(ConfigurationError, match="websocket_url_pattern"):
        _router(websocket_url_pattern=pattern)


def test_the_websocket_pattern_is_keyword_only_with_no_url_pattern_alias() -> None:
    """Only the documented keyword names the WebSocket pattern.

    The constructor rejects ``url_pattern=`` and a positional pattern
    (spec-046 Decision 4).

    Fakeshop has no ``config/asgi.py`` or WebSocket mount (rungs 1-3). Live HTTP
    sibling: ``examples/fakeshop/test_query/test_transport_api.py``.
    """
    with pytest.raises(TypeError, match="url_pattern"):
        _router(url_pattern="^graphql")

    with pytest.raises(TypeError, match="positional"):
        # basedpyright: deliberately passes the keyword-only pattern positionally; the test proves
        # the TypeError
        _router_class()(SCHEMA, _RecordingDjangoApplication(), "^graphql")  # pyright: ignore[reportCallIssue]


def test_repeated_access_returns_the_cached_class_which_is_subclassable() -> None:
    """The builder memoizes into ``_router_class``; the class is a real base.

    Fakeshop has no ``config/asgi.py`` or WebSocket mount (rungs 1-3). Live HTTP
    sibling: ``examples/fakeshop/test_query/test_transport_api.py``.
    """
    first = _router_class()
    second = _router_class()
    assert first is second
    assert first is routers_module.DjangoGraphQLProtocolRouter

    class Extended(first):
        pass

    assert issubclass(Extended, ProtocolTypeRouter)
    # The star surface is pinned to the one public symbol (spec-041 Decision 3).
    assert routers_module.__all__ == ("DjangoGraphQLProtocolRouter",)


def test_concurrent_first_class_access_returns_one_cached_class(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Concurrent lazy access cannot materialize two router class identities.

    Fakeshop has no ``config/asgi.py`` or WebSocket mount (rungs 1-3). Live HTTP
    sibling: ``examples/fakeshop/test_query/test_transport_api.py``.
    """
    original_guard = routers_module.require_channels
    monkeypatch.setattr(routers_module, "_router_class", None)
    entered = threading.Event()
    second_entered = threading.Event()
    ready = threading.Barrier(2)
    calls = 0
    results: list[type[ProtocolTypeRouter]] = []
    errors: list[BaseException] = []

    def synchronized_guard() -> ModuleType:
        nonlocal calls
        calls += 1
        if calls == 1:
            entered.set()
            # Without the build lock, the second thread reaches this guard while the first
            # is held here, forcing both uncached builders to run. With the lock, the wait
            # times out and the second thread returns the first cached class afterward.
            second_entered.wait(timeout=0.2)
        else:
            second_entered.set()
        return original_guard()

    monkeypatch.setattr(routers_module, "require_channels", synchronized_guard)

    def load_class() -> None:
        ready.wait(timeout=60)
        results.append(_router_class())

    threads = [threading.Thread(target=run_capturing, args=(errors, load_class)) for _ in range(2)]
    for thread in threads:
        thread.start()
    assert entered.wait(timeout=60)
    for thread in threads:
        thread.join(timeout=60)

    assert not errors
    assert len(results) == 2
    assert results[0] is results[1]


# ---------------------------------------------------------------------------
# Channels-present: the WebSocket consumer-injection seam and the window's
# construction-time validation (spec-046 Decision 11).
# Structural only - no socket, no database.
# ---------------------------------------------------------------------------


class _MountedConsumerApp(Protocol):
    """The ASGI app ``AsyncConsumer.as_asgi`` returns; channels sets both attributes on it."""

    consumer_class: type[GraphQLWSConsumer]
    consumer_initkwargs: dict[str, object]


def _is_mounted_consumer_app(app: object) -> TypeGuard[_MountedConsumerApp]:
    """Whether ``app`` carries the two attributes ``as_asgi`` sets on what it returns."""
    return isinstance(getattr(app, "consumer_class", None), type) and isinstance(
        getattr(app, "consumer_initkwargs", None),
        dict,
    )


def _ws_route_app(ws_router: URLRouter) -> object:
    """The first route's callback, whatever was mounted there."""
    route = ws_router.routes[0]
    assert isinstance(route, URLPattern)
    return route.callback


def _as_asgi_app(app: object) -> _MountedConsumerApp:
    """``app``, checked to be what ``AsyncConsumer.as_asgi`` returns."""
    assert _is_mounted_consumer_app(app)
    return app


def _mounted_ws_app(router: ProtocolTypeRouter) -> object:
    """The single WS route's callback, after asserting all three wrappers are in place."""
    ws_router = _ws_url_router(router)
    assert _route_patterns(ws_router) == [r"^graphql/?$"]
    return _ws_route_app(ws_router)


def _mounted_ws_callback(router: ProtocolTypeRouter) -> _MountedConsumerApp:
    """The single WS route's ``as_asgi`` app, after asserting all three wrappers are in place."""
    return _as_asgi_app(_mounted_ws_app(router))


def test_the_default_websocket_consumer_is_the_packages_revalidating_subclass() -> None:
    """The default mount is the package consumer.

    ``websocket_consumer_class=None`` selects ``consumers.py``'s revalidating
    subclass - a real ``GraphQLWSConsumer`` subclass that is NOT
    ``GraphQLWSConsumer`` itself (the bare upstream class, which the router
    mounts only when a consumer passes it explicitly) - and
    it is handed the exact schema object plus the default window of ``0.0``,
    which revalidates at every checkpoint.

    Fakeshop has no ``config/asgi.py`` or WebSocket mount (rungs 1-3). Live HTTP
    sibling: ``examples/fakeshop/test_query/test_transport_api.py``.
    """
    callback = _mounted_ws_callback(_router())

    assert issubclass(callback.consumer_class, GraphQLWSConsumer)
    assert callback.consumer_class is not GraphQLWSConsumer
    assert callback.consumer_initkwargs == {"schema": SCHEMA, "revalidation_window": 0.0}
    assert callback.consumer_initkwargs["schema"] is SCHEMA
    # Both protocol pre-hooks are in place, each one level below upstream's.
    attributes = ("graphql_transport_ws_handler_class", "graphql_ws_handler_class")
    installed = {
        attribute: require_class(read_attr(callback.consumer_class, attribute), object)
        for attribute in attributes
    }
    assert {
        attribute: (handler is getattr(GraphQLWSConsumer, attribute), handler.__mro__[1].__name__)
        for attribute, handler in installed.items()
    } == {
        "graphql_transport_ws_handler_class": (False, "BaseGraphQLTransportWSHandler"),
        "graphql_ws_handler_class": (False, "BaseGraphQLWSHandler"),
    }


def test_the_generated_consumer_installs_a_derived_websocket_adapter_class() -> None:
    """The outbound checkpoint is a CLASS seam.

    ``AsyncBaseHTTPView.run`` instantiates ``self.websocket_adapter_class(...)`` by
    name, per connection, so deriving one adapter and installing it on the
    generated consumer is a class-level extension - the same mechanism the two
    handler classes above already use. The alternative shapes are what this row
    exists to refuse: rebinding an adapter *instance* attribute after the fact
    (there is no seam that runs between the adapter's construction and its first
    frame), and mutating upstream's own class attribute (process-wide, and it would
    gate an injected consumer that opted out).

    Fakeshop has no ``config/asgi.py`` or WebSocket mount (rungs 1-3). Live HTTP
    sibling: ``examples/fakeshop/test_query/test_transport_api.py``.
    """
    upstream_consumer = GraphQLWSConsumer
    upstream_adapter = upstream_consumer.websocket_adapter_class
    consumer_class = _mounted_ws_callback(_router()).consumer_class
    installed = consumer_class.websocket_adapter_class

    assert isinstance(installed, type), installed
    assert isinstance(upstream_adapter, type), upstream_adapter
    assert issubclass(installed, upstream_adapter)
    assert installed is not upstream_adapter
    # Installed by the factory on the generated class, and overriding exactly the
    # one method both protocols funnel every frame through.
    assert "websocket_adapter_class" in vars(consumer_class)
    assert "send_json" in vars(installed)
    # Upstream's own attribute is untouched: nothing here monkeypatches a shared
    # class, so an injected consumer keeps upstream's adapter.
    assert upstream_consumer.websocket_adapter_class is upstream_adapter


def test_only_information_bearing_frames_reach_the_outbound_checkpoint() -> None:
    """The gated frame set is exactly the payload-carrying frames.

    The structural half of "connection-control frames retain upstream behavior".
    ``next`` / ``data`` carry results, and an operation-scoped ``error`` can still
    disclose schema, validation, extension, or consumer-authored detail - so all
    three are gated, and nothing else is. The control frames are named
    individually rather than left implied by the equality: ``ka`` in particular has
    no behavioral row, because the router exposes no ``keep_alive`` knob for the
    legacy protocol's keep-alive loop to be switched on with.

    Fakeshop has no ``config/asgi.py`` or WebSocket mount (rungs 1-3). Live HTTP
    sibling: ``examples/fakeshop/test_query/test_transport_api.py``.
    """
    gated = consumers_module._INFORMATION_BEARING_FRAME_TYPES
    assert gated == frozenset({"next", "data", "error"})
    control_frames = {
        "connection_ack",
        "connection_error",
        "complete",
        "ping",
        "pong",
        "ka",
    }
    assert control_frames & gated == set()


def test_an_injected_consumer_class_still_sits_inside_all_three_wrappers() -> None:
    """Spec-046 Decision 11: injection opts out of revalidation, not of the wrappers.

    ``DjangoWebSocketHostValidator``, ``AllowedHostsOriginValidator`` and
    ``AuthMiddlewareStack`` are applied by the ROUTER around whatever is injected,
    so the unwrap walk and the route pattern are identical to the default mount's -
    that structural guarantee is Decision 11's whole safety argument, and Decision
    19 is what makes its Host half real rather than nominal. The HTTP branch is
    unaffected. The behavioral half - a hostile ``Host`` and a hostile ``Origin``
    each denying an injected consumer's handshake - is
    ``test_an_injected_consumer_is_denied_by_both_handshake_boundaries``.

    Fakeshop has no ``config/asgi.py`` or WebSocket mount (rungs 1-3). Live HTTP
    sibling: ``examples/fakeshop/test_query/test_transport_api.py``.
    """

    class Injected(GraphQLWSConsumer):
        pass

    django_application = _RecordingDjangoApplication()
    router = _router(
        django_application=django_application,
        websocket_consumer_class=Injected,
    )

    callback = _mounted_ws_callback(router)
    assert callback.consumer_class is Injected
    # The window is the PACKAGE consumer's knob, so an injected class is mounted
    # through its own plain ``as_asgi(schema=schema)``.
    assert callback.consumer_initkwargs == {"schema": SCHEMA}
    assert router.application_mapping["http"] is django_application


async def _valid_asgi_application(_scope: object, _receive: object, _send: object) -> NoReturn:
    """Fail if a construction-only test invokes this callback.

    Use the same object in factory tests that check callback identity.
    """
    raise AssertionError("no row drives the injected ASGI application")


def test_an_injected_consumer_factory_is_called_with_the_schema_and_mounted() -> None:
    """Mount the returned callback by identity.

    The router calls ``factory(schema=schema)`` and mounts the async callable at
    the WebSocket route inside the existing middleware (spec-046 Decision 11).

    Fakeshop has no ``config/asgi.py`` or WebSocket mount (rungs 1-3). Live HTTP
    sibling: ``examples/fakeshop/test_query/test_transport_api.py``.
    """
    received: dict[str, object] = {}

    def factory(**kwargs: object) -> Callable[[object, object, object], Awaitable[None]]:
        received.update(kwargs)
        return _valid_asgi_application

    callback = _mounted_ws_app(_router(websocket_consumer_class=factory))

    assert callback is _valid_asgi_application
    assert inspect.iscoroutinefunction(callback)
    assert list(received) == ["schema"]
    assert received["schema"] is SCHEMA


@pytest.mark.parametrize(
    ("returned", "expected_tail"),
    [
        pytest.param(None, "NoneType None", id="none"),
        pytest.param(7, "int 7", id="non-callable-scalar"),
        pytest.param({"asgi": True}, "dict {'asgi': True}", id="mapping"),
        pytest.param(10**10000, "an unprintable int", id="int-too-large-to-render"),
    ],
)
def test_a_factory_returning_a_non_application_fails_at_construction(
    returned: object,
    expected_tail: str,
) -> None:
    """The factory's RESULT is validated before mounting.

    Unvalidated, a ``None`` or a scalar would reach Django's ``re_path``, whose
    ``TypeError`` ("view must be a callable or a list/tuple") mentions neither the seam
    nor the factory. The refusal names both the factory and the received value, which are
    the two things a migrant needs.

    The last row is a value whose ``repr`` cannot be rendered at all: CPython
    refuses to convert an integer of more than 4300 digits to a string, so an
    f-string tail would have raised ``ValueError`` from inside the rejection and
    replaced the promised ``ConfigurationError``. The message degrades to the
    type instead (``utils/introspection.py::describe``).

    Fakeshop has no ``config/asgi.py`` or WebSocket mount (rungs 1-3). Live HTTP
    sibling: ``examples/fakeshop/test_query/test_transport_api.py``.
    """

    def factory(*, schema: object) -> object:
        del schema  # the router passes schema= by keyword; this factory ignores it
        return returned

    with pytest.raises(ConfigurationError) as exc_info:
        _router(websocket_consumer_class=factory)

    message = str(exc_info.value)
    assert _FACTORY_CONTRACT_SUBSTRING in message
    assert "AllowedHostsOriginValidator" in message
    assert f"returned {expected_tail}" in message


@pytest.mark.parametrize(
    ("returned", "expected_tail"),
    [
        pytest.param(None, "NoneType None", id="none"),
        pytest.param(7, "int 7", id="non-callable-scalar"),
    ],
)
def test_a_consumer_subclass_whose_as_asgi_returns_a_non_application_fails_at_construction(
    returned: object,
    expected_tail: str,
) -> None:
    """A subclass is mounted through its own ``as_asgi``, and that result is validated too.

    A ``None`` or a scalar is refused like a factory's: a ``ConfigurationError`` naming the
    contract, the subclass's ``as_asgi`` and the value it returned, raised before Django's
    ``re_path`` could refuse the value with a route error that names neither.

    Fakeshop has no ``config/asgi.py`` or WebSocket mount (rungs 1-3). Live HTTP
    sibling: ``examples/fakeshop/test_query/test_transport_api.py``.
    """

    def _as_asgi(cls: object, **_initkwargs: object) -> object:
        del cls  # the mount under test needs no class state
        return returned

    # Built with ``type()`` so the deliberately broken ``as_asgi`` return is a runtime
    # shape, not a static override a checker must type against upstream's signature.
    broken_consumer = type(
        "_BrokenConsumer",
        (GraphQLWSConsumer,),
        {"as_asgi": classmethod(_as_asgi)},
    )

    with pytest.raises(ConfigurationError) as exc_info:
        _router(websocket_consumer_class=broken_consumer)

    message = str(exc_info.value)
    assert _FACTORY_CONTRACT_SUBSTRING in message
    assert "_BrokenConsumer'>> returned" in message
    assert f"returned {expected_tail}" in message


def test_a_consumer_subclass_whose_as_asgi_returns_a_coroutine_is_refused_and_closed() -> None:
    """An ``async def as_asgi`` override hands back a coroutine, refused and closed like a factory's.

    A coroutine is not an ASGI application, and dropping it un-awaited makes CPython emit an
    unraisable "never awaited" ``RuntimeWarning`` at an unrelated moment. One validation serves
    a factory and a subclass's ``as_asgi``, so the close holds for both.

    Fakeshop has no ``config/asgi.py`` or WebSocket mount (rungs 1-3). Live HTTP
    sibling: ``examples/fakeshop/test_query/test_transport_api.py``.
    """
    coroutines: list[CoroutineType[object, object, object]] = []

    async def _async_as_asgi() -> Callable[[object, object, object], Awaitable[None]]:
        return _valid_asgi_application

    def _as_asgi(cls: object, **_initkwargs: object) -> object:
        del cls  # the mount under test needs no class state
        coroutine = _async_as_asgi()
        coroutines.append(coroutine)
        return coroutine

    # ``type()`` again: the coroutine return is a runtime shape, not a static override.
    async_consumer = type(
        "_AsyncConsumer",
        (GraphQLWSConsumer,),
        {"as_asgi": classmethod(_as_asgi)},
    )

    with pytest.raises(ConfigurationError) as exc_info:
        _router(websocket_consumer_class=async_consumer)

    assert "returned coroutine" in str(exc_info.value)
    [refused] = coroutines
    assert refused.cr_frame is None, "the router must close the coroutine it refuses"


@pytest.mark.parametrize(
    ("returned", "expected_tail"),
    [
        pytest.param(
            GraphQLWSConsumer(schema=SCHEMA),
            "GraphQLWSConsumer <strawberry",
            id="graphql-consumer-instance",
        ),
        pytest.param(
            SyncConsumer(),
            "SyncConsumer <channels",
            id="other-channels-consumer-instance",
        ),
        pytest.param(GraphQLWSConsumer, "GraphQLWSConsumer <class", id="consumer-class"),
    ],
)
def test_a_factory_returning_a_consumer_is_refused_at_construction(
    returned: object,
    expected_tail: str,
) -> None:
    """A factory that returns a Channels consumer, instance or class, is refused at construction.

    One instance would serve every socket from one connection's state; the application
    ``as_asgi()`` returns builds one per connection.

    Fakeshop has no ``config/asgi.py`` or WebSocket mount (rungs 1-3). Live HTTP
    sibling: ``examples/fakeshop/test_query/test_transport_api.py``.
    """

    def factory(*, schema: object) -> object:
        del schema  # the router passes schema= by keyword; this factory ignores it
        return returned

    with pytest.raises(ConfigurationError) as exc_info:
        _router(websocket_consumer_class=factory)

    message = str(exc_info.value)
    assert _FACTORY_CONTRACT_SUBSTRING in message
    assert "one instance would serve every connection" in message
    assert f"returned {expected_tail}" in message


def test_a_subscripted_consumer_class_is_refused_at_construction() -> None:
    """``GraphQLWSConsumer[None, None]`` is no class at run time: calling it builds one instance.

    So the router takes it for a factory, and refuses the consumer instance it returns.
    """
    with pytest.raises(ConfigurationError) as exc_info:
        _router(websocket_consumer_class=GraphQLWSConsumer[None, None])

    message = str(exc_info.value)
    assert "one instance would serve every connection" in message
    assert "returned GraphQLWSConsumer <strawberry" in message


def test_the_application_a_factory_gets_from_as_asgi_is_mounted() -> None:
    """What ``as_asgi()`` returns is mounted by identity: it builds one consumer per connection."""
    application = GraphQLWSConsumer.as_asgi(schema=SCHEMA)

    def factory(*, schema: object) -> object:
        del schema  # the application is built above, so the row can compare identity
        return application

    assert _mounted_ws_app(_router(websocket_consumer_class=factory)) is application


def test_a_factory_returning_a_lazy_proxy_is_refused_unevaluated() -> None:
    """A lazy proxy is refused by its real class; deciding the refusal never evaluates it."""
    evaluated: list[object] = []

    def factory(*, schema: object) -> object:
        del schema  # the router passes schema= by keyword; this factory ignores it
        return SimpleLazyObject(lambda: evaluated.append(1))

    with pytest.raises(ConfigurationError) as exc_info:
        _router(websocket_consumer_class=factory)
    message = str(exc_info.value)
    assert "returned SimpleLazyObject <SimpleLazyObject:" in message
    assert _ASYNC_FACTORY_SUBSTRING not in message
    assert evaluated == []


def test_an_async_factory_is_rejected_and_the_refused_coroutine_is_closed() -> None:
    """A coroutine is not an ASGI application.

    An ``async def`` factory returns a coroutine object, which is not callable and
    can never serve a handshake. Two shapes are covered: the literal one (an
    ``async def`` passed straight in), and a synchronous wrapper
    that hands the SAME coroutine object to the router while keeping a reference
    to it - the only way a test can inspect what the router did with it.

    ``cr_frame is None`` is the proof that the router CLOSED the coroutine it
    refused. That is not a nicety: an un-awaited coroutine makes CPython emit an
    unraisable ``RuntimeWarning`` from the garbage collector at an unrelated
    moment, which is noise pointing at the package in a normal consumer process
    and a hard error under this suite's own ``-W error`` policy.

    Fakeshop has no ``config/asgi.py`` or WebSocket mount (rungs 1-3). Live HTTP
    sibling: ``examples/fakeshop/test_query/test_transport_api.py``.
    """

    async def async_factory(
        *,
        schema: object,
    ) -> Callable[[object, object, object], Awaitable[None]]:
        del schema  # the router passes schema= by keyword; this factory ignores it
        return _valid_asgi_application

    with pytest.raises(ConfigurationError) as exc_info:
        _router(websocket_consumer_class=async_factory)
    message = str(exc_info.value)
    assert _ASYNC_FACTORY_SUBSTRING in message
    assert "returned coroutine" in message

    coroutines: list[CoroutineType[object, object, object]] = []

    def wrapping_factory(
        *,
        schema: object,
    ) -> Coroutine[object, object, Callable[[object, object, object], Awaitable[None]]]:
        coroutine = async_factory(schema=schema)
        coroutines.append(coroutine)
        return coroutine

    with pytest.raises(ConfigurationError):
        _router(websocket_consumer_class=wrapping_factory)

    [refused] = coroutines
    assert refused.cr_frame is None, "the router must close the coroutine it refuses"


def test_a_factory_that_cannot_accept_the_schema_keyword_fails_at_construction() -> None:
    """The calling convention is a construction error too.

    ``factory(schema=schema)`` is the seam's one calling convention, so a factory
    that cannot bind it is a configuration error naming the convention, with the
    binding ``TypeError`` preserved as ``__cause__`` rather than surfacing bare.

    Fakeshop has no ``config/asgi.py`` or WebSocket mount (rungs 1-3). Live HTTP
    sibling: ``examples/fakeshop/test_query/test_transport_api.py``.
    """

    def factory() -> Callable[[object, object, object], Awaitable[None]]:
        return _valid_asgi_application

    with pytest.raises(ConfigurationError) as exc_info:
        _router(websocket_consumer_class=factory)

    message = str(exc_info.value)
    assert _FACTORY_CONTRACT_SUBSTRING in message
    assert _FACTORY_CONVENTION_SUBSTRING in message
    assert isinstance(exc_info.value.__cause__, TypeError)


def test_an_asgi_application_passed_where_a_factory_goes_fails_at_construction() -> None:
    """A mounted application is not a factory, whatever signature it reports.

    An ``as_asgi()`` application's own call takes ``(scope, receive, send)``, while
    ``inspect.signature`` reports its consumer class's ``schema`` parameter through
    ``__wrapped__``. Passing that application as ``websocket_consumer_class`` is the
    calling-convention mistake, refused at construction with the binding ``TypeError``
    as ``__cause__``; the factory spelling the refusal names, one returning
    ``as_asgi(schema=schema, ...)``, mounts that application with its initkwargs.

    Fakeshop has no ``config/asgi.py`` or WebSocket mount (rungs 1-3). Live HTTP
    sibling: ``examples/fakeshop/test_query/test_transport_api.py``.
    """
    consumer_class = GraphQLWSConsumer
    application = consumer_class.as_asgi(schema=SCHEMA, keep_alive=True)
    assert "schema" in inspect.signature(application).parameters

    with pytest.raises(ConfigurationError) as exc_info:
        _router(websocket_consumer_class=application)

    message = str(exc_info.value)
    assert _FACTORY_CONTRACT_SUBSTRING in message
    assert _FACTORY_CONVENTION_SUBSTRING in message
    assert isinstance(exc_info.value.__cause__, TypeError)

    def factory(*, schema: object) -> object:
        return consumer_class.as_asgi(schema=schema, keep_alive=True)

    mounted = _mounted_ws_callback(_router(websocket_consumer_class=factory))
    assert mounted.consumer_class is consumer_class
    assert mounted.consumer_initkwargs == {"schema": SCHEMA, "keep_alive": True}


def test_a_decorated_factory_is_judged_by_the_call_it_accepts() -> None:
    """A decorator that supplies what the wrapped function asks for makes a valid factory.

    ``functools.wraps`` leaves ``__wrapped__`` pointing at the inner function, whose
    signature the call never meets.
    """

    def mount(_schema: object, _keep_alive: float) -> object:
        return _valid_asgi_application

    @functools.wraps(mount)
    def factory(*, schema: object) -> object:
        return mount(schema, 30.0)

    assert _mounted_ws_app(_router(websocket_consumer_class=factory)) is _valid_asgi_application


def test_a_factory_annotated_with_a_checker_only_name_is_mounted(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """An annotation naming an ``if TYPE_CHECKING:`` import is no refusal.

    Python 3.14 evaluates annotations when the signature is read, through the hook replaced
    here, and the name is absent at run time. An older Python never calls it.
    """

    def factory(*, schema: object) -> object:
        del schema  # the router passes schema= by keyword; this factory ignores it
        return _valid_asgi_application

    def annotate(_format: int) -> dict[str, object]:
        raise NameError("name 'BaseSchema' is not defined")

    monkeypatch.setattr(factory, "__annotate__", annotate, raising=False)

    router = _router(websocket_consumer_class=factory)
    assert _mounted_ws_app(router) is _valid_asgi_application


def test_a_factory_that_raises_from_its_body_is_not_normalized() -> None:
    """Only the CONVENTION is normalized, never the body.

    The convention check binds the call with ``inspect.signature`` *before*
    invoking the factory, precisely so that a ``TypeError`` raised inside a
    correct factory's body stays a ``TypeError`` with its own traceback. Catching
    ``TypeError`` around the call instead would have collapsed a consumer bug into
    "your factory has the wrong signature", which is the wrong diagnosis.

    Fakeshop has no ``config/asgi.py`` or WebSocket mount (rungs 1-3). Live HTTP
    sibling: ``examples/fakeshop/test_query/test_transport_api.py``.
    """

    def factory(*, schema: object) -> NoReturn:
        del schema  # the router passes schema= by keyword; this factory ignores it
        raise TypeError("the factory's own bug")

    with pytest.raises(TypeError, match="the factory's own bug"):
        _router(websocket_consumer_class=factory)


def test_a_factory_whose_signature_cannot_be_read_is_judged_by_the_call() -> None:
    """An un-introspectable callable is not pre-rejected.

    ``inspect.signature`` raises for a callable it cannot describe (a C callable,
    or - as here - an object whose ``__signature__`` is not a signature). That is not
    evidence the call would fail, so the pre-check skips and the factory is
    judged by its result, which mounts normally.

    Fakeshop has no ``config/asgi.py`` or WebSocket mount (rungs 1-3). Live HTTP
    sibling: ``examples/fakeshop/test_query/test_transport_api.py``.
    """

    class _Unintrospectable:
        __signature__ = "not a signature"

        def __call__(
            self,
            **_kwargs: object,
        ) -> Callable[[object, object, object], Awaitable[None]]:
            return _valid_asgi_application

    callback = _mounted_ws_app(_router(websocket_consumer_class=_Unintrospectable()))

    assert callback is _valid_asgi_application


def test_a_factory_signature_descriptor_failure_propagates() -> None:
    """A consumer-defined ``__signature__`` descriptor's own exception propagates.

    A signature that cannot be read is a ``TypeError``, a ``ValueError``, or the
    ``NameError`` of an annotation that names nothing at run time. Anything else
    the descriptor raises is consumer behaviour and reaches the caller unchanged.

    Fakeshop has no ``config/asgi.py`` or WebSocket mount (rungs 1-3). Live HTTP
    sibling: ``examples/fakeshop/test_query/test_transport_api.py``.
    """

    class _BrokenSignature:
        @property
        def __signature__(self) -> inspect.Signature:
            raise RuntimeError("signature inspection exploded")

        def __call__(
            self,
            **_kwargs: object,
        ) -> Callable[[object, object, object], Awaitable[None]]:
            return _valid_asgi_application

    with pytest.raises(RuntimeError, match="signature inspection exploded"):
        _router(websocket_consumer_class=_BrokenSignature())


@pytest.mark.parametrize(
    "unusable",
    [
        pytest.param(dict, id="class-that-is-not-a-consumer"),
        pytest.param(ProtocolTypeRouter, id="unrelated-channels-class"),
        pytest.param(object(), id="non-callable-instance"),
        pytest.param(7, id="non-callable-scalar"),
    ],
)
def test_an_unusable_websocket_consumer_class_is_a_construction_error(unusable: object) -> None:
    """Spec-046 Decision 11: neither accepted shape, so ConfigurationError.

    A class that is not a ``GraphQLWSConsumer`` subclass must NOT be quietly
    routed into the factory branch (a class is callable, so the ordering is
    load-bearing), and a non-callable is not a factory. Both name the accepted
    shapes and the value received; the substrings are RE-TYPED.

    Fakeshop has no ``config/asgi.py`` or WebSocket mount (rungs 1-3). Live HTTP
    sibling: ``examples/fakeshop/test_query/test_transport_api.py``.
    """
    with pytest.raises(ConfigurationError) as exc_info:
        _router(websocket_consumer_class=unusable)

    message = str(exc_info.value)
    assert _UNUSABLE_CONSUMER_SUBSTRING in message
    assert "factory(schema=schema)" in message
    assert repr(unusable) in message


@pytest.mark.parametrize(
    "unusable",
    [
        pytest.param(-1.0, id="negative"),
        pytest.param(True, id="bool-is-not-a-number"),
        pytest.param("1.0", id="string"),
        pytest.param(float("nan"), id="nan"),
        pytest.param(float("inf"), id="inf"),
        pytest.param(10**10000, id="int-with-no-float-image"),
        pytest.param(-(10**10000), id="negative-int-with-no-float-image"),
    ],
)
def test_the_revalidation_window_rejects_unusable_values(unusable: object) -> None:
    """Spec-046 Decision 11: the window's construction-time domain.

    ``bool`` is rejected because the gate admits the built-in ``int`` and
    ``float`` exactly - ``bool`` is a subclass of ``int``, so an ``isinstance``
    gate would have let it through - and
    both non-finite values are rejected because neither is a usable number of
    seconds: ``nan`` loses every comparison, so it would silently never expire
    and never say why, and ``inf`` is a saturation sentinel rather than a value a
    deployment chose. Note what that reasoning does NOT claim - a ceiling; the
    sibling row below accepts a finite but astronomical window on purpose. The
    failure is ``ConfigurationError`` at construction, never a per-operation
    surprise.

    The two huge-integer rows cover the enormous-window case. An ``int``
    with no ``float`` image passes every ``isinstance`` check, so a validator
    handing it to ``math.isfinite`` would escape the typed boundary with a raw
    ``OverflowError``, and rendering it into the rejection would raise
    ``ValueError`` from CPython's 4300-digit integer-to-string guard. Both arms
    are inside the boundary, and the negative twin pins the ``value < 0`` arm the
    same way.

    Fakeshop has no ``config/asgi.py`` or WebSocket mount (rungs 1-3). Live HTTP
    sibling: ``examples/fakeshop/test_query/test_transport_api.py``.
    """
    with pytest.raises(ConfigurationError, match="websocket_revalidation_window"):
        _router(websocket_revalidation_window=unusable)


def test_the_huge_window_rejection_chains_its_cause_and_still_renders() -> None:
    """The enormous-window rejection is complete, not just typed.

    Two properties the parametrized rejection row's ``pytest.raises`` cannot
    infer: the ``OverflowError`` that detected the value survives as ``__cause__``
    (so the
    traceback still says *why* the number is unusable), and the message renders at
    all - the value degrades to its type instead of raising ``ValueError`` while
    the rejection is being formatted.

    Fakeshop has no ``config/asgi.py`` or WebSocket mount (rungs 1-3). Live HTTP
    sibling: ``examples/fakeshop/test_query/test_transport_api.py``.
    """
    with pytest.raises(ConfigurationError) as exc_info:
        _router(websocket_revalidation_window=10**10000)

    assert isinstance(exc_info.value.__cause__, OverflowError)
    assert "an unprintable int" in str(exc_info.value)


class _HostileFloat(float):
    """A ``float`` whose conversion raises - the numeric dunder is overridable."""

    @override
    def __float__(self) -> float:
        raise RuntimeError("hostile conversion")


class _WellBehavedInt(int):
    """An ``int`` subclass that behaves perfectly and is still not an ``int``."""


@pytest.mark.parametrize(
    "subclass_value",
    [
        pytest.param(_HostileFloat(1.0), id="float-subclass-whose-conversion-raises"),
        pytest.param(_WellBehavedInt(30), id="well-behaved-int-subclass"),
    ],
)
def test_the_revalidation_window_admits_the_builtin_numbers_exactly(subclass_value: float) -> None:
    """The window's type gate is exact: a subclass of ``int`` or ``float`` is not one.

    A subclass may override ``__float__``, so admitting one would run consumer
    code inside the validator and let a raw exception replace the typed
    ``ConfigurationError`` the construction boundary promises. The well-behaved
    row states the resulting contract without hedging: the rejection is about the
    TYPE, not about whether a particular instance happens to misbehave, because
    only the type is knowable before the conversion runs.

    Fakeshop has no ``config/asgi.py`` or WebSocket mount (rungs 1-3). Live HTTP
    sibling: ``examples/fakeshop/test_query/test_transport_api.py``.
    """
    with pytest.raises(ConfigurationError, match="websocket_revalidation_window"):
        _router(websocket_revalidation_window=subclass_value)


@pytest.mark.parametrize(
    ("accepted", "expected"),
    [
        pytest.param(0, 0.0, id="int-zero-is-coerced"),
        pytest.param(0.0, 0.0, id="explicit-default"),
        pytest.param(30, 30.0, id="int-seconds-are-coerced"),
        pytest.param(2.5, 2.5, id="fractional-seconds"),
        pytest.param(10**300, 1e300, id="astronomical-int-with-a-float-image"),
        pytest.param(1e308, 1e308, id="largest-order-of-magnitude-float"),
    ],
)
def test_the_revalidation_window_accepts_and_coerces_numbers(
    accepted: float,
    expected: float,
) -> None:
    """The accepted half, including the int -> float coercion.

    The consumer receives a ``float`` whatever the caller passed, so the window
    comparison never mixes numeric types.

    The last two rows are the honest boundary of the rejection above. A
    ``1e300``-second window is operationally "never revalidate
    again", and it is **accepted**: the package rejects values it cannot *use*, not
    values it disapproves of, and it imposes no ceiling for the same reason it
    imposes no maximum connection lifetime (spec-046 Decision 12) - there is no correct
    default and any constant would be invented rather than derived. They also mark
    where ``int`` stops having a ``float`` image: these convert, and the
    ``10**10000`` row above does not, which is the whole distinction the guarded
    ``float()`` step exists to draw.

    Fakeshop has no ``config/asgi.py`` or WebSocket mount (rungs 1-3). Live HTTP
    sibling: ``examples/fakeshop/test_query/test_transport_api.py``.
    """
    callback = _mounted_ws_callback(_router(websocket_revalidation_window=accepted))

    window = callback.consumer_initkwargs["revalidation_window"]
    assert window == expected
    assert isinstance(window, float)


def test_injecting_a_consumer_class_with_a_window_is_a_construction_error() -> None:
    """Spec-046 Decision 11: a knob that does nothing is worse than an error.

    The window configures the PACKAGE consumer, so a positive value alongside an
    injected class is rejected instead of silently ignored. An explicit ``0.0``
    stays legal - it configures nothing either way - which is the corner that
    keeps the rule about the window's EFFECT rather than about its presence.

    Fakeshop has no ``config/asgi.py`` or WebSocket mount (rungs 1-3). Live HTTP
    sibling: ``examples/fakeshop/test_query/test_transport_api.py``.
    """

    class Injected(GraphQLWSConsumer):
        pass

    with pytest.raises(ConfigurationError) as exc_info:
        _router(websocket_consumer_class=Injected, websocket_revalidation_window=5.0)
    assert _WINDOW_WITH_CLASS_SUBSTRING in str(exc_info.value)

    router = _router(websocket_consumer_class=Injected, websocket_revalidation_window=0.0)
    assert _mounted_ws_callback(router).consumer_class is Injected


def test_the_websocket_options_are_keyword_only() -> None:
    """The three WebSocket options are keyword-only, with their documented defaults.

    ``schema`` and ``django_application`` stay positional-or-keyword, in that order.

    Fakeshop has no ``config/asgi.py`` or WebSocket mount (rungs 1-3). Live HTTP
    sibling: ``examples/fakeshop/test_query/test_transport_api.py``.
    """
    parameters = inspect.signature(_router_class().__init__).parameters

    keyword_only = {
        "websocket_url_pattern": r"^graphql/?$",
        "websocket_consumer_class": None,
        "websocket_revalidation_window": 0.0,
    }
    assert {
        name: (parameters[name].kind, read_attr(parameters[name], "default"))
        for name in keyword_only
    } == {
        name: (inspect.Parameter.KEYWORD_ONLY, default) for name, default in keyword_only.items()
    }
    # The two required transport arguments stay positional-or-keyword, in order.
    positional = [
        name
        for name, parameter in parameters.items()
        if parameter.kind is inspect.Parameter.POSITIONAL_OR_KEYWORD
    ]
    assert positional == ["self", "schema", "django_application"]


# ---------------------------------------------------------------------------
# Channels-present: execution through communicators
# ---------------------------------------------------------------------------


# The communicator tests carry ``django_db``: the WebSocket branch's
# ``AuthMiddlewareStack`` is DB-coupled (``get_user`` rides
# ``database_sync_to_async``), and Channels' consumer dispatch runs
# ``aclose_old_connections()`` outside the windows ``channels.testing``
# no-op-patches - under pytest-django's blocker an unmarked test would trip
# ``Database access not allowed`` whenever another test's executor-thread
# connection lingers (in-memory sqlite ``close()`` is a no-op).


@pytest.mark.django_db(transaction=True)
async def test_http_branch_delegates_every_path_to_the_supplied_application() -> None:
    """Spec-046 Decision 13: HTTP is delegation, for GraphQL paths too.

    Both a well-formed GraphQL POST at ``/graphql`` and an unrelated
    ``/admin/login/`` GET reach the supplied application, which records each path and answers its
    own ``418``. No package route intercepts either - which is the whole content
    of Decision 2 on the HTTP side.

    Fakeshop has no ``config/asgi.py`` and does not mount this router, so rungs
    1-3 cannot observe ``ProtocolTypeRouter`` HTTP dispatch. Live HTTP sibling:
    ``examples/fakeshop/test_query/test_transport_api.py``
    (``test_routing_policy_is_djangos_urlconf_not_the_routers``,
    ``test_the_package_view_serves_an_ordinary_graphql_response``).
    """
    django_application = _RecordingDjangoApplication()
    router = _router(django_application=django_application)

    graphql_response = await _graphql_post(router, "{ ping }").get_response(timeout=10)
    assert "status" in graphql_response
    assert "body" in graphql_response
    assert graphql_response["status"] == 418
    assert graphql_response["body"] == b"django-application"

    other = HttpCommunicator(router, "GET", "/admin/login/")
    other_response = await other.get_response(timeout=10)
    assert "status" in other_response
    assert other_response["status"] == 418

    assert django_application.paths == ["/graphql", "/admin/login/"]


@pytest.mark.parametrize("path", ["/graphql", "/graphql/"], ids=["bare", "trailing-slash"])
@pytest.mark.django_db(transaction=True)
async def test_default_websocket_url_pattern_admits_the_bare_and_trailing_slash_paths(
    path: str,
) -> None:
    """Spec-046 Decision 4, behavioral half: the default pattern admits its two spellings.

    ``r"^graphql/?$"`` with Channels' leading-slash strip reaches the consumer for
    ``/graphql`` and ``/graphql/``. Every extension of the path is refused by
    ``test_default_websocket_url_pattern_matches_exactly``.

    Fakeshop has no ``config/asgi.py`` or WebSocket mount (rungs 1-3). Live HTTP
    sibling: ``examples/fakeshop/test_query/test_transport_api.py``.
    """
    router = _router()
    communicator = WebsocketCommunicator(
        router,
        path,
        headers=[(b"host", b"testserver"), (b"origin", b"http://testserver")],
        subprotocols=["graphql-transport-ws"],
    )
    handshake = await communicator.connect(timeout=10)
    await communicator.disconnect()

    assert handshake == (True, "graphql-transport-ws")


async def _channels_no_route_message(path: str) -> str:
    """The refusal Channels' own ``URLRouter`` raises when no route matches ``path``."""

    async def _unreceived() -> ASGIReceiveEvent:
        raise AssertionError(path)

    async def _unsent(_event: ASGISendEvent) -> None:
        raise AssertionError(path)

    scope = websocket_scope()
    scope["path"] = path
    try:
        await URLRouter([])(scope, _unreceived, _unsent)
    except ValueError as refused:
        return str(refused)
    raise AssertionError(path)


@pytest.mark.parametrize(
    "path",
    ["/graphql-admin", "/graphqlanything", "/graphql/extra"],
    ids=["suffix-extension", "prefix-extension", "path-extension"],
)
@pytest.mark.django_db(transaction=True)
async def test_default_websocket_url_pattern_matches_exactly(path: str) -> None:
    """Spec-046 Decision 4, behavioral half: the default pattern is exact.

    ``r"^graphql/?$"`` is anchored at both ends, so every extension of the path
    raises out of the ``URLRouter`` the ``ValueError`` Channels' own router raises for
    a path no route matches, read from an empty ``URLRouter``. The reject
    direction uses ``send_input`` + ``wait()`` rather than ``connect()``:
    ``connect()`` would sit out its whole timeout before re-raising the application
    task's exception. The admitted spellings are
    ``test_default_websocket_url_pattern_admits_the_bare_and_trailing_slash_paths``.

    Fakeshop has no ``config/asgi.py`` or WebSocket mount (rungs 1-3). Live HTTP
    sibling: ``examples/fakeshop/test_query/test_transport_api.py``.
    """
    router = _router()
    communicator = WebsocketCommunicator(
        router,
        path,
        headers=[(b"host", b"testserver"), (b"origin", b"http://testserver")],
        subprotocols=["graphql-transport-ws"],
    )
    message = await _channels_no_route_message(path)
    await communicator.send_input({"type": "websocket.connect"})
    with pytest.raises(ValueError, match=rf"\A{re.escape(message)}\Z") as excinfo:
        await communicator.wait(timeout=10)

    assert excinfo.type is ValueError


@pytest.mark.django_db(transaction=True)
async def test_schema_object_passes_through_unchanged_with_extensions_intact() -> None:
    """Spec-046 Decision 13: the consumer holds the exact schema; extensions execute.

    The transport is the WebSocket branch: the package composes no HTTP
    consumer to interrogate, so the structural half reads the
    WebSocket consumer's ``initkwargs`` and the execution half drives the
    operation over the WebSocket branch. Still the async-safe shape (no ORM, no
    ``DjangoType``): a recording Strawberry extension fires through the router.

    Fakeshop has no ``config/asgi.py`` or WebSocket mount (rungs 1-3). Live HTTP
    sibling: ``examples/fakeshop/test_query/test_transport_api.py``.
    """
    fired: list[str] = []

    class RecordingExtension(SchemaExtension):
        @override
        def on_operation(self) -> Iterator[None]:
            fired.append("operation")
            yield

    recording_schema = strawberry.Schema(query=Query, extensions=[RecordingExtension])
    router = _router(recording_schema)

    ws_router = _ws_url_router(router)
    assert _as_asgi_app(_ws_route_app(ws_router)).consumer_initkwargs["schema"] is recording_schema

    data = await _ws_graphql_data(router, "{ ping }")
    assert data == {"ping": "pong"}
    assert fired == ["operation"]


# ---------------------------------------------------------------------------
# Channels-present: the WebSocket Host boundary (spec-046 Decision 19).
# Channels'
# ``OriginValidator.__call__`` reads the ``Origin`` header and nothing else, so it
# admits an allowed ``Origin`` with a hostile ``Host``. An injected consumer cannot
# escape either check. These rows own the Host half of that promise, and they prove it
# by DELEGATION to Django rather than by re-asserting a matching algorithm.
# ---------------------------------------------------------------------------

#: Channels' ``WebsocketDenier`` closes with the default ``1000``, and BOTH
#: handshake denials go through it - a refused ``Host`` is byte-identical on the
#: wire to a refused ``Origin``, which is why the package's validator reuses
#: Channels' consumer instead of closing the socket itself. RE-TYPED rather than
#: imported, the discipline every constant at the top of this module follows.
_DENIED_HANDSHAKE_CLOSE_CODE = 1000

#: The ``META`` keys ``HttpRequest._get_raw_host`` and ``get_port`` read for a request
#: carrying no ``X-Forwarded-Port``: the slice of Django's adapter output the
#: key-for-key row compares.
_HOST_META_KEYS = frozenset(
    {
        "HTTP_HOST",
        "HTTP_X_FORWARDED_HOST",
        "SERVER_NAME",
        "SERVER_PORT",
    },
)

#: Every header the Host request may carry, in ``HttpRequest.headers`` spelling.
#: RE-TYPED rather than derived from ``consumers.py::_HOST_HEADER_NAMES``, so a filter
#: that started passing a third header fails a test instead of widening the
#: expectation along with itself.
_HOST_HEADERS = frozenset({"Host", "X-Forwarded-Host"})

#: A ``Host`` whose bytes are decodable as Latin-1 and NOT as UTF-8: ``0xe9`` alone
#: is a valid Latin-1 ``e-acute`` and an invalid UTF-8 sequence. That asymmetry is
#: what makes the projection's codec observable at all - every other header value in
#: this module is pure ASCII, where the two codecs agree.
_LATIN_1_ONLY_HOST_BYTES = b"caf\xe9.example"
_LATIN_1_ONLY_HOST = "caf\xe9.example"


def _django_http_host_verdict(
    *,
    host: str | None = None,
    forwarded_host: str | None = None,
    server: tuple[str, int] | None = None,
) -> str | None:
    """Ask DJANGO the same Host question over HTTP; return its host or ``None``.

    The oracle for every delegation row. A real ``WSGIRequest``, built by Django's
    own ``RequestFactory``, answering the public ``HttpRequest.get_host()`` under
    whatever settings the calling row has overridden - never a second expectation
    typed out here. That distinction is the whole point of spec-046 Decision 19: a
    hand-written expectation would pass just as happily against a package-local
    reimplementation of ``ALLOWED_HOSTS`` matching, so it could not prove the
    package delegates. ``None`` means ``DisallowedHost``, i.e. "Django refuses this
    host", which is the exact condition the WebSocket validator turns into a denial.
    """
    headers: dict[str, str] = {}
    if host is not None:
        headers["host"] = host
    if forwarded_host is not None:
        headers["x-forwarded-host"] = forwarded_host
    factory = RequestFactory()
    if server is None:
        request = factory.get("/", headers=headers)
    else:
        request = factory.get(
            "/",
            headers=headers,
            SERVER_NAME=server[0],
            SERVER_PORT=str(server[1]),
        )
    try:
        return request.get_host()
    except DisallowedHost:
        return None


def _handshake_scope(
    headers: Iterable[tuple[bytes, bytes]],
    server: tuple[str, int] | None = None,
) -> WebSocketScope:
    """The handshake scope the Host projection reads.

    One scope builder feeding BOTH oracles below, so the projection and Django's own
    adapter can never be handed subtly different inputs.
    """
    return websocket_scope(headers, server)


def _http_scope_of(handshake: WebSocketScope) -> dict[str, object]:
    """The WHOLE ``handshake`` as the HTTP scope ``ASGIRequest.__init__`` demands.

    Every header, the query string and the client stay in, which is what separates
    the oracle's input from the production one: ``_host_validation_request`` hands the
    adapter a fresh scope holding only the Host headers and ``server``. The
    handshake's ``"ws"`` scheme becomes ``"http"``, the scheme an HTTP scope carries.
    """
    return {
        **handshake,
        "type": "http",
        "scheme": "http",
        "method": "GET",
    }


def _django_asgi_host_meta(
    headers: Iterable[tuple[bytes, bytes]],
    server: tuple[str, int] | None = None,
) -> dict[str, object]:
    """Ask DJANGO's own ASGI adapter what Host ``META`` the WHOLE handshake produces.

    The ``META`` oracle, standing beside ``_django_http_host_verdict``'s *verdict*
    oracle. ``consumers.py::_host_validation_request`` builds the same adapter over a
    fresh scope it filters down to the Host headers and ``server``; this one builds it
    over everything the handshake carries. The two agree on these keys only if the
    filter keeps every Host input the adapter would read from the same bytes, so
    the comparison proves the package's half, never the adapter against itself.

    Narrowed to ``_HOST_META_KEYS`` because the unfiltered adapter also projects the
    request line, the cookie header, ``REMOTE_ADDR`` and every other header.
    """
    meta: dict[str, object] = ASGIRequest(
        _http_scope_of(_handshake_scope(headers, server)),
        BytesIO(),
    ).META
    return {key: value for key, value in meta.items() if key in _HOST_META_KEYS}


def _django_asgi_host_verdict(
    headers: Iterable[tuple[bytes, bytes]],
    server: tuple[str, int] | None = None,
) -> str | None:
    """Django's Host verdict for a handshake, with Django supplying the projection too.

    ``_django_http_host_verdict`` cannot express "this request carries no server
    information": ``RequestFactory`` unconditionally installs
    ``SERVER_NAME = "testserver"``, so its no-host leg silently answers a DIFFERENT
    question than the no-host-and-no-``server`` handshake. This oracle closes that
    hole by taking the ``META`` from Django's own ASGI adapter - including its
    ``"unknown"`` / ``"0"`` reconstruction - and asking the public
    ``HttpRequest.get_host()`` about it.

    Nothing from the package participates, which is what keeps it an oracle: the ONLY
    difference from the production path is where the four ``META`` keys came from, and
    that is precisely the thing under test.
    """
    request = HttpRequest()
    request.META.update(_django_asgi_host_meta(headers, server))
    try:
        return request.get_host()
    except DisallowedHost:
        return None


async def _ws_handshake(
    router: ProtocolTypeRouter,
    *,
    host: str | None = None,
    origin: str | None = None,
    extra_headers: Iterable[tuple[bytes, bytes]] = (),
    server: tuple[str, int] | None = None,
) -> tuple[bool, int | str | None]:
    """Drive ONE handshake through the router's WS branch; return ``(connected, detail)``.

    ``host`` / ``origin`` are spelled as optional str so a row can omit either
    header entirely (the missing-``Origin`` and no-host-header directions are both
    real cases), and ``server`` writes ``scope["server"]`` - the ASGI key Django's
    request adapter reads ``SERVER_NAME`` / ``SERVER_PORT`` from, which
    ``WebsocketCommunicator`` never synthesizes. Mutating ``communicator.scope``
    after construction is safe and deliberate: the communicator hands that very
    dict to the application, and nothing has run yet.
    """
    headers = list(extra_headers)
    if host is not None:
        headers.append((b"host", host.encode("latin1")))
    if origin is not None:
        headers.append((b"origin", origin.encode("latin1")))
    communicator = WebsocketCommunicator(
        router,
        "/graphql",
        headers=headers,
        subprotocols=[_TRANSPORT_WS],
    )
    if server is not None:
        communicator.scope["server"] = server
    try:
        return await communicator.connect(timeout=10)
    finally:
        await communicator.disconnect()


@pytest.mark.parametrize(
    ("headers", "server"),
    [
        pytest.param([(b"host", b"testserver")], ("testserver", 80), id="host-and-server"),
        pytest.param([(b"Host", b"testserver")], None, id="odd-cased-header-name"),
        pytest.param(
            [(b"host", b"a.example"), (b"host", b"b.example")],
            None,
            id="duplicate-host-headers",
        ),
        pytest.param([(b"x-forwarded-host", b"proxy.example")], None, id="forwarded-host-only"),
        pytest.param([(b"host", _LATIN_1_ONLY_HOST_BYTES)], None, id="latin-1-only-host-bytes"),
        pytest.param([], None, id="no-host-and-no-server"),
        pytest.param([], ("srv.example", 8000), id="server-only"),
        pytest.param(
            [(b"cookie", b"sessionid=x"), (b"origin", b"http://testserver")],
            None,
            id="only-headers-that-do-not-participate",
        ),
        pytest.param(
            [
                (b"x-forwarded-port", b"abc"),
                (b"x-forwarded-proto", b"https"),
                (b"x_forwarded_host", b"evil.example"),
            ],
            ("srv.example", 8000),
            id="forwarded-port-proto-and-underscore-spelling",
        ),
    ],
)
def test_the_host_projection_matches_djangos_asgi_adapter_key_for_key(
    headers: list[tuple[bytes, bytes]],
    server: tuple[str, int] | None,
) -> None:
    """Each input the Host request keeps, its own row.

    ``consumers.py::_host_validation_request`` hands Django's adapter a filtered
    copy of the handshake; ``_django_asgi_host_meta`` hands it the whole handshake.
    Equality on the Host keys proves the filter loses nothing, one input per param:

    - ``odd-cased-header-name`` - the case fold on the header name; without it an
      odd-cased ``Host`` never reaches the adapter.
    - ``duplicate-host-headers`` - every occurrence kept, in order, so the adapter's
      comma-join sees both and ambiguity fails closed.
    - ``forwarded-host-only`` - ``x-forwarded-host`` in the allowlist. Whether it WINS
      stays ``USE_X_FORWARDED_HOST``'s decision, made inside Django.
    - ``latin-1-only-host-bytes`` - the value passed as bytes, untouched.
    - ``no-host-and-no-server`` / ``server-only`` / ``host-and-server`` - the
      ``scope["server"]`` passthrough, including its absence.

    The headers assertion is the negative direction: the request carries no header
    beyond ``Host`` / ``X-Forwarded-Host``, so a filter that also let
    ``X-Forwarded-Port``, the ``SECURE_PROXY_SSL_HEADER`` header or an underscore
    spelling through fails here rather than silently widening a security boundary's
    input surface.

    WebSocket Host handshake is not the HTTP ``ALLOWED_HOSTS`` boundary. Live HTTP
    sibling: ``examples/fakeshop/test_query/test_transport_api.py``
    (``test_a_hostile_host_header_is_rejected_before_the_schema_runs``).
    """
    request = consumers_module._host_validation_request(_handshake_scope(headers, server))
    meta: dict[str, object] = request.META
    projected = {key: value for key, value in meta.items() if key in _HOST_META_KEYS}

    assert set(request.headers) <= _HOST_HEADERS, dict(request.headers)
    assert projected == _django_asgi_host_meta(headers, server)
    assert request.scheme == "http"


@pytest.mark.parametrize(
    ("extra_headers", "query_string"),
    [
        pytest.param(
            [(b"content-type", b"text/plain; charset*=nope''x")],
            b"",
            id="rfc-2231-content-type",
        ),
        pytest.param([(b"content-type", b"a" * 10_001)], b"", id="overlong-content-type"),
        pytest.param([], b"\xff", id="non-utf-8-query-string"),
    ],
)
def test_client_controlled_handshake_fields_never_reach_djangos_adapter(
    extra_headers: list[tuple[bytes, bytes]],
    query_string: bytes,
) -> None:
    """Fields Django's adapter parses eagerly stay out of the Host request.

    ``ASGIRequest.__init__`` parses ``Content-Type`` and decodes ``query_string`` as
    UTF-8 when it is built, and a crafted value raises ``BadRequest``, ``ValueError``
    or ``UnicodeDecodeError`` depending on the Django release. The validator turns
    only ``DisallowedHost`` into a denial, so any of those reaching the adapter would
    escape the Host boundary as a server error. Each row carries an allowed ``Host``
    and must still get Django's verdict for it, from a request holding nothing else.

    WebSocket Host handshake is not the HTTP ``ALLOWED_HOSTS`` boundary. Live HTTP
    sibling: ``examples/fakeshop/test_query/test_transport_api.py``
    (``test_a_hostile_host_header_is_rejected_before_the_schema_runs``).
    """
    scope = _handshake_scope([(b"host", b"testserver"), *extra_headers])
    scope["query_string"] = query_string

    request = consumers_module._host_validation_request(scope)

    assert request.get_host() == "testserver"
    assert set(request.headers) == {"Host"}
    assert request.META["QUERY_STRING"] == ""


@pytest.mark.django_db(transaction=True)
async def test_a_websocket_handshake_with_an_allowed_host_and_origin_connects() -> None:
    """The control for the host and origin denials: both allowed, the handshake connects.

    Without it, a router denying every handshake would satisfy
    ``test_the_websocket_host_and_origin_checks_are_independent``.

    WebSocket Host handshake is not the HTTP ``ALLOWED_HOSTS`` boundary. Live HTTP
    sibling: ``examples/fakeshop/test_query/test_transport_api.py``
    (``test_a_hostile_host_header_is_rejected_before_the_schema_runs``).
    """
    router = _router()

    assert await _ws_handshake(router, host="testserver", origin="http://testserver") == (
        True,
        _TRANSPORT_WS,
    )


@pytest.mark.parametrize(
    ("host", "origin"),
    [
        pytest.param("evil.example", "http://testserver", id="hostile-host"),
        pytest.param("testserver", "http://evil.example.com", id="hostile-origin"),
        pytest.param("testserver", None, id="missing-origin"),
        pytest.param("evil.example", "http://evil.example.com", id="both-hostile"),
    ],
)
@pytest.mark.django_db(transaction=True)
async def test_the_websocket_host_and_origin_checks_are_independent(
    host: str,
    origin: str | None,
) -> None:
    """An allowed ``Origin`` never stands in for an allowed ``Host``.

    An allowed ``Origin`` with a hostile ``Host`` is the row ``OriginValidator``
    alone cannot refuse (spec-046 Decision 19): it loops the scope headers for
    ``b"origin"`` and never looks at ``Host``, so the handshake would connect. Its
    converse (allowed ``Host``, hostile or missing ``Origin``) is here too, so
    neither check can be shown to be doing the other's work - passing one never
    substitutes for passing the other. The both-allowed control is
    ``test_a_websocket_handshake_with_an_allowed_host_and_origin_connects``.

    The denial's shape is asserted as well as its existence: every refusal closes
    with the SAME code, because both validators deny through Channels'
    ``WebsocketDenier``. A ``Host`` refusal is therefore indistinguishable on the
    wire from an ``Origin`` refusal, which is the non-disclosure property the
    package gets for free by reusing Channels' consumer.

    WebSocket Host handshake is not the HTTP ``ALLOWED_HOSTS`` boundary. Live HTTP
    sibling: ``examples/fakeshop/test_query/test_transport_api.py``
    (``test_a_hostile_host_header_is_rejected_before_the_schema_runs``).
    """
    router = _router()

    assert await _ws_handshake(router, host=host, origin=origin) == (
        False,
        _DENIED_HANDSHAKE_CLOSE_CODE,
    )


@pytest.mark.django_db(transaction=True)
async def test_a_websocket_host_denial_is_logged_where_django_logs_the_http_one(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """A refused ``Host`` is recorded on ``django.security.DisallowedHost``.

    Django reports the same refusal on HTTP through that logger at ``ERROR``, with
    the exception's message and the exception attached, so a deployment that
    already routes or silences it covers the handshake with no new configuration.
    The record is server-side only: the close still matches an ``Origin`` refusal
    byte for byte. The handshakes that must not write the record are
    ``test_a_websocket_handshake_the_host_check_admits_logs_no_host_denial``.

    WebSocket Host handshake is not the HTTP ``ALLOWED_HOSTS`` boundary. Live HTTP
    sibling: ``examples/fakeshop/test_query/test_transport_api.py``
    (``test_a_hostile_host_header_is_rejected_before_the_schema_runs``).
    """
    router = _router()
    with caplog.at_level(logging.ERROR, logger="django.security.DisallowedHost"):
        handshake = await _ws_handshake(router, host="evil.example", origin="http://testserver")

    records = [r for r in caplog.records if r.name == "django.security.DisallowedHost"]
    assert handshake == (False, _DENIED_HANDSHAKE_CLOSE_CODE)
    assert len(records) == 1
    (record,) = records
    assert record.levelno == logging.ERROR
    assert record.exc_info is not None
    assert isinstance(record.exc_info[1], DisallowedHost)
    assert record.getMessage() == str(record.exc_info[1])
    assert "evil.example" in record.getMessage()


@pytest.mark.parametrize(
    ("host", "origin"),
    [
        pytest.param("testserver", "http://testserver", id="both-allowed"),
        pytest.param("testserver", "http://evil.example.com", id="hostile-origin"),
    ],
)
@pytest.mark.django_db(transaction=True)
async def test_a_websocket_handshake_the_host_check_admits_logs_no_host_denial(
    caplog: pytest.LogCaptureFixture,
    host: str,
    origin: str,
) -> None:
    """An allowed handshake and an ``Origin`` refusal write nothing to ``DisallowedHost``.

    Neither reaches the ``DisallowedHost`` arm, so a record on either would mean the
    log is not tied to the Host decision. The refused-``Host`` record itself is
    ``test_a_websocket_host_denial_is_logged_where_django_logs_the_http_one``.

    WebSocket Host handshake is not the HTTP ``ALLOWED_HOSTS`` boundary. Live HTTP
    sibling: ``examples/fakeshop/test_query/test_transport_api.py``
    (``test_a_hostile_host_header_is_rejected_before_the_schema_runs``).
    """
    router = _router()
    with caplog.at_level(logging.ERROR, logger="django.security.DisallowedHost"):
        _ = await _ws_handshake(router, host=host, origin=origin)

    assert [r for r in caplog.records if r.name == "django.security.DisallowedHost"] == []


@pytest.mark.django_db(transaction=True)
async def test_an_allowed_origin_on_another_allowed_host_connects() -> None:
    """``Origin`` is Channels' decision alone, even when it names a host other than ``Host``.

    Under ``ALLOWED_HOSTS = [".example.com"]`` a page on ``app.example.com`` may open
    a socket to ``api.example.com``: Django admits the ``Host``, Channels'
    ``AllowedHostsOriginValidator`` admits the ``Origin``, and the package consumer
    answers upstream's own cross-origin hook (``is_websocket_origin_allowed``, asked
    only when ``Origin`` is not the raw ``Host`` header's origin) ``True`` rather than
    consulting a third list. The control leg keeps Channels' refusal live: a foreign
    origin is still denied before any consumer exists.

    WebSocket Host handshake is not the HTTP ``ALLOWED_HOSTS`` boundary. Live HTTP
    sibling: ``examples/fakeshop/test_query/test_transport_api.py``
    (``test_a_hostile_host_header_is_rejected_before_the_schema_runs``).
    """
    with override_settings(ALLOWED_HOSTS=[".example.com"]):
        router = _router()
        connected, detail = await _ws_handshake(
            router,
            host="api.example.com",
            origin="http://app.example.com",
        )
        refused, refused_detail = await _ws_handshake(
            router,
            host="api.example.com",
            origin="http://evil.example",
        )

    assert (connected, detail) == (True, _TRANSPORT_WS)
    assert (refused, refused_detail) == (False, _DENIED_HANDSHAKE_CLOSE_CODE)


@pytest.mark.parametrize(
    ("allowed_hosts", "host", "origin"),
    [
        pytest.param(["*"], "anything.example", "http://anything.example", id="wildcard"),
        pytest.param([".example.com"], "api.example.com", "http://api.example.com", id="dot"),
        pytest.param(["testserver"], "testserver:8000", "http://testserver:8000", id="port"),
        pytest.param(["[::1]"], "[::1]", "http://[::1]", id="ipv6"),
        pytest.param(["example.com"], "example.com.", "http://example.com", id="trailing-dot"),
        pytest.param(["testserver"], "bad_host", "http://testserver", id="malformed"),
        pytest.param(["testserver"], "", "http://testserver", id="empty"),
    ],
)
@pytest.mark.django_db(transaction=True)
async def test_django_owns_the_websocket_host_matching(
    allowed_hosts: list[str],
    host: str,
    origin: str,
) -> None:
    """The verdict IS Django's verdict, asserted by delegation.

    Wildcards, leading-dot subdomain patterns, an explicit port, an IPv6 literal, a
    trailing dot, an underscore that RFC 1034/1035 forbids, and an empty header -
    seven behaviors the package would otherwise have had to implement, and
    implement identically to Django forever. None of them is asserted against a
    hardcoded expectation: each row asks ``HttpRequest.get_host()`` the same
    question over HTTP and requires the socket to agree. A future edit that
    "optimizes" the projection into a hostname comparison fails here even if its
    author's own expectation is internally consistent.

    The ``Origin`` of each row is chosen to PASS, so the only variable is the Host
    decision. ``AllowedHostsOriginValidator`` reads ``ALLOWED_HOSTS`` at
    CONSTRUCTION, so the router is built inside the override.

    WebSocket Host handshake is not the HTTP ``ALLOWED_HOSTS`` boundary. Live HTTP
    sibling: ``examples/fakeshop/test_query/test_transport_api.py``
    (``test_a_hostile_host_header_is_rejected_before_the_schema_runs``).
    """
    with override_settings(ALLOWED_HOSTS=allowed_hosts):
        router = _router()
        connected, _detail = await _ws_handshake(router, host=host, origin=origin)
        django_verdict = _django_http_host_verdict(host=host)

    assert connected is (django_verdict is not None)


@pytest.mark.django_db(transaction=True)
async def test_the_debug_localhost_default_matches_djangos_own_websocket_side() -> None:
    """``DEBUG`` + empty ``ALLOWED_HOSTS`` is Django's decision too.

    The one arm of ``get_host()`` that consults a setting other than
    ``ALLOWED_HOSTS``, and the shape fakeshop itself ships (``DEBUG = True``,
    ``ALLOWED_HOSTS = []``). Delegating means the package neither knows nor spells
    Django's ``[".localhost", "127.0.0.1", "[::1]"]`` default - note it is not even
    the same list Channels uses for origins - and a hostile host is still refused
    under ``DEBUG``, which is what stops "development convenience" from reading as
    "no boundary".

    WebSocket Host handshake is not the HTTP ``ALLOWED_HOSTS`` boundary. Live HTTP
    sibling: ``examples/fakeshop/test_query/test_transport_api.py``
    (``test_a_hostile_host_header_is_rejected_before_the_schema_runs``).
    """
    with override_settings(DEBUG=True, ALLOWED_HOSTS=[]):
        router = _router()
        allowed, _ = await _ws_handshake(router, host="localhost", origin="http://localhost")
        hostile, _ = await _ws_handshake(router, host="evil.example", origin="http://localhost")

        assert allowed is (_django_http_host_verdict(host="localhost") is not None)
        assert hostile is (_django_http_host_verdict(host="evil.example") is not None)

    assert allowed is True
    assert hostile is False


@pytest.mark.django_db(transaction=True)
async def test_duplicate_host_headers_fail_closed_in_djangos_comma_joined_form() -> None:
    """Ambiguity fails closed, in Django's own comma-joined form.

    Two ``Host`` headers are not a host, and the projection must not silently pick
    one. The joined form is not invented here either: Django's ASGI request adapter
    reduces duplicate headers with ``",".join(...)``, and this row reads that
    adapter's own ``META`` to prove the form matches before showing that Django
    refuses the joined value and that the socket is denied.

    Both duplicated values are ALLOWED on their own (``testserver`` is the one host
    this test environment permits), so nothing but the reduction can be producing the
    denial: a last-value-wins or first-value-wins projection connects here.

    WebSocket Host handshake is not the HTTP ``ALLOWED_HOSTS`` boundary. Live HTTP
    sibling: ``examples/fakeshop/test_query/test_transport_api.py``
    (``test_a_hostile_host_header_is_rejected_before_the_schema_runs``).
    """
    duplicated = [(b"host", b"testserver"), (b"host", b"testserver")]
    meta: dict[str, object] = ASGIRequest(
        _http_scope_of(_handshake_scope(duplicated)),
        BytesIO(),
    ).META
    joined = meta["HTTP_HOST"]
    assert joined == "testserver,testserver"
    assert isinstance(joined, str)
    assert _django_http_host_verdict(host=joined) is None
    assert _django_http_host_verdict(host="testserver") is not None

    duplicate, _ = await _ws_handshake(
        _router(),
        origin="http://testserver",
        extra_headers=duplicated,
    )
    assert duplicate is False


@pytest.mark.django_db(transaction=True)
async def test_an_odd_cased_host_header_still_reaches_the_boundary() -> None:
    """Header-name casing is normalized, not trusted.

    Its own row rather than a tail on the duplicate-header row: casing
    normalization and duplicate reduction are two independent projection items,
    and one row cannot fail for two reasons and still say which.

    ASGI specifies lowercase header names, and Django's own adapter normalizes
    anyway. Dropping the case fold here does not raise or mismatch - the header
    simply never passes the Host header filter, the handshake falls through to the
    ``"unknown"`` reconstruction, and a perfectly legitimate client is refused. So
    the assertion is that this handshake CONNECTS.

    WebSocket Host handshake is not the HTTP ``ALLOWED_HOSTS`` boundary. Live HTTP
    sibling: ``examples/fakeshop/test_query/test_transport_api.py``
    (``test_a_hostile_host_header_is_rejected_before_the_schema_runs``).
    """
    odd_cased, detail = await _ws_handshake(
        _router(),
        origin="http://testserver",
        extra_headers=[(b"Host", b"testserver")],
    )

    assert odd_cased is True
    assert detail == _TRANSPORT_WS


@pytest.mark.django_db(transaction=True)
async def test_a_handshake_carrying_no_host_information_at_all_is_denied() -> None:
    """The fallback arm's verdict, pinned behaviorally.

    No ``Host``, no ``X-Forwarded-Host``, no ``scope["server"]`` - which is exactly
    what ``channels.testing.WebsocketCommunicator`` synthesizes by default, and what
    a non-conformant ASGI server can produce. A row that sends a ``Host`` and no
    ``server`` EXECUTES the adapter's ``"unknown"`` / ``"0"`` arm and CONSULTS none
    of it, because ``_get_raw_host`` answers from the header. That is statement
    coverage without behavioral coverage - the shape a fail-open expression hides
    in - so this row makes the fallback decide a verdict.

    The verdict is a denial, and it is Django's denial rather than the package's:
    ``"unknown"`` reconstructs to ``"unknown:0"`` (port ``0`` is not ``80``), which
    ``get_host()`` refuses under any ``ALLOWED_HOSTS`` that does not contain
    ``"unknown"`` or ``"*"``. Asserted against ``_django_asgi_host_verdict`` rather
    than the ``RequestFactory`` oracle every other delegation row uses, because that
    one CANNOT express this input: ``RequestFactory`` always installs
    ``SERVER_NAME = "testserver"``, so its no-host leg answers a different question.
    The control leg is what stops this from passing on a router that denies
    everything.

    WebSocket Host handshake is not the HTTP ``ALLOWED_HOSTS`` boundary. Live HTTP
    sibling: ``examples/fakeshop/test_query/test_transport_api.py``
    (``test_a_hostile_host_header_is_rejected_before_the_schema_runs``).
    """
    assert _django_asgi_host_verdict([]) is None

    router = _router()
    no_host_information, _ = await _ws_handshake(router, origin="http://testserver")
    control, detail = await _ws_handshake(router, host="testserver", origin="http://testserver")

    assert no_host_information is False
    assert (control, detail) == (True, _TRANSPORT_WS)


@pytest.mark.django_db(transaction=True)
async def test_a_latin_1_only_host_header_is_decoded_rather_than_crashing() -> None:
    r"""The transport codec, on the one input that shows it.

    ``b"caf\xe9.example"`` is valid Latin-1 and invalid UTF-8, so it is the only
    kind of value that can tell the projection's codec apart from a plausible
    alternative. Latin-1 is Django's and Channels' ASGI transport convention
    (``ASGIRequest.__init__`` and ``OriginValidator`` both use it), and the
    consequence of getting it wrong is not a different verdict but a raised
    ``UnicodeDecodeError`` - which the validator deliberately does NOT convert into a
    denial - only a disallowed host becomes one - so the handshake would fail with
    a traceback out of the ASGI application instead of a verdict.

    The verdict itself is a denial either way, because ``split_domain_port``'s
    ``host_validation_re`` admits only ``[a-z0-9.-]`` - so this row's subject is that
    the boundary reached a DECISION at all, agreeing with Django's HTTP answer for
    the same decoded value.

    WebSocket Host handshake is not the HTTP ``ALLOWED_HOSTS`` boundary. Live HTTP
    sibling: ``examples/fakeshop/test_query/test_transport_api.py``
    (``test_a_hostile_host_header_is_rejected_before_the_schema_runs``).
    """
    assert _django_http_host_verdict(host=_LATIN_1_ONLY_HOST) is None

    denied, detail = await _ws_handshake(
        _router(),
        origin="http://testserver",
        extra_headers=[(b"host", _LATIN_1_ONLY_HOST_BYTES)],
    )

    assert denied is False
    assert detail == _DENIED_HANDSHAKE_CLOSE_CODE


@pytest.mark.parametrize("use_x_forwarded_host", [True, False])
@pytest.mark.django_db(transaction=True)
async def test_x_forwarded_host_is_honoured_only_under_the_django_setting(
    *,
    use_x_forwarded_host: bool,
) -> None:
    """``USE_X_FORWARDED_HOST`` behaves identically to HTTP.

    ``X-Forwarded-Host`` is projected unconditionally and consulted only by
    ``HttpRequest._get_raw_host``, so the setting stays Django's decision and the
    WebSocket answer follows the HTTP one with no package-side branch. The row is
    built so the two headers DISAGREE - a hostile ``Host`` and an allowed
    ``X-Forwarded-Host`` - because that is the only shape in which the precedence
    is observable at all.

    Both assertions are load-bearing: the first is the delegation proof, the second
    rules out the degenerate case where the oracle and the socket agree because
    NEITHER honours the forwarded header.

    WebSocket Host handshake is not the HTTP ``ALLOWED_HOSTS`` boundary. Live HTTP
    sibling: ``examples/fakeshop/test_query/test_transport_api.py``
    (``test_a_hostile_host_header_is_rejected_before_the_schema_runs``).
    """
    with override_settings(
        ALLOWED_HOSTS=["testserver"],
        USE_X_FORWARDED_HOST=use_x_forwarded_host,
    ):
        router = _router()
        connected, _ = await _ws_handshake(
            router,
            host="evil.example",
            origin="http://testserver",
            extra_headers=[(b"x-forwarded-host", b"testserver")],
        )
        django_verdict = _django_http_host_verdict(
            host="evil.example",
            forwarded_host="testserver",
        )

    assert connected is (django_verdict is not None)
    assert connected is use_x_forwarded_host


@pytest.mark.django_db(transaction=True)
async def test_a_hostile_x_forwarded_host_is_refused_even_behind_an_allowed_host() -> None:
    """The forwarded header's DENY direction.

    The row above proves ``X-Forwarded-Host`` can rescue a hostile ``Host`` when the
    setting is on. This one proves the converse, which is the security-relevant half:
    with the setting on, an allowed ``Host`` does NOT rescue a hostile
    ``X-Forwarded-Host``, because ``_get_raw_host`` consults the forwarded value
    FIRST and never looks at the other. A projection that stopped collecting the
    forwarded key would connect here - the deny direction and the allow direction
    therefore fail independently, rather than the whole header resting on one row.

    WebSocket Host handshake is not the HTTP ``ALLOWED_HOSTS`` boundary. Live HTTP
    sibling: ``examples/fakeshop/test_query/test_transport_api.py``
    (``test_a_hostile_host_header_is_rejected_before_the_schema_runs``).
    """
    with override_settings(ALLOWED_HOSTS=["testserver"], USE_X_FORWARDED_HOST=True):
        router = _router()
        connected, detail = await _ws_handshake(
            router,
            host="testserver",
            origin="http://testserver",
            extra_headers=[(b"x-forwarded-host", b"evil.example")],
        )
        django_verdict = _django_http_host_verdict(
            host="testserver",
            forwarded_host="evil.example",
        )

    assert django_verdict is None
    assert connected is False
    assert detail == _DENIED_HANDSHAKE_CLOSE_CODE


@pytest.mark.django_db(transaction=True)
async def test_with_no_host_header_the_scope_server_supplies_djangos_fallback() -> None:
    """``scope["server"]`` is Django's normal no-host-header fallback.

    ``_get_raw_host``'s third option reconstructs the host from ``SERVER_NAME`` /
    ``SERVER_PORT``, so the Host request hands the ASGI ``server`` key to Django's
    request adapter, which supplies them - including its ``"unknown"`` / ``"0"``
    default for a scope with no ``server``. Without this the boundary would raise
    ``KeyError`` on a handshake that omits ``Host``, and an unexpected exception is
    deliberately NOT a denial - only a disallowed host becomes one - so the socket
    would fail with a traceback instead of a verdict.

    WebSocket Host handshake is not the HTTP ``ALLOWED_HOSTS`` boundary. Live HTTP
    sibling: ``examples/fakeshop/test_query/test_transport_api.py``
    (``test_a_hostile_host_header_is_rejected_before_the_schema_runs``).
    """
    with override_settings(ALLOWED_HOSTS=["fallback.example"]):
        router = _router()
        allowed, _ = await _ws_handshake(
            router,
            origin="http://fallback.example",
            server=("fallback.example", 80),
        )
        hostile, _ = await _ws_handshake(
            router,
            origin="http://fallback.example",
            server=("evil.example", 80),
        )

        assert allowed is (_django_http_host_verdict(server=("fallback.example", 80)) is not None)
        assert hostile is (_django_http_host_verdict(server=("evil.example", 80)) is not None)

    assert allowed is True
    assert hostile is False


@pytest.mark.django_db(transaction=True)
async def test_only_disallowed_host_becomes_a_websocket_denial(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """An unexpected exception propagates instead of being reported as a host.

    The worst available failure mode for a check whose whole value is that it
    rejects: a projection bug that denied every handshake would be
    indistinguishable from correct ``ALLOWED_HOSTS`` enforcement, so nobody would
    ever find it. Only ``DisallowedHost`` is normalized into a denial; everything
    else is left to surface out of the ASGI application.

    ``send_input`` + ``wait()`` rather than ``connect()``, the shape the
    no-route-found row already uses: ``connect()`` would sit out its whole timeout
    before re-raising the application task's exception.

    WebSocket Host handshake is not the HTTP ``ALLOWED_HOSTS`` boundary. Live HTTP
    sibling: ``examples/fakeshop/test_query/test_transport_api.py``
    (``test_a_hostile_host_header_is_rejected_before_the_schema_runs``).
    """
    router = _router()

    def exploding_projection(_scope: object) -> NoReturn:
        raise RuntimeError("projection bug")

    monkeypatch.setattr(consumers_module, "_host_validation_request", exploding_projection)
    communicator = WebsocketCommunicator(
        router,
        "/graphql",
        headers=[(b"host", b"testserver"), (b"origin", b"http://testserver")],
        subprotocols=[_TRANSPORT_WS],
    )
    await communicator.send_input({"type": "websocket.connect"})
    with pytest.raises(RuntimeError, match="projection bug"):
        await communicator.wait(timeout=10)


@pytest.mark.django_db(transaction=True)
async def test_a_non_conformant_header_shape_propagates_instead_of_denying() -> None:
    """The same contract, with nothing monkeypatched.

    The row above injects the failure; this one is the naturally occurring shape, and
    the two fail independently. ASGI requires ``scope["headers"]`` to be a sequence
    of ``(bytes, bytes)`` pairs, so a server that hands over ``str`` names is
    non-conformant - and the Host header filter's ``name.decode(...)`` raises
    ``AttributeError`` on it from inside the real production call, no patch involved.

    That must surface, not deny. Widening the ``except DisallowedHost`` to
    ``except Exception`` would turn every such handshake into a well-formed
    ``ALLOWED_HOSTS`` refusal, which is indistinguishable from the boundary working
    correctly - the one failure mode nobody would ever find. So the assertion is
    that the exception reaches the caller.

    WebSocket Host handshake is not the HTTP ``ALLOWED_HOSTS`` boundary. Live HTTP
    sibling: ``examples/fakeshop/test_query/test_transport_api.py``
    (``test_a_hostile_host_header_is_rejected_before_the_schema_runs``).
    """
    communicator = WebsocketCommunicator(
        _router(),
        "/graphql",
        # basedpyright: the str header pair is the hostile input under test; WebsocketCommunicator
        # types the parameter as Iterable[tuple[bytes, bytes]] | None
        headers=[("host", "testserver")],  # pyright: ignore[reportArgumentType]
        subprotocols=[_TRANSPORT_WS],
    )
    await communicator.send_input({"type": "websocket.connect"})
    with pytest.raises(AttributeError, match="decode"):
        await communicator.wait(timeout=10)


@pytest.mark.parametrize("subdomain", ["sub.localhost", "deep.sub.localhost"])
@pytest.mark.django_db(transaction=True)
async def test_the_debug_host_and_origin_defaults_diverge_on_a_localhost_subdomain(
    subdomain: str,
) -> None:
    """The one configuration where the two lists differ.

    ``DEBUG`` with an empty ``ALLOWED_HOSTS`` is the only case where either check
    consults a list other than ``ALLOWED_HOSTS``, and the two lists are NOT the same:
    Django's Host fallback is ``[".localhost", "127.0.0.1", "[::1]"]`` - dot-prefixed,
    so ``is_same_domain`` matches every subdomain at any depth - while
    ``AllowedHostsOriginValidator``'s is ``["localhost", "127.0.0.1", "[::1]"]``, with
    no dot, so it matches ``localhost`` exactly. Any ``*.localhost`` name is therefore
    an acceptable **Host** and an unacceptable **Origin** in a development
    configuration.

    Delegating means the package inherits both behaviors rather than reconciling them,
    and the net verdict is the stricter of the two - so the divergence never opens
    anything. It is pinned precisely because the Host check is the PERMISSIVE one
    here: without these rows a change to the Origin side that adopted Django's
    dot-prefixed list would open every ``*.localhost`` origin under ``DEBUG`` with
    nothing failing. That mutation is invisible to a row whose refused ``Origin`` is
    missing or a foreign domain, so the two depths are parametrized deliberately -
    dot-prefixed matching is depth-independent, and one row per depth means the
    property does not rest on a single assertion.

    All three legs are asserted (Host accepts, Origin refuses, socket denied) so a
    regression on either side is attributable rather than only visible in the net
    answer.

    WebSocket Host handshake is not the HTTP ``ALLOWED_HOSTS`` boundary. Live HTTP
    sibling: ``examples/fakeshop/test_query/test_transport_api.py``
    (``test_a_hostile_host_header_is_rejected_before_the_schema_runs``).
    """
    origin = f"http://{subdomain}"
    with override_settings(DEBUG=True, ALLOWED_HOSTS=[]):
        assert _django_http_host_verdict(host=subdomain) == subdomain
        assert (
            AllowedHostsOriginValidator(_unreachable_application).valid_origin(urlparse(origin))
            is False
        )

        router = _router()
        divergent, detail = await _ws_handshake(router, host=subdomain, origin=origin)
        control, _ = await _ws_handshake(router, host="localhost", origin="http://localhost")

    assert divergent is False
    assert detail == _DENIED_HANDSHAKE_CLOSE_CODE
    assert control is True


_WebSocketApplication: TypeAlias = Callable[
    [WebSocketScope, ASGIReceiveCallable, ASGISendCallable],
    Awaitable[None],
]


def _recording_websocket_application(reached: list[str]) -> _WebSocketApplication:
    """An ASGI app that RECORDS being reached, then accepts the socket.

    The consumer-side sentinel for the ordering rows: it is mounted through the
    ``websocket_consumer_class`` factory seam, so reaching it means the handshake
    got all the way past every router-applied wrapper. It accepts rather than
    returning immediately so the allowed-``Host`` control leg completes a normal
    ``connect()`` instead of waiting out a timeout.
    """

    async def application(
        scope: WebSocketScope,
        receive: ASGIReceiveCallable,
        send: ASGISendCallable,
    ) -> None:
        reached.append(scope["path"])
        assert (await receive())["type"] == "websocket.connect"
        await send(
            {
                "type": "websocket.accept",
                "subprotocol": next(iter(scope["subprotocols"])),
                "headers": [],
            },
        )

    return application


@pytest.mark.django_db(transaction=True)
async def test_a_hostile_host_is_denied_before_the_auth_stack_and_the_consumer(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A hostile ``Host`` is denied before authentication and the consumer (two sentinels).

    spec-046 Decision 19,
    spec-046-transport_security-0_0_14.md #"before the consumer is constructed**".
    "Outermost" is a structural claim; this is the behavioral one. Two sentinels
    that MUST fire on an allowed ``Host`` and MUST NOT fire on a hostile one:

    - ``CookieMiddleware.__call__`` - the outermost layer of the router's own
      ``AuthMiddlewareStack``, so it is the first thing authentication does at all;
      patched to record and DELEGATE, which keeps the real stack running for the
      control leg; and
    - an injected ASGI application, standing in for the consumer, whose
      construction and dispatch are what the denial has to precede.

    A denial that fired after the session middleware had already loaded a session
    would still look like a denial on the wire, which is exactly why the wire is
    not what this row reads.

    WebSocket Host handshake is not the HTTP ``ALLOWED_HOSTS`` boundary. Live HTTP
    sibling: ``examples/fakeshop/test_query/test_transport_api.py``
    (``test_a_hostile_host_header_is_rejected_before_the_schema_runs``).
    """
    reached: list[str] = []
    auth_stack_entries: list[str] = []
    original_call = CookieMiddleware.__call__

    async def recording_call(
        self: CookieMiddleware,
        scope: _ChannelScope,
        receive: ASGIReceiveCallable,
        send: ASGISendCallable,
    ) -> None:
        auth_stack_entries.append(scope["path"])
        await original_call(self, scope, receive, send)

    monkeypatch.setattr(CookieMiddleware, "__call__", recording_call)

    def _recording_consumer(schema: object) -> _WebSocketApplication:
        del schema  # the router passes schema= by keyword; this factory ignores it
        return _recording_websocket_application(reached)

    router = _router(websocket_consumer_class=_recording_consumer)

    hostile, _ = await _ws_handshake(router, host="evil.example", origin="http://testserver")
    assert hostile is False
    assert auth_stack_entries == []
    assert reached == []

    allowed, _ = await _ws_handshake(router, host="testserver", origin="http://testserver")
    assert allowed is True
    assert auth_stack_entries == ["/graphql"]
    assert reached == ["/graphql"]


@pytest.mark.django_db(transaction=True)
async def test_an_injected_consumer_is_denied_by_both_handshake_boundaries() -> None:
    """Spec-046 Decision 11 + Decision 19: injection opts out of neither check.

    The behavioral half of the structural row above. Both wrappers are the ROUTER's,
    so a consumer injected through the seam is inside both by construction - and
    "by construction" is worth measuring once, because the seam's entire safety
    argument is that a project cannot mount its own consumer outside the handshake
    boundaries even by accident.

    WebSocket Host handshake is not the HTTP ``ALLOWED_HOSTS`` boundary. Live HTTP
    sibling: ``examples/fakeshop/test_query/test_transport_api.py``
    (``test_a_hostile_host_header_is_rejected_before_the_schema_runs``).
    """
    reached: list[str] = []

    def _recording_consumer(schema: object) -> _WebSocketApplication:
        del schema  # the router passes schema= by keyword; this factory ignores it
        return _recording_websocket_application(reached)

    router = _router(websocket_consumer_class=_recording_consumer)

    hostile_host, _ = await _ws_handshake(router, host="evil.example", origin="http://testserver")
    hostile_origin, _ = await _ws_handshake(
        router,
        host="testserver",
        origin="http://evil.example",
    )
    allowed, detail = await _ws_handshake(router, host="testserver", origin="http://testserver")

    assert (hostile_host, hostile_origin, allowed) == (False, False, True)
    assert detail == _TRANSPORT_WS
    assert reached == ["/graphql"]


# ---------------------------------------------------------------------------
# Channels-absent + degraded installs: the eviction-simulated states
# Absence is SIMULATED with the shared ``None`` sentinel +
# strict ``sys.modules`` eviction/restore, two-sided (the parent package's
# ``routers`` attribute is restored to the SAME original module object as
# ``sys.modules``, because a retried import re-executes ``routers.py`` and rebinds
# the attribute to a fresh module with its own empty ``_router_class`` cache).
# Evicting ``django_strawberry_framework.routers`` drops that cache so the guard
# actually re-fires (``routers.py::__getattr__`` short-circuits on a warm
# cache without calling ``require_channels``).
# ---------------------------------------------------------------------------

_CHANNELS_PREFIXES = (
    "channels",
    "strawberry.channels",
    "daphne",
    "django_strawberry_framework.routers",
)


@pytest.fixture
def _simulate_channels_absent() -> Iterator[None]:
    with simulated_absence(
        "channels",
        *_CHANNELS_PREFIXES,
        parent=django_strawberry_framework,
        attr="routers",
    ):
        yield


@pytest.mark.usefixtures("_simulate_channels_absent")
def test_root_package_and_star_import_stay_channels_free() -> None:
    """The root package never touches the guard; the SUBMODULE star opts in.

    Absence / import-guard proof; a request cannot show what is not imported. Live
    HTTP sibling: ``examples/fakeshop/test_query/test_transport_api.py``.
    """
    mod = importlib.import_module("django_strawberry_framework")
    assert mod is django_strawberry_framework
    namespace: dict[str, object] = {}
    exec("from django_strawberry_framework import *", namespace)  # noqa: S102 - star import is module-level syntax; literal source
    assert "DjangoGraphQLProtocolRouter" not in namespace
    # ``__all__`` names the lazy symbol, so ``import *`` reaches for it and
    # fires the guard (spec-041 Decision 3).
    with pytest.raises(ImportError, match=_HINT_SUBSTRING):
        exec("from django_strawberry_framework.routers import *", {})  # noqa: S102 - star import is module-level syntax; literal source


@pytest.mark.usefixtures("_simulate_channels_absent")
def test_routers_module_import_succeeds_without_channels() -> None:
    """``import django_strawberry_framework.routers`` itself pays no import.

    Absence / import-guard proof; a request cannot show what is not imported. Live
    HTTP sibling: ``examples/fakeshop/test_query/test_transport_api.py``.
    """
    mod = importlib.import_module("django_strawberry_framework.routers")
    assert mod.__name__ == "django_strawberry_framework.routers"


@pytest.mark.usefixtures("_simulate_channels_absent")
def test_symbol_access_raises_the_install_hint_without_channels() -> None:
    """The ``from ... import`` line raises ``ImportError`` naming the floor.

    Absence / import-guard proof; a request cannot show what is not imported. Live
    HTTP sibling: ``examples/fakeshop/test_query/test_transport_api.py``.
    """
    with pytest.raises(ImportError, match=_HINT_SUBSTRING) as exc_info:
        exec("from django_strawberry_framework.routers import DjangoGraphQLProtocolRouter", {})  # noqa: S102 - the import statement is under test; literal source
    assert isinstance(exc_info.value.__cause__, ImportError)


def test_restore_is_two_sided_and_the_present_path_works_again() -> None:
    """After teardown the attribute path and import path hold ONE module object.

    The blocked-then-retried import re-executes ``routers.py`` and rebinds the
    parent attribute to a fresh module; a one-sided restore would leave two live
    modules with independent ``_router_class`` caches - the order-dependent
    cached-router-class identity flake under ``pytest-xdist``.

    Absence / import-guard proof; a request cannot show what is not imported. Live
    HTTP sibling: ``examples/fakeshop/test_query/test_transport_api.py``.
    """
    with simulated_absence(
        "channels",
        *_CHANNELS_PREFIXES,
        parent=django_strawberry_framework,
        attr="routers",
    ):
        # Re-execute the module under absence (the rebinding the restore must undo).
        importlib.import_module("django_strawberry_framework.routers")
        with pytest.raises(ImportError, match=_HINT_SUBSTRING):
            exec("from django_strawberry_framework.routers import DjangoGraphQLProtocolRouter", {})  # noqa: S102 - the import statement is under test; literal source

    routers_binding = read_attr(django_strawberry_framework, "routers")
    assert routers_binding is sys.modules["django_strawberry_framework.routers"]
    assert routers_binding is routers_module
    # No stale negative caching: the present path works again
    # in the same process, through both access paths, yielding one class.
    assert _router_class() is routers_module.DjangoGraphQLProtocolRouter


def test_consumers_module_imports_with_channels_absent() -> None:
    """Spec-046 Decision 11: ``consumers.py`` is channels-free at import.

    Load-bearing rather than incidental: ``routers.py`` imports ``consumers.py``
    at MODULE level, above its own ``require_channels()`` guard, and that is only
    safe while ``consumers.py`` reaches for ``channels`` exclusively inside a
    coroutine body. If a module-level ``channels`` import ever appeared there,
    every consumer's ``import django_strawberry_framework.routers`` would raise
    the raw ``ImportError`` instead of the install hint, and the absence rows
    above would NOT catch it (they leave ``consumers`` in the module cache, so its
    body never re-runs).

    The identity assertion is what makes this a real proof: a re-executed module
    body produces a NEW module object, so ``is not`` against the module-scope
    import is direct evidence the body ran under the sentinel rather than
    answering from the cache. Same shape as
    ``tests/test_views.py::test_views_module_imports_with_channels_absent``, and
    the same two-sided ``(parent, attr)`` restore.

    Absence / import-guard proof; a request cannot show what is not imported. Live
    HTTP sibling: ``examples/fakeshop/test_query/test_transport_api.py``.
    """
    with simulated_absence(
        "channels",
        "strawberry.channels",
        "daphne",
        "django_strawberry_framework.consumers",
        parent=django_strawberry_framework,
        attr="consumers",
    ):
        assert sys.modules["channels"] is None
        assert "django_strawberry_framework.consumers" not in sys.modules

        module = importlib.import_module("django_strawberry_framework.consumers")

        assert module is not consumers_module
        assert callable(read_attr(module, "build_revalidating_consumer_class"))
        assert read_attr(module, "_DEFAULT_REVALIDATION_WINDOW") == 0.0
        assert "strawberry.channels" not in sys.modules


@pytest.mark.usefixtures("_simulate_channels_absent")
def test_unrelated_attribute_miss_stays_a_plain_attribute_error() -> None:
    """A non-router attribute miss raises ``AttributeError``, never the hint.

    Absence / import-guard proof; a request cannot show what is not imported. Live
    HTTP sibling: ``examples/fakeshop/test_query/test_transport_api.py``.
    """
    mod = importlib.import_module("django_strawberry_framework.routers")
    with pytest.raises(AttributeError, match="DefinitelyNotARouter"):
        _ = read_attr(mod, "DefinitelyNotARouter")


@pytest.mark.parametrize(
    ("broken_submodule", "expected_substrings"),
    [
        pytest.param(
            "channels.security.websocket",
            [_HINT_SUBSTRING, "though `channels` is installed"],
            id="channels-half",
        ),
        pytest.param(
            "strawberry.channels",
            [_HINT_SUBSTRING, _STRAWBERRY_FLOOR_SUBSTRING],
            id="strawberry-half",
        ),
    ],
)
def test_degraded_partial_install_raises_the_split_actionable_errors(
    broken_submodule: str,
    expected_substrings: list[str],
) -> None:
    """Present-but-incompatible installs name WHICH half is broken.

    Same eviction + two-sided-restore discipline as the absent path (so the
    re-executed module has no cached ``_router_class`` and the builder import
    actually fires), but here the top-level
    ``channels`` re-imports cleanly and only one builder SUBMODULE is a ``None``
    sentinel: a failing ``channels.*`` import names the channels floor; a failing
    ``strawberry.channels`` consumer import names BOTH halves, so a broken
    Strawberry install is never misreported as a Channels problem. Both chain the
    original ``ImportError``.

    Absence / import-guard proof; a request cannot show what is not imported. Live
    HTTP sibling: ``examples/fakeshop/test_query/test_transport_api.py``.
    """
    with (
        evicted_modules(
            *_CHANNELS_PREFIXES,
            parent=django_strawberry_framework,
            attr="routers",
        ),
        blocked_modules(broken_submodule),
    ):
        with pytest.raises(ImportError) as exc_info:
            exec("from django_strawberry_framework.routers import DjangoGraphQLProtocolRouter", {})  # noqa: S102 - the import statement is under test; literal source
        message = str(exc_info.value)
        assert [substring for substring in expected_substrings if substring not in message] == []
        assert isinstance(exc_info.value.__cause__, ImportError)


# ---------------------------------------------------------------------------
# Channels-present: the package request contract over WebSocket
#
# The request-adapter contract has no HTTP colour
# (spec-046 Decision 2 - "the Channels request adapter is now a WebSocket-only
# shape"). ``ChannelsRequestAdapter.__getattr__``'s delegated read and
# ``_channels_scope``'s ``consumer.scope`` HTTP duck shape stay covered at the
# package tier by ``tests/utils/test_permissions.py``.
# ---------------------------------------------------------------------------


@pytest.mark.django_db(transaction=True)
async def test_request_contract_resolves_over_the_websocket_branch() -> None:
    """A framework-shaped resolver works under the Channels context.

    The WebSocket consumer is the context request, with scope directly on it.
    The router's ``AuthMiddlewareStack`` populates that scope, so
    ``request_from_info()`` resolves the Strawberry-Channels dict context to the
    wrapping adapter instead of raising ``ConfigurationError``, and the
    ``AuthMiddlewareStack``-populated ``scope["user"]`` is the (anonymous) actor.

    Fakeshop has no ``config/asgi.py`` or WebSocket mount (rungs 1-3). Live HTTP
    sibling: ``examples/fakeshop/test_query/test_transport_api.py``.
    """
    router = _router()
    data = await _ws_graphql_data(router, "{ actor }")
    assert data == {"actor": "ChannelsRequestAdapter|True"}


@pytest.mark.django_db(transaction=True)
async def test_django_request_attributes_resolve_over_the_websocket_branch() -> None:
    """A resolver reads the handshake's headers, cookies, path and method as on HTTP.

    The WebSocket consumer has none of these attributes itself; the adapter reads them
    off the connection scope (spec-041 Decision 11).

    Fakeshop has no ``config/asgi.py`` or WebSocket mount (rungs 1-3). Live HTTP
    sibling: ``examples/fakeshop/test_query/test_transport_api.py``.
    """
    data = await _ws_graphql_data(_router(), "{ handshake }", cookie="tenant=acme")
    handshake = json_at(data, "handshake")
    assert isinstance(handshake, str)
    *request, consumer = handshake.split("|")
    assert request == [
        "GET",
        "/graphql",
        "testserver",
        "{'tenant': 'acme'}",
    ]
    assert consumer.endswith("Consumer")


@pytest.mark.django_db(transaction=True)
async def test_authenticated_session_round_trip_reaches_the_resolver() -> None:
    """A real session cookie flows through ``AuthMiddlewareStack`` to the actor.

    The transport is the WebSocket handshake: the HTTP branch composes no
    ``AuthMiddlewareStack`` for a cookie to traverse, so it rides the handshake
    headers into the one stack the package does compose.

    The user + session rows are created async-safely (``database_sync_to_async``,
    since ``AuthMiddlewareStack`` resolves the user on the event loop's executor
    thread); the resolver then sees the AUTHENTICATED user, not ``AnonymousUser``
    - what actually earns the "session user on the scope" claim.
    The mint lives at module level (``_make_user_and_session``), where the
    revalidation rows share it.

    Fakeshop has no ``config/asgi.py`` or WebSocket mount (rungs 1-3). Live HTTP
    sibling: ``examples/fakeshop/test_query/test_transport_api.py``.
    """
    _user, cookie, _session_key = await _make_user_and_session("channels_probe")
    router = _router()
    data = await _ws_graphql_data(router, "{ username }", cookie=cookie)
    assert data == {"username": "channels_probe"}


# ---------------------------------------------------------------------------
# Channels-present: per-operation actor revalidation (spec-046 Decision 11 and Decision 16).
# Every row drives a REAL socket through the
# package's own mount.
#
# The spec's "separate request" is covered from both directions. The out-of-band
# mutators are precise unit controls - one revocation shape each, no HTTP
# lifecycle in the way - and the logout row is the real thing: a second HTTP
# request, made while the socket stays open, that runs Django's own logout
# against the same session. Neither subsumes the other: the mutators would stay
# green if the logout path broke, and the logout row alone could not isolate the
# disabled-user or password-rotation shapes.
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("session_engine", "revoke"),
    [
        pytest.param(_DB_ENGINE, _flush_the_session, id="db-session-flushed"),
        pytest.param(_DB_ENGINE, _disable_the_user, id="db-user-disabled"),
        pytest.param(_DB_ENGINE, _delete_the_user, id="db-user-deleted"),
        pytest.param(_DB_ENGINE, _rotate_the_password, id="db-password-rotated"),
        pytest.param(_SIGNED_COOKIE_ENGINE, _disable_the_user, id="signed-cookie-user-disabled"),
        pytest.param(_SIGNED_COOKIE_ENGINE, _delete_the_user, id="signed-cookie-user-deleted"),
        pytest.param(
            _SIGNED_COOKIE_ENGINE,
            _rotate_the_password,
            id="signed-cookie-password-rotated",
        ),
    ],
)
@pytest.mark.django_db(transaction=True)
async def test_a_revoked_session_closes_the_socket_on_the_next_operation_without_reconnecting(
    session_engine: str,
    revoke: Callable[[AbstractBaseUser, str], Awaitable[None]],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Spec-046 Decision 16: one socket, one revocation shape per row, no reconnect.

    Operation 1 executes as the authenticated actor. The session is then revoked
    out of band - its record deleted, the user disabled or deleted, or the password
    rotated, the shapes ``channels.auth.get_user`` collapses to ``AnonymousUser`` -
    and operation 2 on the SAME communicator gets the connection-level close. The
    user's row is read under every engine, so its three shapes hold for a
    signed-cookie session too; only the deleted record needs a server-side engine.
    Nothing reconnects: the socket is opened exactly once, by ``_open_ws``, and
    every later frame rides it.

    Two properties beyond the close. The read accounting pins window ``0.0`` as
    **one read per security checkpoint** - operation 1 pays two, admission plus
    its ``next`` frame - which is the price the window exists to let a deployment
    change. And operation 3 pins that the denial is stable *and free*: a client
    can have pipelined a frame behind the close, and the revoked connection
    refuses it from the connection-local flag with no further session read and
    nothing emitted. That operation is a controlled subscription precisely so the
    refusal is observable: its resolver never runs, so upstream's
    ``handle_subscribe`` was never reached. Throughout, ``scope["user"]`` keeps the
    stale actor (spec-046 Decision 11): the revocation closes, it never downgrades.

    Fakeshop has no ``config/asgi.py`` or WebSocket mount (rungs 1-3). Live HTTP
    sibling: ``examples/fakeshop/test_query/test_transport_api.py``.
    """
    monkeypatch.setattr(settings, "SESSION_ENGINE", session_engine)
    user, cookie, session_key = await _make_user_and_session("revalidation_probe")
    probe = _instrument_revalidation(monkeypatch)
    gate = _record_outbound_gate(monkeypatch)
    router = _router()

    async with _open_ws(router, cookie=cookie) as communicator:
        first = await _ws_operation(communicator, "{ username }", op_id="1")
        assert first["type"] == "next", first
        assert json_at(first, "payload", "data") == {"username": "revalidation_probe"}
        assert probe.reads == 2
        assert gate.consumers, "operation 1's frame never reached the outbound gate"
        consumer = gate.consumers[0]
        stale = _connection_actor(consumer)
        assert stale.is_authenticated

        await revoke(user, session_key)

        await _send_operation(communicator, "{ username }", op_id="2")
        closed, frames = await _drain_until_close(communicator)
        assert frames == [], frames
        _assert_revoked_close(closed)
        assert probe.reads == 3

        refused = _controller("stable-denial")
        await _send_operation(
            communicator,
            _controlled_subscription("stable-denial"),
            op_id="3",
        )
        assert await communicator.receive_nothing(timeout=0.2)
        assert not refused.started.is_set(), "a revoked connection admitted another operation"
        assert probe.reads == 3
        assert _connection_actor(consumer) is stale


@contextlib.asynccontextmanager
async def _open_ws_past_a_session_age(
    monkeypatch: pytest.MonkeyPatch,
    *,
    session_engine: str,
    expiry: int | None,
    elapsed: int,
) -> AsyncGenerator[WebsocketCommunicator, None]:
    """Open a socket that answered one operation ``elapsed`` seconds ago.

    ``SESSION_COOKIE_AGE`` is an hour; ``expiry`` is the session's own ``set_expiry()``.
    """
    monkeypatch.setattr(settings, "SESSION_ENGINE", session_engine)
    monkeypatch.setattr(settings, "SESSION_COOKIE_AGE", 3600)
    _user, cookie, _session_key = await _make_user_and_session("expiry_probe", expiry=expiry)
    async with _open_ws(_router(), cookie=cookie) as communicator:
        first = await _ws_operation(communicator, "{ username }", op_id="1")
        assert json_at(first, "payload", "data") == {"username": "expiry_probe"}
        _advance_the_session_clock(monkeypatch, elapsed)
        yield communicator


@pytest.mark.parametrize(
    ("session_engine", "expiry", "elapsed"),
    [
        pytest.param(_DB_ENGINE, None, 3601, id="db-cookie-age"),
        pytest.param(_SIGNED_COOKIE_ENGINE, None, 3601, id="signed-cookie-cookie-age"),
        pytest.param(_DB_ENGINE, 60, 61, id="db-set-expiry"),
    ],
)
@pytest.mark.django_db(transaction=True)
async def test_an_expired_session_closes_the_socket_as_its_engine_reads_the_expiry(
    session_engine: str,
    expiry: int | None,
    elapsed: int,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Spec-046 Decision 16: the engine decides which expiry ends an open socket.

    ``SESSION_COOKIE_AGE`` ends it under both engines, and a shorter ``set_expiry()``
    where a server-side record carries the date. The operation gets no frame of its own.
    ``test_a_signed_cookie_session_outlives_its_own_set_expiry`` is the engine that keeps
    no such record.

    Fakeshop has no ``config/asgi.py`` or WebSocket mount (rungs 1-3). Live HTTP
    sibling: ``examples/fakeshop/test_query/test_transport_api.py``.
    """
    async with _open_ws_past_a_session_age(
        monkeypatch,
        session_engine=session_engine,
        expiry=expiry,
        elapsed=elapsed,
    ) as communicator:
        await _send_operation(communicator, "{ username }", op_id="2")
        closed, frames = await _drain_until_close(communicator)

    assert frames == []
    _assert_revoked_close(closed)


@pytest.mark.django_db(transaction=True)
async def test_a_signed_cookie_session_outlives_its_own_set_expiry(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Spec-046 Decision 16: past a shorter ``set_expiry()`` the open socket still answers.

    The signed-cookie engine checks a cookie's age against ``SESSION_COOKIE_AGE`` alone.

    Fakeshop has no ``config/asgi.py`` or WebSocket mount (rungs 1-3). Live HTTP
    sibling: ``examples/fakeshop/test_query/test_transport_api.py``.
    """
    async with _open_ws_past_a_session_age(
        monkeypatch,
        session_engine=_SIGNED_COOKIE_ENGINE,
        expiry=60,
        elapsed=61,
    ) as communicator:
        second = await _ws_operation(communicator, "{ username }", op_id="2")

    assert second == {"id": "2", "type": "next", "payload": {"data": {"username": "expiry_probe"}}}


@pytest.mark.django_db(transaction=True)
async def test_a_valid_session_keeps_executing_and_the_next_operation_sees_the_refreshed_actor() -> (
    None
):
    """Spec-046 Decision 11: the refreshed actor is what the next operation observes.

    A valid session keeps executing, and the actor the second operation reads at
    ``request_from_info`` is the REFRESHED one, not the connect-time object: two
    identity fields are changed out of band between the operations and read back.
    That read is the single one the ``get_queryset`` visibility hook and
    ``DjangoModelPermission`` both resolve their actor through, so proving
    freshness there proves both layers - and only a genuine re-read can produce
    the new values, because the connect-time actor object holds the old ones.

    Fakeshop has no ``config/asgi.py`` or WebSocket mount (rungs 1-3). Live HTTP
    sibling: ``examples/fakeshop/test_query/test_transport_api.py``.
    """
    user, cookie, _session_key = await _make_user_and_session("freshness_probe")
    router = _router()

    async with _open_ws(router, cookie=cookie) as communicator:
        first = await _ws_operation(communicator, "{ actorIdentity }", op_id="1")
        assert first["type"] == "next", first
        assert json_at(first, "payload", "data") == {"actorIdentity": "freshness_probe|False"}

        await _rename_and_promote_the_user(user, "freshness_probe_renamed")

        second = await _ws_operation(communicator, "{ actorIdentity }", op_id="2")
        assert second["type"] == "next", second
        second_data = json_at(second, "payload", "data")
        assert second_data == {"actorIdentity": "freshness_probe_renamed|True"}


@pytest.mark.django_db(transaction=True)
async def test_the_revalidation_window_defers_the_denial_until_it_expires(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Spec-046 Decision 11: inside the window a revoked session still executes.

    With ``websocket_revalidation_window=3600.0`` the accepted revocation delay
    is an hour, so operation 2 executes on the cached actor even though the
    session was already flushed. Advancing the clock past the window then closes
    the connection on operation 3 - proving the window defers the denial rather
    than disabling it.

    The read count is the other half, and it is what pins the window's *expanded*
    meaning: one read authorizes BOTH checkpoints while it is young enough, so two
    complete operations - four checkpoints - cost exactly one session read. A
    window that only covered admission would show three.

    The clock is advanced by monkeypatching ``consumers._monotonic``, the seam
    that exists for exactly this: an ``asyncio.sleep`` would make the row
    wall-clock dependent, and this suite runs under ``-W error`` with
    ``-n auto``.

    Fakeshop has no ``config/asgi.py`` or WebSocket mount (rungs 1-3). Live HTTP
    sibling: ``examples/fakeshop/test_query/test_transport_api.py``.
    """
    user, cookie, session_key = await _make_user_and_session("window_probe")
    probe = _instrument_revalidation(monkeypatch)
    router = _router(websocket_revalidation_window=3600.0)

    async with _open_ws(router, cookie=cookie) as communicator:
        first = await _ws_operation(communicator, "{ username }", op_id="1")
        assert first["type"] == "next", first
        assert json_at(first, "payload", "data") == {"username": "window_probe"}

        await _flush_the_session(user, session_key)

        inside = await _ws_operation(communicator, "{ username }", op_id="2")
        assert inside["type"] == "next", inside
        assert json_at(inside, "payload", "data") == {"username": "window_probe"}
        assert probe.reads == 1

        advanced = time.monotonic() + 7200.0
        monkeypatch.setattr(consumers_module, "_monotonic", lambda: advanced)

        await _send_operation(communicator, "{ username }", op_id="3")
        closed, frames = await _drain_until_close(communicator)

    assert frames == [], frames
    _assert_revoked_close(closed)
    assert probe.reads == 2


@pytest.mark.django_db(transaction=True)
async def test_the_legacy_graphql_ws_protocol_is_revalidated_at_handle_start() -> None:
    """The SECOND protocol's admission is revalidated too.

    ``graphql-ws`` is live on the package's mount (upstream's default
    ``subscription_protocols`` carries both), so its per-operation entry -
    ``handle_start`` - needs the same pre-hook. The response is the same
    connection-level close ``graphql-transport-ws`` gets: revocation is
    connection-scoped, so no per-protocol rejection payload differs between
    the two call sites.

    The success baseline is a subscription because a query cannot execute on this
    protocol at all (see ``Subscription.tick``).

    Fakeshop has no ``config/asgi.py`` or WebSocket mount (rungs 1-3). Live HTTP
    sibling: ``examples/fakeshop/test_query/test_transport_api.py``.
    """
    user, cookie, session_key = await _make_user_and_session("legacy_probe")
    router = _router()

    async with _open_ws(router, cookie=cookie, subprotocol=_LEGACY_WS) as communicator:
        first = await _ws_operation(communicator, _TICK_SUBSCRIPTION, op_id="1")
        assert first["type"] == "data", first
        assert json_at(first, "payload", "data") == {"tick": "tock"}

        await _flush_the_session(user, session_key)

        await _send_operation(communicator, _TICK_SUBSCRIPTION, op_id="2")
        closed, frames = await _drain_until_close(communicator)

    assert frames == [], frames
    _assert_revoked_close(closed)


@pytest.mark.django_db(transaction=True)
async def test_a_revalidation_store_failure_denies_the_operation_and_is_logged(
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Spec-046 Decision 11: a failed revalidation read fails CLOSED, and is logged.

    The fresh-store resolver raises, so the revalidation cannot answer. The
    connection is revoked and closed with the same reason a revoked session gets
    (no information disclosure about which happened), and the failure is reported
    through the package logger at ``ERROR`` with its traceback rather than
    swallowed. There is no fall back to the connection's cached actor, which is the
    property Edge cases requires - nor a downgrade of it: ``scope["user"]`` keeps
    the stale actor (spec-046 Decision 11).

    Operation 3 is what pins that the degrade does not *retry* into a read storm:
    once the connection is revoked, a pipelined frame is refused from the
    connection-local flag, so exactly ONE failure is logged however many
    operations arrive behind it.

    Fakeshop has no ``config/asgi.py`` or WebSocket mount (rungs 1-3). Live HTTP
    sibling: ``examples/fakeshop/test_query/test_transport_api.py``.
    """
    _user, cookie, _session_key = await _make_user_and_session("failclosed_probe")
    gate = _record_outbound_gate(monkeypatch)
    router = _router()

    async with _open_ws(router, cookie=cookie) as communicator:
        first = await _ws_operation(communicator, "{ username }", op_id="1")
        assert first["type"] == "next", first
        assert gate.consumers, "operation 1's frame never reached the outbound gate"
        consumer = gate.consumers[0]
        stale = _connection_actor(consumer)
        assert stale.is_authenticated

        _poison_the_session_store(monkeypatch)
        with caplog.at_level(logging.ERROR, logger="django_strawberry_framework"):
            await _send_operation(communicator, "{ username }", op_id="2")
            closed, frames = await _drain_until_close(communicator)

            refused = _controller("failclosed-denial")
            await _send_operation(
                communicator,
                _controlled_subscription("failclosed-denial"),
                op_id="3",
            )
            assert await communicator.receive_nothing(timeout=0.2)
            assert not refused.started.is_set()
        assert _connection_actor(consumer) is stale

    assert frames == [], frames
    _assert_revoked_close(closed)
    records = _package_logger_records(caplog)
    assert [record.levelname for record in records] == ["ERROR"]
    assert all(record.exc_info is not None for record in records)
    assert "fail-closed" in records[0].getMessage()


@pytest.mark.django_db(transaction=True)
async def test_a_failing_auth_backend_load_also_fails_closed(
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """The same degrade, a second failure shape.

    The row above is the whole fail-closed contract resting on ONE injection point -
    ``utils/sessions.py::session_store_class``. The property is not "that resolver
    raising is handled"; it is "a revalidation that cannot answer denies". So this row
    breaks the OTHER half of ``_refreshed_actor``: ``channels.auth.get_user``, the
    call that performs the backend load, the ``user_can_authenticate`` check and the
    session-auth-hash comparison. It is imported per call inside the coroutine, so
    patching the attribute on ``channels.auth`` is what the production code resolves -
    no package seam is monkeypatched at all here.

    An operational read of the difference: the first row is "the session store is
    unreachable", this one is "the auth backend or user table is". Both must close the
    socket rather than continue on the cached actor, and neither may be the only shape
    the suite knows about.

    Fakeshop has no ``config/asgi.py`` or WebSocket mount (rungs 1-3). Live HTTP
    sibling: ``examples/fakeshop/test_query/test_transport_api.py``.
    """
    _user, cookie, _session_key = await _make_user_and_session("backend_failure_probe")
    gate = _record_outbound_gate(monkeypatch)
    router = _router()

    async def exploding_get_user(_scope: object) -> NoReturn:
        raise RuntimeError("auth backend unavailable")

    async with _open_ws(router, cookie=cookie) as communicator:
        first = await _ws_operation(communicator, "{ username }", op_id="1")
        assert first["type"] == "next", first
        assert gate.consumers, "operation 1's frame never reached the outbound gate"
        consumer = gate.consumers[0]
        stale = _connection_actor(consumer)
        assert stale.is_authenticated

        monkeypatch.setattr(channels.auth, "get_user", exploding_get_user)
        with caplog.at_level(logging.ERROR, logger="django_strawberry_framework"):
            await _send_operation(communicator, "{ username }", op_id="2")
            closed, frames = await _drain_until_close(communicator)
        assert _connection_actor(consumer) is stale

    assert frames == [], frames
    _assert_revoked_close(closed)
    records = _package_logger_records(caplog)
    assert [record.levelname for record in records] == ["ERROR"]
    assert "fail-closed" in records[0].getMessage()


@pytest.mark.django_db(transaction=True)
async def test_an_anonymous_socket_is_not_revalidated(
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """The anonymous carve-out really skips the session read.

    No cookie, so ``scope["user"]`` is anonymous and there is no session actor to
    revalidate. The fresh-store resolver is poisoned for the whole row: if the
    early return did not happen the read would raise, the operation would be
    denied fail-closed, and this row would fail - so the successful operation
    plus the empty log is a positive proof that no read occurred, not merely that
    one was tolerated.

    Fakeshop has no ``config/asgi.py`` or WebSocket mount (rungs 1-3). Live HTTP
    sibling: ``examples/fakeshop/test_query/test_transport_api.py``.
    """
    _poison_the_session_store(monkeypatch)
    router = _router()

    with caplog.at_level(logging.ERROR, logger="django_strawberry_framework"):
        data = await _ws_graphql_data(router, "{ actor }")

    assert data == {"actor": "ChannelsRequestAdapter|True"}
    assert _package_logger_records(caplog) == []


@pytest.mark.django_db(transaction=True)
async def test_a_subscribe_before_connection_init_is_closed_by_upstream_without_revalidating(
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """An unacknowledged connection is upstream's 4401, not a revocation.

    The pre-hook's first decision is to pass an unacknowledged connection
    straight through, so what the client sees is upstream's own
    ``4401 Unauthorized`` close - identical to upstream without the
    revalidating subclass. The socket carries a REAL session cookie here, so
    the actor on the scope IS authenticated: only the acknowledged carve-out
    can be what skipped the read, and the poisoned resolver proves it was
    skipped.

    Fakeshop has no ``config/asgi.py`` or WebSocket mount (rungs 1-3). Live HTTP
    sibling: ``examples/fakeshop/test_query/test_transport_api.py``.
    """
    _user, cookie, _session_key = await _make_user_and_session("unacked_probe")
    _poison_the_session_store(monkeypatch)
    router = _router()

    communicator = _ws_communicator(router, cookie=cookie)
    connected, _protocol = await communicator.connect(timeout=10)
    try:
        assert connected, "websocket handshake failed"
        with caplog.at_level(logging.ERROR, logger="django_strawberry_framework"):
            await communicator.send_json_to(
                {"type": "subscribe", "id": "1", "payload": {"query": "{ ping }"}},
            )
            closed = await communicator.receive_output(timeout=10)
    finally:
        await communicator.disconnect()

    assert closed == {"type": "websocket.close", "code": 4401, "reason": "Unauthorized"}
    assert _package_logger_records(caplog) == []


@pytest.mark.django_db(transaction=True)
async def test_revalidation_resolves_its_session_store_outside_the_opt_in_auth_package() -> None:
    """The revalidation does not import the auth subsystem.

    ``auth/__init__.py`` eagerly imports ``.mutations`` and ``.queries``, so reading
    ``session_store_class`` from ``.auth.sessions`` would make the FIRST
    authenticated operation on ANY socket import and register the whole opt-in
    GraphQL auth surface on the event loop - to read one settings string. The
    resolver lives in ``utils/sessions.py``.

    Strict eviction is what makes the row provable rather than incidental: under
    ``--dist loadscope`` a worker that already ran ``tests/auth/`` has those
    modules cached, so a plain ``not in sys.modules`` assertion would pass no
    matter what the production import does - the exact masking a
    collection-time import of ``auth.sessions`` in this module would cause.
    Evicting the whole ``django_strawberry_framework.auth`` prefix - with the shared
    two-sided restore - means a re-pointed import would have to re-import it,
    which the assertion then sees.

    The operation round trip is the other half of the proof. Window ``0.0`` and an
    authenticated actor mean the revalidation MUST run, and a failed resolver
    fails closed, so ``next`` with the real username is only reachable
    if the store resolved through ``utils/sessions.py`` - which the positive assertion
    on that module pins by name.

    Fakeshop has no ``config/asgi.py`` or WebSocket mount (rungs 1-3). Live HTTP
    sibling: ``examples/fakeshop/test_query/test_transport_api.py``.
    """
    _user, cookie, _session_key = await _make_user_and_session("import_boundary_probe")
    router = _router()

    with evicted_modules(
        _AUTH_SUBSYSTEM_PREFIX,
        parent=django_strawberry_framework,
        attr="auth",
    ):
        async with _open_ws(router, cookie=cookie) as communicator:
            message = await _ws_operation(communicator, "{ username }", op_id="1")

        assert message["type"] == "next", message
        assert json_at(message, "payload", "data") == {"username": "import_boundary_probe"}

        assert session_store_module.__name__ in sys.modules
        imported_auth = sorted(
            name for name in sys.modules if name.startswith(_AUTH_SUBSYSTEM_PREFIX)
        )
        assert imported_auth == [], (
            "the WebSocket revalidation imported the opt-in auth subsystem "
            f"({_AUTH_SUBSYSTEM_MODULES} must stay absent): {imported_auth}"
        )


@pytest.mark.django_db(transaction=True)
async def test_a_real_second_request_logout_denies_the_next_operation_on_the_open_socket() -> None:
    """Spec-046 Decision 16: the separate request is a REAL request.

    The direct-ORM revocation rows - session flushed, user disabled, password
    rotated - mutate the store in place: precise unit controls, but none
    of them exercises a second HTTP request's own session lifecycle. This row does:
    while the socket stays open, an ``AsyncClient`` posts to a probe URLConf view that calls Django's own
    ``django.contrib.auth.logout``, so ``SessionMiddleware`` loads the session
    from the cookie, the engine flushes the record, and the response expires the
    cookie - the real revocation path a logout view, a cookie change, or a session
    backend swap would break while every direct-mutation row stayed green.

    The helper it delegates the request to is what makes it a proof rather than a
    coincidence: the second request reports the session key and actor it resolved,
    and the helper asserts it targeted the SAME session as the socket before this
    row asserts the denial. Only then is operation 2 on the ORIGINAL communicator -
    no reconnect, same handshake - refused, by the connection-level close.

    Fakeshop has no ``config/asgi.py`` or WebSocket mount (rungs 1-3). Live HTTP
    sibling: ``examples/fakeshop/test_query/test_transport_api.py``.
    """
    _user, cookie, session_key = await _make_user_and_session("logout_probe")
    router = _router()

    async with _open_ws(router, cookie=cookie) as communicator:
        first = await _ws_operation(communicator, "{ username }", op_id="1")
        assert first["type"] == "next", first
        assert json_at(first, "payload", "data") == {"username": "logout_probe"}

        await _logout_through_a_real_second_request(session_key, "logout_probe")

        await _send_operation(communicator, "{ username }", op_id="2")
        closed, frames = await _drain_until_close(communicator)

    assert frames == [], frames
    _assert_revoked_close(closed)


# ---------------------------------------------------------------------------
# Channels-present: the OUTBOUND checkpoint. Admission cannot see an operation
# twice - both protocols park an admitted operation in their own result loop - so these rows drive operations
# that are still in flight when the session is revoked, and assert what the
# socket refuses to emit.
#
# Every row below owns its operation's timeline through ``_OperationController``
# and asserts three things a "no frame arrived" check cannot: that the payload
# really was produced (``emitted``), that the connection closed with the one
# documented code, and that the operation was unwound rather than abandoned
# (``finalized``).
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("subprotocol", [_TRANSPORT_WS, _LEGACY_WS])
@pytest.mark.parametrize("session_engine", _SERVER_SIDE_ENGINES)
@pytest.mark.django_db(transaction=True)
async def test_a_running_subscription_cannot_emit_a_result_after_revocation(
    session_engine: str,
    subprotocol: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A revoked session cannot emit a result on an already-running subscription.

    Holds on both protocols, under every server-side session engine.

    The sequence: authenticate, start a multi-yield subscription while the
    session is valid, receive result 1, log out through a
    **real second HTTP request** while the subscription stays open, then release
    result 2. Result 2 is produced by the resolver and never reaches the wire;
    the whole socket closes with ``4403`` instead.

    Without the outbound checkpoint this row's ``frames`` would carry result 2 -
    upstream's ``run_operation`` / ``handle_async_results`` loop sends every later
    result without returning through the admission method, which is why
    ``Subscription.tick`` (one yield, then completion) could not detect it.

    The three tail assertions are the rest of the contract. ``emitted`` proves the
    payload existed and was suppressed rather than never generated. ``finalized``
    proves the operation was unwound - the generator's ``finally`` ran, because the
    refused frame ended the operation and closed its source - rather than left
    suspended for the interpreter's asyncgen finalizer. And the empty task set
    proves upstream's own disconnect / shutdown path finished the teardown: no
    operation task, no close attempt still in flight, no unawaited coroutine, no
    lingering async generator, under a suite that treats every warning as an error.

    Fakeshop has no ``config/asgi.py`` or WebSocket mount (rungs 1-3). Live HTTP
    sibling: ``examples/fakeshop/test_query/test_transport_api.py``.
    """
    monkeypatch.setattr(settings, "SESSION_ENGINE", session_engine)
    _user, cookie, session_key = await _make_user_and_session("running_probe")
    controller = _controller("running")
    probe = _instrument_revalidation(monkeypatch)
    router = _router()
    _operation_frame, success_frame = _PROTOCOL_FRAMES[subprotocol]

    async with _open_ws(router, cookie=cookie, subprotocol=subprotocol) as communicator:
        await _send_operation(communicator, _controlled_subscription("running"), op_id="1")
        await _reached(controller.started, "the operation was never admitted")

        controller.release(0)
        first = await _receive_json(communicator)
        assert first["type"] == success_frame, first
        assert json_at(first, "payload", "data") == {"controlled": "running-1"}
        # One read per checkpoint: this operation's admission, then its result.
        assert probe.reads == 2

        await _logout_through_a_real_second_request(session_key, "running_probe")

        controller.release(1)
        closed, frames = await _drain_until_close(communicator)

    assert frames == [], frames
    _assert_revoked_close(closed)
    assert controller.emitted == ["running-1", "running-2"]
    assert probe.reads == 3
    assert controller.finalized, "the subscription generator was never unwound"
    assert [task for task in asyncio.all_tasks() if task is not asyncio.current_task()] == []


@pytest.mark.parametrize("subprotocol", [_TRANSPORT_WS, _LEGACY_WS])
@pytest.mark.django_db(transaction=True)
async def test_a_logout_elsewhere_leaves_a_signed_cookie_socket_open(
    subprotocol: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The documented limit: a signed-cookie session has no record a logout could delete.

    The same second HTTP request that ends a server-side session only expires the
    browser's cookie here. The cookie the socket was opened with still verifies, so
    the running subscription keeps emitting and a new operation is admitted, on both
    protocols.

    Fakeshop has no ``config/asgi.py`` or WebSocket mount (rungs 1-3). Live HTTP
    sibling: ``examples/fakeshop/test_query/test_transport_api.py``.
    """
    monkeypatch.setattr(settings, "SESSION_ENGINE", _SIGNED_COOKIE_ENGINE)
    _user, cookie, session_key = await _make_user_and_session("signed_probe")
    controller = _controller("signed")
    _operation_frame, success_frame = _PROTOCOL_FRAMES[subprotocol]

    async with _open_ws(_router(), cookie=cookie, subprotocol=subprotocol) as communicator:
        await _send_operation(communicator, _controlled_subscription("signed"), op_id="1")
        await _reached(controller.started, "the operation was never admitted")

        await _logout_through_a_real_second_request(session_key, "signed_probe")

        controller.release(0)
        emitted = await _receive_json(communicator)
        assert emitted["type"] == success_frame, emitted
        assert json_at(emitted, "payload", "data") == {"controlled": "signed-1"}

        admitted = _controller("signed-next")
        await _send_operation(communicator, _controlled_subscription("signed-next"), op_id="2")
        await _reached(admitted.started, "the operation after the logout was never admitted")


@pytest.mark.parametrize("subprotocol", [_TRANSPORT_WS, _LEGACY_WS])
@pytest.mark.django_db(transaction=True)
async def test_a_valid_session_keeps_a_running_subscription_emitting_every_result(
    subprotocol: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The required control: the gate is not a mute button.

    The same socket, the same controlled subscription, and no revocation: both
    results arrive, in order, and the connection stays open. Without this row the
    suppression row above would be satisfied by an implementation that simply
    stopped emitting subscription results, and the read accounting would be
    satisfied by one that never revalidated at all - here it is one read per
    checkpoint, so admission plus two results is three.

    This is also the only row where information-bearing frames actually go out, so
    it is where the lease's placement is pinned: both sends happened while the
    connection's actor lease was still HELD. Releasing the lease after
    validation instead - the mutation the design explicitly rules out - changes
    nothing observable on the wire in this harness (see ``_record_outbound_gate``),
    so without this assertion that mutation would pass the whole suite.

    Fakeshop has no ``config/asgi.py`` or WebSocket mount (rungs 1-3). Live HTTP
    sibling: ``examples/fakeshop/test_query/test_transport_api.py``.
    """
    _user, cookie, _session_key = await _make_user_and_session("control_probe")
    controller = _controller("control")
    gate = _record_outbound_gate(monkeypatch)
    probe = _instrument_revalidation(monkeypatch)
    router = _router()
    _operation_frame, success_frame = _PROTOCOL_FRAMES[subprotocol]

    async with _open_ws(router, cookie=cookie, subprotocol=subprotocol) as communicator:
        await _send_operation(communicator, _controlled_subscription("control"), op_id="1")
        await _reached(controller.started, "the operation was never admitted")

        messages: list[dict[object, object]] = []
        for index in range(2):
            controller.release(index)
            messages.append(await _receive_json(communicator))

        assert [
            (message["type"], json_at(message, "payload", "data", "controlled"))
            for message in messages
        ] == [(success_frame, "control-1"), (success_frame, "control-2")], messages
        # Still open: nothing closed the socket, and nothing else is queued.
        assert await communicator.receive_nothing(timeout=0.2)

    assert probe.reads == 3
    assert controller.emitted == ["control-1", "control-2"]
    # Every frame that DID go out went out under the connection's actor lease.
    assert gate.entries == ["1", "1"]
    assert gate.sends_under_lease == [True, True]
    # Upstream's teardown cancelled the still-running subscription on disconnect.
    assert controller.finalized


# ---------------------------------------------------------------------------
# The production error policy on streamed frames (spec-048 Decision 11).
#
# A query's errors are masked by the schema extension's operation teardown, which
# for a single-result operation IS the response. A subscription delivers one
# result per EVENT and that teardown runs only when the operation ends, so the
# per-event seam is the extension's ``on_stream_result`` hook. These rows drive
# the WebSocket transport end to end.
# ---------------------------------------------------------------------------

_LEAKY_SUBSCRIPTION = "subscription { leaky { label boom } }"

#: 32 lowercase hex characters and nothing else - the pinned ``uuid4().hex`` shape.
_CORRELATION_ID_PATTERN = re.compile(r"\A[0-9a-f]{32}\Z")


def _masking_schema(**schema_kwargs: object) -> DjangoSchema:
    """Build a ``DjangoSchema`` over this module's ORM-free operations.

    ``DjangoSchema`` rather than the module's plain ``SCHEMA`` because the policy
    under test is a ``DjangoSchema`` surface: it resolves ``schema.error_policy``
    at construction, which is what both rows configure. Declares no
    ``DjangoType``, so the package registry is untouched.
    """
    return call_forwarded(
        DjangoSchema,
        (),
        {"query": Query, "subscription": Subscription, **schema_kwargs},
    )


@pytest.mark.parametrize("subprotocol", [_TRANSPORT_WS, _LEGACY_WS])
@pytest.mark.django_db(transaction=True)
async def test_every_subscription_event_is_masked_before_it_reaches_the_wire(
    subprotocol: str,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Each event's own errors are masked, on both protocols, not just the last one.

    The defect this row exists to catch is subtle and total: masking installed
    only on the operation-teardown seam is a no-op for a subscription, because
    every event has already been serialized and sent by the time the operation
    ends. So the row reads TWO events off the wire and requires both of them
    masked, with a DIFFERENT correlation id each - one shared id would mean one
    masking pass over a final result rather than a pass per delivery.

    ``data`` is asserted alongside the errors because masking must not cost the
    client the part of the event that succeeded, and the raw frame text is
    searched for the exception's own string because "the message was replaced" and
    "the message is gone" are different claims.

    Fakeshop has no ``config/asgi.py`` or WebSocket mount (rungs 1-3). Live HTTP
    sibling: ``examples/fakeshop/test_query/test_transport_api.py``.
    """
    caplog.set_level(logging.ERROR, logger="django_strawberry_framework")
    router = _router(_masking_schema())
    _operation_frame, success_frame = _PROTOCOL_FRAMES[subprotocol]

    async with _open_ws(router, subprotocol=subprotocol) as communicator:
        await _send_operation(communicator, _LEAKY_SUBSCRIPTION, op_id="1")
        messages = [await _receive_json(communicator) for _ in range(2)]

    assert [message for message in messages if _EVENT_SENSITIVE in json.dumps(message)] == []
    # The failing field is still named: the client wrote the query.
    assert [
        (
            message["type"],
            json_at(message, "payload", "data"),
            [
                (json_at(error, "message"), json_at(error, "path"))
                for error in json_list(message, "payload", "errors")
            ],
        )
        for message in messages
    ] == [
        (
            success_frame,
            {"leaky": {"label": "ok", "boom": None}},
            [(DEFAULT_ERROR_POLICY.message, ["leaky", "boom"])],
        ),
    ] * 2, messages
    correlation_ids = [
        json_at(
            message,
            "payload",
            "errors",
            0,
            "extensions",
            DEFAULT_ERROR_POLICY.correlation_extension_key,
        )
        for message in messages
    ]
    assert [
        value
        for value in correlation_ids
        if not (isinstance(value, str) and _CORRELATION_ID_PATTERN.fullmatch(value))
    ] == [], correlation_ids
    assert len({str(value) for value in correlation_ids}) == 2, correlation_ids
    # Each id resolves to its own server-side record carrying the real exception.
    logged = "\n".join(record.getMessage() for record in caplog.records)
    assert [
        value for value in correlation_ids if not (isinstance(value, str) and value in logged)
    ] == [], correlation_ids
    assert any(
        isinstance(record.exc_info[1], ValueError) for record in caplog.records if record.exc_info
    )


@pytest.mark.django_db(transaction=True)
async def test_the_subscription_seam_masks_only_what_the_policy_asks_it_to() -> None:
    """The opt-out reaches the per-event seam too, so the seam is not a blanket rewrite.

    The control for the row above: the same subscription on a schema built with
    ``error_policy={"enabled": False}`` delivers the resolver's own message. Without
    it, an implementation that unconditionally replaced every subscription error
    would pass the masking row while ignoring the policy entirely - and a consumer
    who owns their own masking would have no way back to their own text.

    Fakeshop has no ``config/asgi.py`` or WebSocket mount (rungs 1-3). Live HTTP
    sibling: ``examples/fakeshop/test_query/test_transport_api.py``.
    """
    router = _router(_masking_schema(error_policy={"enabled": False}))

    async with _open_ws(router) as communicator:
        await _send_operation(communicator, _LEAKY_SUBSCRIPTION, op_id="1")
        message = await _receive_json(communicator)

    assert message["type"] == "next", message
    error = json_object(message, "payload", "errors", 0)
    error_message = error["message"]
    assert isinstance(error_message, str), error
    assert _EVENT_SENSITIVE in error_message, error
    assert "extensions" not in error or error["extensions"] is None, error


def _raise_event_sensitive() -> None:
    """Raise a plain exception carrying the sensitive string."""
    raise ValueError(_EVENT_SENSITIVE)


class _OperationSetupFailure(SchemaExtension):
    """A consumer extension whose operation setup raises before the stream has a frame."""

    @override
    def on_operation(self) -> Iterator[None]:
        """Raise the sensitive string as the operation begins."""
        _raise_event_sensitive()
        yield


@pytest.mark.parametrize(
    ("subprotocol", "error_path"),
    [
        # graphql-transport-ws sends a list of errors, legacy graphql-ws one error object.
        pytest.param(_TRANSPORT_WS, ("payload", 0), id=_TRANSPORT_WS),
        pytest.param(_LEGACY_WS, ("payload",), id=_LEGACY_WS),
    ],
)
@pytest.mark.django_db(transaction=True)
async def test_a_hook_failure_before_the_first_frame_reaches_the_socket_masked(
    subprotocol: str,
    error_path: tuple[str | int, ...],
    caplog: pytest.LogCaptureFixture,
) -> None:
    """A hook exception escaping a stream before any frame arrives as one masked error frame.

    An ``on_operation`` setup failure escapes the stream before any frame, and
    the socket would carry no error entry for the operation at all. The schema
    sends the policy message and a correlation id in the protocol's
    operation-scoped ``error`` frame instead, and that id names the server-side
    record of the hook's own exception.

    Fakeshop has no ``config/asgi.py`` or WebSocket mount (rungs 1-3). Live HTTP
    sibling: ``examples/fakeshop/test_query/test_error_policy_api.py``.
    """
    caplog.set_level(logging.ERROR, logger="django_strawberry_framework")
    router = _router(_masking_schema(extensions=[_OperationSetupFailure]))

    async with _open_ws(router, subprotocol=subprotocol) as communicator:
        await _send_operation(communicator, _LEAKY_SUBSCRIPTION, op_id="1")
        message = await _receive_json(communicator)

    assert message["type"] == "error", message
    assert _EVENT_SENSITIVE not in json.dumps(message), message
    error = json_object(message, *error_path)
    assert error["message"] == DEFAULT_ERROR_POLICY.message, error
    correlation_id = json_at(error, "extensions", DEFAULT_ERROR_POLICY.correlation_extension_key)
    assert isinstance(correlation_id, str), error
    assert _CORRELATION_ID_PATTERN.fullmatch(correlation_id), correlation_id
    records = [
        record
        for record in caplog.records
        if record.name == "django_strawberry_framework" and correlation_id in record.getMessage()
    ]
    assert len(records) == 1, caplog.records
    assert records[0].exc_info is not None
    assert isinstance(records[0].exc_info[1], ValueError)


def _failing_resolution_factory() -> SchemaExtension:
    """An ``extensions=`` entry that raises when an operation resolves it."""
    raise ValueError(_EVENT_SENSITIVE)


@pytest.mark.parametrize("query", ["{ ping }", "subscription { tick }"], ids=["query", "tick"])
@pytest.mark.parametrize(
    ("subprotocol", "error_path"),
    [
        # graphql-transport-ws sends a list of errors, legacy graphql-ws one error object.
        pytest.param(_TRANSPORT_WS, ("payload", 0), id=_TRANSPORT_WS),
        pytest.param(_LEGACY_WS, ("payload",), id=_LEGACY_WS),
    ],
)
@pytest.mark.django_db(transaction=True)
async def test_an_extension_resolution_failure_reaches_the_socket_masked(
    subprotocol: str,
    error_path: tuple[str | int, ...],
    query: str,
) -> None:
    """An entry failing to resolve is one masked ``error`` frame, and the socket goes on.

    Strawberry resolves the entries before the operation reads its document, so a query on
    legacy ``graphql-ws`` gets this answer rather than that protocol's "queries are not
    allowed". A second operation on the same socket is answered the same way under its own
    correlation id.

    Fakeshop has no ``config/asgi.py`` or WebSocket mount (rungs 1-3). Live HTTP
    sibling: ``examples/fakeshop/test_query/test_error_policy_api.py``.
    """
    router = _router(_masking_schema(extensions=[_failing_resolution_factory]))

    async with _open_ws(router, subprotocol=subprotocol) as communicator:
        messages = [await _ws_operation(communicator, query, op_id=op_id) for op_id in ("1", "2")]

    assert [(message["type"], message["id"]) for message in messages] == [
        ("error", "1"),
        ("error", "2"),
    ], messages
    assert _EVENT_SENSITIVE not in json.dumps(messages), messages
    errors = [json_object(message, *error_path) for message in messages]
    assert [error["message"] for error in errors] == [DEFAULT_ERROR_POLICY.message] * 2, errors
    correlation_ids = {
        str(json_at(error, "extensions", DEFAULT_ERROR_POLICY.correlation_extension_key))
        for error in errors
    }
    assert len(correlation_ids) == 2, correlation_ids
    assert all(_CORRELATION_ID_PATTERN.fullmatch(value) for value in correlation_ids), errors


@pytest.mark.django_db(transaction=True)
async def test_a_delayed_query_revoked_after_admission_never_sends_its_response(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The outbound checkpoint covers non-subscription operations too.

    A query is admitted, its resolver holds, the session is revoked, and the
    resolver then returns a perfectly good value. Upstream sends a query's single
    result through the very same ``Operation.send_next`` a subscription's results
    take, so the gate must refuse it identically - and ``emitted`` records that the
    resolver did run to completion, so this is a suppressed response rather than an
    aborted one.

    ``graphql-transport-ws`` only: the legacy protocol reaches Strawberry through
    ``Schema.subscribe`` and cannot execute a query at all (see
    ``Subscription.tick``).

    Fakeshop has no ``config/asgi.py`` or WebSocket mount (rungs 1-3). Live HTTP
    sibling: ``examples/fakeshop/test_query/test_transport_api.py``.
    """
    user, cookie, session_key = await _make_user_and_session("delayed_query_probe")
    controller = _controller("delayed")
    probe = _instrument_revalidation(monkeypatch)
    gate = _record_outbound_gate(monkeypatch)
    router = _router()

    async with _open_ws(router, cookie=cookie) as communicator:
        await _send_operation(communicator, _controlled_query("delayed"), op_id="1")
        await _reached(controller.started, "the operation was never admitted")
        assert probe.reads == 1

        await _flush_the_session(user, session_key)

        # Park the gate's read so the pre-denial actor can be taken off the live scope.
        probe.hold = asyncio.Event()
        controller.release(0)
        await _wait_until(lambda: probe.reads == 2, lambda: "the gate never revalidated")
        consumer = gate.consumers[0]
        stale = _connection_actor(consumer)
        assert stale.is_authenticated
        probe.hold.set()
        closed, frames = await _drain_until_close(communicator)
        assert _connection_actor(consumer) is stale

    assert frames == [], frames
    _assert_revoked_close(closed)
    assert controller.emitted == ["delayed-1"]
    assert probe.reads == 2


@pytest.mark.parametrize("subprotocol", [_TRANSPORT_WS, _LEGACY_WS])
@pytest.mark.django_db(transaction=True)
async def test_an_operation_error_produced_after_revocation_is_suppressed_by_the_close(
    subprotocol: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """An operation-scoped ``error`` frame is gated like a payload.

    Runtime resolver errors ride inside ``next`` / ``data``, but a pre-execution
    error travels as its own ``error`` frame - ``Operation.send_initial_errors`` on
    ``graphql-transport-ws``, the first-result branch of ``handle_async_results`` on
    legacy ``graphql-ws`` - and it can still disclose schema, validation,
    extension, or consumer-authored detail. So it is gated too, and the connection
    closure replaces it rather than following it: no ``error`` frame precedes the
    close, which is the whole point of not sending one (protocol asymmetry plus a
    second race, for a rejection the close already delivers).

    The gated extension is what makes the timing real rather than hopeful: a
    validation error is otherwise produced with no ``await`` the test body could
    interleave a revocation with.

    Fakeshop has no ``config/asgi.py`` or WebSocket mount (rungs 1-3). Live HTTP
    sibling: ``examples/fakeshop/test_query/test_transport_api.py``.
    """
    user, cookie, session_key = await _make_user_and_session("error_frame_probe")
    controller = _controller(_GATED_EXTENSION_CHANNEL)
    probe = _instrument_revalidation(monkeypatch)
    router = _router(GATED_SCHEMA)

    async with _open_ws(router, cookie=cookie, subprotocol=subprotocol) as communicator:
        await _send_operation(communicator, _INVALID_SUBSCRIPTION, op_id="1")
        await _reached(controller.started, "the operation was never admitted")
        assert probe.reads == 1

        await _flush_the_session(user, session_key)

        controller.release(0)
        closed, frames = await _drain_until_close(communicator)

    assert frames == [], frames
    _assert_revoked_close(closed)
    assert probe.reads == 2


@pytest.mark.django_db(transaction=True)
async def test_the_connection_lock_stops_a_sibling_payload_escaping_after_revocation(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """spec-046 Decision 16, the lease held through the send: the sibling race.

    The race the design exists to close: two operations on one socket, both
    authorized when they started. Operation ``a`` reaches the outbound checkpoint
    first and is held INSIDE its validation read; operation ``b`` produces its own
    result and queues at the connection's lease behind it; the session is then revoked
    while ``a`` is still holding. If the lease were released after validation rather
    than after the send, ``b`` could pass validation, ``a`` could observe the
    revocation and begin closing, and ``b``'s already authorized payload would
    still go out.

    "``b`` is queued at the lease" is asserted rather than assumed: the recorded
    gate entries show ``b`` inside the checkpoint while ``a`` holds the lease, and
    the read count shows ``b`` performed no read of its own - it cannot have got
    past the lease. After the release, ``a`` fails, the connection closes, and
    ``b``'s frame is refused from the connection-local flag with no extra read at
    all: three reads for two admissions and one validated result. Dropping the lease
    altogether is what that count catches - ``b`` would then validate concurrently
    and the row would see four reads - while the *placement* of the release is
    pinned by the control row's ``sends_under_lease``.

    Fakeshop has no ``config/asgi.py`` or WebSocket mount (rungs 1-3). Live HTTP
    sibling: ``examples/fakeshop/test_query/test_transport_api.py``.
    """
    user, cookie, session_key = await _make_user_and_session("sibling_probe")
    first_controller = _controller("sibling-a")
    second_controller = _controller("sibling-b")
    gate = _record_outbound_gate(monkeypatch)
    probe = _instrument_revalidation(monkeypatch)
    router = _router()

    async with _open_ws(router, cookie=cookie) as communicator:
        for op_id, channel in (("a", "sibling-a"), ("b", "sibling-b")):
            await _send_operation(communicator, _controlled_subscription(channel), op_id=op_id)
        await _reached(first_controller.started, "operation a was never admitted")
        await _reached(second_controller.started, "operation b was never admitted")
        assert probe.reads == 2

        # ``a`` enters the checkpoint and parks inside the validation read.
        probe.hold = asyncio.Event()
        probe.entered.clear()
        first_controller.release(0)
        await _reached(
            probe.entered,
            "operation a never reached the outbound checkpoint's validation read",
        )
        assert gate.entries == ["a"], gate.entries
        assert probe.reads == 3
        consumer = gate.consumers[0]
        assert _actor_lease_held(consumer)

        # ``b`` produces its result and can only wait for the lease.
        second_controller.release(0)
        await _wait_until(
            lambda: gate.entries == ["a", "b"],
            lambda: f"the sibling never reached the outbound checkpoint: {gate.entries}",
        )
        assert probe.reads == 3

        # The session is revoked while ``a`` still holds the lease.
        await _flush_the_session(user, session_key)
        probe.hold.set()

        closed, frames = await _drain_until_close(communicator)

    assert frames == [], frames
    _assert_revoked_close(closed)
    assert probe.reads == 3
    assert first_controller.emitted == ["sibling-a-1"]
    assert second_controller.emitted == ["sibling-b-1"]
    assert first_controller.finalized
    assert second_controller.finalized


@pytest.mark.django_db(transaction=True)
async def test_a_revoked_but_idle_socket_stays_open_until_its_next_protected_checkpoint(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """spec-046 Decision 16, the accepted idle consequence: event-driven, not polled.

    The contract's honest limit, pinned so it stays a decision rather than an
    accident. Detection is event-boundary-driven: nothing polls, so a revoked
    socket that produces no further events performs **zero** database reads and
    stays physically open. That is accepted because it has no authorization
    capability while idle - which this row demonstrates in both directions:
    connection-control traffic (``ping`` -> ``pong``) keeps working and costs
    nothing, and the very next protected checkpoint closes the connection.

    A row asserting only the close would be satisfied by a background monitor,
    which spec-046 Decision 16 rejects (it makes freshness a function of a detection
    interval and multiplies reads by idle connection count); the ``reads`` assertion
    across the idle window is what rules one out.

    Fakeshop has no ``config/asgi.py`` or WebSocket mount (rungs 1-3). Live HTTP
    sibling: ``examples/fakeshop/test_query/test_transport_api.py``.
    """
    user, cookie, session_key = await _make_user_and_session("idle_probe")
    probe = _instrument_revalidation(monkeypatch)
    router = _router()

    async with _open_ws(router, cookie=cookie) as communicator:
        first = await _ws_operation(communicator, "{ username }", op_id="1")
        assert first["type"] == "next", first
        assert probe.reads == 2

        await _flush_the_session(user, session_key)

        # Idle and revoked: no background read, no close of its own.
        assert await communicator.receive_nothing(timeout=0.2)
        assert probe.reads == 2

        # Connection control is delegated to upstream unchanged, and pays nothing.
        await communicator.send_json_to({"type": "ping"})
        assert await communicator.receive_json_from(timeout=10) == {"type": "pong"}
        assert probe.reads == 2

        await _send_operation(communicator, "{ username }", op_id="2")
        closed, frames = await _drain_until_close(communicator)

    assert frames == [], frames
    _assert_revoked_close(closed)
    assert probe.reads == 3


@pytest.mark.django_db(transaction=True)
async def test_the_connection_lock_never_serializes_a_second_connection(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """spec-046 Decision 16, the lease's blast radius: one socket, not the process.

    The other half of the head-of-line tradeoff, and the half that makes it
    acceptable. While socket 1 is parked INSIDE its critical section - holding its
    own actor lease across a session read - socket 2 runs a complete operation
    to a delivered result. A lock at module or class scope (the shape a "simpler"
    implementation reaches for) would have made socket 2 wait on a stranger's
    database read; a per-connection lease cannot, and the two distinct scopes
    holding two distinct leases are what that rests on.

    ``probe.hold_key`` is why socket 2's own reads are not parked by the same probe:
    only socket 1's session key is held.

    Fakeshop has no ``config/asgi.py`` or WebSocket mount (rungs 1-3). Live HTTP
    sibling: ``examples/fakeshop/test_query/test_transport_api.py``.
    """
    _first_user, first_cookie, first_key = await _make_user_and_session("blast_radius_one")
    _second_user, second_cookie, _second_key = await _make_user_and_session("blast_radius_two")
    controller = _controller("blast-radius")
    gate = _record_outbound_gate(monkeypatch)
    probe = _instrument_revalidation(monkeypatch)
    router = _router()

    async with _open_ws(router, cookie=first_cookie) as first_socket:
        await _send_operation(
            first_socket,
            _controlled_subscription("blast-radius"),
            op_id="1",
        )
        await _reached(controller.started, "the operation was never admitted")

        # Park socket 1 inside its critical section, holding its own lock.
        probe.hold = asyncio.Event()
        probe.hold_key = first_key
        probe.entered.clear()
        controller.release(0)
        await _reached(probe.entered, "socket 1 never reached its validation read")
        first_consumer = gate.consumers[0]
        assert _actor_lease_held(first_consumer)

        # A DIFFERENT connection is unaffected: full round trip, its own lease.
        async with _open_ws(router, cookie=second_cookie) as second_socket:
            message = await _ws_operation(second_socket, "{ username }", op_id="1")
            assert message["type"] == "next", message
            assert json_at(message, "payload", "data") == {"username": "blast_radius_two"}
            second_consumer = gate.consumers[-1]
            assert second_consumer is not first_consumer
            assert _actor_lease(second_consumer) is not _actor_lease(first_consumer)
            # Socket 1 is still parked, and its lease is still the only one held.
            assert _actor_lease_held(first_consumer)
            assert not _actor_lease_held(second_consumer)

        # Socket 1 then finishes normally - it was never revoked, only slow.
        probe.hold.set()
        first = await _receive_json(first_socket)
        assert first["type"] == "next", first
        assert json_at(first, "payload", "data") == {"controlled": "blast-radius-1"}

    assert gate.sends_under_lease == [True, True]


@pytest.mark.django_db(transaction=True)
async def test_a_positive_window_defers_the_close_on_a_running_subscription(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """spec-046 Decision 16, the window at the frame checkpoint: one read per window.

    The window's expanded meaning, measured where it is hardest to get right - a
    subscription that is already running. Result 1 goes out on the read its
    admission performed. The session is then revoked, and result 2 **still goes
    out**, because the window has not elapsed and the window is an explicit,
    documented revocation delay rather than a bug. Advancing the clock past it makes
    the next frame revalidate, fail, and close the connection.

    The read count is the point of the row: two delivered frames and a third
    refused one cost exactly ONE read while the window held, not one per frame. A
    positive window that only cached across admissions would show three.

    Fakeshop has no ``config/asgi.py`` or WebSocket mount (rungs 1-3). Live HTTP
    sibling: ``examples/fakeshop/test_query/test_transport_api.py``.
    """
    user, cookie, session_key = await _make_user_and_session("window_frame_probe")
    controller = _controller("window-frame")
    probe = _instrument_revalidation(monkeypatch)
    router = _router(websocket_revalidation_window=3600.0)

    async with _open_ws(router, cookie=cookie) as communicator:
        await _send_operation(communicator, _controlled_subscription("window-frame"), op_id="1")
        await _reached(controller.started, "the operation was never admitted")

        controller.release(0)
        first = await _receive_json(communicator)
        assert json_at(first, "payload", "data") == {"controlled": "window-frame-1"}
        assert probe.reads == 1

        await _flush_the_session(user, session_key)

        # Inside the accepted delay: the revoked session still emits.
        controller.release(1)
        inside = await _receive_json(communicator)
        assert json_at(inside, "payload", "data") == {"controlled": "window-frame-2"}
        assert probe.reads == 1

        advanced = time.monotonic() + 7200.0
        monkeypatch.setattr(consumers_module, "_monotonic", lambda: advanced)

        controller.release(2)
        closed, frames = await _drain_until_close(communicator)

    assert frames == [], frames
    _assert_revoked_close(closed)
    assert controller.emitted == ["window-frame-1", "window-frame-2", "window-frame-3"]
    assert probe.reads == 2
    assert controller.finalized


@pytest.mark.django_db(transaction=True)
async def test_connection_control_frames_never_reach_the_outbound_checkpoint(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """spec-046 Decision 16, frame-type discrimination: the negative half, on a valid socket.

    The fixture is deliberately a **valid** connection with a read counter, not a
    revoked one: on a revoked connection every frame is refused for a reason that
    has nothing to do with its type, which would prove nothing about the gated set.
    Here the socket is authorized throughout, so the recorded checkpoint entries are
    a direct census of which frames were gated.

    ``connection_ack`` (from ``_open_ws``), ``complete`` (from ``_ws_operation``),
    and ``pong`` all travel while exactly ONE frame - the operation's ``next`` -
    reaches the checkpoint, and the read count stays at the two the operation's own
    two checkpoints paid. Gating a control frame would price a keep-alive as an
    authorization event: the same socket would perform a session read per ping.

    Fakeshop has no ``config/asgi.py`` or WebSocket mount (rungs 1-3). Live HTTP
    sibling: ``examples/fakeshop/test_query/test_transport_api.py``.
    """
    _user, cookie, _session_key = await _make_user_and_session("control_frame_probe")
    gate = _record_outbound_gate(monkeypatch)
    probe = _instrument_revalidation(monkeypatch)
    router = _router()

    async with _open_ws(router, cookie=cookie) as communicator:
        # The acknowledgement is already behind us (``_open_ws`` asserts it) and it
        # cost nothing: no operation has run yet.
        assert probe.reads == 0
        assert gate.entries == []

        message = await _ws_operation(communicator, "{ username }", op_id="1")
        assert message["type"] == "next", message
        assert probe.reads == 2
        # The ``next`` frame was gated; the ``complete`` that followed it was not.
        assert gate.entries == ["1"]

        pongs: list[object] = []
        for _ in range(3):
            await communicator.send_json_to({"type": "ping"})
            pongs.append(await receive_json(communicator, timeout=10))
        assert pongs == [{"type": "pong"}] * 3

        assert probe.reads == 2
        assert gate.entries == ["1"]
        assert gate.sends_under_lease == [True]


#: Upstream's OWN default for ``max_subscriptions_per_connection``
#: (``strawberry/channels/handlers/ws_handler.py::GraphQLWSConsumer.__init__``, and
#: the same value on ``AsyncBaseHTTPView``). RE-TYPED, like every other floor
#: constant in this module: if upstream changes the default the row below stops
#: reaching the limit frame and says so, instead of silently pinning nothing. The
#: router exposes no knob for it, which is exactly why the number matters: without
#: it the guard it makes reachable cannot be driven at all.
_UPSTREAM_SUBSCRIPTION_LIMIT = 100


@pytest.mark.parametrize("subprotocol", [_TRANSPORT_WS, _LEGACY_WS])
@pytest.mark.django_db(transaction=True)
async def test_the_subscription_limit_error_frame_is_gated_from_the_connections_own_task(
    subprotocol: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The outbound checkpoint reached from ``run_task``.

    The ONE production path that reaches the outbound checkpoint from the
    connection's own message-loop task rather than from an operation task: both
    protocols emit their subscription-limit ``error`` frame from inside
    ``handle_subscribe`` / ``handle_start``, i.e. from the message loop itself,
    after the package's admission hook has already passed. There is no operation of
    the package's to stop here, so the close alone is the whole rejection - and the
    message loop must be left to unwind normally, because it is what cancels and
    awaits the hundred operations still registered.

    Reaching it needs no new seam and no injected consumer - only upstream's own
    default limit, which is ``100`` rather than ``None``. So the row opens
    ``_UPSTREAM_SUBSCRIPTION_LIMIT`` controlled operations that never complete, sends
    one more, and lets the revalidation invalidate on the read the 101st operation's
    OUTBOUND checkpoint takes (its admission read, number 101, still succeeds). The
    frame is then suppressed, the connection revoked, and the socket closed.

    What the four assertions pin, separately:

    - ``frame_types`` / ``entries`` - exactly one frame reached the checkpoint, it was
      the ``error`` frame, and it belonged to the over-limit operation. Nothing else on
      a 101-operation socket is information-bearing.
    - ``from_run_task`` - it arrived on ``consumer.run_task``, which is the branch
      condition itself.
    - ``frames == []`` plus the ``4403`` close - the limit message never reached the
      wire, and the client's answer is the same non-disclosing close every other
      revocation produces. Upstream would have sent ``"Subscription limit reached"``.
    - ``run_task`` finished normally rather than cancelled. Aborting the connection's
      own task here would abort the disconnect/shutdown path that has to cancel and
      await the remaining operations, and would surface ``CancelledError`` out of the
      ASGI application. With 100 operations still registered, that is not a
      theoretical difference.

    Deliberately NOT lowered: the limit is upstream's, so the cost of the row (a
    hundred admissions, ~1s) is the cost of testing the real path rather than a
    configured stand-in the router cannot even express.

    Fakeshop has no ``config/asgi.py`` or WebSocket mount (rungs 1-3). Live HTTP
    sibling: ``examples/fakeshop/test_query/test_transport_api.py``.
    """
    _user, cookie, _key = await _make_user_and_session(f"limit_probe_{subprotocol[:9]}")
    gate = _record_outbound_gate(monkeypatch)
    probe = _instrument_revalidation(monkeypatch)
    over_limit_id = str(_UPSTREAM_SUBSCRIPTION_LIMIT)
    router = _router()

    async with _open_ws(router, cookie=cookie, subprotocol=subprotocol) as communicator:
        for index in range(_UPSTREAM_SUBSCRIPTION_LIMIT):
            channel = f"limit-{index}"
            _controller(channel)
            await _send_operation(
                communicator,
                _controlled_subscription(channel),
                op_id=str(index),
            )
        await _wait_until(
            lambda: probe.reads == _UPSTREAM_SUBSCRIPTION_LIMIT,
            lambda: f"not every operation was admitted: {probe.reads}",
            # 100 session revalidations over a contended Postgres (the
            # package-core shard under xdist) exceeded the 5s default; 30s
            # is still a stuck-run bound, not a sleep.
            tries=15000,
        )

        # From here the NEXT read fails: operation 101's admission is read 101 and
        # still valid, its ``error`` frame's outbound checkpoint is read 102 and is not.
        probe.invalidate_after = _UPSTREAM_SUBSCRIPTION_LIMIT + 1
        _controller("limit-over")
        await _send_operation(
            communicator,
            _controlled_subscription("limit-over"),
            op_id=over_limit_id,
        )
        closed, frames = await _drain_until_close(communicator)
        consumer = gate.consumers[0]

    assert frames == [], frames
    _assert_revoked_close(closed)
    assert gate.frame_types == ["error"], gate.frame_types
    assert gate.entries == [over_limit_id], gate.entries
    assert gate.from_run_task == [True], gate.from_run_task
    assert probe.reads == _UPSTREAM_SUBSCRIPTION_LIMIT + 2
    # The guard's direction: the message loop was left to unwind normally.
    run_task = _message_loop_task(consumer)
    assert run_task is not None
    assert run_task.done()
    assert not run_task.cancelled()


# ---------------------------------------------------------------------------
# Channels-present: how a revoked operation STOPS, and how its close SETTLES.
#
# The rows above all revoke an operation that was suspended on an ``await`` of
# its own - a released gate, a session read - so they can be satisfied by an
# implementation that only ever unwinds an operation at a suspension point it was
# already sitting on. The rows below remove both of those conveniences: an
# operation whose every later result is already available (nothing suspends, so
# nothing delivers), and a close the transport holds open or refuses outright
# (so "revoked" and "closed" are visibly different facts).
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("subprotocol", [_TRANSPORT_WS, _LEGACY_WS])
@pytest.mark.django_db(transaction=True)
async def test_a_revoked_operation_stops_when_its_every_later_result_is_already_available(
    subprotocol: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A revoked operation ends deterministically, without a suspension point.

    The hard case for stopping an admitted operation, on both protocols. The burst
    subscription has no ``await`` between its yields, so the whole
    produce-gate-suppress-produce cycle can run without handing control back to the
    event loop - and a stop protocol built on requesting cancellation never gets a
    reschedule to deliver the request on. Such an implementation drives every one of
    the ``_BURST_RESULTS`` results into the gate, holds the loop while it does, and
    lets the generator's ``finally`` run only when the sequence is exhausted.

    So the assertions are about WHEN it stopped, not merely that the wire stayed
    quiet:

    - ``emitted`` is exactly one value. The revocation is decided while the FIRST
      result is at the outbound checkpoint, and the result source is asked for
      nothing after that - the suppressed frame's own value is the last one the
      resolver ever produces.
    - the generator's ``finally`` ran, and the operation's own task finished, both
      before the socket's teardown has begun (the assertions are inside the open
      socket, and the sibling below is still running).
    - the sentinel task advanced, so the loop kept scheduling other work throughout.
    - the sibling operation - admitted while the session was valid, and holding a
      payload of its own - is left to upstream's disconnect path, which cancels and
      awaits it; its ``finally`` runs only after the socket is torn down.

    Fakeshop has no ``config/asgi.py`` or WebSocket mount (rungs 1-3). Live HTTP
    sibling: ``examples/fakeshop/test_query/test_transport_api.py``.
    """
    _user, cookie, _key = await _make_user_and_session(f"burst_probe_{subprotocol[:9]}")
    controller = _controller("burst")
    sibling = _controller("burst-sibling")
    gate = _record_outbound_gate(monkeypatch)
    probe = _instrument_revalidation(monkeypatch)
    router = _router()

    async with _open_ws(router, cookie=cookie, subprotocol=subprotocol) as communicator:
        await _send_operation(communicator, _controlled_subscription("burst-sibling"), op_id="1")
        await _reached(sibling.started, "the sibling operation was never admitted")
        assert probe.reads == 1

        # The burst's admission is read 2 and succeeds; its first outbound frame is
        # read 3 and does not.
        probe.invalidate_after = 2
        async with _loop_sentinel() as sentinel:
            await _send_operation(communicator, _burst_subscription("burst"), op_id="2")
            closed, frames = await _drain_until_close(communicator)

            def _revoked_operation_finished() -> object:
                return gate.tasks and gate.tasks[0].done()

            await _wait_until(
                _revoked_operation_finished,
                lambda: f"the revoked operation never finished: {gate.tasks}",
            )

        assert frames == [], frames
        _assert_revoked_close(closed)
        # Only the burst's own suppressed frame reached the checkpoint, on the
        # burst operation's task rather than the connection's message loop.
        assert gate.entries == ["2"], gate.entries
        assert gate.from_run_task == [False], gate.from_run_task
        assert controller.emitted == ["burst-1"], len(controller.emitted)
        assert controller.finalized, "the burst generator was not closed at the revocation"
        assert sentinel.ticks > 0, "the event loop was monopolized by the revoked operation"
        # The sibling is still parked on its own gate: stopping the revoked
        # operation is not stopping the connection's other work.
        assert not sibling.finalized
        assert sibling.emitted == []

    # Upstream's own teardown finished the siblings.
    assert sibling.finalized
    assert probe.reads == 3


@pytest.mark.parametrize("subprotocol", [_TRANSPORT_WS, _LEGACY_WS])
@pytest.mark.django_db(transaction=True)
async def test_a_client_cancelling_the_detecting_operation_cannot_abandon_the_close(
    subprotocol: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The close belongs to the CONNECTION, not to whichever operation observed it.

    Both protocols let a client cancel one of its own operations - ``complete`` on
    graphql-transport-ws, ``stop`` on legacy graphql-ws - and both reach
    ``cleanup_operation``, which cancels that operation's task. So the operation
    that happens to detect a revocation can be taken away by the client at any
    moment, including while the transport still has the ``4403`` back-pressured with
    its bytes uncommitted. If the close ran on that operation's task, the promised
    non-disclosing close would simply never arrive, while the message loop kept
    serving control frames on a socket the package claims it terminated.

    The row drives exactly that: park the transport's close, cancel the detecting
    operation through the protocol's OWN cancel frame, then release the park.
    Afterwards the close has been committed EXACTLY once - one attempt reached the
    transport, one ``4403`` reached the wire - and the teardown completes. One
    attempt is the whole point in both directions: a later checkpoint must not
    inherit a false "already closed", and the ordinary path must never put two
    ``4403`` frames on the wire.

    Fakeshop has no ``config/asgi.py`` or WebSocket mount (rungs 1-3). Live HTTP
    sibling: ``examples/fakeshop/test_query/test_transport_api.py``.
    """
    _user, cookie, _key = await _make_user_and_session(f"parked_close_{subprotocol[:9]}")
    controller = _controller("parked-close")
    close_probe = _instrument_consumer_close(monkeypatch)
    close_probe.park = asyncio.Event()
    gate = _record_outbound_gate(monkeypatch)
    probe = _instrument_revalidation(monkeypatch)
    router = _router()

    async with _open_ws(router, cookie=cookie, subprotocol=subprotocol) as communicator:
        await _send_operation(communicator, _controlled_subscription("parked-close"), op_id="1")
        await _reached(controller.started, "the operation was never admitted")
        assert probe.reads == 1

        # Its first result reaches the gate on a read that fails, and the close it
        # starts parks with nothing written.
        probe.invalidate_after = 1
        controller.release(0)
        await _reached(close_probe.entered, "the revocation never reached the transport close")
        assert close_probe.calls == [(_REVOKED_CLOSE_CODE, _REVOKED_CLOSE_REASON)]
        detecting_task = gate.tasks[0]
        assert not detecting_task.done()

        # The client cancels the very operation that observed the revocation.
        await communicator.send_json_to(
            {"type": _PROTOCOL_CANCEL_FRAMES[subprotocol], "id": "1"},
        )

        def _detecting_task_done() -> object:
            return detecting_task.done()

        await _wait_until(
            _detecting_task_done,
            lambda: f"the client's cancel frame never reached the operation: {detecting_task}",
        )
        # Gone, and gone while the transport still has the close open.
        assert len(close_probe.calls) == 1

        close_probe.park.set()
        closed, frames = await _drain_until_close(communicator)

    # No payload escaped, and the gated set is what this row measures: the park
    # holds the close open long enough for the client's cancellation to be
    # acknowledged, and on the legacy protocol that acknowledgement is upstream's
    # own ``complete`` - a delegated frame, whose fate on an already-revoked
    # connection belongs to the suppression rows below rather than to this one.
    assert [frame for frame in frames if frame["type"] in _GATED_FRAME_TYPES] == [], frames
    _assert_revoked_close(closed)
    # One attempt, one 4403: the cancellation neither abandoned the close nor
    # earned the connection a second one.
    assert close_probe.calls == [(_REVOKED_CLOSE_CODE, _REVOKED_CLOSE_REASON)]
    assert probe.reads == 2


@pytest.mark.django_db(transaction=True)
async def test_a_close_that_raised_is_retried_by_the_next_permitted_checkpoint(
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """A failed close is not a completed close.

    Nothing upstream records that a close was sent, so the package has to - and a
    single flag standing for "revocation decided" AND "close committed" records a
    close that RAISED as one that succeeded. Every later checkpoint then reads
    "already closed" and sends nothing, so the promised ``4403`` never arrives even
    though the transport is still there and would accept it.

    Here the first attempt raises ``OSError`` - a disconnected transport, a server
    state assertion and an ``OSError`` being the realistic set - and the failure is
    reported through the package logger with its traceback rather than swallowed.
    Operation 3, the next permitted checkpoint, then starts exactly ONE new attempt,
    which succeeds and puts the documented close on the wire. Two attempts, one
    ``4403``, one log record.

    The information-bearing gate never depended on any of this: operation 2's own
    payload was suppressed before the close was ever attempted, which is why a
    failing close is a connection-contract defect rather than a disclosure.

    Fakeshop has no ``config/asgi.py`` or WebSocket mount (rungs 1-3). Live HTTP
    sibling: ``examples/fakeshop/test_query/test_transport_api.py``.
    """
    user, cookie, session_key = await _make_user_and_session("close_retry_probe")
    close_probe = _instrument_consumer_close(monkeypatch)
    close_probe.failures = 1
    probe = _instrument_revalidation(monkeypatch)
    router = _router()

    with caplog.at_level(logging.ERROR, logger="django_strawberry_framework"):
        async with _open_ws(router, cookie=cookie) as communicator:
            first = await _ws_operation(communicator, "{ username }", op_id="1")
            assert first["type"] == "next", first

            await _flush_the_session(user, session_key)

            # Refused, and the close that should have followed it raised.
            await _send_operation(communicator, "{ username }", op_id="2")
            await _reached(close_probe.entered, "the revocation never reached the transport close")
            assert await communicator.receive_nothing(timeout=0.2)
            assert close_probe.calls == [(_REVOKED_CLOSE_CODE, _REVOKED_CLOSE_REASON)]

            # The next permitted checkpoint cannot inherit a false "already closed".
            await _send_operation(communicator, "{ username }", op_id="3")
            closed, frames = await _drain_until_close(communicator)

    assert frames == [], frames
    _assert_revoked_close(closed)
    assert close_probe.calls == [(_REVOKED_CLOSE_CODE, _REVOKED_CLOSE_REASON)] * 2
    records = _package_logger_records(caplog)
    assert [record.levelname for record in records] == ["ERROR"]
    assert all(record.exc_info is not None for record in records)
    # Both refusals were read-free: only operation 1's two checkpoints and
    # operation 2's failing revalidation paid a session read.
    assert probe.reads == 3


@pytest.mark.django_db(transaction=True)
async def test_the_revocation_close_retry_is_bounded_and_still_refuses_every_payload(
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """The retry is bounded, because checkpoints are client-driven.

    The other half of the retry policy. Checkpoints happen when a client sends
    something, so an unbounded retry would hand a client one attempted close per
    frame it chooses to provoke; and the realistic failures are not transient, so a
    third attempt cannot succeed where two did not. This adapter refuses every
    close, and the connection spends exactly two attempts however many checkpoints
    arrive afterwards.

    What must NOT degrade with it is the property the close was never carrying:
    every information-bearing frame stays refused. The last operation's resolver
    never runs and the socket emits nothing, on a connection the package could not
    close - which is why the gate is the security boundary and the close is the
    connection contract.

    Fakeshop has no ``config/asgi.py`` or WebSocket mount (rungs 1-3). Live HTTP
    sibling: ``examples/fakeshop/test_query/test_transport_api.py``.
    """
    user, cookie, session_key = await _make_user_and_session("close_bound_probe")
    close_probe = _instrument_consumer_close(monkeypatch)
    close_probe.failures = 99
    probe = _instrument_revalidation(monkeypatch)
    refused = _controller("close-bound-refused")
    router = _router()

    with caplog.at_level(logging.ERROR, logger="django_strawberry_framework"):
        async with _open_ws(router, cookie=cookie) as communicator:
            first = await _ws_operation(communicator, "{ username }", op_id="1")
            assert first["type"] == "next", first

            await _flush_the_session(user, session_key)

            silent: list[bool] = []
            for op_id in ("2", "3", "4"):
                close_probe.entered.clear()
                await _send_operation(communicator, "{ username }", op_id=op_id)
                silent.append(await communicator.receive_nothing(timeout=0.2))
            assert silent == [True, True, True]

            # Still fail-closed, with no close of its own left to spend.
            await _send_operation(
                communicator,
                _controlled_subscription("close-bound-refused"),
                op_id="5",
            )
            assert await communicator.receive_nothing(timeout=0.2)
            assert not refused.started.is_set(), "a revoked connection admitted another operation"

    assert close_probe.calls == [(_REVOKED_CLOSE_CODE, _REVOKED_CLOSE_REASON)] * 2
    records = _package_logger_records(caplog)
    assert [record.levelname for record in records] == ["ERROR", "ERROR"]
    # One failing revalidation, and every refusal behind it read-free.
    assert probe.reads == 3


# ---------------------------------------------------------------------------
# Channels-present: a close attempt cancelled before it began.
#
# Only the connection's last teardown cancels the attempt, and no checkpoint runs after
# that, so neither a client nor a server can show what the next checkpoint would do. The
# teardown itself is measured on real connections in the raw-ASGI section below.
# ---------------------------------------------------------------------------


class _ClosingSocket:
    """An adapter-shaped websocket that records the closes it is handed."""

    def __init__(self, ws_consumer: _ConsumerState) -> None:
        self.ws_consumer = ws_consumer
        self.closes: list[tuple[int, str]] = []

    async def close(self, *, code: int, reason: str) -> None:
        self.closes.append((code, reason))


async def test_a_close_cancelled_before_it_starts_is_final() -> None:
    """A close task cancelled before its body starts is not replaced by a second one.

    Only a close that RAISED is retried. The task never ran, so it recorded nothing; its own
    cancellation is what the next checkpoint reads.

    Fakeshop has no ``config/asgi.py`` or WebSocket mount (rungs 1-3). Live HTTP
    sibling: ``examples/fakeshop/test_query/test_transport_api.py``.
    """
    scope: dict[str, object] = {}
    # A signed-out actor: the checkpoint refuses it without a session read.
    session_store_module.connection_actor_state(scope).authenticated_provenance = True
    consumer = _ConsumerState(scope)
    websocket = _ClosingSocket(consumer)
    starter = asyncio.create_task(consumers_module._authorized_or_revoked(websocket))
    await asyncio.sleep(0)
    close = consumer.revocation_close
    assert close is not None
    close.cancel()

    assert await starter is False
    assert close.cancelled()
    assert await consumers_module._authorized_or_revoked(websocket) is False
    assert websocket.closes == []
    assert consumer.revocation_close is close


# ---------------------------------------------------------------------------
# Channels-present: what the package writes to a socket it has REFUSED.
#
# Every row above measures the frames the client can read up to the close. These
# measure the ordered TRANSPORT log instead, which is the only vantage point from
# which "nothing followed the 4403" is a statement at all - and the one
# the delegated frame path can be judged from, since a delegated frame never
# reaches the outbound checkpoint and so leaves no trace in ``_OutboundGateProbe``.
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("subprotocol", [_TRANSPORT_WS, _LEGACY_WS])
@pytest.mark.django_db(transaction=True)
async def test_a_revoked_operation_writes_nothing_after_the_revocation_close(
    subprotocol: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A revoked operation's ending puts nothing on the transport after the ``4403``.

    A revoked legacy graphql-ws operation's result loop ends NORMALLY, on a closed
    source, so upstream carries straight on to its own end-of-operation frame,
    ``handle_async_results``' ``complete``; on either protocol an operation past its
    last result does the same. That frame is not information-bearing, so it takes the
    adapter's delegated path, and without the revoked check on that path it is
    committed AFTER the close - a control frame arriving on a socket the package says
    it terminated.

    Under this harness that is one extra output message. On a real server it is a
    write past the protocol's open state, which raises inside upstream's own
    operation task - where ``run_operation``'s ``except Exception`` logs it as a
    worker-task failure and re-raises - so every revoked subscription would report
    an error. Neither consequence is visible to a row that stops draining at the
    close, which is why this one reads the ordered transport log.

    The tail is checked twice, and the second check is the load-bearing one: the
    teardown that follows the socket's disconnect cancels every registered
    operation, and on the legacy protocol a cancelled operation answers with a
    ``complete`` of its own. So "nothing after the close" has to survive the
    teardown, not merely the revocation.

    The row sends no client frame after the revocation. Closes are not gated by
    revocation, so a close the connection's message handling issues afterwards
    would still reach the transport; what this row pins is that the revoked
    operation and the teardown add nothing.

    Fakeshop has no ``config/asgi.py`` or WebSocket mount (rungs 1-3). Live HTTP
    sibling: ``examples/fakeshop/test_query/test_transport_api.py``.
    """
    user, cookie, session_key = await _make_user_and_session(f"after_close_{subprotocol[:9]}")
    controller = _controller("after-close")
    log = _record_the_transport(monkeypatch)
    probe = _instrument_revalidation(monkeypatch)
    router = _router()
    _operation_frame, success_frame = _PROTOCOL_FRAMES[subprotocol]

    async with _open_ws(router, cookie=cookie, subprotocol=subprotocol) as communicator:
        await _send_operation(communicator, _controlled_subscription("after-close"), op_id="1")
        await _reached(controller.started, "the operation was never admitted")

        controller.release(0)
        first = await _receive_json(communicator)
        assert first["type"] == success_frame, first

        await _flush_the_session(user, session_key)

        controller.release(1)
        closed, frames = await _drain_until_close(communicator)
        _assert_revoked_close(closed)
        assert frames == [], frames
        assert log.after_the_revocation_close() == [], log.messages

    # The teardown wrote nothing either, and the payload really was produced and
    # suppressed rather than never generated.
    assert log.after_the_revocation_close() == [], log.messages
    assert controller.emitted == ["after-close-1", "after-close-2"]
    assert controller.finalized
    assert probe.reads == 3


@pytest.mark.parametrize("subprotocol", [_TRANSPORT_WS, _LEGACY_WS])
@pytest.mark.django_db(transaction=True)
async def test_a_delegated_control_frame_is_suppressed_once_the_revocation_is_decided(
    subprotocol: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The cut-off is the DECISION, not the committed close - and it is not a mute.

    The window that distinguishes the two rulings, held open on purpose: the
    transport's close is parked, so the connection is decided-revoked with a close
    in flight and NOTHING yet committed. The socket is still physically open and
    upstream's message loop is still serving frames on it, because the parked close
    is awaited by the operation that observed the revocation rather than by the
    loop. A delegated frame written in that window is a frame written to a
    connection the package has already refused, so it is refused too. Keying the
    cut-off on the committed close instead would let every frame in this window
    out, and would let them out forever on a connection whose close attempts all
    failed.

    Both halves are the SAME provoked frame on the SAME socket, which is what makes
    this a gate rather than a mute: before the revocation the client asks for it and
    upstream's reply is committed; after the revocation the client asks again and
    nothing reaches the transport at all. The frame is per protocol only because the
    protocols differ in what a client can provoke (see
    ``_PROTOCOL_PROVOKED_CONTROL``); the path it takes through the adapter is the
    same delegated one on both.

    Reading the transport log rather than the communicator is what pins "suppressed
    rather than merely late": ``receive_nothing`` would be satisfied by a frame
    still queued behind the parked close.

    Fakeshop has no ``config/asgi.py`` or WebSocket mount (rungs 1-3). Live HTTP
    sibling: ``examples/fakeshop/test_query/test_transport_api.py``.
    """
    _user, cookie, _key = await _make_user_and_session(f"delegated_{subprotocol[:9]}")
    warm = _controller("delegated-warm")
    controller = _controller("delegated-refused")
    log = _record_the_transport(monkeypatch)
    close_probe = _instrument_consumer_close(monkeypatch)
    close_probe.park = asyncio.Event()
    probe = _instrument_revalidation(monkeypatch)
    provoke_type, reply_type = _PROTOCOL_PROVOKED_CONTROL[subprotocol]
    router = _router()
    _operation_frame, success_frame = _PROTOCOL_FRAMES[subprotocol]

    async with _open_ws(router, cookie=cookie, subprotocol=subprotocol) as communicator:
        # A live operation, so the legacy protocol has something to cancel, and one
        # delivered result, so its task is parked between two values.
        await _send_operation(
            communicator,
            _controlled_subscription("delegated-warm"),
            op_id="warm",
        )
        await _reached(warm.started, "the warm-up operation was never admitted")
        warm.release(0)
        assert (await communicator.receive_json_from(timeout=10))["type"] == success_frame

        # Before any revocation: the client provokes the delegated frame and it is
        # committed, upstream's own reply, untouched.
        await communicator.send_json_to({"type": provoke_type, "id": "warm"})
        reply = await _receive_json(communicator)
        assert reply["type"] == reply_type, reply
        permitted = log.frame_types
        assert permitted[-1] == reply_type, permitted

        # The next operation's first frame is refused, and the close it starts parks
        # with nothing written: decided, not closed. Reads so far are the warm-up
        # operation's two checkpoints - the provoked frame paid nothing - so read 3
        # is the new operation's admission and read 4 is its refused result.
        probe.invalidate_after = 3
        await _send_operation(
            communicator,
            _controlled_subscription("delegated-refused"),
            op_id="1",
        )
        await _reached(controller.started, "the second operation was never admitted")
        controller.release(0)
        await _reached(close_probe.entered, "the revocation never reached the transport close")
        assert close_probe.calls == [(_REVOKED_CLOSE_CODE, _REVOKED_CLOSE_REASON)]

        # The same provoked frame, on the same still-open socket: nothing at all is
        # committed for it.
        await communicator.send_json_to({"type": provoke_type, "id": "1"})
        assert await communicator.receive_nothing(timeout=0.2)
        assert log.frame_types == permitted, log.frame_types

        close_probe.park.set()
        closed, frames = await _drain_until_close(communicator)

    _assert_revoked_close(closed)
    assert [frame for frame in frames if frame["type"] in _GATED_FRAME_TYPES] == [], frames
    assert log.after_the_revocation_close() == [], log.messages
    # One attempt, one 4403, and the refused operation's own payload never went out.
    assert close_probe.calls == [(_REVOKED_CLOSE_CODE, _REVOKED_CLOSE_REASON)]
    assert controller.emitted == ["delegated-refused-1"]
    assert probe.reads == 4


# ---------------------------------------------------------------------------
# Channels-present: the package's OWN logout on the socket it is sent over.
#
# Every row above revokes from somewhere else - a second HTTP request, a direct
# store mutation, an invalidating read - which leaves the socket's scope actor
# authenticated and sends the revalidation down its database-read branch. The
# rows below revoke through ``auth/mutations.py``'s ``logout`` on the connection
# ITSELF, which additionally replaces ``scope["user"]`` with ``AnonymousUser``
# and can complete while a revalidation read is suspended. Those are the two
# states no external-revocation row can reach.
#
# The schema is per-test rather than module-level because ``logout_mutation()`` is
# declared through the package registry, a process-wide ledger the fixture below
# clears on both sides (the discipline ``tests/auth/test_mutations.py``'s autouse
# fixture follows).
# ---------------------------------------------------------------------------

_LOGOUT_MUTATION = "mutation{ logout{ ok } }"


def _build_logout_schema() -> DjangoSchema:
    """Build a schema carrying the package's own ``logout`` beside the controlled operations.

    The logout-only auth surface: no ``DjangoType`` is declared, which the
    package's structural logout exemption allows (``logout`` resolves no user
    type), so this adds one mutation field to the module's own ORM-free schema
    and nothing else. ``Subscription`` comes along because the rows that matter
    are about an operation admitted BEFORE the logout and still running after it.
    """

    @strawberry.type
    class Mutation:
        logout = logout_mutation()

    finalize_django_types()
    return DjangoSchema(query=Query, mutation=Mutation, subscription=Subscription)


@pytest.fixture
def logout_schema() -> Iterator[DjangoSchema]:
    """Yield the logout-carrying schema, clearing the package registry either side."""
    registry.clear()
    try:
        yield _build_logout_schema()
    finally:
        registry.clear()


async def _logout_on_this_socket(schema: DjangoSchema, consumer: object) -> None:
    """Run the package's ``logout`` mutation against ONE open socket's own scope.

    The real resolver over the real connection: ``request_from_info`` resolves a
    Channels context whose ``request`` is the WebSocket consumer, and that
    consumer's ``scope`` is the very dict the revalidation checkpoints read, so
    this is the package's own mutation mutating the socket under test.

    Executed through the schema rather than pushed in as a protocol frame because
    the legacy ``graphql-ws`` protocol cannot execute a mutation at all (its
    handler reaches Strawberry through ``Schema.subscribe``; see
    ``Subscription.tick``), and the same-socket contract has to hold on both
    protocols. The frame-driven end-to-end shape is pinned separately, on the
    protocol that can carry it.
    """
    result = await schema.execute(_LOGOUT_MUTATION, context_value={"request": consumer})
    assert result.errors is None, result.errors
    assert result.data == {"logout": {"ok": True}}, result.data


@pytest.mark.parametrize("subprotocol", [_TRANSPORT_WS, _LEGACY_WS])
@pytest.mark.django_db(transaction=True)
async def test_a_same_socket_logout_stops_a_running_subscription_on_both_protocols(
    subprotocol: str,
    monkeypatch: pytest.MonkeyPatch,
    logout_schema: DjangoSchema,
) -> None:
    """The package's own logout revokes the connection it was sent over.

    The composition every external-revocation row misses: authenticate, admit a
    multi-yield subscription, receive result 1, run the package's ``logout`` on
    THIS socket, then release result 2. The logout flushes the durable session and
    writes ``AnonymousUser`` onto the scope, so the connection's actor identity
    changed rather than its session merely expiring - and the already-admitted
    subscription must not keep emitting into it.

    ``probe.reads`` is the sharpest assertion here. It stays at the two the
    subscription's own checkpoints paid: the refusal is read-free, because it is
    the connection's authenticated PROVENANCE - not a fresh session read - that
    denies an actor which is anonymous now but was not always. An implementation
    that read the live scope actor would find an anonymous socket, take the
    read-free carve-out, and send result 2.

    Fakeshop has no ``config/asgi.py`` or WebSocket mount (rungs 1-3). Live HTTP
    sibling: ``examples/fakeshop/test_query/test_transport_api.py``.
    """
    _user, cookie, _session_key = await _make_user_and_session(f"same_socket_{subprotocol[:9]}")
    controller = _controller("same-socket")
    gate = _record_outbound_gate(monkeypatch)
    probe = _instrument_revalidation(monkeypatch)
    router = _router(logout_schema)
    _operation_frame, success_frame = _PROTOCOL_FRAMES[subprotocol]

    async with _open_ws(router, cookie=cookie, subprotocol=subprotocol) as communicator:
        await _send_operation(communicator, _controlled_subscription("same-socket"), op_id="1")
        await _reached(controller.started, "the operation was never admitted")

        controller.release(0)
        first = await _receive_json(communicator)
        assert first["type"] == success_frame, first
        assert json_at(first, "payload", "data") == {"controlled": "same-socket-1"}
        assert probe.reads == 2

        consumer = gate.consumers[0]
        await _logout_on_this_socket(logout_schema, consumer)
        # The logout really did change the connection's actor identity.
        assert _connection_actor(consumer).is_anonymous

        controller.release(1)
        closed, frames = await _drain_until_close(communicator)

    assert frames == [], frames
    _assert_revoked_close(closed)
    assert controller.emitted == ["same-socket-1", "same-socket-2"]
    assert probe.reads == 2
    assert controller.finalized, "the subscription generator was never unwound"


@pytest.mark.django_db(transaction=True)
async def test_the_logout_mutations_own_reply_is_suppressed_by_the_connection_close(
    monkeypatch: pytest.MonkeyPatch,
    logout_schema: DjangoSchema,
) -> None:
    """The pinned transition contract: the socket ends, so the reply does not arrive.

    The frame-driven end-to-end shape, on the one protocol that can execute a
    mutation. The logout is an ordinary operation: it is admitted against the
    still-valid actor, its resolver tears the session down durably, and its
    ``{ok: true}`` payload then reaches the outbound checkpoint - which is now
    the FIRST protected checkpoint after the transition, and refuses it like any
    other post-revocation frame. The client's answer is the same non-disclosing
    ``4403`` close every other revocation produces.

    That the reply is suppressed rather than exempted is the decision this row
    exists to pin: exempting one frame type from the gate is the disclosure
    distinction the gated set exists to avoid, and the teardown has already
    completed durably - which the deleted session row proves independently of the
    wire.

    Fakeshop has no ``config/asgi.py`` or WebSocket mount (rungs 1-3). Live HTTP
    sibling: ``examples/fakeshop/test_query/test_transport_api.py``.
    """
    _user, cookie, session_key = await _make_user_and_session("logout_frame_probe")
    probe = _instrument_revalidation(monkeypatch)
    router = _router(logout_schema)

    async with _open_ws(router, cookie=cookie) as communicator:
        first = await _ws_operation(communicator, "{ username }", op_id="1")
        assert first["type"] == "next", first
        assert json_at(first, "payload", "data") == {"username": "logout_frame_probe"}

        await _send_operation(communicator, _LOGOUT_MUTATION, op_id="2")
        closed, frames = await _drain_until_close(communicator)

    assert frames == [], frames
    _assert_revoked_close(closed)
    # Admission for both operations, plus the first operation's own result frame;
    # the refused reply took no read of its own.
    assert probe.reads == 3
    # The durable teardown happened even though its payload never went out.
    assert not await _session_row_still_exists(session_key)


@pytest.mark.django_db(transaction=True)
async def test_a_project_resolvers_own_channels_logout_revokes_the_connection(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A resolver that signs out through ``channels.auth.logout`` ends the socket too.

    That call replaces the scope's user without the package's actor transition, so only the
    checkpoint that admitted the operation recorded that the connection was authenticated.

    Fakeshop has no ``config/asgi.py`` or WebSocket mount (rungs 1-3). Live HTTP
    sibling: ``examples/fakeshop/test_query/test_transport_api.py``.
    """

    @strawberry.type
    class _SignOut:
        @strawberry.mutation
        async def sign_out(self, info: strawberry.Info) -> bool:
            await call_forwarded(channels.auth.logout, (_ws_request(info).scope,), {})
            return True

    _user, cookie, session_key = await _make_user_and_session("project_logout")
    probe = _instrument_revalidation(monkeypatch)

    async with _open_ws(
        _router(strawberry.Schema(Query, _SignOut)),
        cookie=cookie,
    ) as communicator:
        await _send_operation(communicator, "mutation { signOut }", op_id="1")
        closed, frames = await _drain_until_close(communicator)

    assert frames == [], frames
    _assert_revoked_close(closed)
    assert probe.reads == 1
    assert not await _session_row_still_exists(session_key)


@pytest.mark.django_db(transaction=True)
async def test_an_anonymous_socket_that_logs_out_keeps_the_read_free_carve_out(
    monkeypatch: pytest.MonkeyPatch,
    logout_schema: DjangoSchema,
) -> None:
    """Provenance, not the current actor: a socket that was never authenticated is untouched.

    The control that keeps the carve-out a carve-out. This socket carries no
    cookie, so it has no authenticated provenance to latch; running the package's
    ``logout`` on it flushes any residual session data, answers the honest
    ``{ok: false}``, and changes nothing about the connection. The poisoned store
    resolver makes "zero session reads" a positive proof rather than an
    observation - a read would raise, fail closed, and close the socket - and the
    socket then runs another operation to show it is still fully usable.

    Fakeshop has no ``config/asgi.py`` or WebSocket mount (rungs 1-3). Live HTTP
    sibling: ``examples/fakeshop/test_query/test_transport_api.py``.
    """
    _poison_the_session_store(monkeypatch)
    probe = _instrument_revalidation(monkeypatch)
    router = _router(logout_schema)

    async with _open_ws(router) as communicator:
        logged_out = await _ws_operation(communicator, _LOGOUT_MUTATION, op_id="1")
        assert logged_out["type"] == "next", logged_out
        assert json_at(logged_out, "payload", "data") == {"logout": {"ok": False}}

        after = await _ws_operation(communicator, "{ actor }", op_id="2")
        assert after["type"] == "next", after
        assert json_at(after, "payload", "data") == {"actor": "ChannelsRequestAdapter|True"}
        assert await communicator.receive_nothing(timeout=0.2)

    assert probe.reads == 0


@pytest.mark.django_db(transaction=True)
async def test_a_same_socket_logout_cannot_complete_across_a_parked_protected_send(
    monkeypatch: pytest.MonkeyPatch,
    logout_schema: DjangoSchema,
) -> None:
    """The send ordering: an authorized frame and a logout are serialized, not raced.

    The one interleaving no after-the-fact check can repair, and therefore the one
    that has to be excluded rather than detected. An ASGI send is asynchronous, so
    a checkpoint can have validated the actor, entered ``send``, and suspended with
    the bytes not yet committed. If the logout ran under a lock of its own it would
    flush the durable session, replace the scope actor and return THROUGH that
    suspension, and the already-authorized frame would then land on a socket whose
    identity no longer exists. Comparing a generation after ``send`` returns is too
    late; the frame has gone out.

    So the row parks the checkpoint's own send delegate - authorization granted,
    nothing written - and asserts the exclusion from the auth side: the logout
    reaches the scope session lock, and stops. Its durable teardown has NOT run
    (the session row is still there) and the scope actor is untouched, which is
    what distinguishes "the logout is waiting" from "the logout is slow".

    Releasing the park then shows the linearization in the other direction: the
    pre-transition frame - which was legitimately authorized, and is not
    suppressed - goes out first, the logout completes behind it, and only then does
    the connection carry an anonymous actor. Every LATER protected frame is refused
    and the socket takes the documented close, at no session read: the refusal is
    the connection's authenticated provenance, not a fresh lookup.

    Fakeshop has no ``config/asgi.py`` or WebSocket mount (rungs 1-3). Live HTTP
    sibling: ``examples/fakeshop/test_query/test_transport_api.py``.
    """
    _user, cookie, session_key = await _make_user_and_session("parked_send_probe")
    controller = _controller("parked-send")
    gate = _record_outbound_gate(monkeypatch)
    probe = _instrument_revalidation(monkeypatch)
    router = _router(logout_schema)

    async with _open_ws(router, cookie=cookie) as communicator:
        await _send_operation(communicator, _controlled_subscription("parked-send"), op_id="1")
        await _reached(controller.started, "the operation was never admitted")
        assert probe.reads == 1

        # Result 1 is validated and then parked with its bytes uncommitted.
        gate.hold_before_send = asyncio.Event()
        controller.release(0)
        await _reached(gate.reached_send, "the checkpoint never reached its send delegate")
        assert probe.reads == 2
        consumer = gate.consumers[0]
        assert _actor_lease_held(consumer)

        # The logout takes the scope session lock and can get no further: the lease
        # it needs next is the one the parked send is holding.
        logout_task = asyncio.create_task(_logout_on_this_socket(logout_schema, consumer))

        def _logout_holds_the_scope_lock() -> object:
            lock = _connection_scope(consumer).get(_SCOPE_LOCK_KEY)
            return isinstance(lock, asyncio.Lock) and lock.locked()

        await _wait_until(
            _logout_holds_the_scope_lock,
            lambda: "the logout never reached the scope session lock",
        )
        assert _connection_actor(consumer).is_authenticated
        # A real round trip through the executor thread, so the logout has had
        # every chance to finish if nothing were holding it back.
        assert await _session_row_still_exists(session_key)
        assert not logout_task.done()

        # Released, the authorized frame goes out and the logout linearizes behind it.
        gate.hold_before_send.set()
        first = await _receive_json(communicator)
        assert json_at(first, "payload", "data") == {"controlled": "parked-send-1"}
        await logout_task
        assert not await _session_row_still_exists(session_key)
        assert _connection_actor(consumer).is_anonymous

        controller.release(1)
        closed, frames = await _drain_until_close(communicator)

    assert frames == [], frames
    _assert_revoked_close(closed)
    assert gate.sends_under_lease == [True]
    assert controller.emitted == ["parked-send-1", "parked-send-2"]
    assert controller.finalized
    # The post-transition refusal is provenance, so it cost no read of its own.
    assert probe.reads == 2


@pytest.mark.django_db(transaction=True)
async def test_a_transition_in_flight_denies_both_checkpoints_inside_a_positive_window(
    monkeypatch: pytest.MonkeyPatch,
    logout_schema: DjangoSchema,
) -> None:
    """The other ordering: a positive window's cache hit is not a bypass.

    The reverse of the parked-send row, and the reason a fresh window timestamp
    cannot be a shortcut around the exclusion. Reusing a timestamp IS an
    authorization decision, so it has to happen under the same lease an uncached
    validation holds; a cache hit evaluated outside it would authorize against a
    connection whose actor was already being replaced, and would do so *silently* -
    the read counter, which every other row in this group leans on, does not move
    for a cache hit at all.

    The logout is parked inside its own transition and BEFORE Channels replaces the
    scope actor, which is the worst moment for both checkpoints: the durable
    session is going away, the scope still says "authenticated", and the window
    timestamp is fresh. The row asserts all three of those preconditions, so it
    cannot degrade into a row where the window had simply expired.

    Both checkpoints are then driven at once - a NEW operation reaches admission,
    and the running subscription's next result reaches the outbound gate - and
    neither may proceed. "Neither proceeded" is asserted positively rather than as
    wire silence: the new operation's resolver never started (so admission did not
    delegate to upstream), and the read count is unchanged (so nothing revalidated
    either). When the transition finally releases the lease both refuse on
    provenance, still read-free, and the connection takes the documented close.

    Fakeshop has no ``config/asgi.py`` or WebSocket mount (rungs 1-3). Live HTTP
    sibling: ``examples/fakeshop/test_query/test_transport_api.py``.
    """
    _user, cookie, session_key = await _make_user_and_session("transition_window_probe")
    running = _controller("transition-running")
    blocked = _controller("transition-blocked")
    gate = _record_outbound_gate(monkeypatch)
    probe = _instrument_revalidation(monkeypatch)
    router = _router(logout_schema, websocket_revalidation_window=3600.0)
    native_logout = channels.auth.logout
    inside_transition = asyncio.Event()
    release_transition = asyncio.Event()

    async def parked_logout(scope: _ChannelScope) -> None:
        """Park inside ``actor_transition``, before the scope actor is replaced."""
        inside_transition.set()
        await release_transition.wait()
        await native_logout(scope)

    monkeypatch.setattr(channels.auth, "logout", parked_logout)

    async with _open_ws(router, cookie=cookie) as communicator:
        await _send_operation(
            communicator,
            _controlled_subscription("transition-running"),
            op_id="1",
        )
        await _reached(running.started, "the running operation was never admitted")
        assert probe.reads == 1

        # Result 1 rides the admission's read from the window cache.
        running.release(0)
        first = await _receive_json(communicator)
        assert json_at(first, "payload", "data") == {"controlled": "transition-running-1"}
        assert probe.reads == 1

        consumer = gate.consumers[0]
        logout_task = asyncio.create_task(_logout_on_this_socket(logout_schema, consumer))
        await _reached(inside_transition, "the logout never opened its actor transition")

        # The three preconditions that make a cache hit genuinely available here.
        assert _actor_lease_held(consumer)
        assert _connection_actor(consumer).is_authenticated
        state = session_store_module.connection_actor_state(dict(_connection_scope(consumer)))
        window_left = state.fresh_until - time.monotonic()
        assert 0.0 < window_left <= 3600.0, window_left

        # Admission and the outbound gate, both driven into the open transition.
        await _send_operation(
            communicator,
            _controlled_subscription("transition-blocked"),
            op_id="2",
        )
        running.release(1)
        assert await communicator.receive_nothing(timeout=0.2)
        assert not blocked.started.is_set(), "admission authorized an operation from the cache"
        assert probe.reads == 1

        release_transition.set()
        await logout_task
        assert not await _session_row_still_exists(session_key)

        closed, frames = await _drain_until_close(communicator)

    assert frames == [], frames
    _assert_revoked_close(closed)
    # Neither checkpoint authorized anything, and neither paid a read to refuse.
    assert not blocked.started.is_set()
    assert probe.reads == 1
    assert running.emitted == ["transition-running-1", "transition-running-2"]
    assert running.finalized


@pytest.mark.parametrize(
    ("subprotocol", "expected_close"),
    [
        pytest.param(_TRANSPORT_WS, 4400, id="graphql-transport-ws"),
        pytest.param(_LEGACY_WS, 1002, id="graphql-ws"),
    ],
)
@pytest.mark.django_db(transaction=True)
async def test_router_delegates_non_text_frame_close_behavior_per_protocol(
    subprotocol: str,
    expected_close: int,
) -> None:
    """Malformed non-text frames retain Strawberry's protocol-specific closes.

    Fakeshop has no ``config/asgi.py`` or WebSocket mount (rungs 1-3). Live HTTP
    sibling: ``examples/fakeshop/test_query/test_transport_api.py``.
    """
    communicator = _ws_communicator(_router(), subprotocol=subprotocol)
    connected, _ = await communicator.connect(timeout=10)
    assert connected
    await communicator.send_input({"type": "websocket.receive", "bytes": b"\x00"})
    output = await communicator.receive_output(timeout=10)
    assert output["type"] == "websocket.close"
    assert output["code"] == expected_close


@pytest.mark.django_db(transaction=True)
async def test_router_delegates_legacy_invalid_json_continuation() -> None:
    """Legacy graphql-ws ignores malformed JSON and continues its connection.

    Fakeshop has no ``config/asgi.py`` or WebSocket mount (rungs 1-3). Live HTTP
    sibling: ``examples/fakeshop/test_query/test_transport_api.py``.
    """
    communicator = _ws_communicator(_router(), subprotocol=_LEGACY_WS)
    connected, _ = await communicator.connect(timeout=10)
    assert connected
    await communicator.send_input({"type": "websocket.receive", "text": "{"})
    assert await communicator.receive_nothing(timeout=0.2)
    await communicator.send_json_to({"type": "connection_init"})
    output = await _receive_json(communicator)
    assert output["type"] == "connection_ack"


@pytest.mark.django_db(transaction=True)
async def test_actor_without_is_authenticated_attribute_degrades_safely_to_unauthenticated() -> (
    None
):
    """A custom or duck-typed actor object lacking is_authenticated is treated as unauthenticated.

    Fakeshop has no ``config/asgi.py`` or WebSocket mount (rungs 1-3). Live HTTP
    sibling: ``examples/fakeshop/test_query/test_transport_api.py``.
    """

    class CustomActor:
        pass

    consumer = _ConsumerState({"user": CustomActor()})
    assert await consumers_module._actor_is_current(consumer) is True


async def test_a_session_key_that_is_not_a_string_fails_the_revalidation_closed(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """A scope session whose ``session_key`` is neither ``None`` nor a ``str`` denies the checkpoint.

    ``_refreshed_actor`` refuses the key before any store is built, and
    ``_actor_is_current`` answers that failure as every other revalidation failure:
    the checkpoint is denied and the stale actor stays on the scope.

    Fakeshop has no ``config/asgi.py`` or WebSocket mount (rungs 1-3). Live HTTP
    sibling: ``examples/fakeshop/test_query/test_transport_api.py``.
    """
    session = SimpleNamespace(session_key=42)
    with pytest.raises(TypeError, match="expected an instance of str"):
        await consumers_module._refreshed_actor({"session": session})

    stale = SimpleNamespace(is_authenticated=True)
    scope: dict[str, object] = {"user": stale, "session": session}
    consumer = _ConsumerState(scope)
    with caplog.at_level(logging.ERROR, logger="django_strawberry_framework"):
        assert await consumers_module._actor_is_current(consumer) is False
    assert scope["user"] is stale
    records = _package_logger_records(caplog)
    assert [record.levelname for record in records] == ["ERROR"]
    assert "fail-closed" in records[0].getMessage()


# ---------------------------------------------------------------------------
# Frame hostility: the message-loop containment.
#
# The exception-containment invariant has a THIRD half beside the two
# revalidation checkpoints: no client-supplied FRAME may end the message loop and
# leave the connection open. Both handlers' dispatch loops are upstream's own and
# carry no containment, so without ``_contain_message_loop_failure`` a frame the
# dispatcher cannot shape - a JSON scalar or array instead of an object, an
# unhashable operation id, a missing or non-mapping payload, a document nested
# past the parser's stack budget - would raise a raw TypeError/KeyError/RecursionError
# out of the loop and end the message-loop task. The socket would then stay OPEN with
# nothing reading it until the client leaves or a server timeout ends it.
#
# The rows below drive the LIVE router on BOTH subprotocols, and every one
# asserts both halves of the containment: the hostile frame is REFUSED with
# upstream's own invalid-message close, and the connection ENDS PROPERLY (the
# close is actually written and the application task exits cleanly - the
# teardown assertion is what distinguishes "refused" from "dead-but-open",
# the failure the containment prevents).
#
# Every live row here is a FRAME-SHAPE escape, which is why they all expect
# ``4400``. The containment is general but its close is not: an escape that is
# not a frame-shape problem is a server-side bug and takes ``1011`` /
# "Internal error" instead, which the scripted-transport rows at the end of the
# section pin on both protocols.
# ---------------------------------------------------------------------------

#: Re-typed, like every other contract literal in this module: the close the
#: message-loop containment spends, so a drift from
#: ``consumers.py::_INVALID_MESSAGE_CLOSE_CODE`` / ``_INVALID_FRAME_CLOSE_REASON``
#: fails a row instead of asserting itself.
_INVALID_FRAME_CLOSE_CODE = 4400
_INVALID_FRAME_CLOSE_REASON = "Failed to parse message"

#: The other close the containment spends, and the reason the code above is not
#: the whole story: an escape that is NOT a frame-shape problem is a server-side
#: bug, and reporting it as a parse failure would blame the client for the
#: server's defect. Re-typed like every other contract literal here, so a drift
#: from ``consumers.py::_INTERNAL_ERROR_CLOSE_CODE`` /
#: ``_INTERNAL_ERROR_CLOSE_REASON`` fails a row instead of asserting itself.
_INTERNAL_ERROR_CLOSE_CODE = 1011
_INTERNAL_ERROR_CLOSE_REASON = "Internal error"

#: A syntactically valid JSON document whose parse overflows the interpreter's
#: C stack, so ``json.loads`` raises ``RecursionError`` from INSIDE the ``async
#: for`` over ``iter_json``. Spelled as a fixture so the hostile text costs
#: nothing until a row needs it.


@pytest.fixture
def pathological_json_text() -> str:
    return "[" * 200_000 + "]" * 200_000


def _revalidating_handler_classes() -> tuple[type, type]:
    """The two generated handler classes off the mounted consumer class."""
    consumer_class = _mounted_ws_callback(_router()).consumer_class
    return (
        _handler_class(consumer_class, "graphql_transport_ws_handler_class"),
        _handler_class(consumer_class, "graphql_ws_handler_class"),
    )


def _handler_class(consumer_class: type, name: str) -> type:
    """One handler-class attribute, read by name.

    Upstream declares each as an instance variable typed over the view's own
    ``Context`` / ``RootValue`` type variables, which a read through the class
    leaves unbound.
    """
    handler_class = read_attr(consumer_class, name)
    assert isinstance(handler_class, type)
    return handler_class


class _MountedHandler(Protocol):
    """The one method every generated handler class exposes that the containment rows drive."""

    async def handle(self) -> None:
        """Run the handler's receive loop until the socket ends."""


def _mounted_handler(handler_class: type[_MountedHandler], websocket: object) -> _MountedHandler:
    """Instantiate one generated handler class against a scripted websocket."""
    kwargs: dict[str, object] = {
        "view": SimpleNamespace(connection_init_wait_timeout=None),
        "websocket": websocket,
        "context": {},
        "root_value": None,
        "schema": SCHEMA,
        "max_subscriptions_per_connection": None,
    }
    if handler_class.__name__ == "_RevalidatingTransportWSHandler":
        kwargs["connection_init_wait_timeout"] = datetime.timedelta(seconds=60)
    else:
        kwargs["keep_alive"] = False
        kwargs["keep_alive_interval"] = None
    return handler_class(**kwargs)


@pytest.mark.parametrize("subprotocol", [_TRANSPORT_WS, _LEGACY_WS])
@pytest.mark.parametrize(
    "frame_text",
    [
        pytest.param("[1, 2, 3]", id="json-array"),
        pytest.param("null", id="json-null"),
        pytest.param("42", id="json-number"),
        pytest.param('"hello"', id="json-string"),
        pytest.param("true", id="json-boolean"),
        pytest.param("{}", id="object-without-type"),
    ],
)
@pytest.mark.django_db(transaction=True)
async def test_a_non_dispatchable_frame_is_refused_and_the_connection_ends(
    frame_text: str,
    subprotocol: str,
) -> None:
    """A frame the dispatcher cannot shape takes upstream's invalid-message close.

    Every literal below is one a dispatcher indexing ``message['type']`` cannot
    shape (a non-object raises ``TypeError``, a missing key ``KeyError``). Each
    is refused with the invalid-message close - upstream's own ``4400`` shape on
    graphql-transport-ws (its ``except KeyError`` already spent it for some
    shapes), supplied by the package on the legacy protocol where upstream spends
    no invalid-message close at all - and the teardown completes, which is what
    distinguishes "refused" from the dead-but-open socket the containment
    prevents. ``{}`` rides the transport-ws KeyError arm; on legacy it reaches
    the package's guard through the same refusal.

    Fakeshop has no ``config/asgi.py`` or WebSocket mount (rungs 1-3). Live HTTP
    sibling: ``examples/fakeshop/test_query/test_transport_api.py``.
    """
    communicator = _ws_communicator(_router(), subprotocol=subprotocol)
    connected, _ = await communicator.connect(timeout=10)
    assert connected
    try:
        await communicator.send_json_to({"type": "connection_init"})
        ack = await _receive_json(communicator)
        assert ack["type"] == "connection_ack"
        await communicator.send_to(text_data=frame_text)
        output = await communicator.receive_output(timeout=10)
        assert output["type"] == "websocket.close"
        assert output["code"] == _INVALID_FRAME_CLOSE_CODE
        assert output["reason"] == _INVALID_FRAME_CLOSE_REASON
    finally:
        # The connection task ENDED: a dead-but-open socket would hang or raise
        # here, which is the DoS shape this containment exists to prevent.
        await communicator.disconnect()


@pytest.mark.parametrize("subprotocol", [_TRANSPORT_WS, _LEGACY_WS])
@pytest.mark.django_db(transaction=True)
async def test_an_unhashable_operation_id_is_refused_and_the_connection_ends(
    subprotocol: str,
) -> None:
    """An unhashable operation id cannot end the message loop and leave the socket open.

    The ``TypeError`` it raises is a refusal because ``_CLIENT_FRAME_SHAPE_ESCAPES``
    in ``consumers.py`` holds ``TypeError``.

    Fakeshop has no ``config/asgi.py`` or WebSocket mount (rungs 1-3). Live HTTP
    sibling: ``examples/fakeshop/test_query/test_transport_api.py``.
    """
    operation_frame, _success_frame = _PROTOCOL_FRAMES[subprotocol]
    async with _open_ws(_router(), subprotocol=subprotocol) as communicator:
        await communicator.send_json_to(
            {"type": operation_frame, "id": ["nope"], "payload": {"query": "{ ping }"}},
        )
        closed, frames = await _drain_until_close(communicator)
    assert frames == [], frames
    assert closed["code"] == _INVALID_FRAME_CLOSE_CODE
    await communicator.disconnect()


@pytest.mark.parametrize("subprotocol", [_TRANSPORT_WS, _LEGACY_WS])
@pytest.mark.django_db(transaction=True)
async def test_a_non_mapping_payload_is_refused_and_the_connection_ends_properly(
    subprotocol: str,
) -> None:
    """A non-mapping payload is a refusal, not a dead loop.

    The ``TypeError`` it raises is a refusal because ``_CLIENT_FRAME_SHAPE_ESCAPES``
    in ``consumers.py`` holds ``TypeError``.

    Fakeshop has no ``config/asgi.py`` or WebSocket mount (rungs 1-3). Live HTTP
    sibling: ``examples/fakeshop/test_query/test_transport_api.py``.
    """
    operation_frame, _success_frame = _PROTOCOL_FRAMES[subprotocol]
    async with _open_ws(_router(), subprotocol=subprotocol) as communicator:
        await communicator.send_json_to({"type": operation_frame, "id": "1", "payload": "nope"})
        closed, frames = await _drain_until_close(communicator)
    assert frames == [], frames
    assert closed["code"] == _INVALID_FRAME_CLOSE_CODE
    assert closed["reason"] == _INVALID_FRAME_CLOSE_REASON


@pytest.mark.parametrize("subprotocol", [_TRANSPORT_WS, _LEGACY_WS])
@pytest.mark.django_db(transaction=True)
async def test_a_missing_payload_is_refused_per_protocol(subprotocol: str) -> None:
    """A missing payload field refuses the connection on BOTH protocols.

    Uncontained, the two protocols disagree here: transport-ws's own
    ``except KeyError`` turns a missing payload into its 4400 refusal, while the
    legacy loop would crash with a raw ``KeyError('payload')`` and go silent. The
    containment gives the refusal the same shape on both: the legacy id is held by
    ``_CLIENT_FRAME_SHAPE_ESCAPES`` in ``consumers.py`` holding ``KeyError``, and the
    transport-ws id, upstream's own refusal, is the contrast no package line holds.

    Fakeshop has no ``config/asgi.py`` or WebSocket mount (rungs 1-3). Live HTTP
    sibling: ``examples/fakeshop/test_query/test_transport_api.py``.
    """
    operation_frame, _success_frame = _PROTOCOL_FRAMES[subprotocol]
    async with _open_ws(_router(), subprotocol=subprotocol) as communicator:
        await communicator.send_json_to({"type": operation_frame, "id": "1"})
        closed, frames = await _drain_until_close(communicator)
    assert frames == [], frames
    assert closed["code"] == _INVALID_FRAME_CLOSE_CODE
    await communicator.disconnect()


@pytest.mark.parametrize("subprotocol", [_TRANSPORT_WS, _LEGACY_WS])
@pytest.mark.django_db(transaction=True)
async def test_a_stop_for_an_operation_the_connection_is_not_running_leaves_a_live_socket(
    subprotocol: str,
) -> None:
    """A client stop naming no running operation is a no-op, never a close.

    Three ids the connection is not running: one whose operation finished on its
    own, the same id stopped a second time, and one never started. None is a
    malformed frame, so the socket must still serve an operation afterwards and
    must write nothing for the stops themselves - the next frame read is the new
    operation's result. Both protocols get this from upstream's own
    ``cleanup_operation``, which pops the operation's entries and returns for an id
    it is not running; the row pins that every supported release keeps it.

    Fakeshop has no ``config/asgi.py`` or WebSocket mount (rungs 1-3). Live HTTP
    sibling: ``examples/fakeshop/test_query/test_transport_api.py``.
    """
    cancel_frame = _PROTOCOL_CANCEL_FRAMES[subprotocol]
    _operation_frame, success_frame = _PROTOCOL_FRAMES[subprotocol]
    async with _open_ws(_router(), subprotocol=subprotocol) as communicator:
        finished = await _ws_operation(communicator, _TICK_SUBSCRIPTION, op_id="1")
        assert finished["type"] == success_frame, finished
        for op_id in ("1", "1", "never-started"):
            await communicator.send_json_to({"type": cancel_frame, "id": op_id})
        served = await _ws_operation(communicator, _TICK_SUBSCRIPTION, op_id="2")
    assert served == {"type": success_frame, "id": "2", "payload": {"data": {"tick": "tock"}}}


@pytest.mark.parametrize("subprotocol", [_TRANSPORT_WS, _LEGACY_WS])
@pytest.mark.django_db(transaction=True)
async def test_a_stack_overflowing_document_is_refused_and_the_connection_ends(
    pathological_json_text: str,
    subprotocol: str,
) -> None:
    """A ``RecursionError`` out of the frame decode is a refusal, not a dead loop.

    The document is syntactically valid JSON whose parse overflows the
    interpreter's C stack, so ``json.loads`` raises ``RecursionError`` from
    INSIDE the ``async for`` over ``iter_json`` - upstream's loop has no per-
    message seam there, and the HTTP tier's ``parse_json`` translation
    (``views.py::_RequestBodyBoundaryMixin.parse_json``) is never entered over WebSocket. The contained
    close arrives on both protocols, and the teardown completes.

    Fakeshop has no ``config/asgi.py`` or WebSocket mount (rungs 1-3). Live HTTP
    sibling: ``examples/fakeshop/test_query/test_transport_api.py``.
    """
    async with _open_ws(_router(), subprotocol=subprotocol) as communicator:
        await communicator.send_to(text_data=pathological_json_text)
        closed, frames = await _drain_until_close(communicator)
    assert frames == [], frames
    assert closed["code"] == _INVALID_FRAME_CLOSE_CODE
    assert closed["reason"] == _INVALID_FRAME_CLOSE_REASON


#: An integer literal one digit past CPython's default integer string conversion
#: limit (``sys.get_int_max_str_digits``, 4300): ``json.loads`` refuses it with a
#: plain ``ValueError``, not a ``json.JSONDecodeError``.
_OVER_LIMIT_INTEGER = "9" * 4301

#: Upstream's own ``graphql-transport-ws`` refusal of a frame that is not JSON
#: (``handle_invalid_message`` on ``NonJsonMessageReceived``), re-typed like every
#: other contract literal here.
_NON_JSON_FRAME_CLOSE_REASON = "WebSocket message must be valid JSON"


@pytest.mark.parametrize(
    "frame",
    [
        pytest.param(
            '{"type": "connection_init", "payload": {"x": ' + _OVER_LIMIT_INTEGER + "}}",
            id="connection-init-payload",
        ),
        pytest.param(
            '{"id": "1", "type": "subscribe", "payload": {"query": "{ __typename }", '
            '"variables": {"x": ' + _OVER_LIMIT_INTEGER + "}}}",
            id="subscribe-variables",
        ),
        pytest.param(_OVER_LIMIT_INTEGER, id="bare-scalar"),
    ],
)
@pytest.mark.django_db(transaction=True)
async def test_an_over_limit_integer_frame_gets_upstreams_non_json_close(
    frame: str,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """``graphql-transport-ws``: a frame ``json.loads`` refuses by digit count is not JSON.

    The consumer's ``decode_json`` re-raises the interpreter's ``ValueError`` as the
    ``json.JSONDecodeError`` upstream's ``iter_json`` answers, so the close is
    upstream's own ``4400`` / "WebSocket message must be valid JSON" - never the
    internal-error close and its server-side failure record, which would blame the
    server for the client's frame.
    """
    with caplog.at_level(logging.ERROR, logger="django_strawberry_framework"):
        async with _open_ws(_router(), subprotocol=_TRANSPORT_WS) as communicator:
            await communicator.send_to(text_data=frame)
            closed, frames = await _drain_until_close(communicator)
    assert frames == [], frames
    assert closed["code"] == _INVALID_FRAME_CLOSE_CODE
    assert closed["reason"] == _NON_JSON_FRAME_CLOSE_REASON
    assert _package_logger_records(caplog) == []


@pytest.mark.django_db(transaction=True)
async def test_an_over_limit_integer_frame_is_dropped_on_the_legacy_protocol(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Legacy ``graphql-ws`` drops a frame that is not JSON and keeps serving the socket.

    Upstream's legacy handler iterates with ``ignore_parsing_errors=True``, so once
    the consumer's ``decode_json`` reports the digit-limit refusal as a
    ``json.JSONDecodeError`` the frame is dropped exactly like any other unparsable
    one: no close, no frame, no server-side failure record, and the next operation on
    the same socket is served.
    """
    with caplog.at_level(logging.ERROR, logger="django_strawberry_framework"):
        async with _open_ws(_router(), subprotocol=_LEGACY_WS) as communicator:
            await communicator.send_to(
                text_data='{"id": "1", "type": "start", "payload": {"query": '
                '"subscription { tick }", "variables": {"x": ' + _OVER_LIMIT_INTEGER + "}}}",
            )
            served = await _ws_operation(communicator, _TICK_SUBSCRIPTION, op_id="2")
    assert served["type"] == "data", served
    assert json_at(served, "payload", "data") == {"tick": "tock"}
    assert _package_logger_records(caplog) == []


def _frame_key(frame: object, key: str) -> object:
    """``frame.get(key)`` for a decoded WS frame; ``None`` for a frame that is no object."""
    if is_object_dict(frame):
        return frame.get(key)
    return None


def _error_messages(payload: object) -> tuple[str, list[object]]:
    """An error frame's payload shape and the ``message`` of each error it carries.

    graphql-transport-ws carries a list of errors (``"list"``), legacy graphql-ws one
    error object (``"object"``); anything else is ``"other"`` with no messages.
    """
    if is_object_list(payload):
        return "list", [json_at(error, "message") for error in payload]
    if is_object_dict(payload):
        return "object", [payload.get("message")]
    return "other", []


@pytest.mark.parametrize(
    ("subprotocol", "error_payload_shape"),
    [
        pytest.param(_TRANSPORT_WS, "list", id=_TRANSPORT_WS),
        pytest.param(_LEGACY_WS, "object", id=_LEGACY_WS),
    ],
)
@pytest.mark.django_db(transaction=True)
async def test_a_non_string_query_delivered_over_a_socket_does_not_break_the_loop(
    subprotocol: str,
    error_payload_shape: str,
) -> None:
    """A non-string ``query`` is one operation's masked error, never a dead loop.

    The WebSocket can deliver a non-string ``query``. Upstream parses it inside the
    operation task, where graphql-core's lexer raises ``TypeError`` and Strawberry
    answers with a pre-execution error, so the failure belongs to that one
    operation: it must not reach the package's loop containment, whose answer
    would be a close. The error frame it gets carries the error policy's message,
    because a ``TypeError`` is not a client-facing error and its text must not
    reach the wire; the schema is ``_masking_schema``'s, because a plain schema
    that does not list the policy is masked on no transport. A well-formed
    operation on the SAME socket must still be served, and the socket must never
    close. The healthy operation is a
    SUBSCRIPTION on both protocols, because the legacy ``Schema.subscribe`` refuses
    any query with an ``error`` frame - ``_TICK_SUBSCRIPTION`` is the one operation
    that round-trips on both.

    Fakeshop has no ``config/asgi.py`` or WebSocket mount (rungs 1-3). Live HTTP
    sibling: ``examples/fakeshop/test_query/test_transport_api.py``.
    """
    operation_frame, success_frame = _PROTOCOL_FRAMES[subprotocol]
    closes: list[object] = []
    frames: list[object] = []
    async with _open_ws(_router(_masking_schema()), subprotocol=subprotocol) as communicator:
        await communicator.send_json_to(
            {"type": operation_frame, "id": "1", "payload": {"query": 42}},
        )
        await _send_operation(communicator, _TICK_SUBSCRIPTION, op_id="2")
        for _ in range(5):
            message = await communicator.receive_output(timeout=10)
            if message["type"] == "websocket.close":
                closes.append(message)
                break
            frames.append(json_loads(_sent_text(message)))
            seen = [(_frame_key(frame, "id"), _frame_key(frame, "type")) for frame in frames]
            if "1" in [op_id for op_id, _ in seen] and ("2", success_frame) in seen:
                break

    # The message loop survived the non-string query.
    assert closes == []
    assert [frame for frame in frames if not is_object_dict(frame)] == [], frames
    rejected = [frame for frame in frames if _frame_key(frame, "id") == "1"]
    served = [
        frame
        for frame in frames
        if _frame_key(frame, "id") == "2" and _frame_key(frame, "type") == success_frame
    ]
    assert served != [], "the loop must still serve a well-formed operation"
    assert [_frame_key(frame, "type") for frame in rejected] == ["error"], rejected
    assert _error_messages(json_at(rejected[0], "payload")) == (
        error_payload_shape,
        [DEFAULT_ERROR_POLICY.message],
    ), rejected


# The cancellation and raising-close arms of the loop containment are not
# reachable from a live socket with deterministic timing, so the unit rows below
# drive them through a handler whose transport is scripted.


class _ScriptedTransport:
    """A websocket stub whose message iterator and close raise what a row needs.

    ``iter_json`` must accept both upstream call shapes (the legacy handler
    passes ``ignore_parsing_errors=True``; transport-ws passes nothing). Raising
    ``CancelledError`` from the iterator stands in for the teardown delivered
    mid-loop, which a live socket only produces with real timing.
    """

    def __init__(
        self,
        iter_exception: BaseException,
        close_exception: BaseException | None = None,
    ) -> None:
        self._iter_exception = iter_exception
        self._close_exception = close_exception
        self.closes: list[tuple[int, str]] = []

    def iter_json(
        self,
        *,
        ignore_parsing_errors: bool = False,
    ) -> AsyncIterator[dict[str, object]]:
        del (
            ignore_parsing_errors
        )  # Strawberry's handler passes it by keyword; this double ignores it
        exception = self._iter_exception

        async def generator() -> AsyncIterator[dict[str, object]]:
            for _ in ():  # an async generator that fails before its first yield
                yield {}
            raise exception

        return generator()

    async def close(self, code: int, reason: str) -> None:
        self.closes.append((code, reason))
        if self._close_exception is not None:
            raise self._close_exception


@pytest.mark.parametrize("handler_class", _revalidating_handler_classes())
@pytest.mark.parametrize(
    ("escape", "expected_close", "log_substring"),
    [
        pytest.param(
            TypeError("list indices must be integers or slices, not str"),
            (_INVALID_FRAME_CLOSE_CODE, _INVALID_FRAME_CLOSE_REASON),
            "client-supplied frame escaped",
            id="client-non-object-frame",
        ),
        pytest.param(
            KeyError("payload"),
            (_INVALID_FRAME_CLOSE_CODE, _INVALID_FRAME_CLOSE_REASON),
            "client-supplied frame escaped",
            id="client-missing-field",
        ),
        pytest.param(
            RecursionError("maximum recursion depth exceeded"),
            (_INVALID_FRAME_CLOSE_CODE, _INVALID_FRAME_CLOSE_REASON),
            "client-supplied frame escaped",
            id="client-stack-overflowing-document",
        ),
        pytest.param(
            RuntimeError("the consumer's on_ws_connect hook has a bug"),
            (_INTERNAL_ERROR_CLOSE_CODE, _INTERNAL_ERROR_CLOSE_REASON),
            "server-side failure escaped",
            id="server-side-runtime-error",
        ),
        pytest.param(
            AttributeError("'NoneType' object has no attribute 'schema'"),
            (_INTERNAL_ERROR_CLOSE_CODE, _INTERNAL_ERROR_CLOSE_REASON),
            "server-side failure escaped",
            id="server-side-attribute-error",
        ),
    ],
)
async def test_the_containment_close_names_whose_fault_the_escape_was(
    handler_class: type,
    escape: BaseException,
    expected_close: tuple[int, str],
    log_substring: str,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """A server bug that unwinds the loop is ``1011``, never the parse-failure close.

    The containment catches every ordinary escape, but the two escape families
    are not the same event. A frame the dispatcher cannot shape raises
    ``TypeError`` / ``KeyError`` / ``RecursionError`` and is genuinely a parse
    failure, so it keeps upstream's ``4400`` / "Failed to parse message". Any
    other escape came from the package or the consumer's own code, and reporting
    it to the client as a malformed frame is a false accusation that sends the
    client's operator hunting a frame that was fine; it takes ``1011`` /
    "Internal error" - graphql-transport-ws's internal-error convention - and
    the failure is recorded server-side instead.

    The exact close tuple is what pins the non-disclosure: the reason is a fixed
    string, so no exception type, message, or path reaches the wire under
    either code. The server-side record is asserted the other way round - the
    traceback IS attached to the log record, because a package or consumer bug
    that nobody can see is the failure mode the honest close creates.

    Fakeshop has no ``config/asgi.py`` or WebSocket mount (rungs 1-3). Live HTTP
    sibling: ``examples/fakeshop/test_query/test_transport_api.py``.
    """
    transport = _ScriptedTransport(iter_exception=escape)
    handler = _mounted_handler(handler_class, transport)

    with caplog.at_level(logging.ERROR, logger="django_strawberry_framework"):
        await handler.handle()

    assert transport.closes == [expected_close]
    records = [record for record in caplog.records if record.name == "django_strawberry_framework"]
    assert len(records) == 1, records
    assert log_substring in records[0].getMessage()
    # The escape itself is on the record, with its real type and text - the
    # close said nothing about it, so the log is the only place it is reported.
    assert records[0].exc_info is not None
    assert records[0].exc_info[1] is escape


@pytest.mark.parametrize("handler_class", _revalidating_handler_classes())
async def test_a_cancellation_delivered_mid_loop_propagates_untouched(handler_class: type) -> None:
    """The containment is not a cancellation trap: teardown still unwinds.

    A ``CancelledError`` raised from inside the message loop must reach the
    caller untouched, and must NOT spend the refusal close: the guard catches
    ``Exception``, which ``CancelledError`` is not.

    Fakeshop has no ``config/asgi.py`` or WebSocket mount (rungs 1-3). Live HTTP
    sibling: ``examples/fakeshop/test_query/test_transport_api.py``.
    """
    transport = _ScriptedTransport(iter_exception=asyncio.CancelledError())
    handler = _mounted_handler(handler_class, transport)
    with pytest.raises(asyncio.CancelledError):
        await handler.handle()
    assert transport.closes == [], "cancellation must not be translated to a refusal"


@pytest.mark.parametrize("handler_class", _revalidating_handler_classes())
async def test_a_broken_transport_during_the_refusal_is_logged_not_raised(
    handler_class: type,
) -> None:
    """A close that raises still ends the containment; the loop never escapes.

    Fakeshop has no ``config/asgi.py`` or WebSocket mount (rungs 1-3). Live HTTP
    sibling: ``examples/fakeshop/test_query/test_transport_api.py``.
    """
    transport = _ScriptedTransport(
        iter_exception=TypeError("list indices must be integers or slices, not str"),
        close_exception=OSError("transport gone"),
    )
    handler = _mounted_handler(handler_class, transport)
    # No exception escapes: the containment refused, the refusal could not be
    # written, and the connection still ends instead of hanging.
    await handler.handle()
    assert transport.closes == [(_INVALID_FRAME_CLOSE_CODE, _INVALID_FRAME_CLOSE_REASON)]


@pytest.mark.parametrize("handler_class", _revalidating_handler_classes())
async def test_a_cancellation_during_the_refusal_close_propagates(handler_class: type) -> None:
    """Cancellation delivered while the refusal is being written propagates.

    Fakeshop has no ``config/asgi.py`` or WebSocket mount (rungs 1-3). Live HTTP
    sibling: ``examples/fakeshop/test_query/test_transport_api.py``.
    """
    transport = _ScriptedTransport(
        iter_exception=TypeError("unsubscriptable object"),
        close_exception=asyncio.CancelledError(),
    )
    handler = _mounted_handler(handler_class, transport)
    with pytest.raises(asyncio.CancelledError):
        await handler.handle()
    # The refusal WAS attempted - the stub records before it raises - and the
    # cancellation still interrupted it: the interrupted attempt is a recorded
    # close, not a swallowed one, and the cancellation is what the caller sees.
    assert transport.closes == [(_INVALID_FRAME_CLOSE_CODE, _INVALID_FRAME_CLOSE_REASON)]


@pytest.mark.parametrize("handler_class", _revalidating_handler_classes())
@pytest.mark.parametrize("escape", ["generator-exit", "base-exception"])
async def test_a_process_level_exception_bypasses_the_guard(
    handler_class: type,
    escape: str,
) -> None:
    """The guard catches ``Exception`` only, BY INHERITANCE, not by name.

    ``GeneratorExit`` and a bespoke ``BaseException`` subclass must both escape
    the loop containment untouched, spending no refusal close: the containment's
    contract is ordinary failure, not the whole ``BaseException`` family, so a
    hard-coded propagation trio would be a list that future subclasses fall
    through. Driving a ``GeneratorExit`` through a scripted iterator is what a
    live socket cannot produce with deterministic timing.

    Fakeshop has no ``config/asgi.py`` or WebSocket mount (rungs 1-3). Live HTTP
    sibling: ``examples/fakeshop/test_query/test_transport_api.py``.
    """

    class _ProcessLevelSentinel(BaseException):
        """A stand-in for any present or future process-level exception."""

    bypass = GeneratorExit() if escape == "generator-exit" else _ProcessLevelSentinel()
    transport = _ScriptedTransport(iter_exception=bypass)
    handler = _mounted_handler(handler_class, transport)
    with pytest.raises(type(bypass)):
        await handler.handle()
    assert transport.closes == [], "a process-level escape must not be refused"


# ---------------------------------------------------------------------------
# One connection context, overlapping operations
# ---------------------------------------------------------------------------


async def _held_rows(info: strawberry.Info, channel: str) -> list[int]:
    """Wait for the test body, then bound two rows, which reads the deadline."""
    controller = _CONTROLLERS[channel]
    controller.started.set()
    await controller.gates[0].wait()
    return list(bounded_rows([1, 2], info))


@strawberry.type
class _HeldRowsQuery:
    """A query whose rows are held until the test body releases them."""

    @strawberry.field
    async def held_rows(self, info: strawberry.Info, channel: str) -> list[int]:
        return await _held_rows(info, channel)


@strawberry.type
class _HeldRowsSubscription:
    """The same rows as a subscription's one event, for the protocol that runs no query."""

    @strawberry.subscription
    async def held_rows(
        self,
        info: strawberry.Info,
        channel: str,
    ) -> AsyncGenerator[list[int], None]:
        yield await _held_rows(info, channel)


async def _start_held_rows(
    communicator: WebsocketCommunicator,
    operation: str,
    channel: str,
) -> None:
    """Start one held ``operation`` and wait until its resolver is running."""
    started = _controller(channel).started
    document = f'{operation} {{ heldRows(channel: "{channel}") }}'
    await _send_operation(communicator, document, op_id=channel)
    await _reached(started, f"{channel} never started")


async def _finish_held_rows(communicator: WebsocketCommunicator, channel: str) -> object:
    """Release one held operation; return its payload once the socket completed it."""
    _CONTROLLERS[channel].release(0)
    frame = await _receive_json(communicator)
    completion = await _receive_json(communicator)
    assert completion == {"type": "complete", "id": channel}, completion
    return frame["payload"]


@pytest.mark.parametrize(
    ("subprotocol", "operation"),
    [
        pytest.param(_TRANSPORT_WS, "query", id=_TRANSPORT_WS),
        pytest.param(_LEGACY_WS, "subscription", id=_LEGACY_WS),
    ],
)
@pytest.mark.django_db(transaction=True)
async def test_overlapping_operations_on_one_socket_each_keep_their_own_deadline(
    monkeypatch: pytest.MonkeyPatch,
    subprotocol: str,
    operation: str,
) -> None:
    """An operation is not refused at the deadline of a sibling that already ended.

    Every operation on a socket shares one context. The second operation puts the
    first one's deadline back on it when it ends, while the third still runs.

    Fakeshop has no ``config/asgi.py`` or WebSocket mount, so this runs on the router.
    Live sibling: ``test_batched_operations_each_keep_their_own_deadline``.
    """
    clock = [0.0]
    monkeypatch.setattr(
        resource_policy_module,
        "time",
        SimpleNamespace(monotonic=lambda: clock[0]),
    )
    schema = DjangoSchema(
        query=_HeldRowsQuery,
        subscription=_HeldRowsSubscription,
        config=strawberry_config(),
        resource_policy={"execution_deadline_seconds": 10},
    )
    async with _open_ws(_router(schema), subprotocol=subprotocol) as communicator:
        await _start_held_rows(communicator, operation, "first")
        clock[0] = 5.0
        await _start_held_rows(communicator, operation, "second")
        clock[0] = 6.0
        await _start_held_rows(communicator, operation, "third")
        first = await _finish_held_rows(communicator, "first")
        second = await _finish_held_rows(communicator, "second")
        clock[0] = 12.0
        third = await _finish_held_rows(communicator, "third")
    answered = {"data": {"heldRows": [1, 2]}}
    assert [first, second, third] == [answered, answered, answered]


# ---------------------------------------------------------------------------
# Channels-present: one connection over raw ASGI.
#
# The project's own session store acts, waits or fails at a chosen read, and the
# transport holds or refuses a chosen message. Those two are inputs a deployment really
# has, so these rows name no part of the revocation, and ``_Wire.written`` is the whole
# ordered transcript of what the application handed its server.
#
# Fakeshop has no ``config/asgi.py`` or WebSocket mount (rungs 1-3). Live HTTP
# sibling: ``examples/fakeshop/test_query/test_transport_api.py``.
# ---------------------------------------------------------------------------

_SCRIPTED_ENGINE = "scripted_session_engine"
_OPENED = ["accept", "connection_ack"]
_CLOSED = f"close {_REVOKED_CLOSE_CODE} {_REVOKED_CLOSE_REASON}"
_BOTH_PROTOCOLS = pytest.mark.parametrize("subprotocol", [_TRANSPORT_WS, _LEGACY_WS])


class _StoreScript:
    """What the project's session store does next, and how many loads it has served."""

    def __init__(self) -> None:
        self.reads = 0
        self.at: dict[int, Callable[[], object]] = {}
        self.unbuildable = False
        self.undeletable = False

    def restart(self, at: Mapping[int, Callable[[], object]] | None = None) -> None:
        """Count loads from zero again; ``at`` runs a callable inside the load it numbers."""
        self.reads = 0
        self.at = dict(at or {})


@pytest.fixture
def scripted_store(monkeypatch: pytest.MonkeyPatch) -> Iterator[_StoreScript]:
    """Configure a database session engine the test scripts, as ``SESSION_ENGINE`` names it."""
    script = _StoreScript()

    class SessionStore(DatabaseSessionStore):
        def __init__(self, session_key: str | None = None) -> None:
            if script.unbuildable:
                raise RuntimeError("the session store cannot be built")
            super().__init__(session_key)

        @override
        def load(self) -> dict[str, object]:
            script.reads += 1
            script.at.get(script.reads, lambda: None)()
            return super().load()

        @override
        def flush(self) -> None:
            if script.undeletable:
                raise RuntimeError("the session cannot be deleted")
            super().flush()

    engine = stub_module(_SCRIPTED_ENGINE, SessionStore=SessionStore)
    monkeypatch.setitem(sys.modules, _SCRIPTED_ENGINE, engine)
    with override_settings(SESSION_ENGINE=_SCRIPTED_ENGINE):
        yield script


class _Wire:
    """One connection whose transport the test holds (``held``) or breaks (``refusals``).

    Both are keyed by the name of the message: ``accept``, ``close`` or a frame's type.
    ``written`` records every message in order, a held one when it arrives and again when
    it goes out. A held send that is cancelled takes ``unwinding`` turns of the loop to end.
    """

    def __init__(self, application: ProtocolTypeRouter, scope: WebSocketScope) -> None:
        self.application = application
        self.scope = scope
        self.inbox: asyncio.Queue[ASGIReceiveEvent] = asyncio.Queue()
        self.written: list[str] = []
        self.held: dict[str, asyncio.Event] = {}
        self.refusals: dict[str, int] = {}
        self.unwinding = 0
        self.orphans: list[asyncio.Task[object]] = []
        self.task = asyncio.create_task(application(scope, self.inbox.get, self._send))

    async def _send(self, event: ASGISendEvent) -> None:
        name, line = _wire_line(event)
        hold = self.held.pop(name, None)
        if hold is not None:
            self.written.append(f"{line} (held)")
            try:
                await hold.wait()
            except asyncio.CancelledError:
                for _ in range(self.unwinding):
                    await asyncio.sleep(0)
                self.written.append(f"{line} (cancelled)")
                raise
        if self.refusals.get(name, 0):
            self.refusals[name] -= 1
            self.written.append(f"{line} (refused)")
            raise OSError("transport is gone")
        self.written.append(line)

    def deliver(self, *frames: object) -> None:
        """Queue client frames and return before the connection has seen them."""
        for frame in frames:
            self.inbox.put_nowait(
                {"type": "websocket.receive", "bytes": None, "text": json.dumps(frame)},
            )

    async def receive(self, *frames: object) -> None:
        """Deliver client frames together, then let the connection answer them."""
        self.deliver(*frames)
        await _settle()

    async def start(self, op_id: str, query: str) -> None:
        """Start one operation in the protocol the handshake offered."""
        await self.receive(self.operation(op_id, query))

    def operation(self, op_id: str, query: str) -> dict[str, object]:
        """The frame that starts one operation."""
        operation_frame, _success_frame = _PROTOCOL_FRAMES[self.subprotocol]
        return {"type": operation_frame, "id": op_id, "payload": {"query": query}}

    @property
    def subprotocol(self) -> str:
        """The one subprotocol the handshake offered."""
        return next(iter(self.scope["subprotocols"]))

    async def leave(self) -> None:
        """Deliver the client's disconnect."""
        self.inbox.put_nowait({"type": "websocket.disconnect", "code": 1000, "reason": None})
        await _settle()

    async def ended(self) -> None:
        """Wait for the application to end, whatever it ends with."""
        done, _pending = await asyncio.wait({self.task}, timeout=10)
        assert done, f"the application never returned: {self.written}"


def _wire_line(event: ASGISendEvent) -> tuple[str, str]:
    """Return the name of one server message and its line in the transcript."""
    if event["type"] == "websocket.close":
        return "close", f"close {event.get('code')} {event.get('reason')}"
    if event["type"] == "websocket.accept":
        return "accept", "accept"
    assert event["type"] == "websocket.send", event
    text = event["text"]
    assert text is not None, event
    frame = json_object(json_loads(text))
    name = str(frame["type"])
    return name, f"{name} {frame['id']}" if "id" in frame else name


def _nothing() -> None:
    """Occupy the session reads' worker thread for no time."""


async def _settle() -> None:
    """Return once the connection has nothing left to do before its next input.

    Every session read runs on asgiref's one thread-sensitive worker, so a call queued
    behind a read returns after it. Each round lets the loop go on from the read it waited
    for; no step here needs as many reads as there are rounds.
    """
    for _ in range(12):
        await sync_to_async(_nothing)()
        for _ in range(25):
            await asyncio.sleep(0)


@contextlib.asynccontextmanager
async def _open_wire(
    subprotocol: str,
    *,
    cookie: str | None = None,
    schema: strawberry.Schema = SCHEMA,
    window: float = 0.0,
    refusals: Mapping[str, int] | None = None,
) -> AsyncGenerator[_Wire, None]:
    """Open one connection and initialise it; on exit the client leaves and the tasks end.

    ``orphans`` holds the tasks that outlived the application, for a row to judge.
    """
    headers = [(b"host", b"testserver"), (b"origin", b"http://testserver")]
    if cookie is not None:
        headers.append((b"cookie", cookie.encode()))
    scope = websocket_scope(headers)
    scope["path"] = "/graphql"
    scope["subprotocols"] = [subprotocol]
    wire = _Wire(_router(schema, websocket_revalidation_window=window), scope)
    wire.refusals.update(refusals or {})
    wire.inbox.put_nowait({"type": "websocket.connect"})
    try:
        await _settle()
        await wire.receive({"type": "connection_init"})
        yield wire
    finally:
        await wire.leave()
        await wire.ended()
        await _settle()
        wire.orphans = [task for task in asyncio.all_tasks() if task is not asyncio.current_task()]
        for task in wire.orphans:
            task.cancel()
        await asyncio.gather(*wire.orphans, return_exceptions=True)


def _logged_failures(caplog: pytest.LogCaptureFixture) -> list[type[BaseException] | None]:
    """The exception types the package logged at ``ERROR``, in order."""
    return [
        record.exc_info[0] if record.exc_info else None
        for record in _package_logger_records(caplog)
    ]


@_BOTH_PROTOCOLS
@pytest.mark.parametrize(
    ("refusals", "attempts"),
    [
        pytest.param(1, [f"{_CLOSED} (refused)", _CLOSED], id="the-retry-is-sent"),
        pytest.param(2, [f"{_CLOSED} (refused)"] * 2, id="the-retry-fails-too"),
    ],
)
@pytest.mark.django_db(transaction=True)
async def test_a_refused_revocation_close_is_retried_once_and_never_again(
    subprotocol: str,
    refusals: int,
    attempts: list[str],
    caplog: pytest.LogCaptureFixture,
) -> None:
    """The next operation retries a close the transport refused; later ones start none."""
    user, cookie, session_key = await _make_user_and_session("wire_retry")
    controller = _controller("wire")

    async with _open_wire(subprotocol, cookie=cookie) as wire:
        await wire.start("1", _controlled_subscription("wire"))
        await _flush_the_session(user, session_key)
        wire.refusals["close"] = refusals
        controller.release(0)
        await _settle()
        assert wire.written == [*_OPENED, attempts[0]]

        await wire.start("2", _TICK_SUBSCRIPTION)
        assert wire.written == [*_OPENED, *attempts]
        await wire.start("3", _TICK_SUBSCRIPTION)
        await wire.start("4", _TICK_SUBSCRIPTION)

    assert wire.written == [*_OPENED, *attempts]
    assert _logged_failures(caplog) == [OSError] * refusals
    assert controller.emitted == ["wire-1"]
    assert wire.orphans == []


@_BOTH_PROTOCOLS
@pytest.mark.django_db(transaction=True)
async def test_a_refused_revocation_close_is_logged_and_never_raised_out_of_its_task(
    subprotocol: str,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Each refused attempt is one numbered log record, and asyncio has nothing to add.

    Nobody has to retrieve what the close's task ended with, so an exception left in it
    would be reported by asyncio as never retrieved.
    """
    user, cookie, session_key = await _make_user_and_session("wire_unretrieved")
    controller = _controller("wire")

    async with _open_wire(subprotocol, cookie=cookie) as wire:
        await wire.start("1", _controlled_subscription("wire"))
        await _flush_the_session(user, session_key)
        wire.refusals["close"] = 2
        controller.release(0)
        await _settle()
        await wire.start("2", _TICK_SUBSCRIPTION)
    del wire
    _ = gc.collect()

    messages = [record.getMessage() for record in _package_logger_records(caplog)]
    attempts = [message.partition("(")[2].partition(")")[0] for message in messages]
    assert attempts == ["attempt 1 of 2", "attempt 2 of 2"]
    assert [r.getMessage() for r in caplog.records if r.name == "asyncio"] == []


@pytest.mark.parametrize(
    ("subprotocol", "control"),
    [(_TRANSPORT_WS, "pong"), (_LEGACY_WS, "complete 2")],
)
@pytest.mark.django_db(transaction=True)
async def test_control_frame_send_serializes_with_a_concurrent_revocation(
    subprotocol: str,
    control: str,
) -> None:
    """A control frame the transport holds keeps the revocation behind it.

    Both take the connection's one lease, so no close can be written between the decision
    to send a control frame and the frame itself.
    """
    user, cookie, session_key = await _make_user_and_session("wire_control")
    refused, sibling = _controller("wire-a"), _controller("wire-b")
    provoking_frame, reply = _PROTOCOL_PROVOKED_CONTROL[subprotocol]

    async with _open_wire(subprotocol, cookie=cookie) as wire:
        await wire.start("1", _controlled_subscription("wire-a"))
        await wire.start("2", _controlled_subscription("wire-b"))
        await _flush_the_session(user, session_key)
        slow = wire.held[reply] = asyncio.Event()
        await wire.receive({"type": provoking_frame, "id": "2"})
        refused.release(0)
        await _settle()
        assert refused.emitted == ["wire-a-1"]
        assert wire.written == [*_OPENED, f"{control} (held)"]
        slow.set()
        await _settle()

    assert wire.written == [
        *_OPENED,
        f"{control} (held)",
        control,
        _CLOSED,
    ]
    assert sibling.emitted == []


@_BOTH_PROTOCOLS
@pytest.mark.django_db(transaction=True)
async def test_a_second_checkpoint_waits_for_the_close_in_flight_before_it_retries(
    subprotocol: str,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Two refused operations share the held close; only its failure lets the second one close."""
    user, cookie, session_key = await _make_user_and_session("wire_shared_close")
    first, second = _controller("wire-a"), _controller("wire-b")

    async with _open_wire(subprotocol, cookie=cookie) as wire:
        await wire.start("1", _controlled_subscription("wire-a"))
        await wire.start("2", _controlled_subscription("wire-b"))
        await _flush_the_session(user, session_key)
        slow = wire.held["close"] = asyncio.Event()
        wire.refusals["close"] = 1
        first.release(0)
        await _settle()
        second.release(0)
        await _settle()
        assert second.emitted == ["wire-b-1"]
        assert wire.written == [*_OPENED, f"{_CLOSED} (held)"]
        assert _logged_failures(caplog) == []

        slow.set()
        await _settle()

    assert wire.written == [
        *_OPENED,
        f"{_CLOSED} (held)",
        f"{_CLOSED} (refused)",
        _CLOSED,
    ]
    assert _logged_failures(caplog) == [OSError]
    assert (first.finalized, second.finalized) == (True, True)


@contextlib.asynccontextmanager
async def _open_wire_with_a_held_close(
    subprotocol: str,
) -> AsyncGenerator[tuple[_Wire, asyncio.Event], None]:
    """Refuse a connection and hold its close in the transport until the event is set."""
    user, cookie, session_key = await _make_user_and_session("wire_held_close")
    controller = _controller("wire")
    async with _open_wire(subprotocol, cookie=cookie) as wire:
        await wire.start("1", _controlled_subscription("wire"))
        await _flush_the_session(user, session_key)
        slow = wire.held["close"] = asyncio.Event()
        controller.release(0)
        await _settle()
        assert wire.written == [*_OPENED, f"{_CLOSED} (held)"]
        try:
            yield wire, slow
        finally:
            slow.set()


@_BOTH_PROTOCOLS
@pytest.mark.django_db(transaction=True)
async def test_a_checkpoint_after_a_client_stop_waits_for_the_same_close(subprotocol: str) -> None:
    """Stopping the operation that found the refusal frees the lease, not a second close."""
    async with _open_wire_with_a_held_close(subprotocol) as (wire, slow):
        await wire.receive({"type": _PROTOCOL_CANCEL_FRAMES[subprotocol], "id": "1"})
        await wire.start("2", _TICK_SUBSCRIPTION)
        assert wire.written == [*_OPENED, f"{_CLOSED} (held)"]
        slow.set()
        await _settle()
        await wire.start("3", _TICK_SUBSCRIPTION)

    assert wire.written == [*_OPENED, f"{_CLOSED} (held)", _CLOSED]


@_BOTH_PROTOCOLS
@pytest.mark.django_db(transaction=True)
async def test_a_disconnect_returns_only_after_the_close_in_flight_is_sent(
    subprotocol: str,
) -> None:
    """The application outlives its own close, and a disconnect starts no second one."""
    async with _open_wire_with_a_held_close(subprotocol) as (wire, slow):
        await wire.leave()
        assert not wire.task.done()
        slow.set()
        await wire.ended()

    assert wire.task.exception() is None
    assert wire.written == [*_OPENED, f"{_CLOSED} (held)", _CLOSED]
    assert wire.orphans == []


@_BOTH_PROTOCOLS
@pytest.mark.parametrize("cancellations", [1, 2])
@pytest.mark.django_db(transaction=True)
async def test_a_cancelled_disconnect_leaves_no_task_retaining_the_connection(
    subprotocol: str,
    cancellations: int,
) -> None:
    """A server that cancels the application while it waits for the close ends the close too.

    ``asyncio.wait_for`` around a protocol handler is the common shape: past its deadline
    the server cancels, and may cancel again. The close cannot be finished by anybody
    after that, so it is cancelled with the application, which still ends as cancelled, and
    not one task is left holding the socket, its scope or its actor.
    """
    async with _open_wire_with_a_held_close(subprotocol) as (wire, _slow):
        await wire.leave()
        assert not wire.task.done()
        for _ in range(cancellations):
            wire.task.cancel()
            await asyncio.sleep(0)
        await wire.ended()

    assert wire.task.cancelled()
    assert wire.written == [*_OPENED, f"{_CLOSED} (held)", f"{_CLOSED} (cancelled)"]
    assert wire.orphans == []


@_BOTH_PROTOCOLS
@pytest.mark.django_db(transaction=True)
async def test_a_cancelled_disconnect_returns_only_after_the_close_has_unwound(
    subprotocol: str,
) -> None:
    """A transport that takes its time to end a cancelled send is waited for.

    Read at the moment the application ends: a moment later the close has ended either way.
    """
    async with _open_wire_with_a_held_close(subprotocol) as (wire, _slow):
        wire.unwinding = 20
        await wire.leave()
        wire.task.cancel()
        await wire.ended()
        assert wire.written[-1] == f"{_CLOSED} (cancelled)"

    assert wire.task.cancelled()


@_BOTH_PROTOCOLS
@pytest.mark.django_db(transaction=True)
async def test_a_teardown_that_raises_still_settles_the_close_and_propagates(
    subprotocol: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Upstream's own ``disconnect`` failing neither orphans the close nor is swallowed."""
    native = GraphQLWSConsumer.disconnect

    async def failing_teardown(consumer: GraphQLWSConsumer, code: int) -> None:
        await native(consumer, code)
        raise RuntimeError("upstream teardown failed")

    monkeypatch.setattr(GraphQLWSConsumer, "disconnect", failing_teardown)
    async with _open_wire_with_a_held_close(subprotocol) as (wire, slow):
        await wire.leave()
        assert not wire.task.done()
        slow.set()
        await wire.ended()

    assert str(wire.task.exception()) == "upstream teardown failed"
    assert wire.written == [*_OPENED, f"{_CLOSED} (held)", _CLOSED]
    assert wire.orphans == []


@_BOTH_PROTOCOLS
@pytest.mark.django_db(transaction=True)
async def test_a_teardown_cancelled_before_it_returns_still_settles_the_close(
    subprotocol: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A cancellation that lands in upstream's ``disconnect`` still waits for the close.

    The server's cancellation arrives before upstream's teardown is over, so the wait for
    the close has not begun. It runs all the same, and the cancellation goes on after it.
    """
    native = GraphQLWSConsumer.disconnect
    parked = asyncio.Event()

    async def parked_teardown(consumer: GraphQLWSConsumer, code: int) -> None:
        await native(consumer, code)
        parked.set()
        await asyncio.Event().wait()

    monkeypatch.setattr(GraphQLWSConsumer, "disconnect", parked_teardown)
    async with _open_wire_with_a_held_close(subprotocol) as (wire, slow):
        await wire.leave()
        await _reached(parked, "the package's disconnect never delegated to upstream")
        wire.task.cancel()
        await _settle()
        assert not wire.task.done()
        slow.set()
        await wire.ended()

    assert wire.task.cancelled()
    assert wire.written == [*_OPENED, f"{_CLOSED} (held)", _CLOSED]
    assert wire.orphans == []


def _delete_session(_user_pk: object, session_key: str) -> None:
    Session.objects.filter(pk=session_key).delete()


def _expire_session(_user_pk: object, session_key: str) -> None:
    yesterday = timezone.now() - datetime.timedelta(days=1)
    Session.objects.filter(pk=session_key).update(expire_date=yesterday)


def _disable_user(user_pk: object, _session_key: str) -> None:
    get_user_model().objects.filter(pk=user_pk).update(is_active=False)


def _delete_user(user_pk: object, _session_key: str) -> None:
    get_user_model().objects.filter(pk=user_pk).delete()


def _change_password(user_pk: object, _session_key: str) -> None:
    get_user_model().objects.filter(pk=user_pk).update(password=make_password("pw-other-7q"))


def _lose_store(_user_pk: object, _session_key: str) -> None:
    raise OperationalError("the session store is down")


async def _refused_at_read(
    store: _StoreScript,
    subprotocol: str,
    cause: Callable[[object, str], None],
    read: int,
) -> list[str]:
    """Run one fixed script whose session goes inside load ``read``; return the wire from there.

    The script's nine loads are two running operations' admissions and results, a rejected
    document's admission and ``error`` frame, and an operation started after a stop.
    """
    user, cookie, session_key = await _make_user_and_session(f"wire_read_{read}")
    channel = f"wire-{read}"
    controller = _controller(channel)
    before: list[str] = []

    async with _open_wire(subprotocol, cookie=cookie) as wire:

        def revoke() -> None:
            before.extend(wire.written)
            cause(saved_pk(user), session_key)

        store.restart({read: revoke})
        await wire.start("1", _controlled_subscription(channel))
        await wire.start("2", _TICK_SUBSCRIPTION)
        controller.release(0)
        await wire.receive({"type": "ping"})
        await wire.start("3", _INVALID_SUBSCRIPTION)
        controller.release(1)
        await wire.receive({"type": _PROTOCOL_CANCEL_FRAMES[subprotocol], "id": "1"})
        await wire.start("4", _TICK_SUBSCRIPTION)

    assert before[:2] == _OPENED, f"the script never made load {read}"
    assert store.reads == read
    return wire.written[len(before) :]


@_BOTH_PROTOCOLS
@pytest.mark.parametrize(
    "cause",
    [
        _delete_session,
        _expire_session,
        _disable_user,
        _delete_user,
        _change_password,
        _lose_store,
    ],
)
@pytest.mark.django_db(transaction=True)
async def test_a_session_that_ends_inside_any_read_closes_the_socket_and_writes_no_frame(
    subprotocol: str,
    cause: Callable[[object, str], None],
    scripted_store: _StoreScript,
) -> None:
    """Whichever checkpoint reads the dead session, the wire is one ``4403`` and nothing else.

    Every read of one script is tried in turn, and no read follows the one that refused.
    """
    answers = [
        await _refused_at_read(scripted_store, subprotocol, cause, read) for read in range(1, 10)
    ]
    assert answers == [[_CLOSED]] * 9


@pytest.mark.parametrize(
    ("subprotocol", "revoked", "answers"),
    [
        (_TRANSPORT_WS, False, ["next 1", "next 2", "complete 2"]),
        (
            _LEGACY_WS,
            False,
            [
                "data 1",
                "complete 1",
                "data 2",
                "complete 2",
            ],
        ),
        (_TRANSPORT_WS, True, [_CLOSED]),
        (_LEGACY_WS, True, [_CLOSED]),
    ],
)
@pytest.mark.django_db(transaction=True)
async def test_a_client_stop_during_a_session_read_leaves_a_socket_that_answers(
    subprotocol: str,
    *,
    revoked: bool,
    answers: list[str],
    scripted_store: _StoreScript,
) -> None:
    """The read's own answer decides: the next operation runs, or the socket is closed.

    Channels takes the stop up once the worker thread that reads the session is free, so a
    result the read authorized is still sent.
    """
    user, cookie, session_key = await _make_user_and_session("wire_stop_in_read")
    controller = _controller("wire")
    go_on = threading.Event()

    def held_read() -> None:
        assert go_on.wait(10)
        _delete_session(saved_pk(user), session_key if revoked else "another session")

    async with _open_wire(subprotocol, cookie=cookie) as wire:
        await wire.start("1", _controlled_subscription("wire"))
        scripted_store.restart({1: held_read})
        controller.release(0)
        await _wait_until(lambda: scripted_store.reads, lambda: "the result was never checked")
        wire.deliver({"type": _PROTOCOL_CANCEL_FRAMES[subprotocol], "id": "1"})
        go_on.set()
        await _settle()
        assert controller.finalized
        await wire.start("2", _TICK_SUBSCRIPTION)

    assert wire.written == [*_OPENED, *answers]
    assert wire.orphans == []


@_BOTH_PROTOCOLS
@pytest.mark.django_db(transaction=True)
async def test_a_client_that_leaves_during_a_session_read_leaves_nothing_behind(
    subprotocol: str,
    scripted_store: _StoreScript,
) -> None:
    """The disconnect arrives while a dead session is being read: no frame, no task."""
    user, cookie, session_key = await _make_user_and_session("wire_leave_in_read")
    controller = _controller("wire")
    go_on = threading.Event()

    def held_read() -> None:
        assert go_on.wait(10)
        _delete_session(saved_pk(user), session_key)

    async with _open_wire(subprotocol, cookie=cookie) as wire:
        await wire.start("1", _controlled_subscription("wire"))
        scripted_store.restart({1: held_read})
        controller.release(0)
        await _wait_until(lambda: scripted_store.reads, lambda: "the result was never checked")
        wire.inbox.put_nowait({"type": "websocket.disconnect", "code": 1000, "reason": None})
        go_on.set()
        await wire.ended()

    assert wire.written == [*_OPENED, _CLOSED]
    assert wire.task.exception() is None
    assert controller.finalized
    assert wire.orphans == []


@_BOTH_PROTOCOLS
@pytest.mark.parametrize(
    ("setting", "value", "failures"),
    [
        pytest.param("SESSION_ENGINE", None, [ConfigurationError], id="engine-none"),
        pytest.param("SESSION_ENGINE", "nope", [ConfigurationError], id="engine-missing"),
        pytest.param("SESSION_ENGINE", "json", [ConfigurationError], id="engine-storeless"),
        # ``get_user`` answers anonymous for a backend the project no longer lists.
        pytest.param(
            "AUTHENTICATION_BACKENDS",
            ["django.contrib.auth.backends.AllowAllUsersModelBackend"],
            [],
            id="backend-removed",
        ),
    ],
)
@pytest.mark.django_db(transaction=True)
async def test_a_setting_that_stops_answering_for_the_session_closes_the_open_socket(
    subprotocol: str,
    setting: str,
    value: object,
    failures: list[type[BaseException]],
    caplog: pytest.LogCaptureFixture,
) -> None:
    """The engine and the backends are read at each check, and a check that cannot run refuses."""
    _user, cookie, _session_key = await _make_user_and_session("wire_settings")
    controller = _controller("wire")

    async with _open_wire(subprotocol, cookie=cookie) as wire:
        await wire.start("1", _controlled_subscription("wire"))
        with override_settings(**{setting: value}):
            controller.release(0)
            await _settle()
        await wire.start("2", _TICK_SUBSCRIPTION)

    assert wire.written == [*_OPENED, _CLOSED]
    assert _logged_failures(caplog) == failures


@pytest.mark.django_db(transaction=True)
async def test_a_logout_whose_store_cannot_delete_still_ends_the_socket(
    scripted_store: _StoreScript,
    logout_schema: DjangoSchema,
) -> None:
    """The failed logout's own ``error`` is refused too, though its session is still stored."""
    _user, cookie, session_key = await _make_user_and_session("wire_failed_logout")

    async with _open_wire(_TRANSPORT_WS, cookie=cookie, schema=logout_schema) as wire:
        scripted_store.undeletable = True
        await wire.start("1", _LOGOUT_MUTATION)

    assert wire.written == [*_OPENED, _CLOSED]
    assert await _session_row_still_exists(session_key)


@_BOTH_PROTOCOLS
@pytest.mark.django_db(transaction=True)
async def test_a_running_subscription_sees_the_changed_user_after_the_next_check(
    subprotocol: str,
) -> None:
    """A rename reaches the resolver with the value after the next check, not the one before."""
    controller = _controller("wire")

    @strawberry.type
    class _Names:
        @strawberry.subscription
        async def names(self, info: strawberry.Info) -> AsyncIterator[str]:
            for index in range(3):
                await controller.gates[index].wait()
                controller.emitted.append(_scope_actor(_ws_request(info)).username)
                yield controller.emitted[-1]

    user, cookie, _session_key = await _make_user_and_session("wire_old_name")
    schema = strawberry.Schema(Query, subscription=_Names)
    async with _open_wire(subprotocol, cookie=cookie, schema=schema) as wire:
        await wire.start("1", "subscription { names }")
        controller.release(0)
        await _settle()
        await _rename_and_promote_the_user(user, "wire_new_name")
        controller.release(1)
        await _settle()
        controller.release(2)
        await _settle()

    _operation_frame, success_frame = _PROTOCOL_FRAMES[subprotocol]
    assert controller.emitted == ["wire_old_name", "wire_old_name", "wire_new_name"]
    assert wire.written == [*_OPENED, *[f"{success_frame} 1"] * 3, "complete 1"]


@_BOTH_PROTOCOLS
@pytest.mark.django_db(transaction=True)
async def test_a_server_cancelling_the_application_writes_no_close(subprotocol: str) -> None:
    """A cancellation with an operation running passes through; it is no revocation."""
    _user, cookie, _session_key = await _make_user_and_session("wire_cancelled")
    controller = _controller("wire")

    async with _open_wire(subprotocol, cookie=cookie) as wire:
        await wire.start("1", _controlled_subscription("wire"))
        assert controller.started.is_set()
        wire.task.cancel()
        await _settle()
        assert wire.task.cancelled()
        assert wire.written == _OPENED

    # The tasks upstream leaves behind end without one either.
    assert [line for line in wire.written if line.startswith("close")] == []


@pytest.mark.parametrize(
    ("subprotocol", "operation"),
    [
        (_TRANSPORT_WS, "mutation { write }"),
        (_TRANSPORT_WS, "subscription { write }"),
        (_LEGACY_WS, "subscription { write }"),
    ],
)
@pytest.mark.django_db(transaction=True)
async def test_an_operation_revoked_between_its_admission_and_its_first_step_never_starts(
    subprotocol: str,
    operation: str,
    scripted_store: _StoreScript,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """An admitted operation whose task has not begun does not run once the socket is revoked.

    Its frames would be refused, but a mutation's writes would not. The admission's session
    read is held in the worker thread while another operation's result waits behind it.
    When the read goes on, that result is checked first, by a store that can no longer be
    built: it is refused without a thread hop, after the new task was made and before it runs.
    """
    ran: list[str] = []

    @strawberry.type
    class _WriteMutation:
        @strawberry.mutation
        def write(self) -> str:
            ran.append("mutation")
            return "written"

    @strawberry.type
    class _WriteSubscription(Subscription):
        @strawberry.subscription
        async def write(self) -> AsyncIterator[str]:
            ran.append("subscription")
            yield "written"

    _user, cookie, _key = await _make_user_and_session("wire_first_step")
    controller = _controller("wire")
    go_on = threading.Event()
    schema = strawberry.Schema(Query, _WriteMutation, _WriteSubscription)

    async with _open_wire(subprotocol, cookie=cookie, schema=schema) as wire:
        await wire.start("1", _controlled_subscription("wire"))
        scripted_store.restart({1: lambda: go_on.wait(10)})
        wire.deliver(wire.operation("2", operation))
        await _wait_until(lambda: scripted_store.reads, lambda: "operation 2 was never checked")
        controller.release(0)
        await _wait_until(lambda: controller.emitted, lambda: "operation 1 gave no result")
        scripted_store.unbuildable = True
        go_on.set()
        await _settle()

    assert ran == []
    assert scripted_store.reads == 1, "operation 2 was not admitted by its own read"
    assert wire.written == [*_OPENED, _CLOSED]
    assert _logged_failures(caplog) == [RuntimeError]


@_BOTH_PROTOCOLS
@pytest.mark.parametrize(
    ("age", "reads"),
    [
        pytest.param(9.999, [1, 1, 1], id="younger-than-the-window"),
        pytest.param(10.0, [1, 2, 2], id="exactly-the-window"),
        pytest.param(10.001, [1, 2, 2], id="older-than-the-window"),
    ],
)
@pytest.mark.django_db(transaction=True)
async def test_the_window_authorizes_only_a_revalidation_strictly_younger_than_it(
    subprotocol: str,
    age: float,
    reads: list[int],
    scripted_store: _StoreScript,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A read authorizes strictly less than the window's seconds; the next read starts it anew.

    The connection's first check always reads. The clock is driven through
    ``consumers._monotonic``, the module's test seam.
    """
    clock = [1000.0]
    monkeypatch.setattr(consumers_module, "_monotonic", lambda: clock[0])
    _user, cookie, _session_key = await _make_user_and_session("wire_window")
    controller = _controller("wire")
    counted: list[int] = []

    async with _open_wire(subprotocol, cookie=cookie, window=10.0) as wire:
        scripted_store.restart()
        await wire.start("1", _controlled_subscription("wire"))
        counted.append(scripted_store.reads)
        clock[0] += age
        controller.release(0)
        await _settle()
        counted.append(scripted_store.reads)
        controller.release(1)
        await _settle()
        counted.append(scripted_store.reads)

    assert counted == reads
    assert controller.emitted == ["wire-1", "wire-2"]


@_BOTH_PROTOCOLS
@pytest.mark.parametrize(
    ("signed_in", "reads"),
    [
        pytest.param(
            True,
            [
                1,
                2,
                2,
                3,
                3,
            ],
            id="signed-in",
        ),
        pytest.param(
            False,
            [
                0,
                0,
                0,
                0,
                0,
            ],
            id="anonymous",
        ),
    ],
)
@pytest.mark.django_db(transaction=True)
async def test_the_default_zero_window_reads_once_at_every_checkpoint_and_nowhere_else(
    subprotocol: str,
    *,
    signed_in: bool,
    reads: list[int],
    scripted_store: _StoreScript,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """One read per admission and per result; none for control frames, anonymous or revoked.

    The clock stands still, so a check that reused a read of the same instant would show.
    """
    monkeypatch.setattr(consumers_module, "_monotonic", lambda: 1000.0)
    user, cookie, session_key = await _make_user_and_session("wire_reads")
    controller = _controller("wire")
    counted: list[int] = []

    async with _open_wire(subprotocol, cookie=cookie if signed_in else None) as wire:
        scripted_store.restart()
        await wire.start("1", _controlled_subscription("wire"))
        counted.append(scripted_store.reads)
        controller.release(0)
        await _settle()
        counted.append(scripted_store.reads)
        await wire.receive({"type": "ping"})
        counted.append(scripted_store.reads)
        await _flush_the_session(user, session_key)
        controller.release(1)
        await _settle()
        counted.append(scripted_store.reads)
        await wire.receive({"type": "ping"}, wire.operation("2", _TICK_SUBSCRIPTION))
        counted.append(scripted_store.reads)

    assert counted == reads
    assert wire.written.count(_CLOSED) == signed_in


@_BOTH_PROTOCOLS
@pytest.mark.parametrize(
    (
        "refused",
        "frame",
        "written",
        "failures",
    ),
    [
        pytest.param(
            {"connection_ack": 1},
            {"type": "ping"},
            ["accept", "connection_ack (refused)", "close 1011 Internal error"],
            [OSError],
            id="the-acknowledgement",
        ),
        pytest.param(
            {"connection_ack": 1, "close": 1},
            {"type": "ping"},
            ["accept", "connection_ack (refused)", "close 1011 Internal error (refused)"],
            [OSError, OSError],
            id="the-acknowledgement-and-the-close",
        ),
        pytest.param(
            {},
            5,
            [*_OPENED, "close 4400 Failed to parse message"],
            [TypeError],
            id="nothing-and-the-frame-is-a-scalar",
        ),
        pytest.param(
            {"close": 1},
            5,
            [*_OPENED, "close 4400 Failed to parse message (refused)"],
            [TypeError, OSError],
            id="the-close-of-a-scalar-frame",
        ),
    ],
)
@pytest.mark.django_db(transaction=True)
async def test_a_message_loop_failure_ends_the_connection_whatever_the_transport_refuses(
    subprotocol: str,
    refused: dict[str, int],
    frame: object,
    written: list[str],
    failures: list[type[BaseException]],
    caplog: pytest.LogCaptureFixture,
) -> None:
    """One close is tried, each failure is logged, and nothing answers a later frame."""
    async with _open_wire(subprotocol, refusals=refused) as wire:
        await wire.receive(frame)
        await wire.start("1", _TICK_SUBSCRIPTION)

    assert wire.written == written
    assert _logged_failures(caplog) == failures
    assert wire.task.exception() is None
    assert wire.orphans == []


@pytest.mark.parametrize(
    ("host", "server_answer"),
    [
        pytest.param([(b"host", b"testserver")], "accept", id="allowed"),
        pytest.param([(b"host", b"evil.example")], "close None None", id="refused"),
        pytest.param([(b"host", b"testserver")] * 2, "close None None", id="given-twice"),
    ],
)
@pytest.mark.django_db(transaction=True)
async def test_no_other_handshake_field_changes_the_host_verdict(
    host: list[tuple[bytes, bytes]],
    server_answer: str,
) -> None:
    """A query, a cookie and headers Django's request cannot read leave the verdict alone."""
    scope = websocket_scope(
        [
            *host,
            (b"origin", b"http://testserver"),
            (b"cookie", b"\xff\xfe=\xff; sessionid="),
            (b"content-type", b"multipart/form-data; charset=\xff"),
            (b"content-length", b"not a number"),
        ],
    )
    scope["path"] = "/graphql"
    scope["query_string"] = b"\xff\xfe=evil.example"
    scope["subprotocols"] = [_TRANSPORT_WS]
    wire = _Wire(_router(), scope)
    wire.inbox.put_nowait({"type": "websocket.connect"})
    await _settle()
    answers = list(wire.written)
    await wire.leave()
    await wire.ended()

    assert answers == [server_answer]


def test_the_built_router_class_outlives_the_channels_install() -> None:
    """After the first access the class is returned without asking for channels again."""
    built = _router_class()
    with blocked_modules("channels", "strawberry.channels"):
        assert _router_class() is built


@pytest.mark.parametrize(
    "missing",
    ["channels", "channels.security.websocket", "strawberry.channels"],
)
def test_a_failed_first_access_is_retried_by_the_next_one(missing: str) -> None:
    """One module object fails while a dependency is missing and works once it is there."""
    with evicted_modules(*_CHANNELS_PREFIXES, parent=django_strawberry_framework, attr="routers"):
        module = importlib.import_module("django_strawberry_framework.routers")
        with blocked_modules(missing), pytest.raises(ImportError, match=_HINT_SUBSTRING):
            read_attr(module, "DjangoGraphQLProtocolRouter")
        built = read_attr(module, "DjangoGraphQLProtocolRouter")
        assert isinstance(built, type)
        assert read_attr(module, "DjangoGraphQLProtocolRouter") is built


@pytest.mark.parametrize(
    ("repaired", "message"),
    [
        pytest.param({}, "requires a usable Django ASGI application", id="application"),
        pytest.param(
            {"django_application": _unreachable_application},
            "websocket_url_pattern must be",
            id="pattern",
        ),
        pytest.param(
            {"django_application": _unreachable_application, "websocket_url_pattern": "^x$"},
            "websocket_revalidation_window must be",
            id="window",
        ),
        pytest.param(
            {
                "django_application": _unreachable_application,
                "websocket_url_pattern": "^x$",
                "websocket_revalidation_window": 5.0,
            },
            _WINDOW_WITH_CLASS_SUBSTRING,
            id="window-with-an-injected-consumer",
        ),
        pytest.param(
            {
                "django_application": _unreachable_application,
                "websocket_url_pattern": "^x$",
                "websocket_revalidation_window": 0.0,
            },
            "websocket_consumer_class must be either",
            id="consumer",
        ),
    ],
)
def test_the_first_unusable_argument_is_the_one_construction_names(
    repaired: dict[str, object],
    message: str,
) -> None:
    """With every argument unusable, each repair moves the refusal to the next check."""
    unusable: dict[str, object] = {
        "django_application": None,
        "websocket_url_pattern": "(",
        "websocket_revalidation_window": -1.0,
        "websocket_consumer_class": object(),
    }
    with pytest.raises(ConfigurationError, match=re.escape(message)):
        _router(SCHEMA, **{**unusable, **repaired})

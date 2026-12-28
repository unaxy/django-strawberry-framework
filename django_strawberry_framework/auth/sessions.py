"""The auth session boundary: transport classification, session pre-check, scope lock, capability.

``login`` and ``logout`` open on this module (``auth/mutations.py::_transport_prologue``,
spec-040 Decision 11): which transport the request came by, whether that transport can
honour the field, and the session to act on. On a Channels scope ``scope_session_lock``
then serializes them. Nothing here is public: neither ``auth.__all__`` nor the package
root names it. Importing it does not import ``channels``.

``logout_supported`` reads the session engine through ``utils/sessions.py``, whose module
docstring says why that read lives outside ``auth``.
"""

from __future__ import annotations

import asyncio
import enum
from typing import TYPE_CHECKING, cast

from django.contrib.sessions.backends.signed_cookies import (
    SessionStore as SignedCookieSessionStore,
)
from django.http import HttpRequest

from django_strawberry_framework.exceptions import ConfigurationError
from django_strawberry_framework.utils import introspection
from django_strawberry_framework.utils._narrowing import is_real_instance
from django_strawberry_framework.utils.imports import CHANNELS_FLOOR, require_optional_module
from django_strawberry_framework.utils.permissions import ChannelsRequestAdapter
from django_strawberry_framework.utils.sessions import (
    scope_key,
    scope_singleton,
    session_store_class,
)

if TYPE_CHECKING:
    from django.contrib.sessions.backends.base import SessionBase

    from django_strawberry_framework.utils.permissions import MutableChannelsScope

# ``classify_transport``'s channels-absent hint. The router's twin, worded for its own
# feature, is ``routers.py::_CHANNELS_INSTALL_HINT``.
_CHANNELS_INSTALL_HINT = (
    "A Channels request scope reached the auth session boundary, but channels is not "
    f"installed. Install it with `pip install 'channels>={CHANNELS_FLOOR}'` (the package's "
    "verified Channels floor)."
)

# Where ``scope_session_lock`` keeps its lock on the ASGI scope.
_SCOPE_LOCK_KEY = scope_key("auth_session_lock")


class Transport(enum.Enum):
    """The transports ``classify_transport`` tells apart.

    On ``DJANGO_HTTP`` Django's own ``login`` / ``logout`` change the session. On the two
    Channels transports ``channels.auth``'s do, where ``login_supported`` /
    ``logout_supported`` allow it.
    """

    DJANGO_HTTP = "django_http"
    CHANNELS_HTTP = "channels_http"
    CHANNELS_WEBSOCKET = "channels_websocket"


def classify_transport(request: object) -> Transport:
    """Return the ``Transport`` a ``request_from_info`` result came by.

    The request's real class decides, so a stand-in that only forwards ``__class__`` (a
    Django lazy proxy included) is refused. Its attributes could not tell:
    ``ChannelsRequestAdapter`` answers some of Django's request attributes and forwards the
    rest to the value it wraps, and a Django ``ASGIRequest`` has a ``scope`` too. An
    adapter's ``scope["type"]`` then tells HTTP from WebSocket. Any other object, and a
    scope of any other type or of none, is a ``ConfigurationError``.

    An adapter without ``channels`` installed raises the install hint as an ``ImportError``
    here, ahead of the ``channels.auth`` import, whose own error names no fix.
    """
    if is_real_instance(request, ChannelsRequestAdapter):
        _ = require_optional_module("channels", install_hint=_CHANNELS_INSTALL_HINT)
        scope_type = request.scope.get("type")
        if scope_type == "http":
            return Transport.CHANNELS_HTTP
        if scope_type == "websocket":
            return Transport.CHANNELS_WEBSOCKET
        raise ConfigurationError(
            "The auth session boundary received a Channels request scope with an "
            f'unsupported `type` ({scope_type!r}); expected `"http"` or '
            '`"websocket"`. Serve GraphQL over HTTP through DjangoGraphQLView in your '
            "URLconf, and over WebSocket through DjangoGraphQLProtocolRouter, so the scope "
            "carries a recognized protocol type.",
        )
    if is_real_instance(request, HttpRequest):
        return Transport.DJANGO_HTTP
    raise ConfigurationError(
        "The auth session boundary could not classify the request transport (got "
        f"{introspection.kind(request)}); expected a Django HttpRequest or a Strawberry "
        "Channels request adapter.",
    )


def require_session(request: object, transport: Transport) -> SessionBase:
    """Return the request's session, or raise the error naming the missing middleware.

    Without ``SessionMiddleware`` a Django request has no ``session`` attribute, and
    ``ChannelsRequestAdapter.session`` is ``None``. Either would otherwise fail inside the
    native ``login`` / ``logout``: Django's with an ``AttributeError``, ``channels.auth``'s
    with a ``ValueError``.

    The error also names what loads the user from the session (``AuthenticationMiddleware``,
    ``AuthMiddlewareStack``). Over a session alone ``login`` reports success and the next
    request is anonymous. The message keeps the word "session" (spec-040 "Edge cases").
    """
    session: object = getattr(request, "session", None)
    if session is None:
        raise ConfigurationError(
            f"The auth session boundary has no session for the {transport.value} transport; "
            "install Django's SessionMiddleware and AuthenticationMiddleware (for a Channels "
            "scope, wrap the consumer in AuthMiddlewareStack instead) so login/logout can change a "
            "session and the next request reads its user.",
        )
    # Django's ``SessionMiddleware`` sets the engine's ``SessionStore``, a ``SessionBase``;
    # Channels' sets a ``LazyObject`` around one.
    return cast("SessionBase", session)


def scope_session_lock(scope: MutableChannelsScope) -> asyncio.Lock:
    """Return the ``asyncio.Lock`` of ``scope``, to be held with ``async with``.

    On a Channels scope ``login`` and ``logout`` each await the calls that change the
    session under this one lock, a login's save and undo included. A cancelled ``logout``
    frees it at once, while a teardown the worker thread has begun runs on to its end. The
    lock is stored on the scope (``utils/sessions.py::scope_singleton``), never in a
    process-wide registry or a ``ContextVar``, so two operations share it exactly when they
    share a scope.

    An ``asyncio.Lock`` belongs to the loop it was first contended on, and contending it
    from another raises ``RuntimeError``. No scope is contended from two loops:
    asynchronous execution stays on the loop its consumer runs on, and the ``async_to_sync``
    bridge serves synchronous execution, which runs one field at a time over a scope that
    lasts one request.
    """
    return scope_singleton(scope, _SCOPE_LOCK_KEY, factory=asyncio.Lock)


def login_supported(transport: Transport) -> bool:
    """Return whether ``login`` can leave the browser signed in over ``transport``.

    Signing a browser in gives its session a new key, and an established WebSocket cannot
    send the cookie that carries one. So every WebSocket is refused, whatever the engine.
    """
    return transport is not Transport.CHANNELS_WEBSOCKET


def logout_supported(transport: Transport) -> bool:
    """Return whether ``logout`` can end the browser's session over ``transport``.

    An HTTP response deletes the browser's cookie. An established WebSocket cannot, so there
    ``logout`` has to delete the server's record, and Django's signed-cookie engine keeps
    none. Only that engine's ``SessionStore`` and its subclasses are recognized: any other
    store reads as server-side, one that keeps the session in the cookie included, and a
    project using such a store must not offer ``logout`` over a WebSocket.
    """
    return transport is not Transport.CHANNELS_WEBSOCKET or not issubclass(
        session_store_class(),
        SignedCookieSessionStore,
    )

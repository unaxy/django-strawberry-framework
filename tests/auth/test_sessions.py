"""Transport classification, session pre-check, scope lock, and capability tests.

Unit tests of ``auth/sessions.py`` over fabricated requests and scopes. No user row is
touched, so nothing is seeded. ``login`` and ``logout`` without a session middleware are
driven whole: over Django in ``examples/fakeshop/test_query/test_auth_api.py``, over
Channels in ``tests/auth/test_mutations.py``.
"""

from __future__ import annotations

import asyncio
import contextvars
import sys
import weakref
from collections.abc import Callable, Mapping
from types import SimpleNamespace
from unittest import mock

import pytest
from django.contrib.sessions.backends.base import SessionBase
from django.contrib.sessions.backends.signed_cookies import (
    SessionStore as SignedCookieSessionStore,
)
from django.contrib.sessions.middleware import SessionMiddleware
from django.http import HttpRequest, HttpResponse
from django.test import RequestFactory, override_settings
from django.utils.functional import SimpleLazyObject

import django_strawberry_framework.auth as auth_pkg
import django_strawberry_framework.auth.sessions as sessions_mod
from django_strawberry_framework.auth.sessions import (
    _SCOPE_LOCK_KEY,
    Transport,
    classify_transport,
    login_supported,
    logout_supported,
    require_session,
    scope_session_lock,
)
from django_strawberry_framework.exceptions import ConfigurationError
from django_strawberry_framework.utils._narrowing import instance_state
from django_strawberry_framework.utils.permissions import (
    ChannelsRequestAdapter,
    request_from_info,
)
from tests._idioms import stub_module
from tests._soft_dependency import simulated_absence
from tests._subprocess import run_in_fresh_process

_SIGNED_COOKIES_ENGINE = "django.contrib.sessions.backends.signed_cookies"


def _adapter(scope: Mapping[str, object]) -> ChannelsRequestAdapter:
    """Wrap a fabricated scope in a ChannelsRequestAdapter with a stub wrapped request."""
    return ChannelsRequestAdapter(object(), scope)


# ---------------------------------------------------------------------------
# classify_transport: the real-class check runs first, the scope "type" key second
# ---------------------------------------------------------------------------


def test_classify_django_httprequest_takes_the_native_path() -> None:
    request = RequestFactory().post("/graphql/")
    assert classify_transport(request) is Transport.DJANGO_HTTP


def test_classify_channels_http_scope() -> None:
    assert classify_transport(_adapter({"type": "http"})) is Transport.CHANNELS_HTTP


def test_classify_channels_websocket_scope() -> None:
    assert classify_transport(_adapter({"type": "websocket"})) is Transport.CHANNELS_WEBSOCKET


@pytest.mark.parametrize(
    "scope",
    [{}, {"type": "lifespan"}, {"type": "sse"}],
    ids=["none", "lifespan", "sse"],
)
def test_classify_rejects_missing_or_unknown_scope_type(scope: dict[str, str]) -> None:
    with pytest.raises(ConfigurationError, match="unsupported `type`"):
        classify_transport(_adapter(scope))


def test_classify_rejects_an_unknown_transport_object() -> None:
    with pytest.raises(ConfigurationError) as excinfo:
        classify_transport(object())
    assert str(excinfo.value) == (
        "The auth session boundary could not classify the request transport (got "
        "object); expected a Django HttpRequest or a Strawberry Channels request adapter."
    )


@pytest.mark.parametrize(
    ("build", "kind"),
    [
        (lambda: mock.Mock(spec=HttpRequest), "Mock"),
        (lambda: SimpleLazyObject(lambda: RequestFactory().post("/graphql/")), "SimpleLazyObject"),
    ],
    ids=["mock-spec", "lazy-proxy"],
)
def test_a_stand_in_that_forwards_class_is_not_a_request_to_either_check(
    build: Callable[[], object],
    kind: str,
) -> None:
    """A stand-in that forwards ``__class__`` is refused by both checks by its real class.

    A ``Mock(spec=HttpRequest)`` wraps no request; a ``SimpleLazyObject`` around one
    is still not an ``HttpRequest``, so the resolver and the classifier agree on it.
    """
    stand_in = build()
    with pytest.raises(ConfigurationError) as excinfo:
        classify_transport(stand_in)
    assert str(excinfo.value) == (
        "The auth session boundary could not classify the request transport (got "
        f"{kind}); expected a Django HttpRequest or a Strawberry Channels request adapter."
    )
    info = SimpleNamespace(context={"request": stand_in})
    with pytest.raises(ConfigurationError, match="login could not resolve a Django HttpRequest"):
        request_from_info(info, family_label="login")


def test_classify_rejection_message_names_the_scope_type() -> None:
    with pytest.raises(ConfigurationError) as excinfo:
        classify_transport(_adapter({"type": "lifespan"}))
    assert str(excinfo.value) == (
        "The auth session boundary received a Channels request scope with an "
        'unsupported `type` (\'lifespan\'); expected `"http"` or `"websocket"`. Serve '
        "GraphQL over HTTP through DjangoGraphQLView in your URLconf, and over WebSocket "
        "through DjangoGraphQLProtocolRouter, so the scope carries a recognized protocol type."
    )


# ---------------------------------------------------------------------------
# classify_transport -- channels-absent raises the install hint (soft-dep)
# ---------------------------------------------------------------------------


def test_classify_channels_scope_without_channels_raises_the_install_hint() -> None:
    """A Channels-shaped context without the soft dependency is a loud install hint."""
    with simulated_absence(
        "channels",
        "django_strawberry_framework.auth.sessions",
        parent=auth_pkg,
        attr="sessions",
    ):
        # The import itself succeeds without channels; the guard runs per call.
        from django_strawberry_framework.auth import sessions as reloaded  # noqa: PLC0415 - re-import under the patched absence

        with pytest.raises(ImportError, match=r"channels>=4\.3\.2") as exc_info:
            reloaded.classify_transport(_adapter({"type": "http"}))
        assert isinstance(exc_info.value.__cause__, ImportError)


def test_auth_submodule_import_stays_channels_free() -> None:
    """Importing ``django_strawberry_framework.auth`` + ``.auth.sessions`` never imports channels.

    Subprocess-based so the assertion is deterministic regardless of what modules
    the running worker already imported (the router suite imports channels at
    module import time in this same process).
    """
    run_in_fresh_process(
        "import django_strawberry_framework.auth; "
        "import django_strawberry_framework.auth.sessions; "
        "assert 'channels' not in sys.modules, sorted(sys.modules)",
    )


# ---------------------------------------------------------------------------
# require_session -- actionable missing-middleware error keeps "session"
# ---------------------------------------------------------------------------


def test_require_session_returns_the_present_django_session() -> None:
    request = RequestFactory().post("/graphql/")
    SessionMiddleware(lambda _r: HttpResponse()).process_request(request)
    assert require_session(request, Transport.DJANGO_HTTP) is request.session


def test_require_session_missing_session_names_the_transport() -> None:
    with pytest.raises(
        ConfigurationError,
        match="has no session for the channels_websocket transport",
    ):
        require_session(_adapter({"type": "websocket"}), Transport.CHANNELS_WEBSOCKET)


def test_require_session_returns_the_present_channels_session() -> None:
    session = object()
    adapter = _adapter({"type": "http", "session": session})
    assert require_session(adapter, Transport.CHANNELS_HTTP) is session


# ---------------------------------------------------------------------------
# scope_session_lock -- lazy per-scope asyncio.Lock, one accessor
# ---------------------------------------------------------------------------


async def test_scope_lock_is_lazily_created_and_reused_per_scope() -> None:
    scope: dict[str, object] = {"type": "websocket"}
    first = scope_session_lock(scope)
    async with first:
        assert first.locked()
    # The raw literal, not ``_SCOPE_LOCK_KEY``: this one site pins the string stored on
    # the consumer's scope, so a change to the key's value fails here.
    stored = scope["__django_strawberry_framework_auth_session_lock__"]
    assert stored is first
    assert scope_session_lock(scope) is stored  # same scope -> same lock object


# ---------------------------------------------------------------------------
# Session-engine capability answers
# ---------------------------------------------------------------------------


def test_signed_cookie_detection_follows_a_subclassed_engine(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A deployment subclassing the signed-cookie engine shares its no-record limit.

    ``logout_supported`` resolves the engine's ``SessionStore`` and tests
    it with ``issubclass``, so a custom engine whose store subclasses the signed-
    cookie store is recognized (and its WebSocket logout is therefore unsupported).
    """
    module_name = "tests.auth._stub_signed_cookie_engine"

    class SessionStore(SignedCookieSessionStore):
        pass

    module = stub_module(module_name, SessionStore=SessionStore)
    monkeypatch.setitem(sys.modules, module_name, module)
    with override_settings(SESSION_ENGINE=module_name):
        assert logout_supported(Transport.CHANNELS_WEBSOCKET) is False


def test_a_custom_client_side_engine_outside_the_signed_cookie_hierarchy_reads_as_server_side(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Only the signed-cookie store's subclasses count as signed-cookie sessions.

    The detection is a subclass test against Django's signed-cookie store, never a
    "not a database store" test, so a custom client-side engine whose store derives
    from ``SessionBase`` directly is treated as server-side and its WebSocket logout
    reads as supported - the behaviour the README's transport-support section
    documents and warns against relying on.
    """
    module_name = "tests.auth._stub_client_side_engine"

    class SessionStore(SessionBase):
        pass

    module = stub_module(module_name, SessionStore=SessionStore)
    monkeypatch.setitem(sys.modules, module_name, module)
    with override_settings(SESSION_ENGINE=module_name):
        assert logout_supported(Transport.CHANNELS_WEBSOCKET) is True


def test_login_supported_everywhere_except_websocket() -> None:
    assert login_supported(Transport.DJANGO_HTTP) is True
    assert login_supported(Transport.CHANNELS_HTTP) is True
    assert login_supported(Transport.CHANNELS_WEBSOCKET) is False


def test_logout_supported_except_signed_cookie_websocket() -> None:
    assert logout_supported(Transport.DJANGO_HTTP) is True
    assert logout_supported(Transport.CHANNELS_HTTP) is True
    # Server-side engine (the default): a WebSocket logout is supportable.
    assert logout_supported(Transport.CHANNELS_WEBSOCKET) is True


@override_settings(SESSION_ENGINE=_SIGNED_COOKIES_ENGINE)
def test_logout_unsupported_on_a_signed_cookie_websocket() -> None:
    assert logout_supported(Transport.CHANNELS_WEBSOCKET) is False
    # A signed-cookie engine does not change the non-WebSocket answers.
    assert logout_supported(Transport.CHANNELS_HTTP) is True


# ---------------------------------------------------------------------------
# Lock ownership: one lock a scope, and no registry in the module
# ---------------------------------------------------------------------------


async def test_locks_are_scope_owned_and_independent_across_scopes() -> None:
    """Two different scopes have independent locks: no cross-scope serialization.

    Holding scope 1's lock does not block acquiring scope 2's lock -- they are
    distinct objects, each owned by its own scope dict, so unrelated Channels
    connections never serialize against each other.
    """
    scope1: dict[str, object] = {"type": "websocket"}
    scope2: dict[str, object] = {"type": "websocket"}

    # Acquiring scope 2's lock while scope 1's is held proves independence.
    lock1, lock2 = scope_session_lock(scope1), scope_session_lock(scope2)
    async with lock1, lock2:
        assert lock1 is not lock2
        assert lock1.locked()
        assert lock2.locked()
    assert scope1[_SCOPE_LOCK_KEY] is lock1
    assert scope2[_SCOPE_LOCK_KEY] is lock2


def test_no_process_global_lock_registry_in_the_sessions_module() -> None:
    """The module keeps no lock, no ``ContextVar`` and no mapping: a scope holds its own lock.

    ``test_scope_lock_is_lazily_created_and_reused_per_scope`` finds it there.
    """
    forbidden = (
        dict,
        contextvars.ContextVar,
        weakref.WeakKeyDictionary,
        weakref.WeakValueDictionary,
        asyncio.Lock,
    )
    offenders = [
        name
        for name, value in instance_state(sessions_mod).items()
        if not name.startswith("__") and isinstance(value, forbidden)
    ]
    assert offenders == [], f"unexpected process-global lock storage: {offenders}"

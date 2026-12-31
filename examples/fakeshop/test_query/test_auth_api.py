"""Live ``/graphql/`` auth API acceptance tests.

The primary harness for the spec-040 session-auth surface: every
consumer-reachable ``login`` / ``logout`` / ``register`` / ``me`` behavior is
earned here over a real HTTP request against the aggregated fakeshop schema
(the ``test_query`` live-first mandate). The suite covers ONLY the canonical
AllowAny default surface - the one-declaration-per-process rule (spec-040
Decision 6) makes a second, permission-gated variant of the same fixed-payload
field unreachable in the single aggregated ``config.schema``, so ALL
permission-gate coverage lives in ``tests/auth/`` on isolated throwaway schemas
(the documented placement exception for genuinely-unreachable-live behavior).
Async colour of login/register uses a ``/graphql-async/`` mount in this module.
A ``/graphql-async-request-context/`` mount and its sync twin
``/graphql-request-context/`` have a ``get_context`` that returns the request itself
(or ``{"request": request}``). A ``/graphql-async-actor/`` mount and
its sync twin ``/graphql-actor/`` await ``request.auser()`` before the operation and
report, as response headers, the actor ``request.user`` and ``request.auser()`` answer
once it is over; ``OwnAsyncAccessorMiddleware`` gives the request a project's own
``auser``. ``SESSION_ENGINE`` naming this module serves its
``SessionStore``, whose ``delete`` raises.
A test-local ``/graphql-test/`` holder arms optimizer ``strictness="raise"``
around a groups-exposing user type so an unplanned relation under ``me`` /
``login { node }`` is the ``OptimizerError`` on the wire; shipped ``UserType``
has no relation field. Another such holder declares a model mutation over ``register``'s own
columns beside it. A ``MIDDLEWARE`` override naming ``PlantedActorMiddleware``
plants a consumer's own actor object on the request, so ``logout { ok }`` and ``me``
show which actors count as anonymous and that a raising ``is_authenticated`` reaches
the error policy before any session teardown.

Per AGENTS.md, every test's first line seeds via ``create_users(N)`` - including
the register / anonymous-``me`` cases, which still seed first and then exercise
the fresh-account path; no test hand-rolls a ``User``.
"""

import json
import logging
from collections.abc import Callable, Generator, Mapping
from contextlib import AbstractContextManager, contextmanager, nullcontext
from functools import partial, wraps
from typing import TYPE_CHECKING, NoReturn

import pytest
import strawberry
from apps.accounts import schema as accounts_schema
from apps.products.services import TEST_USER_PASSWORD, create_users
from asgiref.sync import async_to_sync, sync_to_async
from config import schema as config_schema
from django.contrib.auth import BACKEND_SESSION_KEY, SESSION_KEY
from django.contrib.auth import signals as auth_signals
from django.contrib.auth.models import Group, User
from django.contrib.sessions.backends.db import SessionStore as DBSessionStore
from django.contrib.sessions.models import Session
from django.core.exceptions import PermissionDenied, ValidationError
from django.db.models import QuerySet
from django.dispatch import Signal
from django.http import HttpRequest, HttpResponse
from django.http.response import HttpResponseBase
from django.test import AsyncClient, Client, override_settings
from django.urls import clear_url_caches, path
from django.utils.functional import SimpleLazyObject
from graphql_client import (
    JSONObject,
    async_schema_view,
    graphql_payload,
    json_at,
    json_list,
    json_object,
    json_str,
    middleware,
    middleware_without_debug_toolbar,
    read_attr,
    response_json,
)
from graphql_client import assert_graphql_success as _graphql_data
from graphql_client import post_graphql as _post_graphql
from strategy_schemas import make_django_type
from strawberry import relay
from typing_extensions import TypedDict, Unpack, override

from django_strawberry_framework import (
    DjangoMutation,
    DjangoMutationField,
    DjangoSchema,
    DjangoType,
    finalize_django_types,
    strawberry_config,
)
from django_strawberry_framework.auth import current_user, login_mutation, register_mutation
from django_strawberry_framework.optimizer import DjangoOptimizerExtension
from django_strawberry_framework.registry import registry
from django_strawberry_framework.testing import AsyncTestClient
from django_strawberry_framework.views import AsyncDjangoGraphQLView, DjangoGraphQLView
from tests._idioms import UpperCaseNames

if TYPE_CHECKING:
    from django.test.client import _MonkeyPatchedWSGIResponse


# A password that passes all four fakeshop ``AUTH_PASSWORD_VALIDATORS`` and is
# unrelated to any seeded username (the similarity validator must not bite).
_STRONG_PASSWORD = "correct-horse-9battery"

_LOGIN = (
    "mutation($u: String!, $p: String!){ login(username: $u, password: $p){ "
    "node{ username email } errors{ field messages codes } } }"
)
_LOGOUT = "mutation{ logout{ ok errors{ field messages } } }"
_REGISTER = (
    "mutation($d: RegisterInput!){ register(data: $d){ "
    "node{ username email } errors{ field messages codes } } }"
)
_ME = "{ me{ username } }"

#: The shipped stack with every session-dependent middleware removed, plus the
#: ``DEBUG`` pass-through gate the ``test_products_api.py::_ERROR_POLICY_PASS_THROUGH``
#: idiom describes: the shipped error policy would otherwise replace the refusal
#: message under test with its stable production one, and ``settings.DEBUG`` is the
#: only instrument this tier can reach. ``debug_toolbar`` leaves with it because
#: fakeshop wires the toolbar behind ``DEBUG`` and the panel would reference ``djdt``
#: routes the URLconf never computed. ``AuthenticationMiddleware`` and
#: ``MessageMiddleware`` leave too: each asserts ``request.session`` exists, so a
#: stack missing only ``SessionMiddleware`` fails inside Django's own middleware
#: before the GraphQL view can build a request at all.
_SESSIONLESS_PASS_THROUGH = {
    "DEBUG": True,
    "MIDDLEWARE": [
        entry
        for entry in middleware()
        if not any(
            dropped in entry
            for dropped in (
                "debug_toolbar",
                "sessions.middleware",
                "auth.middleware",
                "messages.middleware",
            )
        )
    ],
}

#: DEBUG pass-through so a resolver exception's message reaches the wire; toolbar
#: middleware is dropped because fakeshop wires it behind ``DEBUG``.
_ERROR_POLICY_PASS_THROUGH = {"DEBUG": True, "MIDDLEWARE": middleware_without_debug_toolbar()}

#: Session stack intact, ``AuthenticationMiddleware`` removed: ``request.user`` is
#: absent rather than ``AnonymousUser``.
_NO_AUTHENTICATION_MIDDLEWARE = {
    "MIDDLEWARE": [entry for entry in middleware() if "AuthenticationMiddleware" not in entry],
}

_MODEL_BACKEND = "django.contrib.auth.backends.ModelBackend"


class _CsrfHeader(TypedDict, total=False):
    """The one WSGI header the CSRF test passes through ``Client.post``'s ``**extra``."""

    HTTP_X_CSRFTOKEN: str


def _login(client: Client, username: str, password: str) -> JSONObject:
    return json_object(
        _graphql_data(_LOGIN, client=client, variables={"u": username, "p": password}),
        "login",
    )


@pytest.mark.django_db
def test_login_happy_path_sets_session_and_me_sees_the_user() -> None:
    """A seeded user logs in: payload node + session cookie + a follow-up ``me``."""
    create_users(1)
    client = Client()
    payload = _login(client, "staff_1", TEST_USER_PASSWORD)
    assert payload["errors"] == []
    assert json_at(payload, "node", "username") == "staff_1"
    # The session was established on THIS client (the cookie round trip).
    assert "sessionid" in client.cookies
    assert _graphql_data(_ME, client=client)["me"] == {"username": "staff_1"}


@pytest.mark.django_db
def test_me_resolves_the_relay_id_of_the_lazy_session_user() -> None:
    """``me { id }`` encodes the session user's GlobalID through ``request.user``'s lazy proxy.

    ``request.user`` is a ``SimpleLazyObject``; the default ``resolve_id`` reads
    the row it stands for, so the id decodes back to the logged-in user's pk.
    """
    create_users(1)
    client = Client()
    assert _login(client, "staff_1", TEST_USER_PASSWORD)["errors"] == []
    me = json_object(_graphql_data("{ me { id username } }", client=client), "me")
    user = User.objects.get(username="staff_1")
    assert me["username"] == "staff_1"
    assert relay.GlobalID.from_id(json_str(me, "id")).node_id == str(read_attr(user, "pk"))


@pytest.mark.django_db
def test_login_anonymous_to_auth_cycles_key_preserves_anon_data_and_pins_backend() -> None:
    """Rotation branch 1 (Django HTTP): anonymous->auth cycles the key, keeps anon data.

    ``BACKEND_SESSION_KEY`` holds the exact authenticating backend
    (``ModelBackend`` under the fakeshop default stack).
    """
    create_users(1)
    client = Client()
    session = client.session
    session["cart"] = ["item-1"]
    session.save()
    anon_key = session.session_key
    payload = _login(client, "staff_1", TEST_USER_PASSWORD)
    assert payload["errors"] == []
    rotated = client.session
    assert rotated.session_key != anon_key  # cycle_key rotated the fixation defense
    assert rotated["cart"] == ["item-1"]  # non-auth anonymous data preserved
    assert rotated[BACKEND_SESSION_KEY] == "django.contrib.auth.backends.ModelBackend"


@pytest.mark.django_db
def test_login_as_different_user_flushes_old_session_and_data() -> None:
    """Rotation branch 2 (Django HTTP): a different user flushes old data + new key."""
    create_users(1)
    client = Client()
    _login(client, "staff_1", TEST_USER_PASSWORD)
    session = client.session
    session["scratch"] = "staff-1-data"
    session.save()
    key_a = client.session.session_key
    _login(client, "regular_1", TEST_USER_PASSWORD)  # a different authenticated user
    rotated = client.session
    assert rotated.session_key != key_a
    assert "scratch" not in rotated  # old user's data flushed


@pytest.mark.django_db
def test_relogin_same_user_matching_hash_retains_the_session_key() -> None:
    """Rotation branch 3 (Django HTTP): same user + matching auth hash keeps the key."""
    create_users(1)
    client = Client()
    _login(client, "staff_1", TEST_USER_PASSWORD)
    key1 = client.session.session_key
    _login(client, "staff_1", TEST_USER_PASSWORD)  # same user, unchanged auth hash
    assert client.session.session_key == key1


@pytest.mark.django_db
def test_relogin_same_user_mismatched_hash_flushes_and_replaces() -> None:
    """Rotation branch 4 (Django HTTP): same user + mismatched auth hash flush+replace."""
    create_users(1)
    client = Client()
    _login(client, "staff_1", TEST_USER_PASSWORD)
    key1 = client.session.session_key
    user = User.objects.get(username="staff_1")
    user.set_password(_STRONG_PASSWORD)  # changes get_session_auth_hash()
    user.save()
    _login(client, "staff_1", _STRONG_PASSWORD)  # same user, new hash
    assert client.session.session_key != key1


@pytest.mark.django_db
def test_wrong_password_and_unknown_username_return_identical_envelope() -> None:
    """The enumeration guard: both failures are the byte-identical non-field envelope."""
    create_users(1)
    wrong_password = _login(Client(), "staff_1", "not-the-password")
    unknown_user = _login(Client(), "no_such_user_anywhere", "not-the-password")
    assert wrong_password == unknown_user
    assert wrong_password["node"] is None
    assert wrong_password["errors"] == [
        {
            "field": "__all__",
            "messages": ["Incorrect username/password"],
            # The pinned failed-login shape carries NO error code (the spec's
            # user-facing contract is field + message only).
            "codes": [],
        },
    ]


@pytest.mark.django_db
def test_inactive_user_gets_the_same_envelope() -> None:
    """``ModelBackend`` returns ``None`` for ``is_active=False`` - same envelope."""
    create_users(1)
    user = User.objects.get(username="regular_1")
    user.is_active = False
    user.save()
    payload = _login(Client(), "regular_1", TEST_USER_PASSWORD)
    assert payload["node"] is None
    assert [json_at(error, "field") for error in json_list(payload, "errors")] == ["__all__"]
    assert json_at(payload, "errors", 0, "messages") == ["Incorrect username/password"]
    # Byte-identical to the wrong-password class: the enumeration guard collapses
    # "no such account state" and "wrong credentials" into one answer.
    assert payload == _login(Client(), "staff_1", "not-the-password")


class PermissionDeniedBackend:
    """An authentication backend that refuses every attempt with ``PermissionDenied``.

    Django's ``authenticate`` treats ``PermissionDenied`` as "stop iterating the
    backends" and returns ``None``, so this is the fourth distinguishable failure
    class - a backend that actively refuses, rather than one that merely finds no
    match. It is a module-level class so ``AUTHENTICATION_BACKENDS`` can name it by
    import path, as ``AUTH_PASSWORD_VALIDATORS`` names ``DictFormPasswordValidator``.
    """

    def authenticate(self, _request: HttpRequest | None, **_kwargs: object) -> User | None:
        raise PermissionDenied

    def get_user(self, _user_id: int) -> User | None:
        return None


class AllowInactiveBackend:
    """A backend that authenticates by password even when ``is_active`` is false.

    Django's ``ModelBackend`` refuses inactive users; this one does not. Named as a
    settings string so ``AUTHENTICATION_BACKENDS`` can point at it
    (``test_query/`` is on ``pythonpath``).
    """

    def authenticate(
        self,
        _request: HttpRequest | None,
        username: str | None = None,
        password: str | None = None,
        **_kwargs: object,
    ) -> User | None:
        user = User.objects.filter(username=username).first()
        if user is not None and user.check_password(password):
            return user
        return None

    def get_user(self, user_id: int) -> User | None:
        return User.objects.filter(pk=user_id).first()


class CrashingBackend:
    """A backend whose ``authenticate`` raises a non-``PermissionDenied`` error."""

    def authenticate(self, _request: HttpRequest | None, **_kwargs: object) -> User | None:
        raise RuntimeError("backend boom")

    def get_user(self, _user_id: int) -> User | None:
        return None


class RecordingBackend:
    """Records every ``(username, password)`` pair; authenticates no one."""

    seen: list[tuple[str | None, str | None]] = []

    def authenticate(
        self,
        _request: HttpRequest | None,
        username: str | None = None,
        password: str | None = None,
        **_kwargs: object,
    ) -> User | None:
        type(self).seen.append((username, password))
        return None

    def get_user(self, _user_id: int) -> User | None:
        return None


@pytest.mark.django_db
def test_backend_raising_permission_denied_returns_the_same_envelope() -> None:
    """A backend refusing with ``PermissionDenied`` yields the same undifferentiated envelope.

    The credentials are VALID for the ``ModelBackend`` listed second, so the only
    reason this login fails is the first backend's refusal stopping Django's backend
    iteration. The caller cannot tell that apart from a wrong password: the wrong-password
    envelope is captured under the SHIPPED backends first, so the comparison spans two
    genuinely different failure causes rather than one cause run twice. No session is
    established either.
    """
    create_users(1)
    wrong_password = _login(Client(), "staff_1", "not-the-password")

    with override_settings(
        AUTHENTICATION_BACKENDS=[
            "test_auth_api.PermissionDeniedBackend",
            "django.contrib.auth.backends.ModelBackend",
        ],
    ):
        client = Client()
        refused = _login(client, "staff_1", TEST_USER_PASSWORD)

    assert refused["node"] is None
    assert refused == wrong_password
    assert "sessionid" not in client.cookies


@pytest.mark.django_db
def test_backend_order_first_success_wins_model_backend_first() -> None:
    """The first compatible backend wins; ``BACKEND_SESSION_KEY`` is that exact backend."""
    create_users(1)

    with override_settings(
        AUTHENTICATION_BACKENDS=[_MODEL_BACKEND, "test_auth_api.AllowInactiveBackend"],
    ):
        client = Client()
        payload = _login(client, "staff_1", TEST_USER_PASSWORD)

    assert payload["errors"] == []
    assert json_at(payload, "node", "username") == "staff_1"
    assert client.session[BACKEND_SESSION_KEY] == _MODEL_BACKEND


@pytest.mark.django_db
def test_backend_order_first_success_wins_custom_backend_first() -> None:
    """Reversing the backend list persists the custom backend path on the session."""
    create_users(1)

    with override_settings(
        AUTHENTICATION_BACKENDS=["test_auth_api.AllowInactiveBackend", _MODEL_BACKEND],
    ):
        client = Client()
        payload = _login(client, "staff_1", TEST_USER_PASSWORD)

    assert payload["errors"] == []
    assert client.session[BACKEND_SESSION_KEY] == "test_auth_api.AllowInactiveBackend"


@pytest.mark.django_db
def test_custom_backend_authenticating_inactive_user_is_honored() -> None:
    """A custom backend may authenticate an inactive user; the framework adds no ``is_active`` rule.

    The shipped ``ModelBackend`` refusal of inactive users is
    ``test_inactive_user_gets_the_same_envelope``; this is the other verdict.
    """
    create_users(1)
    user = User.objects.get(username="staff_1")
    user.is_active = False
    user.save()

    with override_settings(AUTHENTICATION_BACKENDS=["test_auth_api.AllowInactiveBackend"]):
        client = Client()
        payload = _login(client, "staff_1", TEST_USER_PASSWORD)
        assert payload["errors"] == []
        assert json_at(payload, "node", "username") == "staff_1"
        assert _graphql_data(_ME, client=client)["me"] == {"username": "staff_1"}


@pytest.mark.django_db
@override_settings(**_ERROR_POLICY_PASS_THROUGH)
def test_login_backend_crash_propagates_and_leaves_session_untouched() -> None:
    """A backend raising a non-``PermissionDenied`` error is an execution error, not a login."""
    create_users(1)

    with override_settings(AUTHENTICATION_BACKENDS=["test_auth_api.CrashingBackend"]):
        client = Client()
        payload = graphql_payload(
            _LOGIN,
            client=client,
            variables={"u": "staff_1", "p": TEST_USER_PASSWORD},
        )

    assert payload.get("data") is None, payload
    assert "backend boom" in json_str(payload, "errors", 0, "message"), payload
    assert "sessionid" not in client.cookies
    assert Session.objects.count() == 0
    assert SESSION_KEY not in client.session
    assert _graphql_data(_ME, client=client)["me"] is None


@pytest.mark.django_db
@pytest.mark.parametrize(
    "weird",
    [
        "",
        "  spaced  ",
        "x" * 500,
        "naive-Unicode-\u00fc\u00e9",
    ],
    ids=[
        "empty",
        "spaced",
        "long",
        "unicode",
    ],
)
def test_storable_weird_credentials_reach_the_backend_unchanged(weird: str) -> None:
    """Storable weird strings are passed to ``authenticate`` verbatim (no trim/normalize/truncate)."""
    create_users(1)
    RecordingBackend.seen = []

    with override_settings(AUTHENTICATION_BACKENDS=["test_auth_api.RecordingBackend"]):
        _login(Client(), weird, weird)

    assert RecordingBackend.seen == [(weird, weird)]


@pytest.mark.django_db
def test_login_password_never_appears_in_logs_or_error_text(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """A wrong-password login never leaks the submitted password into logs or error text."""
    create_users(1)
    secret = "sup3r-secret-verboten-42"
    with caplog.at_level(logging.DEBUG):
        payload = _login(Client(), "staff_1", secret)
    assert payload["node"] is None
    assert secret not in caplog.text
    assert secret not in json.dumps(payload)


@pytest.mark.django_db
def test_logout_round_trip_and_anonymous_logout() -> None:
    """Logout ends authenticated and anonymous sessions; ``ok`` reports actor state."""
    create_users(1)
    client = Client()
    _login(client, "staff_1", TEST_USER_PASSWORD)
    assert _graphql_data(_ME, client=client)["me"] is not None
    authed_key = client.session.session_key
    assert Session.objects.filter(session_key=authed_key).exists()
    payload = _graphql_data(_LOGOUT, client=client)["logout"]
    assert payload == {"ok": True, "errors": []}
    # The session is durably gone: the DB row is deleted and the same client's
    # follow-up ``me`` is null.
    assert not Session.objects.filter(session_key=authed_key).exists()
    assert _graphql_data(_ME, client=client)["me"] is None
    # Anonymous requests can still carry session data. Teardown must flush it even
    # though ``ok`` reports that no authenticated actor existed.
    anonymous_client = Client()
    anonymous_session = anonymous_client.session
    anonymous_session["logout_residue"] = "must be flushed"
    anonymous_session.save()
    anonymous = _graphql_data(_LOGOUT, client=anonymous_client)["logout"]
    assert anonymous == {"ok": False, "errors": []}
    assert "logout_residue" not in anonymous_client.session


class _FlagActor:
    """An actor whose ``is_authenticated`` is a plain, non-bool value."""

    def __init__(self, flag: int) -> None:
        self.is_authenticated: int = flag


class _RaisingActor:
    """An actor whose ``is_authenticated`` read raises ``error``."""

    def __init__(self, error: type[Exception]) -> None:
        self._error: type[Exception] = error

    @property
    def is_authenticated(self) -> bool:
        raise self._error("is_authenticated failed")


#: Actors that count as anonymous, by the name a session plants them under.
_ANONYMOUS_ACTORS: dict[str, object] = {
    "none": None,
    "lazy-none": SimpleLazyObject(lambda: None),
    "no-flag": object(),
    "falsy-flag": _FlagActor(0),
    "attribute-error": _RaisingActor(AttributeError),
}
_PLANTED_ACTORS: dict[str, object] = {
    **_ANONYMOUS_ACTORS,
    "truthy-flag": _FlagActor(1),
    "value-error": _RaisingActor(ValueError),
}
_PLANTED_ACTOR_KEY = "planted_actor"
_PLANTED_ACTOR_MIDDLEWARE = {
    "MIDDLEWARE": [*middleware(), "test_auth_api.PlantedActorMiddleware"],
}


class PlantedActorMiddleware:
    """Replaces ``request.user`` with the actor the session's ``planted_actor`` key names.

    A consumer's authentication middleware may install any object as the actor. Named
    as a settings string (``test_query/`` is on ``pythonpath``), after Django's own.
    """

    def __init__(self, get_response: Callable[[HttpRequest], HttpResponseBase]) -> None:
        """Keep the next handler in the chain."""
        self.get_response = get_response

    def __call__(self, request: HttpRequest) -> HttpResponseBase:
        vars(request)["user"] = _PLANTED_ACTORS[request.session[_PLANTED_ACTOR_KEY]]
        return self.get_response(request)


def _planted_actor_client(actor: str) -> Client:
    """A client whose stored session names the planted ``actor``."""
    client = Client()
    session = client.session
    session[_PLANTED_ACTOR_KEY] = actor
    session.save()
    return client


@pytest.mark.django_db
def test_logout_ok_is_true_for_a_planted_actor_with_a_truthy_flag() -> None:
    """``ok`` reads ``is_authenticated`` by truthiness: ``1`` is an authenticated actor."""
    create_users(1)
    with override_settings(**_PLANTED_ACTOR_MIDDLEWARE):
        payload = _graphql_data(_LOGOUT, client=_planted_actor_client("truthy-flag"))
    assert payload == {"logout": {"ok": True, "errors": []}}


@pytest.mark.django_db
@pytest.mark.parametrize("actor", list(_ANONYMOUS_ACTORS))
def test_logout_ok_is_false_for_a_planted_actor_read_as_anonymous(actor: str) -> None:
    """No actor, no ``is_authenticated`` (an ``AttributeError`` included) and a falsy one: not ``ok``."""
    create_users(1)
    with override_settings(**_PLANTED_ACTOR_MIDDLEWARE):
        payload = _graphql_data(_LOGOUT, client=_planted_actor_client(actor))
    assert payload == {"logout": {"ok": False, "errors": []}}


@pytest.mark.django_db
@pytest.mark.parametrize("actor", list(_ANONYMOUS_ACTORS))
def test_me_is_null_for_a_planted_actor_read_as_anonymous(actor: str) -> None:
    """``me`` shares ``logout``'s anonymity read: each anonymous actor is ``null``, not an error."""
    create_users(1)
    with override_settings(**_PLANTED_ACTOR_MIDDLEWARE):
        payload = _graphql_data(_ME, client=_planted_actor_client(actor))
    assert payload == {"me": None}


@pytest.mark.django_db
def test_logout_propagates_a_raising_is_authenticated_before_any_teardown() -> None:
    """A ``ValueError`` from ``is_authenticated`` is not anonymity: the error policy masks it.

    ``ok`` is read before any session mutation, so the stored session, the key naming
    the actor included, survives the failed logout.
    """
    create_users(1)
    with override_settings(**_PLANTED_ACTOR_MIDDLEWARE):
        client = _planted_actor_client("value-error")
        payload = graphql_payload(_LOGOUT, client=client)
    assert payload["data"] is None, payload
    assert [
        (json_at(error, "message"), json_at(error, "path"))
        for error in json_list(payload, "errors")
    ] == [("An unexpected error occurred.", ["logout"])], payload
    assert client.session.get(_PLANTED_ACTOR_KEY) == "value-error"


@pytest.mark.django_db
def test_me_propagates_a_raising_is_authenticated_to_the_error_policy() -> None:
    """A ``ValueError`` from ``is_authenticated`` is a masked error on ``me``, never a bare ``null``."""
    create_users(1)
    with override_settings(**_PLANTED_ACTOR_MIDDLEWARE):
        payload = graphql_payload(_ME, client=_planted_actor_client("value-error"))
    assert payload["data"] == {"me": None}, payload
    assert [
        (json_at(error, "message"), json_at(error, "path"))
        for error in json_list(payload, "errors")
    ] == [("An unexpected error occurred.", ["me"])], payload


@pytest.mark.django_db
def test_register_login_me_logout_round_trip_and_hashed_storage() -> None:
    """The full fresh-account flow; the stored password is hashed, never the raw string."""
    create_users(1)
    client = Client()
    payload = json_object(
        _graphql_data(
            _REGISTER,
            client=client,
            variables={
                "d": {
                    "username": "fresh_reg_user",
                    "email": "fresh@example.com",
                    "password": _STRONG_PASSWORD,
                },
            },
        ),
        "register",
    )
    assert payload["errors"] == []
    assert payload["node"] == {"username": "fresh_reg_user", "email": "fresh@example.com"}

    stored = User.objects.get(username="fresh_reg_user")
    assert stored.check_password(_STRONG_PASSWORD)
    assert _STRONG_PASSWORD not in stored.password  # hashed column, no plaintext residue

    login_payload = _login(client, "fresh_reg_user", _STRONG_PASSWORD)
    assert json_at(login_payload, "node", "username") == "fresh_reg_user"
    assert _graphql_data(_ME, client=client)["me"] == {"username": "fresh_reg_user"}
    assert json_at(_graphql_data(_LOGOUT, client=client), "logout", "ok") is True
    assert _graphql_data(_ME, client=client)["me"] is None


@pytest.mark.django_db
def test_register_hashes_before_full_clean_so_a_long_password_persists() -> None:
    """Hashing precedes ``full_clean``: a >128-char password stores as a hash, not a field error.

    The ``password`` column is ``max_length=128``. Assigning the raw value before
    ``full_clean`` would fail the column; ``set_password`` first means the column
    validates against the fixed-width hash.
    """
    create_users(1)
    long_password = "x9-" + "long-strong-" * 12
    assert len(long_password) > 128
    payload = json_object(
        _graphql_data(
            _REGISTER,
            variables={"d": {"username": "long_pw_user", "password": long_password}},
        ),
        "register",
    )
    assert payload["errors"] == []
    assert json_at(payload, "node", "username") == "long_pw_user"
    stored = User.objects.get(username="long_pw_user")
    assert long_password not in stored.password
    assert stored.check_password(long_password)


@pytest.mark.django_db
def test_duplicate_username_register_envelope_keys_to_username() -> None:
    """The model ``full_clean()`` unique check surfaces on the ``USERNAME_FIELD`` key."""
    create_users(1)
    payload = json_object(
        _graphql_data(
            _REGISTER,
            variables={"d": {"username": "staff_1", "password": _STRONG_PASSWORD}},
        ),
        "register",
    )
    assert payload["node"] is None
    assert [json_at(error, "field") for error in json_list(payload, "errors")] == ["username"]
    assert json_at(payload, "errors", 0, "messages") == [
        "A user with that username already exists.",
    ]
    # The failed register wrote nothing (one seeded staff_1 remains).
    assert User.objects.filter(username="staff_1").count() == 1


@pytest.mark.django_db
def test_weak_password_register_envelope_keys_to_password_not_all() -> None:
    """Every failing validator's message lands under the single ``password`` key.

    ``validate_password`` raises a LIST-style ``ValidationError`` the generic
    mapper would key to the ``"__all__"`` sentinel; the register write step keys
    it to ``password`` directly (spec-040 Decision 6) - asserted explicitly here
    against two of fakeshop's configured validators (common + entirely-numeric).
    """
    create_users(1)
    payload = json_object(
        _graphql_data(
            _REGISTER,
            variables={"d": {"username": "weak_pw_user", "password": "12345678"}},
        ),
        "register",
    )
    assert payload["node"] is None
    assert [json_at(error, "field") for error in json_list(payload, "errors")] == ["password"]
    messages = json_at(payload, "errors", 0, "messages")
    assert messages == ["This password is too common.", "This password is entirely numeric."]
    assert json_at(payload, "errors", 0, "codes") == [
        "password_too_common",
        "password_entirely_numeric",
    ]
    assert not User.objects.filter(username="weak_pw_user").exists()


# A consumer validator using Django's documented DICT error form
# (``ValidationError({'password': [...]})``, keyed per field). ``validate_password``
# re-raises through the list-form wrapper, whose constructor flattens dict-form
# entries into scalar leaves, so the register write step's ``error_list`` /
# ``leaf.code`` walk still sees only scalar leaves - pinned here so the manual
# walk's reliance on that upstream normalization is explicit.
class DictFormPasswordValidator:
    """A password validator that fails with Django's dict-form ``ValidationError``."""

    def validate(self, _password: str, _user: User | None = None) -> None:
        raise ValidationError({"password": ["Password policy violated."]})


@pytest.mark.django_db
@override_settings(
    AUTH_PASSWORD_VALIDATORS=[{"NAME": "test_auth_api.DictFormPasswordValidator"}],
)
def test_dict_form_validator_error_still_keys_to_password_not_a_crash() -> None:
    """A dict-form validator ``ValidationError`` still yields the password-keyed envelope.

    ``validate_password`` wraps every validator-raised ``ValidationError`` in a
    LIST-form ``ValidationError``, whose constructor flattens dict-form entries
    into scalar leaves - so the write step's ``error_list`` / ``leaf.code`` walk
    never sees the raw dict form. The envelope stays the single ``password``
    key with the dict leaf's message (and no code - the flattened scalar leaf
    carries none), never a raw ``AttributeError`` (a 500).
    """
    create_users(1)
    payload = json_object(
        _graphql_data(
            _REGISTER,
            variables={"d": {"username": "dict_form_user", "password": _STRONG_PASSWORD}},
        ),
        "register",
    )
    assert payload["node"] is None
    assert [json_at(error, "field") for error in json_list(payload, "errors")] == ["password"]
    assert json_at(payload, "errors", 0, "messages") == ["Password policy violated."]
    assert json_at(payload, "errors", 0, "codes") == []
    assert not User.objects.filter(username="dict_form_user").exists()


@pytest.mark.django_db
def test_register_decode_failure_returns_the_field_keyed_envelope() -> None:
    """A register DECODE failure (pre-write) rides the same field-keyed envelope.

    An unpaired-surrogate username is rejected by the shared decode walk before
    any password work or DB write - the pipeline short-circuits the
    decode ``FieldError`` exactly like the model flavor (spec-040 Decision 6:
    the shared skeleton's envelope short-circuits are reused, not re-spelled).
    """
    create_users(1)
    payload = json_object(
        _graphql_data(
            _REGISTER,
            variables={"d": {"username": "bad\ud800name", "password": _STRONG_PASSWORD}},
        ),
        "register",
    )
    assert payload["node"] is None
    assert [json_at(error, "field") for error in json_list(payload, "errors")] == ["username"]
    assert json_at(payload, "errors", 0, "messages") == [
        "Text contains invalid Unicode (unpaired surrogate code points).",
    ]


@pytest.mark.django_db
def test_password_similar_to_username_is_rejected_with_user_context() -> None:
    """``validate_password(password, user)`` gets the constructed instance (Decision 6).

    The deliberate improvement over upstream's user-less call:
    ``UserAttributeSimilarityValidator`` compares against the SUBMITTED username,
    so a password equal to it is rejected - only possible because the write step
    passes the constructed (unsaved) user as the second argument.
    """
    create_users(1)
    payload = json_object(
        _graphql_data(
            _REGISTER,
            variables={"d": {"username": "verdant-orchard", "password": "verdant-orchard"}},
        ),
        "register",
    )
    assert payload["node"] is None
    assert [json_at(error, "field") for error in json_list(payload, "errors")] == ["password"]
    assert json_at(payload, "errors", 0, "messages") == [
        "The password is too similar to the username.",
    ]


# A GraphQL ``String`` can carry a lone UTF-16 surrogate code point (a JSON
# ``\uXXXX`` escape); it is not UTF-8 encodable, so it crashes the DB
# ``USERNAME_FIELD`` lookup / the password hasher's ``.encode()`` if handed raw to
# Django's auth machinery. The auth surfaces must preflight it (the same
# storability check every other input scalar gets), never surface a top-level
# ``UnicodeEncodeError`` (a 500) in place of the normal failure envelope.
_SURROGATE = "un\ud800storable"


@pytest.mark.django_db
def test_login_surrogate_username_is_the_undifferentiated_envelope_not_a_crash() -> None:
    """A surrogate username authenticates no one: the byte-identical failed-login envelope."""
    create_users(1)
    surrogate = _login(Client(), _SURROGATE, TEST_USER_PASSWORD)
    # No top-level GraphQL error (``_login`` asserts success), node null, and the
    # SAME single ``__all__`` envelope a wrong password yields - the enumeration
    # guard holds for malformed input too.
    assert surrogate["node"] is None
    assert surrogate["errors"] == [
        {"field": "__all__", "messages": ["Incorrect username/password"], "codes": []},
    ]
    assert surrogate == _login(Client(), "staff_1", "not-the-password")


@pytest.mark.django_db
def test_login_surrogate_password_is_the_undifferentiated_envelope_not_a_crash() -> None:
    """A surrogate password (crashes the hasher if unguarded) is the same envelope."""
    create_users(1)
    surrogate = _login(Client(), "staff_1", _SURROGATE)
    assert surrogate["node"] is None
    assert surrogate["errors"] == [
        {"field": "__all__", "messages": ["Incorrect username/password"], "codes": []},
    ]


#: Credentials holding an embedded NUL, which Django's own ``AuthenticationForm`` refuses
#: (``ProhibitNullCharactersValidator``) and PostgreSQL cannot bind into the
#: ``USERNAME_FIELD`` lookup (a raw ``DataError``).
_NUL_CREDENTIALS = pytest.mark.parametrize(
    ("username", "password"),
    [
        ("staff\x00_1", TEST_USER_PASSWORD),
        ("staff_1", "pass\x00word"),
        ("with\x00nul", "with\x00nul"),
    ],
    ids=["username", "password", "both"],
)


@pytest.mark.django_db
@_NUL_CREDENTIALS
def test_login_nul_credential_is_the_undifferentiated_envelope_not_a_crash(
    username: str,
    password: str,
) -> None:
    """A NUL credential authenticates no one: the byte-identical failed-login envelope."""
    create_users(1)
    nul = _login(Client(), username, password)
    assert nul["node"] is None
    assert nul["errors"] == [
        {"field": "__all__", "messages": ["Incorrect username/password"], "codes": []},
    ]
    assert nul == _login(Client(), "staff_1", "not-the-password")


@pytest.mark.django_db
@_NUL_CREDENTIALS
def test_login_nul_credential_never_reaches_the_backend(username: str, password: str) -> None:
    """A NUL credential is refused before ``authenticate``: no backend sees it."""
    create_users(1)
    RecordingBackend.seen = []

    with override_settings(AUTHENTICATION_BACKENDS=["test_auth_api.RecordingBackend"]):
        nul = _login(Client(), username, password)

    assert RecordingBackend.seen == []
    assert nul["errors"] == [
        {"field": "__all__", "messages": ["Incorrect username/password"], "codes": []},
    ]


#: The field-keyed error ``register`` answers for a NUL in ``username`` or ``password``:
#: Django's own null-character message and code.
_NUL_FIELD_ERROR = {
    "messages": ["Null characters are not allowed."],
    "codes": ["null_characters_not_allowed"],
}


@pytest.mark.django_db
@pytest.mark.parametrize(
    ("username", "password", "error_field"),
    [
        ("nul\x00reg_user", _STRONG_PASSWORD, "username"),
        ("nul_reg_user", "correct-horse-9\x00battery-staple", "password"),
    ],
    ids=["username", "password"],
)
def test_register_nul_credential_keys_to_its_field_not_a_crash(
    username: str,
    password: str,
    error_field: str,
) -> None:
    """A NUL ``username`` or ``password`` on ``register`` is that field's error; no user.

    ``username`` is refused by the shared decode and ``password`` (which rides the
    register exclusion seam) by the write step's preflight, both with the error Django's
    own user-creation form answers, before ``validate_password`` or any write.
    """
    create_users(1)
    before = User.objects.count()
    payload = json_object(
        _graphql_data(
            _REGISTER,
            variables={"d": {"username": username, "password": password}},
        ),
        "register",
    )
    assert payload["node"] is None
    assert json_list(payload, "errors") == [{"field": error_field, **_NUL_FIELD_ERROR}]
    assert User.objects.count() == before


@pytest.mark.django_db
def test_register_surrogate_password_keys_to_password_not_a_crash() -> None:
    """A surrogate password bypasses the decode preflight and is keyed to ``password``.

    ``password`` rides the register exclusion seam, so it skips the shared decode's
    scalar unicode preflight; a strong-but-surrogate password passes
    ``validate_password`` and would crash ``set_password``'s hasher. The register
    write step must reject it as the field-keyed ``password`` envelope (matching how
    a surrogate ``username`` is already rejected), never a 500.
    """
    create_users(1)
    # Long, non-common, non-numeric, dissimilar to the username -> only the lone
    # surrogate can reject it, so the failure is the storability preflight (not a
    # password-strength validator).
    surrogate_pw = "correct-horse-9\ud800battery-staple"
    payload = json_object(
        _graphql_data(
            _REGISTER,
            variables={"d": {"username": "surrogate_reg_user", "password": surrogate_pw}},
        ),
        "register",
    )
    assert payload["node"] is None
    assert [json_at(error, "field") for error in json_list(payload, "errors")] == ["password"]
    assert json_at(payload, "errors", 0, "messages") == [
        "Text contains invalid Unicode (unpaired surrogate code points).",
    ]
    assert not User.objects.filter(username="surrogate_reg_user").exists()


@pytest.mark.django_db
@pytest.mark.parametrize(
    ("data", "field"),
    [
        pytest.param({"USERNAME": "upper_reg_user", "PASSWORD": "123"}, "PASSWORD", id="password"),
        pytest.param(
            {"USERNAME": "staff_1", "PASSWORD": _STRONG_PASSWORD},
            "USERNAME",
            id="clean",
        ),
    ],
)
def test_register_errors_key_to_the_names_a_custom_converter_published(
    data: JSONObject,
    field: str,
) -> None:
    """``register`` keys its errors to the input names the executing schema published.

    The accounts surface under a ``NameConverter`` that upper-cases every name: a password
    ``validate_password`` refuses keys to ``PASSWORD`` and a taken username, ``full_clean()``'s
    error, to ``USERNAME``, the names the client sent. Nothing is written.
    """
    create_users(1)
    schema = DjangoSchema(
        query=accounts_schema.Query,
        mutation=accounts_schema.Mutation,
        config=strawberry_config(name_converter=UpperCaseNames()),
    )
    payload = _post_auth_holder(
        schema,
        "mutation($d: RegisterInput!){ REGISTER(DATA: $d){ NODE{ USERNAME } ERRORS{ FIELD PATH } } }",
        variables={"d": data},
    )

    assert payload == {
        "data": {"REGISTER": {"NODE": None, "ERRORS": [{"FIELD": field, "PATH": [field]}]}},
    }
    assert not User.objects.filter(username="upper_reg_user").exists()


@pytest.mark.django_db
def test_non_string_login_username_fails_validation_before_the_resolver() -> None:
    """``login(username: 123)`` is refused by GraphQL validation; nobody is authenticated.

    ``username`` is a ``String!``, so an integer literal fails document validation and
    the resolver never runs - no backend is consulted and no session is established.
    The observable that separates "rejected before the resolver" from "rejected inside
    it" is the follow-up ``me`` on the SAME client: still ``null``.
    """
    create_users(1)
    client = Client()

    payload = graphql_payload(
        'mutation{ login(username: 123, password: "x"){ node{ username } errors{ field } } }',
        client=client,
    )
    assert payload.get("errors"), payload
    assert payload.get("data") is None
    assert "sessionid" not in client.cookies
    assert _graphql_data(_ME, client=client)["me"] is None


@pytest.mark.django_db
def test_sessionless_login_refuses_with_the_error_naming_both_middleware_stacks() -> None:
    """A deployment with no session stack gets the package's actionable refusal, not an ``AttributeError``.

    ``login`` probes for the session BEFORE any session mutation, so a stack missing
    ``SessionMiddleware`` answers with a message naming what each transport needs
    (Django's ``SessionMiddleware`` and ``AuthenticationMiddleware``, or
    ``AuthMiddlewareStack`` on Channels) instead of Django's raw ``'WSGIRequest' object
    has no attribute 'session'`` from deep inside ``login()``. Asserting the stack names is
    what distinguishes the shipped refusal: a bare "session" substring holds under either
    implementation.
    """
    create_users(1)

    with override_settings(**_SESSIONLESS_PASS_THROUGH):
        response = _post_graphql(
            _LOGIN,
            client=Client(),
            variables={"u": "staff_1", "p": TEST_USER_PASSWORD},
        )

    assert response.status_code == 200
    payload = response_json(response)
    assert payload.get("errors"), payload
    assert payload["data"] is None
    message = json_str(payload, "errors", 0, "message")
    assert "SessionMiddleware" in message
    assert "AuthenticationMiddleware" in message
    assert "AuthMiddlewareStack" in message
    assert "session" in message.lower()


@pytest.mark.django_db
def test_sessionless_logout_refuses_with_the_error_naming_both_middleware_stacks() -> None:
    """``logout`` runs the same probe, for its rejection side effect alone.

    The transport prologue is shared: logout discards the session object the probe
    returns but still runs it, so a sessionless logout refuses with the message a
    sessionless login gets, not with Django's ``AttributeError``.
    """
    create_users(1)

    with override_settings(**_SESSIONLESS_PASS_THROUGH):
        response = _post_graphql(_LOGOUT, client=Client())

    assert response.status_code == 200
    payload = response_json(response)
    assert payload.get("errors"), payload
    assert payload["data"] is None
    message = json_str(payload, "errors", 0, "message")
    assert "SessionMiddleware" in message
    assert "AuthenticationMiddleware" in message
    assert "AuthMiddlewareStack" in message
    assert "session" in message.lower()


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("query", [_LOGIN, _LOGOUT], ids=["login", "logout"])
@override_settings(**_SESSIONLESS_PASS_THROUGH)
async def test_async_sessionless_login_and_logout_refuse_as_the_sync_view_does(query: str) -> None:
    """The async view answers a request with no session with the sync view's refusal."""
    await sync_to_async(create_users)(1)
    payload = await _post_async_shipped(
        query,
        client=AsyncClient(),
        variables={"u": "staff_1", "p": TEST_USER_PASSWORD},
    )
    assert payload["data"] is None
    message = json_str(payload, "errors", 0, "message")
    assert "has no session for the django_http transport" in message
    assert "AuthenticationMiddleware" in message


@pytest.mark.django_db
def test_anonymous_me_is_null_not_an_error() -> None:
    """An anonymous session is an expected state: ``me`` is ``null`` (Decision 7)."""
    create_users(1)
    assert _graphql_data(_ME)["me"] is None


@pytest.mark.django_db
def test_complete_reload_preserves_the_auth_surface(
    reload_all_project_app_schemas: Callable[[], None],
) -> None:
    """A ``registry.clear()`` + full reload rebuilds ``login`` / ``logout`` / ``me``.

    Pins the ``"apps.accounts.schema"`` ``_PROJECT_APP_SCHEMA_MODULES`` row:
    without it a post-clear rebuild raises the ``LazyType`` ``KeyError`` on the
    auth payload / ``UserType`` lazy refs or silently drops the auth surface. The
    reload runs a second time INSIDE the test (on top of the autouse fixture's)
    and the surface still answers live.
    """
    create_users(1)
    reload_all_project_app_schemas()
    client = Client()
    payload = _login(client, "staff_1", TEST_USER_PASSWORD)
    assert json_at(payload, "node", "username") == "staff_1"
    assert _graphql_data(_ME, client=client)["me"] == {"username": "staff_1"}
    assert json_at(_graphql_data(_LOGOUT, client=client), "logout", "ok") is True


def _introspect_type(name: str) -> JSONObject:
    query = (
        f'{{ __type(name: "{name}") {{ '
        "fields { name args { name type { kind ofType { kind name } name } } "
        "type { kind ofType { kind name } name } } "
        "inputFields { name type { kind ofType { kind name } name } } } }"
    )
    return json_object(_graphql_data(query), "__type")


@pytest.mark.django_db
def test_generated_auth_type_shapes() -> None:
    """SDL shapes as pinned in the spec's User-facing API section.

    ``node`` is the FAKESHOP-SPECIFIC slot name (the example ``UserType``
    implements ``relay.Node``; ``payload_object_slot`` yields ``result`` for a
    non-Relay primary) - the generic contract is "the uniform object slot", so
    only this suite (whose ``UserType`` is Relay-backed) asserts ``node``.
    """
    create_users(1)
    login_payload = _introspect_type("LoginPayload")
    login_fields = {
        json_at(f, "name"): json_at(f, "type") for f in json_list(login_payload, "fields")
    }
    assert json_at(login_fields, "node", "name") == "UserType"  # nullable object slot
    assert json_at(login_fields, "errors", "kind") == "NON_NULL"

    logout_payload = _introspect_type("LogoutPayload")
    logout_fields = {
        json_at(f, "name"): json_at(f, "type") for f in json_list(logout_payload, "fields")
    }
    assert logout_fields["ok"] == {
        "kind": "NON_NULL",
        "ofType": {"kind": "SCALAR", "name": "Boolean"},
        "name": None,
    }
    assert json_at(logout_fields, "errors", "kind") == "NON_NULL"
    assert "node" not in logout_fields  # model-less payload: no object slot at all

    register_input = _introspect_type("RegisterInput")
    input_fields = {
        json_at(f, "name"): json_at(f, "type") for f in json_list(register_input, "inputFields")
    }
    # username / password non-null; email optional (``EmailField(blank=True)`` -
    # the standard ``input_field_required`` rule, spec-040 Decision 6).
    assert json_at(input_fields, "username", "kind") == "NON_NULL"
    assert json_at(input_fields, "password", "kind") == "NON_NULL"
    assert input_fields["email"] == {"kind": "SCALAR", "ofType": None, "name": "String"}

    register_payload = _introspect_type("RegisterPayload")
    register_fields = {
        json_at(f, "name"): json_at(f, "type") for f in json_list(register_payload, "fields")
    }
    assert json_at(register_fields, "node", "name") == "UserType"
    assert json_at(register_fields, "errors", "kind") == "NON_NULL"

    query_fields = {
        json_str(f, "name"): json_object(f) for f in json_list(_introspect_type("Query"), "fields")
    }
    me = query_fields["me"]
    assert json_at(me, "type", "name") == "UserType"
    assert json_at(me, "type", "kind") != "NON_NULL"

    mutation_fields = {
        json_str(f, "name"): json_object(f)
        for f in json_list(_introspect_type("Mutation"), "fields")
    }
    login_args = {
        json_at(arg, "name"): json_at(arg, "type")
        for arg in json_list(mutation_fields, "login", "args")
    }
    assert json_at(login_args, "username", "kind") == "NON_NULL"
    assert json_at(login_args, "username", "ofType", "name") == "String"
    assert json_at(login_args, "password", "kind") == "NON_NULL"
    assert json_at(login_args, "password", "ofType", "name") == "String"
    assert json_at(mutation_fields, "login", "type", "kind") == "NON_NULL"
    assert json_at(mutation_fields, "login", "type", "ofType", "name") == "LoginPayload"
    assert json_at(mutation_fields, "logout", "type", "kind") == "NON_NULL"
    assert json_at(mutation_fields, "logout", "type", "ofType", "name") == "LogoutPayload"
    register_args = {
        json_at(arg, "name"): json_at(arg, "type")
        for arg in json_list(mutation_fields, "register", "args")
    }
    assert json_at(register_args, "data", "kind") == "NON_NULL"
    assert json_at(register_args, "data", "ofType", "name") == "RegisterInput"
    assert json_at(mutation_fields, "register", "type", "kind") == "NON_NULL"
    assert json_at(mutation_fields, "register", "type", "ofType", "name") == "RegisterPayload"
    # The deterministic shape-derived name never leaks into the schema.
    assert (
        _graphql_data('{ __type(name: "UserEmailPasswordUsernameInput") { name } }')["__type"]
        is None
    )


# ---------------------------------------------------------------------------
# The session-auth surface under a REAL CSRF check
# ---------------------------------------------------------------------------


@pytest.mark.django_db
def test_login_and_logout_face_djangos_real_csrf_check() -> None:
    """``login`` / ``logout`` under ``Client(enforce_csrf_checks=True)``.

    The deployment guidance tells consumers to exercise the session-auth surface
    with the test client's CSRF bypass off; this row IS that direction, run
    against fakeshop. Both mutations are cookie-relevant POSTs, so each is
    refused without a token (``CsrfViewMiddleware``'s ``403``, no GraphQL
    envelope) and succeeds with the ``csrftoken`` cookie the IDE GET set - the
    same round trip a browser makes. Raw ``client.post`` rather than the shared
    helpers because the subject is the request envelope itself (the documented
    raw-envelope exemption).
    """
    create_users(1)
    client = Client(enforce_csrf_checks=True)
    client.get("/graphql/", HTTP_ACCEPT="text/html")  # sets the csrftoken cookie
    token = client.cookies["csrftoken"].value

    def _raw_post(
        query: str,
        variables: Mapping[str, object] | None = None,
        **extra: Unpack[_CsrfHeader],
    ) -> "_MonkeyPatchedWSGIResponse":
        # raw-envelope exemption: the WSGI-style CSRF header on a CSRF-enforcing client, whose
        # refused direction is Django's non-JSON 403 the client's decode cannot carry.
        return client.post(
            "/graphql/",
            data=json.dumps({"query": query, "variables": variables or {}}),
            content_type="application/json",
            **extra,
        )

    login_variables = {"u": "staff_1", "p": TEST_USER_PASSWORD}

    # Without a token, neither mutation reaches GraphQL execution at all.
    refused_login = _raw_post(_LOGIN, login_variables)
    assert refused_login.status_code == 403
    assert b'"data"' not in refused_login.content

    # With the token, login establishes the session on this same client.
    accepted_login = _raw_post(_LOGIN, login_variables, HTTP_X_CSRFTOKEN=token)
    assert accepted_login.status_code == 200
    assert accepted_login.json()["data"]["login"]["node"]["username"] == "staff_1"
    assert "sessionid" in client.cookies

    # Logout is a POST on the now-authenticated session: same two directions.
    # Django rotated the CSRF token on login, so the cookie is re-read.
    rotated = client.cookies["csrftoken"].value
    refused_logout = _raw_post(_LOGOUT)
    assert refused_logout.status_code == 403
    assert b'"data"' not in refused_logout.content

    accepted_logout = _raw_post(_LOGOUT, HTTP_X_CSRFTOKEN=rotated)
    assert accepted_logout.status_code == 200
    assert accepted_logout.json()["data"]["logout"]["ok"] is True


_CURRENT: dict[str, DjangoSchema | None] = {"schema": None}


_async_shipped_graphql_view = async_schema_view(lambda: config_schema.schema)


def _holder_or_shipped_schema() -> strawberry.Schema:
    """The holder schema a test set, else the shipped one."""
    return _CURRENT["schema"] or config_schema.schema


def _request_context(request: HttpRequest) -> object:
    """Return the request itself, or ``{"request": request}`` under ``X-Context-Shape: mapping``."""
    return {"request": request} if request.headers["X-Context-Shape"] == "mapping" else request


class _RequestContextView(AsyncDjangoGraphQLView[object, object]):
    """The async view with ``get_context`` handing resolvers ``_request_context``."""

    @override
    async def get_context(self, request: HttpRequest, response: HttpResponse) -> object:
        del response
        return _request_context(request)


class _SyncRequestContextView(DjangoGraphQLView[object, object]):
    """The sync twin of ``_RequestContextView``."""

    @override
    def get_context(self, request: HttpRequest, response: HttpResponse) -> object:
        del response
        return _request_context(request)


@wraps(_RequestContextView.as_view())
async def _request_context_graphql_view(request: HttpRequest) -> HttpResponseBase:
    return await _RequestContextView.as_view(schema=config_schema.schema)(request)


@wraps(_SyncRequestContextView.as_view())
def _sync_request_context_graphql_view(request: HttpRequest) -> HttpResponseBase:
    return _SyncRequestContextView.as_view(schema=config_schema.schema)(request)


@wraps(_async_shipped_graphql_view)
async def _actor_reporting_graphql_view(request: HttpRequest) -> HttpResponseBase:
    """The async view inside project code that reads the actor around it.

    ``request.auser()`` is awaited before the operation, so its per-request cache holds
    the caller, and both accessors' answers after the operation go out as headers.
    """
    await request.auser()
    response = await async_schema_view(_holder_or_shipped_schema)(request)
    response["X-User"] = request.user.get_username()
    response["X-Async-User"] = (await request.auser()).get_username()
    return response


@wraps(DjangoGraphQLView.as_view())
def _holder_graphql_view(request: HttpRequest) -> HttpResponseBase:
    schema = _CURRENT["schema"]
    assert schema is not None
    return DjangoGraphQLView.as_view(schema=schema)(request)


@wraps(DjangoGraphQLView.as_view())
def _sync_actor_reporting_graphql_view(request: HttpRequest) -> HttpResponseBase:
    """The sync twin of ``_actor_reporting_graphql_view``, over the shipped schema."""
    async_to_sync(request.auser)()
    response = DjangoGraphQLView.as_view(schema=config_schema.schema)(request)
    response["X-User"] = request.user.get_username()
    response["X-Async-User"] = async_to_sync(request.auser)().get_username()
    return response


urlpatterns = [
    path("graphql-async/", _async_shipped_graphql_view),
    path("graphql-async-request-context/", _request_context_graphql_view),
    path("graphql-request-context/", _sync_request_context_graphql_view),
    path("graphql-async-actor/", _actor_reporting_graphql_view),
    path("graphql-actor/", _sync_actor_reporting_graphql_view),
    path("graphql-test/", _holder_graphql_view),
]


async def _post_async_shipped(
    query: str,
    *,
    variables: Mapping[str, object] | None = None,
    client: AsyncClient | None = None,
    context_shape: str | None = None,
) -> JSONObject:
    """POST ``query`` against the shipped schema over ``/graphql-async/``.

    ``context_shape`` posts to the ``_RequestContextView`` mount instead, whose context
    is the request itself (``"request"``) or ``{"request": request}`` (``"mapping"``).
    """
    url = "/graphql-async/" if context_shape is None else "/graphql-async-request-context/"
    headers: dict[str, object] = (
        {} if context_shape is None else {"X-Context-Shape": context_shape}
    )
    with override_settings(ROOT_URLCONF=__name__):
        result = await AsyncTestClient(client=client).query(
            query,
            variables=variables,
            headers=headers,
            assert_no_errors=False,
            url=url,
        )
    assert result.response.status_code == 200
    return response_json(result.response)


@pytest.mark.django_db
def test_user_type_omits_last_login_by_default() -> None:
    """The shipped ``UserType`` does not expose ``lastLogin``."""
    create_users(1)
    payload = graphql_payload("{ me { lastLogin } }")
    assert payload.get("data") is None, payload
    assert any(
        "Cannot query field 'lastLogin'" in json_str(error, "message")
        for error in json_list(payload, "errors")
    )


@pytest.mark.django_db
def test_login_payload_exposes_the_post_login_last_login(
    project_schema_override: Callable[[], None],
) -> None:
    """Under the last-login flag, the payload object carries the post-login ``lastLogin``.

    A user seeded with ``last_login=None`` whose login response's nested
    ``lastLogin`` is non-null pins that the payload exposes the user OBJECT
    mutated by Django's ``user_logged_in`` receiver, not a pre-login snapshot.
    """
    create_users(1)
    User.objects.filter(username="staff_1").update(last_login=None)
    with override_settings(FAKESHOP_TEST_USER_LAST_LOGIN=True):
        project_schema_override()
        client = Client()
        payload = json_object(
            _graphql_data(
                "mutation($u: String!, $p: String!){ login(username: $u, password: $p){ "
                "node{ username lastLogin } errors{ field } } }",
                client=client,
                variables={"u": "staff_1", "p": TEST_USER_PASSWORD},
            ),
            "login",
        )
    assert payload["errors"] == []
    assert json_at(payload, "node", "username") == "staff_1"
    assert json_at(payload, "node", "lastLogin") is not None


@pytest.mark.django_db
def test_logout_without_authentication_middleware_flushes_session_and_reports_anonymous() -> None:
    """A session-only request (no ``AuthenticationMiddleware``) still receives logout teardown."""
    create_users(1)
    with override_settings(**_NO_AUTHENTICATION_MIDDLEWARE):
        client = Client()
        session = client.session
        session["logout_residue"] = "must be flushed"
        session.save()
        payload = _graphql_data(_LOGOUT, client=client)["logout"]
    assert payload == {"ok": False, "errors": []}
    assert "logout_residue" not in client.session


@pytest.mark.django_db
def test_me_without_authentication_middleware_is_null_not_a_crash() -> None:
    """An absent ``request.user`` (no ``AuthenticationMiddleware``) resolves ``me`` to ``null``."""
    create_users(1)
    with override_settings(**_NO_AUTHENTICATION_MIDDLEWARE):
        assert _graphql_data(_ME, client=Client())["me"] is None


@pytest.mark.django_db
def test_login_and_me_skip_user_type_visibility(monkeypatch: pytest.MonkeyPatch) -> None:
    """``login`` / ``me`` return the session actor even when ``UserType.get_queryset`` hides everyone."""
    create_users(1)

    def _hide_everyone(
        _cls: type[accounts_schema.UserType],
        queryset: QuerySet[User],
        _info: strawberry.Info[object, object],
        **_kwargs: object,
    ) -> QuerySet[User]:
        return queryset.none()

    monkeypatch.setattr(accounts_schema.UserType, "get_queryset", classmethod(_hide_everyone))
    client = Client()
    payload = _login(client, "staff_1", TEST_USER_PASSWORD)
    assert payload["errors"] == []
    assert json_at(payload, "node", "username") == "staff_1"
    assert _graphql_data(_ME, client=client)["me"] == {"username": "staff_1"}


def _refused(query: str, root: str, message: str) -> JSONObject:
    """The whole envelope of ``query`` refused by one error at its ``root`` field."""
    return {
        "data": None,
        "errors": [
            {
                "message": message,
                "locations": [{"line": 1, "column": query.index(root) + 1}],
                "path": [root],
            },
        ],
    }


@pytest.mark.django_db
@override_settings(**_ERROR_POLICY_PASS_THROUGH)
def test_login_signal_failure_compensates_and_leaves_the_caller_anonymous() -> None:
    """A raising ``user_logged_in`` receiver is an execution error; no session is established."""
    create_users(1)
    client = Client()

    def _boom(**_kwargs: object) -> None:
        raise RuntimeError("login-signal boom")

    auth_signals.user_logged_in.connect(_boom)
    try:
        payload = graphql_payload(
            _LOGIN,
            client=client,
            variables={"u": "staff_1", "p": TEST_USER_PASSWORD},
        )
    finally:
        auth_signals.user_logged_in.disconnect(_boom)

    assert payload == _refused(_LOGIN, "login", "login-signal boom")
    assert "sessionid" not in client.cookies
    assert not Session.objects.exists()
    assert _graphql_data(_ME, client=client)["me"] is None


@pytest.mark.django_db
@override_settings(**_ERROR_POLICY_PASS_THROUGH)
def test_logout_signal_failure_is_an_error_and_keeps_the_durable_session() -> None:
    """A raising ``user_logged_out`` receiver is not ``ok``; the durable session survives.

    The receiver fires before ``flush``, so the next request on the same cookie
    still authenticates - the failed logout never claims a teardown it did not
    finish.
    """
    create_users(1)
    client = Client()
    _login(client, "staff_1", TEST_USER_PASSWORD)
    key = client.session.session_key
    assert Session.objects.filter(session_key=key).exists()

    def _boom(**_kwargs: object) -> None:
        raise RuntimeError("logout-signal boom")

    auth_signals.user_logged_out.connect(_boom)
    try:
        payload = graphql_payload(_LOGOUT, client=client)
    finally:
        auth_signals.user_logged_out.disconnect(_boom)

    assert payload == _refused(_LOGOUT, "logout", "logout-signal boom")
    assert Session.objects.filter(session_key=key).exists()
    assert _graphql_data(_ME, client=client)["me"] == {"username": "staff_1"}


@pytest.mark.django_db(transaction=True)
async def test_async_login_and_logout_round_trip_the_session() -> None:
    """``login`` over ``/graphql-async/`` establishes the session; ``logout`` ends it."""
    await sync_to_async(create_users)(1)
    client = AsyncClient()
    login_payload = await _post_async_shipped(
        _LOGIN,
        client=client,
        variables={"u": "staff_1", "p": TEST_USER_PASSWORD},
    )
    assert "errors" not in login_payload, login_payload
    assert json_at(login_payload, "data", "login", "node", "username") == "staff_1"
    me_payload = await _post_async_shipped(_ME, client=client)
    assert "errors" not in me_payload, me_payload
    assert json_at(me_payload, "data", "me") == {"username": "staff_1"}
    logout_payload = await _post_async_shipped(_LOGOUT, client=client)
    assert "errors" not in logout_payload, logout_payload
    assert json_at(logout_payload, "data", "logout") == {"ok": True, "errors": []}
    after_logout = await _post_async_shipped(_ME, client=client)
    assert "errors" not in after_logout, after_logout
    assert json_at(after_logout, "data", "me") is None


#: The two contexts the request-context mounts hand resolvers.
_CONTEXT_SHAPES = pytest.mark.parametrize("context_shape", ["request", "mapping"])


@pytest.mark.django_db
@_CONTEXT_SHAPES
def test_sync_request_context_logs_in_and_out_on_the_django_session(context_shape: str) -> None:
    """The sync view serves login, ``me`` and logout over a context that is the request.

    A ``{"request": request}`` context answers alike: ``me`` is the user ``login`` signed in,
    and ``null`` once ``logout`` has ended the session.
    """
    create_users(1)
    client = Client(headers={"X-Context-Shape": context_shape})
    url = "/graphql-request-context/"
    with override_settings(ROOT_URLCONF=__name__):
        login = _graphql_data(
            _LOGIN,
            client=client,
            variables={"u": "staff_1", "p": TEST_USER_PASSWORD},
            url=url,
        )
        assert json_at(login, "login", "node", "username") == "staff_1"
        assert _graphql_data(_ME, client=client, url=url)["me"] == {"username": "staff_1"}
        logout = _graphql_data(_LOGOUT, client=client, url=url)
        assert logout["logout"] == {"ok": True, "errors": []}
        assert _graphql_data(_ME, client=client, url=url)["me"] is None


@pytest.mark.django_db(transaction=True)
@_CONTEXT_SHAPES
async def test_async_request_context_logs_in_and_out_on_the_django_session(
    context_shape: str,
) -> None:
    """A view whose context is the ``ASGIRequest`` itself serves the Django HTTP transport.

    Django's ASGI request carries its ASGI scope as ``request.scope``, yet its session and
    actor are the ones ``MIDDLEWARE`` attached to the request, never that scope's: login,
    ``me`` and logout behave as over the default context, needing no Channels session.
    """
    await sync_to_async(create_users)(1)
    client = AsyncClient()
    login_payload = await _post_async_shipped(
        _LOGIN,
        client=client,
        variables={"u": "staff_1", "p": TEST_USER_PASSWORD},
        context_shape=context_shape,
    )
    assert "errors" not in login_payload, login_payload
    assert json_at(login_payload, "data", "login", "node", "username") == "staff_1"
    me_payload = await _post_async_shipped(_ME, client=client, context_shape=context_shape)
    assert "errors" not in me_payload, me_payload
    assert json_at(me_payload, "data", "me") == {"username": "staff_1"}
    logout_payload = await _post_async_shipped(_LOGOUT, client=client, context_shape=context_shape)
    assert "errors" not in logout_payload, logout_payload
    assert json_at(logout_payload, "data", "logout") == {"ok": True, "errors": []}
    after_logout = await _post_async_shipped(_ME, client=client, context_shape=context_shape)
    assert "errors" not in after_logout, after_logout
    assert json_at(after_logout, "data", "me") is None


#: The variables of every document the actor-reporting mounts serve; a server ignores the
#: ones a document does not declare.
_ACTOR_VARIABLES = {
    "u": "staff_1",
    "p": TEST_USER_PASSWORD,
    "d": {"username": "actor_reg", "email": "actor@example.com", "password": _STRONG_PASSWORD},
}


async def _actors_after(query: str, client: AsyncClient) -> tuple[JSONObject, str, str]:
    """POST ``query`` to the actor-reporting mount: payload, ``user`` name, ``auser()`` name."""
    with override_settings(ROOT_URLCONF=__name__):
        result = await AsyncTestClient(client=client).query(
            query,
            variables=_ACTOR_VARIABLES,
            assert_no_errors=False,
            url="/graphql-async-actor/",
        )
    response = result.response
    return response_json(response), response["X-User"], response["X-Async-User"]


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize(
    ("query", "root", "signal"),
    [
        pytest.param(_LOGIN, "login", auth_signals.user_logged_in, id="login"),
        pytest.param(_LOGOUT, "logout", auth_signals.user_logged_out, id="logout"),
    ],
)
@override_settings(**_ERROR_POLICY_PASS_THROUGH)
async def test_async_auth_signal_failure_leaves_both_actor_accessors_anonymous(
    query: str,
    root: str,
    signal: Signal,
) -> None:
    """After a raising receiver, ``request.user`` and ``request.auser()`` are both anonymous."""
    await sync_to_async(create_users)(1)
    client = AsyncClient()
    await client.aforce_login(await User.objects.aget(username="staff_1"))

    def _boom(**_kwargs: object) -> None:
        raise RuntimeError("auth-signal boom")

    signal.connect(_boom)
    try:
        payload, user, async_user = await _actors_after(query, client)
    finally:
        signal.disconnect(_boom)

    assert payload["data"] is None, payload
    assert [
        (json_at(error, "message"), json_at(error, "path"))
        for error in json_list(payload, "errors")
    ] == [("auth-signal boom", [root])], payload
    assert (user, async_user) == ("", "")


class SessionStore(DBSessionStore):
    """The database store with its ``delete`` failing: ``SESSION_ENGINE`` names this module."""

    @override
    def delete(self, session_key: str | None = None) -> NoReturn:
        raise OSError("session delete failed")


@contextmanager
def _raising_receiver(signal: Signal) -> Generator[None]:
    """Connect a receiver of ``signal`` that raises."""

    def _boom(**_kwargs: object) -> None:
        raise RuntimeError("auth-signal boom")

    signal.connect(_boom)
    try:
        yield
    finally:
        signal.disconnect(_boom)


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize(
    (
        "query",
        "root",
        "receiver",
        "message",
    ),
    [
        pytest.param(
            _LOGIN,
            "login",
            partial(_raising_receiver, auth_signals.user_logged_in),
            "auth-signal boom",
            id="login-cleanup",
        ),
        pytest.param(_LOGOUT, "logout", nullcontext, "session delete failed", id="logout"),
    ],
)
async def test_async_session_delete_failure_leaves_both_actor_accessors_anonymous(
    query: str,
    root: str,
    receiver: Callable[[], AbstractContextManager[object]],
    message: str,
) -> None:
    """A store that cannot delete the session fails the operation, and no actor stays signed in.

    The logout answers the store's own error. The login's cleanup after a raising receiver
    deletes the session too, and that failure never replaces the receiver's.
    """
    await sync_to_async(create_users)(1)
    client = AsyncClient()
    await client.aforce_login(await User.objects.aget(username="staff_1"))

    with override_settings(**_ERROR_POLICY_PASS_THROUGH, SESSION_ENGINE=__name__), receiver():
        payload, user, async_user = await _actors_after(query, client)

    assert payload == _refused(query, root, message)
    assert (user, async_user) == ("", "")


@pytest.mark.django_db
def test_logout_session_delete_failure_is_an_error_and_leaves_the_request_anonymous() -> None:
    """A store that cannot delete the session is the logout's error, never ``ok``.

    The rest of the request reads an anonymous actor, though the stored session survives.
    """
    create_users(1)
    client = Client()
    client.force_login(User.objects.get(username="staff_1"))
    key = client.session.session_key

    with override_settings(
        **_ERROR_POLICY_PASS_THROUGH,
        SESSION_ENGINE=__name__,
        ROOT_URLCONF=__name__,
    ):
        response = _post_graphql(_LOGOUT, client=client, url="/graphql-actor/")

    assert response_json(response) == _refused(_LOGOUT, "logout", "session delete failed")
    assert (response["X-User"], response["X-Async-User"]) == ("", "")
    assert Session.objects.filter(session_key=key).exists()


_LOGIN_FIELD = "login(username: $u, password: $p){ node{ username } }"

#: Documents that move the actor or leave it: the signed-in caller, the document, and the
#: actor of the rest of the request. Django 6.1's own ``login`` / ``logout`` move both
#: accessors, so a success there passes without the package's own setting: these rows and the
#: three tests below them guard it before 6.1 alone, but for the logout receiver's row.
_ACTOR_MOVES = pytest.mark.parametrize(
    ("caller", "query", "actor"),
    [
        pytest.param(None, _LOGIN, "staff_1", id="login-from-anonymous"),
        pytest.param("regular_1", _LOGIN, "staff_1", id="login-over-another-user"),
        pytest.param("staff_1", _LOGIN, "staff_1", id="login-over-the-same-user"),
        pytest.param("regular_1", _LOGOUT, "", id="logout"),
        pytest.param(None, _LOGOUT, "", id="logout-anonymous"),
        pytest.param(
            "regular_1",
            f"mutation($u: String!, $p: String!){{ logout{{ ok }} {_LOGIN_FIELD} }}",
            "staff_1",
            id="logout-then-login",
        ),
        pytest.param(
            "regular_1",
            f"mutation($u: String!, $p: String!){{ {_LOGIN_FIELD} logout{{ ok }} }}",
            "",
            id="login-then-logout",
        ),
        pytest.param("regular_1", _REGISTER, "regular_1", id="register"),
    ],
)


def _force_login(client: Client | AsyncClient, caller: str | None) -> None:
    """Sign the seeded ``caller`` in on ``client``; ``None`` leaves it anonymous."""
    if caller is not None:
        client.force_login(User.objects.get(username=caller))


@pytest.mark.django_db
@_ACTOR_MOVES
def test_both_actor_accessors_answer_the_actor_a_mutation_leaves(
    caller: str | None,
    query: str,
    actor: str,
) -> None:
    """``request.user`` and ``request.auser()`` answer one actor after each auth mutation."""
    create_users(1)
    client = Client()
    _force_login(client, caller)
    with override_settings(ROOT_URLCONF=__name__):
        response = _post_graphql(
            query,
            client=client,
            variables=_ACTOR_VARIABLES,
            url="/graphql-actor/",
        )
    payload = response_json(response)
    assert "errors" not in payload, payload
    assert (response["X-User"], response["X-Async-User"]) == (actor, actor)


@pytest.mark.django_db(transaction=True)
@_ACTOR_MOVES
async def test_async_both_actor_accessors_answer_the_actor_a_mutation_leaves(
    caller: str | None,
    query: str,
    actor: str,
) -> None:
    """The async view's twin of the row above."""
    await sync_to_async(create_users)(1)
    client = AsyncClient()
    await sync_to_async(_force_login)(client, caller)
    payload, user, async_user = await _actors_after(query, client)
    assert "errors" not in payload, payload
    assert (user, async_user) == (actor, actor)


class OwnAsyncAccessorMiddleware:
    """Gives the request a project's own ``auser``, whose answer never changes.

    Named as a settings string (``test_query/`` is on ``pythonpath``), after Django's own.
    """

    def __init__(self, get_response: Callable[[HttpRequest], HttpResponseBase]) -> None:
        """Keep the next handler in the chain."""
        self.get_response = get_response

    def __call__(self, request: HttpRequest) -> HttpResponseBase:
        async def auser() -> User:
            return User(username="own-accessor")

        request.auser = auser
        return self.get_response(request)


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize(
    ("query", "actor"),
    [
        pytest.param(_LOGIN, "staff_1", id="login"),
        pytest.param(_LOGOUT, "", id="logout"),
        pytest.param(_REGISTER, "own-accessor", id="register"),
    ],
)
async def test_async_login_and_logout_replace_a_projects_own_async_accessor(
    query: str,
    actor: str,
) -> None:
    """A login or logout replaces whichever ``auser`` the request has, as Django 6.1 does."""
    await sync_to_async(create_users)(1)
    with override_settings(
        MIDDLEWARE=[*middleware(), "test_auth_api.OwnAsyncAccessorMiddleware"],
    ):
        payload, _user, async_user = await _actors_after(query, AsyncClient())
    assert "errors" not in payload, payload
    assert async_user == actor


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize(
    ("query", "signal", "actor"),
    [
        pytest.param(_LOGIN, auth_signals.user_logged_in, "staff_1", id="login"),
        pytest.param(_LOGOUT, auth_signals.user_logged_out, "regular_1", id="logout"),
    ],
)
async def test_an_auth_signal_receiver_reads_one_actor_from_both_accessors(
    query: str,
    signal: Signal,
    actor: str,
) -> None:
    """A login's receiver reads who logged in from either accessor, a logout's who logged out."""
    await sync_to_async(create_users)(1)
    client = AsyncClient()
    await sync_to_async(_force_login)(client, "regular_1")
    seen: list[tuple[str, str]] = []

    async def _read(*, request: HttpRequest, **_kwargs: object) -> None:
        seen.append((request.user.get_username(), (await request.auser()).get_username()))

    signal.connect(_read)
    try:
        payload, _user, _async_user = await _actors_after(query, client)
    finally:
        signal.disconnect(_read)
    assert "errors" not in payload, payload
    assert seen == [(actor, actor)]


async def _groups_of_the_async_actor(
    _cls: type[DjangoType],
    queryset: QuerySet[Group],
    info: strawberry.Info[object, object],
    **_kwargs: object,
) -> QuerySet[Group]:
    """A visibility hook showing the groups of whoever ``request.auser()`` answers."""
    request = read_attr(info.context, "request")
    assert isinstance(request, HttpRequest)
    viewer = await request.auser()
    return queryset.filter(user__username=viewer.get_username())


def _viewer_groups_schema() -> DjangoSchema:
    """Throwaway login schema whose user type lists its groups through that hook.

    Shipped ``UserType`` has no relation field, so no shipped login payload runs a hook.
    """
    registry.clear()
    make_django_type(
        "ViewerGroup",
        Group,
        ("name",),
        node=False,
        namespace_extra={"get_queryset": classmethod(_groups_of_the_async_actor)},
    )
    make_django_type("ViewerUser", User, ("username", "groups"), node=False)

    @strawberry.type
    class Query:
        me = current_user()

    @strawberry.type
    class Mutation:
        login = login_mutation()

    finalize_django_types()
    return DjangoSchema(query=Query, mutation=Mutation, error_policy={"enabled": False})


@pytest.mark.usefixtures("private_registry")
@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("caller", [None, "regular_1"], ids=["anonymous", "another-user"])
async def test_a_login_payloads_async_visibility_hook_reads_the_new_actor(
    caller: str | None,
) -> None:
    """``request.auser()`` awaited by a hook under ``login``'s payload is who just logged in."""
    await sync_to_async(_seed_staff_in_group)()
    client = AsyncClient()
    await sync_to_async(_force_login)(client, caller)
    _CURRENT["schema"] = await sync_to_async(_viewer_groups_schema)()
    try:
        payload, _user, _async_user = await _actors_after(
            "mutation($u: String!, $p: String!){ login(username: $u, password: $p){ "
            "result{ username groups{ name } } } }",
            client,
        )
    finally:
        _CURRENT["schema"] = None
    assert payload == {
        "data": {"login": {"result": {"username": "staff_1", "groups": [{"name": "g1"}]}}},
    }


@pytest.mark.django_db(transaction=True)
async def test_async_register_stores_only_the_hashed_password() -> None:
    """``register`` over ``/graphql-async/`` stores the hash, never the raw password."""
    await sync_to_async(create_users)(1)
    payload = await _post_async_shipped(
        _REGISTER,
        variables={
            "d": {
                "username": "async_reg_user",
                "email": "async@example.com",
                "password": _STRONG_PASSWORD,
            },
        },
    )
    assert "errors" not in payload, payload
    result = json_object(payload, "data", "register")
    assert result["errors"] == []
    assert json_at(result, "node", "username") == "async_reg_user"
    stored = await User.objects.aget(username="async_reg_user")
    assert _STRONG_PASSWORD not in stored.password
    assert stored.check_password(_STRONG_PASSWORD)


@pytest.mark.django_db(transaction=True)
async def test_async_login_payload_exposes_the_post_login_last_login(
    project_schema_override: Callable[[], None],
) -> None:
    """The async colour of the post-login ``lastLogin`` payload object."""
    await sync_to_async(create_users)(1)

    def _clear_last_login() -> None:
        User.objects.filter(username="staff_1").update(last_login=None)

    await sync_to_async(_clear_last_login)()
    with override_settings(FAKESHOP_TEST_USER_LAST_LOGIN=True):
        project_schema_override()
        payload = await _post_async_shipped(
            "mutation($u: String!, $p: String!){ login(username: $u, password: $p){ "
            "node{ username lastLogin } errors{ field } } }",
            variables={"u": "staff_1", "p": TEST_USER_PASSWORD},
        )
    assert "errors" not in payload, payload
    node = json_object(payload, "data", "login", "node")
    assert node["username"] == "staff_1"
    assert node["lastLogin"] is not None


def _unplanned_auth_holder_schema() -> DjangoSchema:
    """Throwaway login/me schema whose user type exposes ``groups``, optimizer raise.

    Shipped ``UserType`` has no relation field, and strictness is a schema
    construction argument, so this holder is the HTTP surface (rung 3).
    ``registry.clear()`` drains the one-declaration ledger so a second
    ``login_mutation`` / ``current_user`` can exist beside fakeshop's AllowAny
    pair; the acceptance autouse fixture rebuilds the project schema on exit.
    """
    registry.clear()
    type(
        "AuthProbeUser",
        (DjangoType, relay.Node),
        {
            "Meta": type(
                "Meta",
                (),
                {"model": User, "fields": ("id", "username", "groups"), "primary": True},
            ),
        },
    )
    type(
        "AuthProbeGroup",
        (DjangoType, relay.Node),
        {
            "Meta": type(
                "Meta",
                (),
                {"model": Group, "fields": ("id", "name")},
            ),
        },
    )

    @strawberry.type
    class Query:
        me = current_user()

    @strawberry.type
    class Mutation:
        login = login_mutation()

    finalize_django_types()
    optimizer = DjangoOptimizerExtension(strictness="raise")
    return DjangoSchema(
        query=Query,
        mutation=Mutation,
        extensions=[lambda: optimizer],
        error_policy={"enabled": False},
    )


def _post_auth_holder(
    schema: DjangoSchema,
    query: str,
    *,
    client: Client | None = None,
    variables: Mapping[str, object] | None = None,
) -> JSONObject:
    """POST ``query`` against the holder schema over ``/graphql-test/``."""
    _CURRENT["schema"] = schema
    try:
        with override_settings(ROOT_URLCONF=__name__):
            clear_url_caches()
            return graphql_payload(
                query,
                client=client,
                variables=variables,
                url="/graphql-test/",
            )
    finally:
        _CURRENT["schema"] = None
        clear_url_caches()


def _seed_staff_in_group() -> User:
    """Seed users, put ``staff_1`` in one named group, and return that user."""
    create_users(1)
    user = User.objects.get(username="staff_1")
    user.groups.add(Group.objects.create(name="g1"))
    return user


@pytest.mark.usefixtures("private_registry")
@pytest.mark.django_db
def test_an_unplanned_relation_under_me_is_strictness_visible_over_http() -> None:
    """``me`` returns the session actor raw, so a relation under it is unplanned.

    Selecting ``groupsConnection`` under ``me`` on a holder whose optimizer is
    armed with ``strictness="raise"`` is the ``OptimizerError`` rather than a
    silent N+1. Shipped ``UserType`` has no relation field, so this is a
    test-local holder (rung 3), not a shipped-schema document.
    """
    user = _seed_staff_in_group()
    schema = _unplanned_auth_holder_schema()
    client = Client()
    client.force_login(user)
    payload = _post_auth_holder(
        schema,
        "{ me { groupsConnection { edges { node { name } } } } }",
        client=client,
    )
    assert payload.get("errors"), payload
    assert "Unplanned N+1: groups" in json_str(payload, "errors", 0, "message"), payload
    assert json_object(payload, "errors", 0).get("path") == ["me", "groupsConnection"], payload


@pytest.mark.usefixtures("private_registry")
@pytest.mark.django_db
def test_an_unplanned_relation_under_login_node_is_strictness_visible_over_http() -> None:
    """``login``'s payload object is a raw instance, so a relation under it is unplanned."""
    _seed_staff_in_group()
    schema = _unplanned_auth_holder_schema()
    payload = _post_auth_holder(
        schema,
        (
            "mutation($u: String!, $p: String!){ login(username: $u, password: $p){ "
            "node { groupsConnection { edges { node { name } } } } errors { field } } }"
        ),
        client=Client(),
        variables={"u": "staff_1", "p": TEST_USER_PASSWORD},
    )
    assert payload.get("errors"), payload
    assert "Unplanned N+1: groups" in json_str(payload, "errors", 0, "message"), payload
    assert json_object(payload, "errors", 0).get("path") == [
        "login",
        "node",
        "groupsConnection",
    ], payload


@pytest.mark.django_db
@pytest.mark.usefixtures("private_registry")
def test_register_beside_a_mutation_over_the_same_columns_keeps_its_own_input() -> None:
    """A project create over register's three columns publishes its own input and stores as sent.

    Both inputs select ``username``, ``email`` and ``password``, but register's ``password`` is
    hashed, so the two never share an input class: ``RegisterInput`` stays register's alone, and
    the project's create, a plain model write, stores the text it was sent.
    """
    create_users(1)
    declared: dict[str, object] = {"model": User, "fields": ("id", "username"), "primary": True}
    type("AuthProbeUser", (DjangoType, relay.Node), {"Meta": type("Meta", (), declared)})

    @strawberry.type
    class Query:
        me = current_user()

    register_field = register_mutation()

    class AddUser(DjangoMutation):
        class Meta:
            model = User
            operation = "create"
            fields = ("username", "email", "password")
            permission_classes = []

    @strawberry.type
    class Mutation:
        register = register_field
        add_user = DjangoMutationField(AddUser)

    finalize_django_types()
    schema = DjangoSchema(query=Query, mutation=Mutation)

    arguments = _post_auth_holder(
        schema,
        '{ __type(name: "Mutation") { fields { name args { type { ofType { name } } } } } }',
    )
    assert json_list(arguments, "data", "__type", "fields") == [
        {"name": "register", "args": [{"type": {"ofType": {"name": "RegisterInput"}}}]},
        {
            "name": "addUser",
            "args": [{"type": {"ofType": {"name": "UserEmailPasswordUsernameInput"}}}],
        },
    ]

    written = _post_auth_holder(
        schema,
        "mutation($r: RegisterInput!, $a: UserEmailPasswordUsernameInput!){ "
        "register(data: $r){ node{ username } errors{ field } } "
        "addUser(data: $a){ node{ username } errors{ field } } }",
        variables={
            "r": {"username": "registered", "password": _STRONG_PASSWORD},
            "a": {"username": "added", "password": _STRONG_PASSWORD},
        },
    )
    assert written == {
        "data": {
            "register": {"node": {"username": "registered"}, "errors": []},
            "addUser": {"node": {"username": "added"}, "errors": []},
        },
    }
    assert User.objects.get(username="registered").check_password(_STRONG_PASSWORD)
    assert User.objects.get(username="added").password == _STRONG_PASSWORD

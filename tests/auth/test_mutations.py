"""Auth mutation tests for declaration and bind lifecycles, operations, registration, and permissions.

Only the residue a realistic fakeshop ``/graphql/`` request cannot drive lives
here (the AGENTS.md placement rule; the live consumer surface is
``examples/fakeshop/test_query/test_auth_api.py``): the declaration-ledger
lifecycle (survive-the-pre-bind-reset / ``registry.clear()`` drain /
reload-idempotence / the conflicting-``permission_classes`` raise), the
surface-keyed bind validation arms, the post-finalize factory reject, the
sync/async dispatch spies, the async-permission ``SyncMisuseError``, the
register rider internals (``derive_register_fields``, the exclusion seam's
provided-marker contract, decode/write defense-in-depth), permission-gate
variants (gated fixed-payload fields cannot coexist with the aggregate
fakeshop AllowAny default under the one-declaration-per-process rule),
session-store failures read off the exception object or the request itself,
``request.session.modified`` (the cookie consequence is live), and the
Channels/WebSocket transport (fakeshop has no ``config/asgi.py``).
"""

from __future__ import annotations

import asyncio
import contextlib
import dataclasses
import importlib
import itertools
import json
import threading
from collections.abc import Callable, Coroutine, Generator, Iterable, Iterator, MutableMapping
from typing import TYPE_CHECKING, NoReturn, Protocol, runtime_checkable

import channels.auth
import pytest
import strawberry
from apps.products.services import TEST_USER_PASSWORD, create_users
from asgiref.sync import sync_to_async
from channels.auth import AuthMiddlewareStack
from channels.db import database_sync_to_async
from channels.routing import ProtocolTypeRouter, URLRouter
from channels.security.websocket import AllowedHostsOriginValidator
from channels.testing import HttpCommunicator, WebsocketCommunicator
from django.conf import settings
from django.contrib import auth
from django.contrib.auth import (
    BACKEND_SESSION_KEY,
    HASH_SESSION_KEY,
    SESSION_KEY,
    get_user_model,
    login,
)
from django.contrib.auth import (
    signals as auth_signals,
)
from django.contrib.auth.backends import ModelBackend
from django.contrib.auth.base_user import AbstractBaseUser
from django.contrib.auth.middleware import AuthenticationMiddleware
from django.contrib.auth.models import AnonymousUser, User
from django.contrib.sessions.backends.base import SessionBase, UpdateError
from django.contrib.sessions.backends.db import SessionStore as DBSessionStore
from django.contrib.sessions.models import Session
from django.db import connection
from django.db import models as djmodels
from django.db.models.signals import pre_delete, pre_save
from django.dispatch import Signal
from django.http import HttpRequest, HttpResponse
from django.test import RequestFactory, override_settings
from django.test.utils import CaptureQueriesContext
from django.urls import re_path
from django.utils.module_loading import import_string
from strawberry import relay
from strawberry.channels import GraphQLHTTPConsumer, GraphQLWSConsumer, SyncGraphQLHTTPConsumer
from strawberry.types import ExecutionResult
from strawberry.types.base import has_object_definition
from strawberry.types.field import StrawberryField
from strawberry.types.unset import UnsetType
from typing_extensions import NotRequired, TypedDict, override

from django_strawberry_framework import (
    DjangoModelPermission,
    DjangoMutation,
    DjangoSchema,
    DjangoType,
    finalize_django_types,
    strawberry_config,
)
from django_strawberry_framework.auth import (
    current_user,
    login_mutation,
    logout_mutation,
    register_mutation,
)
from django_strawberry_framework.auth import mutations as auth_mutations
from django_strawberry_framework.auth.mutations import (
    _declared_auth_surface,
    _register_write_step,
    bind_auth_mutations,
    derive_register_fields,
    iter_auth_mutations,
)
from django_strawberry_framework.auth.sessions import _SCOPE_LOCK_KEY
from django_strawberry_framework.exceptions import ConfigurationError
from django_strawberry_framework.mutations import resolvers as mutation_resolvers
from django_strawberry_framework.mutations.inputs import (
    CREATE,
    EXCLUDED,
    _materialized_names,
    editable_input_fields,
    mutation_input_field_specs,
)
from django_strawberry_framework.mutations.resolvers import (
    CleanExcludes,
    StepFailure,
    _model_decode_step,
    _ModelDecoded,
)
from django_strawberry_framework.mutations.sets import iter_mutations
from django_strawberry_framework.registry import (
    iter_subsystem_clears,
    registry,
)
from django_strawberry_framework.utils._narrowing import read_attr
from django_strawberry_framework.utils.input_values import UNSET
from django_strawberry_framework.utils.inputs import InputFieldSpec
from django_strawberry_framework.utils.permissions import ChannelsRequestAdapter
from django_strawberry_framework.utils.querysets import SyncMisuseError
from django_strawberry_framework.utils.sessions import connection_actor_state
from django_strawberry_framework.utils.typing import object_result
from tests._idioms import (
    AllowAll,
    InheritingModelPermission,
    OverridingModelPermission,
    PingQuery,
    json_at,
    json_list,
    json_loads,
    json_object,
    receive_json,
    resolver_function,
)
from tests._info import make_info, unread_info
from tests._subprocess import run_in_fresh_process
from tests.auth._helpers import _drain_until, _session_request

if TYPE_CHECKING:
    from typing import TypeAlias

    from django_strawberry_framework.utils.errors import FieldError

    # Each field's descriptor types as django-stubs declares them (set type, get type), spelled
    # out because the checker runs without the django-stubs mypy plugin that would infer them.
    _Char: TypeAlias = djmodels.CharField[str | int, str]
    _Bool: TypeAlias = djmodels.BooleanField[bool, bool]
    _Email: TypeAlias = djmodels.EmailField[str, str]


@runtime_checkable
class _LoginPayload(Protocol):
    """The ``LoginPayload`` slots a login body fills: the user node and the error envelope."""

    node: User | None
    errors: list[FieldError]


@runtime_checkable
class _LogoutPayload(Protocol):
    """The ``LogoutPayload`` slots a logout body fills: the success flag and the error envelope."""

    ok: bool
    errors: list[FieldError]


# The async seeding twin: ``create_users`` wrapped once for the async tests, rather
# than re-wrapping ``database_sync_to_async(create_users)`` at every await site.
_acreate_users = database_sync_to_async(create_users)


pytestmark = pytest.mark.usefixtures("isolate_global_registry")


_app_label_counter = itertools.count(1)


def _unique_app_label() -> str:
    """Return a unique ``app_label`` per call to avoid Django's re-register warning."""
    return f"test_auth_mutations__{next(_app_label_counter)}"


def _declared_holder(surface: str) -> auth_mutations._AuthHolderMeta:
    """Return the ledger's holder for a fixed auth ``surface`` (never the register rider)."""
    holder = _declared_auth_surface(surface)
    assert holder is not None
    # At run time a holder is a bare ``DjangoMutationMetaclass`` class; the register rider is
    # the one ledger entry that subclasses ``DjangoMutation``.
    assert not issubclass(holder, DjangoMutation)
    return holder


class _DenyAll:
    """A permission class that denies every request (drives the exact denial strings)."""

    def has_permission(
        self,
        _info: object,
        _mutation: type[object],
        _operation: str,
        _data: object,
        _instance: object = None,
    ) -> bool:
        return False


def _declare_user_type(fields: tuple[str, ...] = ("id", "username", "email")) -> type:
    """Register a fresh Relay-backed primary ``DjangoType`` over the user model.

    ``fields`` seams the exposed column set: the default identity trio, or a
    ``last_login``-exposing variant for the post-login-signal invariant tests.
    """
    return type(
        "UserT",
        (DjangoType, relay.Node),
        {
            "Meta": type(
                "Meta",
                (),
                {"model": User, "fields": fields, "primary": True},
            ),
        },
    )


def _finalize_schema(mutation_type: type, *, query_type: type = PingQuery) -> strawberry.Schema:
    """Finalize and return this suite's probe schema, with response-boundary masking OFF.

    Every schema in this file exists to prove that the AUTH pipeline does not
    swallow an upstream failure: the package's own sessionless
    ``ConfigurationError`` (``auth/sessions.py::require_session``), a
    session-cycle or logout-flush error, the cleanup exception chained onto it, the
    concurrent-deletion ``UpdateError``, and the ``SyncMisuseError`` an async
    permission hook earns. Each of those is a plain Python exception, so the
    production error policy would replace exactly the message under test with its
    stable one. The policy is opted out of here
    (``error_policy={"enabled": False}``) rather than claiming these in-process
    schemas run a debug deployment; masking is pinned on its own in
    ``tests/test_error_policy.py`` and the live tier.
    """
    finalize_django_types()
    return DjangoSchema(
        query=query_type,
        mutation=mutation_type,
        error_policy={"enabled": False},
    )


def _login_logout_schema(
    *,
    declare: Callable[[], object] = _declare_user_type,
    query_type: type = PingQuery,
    permission_classes: Iterable[type[object]] | None = None,
) -> strawberry.Schema:
    """Declare the user type + a login/logout Mutation; return the finalized schema.

    ``declare`` is the per-call user-type declaration callable (default the plain
    identity-trio type; a ``last_login``-exposing variant swaps it in). ``query_type``
    seams a richer Query in - e.g. one carrying ``me`` for the router tests - and must
    be built by the caller so its auth field factories run inside the per-test cleared
    registry. ``permission_classes`` flows to ``login_mutation``.
    """
    declare()

    @strawberry.type
    class Mutation:
        login = login_mutation(permission_classes=permission_classes)
        logout = logout_mutation()

    return _finalize_schema(Mutation, query_type=query_type)


def _channels_scope(
    scope_type: str = "http",
    *,
    store: SessionBase | None = None,
    user: AbstractBaseUser | None = None,
) -> dict[str, object]:
    """Fabricate an ASGI connection scope carrying a session and an actor.

    ``scope_type`` is the ASGI ``type`` (``"http"`` / ``"websocket"``); ``store``
    defaults to a fresh ``DBSessionStore()`` and ``user`` to ``AnonymousUser()``
    (fresh per call - never a shared mutable default), while tests that name their
    own store/actor pass them explicitly. A test that inspects the per-connection
    state the package stores on the scope keeps this dict and reads it back.
    """
    return {
        "type": scope_type,
        "session": store if store is not None else DBSessionStore(),
        "user": user if user is not None else AnonymousUser(),
    }


def _channels_adapter_over(scope: dict[str, object]) -> ChannelsRequestAdapter:
    """Build a ``ChannelsRequestAdapter`` over ``scope``."""
    return ChannelsRequestAdapter(RequestFactory().post("/graphql/"), scope)


def _scope_lock(adapter: ChannelsRequestAdapter) -> asyncio.Lock:
    """Return the auth session lock the package stored on the adapter's scope."""
    lock = adapter.scope[_SCOPE_LOCK_KEY]
    assert isinstance(lock, asyncio.Lock)
    return lock


def _channels_adapter(
    scope_type: str = "http",
    *,
    store: SessionBase | None = None,
    user: AbstractBaseUser | None = None,
) -> ChannelsRequestAdapter:
    """Build a ``ChannelsRequestAdapter`` over a fabricated ASGI scope.

    The ONE factory the Channels-transport tests share for the repeated
    ``ChannelsRequestAdapter(RequestFactory().post("/graphql/"), {...})`` shape;
    the scope is ``_channels_scope``'s.
    """
    return _channels_adapter_over(_channels_scope(scope_type, store=store, user=user))


_LOGIN_Q = (
    'mutation($p: String!){ login(username: "probe", password: $p){ '
    "node{ username } errors{ field messages } } }"
)
_LOGOUT_Q = "mutation{ logout{ ok errors{ field } } }"


# ---------------------------------------------------------------------------
# Declaration-ledger mechanics
# ---------------------------------------------------------------------------


def test_same_args_factory_calls_dedupe_to_one_cached_holder() -> None:
    """A repeat same-``permission_classes`` call returns the identity-cached holder."""
    login_mutation()
    holder = _declared_auth_surface("login")
    login_mutation()
    assert _declared_auth_surface("login") is holder
    assert len(iter_auth_mutations()) == 1


def test_presentation_kwargs_never_enter_the_conflict_key() -> None:
    """``description`` / ``deprecation_reason`` / ``directives`` deltas never raise."""
    login_mutation(description="A")
    holder = _declared_auth_surface("login")
    login_mutation(description="B", deprecation_reason="old", directives=())
    login_mutation(directives=[object()])
    assert _declared_auth_surface("login") is holder
    assert len(iter_auth_mutations()) == 1


def test_conflicting_permission_classes_second_call_raises() -> None:
    """A different-``permission_classes`` repeat is the loud one-declaration raise."""
    login_mutation()
    with pytest.raises(ConfigurationError, match=r"auth login_mutation\(\) is already declared"):
        login_mutation(permission_classes=[AllowAll])


def test_rejected_register_directives_record_no_declaration() -> None:
    """``register_mutation`` validates before either ledger appends the rider."""
    with pytest.raises(ConfigurationError, match="DjangoMutationField directives must be"):
        register_mutation(permission_classes=[AllowAll], directives="oops")
    assert _declared_auth_surface("register") is None
    assert iter_auth_mutations() == ()
    assert iter_mutations() == ()
    register_mutation(permission_classes=[_DenyAll])


def test_auth_generator_directives_are_consumed_exactly_once() -> None:
    """Pre-validation materializes a one-shot directives iterable a single time."""
    seen: list[object] = []
    tag = object()

    def directives() -> Iterator[object]:
        seen.append(tag)
        yield tag

    class OneShotDirectives(list[object]):
        """A list whose iteration hands out the wrapped generator itself, once."""

        def __init__(self, source: Iterator[object]) -> None:
            super().__init__()
            self._source = source

        @override
        def __iter__(self) -> Iterator[object]:
            return self._source

    field = login_mutation(directives=OneShotDirectives(directives()))
    assert seen == [tag]
    stored = read_attr(field, "directives")
    assert isinstance(stored, Iterable)
    assert list(stored) == [tag]


# The model-less fixed auth factories, each with the site its refusals open with.
_MODEL_LESS_AUTH_FACTORIES: dict[str, tuple[Callable[..., object], str]] = {
    "login": (login_mutation, r"login_mutation\(\)"),
    "logout": (logout_mutation, r"logout_mutation\(\)"),
    "current_user": (current_user, r"current_user\(\)"),
}


@pytest.mark.parametrize("surface", list(_MODEL_LESS_AUTH_FACTORIES))
def test_rejected_directives_record_no_auth_declaration(surface: str) -> None:
    """A directives rejection records no declaration in its name (validate-before-declare).

    The rejected call never built a field, so a same-process retry with a
    different permission set is a first declaration, not the
    one-declaration conflict -- the relay node fields' ledger ordering
    (``relay.py::DjangoNodeField``) applied to the auth surfaces.
    """
    factory = _MODEL_LESS_AUTH_FACTORIES[surface][0]
    with pytest.raises(ConfigurationError, match="auth field directives must be"):
        factory(permission_classes=[AllowAll], directives="oops")
    assert _declared_auth_surface(surface) is None
    assert iter_auth_mutations() == ()
    factory(permission_classes=[_DenyAll])
    assert _declared_auth_surface(surface) is not None


@pytest.mark.parametrize("surface", list(_MODEL_LESS_AUTH_FACTORIES))
@pytest.mark.parametrize(
    "offending",
    [
        pytest.param(DjangoModelPermission, id="bare"),
        pytest.param(InheritingModelPermission, id="inheriting-subclass"),
    ],
)
def test_model_less_auth_field_refuses_an_unoverridden_model_permission(
    surface: str,
    offending: type[DjangoModelPermission],
) -> None:
    """A model-less auth field refuses a ``DjangoModelPermission`` keeping the base hook.

    That hook reads the mutation's model, which the permission holder never carries, so it
    would raise per request instead of denying; the factory refuses it at declaration, the
    message naming the factory keyword, and records no declaration.
    """
    factory, site = _MODEL_LESS_AUTH_FACTORIES[surface]
    with pytest.raises(
        ConfigurationError,
        match=(
            rf"^{site} permission_classes includes {offending.__name__}, a "
            r"DjangoModelPermission that does not override has_permission; it requires a "
            r"model and this surface has none\. Override has_permission without calling the "
            r"base hook, omit permission_classes for this surface's default, or set \[\] to allow any\.$"
        ),
    ):
        factory(permission_classes=[offending])
    assert _declared_auth_surface(surface) is None


@pytest.mark.parametrize("surface", list(_MODEL_LESS_AUTH_FACTORIES))
def test_model_less_auth_field_admits_a_model_permission_overriding_has_permission(
    surface: str,
) -> None:
    """A ``DjangoModelPermission`` subclass overriding ``has_permission`` is admitted."""
    factory, _site = _MODEL_LESS_AUTH_FACTORIES[surface]
    factory(permission_classes=[OverridingModelPermission])
    holder = _declared_holder(surface)
    assert holder._mutation_meta.permission_classes == (OverridingModelPermission,)


def test_register_admits_model_permission() -> None:
    """The model-backed ``register`` rider admits ``DjangoModelPermission`` (the ``add`` perm)."""
    register_mutation(permission_classes=[DjangoModelPermission])
    rider = _declared_auth_surface("register")
    assert rider is not None
    assert rider._mutation_meta.permission_classes == (DjangoModelPermission,)


def test_auth_permission_classes_message_names_the_factory_keyword() -> None:
    """A refused ``permission_classes`` names the factory keyword: auth has no ``Meta``."""

    class NotAPermission:
        pass

    with pytest.raises(
        ConfigurationError,
        match=(
            r"^register_mutation\(\) permission_classes entry .*NotAPermission.* is not a "
            r"permission class exposing has_permission; "
        ),
    ):
        register_mutation(permission_classes=[NotAPermission])


def test_declarations_survive_the_pre_bind_reset() -> None:
    """The pre-bind emit-ledger reset never touches the auth DECLARATION ledger."""
    login_mutation()
    logout_mutation()
    assert len(iter_auth_mutations()) == 2
    for clear in iter_subsystem_clears(before_bind=True):
        clear()
    assert len(iter_auth_mutations()) == 2


def test_registry_clear_drains_ledger_and_resets_conflict_state() -> None:
    """``registry.clear()`` drains the ledger; a post-clear re-gate mints a fresh holder."""
    login_mutation()
    stale_holder = _declared_auth_surface("login")
    registry.clear()
    assert iter_auth_mutations() == ()
    # The prior declaration (and so the conflict state) did not survive the clear:
    # a different-``permission_classes`` re-declaration succeeds with a NEW holder.
    login_mutation(permission_classes=[AllowAll])
    fresh_holder = _declared_auth_surface("login")
    assert fresh_holder is not stale_holder
    assert fresh_holder is not None
    assert fresh_holder._mutation_meta.permission_classes == (AllowAll,)


def test_auth_permission_holder_snapshot_is_frozen() -> None:
    """A fixed-surface holder's validated snapshot refuses reassignment and deletion.

    The holder's duck-typed snapshot IS the fixed auth surface's per-request
    authorization source (``login`` / ``logout`` / ``current_user`` ride
    ``DjangoMutation.check_permission`` by call, which reads
    ``type(self)._mutation_meta.permission_classes``), so it is a frozen record -
    mirroring ``write_mixins.py::_ValidatedMutationMeta``.
    """
    logout_mutation()
    holder = _declared_auth_surface("logout")
    assert holder is not None
    snapshot = holder._mutation_meta
    assert isinstance(snapshot, auth_mutations._AuthMutationMetaSnapshot)
    assert snapshot.permission_classes == ()  # the documented AllowAny auth default
    name = "permission_classes"
    with pytest.raises(dataclasses.FrozenInstanceError):
        setattr(snapshot, name, (_DenyAll,))
    with pytest.raises(dataclasses.FrozenInstanceError):
        delattr(snapshot, name)
    # The declared configuration is untouched by both attempts.
    assert snapshot.permission_classes == ()


def test_registry_clear_does_not_import_the_auth_subsystem() -> None:
    """``registry.clear()`` in an auth-free process never imports ``auth.mutations``.

    Half of the structural opt-in (spec-040 Decision 3): a clear callback only
    exists on the registry once its owner module has been imported and
    self-registered, so clearing can never import an unloaded subsystem as a side
    effect. The finalizer's own guarded bind is the other half and is pinned by
    ``test_mutations.py::test_finalize_in_an_auth_free_process_never_imports_the_auth_subsystem``,
    which actually finalizes; this row does not.
    """
    run_in_fresh_process(
        "import django_strawberry_framework.registry as r; "
        "r.registry.clear(); "
        "assert 'django_strawberry_framework.auth.mutations' not in sys.modules",
    )


_FINALIZE_DRIVER_BODY = """
from django.contrib.auth.models import Group
from django_strawberry_framework import DjangoType, finalize_django_types

type(
    "GroupT",
    (DjangoType,),
    {"Meta": type("Meta", (), {"model": Group, "fields": ("id", "name"), "primary": True})},
)
finalize_django_types()
"""

_SCHEMA_DRIVER_BODY = """
import strawberry
from django.contrib.auth.models import Group
from django_strawberry_framework import DjangoSchema, DjangoType, finalize_django_types

type(
    "GroupT",
    (DjangoType,),
    {"Meta": type("Meta", (), {"model": Group, "fields": ("id", "name"), "primary": True})},
)


@strawberry.type
class Q:
    @strawberry.field
    def ping(self) -> int:
        return 1


finalize_django_types()
DjangoSchema(query=Q)
"""

_AUTH_UNIMPORTED_ASSERT = """
assert "django_strawberry_framework.auth.mutations" not in sys.modules, sorted(
    m for m in sys.modules if "auth" in m
)
"""


@pytest.mark.parametrize(
    "driver",
    [_FINALIZE_DRIVER_BODY, _SCHEMA_DRIVER_BODY],
    ids=["finalize", "schema"],
)
def test_finalize_in_an_auth_free_process_never_imports_the_auth_subsystem(driver: str) -> None:
    """Phase 2.5's auth bind reaches ``auth.mutations`` only when it is ALREADY loaded.

    The other half of the structural opt-in (spec-040 Decision 3): the finalizer
    looks the bind up through ``utils/imports.py::loaded_attr``, which returns
    ``None`` for an unloaded module, so a consumer that never imports ``auth``
    never pays for it. Two drivers reach that one lookup: a bare
    ``finalize_django_types()``, and a full ``DjangoSchema`` build, which
    finalizes first and then adds schema construction on top - a superset, not a
    second entry point, since ``DjangoSchema`` does not finalize on its own. The
    second driver is here because the whole consumer build must stay auth-free,
    not because the two can fail apart. A plain function-local import in the
    finalizer would load the subsystem under either one.
    """
    run_in_fresh_process(driver + _AUTH_UNIMPORTED_ASSERT)


def test_factory_after_finalize_raises_the_standing_configuration_error() -> None:
    """The declare-after-finalize rule covers the fixed factories and the rider synthesis."""
    _login_logout_schema()
    remedy = r"after finalization; declare it before finalize_django_types\(\)"
    with pytest.raises(ConfigurationError, match=remedy):
        login_mutation()
    with pytest.raises(ConfigurationError, match=remedy):
        register_mutation()


@pytest.mark.parametrize(
    "factory",
    [
        login_mutation,
        logout_mutation,
        register_mutation,
        current_user,
    ],
)
def test_cached_factory_call_after_finalize_is_refused(factory: Callable[[], object]) -> None:
    """A repeat of an already declared surface is refused once the registry is finalized."""
    _declare_user_type()
    factory()
    finalize_django_types()
    with pytest.raises(
        ConfigurationError,
        match=r"Cannot declare AuthMutation .* after finalization",
    ):
        factory()


def test_register_factory_recache_and_reregister_on_every_call() -> None:
    """Same-args ``register_mutation()`` reuses the one rider, which each ledger holds once."""
    register_mutation()
    rider = _declared_auth_surface("register")
    assert rider is not None
    assert issubclass(rider, DjangoMutation)
    assert rider.__name__ == "Register"
    register_mutation()
    assert _declared_auth_surface("register") is rider
    assert iter_mutations().count(rider) == 1
    assert iter_auth_mutations().count(rider) == 1
    with pytest.raises(
        ConfigurationError,
        match=r"auth register_mutation\(\) is already declared",
    ):
        register_mutation(permission_classes=[AllowAll])


# ---------------------------------------------------------------------------
# Surface-keyed bind validation (Decision 8 / Decision 9)
# ---------------------------------------------------------------------------

_LOGIN_ARM_ERROR = (
    r"auth login_mutation\(\) declared with no registered DjangoType for the user model User"
)
_REGISTER_ARM_ERROR = (
    r"auth register_mutation\(\) declared with no registered DjangoType for the user model User"
)


def test_login_only_schema_without_user_type_raises_the_login_arm_error() -> None:
    login_mutation()
    with pytest.raises(ConfigurationError, match=_LOGIN_ARM_ERROR):
        finalize_django_types()


def test_register_only_schema_without_user_type_raises_the_register_arm_error() -> None:
    """The auth-specific register arm pre-empts ``_resolve_primary_type``'s generic message."""
    register_mutation()
    with pytest.raises(ConfigurationError, match=_REGISTER_ARM_ERROR) as excinfo:
        finalize_django_types()
    # Never the generic mutation-bind wording (which names the internal ``Register``
    # class and the raw model with no ``get_user_model()`` recourse).
    assert "has no registered DjangoType; the mutation has no type to return" not in str(
        excinfo.value,
    )


def test_ambiguous_user_primary_raises_the_set_meta_primary_message() -> None:
    """Two user types with no declared primary fail the finalizer's audit, which names both."""

    class UserA(DjangoType):
        class Meta:
            model = User
            fields = ("id", "username")

    class UserB(DjangoType):
        class Meta:
            model = User
            fields = ("id", "username")

    del UserA, UserB
    login_mutation()
    with pytest.raises(ConfigurationError) as excinfo:
        finalize_django_types()
    message = str(excinfo.value)
    assert "User: UserA, UserB" in message
    assert "Declare Meta.primary = True" in message


def test_current_user_bind_refuses_a_primary_that_is_not_a_djangotype(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A ``current_user`` bind whose resolved user type is not a ``DjangoType`` is a typed error."""

    def not_a_type(_model: object) -> object:
        return object()

    current_user()
    monkeypatch.setattr(registry, "get", not_a_type)
    with pytest.raises(TypeError, match="expected the type the source guarantees, got object"):
        bind_auth_mutations()


def test_logout_only_schema_binds_with_no_user_type_and_no_orphan_payloads() -> None:
    """The structural logout exemption: no primary resolved, only ``LogoutPayload`` emitted."""

    @strawberry.type
    class Mutation:
        logout = logout_mutation()

    schema = _finalize_schema(Mutation)
    assert "LogoutPayload" in _materialized_names
    assert "LoginPayload" not in _materialized_names
    assert "logout" in str(schema)


def test_login_only_bind_emits_no_orphan_logout_payload() -> None:
    """The surface-keyed bind materializes only the DECLARED surfaces' payloads."""
    _declare_user_type()

    @strawberry.type
    class Mutation:
        login = login_mutation()

    _finalize_schema(Mutation)
    assert "LoginPayload" in _materialized_names
    assert "LogoutPayload" not in _materialized_names


def test_bind_hands_each_payload_holder_the_class_its_lazy_ref_names() -> None:
    """Each payload holder keeps the class published under the name its lazy ref resolves."""
    _login_logout_schema()
    login_holder = _declared_holder("login")
    logout_holder = _declared_holder("logout")
    assert login_holder._auth_surface == "login"
    assert logout_holder._auth_surface == "logout"
    assert login_holder._payload_cls is _materialized_names["LoginPayload"]
    assert logout_holder._payload_cls is _materialized_names["LogoutPayload"]


def test_register_only_surface_keyed_bind_emits_no_login_logout_payloads() -> None:
    """A register-only schema materializes ``RegisterInput`` / ``RegisterPayload`` only."""
    _declare_user_type()

    @strawberry.type
    class Mutation:
        register = register_mutation()

    _finalize_schema(Mutation)
    assert "RegisterInput" in _materialized_names
    assert "RegisterPayload" in _materialized_names
    assert "LoginPayload" not in _materialized_names
    assert "LogoutPayload" not in _materialized_names

    rider = _declared_auth_surface("register")
    assert rider is not None
    assert issubclass(rider, DjangoMutation)
    spec_by_attr = {spec.input_attr: spec for spec in rider._input_field_specs or ()}
    assert spec_by_attr["password"].kind == EXCLUDED
    assert spec_by_attr["username"].kind != EXCLUDED


def _create_over_a_model_named_register() -> type[DjangoMutation]:
    """Declare a create over a project model named ``Register``, which publishes ``RegisterInput``."""

    class Register(djmodels.Model):
        title: djmodels.TextField[str, str] = djmodels.TextField()

        class Meta:
            app_label = _unique_app_label()

        @override
        def __str__(self) -> str:
            return self.title

    class RegisterT(DjangoType):
        class Meta:
            model = Register
            fields = ("id",)

    assert registry.get(Register) is RegisterT

    class AddRegister(DjangoMutation):
        class Meta:
            model = Register
            operation = "create"

    return AddRegister


def _delete_mutation_named_register() -> type[DjangoMutation]:
    """Declare a mutation class named ``Register``, which publishes ``RegisterPayload``."""

    class Register(DjangoMutation):
        class Meta:
            model = User
            operation = "delete"

    return Register


@pytest.mark.parametrize(
    (
        "declare",
        "name",
        "slot",
        "register_owner",
    ),
    [
        pytest.param(
            _create_over_a_model_named_register,
            "RegisterInput",
            "input",
            "the auth register mutation",
            id="model",
        ),
        pytest.param(
            _delete_mutation_named_register,
            "RegisterPayload",
            "payload",
            f"{auth_mutations.__name__}._synthesize_register_rider.<locals>.Register",
            id="mutation",
        ),
    ],
)
def test_a_project_class_publishing_a_register_name_is_refused_naming_both(
    declare: Callable[[], type[DjangoMutation]],
    name: str,
    slot: str,
    register_owner: str,
) -> None:
    """A project's ``Register`` model or mutation meets the auth surface's fixed name at finalize."""
    _declare_user_type()
    mutation = declare()
    register_mutation()

    with pytest.raises(ConfigurationError) as exc_info:
        finalize_django_types()

    assert str(exc_info.value).startswith(
        f"{name!r} is materialized by two distinct DjangoMutation input classes: "
        f"the {slot} of {mutation.__module__}.{mutation.__qualname__} vs "
        f"the {slot} of {register_owner}. ",
    )


def test_reload_idempotence_cycle_rebuilds_the_full_auth_surface() -> None:
    """Finalize -> ``registry.clear()`` -> re-declare -> finalize reconstructs everything."""
    first = _login_logout_schema()
    assert "login" in str(first)

    registry.clear()
    _declare_user_type()

    @strawberry.type
    class Mutation:
        login = login_mutation()
        logout = logout_mutation()
        register = register_mutation()

    second = _finalize_schema(Mutation)
    sdl = str(second)
    assert "login" in sdl
    assert "register(data: RegisterInput!): RegisterPayload!" in sdl


def test_register_arm_error_survives_a_reload_cycle() -> None:
    """After clear + re-declare, the SECOND finalize still fires the auth-specific arm.

    The clear drains the auth ledger, so the second ``register_mutation()`` synthesizes
    a fresh rider and records it there. ``bind_auth_mutations()`` therefore refuses it
    (spec-040 Decision 8) before ``_resolve_primary_type``'s generic message can.
    """
    register_mutation()
    with pytest.raises(ConfigurationError, match=_REGISTER_ARM_ERROR):
        finalize_django_types()

    registry.clear()
    register_mutation()
    with pytest.raises(ConfigurationError, match=_REGISTER_ARM_ERROR):
        finalize_django_types()


# ---------------------------------------------------------------------------
# Native sync / async dispatch seam
# ---------------------------------------------------------------------------


def test_auth_field_dispatch_splits_sync_and_async_resolver_bodies() -> None:
    """An auth field under sync execution runs the sync body, never the async one."""
    sync_calls: list[dict[str, object]] = []
    async_calls: list[dict[str, object]] = []

    def _sync_body(_holder: object, _info: object, **kwargs: object) -> str:
        sync_calls.append(kwargs)
        return "sync"

    async def _async_body(_holder: object, _info: object, **kwargs: object) -> str:
        async_calls.append(kwargs)
        return "async"

    field = auth_mutations._make_auth_field(
        "logout",
        "Session",
        None,
        sync_body=_sync_body,
        async_body=_async_body,
        arguments=[],
        return_annotation=str,
        description=None,
        deprecation_reason=None,
        directives=(),
    )
    assert isinstance(field, StrawberryField)
    resolver = resolver_function(field)

    # Sync execution stays synchronous: the plain sync body runs and returns a value.
    assert resolver(info=None) == "sync"
    assert len(sync_calls) == 1
    assert async_calls == []


@pytest.mark.django_db
def test_sync_login_dispatch_never_enters_the_async_boundary(
    sync_boundary_spy: list[Callable[..., object]],
) -> None:
    """``execute_sync`` login runs the native sync body with no event-loop bridge."""
    create_users(1)
    schema = _login_logout_schema()
    user = User.objects.get(username="regular_1")
    user.username = "probe"
    user.set_password("pw-9x-strong")
    user.save(update_fields=["username", "password"])

    res = schema.execute_sync(
        _LOGIN_Q,
        variable_values={"p": "pw-9x-strong"},
        context_value=_session_request(),
    )
    assert res.errors is None, res.errors
    assert res.data is not None
    assert res.data["login"] == {"node": {"username": "probe"}, "errors": []}
    # Sync dispatch never touched the async body's one-sync-boundary bridge.
    assert sync_boundary_spy == []


@pytest.mark.django_db(transaction=True)
async def test_async_login_dispatch_awaits_the_native_async_body_exactly_once(
    sync_boundary_spy: list[Callable[..., object]],
) -> None:
    """``await schema.execute`` login awaits the native async body exactly once."""
    await _acreate_users(1)
    schema = _login_logout_schema()
    user = await User.objects.aget(username="regular_1")
    user.username = "probe"
    user.set_password("pw-9x-strong")
    await user.asave(update_fields=["username", "password"])

    request = _session_request()
    res = await schema.execute(
        _LOGIN_Q,
        variable_values={"p": "pw-9x-strong"},
        context_value=request,
    )
    assert res.errors is None, res.errors
    assert res.data is not None
    assert res.data["login"] == {"node": {"username": "probe"}, "errors": []}
    assert request.user.is_authenticated
    assert len(sync_boundary_spy) == 1


@pytest.mark.django_db
def test_sync_logout_dispatch_never_enters_the_async_boundary(
    sync_boundary_spy: list[Callable[..., object]],
) -> None:
    """``execute_sync`` logout runs the native sync body with no event-loop bridge."""
    schema = _login_logout_schema()
    res = schema.execute_sync(_LOGOUT_Q, context_value=_session_request())
    assert res.errors is None, res.errors
    assert res.data is not None
    assert res.data["logout"] == {"ok": False, "errors": []}
    assert sync_boundary_spy == []


@pytest.mark.django_db(transaction=True)
async def test_async_logout_dispatch_awaits_the_native_async_body_exactly_once(
    sync_boundary_spy: list[Callable[..., object]],
) -> None:
    """``await schema.execute`` logout awaits the native async body exactly once."""
    schema = _login_logout_schema()
    res = await schema.execute(_LOGOUT_Q, context_value=_session_request())
    assert res.errors is None, res.errors
    assert res.data is not None
    assert res.data["logout"] == {"ok": False, "errors": []}
    assert len(sync_boundary_spy) == 1


# ---------------------------------------------------------------------------
# Session resolvers: async paths, sessionless edge, async-permission misuse
# ---------------------------------------------------------------------------


@pytest.mark.django_db
def test_async_has_permission_raises_sync_misuse_never_a_silent_allow() -> None:
    """An ``async def has_permission`` is a ``SyncMisuseError``, not an authorization bypass."""

    class AsyncGate:
        async def has_permission(
            self,
            _info: object,
            _mutation: type[object],
            _operation: str,
            _data: object,
            _instance: object = None,
        ) -> bool:
            return False

    schema = _login_logout_schema(permission_classes=[AsyncGate])
    res = schema.execute_sync(
        _LOGIN_Q,
        variable_values={"p": "x"},
        context_value=_session_request(),
    )
    assert res.errors is not None
    assert "AsyncGate.has_permission returned a coroutine" in res.errors[0].message


@pytest.mark.django_db(transaction=True)
async def test_async_permission_hook_rejected_inside_the_sync_worker_too() -> None:
    """The ``SyncMisuseError`` discipline holds inside the one ``sync_to_async`` boundary."""

    class AsyncGate:
        async def has_permission(
            self,
            _info: object,
            _mutation: type[object],
            _operation: str,
            _data: object,
            _instance: object = None,
        ) -> bool:
            return False

    schema = _login_logout_schema(permission_classes=[AsyncGate])
    res = await schema.execute(
        _LOGIN_Q,
        variable_values={"p": "x"},
        context_value=_session_request(),
    )
    assert res.errors is not None
    assert "AsyncGate.has_permission returned a coroutine" in res.errors[0].message
    assert isinstance(res.errors[0].original_error, SyncMisuseError)


# ---------------------------------------------------------------------------
# Permission-gate variants (unreachable live under one-declaration-per-process)
# ---------------------------------------------------------------------------


@pytest.mark.django_db
def test_gated_login_denies_with_the_exact_pinned_string_before_authenticate() -> None:
    schema = _login_logout_schema(permission_classes=[_DenyAll])
    res = schema.execute_sync(
        _LOGIN_Q,
        variable_values={"p": "x"},
        context_value=_session_request(),
    )
    assert res.errors is not None
    assert res.errors[0].message == "Not authorized to login UserT."


@pytest.mark.django_db
def test_gated_logout_denies_with_the_session_holder_string() -> None:
    """The model-less denial target IS the pinned holder ``__name__`` (``Session``)."""
    _declare_user_type()

    @strawberry.type
    class Mutation:
        login = login_mutation()
        logout = logout_mutation(permission_classes=[_DenyAll])

    schema = _finalize_schema(Mutation)
    res = schema.execute_sync(_LOGOUT_Q, context_value=_session_request())
    assert res.errors is not None
    assert res.errors[0].message == "Not authorized to logout Session."


@pytest.mark.django_db
def test_gated_register_denies_with_the_standard_create_string() -> None:
    """``register`` is a real ``DjangoMutation``: the standard create denial applies."""
    _declare_user_type()

    @strawberry.type
    class Mutation:
        register = register_mutation(permission_classes=[_DenyAll])

    schema = _finalize_schema(Mutation)
    res = schema.execute_sync(
        'mutation{ register(data: {username: "nope", password: "pw-9x-strong"}){ '
        "errors{ field } } }",
        context_value=_session_request(),
    )
    assert res.errors is not None
    assert res.errors[0].message == "Not authorized to create UserT."
    assert not get_user_model().objects.filter(username="nope").exists()


@pytest.mark.django_db
def test_login_gate_sees_the_attempted_username_and_never_the_password() -> None:
    """The pinned gate payload: ``data = {"username": ...}``, ``instance=None``."""
    seen: dict[str, object] = {}

    class RecordingGate:
        def has_permission(
            self,
            _info: object,
            _mutation: type[object],
            operation: str,
            data: object,
            instance: object = None,
        ) -> bool:
            seen.update(operation=operation, data=data, instance=instance)
            return True

    schema = _login_logout_schema(permission_classes=[RecordingGate])
    schema.execute_sync(
        _LOGIN_Q,
        variable_values={"p": "sekrit"},
        context_value=_session_request(),
    )
    assert seen["operation"] == "login"
    assert seen["data"] == {"username": "probe"}
    assert "sekrit" not in str(seen["data"])
    assert seen["instance"] is None


@pytest.mark.django_db
def test_login_holder_with_no_bound_primary_fails_after_the_gate() -> None:
    """A login holder whose primary slot holds no ``DjangoType`` raises past the gate."""
    seen: list[str] = []

    class RecordingGate:
        def has_permission(
            self,
            _info: object,
            _mutation: type[object],
            operation: str,
            data: object,
            instance: object = None,
        ) -> bool:
            del data, instance
            seen.append(operation)
            return True

    schema = _login_logout_schema(permission_classes=[RecordingGate])
    holder = _declared_holder("login")
    holder._primary_type = None
    res = schema.execute_sync(
        _LOGIN_Q,
        variable_values={"p": "x"},
        context_value=_session_request(),
    )
    assert seen == ["login"]
    assert res.errors is not None
    assert res.errors[0].message == "expected the type the source guarantees, got NoneType"


@pytest.mark.django_db
def test_gate_introspecting_the_mutation_object_raises_on_the_model_less_fields() -> None:
    """A gate reading ``mutation.Meta.model`` raises at request time (documented, not guarded).

    The ``mutation`` positional on ``login`` / ``logout`` / ``current_user`` is
    the internal permission holder - no ``Meta.model``, no ``_resolve_model`` -
    so gates must key on ``info`` / ``operation`` / ``data`` (spec-040 Decision
    5); one keyed that way authorizes fine, one that introspects the object
    raises at request time.
    """
    seen_holders: list[type[object]] = []

    class InfoKeyedGate:
        def has_permission(
            self,
            _info: object,
            mutation: type[object],
            operation: str,
            _data: object,
            _instance: object = None,
        ) -> bool:
            seen_holders.append(mutation)
            return operation == "logout"

    class ModelIntrospectingGate:
        def has_permission(
            self,
            _info: object,
            mutation: type[object],
            _operation: str,
            _data: object,
            _instance: object = None,
        ) -> bool:
            # basedpyright: the Meta read on a holder that declares none is the request-time raise
            # under test
            return mutation.Meta.model is not None  # pyright: ignore[reportAttributeAccessIssue, reportUnknownMemberType]

    _declare_user_type()

    @strawberry.type
    class Mutation:
        login = login_mutation(permission_classes=[ModelIntrospectingGate])
        logout = logout_mutation(permission_classes=[InfoKeyedGate])

    schema = _finalize_schema(Mutation)
    ok = schema.execute_sync(_LOGOUT_Q, context_value=_session_request())
    assert ok.errors is None, ok.errors
    assert seen_holders[0].__name__ == "Session"  # the holder, not a DjangoMutation

    broken = schema.execute_sync(
        _LOGIN_Q,
        variable_values={"p": "x"},
        context_value=_session_request(),
    )
    assert broken.errors is not None  # the request-time raise, never a silent allow


# ---------------------------------------------------------------------------
# Register rider internals
# ---------------------------------------------------------------------------

# The reject message ``auth/mutations.py::derive_register_fields`` raises, named
# once so a reword of the production string is a one-site sweep inside this file.
_PROTECTED_FIELD_REJECT = (
    r"register_mutation\(\) cannot auto-expose protected user field\(s\) "
    r"\['is_staff'\].*PrivilegeRequiredUser"
)


def _privilege_required_user(required_fields: object = ("is_staff",)) -> type[AbstractBaseUser]:
    """Return a freshly declared user model whose ``REQUIRED_FIELDS`` exposes ``is_staff``.

    ``required_fields`` replaces the declaration verbatim, so a caller can declare
    an entry that is no string, or a ``REQUIRED_FIELDS`` that is no list or tuple;
    ``email`` is the ordinary editable column such a declaration names. A factory rather
    than one shared class: each call needs its own ``_unique_app_label()`` so
    Django's app registry does not warn about a re-registered model, and the class
    name is load-bearing - ``_PROTECTED_FIELD_REJECT`` matches on it.
    Fakeshop's ``AUTH_USER_MODEL`` is Django's ``auth.User``, and a user model
    whose ``REQUIRED_FIELDS`` names ``is_staff`` is the shape the package refuses to
    expose, so it alone reaches the protected-field raise in
    ``django_strawberry_framework/auth/mutations.py::derive_register_fields``.
    """

    class PrivilegeRequiredUser(AbstractBaseUser):
        username: _Char = djmodels.CharField(max_length=150)
        email: _Email = djmodels.EmailField(blank=True)
        is_staff: _Bool = djmodels.BooleanField(default=False)

        USERNAME_FIELD = "username"
        # basedpyright: the declaration under test may be malformed; django-stubs types it list[str]
        REQUIRED_FIELDS = required_fields  # pyright: ignore[reportAssignmentType]

        class Meta(AbstractBaseUser.Meta):
            app_label = _unique_app_label()

    return PrivilegeRequiredUser


def test_derive_register_fields_default_user_model() -> None:
    assert derive_register_fields(User) == ("username", "email", "password")


def test_derive_register_fields_custom_username_and_required_fields() -> None:
    """A custom-``USERNAME_FIELD`` model derives + dedupes in declaration order.

    A project has one ``AUTH_USER_MODEL`` and fakeshop's is Django's ``auth.User``,
    whose ``REQUIRED_FIELDS`` repeats nothing, so only this second user shape makes
    the ``dict.fromkeys`` dedup in
    ``django_strawberry_framework/auth/mutations.py::derive_register_fields``
    observable.
    """

    class CustomLoginUser(AbstractBaseUser):
        email: _Email = djmodels.EmailField(unique=True)
        nickname: _Char = djmodels.CharField(max_length=50)

        USERNAME_FIELD = "email"
        # ``email`` repeats USERNAME_FIELD and ``password`` repeats the fixed
        # tail - both appear exactly once in the derived tuple.
        REQUIRED_FIELDS = ["nickname", "email", "password"]

        class Meta(AbstractBaseUser.Meta):
            app_label = _unique_app_label()

    assert derive_register_fields(CustomLoginUser) == ("email", "nickname", "password")


def test_derive_register_fields_accepts_a_username_that_is_the_primary_key() -> None:
    """A user model keyed by its ``USERNAME_FIELD`` registers with that key as input.

    Registration is a create, and a create names its row by a client-assigned primary
    key, so the ``email`` key is a register field, never refused as non-editable.
    """

    class KeyedLoginUser(AbstractBaseUser):
        email: _Email = djmodels.EmailField(primary_key=True)

        USERNAME_FIELD = "email"
        REQUIRED_FIELDS = []

        class Meta(AbstractBaseUser.Meta):
            app_label = _unique_app_label()

    assert derive_register_fields(KeyedLoginUser) == ("email", "password")


class ClientKeyedUser(AbstractBaseUser):
    """A user model keyed by its ``USERNAME_FIELD``, so registration names the row's key."""

    username: _Char = djmodels.CharField(max_length=150, primary_key=True)

    USERNAME_FIELD = "username"
    REQUIRED_FIELDS = []

    class Meta(AbstractBaseUser.Meta):
        app_label = "products"
        managed = False
        db_table = "tests_auth_client_keyed_user"


_COMPETING_ACCOUNT_DISPATCH_UID = "tests.auth.competing_client_keyed_account"


def _client_keyed_register_schema(monkeypatch: pytest.MonkeyPatch) -> strawberry.Schema:
    """Point the auth surface at ``ClientKeyedUser``; return a ``register`` schema over it."""
    monkeypatch.setattr(auth_mutations, "get_user_model", lambda: ClientKeyedUser)
    type(
        "ClientKeyedUserT",
        (DjangoType,),
        {
            "Meta": type(
                "Meta",
                (),
                {"model": ClientKeyedUser, "fields": ("username",), "primary": True},
            ),
        },
    )

    @strawberry.type
    class Mutation:
        register = register_mutation()

    return _finalize_schema(Mutation)


@contextlib.contextmanager
def _client_keyed_user_table() -> Generator[None]:
    """Create ``ClientKeyedUser``'s table for the block and drop it after."""
    with connection.schema_editor() as schema_editor:
        schema_editor.create_model(ClientKeyedUser)
    try:
        yield
    finally:
        with connection.schema_editor() as schema_editor:
            schema_editor.delete_model(ClientKeyedUser)


def _register_alice(schema: strawberry.Schema) -> tuple[ExecutionResult, list[str]]:
    """Register ``alice``; return the result and every ``UPDATE`` of the user table."""
    with CaptureQueriesContext(connection) as queries:
        res = schema.execute_sync(
            "mutation($d: RegisterInput!){ register(data: $d){ "
            "errors{ field messages codes path } } }",
            variable_values={"d": {"username": "alice", "password": "Zx9!kQ7#vLm2pR"}},
            context_value=_session_request(),
        )
    updates = [
        query["sql"]
        for query in queries.captured_queries
        if query["sql"].startswith('UPDATE "tests_auth_client_keyed_user"')
    ]
    return res, updates


@pytest.mark.django_db(transaction=True)
def test_register_over_a_client_keyed_user_model_never_overwrites_an_account(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Registering under a username that keys the user row INSERTs it, never UPDATEs one.

    A free username creates the account without trying an UPDATE. Fakeshop's
    ``AUTH_USER_MODEL`` is Django's ``auth.User``, which Django keys itself. The
    username a competing writer takes after the uniqueness check is
    ``test_register_over_a_raced_client_keyed_account_is_the_constraint_envelope``.
    """
    schema = _client_keyed_register_schema(monkeypatch)
    with _client_keyed_user_table():
        _ = ClientKeyedUser._base_manager.bulk_create(
            [ClientKeyedUser(username="bob", password="kept-hash")],
        )
        res, updates = _register_alice(schema)
        accounts: dict[str, str] = dict(
            ClientKeyedUser._base_manager.values_list("username", "password"),
        )

    assert res.errors is None, res.errors
    assert updates == []
    assert json_at(res.data, "register", "errors") == []
    assert sorted(accounts) == ["alice", "bob"]
    assert accounts["bob"] == "kept-hash"
    assert ClientKeyedUser(password=accounts["alice"]).check_password("Zx9!kQ7#vLm2pR")


@pytest.mark.django_db(transaction=True)
def test_register_over_a_raced_client_keyed_account_is_the_constraint_envelope(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """An account a competing writer saves after the uniqueness check is never overwritten.

    The registration answers the ``constraint`` envelope and rolls back with the
    competing account, whose password hash is never replaced by the registrant's, and
    no UPDATE runs. The free username is
    ``test_register_over_a_client_keyed_user_model_never_overwrites_an_account``.
    """
    schema = _client_keyed_register_schema(monkeypatch)
    seen: list[object] = []

    def _insert_competing_account(instance: ClientKeyedUser, **_kwargs: object) -> None:
        seen.append(instance.username)
        _ = ClientKeyedUser._base_manager.bulk_create(
            [ClientKeyedUser(username="alice", password="competing-hash")],
        )

    with _client_keyed_user_table():
        _ = ClientKeyedUser._base_manager.bulk_create(
            [ClientKeyedUser(username="bob", password="kept-hash")],
        )
        pre_save.connect(
            _insert_competing_account,
            sender=ClientKeyedUser,
            weak=False,
            dispatch_uid=_COMPETING_ACCOUNT_DISPATCH_UID,
        )
        try:
            res, updates = _register_alice(schema)
        finally:
            _ = pre_save.disconnect(
                sender=ClientKeyedUser,
                dispatch_uid=_COMPETING_ACCOUNT_DISPATCH_UID,
            )
        accounts = dict(ClientKeyedUser._base_manager.values_list("username", "password"))

    assert res.errors is None, res.errors
    assert updates == []
    assert json_at(res.data, "register", "errors") == [
        {
            "field": "__all__",
            "messages": ["A database constraint was violated."],
            "codes": ["constraint"],
            "path": [],
        },
    ]
    assert seen == ["alice"]
    assert accounts == {"bob": "kept-hash"}


def test_derive_register_fields_rejects_privilege_fields() -> None:
    """A custom model cannot turn ``is_staff`` into public registration input."""
    model = _privilege_required_user()
    with pytest.raises(ConfigurationError, match=_PROTECTED_FIELD_REJECT):
        derive_register_fields(model)


@pytest.mark.parametrize(
    ("required_fields", "message"),
    [
        (
            [["email"]],
            (
                "register_mutation() needs every PrivilegeRequiredUser.REQUIRED_FIELDS entry to "
                "be a field name string; got ['email']."
            ),
        ),
        (
            ["email", 3],
            (
                "register_mutation() needs every PrivilegeRequiredUser.REQUIRED_FIELDS entry to "
                "be a field name string; got 3."
            ),
        ),
        (
            "email",
            (
                "register_mutation() needs PrivilegeRequiredUser.REQUIRED_FIELDS to be a list or "
                "tuple; got 'email'."
            ),
        ),
        (
            None,
            (
                "register_mutation() needs PrivilegeRequiredUser.REQUIRED_FIELDS to be a list or "
                "tuple; got None."
            ),
        ),
        (
            {"email"},
            (
                "register_mutation() needs PrivilegeRequiredUser.REQUIRED_FIELDS to be a list or "
                "tuple; got {'email'}."
            ),
        ),
    ],
    ids=[
        "unhashable-entry",
        "int-entry",
        "required-is-str",
        "required-is-none",
        "required-is-set",
    ],
)
def test_derive_register_fields_rejects_a_malformed_declaration(
    required_fields: object,
    message: str,
) -> None:
    """A non-string entry or a ``REQUIRED_FIELDS`` that is no list or tuple is refused, typed.

    Django checks neither type when the model class is built (its ``auth.E001``
    system check requires a list or tuple), so the reject names the model and the
    offending value before any name is validated.
    """
    model = _privilege_required_user(required_fields)
    with pytest.raises(ConfigurationError) as exc:
        derive_register_fields(model)
    assert str(exc.value) == message


def test_register_mutation_rejects_a_protected_required_field_at_the_factory_call(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The protected-field reject fires at ``register_mutation()``, not only in the helper.

    ``derive_register_fields`` is reached from the rider synthesis, so the
    consumer-facing factory call is where a privilege-exposing ``REQUIRED_FIELDS``
    is actually refused - before any bind, any input materialization, or any
    finalize. Pinned at the factory as well as at the helper because the two can
    regress independently: a synthesis that stopped calling the helper would
    leave the helper-level row green.
    """
    user_model = _privilege_required_user()
    monkeypatch.setattr(auth_mutations, "get_user_model", lambda: user_model)
    with pytest.raises(ConfigurationError, match=_PROTECTED_FIELD_REJECT):
        register_mutation()


def test_derive_register_fields_rejects_unknown_names_via_editable_input_fields() -> None:
    """Unknown / non-editable names delegate to the standard narrowing reject.

    A ``REQUIRED_FIELDS`` entry naming no column is a malformed user model no
    fakeshop user can declare; it alone drives
    ``django_strawberry_framework/auth/mutations.py::derive_register_fields`` into
    the unknown-name raise of its ``editable_input_fields`` delegation.
    """

    class BrokenRequiredUser(djmodels.Model):
        handle: _Char = djmodels.CharField(max_length=50)
        password: _Char = djmodels.CharField(max_length=128)

        USERNAME_FIELD = "handle"
        REQUIRED_FIELDS = ("no_such_column",)

        class Meta:
            app_label = _unique_app_label()

    with pytest.raises(ConfigurationError, match=r"\['no_such_column'\]"):
        # basedpyright: the model whose REQUIRED_FIELDS names no column is the hostile input under
        # test; derive_register_fields types the parameter as type[AbstractBaseUser]
        derive_register_fields(BrokenRequiredUser)  # pyright: ignore[reportArgumentType]


def test_exclusion_seam_captures_password_and_preserves_the_provided_marker() -> None:
    """The password capture seam: value captured, marker preserved, attr never constructed."""

    @strawberry.input
    class ProbeRegisterInput:
        username: str
        password: str

    data = ProbeRegisterInput(username="seam_probe", password="raw-secret")
    assert has_object_definition(ProbeRegisterInput)
    specs, model_fields = mutation_input_field_specs(
        ProbeRegisterInput,
        editable_input_fields(User, operation_kind=CREATE),
        excluded_attrs={"password"},
    )
    assert {spec.input_attr: spec.kind for spec in specs}["password"] == EXCLUDED
    decoded = _model_decode_step(
        User,
        data,
        info=unread_info(),
        instance=None,
        specs=specs,
        model_fields=model_fields,
    )
    # The decode succeeded (no field errors) and carried the captured excluded values.
    assert not isinstance(decoded, StepFailure)
    assert len(decoded) == 4
    target, m2m_assignments, exclude, excluded_values = decoded
    # The raw value was captured out of the constructed attrs...
    assert excluded_values == {"password": "raw-secret"}
    # ...never reaching the model instance (a fresh User carries the empty default)...
    assert isinstance(target, User)
    assert target.password == ""
    assert target.username == "seam_probe"
    assert m2m_assignments == []
    # ...while the exclude calculation still counts ``password`` as PROVIDED
    # (an unprovided column like ``email`` is excluded; ``password`` is not).
    assert "password" not in exclude.fields
    assert "password" not in exclude.checks
    assert "email" in exclude.fields
    assert "email" in exclude.checks


def test_model_decode_step_without_exclusion_captures_no_excluded_values() -> None:
    """A bind with no ``EXCLUDED`` spec decodes with empty ``excluded_values``."""

    @strawberry.input
    class ProbeInput:
        username: str

    input_cls = ProbeInput
    assert has_object_definition(input_cls)
    specs, model_fields = mutation_input_field_specs(
        input_cls,
        editable_input_fields(User, operation_kind=CREATE),
    )
    decoded = _model_decode_step(
        User,
        ProbeInput(username="plain"),
        info=unread_info(),
        instance=None,
        specs=specs,
        model_fields=model_fields,
    )
    assert not isinstance(decoded, StepFailure)
    assert decoded[3] == {}


def _register_rider() -> type[DjangoMutation]:
    """Bind a register-only schema and return the real ``Register`` rider it synthesized."""
    _declare_user_type()

    @strawberry.type
    class Mutation:
        register = register_mutation()

    _finalize_schema(Mutation)
    rider = _declared_auth_surface("register")
    assert rider is not None
    assert issubclass(rider, DjangoMutation)
    return rider


def test_register_rider_names_the_register_entry() -> None:
    """The rider inherits ``resolve_sync`` and points it at the password-aware entry."""
    rider = _register_rider()
    assert "resolve_sync" not in vars(rider)
    entry = object_result(import_string, rider._resolver_entry)
    assert entry is auth_mutations.resolve_register_sync


def test_register_with_explicit_none_password_returns_null_field_error() -> None:
    """An explicit null password on register is rejected with field-keyed null error."""
    rider = _register_rider()

    @strawberry.input
    class _RegisterInput:
        username: str
        email: str
        password: str | None = None

    data = _RegisterInput(username="testuser", email="u@example.com", password=None)
    failure = _model_decode_step(
        User,
        data,
        info=unread_info(),
        instance=None,
        specs=rider._input_field_specs,
        model_fields=rider._model_fields_by_attr,
    )
    assert isinstance(failure, StepFailure)
    errors = failure.errors
    assert len(errors) == 1
    assert errors[0].field == "password"
    assert errors[0].codes == ["null"]


#: The register bind's ``password`` spec, as an unconverted schema publishes it.
_PASSWORD_SPECS = (
    InputFieldSpec(
        input_attr="password",
        graphql_name="password",
        target_name="password",
        kind=EXCLUDED,
    ),
)


def test_register_write_step_none_password_defense_in_depth() -> None:
    """_register_write_step safely rejects None password without crashing validate_password."""
    user = User(username="testuser")
    decoded = _ModelDecoded(
        user,
        [],
        CleanExcludes(fields=[], checks=[]),
        {},
    )
    failure = _register_write_step(DjangoMutation, None, decoded, specs=_PASSWORD_SPECS)
    assert isinstance(failure, StepFailure)
    errors = failure.errors
    assert len(errors) == 1
    assert errors[0].field == "password"
    assert errors[0].codes == ["null"]


def test_decode_with_unset_password_captures_no_excluded_value() -> None:
    """An omitted ``password`` is absent from ``excluded_values``; the row still decodes."""
    rider = _register_rider()

    @strawberry.input
    class _RegisterInput:
        username: str
        email: str
        password: str | UnsetType = UNSET

    data = _RegisterInput(username="testuser", email="u@example.com", password=UNSET)
    decoded = _model_decode_step(
        User,
        data,
        info=unread_info(),
        instance=None,
        specs=rider._input_field_specs,
        model_fields=rider._model_fields_by_attr,
    )
    assert not isinstance(decoded, StepFailure)
    user = decoded.target
    assert isinstance(user, User)
    assert user.username == "testuser"
    assert decoded.excluded_values == {}


@pytest.mark.parametrize(
    "bad_password",
    [
        123,
        45.6,
        True,
        False,
        ["secret"],
        {"pass": "word"},
        object(),
    ],
    ids=[
        "int",
        "float",
        "true",
        "false",
        "list",
        "dict",
        "object",
    ],
)
def test_register_write_step_non_str_password_defense_in_depth(bad_password: object) -> None:
    """_register_write_step safely rejects non-string password with an invalid field error."""
    user = User(username="testuser")
    decoded = _ModelDecoded(
        user,
        [],
        CleanExcludes(fields=[], checks=[]),
        {"password": bad_password},
    )
    failure = _register_write_step(DjangoMutation, None, decoded, specs=_PASSWORD_SPECS)
    assert isinstance(failure, StepFailure)
    errors = failure.errors
    assert len(errors) == 1
    assert errors[0].field == "password"
    assert errors[0].codes == ["invalid"]
    assert "Invalid password" in errors[0].messages[0]


@pytest.mark.django_db
def test_register_full_clean_errors_key_to_the_input_fields_sent(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A register ``full_clean()`` error keys to the ``RegisterInput`` field the client sent.

    A user model whose ``REQUIRED_FIELDS`` names ``first_name`` exposes it as
    ``firstName``. An over-long value fails the model's own ``max_length`` check in the
    shared model tail, and the error comes back as ``firstName``, never the model field
    name ``first_name``; the password error keys to ``password`` by the same rule.
    """
    monkeypatch.setattr(User, "REQUIRED_FIELDS", ["email", "first_name"])
    _declare_user_type()

    @strawberry.type
    class Mutation:
        register = register_mutation(permission_classes=[AllowAll])

    schema = _finalize_schema(Mutation)
    query = (
        "mutation($d: RegisterInput!){ register(data: $d){ node{ username } "
        "errors{ field path codes } } }"
    )
    too_long = schema.execute_sync(
        query,
        variable_values={
            "d": {
                "username": "keyed_first_name",
                "email": "keyed@example.com",
                "firstName": "x" * 200,
                "password": "S0me-long-pass-phrase-9",
            },
        },
    )
    assert too_long.errors is None, too_long.errors
    assert too_long.data is not None
    assert too_long.data["register"] == {
        "node": None,
        "errors": [{"field": "firstName", "path": ["firstName"], "codes": ["max_length"]}],
    }
    weak = schema.execute_sync(
        query,
        variable_values={
            "d": {
                "username": "keyed_password",
                "email": "keyed@example.com",
                "firstName": "ok",
                "password": "1",
            },
        },
    )
    assert weak.errors is None, weak.errors
    assert weak.data is not None
    assert [json_at(error, "field") for error in json_list(weak.data, "register", "errors")] == [
        "password",
    ]
    assert not User.objects.filter(username__startswith="keyed_").exists()


# ===========================================================================
# Login persistence-safe across Django and Channels HTTP
# ===========================================================================
#
# These package tests own the login rows a live fakeshop `/graphql/` request
# cannot show: the exception object, chained cause and request state a session-store
# failure leaves, the one justified payload-construction mock, ``user.backend``
# stripping, the WebSocket login rejection, and the real Channels HTTP round trip +
# rotation branches. Backend order, inactive-via-custom-backend, crash-propagates,
# weird credentials, password leak, Django-HTTP signal compensation, and the four
# Django HTTP rotation branches live in ``examples/fakeshop/test_query/test_auth_api.py``.

_BACKEND_MODULE = "tests.auth.test_mutations"
_MODEL_BACKEND = "django.contrib.auth.backends.ModelBackend"

_LOGIN_VAR_Q = (
    "mutation($u: String!, $p: String!){ login(username: $u, password: $p){ "
    "node{ username } errors{ field messages } } }"
)


class _CountingModelBackend(ModelBackend):
    """A real ``ModelBackend`` that counts its ``authenticate`` calls (WS-reject probe)."""

    calls = 0

    @override
    def authenticate(
        self,
        request: HttpRequest | None,
        username: str | None = None,
        password: str | None = None,
        **kwargs: object,
    ) -> AbstractBaseUser | None:
        type(self).calls += 1
        return super().authenticate(request, username=username, password=password, **kwargs)


class _AllowInactiveBackend:
    """A custom backend that honors an inactive user (no framework ``is_active`` rule)."""

    def authenticate(
        self,
        _request: HttpRequest | None,
        username: str | None = None,
        password: str | None = None,
        **_kwargs: object,
    ) -> AbstractBaseUser | None:
        user = get_user_model().objects.filter(username=username).first()
        if user is not None and user.check_password(password):
            return user
        return None

    def get_user(self, user_id: object) -> AbstractBaseUser | None:
        return get_user_model().objects.filter(pk=user_id).first()


class _CycleCreateRaises(DBSessionStore):
    """A real DB session store whose ``create`` raises (session cycle/flush outage)."""

    @override
    def create(self) -> NoReturn:
        raise OSError("session store create failed")


class _ExplicitSaveRaises(DBSessionStore):
    """A real DB store whose UPDATE ``save`` raises but ``create`` (must_create) works.

    ``cycle_key`` uses ``save(must_create=True)`` (permitted here); the resolver's
    explicit ``request.session.save()`` uses ``save(must_create=False)`` (rejected),
    isolating the explicit-save failure row from the cycle row.
    """

    @override
    def save(self, must_create: bool = False) -> None:
        if not must_create:
            raise OSError("explicit session save failed")
        return super().save(must_create=must_create)


class _DeleteRaises(DBSessionStore):
    """A real DB store whose ``delete`` raises (compensation ``flush`` fails)."""

    @override
    def delete(self, session_key: str | None = None) -> NoReturn:
        raise OSError("session delete failed")


class _DeleteCancelled(DBSessionStore):
    """A real DB store whose cleanup delete is cancelled after establishment fails."""

    @override
    def delete(self, session_key: str | None = None) -> NoReturn:
        raise asyncio.CancelledError("session delete cancelled")


def _request_with_store(store: SessionBase) -> HttpRequest:
    """Build a Django request over ``store`` with an anonymous actor."""
    request = RequestFactory().post("/graphql/")
    request.session = store
    request.user = AnonymousUser()
    return request


def _login_exec(
    schema: strawberry.Schema,
    request: HttpRequest,
    *,
    username: str = "staff_1",
    password: str = TEST_USER_PASSWORD,
) -> ExecutionResult:
    return schema.execute_sync(
        _LOGIN_VAR_Q,
        variable_values={"u": username, "p": password},
        context_value=request,
    )


@contextlib.contextmanager
def _raising_receiver(signal: Signal, message: str) -> Generator[None, None, None]:
    """Connect a real ``signal`` receiver that raises ``RuntimeError(message)`` in the block."""

    def _boom(sender: object, **_kwargs: object) -> NoReturn:
        del sender  # Django's Signal.send passes sender= by keyword; the receiver only raises
        raise RuntimeError(message)

    signal.connect(_boom)
    try:
        yield
    finally:
        signal.disconnect(_boom)


def _raising_login_receiver() -> contextlib.AbstractContextManager[None]:
    """Connect a real ``user_logged_in`` receiver that raises after the auth keys write."""
    return _raising_receiver(auth_signals.user_logged_in, "login-signal boom")


def _assert_login_fully_compensated(request: HttpRequest) -> None:
    """Assert a failed login left NO trace: anonymous actor, no auth key, no durable row.

    The full compensation triple the fail-closed Django-HTTP login rows share: the
    local actor is anonymous, the in-memory ``SESSION_KEY`` auth key is cleared, and
    the durable ``Session`` row (a cycled/rotated empty row included) was deleted.
    """
    assert not request.user.is_authenticated
    assert SESSION_KEY not in request.session
    assert Session.objects.count() == 0


# --- Failure-injection rows (Django HTTP) --------------------------------------


@pytest.mark.django_db
def test_login_payload_construction_failure_is_execution_error_session_untouched(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The one justified mock: a payload build after authenticate never mutates the session."""
    create_users(1)

    schema = _login_logout_schema()

    def _boom(*_args: object, **_kwargs: object) -> NoReturn:
        raise RuntimeError("payload construction boom")

    monkeypatch.setattr(_declared_holder("login"), "_payload_cls", _boom)
    request = _request_with_store(DBSessionStore())
    res = _login_exec(schema, request)
    assert res.errors is not None
    # authenticate ran (valid creds), but the pre-mutation build failure means no login.
    _assert_login_fully_compensated(request)


@override_settings(
    AUTHENTICATION_BACKENDS=[
        _MODEL_BACKEND,
        f"{_BACKEND_MODULE}.{_AllowInactiveBackend.__name__}",
    ],
)
@pytest.mark.django_db
def test_login_backend_selection_failure_compensates(monkeypatch: pytest.MonkeyPatch) -> None:
    """Multi-backend + a stripped ``user.backend`` -> login-time ``ValueError`` + compensation.

    ``authenticate`` always annotates ``user.backend``; the annotation is removed
    test-side (real-object manipulation) after a REAL authenticate so
    ``_get_backend_from_user`` raises. The cycle already persisted an empty row; the
    compensating flush deletes it and the actor stays anonymous.
    """
    create_users(1)
    real_authenticate = auth.authenticate

    def _strip_backend(request: HttpRequest | None, **kwargs: object) -> AbstractBaseUser | None:
        user = real_authenticate(request, **kwargs)
        if user is not None and hasattr(user, "backend"):
            del user.backend
        return user

    monkeypatch.setattr(auth, "authenticate", _strip_backend)
    schema = _login_logout_schema()
    request = _request_with_store(DBSessionStore())
    res = _login_exec(schema, request)
    assert res.errors is not None
    assert not request.user.is_authenticated
    assert Session.objects.count() == 0  # the cycled empty row was flushed


@pytest.mark.django_db
def test_login_session_cycle_failure_keeps_actor_anonymous_and_surfaces_original() -> None:
    """A session-store outage during rotation -> no success, actor anonymous, error observable."""
    create_users(1)
    schema = _login_logout_schema()
    request = _request_with_store(_CycleCreateRaises())
    res = _login_exec(schema, request)
    assert res.errors is not None
    assert isinstance(res.errors[0].original_error, OSError)
    assert "create failed" in str(res.errors[0].original_error)
    assert not request.user.is_authenticated
    assert Session.objects.count() == 0


@pytest.mark.django_db
def test_login_explicit_save_failure_compensates() -> None:
    """The explicit in-resolver ``save`` failing -> compensation, no candidate actor remains."""
    create_users(1)
    schema = _login_logout_schema()
    request = _request_with_store(_ExplicitSaveRaises())
    res = _login_exec(schema, request)
    assert res.errors is not None
    _assert_login_fully_compensated(request)


@pytest.mark.django_db
def test_login_cleanup_failure_retains_primary_and_chains_cleanup() -> None:
    """A raising signal (primary) plus a raising ``delete`` (cleanup) retains the primary.

    The cleanup failure is chained onto it.
    """
    create_users(1)
    schema = _login_logout_schema()
    request = _request_with_store(_DeleteRaises())
    with _raising_login_receiver():
        res = _login_exec(schema, request)
    assert res.errors is not None
    primary = res.errors[0].original_error
    assert isinstance(primary, RuntimeError)
    assert "login-signal boom" in str(primary)  # the establishment failure is retained
    assert isinstance(primary.__context__, OSError)  # cleanup chained via PEP 3134
    assert "delete failed" in str(primary.__context__)


@pytest.mark.django_db
def test_login_cleanup_cancellation_propagates_with_the_primary_as_context() -> None:
    """A cancellation during compensation propagates; the establishment failure rides as context."""
    create_users(1)
    user = get_user_model().objects.get(username="staff_1")
    user.backend = _MODEL_BACKEND
    request = _request_with_store(_DeleteCancelled())
    with (
        _raising_login_receiver(),
        pytest.raises(asyncio.CancelledError, match="delete cancelled") as excinfo,
    ):
        auth_mutations._django_http_login_establish(request, user)
    primary = excinfo.value.__context__
    assert isinstance(primary, RuntimeError)
    assert "login-signal boom" in str(primary)


# --- Both actor accessors of a request the authentication middleware prepared ---


def _signed_in_request(store: SessionBase) -> HttpRequest:
    """Build ``staff_1``'s request as ``AuthenticationMiddleware`` leaves it, both accessors set."""
    user = get_user_model().objects.get(username="staff_1")
    request = _establish_authenticated_django_session(user, store)
    AuthenticationMiddleware(lambda _request: HttpResponse()).process_request(request)
    return request


@pytest.mark.django_db(transaction=True)
async def test_a_failed_login_leaves_both_accessors_on_one_actor_object() -> None:
    """``request.user`` and ``request.auser()`` answer one object, which no response shows.

    What the two answer after a login or logout is live in
    ``test_auth_api.py::test_both_actor_accessors_answer_the_actor_a_mutation_leaves``, and
    that both are anonymous once one fails in
    ``test_auth_api.py::test_async_session_delete_failure_leaves_both_actor_accessors_anonymous``.
    """
    await _acreate_users(1)
    schema = await database_sync_to_async(_login_logout_schema)()
    request = await database_sync_to_async(_signed_in_request)(DBSessionStore())
    with _raising_login_receiver():
        res = await database_sync_to_async(_login_exec)(schema, request)
    assert res.errors is not None
    assert await request.auser() is request.user


@pytest.mark.django_db
def test_failed_login_adds_no_async_accessor_to_a_request_without_one() -> None:
    """A request with ``user`` alone, as a test builds it, keeps ``user`` alone."""
    create_users(1)
    schema = _login_logout_schema()
    request = _request_with_store(_ExplicitSaveRaises())
    res = _login_exec(schema, request)
    assert res.errors is not None
    assert isinstance(request.user, AnonymousUser)
    assert not hasattr(request, "auser")


@pytest.mark.django_db
def test_login_and_logout_add_no_accessor_to_a_request_without_one() -> None:
    """A request no authentication middleware prepared gets neither accessor, as in Django."""
    create_users(1)
    schema = _login_logout_schema()
    request = _request_with_store(DBSessionStore())
    del request.user
    login_res = _login_exec(schema, request)
    assert login_res.errors is None
    assert SESSION_KEY in request.session
    assert not {"user", "auser"} & vars(request).keys()
    logout_res = schema.execute_sync(_LOGOUT_Q, context_value=request)
    assert logout_res.errors is None
    assert SESSION_KEY not in request.session
    assert not {"user", "auser"} & vars(request).keys()


# --- WebSocket login rejection (before authenticate) --------------------------


class _StubContext:
    def __init__(self, request: object) -> None:
        self.request = request


@override_settings(AUTHENTICATION_BACKENDS=[f"{_BACKEND_MODULE}._CountingModelBackend"])
@pytest.mark.django_db
def test_websocket_login_is_rejected_before_authenticate_is_called() -> None:
    """A WebSocket login raises the actionable error BEFORE any ``authenticate`` call."""
    create_users(1)
    _CountingModelBackend.calls = 0
    _login_logout_schema()
    holder = _declared_holder("login")
    adapter = _channels_adapter("websocket")
    with pytest.raises(ConfigurationError, match="WebSocket"):
        auth_mutations._login_resolve_body(
            holder,
            make_info(context=_StubContext(adapter)),
            username="staff_1",
            password=TEST_USER_PASSWORD,
        )
    assert _CountingModelBackend.calls == 0


# --- Channels HTTP round trip + rotation (real HttpCommunicator) --------------

_CH_LOGIN = (
    "mutation($u: String!, $p: String!){ login(username: $u, password: $p){ "
    "node{ username } errors{ field } } }"
)
_CH_ME = "{ me{ username } }"


def _auth_router_schema() -> strawberry.Schema:
    """Declare UserT + login/logout/me and return a finalized DjangoSchema (Query carries ``me``).

    The ``me`` field is built here (per call, inside the test's cleared registry) and
    seamed into ``_login_logout_schema`` via ``query_type`` so the shared UserT
    declaration + login/logout Mutation + finalize are not re-spelled.
    """

    @strawberry.type
    class Query:
        me = current_user()

    return _login_logout_schema(query_type=Query)


def _channels_router(schema: strawberry.Schema) -> ProtocolTypeRouter:
    """Compose GraphQL on BOTH Channels protocols - this suite's own transport harness.

    The package's ``DjangoGraphQLProtocolRouter`` hands HTTP to the consumer's own
    Django ASGI application (spec-046 Decision 2), so it serves GraphQL over
    WebSocket only and cannot be the harness for a Channels-HTTP auth round trip.

    The Channels-HTTP auth surface is still shipped: ``auth/sessions.py``'s
    ``Transport.CHANNELS_HTTP`` arm serves any consumer mounting Strawberry's
    ``GraphQLHTTPConsumer`` themselves - the shape composed here - so every
    assertion below tests the shipped surface through this file's harness.
    """
    graphql_path = r"^graphql/?$"
    return ProtocolTypeRouter(
        {
            "http": AuthMiddlewareStack(
                URLRouter(
                    # basedpyright: django-stubs' ``re_path`` has no overload taking an ASGI application:
                    # Channels' documented ``re_path`` routing idiom
                    [re_path(graphql_path, GraphQLHTTPConsumer.as_asgi(schema=schema))],  # pyright: ignore[reportCallIssue, reportArgumentType, reportUnknownArgumentType]
                ),
            ),
            "websocket": AllowedHostsOriginValidator(
                AuthMiddlewareStack(
                    URLRouter(
                        # basedpyright: django-stubs' ``re_path`` has no overload taking an ASGI application:
                        # Channels' documented ``re_path`` routing idiom
                        [re_path(graphql_path, GraphQLWSConsumer.as_asgi(schema=schema))],  # pyright: ignore[reportCallIssue, reportArgumentType, reportUnknownArgumentType]
                    ),
                ),
            ),
        },
    )


class _ChResponse(TypedDict):
    """A Channels HTTP communicator answer, with the ``status`` and ``body`` it always carries."""

    status: int
    body: bytes
    headers: NotRequired[Iterable[tuple[bytes, bytes]]]


async def _ch_post(
    router: ProtocolTypeRouter,
    query: str,
    variables: dict[str, object] | None = None,
    cookie: str | None = None,
) -> _ChResponse:
    body = json.dumps({"query": query, "variables": variables or {}}).encode()
    headers = [
        (b"content-type", b"application/json"),
        (b"content-length", str(len(body)).encode()),
        (b"host", b"testserver"),
    ]
    if cookie is not None:
        headers.append((b"cookie", cookie.encode()))
    communicator = HttpCommunicator(router, "POST", "/graphql", body=body, headers=headers)
    response = await communicator.get_response(timeout=10)
    # ``get_response`` always returns the ASGI start message's status plus the joined body.
    assert "status" in response
    assert "body" in response
    answer: _ChResponse = {"status": response["status"], "body": response["body"]}
    if "headers" in response:
        answer["headers"] = response["headers"]
    return answer


def _set_cookie(response: _ChResponse) -> str | None:
    assert "headers" in response
    for name, value in response["headers"]:
        if name.lower() == b"set-cookie":
            return value.decode().split(";")[0]
    return None


def _cookie_key(cookie: str | None) -> str:
    assert cookie is not None
    return cookie.split("=", 1)[1]


def _setting_str(name: str) -> str:
    """Return the Django setting ``name``, asserting it is a ``str`` (django-stubs types it ``Any``)."""
    value = read_attr(settings, name)
    assert isinstance(value, str), value
    return value


def _open_store(key: str | None = None) -> SessionBase:
    store_class = read_attr(
        importlib.import_module(_setting_str("SESSION_ENGINE")),
        "SessionStore",
    )
    assert isinstance(store_class, type)
    assert issubclass(store_class, SessionBase)
    return store_class(key)


def _seed_session(**data: object) -> str | None:
    store = _open_store()
    for key, value in data.items():
        store[key] = value
    store.save()
    return store.session_key


def _read_session(key: str | None, field: str) -> object:
    return _open_store(key).get(field)


def _write_session(key: str, **data: object) -> None:
    store = _open_store(key)
    for name, value in data.items():
        store[name] = value
    store.save()


def _change_password(username: str, password: str) -> None:
    user = get_user_model().objects.get(username=username)
    user.set_password(password)
    user.save()


@pytest.mark.django_db(transaction=True)
async def test_channels_http_login_round_trip_sets_cookie_keys_and_authenticates() -> None:
    """A real Channels ``HttpCommunicator`` login: Set-Cookie, stored keys/backend, authed follow-up."""
    await _acreate_users(1)
    router = _channels_router(_auth_router_schema())
    resp = await _ch_post(router, _CH_LOGIN, {"u": "staff_1", "p": TEST_USER_PASSWORD})
    assert resp["status"] == 200
    body = json_object(json_loads(resp["body"]))
    assert body.get("errors") is None, body
    assert json_at(body, "data", "login", "node") == {"username": "staff_1"}
    cookie = _set_cookie(resp)
    assert cookie is not None
    assert cookie.startswith(f"{_setting_str('SESSION_COOKIE_NAME')}=")
    key = _cookie_key(cookie)
    stored_pk = await database_sync_to_async(_read_session)(key, SESSION_KEY)
    stored_backend = await database_sync_to_async(_read_session)(key, BACKEND_SESSION_KEY)
    assert stored_pk is not None
    assert stored_backend == _MODEL_BACKEND
    follow_up = await _ch_post(router, _CH_ME, cookie=cookie)
    assert json.loads(follow_up["body"])["data"]["me"] == {"username": "staff_1"}


@pytest.mark.django_db(transaction=True)
async def test_channels_http_login_anon_to_auth_cycles_key_and_preserves_data() -> None:
    """Rotation branch 1 (Channels HTTP): cycle the key, keep anonymous data."""
    await _acreate_users(1)
    router = _channels_router(_auth_router_schema())
    anon_key = await database_sync_to_async(_seed_session)(cart=["item-1"])
    cookie = f"{_setting_str('SESSION_COOKIE_NAME')}={anon_key}"
    resp = await _ch_post(
        router,
        _CH_LOGIN,
        {"u": "staff_1", "p": TEST_USER_PASSWORD},
        cookie=cookie,
    )
    new_key = _cookie_key(_set_cookie(resp))
    assert new_key != anon_key
    assert await database_sync_to_async(_read_session)(new_key, "cart") == ["item-1"]
    assert await database_sync_to_async(_read_session)(new_key, SESSION_KEY) is not None


@pytest.mark.django_db(transaction=True)
async def test_channels_http_login_as_different_user_flushes_old_data() -> None:
    """Rotation branch 2 (Channels HTTP): a different user flushes old data + new key."""
    await _acreate_users(1)
    router = _channels_router(_auth_router_schema())
    r1 = await _ch_post(router, _CH_LOGIN, {"u": "staff_1", "p": TEST_USER_PASSWORD})
    cookie_a = _set_cookie(r1)
    key_a = _cookie_key(cookie_a)
    await database_sync_to_async(_write_session)(key_a, scratch="staff-1-data")
    r2 = await _ch_post(
        router,
        _CH_LOGIN,
        {"u": "regular_1", "p": TEST_USER_PASSWORD},
        cookie=cookie_a,
    )
    key_b = _cookie_key(_set_cookie(r2))
    assert key_b != key_a
    assert await database_sync_to_async(_read_session)(key_b, "scratch") is None


@pytest.mark.django_db(transaction=True)
async def test_channels_http_relogin_same_user_matching_hash_retains_key() -> None:
    """Rotation branch 3 (Channels HTTP): same user + matching auth hash keeps the key."""
    await _acreate_users(1)
    router = _channels_router(_auth_router_schema())
    r1 = await _ch_post(router, _CH_LOGIN, {"u": "staff_1", "p": TEST_USER_PASSWORD})
    cookie_a = _set_cookie(r1)
    key_a = _cookie_key(cookie_a)
    r2 = await _ch_post(
        router,
        _CH_LOGIN,
        {"u": "staff_1", "p": TEST_USER_PASSWORD},
        cookie=cookie_a,
    )
    assert _cookie_key(_set_cookie(r2)) == key_a


@pytest.mark.django_db(transaction=True)
async def test_channels_http_relogin_same_user_mismatched_hash_flushes_and_replaces() -> None:
    """Rotation branch 4 (Channels HTTP): same user + mismatched auth hash flush+replace."""
    await _acreate_users(1)
    router = _channels_router(_auth_router_schema())
    r1 = await _ch_post(router, _CH_LOGIN, {"u": "staff_1", "p": TEST_USER_PASSWORD})
    cookie_a = _set_cookie(r1)
    key_a = _cookie_key(cookie_a)
    await database_sync_to_async(_change_password)("staff_1", "correct-horse-9battery")
    r2 = await _ch_post(
        router,
        _CH_LOGIN,
        {"u": "staff_1", "p": "correct-horse-9battery"},
        cookie=cookie_a,
    )
    assert _cookie_key(_set_cookie(r2)) != key_a


# --- SyncGraphQLHTTPConsumer sync bridge (the async_to_sync arm) --------------


@pytest.mark.django_db(transaction=True)
def test_sync_channels_http_bridge_establishes_and_persists_the_session() -> None:
    """The ``transport is CHANNELS_HTTP`` arm of the SYNC body: one ``async_to_sync`` bridge.

    Drives ``_login_resolve_body`` directly over a Channels HTTP scope adapter (the
    directly-invoked Strawberry ``SyncGraphQLHTTPConsumer`` shape) under synchronous
    execution, so the sole ``async_to_sync(_channels_http_login_establish)`` hop runs.
    Asserts the success payload holds the authenticated user object, the scope actor is
    authenticated, and the session is DURABLY persisted (a ``Session`` row carrying both
    auth keys), per the transport contract's Channels persistence rule.
    """
    create_users(1)
    _login_logout_schema()
    holder = _declared_holder("login")
    adapter = _channels_adapter()
    payload = auth_mutations._login_resolve_body(
        holder,
        make_info(context=_StubContext(adapter)),
        username="staff_1",
        password=TEST_USER_PASSWORD,
    )
    assert isinstance(payload, _LoginPayload)
    assert payload.errors == []
    # the success payload holds the user object
    assert payload.node is not None
    assert payload.node.username == "staff_1"
    assert isinstance(adapter.scope["user"], AbstractBaseUser)
    assert adapter.scope["user"].is_authenticated
    session = adapter.scope["session"]
    assert isinstance(session, SessionBase)
    assert session[SESSION_KEY] is not None
    assert session[BACKEND_SESSION_KEY] == _MODEL_BACKEND
    stored = Session.objects.get(session_key=session.session_key)  # durable row exists
    decoded = stored.get_decoded()
    assert decoded[SESSION_KEY] == session[SESSION_KEY]
    assert decoded[BACKEND_SESSION_KEY] == _MODEL_BACKEND


# --- Channels HTTP login failure injection (fail closed) ----------------------


@pytest.mark.django_db(transaction=True)
async def test_channels_http_login_signal_failure_compensates_scope_and_durable() -> None:
    """The Channels twin of the login-signal row: a raising ``user_logged_in`` receiver.

    Drives ``_channels_http_login_establish`` directly over a Channels HTTP scope. The
    receiver fires inside ``channels.auth.login`` (after the rotated durable row
    exists), so establishment raises before the success payload. Compensation makes the
    scope actor anonymous and ``flush`` deletes the durable row; the original error
    surfaces (no false clean-state claim, no success).
    """
    await _acreate_users(1)
    user = await get_user_model().objects.aget(username="staff_1")
    store = DBSessionStore()
    adapter = _channels_adapter(store=store)
    with _raising_login_receiver(), pytest.raises(RuntimeError, match="login-signal boom"):
        await auth_mutations._channels_http_login_establish(adapter, store, user)
    assert isinstance(adapter.scope["user"], AnonymousUser)  # scope actor made anonymous
    assert await Session.objects.acount() == 0  # durable rotated row deleted
    assert not _scope_lock(adapter).locked()


@pytest.mark.django_db(transaction=True)
async def test_channels_http_login_cleanup_failure_retains_primary_and_chains_cleanup() -> None:
    """The Channels twin of the cleanup-failure row: establishment AND ``flush`` raise.

    A raising ``user_logged_in`` receiver (primary) plus a store whose ``delete`` raises
    (the compensating ``flush`` fails). The ORIGINAL establishment error is retained and
    the cleanup failure chains via ``__context__`` (PEP 3134) - never a false clean state.
    """
    await _acreate_users(1)
    user = await get_user_model().objects.aget(username="staff_1")
    store = _DeleteRaises()
    adapter = _channels_adapter(store=store)
    with (
        _raising_login_receiver(),
        pytest.raises(RuntimeError, match="login-signal boom") as excinfo,
    ):
        await auth_mutations._channels_http_login_establish(adapter, store, user)
    primary = excinfo.value
    assert isinstance(primary.__context__, OSError)  # cleanup chained via PEP 3134
    assert "session delete failed" in str(primary.__context__)


@pytest.mark.django_db(transaction=True)
async def test_channels_http_login_cleanup_cancellation_propagates_with_the_primary_as_context() -> (
    None
):
    """The native Channels compensation lets a cleanup-time cancellation out the same way."""
    await _acreate_users(1)
    user = await get_user_model().objects.aget(username="staff_1")
    store = _DeleteCancelled()
    adapter = _channels_adapter(store=store)
    with (
        _raising_login_receiver(),
        pytest.raises(asyncio.CancelledError) as excinfo,
    ):
        await auth_mutations._channels_http_login_establish(adapter, store, user)
    primary = excinfo.value.__context__
    assert isinstance(primary, RuntimeError)
    assert "login-signal boom" in str(primary)


@pytest.mark.django_db(transaction=True)
async def test_channels_http_login_cancelled_between_key_write_and_asave_compensates() -> None:
    """A ``CancelledError`` injected between the Channels key-write and ``asave``.

    Compensation must cover ``BaseException`` (not just ``Exception``) so a task
    cancellation landing after ``channels.auth.login`` wrote the rotated durable row
    but at the explicit ``asave`` still fails closed: the scope actor is reset to
    ``AnonymousUser`` and ``flush`` deletes the rotated row, and the
    ``CancelledError`` propagates (never swallowed, never a false clean state).
    """
    await _acreate_users(1)
    user = await get_user_model().objects.aget(username="staff_1")

    class _AsaveCancelled(DBSessionStore):
        """A real DB store whose explicit ``asave`` raises ``CancelledError``."""

        @override
        async def asave(self, must_create: bool = False) -> NoReturn:
            raise asyncio.CancelledError

    store = _AsaveCancelled()
    adapter = _channels_adapter(store=store)
    with pytest.raises(asyncio.CancelledError):
        await auth_mutations._channels_http_login_establish(adapter, store, user)
    assert isinstance(adapter.scope["user"], AnonymousUser)  # scope actor made anonymous
    assert await Session.objects.acount() == 0  # durable rotated row flushed


# --- A login cancelled while the worker thread runs it -------------------------


class _Hold:
    """A point the worker thread reaches and waits at until the test releases it."""

    def __init__(self) -> None:
        self.reached = threading.Event()
        self.released = threading.Event()

    def __call__(self) -> None:
        """Report the point as reached and wait for the release."""
        self.reached.set()
        assert self.released.wait(10)


async def _cancel_while_held(
    login: Coroutine[object, object, object],
    hold: _Hold,
    *,
    times: int = 1,
) -> asyncio.CancelledError:
    """Cancel ``login`` while the worker waits at ``hold``; return the error it raised.

    Returns once the worker, which is one thread, has run everything ``login`` left it.
    """

    async def _run() -> asyncio.CancelledError:
        with pytest.raises(asyncio.CancelledError) as excinfo:
            await login
        return excinfo.value

    async def _settle() -> None:
        for _ in range(10):
            await asyncio.sleep(0)

    task = asyncio.create_task(_run())
    try:
        assert await asyncio.to_thread(hold.reached.wait, 10)
        await _settle()
        for _ in range(times):
            assert task.cancel()
            await _settle()
    finally:
        hold.released.set()
    raised = await task
    await sync_to_async(int)()
    return raised


@contextlib.contextmanager
def _held_at(point: str) -> Generator[_Hold]:
    """Yield a ``_Hold`` the login reaches at ``point``.

    ``rotation`` is the first write to the session table, the new row of ``cycle_key`` or
    the delete of ``flush``; ``receiver`` is ``user_logged_in``; ``save`` is the write that
    stores the auth keys; ``delete`` is the first deleted row, the undo's own when the
    session was not stored before.
    """
    hold = _Hold()

    def _on_signal(sender: object, **_kwargs: object) -> None:
        del sender
        hold()

    def _on_write(sender: object, instance: Session, **_kwargs: object) -> None:
        del sender
        if (point == "save") == (SESSION_KEY in instance.get_decoded()):
            hold()

    if point == "receiver":
        auth_signals.user_logged_in.connect(_on_signal)
    if point in {"rotation", "save"}:
        pre_save.connect(_on_write, sender=Session)
    if point in {"rotation", "delete"}:
        pre_delete.connect(_on_signal, sender=Session)
    try:
        yield hold
    finally:
        hold.released.set()
        auth_signals.user_logged_in.disconnect(_on_signal)
        pre_save.disconnect(_on_write, sender=Session)
        pre_delete.disconnect(_on_signal, sender=Session)


def _login_target(transport: str, store: SessionBase, user: AbstractBaseUser | None) -> object:
    """Build the ``transport`` request a login runs over, with its session and its actor."""
    if transport == "channels":
        return _channels_adapter(store=store, user=user)
    request = _request_with_store(store)
    if user is not None:
        request.user = user
    return request


def _login_body(
    target: object,
    *,
    password: str = TEST_USER_PASSWORD,
) -> Coroutine[object, object, object]:
    """Return ``staff_1``'s login over ``target``, run by the native async body."""
    return auth_mutations._login_resolve_body_async(
        _declared_holder("login"),
        make_info(context=_StubContext(target)),
        username="staff_1",
        password=password,
    )


def _stored_session(user: AbstractBaseUser | None) -> DBSessionStore:
    """Return a saved session holding a cart, signed in as ``user`` when one is given."""
    store = DBSessionStore()
    store["cart"] = 1
    if user is not None:
        store[SESSION_KEY] = str(read_attr(user, "pk"))
        store[BACKEND_SESSION_KEY] = _MODEL_BACKEND
        store[HASH_SESSION_KEY] = user.get_session_auth_hash()
    store.save()
    return store


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("held", ["session insert", "signal receiver"])
async def test_channels_http_login_cancelled_inside_the_native_call_compensates(
    held: str,
) -> None:
    """A login cancelled while its worker thread runs leaves no actor, auth key or row."""
    await _acreate_users(1)
    user = await get_user_model().objects.aget(username="staff_1")
    store = DBSessionStore()
    adapter = _channels_adapter(store=store)
    with _held_at("rotation" if held == "session insert" else "receiver") as hold:
        await _cancel_while_held(
            auth_mutations._channels_http_login_establish(adapter, store, user),
            hold,
        )
    assert isinstance(adapter.scope["user"], AnonymousUser)
    assert SESSION_KEY not in store
    assert await Session.objects.acount() == 0
    assert not _scope_lock(adapter).locked()


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("password", [TEST_USER_PASSWORD, "wrong"])
async def test_async_django_http_login_cancelled_in_the_worker_compensates(
    password: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A cancelled login is undone once its worker ends; a refused one leaves the session alone."""
    await _acreate_users(1)
    await sync_to_async(_login_logout_schema)()
    hold = _Hold()
    real_authenticate = auth.authenticate

    def _held(request: HttpRequest | None, **kwargs: object) -> AbstractBaseUser | None:
        hold()
        return real_authenticate(request, **kwargs)

    monkeypatch.setattr(auth, "authenticate", _held)
    store = await sync_to_async(_stored_session)(None)
    request = _request_with_store(store)
    await _cancel_while_held(_login_body(request, password=password), hold)
    assert isinstance(request.user, AnonymousUser)
    assert SESSION_KEY not in store
    assert await Session.objects.acount() == (0 if password == TEST_USER_PASSWORD else 1)


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("transport", ["django", "channels"])
@pytest.mark.parametrize("held", ["rotation", "receiver", "save"])
@pytest.mark.parametrize("actor", [None, "regular_1"])
async def test_login_cancelled_over_a_stored_session_signs_nobody_in(
    transport: str,
    held: str,
    actor: str | None,
) -> None:
    """Cancelled in its rotation, receiver or save, a login ends anonymous and its session empty."""
    await _acreate_users(1)
    await sync_to_async(_login_logout_schema)()
    user = await get_user_model().objects.filter(username=actor).afirst()
    store = await sync_to_async(_stored_session)(user)
    target = _login_target(transport, store, user)
    with _held_at(held) as hold:
        await _cancel_while_held(_login_body(target), hold)
    assert isinstance(read_attr(target, "user"), AnonymousUser)
    assert store.is_empty()
    assert await Session.objects.acount() == 0


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("transport", ["django", "channels"])
@pytest.mark.parametrize("actor", [None, "regular_1"])
async def test_login_cancelled_before_the_worker_starts_it_changes_nothing(
    transport: str,
    actor: str | None,
) -> None:
    """A login still queued behind other work never runs, so its session stays as it was."""
    await _acreate_users(1)
    await sync_to_async(_login_logout_schema)()
    user = await get_user_model().objects.filter(username=actor).afirst()
    store = await sync_to_async(_stored_session)(user)
    before = dict(store.items())
    target = _login_target(transport, store, user)
    actor_before = read_attr(target, "user")
    hold = _Hold()
    other_work = asyncio.create_task(sync_to_async(hold)())
    await _cancel_while_held(_login_body(target), hold)
    await other_work
    assert read_attr(target, "user") is actor_before
    assert dict(store.items()) == before
    assert await Session.objects.filter(session_key=store.session_key).aexists()


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("transport", ["django", "channels"])
async def test_login_cancelled_twice_ends_after_its_undo(transport: str) -> None:
    """A second cancellation neither drops the undo nor ends the login before it."""
    await _acreate_users(1)
    await sync_to_async(_login_logout_schema)()
    store = DBSessionStore()
    target = _login_target(transport, store, None)
    ended_while_held: list[bool] = []

    async def _login() -> None:
        try:
            await _login_body(target)
        finally:
            ended_while_held.append(not hold.released.is_set())

    with _held_at("rotation") as hold:
        await _cancel_while_held(_login(), hold, times=2)
    assert ended_while_held == [False]
    assert isinstance(read_attr(target, "user"), AnonymousUser)
    assert store.is_empty()
    assert await Session.objects.acount() == 0


@pytest.mark.django_db(transaction=True)
async def test_channels_http_login_cancelled_during_the_undo_of_a_failure_raises_both() -> None:
    """The cancellation propagates once the undo has ended, with the failure as its context."""
    await _acreate_users(1)
    await sync_to_async(_login_logout_schema)()
    store = DBSessionStore()
    adapter = _channels_adapter(store=store)
    with _raising_login_receiver(), _held_at("delete") as hold:
        raised = await _cancel_while_held(_login_body(adapter), hold)
    assert isinstance(raised.__context__, RuntimeError)
    assert "login-signal boom" in str(raised.__context__)
    assert isinstance(adapter.scope["user"], AnonymousUser)
    assert await Session.objects.acount() == 0
    assert not _scope_lock(adapter).locked()


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("transport", ["django", "channels"])
async def test_cancelled_login_whose_undo_fails_raises_the_cancellation(transport: str) -> None:
    """The cancellation is raised, with the store's failure to delete the row as its context."""
    await _acreate_users(1)
    await sync_to_async(_login_logout_schema)()
    store = _DeleteRaises()
    target = _login_target(transport, store, None)
    with _held_at("receiver") as hold:
        raised = await _cancel_while_held(_login_body(target), hold)
    assert isinstance(raised.__context__, OSError)
    assert "session delete failed" in str(raised.__context__)
    assert isinstance(read_attr(target, "user"), AnonymousUser)
    assert SESSION_KEY not in store


@pytest.mark.django_db(transaction=True)
async def test_async_channels_http_wrong_password_is_failed_login_envelope_session_untouched() -> (
    None
):
    """The failed-auth arm of the native ASYNC body over a Channels HTTP scope.

    A wrong password through ``_login_resolve_body_async`` on a classified Channels HTTP
    scope returns the standard undifferentiated failed-login envelope BEFORE any session
    mutation - no durable row is written.
    """
    await _acreate_users(1)
    _login_logout_schema()
    holder = _declared_holder("login")
    adapter = _channels_adapter()
    payload = await auth_mutations._login_resolve_body_async(
        holder,
        make_info(context=_StubContext(adapter)),
        username="staff_1",
        password="not-the-password",
    )
    assert isinstance(payload, _LoginPayload)
    assert payload.node is None
    assert [(e.field, e.messages) for e in payload.errors] == [
        ("__all__", ["Incorrect username/password"]),
    ]
    assert isinstance(adapter.scope["user"], AnonymousUser)  # session untouched
    assert await Session.objects.acount() == 0


# --- Django HTTP: the session stays modified so the cookie is emitted ---------


@pytest.mark.django_db
def test_sync_django_http_login_leaves_session_modified_for_the_cookie() -> None:
    """``session.modified`` stays true after the resolver's explicit ``save``.

    The cookie consequence (``sessionid`` on the client) is live in
    ``examples/fakeshop/test_query/test_auth_api.py``; the flag itself is not a
    wire field.
    """
    create_users(1)
    schema = _login_logout_schema()
    request = _session_request()
    res = _login_exec(schema, request)
    assert res.errors is None, res.errors
    assert res.data is not None
    assert res.data["login"]["node"] == {"username": "staff_1"}
    assert request.session.modified is True


# ===========================================================================
# Logout durable and fail-closed on every supported transport
# ===========================================================================
#
# These package tests own the logout rows a live fakeshop `/graphql/` request
# cannot drive or show: the Channels HTTP round trip + anonymous residue flush (real
# HttpCommunicator), the real WebSocket server-side logout + reconnect-with-old-cookie
# invalidation, the signed-cookie WebSocket rejection before mutation, and the
# raising-receiver in-process verdicts (local-actor anonymization beside the surviving
# row). The Django HTTP authenticated/anonymous round trip, the raising-receiver wire
# verdicts and a failing ``SessionStore.delete`` live in
# ``examples/fakeshop/test_query/test_auth_api.py``.
#
# The logout document these rows send is `_LOGOUT_Q`, the same one the Django HTTP
# rows send: the transports differ, the document does not.


class _FlushRecordingStore(DBSessionStore):
    """A real DB store that counts ``flush`` calls (the signed-cookie WS reject probe)."""

    def __init__(self, *args: str | None, **kwargs: str | None) -> None:
        super().__init__(*args, **kwargs)
        self.flush_calls = 0

    @override
    def flush(self) -> None:
        self.flush_calls += 1
        return super().flush()


def _raising_logout_receiver() -> contextlib.AbstractContextManager[None]:
    """Connect a real ``user_logged_out`` receiver that raises before the flush."""
    return _raising_receiver(auth_signals.user_logged_out, "logout-signal boom")


def _session_row_exists(key: str | None) -> bool:
    return Session.objects.filter(session_key=key).exists()


def _logout_payload_cls() -> type:
    """Build the login/logout schema and return the bound ``LogoutPayload`` class."""
    _login_logout_schema()
    return mutation_resolvers.payload_cls_for(_declared_holder("logout"))


def _establish_authenticated_django_session(
    user: AbstractBaseUser,
    store: SessionBase,
) -> HttpRequest:
    """Log ``user`` into ``store`` on a real Django request (a durable authed row)."""
    request = RequestFactory().post("/graphql/")
    request.session = store
    request.user = AnonymousUser()
    login(request, user)
    request.session.save()
    return request


# --- Django HTTP failure injection (fail closed) ------------------------------


@pytest.mark.django_db
def test_django_logout_signal_failure_no_ok_and_actor_anonymized() -> None:
    """Logout row: a raising ``user_logged_out`` receiver -> no ok, actor anonymous.

    The receiver fires BEFORE ``flush``, so the durable row is NOT
    invalidated - and the resolver never falsely claims it was (no ok payload; the
    error propagates as a top-level GraphQL error).
    """
    create_users(1)
    schema = _login_logout_schema()
    user = get_user_model().objects.get(username="staff_1")
    request = _establish_authenticated_django_session(user, DBSessionStore())
    key = request.session.session_key
    assert _session_row_exists(key)
    with _raising_logout_receiver():
        res = schema.execute_sync(_LOGOUT_Q, context_value=request)
    assert res.errors is not None
    assert not request.user.is_authenticated  # local actor made anonymous
    assert _session_row_exists(key)  # signal preceded flush; no false invalidation


# --- Channels failure injection (fail closed) ---------------------------------


@pytest.mark.django_db(transaction=True)
async def test_channels_logout_flush_failure_no_ok_and_scope_anonymized() -> None:
    """The Channels twin: a ``delete`` outage -> no ok payload, scope actor anonymized."""
    await _acreate_users(1)
    payload_cls = await database_sync_to_async(_logout_payload_cls)()
    user = await get_user_model().objects.aget(username="staff_1")
    store = _DeleteRaises()

    def _seed(store: SessionBase) -> None:
        store["scratch"] = "durable"
        store.save()

    await database_sync_to_async(_seed)(store)
    adapter = _channels_adapter(store=store, user=user)
    with pytest.raises(OSError, match="delete failed"):
        await auth_mutations._channels_logout(adapter, payload_cls)
    assert isinstance(adapter.scope["user"], AnonymousUser)


@pytest.mark.django_db(transaction=True)
async def test_channels_logout_signal_failure_no_ok_and_scope_anonymized() -> None:
    """The Channels twin: a raising ``user_logged_out`` receiver -> no ok, scope actor anonymized."""
    await _acreate_users(1)
    payload_cls = await database_sync_to_async(_logout_payload_cls)()
    user = await get_user_model().objects.aget(username="staff_1")
    adapter = _channels_adapter(user=user)
    with _raising_logout_receiver(), pytest.raises(RuntimeError, match="logout-signal boom"):
        await auth_mutations._channels_logout(adapter, payload_cls)
    assert isinstance(adapter.scope["user"], AnonymousUser)


# --- The shared connection actor lease the logout transition takes ------------
#
# ``_channels_logout`` is one half of a contract whose other half lives in the
# transport layer: ``consumers.py``'s revalidation checkpoints read the scope's
# ``ConnectionActorState`` to decide whether a socket was ever authenticated, and
# hold its lease across their whole validate/commit/send sequence. The scope
# session lock is the only lock this layer owns, so it gives no ordering against
# those checkpoints at all - the lease does, in both directions. These rows pin
# the auth side of it; the composed socket behaviour is
# ``tests/test_routers.py``'s same-socket logout group.


@pytest.mark.django_db(transaction=True)
async def test_the_logout_teardown_holds_both_locks_in_the_documented_order(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The teardown runs under the session lock AND the connection's actor lease.

    The ordering rule the whole design rests on, asserted at the one site that
    takes both locks: the scope session lock is OUTER and the actor lease is
    INNER, and the lease is held for the DURATION of the native teardown rather
    than stamped at one of its edges. A lease taken and released around the
    teardown would leave the interval in which the durable session and the scope
    actor disagree unprotected, which is precisely the interval a revalidation
    checkpoint must not authorize anything in.

    Provenance is observed from inside the teardown too, because the latch has to
    precede the body: a checkpoint that acquires the lease the moment this block
    ends must find a connection that was authenticated even when the teardown
    failed part way.
    """
    await _acreate_users(1)
    payload_cls = await database_sync_to_async(_logout_payload_cls)()
    user = await get_user_model().objects.aget(username="staff_1")
    connection_scope = _channels_scope(scope_type="websocket", user=user)
    adapter = _channels_adapter_over(connection_scope)
    native_logout = channels.auth.logout
    observed = {}

    async def observing_logout(scope: MutableMapping[str, object]) -> None:
        state = connection_actor_state(scope)
        observed["lease"] = state.lock.locked()
        session_lock = scope[_SCOPE_LOCK_KEY]
        assert isinstance(session_lock, asyncio.Lock)
        observed["session_lock"] = session_lock.locked()
        observed["provenance"] = state.authenticated_provenance
        # basedpyright: channels-stubs types ``logout``'s scope as its private ``_ChannelScope`` (a
        # WebSocket scope); ``logout`` only reads the ``session`` / ``user`` keys and writes
        # ``user``
        await native_logout(scope)  # pyright: ignore[reportArgumentType]

    monkeypatch.setattr(channels.auth, "logout", observing_logout)

    payload = await auth_mutations._channels_logout(adapter, payload_cls)

    assert isinstance(payload, _LogoutPayload)
    assert payload.ok
    assert observed == {"lease": True, "session_lock": True, "provenance": True}
    # Both are released on the way out, so the next checkpoint is not blocked.
    assert not connection_actor_state(connection_scope).lock.locked()
    assert not _scope_lock(adapter).locked()


@pytest.mark.django_db(transaction=True)
async def test_channels_logout_latches_the_provenance_of_the_actor_it_revoked() -> None:
    """An authenticated teardown latches provenance and hands the lease back."""
    await _acreate_users(1)
    payload_cls = await database_sync_to_async(_logout_payload_cls)()
    user = await get_user_model().objects.aget(username="staff_1")
    connection_scope = _channels_scope(scope_type="websocket", user=user)
    adapter = _channels_adapter_over(connection_scope)

    payload = await auth_mutations._channels_logout(adapter, payload_cls)

    assert isinstance(payload, _LogoutPayload)
    assert payload.ok
    state = connection_actor_state(connection_scope)
    assert state.authenticated_provenance
    assert not state.lock.locked()


@pytest.mark.django_db(transaction=True)
async def test_an_anonymous_channels_logout_latches_no_provenance() -> None:
    """No actor to revoke, so no provenance - and the read-free carve-out survives.

    Nothing was authenticated here, so the socket keeps the carve-out its absent
    provenance grants. Latching provenance on an anonymous teardown would silently
    price every anonymous socket at one session read per protected frame, and the
    socket would then be closed by the very next one.
    """
    payload_cls = await database_sync_to_async(_logout_payload_cls)()
    connection_scope = _channels_scope(scope_type="websocket")
    adapter = _channels_adapter_over(connection_scope)

    payload = await auth_mutations._channels_logout(adapter, payload_cls)

    assert isinstance(payload, _LogoutPayload)
    assert payload.ok is False
    state = connection_actor_state(connection_scope)
    assert not state.authenticated_provenance
    assert not state.lock.locked()


@pytest.mark.django_db(transaction=True)
async def test_a_failed_channels_logout_still_latches_provenance_and_frees_the_lease() -> None:
    """Fail closed: a raising teardown leaves the provenance set and no lease held.

    The compensation arm anonymizes the scope actor and re-raises, so the
    connection is in the state the teardown reached rather than a clean one. A
    lease left held would wedge every later checkpoint on this connection forever;
    provenance left unlatched would hand a half-torn-down socket the anonymous
    carve-out. Both are the ``async with`` unwinding rather than the success path,
    which is what makes the failure arm need no compensation of its own.
    """
    await _acreate_users(1)
    payload_cls = await database_sync_to_async(_logout_payload_cls)()
    user = await get_user_model().objects.aget(username="staff_1")
    connection_scope = _channels_scope(scope_type="websocket", user=user)
    adapter = _channels_adapter_over(connection_scope)

    with _raising_logout_receiver(), pytest.raises(RuntimeError, match="logout-signal boom"):
        await auth_mutations._channels_logout(adapter, payload_cls)

    state = connection_actor_state(connection_scope)
    assert state.authenticated_provenance
    assert not state.lock.locked()
    assert not _scope_lock(adapter).locked()


# --- Signed-cookie WebSocket logout rejection (before mutation) ---------------


@override_settings(SESSION_ENGINE="django.contrib.sessions.backends.signed_cookies")
@pytest.mark.django_db
def test_websocket_signed_cookie_logout_rejected_before_any_mutation() -> None:
    """A signed-cookie WebSocket logout raises the actionable error, session untouched.

    The rejection fires in the prologue, BEFORE ``require_session``, the gate, or any
    teardown, so the recording store's ``flush`` is never called and the scope actor
    is unchanged.
    """
    create_users(1)
    _login_logout_schema()
    holder = _declared_holder("logout")
    user = get_user_model().objects.get(username="staff_1")
    store = _FlushRecordingStore()
    adapter = _channels_adapter("websocket", store=store, user=user)
    with pytest.raises(ConfigurationError, match="signed-cookie WebSocket"):
        auth_mutations._logout_resolve_body(holder, make_info(context=_StubContext(adapter)))
    assert store.flush_calls == 0  # no mutation reached
    assert adapter.scope["user"] is user  # actor unchanged


# --- SyncGraphQLHTTPConsumer logout bridge (the async_to_sync arm) ------------


@pytest.mark.django_db(transaction=True)
def test_sync_channels_http_logout_bridge_tears_down_the_session() -> None:
    """The Channels arm of the SYNC logout body: one ``async_to_sync`` bridge.

    Drives ``_logout_resolve_body`` directly over a Channels HTTP scope adapter (the
    directly-invoked Strawberry ``SyncGraphQLHTTPConsumer`` shape) under synchronous
    execution, so the sole ``async_to_sync(_channels_logout)`` hop runs. Asserts the
    ok payload (an authenticated actor existed under the lock), the scope actor is
    anonymized, and the native flush durably deleted the session row.
    """
    create_users(1)
    _login_logout_schema()
    holder = _declared_holder("logout")
    user = get_user_model().objects.get(username="staff_1")
    store = DBSessionStore()
    store["scratch"] = "must-be-flushed"
    store.save()
    key = store.session_key
    adapter = _channels_adapter(store=store, user=user)
    payload = auth_mutations._logout_resolve_body(holder, make_info(context=_StubContext(adapter)))
    assert isinstance(payload, _LogoutPayload)
    assert payload.ok is True
    assert payload.errors == []
    assert isinstance(adapter.scope["user"], AnonymousUser)
    assert not _session_row_exists(key)  # the native flush deleted the durable row


# --- Channels HTTP logout round trip (real HttpCommunicator) ------------------


@pytest.mark.django_db(transaction=True)
async def test_channels_http_logout_invalidates_cookie_and_durable_session() -> None:
    """A real Channels ``HttpCommunicator`` logout: ok, emptied Set-Cookie, deleted row, anon follow-up."""
    await _acreate_users(1)
    router = _channels_router(_auth_router_schema())
    login = await _ch_post(router, _CH_LOGIN, {"u": "staff_1", "p": TEST_USER_PASSWORD})
    cookie = _set_cookie(login)
    key = _cookie_key(cookie)
    assert await database_sync_to_async(_session_row_exists)(key)

    resp = await _ch_post(router, _LOGOUT_Q, cookie=cookie)
    assert resp["status"] == 200
    body = json_object(json_loads(resp["body"]))
    assert body.get("errors") is None, body
    assert json_at(body, "data", "logout") == {"ok": True, "errors": []}
    # The durable server-side row is gone and the browser cookie is emptied.
    assert not await database_sync_to_async(_session_row_exists)(key)
    set_cookie = _set_cookie(resp)
    assert set_cookie is not None
    assert _cookie_key(set_cookie).strip('"') == ""  # deleted/emptied Set-Cookie
    # The OLD cookie can no longer authenticate a follow-up request.
    follow_up = await _ch_post(router, _CH_ME, cookie=cookie)
    assert json.loads(follow_up["body"])["data"]["me"] is None


@pytest.mark.django_db(transaction=True)
async def test_channels_http_anonymous_logout_is_false_but_flushes_residue() -> None:
    """Anonymous Channels HTTP logout returns ok:false while still flushing residual data."""
    await _acreate_users(1)
    router = _channels_router(_auth_router_schema())
    anon_key = await database_sync_to_async(_seed_session)(cart=["item-1"])
    cookie = f"{_setting_str('SESSION_COOKIE_NAME')}={anon_key}"
    resp = await _ch_post(router, _LOGOUT_Q, cookie=cookie)
    body = json_object(json_loads(resp["body"]))
    assert body.get("errors") is None, body
    assert json_at(body, "data", "logout") == {"ok": False, "errors": []}
    # Residual anonymous data is flushed durably even though ok is false.
    assert not await database_sync_to_async(_session_row_exists)(anon_key)
    assert await database_sync_to_async(_read_session)(anon_key, "cart") is None


# --- WebSocket server-side logout + reconnect invalidation (real communicator) --


async def _ws_open(router: ProtocolTypeRouter, cookie: str | None = None) -> WebsocketCommunicator:
    """Open a graphql-transport-ws socket and complete connection_init/ack."""
    headers = [(b"host", b"testserver"), (b"origin", b"http://testserver")]
    if cookie is not None:
        headers.append((b"cookie", cookie.encode()))
    communicator = WebsocketCommunicator(
        router,
        "/graphql",
        headers=headers,
        subprotocols=["graphql-transport-ws"],
    )
    connected, protocol = await communicator.connect(timeout=10)
    assert connected, "websocket handshake failed"
    assert protocol == "graphql-transport-ws"
    await communicator.send_json_to({"type": "connection_init"})
    ack = await receive_json(communicator)
    assert json_at(ack, "type") == "connection_ack", ack
    return communicator


async def _ws_run(
    communicator: WebsocketCommunicator,
    query: str,
    op_id: str,
) -> dict[object, object]:
    """Run one single-result operation, draining the ``next`` and ``complete`` frames."""
    await communicator.send_json_to(
        {"type": "subscribe", "id": op_id, "payload": {"query": query}},
    )
    msg = await receive_json(communicator)
    assert json_at(msg, "type") == "next", msg
    complete = await receive_json(communicator)
    assert json_at(complete, "type") == "complete", complete
    payload = json_object(msg, "payload")
    assert payload.get("errors") is None, payload
    return json_object(payload, "data")


@pytest.mark.django_db(transaction=True)
async def test_websocket_server_side_logout_invalidates_and_survives_reconnect() -> None:
    """Real WebSocket logout: ok, same-socket ``me`` null, durable row gone, reconnect anonymous."""
    await _acreate_users(1)
    router = _channels_router(_auth_router_schema())
    # Authenticate via a cookie from a prior HTTP login (WS login is unsupported).
    login = await _ch_post(router, _CH_LOGIN, {"u": "staff_1", "p": TEST_USER_PASSWORD})
    cookie = _set_cookie(login)
    key = _cookie_key(cookie)

    communicator = await _ws_open(router, cookie=cookie)
    try:
        assert (await _ws_run(communicator, _CH_ME, "1"))["me"] == {"username": "staff_1"}
        assert (await _ws_run(communicator, _LOGOUT_Q, "2"))["logout"] == {
            "ok": True,
            "errors": [],
        }
        # The same socket now sees the anonymous actor.
        assert (await _ws_run(communicator, _CH_ME, "3"))["me"] is None
    finally:
        await communicator.disconnect()

    # The old server-side session record is durably invalidated.
    assert not await database_sync_to_async(_session_row_exists)(key)
    # A NEW connection presenting the OLD cookie is anonymous.
    reconnect = await _ws_open(router, cookie=cookie)
    try:
        assert (await _ws_run(reconnect, _CH_ME, "1"))["me"] is None
    finally:
        await reconnect.disconnect()


# =============================================================================
# Same-scope auth serialization and race behavior
# =============================================================================
#
# These prove the concurrent-mutation policy: same-scope Channels operations are
# linearized by the ONE scope-owned ``asyncio.Lock`` (spec-040 Decision 11), and
# cross-request HTTP session deletion propagates the upstream interruption instead
# of recreating the logged-out session.
#
# Race-driving approach: the two multiplexed
# WebSocket races drive the resolver bodies (``_channels_logout`` /
# ``_login_resolve_body_async``) directly over ONE shared scope adapter rather
# than pushing two frames through the real graphql-transport-ws consumer. Frame
# interleaving through the consumer is not deterministically controllable:
# ``channels.auth.logout`` runs its whole teardown inside a single
# ``database_sync_to_async`` thread, so there is no in-teardown seam the consumer
# exposes for a barrier, and the consumer serializes its own inbound frames on its
# per-connection dispatch. Driving the bodies lets a real ``SessionStore``
# subclass (a threading-barrier ``flush``) park operation 1 mid-teardown WHILE it
# holds the scope lock, so "operation 2 is provably blocked behind it" becomes a
# fact about the lock's own waiter queue, with no wall-clock sleeps.


class _BarrierFlushStore(DBSessionStore):
    """A real DB store whose first ARMED ``flush`` parks on a threading barrier.

    ``channels.auth.logout`` runs its whole teardown (signal, ``flush``, actor
    reset) inside one ``database_sync_to_async`` thread, so this threading barrier
    -- not an ``asyncio.Event`` -- is the seam that parks operation 1 inside its
    critical section while it still holds the scope lock. Only ARMED flushes park
    (the authenticated-session setup flushes/cycles are left untouched), and only
    the first of them, so operation 2's later teardown runs unblocked.
    """

    def __init__(self, *args: str | None, **kwargs: str | None) -> None:
        super().__init__(*args, **kwargs)
        self.flush_entered = threading.Event()
        self.flush_release = threading.Event()
        self.armed = False
        self.armed_flushes = 0

    @override
    def flush(self) -> None:
        if self.armed:
            self.armed_flushes += 1
            if self.armed_flushes == 1:
                self.flush_entered.set()
                assert self.flush_release.wait(timeout=10), "barrier flush was never released"
        return super().flush()


def _authed_channels_scope(
    store: SessionBase,
    scope_type: str,
) -> tuple[ChannelsRequestAdapter, AbstractBaseUser, str | None]:
    """Return a scope adapter over ``store`` carrying an authenticated actor.

    ``store`` is logged in on a throwaway Django request first (a durable authed
    row), then wired into a fresh Channels scope of ``scope_type`` alongside the
    same authenticated user, so ``_channels_logout``'s under-lock actor capture
    observes an authenticated actor.
    """
    user = get_user_model().objects.get(username="staff_1")
    _establish_authenticated_django_session(user, store)
    key = store.session_key
    adapter = _channels_adapter(scope_type, store=store, user=user)
    return adapter, user, key


async def _cancel_all(*tasks: asyncio.Task[object]) -> None:
    """Cancel + await every not-done task (``-W error`` orphaned-task hygiene)."""
    for task in tasks:
        if not task.done():
            task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await task


@pytest.mark.django_db(transaction=True)
async def test_two_concurrent_logouts_on_one_scope_serialize_and_delete_once() -> None:
    """Two logouts multiplexed on ONE scope serialize: first sees the actor, second anonymous.

    Operation 1 acquires the scope lock and parks inside its native teardown (the
    threading-barrier ``flush``) while holding it. Operation 2 is then provably
    blocked on the SAME scope-owned lock (a waiter is enqueued) before op 1 is
    released. The result: op 1 observed the authenticated actor (``ok: true``), op
    2 observed anonymous state (``ok: false``), the durable row was deleted exactly
    once, and the final scope actor is anonymous -- no same-scope split brain.
    """
    await _acreate_users(1)
    payload_cls = await database_sync_to_async(_logout_payload_cls)()
    store = _BarrierFlushStore()
    adapter, _user, key = await database_sync_to_async(_authed_channels_scope)(store, "http")
    store.armed = True
    assert await database_sync_to_async(_session_row_exists)(key)

    op1 = asyncio.create_task(auth_mutations._channels_logout(adapter, payload_cls))
    try:
        # op 1 is now inside its native teardown, holding the scope lock.
        await _drain_until(store.flush_entered.is_set)
        lock = _scope_lock(adapter)
        assert lock.locked()

        op2 = asyncio.create_task(auth_mutations._channels_logout(adapter, payload_cls))
        try:
            # op 2 is provably parked on the SAME lock's waiter queue behind op 1.
            await _drain_until(lambda: bool(getattr(lock, "_waiters", None)))
            assert not op2.done()  # serialized, not interleaved

            store.flush_release.set()
            payload1 = await op1
            payload2 = await op2

            assert isinstance(payload1, _LogoutPayload)
            assert isinstance(payload2, _LogoutPayload)
            assert (payload1.ok, payload1.errors) == (True, [])
            assert (payload2.ok, payload2.errors) == (False, [])
            assert isinstance(adapter.scope["user"], AnonymousUser)
            assert not lock.locked()
            assert store.armed_flushes == 2  # both teardowns ran (idempotent)
            # The durable row was deleted exactly once and never recreated.
            assert not await database_sync_to_async(_session_row_exists)(key)
        finally:
            await _cancel_all(op2)
    finally:
        store.flush_release.set()
        await _cancel_all(op1)


@pytest.mark.django_db(transaction=True)
async def test_logout_racing_a_websocket_login_on_one_scope_cannot_revive_it() -> None:
    """A WebSocket login racing a logout on one scope is rejected before it can mutate.

    Login over a WebSocket is unsupported and rejected in the prologue, BEFORE
    authentication or any session mutation or lock acquisition, so however it
    interleaves with the concurrent logout it can neither revive nor partially
    mutate the scope. Final state: anonymous actor, durable row gone, no candidate
    auth keys written by the rejected login.
    """
    await _acreate_users(1)
    _login_logout_schema()

    logout_payload_cls = await database_sync_to_async(mutation_resolvers.payload_cls_for)(
        _declared_holder("logout"),
    )
    login_holder = _declared_holder("login")
    store = DBSessionStore()
    adapter, _user, key = await database_sync_to_async(_authed_channels_scope)(store, "websocket")
    assert await database_sync_to_async(_session_row_exists)(key)

    logout_task = asyncio.create_task(auth_mutations._channels_logout(adapter, logout_payload_cls))
    login_task = asyncio.create_task(
        auth_mutations._login_resolve_body_async(
            login_holder,
            make_info(context=_StubContext(adapter)),
            username="staff_1",
            password=TEST_USER_PASSWORD,
        ),
    )
    try:
        logout_payload = await logout_task
        with pytest.raises(ConfigurationError, match="WebSocket"):
            await login_task

        assert isinstance(logout_payload, _LogoutPayload)
        assert (logout_payload.ok, logout_payload.errors) == (True, [])
        assert isinstance(adapter.scope["user"], AnonymousUser)
        # The rejected login wrote no candidate auth keys and could not recreate.
        assert SESSION_KEY not in store
        assert not await database_sync_to_async(_session_row_exists)(key)
    finally:
        await _cancel_all(logout_task, login_task)


async def _post_batch(
    consumer: type[GraphQLHTTPConsumer | SyncGraphQLHTTPConsumer],
    *queries: str,
) -> list[object]:
    """Send ``queries`` to ``consumer`` as one batched request; return their answers in order."""
    await _acreate_users(1)
    _declare_user_type()

    @strawberry.type
    class Mutation:
        login = login_mutation()
        logout = logout_mutation()

    finalize_django_types()
    schema = DjangoSchema(
        query=PingQuery,
        mutation=Mutation,
        config=strawberry_config(batching_config={"max_operations": len(queries)}),
    )
    credentials = {"u": "staff_1", "p": TEST_USER_PASSWORD}
    communicator = HttpCommunicator(
        AuthMiddlewareStack(consumer.as_asgi(schema=schema)),
        "POST",
        "/graphql",
        body=json.dumps([{"query": q, "variables": credentials} for q in queries]).encode(),
        headers=[(b"content-type", b"application/json"), (b"host", b"testserver")],
    )
    response = await communicator.get_response(timeout=10)
    assert "body" in response
    return json_list(json_loads(response["body"]))


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("consumer", [GraphQLHTTPConsumer, SyncGraphQLHTTPConsumer])
async def test_a_batch_answers_logins_and_logouts_in_order(
    consumer: type[GraphQLHTTPConsumer | SyncGraphQLHTTPConsumer],
) -> None:
    """Each operation of a batch sees the actor the one before it left.

    The async consumer starts the operations together on one scope, so there the scope lock
    keeps the order; the sync one runs them in turn.
    """
    first, second, third = await _post_batch(consumer, _CH_LOGIN, _LOGOUT_Q, _LOGOUT_Q)
    assert json_at(first, "data", "login", "node", "username") == "staff_1"
    assert json_at(second, "data", "logout", "ok") is True
    assert json_at(third, "data", "logout", "ok") is False


@contextlib.contextmanager
def _raising_first(signal: Signal) -> Generator[None]:
    """Make the first send of ``signal`` raise and leave the later ones alone."""
    failures = iter([RuntimeError("first send")])

    def _receiver(sender: object, **_kwargs: object) -> None:
        del sender
        for failure in failures:
            raise failure

    signal.connect(_receiver)
    try:
        yield
    finally:
        signal.disconnect(_receiver)


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("consumer", [GraphQLHTTPConsumer, SyncGraphQLHTTPConsumer])
async def test_a_failed_login_or_logout_lets_the_rest_of_its_batch_run(
    consumer: type[GraphQLHTTPConsumer | SyncGraphQLHTTPConsumer],
) -> None:
    """A login or logout that fails holding the scope lock hands it to the next operation."""
    with _raising_first(auth_signals.user_logged_in), _raising_first(auth_signals.user_logged_out):
        failed_login, login, failed_logout, logout = await _post_batch(
            consumer,
            _CH_LOGIN,
            _CH_LOGIN,
            _LOGOUT_Q,
            _LOGOUT_Q,
        )
    assert json_at(failed_login, "data") is None
    assert json_at(login, "data", "login", "node", "username") == "staff_1"
    assert json_at(failed_logout, "data") is None
    assert json_at(logout, "data", "logout", "ok") is False


@pytest.mark.django_db(transaction=True)
async def test_cancelled_logouts_leave_the_scope_lock_free() -> None:
    """A logout cancelled while it waits, and one cancelled while it holds, free the scope."""
    await _acreate_users(1)
    await database_sync_to_async(_login_logout_schema)()
    store = _BarrierFlushStore()
    adapter, _user, key = await database_sync_to_async(_authed_channels_scope)(store, "http")
    store.armed = True

    def logout() -> Coroutine[object, object, object]:
        return auth_mutations._logout_resolve_body_async(
            _declared_holder("logout"),
            make_info(context=_StubContext(adapter)),
        )

    holder = asyncio.create_task(logout())
    waiter = asyncio.create_task(logout())
    try:
        assert await asyncio.to_thread(store.flush_entered.wait, 10)
        await _drain_until(lambda: bool(getattr(_scope_lock(adapter), "_waiters", None)))
        waiter.cancel()
        holder.cancel()
        store.flush_release.set()
        ended = await asyncio.gather(waiter, holder, return_exceptions=True)
        assert [type(end) for end in ended] == [asyncio.CancelledError, asyncio.CancelledError]
    finally:
        store.flush_release.set()
        await _cancel_all(waiter, holder)
    assert not _scope_lock(adapter).locked()
    payload = await logout()
    assert isinstance(payload, _LogoutPayload)
    assert payload.ok is False
    assert not await database_sync_to_async(_session_row_exists)(key)


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("consumer", [GraphQLHTTPConsumer, SyncGraphQLHTTPConsumer])
@pytest.mark.parametrize("query", [_CH_LOGIN, _LOGOUT_Q], ids=["login", "logout"])
async def test_a_channels_mount_without_a_session_names_the_stack_that_signs_in(
    query: str,
    consumer: type[GraphQLHTTPConsumer | SyncGraphQLHTTPConsumer],
) -> None:
    """The refusal names ``AuthMiddlewareStack``, not the stack that brings a session alone."""
    await _acreate_users(1)
    app = ProtocolTypeRouter({"http": consumer.as_asgi(schema=_auth_router_schema())})
    credentials: dict[str, object] = {"u": "staff_1", "p": TEST_USER_PASSWORD}
    refused = json_loads((await _ch_post(app, query, credentials))["body"])
    message = json_at(refused, "errors", 0, "message")
    assert isinstance(message, str)
    assert "no session for the channels_http transport" in message
    assert "AuthMiddlewareStack" in message
    assert "SessionMiddlewareStack" not in message


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("consumer", [GraphQLHTTPConsumer, SyncGraphQLHTTPConsumer])
async def test_the_stack_that_refusal_names_signs_a_browser_in_and_out(
    consumer: type[GraphQLHTTPConsumer | SyncGraphQLHTTPConsumer],
) -> None:
    """Inside ``AuthMiddlewareStack`` the next request reads the user, and logout ends that."""
    await _acreate_users(1)
    app = ProtocolTypeRouter(
        {"http": AuthMiddlewareStack(consumer.as_asgi(schema=_auth_router_schema()))},
    )
    credentials: dict[str, object] = {"u": "staff_1", "p": TEST_USER_PASSWORD}
    cookie = _set_cookie(await _ch_post(app, _CH_LOGIN, credentials))
    me = json_loads((await _ch_post(app, _CH_ME, cookie=cookie))["body"])
    assert json_at(me, "data", "me", "username") == "staff_1"
    logout = json_loads((await _ch_post(app, _LOGOUT_Q, cookie=cookie))["body"])
    assert json_at(logout, "data", "logout", "ok") is True
    after = json_loads((await _ch_post(app, _CH_ME, cookie=cookie))["body"])
    assert json_at(after, "data", "me") is None


# --- Concurrent cross-request HTTP session deletion (upstream interruption) ----


class _DeleteBeforeExplicitSaveStore(DBSessionStore):
    """A real DB store that fires a callback between login's key-write and the save.

    Models request A logging out (deleting the shared session row) while request B
    is mid-login on the same cookie: the retain-key login path leaves the session
    key in place and the resolver's explicit ``save(must_create=False)`` is the
    persistence step. The callback fires once, immediately before that explicit
    save, sequencing A's delete deterministically between B's key-write and B's
    save -- a real store hook, not a behavior mock.
    """

    # Django's session signing salt is derived from the store class qualname, so a
    # subclass would otherwise fail to decode a row written by DBSessionStore. Pin
    # it back to the base so this store reads the shared seed session's data (and
    # therefore takes the retain-key login path instead of cycling a fresh key).
    @property
    @override
    def key_salt(self) -> str:
        return "django.contrib.sessions." + DBSessionStore.__qualname__

    def __init__(
        self,
        *args: str | None,
        on_before_explicit_save: Callable[[], object] | None = None,
        **kwargs: str | None,
    ) -> None:
        super().__init__(*args, **kwargs)
        self._on_before_explicit_save = on_before_explicit_save
        self.save_calls: list[bool] = []

    @override
    def save(self, must_create: bool = False) -> None:
        self.save_calls.append(must_create)
        if not must_create and self._on_before_explicit_save is not None:
            hook = self._on_before_explicit_save
            self._on_before_explicit_save = None  # fire exactly once
            hook()
        return super().save(must_create=must_create)


@pytest.mark.django_db
def test_concurrent_session_deletion_propagates_upstream_and_keeps_the_row_deleted() -> None:
    """Request B's login save detecting request A's delete propagates, never recreates.

    Request A (same cookie) logs out and deletes the shared server-side session row
    between request B's login key-write and B's explicit ``save``. B is on the
    retain-key path (same user, matching auth hash), so its ``save(must_create=
    False)`` hits the deleted row and the backend raises ``UpdateError``. The
    framework propagates that upstream interruption as a top-level GraphQL error
    with no success payload, compensates B's local actor to anonymous, and never
    recreates or overwrites the logged-out session.
    """
    create_users(1)
    schema = _login_logout_schema()
    user = get_user_model().objects.get(username="staff_1")

    # An existing durable authenticated session shared by both requests (cookie).
    seed_store = DBSessionStore()
    _establish_authenticated_django_session(user, seed_store)
    key = seed_store.session_key
    assert _session_row_exists(key)

    def _request_a_logs_out() -> None:
        # Request A deletes the shared row (its logout flush) mid-B-login.
        DBSessionStore(key).flush()

    b_store = _DeleteBeforeExplicitSaveStore(key, on_before_explicit_save=_request_a_logs_out)
    b_request = RequestFactory().post("/graphql/")
    b_request.session = b_store
    b_request.user = AnonymousUser()

    res = schema.execute_sync(
        _LOGIN_VAR_Q,
        variable_values={"u": "staff_1", "p": TEST_USER_PASSWORD},
        context_value=b_request,
    )

    assert res.errors is not None
    assert res.data is None or res.data.get("login") is None
    assert isinstance(res.errors[0].original_error, UpdateError)
    # B retained the key (no cycle), so the only explicit save was must_create=False.
    assert b_store.save_calls == [False]
    assert not b_request.user.is_authenticated  # compensation anonymized the actor
    # The logged-out session stays deleted; B never recreated it. The single
    # must_create=False save (no must_create=True cycle) proves B stayed on the
    # retain-key path and never minted a fresh session row to overwrite it with.
    assert not _session_row_exists(key)

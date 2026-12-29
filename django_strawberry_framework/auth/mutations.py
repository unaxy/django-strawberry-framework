"""Session-auth mutation factories + the phase-2.5 auth bind.

The package's opt-in session-auth surface: ``login_mutation()``,
``logout_mutation()`` and ``register_mutation()`` (a narrow ``DjangoMutation``
rider, spec-040 Decision 6) here, and ``current_user()`` in ``auth/queries.py``.
Everything here is a thin layer over the write foundation - the
declaration-ledger mechanics come from ``write_mixins``, payload construction
from ``mutations.inputs``, authorization and the write pipeline from
``mutations.resolvers``, the envelope leaf ctors from ``utils.errors``, and
request resolution from ``utils.permissions``. This module's own machinery is the
session resolver pair (``django.contrib.auth``'s ``authenticate`` / ``login`` /
``logout``, with ``channels.auth``'s ``login`` / ``logout`` on a Channels scope,
behind the transport checks of ``auth/sessions.py``), the register rider's
password-aware write step, and ``bind_auth_mutations()`` - the
surface-keyed phase-2.5 bind ``types/finalizer.py`` runs BEFORE
``bind_mutations()`` (spec-040 Decision 9).

Lifecycle (Decision 9): the auth **declaration** ledger below is a
``DeclarationRegistry`` instance cleared by ``TypeRegistry.clear()`` only
(an owner-registered callback without the ``before_bind`` phase flag, so the
finalizer cannot drain declarations before this module's bind reads them). The **emit** artifacts ride
the pre-bind seam: ``LoginPayload`` / ``LogoutPayload`` ride the
``mutations.inputs`` row, which that module registers, and the ``current_user``
alias namespace rides ``auth/queries.py``'s own row. The ledger is ALSO the
holders' / rider's same-args cache and conflict state: draining it drains the
cache, so a post-``registry.clear()`` re-declaration with different
``permission_classes`` mints a fresh holder / rider instead of tripping a stale
conflict raise.
"""

from __future__ import annotations

import asyncio
import contextlib
from dataclasses import dataclass
from typing import TYPE_CHECKING, TypeAlias, TypeVar, cast, final

from asgiref.sync import async_to_sync, sync_to_async
from django.contrib import auth
from django.contrib.auth import get_user_model
from django.contrib.auth.models import AnonymousUser
from django.contrib.auth.password_validation import validate_password
from django.core.exceptions import ValidationError
from django.http import HttpRequest
from typing_extensions import override

from django_strawberry_framework.exceptions import ConfigurationError
from django_strawberry_framework.mutations import resolvers
from django_strawberry_framework.mutations.fields import (
    DjangoMutationField,
    _lazy_ref,
    build_lazy_field_signature,
)
from django_strawberry_framework.mutations.inputs import (
    CREATE,
    INPUTS_MODULE_PATH,
    build_mutation_input,
    build_payload_type,
    editable_input_fields,
    materialize_mutation_input_class,
    mutation_input_field_specs,
    mutation_input_shape,
    payload_object_slot,
    payload_type_name,
)
from django_strawberry_framework.mutations.sets import DjangoMutation
from django_strawberry_framework.registry import register_subsystem_clear, registry
from django_strawberry_framework.resource_policy import check_deadline
from django_strawberry_framework.types.base import DjangoType
from django_strawberry_framework.utils._narrowing import (
    is_concrete_field,
    is_mutable_mapping,
    is_str,
    iter_of,
    read_attr,
    require,
    require_class,
    require_instance,
)
from django_strawberry_framework.utils.directives import (
    factory_field,
    validated_field_directives,
)
from django_strawberry_framework.utils.errors import (
    FIELD_ERROR_CODE_INVALID,
    field_error,
    null_field_error,
)
from django_strawberry_framework.utils.execution_mode import async_execution
from django_strawberry_framework.utils.permissions import ChannelsRequestAdapter, request_from_info
from django_strawberry_framework.utils.sessions import actor_transition, is_authenticated_actor
from django_strawberry_framework.utils.write_values import unstorable_text_error
from django_strawberry_framework.write_mixins import (
    DeclarationRegistry,
    DjangoMutationMetaclass,
    _validate_permission_classes,
)

from . import sessions

if TYPE_CHECKING:
    from collections.abc import Callable, Iterable, Sequence
    from typing import Protocol

    from django.contrib.auth.base_user import AbstractBaseUser
    from django.contrib.auth.models import _User
    from django.contrib.sessions.backends.base import SessionBase
    from django.db import models
    from strawberry.types import Info
    from strawberry.types.base import WithStrawberryObjectDefinition

    from django_strawberry_framework.mutations.resolvers import (
        StepFailure,
        _GeneratedPayload,
        _ModelDecoded,
    )
    from django_strawberry_framework.utils.inputs import InputFieldSpec
    from django_strawberry_framework.write_mixins import _ValidatedMutationMeta

    class _AuthLedgerEntry(Protocol):
        """One auth-ledger declaration (a fixed-surface holder or the register rider)."""

        _auth_surface: str
        _primary_type: type[DjangoType] | None
        _payload_type_name: str | None


# The one family label the three fixed auth fields resolve their request under
# (spec-040 Decision 5): a single module-level constant, never a per-field string
# literal, so the ``request_from_info`` resolution wording cannot drift between
# ``login`` / ``logout`` / ``me`` (``register`` rides the write skeleton, whose
# permission classes resolve under their own labels).
_AUTH_FAMILY_LABEL = "AuthMutation"

# The single undifferentiated login-failure message (the upstream borrow, spec-040
# Decision 5): deliberately NOT split into "unknown user" vs "wrong password" - an
# account-enumeration oracle - and byte-identical for both, pinned by the live
# enumeration-guard test.
_INCORRECT_CREDENTIALS_MESSAGE = "Incorrect username/password"

# The actionable WebSocket-login rejection: login rotates the session key, but an
# established WebSocket cannot return the replacement cookie, so a "success" would
# establish a server-side session the browser can never claim. The rejection fires
# BEFORE any authentication or session mutation. This is NOT part of the
# byte-compatible failed-login envelope (it is a transport-capability configuration
# error, a top-level GraphQL error), so its wording is free.
_WEBSOCKET_LOGIN_UNSUPPORTED = (
    "login_mutation() cannot establish a session over a WebSocket connection: an "
    "established WebSocket cannot return the rotated session cookie that login produces, "
    "so the browser could never reuse the session. Perform login over an HTTP request "
    "(Django HTTP or Channels HTTP) and connect the authenticated WebSocket afterwards."
)

# The actionable signed-cookie WebSocket-logout rejection: logout is supportable on a
# server-side session engine (deleting the record invalidates the old cookie without
# sending a new one), but a signed-cookie-engine WebSocket has NO server-side record
# to revoke and cannot delete or replace the browser cookie over an established
# socket, so a "success" would falsely claim durable invalidation. The rejection
# fires BEFORE any session mutation. Like the login rejection it is a
# transport-capability configuration error (a top-level GraphQL error), NOT part
# of the byte-compatible failed-login envelope, so its wording is free.
_WEBSOCKET_LOGOUT_UNSUPPORTED = (
    "logout_mutation() cannot truthfully invalidate a session over a signed-cookie "
    "WebSocket connection: the signed-cookie session engine keeps no server-side record "
    "to revoke, and an established WebSocket cannot delete or replace the browser cookie, "
    "so logout could not prove the session was invalidated. Use a server-side session "
    "engine for WebSocket logout, or perform logout over an HTTP request."
)

# The register rider's pinned public input name (spec-040 Decision 6): the
# consumer-facing SDL contract, pinned via the ``input_type_name`` /
# ``build_input`` name seams because the model-derived default would be the
# deterministic shape name (``UserEmailPasswordUsernameInput``). The PAYLOAD name
# has no seam - it derives from the rider's ``__name__`` (``Register`` ->
# ``RegisterPayload``) through the unchanged machinery.
_REGISTER_INPUT_NAME = "RegisterInput"

# The register exclusion seam's protected input attrs: ``password``
# is captured out of the model construction (never a constructed model attr) with
# its provided-marker preserved.
_REGISTER_EXCLUDED_INPUT_FIELDS = frozenset({"password"})

# The account-control fields of Django's stock user model (``AbstractUser`` and the
# ``PermissionsMixin`` it inherits). A custom user model may list ordinary
# identity/profile fields in
# ``REQUIRED_FIELDS``, but making one of these fields client-selectable on the
# package's public registration surface would turn a model declaration into a
# privilege or activation-control input.
_REGISTER_PROTECTED_FIELDS = frozenset(
    {
        "groups",
        "is_active",
        "is_staff",
        "is_superuser",
        "user_permissions",
    },
)

# The internal surface keys (spec-040 Decision 9): the one spelling each surface
# is declared, looked up in the ledger and bound under. Every site that joins on
# a surface reads its key from here, so the key for a surface is spelled in this
# block alone. These keys are internal join tokens, not consumer vocabulary: the
# strings the permission gate receives as its operation argument are spelled at
# the gate sites (the consumer-facing contract a custom permission class reads
# - the register pipeline's operation is ``create``, not its surface key), and
# each holder's class name is its own namespace (the logout holder is
# ``Session`` while its payload base is ``Logout``), so neither reads from these
# constants.
_LOGIN_SURFACE = "login"
_LOGOUT_SURFACE = "logout"
_REGISTER_SURFACE = "register"
_CURRENT_USER_SURFACE = "current_user"

# The user-typed surfaces (spec-040 Decision 8): the ones whose bind resolves
# the user model's primary type. ``logout`` is exempt - its payload references
# no user type.
_USER_TYPED_SURFACES = (_LOGIN_SURFACE, _REGISTER_SURFACE, _CURRENT_USER_SURFACE)

# The fixed payload base names (spec-040 Decision 5): ``payload_type_name``
# appends ``Payload`` at both the lazy return ref a factory declares and the
# bind's payload materialization, so each base is spelled once here. The
# register payload has no base here - its name derives from the rider class
# name through the standard machinery.
_LOGIN_PAYLOAD_BASE_NAME = "Login"
_LOGOUT_PAYLOAD_BASE_NAME = "Logout"

# surface key -> the consumer-facing factory name the errors cite: every surface's
# ``permission_classes`` and second-declaration errors, and the bind's missing user
# type for the three user-typed ones (spec-040 Decision 8).
_SURFACE_FACTORY_NAMES = {
    _LOGIN_SURFACE: "login_mutation()",
    _LOGOUT_SURFACE: "logout_mutation()",
    _REGISTER_SURFACE: "register_mutation()",
    _CURRENT_USER_SURFACE: "current_user()",
}

# The auth DECLARATION ledger (spec-040 Decision 9): a
# ``DeclarationRegistry`` instance - the same identity-deduped ``register``
# / post-finalize reject / ``clear`` mechanics the model / form flavors use, over
# its own disjoint store. Cleared by ``TypeRegistry.clear()`` ONLY (the
# owner-registered ``auth.declarations`` row below), never by the pre-bind reset
# - declarations must survive a recover-in-place re-finalize so
# ``bind_auth_mutations()`` can re-read them.
_auth_declaration_registry: DeclarationRegistry[_AuthDeclaration] = DeclarationRegistry(
    _AUTH_FAMILY_LABEL,
)
register_auth_mutation: Callable[[_AuthDeclaration], None] = _auth_declaration_registry.register
clear_auth_mutation_registry: Callable[[], None] = _auth_declaration_registry.clear
iter_auth_mutations: Callable[[], tuple[_AuthDeclaration, ...]] = _auth_declaration_registry.iter_
register_subsystem_clear(clear_auth_mutation_registry, owner="auth.declarations")


@dataclass(frozen=True, slots=True, eq=False)
class _AuthMutationMetaSnapshot:
    """The duck-typed ``_mutation_meta`` shape a fixed-field permission holder carries.

    ``DjangoMutation.check_permission`` reads only
    ``type(self)._mutation_meta.permission_classes`` (spec-040 Decision 5), so the
    holder's snapshot needs exactly the normalized ``permission_classes`` (each
    resolver body passes its operation) - deliberately NOT a ``_ValidatedMutationMeta``
    (which would require ``model`` / ``operation`` constructor kwargs a model-less
    session field does not have). Frozen like ``write_mixins.py::_ValidatedMutationMeta``:
    authorization configuration is captured once at declaration time.
    """

    permission_classes: tuple[type[object], ...]


# The metaclass of a synthesized auth permission holder. At runtime it IS
# ``DjangoMutationMetaclass``; the type-checking-only subclass declares the attributes
# the synthesis stashes on every holder (``_primary_type`` / ``_payload_type_name`` are
# rebound at bind), so the runtime metaclass body records no annotations.
if TYPE_CHECKING:

    class _AuthHolderMeta(DjangoMutationMetaclass):
        """The holder class attributes, as a type checker sees them."""

        _mutation_meta: _AuthMutationMetaSnapshot
        _auth_surface: str
        _primary_type: type[DjangoType] | None
        _payload_type_name: str | None

    # One auth-ledger declaration: a fixed surface's permission holder or the
    # ``register`` rider.
    _AuthDeclaration: TypeAlias = _AuthHolderMeta | type[DjangoMutation]
    _AuthDeclarationT = TypeVar("_AuthDeclarationT", _AuthHolderMeta, type[DjangoMutation])
else:
    _AuthHolderMeta = DjangoMutationMetaclass


def _make_permission_holder(
    surface: str,
    holder_name: str,
    permission_classes: tuple[type[object], ...],
) -> _AuthHolderMeta:
    """Synthesize the module-internal permission holder for one fixed auth surface.

    The ONE holder-synthesis site the three fixed factories share (spec-040 Decision 5):
    a tiny zero-arg-constructible class. For ``authorize_or_raise`` it carries a
    ``_mutation_meta``-shaped snapshot (the normalized ``permission_classes``), a
    ``_primary_type`` slot (set at bind for ``login`` / ``current_user``; left
    ``None`` for the model-less ``logout``, whose denial target then falls back to
    the holder ``__name__`` - which is why the logout holder is named ``Session``,
    so its denial string reads ``"Not authorized to logout Session."``), and
    ``DjangoMutation.check_permission`` bound directly, so the permission
    iteration and the async-hook ``SyncMisuseError`` guard are reused **by call**, as
    ``authorize_or_raise``'s ``GraphQLError`` denial is. For this module it carries
    ``_auth_surface``, the key the ledger lookup and the bind read, and
    ``_payload_type_name``, which the bind fills for ``login`` / ``logout`` and
    ``payload_cls_for`` reads. A custom ``has_permission``
    receives the holder itself as its ``mutation`` positional - it carries no
    ``Meta.model`` / ``_resolve_model``, so gates must key on ``info`` /
    ``operation`` / ``data``, never on the mutation object (spec-040 Decision 5).
    The factory refuses the one shape it can read, a ``DjangoModelPermission``
    that does not override ``has_permission`` (``_declare_auth_surface`` passes
    ``model_less=True`` for these surfaces); any other gate reading the model
    raises per request.
    """
    return _AuthHolderMeta(
        holder_name,
        (),
        {
            "_mutation_meta": _AuthMutationMetaSnapshot(permission_classes),
            "_auth_surface": surface,
            "_primary_type": None,
            "_payload_type_name": None,
            "check_permission": DjangoMutation.check_permission,
            "__doc__": (
                f"Module-internal permission carrier for the auth {surface!r} field "
                "(spec-040 Decision 5)."
            ),
        },
    )


def _declared_auth_surface(surface: str) -> _AuthDeclaration | None:
    """Return the ledger's declaration for ``surface``, or ``None``.

    The ledger IS the same-args cache and the conflict state (spec-040 Decision 9):
    the cached holders / rider are looked up through the
    declaration records, never a separate module dict a ``registry.clear()``
    would miss, so draining the ledger drains the cache.
    """
    for declaration_cls in iter_auth_mutations():
        if getattr(declaration_cls, "_auth_surface", None) == surface:
            return declaration_cls
    return None


def _declare_auth_surface(
    surface: str,
    permission_classes: Iterable[type[object]] | None,
    synthesize: Callable[[tuple[type[object], ...]], _AuthDeclarationT],
    *,
    model_less: bool,
) -> _AuthDeclarationT:
    """Resolve one auth surface's declaration class (cached, conflict-checked, or fresh).

    The ONE declaration path all four factories route through: normalize
    ``permission_classes`` via the standard ``_validate_permission_classes`` with
    the explicit empty-list default (the AllowAny semantics - the documented
    inversion of the write family's deny-by-default; no ``AllowAny`` class exists,
    spec-040 Decision 5) and the factory's name as the message site; ``model_less``
    (``True`` for the fixed fields, ``False`` for the model-backed ``register``)
    refuses a ``DjangoModelPermission`` that does not override ``has_permission``.
    Then either return the ledger-cached class (a
    same-``permission_classes`` repeat call), raise on a conflicting repeat, or
    mint a fresh class via ``synthesize(normalized)`` (a permission holder for the
    fixed fields; the ``Register`` rider for ``register_mutation``). Every call
    records the class it returns in the auth ledger: recording a cached class adds
    nothing, but refuses the call once the registry is finalized. After
    ``registry.clear()`` the ledger holds no class to return, so the next call mints
    a fresh one.

    The one-declaration-per-process rule (spec-040 Decision 6 / Edge cases): the
    ledger and the bind hold one class for each surface, and its payload name
    (``LoginPayload`` / ``RegisterPayload`` / ...) is fixed, so a repeat call with a
    DIFFERENT normalized ``permission_classes`` raises here; ``description`` /
    ``deprecation_reason`` / ``directives`` are per-field presentation kwargs and never
    enter the comparison.
    """
    factory = _SURFACE_FACTORY_NAMES[surface]
    normalized = _validate_permission_classes(
        f"{factory} permission_classes",
        permission_classes,
        unset_default=(),
        model_less=model_less,
    )
    declared_cls = _declared_auth_surface(surface)
    if declared_cls is None:
        declaration = synthesize(normalized)
    else:
        declared = declared_cls._mutation_meta.permission_classes
        if declared != normalized:
            raise ConfigurationError(
                f"auth {factory} is already declared in this process with permission_classes="
                f"{[cls.__name__ for cls in declared]!r}; a second call with a different "
                f"permission_classes ({[cls.__name__ for cls in normalized]!r}) cannot share "
                "its fixed-name declaration. Declare each auth surface once per process "
                "with one permission set (registry.clear() resets the declaration).",
            )
        # One surface is only ever minted by one ``synthesize`` (a holder for the fixed
        # fields, the ``Register`` rider for ``register``), so the cached entry is that
        # factory's type.
        declaration = cast("_AuthDeclarationT", declared_cls)
    register_auth_mutation(declaration)
    return declaration


def _make_auth_field(
    surface: str,
    holder_name: str,
    permission_classes: Iterable[type[object]] | None,
    *,
    sync_body: Callable[..., object],
    async_body: Callable[..., object],
    arguments: list[tuple[str, object]],
    return_annotation: object,
    description: str | None,
    deprecation_reason: str | None,
    directives: Sequence[object],
) -> object:
    """Declare one fixed auth surface and build its field around split sync / async bodies.

    The ONE auth field-construction helper the three fixed factories share. It declares
    ``surface`` through ``_declare_auth_surface``, with a permission holder named
    ``holder_name``, and passes the holder to either body as its first argument. The
    dispatcher resolves sync-vs-async per call via ``async_execution()`` (the
    ``DjangoMutationField`` runtime dispatch). The sync path calls ``sync_body``
    directly; the async path calls ``async_body`` - a coroutine function or an
    ``asgiref`` ``sync_to_async`` callable built at field declaration (``current_user``),
    whose returned awaitable Strawberry awaits - so no native async work is hidden behind
    a nested ``async_to_sync`` inside a sync body. ``sync_body`` and ``async_body``
    are the per-surface injection points ``login`` / ``logout`` specialize per transport;
    the dispatch seam itself does not change. The injected ``__signature__``
    (the keyword-only GraphQL args + the ``strawberry.lazy``
    return forward-ref, unresolved at class-body time) ride the shared
    ``mutations/fields.py`` machinery - ``build_lazy_field_signature`` over
    ``_lazy_ref``-built refs - never a re-spelled copy. ``arguments`` is the ordered
    ``(name, annotation)`` list of keyword-only GraphQL args (empty for ``logout`` /
    ``me``).

    The cooperative deadline (``resource_policy.py::check_deadline``) is checked
    here, ahead of the dispatch, so it runs once per call in both execution modes
    and before either body resolves the request, forces ``request.user``,
    authenticates, or touches the session. It is pure, so the async path runs it
    on the event loop before ``async_body`` runs or invokes any ``sync_to_async``
    bridge.
    """
    # Validated before the declaration is recorded: a rejected construction leaves no
    # declared surface behind. ``factory_field`` re-reads the tuple, so a generator is
    # consumed once.
    directives = validated_field_directives("auth field", directives)
    holder_cls = _declare_auth_surface(
        surface,
        permission_classes,
        lambda normalized: _make_permission_holder(surface, holder_name, normalized),
        model_less=True,
    )

    def _resolve(info: Info[object, object], **kwargs: object) -> object:
        check_deadline(info)
        if async_execution():
            return async_body(holder_cls, info, **kwargs)
        return sync_body(holder_cls, info, **kwargs)

    _resolve.__signature__ = build_lazy_field_signature(arguments, return_annotation)
    return factory_field("auth field", _resolve, description, deprecation_reason, directives)


def _authenticated_actor_or_none(request: object) -> _User | None:
    """Return the request's authenticated actor, or ``None`` when anonymous.

    The ONE anonymity definition the session-auth surfaces share (spec-040
    Decision 5 / Decision 7): ``logout``'s ``ok`` and ``current_user``'s nullable
    return both derive from it. Anonymous: a request with no ``user`` attribute
    (nothing on the path sets one; ``getattr``'s default),
    or a user ``utils/sessions.py::is_authenticated_actor`` reads as anonymous.
    """
    user: object = getattr(request, "user", None)
    # Django, Channels and this package put an ``AUTH_USER_MODEL`` instance or
    # ``AnonymousUser`` on the request, as itself or in a lazy wrapper; of the two only the
    # instance reports itself authenticated. An actor a project sets that reports itself
    # authenticated is trusted to be such an instance.
    return cast("_User", user) if is_authenticated_actor(user) else None


def _transport_prologue(
    info: Info[object, object],
    *,
    supported: Callable[[sessions.Transport], bool],
    unsupported_message: str,
) -> tuple[object, sessions.Transport, SessionBase]:
    """Resolve + classify the request, enforce transport capability, require a session.

    The ONE shared transport prologue login and logout both open with:
    classify the transport, reject an unsupported
    transport BEFORE any authentication or session mutation, then run the
    missing-session-middleware guard. ``supported`` is the per-surface capability
    predicate (``sessions.login_supported`` / ``sessions.logout_supported``) and
    ``unsupported_message`` its actionable rejection. Step ordering is fixed:
    classify -> capability -> require_session. Returns ``(request, transport,
    session)``; logout ignores the returned session (its durability is the native
    flush, not a resolver-side save) but still runs ``require_session`` for its
    rejection side effect.
    """
    request = request_from_info(info, family_label=_AUTH_FAMILY_LABEL)
    transport = sessions.classify_transport(request)
    if not supported(transport):
        raise ConfigurationError(unsupported_message)
    session = sessions.require_session(request, transport)
    return request, transport, session


def _login_result_payload(
    payload_cls: type[_GeneratedPayload],
    slot: str,
    user: _User | None,
) -> object:
    """Build the failed-login envelope when ``user`` is ``None``, else the success payload.

    The shared two-line payload construction both login bodies (sync + async) open
    their post-authenticate step with. Building
    the failed envelope is a pure construction with no session mutation, so callers
    build the payload here and THEN early-return on the failed case, preserving both
    the failed-login early return and the payload-before-mutation ordering.

    The failed envelope is the ONE undifferentiated one (spec-040 Decision 5):
    ``node``/``result`` is ``None`` and ``errors`` carries a single non-field-keyed
    entry - the ``field_error("", ...)`` empty-path leaf owns the ``"__all__"``
    sentinel. No error code, deliberately: wrong-password / unknown-user /
    inactive-under-``ModelBackend`` / unstorable credential collapse to a
    byte-identical payload (the enumeration guard).
    """
    if user is None:
        error = field_error("", _INCORRECT_CREDENTIALS_MESSAGE)
        return payload_cls(errors=[error], **{slot: None})
    return payload_cls(errors=[], **{slot: user})


def _login_authenticate(
    holder_cls: _AuthHolderMeta,
    info: Info[object, object],
    username: str,
    password: str,
) -> tuple[object, sessions.Transport, SessionBase, type[_GeneratedPayload], str, _User | None]:
    """Run the all-sync login prologue: classify, capability, gate, preflight, authenticate.

    Runs steps 1-5 of the login state machine with NO session mutation:

    1. resolve + classify the transport (``sessions.classify_transport``);
    2. capability check - a WebSocket login is rejected here, BEFORE authentication
       or any session mutation (``sessions.login_supported``); a missing session
       middleware is the actionable ``"session"`` configuration error
       (``sessions.require_session``);
    3. the permission gate (``data`` carries only the attempted ``username``, NEVER
       the password, so an account-scoped rate-limit gate can key on it; a denial is
       the top-level ``GraphQLError`` and credentials are never checked);
    4. the shared storability preflight - a lone-surrogate credential is not UTF-8
       encodable and would crash ``authenticate`` into a raw ``UnicodeEncodeError``
       (the DB ``USERNAME_FIELD`` lookup / the password hasher's ``.encode()``), and a
       credential holding an embedded NUL is one Django's own ``AuthenticationForm``
       refuses (``ProhibitNullCharactersValidator``) and PostgreSQL cannot bind into
       that lookup (a raw ``DataError``), so either short-circuits to the SAME
       undifferentiated envelope (``user`` ``None``) without calling ``authenticate``,
       reusing the ONE write-side ``unstorable_text_error`` primitive;
    5. exactly ONE ``authenticate(request, username=, password=)`` call - no local
       user-model query (the actor-not-lookup rule).

    Returns ``(request, transport, session, payload_cls, slot, user)``; ``user`` is
    ``None`` for both the unstorable and the failed-authentication cases (the caller
    maps either to ``_login_result_payload``'s failed envelope without touching the session). This is
    sync-only so BOTH the native sync body and the native async body (inside its one
    ``sync_to_async`` boundary) reuse it without duplicating the state machine.
    """
    request, transport, session = _transport_prologue(
        info,
        supported=sessions.login_supported,
        unsupported_message=_WEBSOCKET_LOGIN_UNSUPPORTED,
    )
    resolvers.authorize_or_raise(holder_cls, info, "login", {"username": username}, instance=None)
    payload_cls = resolvers.payload_cls_for(holder_cls)
    # The login holder's primary is bound at finalize (``bind_auth_mutations``), before
    # any request reaches this prologue.
    slot = payload_object_slot(require_class(holder_cls._primary_type, DjangoType))
    unstorable = (
        unstorable_text_error("username", username) is not None
        or unstorable_text_error("password", password) is not None
    )
    user = (
        None
        if unstorable
        else auth.authenticate(
            # basedpyright: the request is ``object`` here (a Django ``HttpRequest`` or, on
            # Channels HTTP, the request-like ``ChannelsRequestAdapter``); Django's contract
            # types ``authenticate``'s request as ``HttpRequest | None`` and hands it to each
            # backend untouched
            request,  # pyright: ignore[reportArgumentType]
            username=username,
            password=password,
        )
    )
    return request, transport, session, payload_cls, slot, user


def _set_request_actor(request: HttpRequest, actor: _User | AnonymousUser) -> None:
    """Make ``request.user`` and ``request.auser()`` answer ``actor``.

    ``AuthenticationMiddleware`` installs the two accessors with separate caches, and
    before Django 6.1 the synchronous ``login`` / ``logout`` replace ``request.user``
    alone. From 6.1 on they replace both, so only two cases need this: a failure, and
    code that a login's session rotation runs before Django replaces them. An accessor
    the request does not have is not added. Adapted from Django 6.1's
    ``auth._set_auth_user`` (BSD; LICENSE.django).
    """
    if hasattr(request, "user"):
        request.user = actor
    if hasattr(request, "auser"):

        async def auser() -> _User | AnonymousUser:
            return actor

        request.auser = auser


def _undo_django_http_login(request: HttpRequest) -> None:
    """Make both actor accessors anonymous and flush the session."""
    _set_request_actor(request, AnonymousUser())
    request.session.flush()


async def _undo_login_in_worker(undo: Callable[[], None], primary: BaseException) -> None:
    """Run ``undo`` in the thread-sensitive worker and wait for it to end.

    A cancelled ``sync_to_async`` call may still be running in the worker, which is one
    thread, so ``undo`` starts after that call has ended and sees all that it wrote. The
    caller then re-raises ``primary``, the failure being handled. An ordinary ``undo``
    failure raises ``primary`` here, chained via ``__context__`` (PEP 3134). A
    cancellation that lands meanwhile does not end the wait; it is raised after it, in
    place of ``primary``.
    """
    undoing = asyncio.ensure_future(sync_to_async(undo)())
    outcome = primary
    while not undoing.done():
        with contextlib.suppress(asyncio.CancelledError):
            _ = await asyncio.wait((undoing,))
            continue
        outcome = asyncio.CancelledError()
    if undoing.cancelled():
        outcome = asyncio.CancelledError()
    else:
        try:
            undoing.result()
        except Exception:  # noqa: BLE001 - cleanup failure must not mask the primary
            raise outcome  # noqa: B904 - cleanup failure chains via __context__ (PEP 3134)
    if outcome is not primary:
        raise outcome


def _django_http_login_establish(request: HttpRequest, user: _User) -> None:
    """Establish + durably persist the Django HTTP session; compensate fail-closed.

    Django's native ``login`` performs session rotation (``cycle_key`` for
    anonymous->auth, ``flush`` for a different / hash-mismatched user), selects the
    backend from ``user.backend`` (never a framework second lookup), writes the auth
    keys, assigns ``request.user``, rotates CSRF, and fires ``user_logged_in`` (which
    updates ``user.last_login``); both actor accessors are set before it, so a receiver
    reads the new actor from either. The explicit ``request.session.save()`` then makes
    a store failure a GraphQL execution error BEFORE any success payload; the
    ``modified`` flag is deliberately left set so ``SessionMiddleware`` still saves
    and emits the rotated cookie (clearing it would suppress the cookie transition
    that makes the durable session usable).

    On ANY failure here (a backend-selection ``ValueError``, a ``cycle_key`` / ``flush`` /
    ``save`` store outage or a raising ``user_logged_in`` receiver, for example) the local
    actor is made anonymous and the session is flushed - clearing the in-memory auth keys
    AND deleting what is stored under the key it then holds, if anything. That can be the
    session the request came with, when the login had not replaced it. If cleanup
    also raises an ordinary ``Exception``, the ORIGINAL failure is re-raised with the
    cleanup error chained via ``__context__`` (PEP 3134), never a false clean-state
    claim, and never a success payload. A cancellation or process-level exception raised
    by the cleanup propagates itself, with the original failure as its ``__context__``.
    This path holds no asyncio lock - the lock is Channels-scope-only.
    """
    try:
        _set_request_actor(request, user)
        auth.login(request, user)
        request.session.save()
    except BaseException as primary:  # incl. asyncio.CancelledError: compensate + re-raise
        try:
            _undo_django_http_login(request)
        except Exception:  # noqa: BLE001 - cleanup failure must not mask the primary
            raise primary  # noqa: B904 - cleanup failure chains via __context__ (PEP 3134)
        raise


async def _channels_http_login_establish(
    request: ChannelsRequestAdapter,
    session: SessionBase,
    user: _User,
) -> None:
    """Establish + durably persist the Channels HTTP session; compensate fail-closed.

    The Channels twin of ``_django_http_login_establish``: the async login body awaits
    it, and the sync body runs it through its one ``async_to_sync`` bridge. The package
    router serves no GraphQL over HTTP, so the scope comes from a consumer the project
    mounted itself. ``channels.auth.login``
    (a ``database_sync_to_async`` callable) performs the same rotation, selects the
    backend from ``user.backend``, writes the auth keys, sets ``scope["user"]``, and
    fires ``user_logged_in`` (``request=None``, but ``update_last_login`` keys on
    ``user`` so ``last_login`` still updates). Channels' ``login`` does NOT persist
    the written keys, so the explicit ``await session.asave()`` is the durability
    step the transport contract requires before success; Channels' response
    middleware then sends the cookie.

    The whole critical section runs under the per-scope ``asyncio.Lock`` acquired
    ONCE here (``scope_session_lock`` is non-reentrant, so compensation runs inside
    the already-held lock and calls no helper that re-acquires it). Compensation
    makes the scope actor anonymous and flushes the session (clearing the in-memory
    auth keys AND deleting its durable row, if it has one) through
    ``_undo_login_in_worker``: a cancelled ``login`` or save may still be running in the
    worker thread. An ordinary cleanup failure is chained onto the original failure via
    ``__context__`` (PEP 3134), while a cleanup-time cancellation propagates with the
    original in its ``__context__`` chain.
    """
    from channels.auth import login as channels_login  # noqa: PLC0415 - channels is optional

    scope = require(request.scope, is_mutable_mapping)
    async with sessions.scope_session_lock(scope):

        def undo_login() -> None:
            scope["user"] = AnonymousUser()
            session.flush()

        try:
            # basedpyright: channels-stubs types ``login``'s scope as its private ``_ChannelScope``
            # (a WebSocket scope); ``login`` only reads the ``session`` / ``user`` keys and writes
            # ``user``, on the HTTP scope handed here
            await channels_login(scope, user)  # pyright: ignore[reportArgumentType]
            await session.asave()
        except BaseException as primary:  # incl. asyncio.CancelledError: compensate + re-raise
            await _undo_login_in_worker(undo_login, primary)
            raise


def _login_resolve_body(
    holder_cls: _AuthHolderMeta,
    info: Info[object, object],
    *,
    username: str,
    password: str,
) -> object:
    """Run the native SYNC login body: prologue, then the transport critical section.

    Handles Django HTTP under synchronous execution directly, and a directly-invoked
    Strawberry ``SyncGraphQLHTTPConsumer`` (a classified Channels HTTP scope) through
    a SINGLE ``async_to_sync`` bridge at the private transport boundary (the
    one permitted sync->async hop; an async Channels consumer instead awaits the
    native async body). The package router serves no HTTP at all (spec-046
    Decision 2 gives HTTP to the consumer's own Django ASGI application), so a
    Channels HTTP scope reaches here only from a consumer the project mounted
    itself. The success payload is constructed BEFORE the session is
    mutated (step 6) so a payload-construction failure cannot create a session the
    client never sees, and it holds the authenticated user OBJECT (not a scalar
    snapshot) so nested GraphQL fields resolve after login and observe the
    signal-updated ``last_login``.
    """
    request, transport, session, payload_cls, slot, user = _login_authenticate(
        holder_cls,
        info,
        username,
        password,
    )
    payload = _login_result_payload(payload_cls, slot, user)
    if user is None:
        return payload
    # ``sessions.classify_transport`` returns a Channels transport only for a
    # ``ChannelsRequestAdapter`` and ``DJANGO_HTTP`` only for an ``HttpRequest``;
    # ``sessions.login_supported`` already rejected ``CHANNELS_WEBSOCKET``.
    if transport is sessions.Transport.CHANNELS_HTTP:
        channels_request = require_instance(request, ChannelsRequestAdapter)
        async_to_sync(_channels_http_login_establish)(channels_request, session, user)
    else:
        _django_http_login_establish(require_instance(request, HttpRequest), user)
    return payload


async def _login_resolve_body_async(
    holder_cls: _AuthHolderMeta,
    info: Info[object, object],
    *,
    username: str,
    password: str,
) -> object:
    """Run the native ASYNC login body: bridge Django HTTP, await Channels HTTP natively.

    A Django ``HttpRequest`` under async execution stays inside the existing
    thread-sensitive sync boundary (``sync_to_async`` around the sync body
    exactly once - the same bridge the other auth fields use). A Channels WebSocket
    takes that arm too, and the sync body's prologue refuses it. A classified Channels
    HTTP scope runs the all-sync prologue (gate + preflight + ``authenticate``) inside
    ONE sync boundary, constructs the success payload before mutation, then awaits the
    native ``channels.auth.login`` + ``session.asave()`` establishment - no nested
    ``async_to_sync``. The transport classification runs on the event loop (pure, no
    ORM), so it never trips ``SynchronousOnlyOperation``.

    A sync body the worker has begun can go on after a cancellation and sign in, so the
    bridged arm undoes a login that did (``_undo_login_in_worker``) before the cancellation
    propagates. A body still queued then never runs, and one that fails needs no undo here.
    """
    request = request_from_info(info, family_label=_AUTH_FAMILY_LABEL)
    if sessions.classify_transport(request) is not sessions.Transport.CHANNELS_HTTP:
        signed_in = False

        def login() -> object:
            nonlocal signed_in
            payload = _login_resolve_body(holder_cls, info, username=username, password=password)
            signed_in = not read_attr(payload, "errors")
            return payload

        def undo_login() -> None:
            # A refused login left the session alone, and so does its undo.
            if signed_in:
                _undo_django_http_login(require_instance(request, HttpRequest))

        try:
            return await sync_to_async(login)()
        except asyncio.CancelledError as primary:
            await _undo_login_in_worker(undo_login, primary)
            raise
    request, _transport, session, payload_cls, slot, user = await sync_to_async(
        _login_authenticate,
    )(holder_cls, info, username, password)
    payload = _login_result_payload(payload_cls, slot, user)
    if user is None:
        return payload
    # The same ``info`` classified as ``CHANNELS_HTTP`` above, and
    # ``sessions.classify_transport`` returns that only for a ``ChannelsRequestAdapter``.
    await _channels_http_login_establish(
        require_instance(request, ChannelsRequestAdapter),
        session,
        user,
    )
    return payload


def _logout_prologue(
    holder_cls: _AuthHolderMeta,
    info: Info[object, object],
) -> tuple[object, sessions.Transport, type[_GeneratedPayload]]:
    """Run the all-sync logout prologue: classify, capability, missing-session, gate, payload class.

    Runs steps 1-3 of the logout state machine with NO session mutation:

    1. resolve + classify the transport (``sessions.classify_transport``), then the
       capability check - a signed-cookie-engine WebSocket logout is rejected here,
       BEFORE any teardown (``sessions.logout_supported``); a missing session
       middleware is the actionable ``"session"`` configuration error
       (``sessions.require_session``);
    2. the permission gate (the model-less denial target reads the holder
       ``__name__`` - the pinned ``"Not authorized to logout Session."`` string);
    3. resolve the ``{ ok, errors }`` payload class without mutating the session.

    Returns ``(request, transport, payload_cls)``. ``require_session`` is called for
    its rejection side effect; its return is unused because logout's durability is
    the native flush, not a resolver-side save.
    """
    request, transport, _session = _transport_prologue(
        info,
        supported=sessions.logout_supported,
        unsupported_message=_WEBSOCKET_LOGOUT_UNSUPPORTED,
    )
    resolvers.authorize_or_raise(holder_cls, info, "logout", None, instance=None)
    # The logout holder's payload is the bind-materialized model-less ``LogoutPayload``.
    payload_cls = resolvers.payload_cls_for(holder_cls)
    return request, transport, payload_cls


def _logout_observation(
    request: object,
    payload_cls: type[_GeneratedPayload],
) -> tuple[bool, object]:
    """Capture the pre-teardown ``ok`` observation and build the logout payload from it.

    The shared pair both logout teardowns open their critical section with:
    ``ok`` is whether an authenticated actor existed
    (the ONE anonymity definition shared with ``current_user``) and the
    ``{ ok, errors }`` payload is constructed BEFORE any session mutation, so ``ok``
    describes the state being transitioned and payload construction cannot fail after
    teardown. The Channels caller invokes this inside the held per-scope lock, where
    the observation is captured.
    """
    ok = _authenticated_actor_or_none(request) is not None
    return ok, payload_cls(ok=ok, errors=[])


async def _channels_logout(
    request: ChannelsRequestAdapter,
    payload_cls: type[_GeneratedPayload],
) -> object:
    """Run the Channels twin of the Django HTTP logout under the scope lock.

    ``channels.auth.logout`` (a ``database_sync_to_async`` callable) fires
    ``user_logged_out`` when the scope actor is signed in (Django's own ``logout`` fires
    it for an anonymous one too), then ``session.flush()`` (the durable invalidation: on a
    server-side engine the record is deleted so the old cookie can never be
    reclaimed, and on Channels HTTP the response middleware sees the emptied session
    and deletes/replaces the browser cookie), then sets
    ``scope["user"] = AnonymousUser()``. Channels' flush is itself durable, so no
    explicit ``asave()`` is added here (it would only store the emptied session as a new
    row, which on Channels HTTP the session middleware does once anyway); logout's
    durability requirement is complete via the native teardown, unlike login's key-write
    which needs the explicit save.

    The whole critical section runs under the per-scope ``asyncio.Lock`` acquired
    ONCE here (``scope_session_lock`` is non-reentrant): the under-lock actor capture
    (the ``ok`` observation), payload construction, native teardown, and failure
    handling are atomic against any other operation multiplexed on the same Channels
    connection. On failure the scope actor is made anonymous and the
    error propagates - never a false ``{ok: true}`` and never a claimed clean durable
    state the teardown did not achieve.

    The teardown ALSO runs inside ``utils/sessions.py::actor_transition``, which is
    the exclusion the WebSocket revalidation shares (spec-046 Decision 16): the
    scope lock serializes this teardown against other same-scope session
    mutations, and it is the only lock the auth layer owns, so on its own it gives
    NO ordering at all against the transport layer's revalidation checkpoints.
    ``actor_transition`` acquires the connection's actor lease, which those
    checkpoints hold across their whole validate / commit / send sequence, so the
    two state machines are mutually exclusive in both directions: a checkpoint
    cannot authorize a frame - by a session read or from its positive-window cache
    - anywhere inside this teardown, and this teardown cannot complete while a
    frame authorized before it is still being written to the socket.

    **Lock order.** This is the ONE site that holds both, and the order is the
    scope session lock OUTER, the actor lease INNER; nothing holding the lease ever
    reaches the auth layer, so the order is acyclic (see
    ``utils/sessions.py``'s connection-actor-lease section). The lease is held
    across the native teardown, so a ``user_logged_out`` receiver must not itself
    wait on a WebSocket send for this connection.

    The ``was_authenticated`` latch is read from the ``ok`` observation - the actor
    captured under this lock, before the teardown replaces it - so a WebSocket
    connection's provenance survives its own logout, and the next checkpoint can
    refuse it without a session read. The consequence on a WebSocket of the package's
    own consumer, pinned in ``consumers.py``'s module docstring: a signed-in actor's
    teardown is a connection-scoped revocation event, so the socket is closed at its
    next protected checkpoint and this payload does not reach the client. A consumer
    the project injects has no such checkpoint.
    """
    from channels.auth import logout as channels_logout  # noqa: PLC0415 - channels is optional

    scope = require(request.scope, is_mutable_mapping)
    async with sessions.scope_session_lock(scope):
        ok, payload = _logout_observation(request, payload_cls)
        async with actor_transition(scope, was_authenticated=ok):
            try:
                # basedpyright: channels-stubs types ``logout``'s scope as its private
                # ``_ChannelScope`` (a WebSocket scope); ``logout`` only reads the ``session`` /
                # ``user`` keys and writes ``user``
                await channels_logout(scope)  # pyright: ignore[reportArgumentType]
            except BaseException:  # incl. CancelledError: anonymize, then re-raise
                scope["user"] = AnonymousUser()
                raise
            return payload


def _logout_resolve_body(holder_cls: _AuthHolderMeta, info: Info[object, object]) -> object:
    """Run the native SYNC logout body: prologue, then the transport critical section.

    ``ok`` is ``true`` only when an authenticated actor existed before
    teardown, and an already-anonymous logout returns ``{ok: false, errors: []}``
    after still flushing any residual session data (idempotent teardown with an
    observational result). A Channels WebSocket cannot reach the sync body (the
    router's WS consumer is async), but is routed through the same ``async_to_sync``
    bridge as a Channels HTTP scope for completeness.
    """
    request, transport, payload_cls = _logout_prologue(holder_cls, info)
    # ``sessions.classify_transport`` returns ``DJANGO_HTTP`` only for an ``HttpRequest``
    # and a Channels transport only for a ``ChannelsRequestAdapter``.
    if transport is sessions.Transport.DJANGO_HTTP:
        # The Django HTTP teardown. Django's native ``logout`` fires
        # ``user_logged_out``, then ``request.session.flush()``
        # (``clear()`` + ``delete()``: the durable invalidation, no resolver-side save), then
        # assigns ``request.user = AnonymousUser()``; it runs unconditionally, including for an
        # anonymous request carrying residual session data. Both actor accessors are made
        # anonymous after it, on success and on ANY failure (a raising ``user_logged_out``
        # receiver before flush, a store outage during ``flush`` / ``delete``), and an error
        # propagates - never a false ``{ok: true}``. No asyncio lock: the scope lock is
        # Channels-scope-only.
        http_request = require_instance(request, HttpRequest)
        _ok, payload = _logout_observation(http_request, payload_cls)
        try:
            auth.logout(http_request)
        finally:
            _set_request_actor(http_request, AnonymousUser())
        return payload

    channels_request = require_instance(request, ChannelsRequestAdapter)
    return async_to_sync(_channels_logout)(channels_request, payload_cls)


async def _logout_resolve_body_async(
    holder_cls: _AuthHolderMeta,
    info: Info[object, object],
) -> object:
    """Run the native ASYNC logout body: bridge Django HTTP, await Channels natively.

    A classified Channels scope (HTTP, or a server-side-engine WebSocket) runs the
    all-sync prologue (gate + capability + payload class) inside ONE sync boundary,
    then awaits the native ``channels.auth.logout`` teardown - no nested
    ``async_to_sync``.
    """
    request = request_from_info(info, family_label=_AUTH_FAMILY_LABEL)
    if sessions.classify_transport(request) is sessions.Transport.DJANGO_HTTP:
        return await sync_to_async(_logout_resolve_body)(holder_cls, info)
    request, _transport, payload_cls = await sync_to_async(_logout_prologue)(holder_cls, info)
    # The same ``info`` classified as a Channels transport above, and
    # ``sessions.classify_transport`` returns that only for a ``ChannelsRequestAdapter``.
    return await _channels_logout(require_instance(request, ChannelsRequestAdapter), payload_cls)


def login_mutation(
    *,
    permission_classes: Iterable[type[object]] | None = None,
    description: str | None = None,
    deprecation_reason: str | None = None,
    directives: Sequence[object] = (),
) -> object:
    """Return the ``login(username:, password:)`` session mutation field (Decision 5).

    Two flat non-null ``String`` arguments (the ``username`` kwarg maps onto the
    user model's ``USERNAME_FIELD`` inside ``ModelBackend``, so an email-login
    custom user model works unchanged), resolving to the bind-materialized
    ``LoginPayload`` (the uniform object slot typed as the consumer's primary
    user ``DjangoType`` + the frozen ``errors`` envelope). ``permission_classes``
    defaults to the explicit empty list (allow-any - the documented auth
    inversion of deny-by-default).
    """
    return _make_auth_field(
        _LOGIN_SURFACE,
        "Login",
        permission_classes,
        sync_body=_login_resolve_body,
        async_body=_login_resolve_body_async,
        arguments=[("username", str), ("password", str)],
        return_annotation=_lazy_ref(
            payload_type_name(_LOGIN_PAYLOAD_BASE_NAME),
            INPUTS_MODULE_PATH,
        ),
        description=description,
        deprecation_reason=deprecation_reason,
        directives=directives,
    )


def logout_mutation(
    *,
    permission_classes: Iterable[type[object]] | None = None,
    description: str | None = None,
    deprecation_reason: str | None = None,
    directives: Sequence[object] = (),
) -> object:
    """Return the argument-less ``logout`` session mutation field (Decision 5).

    Resolves to the bind-materialized model-less ``LogoutPayload`` (the pinned
    ``{ ok: Boolean!, errors: [FieldError!]! }`` shape the plain form froze).
    ``ok`` is whether an authenticated session existed before the (idempotent)
    teardown. A logout-only schema needs NO registered user type - its payload
    references no user type and the surface-keyed bind never resolves one
    (Decision 8's structural exemption).
    """
    return _make_auth_field(
        _LOGOUT_SURFACE,
        "Session",
        permission_classes,
        sync_body=_logout_resolve_body,
        async_body=_logout_resolve_body_async,
        arguments=[],
        return_annotation=_lazy_ref(
            payload_type_name(_LOGOUT_PAYLOAD_BASE_NAME),
            INPUTS_MODULE_PATH,
        ),
        description=description,
        deprecation_reason=deprecation_reason,
        directives=directives,
    )


def derive_register_fields(user_model: type[AbstractBaseUser]) -> tuple[str, ...]:
    """Return the register input's narrowed field tuple for ``user_model`` (Decision 6).

    The exact rule: ``USERNAME_FIELD`` first, then each distinct
    ``REQUIRED_FIELDS`` entry in declaration order, then ``password`` exactly
    once, deduplicated (an entry repeating ``USERNAME_FIELD`` or ``password``
    appears once). The tuple selects; the input lists the selection in the model's
    column order (``mutations/inputs.py::editable_input_fields``). Takes the model as an
    argument - never reading ``get_user_model()`` inline - so both the default and a
    custom-``USERNAME_FIELD`` / custom-``REQUIRED_FIELDS`` model are directly
    testable with a test-scoped model (no ``AUTH_USER_MODEL`` swap). A
    ``REQUIRED_FIELDS`` that is not a list or tuple (Django's own ``auth.E001``
    rule), or an entry that is not a string, raises a ``ConfigurationError``
    naming the model. Unknown / non-editable / reverse
    names are rejected by DELEGATING to the standard ``editable_input_fields``
    validation (which already raises a ``ConfigurationError`` naming field +
    model), never a re-implemented check. Known account-control fields
    (``is_active`` / ``is_staff`` / ``is_superuser`` / ``groups`` /
    ``user_permissions``) are rejected if a custom model places them in
    ``USERNAME_FIELD`` or ``REQUIRED_FIELDS``. This keeps privilege and
    activation state server-owned instead of silently turning an unusual
    user-model declaration into public registration input.
    """
    model_name = user_model.__name__
    # django-stubs declares ``USERNAME_FIELD`` / ``REQUIRED_FIELDS`` only on ``AbstractUser`` /
    # ``AbstractBaseUser``, so both are read by name.
    username_field = str(read_attr(user_model, "USERNAME_FIELD"))
    required_fields = read_attr(user_model, "REQUIRED_FIELDS")
    # The real class: a lazy proxy is no list or tuple.
    if not issubclass(type(required_fields), (list, tuple)):
        raise ConfigurationError(
            f"register_mutation() needs {model_name}.REQUIRED_FIELDS to be a list or "
            f"tuple; got {required_fields!r}.",
        )
    names = [username_field]
    for entry in iter_of(required_fields):
        if not is_str(entry):
            raise ConfigurationError(
                f"register_mutation() needs every {model_name}.REQUIRED_FIELDS entry to be "
                f"a field name string; got {entry!r}.",
            )
        names.append(entry)
    names.append("password")
    deduped = tuple(dict.fromkeys(names))
    protected = sorted(_REGISTER_PROTECTED_FIELDS.intersection(deduped))
    if protected:
        raise ConfigurationError(
            f"register_mutation() cannot auto-expose protected user field(s) {protected!r} "
            f"derived from {model_name}.USERNAME_FIELD / REQUIRED_FIELDS; remove "
            "those fields from the automatic registration surface and initialize account "
            "privileges and activation state in server-owned registration logic.",
        )
    # Delegate unknown / non-editable / reverse-name rejection to the standard
    # narrowing validation (single-sited message naming field + model).
    _ = editable_input_fields(user_model, fields=deduped, operation_kind=CREATE)
    return deduped


def _register_write_step(
    mutation_cls: type[DjangoMutation],
    instance: models.Model | None,
    decoded: _ModelDecoded,
    *,
    specs: Sequence[InputFieldSpec],
) -> models.Model | StepFailure:
    """Run the register ``write_step``: check + hash the password, then the shared tail.

    The captured password is preflighted first: ``None``, a non-``str`` and an
    unstorable text are each the ``password`` field's error.
    ``validate_password(raw_password, user)`` then runs with the constructed (unsaved)
    instance so ``UserAttributeSimilarityValidator`` compares against the
    submitted username/email. A failure is keyed to the ``password`` input field
    DIRECTLY at the call site (a deliberate non-reuse: ``validate_password`` raises a list-style
    ``ValidationError`` with no ``error_dict``, and the generic
    ``validation_error_to_field_errors`` mapper would key it to the ``"__all__"``
    sentinel), under the name the executing schema published for it
    (the ``password`` spec's ``graphql_name``). Success hashes via ``set_password`` BEFORE
    ``full_clean()`` (the ``password`` column validates against the hash, never
    the raw input), then delegates ``full_clean`` -> ``save`` (a race
    ``IntegrityError`` or a save-time ``ValidationError`` -> envelope) -> M2M to
    the shared model write tail, which
    keys every ``full_clean`` error to the GraphQL input field the client sent
    through ``specs``, the request's published specs (``first_name`` -> ``firstName``
    by default; ``utils/inputs.py::published_input_specs``) - the
    preflight, ``validate_password`` and ``set_password`` are the ONLY auth-specific
    steps.
    """
    # The row is constructed from ``get_user_model()``, which Django admits without
    # requiring an ``AbstractBaseUser`` subclass, and the register bind refuses no
    # such model; this step reads only the ``set_password`` / password-validator
    # surface of the stub's user type.
    user = cast("_User", decoded.target)
    # The bind stashes ``password`` as an ``EXCLUDED`` spec (spec-040 Decision 6), so the decode
    # captured it beside the row, never on it. It is a required input field unless the user
    # model redeclares its column with a default, ``null=True`` or ``blank=True``; an omitted
    # one reads ``None``.
    raw_password = decoded.excluded_values.get("password")
    password = next(spec.graphql_name for spec in specs if spec.input_attr == "password")
    if raw_password is None:
        # The user model's ``password`` column's message, as the decode's explicit-null
        # refusal answers it.
        password_column = require(type(user)._meta.get_field("password"), is_concrete_field)
        return resolvers.StepFailure([null_field_error(password, password_column)])
    if not isinstance(raw_password, str):
        return resolvers.StepFailure(
            [field_error(password, "Invalid password.", codes=FIELD_ERROR_CODE_INVALID)],
        )
    # ``password`` rides the ``EXCLUDED`` capture seam, so it bypasses the shared decode's
    # scalar storability preflight (``decode_scalar_leaf``) that every other input
    # scalar - including this register's own ``username`` - runs through. A
    # lone-surrogate password passes ``validate_password`` (none of its validators
    # encode the text) and then crashes ``set_password``'s hasher ``.encode()`` with a
    # raw ``UnicodeEncodeError``; a NUL-bearing one is what Django's own password forms
    # refuse (``ProhibitNullCharactersValidator``). Preflight it here via the SAME shared
    # primitive the model decode uses, so an unstorable password is the field-keyed
    # ``password`` envelope (byte-identical to how the shared decode already rejects such
    # a ``username``), never a top-level GraphQL error.
    text_error = unstorable_text_error(password, raw_password)
    if text_error is not None:
        return resolvers.StepFailure([text_error])
    try:
        validate_password(raw_password, user)
    except ValidationError as exc:
        codes = [leaf.code for leaf in exc.error_list if leaf.code]
        return resolvers.StepFailure([field_error(password, exc.messages, codes=codes)])
    user.set_password(raw_password)
    return resolvers._model_write_step(mutation_cls, instance, decoded, specs=specs)


def resolve_register_sync(
    mutation_cls: type[DjangoMutation],
    info: Info[object, object],
    data: object,
    id_: object,
) -> object:
    """Run the register create: the model pipeline with the password-aware write step.

    The pipeline's closing re-fetch applies no visibility hook, so a staff-only
    ``UserType.get_queryset`` does not hide the account it just created.
    """
    return resolvers.run_model_write(
        mutation_cls,
        info,
        data,
        id_,
        write_step=_register_write_step,
    )


def _synthesize_register_rider(
    permission_classes: tuple[type[object], ...],
) -> type[DjangoMutation]:
    """Synthesize the concrete ``Register`` rider class (spec-040 Decision 6).

    A package-declared ``DjangoMutation`` subclass whose ``__name__`` is pinned to
    ``Register`` so the UNCHANGED machinery emits ``RegisterPayload`` (the payload
    name derives only from ``mutation_cls.__name__``; there is no payload-name
    seam, and ``DjangoRegisterMutation`` stays reserved for a possible
    consumer-facing base follow-on). Created lazily on first factory call - never
    at module import - because creating it records a mutation declaration, and a
    consumer importing ``auth`` only for ``login_mutation`` must not get a phantom
    user input/payload materialized at bind. The class-body declaration runs the
    standard metaclass validation + mutation-ledger registration (including the
    declare-after-finalize reject).
    """
    user_model = get_user_model()
    register_fields = derive_register_fields(user_model)
    rider_permission_classes = list(permission_classes)

    @final
    class Register(DjangoMutation):
        """The synthesized register rider: a narrow ``create`` over ``get_user_model()``."""

        _auth_surface = _REGISTER_SURFACE

        @final
        class Meta:
            model = user_model
            operation = "create"
            # The narrowing wires NO relation-visibility helper of its own: the
            # stock user model's narrowed ``Meta.fields`` carries no relation input at
            # all, and a custom model whose ``REQUIRED_FIELDS`` names a forward FK gets
            # the standard ``<field>_id`` input through the shared decode's own relation
            # handling - so the rider inherits whatever the shared path does and adds
            # nothing, which is what keeps registration from acquiring a second,
            # auth-local visibility rule.
            fields = register_fields
            permission_classes = rider_permission_classes

        @classmethod
        @override
        def input_type_name(cls, meta: _ValidatedMutationMeta) -> str:
            """Pin the generated input's public name to ``RegisterInput`` (the name seam)."""
            del meta  # the register input name is fixed, not shape-derived.
            return _REGISTER_INPUT_NAME

        @classmethod
        @override
        def build_input(
            cls,
            meta: _ValidatedMutationMeta,
            primary_type: type[DjangoType],
        ) -> type[WithStrawberryObjectDefinition]:
            """Build the narrowed model-column input under the pinned ``RegisterInput`` name.

            The standard generator unchanged (``mutation_input_shape`` +
            ``build_mutation_input`` over the ``Meta.fields`` narrowing - ``email``
            optional per ``input_field_required``), with only the shape descriptor's
            ``type_name`` re-pinned so the class and its SDL name read
            ``RegisterInput`` instead of the deterministic shape-derived name.
            Materialized onto the standard ``mutations.inputs`` emit ledger so the
            distinct-shape collision raise still guards a consumer's own
            ``RegisterInput``. Stashes specs with ``password`` as kind ``EXCLUDED``
            (spec-040 Decision 6) so the shared model decode captures it out of construction.
            """
            model = meta.backing_model
            shape = mutation_input_shape(model, CREATE, fields=meta.fields)
            pinned = shape._replace(type_name=_REGISTER_INPUT_NAME)
            input_cls = build_mutation_input(model, pinned)
            materialize_mutation_input_class(
                input_cls.__name__,
                input_cls,
                "the input of the auth register mutation",
            )
            cls._input_field_specs, cls._model_fields_by_attr = mutation_input_field_specs(
                model,
                input_cls,
                shape.selected,
                excluded_attrs=_REGISTER_EXCLUDED_INPUT_FIELDS,
            )
            return input_cls

        _resolver_entry = f"{__name__}.resolve_register_sync"

    return Register


def register_mutation(
    *,
    permission_classes: Iterable[type[object]] | None = None,
    description: str | None = None,
    deprecation_reason: str | None = None,
    directives: Sequence[object] = (),
) -> object:
    """Return the ``register(data: RegisterInput!)`` mutation field (Decision 6).

    Synthesizes (once, cached through the auth declaration ledger) the
    ``Register`` rider and exposes it through ``DjangoMutationField``. Creating the
    rider records it in the mutation ledger, from which ``bind_mutations()`` binds it.
    Every call records it in the auth ledger, from which ``bind_auth_mutations()``
    validates its user type (spec-040 Decision 8); a call after finalization raises
    ``ConfigurationError``. ``registry.clear()`` drains both ledgers, so the next call
    synthesizes a fresh rider. A second call with a DIFFERENT
    ``permission_classes`` raises ``ConfigurationError`` (the fixed
    ``RegisterInput`` / ``RegisterPayload`` names cannot serve two
    permission-specialized classes); presentation kwargs never enter that key.
    """
    # Validate directives BEFORE either ledger is appended, under
    # ``DjangoMutationField``'s own label (the gate below re-reads the
    # materialized tuple): a rejected construction leaves no phantom rider
    # for ``bind_mutations`` / ``bind_auth_mutations`` to pick up.
    directives = validated_field_directives("DjangoMutationField", directives)
    rider_cls = _declare_auth_surface(
        _REGISTER_SURFACE,
        permission_classes,
        _synthesize_register_rider,
        model_less=False,
    )
    return DjangoMutationField(
        rider_cls,
        description=description,
        deprecation_reason=deprecation_reason,
        directives=directives,
    )


def bind_auth_mutations() -> None:
    """Bind the declared auth surfaces at phase 2.5 (spec-040 Decision 9).

    Called by ``types/finalizer.py`` AFTER the pre-bind emit-ledger reset and
    BEFORE ``bind_mutations()`` (the pinned slot - the ordering that keeps the
    register-arm user-type validation reachable, Decision 8). **Surface-keyed**:
    the ledger records which of the four surfaces was declared and the bind
    performs only the work those surfaces need - the user primary is resolved at
    most once and only when a user-typed surface (``login`` / ``register`` /
    ``current_user``) was declared, so a logout-only schema binds with no user
    type registered at all and a partial schema emits no orphan sibling payloads.
    Payload materialization rides the ONE ``build_payload_type`` builder + the
    existing ``mutations.inputs`` emit ledger; the ``current_user`` return
    alias rides the ``auth.queries`` ``make_input_namespace`` trio. Everything lands
    before ``strawberry.Schema(...)`` resolves the fields' lazy forward-refs.
    """
    # The auth ledger records only fixed-surface holders and the register rider,
    # each carrying its surface key and the bind's two output slots.
    declared = cast("tuple[_AuthLedgerEntry, ...]", iter_auth_mutations())
    if not declared:
        return
    by_surface = {declaration._auth_surface: declaration for declaration in declared}
    user_typed = [surface for surface in _USER_TYPED_SURFACES if surface in by_surface]
    primary = None
    if user_typed:
        # Resolved through ``registry.get`` - the SAME getter ``_resolve_primary_type`` uses, so
        # "what counts as a registered primary" stays single-sited (spec-040 Decision 8) - and
        # BEFORE ``bind_mutations()``, so the register rider's generic message can never
        # pre-empt this actionable one. ``None`` means no type is registered: several without a
        # declared primary fail ``types/finalizer.py::_audit_primary_ambiguity`` first.
        user_model = get_user_model()
        primary = registry.get(user_model)
        if primary is None:
            factories = " / ".join(_SURFACE_FACTORY_NAMES[surface] for surface in user_typed)
            raise ConfigurationError(
                f"auth {factories} declared with no registered DjangoType for the user model "
                f"{user_model.__name__}; declare a DjangoType with Meta.model = get_user_model() "
                "(mark it Meta.primary = True if the model has several types) so the auth "
                "surface has a user type to return.",
            )

    for surface, name, object_type in (
        (_LOGIN_SURFACE, _LOGIN_PAYLOAD_BASE_NAME, primary),
        (_LOGOUT_SURFACE, _LOGOUT_PAYLOAD_BASE_NAME, None),
    ):
        holder = by_surface.get(surface)
        if holder is not None:
            holder._primary_type = object_type
            payload_cls = build_payload_type(name, object_type=object_type)
            materialize_mutation_input_class(payload_cls.__name__, payload_cls)
            holder._payload_type_name = payload_cls.__name__

    current_user_holder = by_surface.get(_CURRENT_USER_SURFACE)
    if current_user_holder is not None:
        current_user_holder._primary_type = primary
        # Function-local import: ``queries`` imports this module, so the edge back
        # must stay lazy.
        from .queries import CURRENT_USER_ALIAS_NAME, materialize_current_user_alias  # noqa: PLC0415 - import cycle

        # A ``current_user`` holder is user-typed, so ``primary`` was resolved above.
        materialize_current_user_alias(CURRENT_USER_ALIAS_NAME, require_class(primary, DjangoType))
    # ``register`` needs no auth-side emit work: the rider is an ordinary
    # ``DjangoMutation``, so ``bind_mutations()`` (next in the pinned order)
    # materializes its ``RegisterInput`` / ``RegisterPayload``; this bind's
    # contribution is the register-arm user-type validation above.

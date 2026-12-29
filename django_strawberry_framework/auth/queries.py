"""The ``current_user()`` query-field factory + its return-alias namespace.

``current_user()`` returns the nullable session actor - ``request.user`` when
authenticated, ``null`` otherwise - typed as the consumer's primary user
``DjangoType`` through a bind-materialized ``strawberry.lazy`` alias
(spec-040 Decision 7). The resolver performs NO queryset work: no
``get_queryset`` re-run (a directory-shaped visibility hook must not make ``me``
return ``null`` for a logged-in user - the actor-not-lookup rule) and no
re-fetch. The actor is the request's own user object; if nothing has loaded that
user yet, reading its ``is_authenticated`` does.

The ``CurrentUserAlias`` module global is an EMIT artifact owned by a
``make_input_namespace`` trio (the blessed parked-global lifecycle, never a
hand-rolled ``setattr`` / ``delattr`` pair):
``bind_auth_mutations()`` pins the alias to the resolved user primary each
finalize, and the trio's ``clear_fn`` is this module's pre-bind
``register_subsystem_clear`` row, so the ledger is empty before each
re-materialize and a reload's different ``UserType`` class object never trips
the distinct-class collision guard.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from asgiref.sync import sync_to_async

from django_strawberry_framework.mutations import resolvers
from django_strawberry_framework.mutations.fields import _lazy_ref
from django_strawberry_framework.utils._narrowing import optional_annotation
from django_strawberry_framework.utils.inputs import make_input_namespace
from django_strawberry_framework.utils.permissions import request_from_info

from .mutations import (
    _AUTH_FAMILY_LABEL,
    _CURRENT_USER_SURFACE,
    _authenticated_actor_or_none,
    _make_auth_field,
)

if TYPE_CHECKING:
    from collections.abc import Callable, Iterable, Sequence

    from django.contrib.auth.models import _User
    from strawberry.types import Info

    from django_strawberry_framework.types.base import DjangoType

    from .mutations import _AuthHolderMeta

AUTH_QUERIES_MODULE_PATH = "django_strawberry_framework.auth.queries"

# The bind-materialized return-alias name the injected ``current_user`` return
# annotation forward-references; Strawberry resolves it to the concrete consumer
# ``UserType`` at schema build, so the SDL reads ``me: UserType``.
CURRENT_USER_ALIAS_NAME = "CurrentUserAlias"

# The parked global named by ``CURRENT_USER_ALIAS_NAME``. Annotation only: the name stays
# unbound until ``materialize_current_user_alias`` pins the resolved user primary here.
CurrentUserAlias: type[DjangoType]

materialize_current_user_alias: Callable[[str, type[DjangoType]], None]
clear_current_user_alias_namespace: Callable[[], None]
(
    _current_user_alias_names,
    materialize_current_user_alias,
    clear_current_user_alias_namespace,
) = make_input_namespace(
    AUTH_QUERIES_MODULE_PATH,
    _AUTH_FAMILY_LABEL,
    owner="auth.current_user_alias",
)


def _current_user_resolve_body(
    holder_cls: _AuthHolderMeta,
    info: Info[object, object],
) -> _User | None:
    """Return the session actor (or ``None``) after the permission gate (Decision 7).

    The actor is read before the gate, whose ``instance`` argument it is: the
    authenticated request user or ``None``. That read loads a user nothing has loaded
    yet, even for a caller the gate then denies; an error that escapes it propagates
    and the gate never runs. On the async path the whole body runs inside the one
    ``sync_to_async`` boundary, so the load never raises ``SynchronousOnlyOperation``.
    A denial is a top-level ``GraphQLError``; only after the gate passes does the
    nullable-return rule apply (allowed-but-anonymous -> ``null``, never an
    error). The AllowAny default gates nothing; a consumer who wants ``me`` to
    require authentication supplies an ``IsAuthenticated``-style class, which
    denies the anonymous caller with the ``GraphQLError`` instead of ``null``.
    """
    request = request_from_info(info, family_label=_AUTH_FAMILY_LABEL)
    # ``_authenticated_actor_or_none`` decides who is anonymous, for this field and for
    # ``logout``'s ``ok``.
    actor = _authenticated_actor_or_none(request)
    resolvers.authorize_or_raise(holder_cls, info, "current_user", None, instance=actor)
    return actor


def current_user(
    *,
    permission_classes: Iterable[type[object]] | None = None,
    description: str | None = None,
    deprecation_reason: str | None = None,
    directives: Sequence[object] = (),
) -> object:
    """Return the nullable session-actor query field (spec-040 Decision 7).

    The read-side member of the auth surface: a query FIELD (not a mutation)
    returning the consumer's primary user ``DjangoType`` or ``null`` for an
    anonymous request - nullable-by-contract (an anonymous session is an expected
    state, not an error), with no ``get_queryset`` re-run and no envelope (there
    is no ``ok`` / ``errors`` slot; ``me`` returns the user type directly).
    Declared through the same fixed-field path as ``login`` / ``logout`` (the
    ``CurrentUser`` permission holder, the AllowAny default, the
    one-declaration-per-process conflict rule) and typed through the
    bind-materialized ``CurrentUserAlias`` lazy forward-ref.
    """
    return _make_auth_field(
        _CURRENT_USER_SURFACE,
        "CurrentUser",
        permission_classes,
        sync_body=_current_user_resolve_body,
        # The async body is the whole sync body in ONE ``sync_to_async`` call (spec-040
        # Decision 10), so neither the actor read nor the gate runs on the event loop.
        async_body=sync_to_async(_current_user_resolve_body),
        arguments=[],
        return_annotation=optional_annotation(
            _lazy_ref(CURRENT_USER_ALIAS_NAME, AUTH_QUERIES_MODULE_PATH),
        ),
        description=description,
        deprecation_reason=deprecation_reason,
        directives=directives,
    )

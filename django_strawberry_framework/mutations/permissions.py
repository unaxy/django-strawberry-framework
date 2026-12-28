"""Shared mutation authorization: permission execution, model permissions, and model-less deny-by-default.

spec-036 Decision 15 owns the contract. It is separate from row visibility: ``get_queryset``
answers "may this caller see this row", a permission class "may this caller write it", and
"can view" is never "can write". ``DjangoModelPermission`` is the default of a model-backed
mutation and ``DenyAll`` a plain form's.

Each hook must be a SYNC method returning a ``bool``. A coroutine and any other truthy value
would pass a truthiness test, an authorization bypass, so ``_require_sync_bool_auth_result``
rejects every result that is not a ``bool``.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from django.contrib.auth import get_permission_codename

from django_strawberry_framework.exceptions import ConfigurationError
from django_strawberry_framework.utils import introspection
from django_strawberry_framework.utils._narrowing import (
    call_method,
    is_class,
    read_attr,
)
from django_strawberry_framework.utils.permissions import request_from_info
from django_strawberry_framework.utils.querysets import reject_async_in_sync_context
from django_strawberry_framework.utils.sessions import is_authenticated_actor

from .operations import _OPERATION_PERMISSION_ACTION

if TYPE_CHECKING:
    from collections.abc import Callable
    from typing import Protocol, TypeAlias

    from django.db import models
    from strawberry.types import Info
    from typing_extensions import TypeIs

    from django_strawberry_framework.forms.sets import DjangoFormMutation

    from .sets import DjangoMutation

    class _WritePermission(Protocol):
        """An instance of a validated ``Meta.permission_classes`` entry.

        Class-creation validation admits any class exposing a callable
        ``has_permission``; each class keeps its own signature for it
        (``DjangoModelPermission`` narrows ``mutation``), so only callability is shared.
        """

        @property
        def has_permission(self) -> Callable[..., object]: ...

    # A validated ``Meta.permission_classes`` entry: a zero-arg-constructible class
    # whose instances expose the ``has_permission`` write-authorization seam.
    WritePermissionClass: TypeAlias = type[_WritePermission]


# Appended to the ``SyncMisuseError`` a permission hook returning a coroutine raises. Its
# read-side twin is ``utils/permissions.py::_GATE_ASYNC_RECOURSE``; the two are deliberately NOT
# computed from a shared template the way the write-pipeline recourses are
# (``utils/querysets.py::sync_pipeline_recourse``): their clauses differ throughout, so a
# template would take a parameter per clause and pin nothing.
_PERMISSION_ASYNC_RECOURSE = (
    "A DjangoMutation runs its permission check synchronously, so it cannot await "
    "an async permission hook; redefine has_permission / check_permission as a sync "
    "method returning a bool, and ensure user.has_perm / auth backends return a bool."
)


def _require_sync_bool_auth_result(value: object, *, owner: str, method: str) -> bool:
    """Return a sync authorization bool; reject invalid results.

    The ONE write-authorization result contract every sync permission seam shares: each must
    return an actual ``bool``; a truthy coroutine or any other non-bool would silently read as
    "allow" under a truthiness test - an authorization bypass. An awaitable raises
    ``SyncMisuseError`` (a coroutine is closed first), any other non-``bool``
    ``ConfigurationError``.
    """
    allowed = reject_async_in_sync_context(
        value,
        owner=owner,
        method=method,
        context="mutation",
        recourse=_PERMISSION_ASYNC_RECOURSE,
    )
    if type(allowed) is not bool:
        raise ConfigurationError(
            f"{owner}.{method} must return a bool; got {allowed!r}. "
            "Authorization results are never coerced from truthiness.",
        )
    return allowed


def is_permission_class(value: object) -> TypeIs[WritePermissionClass]:
    """Whether ``value`` is a permission class: a class with a callable ``has_permission``.

    The hook is read statically (``utils/introspection.py::mro_attr``), so it comes back as
    stored and a ``classmethod`` (not itself callable) counts as the callable it binds to.
    """
    if not is_class(value):
        return False
    has_perm = introspection.mro_attr(value, "has_permission")
    return callable(has_perm) or isinstance(has_perm, classmethod)


def run_permission_classes(
    mutation_self: DjangoMutation | DjangoFormMutation,
    info: Info[object, object],
    operation: str,
    data: object,
    instance: models.Model | None,
) -> bool:
    """Run every ``Meta.permission_classes`` entry; deny as soon as one denies.

    The single body behind the default ``check_permission`` of ``DjangoMutation`` and of the plain
    ``DjangoFormMutation``, which is not its subclass, so one side cannot be fixed without the
    other. ``_require_sync_bool_auth_result`` holds each result to a real ``bool``. With no entries
    (``permission_classes = []``) every caller is allowed.
    """
    meta = type(mutation_self)._mutation_meta
    for permission_class in meta.permission_classes:
        allowed = _require_sync_bool_auth_result(
            permission_class().has_permission(
                info,
                type(mutation_self),
                operation,
                data,
                instance,
            ),
            owner=permission_class.__name__,
            method="has_permission",
        )
        if not allowed:
            return False
    return True


class DjangoModelPermission:
    """Default write-authorization: require the Django ``add`` / ``change`` / ``delete`` perm.

    The default ``Meta.permission_classes`` entry of a model-backed mutation, and the base to
    subclass for a custom class-based check (spec-036 Decision 15).

    A caller is authorized only when ``info.context.request.user`` is authenticated and holds
    ``<app_label>.<action>_<model_name>`` for the operation. An anonymous user is denied before
    ``has_perm`` is asked, so a backend that grants permissions to ``AnonymousUser`` does not open
    the write; a project that wants anonymous writes declares its own permission class or
    ``permission_classes = []``.
    """

    def has_permission(
        self,
        info: Info,
        mutation: type[DjangoMutation],
        operation: str,
        # basedpyright: consumer hook: a narrower base fails an override typing its own data
        data: Any,  # pyright: ignore[reportExplicitAny, reportAny]  # noqa: ANN401 - consumer hook; an override narrows it
        # basedpyright: consumer hook: an override typing ``Item | None`` fails a narrower base
        instance: Any = None,  # pyright: ignore[reportExplicitAny, reportAny]  # noqa: ANN401 - consumer hook; an override narrows it
    ) -> bool:
        """Return whether the request user is signed in and holds the perm for ``operation``.

        The checked model is the one ``mutation`` validated at declaration
        (``write_mixins.py::_ValidatedMutationMeta.backing_model``), whichever flavor it is.
        ``data`` and ``instance`` are there for an object-level subclass; this check ignores them.
        """
        del data, instance  # accepted for the spec signature; unused by the model check.
        request = request_from_info(info, family_label="DjangoMutation")
        user = read_attr(request, "user", None)
        if not is_authenticated_actor(user):
            return False
        model = mutation._mutation_meta.backing_model
        action = _OPERATION_PERMISSION_ACTION[operation]
        opts = model._meta
        codename = f"{opts.app_label}.{get_permission_codename(action, opts)}"
        # ``user.has_perm`` is sync Django auth; an awaitable / non-bool return
        # is the same authorization-bypass class ``_require_sync_bool_auth_result``
        # closes for ``has_permission`` / ``check_permission``.
        return _require_sync_bool_auth_result(
            call_method(user, "has_perm", codename),
            owner=type(user).__name__,
            method="has_perm",
        )


class DenyAll:
    """Deny-by-default write authorization for a model-less plain ``DjangoFormMutation``.

    What an unset ``Meta.permission_classes`` means on a plain form: it has no model for
    ``DjangoModelPermission`` to check (spec-038 Decision 11). A public plain-form write is the
    explicit opt-in ``Meta.permission_classes = []``.

    Internal: the plain form installs it, so a consumer never names it.
    """

    def has_permission(
        self,
        info: object,
        mutation: type[object],
        operation: str,
        data: object,
        instance: object = None,
    ) -> bool:
        """Deny every call: a plain form with no explicit ``permission_classes`` is closed."""
        del info, mutation, operation, data, instance  # a closed default reads none of them.
        return False

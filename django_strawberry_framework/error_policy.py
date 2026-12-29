"""``ErrorPolicy`` - what an unexpected exception says to a client in production.

The error classifier reads ``GraphQLError.original_error`` (spec-048 Decision 8).
Errors without an original exception, including parse and validation errors,
travel unchanged. An original exception that is a ``GraphQLError`` also travels
unchanged, unless it is graphql-core's refusal of a value a field's code gave it
(``extensions/error_policy.py::_is_engine_refusal``). That one, and an original
exception of any other type, is masked when masking is active. A refused variable
or argument is classified by the error graphql-core wrapped, not by the wrapper
(``extensions/error_policy.py::_raised_error``).

Each masked error carries a fresh ``uuid4().hex`` in its ``extensions``. The
server logs the same identifier with the original exception and traceback so an
operator can look up a reported failure.

``schema.py::DjangoSchema`` resolves the policy values through
``resolve_error_policy`` at construction, so invalid configuration fails when
the schema is built, not when an error is first masked. The enforcement seams
read Django's live DEBUG setting when applying the policy (spec-048 Decision 9).
Masking applies when the policy is enabled and DEBUG is anything other than the
boolean ``True``.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from typing import TYPE_CHECKING

from .conf import error_policy_setting
from .exceptions import ConfigurationError
from .utils import introspection
from .utils._narrowing import read_attr
from .utils.policies import resolve_policy

if TYPE_CHECKING:
    from collections.abc import Mapping

__all__ = (
    "DEFAULT_ERROR_POLICY",
    "ErrorPolicy",
    "new_correlation_id",
    "resolve_error_policy",
)


@dataclass(frozen=True)
class ErrorPolicy:
    """The immutable production error policy for one schema.

    ``enabled``
        Allow production masking. Defaults to ``True``. Django's runtime DEBUG
        gate still applies.

    ``message``
        The single stable string every masked error carries. It interpolates
        nothing from the original exception by construction: a message that
        embeds any part of what it is masking is not a mask.

    ``correlation_extension_key``
        The key the correlation identifier is published under in the GraphQL
        error's ``extensions`` map. Configurable because a deployment with an
        existing error contract may already have a name for this field.

    ``schema.error_policy`` is read-only (``schema.py::DjangoSchema.error_policy``).
    """

    enabled: bool = True
    message: str = "An unexpected error occurred."
    correlation_extension_key: str = "correlationId"

    def __post_init__(self) -> None:
        """Reject a malformed policy at construction, naming the offending field.

        Type tests are exact, so a ``str`` subclass never becomes the message or the
        extensions key a masked error carries.
        """
        if type(self.enabled) is not bool:
            raise ConfigurationError(
                f"ErrorPolicy.enabled must be a bool; got {introspection.describe(self.enabled)}.",
            )
        for name in ("message", "correlation_extension_key"):
            value = read_attr(self, name)
            if type(value) is not str or not value:
                raise ConfigurationError(
                    f"ErrorPolicy.{name} must be a non-empty string; got {introspection.describe(value)}.",
                )


#: The package default: masking on, a stable neutral message, the
#: ``correlationId`` extensions key. What a deployment gets by configuring
#: nothing, and the masking fallback of a schema that carries no policy.
DEFAULT_ERROR_POLICY = ErrorPolicy()


def resolve_error_policy(explicit: ErrorPolicy | Mapping[str, object] | None) -> ErrorPolicy:
    """Normalize the deployment's error policy once, at schema construction.

    Precedence, highest first: the ``DjangoSchema(error_policy=...)`` argument,
    the ``DJANGO_STRAWBERRY_FRAMEWORK["ERROR_POLICY"]`` setting, and the package
    defaults. An ``ErrorPolicy`` instance from either override slot is used as
    it is, having validated itself at construction; a mapping from either source
    is applied over the package defaults so a deployment overrides only what it
    cares about.

    The structural twin of ``resource_policy.py::resolve_resource_policy`` -
    both delegate the shared resolution contract to
    ``utils/policies.py::resolve_policy``, because a consumer who has learned
    how one schema-construction policy is configured has learned both.
    """
    return resolve_policy(
        explicit,
        policy_cls=ErrorPolicy,
        default=DEFAULT_ERROR_POLICY,
        read_setting=error_policy_setting,
        display_name="error policy",
        unit="option",
    )


def new_correlation_id() -> str:
    """Return a fresh 32-character lowercase hexadecimal correlation ID.

    A random UUID needs no coordination between processes. Its fixed-width
    format is easy to search in logs. Each masked error gets its own identifier
    so a response with multiple failures can point to each logged exception.
    """
    return uuid.uuid4().hex

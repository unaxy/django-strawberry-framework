"""Strawberry schema extensions supplied by django-strawberry-framework.

The optimizer's extension is not here: it is in ``optimizer/extension.py``.

:class:`~django_strawberry_framework.extensions.debug.DjangoDebugExtension` is not
re-exported from the package root, because it is not part of the default recipe
(spec-044 Decision 5)::

    from django_strawberry_framework.extensions import DjangoDebugExtension

:class:`~django_strawberry_framework.extensions.resource_policy.DjangoResourcePolicyExtension`
and
:class:`~django_strawberry_framework.extensions.error_policy.DjangoErrorPolicyExtension`
are root-exported too. ``DjangoSchema`` builds both for every operation, so only a plain
``strawberry.Schema`` needs them listed.
"""

from django_strawberry_framework.extensions.debug import DjangoDebugExtension
from django_strawberry_framework.extensions.error_policy import (
    DjangoErrorPolicyExtension,
)
from django_strawberry_framework.extensions.resource_policy import (
    DjangoResourcePolicyExtension,
)

__all__ = ["DjangoDebugExtension", "DjangoErrorPolicyExtension", "DjangoResourcePolicyExtension"]

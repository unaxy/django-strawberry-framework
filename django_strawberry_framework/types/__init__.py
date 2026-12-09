"""Type-system subsystem - ``DjangoType``, field/relation conversion, Relay integration, and finalization.

Re-exports ``DjangoType``, ``finalize_django_types``, and ``SyncMisuseError``,
also available from the top-level package. ``DjangoType`` collects model-backed
declarations. The finalizer resolves generated relation annotations, attaches
resolvers, applies interfaces, and decorates collected types after import.
Declaration metadata is shared with the optimizer. The sync-misuse exception
comes from ``utils.querysets``. ``types`` and ``optimizer`` import each other at
module top and load as one cycle; a read that would reach a half-loaded module is
an in-function import.
"""

from django_strawberry_framework.utils.querysets import SyncMisuseError

from .base import DjangoType
from .finalizer import finalize_django_types

__all__ = ("DjangoType", "SyncMisuseError", "finalize_django_types")

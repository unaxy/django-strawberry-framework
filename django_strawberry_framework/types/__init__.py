"""Type-system subsystem - ``DjangoType``, field/relation conversion, Relay integration, and finalization.

This subpackage re-exports the consumer-facing ``DjangoType`` class so
``from django_strawberry_framework.types import DjangoType`` is the canonical
import path for the consumer-facing ``DjangoType``; the folder layout (seven
sibling modules) is an internal implementation detail. Internal helpers
(``convert_scalar``, ``convert_choices_to_enum``, ``_make_relation_resolver``,
``_attach_generated_resolvers``) stay reachable via their dotted submodule
paths but are not exposed here.

The three re-exports (``DjangoType``, ``SyncMisuseError``, and
``finalize_django_types``) are also exposed at the top-level package
(``django_strawberry_framework``); this folder ``__init__.py`` is the
dotted-path convenience surface for consumers that prefer
``from django_strawberry_framework.types import DjangoType``.

Dependency direction: this subpackage consumes ``django_strawberry_framework
.optimizer`` (FieldMeta, OptimizerHint, plan helpers, framework-wide
logger), and the optimizer imports ``types.definition``
(``optimizer/extension.py``) and ``types.relay`` (``optimizer/walker.py``) at
module top, so the two subpackages load as one import cycle.  An import that
would reach a module of that cycle before it finishes loading is an
in-function lazy read instead - ``optimizer/walker.py``'s ``_relay_id_field``
imports ``types.definition`` and the top-level
``django_strawberry_framework.relay`` (``_node_id_slot``) inside the function.  Shared primitives
otherwise belong in ``optimizer/`` or in a sibling utility module.  This
subpackage also consumes leaf helpers from ``..utils`` (``pascal_case``,
``RelationKind``, ``instance_accessor``, ``is_many_side_relation_kind``,
``is_single_column_foreign_key``), and ``utils/permissions.py`` imports
``types.definition`` back at module top.
"""

from django_strawberry_framework.utils.querysets import SyncMisuseError

from .base import DjangoType
from .finalizer import finalize_django_types

__all__ = ("DjangoType", "SyncMisuseError", "finalize_django_types")

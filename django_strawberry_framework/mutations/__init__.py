"""Mutations subsystem - the write side.

A six-module subpackage in the spirit of ``filters/`` / ``orders/`` (spec-036 Decision 4's
``inputs`` / ``sets`` / ``resolvers`` / ``fields`` quartet plus ``permissions.py``
for Decision 15 write-auth and ``operations.py`` for the canonical operation vocabulary):

- ``operations.py`` - the model-backed operation tables for ``create``,
  ``update``, and ``delete``. ``forms.inputs`` owns the plain-form ``FORM`` sentinel.
- ``inputs.py`` - generated model inputs and the shared ``<Name>Payload``
  builder. ``utils.errors`` defines the public ``FieldError`` envelope.
- ``sets.py`` - the ``DjangoMutation`` base, its ``Meta`` validation hook, and
  its phase-2.5 bind entry. ``write_mixins`` owns the shared metaclass.
- ``permissions.py`` - ``DjangoModelPermission``, the DRF-shaped default
  write-authorization class.
- ``resolvers.py`` - the sync + async create / update / delete pipeline.
- ``fields.py`` - the ``DjangoMutationField`` factory.

Re-exports ``FieldError``, ``DjangoMutation``, ``DjangoModelPermission``, and
``DjangoMutationField`` - the four-symbol mutation public surface. Eager
re-export + typed ``__all__`` matches the ``forms/__init__.py`` package-marker
shape (filters / orders add Decision-11 helpers this file does not need).
"""

from __future__ import annotations

from django_strawberry_framework.utils.errors import FieldError

from .fields import DjangoMutationField
from .permissions import DjangoModelPermission
from .sets import DjangoMutation

__all__: tuple[str, ...] = (
    "DjangoModelPermission",
    "DjangoMutation",
    "DjangoMutationField",
    "FieldError",
)

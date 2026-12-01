"""The pending-relation sentinel for definition-order-independent ``DjangoType`` finalization.

``_build_annotations`` (``types/base.py::_build_annotations``) installs
``PendingRelationAnnotation`` as the annotation of every auto-synthesized relation field,
whether or not the target ``DjangoType`` is registered yet, so the relation binds to the
target model's primary type whatever order the types are declared in. The sentinel is the
whole pending record: ``finalize_django_types`` (``types/finalizer.py::finalize_django_types``)
resolves each selected field of an unfinalized definition whose annotation is still the
sentinel, reading its ``FieldMeta`` from ``DjangoTypeDefinition.field_map``, and replaces the
sentinel with ``resolved_relation_annotation``.
"""

from __future__ import annotations

from typing_extensions import override


class _PendingRelationAnnotationMeta(type):
    """Metaclass that gives the sentinel a useful schema-construction error repr."""

    @override
    def __repr__(cls) -> str:
        return (
            "<unfinalized DjangoType relation; call finalize_django_types() before constructing "
            "strawberry.Schema>"
        )


class PendingRelationAnnotation(metaclass=_PendingRelationAnnotationMeta):
    """Sentinel annotation ``finalize_django_types()`` replaces before ``strawberry.type`` runs.

    Strawberry meets it only when a ``DjangoType`` is decorated with ``strawberry.type`` before
    finalization ran; ``_PendingRelationAnnotationMeta`` then makes the schema-construction
    ``TypeError`` name the missing ``finalize_django_types()`` call instead of printing
    ``<class '...PendingRelationAnnotation'>``.
    """

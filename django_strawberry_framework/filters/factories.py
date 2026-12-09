"""Filter input-class BFS factory.

This schema-build layer of the lazy-resolution pipeline (spec-027 Decision 3) builds
every reachable Strawberry input class. Related branches reference the generated input
for their target ``FilterSet``. Leaf annotations come from the published filter instances
and their lookup operands through ``convert_filter_to_input_annotation``.
``DjangoConnectionField`` reads the wrapped type's already-resolved
``Meta.filterset_class`` sidecar directly. Auto-generation of a ``FilterSet`` from
``Meta.fields`` without an explicit class remains a deferred non-goal
(spec-027-filters-0_0_8.md #"Auto-generation of `FilterSet`").

The factory reads the same resolved ``django-filter`` instances that determine
runtime filter behavior (spec-027 Decision 4). This module builds the input
classes. The finalizer materializes them as module globals.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, ClassVar

from typing_extensions import override

from django_strawberry_framework.utils.inputs import (
    GeneratedInputArgumentsFactory,
    MemberLever,
)

from .inputs import _build_input_fields, _build_logic_fields, filter_member_lever
from .sets import FilterSet

if TYPE_CHECKING:
    from django_strawberry_framework.sets_mixins import ActiveInputPermissionAttrs
    from django_strawberry_framework.types.definition import DjangoTypeDefinition


class FilterArgumentsFactory(GeneratedInputArgumentsFactory[FilterSet]):
    """Breadth-first input builder for a ``FilterSet``.

    The walk, class-name collision check and input class cache live on
    ``GeneratedInputArgumentsFactory``; this class supplies the filter-family caches and
    hooks, under the names fixtures and namespace teardown address:

    - ``input_object_types`` -- class-name -> built input class, shared across
      factory instances so repeated builds of the same filterset converge on
      the same input class.
    - ``_type_filterset_registry`` -- collision detection: a
      ``ConfigurationError`` fires when two distinct filtersets claim the same
      class-derived name.

    The finalizer materializes the built classes as module globals in phase 2.5.
    ``arguments`` returns the built input class for the root filterset
    (spec-027 Decision 6).

    Use composition to extend the factory because subclasses inherit the
    mutable caches.
    """

    input_object_types: ClassVar[dict[str, type[object]]] = {}
    _type_filterset_registry: ClassVar[dict[str, type[FilterSet]]] = {}
    _collision_registry: dict[str, type[FilterSet]] = _type_filterset_registry

    _permission: ClassVar[ActiveInputPermissionAttrs] = FilterSet._permission

    @override
    def _build_input_triples(
        self,
        set_cls: type[FilterSet],
        type_name: str,
        owner_definition: DjangoTypeDefinition | None,
    ) -> list[tuple[str, object, dict[str, object]]]:
        """Filter input triples plus the ``and_`` / ``or_`` / ``not_`` operator bag."""
        return [*_build_input_fields(set_cls, owner_definition), *_build_logic_fields(type_name)]

    @override
    def _member_lever(self, set_cls: type[FilterSet], member: str) -> MemberLever:
        """Name each source of the member: declaration, flat copy, override, ``Meta.fields``."""
        return filter_member_lever(set_cls, member)

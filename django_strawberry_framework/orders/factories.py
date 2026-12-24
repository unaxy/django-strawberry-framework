"""Order input-class BFS factory.

The schema-build layer of the spec-028 Decision 3 plan (the BFS that builds every
reachable Strawberry input class via ``_build_input_fields`` from
``orders/inputs.py`` + the shared ``build_strawberry_input_class``
from ``utils/inputs.py`` through the base). The factory consumes
resolved ``OrderSet.get_fields()`` results -- NOT a parallel
``OrderSet.Meta.fields`` map -- so the runtime order shape and the
GraphQL input shape stay downstream of one decision site (mirror of
``filters/factories.py``'s Layer 5 + spec-027 Decision 4).

The finalizer materializes the built classes as module globals at
finalize time; this module owns build-only.
``connection.py::DjangoConnectionField`` resolves ordering from the
already-resolved ``Meta.orderset_class`` sidecar; auto-generation of an
``OrderSet`` from ``Meta.fields`` without an explicit class remains a
standing non-goal (spec-028 Decision 12).
"""

from __future__ import annotations

from typing import TYPE_CHECKING, ClassVar

from typing_extensions import override

from django_strawberry_framework.exceptions import ConfigurationError
from django_strawberry_framework.utils.inputs import (
    CONSTRUCTED_MEMBER,
    DECLARED_MEMBER,
    LISTED_MEMBER,
    GeneratedInputArgumentsFactory,
    MemberLever,
)

from .inputs import _build_input_fields
from .sets import OrderSet

if TYPE_CHECKING:
    from collections.abc import Mapping

    from django_strawberry_framework.sets_mixins import ActiveInputPermissionAttrs
    from django_strawberry_framework.types.definition import DjangoTypeDefinition


class OrderArgumentsFactory(GeneratedInputArgumentsFactory[OrderSet]):
    """Breadth-first input builder for an ``OrderSet``.

    The walk, class-name collision check and input class cache live on
    ``utils/inputs.py::GeneratedInputArgumentsFactory``; this class supplies the order-family
    caches and hooks, under the names fixtures and namespace teardown address:

    - ``input_object_types`` -- class-name -> built input class, shared across
      factory instances so repeated builds of the same orderset converge on the
      same input class.
    - ``_type_orderset_registry`` -- source-class collision detection: a
      ``ConfigurationError`` fires when two distinct ordersets claim the same
      class-derived name (distinct from the materialization ledger's ``name ->
      input class`` keying in ``orders/inputs.py::_materialized_names``).

    The finalizer materializes built classes as module globals in phase 2.5.
    ``arguments`` returns the built input class for the root orderset.

    Use composition to extend the factory because subclasses inherit its
    mutable caches.
    """

    input_object_types: ClassVar[dict[str, type[object]]] = {}
    _type_orderset_registry: ClassVar[dict[str, type[OrderSet]]] = {}
    _collision_registry: dict[str, type[OrderSet]] = _type_orderset_registry

    _permission: ClassVar[ActiveInputPermissionAttrs] = OrderSet._permission

    @override
    def _build_input_triples(
        self,
        set_cls: type[OrderSet],
        type_name: str,
        owner_definition: DjangoTypeDefinition | None,
    ) -> list[tuple[str, object, dict[str, object]]]:
        """Order input triples -- no operator bag (spec-028 Decision 8)."""
        del type_name  # the order side has no ``and_`` / ``or_`` / ``not_`` bag.
        return _build_input_fields(set_cls, owner_definition)

    @override
    def _member_lever(self, set_cls: type[OrderSet], member: str) -> MemberLever:
        """Name each source of ``member``: an override, a declaration, a ``Meta.fields`` entry.

        A declaration overrides the ``Meta.fields`` entry of its name (``OrderSet.get_fields``),
        so removing a member both emit takes both changes (``MemberLever.also``). A member a
        consumer ``get_fields()`` override adds or replaces -- the object it returns under the
        member's key is not the expansion's -- names that override first, for the same reason:
        removing the declaration or the entry alone leaves the override publishing it. An
        override returning ``super().get_fields()`` unchanged replaces nothing and names none.
        """
        listed = MemberLever(LISTED_MEMBER)
        declared = member in set_cls.related_orders
        if not declared and not self._get_fields_overridden(set_cls):
            return listed
        base_sources: list[MemberLever] = []
        if declared:
            base_sources.append(MemberLever(DECLARED_MEMBER))
        expanded: Mapping[str, object]
        try:
            expanded = set_cls._expand_meta_fields()
        except ConfigurationError:
            # An override that never expands ``Meta`` can publish over a ``Meta`` the
            # expansion refuses; its member then has no listed source to name.
            expanded = {}
        if member in expanded:
            base_sources.append(listed)
        if self._override_publishes(set_cls, member, expanded):
            return MemberLever(
                CONSTRUCTED_MEMBER,
                via=f"{set_cls.__qualname__}.get_fields()",
                member=member,
                also=tuple(base_sources),
            )
        if not base_sources:
            return listed
        first, *rest = base_sources
        return MemberLever(first.kind, first.via, first.member, also=tuple(rest))

    @staticmethod
    def _get_fields_overridden(set_cls: type[OrderSet]) -> bool:
        """Whether a consumer class in ``set_cls``'s MRO overrides ``OrderSet.get_fields``."""
        return any(
            "get_fields" in klass.__dict__
            for klass in set_cls.__mro__[: set_cls.__mro__.index(OrderSet)]
        )

    def _override_publishes(
        self,
        set_cls: type[OrderSet],
        member: str,
        expanded: Mapping[str, object],
    ) -> bool:
        """Whether ``set_cls``'s ``get_fields()`` override publishes ``member`` over the expansion.

        The entry is the override's when the object it returns under ``member`` is not the
        expansion's under that key (the filter twin's test, spec-051 Decision 4): a member the
        expansion does not publish at all is the override's alone.
        """
        if not self._get_fields_overridden(set_cls):
            return False
        published = set_cls.get_fields()
        if member not in published:
            return False
        if member in set_cls.related_orders:
            return published[member] is not set_cls.related_orders[member]
        if member in expanded:
            return published[member] is not expanded[member]
        return True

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

from django_strawberry_framework.utils.inputs import (
    DECLARED_MEMBER,
    LISTED_MEMBER,
    GeneratedInputArgumentsFactory,
    MemberLever,
)

from .inputs import _build_input_fields
from .sets import OrderSet

if TYPE_CHECKING:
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
        # No logic bag, and every leaf is ``Ordering | None`` (spec-028 Decision 5).
        del type_name, owner_definition
        return _build_input_fields(set_cls)

    @override
    def _member_lever(self, set_cls: type[OrderSet], member: str) -> MemberLever:
        """Name each source of ``member``: a declared ``RelatedOrder``, a ``Meta.fields`` entry.

        A declaration overrides the ``Meta.fields`` entry of its name (``OrderSet.get_fields``),
        so removing a member both emit takes both changes (``MemberLever.also``).
        """
        listed = MemberLever(LISTED_MEMBER)
        if member not in set_cls.related_orders:
            return listed
        also = (listed,) if member in set_cls._expand_meta_fields() else ()
        return MemberLever(DECLARED_MEMBER, also=also)

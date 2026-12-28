"""``RelatedOrder`` - the nested-path ordering primitive.

``RelatedOrder`` resolves an ordering branch's target ``OrderSet`` on first read.
It combines the cookbook's ``django_graphene_filters/orders.py::BaseRelatedOrder``
and ``django_graphene_filters/orders.py::RelatedOrder`` in one public declaration
(spec-028 Decision 2). ``RelatedOrder`` inherits lazy resolution through
``RelatedSetTargetMixin``, imported from ``django_strawberry_framework.sets_mixins``.
``RelatedSetTargetMixin`` inherits the resolver from ``LazyRelatedClassMixin``. The
shared import keeps order construction independent of the filter subsystem.

Declare a ``RelatedOrder`` as an ``OrderSet`` class attribute. When
``field_name`` is omitted, use the declaration name as the ORM relation path.
``Meta.fields`` contributes ordinary ordering leaves.

No operator-bag / form-cleaning machinery - the order side has no
operator-bag (no ``and_`` / ``or_`` / ``not_``) and no form validation per
spec-028 Decision 8.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from typing_extensions import override

from django_strawberry_framework.sets_mixins import RelatedSetTargetMixin

if TYPE_CHECKING:
    from collections.abc import Callable
    from typing import TypeAlias

    from .sets import OrderSet

    # Every target shape the constructor and setter store; resolution happens on read.
    _OrderSetTarget: TypeAlias = str | type[OrderSet] | Callable[[], type[OrderSet] | None] | None


class RelatedOrder(RelatedSetTargetMixin["OrderSet"]):
    """Target another ``OrderSet`` to enable nested-relation ordering.

    Accepted targets are:

    - An ``OrderSet`` class.
    - An absolute import path (e.g. ``"apps.library.orders.ShelfOrder"``).
    - An unqualified class name resolved against the owning orderset's
      module (e.g. ``"ShelfOrder"`` when both ordersets live in the same
      file); an instance shared by two ordersets uses the first one's module, so
      give a shared or inherited one a class or an absolute path.
    - A zero-argument factory returning an ``OrderSet`` class or ``None``.
    - ``None`` as a placeholder that omits the branch from the generated input.

    Resolving a target to any other value raises ``ConfigurationError`` when
    ``orderset`` is read.
    """

    # ``RelatedSetTargetMixin`` parameterization: the slots the shared
    # owner-bind / lazy-target machinery reads. The filter
    # twin uses ``("_filterset", "bound_filterset")``.
    _target_attr: str = "_orderset"
    _owner_attr: str = "bound_orderset"
    _gate_words: tuple[str, str, str, str] = (
        "RelatedOrder",
        "an OrderSet",
        "a FilterSet",
        "order",
    )
    # The owning set the bind records under ``_owner_attr``. Annotation only: the slot stays
    # absent until the bind, which is how ``_bind_owner`` tells a first bind from a re-bind.
    bound_orderset: type[OrderSet]

    def __init__(self, orderset: _OrderSetTarget, field_name: str | None = None) -> None:
        """Store the lazy or direct target and the optional ORM relation path."""
        super().__init__()
        self._orderset: _OrderSetTarget = orderset
        self.field_name: str | None = field_name

    @override
    def _family_class(self) -> type[OrderSet]:
        """Return ``OrderSet``, imported here: ``orders.sets`` imports this module at load."""
        from .sets import OrderSet  # noqa: PLC0415 - import cycle

        return OrderSet

    @property
    def orderset(self) -> type[OrderSet] | None:
        """The current target, resolved and validated on access.

        It is an ``OrderSet`` subclass or ``None``. Repeated reads reuse the validated
        class. A replacement is resolved on its next read.
        """
        return self._resolved_target()

    # basedpyright: the setter takes a lazy target (a class, an import path, or a factory)
    # that the getter resolves to the class on read
    @orderset.setter
    def orderset(self, value: _OrderSetTarget) -> None:  # pyright: ignore[reportPropertyTypeMismatch]
        self._set_target(value)

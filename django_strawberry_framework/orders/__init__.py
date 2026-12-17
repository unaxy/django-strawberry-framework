"""Ordering subsystem - declarative ``OrderSet`` classes that become GraphQL ``orderBy:`` arguments.

Use ``OrderSet`` and ``RelatedOrder`` to declare ordering and ``Ordering`` for directions.
``OrderInput[MyOrder]`` and ``order_input_type(MyOrder)`` annotate one element of a resolver's
order argument. ``OrderSetMetaclass`` is available here as an advanced export. Import
``OrderArgumentsFactory`` from ``django_strawberry_framework.orders.factories``.
``INPUTS_MODULE_PATH`` is the internal address of the generated input namespace.
"""

from __future__ import annotations

from typing import Generic, TypeVar

from django_strawberry_framework.registry import register_subsystem_clear
from django_strawberry_framework.utils.inputs import build_lazy_input_annotation

from .base import RelatedOrder
from .finalizer import orderset_binder
from .inputs import INPUTS_MODULE_PATH, Ordering
from .sets import OrderSet, OrderSetMetaclass

# Finalization checks recorded helper references against ``Meta.orderset_class`` assignments.
# The registry clear resets these references through their own callback.
# The before-bind input namespace callback resets generated-input bookkeeping.
_helper_referenced_ordersets: set[type[OrderSet]] = set()

register_subsystem_clear(_helper_referenced_ordersets.clear, owner="orders.helper_references")

# ``types/finalizer.py::finalize_django_types`` reads this off the loaded package.
_bind_sidecar_family = orderset_binder(_helper_referenced_ordersets)


def _order_input_annotation(orderset_class: object, *, helper_spelling: str) -> object:
    """Validate and record an order set and return its lazy input annotation."""
    return build_lazy_input_annotation(
        orderset_class,
        expected_base=OrderSet,
        helper_spelling=helper_spelling,
        expected_label="an OrderSet",
        ledger=_helper_referenced_ordersets,
        module_path=INPUTS_MODULE_PATH,
    )


def order_input_type(orderset_class: type[OrderSet]) -> object:
    """Return the ``strawberry.LazyType`` naming an orderset's generated input class.

    Both spellings return a ``strawberry.LazyType`` for one element of the order argument.
    The input name is the order set's class name with ``InputType`` appended. For
    ``MyOrder``, the reference is
    ``strawberry.LazyType("MyOrderInputType", "django_strawberry_framework.orders.inputs")``.
    Use ``list[OrderInput[MyOrder]] | None`` for an optional argument whose default GraphQL
    spelling is ``orderBy: [MyOrderInputType!]``.

    Each helper validates its argument when evaluated. Python evaluates eager annotations
    at declaration. With deferred annotations, Strawberry evaluates the helper expression
    in the resolver module's globals during type collection. During schema construction,
    Strawberry resolves the returned reference from the inputs module, where
    ``finalize_django_types()`` publishes the generated class.

    Args:
        orderset_class: An ``OrderSet`` subclass.

    Raises:
        TypeError: ``orderset_class`` is not an ``OrderSet`` subclass.

    """
    return _order_input_annotation(orderset_class, helper_spelling="order_input_type()")


_OrderSetT = TypeVar("_OrderSetT", bound=OrderSet)


class OrderInput(Generic[_OrderSetT]):
    """Type-checkable annotation for one element of a resolver's ``order_by:`` argument.

    ``OrderInput[MyOrder]`` and ``order_input_type(MyOrder)`` return the same lazy reference
    and record the same order set for finalization. Both spellings reject an invalid
    argument with ``TypeError`` and name the spelling that was evaluated.
    Use the generic spelling in type-checked annotations. Its parameter is bound to
    ``OrderSet``, so a type checker rejects ``OrderInput[NotAnOrderSet]`` statically.
    Wrap the element as ``list[OrderInput[MyOrder]] | None``::

        def books(
            self,
            info: strawberry.Info,
            order_by: list[OrderInput[BookOrder]] | None = None,
        ) -> ...: ...

    Strawberry passes generated input objects to the resolver. Treat the elements as
    opaque and pass the argument to ``BookOrder.apply_sync(order_by, queryset, info)``
    or ``BookOrder.apply_async(order_by, queryset, info)``.
    """

    def __class_getitem__(cls, orderset_class: object) -> object:
        """Return the ``order_input_type(orderset_class)`` annotation.

        Raises:
            TypeError: ``orderset_class`` is not an ``OrderSet`` subclass.

        """
        return _order_input_annotation(orderset_class, helper_spelling="OrderInput[...]")


__all__: tuple[str, ...] = (
    "OrderInput",
    "OrderSet",
    "OrderSetMetaclass",
    "Ordering",
    "RelatedOrder",
    "order_input_type",
)

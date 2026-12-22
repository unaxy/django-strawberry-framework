"""Filtering subsystem - declarative ``FilterSet`` classes that become GraphQL ``filter:`` arguments.

Re-exports the foundational primitives from `base.py`, the `FilterSet`
+ `FilterSetMetaclass` pair from `sets.py`, `LazyRelatedClassMixin` from
`sets_mixins.py`, and the spec-027 Decision 11 consumer helper in its two
spellings: the type-checkable annotation `FilterInput[MyFilter]` and the
call `filter_input_type(MyFilter)`. The
finalizer's phase 2.5 wires the orphan check that compares
`_helper_referenced_filtersets` against the set of
`Meta.filterset_class`-wired filtersets.

`Filter` is the `django_filters.Filter` class. Consumers writing custom
`method=` filters can import it alongside `FilterSet`.
"""

from __future__ import annotations

from typing import Generic, TypeVar

from django_filters import Filter

from django_strawberry_framework.registry import register_subsystem_clear
from django_strawberry_framework.sets_mixins import LazyRelatedClassMixin
from django_strawberry_framework.utils.inputs import build_lazy_input_annotation

from .base import (
    ArrayFilter,
    ArrayFilterMethod,
    GlobalIDFilter,
    GlobalIDMultipleChoiceFilter,
    ListFilter,
    ListFilterMethod,
    RangeField,
    RangeFilter,
    RelatedFilter,
    TypedFilter,
    validate_range,
)
from .finalizer import filterset_binder
from .inputs import INPUTS_MODULE_PATH
from .sets import FilterSet, FilterSetMetaclass

# Track the FilterSets referenced by either resolver annotation. The finalizer
# checks these references against sets wired via `Meta.filterset_class`
# before materializing input classes.
# `TypeRegistry.clear()` resets the ledger through its registered callback.
_helper_referenced_filtersets: set[type[FilterSet]] = set()

register_subsystem_clear(_helper_referenced_filtersets.clear, owner="filters.helper_references")

# ``types/finalizer.py::finalize_django_types`` reads this off the loaded package.
_bind_sidecar_family = filterset_binder(_helper_referenced_filtersets)


def _filter_input_annotation(filterset_class: object, *, helper_spelling: str) -> object:
    """Validate, ledger-record and annotate ``filterset_class`` for either helper spelling."""
    # spec-027 Decision 11 consumer-helper body shared with ``orders/__init__.py::
    # _order_input_annotation`` via ``utils/inputs.py::build_lazy_input_annotation``,
    # which returns the ``strawberry.LazyType`` that resolves under deferred
    # annotations too.
    return build_lazy_input_annotation(
        filterset_class,
        expected_base=FilterSet,
        helper_spelling=helper_spelling,
        expected_label="a FilterSet",
        ledger=_helper_referenced_filtersets,
        module_path=INPUTS_MODULE_PATH,
    )


def filter_input_type(filterset_class: type[FilterSet]) -> object:
    """Return the `strawberry.LazyType` naming a filterset's generated input class.

    The returned annotation is
    ``strawberry.LazyType("<class name>InputType", "django_strawberry_framework.filters.inputs")``,
    the lazy reference Strawberry itself resolves a ``strawberry.lazy(...)``
    annotation into. Consumer resolvers use it as the type annotation for a
    ``filter:`` argument, eagerly or under ``from __future__ import
    annotations``; Strawberry resolves it via ``LazyType.resolve_type`` at
    schema-build time -- by which point ``finalize_django_types()`` has
    materialized the input class as a module global of
    ``django_strawberry_framework.filters.inputs``.

    Args:
        filterset_class: A ``FilterSet`` subclass. Validation runs when the annotation is evaluated.

    Raises:
        TypeError: ``filterset_class`` is not a ``FilterSet`` subclass.

    """
    return _filter_input_annotation(filterset_class, helper_spelling="filter_input_type()")


_FilterSetT = TypeVar("_FilterSetT", bound=FilterSet)


class FilterInput(Generic[_FilterSetT]):
    """Type-checkable annotation for a resolver's ``filter:`` argument.

    ``FilterInput[MyFilter]`` returns a ``LazyType`` equal to
    ``filter_input_type(MyFilter)``'s and records the same ledger entry, so
    Strawberry builds the same ``filter: MyFilterInputType`` argument; each
    spelling's ``TypeError`` names that spelling. A call is not a valid type
    expression, so a type checker rejects ``filter_input_type(MyFilter)`` in
    an annotation; it reads this spelling as a generic class whose parameter
    is bound to ``FilterSet``, and rejects ``FilterInput[NotAFilterSet]``
    statically::

        def books(
            self,
            info: strawberry.Info,
            filter: FilterInput[BookFilter] | None = None,
        ) -> ...: ...

    The value the resolver receives is the generated Strawberry input
    object, not a ``FilterInput`` instance. To the type checker it is an
    opaque handle whose one use is ``BookFilter.apply_sync(filter, queryset,
    info)`` / ``apply_async`` (their ``input_value`` parameter is
    ``object``); read no attributes from it. The class is never instantiated.
    """

    def __class_getitem__(cls, filterset_class: object) -> object:
        """Return a descriptor equal to the call form's annotation.

        Raises:
            TypeError: ``filterset_class`` is not a ``FilterSet`` subclass.

        """
        return _filter_input_annotation(filterset_class, helper_spelling="FilterInput[...]")


__all__: tuple[str, ...] = (
    "ArrayFilter",
    "ArrayFilterMethod",
    "Filter",
    "FilterInput",
    "FilterSet",
    "FilterSetMetaclass",
    "GlobalIDFilter",
    "GlobalIDMultipleChoiceFilter",
    "LazyRelatedClassMixin",
    "ListFilter",
    "ListFilterMethod",
    "RangeField",
    "RangeFilter",
    "RelatedFilter",
    "TypedFilter",
    "filter_input_type",
    "validate_range",
)

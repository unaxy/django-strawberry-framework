"""``OptimizerHint`` - typed wrapper for ``Meta.optimizer_hints`` values.

Consumer surface::

    from django_strawberry_framework import OptimizerHint

    class ItemType(DjangoType):
        class Meta:
            model = Item
            fields = "__all__"
            optimizer_hints = {
                "category": OptimizerHint.SKIP,
                "entries": OptimizerHint.prefetch_related(),
            }
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, ClassVar

from django.db.models import Prefetch

from django_strawberry_framework.exceptions import ConfigurationError
from django_strawberry_framework.utils import introspection
from django_strawberry_framework.utils._narrowing import is_real_instance, read_attr

from .nested_fetch import StrategySelection, resolve_strategy

if TYPE_CHECKING:
    from typing import TypeAlias

    #: Any ``Prefetch``: django-stubs' parameters are covariant, so the
    #: string-lookup form with its defaults is the universal one.
    _PrefetchAny: TypeAlias = Prefetch[str]
else:
    # ``typing.get_type_hints(OptimizerHint)`` evaluates the field annotations, and
    # ``Prefetch`` has no ``__class_getitem__`` at runtime: the hint stays the class.
    _PrefetchAny = Prefetch

# ``Prefetch`` with its parameters solved, so the real-class check against it narrows
# to a known type.
_PREFETCH: type[_PrefetchAny] = Prefetch


def _require_prefetch(obj: object) -> _PrefetchAny:
    """Return ``obj`` when it is a ``Prefetch``; else raise ``ConfigurationError``.

    ``OptimizerHint.prefetch`` must call this before it builds the hint: the constructor
    reads ``None`` as "no prefetch object", so ``prefetch(None)`` would be the empty hint.

    The check reads the value's real class (``is_real_instance``), so a
    ``Prefetch`` subclass passes and a value whose ``__class__`` read raises (or
    claims ``Prefetch``) is the typed ``ConfigurationError``, as is a Django lazy
    proxy of a ``Prefetch`` (``SimpleLazyObject``).
    """
    if not is_real_instance(obj, _PREFETCH):
        raise ConfigurationError(
            "OptimizerHint.prefetch(obj) requires a django.db.models.Prefetch "
            f"instance; got {introspection.kind(obj)}.",
        )
    return obj


@dataclass(frozen=True)
class OptimizerHint:
    """Typed optimization directive for a single relation field.

    Declare a hint with the ``SKIP`` sentinel or the factory classmethods
    ``select_related()``, ``prefetch_related()``, ``prefetch(obj)`` and
    ``strategy(name)``. An empty ``OptimizerHint()`` sets no override; declared on
    a relation with a consumer-assigned resolver, it opts that relation into
    ordinary cardinality dispatch. Every hint but ``SKIP`` loads the row such a
    resolver reads, whatever is selected below the relation.

    Attributes:
        force_select: What ``select_related()`` sets.
        force_prefetch: What ``prefetch_related()`` sets.
        prefetch_obj: The object given to ``prefetch(obj)``.
        skip: What ``SKIP`` sets: the relation is left out of the plan. The parent
            row still loads the relation's link columns.
        nested_strategy: The value given to ``strategy(name)``.

    """

    force_select: bool = False
    force_prefetch: bool = False
    prefetch_obj: _PrefetchAny | None = None
    skip: bool = False
    nested_strategy: StrategySelection | None = None

    SKIP: ClassVar[OptimizerHint]

    def __post_init__(self) -> None:
        """Refuse invalid values and conflicting directives where the hint is written."""
        flag_names = ("force_select", "force_prefetch", "skip")
        invalid_flags = [name for name in flag_names if type(read_attr(self, name)) is not bool]
        if invalid_flags:
            raise ConfigurationError(
                "OptimizerHint force_select, force_prefetch, and skip flags must be bool values; "
                f"got non-bool values for: {invalid_flags}.",
            )
        if self.skip and (
            self.force_select or self.force_prefetch or self.prefetch_obj is not None
        ):
            raise ConfigurationError(
                "OptimizerHint.SKIP (skip=True) cannot be combined with "
                "select_related(), prefetch_related(), or prefetch(obj).",
            )
        if self.force_select and self.force_prefetch:
            raise ConfigurationError(
                "OptimizerHint cannot set both force_select and force_prefetch "
                "(use either select_related() or prefetch_related(), not both).",
            )
        if self.prefetch_obj is not None:
            _ = _require_prefetch(self.prefetch_obj)
            if self.force_select or self.force_prefetch:
                raise ConfigurationError(
                    "OptimizerHint.prefetch(obj) (prefetch_obj=...) cannot be combined "
                    "with select_related() or prefetch_related().",
                )
        if self.nested_strategy is not None:
            if self.skip or self.prefetch_obj is not None or self.force_select:
                raise ConfigurationError(
                    "OptimizerHint.strategy(name) (nested_strategy=...) cannot be combined "
                    "with SKIP (skip=True), prefetch(obj), or select_related(); force_prefetch "
                    "is redundant but allowed.",
                )
            _ = resolve_strategy(self.nested_strategy)

    # ------------------------------------------------------------------
    # Factory classmethods
    # ------------------------------------------------------------------

    @classmethod
    def strategy(cls, name: StrategySelection) -> OptimizerHint:
        """Override the nested-connection fetch strategy for this field.

        ``name`` is a registered strategy name (``"windowed"`` / ``"lateral"``),
        ``"auto"``, or a ``NestedConnectionStrategy`` instance. A typo raises
        ``ConfigurationError`` where the hint is written rather than at query time, through
        ``optimizer/nested_fetch.py::resolve_strategy``. So does ``None``, refused here: the
        constructor reads it as "no override", and ``resolve_strategy`` as the
        ``NESTED_CONNECTION_STRATEGY`` setting. The choice is made before any request, so the
        plan cache is not keyed on it: a cached plan must not hold what an instance's
        ``plan`` read from one request. Applies only to Relay connection fields; on any
        other relation the hint is the empty one.
        """
        hint = cls(nested_strategy=name)
        if hint.nested_strategy is None:
            raise ConfigurationError(
                "OptimizerHint.strategy(name) requires a strategy name ('windowed' | 'lateral' | 'auto') "
                "or a NestedConnectionStrategy instance; got NoneType.",
            )
        return hint

    @classmethod
    def select_related(cls) -> OptimizerHint:
        """Request ``select_related`` when planning a single-valued relation.

        A relation whose target type has a ``get_queryset`` hook, or that a JOIN cannot
        serve (``joinable`` of ``optimizer/field_meta.py::FieldMeta``), is prefetched
        instead. Selecting the list of a many-valued relation with this hint raises
        ``ConfigurationError`` at plan time.
        """
        return cls(force_select=True)

    @classmethod
    def prefetch_related(cls) -> OptimizerHint:
        """Request ``prefetch_related`` when planning this relation, not its connection."""
        return cls(force_prefetch=True)

    @classmethod
    def prefetch(cls, obj: _PrefetchAny) -> OptimizerHint:
        """Use a specific ``Prefetch`` object for this field.

        The optimizer uses the supplied object and stops walking below the field.
        A relation that publishes a Relay connection refuses it with a
        ``ConfigurationError`` at finalize: a connection selects its own fetch
        backend through ``strategy(...)``, so a consumer ``Prefetch`` cannot seed
        its window (``types/finalizer.py::_synthesize_relation_connections``).
        The target type's ``get_queryset`` still narrows the relation's rows,
        whether the lookup names the relation or a hop below it.

        For a ``Prefetch`` with a queryset, no ``to_attr`` and a target
        resolvable from Django model metadata, type construction checks that
        both the query's model and the queryset's model are the lookup target
        or a proxy of it (``types/base.py::_validate_optimizer_hints``).
        Django handles lookup traversal when this check cannot establish
        the target.
        """
        return cls(prefetch_obj=_require_prefetch(obj))


def hint_is_skip(hint: OptimizerHint | None) -> bool:
    """Return whether ``hint`` skips its relation; ``None`` is a relation without a hint."""
    return hint is not None and hint.skip


OptimizerHint.SKIP = OptimizerHint(skip=True)

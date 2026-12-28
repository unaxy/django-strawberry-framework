"""``OptimizerHint`` - typed wrapper for ``Meta.optimizer_hints`` values.

Provides a uniform API for declaring per-field optimization overrides
in ``DjangoType.Meta.optimizer_hints``.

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

The class lives in the optimizer subpackage because its primary consumer
is the walker (``optimizer/walker.py``), and it is re-exported from the
top-level ``__init__.py`` so the import path stays short.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, ClassVar

from django.db.models import Prefetch

from django_strawberry_framework.exceptions import ConfigurationError
from django_strawberry_framework.utils import introspection
from django_strawberry_framework.utils._narrowing import is_real_instance, is_str, read_attr

# Runtime annotation evaluation on ``OptimizerHint`` resolves ``StrategySelection``
# from this module's globals.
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

    Single owner for the Prefetch-type invariant shared by
    ``OptimizerHint.prefetch`` (factory argument) and ``__post_init__``
    (direct ``prefetch_obj=`` construction). The factory must call this
    before ``cls(prefetch_obj=...)`` because ``None`` is the dataclass's
    legitimate "no prefetch object" default - without a factory-side
    check, ``prefetch(None)`` would become a silent no-op.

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


def _require_strategy(name: object) -> StrategySelection:
    """Return ``name`` when it is a valid strategy selection; else raise ``ConfigurationError``.

    Single owner for the strategy-selection invariant shared by
    ``OptimizerHint.strategy`` (factory argument) and ``__post_init__``
    (direct ``nested_strategy=`` construction). The factory must call this
    before ``cls(nested_strategy=...)`` because ``None`` is the dataclass's
    legitimate "no strategy override" default - without a factory-side
    check, ``strategy(None)`` would become a silent no-op.

    The typed rejection is owned by ``nested_fetch.resolve_strategy`` itself:
    its name test asks the real type and never reads ``__class__``, so a
    non-``str`` lookalike takes the typed ``ConfigurationError``, and its class
    test asks the object a lazy proxy stands for, so a proxied class does too; what the
    value's own ``__repr__`` or a strategy's ``plan`` read raises propagates
    unchanged. An explicit ``None`` is invalid for this factory.
    ``resolve_strategy(None)`` reads the ``NESTED_CONNECTION_STRATEGY`` setting.
    """
    if name is None:
        raise ConfigurationError(
            "OptimizerHint.strategy(name) requires a strategy name ('windowed' | 'lateral' | 'auto') "
            f"or a NestedConnectionStrategy instance; got {introspection.kind(name)}.",
        )
    # ``resolve_strategy`` raises for anything that is not a strategy selection and hands a
    # non-name selection back unchanged.
    strategy = resolve_strategy(name)
    return name if is_str(name) else strategy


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
        force_select: Request ``select_related`` when planning an ordinary
            single-valued relation. Selecting a many-valued ordinary
            relation with this hint raises ``ConfigurationError`` at plan time.
            A target type with a ``get_queryset`` hook, or a JOIN Django misreads
            (``optimizer/field_meta.py::_joins_own_columns``), is prefetched instead.
        force_prefetch: Request ``prefetch_related`` in ordinary relation
            planning. A nested connection selects its own fetch backend.
        prefetch_obj: A specific ``django.db.models.Prefetch`` instance
            to use in ordinary relation planning.
        skip: Exclude this relation from the optimization plan. The parent
            row still loads the relation's link columns.
        nested_strategy: Override the fetch strategy for a nested Relay
            connection with ``"windowed"``, ``"lateral"``, ``"auto"``, or a
            ``NestedConnectionStrategy`` instance. The constructor validates
            this choice through ``optimizer/nested_fetch.py::resolve_strategy``.
            The extension instance's plan cache scopes this schema-static
            choice. A strategy choice must stay independent of request data.

    """

    force_select: bool = False
    force_prefetch: bool = False
    prefetch_obj: _PrefetchAny | None = None
    skip: bool = False
    nested_strategy: StrategySelection | None = None

    SKIP: ClassVar[OptimizerHint]

    def __post_init__(self) -> None:
        """Reject invalid flag types and conflicting directives.

        Rejecting at construction surfaces a conflicting hint at
        ``Meta.optimizer_hints`` build time, so the walker's priority order
        (``skip`` -> ``prefetch_obj`` -> ``force_select`` -> ``force_prefetch``,
        ``optimizer/walker.py::_apply_hint``) documents the dispatch sequence and
        arbitrates no collision.
        """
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
            # A connection is always a prefetch, so ``skip``/``prefetch(obj)``/
            # ``select_related()`` are incoherent with a strategy override;
            # ``force_prefetch`` is redundant-but-harmless and stays allowed.
            if self.skip or self.prefetch_obj is not None or self.force_select:
                raise ConfigurationError(
                    "OptimizerHint.strategy(name) (nested_strategy=...) cannot be combined "
                    "with SKIP (skip=True), prefetch(obj), or select_related(); force_prefetch "
                    "is redundant but allowed.",
                )
            _ = _require_strategy(self.nested_strategy)

    # ------------------------------------------------------------------
    # Factory classmethods
    # ------------------------------------------------------------------

    @classmethod
    def strategy(cls, name: StrategySelection) -> OptimizerHint:
        """Override the nested-connection fetch strategy for this field.

        ``name`` is a registered strategy name (``"windowed"`` / ``"lateral"``),
        ``"auto"``, or a ``NestedConnectionStrategy`` instance. It is validated
        at construction time through ``_require_strategy`` (and
        ``optimizer/nested_fetch.py::resolve_strategy``), so a typo or ``None``
        raises ``ConfigurationError`` at ``Meta.optimizer_hints`` build time
        rather than at query time. Applies only to Relay connection fields; a
        non-connection field silently ignores the override.
        """
        return cls(nested_strategy=_require_strategy(name))

    @classmethod
    def select_related(cls) -> OptimizerHint:
        """Request ``select_related`` when planning a single-valued relation."""
        return cls(force_select=True)

    @classmethod
    def prefetch_related(cls) -> OptimizerHint:
        """Request ``prefetch_related`` when planning this ordinary relation."""
        return cls(force_prefetch=True)

    @classmethod
    def prefetch(cls, obj: _PrefetchAny) -> OptimizerHint:
        """Use a specific ``Prefetch`` object for this field.

        This is a leaf operation in ordinary relation planning. The
        optimizer uses the supplied object and stops walking below the field.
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
    """Return ``True`` if ``hint`` represents a "skip this relation" directive.

    Centralises the hint-shape contract so callers (the walker, the
    schema audit) never duplicate the ``hint is not None and hint.skip``
    dispatch. Every hint map holds only ``OptimizerHint`` values:
    ``Meta.optimizer_hints`` refuses any other value at construction
    (``types/base.py::_validate_optimizer_hints``).
    """
    # The walker fetches per name via ``hints_map.get``; the schema audit
    # probes ``hints.get(field_name)`` for every exposed relation, so ``None``
    # is a normal "no hint configured" path.
    return hint is not None and bool(hint.skip)


OptimizerHint.SKIP = OptimizerHint(skip=True)

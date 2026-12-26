"""Pluggable nested-connection fetch strategies (the Prisma-style seam).

How a recognized nested Relay connection is FETCHED is a strategy, not the
optimizer's identity (the lesson from Prisma's ``JoinSelectBuilder`` trait:
one stable plan interface, swappable SQL shapes behind it). The private
planner (``optimizer/nested_planner.py::plan_connection_relation``) owns
everything strategy-independent - recognition, the refusal arms decided in its
own module (among them sidecar input, ``OptimizerHint.SKIP``, conflicting
per-key argument payloads, an unwindowable relation kind, and an unresolvable
field map), the divergent-alias per-response-key scheme (one request per key
under a per-key ``to_attr``), child-queryset construction, the deterministic
order, and the slice window - then hands each ``NestedConnectionRequest`` to
the active strategy, which attaches its fetch directives to an isolated
candidate plan. Not every refusal is the planner's own: a window the slice
arithmetic cannot express is raised by
``utils/connections.py::derive_connection_window_bounds`` or its keyset twin
``utils/connections.py::derive_keyset_window_bounds``, the relation kind is
classified by ``optimizer/join_taxonomy.py::classify_relation_join``, and an
unwindowable child queryset is classified by
``unwindowable_child_queryset_reason`` in THIS module. The candidate is merged
only when the strategy returns ``True``; refusal and exceptions cannot mutate
the planner result.

The default strategy is ``WindowedPrefetchStrategy`` - the windowed prefetch
(spec-033 Decision 4): ``apply_window_pagination`` over the child queryset,
carried as a ``Prefetch(..., to_attr=request.to_attr)``. Strategies
attach model rows under ``request.to_attr`` in the deterministic forward order.
Rows carry ``_dst_row_number`` and, when ``with_total_count`` is set,
``_dst_total_count``. The shared ``utils/connections.py::window_range_plan``
sets the fetched bounds, empty-page marker and count-free probe sentinel the
connection resolver consumes (``connection.py::_resolve_from_window``).
The PostgreSQL ``CROSS JOIN LATERAL`` strategy follows the same row contract.

Strategy selection is fixed at construction for the extension's default.
Each ``DjangoOptimizerExtension`` takes the ``nested_connection_strategy=``
kwarg, then falls back to the
``DJANGO_STRAWBERRY_FRAMEWORK["NESTED_CONNECTION_STRATEGY"]`` setting and finally
``"windowed"``. A cached plan belongs to one extension instance and can use its
default alongside schema-static overrides for individual connection fields.
The stable ``"auto"`` strategy delegates planning to the lateral strategy.
When lateral planning cannot construct a spec, the windowed strategy takes
over and may install its single-parent wrapper.
An already-planned lateral wrapper chooses at fetch time using the queryset's
effective database alias, including explicit ``.using(...)`` and router choices.
It runs its stored ORM window when the alias or queryset state rules out
lateral SQL. The walker reads the active strategy from the extension's
execution frame. Direct ``plan_optimizations`` calls use the windowed default.

Nested connection indexing
--------------------------
Both the windowed and lateral strategies partition each parent's children by the
window's partition column and order them by the deterministic connection order,
so the database serves each page fastest from a composite index whose leading
columns mirror ``(partition column, order columns..., pk)`` (a
``GenericRelation`` leads with its content-type column), which one index can
hold only when every one of those columns lives on the child's own table. An M2M
partitions by the through table's parent foreign key while ordering by the
related model's columns, so no single index serves a page whose order names a
related-model column besides the pk (a pk-only order is the link itself, which a
through-table index leading ``(parent_fk, child_fk)`` can serve when the child-side
FK targets the child's pk; a ``to_field`` link stores that field's value instead); a
multi-table-inheritance child that inherits any of those columns from a parent
table is cross-table the same way.
For a keyset connection the composite mirrors ``keyset.py::KeysetSeek.q``'s
redundant-leading-bound design (the same leading columns the seek predicate
compares). The planner emits a dev-mode advisory
(``optimizer/nested_planner.py::_advise_composite_index``, ``WARNING`` only
under ``settings.DEBUG``) when no such index is found on a same-table shape and
stays silent on a cross-table one; it is advisory only - DBAs own index
creation, and expression indexes never trigger a false positive. A per-field
override (``OptimizerHint.strategy("windowed" | "lateral" | "auto")`` in
``Meta.optimizer_hints``) selects which strategy fetches one connection field;
it is schema-static and needs no plan-cache-key change.
"""

from __future__ import annotations

from dataclasses import dataclass
from functools import cache, partial
from types import MappingProxyType
from typing import TYPE_CHECKING, ClassVar, Literal, Protocol, cast

from django.db import models
from django.db.models import Prefetch, QuerySet
from django.db.models.expressions import Col, Window
from django.db.models.query import ModelIterable
from django.utils.tree import Node
from typing_extensions import override

from django_strawberry_framework.conf import NESTED_CONNECTION_STRATEGY_KEY, settings
from django_strawberry_framework.exceptions import ConfigurationError
from django_strawberry_framework.utils import introspection
from django_strawberry_framework.utils._narrowing import (
    is_class,
    is_list_or_tuple,
    is_str,
    read_attr,
    require,
    require_instance,
)
from django_strawberry_framework.utils._queryset_private import super_clone_queryset
from django_strawberry_framework.utils.connections import WindowRangePlan, window_range_plan
from django_strawberry_framework.utils.lazy import unwrap_lazy_object

from ._context import active_nested_strategy
from .plans import (
    OptimizationPlan,
    _query_compiler,
    append_prefetch_unique,
    apply_window_pagination,
)

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping
    from typing import TypeAlias

    from django.db.models.sql.query import Query
    from django.db.models.sql.where import WhereNode
    from django.utils.tree import _NodeChildren

    from django_strawberry_framework.keyset import KeysetSeek
    from django_strawberry_framework.utils.typing import ConcreteField, ModelField

    from .join_taxonomy import RelationJoinDescriptor
    from .plans import OrderEntry

    #: A canonical window-qual signature (``window_predicate_signature``): an
    #: order-independent tuple of the normalized ``("leaf", ...)`` /
    #: ``("node", ...)`` tuples ``_normalize_window_node`` builds.
    WindowSignature: TypeAlias = tuple[object, ...]


def unwindowable_child_queryset_reason(
    queryset: models.QuerySet[models.Model, object],
) -> Literal["sliced", "select_for_update", "combined", "distinct", "values"] | None:
    """Classify child queryset states that cannot be used for windowed prefetch.

    The planner checks the base child queryset from the related model's default
    manager or the target's ``get_queryset`` hook before building a
    ``NestedConnectionRequest``. These shapes can raise during window construction
    or change the result of the planned query:

    - ``sliced``: ``.order_by()`` on a sliced queryset raises ``TypeError:
      Cannot reorder a query once a slice has been taken`` - a deep Django
      error, not a package fallback.
    - ``select_for_update``: a locking queryset must not have its lock
      silently dropped by the lateral raw-SQL path (and a locked window
      scan is never what the consumer meant).
    - ``combined``: union/intersection/difference querysets cannot take
      window annotations or per-partition filters.
    - ``distinct``: SQL evaluates window functions BEFORE ``DISTINCT``, so the
      ``_dst_total_count`` ``Count(1) OVER`` annotation would over-count a
      de-duplicated child queryset. The correctness-critical reason of the five
      (spec-033 Decision 6, the unwindowable-child-queryset refusal arm): a
      silently wrong ``totalCount`` is worse than a per-parent count that is
      right.
    - ``values``: a ``values()``/``values_list()`` iterable has no model
      instances to carry the window attributes.

    Returns a short reason string (stable, test/telemetry-friendly) or
    ``None`` for a plain windowable queryset. The walker treats any reason as a
    WHOLE-RELATION refusal (spec-033 Decision 6): the relation is left unplanned
    for every response key - no prefetch, no resolver keys,
    so the per-parent resolution stays strictness-visible and any truly
    invalid consumer shape raises ITS OWN error at the field with normal
    error locality.

    Fetch-time recognizers reuse this classifier as their first gate
    (``lateral_fetch._recognize_lateral_fetch``,
    ``single_parent_fetch._fetch_single_parent_rows``); they still degrade to
    the windowed body rather than leaving the selection unplanned.
    """
    query = getattr(queryset, "query", None)
    if getattr(query, "is_sliced", False):
        return "sliced"
    if getattr(query, "select_for_update", False):
        return "select_for_update"
    if getattr(query, "combinator", None):
        return "combined"
    if getattr(query, "distinct", False):
        return "distinct"
    iterable_class = getattr(queryset, "_iterable_class", ModelIterable)
    if not (is_class(iterable_class) and issubclass(iterable_class, ModelIterable)):
        return "values"
    return None


def _deduplicate_parent_ids(parent_ids: list[object]) -> list[object]:
    """De-duplicate hashable parent ids; discard NULL ids that cannot match a branch."""
    try:
        unique = dict.fromkeys(parent_ids)
        _ = unique.pop(None, None)
        return list(unique)
    except TypeError:
        # Unhashable values cannot be represented by the ordered dict, so
        # retain their original order and only remove non-matching NULLs.
        return [value for value in parent_ids if value is not None]


def _split_parent_in(
    where: WhereNode,
    *,
    column: str,
    table: str,
) -> tuple[list[object] | None, _NodeChildren]:
    """Split a fetch-time WHERE into ``(parent ids, residue)`` around the window quals.

    The root must be a non-negated ``AND``; each child is a window-range qual
    (``_is_window_qual``, skipped), the first prefetch ``__in`` lookup on the
    parent link ``column`` / ``table`` (``_parent_in_values``), or residue - an
    extra consumer, visibility or keyset filter, a second IN, an expression rhs.
    Returns ``(None, [])`` for any other root and ``None`` ids when no IN
    matched; each nested-connection fetch recognizer judges the residue.
    """
    if where.negated or where.connector != "AND":
        return None, []
    parent_ids: list[object] | None = None
    residue: _NodeChildren = []
    for child in where.children:
        if _is_window_qual(child):
            continue
        if parent_ids is None:
            parent_ids = _parent_in_values(child, column=column, table=table)
            if parent_ids is not None:
                continue
        residue.append(child)
    return parent_ids, residue


def _is_window_qual(node: object) -> bool:
    """Return whether the predicate is a window lookup or a non-negated subtree of them.

    For example, every leaf of the nested ``(range) OR rn = 1`` marker
    filter carries a ``Window`` expression as its ``lhs``. The shared
    ``window_predicate_signature`` resolves planned names, operators and bounds.
    """
    if isinstance(node, Node):
        return not node.negated and all(_is_window_qual(sub) for sub in node.children)
    return isinstance(getattr(node, "lhs", None), Window)


def _normalize_window_node(node: object, names_by_id: dict[int, str]) -> WindowSignature | None:
    """Normalize one window-qual node to a canonical comparable signature, or ``None``.

    A leaf becomes ``("leaf", annotation-name, lookup, rhs)`` - the annotation
    resolved by IDENTITY against the query's ``Window`` annotations (a filter on
    an annotation carries the annotation object itself as the lookup ``lhs``), the
    lookup operator, and the plain bound value. A nested ``WhereNode`` becomes
    ``("node", connector, negated, sorted child signatures)`` - order-independent
    but MULTIPLICITY-preserving (a duplicated bound is not silently collapsed).
    Returns ``None`` when a leaf's ``lhs`` is not a mapped window annotation or
    its ``rhs`` is an expression rather than a plain value, so an unreadable
    window qual fails closed. A leaf's ``lookup_name`` (always present on a
    Django lookup) rides the signature verbatim, so a ``gt`` bound never compares
    equal to an ``lte`` one.
    """
    if isinstance(node, Node):
        subs: list[WindowSignature] = []
        for child in node.children:
            normalized = _normalize_window_node(child, names_by_id)
            if normalized is None:
                return None
            subs.append(normalized)
        return (
            "node",
            node.connector,
            bool(node.negated),
            tuple(sorted(subs, key=repr)),
        )
    name = names_by_id.get(id(getattr(node, "lhs", None)))
    if name is None:
        return None
    rhs = getattr(node, "rhs", None)
    if hasattr(rhs, "resolve_expression"):
        return None
    return (
        "leaf",
        name,
        getattr(node, "lookup_name", None),
        rhs,
    )


def window_predicate_signature(query: Query) -> WindowSignature | None:
    """Return a canonical signature of the window-range quals in ``query.where``.

    The shared wrapper captures this signature from the planned windowed
    queryset and compares it with the fetch-time query when a recognizer
    requests a match.
    A strategy executes from its stored plan, so comparison must detect a
    changed, removed, added, or duplicated window lookup and any wrong
    ``_dst_*`` annotation. The structural ``_is_window_qual`` check identifies
    window lookups for this comparison.

    Every window qual (a leaf whose ``lhs`` is a ``Window`` annotation, plus the
    nested marker ``OR`` node) is normalized and gathered into an
    order-independent, multiplicity-preserving tuple; NON-window children (the
    prefetch ``__in``, a visibility scope, a keyset seek) are ignored here - the
    recognizers prove those separately. An EMPTY tuple is the valid signature of
    an unbounded window that plans no row-number filter, and is deliberately
    distinct from ``None``, which means a window qual could not be normalized and
    the shape must fail closed at the comparison.
    """
    names_by_id = {
        id(expression): name
        for name, expression in query.annotations.items()
        if isinstance(expression, Window)
    }
    signatures: list[WindowSignature] = []
    for child in query.where.children:
        if not _is_window_qual(child):
            continue
        normalized = _normalize_window_node(child, names_by_id)
        if normalized is None:
            return None
        signatures.append(normalized)
    return tuple(sorted(signatures, key=repr))


def _parent_in_values(node: object, *, column: str, table: str) -> list[object] | None:
    """Return parent-link values from Django's prefetch ``__in`` lookup, or ``None``.

    Matches by the lookup's target ``column`` AND ``table`` (the child table for
    ``DIRECT_FK``, the through table for ``THROUGH_TABLE`` - Django's
    ``reuse_all=True`` join reuse resolves the M2M path to the through FK
    column directly) and requires a plain expression-free value list.
    """
    if getattr(node, "lookup_name", None) != "in":
        return None
    # A column lookup's ``lhs`` is a ``Col``, whose ``target`` is the field.
    target: ConcreteField | None = getattr(getattr(node, "lhs", None), "target", None)
    if target is None or getattr(target, "column", None) != column:
        return None
    if target.model._meta.db_table != table:
        return None
    # A qual carrying ``lookup_name`` is a ``Lookup``.
    rhs = read_attr(node, "rhs")
    if not is_list_or_tuple(rhs):
        return None
    if any(hasattr(value, "resolve_expression") for value in rhs):
        return None
    return list(rhs)


def selected_cols(queryset: QuerySet[models.Model]) -> tuple[Query, list[Col]]:
    """Return Django's selected ``Col``s for ``queryset``'s model and the query that compiled them.

    Django computes them: ``Query.get_select_mask`` reads the ``.only()`` /
    ``.defer()`` state and ``SQLCompiler.get_default_columns`` turns the mask
    into the model's selected ``Col``s in concrete-field order (the pk included
    whatever the mask names), joining each multi-table inheritance parent the
    mask reaches into the returned query's ``alias_map``. Django's own error
    propagates for a projection it refuses (an unknown ``.only()`` / ``.defer()``
    name).
    """
    query = queryset.query.clone()
    selected = _query_compiler(query, queryset.db).get_default_columns(query.get_select_mask())
    return query, [require_instance(column, Col) for column in selected]


class RecognizedFetchQuerySet(QuerySet[models.Model, models.Model]):
    """Shared skeleton for a windowed-prefetch queryset with a recognized fast path.

    ``lateral_fetch.py::LateralQuerySet`` and
    ``single_parent_fetch.py::SingleParentWindowQuerySet`` are the two
    subclasses: each queryset's ORM body IS the windowed queryset the default
    strategy would plan, a per-strategy spec (the class attribute named by
    ``_dst_spec_attr``) rides alongside through every clone (``.using()`` and
    the prefetch machinery's ``.filter()`` go through ``_clone``), and
    ``_fetch_all`` swaps in the strategy's execution only when
    ``_fetch_recognized_rows`` recognizes the fetch-time query completely; any
    other shape executes the windowed body via the superclass - Django-internals
    drift degrades performance, never correctness.

    ``_dst_window_signature`` is the signature of the window-range quals the
    PLANNED windowed body carried when it was wrapped
    (``window_predicate_signature``), captured once so the
    fetch-time recognizer can prove the row-number range was not mutated before
    trusting the strategy's own query. ``None`` means the planned window could
    not be normalized, so the fast path never engages (fail closed).
    """

    # Named by each subclass; ``_clone`` copies it alongside the signature.
    _dst_spec_attr: ClassVar[str]
    _dst_window_signature: WindowSignature | None = None

    def _clone(self) -> RecognizedFetchQuerySet:
        clone = super_clone_queryset(RecognizedFetchQuerySet, self)
        setattr(clone, self._dst_spec_attr, getattr(self, self._dst_spec_attr))
        clone._dst_window_signature = self._dst_window_signature
        return clone

    @classmethod
    def rebind(cls, queryset: QuerySet[models.Model], spec: object) -> RecognizedFetchQuerySet:
        """Rebind ``queryset`` (an exact ``QuerySet``, the windowed body) as this class.

        A chain-then-reclass: a subclass adds no construction-time state beyond
        the spec attribute ``_dst_spec_attr`` names, so the class swap on a
        fresh clone is safe and keeps the windowed body verbatim. The planned
        window-range signature is captured here - read off the windowed body
        BEFORE Django's prefetch machinery appends the parent ``__in`` - so the
        wrapper can later compare the normalized fetch-time and planned ranges.
        Predicate sibling order is immaterial.
        """
        clone = queryset.all()
        clone.__class__ = cls  # a write that rebinds a framework-built clone, not a read
        rebound = require_instance(clone, cls)
        setattr(rebound, cls._dst_spec_attr, spec)
        rebound._dst_window_signature = window_predicate_signature(queryset.query)
        return rebound

    def _planned_parent_in(
        self,
        order_by: tuple[OrderEntry, ...],
        *,
        column: str,
        table: str,
    ) -> tuple[list[object], _NodeChildren] | None:
        """Return the de-duplicated parent ids and WHERE residue, or ``None`` off the plan.

        ``None`` unless the fetch-time order and window-range quals are the planned
        ones and Django's prefetch ``__in`` on the parent link ``column`` / ``table``
        is found. The planner materialized a target hook's ``.reverse()`` as explicit
        terms under the forward flag (``plans.py::normalize_order_direction``), so a
        reversed flag means the queryset was reordered after planning.
        """
        query = self.query
        planned_signature = self._dst_window_signature
        if (
            tuple(query.order_by) != order_by
            or not query.standard_ordering
            or planned_signature is None
            or window_predicate_signature(query) != planned_signature
        ):
            return None
        parent_ids, residue = _split_parent_in(query.where, column=column, table=table)
        if parent_ids is None:
            return None
        return _deduplicate_parent_ids(parent_ids), residue

    def _fetch_recognized_rows(self) -> list[models.Model] | None:
        """Return the strategy's rows, or ``None`` for every unrecognized shape."""
        raise NotImplementedError

    @override
    def _fetch_all(self) -> None:
        if self._result_cache is None:
            rows = self._fetch_recognized_rows()
            if rows is not None:
                self._result_cache: list[models.Model] | None = rows
        # The superclass call is a no-op on a populated cache except for the
        # nested ``prefetch_related`` pass, which recognized rows need too.
        super()._fetch_all()


@dataclass(frozen=True)
class NestedConnectionRequest:
    """Everything the walker resolved about one plannable nested connection.

    The planner builds a request after the shared eligibility checks.
    ``django_field`` carries the original Django relation. The built-in
    correlated strategies read its classified ``join`` descriptor.
    ``child_queryset`` already carries the projection and deeper prefetches.
    ``order_by`` is the deterministic forward order used for attached rows.
    The slice arguments feed ``window_range_plan``, which gives the renderer
    the bounds and any empty-page marker to preserve. A ``next_page_probe``
    fetches one extra sentinel row to determine ``hasNextPage`` on a page
    with ``with_total_count=False``. An empty-page marker can require the
    count annotation when ``totalCount`` is absent. A parent's rows reached
    via ``lookup`` land under ``to_attr``.
    """

    django_field: ModelField
    relation_field_name: str
    prefix: str
    child_queryset: QuerySet[models.Model]
    join: RelationJoinDescriptor
    order_by: tuple[OrderEntry, ...]
    offset: int
    limit: int | None
    reverse: bool
    with_total_count: bool
    to_attr: str
    lookup: str
    next_page_probe: bool = False
    # The decoded value seek (a ``keyset.KeysetSeek``, under the cursor
    # vocabulary of ``order_by``: ``plans.py::effective_cursor_state``) for a
    # keyset connection resolving ``after:``, or ``None`` (offset windows AND
    # keyset first pages alike). Forward-only by the walker's fallback
    # discipline; ``apply_window_pagination`` enforces that loudly.
    keyset_seek: KeysetSeek | None = None

    @property
    def range_plan(self) -> WindowRangePlan:
        """The slice arguments as the bounds and shapes a recognized fetch renders."""
        return window_range_plan(
            offset=self.offset,
            limit=self.limit,
            reverse=self.reverse,
            next_page_probe=self.next_page_probe,
        )


class NestedConnectionStrategy(Protocol):
    """One way to fetch a nested connection's per-parent pages.

    ``plan`` attaches fetch directives for ``request`` to ``plan`` and
    returns ``True``; returning ``False`` leaves the selection UNPLANNED
    (the walker then records no resolver identities, so the per-parent
    access stays visible to strictness). A strategy that refuses every
    response key is a whole-relation refusal that leaks none of the child
    plan's or its own candidate's resolver keys, fk-id elisions or
    ``cacheable`` flip into the parent plan (spec-033 Decision 6).
    Implementations must satisfy the ``to_attr`` row contract described in
    the module docstring.
    """

    name: str

    def plan(self, request: NestedConnectionRequest, plan: OptimizationPlan, /) -> bool:
        """Attach fetch directives for one nested connection; ``True`` = planned."""
        raise NotImplementedError


#: The single public strategy-selection type. Every seam that lets a consumer
#: choose a nested-connection fetch backend accepts this shape: the
#: ``DjangoOptimizerExtension`` constructor's ``nested_connection_strategy=``
#: kwarg, the ``OptimizerHint.nested_strategy`` field, and the
#: ``OptimizerHint.strategy(...)`` factory. A value is either a registered
#: strategy name (``"windowed"`` / ``"lateral"`` / ``"auto"``) or a
#: consumer-authored ``NestedConnectionStrategy`` instance; ``resolve_strategy``
#: validates it. Owned here beside ``NestedConnectionStrategy`` and
#: ``resolve_strategy`` so the three annotation sites share one definition; the
#: hint module imports it (and ``resolve_strategy``) at runtime so
#: ``typing.get_type_hints`` can resolve the annotation in the module namespace.
#: The dependency points from ``hints`` to ``nested_fetch``.
StrategySelection = str | NestedConnectionStrategy


def attach_windowed_prefetch(
    request: NestedConnectionRequest,
    plan: OptimizationPlan,
    *,
    wrap: Callable[[QuerySet[models.Model]], QuerySet[models.Model]] | None = None,
) -> bool:
    """Window the request's child queryset and carry it as a ``to_attr`` Prefetch.

    The optional ``wrap`` attaches a strategy spec while preserving the prepared
    ORM window as fallback. Attach the queryset at the request's lookup and
    reserved attribute. Return ``True``, the strategy's planned verdict.
    """
    windowed_queryset = apply_window_pagination(
        request.child_queryset,
        # A request's join is windowable by construction, and a windowable
        # join always carries its partition.
        partition_by=require(request.join.partition_expr, is_str),
        order_by=request.order_by,
        offset=request.offset,
        limit=request.limit,
        reverse=request.reverse,
        with_total_count=request.with_total_count,
        next_page_probe=request.next_page_probe,
        keyset_seek=request.keyset_seek,
    )
    if wrap is not None:
        windowed_queryset = wrap(windowed_queryset)
    append_prefetch_unique(
        plan.prefetch_related,
        Prefetch(request.lookup, queryset=windowed_queryset, to_attr=request.to_attr),
    )
    return True


class WindowedPrefetchStrategy:
    """The default: the windowed prefetch (spec-033 Decision 4).

    Planning may wrap an eligible count-free, bounded first page over a direct
    FK in ``SingleParentWindowQuerySet`` (``optimizer/single_parent_fetch.py``).
    With ``SINGLE_PARENT_FAST_PATH`` enabled at fetch time, a recognized
    query for one parent uses a filtered ``LIMIT`` and synthesizes
    ``_dst_row_number`` in Python. Otherwise the wrapper runs the stored ORM
    window. A lateral plan that delegates here can use the same fast path.
    """

    name: str = "windowed"

    def plan(self, request: NestedConnectionRequest, plan: OptimizationPlan) -> bool:
        """Window the child queryset and carry it as a ``to_attr`` Prefetch."""
        # Import lazily because the single-parent adapter imports the shared wrapper.
        from .single_parent_fetch import SingleParentWindowQuerySet, single_parent_spec  # noqa: PLC0415 - import cycle

        spec = single_parent_spec(request)
        wrap = partial(SingleParentWindowQuerySet.rebind, spec=spec) if spec else None
        return attach_windowed_prefetch(request, plan, wrap=wrap)


#: The shared default-strategy singleton (stateless, so one instance serves
#: every extension and every direct ``plan_optimizations`` caller).
WINDOWED_STRATEGY = WindowedPrefetchStrategy()


class AutoNestedConnectionStrategy:
    """Plan a windowed fetch that can use native lateral SQL at fetch time.

    The lateral strategy handles planning and delegates unsupported plan shapes
    to the windowed strategy, which can install its single-parent wrapper.
    For a lateral-capable plan, the executor uses the queryset's effective
    alias and shape to select native PostgreSQL lateral SQL or the stored
    ORM window. The strategy instance is stable across aliases.
    """

    name: str = "auto"

    def plan(self, request: NestedConnectionRequest, plan: OptimizationPlan) -> bool:
        """Delegate prefetch planning to the lateral strategy."""
        return _lateral_strategy().plan(request, plan)


#: The shared automatic-strategy singleton. It remains stable across every DB
#: route. The lateral executor chooses using the queryset's effective alias.
AUTO_STRATEGY = AutoNestedConnectionStrategy()


def _lateral_strategy() -> NestedConnectionStrategy:
    """Delay the import because lateral_fetch imports this module's request primitives."""
    from .lateral_fetch import LATERAL_STRATEGY  # noqa: PLC0415 - import cycle

    return LATERAL_STRATEGY


@cache
def _builtin_strategies() -> Mapping[str, Callable[[], NestedConnectionStrategy]]:
    """Resolve names by hash and load only the selected backend."""
    return MappingProxyType({"windowed": lambda: WINDOWED_STRATEGY, "lateral": _lateral_strategy})


def resolve_strategy(value: object) -> NestedConnectionStrategy:
    """Resolve a strategy selection to an instance, failing loud on typos.

    Accepts a registered name (``"windowed"`` / ``"lateral"``), the stable
    ``"auto"`` strategy, or a consumer-authored ``NestedConnectionStrategy``
    instance. When ``"auto"`` produces a lateral-capable plan, the queryset
    chooses native lateral SQL or its stored ORM window at fetch time using
    its effective database alias and shape. ``None`` reads the
    ``NESTED_CONNECTION_STRATEGY`` setting, defaulting to ``"windowed"``.

    A name is read by its real class (``utils/_narrowing.py::is_str``, which never
    reads ``__class__``), so a lazy proxy of a name (``SimpleLazyObject``) is not a
    ``str`` and has no ``plan``, and takes the typed rejection. A class is read as
    the object a lazy proxy stands for (``utils/lazy.py::unwrap_lazy_object``), so a
    proxy of a strategy class, whose ``plan`` is unbound, is refused as the class
    is. An unknown string is shown using its
    ``repr`` and the expected names. Other rejected values are described by
    their real type.
    """
    if value is None:
        value = getattr(settings, NESTED_CONNECTION_STRATEGY_KEY, "windowed")
    if is_str(value):
        if value == "auto":
            return AUTO_STRATEGY
        registry = _builtin_strategies()
        provider = registry.get(value)
        if provider is None:
            raise ConfigurationError(
                f"Unknown nested_connection_strategy {value!r}; expected "
                f"one of {sorted(registry)} or 'auto' or a NestedConnectionStrategy "
                f"instance.",
            )
        return provider()
    if not is_class(unwrap_lazy_object(value)) and callable(getattr(value, "plan", None)):
        # A non-class value with a callable ``plan`` is a consumer strategy.
        return cast("NestedConnectionStrategy", value)
    raise ConfigurationError(
        f"nested_connection_strategy must be a strategy name, 'auto', or an object "
        f"with a plan(request, plan) method; got {introspection.kind(value)}.",
    )


def active_strategy() -> NestedConnectionStrategy:
    """Return the strategy the current execution planned with; windowed by default.

    Published on the execution frame by ``DjangoOptimizerExtension.on_execute``
    for the walker, which cannot import the extension module (the dependency
    points the other way). Outside a managed execution there is no strategy to
    read and the default answers, which is what an unmanaged caller gets.
    """
    strategy = active_nested_strategy()
    return strategy if strategy is not None else WINDOWED_STRATEGY

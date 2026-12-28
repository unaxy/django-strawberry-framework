"""``OptimizationPlan`` - the shape the walker emits and the extension consumes.

The plan is a simple data class carrying optimization directives and metadata:

- ``select_related``: forward FK / OneToOne joins that collapse into the
  parent query via ``QuerySet.select_related(*names)``.
- ``prefetch_related``: many-side relations (reverse FK, M2M, GenericRelation) and
  visibility-downgraded forward rels, usually expressed as
  ``django.db.models.Prefetch`` objects. Consumed by
  ``QuerySet.prefetch_related(*lookups)``.
- ``only_fields``: scalar column names for ``QuerySet.only(*names)``,
  including the FK columns required to materialize ``select_related``
  joins, which Django refuses to build over a relation the projection omits.
- ``fk_id_elisions``: branch-sensitive resolver keys for forward FK /
  OneToOne fields where only the target primary key is selected, so the
  resolver can use the source row's ``<field>_id`` value instead of
  lazy-loading the related row.
- ``planned_resolver_keys``: branch-sensitive resolver keys for relations
  covered by the plan, used by strictness checks.
- ``select_path_resolver_keys`` / ``prefetch_path_resolver_keys``: the resolver
  keys each planned join (or FK-id elision) and each planned prefetch lookup
  satisfies, so a consumer ``Prefetch`` that takes a path over withdraws exactly
  the keys the plan no longer serves.
- ``prefetch_path_seals``: for each planned prefetch whose target type declares
  ``get_queryset``, how a consumer queryset seeded on that path is scoped by the
  hook (``PrefetchSeal``).
- ``hinted_below``: the planned prefetch paths a consumer hint continues below its
  relation, which run after the plan's own.
- ``planned_windows`` / ``window_fetches``: for each planned connection window, the
  bounds and cursor vocabulary it was fetched under, and the fetches planned for it.
  ``supplied`` names the consumer querysets those fetches start from.
- ``finalized_*`` metadata: immutable membership sets computed during
  ``finalize()`` so context publishing can reuse cache-hit metadata without
  rebuilding sets or lookup paths.
- ``cacheable``: whether this plan can be reused from the extension's plan
  cache.
- ``introduce_projection``: whether applying the plan may turn a queryset that
  carries no ``.only()`` / ``.defer()`` into a projected one (``QUERY`` only; any
  other operation only widens a projection the queryset already carries).

The plan starts with mutable sequence fields while the walker descends the
selection tree, then ``finalize()`` publishes tuple-backed fields for cache and
extension handoff. The extension applies the final plan to the root queryset
in a single pass once the walk completes.
"""

from __future__ import annotations

import copy
from collections.abc import Mapping, MutableSequence
from dataclasses import dataclass, field, replace
from functools import cached_property
from typing import TYPE_CHECKING, NamedTuple, TypeVar, cast

from django.core.exceptions import EmptyResultSet, FieldDoesNotExist, FieldError
from django.db import router
from django.db.models import (
    Count,
    F,
    ManyToOneRel,
    OrderBy,
    Prefetch,
    Q,
    QuerySet,
    Value,
    Window,
    sql,
)
from django.db.models.constants import LOOKUP_SEP
from django.db.models.expressions import BaseExpression, RowRange
from django.db.models.functions import Random, RowNumber
from django.db.models.query_utils import select_related_descend
from django.db.models.sql.where import WhereNode
from graphql.pyutils import Path
from typing_extensions import override

from django_strawberry_framework.exceptions import OptimizerError
from django_strawberry_framework.keyset import (
    CursorColumn,
    CursorState,
    admitted_cursor_column,
    keyset_contract_error,
)
from django_strawberry_framework.utils import introspection
from django_strawberry_framework.utils._narrowing import (
    instance_state,
    is_dict,
    list_of,
    optional_instance,
    read_attr,
    require,
)
from django_strawberry_framework.utils._queryset_private import (
    queryset_db,
    queryset_prefetch_lookups,
)
from django_strawberry_framework.utils.connections import (
    FetchMode,
    assert_window_fetch_mode,
    window_range_plan,
)
from django_strawberry_framework.utils.querysets import (
    _concrete_or_none,
    orders_by_own_columns,
    resolve_order_name,
    selected_order,
)
from django_strawberry_framework.utils.relations import (
    field_by_attribute,
    instance_accessor,
    is_forward_single_relation,
    is_model_class,
    relation_bool,
    relation_path_fields,
    respell_relation_path,
)

from .field_meta import FieldMeta
from .predicates import visible_value_path

if TYPE_CHECKING:
    from collections.abc import Callable, Iterable, Iterator, Sequence
    from collections.abc import Set as AbstractSet
    from typing import TypeAlias

    from django.db import models
    from django.db.models.expressions import Combinable, Expression
    from django.db.models.sql.compiler import SQLCompiler
    from django.db.models.sql.query import Query
    from graphql import GraphQLResolveInfo

    from django_strawberry_framework.keyset import KeysetSeek
    from django_strawberry_framework.utils._queryset_private import PrefetchLookup
    from django_strawberry_framework.utils.connections import (
        ConnectionWindowBounds,
        WindowRangePlan,
    )
    from django_strawberry_framework.utils.typing import ModelField

    #: One connection order entry both ``QuerySet.order_by`` and a ``Window``'s
    #: ``order_by`` accept: a string ref, an ``F``, or an expression (``OrderBy``,
    #: ``Lower(...)``, ...).
    OrderEntry: TypeAlias = str | F | Expression
    #: Answers a relation's accessor path with the queryset supplying its rows (``supplied_rows``).
    SuppliedRows: TypeAlias = Callable[[str], QuerySet[models.Model] | None]


#: ``Query.get_compiler``: django-stubs types its result ``Any``; Django returns the
#: ``SQLCompiler`` for the alias, whose ``get_order_by`` resolves each ORDER BY term.
_query_compiler: Callable[[Query, str], SQLCompiler] = sql.Query.get_compiler

#: ``select_related_descend``: django-stubs types ``field`` as a ``Field`` and
#: ``select_mask`` as a set; the compiler passes reverse relations too, with the
#: dict ``Query.get_select_mask`` returns.
_select_related_descend: Callable[..., bool] = select_related_descend

_T = TypeVar("_T")
_M = TypeVar("_M", bound="models.Model")
_RowT = TypeVar("_RowT")
_O = TypeVar("_O")


def _lookup_path(entry: PrefetchLookup) -> str:
    """Return Django's attachment destination for a prefetch entry.

    A string supplies its own destination. A ``Prefetch`` with ``to_attr`` can
    traverse the same relation as another entry while attaching to a different
    destination, exposed as ``prefetch_to``.
    """
    return entry if isinstance(entry, str) else entry.prefetch_to


def drop_misplaced_generic_keys(
    lookups: Iterable[PrefetchLookup],
    model: type[models.Model],
    source: QuerySet[models.Model],
) -> tuple[PrefetchLookup, ...]:
    """Return ``lookups`` over ``model`` rows without the generic keys Django reads elsewhere.

    Django prefetches a ``GenericForeignKey`` by name from the database the router names, with no
    hint of the rows that hold the key, where the key's own read takes its row's. So where the
    rows of ``source``, the nearest queryset at or above these to name its database, are not read
    from the router's, each key is left to its own read. ``GenericPrefetch`` names its querysets
    and stays. The lookups are one request's own copies
    (``utils/_queryset_private.py::unshared_lookups``), rewritten in place below the first level.
    """
    kept: list[PrefetchLookup] = []
    for entry in lookups:
        rows = None if isinstance(entry, str) else entry.queryset
        if rows is not None:
            instance_state(rows)["_prefetch_related_lookups"] = drop_misplaced_generic_keys(
                queryset_prefetch_lookups(rows),
                rows.model,
                source if queryset_db(rows) is None else rows,
            )
        elif _is_generic_key(model, entry) and source.db != router.db_for_read(source.model):
            continue
        kept.append(entry)
    return tuple(kept)


def _is_generic_key(model: type[models.Model], entry: PrefetchLookup) -> bool:
    """Whether ``entry``, which carries no queryset, ends on a ``GenericForeignKey``."""
    if read_attr(entry, "querysets", None):
        return False
    head, _, name = (entry if isinstance(entry, str) else entry.prefetch_through).rpartition(
        LOOKUP_SEP,
    )
    hops = relation_path_fields(model, head, source="accessor")
    if head and not hops:
        return False
    owner = read_attr(hops[-1], "related_model") if hops else model
    key = field_by_attribute(require(owner, is_model_class), name)
    return key is not None and bool(key.is_relation) and key.related_model is None


def _hops(entry: PrefetchLookup) -> int:
    """Return how many relations a prefetch entry traverses beneath its first."""
    return (entry if isinstance(entry, str) else entry.prefetch_through).count(LOOKUP_SEP)


def record_path_resolver_keys(
    path_map: dict[str, tuple[str, ...]],
    lookup_path: str,
    keys: tuple[str, ...],
) -> None:
    """Append unique resolver keys onto one path ledger entry (a select or a prefetch one)."""
    if keys:
        path_map[lookup_path] = tuple(dict.fromkeys((*path_map.get(lookup_path, ()), *keys)))


class _IndexedList(list[_T]):
    """List with a construction-time membership index for optimizer builders.

    Only ``append_unique`` maintains the ``_seen`` sidecar index; every other
    ``list`` mutator would desynchronize the index from the contents. Every
    optimizer writer goes through ``append_unique``, so this is a usage
    constraint, not a runtime guard: a future caller reaching for any other
    mutator must rebuild the list instead.
    """

    __slots__: tuple[str, ...] = ("_key", "_seen")

    def __init__(self, *, key: Callable[[_T], object] | None = None) -> None:
        # ``key=None`` means "index by the value itself". ``append_unique``
        # is the walker's single hottest call (one per scalar projection, connector
        # column, and resolver key), so the identity branch is inlined rather than
        # routed through an identity key callable, skipping a Python-level call
        # per append.
        super().__init__()
        self._key: Callable[[_T], object] | None = key
        self._seen: set[object] = set()

    def append_unique(self, value: _T) -> None:
        """Append ``value`` once, using the sidecar index (every key is a ``str``)."""
        key = self._key
        index_key = value if key is None else key(value)
        if index_key in self._seen:
            return
        super().append(value)
        self._seen.add(index_key)


class JoinPrefix(NamedTuple):
    """The ``select_related`` JOIN path a planned level hangs beneath, in both spellings.

    ``query`` is the query-name spelling ``select_related`` and ``only()`` read,
    ``accessor`` the spelling ``prefetch_related`` resolves on the instance
    (``utils/relations.py::RelationSpelling``). Each carries its trailing
    ``__``; both are ``""`` at the root. They differ where a reverse hop's
    ``related_query_name()`` and ``get_accessor_name()`` do.
    """

    query: str
    accessor: str


@dataclass(frozen=True)
class PrefetchSeal:
    """How a planned prefetch's target type scopes a consumer queryset on the same path.

    Written by the walker for every prefetch it plans onto a target type that
    declares ``get_queryset``, beside the planned ``Prefetch`` itself. The walker
    applies the hook to the generated child; a consumer ``Prefetch`` the
    reconciliation lets win on that path (``diff_plan_for_queryset``) has never met
    the hook, so it is sealed through ``seal`` - the walker's own child builder,
    seeded with the consumer queryset (``None`` seeds the relation's own base rows)
    - and the relation stays planned: its resolver trusts the rows instead of
    re-reading each parent's relation through the hook.

    ``model`` is the relation's target model: only a seed over that model's table is
    sealed, a proxy's or its concrete model's included, since ``seal`` hands the hook
    the seed as the target type's own model and the rows complete as that type (a seed
    over an MTI child is left to the consumer; an unresolved target, ``None``, matches
    no seed).

    ``own_keys`` are the resolver keys of the relation itself. They stay planned
    when the consumer's rows are sealed; every other key the planned ``Prefetch``
    satisfied (its child plan's nested relations, which the consumer queryset
    does not carry) leaves the plan with it.

    ``seal`` closes over the relation's static field and target metadata only;
    the request's resolve info is handed to it per call, so the plan carries no
    request state.
    """

    own_keys: tuple[str, ...]
    model: type[models.Model] | None
    seal: Callable[
        [QuerySet[models.Model] | None, GraphQLResolveInfo[object] | None],
        QuerySet[models.Model],
    ]


@dataclass(frozen=True)
class WindowFetch:
    """One fetch of a relation connection's window: the attribute it fills, and with what.

    ``mode`` is what its rows answer beside themselves (``hasNextPage``, a count), ``loads``
    what a page reads off them: ``row_loads`` of ``child_queryset`` less the columns that
    attach a row to its parent, which every window loads; nothing for a page that selects
    no node, or holds none.
    """

    to_attr: str
    mode: FetchMode
    loads: frozenset[str]
    child_queryset: QuerySet[models.Model] = field(repr=False, compare=False)

    @override
    def __reduce__(self) -> tuple[object, ...]:
        """Leave out the child queryset, which pickling would run and only planning reads."""
        return WindowFetch, (
            self.to_attr,
            self.mode,
            self.loads,
            None,
        )

    def covers(self, page: WindowFetch) -> bool:
        """Whether this fetch serves ``page`` of the same window with nothing left to query.

        Rows that defer nothing (``all but []``) hold every column of their level.
        """
        return self.mode.answers(page.mode) and all(
            " ".join((*load.split()[:-1], "all but []")) in self.loads
            for load in page.loads - self.loads
        )

    def batches(self) -> set[str]:
        """Return the prefetches below its rows, each a query wherever this fetch runs."""
        loads = row_loads(self.child_queryset)
        return {load for load in loads if load.split()[-2:-1] == ["prefetch"]}


@dataclass(frozen=True)
class PlannedWindow:
    """What one planned connection window is fetched under, and where its rows land.

    ``bounds`` is the window's ``(offset, limit, reverse)`` slice from
    ``utils/connections.py::derive_connection_window_bounds`` (or its keyset
    twin); ``cursor_state`` is the effective order's cursor vocabulary
    (``effective_cursor_state``) for a keyset window, ``None`` for an offset
    one. The relation-connection resolver derives its own bounds from the
    arguments it receives and serves the window only when they equal
    ``bounds``, so a window fetched under other arguments never reaches the
    page (``connection.py::_consume_window``). ``page`` is what this selection needs,
    under the attribute its fetch fills; ``fetches`` is every fetch of the window in the
    root plan (``OptimizationPlan.name_window``).
    """

    bounds: ConnectionWindowBounds
    cursor_state: CursorState | None
    page: WindowFetch
    fetches: Sequence[WindowFetch] = field(default=(), compare=False)

    @cached_property
    def to_attrs(self) -> tuple[str, ...]:
        """The attributes a parent row may hold this page's rows under, its own fetch's first.

        A row two paths lead to holds what one of them loaded, so where the page's own
        fetch did not run, another that covers it serves it.
        """
        page = self.page
        return (page.to_attr, *(fetch.to_attr for fetch in self.fetches if fetch.covers(page)))


@dataclass
class OptimizationPlan:
    """Optimization directives and resolver metadata for one root queryset.

    The walker builds the plan with mutable directive lists. ``finalize()`` returns
    a shallow copy with five directive tuples and three derived membership
    frozensets. Metadata dictionaries retain their references.

    Treat the plan and its metadata as read-only after handoff to
    ``DjangoOptimizerExtension``, the resolver context, or the plan cache. Use
    ``dataclasses.replace`` to derive a plan with different directives.
    """

    select_related: Sequence[str] = field(default_factory=_IndexedList[str])
    """Query-spelled single-valued paths, including reverse one-to-one joins."""

    prefetch_related: Sequence[PrefetchLookup] = field(
        default_factory=lambda: _IndexedList(key=_lookup_path),
    )
    """Strings or ``Prefetch`` objects for ``QuerySet.prefetch_related``.

    Generated relation plans use ``Prefetch`` objects so child querysets can
    consistently carry projection and nested lookup state. Plain strings are
    still accepted for compatibility with manual plans or defensive fallback
    branches.
    """

    only_fields: Sequence[str] = field(default_factory=_IndexedList[str])
    """Scalar column names for ``QuerySet.only``."""
    fk_id_elisions: Sequence[str] = field(default_factory=_IndexedList[str])
    """Resolver keys elided because the source row already carries the target id."""
    planned_resolver_keys: Sequence[str] = field(default_factory=_IndexedList[str])
    """Resolver keys for relations covered by this plan, used by strictness."""
    select_path_resolver_keys: dict[str, tuple[str, ...]] = field(default_factory=dict)
    """Resolver keys of the single-valued relation planned at each select path.

    Written by ``walker.py::_plan_select_relation`` for both of its outcomes: a
    ``select_related`` JOIN and an FK-id elision, keyed by the relation's field
    path. ``diff_plan_for_queryset`` reads it when a consumer ``Prefetch`` carrying
    a queryset owns the path: the JOIN or elision there leaves the plan, and these
    keys leave the published strictness / elision sentinels with it, so
    strictness sees whatever now loads per row. A JOIN through the path becomes
    a prefetch lookup and keeps its keys. Excluded from ``is_empty``.
    """
    prefetch_path_resolver_keys: dict[str, tuple[str, ...]] = field(default_factory=dict)
    """Resolver keys satisfied by each ``prefetch_related`` lookup (directive coupling).

    Written by ``walker.py::_plan_prefetch_relation`` (and the hinted-Prefetch
    branch) for the lookup path Django consumes. Includes the relation's own
    resolver identities plus nested keys absorbed from the child plan. Queryset
    diffing (``diff_plan_for_queryset``) uses this when a consumer ``Prefetch`` wins and
    the optimizer entry is dropped: those keys (and matching FK-id elisions)
    must leave the published strictness / elision sentinels, or nested N+1s
    under the dropped subtree are masked. When the consumer's queryset is sealed
    through the target type's hook instead (``prefetch_path_seals``), the
    relation's own keys stay planned and only the nested keys leave. Excluded
    from ``is_empty``.
    """
    prefetch_path_seals: dict[str, PrefetchSeal] = field(default_factory=dict)
    """Per planned prefetch lookup onto a hooked target type, its ``PrefetchSeal``.

    Written by ``walker.py::_plan_prefetch_relation`` and the hinted-``Prefetch``
    branch (on the relation's own path, for a relation the generated resolver
    reads) for a target whose type declares ``get_queryset``; read by
    ``diff_plan_for_queryset`` when a consumer ``Prefetch`` on that path would
    otherwise win unscoped. Excluded from ``is_empty``.
    """
    hinted_below: list[str] = field(default_factory=list)
    """The ``prefetch_related`` paths of hinted lookups that continue below their relation.

    One that leads back to a row the plan already holds fills that row's other relations
    with rows no hook narrowed, and Django fetches no relation twice. So planned entries
    run first: ``apply`` runs shorter paths first, since a path that comes back to a row
    is longer than the row's own, and a one-to-one child level, whose rows point back at
    the parent's, hands these lookups to its parent
    (``walker.py::_build_prefetch_child_queryset_from_base``).
    """
    planned_windows: dict[str, PlannedWindow] = field(default_factory=dict)
    """Per planned connection window, the bounds and vocabulary it was fetched under.

    Keyed by the window's branch-sensitive resolver keys (``resolver_key``,
    the vocabulary of ``planned_resolver_keys``), so one relation name at
    two depths or under two root fields keeps one entry per window.
    Written by ``nested_planner.py::plan_connection_relation`` for every
    window it plans: the window's bounds and, for a keyset window, the
    ``effective_cursor_state`` of its order, which the window's seek and
    ORDER BY already ran under. The extension publishes it to the execution
    frame (``_context.py::publish_planned_windows``) beside the planned
    resolver keys, and the relation-connection resolver reads it back under
    its own resolver key and hands it to ``connection.py::_consume_window``,
    which serves the window only under the bounds it was fetched with and
    mints the page's cursors under the same vocabulary. Resolver metadata
    (merged like ``planned_resolver_keys``), excluded from ``is_empty``.
    """
    window_fetches: dict[tuple[object, ...], list[WindowFetch]] = field(default_factory=dict)
    """The fetches of each relation connection window planned (``name_window``).

    One mapping for the whole root plan: every child plan is built with its parent's.
    """
    supplied: SuppliedRows | None = None
    """What the queryset this plan is walked for supplies to its windows (``supplied_rows``)."""

    finalized_fk_id_elisions: frozenset[str] | None = None
    """Frozen membership set for ``fk_id_elisions`` after ``finalize()``."""
    finalized_planned_resolver_keys: frozenset[str] | None = None
    """Frozen membership set for ``planned_resolver_keys`` after ``finalize()``."""
    finalized_lookup_paths: frozenset[str] | None = None
    """Frozen Django lookup paths covered by this plan after ``finalize()``."""
    introduce_projection: bool = True
    """Whether ``apply`` may project a queryset that carries no projection of its own.

    Set from the operation when the walker builds the plan (``QUERY`` introduces;
    ``MUTATION`` and ``SUBSCRIPTION`` do not) and cached with it, under a key that
    already names the operation. A plan that does not introduce still widens a
    consumer's ``.only()`` / ``.defer()`` to the columns the selection reads, so
    a hook, manager or resolver projection never leaves a selected column to
    lazy-load per row, whatever the operation.
    """
    rows_apart: bool = False
    """Whether each path to a row is planned by itself (``walker.py::_joined_rows``), as
    where a queryset's lookups or rows forbid one plan for all of them.
    """
    cacheable: bool = True
    """Whether this plan can be reused from the extension's plan cache.

    Visibility ``Prefetch`` downgrades may embed querysets produced by
    ``DjangoType.get_queryset(queryset, info)``. Those querysets can be
    request-dependent because ``info.context`` may carry the current
    user, tenant, or permissions. Plans containing such dynamic
    querysets must be applied for the current request only.
    """

    @property
    def is_empty(self) -> bool:
        """Whether the five directive sequences are empty.

        ``DjangoOptimizerExtension.apply_to`` uses this before reconciliation and
        application. The cacheability flag and other metadata stay outside the check.
        """
        return (
            not self.select_related
            and not self.prefetch_related
            and not self.only_fields
            and not self.fk_id_elisions
            and not self.planned_resolver_keys
        )

    def finalize(self) -> OptimizationPlan:
        """Return a replacement with tuple directives and derived membership frozensets.

        The walker calls this before handoff, as do callers publishing a derived
        plan. Repeated calls preserve directive values and return fresh plan objects.
        The shallow copy still shares its metadata dictionaries.
        """
        select_related = tuple(self.select_related)
        prefetch_related = tuple(self.prefetch_related)
        return replace(
            self,
            select_related=select_related,
            prefetch_related=prefetch_related,
            only_fields=tuple(self.only_fields),
            fk_id_elisions=tuple(self.fk_id_elisions),
            planned_resolver_keys=tuple(self.planned_resolver_keys),
            finalized_fk_id_elisions=frozenset(self.fk_id_elisions),
            finalized_planned_resolver_keys=frozenset(self.planned_resolver_keys),
            finalized_lookup_paths=frozenset(
                (*select_related, *_prefetch_lookup_paths(prefetch_related)),
            ),
        )

    def apply(self, queryset: QuerySet[_M]) -> QuerySet[_M]:
        """Return the queryset with the collected optimization directives.

        Release pre-existing joins that would supply a planned prefetch's rows,
        then reconcile projection before installing the plan's joins and prefetches.
        The plan already includes the link columns its new directives need.
        ``apply_projection`` also accounts for surviving consumer joins in only
        mode and loads existing prefetch links in either projection mode.

        A plan with ``introduce_projection`` off leaves an unrestricted queryset
        unrestricted and still widens a consumer projection.
        """
        if self.prefetch_related:
            queryset = _release_select_related_to_prefetches(queryset, self.prefetch_related)
        if self.only_fields:
            queryset = apply_projection(
                queryset,
                self.only_fields,
                introduce=self.introduce_projection,
            )
        if self.select_related:
            queryset = queryset.select_related(*self.select_related)
        if self.prefetch_related:
            queryset = queryset.prefetch_related(*sorted(self.prefetch_related, key=_hops))
        return queryset

    def merge_from(self, other: OptimizationPlan) -> None:
        """Merge one accepted construction-time plan into this plan.

        This is the single full-plan commit operation for transactional planner
        boundaries. Every mutable directive and its coupled construction-time
        metadata is merged here; the derived ``finalized_*`` fields are
        deliberately excluded because both plans must still be under
        construction. A strategy or component builds into an isolated plan,
        then calls this method exactly once only after accepting its work.
        """
        append_unique_many(self.select_related, other.select_related)
        for prefetch in other.prefetch_related:
            append_prefetch_unique(self.prefetch_related, prefetch)
        append_unique_many(self.hinted_below, other.hinted_below)
        append_unique_many(self.only_fields, other.only_fields)
        self.merge_metadata_from(other)
        for ledger, other_ledger in (
            (self.select_path_resolver_keys, other.select_path_resolver_keys),
            (self.prefetch_path_resolver_keys, other.prefetch_path_resolver_keys),
        ):
            for path, resolver_keys in other_ledger.items():
                record_path_resolver_keys(ledger, path, resolver_keys)
        for path, seal in other.prefetch_path_seals.items():
            _ = self.prefetch_path_seals.setdefault(path, seal)

    def name_window(
        self,
        window: tuple[object, ...],
        page: WindowFetch,
    ) -> tuple[WindowFetch, Sequence[WindowFetch]]:
        """Return the fetch that serves ``page`` of ``window``, and every fetch of that window.

        Django runs no ``Prefetch`` for a row that already has its ``to_attr``, and a
        one-to-one leads back to the very row it was reached from. So an attribute names
        one fetch in the whole root plan: a planned fetch of the window that covers
        ``page`` serves it, and any other page is fetched under the ``to_attr`` it proposes
        or, when that is taken, a numbered one. The fetch runs again on every other path
        to the relation, so one with ``batches`` the page does not select is not shared;
        a row that holds it still serves the page (``PlannedWindow.to_attrs``).
        ``window`` tells the relation by its Django
        field, which a multi-table inheritance child shares with the parent it stands for;
        every generated connection of it serves its model's registered type
        (``types/finalizer.py::_synthesize_relation_connections``).
        """
        fetches = self.window_fetches.setdefault(window, [])
        for fetch in fetches:
            if fetch.covers(page) and fetch.batches() <= page.batches():
                return fetch, fetches
        taken = {fetch.to_attr for planned in self.window_fetches.values() for fetch in planned}
        if page.to_attr in taken:
            page = replace(page, to_attr=f"{page.to_attr}${len(taken)}")
        fetches.append(page)
        return page, fetches

    def merge_metadata_from(self, other: OptimizationPlan) -> None:
        """Merge accepted child-queryset metadata without its query directives.

        The caller reconciles the child plan against its base queryset, hands
        its metadata to the parent, then applies the child's directives to
        its own queryset. Reconciliation may return the original child plan
        or a finalized replacement. This method reads either form and leaves
        the child's queryset directives local.
        """
        append_unique_many(self.fk_id_elisions, other.fk_id_elisions)
        append_unique_many(self.planned_resolver_keys, other.planned_resolver_keys)
        self.planned_windows.update(other.planned_windows)
        if not other.cacheable:
            self.cacheable = False


def resolver_key(
    parent_type: type[object] | None,
    field_name: str,
    runtime_path: tuple[str, ...],
) -> str:
    """Return the branch-sensitive resolver key shared by walker and resolvers."""
    path = ".".join(runtime_path)
    if parent_type is None:
        return f"{field_name}@{path}"
    return f"{introspection.name(parent_type)}.{field_name}@{path}"


def runtime_path_from_info(info: object) -> tuple[str, ...]:
    """Return the runtime path tuple from a GraphQL ``info`` (or ``()`` when absent).

    graphql-core's ``Path.as_list`` walks the ``prev`` chain; dropping its
    integer keys (list-index entries) leaves a stable structural identity for
    cache-key and resolver-key purposes. An ``info`` of ``None`` (or one carrying
    no path) yields the empty tuple so resolver-key construction stays
    branch-free at the call site.
    """
    path = optional_instance(read_attr(info, "path", None), Path)
    if path is None:
        return ()
    return tuple(key for key in path.as_list() if isinstance(key, str))


def row_loads(queryset: QuerySet[models.Model]) -> frozenset[str]:
    """Return what a row of ``queryset`` carries beside its key: columns, JOINs, prefetched rows.

    Of two child querysets of one relation, rows of the one whose loads hold the other's
    serve every read of the other's. A nested window is told apart by its ``to_attr``.
    """
    names, deferred = queryset.query.deferred_loading
    pk = queryset.model._meta.pk.name
    loads = {f"all but {sorted(names)}"} if deferred else {name for name in names if name != pk}
    loads.update(f"join {path}" for path in _flatten_select_related(queryset.query.select_related))
    for entry in queryset_prefetch_lookups(queryset):
        path = f"prefetch {_lookup_path(entry)}"
        loads.add(path)
        if not isinstance(entry, str) and entry.queryset is not None:
            loads.update(f"{path} {load}" for load in row_loads(entry.queryset))
    return frozenset(loads)


def _release_select_related_to_prefetches(
    queryset: QuerySet[_M],
    prefetches: Sequence[PrefetchLookup],
) -> QuerySet[_M]:
    """Drop the queryset's ``select_related`` entries at or below a planned prefetch path.

    Django's ``prefetch_related_objects`` skips every instance whose relation is
    already cached, and a ``select_related`` JOIN caches it. A JOIN left on a path
    the plan prefetches therefore wins over the ``Prefetch``, and that JOIN never
    passed through the queryset the ``Prefetch`` carries - for a target whose
    ``get_queryset`` the walker downgraded to a ``Prefetch``, the row the hook
    excludes - while the relation's resolver trusts the plan and serves it. The
    JOIN on the planned path and every JOIN extending through it are released;
    JOINs elsewhere (including the hops above a multi-hop prefetch path) stay.
    The wildcard ``select_related()`` cannot be narrowed path by path and follows
    every non-null forward key, so it is released whole; the plan's own
    ``select_related`` entries, applied after this, still JOIN what the selection
    reads. The prefetch paths are accessor-spelled and the JOINs query-spelled,
    so each prefetch path is compared in its query spelling
    (``_query_spelled``).
    """
    existing: object = queryset.query.select_related
    if existing is False:
        return queryset
    if existing is True:
        return queryset.select_related(None)
    prefetch_paths = {_query_spelled(queryset.model, _lookup_path(entry)) for entry in prefetches}
    joined = _flatten_select_related(existing)
    kept = [
        path
        for path in sorted(joined)
        if not any(path == pf or path.startswith(f"{pf}__") for pf in prefetch_paths)
    ]
    if len(kept) == len(joined):
        return queryset
    released = queryset.select_related(None)
    return released.select_related(*kept) if kept else released


def _query_spelled(model: type[models.Model], lookup: str) -> str:
    """Return the accessor-spelled prefetch ``lookup`` from ``model`` in query-name spelling.

    A prefetch lookup names each reverse hop by its accessor, a ``select_related``
    path and an ``only()`` entry by its query name
    (``utils/relations.py::RelationSpelling``); a comparison between them is
    made in the query spelling. A lookup whose hops do not all resolve to
    relations (a ``to_attr``, a generic foreign key) is compared as written.
    """
    return respell_relation_path(model, lookup, source="accessor") or lookup


def _flatten_select_related(sr: object) -> set[str]:
    """Flatten Django's ``query.select_related`` into a set of dotted paths.

    Django stores ``select_related`` in three shapes:

    - ``False`` (the default - nothing has been selected): empty set.
    - ``True`` (the wildcard ``select_related()`` form): empty set as
      well. Django's wildcard only follows non-null FKs, so we cannot
      treat it as covering every optimizer entry - nullable FKs in the
      plan still need to be applied. Treating ``True`` as no overlap
      keeps optimizer entries; the consumer's wildcard will be narrowed
      by Django's subsequent ``select_related(*names)`` call, a known
      interaction that consumers combining wildcard ``select_related()``
      with this optimizer should be aware of.
    - ``dict`` (a nested mapping of selected field names): flattens to
      dotted lookup paths via recursive walk, e.g.
      ``{"category": {"parent": {}}}`` -> ``{"category", "category__parent"}``.
    """
    paths: set[str] = set()
    for key, child in sr.items() if is_dict(sr) else ():
        paths.add(str(key))
        paths.update(f"{key}__{path}" for path in _flatten_select_related(child))
    return paths


def append_unique(
    values: Sequence[_T],
    value: _T,
    *,
    key: Callable[[_T], object] | None = None,
) -> None:
    """Append ``value`` to ``values`` if none there equals it, or its ``key`` when given.

    Plan-shape mutator: lives next to ``OptimizationPlan`` so the dedupe
    discipline is a property of the plan list shape rather than a
    walker-local convention. ``values`` is the ``Sequence`` a plan stores:
    a list under construction, a tuple once finalized, where an append of a
    missing value raises ``AttributeError``.
    """
    if isinstance(values, _IndexedList):
        values.append_unique(value)
        return
    if value in values if key is None else key(value) in map(key, values):
        return
    if isinstance(values, MutableSequence):
        values.append(value)
        return
    message = f"{introspection.kind(values)!r} object has no attribute 'append'"
    raise AttributeError(message)


def append_unique_many(values: Sequence[_T], new_values: Iterable[_T]) -> None:
    """Append each value in ``new_values`` if it is not already present."""
    for value in new_values:
        append_unique(values, value)


def append_prefetch_unique(values: Sequence[PrefetchLookup], prefetch: PrefetchLookup) -> None:
    """Append the first prefetch for each Django attachment destination.

    Deduplicate already-built entries by ``_lookup_path``, regardless of queryset
    identity. Entries that traverse the same relation can have distinct
    ``to_attr`` destinations. Generated duplicate selections merge before their
    child querysets are built.
    """
    append_unique(values, prefetch, key=_lookup_path)


def _select_mask(model: type[models.Model], names: Iterable[str]) -> dict[object, object]:
    """Django's select mask for ``.only(*names)`` on ``model`` (``Query.get_select_mask``).

    The mask the compiler selects columns from: the loaded fields keyed by field
    object, each relation holding its own nested mask. Every spelling Django
    accepts for a column (name, attname, ``pk``, a dotted path) lands on the same
    key. An empty nested mask under a relation loads the whole related row. The
    primary key, which Django always loads, is named too, so an empty ``names``
    reads as the pk alone rather than as Django's unrestricted empty mask.
    """
    # Django keys the mask by field object; django-stubs reads it as ``dict[str, Any]``.
    return require(QuerySet(model=model).only("pk", *names).query.get_select_mask(), is_dict)


def _mask_covers(
    select_mask: Mapping[object, object],
    entry_mask: Mapping[object, object],
) -> bool:
    """Whether ``select_mask`` loads every field ``entry_mask`` loads, level by level."""
    return not select_mask or all(
        field_obj in select_mask
        and _mask_covers(require(select_mask[field_obj], is_dict), require(nested, is_dict))
        for field_obj, nested in entry_mask.items()
    )


def _loads(select_mask: dict[object, object], entry: str, model: type[models.Model]) -> bool:
    """Whether ``select_mask`` loads the column the ``.only()`` / ``.defer()`` entry names.

    Django resolves the entry into its own mask (``_select_mask``), so ``shelf``,
    ``shelf_id`` and a dotted ``shelf__code`` read under ``shelf`` all match. An
    entry Django cannot resolve (a ``FilteredRelation`` alias, a path through a
    column) loads nothing.
    """
    try:
        entry_mask = _select_mask(model, [entry])
    except (FieldDoesNotExist, FieldError):
        return False
    return _mask_covers(select_mask, entry_mask)


def _consumer_projection(
    queryset: QuerySet[models.Model, object],
) -> tuple[frozenset[str], bool] | None:
    """Return the consumer's deferred-loading projection as ``(names, defer_mode)``.

    ``None`` when the consumer restricted nothing (the default
    ``(frozenset(), True)`` state). Both modes count: ``defer("category")``
    blocks ``select_related`` traversal exactly like an omitting ``.only(...)``
    does.
    """
    # ``Query.deferred_loading`` is ``(names, defer_flag)``: ``defer_flag`` False
    # means ``.only()`` applied, True the default ``.defer()``-or-nothing mode.
    names, defer_flag = queryset.query.deferred_loading
    return (frozenset(names), defer_flag) if names else None


def _select_path_missing_connectors(
    path: str,
    select_mask: dict[object, object],
    *,
    model: type[models.Model],
) -> tuple[str, ...] | None:
    """Return the ``.only()`` entries ``select_related(path)`` still needs, or ``None``.

    Walks the path one relation at a time through Django's own descent check,
    ``django.db.models.query_utils.select_related_descend``, against the
    projection's select mask (``_select_mask``): the check raises ``FieldError``
    (``Field X cannot be both deferred and traversed using select_related``)
    exactly where the compiler refuses the JOIN. Each refused level contributes
    its connector: the FK column (attname) for a forward relation, which the
    select mask reads as the relation itself and so loads the whole related row -
    what the JOIN's author asked for - or the relation name for a reverse
    one-to-one, which has no column. Below a refused or unrestricted level the
    related row loads whole.

    ``()`` means the path is traversable as-is. ``None`` means it names something
    Django does not descend (an unknown field, a ``FilteredRelation`` alias, a
    column, a parent link); Django's own ``select_related`` validation owns it.
    """
    opts = model._meta
    prefix = ""
    missing: list[str] = []
    for segment in path.split("__"):
        try:
            field_obj = opts.get_field(segment)
        except FieldDoesNotExist:
            return None
        try:
            descends = _select_related_descend(
                field_obj,
                restricted=True,
                requested={field_obj.name: {}},
                select_mask=select_mask,
            )
        except FieldError:
            missing.append(f"{prefix}{getattr(field_obj, 'attname', None) or segment}")
            select_mask = {}
        else:
            if not descends:
                return None
            select_mask = require(select_mask.get(field_obj, {}), is_dict)
        prefix = f"{prefix}{segment}__"
        opts = require(field_obj.related_model, is_model_class)._meta
    return tuple(missing)


def apply_projection(
    queryset: QuerySet[_M, _RowT],
    names: Sequence[str],
    *,
    introduce: bool = True,
) -> QuerySet[_M, _RowT]:
    """Widen the queryset projection to load ``names`` and prefetch source links.

    A full plan and a scalar-only connection window share this writer. Their
    planned reads already include the link columns that the new directives need.

    In only mode, keep each planned entry followed by the consumer's existing
    ``.only()`` entries. Django replaces the previous only list on each call.
    Add the missing connectors for surviving consumer joins and the source link
    columns its prefetches read to attach rows.

    In defer mode, drop each existing deferral that the planned names or the
    source links of the consumer's prefetches load; the rest stay deferred.
    Django still validates the consumer's joins.

    With ``introduce=False``, an unrestricted queryset stays unrestricted and an
    existing consumer projection is widened as usual.
    """
    loading = _consumer_projection(queryset)
    if loading is None and not introduce:
        return queryset
    model = queryset.model
    entries = list(dict.fromkeys(names))
    if loading is not None:
        existing, defer_flag = loading
        if defer_flag:
            read = _select_mask(model, [*entries, *_prefetch_carrier_attnames(queryset)])
            kept = [entry for entry in sorted(existing) if not _loads(read, entry, model)]
            cleared = queryset.defer(None)
            return cleared.defer(*kept) if kept else cleared
        append_unique_many(entries, sorted(existing))
    select_mask = _select_mask(model, entries)
    extras: list[str] = []
    for path in sorted(_flatten_select_related(queryset.query.select_related)):
        missing = _select_path_missing_connectors(path, select_mask, model=model)
        if missing is not None:
            append_unique_many(extras, missing)
    for attname in _prefetch_carrier_attnames(queryset):
        if not _loads(select_mask, attname, model):
            append_unique(extras, attname)
    return queryset.only(*entries, *extras)


def _prefetch_carrier_attnames(queryset: QuerySet[_M, _RowT]) -> list[str]:
    """Source-row link columns of every ``prefetch_related`` lookup the queryset carries.

    Each lookup's first segment names the field Django reaches on the instance
    (``utils/relations.py::instance_accessor``: a forward field by name, a
    reverse relation by its accessor, ``book_set`` for one without
    ``related_name``). Its link columns are the ones Django's attach reads on
    each source row: a relation's ``FieldMeta.source_link_attnames``. Deeper
    segments attach on related rows the consumer's own lookup loads whole. An
    unresolvable segment contributes nothing.
    """
    model = queryset.model
    attnames: list[str] = []
    for entry in queryset_prefetch_lookups(queryset):
        # A ``Prefetch`` walks ``prefetch_through``; a string is its own path.
        lookup = entry if isinstance(entry, str) else entry.prefetch_through
        first = lookup.split("__", 1)[0]
        for field_obj in model._meta.get_fields():
            if instance_accessor(field_obj) == first:
                meta = FieldMeta.from_django_field(field_obj, model)
                append_unique_many(attnames, meta.source_link_attnames)
    return attnames


def _optimizer_can_absorb(
    opt_entry: PrefetchLookup,
    consumer_paths: Sequence[str],
    consumer_by_path: Mapping[str, list[PrefetchLookup]],
) -> bool:
    """Return ``True`` when ``opt_entry`` can losslessly take over the consumer's subtree.

    All three conditions must hold:

    1. The optimizer entry is a ``Prefetch`` carrying a queryset (a
       bare string carries no projection / nested chain that would
       justify replacing the consumer's entries).
    2. Every matching consumer entry is a bare string. A consumer
       ``Prefetch`` with a custom queryset cannot be losslessly
       replaced.
    3. Every matching consumer path is covered by the optimizer's own
       lookup tree. Otherwise the consumer has prefetches the
       optimizer would not replace, and absorbing them would silently
       drop data - for example, optimizer
       ``Prefetch("items", queryset=Item.objects.only("name"))``
       cannot absorb consumer ``"items__entries"``.
    """
    if getattr(opt_entry, "queryset", None) is None:
        return False
    opt_covered = _prefetch_lookup_paths([opt_entry])
    return all(
        path in opt_covered and all(isinstance(entry, str) for entry in consumer_by_path[path])
        for path in consumer_paths
    )


# Package-reserved annotation names for the windowed-prefetch mechanism. The
# ``_dst_*`` namespace (NOT upstream's ``_strawberry_*``) keeps a consumer running
# both django-strawberry-framework and strawberry-graphql-django in one process
# from colliding (spec-033 "Explicitly do not borrow"). ``_dst_row_number`` /
# ``_dst_total_count`` are read by the connection-class fast path.
WINDOW_ROW_NUMBER = "_dst_row_number"
WINDOW_TOTAL_COUNT = "_dst_total_count"
WINDOW_ROW_NUMBER_REVERSED = "_dst_row_number_reversed"
# Keyset-seek siblings (the ``cursor_field`` counted-seek window shape):
# ``_dst_row_number_abs`` is the partition's ABSOLUTE forward row number,
# annotated only to keep the abs-row-1 marker row (the counted keyset window's
# ``_dst_row_number`` is page-relative, so ``rn == 1`` no longer identifies a
# row every non-empty partition has); ``_dst_keyset_seek_count`` is the
# per-partition count of post-seek rows, the counted shape's ``hasNextPage``
# source (``last page rn < seek count``) - the page-relative row number can no
# longer be compared against the PRE-seek ``_dst_total_count``.
WINDOW_ROW_NUMBER_ABS = "_dst_row_number_abs"
WINDOW_KEYSET_SEEK_COUNT = "_dst_keyset_seek_count"


def order_entry_name_and_direction(entry: object) -> tuple[str, bool] | None:
    """Parse one order entry into ``(field name, descending)``, or ``None``.

    The single parser of the ``deterministic_order`` entry vocabulary (the de
    facto contract every order consumer must track): a string entry with ONE
    optional leading ``-`` for descending (Django's ``order_by`` contract -
    ``"--name"`` is not a valid order ref, so only the first dash is
    direction), or an ``OrderBy``-like expression wrapping an ``F`` with a
    ``.name`` (direction from its ``descending`` flag), or a bare ``F``
    expression. Anything else - a raw expression with no resolvable name, a bare
    ``"-"`` - returns ``None`` and the caller decides its fallback posture.

    Shared by every order-column consumer, so they cannot disagree on dash
    stripping.
    """
    if isinstance(entry, str):
        descending = entry.startswith("-")
        name = entry[1:] if descending else entry
        return (name, descending) if name else None
    expression: object = getattr(entry, "expression", None)
    expression_name = (
        getattr(expression, "name", None)
        if expression is not None
        else getattr(entry, "name", None)
    )
    if not isinstance(expression_name, str) or not expression_name:
        return None
    return expression_name, bool(getattr(entry, "descending", False))


def order_entry_has_explicit_nulls(entry: object) -> bool:
    """Whether an order ``entry`` requests explicit ``NULLS FIRST`` / ``LAST``.

    A string order ref (``"title"`` / ``"-title"``) never carries one; only an
    ``OrderBy`` expression can (``nulls_first`` / ``nulls_last`` default to
    ``None`` = the backend's default placement). A non-``None`` value means the
    SQL NULL ordering is explicit. Callers decide the consequence: the nested
    planner's composite-index advisory treats the whole order as UNKNOWN (a
    plain ``Meta.indexes`` term cannot be proven to serve it), and the keyset
    cursor path rejects the entry (value cursors cannot encode the nullable
    domain). One vocabulary predicate so those sites cannot disagree on what
    "explicit" means.
    """
    return (
        getattr(entry, "nulls_first", None) is not None
        or getattr(entry, "nulls_last", None) is not None
    )


def ends_in_unique_column(effective: tuple[object, ...], model: type[models.Model]) -> bool:
    """Return whether the order ends in a primary key or a non-null unique column.

    Owned here (spec-033 Decision 11) so the plan-time window order and the
    resolve-time pipeline order share ONE implementation - spec-033 Decision 4's
    cursor-parity invariant: window row numbers
    must agree with the fallback path's offset cursors. ``connection.py``
    imports this back.

    A connection's positional offset cursors are only stable across separate
    requests when the SQL ``ORDER BY`` is a deterministic TOTAL order. An
    ordering that ends in a primary key or a non-null ``unique=True`` column is
    already total. Other terminal terms need a primary key tiebreaker.

    Handles both string order refs (``"name"``, ``"-name"``, ``"shelf__code"``,
    ``"pk"``) and ``OrderBy`` / ``F`` expressions (the NULLS-positioning paths).
    A relation path, a hook's annotation alias, or any non-``F`` expression (a to-many
    term's subquery) is treated as non-unique (so the pk is appended), and
    so is a relation NAME the compiler orders by the related model's
    ``Meta.ordering`` (``utils/querysets.py::resolve_order_name``), a
    one-to-one primary key's included: that ordering, not the key, decides ties.
    """
    if not effective:
        return False
    parsed = order_entry_name_and_direction(effective[-1])
    if parsed is None:
        return False
    ref = parsed[0]
    meta = model._meta
    if ref in ("pk", meta.pk.attname):
        return True
    if "__" in ref:
        # A relation traversal (e.g. ``shelf__code``) is not the model's own
        # unique column; the related column's uniqueness does not make the
        # parent ordering a total order.
        return False
    try:
        resolved = resolve_order_name(sql.Query(model), ref, meta)
    except FieldError:
        # Annotation alias (e.g. a hook's aggregate), a transform or a generic
        # foreign key - not a model column we can call unique.
        return False
    if isinstance(effective[-1], str) and resolved.substitute is not None:
        # The compiler orders a relation NAME - a one-to-one primary key's too - by the
        # related model's ``Meta.ordering`` (``utils/querysets.py::expand_relation_order``),
        # not by this unique key; an expression over it reads the key column.
        return False
    # Uniqueness is the model field's own: a many-to-many's join field is the through
    # table's key, unique per through row at most, never per row of this query.
    field_obj = meta.get_field(ref)
    # A NULLABLE unique column is not a total order: SQL UNIQUE permits multiple
    # NULLs, so terminal ties among NULL rows are nondeterministic and the pk must
    # be appended as a tiebreaker.
    return bool(
        (getattr(field_obj, "unique", False) and not getattr(field_obj, "null", False))
        or getattr(field_obj, "primary_key", False),
    )


def effective_connection_order(
    cursor_field: tuple[str, ...] | None,
    query: Query,
    model: type[models.Model],
) -> tuple[str | Combinable, ...]:
    """Return the effective ORDER BY a connection paginates under by default.

    The precedence ladder shared by the plan-time window
    (``nested_planner.py::plan_connection_relation``) and the resolve-time
    pipeline (``connection.py::_finalize_queryset``), so a planned window's row
    order can never drift from the per-parent pipeline's (the cursor-parity
    invariant, spec-033 Decision 4; spec-033 Decision 11 homes this order rule
    beside ``deterministic_order``, whose one caller this is):

    Explicit queryset order takes precedence, including ordering supplied by a
    consumer hook or manager. Without explicit terms, a declared
    ``Meta.cursor_field`` is the order for a keyset target. Otherwise Django's
    effective default supplies the terms (``utils/querysets.py::selected_order``).
    ``deterministic_order`` adds a primary key tiebreaker unless the order already
    ends in a primary key or a suitable non-null unique column. The declared
    cursor order is validated to be total at type finalization.

    The terms are as written. The pipeline hands them to ``QuerySet.order_by``,
    whose compiler orders a relation name by the related model's
    ``Meta.ordering``; the window, whose ``RowNumber`` would read that name as
    the key column, expands it the same way first
    (``utils/querysets.py::expand_relation_order``).

    Every read here ignores ``query.standard_ordering`` and
    ``query.extra_order_by``: callers run ``normalize_order_direction`` on
    the queryset first, so a hook / manager ``extra(order_by=...)`` ordering
    reaches this read as the ``order_by`` terms it compiles as, and a
    ``.reverse()`` as explicit terms under the forward flag (already total,
    returned unchanged), rather than as a collection or a flag the terms do not
    show.
    """
    if cursor_field is not None and not query.order_by:
        return tuple(cursor_field)
    return deterministic_order(selected_order(query, model)[1], model)


def _extra_order_term(
    term: str | Combinable,
    query: Query,
    model: type[models.Model],
    using: str,
) -> str | Combinable:
    """Return the ``order_by`` term that compiles as ``extra(order_by=...)`` term ``term`` does.

    ``django/db/models/sql/compiler.py::SQLCompiler._order_by_pairs`` runs an
    ``extra`` ordering through the same per-term loop as an explicit one, so an
    expression, ``"?"``, a
    selected alias (an annotation or an ``extra(select=)`` key) and a field path
    compile identically from either collection and move verbatim.
    The one arm only an ``extra`` term reaches is a dotted ``table.column``
    string the loop has not already resolved as an alias. When that names a
    concrete column of ``model`` (its own table or an MTI parent's, spelled
    exactly as ``db_table`` and ``Field.column``) it becomes the field's
    ``attname``, the raw column (a foreign key's never expands into the related
    model's ``Meta.ordering`` as its ``name`` would), so the order ladder reads it
    as the column it is. Any other dotted term (another table, a quoted or
    case-variant table name, text after the dot that is no column) becomes what
    the compiler itself emits for it (``_compiled_extra_order_term``). ``-`` is
    kept either way.
    """
    if not isinstance(term, str):
        return term
    name = term.removeprefix("-")
    if (
        "." not in name
        or name in query.extra_select
        or name in query.annotations
        or name.split(LOOKUP_SEP, maxsplit=1)[0] in query.annotations
    ):
        return term
    table, column = name.split(".", maxsplit=1)
    descending = term.startswith("-")
    for own in model._meta.concrete_fields:
        if own.model._meta.db_table == table and own.column == column:
            return f"-{own.attname}" if descending else own.attname
    return _compiled_extra_order_term(term, query, using)


def _compiled_extra_order_term(term: str, query: Query, using: str) -> Combinable:
    """Return the ``OrderBy`` the running compiler emits for the dotted ``extra`` term ``term``.

    ``SQLCompiler.get_order_by`` compiles ``term`` alone, under the forward flag,
    on a clone of ``query``: the dotted arm of ``SQLCompiler._order_by_pairs``
    passes it through as ``RawSQL`` with the table quoted by the running
    release's own method (``quote_name_unless_alias`` below Django 6.1,
    ``quote_name`` from it), and only while the term sits in
    ``query.extra_order_by``. Moved into ``order_by`` as written, the term would
    be read as a field path instead; moved as this expression, it renders the
    text the compiler rendered for it. The raw SQL is fixed text, so it
    reads the same on whichever clone of the query compiles it.
    """
    probe = query.clone()
    probe.standard_ordering = True
    probe.extra_order_by = (term,)
    ((compiled, _sql),) = _query_compiler(probe, using).get_order_by()
    return compiled


def _materialize_extra_order(queryset: QuerySet[_M], model: type[models.Model]) -> QuerySet[_M]:
    """Return ``queryset`` with an ``extra(order_by=...)`` ordering rewritten as ``order_by`` terms.

    The compiler selects a non-empty ``query.extra_order_by`` over every other
    ordering, and ``QuerySet.order_by`` empties it, so the connection ladder's
    first ``order_by(...)`` write (the pk tiebreaker, the window order, the
    keyset seek order) would replace the order the queryset was handed instead
    of extending it. Each term is moved as the ``order_by`` term that compiles
    identically (``_extra_order_term``); the flags ``order_by`` keeps
    (``standard_ordering``, ``default_ordering``) are unchanged, so a
    ``.reverse()`` still flips the moved terms. A queryset without an ``extra``
    ordering is returned as is.
    """
    query = queryset.query
    if not query.extra_order_by:
        return queryset
    using = queryset.db
    return queryset.order_by(
        *(_extra_order_term(term, query, model, using) for term in query.extra_order_by),
    )


def normalize_order_direction(
    queryset: QuerySet[_M],
    cursor_field: tuple[str, ...] | None,
    model: type[models.Model],
) -> QuerySet[_M]:
    """Return ``queryset`` with an ``extra`` ordering and a ``.reverse()`` as explicit forward terms.

    ``QuerySet.reverse()`` toggles ``query.standard_ordering`` on a clone. With the
    flag false, Django's compiler flips every term it compiles (``query.order_by``, else
    ``Meta.ordering`` while default ordering stands), and every later
    ``order_by(...)`` on that queryset inherits the flip. The connection order
    ladder reads terms (``selected_order`` -> ``effective_connection_order`` ->
    ``effective_cursor_state`` / the window ``RowNumber`` order) and writes terms
    back (``_finalize_queryset``'s pk tiebreaker, ``apply_window_pagination``'s
    ``order_by``, the ``last:`` ``.reverse()``), so a reversed queryset would
    compile one direction while its seek, its cursors and its row numbers ran
    the other. Every entry point of that ladder runs this first.

    The materialized order is the reverse of the FORWARD total order: the order
    ``effective_connection_order`` selects for ``cursor_field`` reading the terms
    as if the flag were set (explicit queryset order, else the declared
    ``Meta.cursor_field``, else Django's effective model default). The helper
    makes that order total, flips it as a whole, and resets the flag to forward.
    That is the order Django compiles once the tiebreaker joins the reversed queryset
    (``order_by("title").reverse()`` serves ``title DESC, id DESC``), so the
    page-1 ``ORDER BY`` is unchanged and every read and write after this is
    truthful for it. The result is already total, so
    ``effective_connection_order`` returns it unchanged.

    An ``extra(order_by=...)`` ordering is handled before the flag: Django
    compiles it in place of every other ordering and ``QuerySet.order_by``
    empties it, so each of those writes would replace it rather than extend it.
    It is rewritten as the ``order_by`` terms that compile the same SQL
    (``_materialize_extra_order``), and a ``.reverse()`` over it then reverses
    those terms like any explicit order. A queryset ordered forward without an
    ``extra`` ordering is returned as is.
    """
    queryset = _materialize_extra_order(queryset, model)
    query = queryset.query
    if query.standard_ordering:
        return queryset
    # ``QuerySet.order_by`` admits a field-name string or an expression, which
    # django-stubs spells ``str | Combinable``; the reversal takes it as ``OrderEntry``.
    forward = cast("Sequence[OrderEntry]", effective_connection_order(cursor_field, query, model))
    normalized = queryset.order_by(*_reverse_order_by(forward))
    normalized.query.standard_ordering = True
    return normalized


def deterministic_order(
    effective: tuple[_O, ...],
    model: type[models.Model],
) -> tuple[_O | str, ...]:
    """Return the deterministic TOTAL ordering tuple for a connection queryset.

    Append the primary key as a terminal tiebreaker when the effective order
    lacks a terminal primary key or non-null unique column
    (``ends_in_unique_column``). One
    source for both the plan-time window ``order_by``
    (``nested_planner.py::plan_connection_relation``) and the resolve-time pipeline
    (``connection.py::_finalize_queryset``) so window row numbers can never drift
    from fallback-path cursors (spec-033 Decision 4, the cursor-parity
    invariant).
    """
    if ends_in_unique_column(effective, model):
        return effective
    return (*effective, model._meta.pk.attname)


def has_random_term(order_by: Sequence[str | Combinable] | None, queryset: QuerySet[_M]) -> bool:
    """Return whether an order draws any of its terms at random.

    Django spells a random order two ways: the ``"?"`` name, which
    ``django/db/models/sql/compiler.py::SQLCompiler._order_by_pairs`` compiles
    into ``Random()``, and the ``Random()`` expression itself. Either is a new
    permutation every time the database evaluates it. An order made only of the
    model's own columns (``utils/querysets.py::orders_by_own_columns``) draws none
    and is not compiled. The terms of any other order are compiled the way the
    statement compiles them: ``SQLCompiler.get_order_by`` runs on a
    clone of ``queryset``'s query ordered by ``order_by`` alone (``None`` keeps the
    clone's own ordering, in whichever slot Django compiles it from: an
    ``extra(order_by=...)`` name such as ``"table.column"`` resolves only there)
    and resolves each term (``"?"`` into ``Random()``, a name or an ``F`` into the annotation it
    names, a transform onto it, a relation name into the related
    ``Meta.ordering``, a ``When`` condition into its lookups, whose string
    values stay the literals they are), and the order is random when any
    resolved tree holds a ``Random``. So ``Random()`` under a composition,
    behind an alias, through a relation or in a ``When`` condition reading one
    is found as surely as ``"?"`` is.

    An order the compiler refuses (a related ``"?"`` or an ordering loop, a
    ``FieldError``; a related ``Meta.ordering`` item with no direction method,
    the ``AttributeError`` its missing ``asc()`` raises) is not certified
    random: every statement compiling it raises that same error, the window's
    as the per-parent pipeline's. Neither is an order holding a term that can
    match nothing (a subquery over ``.none()``): its ``EmptyResultSet`` makes
    Django answer the whole statement as no rows, without a query.

    The nested window evaluates its order more than once per statement: the
    ``RowNumber`` window, the reversed window a ``last:`` page adds, and the
    outer ``ORDER BY`` the rows come back in (``apply_window_pagination``). Each
    evaluation of a random term is its own draw, so page membership, display
    order and the row-number cursors would come from different permutations,
    and a bare ``"?"`` cannot be a ``Window`` order term at all (Django resolves
    it as a column named ``?``). The per-parent pipeline evaluates the order
    once per page query, so ``optimizer/nested_planner.py::plan_connection_relation``
    leaves a relation whose order answers ``True`` here to it.

    Only the forms Django itself names are recognized: an opaque term (raw SQL,
    a project ``Func``) is not certified either way, and a connection order must
    evaluate to the same value every time one statement compiles it.
    """
    if orders_by_own_columns(queryset, order_by):
        return False
    probe = queryset.query.clone()
    if order_by is not None:
        probe.clear_ordering(force=True)
        probe.order_by = tuple(order_by)
    try:
        compiled = _query_compiler(probe, queryset.db).get_order_by()
    except (FieldError, AttributeError, EmptyResultSet):
        return False
    return any(_draws_at_random(resolved) for resolved, _sql in compiled)


def _draws_at_random(node: object) -> bool:
    """Return whether the resolved order tree ``node`` holds a ``Random`` (``has_random_term``)."""
    if isinstance(node, Random):
        return True
    # A slot an expression leaves empty (a ``Window`` with no partition) holds ``None``.
    sources = node.get_source_expressions() if isinstance(node, BaseExpression | WhereNode) else ()
    return any(_draws_at_random(source) for source in list_of(sources))


def _resolve_order_path_field(model: type[models.Model], path: str) -> ModelField | None:
    """Resolve a (possibly ``__``-traversing) order path to its terminal field.

    Django's own order-name walk resolves it (``utils/querysets.py::resolve_order_name``).
    Returns the terminal field only when it is reached through forward, single-valued,
    non-null hops, else ``None``: a non-null terminal behind an optional join still
    yields NULL cursor values, and a reverse or many-to-many hop duplicates source
    rows. Whether the terminal anchors a cursor is ``keyset.py::admitted_cursor_column``'s.
    """
    try:
        resolved = resolve_order_name(sql.Query(model), path, model._meta)
    except FieldError:
        return None
    if resolved.lookups or any(
        step.m2m or not step.direct or step.join_field.null for step in resolved.path
    ):
        return None
    return resolved.final_field


def effective_cursor_state(
    state: CursorState,
    effective: Sequence[object],
) -> tuple[CursorState, dict[str, F]]:
    """Resolve the cursor vocabulary a keyset page mints and seeks under.

    The ONE derivation behind every keyset page - the root slicer
    (``connection.py::_keyset_order_state``), the per-parent pipeline it also
    serves, and the plan-time nested window
    (``nested_planner.py::plan_connection_relation``): the same effective order
    that the page's ``ORDER BY`` (and a window's row numbering) runs under
    also names the cursor columns, the seek direction and the fingerprint
    embedded in every cursor, so cursors over the same rows are byte-identical
    across those paths by construction and a cursor replayed on a page that
    orders differently is rejected at decode (not sought wrongly).

    The default-ordered page (``effective`` empty or equal to the declared
    ``Meta.cursor_field``) is ``state`` itself. Any other effective order - a
    root ``orderBy:``, a target ``get_queryset`` or manager ``order_by``
    (``effective_connection_order``) - derives per-entry columns: each entry
    must map to a column ``keyset.py::admitted_cursor_column`` admits (local or
    ``__``-related; a related value is read through the returned annotation so
    end cursors can be minted without per-row traversal), and the fingerprint
    pins THIS order. The pk tiebreaker ``deterministic_order`` appends is the
    key's attname, which that rule admits for a relation primary key too. Entries
    a value cursor cannot anchor (aggregate aliases, expressions other than a
    plain ``F``, explicit NULLS positioning, other relation or nullable columns,
    JSON columns) raise a ``GraphQLError`` naming the keyset boundary rather than
    paginating wrongly. A related value an ``OrderSet`` reads through a relation
    whose type hides rows (``optimizer/predicates.py::visible_value``) is ``NULL``
    for a hidden related row, so it is refused as nullable.

    Returns ``(state, annotations)``: the resolved vocabulary and the
    ``alias -> F(path)`` annotations the caller applies to the page queryset
    for the related-path entries (empty for a local-only order).
    """
    effective = tuple(effective)
    if not effective or effective == state.cursor_field:
        return state, {}
    model = state.definition.model
    refs: list[str] = []
    columns: list[CursorColumn] = []
    annotations: dict[str, F] = {}
    for index, entry in enumerate(effective):
        scoped_path = visible_value_path(entry)
        if scoped_path is not None:
            raise keyset_contract_error(
                f"require non-nullable ordering columns; '{scoped_path}' is nullable: it "
                "is read through a relation whose type hides rows, and a hidden related "
                "row orders as missing. Order by a non-nullable column or paginate under "
                "the default order.",
            )
        # A value cursor anchors the string and plain-``OrderBy``/``F`` shapes
        # ``order_entry_name_and_direction`` parses, never explicit
        # ``nulls_first`` / ``nulls_last`` positioning (the nullable domain the
        # keyset column contract excludes).
        parsed = (
            None
            if order_entry_has_explicit_nulls(entry)
            else order_entry_name_and_direction(entry)
        )
        field = (
            "not-a-column"
            if parsed is None
            else admitted_cursor_column(_resolve_order_path_field(model, parsed[0]), parsed[0])
        )
        if parsed is None or field == "not-a-column":
            raise keyset_contract_error(
                "require every ordering entry to be a database column; the "
                "requested order cannot anchor stable cursors. Remove the "
                "unsupported orderBy entry or paginate under the default order.",
            )
        name, descending = parsed
        ref = f"-{name}" if descending else name
        if field == "nullable":
            raise keyset_contract_error(
                f"require non-nullable ordering columns; '{name}' is nullable. "
                "Order by a non-nullable column or paginate under the default "
                "order.",
            )
        if field == "unportable":
            raise keyset_contract_error(
                f"require portable ordering semantics; '{name}' is a JSONField, "
                "whose ordering differs between database backends. Order by a "
                "scalar column or paginate under the default order.",
            )
        if "__" in name:
            value_source = f"_dst_cursor_value_{index}"
            annotations[value_source] = F(name)
        else:
            value_source = field.attname
        refs.append(ref)
        columns.append(
            CursorColumn(
                name=name,
                descending=descending,
                field=field,
                value_source=value_source,
            ),
        )
    resolved = CursorState(
        definition=state.definition,
        cursor_field=tuple(refs),
        columns=tuple(columns),
    )
    return resolved, annotations


def local_cursor_attnames(state: CursorState) -> tuple[str, ...]:
    """Return the attnames of ``state``'s LOCAL cursor columns (the ones a mint reads off the row).

    A related-path column reads its annotation instead, so it is excluded; the
    callers extend the page queryset's ``.only()`` projection with the result.
    Locality is read off ``CursorColumn.value_source`` rather than declared beside
    it: both constructors (``keyset.py::cursor_columns_for`` and
    ``effective_cursor_state``) write the attname for a local column and an
    annotation alias for any other, so a new read path moves only its constructor.
    A column whose value is read under its attname from anything but the row
    would make locality a fact of its own.
    """
    return tuple(
        column.field.attname
        for column in state.columns
        if column.value_source == column.field.attname
    )


def apply_window_pagination(
    queryset: QuerySet[_M],
    *,
    partition_by: str,
    order_by: Sequence[OrderEntry],
    offset: int = 0,
    limit: int | None = None,
    reverse: bool = False,
    with_total_count: bool = True,
    next_page_probe: bool = False,
    keyset_seek: KeysetSeek | None = None,
) -> QuerySet[_M]:
    """Apply queryset ordering, window annotations, and filters for the shared page range.

    The same window-slice contract as Django's sliced-prefetch path
    (``django/db/models/fields/related_descriptors.py::_filter_prefetch_queryset``,
    django/django#15957), namespaced ``_dst_*`` (spec-033 Decision 4). Diverges from
    Django's by taking ``partition_by`` and ``order_by`` EXPLICITLY (rather than
    a ``field_name`` plus a compiler-derived order), so the caller can supply
    the normalized deterministic order it shares with the per-parent resolver.

    Annotates ``_dst_row_number`` (``RowNumber()`` partitioned by ``partition_by``,
    ordered by ``order_by``) and - when ``with_total_count`` - ``_dst_total_count``
    (``Count(1)`` partitioned the same way), then filters to the requested
    row-number range. The annotations compose with ``.only()`` (they are
    annotations, not deferred columns).

    ``with_total_count`` selects the conditional-count annotation (spec-033 Decision 4).
    The planner derives it and ``next_page_probe`` from
    ``utils/connections.py::FetchMode``, using the selection's count and page-info
    observers and the window shape. This renderer applies those flags.
    A count-free probe fetches one extra row as a sentinel. An edges-only
    offset page can omit both a count and a probe. The resolver serves a
    count of zero for an empty counted window. With retained rows, it can
    fall back per parent if the rows cannot supply a required count-derived
    answer (``connection.py::_resolve_from_window``).

    ``order_by`` is the order as the compiler runs it
    (``utils/querysets.py::expand_relation_order``): ``RowNumber`` resolves each
    string as an ``F``, a relation name as its key column, while the outer
    ``ORDER BY`` compiles that name into the related model's ``Meta.ordering``,
    so an unexpanded name would number the rows in one order and return them
    in another.

    The same ``order_by`` tuple is also applied to the queryset itself via
    ``.order_by(*order_by)``: the SQL window only determines the ROW-NUMBER
    VALUES, not the order Django hands the prefetched instances to ``to_attr``,
    and the connection fast path
    (``connection.py::_resolve_from_window``) consumes ``rows`` as
    already forward-ordered (``rows[0]`` / ``rows[-1]`` / edge iteration drive the
    cursors and ``pageInfo``). Sourcing the window order and the return order from
    one tuple by construction keeps the fast path from diverging from the
    fallback pipeline when the DB's natural return order is not the connection
    order (spec-033 Decision 4, the cursor-parity invariant). The forward order
    is applied in BOTH branches: the ``reverse`` (last-only) window keeps
    ``_dst_row_number`` forward, so its rows are forward-ordered too.

    ``offset`` / ``limit`` come from Strawberry's ``SliceMetadata.from_arguments``
    (offset = ``start``, limit = ``expected``). For ``reverse`` (last-only backward
    pagination) ``_dst_row_number_reversed`` counts the rows from this one to the partition
    end, in the forward order, and filters ``__lte=limit``: a second numbering over the
    reversed order would number the tied copies of a repeated row unlike the first.
    ``limit is None`` (or ``sys.maxsize``) means "no upper bound" - the offset filter
    still applies.

    The shared ``window_range_plan`` supplies the bounds, marker rules, and
    count-free probe overfetch. The ORM filters use its ``fetch_upper_bound``
    for the page bound and any probe sentinel. ``build_lateral_sql`` renders
    the same range in SQL. The resolver drops the sentinel and derives
    ``hasNextPage`` from its presence (``connection.py::_resolve_from_window``).

    ``keyset_seek`` (a ``keyset.KeysetSeek``, forward-only) switches the
    window to the ``cursor_field`` VALUE-SEEK contract in one of two shapes,
    chosen by ``with_total_count``:

    - **Count-free seek** (``with_total_count=False``): the seek predicate
      lands in the base ``WHERE`` and can use an available index. Numbering starts at 1 after the seek and
      the probe can still fetch a sentinel beyond the page. A positive-limit
      seek can have an empty tail even when its partition contains earlier rows.
    - **Counted seek** (``with_total_count=True``): the seek must NOT
      narrow the base query or ``_dst_total_count`` would silently become
      "rows after the cursor". Instead ``_dst_row_number`` becomes a
      FILTERED RUNNING COUNT (``COUNT(*) FILTER (WHERE seek) OVER
      (PARTITION ... ORDER ... ROWS ...)``): the post-seek rows are an
      order-SUFFIX of every partition, so they number 1..k and every pre-seek
      row carries 0 - the shared range filter (``rn > 0`` via the plan's
      keyset floor, ``rn <= upper``) is then a pure window-annotation
      filter, which Django wraps qualify-style, keeping the seek OUT of
      the inner ``WHERE`` (the pre-seek-count invariant, verified against
      the compiled SQL). ``_dst_keyset_seek_count`` (the post-seek
      partition count) rides along as the page-relative ``hasNextPage``
      source, and the ambiguous-empty marker becomes the partition's
      ABSOLUTE first row (``_dst_row_number_abs == 1``) since page-relative
      ``rn == 1`` only exists when the page itself is non-empty.

    Reversed keyset windows are never planned (the nested planner's fallback
    discipline routes ``last`` / ``before:`` keyset shapes per-parent), so
    ``keyset_seek`` + ``reverse`` raises the loud ``OptimizerError``.

    Window FILTERS, never slices (load-bearing invariant): every strategy hands
    this function - and the lateral dialect - a queryset the window narrows via
    ``.filter()`` on the ``_dst_*`` row-number annotations, NOT a Python-sliced
    (``qs[a:b]``) queryset. A pre-sliced child would re-enter Django's own
    ``_filter_prefetch_queryset`` sliced-window branch at attach time and
    inherit its duplicate-through-join hazard (rows fanned out by a
    many-to-many / GenericRelation join counted against the slice bounds). The
    package never slices a windowed child, so that branch is unreachable by
    construction; keep it that way - a "slice the child" refactor is a silent
    correctness regression, not an optimization. The GenericRelation morph
    predicate Django's ``GenericRelatedObjectManager.get_prefetch_querysets``
    adds at fetch time is likewise a ``.filter()`` (a base-column WHERE on
    ``content_type_id`` / ``object_id``), so Django's qualify wrapping keeps it
    INSIDE this window's subquery - it composes without tripping this rule.
    """
    if keyset_seek is not None and reverse:
        raise OptimizerError(
            "A keyset seek window cannot be reversed: backward keyset pagination "
            "resolves through the per-parent/root keyset slicer, never a "
            "reversed window plan.",
        )
    keyset_counted = keyset_seek is not None and with_total_count
    range_plan = window_range_plan(
        offset=offset,
        limit=limit,
        reverse=reverse,
        next_page_probe=next_page_probe,
        keyset_counted=keyset_counted,
    )
    assert_window_fetch_mode(range_plan, with_total_count=with_total_count)
    queryset = queryset.order_by(*order_by)
    if keyset_seek is not None and keyset_counted:
        return _apply_keyset_counted_window(
            queryset,
            partition_by=partition_by,
            order_by=order_by,
            seek_q=keyset_seek.q(),
            range_plan=range_plan,
        )
    if keyset_seek is not None:
        # Count-free seek: the predicate narrows the base WHERE before numbering,
        # leaving it available for an index access path.
        queryset = queryset.filter(keyset_seek.q())
    annotations = {WINDOW_ROW_NUMBER: _row_number_window(partition_by, order_by)}
    bounded = WINDOW_ROW_NUMBER_REVERSED if range_plan.reverse else WINDOW_ROW_NUMBER
    if range_plan.reverse:
        annotations[bounded] = Window(
            Count(Value(1)),
            partition_by=partition_by,
            order_by=order_by,
            frame=RowRange(start=0),
        )
    if with_total_count:
        annotations[WINDOW_TOTAL_COUNT] = Window(Count(Value(1)), partition_by=partition_by)
    queryset = queryset.annotate(**annotations)
    range_q = Q()
    if range_plan.lower_bound is not None:
        range_q &= Q(**{f"{WINDOW_ROW_NUMBER}__gt": range_plan.lower_bound})
    if range_plan.upper_bound is not None:
        range_q &= Q(**{f"{bounded}__lte": range_plan.fetch_upper_bound})
    if range_q:
        if range_plan.add_marker_rows:
            # Marker rows (spec-033 Decision 5): a forward offset window keeps
            # partition row 1 at a positive offset or zero limit. In that offset
            # domain, an empty result means the partition has no children. The
            # marker alone proves the partition exists and carries the count
            # when annotated. A bounded offset probe can also fetch a separate
            # sentinel. Counted keyset uses its own absolute first-row marker.
            range_q |= Q(**{WINDOW_ROW_NUMBER: 1})
        queryset = queryset.filter(range_q)
    return queryset


def _row_number_window(partition_by: str, order_by: Sequence[OrderEntry]) -> Window:
    """``ROW_NUMBER() OVER (PARTITION BY partition_by ORDER BY order_by)``."""
    return Window(RowNumber(), partition_by=partition_by, order_by=order_by)


def _apply_keyset_counted_window(
    queryset: QuerySet[_M],
    *,
    partition_by: str,
    order_by: Sequence[OrderEntry],
    seek_q: Q,
    range_plan: WindowRangePlan,
) -> QuerySet[_M]:
    """Render the COUNTED keyset-seek window (see ``apply_window_pagination``).

    All three (four with markers) annotations partition identically; only the
    running-count row number carries the window order. The range filter
    references window annotations EXCLUSIVELY, so Django's qualify wrapping
    moves it (and only it) outside the subquery while every base-column
    filter - including the parent-``IN`` Django's prefetch machinery adds
    later - stays inside, which is precisely what keeps
    ``_dst_total_count`` the PRE-seek partition count.
    """
    annotations = {
        WINDOW_ROW_NUMBER: Window(
            Count("pk", filter=seek_q),
            partition_by=partition_by,
            order_by=order_by,
            # The default frame ends at the last tie, giving a repeated row's copies one number.
            frame=RowRange(end=0),
        ),
        WINDOW_TOTAL_COUNT: Window(Count(Value(1)), partition_by=partition_by),
        WINDOW_KEYSET_SEEK_COUNT: Window(Count("pk", filter=seek_q), partition_by=partition_by),
    }
    if range_plan.add_marker_rows:
        annotations[WINDOW_ROW_NUMBER_ABS] = _row_number_window(partition_by, order_by)
    queryset = queryset.annotate(**annotations)
    # ``lower_bound`` is the keyset floor 0 (drop the rn-0 pre-seek rows);
    # the upper bound is the page bound (no probe composes with a count).
    range_q = Q(**{f"{WINDOW_ROW_NUMBER}__gt": range_plan.lower_bound})
    if range_plan.upper_bound is not None:
        range_q &= Q(**{f"{WINDOW_ROW_NUMBER}__lte": range_plan.fetch_upper_bound})
    if range_plan.add_marker_rows:
        # The keyset marker: the partition's ABSOLUTE first row, kept so an
        # empty page (all children before the cursor) and a childless parent
        # stay distinguishable and the pre-seek count reaches the resolver.
        range_q |= Q(**{WINDOW_ROW_NUMBER_ABS: 1})
    return queryset.filter(range_q)


def _reverse_order_by(order_by: Sequence[OrderEntry]) -> list[OrderEntry]:
    """Return ``order_by`` with each entry's direction (and NULLS) flipped.

    ``normalize_order_direction`` materializes a hook's ``.reverse()`` through it.
    Mirrors Django's ``queryset.reverse()`` for every entry shape
    ``deterministic_order`` produces (``"?"`` carries no direction and passes
    through), without re-running the queryset compiler:
    the direction flips, and any explicit ``nulls_first`` / ``nulls_last``
    positioning swaps too (Django inverts NULLS placement on reversal), so a
    consumer ordering with explicit NULLS positioning reverses the same way the
    resolve-time ``.reverse()`` pipeline does.

    Three entry shapes, all of which Django's ``order_by`` accepts and
    ``deterministic_order`` can therefore carry into a window:

    - a STRING ref (``"title"`` / ``"-title"``): the leading ``-`` toggles;
    - an ``OrderBy``: a copy reversed by Django's own ``OrderBy.reverse_ordering``
      (the method its compiler applies for ``standard_ordering=False``), so the
      flag inverts and an explicit NULLS positioning swaps with it;
    - a BARE EXPRESSION (``Lower("title")``, ``Coalesce(...)``, a plain ``F``):
      Django sorts a bare expression ascending. ``expression.desc()``
      reverses it.
    """
    reversed_order: list[OrderEntry] = []
    for entry in order_by:
        if entry == "?":
            # Random order has no direction: the compiler matches the bare ``"?"``
            # before reading a direction, and ``order_by("-?")`` is a FieldError.
            reversed_order.append(entry)
        elif isinstance(entry, str):
            reversed_order.append(entry[1:] if entry.startswith("-") else f"-{entry}")
        elif isinstance(entry, OrderBy):
            # Django's own reversal, the one its compiler applies to an ``OrderBy`` for
            # ``standard_ordering=False``: the flag flips and an explicit NULLS placement swaps.
            clone = entry.copy()
            _ = clone.reverse_ordering()
            reversed_order.append(clone)
        else:
            reversed_order.append(entry.desc())
    return reversed_order


def diff_plan_for_queryset(
    plan: OptimizationPlan,
    queryset: QuerySet[_M],
    *,
    info: GraphQLResolveInfo[object] | None = None,
) -> tuple[OptimizationPlan, QuerySet[_M]]:
    """Reconcile ``plan`` against optimizations already on ``queryset``.

    Return ``(delta_plan, queryset_to_apply_against)``. Reconciliation
    returns the input plan and queryset when neither needs adjustment.
    An adjusted plan is a finalized replacement. The input plan stays
    read-only. The queryset is rewritten only when a consumer prefetch lookup moves into
    the plan's prefetch list: a plain ``prefetch_related("path")`` string the
    optimizer replaces with a more specific ``Prefetch(path, queryset=...)``,
    or a consumer ``Prefetch`` sealed through its target type's hook.

    One rule runs through every arm: a consumer ``Prefetch`` carrying a
    queryset is the source of truth for the rows of its path, as it is
    without the optimizer. Ownership is by relation, whatever the spelling:
    a consumer prefetch path names a reverse hop by its accessor while a JOIN
    names it by its query name (``utils/relations.py::RelationSpelling``), and
    every comparison across the two is made in one spelling, so
    ``Prefetch("card", ...)`` owns the JOIN ``cards`` of a relation declared
    ``related_name="card", related_query_name="cards"``.

    ``select_related`` - compared as dotted lookup paths against the
    consumer's existing ``query.select_related`` dict. Exact matches
    are dropped from the plan; the wildcard form (``True``) is treated
    as no overlap so explicit nullable-FK entries still apply. A path a
    consumer ``Prefetch(queryset=...)`` owns (``_consumer_owned_paths``: the
    consumer's own JOIN on a path keeps it, as without the optimizer) gives up
    the planned JOIN there, with the ``only_fields`` under it, and an FK-id
    elision there: Django skips a prefetch whose relation is already cached,
    and an elision serves the source row's key without the consumer's rows, so
    either would serve rows the consumer's queryset filters out and lose what
    it annotates. Their resolver keys (``select_path_resolver_keys``) leave the
    plan. Every planned JOIN extending through the path becomes a plain prefetch
    lookup over the consumer's rows and stays planned; a planned prefetch under
    the path and an FK-id elision below it stay as they are. None of them
    widens the consumer's queryset: a column its ``.only()`` defers loads per
    row, as it does without the optimizer.

    ``only_fields`` - otherwise never diffed. A consumer ``.only(...)`` / ``.defer(...)``
    is reconciled where the projection is written
    (``apply_projection``): the applied
    queryset loads the union of the consumer's columns and the
    selection's, so neither side's columns lazy-load per row.

    ``prefetch_related`` - compared by ``prefetch_to`` with ancestry
    awareness. For each optimizer entry we gather the consumer entries
    on the same subtree (exact path or any descendant of it) and
    decide as a group:

    - **No consumer entries on the subtree** - the optimizer entry
      passes through unchanged.
    - **Optimizer can losslessly absorb the consumer subtree** - when
      the optimizer entry is a ``Prefetch`` carrying a queryset, every
      matching consumer entry is a bare string, *and* every matching
      consumer path is covered by the optimizer's own lookup tree
      (``_prefetch_lookup_paths``), the consumer strings are stripped
      from the queryset and the optimizer's nested ``Prefetch`` takes
      over. This is what makes
      ``prefetch_related("items", "items__entries")`` cooperate with
      ``Prefetch("items", queryset=...prefetch_related("entries"))``
      instead of raising ``ValueError: 'items' lookup was already seen
      with a different queryset``.
    - **Consumer wins, sealed** - the target type declares ``get_queryset``
      (``prefetch_path_seals``): the consumer's own queryset for the path (or
      the relation's base rows when it prefetches only beneath the path) is sealed
      through the hook (``PrefetchSeal``) and replaces the optimizer entry,
      followed by the consumer's lookups beneath the path. The relation's own
      resolver keys stay planned, so its resolver trusts the sealed rows; the
      keys of the optimizer entry's nested work, which the consumer queryset
      does not carry, leave the plan. A sliced consumer queryset cannot be
      narrowed by the hook and takes the next arm. A hinted lookup that
      continues below the relation is an entry of its own (``hinted_below``),
      so it still runs, over the consumer's rows, unless their queryset
      prefetches that path itself.
    - **Consumer wins** - for any other shape (consumer's own custom
      ``Prefetch`` somewhere on the subtree, plain-string-vs-
      plain-string match where the optimizer has no queryset, or a
      consumer descendant the optimizer's own subtree does not cover),
      the optimizer entry is dropped to avoid the collision and to
      avoid silently stripping consumer prefetches the optimizer would
      not replace.

    An optimizer entry left in place can still be one Django refuses, because the
    queryset of a consumer ``Prefetch`` above it loads the path first
    (``_carriers_of_loaded_paths``). That entry moves into the queryset and is
    decided there by the same rules.

    ``info`` is the resolve info of the field whose plan this is; a sealed arm
    hands it to the hook.
    """
    released_select, rerooted, select_keys, released_prefixes = _withdraw_owned_select_paths(
        plan,
        queryset,
    )
    # The wildcard ``select_related()`` (``True``) flattens to no paths, so explicit
    # nullable-FK entries still apply (``_flatten_select_related``).
    already_select = _flatten_select_related(queryset.query.select_related)
    new_select = [
        name
        for name in plan.select_related
        if name not in already_select and name not in released_select
    ]
    new_prefetch, new_queryset, dropped_prefetch_paths, sealed_paths = _diff_prefetch_related(
        plan.prefetch_related,
        queryset,
        plan.prefetch_path_seals,
        info,
        plan.hinted_below,
        new_select,
    )
    # Ahead of the plan's own lookups, so a planned prefetch beneath a
    # rerooted JOIN resolves through it.
    new_prefetch = [*rerooted, *new_prefetch]
    # Strip the planned resolver keys only the withdrawn work satisfied: an
    # owned path's JOIN or elision, a dropped optimizer Prefetch (including
    # nested planned keys absorbed from its child plan), and a sealed path's
    # nested work. Without this, strictness trusts keys for relations that
    # will genuinely lazy-load. FK-id elisions are intentionally NOT recorded
    # on the prefetch path (see ``walker._plan_prefetch_relation``), so they
    # never enter ``dropped_keys`` through a prefetch drop - an elision reads
    # a column on the already-materialised parent row and adds no query.
    dropped_keys: set[str] = set(select_keys)
    new_prefetch_path_keys = dict(plan.prefetch_path_resolver_keys)
    for path in dropped_prefetch_paths:
        dropped_keys.update(new_prefetch_path_keys.pop(path, ()))
    for path in sealed_paths:
        own = plan.prefetch_path_seals[path].own_keys
        dropped_keys.update(k for k in new_prefetch_path_keys.get(path, ()) if k not in own)
        new_prefetch_path_keys[path] = own

    only_fields = [name for name in plan.only_fields if not name.startswith(released_prefixes)]
    # A row neither side projects loads whole already.
    if only_fields or _consumer_projection(queryset) is not None:
        given_up = dropped_prefetch_paths | sealed_paths
        columns = _columns_read_on_the_way_back(plan, queryset.model, given_up)
        only_fields = list(dict.fromkeys((*only_fields, *columns)))
    if (
        len(new_select) == len(plan.select_related)
        and len(new_prefetch) == len(plan.prefetch_related)
        and new_queryset is queryset
        and not dropped_keys
    ):
        return plan, queryset
    return (
        replace(
            plan,
            select_related=new_select,
            prefetch_related=new_prefetch,
            only_fields=only_fields,
            fk_id_elisions=[k for k in plan.fk_id_elisions if k not in dropped_keys],
            planned_resolver_keys=[k for k in plan.planned_resolver_keys if k not in dropped_keys],
            prefetch_path_resolver_keys=new_prefetch_path_keys,
        ).finalize(),
        new_queryset,
    )


def _columns_read_on_the_way_back(
    plan: OptimizationPlan,
    model: type[models.Model],
    given_up: AbstractSet[str],
) -> Iterator[str]:
    """Yield the columns a parent row is read for through the rows a consumer's lookup loads.

    A planned child queryset of a reverse foreign key reads the key back to the parent on a
    row of its own. The consumer's rows, which replace it on a ``given_up`` path, carry none,
    and Django points their key at the very parent they were loaded for, so that row loads
    what the planned child read there.
    """

    def read(child: QuerySet[models.Model, object], key: ManyToOneRel) -> Iterator[str]:
        back, again = key.remote_field.name, instance_accessor(key)
        parents = [(child, f"{back}{LOOKUP_SEP}")]
        if back not in _flatten_select_related(child.query.select_related):
            parents = [
                (lookup.queryset, "")
                for lookup in queryset_prefetch_lookups(child)
                if not isinstance(lookup, str)
                and lookup.queryset is not None
                and _lookup_path(lookup) == back
            ]
        for rows, below in parents:
            names, whole = rows.query.deferred_loading
            named = [name.removeprefix(below) for name in sorted(names) if name.startswith(below)]
            if whole or not named:
                named = [column.attname for column in key.model._meta.concrete_fields]
            yield from (name for name in named if LOOKUP_SEP not in name)
            for lookup in queryset_prefetch_lookups(rows):
                if not isinstance(lookup, str) and _lookup_path(lookup) == f"{below}{again}":
                    yield from () if lookup.queryset is None else read(lookup.queryset, key)

    for entry in plan.prefetch_related:
        path = _lookup_path(entry)
        if isinstance(entry, str) or entry.queryset is None or path not in given_up:
            continue
        hops = relation_path_fields(model, path, source="accessor")
        if hops and isinstance(hops[-1], ManyToOneRel):
            parent = _query_spelled(model, path).rpartition(LOOKUP_SEP)[0]
            prefix = f"{parent}{LOOKUP_SEP}" if parent else ""
            # A joined parent no column is named of loads whole already.
            if not parent or any(name.startswith(prefix) for name in plan.only_fields):
                yield from (f"{prefix}{column}" for column in read(entry.queryset, hops[-1]))


def seals_consumer_prefetch(
    plan: OptimizationPlan,
    queryset: QuerySet[models.Model, object],
) -> bool:
    """Whether reconciling ``plan`` against ``queryset`` may run a target type's hook.

    True when a consumer prefetch lookup on ``queryset``, or one nested in it, lies
    on a path the plan seals (``prefetch_path_seals``): ``diff_plan_for_queryset``
    may then seal the consumer's queryset through that hook, which is consumer code
    and may read the database, so an async caller runs the reconciliation off the
    event loop. True also when the plan is to be walked again (``supplied_rows``).
    """
    return supplied_rows(queryset, windows=plan.window_fetches) is not None or any(
        path == sealed or path.startswith(f"{sealed}{LOOKUP_SEP}")
        for path in _prefetch_lookup_paths(queryset_prefetch_lookups(queryset))
        for sealed in plan.prefetch_path_seals
    )


def supplied_rows(
    queryset: QuerySet[models.Model, object],
    above: SuppliedRows | None = None,
    *,
    windows: Iterable[tuple[object, ...]] | None = None,
) -> SuppliedRows | None:
    """Return what names, by a relation's accessor path, the queryset that supplies its rows.

    A ``Prefetch`` on ``queryset`` that carries a queryset supplies the rows of its relation
    to every field publishing the relation, so a connection window starts from that queryset
    (spec-033 Decision 4). What counts is the row, not the spelling: the lookup may end a
    longer path, sit in another ``Prefetch``'s queryset, or come back to the row over a
    one-to-one. ``above`` answers the paths ``queryset`` supplies nothing for, on rows that
    lead back to the level above.

    ``windows`` are the ``window_fetches`` of a plan walked without the answer, maybe a cached
    one: ``None`` when none of their relations is supplied, else the plan is to be walked again.
    """
    lookups = queryset_prefetch_lookups(queryset)
    supplied = _carriers_of_loaded_paths(queryset, ())[1] if lookups else {}
    if windows is not None and not {row[-1] for row in supplied} & {w[0] for w in windows}:
        return None
    if not supplied:
        return above

    def rows(path: str) -> QuerySet[models.Model] | None:
        row = _row_reached(relation_path_fields(queryset.model, path, source="accessor"))
        return supplied.get(row) if row in supplied or above is None else above(path)

    return rows


def _consumer_owned_paths(queryset: QuerySet[models.Model]) -> frozenset[str]:
    """Return the paths whose rows a consumer ``Prefetch(queryset=...)`` on ``queryset`` supplies.

    A ``Prefetch`` carrying a queryset decides which rows its path holds and
    what they carry. A plain string, or a ``Prefetch`` without a queryset, loads
    the rows a JOIN on the same path would load, so neither takes a path over. A
    ``to_attr`` lands the rows on another attribute (its ``prefetch_to``), so it
    owns that attribute and never a relation the plan joins. A path the
    queryset's own ``select_related`` joins is not owned either: that JOIN
    caches the relation and Django skips the ``Prefetch``, as it does without
    the optimizer.

    The paths are returned in query-name spelling (``_query_spelled``), the
    spelling of the JOINs, ``only()`` entries and select-path resolver keys
    they are compared against.
    """
    return frozenset(
        _query_spelled(queryset.model, _lookup_path(entry))
        for entry in queryset_prefetch_lookups(queryset)
        if not isinstance(entry, str) and entry.queryset is not None
    ).difference(_flatten_select_related(queryset.query.select_related))


def _withdraw_owned_select_paths(
    plan: OptimizationPlan,
    queryset: QuerySet[models.Model],
) -> tuple[frozenset[str], list[str], set[str], tuple[str, ...]]:
    """Return what the plan withdraws for the paths a consumer ``Prefetch`` owns.

    ``(released_select_paths, rerooted_lookups, withdrawn_keys, released_only_prefixes)``:

    - every planned JOIN at or through an owned path is released: Django skips
      a prefetch whose relation a JOIN already cached;
    - each released JOIN strictly beneath an owned path (and not owned itself)
      becomes a plain prefetch lookup of the same path, spelled in accessors
      (``utils/relations.py::respell_relation_path``), which Django runs over
      the consumer's rows in one query, so the relation it loads stays planned;
    - the resolver keys of an owned path's own JOIN or FK-id elision
      (``select_path_resolver_keys``) are withdrawn: the consumer's rows answer
      that relation, and an elision would read the source row's key around them;
    - the ``only_fields`` beneath a released JOIN at an owned path are dropped,
      since no JOIN loads them. An FK-id elision below an owned path stays: it
      reads the key on the consumer's own row.
    """
    if not (plan.select_related or plan.fk_id_elisions):
        return frozenset(), [], set(), ()
    owned = _consumer_owned_paths(queryset)
    joined = frozenset(plan.select_related)
    released = frozenset(
        path
        for path in joined
        if any(path == o or path.startswith(f"{o}{LOOKUP_SEP}") for o in owned)
    )
    rerooted = [
        respell_relation_path(queryset.model, path, source="query") or path
        for path in sorted(
            (path for path in released if path not in owned),
            key=lambda path: (path.count(LOOKUP_SEP), path),
        )
    ]
    keys = {key for path in owned for key in plan.select_path_resolver_keys.get(path, ())}
    prefixes = tuple(sorted(f"{path}{LOOKUP_SEP}" for path in owned if path in joined))
    return released, rerooted, keys, prefixes


def _diff_prefetch_related(
    plan_prefetch_related: Sequence[PrefetchLookup],
    queryset: QuerySet[_M],
    seals: Mapping[str, PrefetchSeal],
    info: GraphQLResolveInfo[object] | None,
    hinted_below: Sequence[str],
    joins: Sequence[str],
) -> tuple[list[PrefetchLookup], QuerySet[_M], frozenset[str], frozenset[str]]:
    """Reconcile optimizer ``prefetch_related`` against the queryset's existing lookups.

    ``joins`` are the ``select_related`` paths the plan adds to ``queryset``.
    Returns ``(new_prefetch_list, queryset_to_apply_against, dropped_lookup_paths,
    sealed_lookup_paths)``. See ``diff_plan_for_queryset`` for the full
    reconciliation rules. Dropped lookup paths are the optimizer Prefetch entries
    the consumer won over - callers strip the coupled resolver keys for those
    paths. Sealed lookup paths are those whose consumer queryset now runs through
    the target type's hook in place of the optimizer entry - callers keep the
    relation's own keys and strip the rest.
    """
    carried_pf = queryset_prefetch_lookups(queryset)
    # A plain string on a hinted lookup's own path asks for nothing the hint does not load.
    consumer_pf = tuple(
        entry for entry in carried_pf if not (isinstance(entry, str) and entry in hinted_below)
    )
    # Preserve EVERY entry on a path. Django accepts a custom ``Prefetch``
    # followed by a redundant string lookup for the same path, and the custom
    # queryset remains authoritative. A one-value dict silently kept only the
    # trailing string, making the optimizer believe the subtree was entirely
    # absorbable and strip the consumer's filtered Prefetch.
    consumer_by_path: dict[str, list[PrefetchLookup]] = {}
    for entry in consumer_pf:
        consumer_by_path.setdefault(_lookup_path(entry), []).append(entry)

    new_prefetch: list[PrefetchLookup] = []
    paths_to_strip: set[str] = set()
    dropped_optimizer_paths: set[str] = set()
    sealed_optimizer_paths: set[str] = set()

    for opt_entry in plan_prefetch_related:
        opt_path = _lookup_path(opt_entry)
        descendant_prefix = f"{opt_path}__"
        matching_paths = [
            path
            for path in consumer_by_path
            if path == opt_path or path.startswith(descendant_prefix)
        ]
        if not matching_paths:
            new_prefetch.append(opt_entry)
            continue
        if _optimizer_can_absorb(opt_entry, matching_paths, consumer_by_path):
            paths_to_strip.update(matching_paths)
            new_prefetch.append(opt_entry)
            continue
        seal = seals.get(opt_path)
        sealed = (
            _sealed_consumer_prefetch(opt_path, seal, consumer_by_path.get(opt_path, []), info)
            if seal is not None
            else None
        )
        if sealed is None:
            # Consumer wins on this subtree; optimizer dropped.
            dropped_optimizer_paths.add(opt_path)
            continue
        # The sealed entry takes the path, then the consumer's own lookups beneath
        # it, in their order: Django resolves a descendant lookup through the
        # path's entry, so that entry must come first.
        paths_to_strip.update(matching_paths)
        sealed_optimizer_paths.add(opt_path)
        new_prefetch.append(sealed)
        new_prefetch.extend(
            entry for entry in consumer_pf if _lookup_path(entry).startswith(descendant_prefix)
        )

    new_queryset = queryset
    if paths_to_strip or len(consumer_pf) != len(carried_pf):
        keep = tuple(entry for entry in consumer_pf if _lookup_path(entry) not in paths_to_strip)
        # ``prefetch_related(None)`` clears the prefetch list on the
        # queryset; subsequent ``prefetch_related(*keep)`` rebuilds it
        # from the surviving consumer entries.  This is the documented
        # Django reset idiom for prefetch lookups.
        new_queryset = queryset.prefetch_related(None).prefetch_related(*keep)

    lookups = list(queryset_prefetch_lookups(new_queryset))
    carriers = _carriers_of_loaded_paths(new_queryset, joins)[0] if new_prefetch else {}
    for opt_entry in tuple(new_prefetch):
        opt_path = _lookup_path(opt_entry)
        carrier = lookups[carriers[opt_path]] if opt_path in carriers else ""
        if (
            isinstance(opt_entry, str)
            or isinstance(carrier, str)
            or opt_entry.queryset is None
            or carrier.queryset is None
            or opt_path in hinted_below
        ):
            continue
        new_prefetch.remove(opt_entry)
        beneath = opt_path.removeprefix(f"{carrier.prefetch_to}{LOOKUP_SEP}")
        entries, rows, dropped, sealed_paths = _diff_prefetch_related(
            (Prefetch(beneath, queryset=opt_entry.queryset),),
            carrier.queryset,
            {beneath: seals[opt_path]} if opt_path in seals else {},
            info,
            (),
            (),
        )
        moved = copy.copy(carrier)
        moved.queryset = rows.prefetch_related(*entries)
        lookups[carriers[opt_path]] = moved
        # What ``OptimizationPlan.apply`` does for an entry of the plan's own list.
        new_queryset = _release_select_related_to_prefetches(new_queryset, [opt_entry])
        new_queryset = new_queryset.prefetch_related(None).prefetch_related(*lookups)
        if dropped:
            dropped_optimizer_paths.add(opt_path)
        elif sealed_paths:
            sealed_optimizer_paths.add(opt_path)

    if hinted_below:
        # Django refuses a queryset on a path another entry's queryset already loads.
        carried = {
            path
            for entry in (*queryset_prefetch_lookups(new_queryset), *new_prefetch)
            if _lookup_path(entry) not in hinted_below
            for path in _prefetch_lookup_paths([entry]) - {_lookup_path(entry)}
        }
        new_prefetch = [
            entry
            for entry in new_prefetch
            if (path := _lookup_path(entry)) not in hinted_below
            or not any(c == path or c.startswith(f"{path}{LOOKUP_SEP}") for c in carried)
        ]

    return (
        new_prefetch,
        new_queryset,
        frozenset(dropped_optimizer_paths),
        frozenset(sealed_optimizer_paths),
    )


def _row_reached(fields: Sequence[object], own: int = 0) -> tuple[object, ...]:
    """Return the relations that lead to the row ``fields`` ends on, less each hop back.

    A hop back ends on the parent's row, whose relations are the parent's. A reverse
    foreign key among the first ``own`` hops kept the parent its own lookups loaded.
    """
    row: list[object] = []
    for index, hop in enumerate(fields):
        link = row[-1] if row else None
        back = relation_bool(link, "one_to_one") or (
            index > own and relation_bool(link, "one_to_many")
        )
        if back and read_attr(link, "remote_field", None) == hop:
            _ = row.pop()
        else:
            row.append(hop)
    return tuple(row)


def _carriers_of_loaded_paths(
    queryset: QuerySet[models.Model, object],
    joins: Sequence[str],
) -> tuple[dict[str, int], dict[tuple[object, ...], QuerySet[models.Model]]]:
    """Return each path ``queryset``'s lookups load, with the position of the lookup that does.

    Beside it, by the relations that lead to them, the rows a ``Prefetch`` queryset supplies.

    ``prefetch_related_objects`` moves the lookups of a ``Prefetch`` queryset into the list it
    is running, and refuses a later ``Prefetch`` carrying a queryset for a path it has done.
    It cannot be asked which those are, so its rule is followed here: a relation already on
    its row is not done, and the lookups of a ``Prefetch`` onto it never run. One is on its
    row when the queryset that loads the row joins it (``joins`` are those the plan adds to
    ``queryset``), when an earlier lookup loaded it for the same row, when it leads back to
    the row's parent, and, on a row fetched over a one-to-one or a reverse foreign key, when
    that queryset's own lookups load it: Django evaluates the queryset, lookups included, to
    point its rows at their parents. The lookups are read, not the rows: a relation an
    earlier lookup loaded for some of the rows only counts as on them all.
    """
    carriers: dict[str, int] = {}
    supplied: dict[tuple[object, ...], QuerySet[models.Model]] = {}
    wildcard: set[tuple[object, ...]] = set()

    def run(position: int, entry: PrefetchLookup, prefix: str) -> None:
        hops = f"{prefix}{_lookup_path(entry)}".split(LOOKUP_SEP)
        own = prefix.count(LOOKUP_SEP)
        for end in range(own + 1, len(hops) + 1):
            path = LOOKUP_SEP.join(hops[:end])
            fields = relation_path_fields(queryset.model, path, source="accessor")
            row = _row_reached(fields, own)
            if (
                row[:-1] in wildcard
                and is_forward_single_relation(row[-1])
                and _select_related_descend(
                    row[-1],
                    restricted=False,
                    requested={},
                    select_mask={},
                )
            ):
                wildcard.add(row)
            # A path past a ``to_attr``, which no planned path crosses, has no ``fields``: ``()``.
            # Django looks for a many-to-many's rows under its accessor and keeps them under
            # its query name, so rows with two names there are fetched again.
            refetched = any(
                relation_bool(hop, "many_to_many")
                and instance_accessor(hop) != read_attr(hop, "name", None)
                for hop in row
            )
            if path in carriers or row in wildcard or (row in held and not refetched):
                continue
            carriers[path] = position
            held.add(row)
            inner = None if isinstance(entry, str) or end < len(hops) else entry.queryset
            if inner is None:
                continue
            supplied[row] = inner
            nested = queryset_prefetch_lookups(inner)
            held.update(
                (*row, *_row_reached(relation_path_fields(inner.model, joined, source="query")))
                for joined in _flatten_select_related(inner.query.select_related)
            )
            wildcard.update({row} if inner.query.select_related is True else ())
            if any(relation_bool(fields[-1], kind) for kind in ("one_to_one", "one_to_many")):
                for own_path in _prefetch_lookup_paths(nested):
                    below = relation_path_fields(inner.model, own_path, source="accessor")
                    held.update(
                        (*row, *_row_reached(below[:stop])) for stop in range(1, len(below) + 1)
                    )
            for lookup in nested:
                run(position, lookup, f"{path}{LOOKUP_SEP}")

    held = {
        _row_reached(relation_path_fields(queryset.model, path, source="query"))
        for path in (*_flatten_select_related(queryset.query.select_related), *joins)
    } | {()}
    for position, entry in enumerate(queryset_prefetch_lookups(queryset)):
        run(position, entry, "")
    return carriers, supplied


def _sealed_consumer_prefetch(
    path: str,
    seal: PrefetchSeal,
    exact_entries: Sequence[PrefetchLookup],
    info: GraphQLResolveInfo[object] | None,
) -> PrefetchLookup | None:
    """Return the consumer's rows for ``path`` sealed through the target type's hook.

    The seed is the queryset of the consumer's first ``Prefetch`` on exactly
    ``path`` (Django serves the first one), else the child builder's base rows for
    the relation: a consumer that prefetches only beneath ``path`` still reads the
    relation's rows. ``None`` when the seed is a sliced queryset, which the hook cannot narrow,
    or a queryset over another table than the relation's target
    (``PrefetchSeal.model``); the consumer entry then wins unsealed. (Django's
    ``Prefetch`` refuses a queryset that is not a model-row ``QuerySet``.)
    """
    seed = next(
        (
            entry.queryset
            for entry in exact_entries
            if not isinstance(entry, str) and entry.queryset is not None
        ),
        None,
    )
    if seed is not None and (
        _concrete_or_none(instance_state(seed).get("model")) is not _concrete_or_none(seal.model)
        or seed.query.is_sliced
    ):
        return None
    return Prefetch(path, queryset=seal.seal(seed, info))


def lookups_fill_rows(queryset: QuerySet[models.Model, object]) -> bool:
    """Whether a lookup of ``queryset`` decides what a row a one-to-one leads back to holds.

    A ``Prefetch`` may narrow the rows of its relation or name an attribute for them, and
    a lookup over a one-to-one may come back to the row it started from. Any other string
    loads what the plan would.
    """
    for entry in queryset_prefetch_lookups(queryset):
        named = isinstance(entry, str)
        hops = relation_path_fields(queryset.model, entry, source="accessor") if named else ()
        if not hops or any(relation_bool(hop, "one_to_one") for hop in hops):
            return True
    return False


def _prefetch_lookup_paths(entries: Iterable[PrefetchLookup], prefix: str = "") -> set[str]:
    """Collect the attachment destinations in a prefetch tree.

    Include a child queryset's own declared lookups under its destination.
    Consumer-provided branches can extend beyond the GraphQL selection.
    """
    paths: set[str] = set()
    for entry in entries:
        path = f"{prefix}__{_lookup_path(entry)}" if prefix else _lookup_path(entry)
        paths.add(path)
        if not isinstance(entry, str) and entry.queryset is not None:
            paths.update(_prefetch_lookup_paths(queryset_prefetch_lookups(entry.queryset), path))
    return paths

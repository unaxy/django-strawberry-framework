"""``DjangoConnection[T]`` + ``DjangoConnectionField`` - the Relay cursor-pagination surface.

The connection-class surface (spec-030 Decision 3 / Decision 4):

- ``DjangoConnection[NodeType]`` - a generic ``strawberry.relay.ListConnection``
  subclass that owns the package's ``first`` + ``last`` mutual-exclusivity
  guard (which Strawberry's ``SliceMetadata.from_arguments`` does NOT provide),
  consumes optimized nested windows, and dispatches keyset-mode connections to
  the package slicer. It carries no ``total_count`` field; ordinary non-window
  offset sources still delegate to Strawberry's ``ListConnection``.
- ``_connection_type_for(target_type, definition)`` - resolves and caches the connection
  class for a node type: always a generated concrete ``<TypeName>Connection``
  subclass of ``DjangoConnection[target_type]``; the ``totalCount`` opt-in only
  controls whether the ``total_count`` members are added (spec-032 -
  Strawberry specializes a generic ALIAS into a ``DjangoConnection`` subclass
  that mints offset cursors, so the bare path is concrete too and mints the
  node type's declared keyset cursors). The opt-in is read
  from ``definition.connection`` (the ``Meta.connection`` value stored on
  ``DjangoTypeDefinition``), never
  re-parsed from ``Meta``.

The field surface (spec-030 Decision 5 / Decision 6 / Decision 7 / Decision 10):

- ``DjangoConnectionField(target_type, *, resolver=None, ...)`` - the PascalCase
  factory: validates the target (the four ``DjangoListField``-style guards plus
  a Relay-Node guard), builds ``relay.connection(_connection_type_for(target_type,
  definition), resolver=<synthesized>, ...)`` and sets its ``arguments`` to the
  ``filter`` / ``order_by`` arguments derived from the type's sidecars.
- The synthesized resolver runs the composition pipeline
  (visibility -> filter -> orderBy -> default-order -> optimizer-plan) before
  ``ConnectionExtension`` slices the queryset, with the ``Manager`` / ``QuerySet``
  / non-queryset-iterable consumer-``resolver=`` contract.

``DjangoConnection`` and ``DjangoConnectionField`` are exported from the package
root (``django_strawberry_framework``) and dogfooded in the fakeshop example
(e.g. ``examples/fakeshop/apps/products/schema.py`` and the ``library`` app).
"""

from __future__ import annotations

import functools
import inspect
import itertools
import sys
import types
from collections.abc import (
    AsyncIterable,
    Awaitable,
    Callable,
    Iterable,
    Sequence,
)
from dataclasses import dataclass
from dataclasses import field as dataclass_field
from types import GenericAlias
from typing import (
    TYPE_CHECKING,
    Any,
    ClassVar,
    Generic,
    Protocol,
    TypeVar,
    cast,
)

import strawberry
from asgiref.sync import sync_to_async
from django.db import models
from graphql import GraphQLError, GraphQLObjectType, get_named_type
from strawberry import relay
from strawberry.relay.types import NodeIterableType
from strawberry.relay.utils import to_base64
from strawberry.types import Info, get_object_definition
from strawberry.types.arguments import StrawberryArgument
from strawberry.types.base import StrawberryObjectDefinition
from strawberry.types.field import StrawberryField
from strawberry.utils.await_maybe import AwaitableOrValue, await_maybe
from typing_extensions import override

from .exceptions import ConfigurationError
from .keyset import (
    CursorColumn,
    CursorState,
    KeysetSeek,
    declared_cursor_state_for_definition,
    decode_keyset_cursor,
    encode_keyset_cursor,
    keyset_contract_error,
)
from .list_field import (
    _optional_arguments,
    _order_by_annotation,
    _validate_relay_djangotype_target,
)
from .optimizer._context import planned_window
from .optimizer.extension import (
    _raw_resolve_info,
    apply_connection_optimization,
    apply_connection_optimization_async,
)
from .optimizer.plans import (
    WINDOW_KEYSET_SEEK_COUNT,
    WINDOW_ROW_NUMBER,
    WINDOW_TOTAL_COUNT,
    apply_projection,
    effective_connection_order,
    effective_cursor_state,
    local_cursor_attnames,
    normalize_order_direction,
    resolver_key,
    runtime_path_from_info,
)
from .optimizer.selections import (
    ast_to_converted_selections,
    connection_has_next_page_selected,
    connection_page_selected,
    connection_total_count_selected,
    included_field_selections,
)
from .registry import register_subsystem_clear, registry
from .resource_policy import check_deadline
from .types.relay import published_node_type_name
from .types.resolvers import _check_n1
from .utils._narrowing import (
    is_awaitable,
    is_class,
    is_list,
    is_queryset,
    optional_annotation,
    read_attr,
    require,
    require_instance,
)
from .utils.connections import (
    CONNECTION_FILTER_KWARG,
    CONNECTION_ORDER_KWARG,
    NEXT_PAGE_PROBE_ROWS,
    UnwindowableConnection,
    assert_relay_pagination_bound,
    connection_sidecar_inputs_from_kwargs,
    decode_offset_cursor,
    derive_connection_window_bounds,
    derive_keyset_window_bounds,
    guard_first_and_last,
    has_connection_sidecar_input,
    is_backward_shape,
    is_supplied,
    offset_engine_arguments,
    page_arguments,
    published_page_argument_name,
    resolve_relay_max_results,
    split_window_rows,
    window_range_plan,
)
from .utils.directives import validated_field_directives
from .utils.execution_mode import async_execution, operation_is_async
from .utils.querysets import (
    apply_sidecar_async,
    apply_sidecar_sync,
    apply_type_visibility_async,
    apply_type_visibility_sync,
    base_queryset,
    is_manager,
    manager_queryset_async,
    prepared_resolver_source,
    reject_async_iterable_in_sync_context,
    reject_awaitable_sync_source,
    reject_residual_async_source,
    related_manager_rows,
    selected_order,
)
from .utils.typing import (
    graphql_fields,
    graphql_type_of,
    is_async_callable,
    object_result,
    peel_strawberry_containers,
)

if TYPE_CHECKING:
    from typing import TypeAlias

    from graphql import GraphQLNamedType
    from strawberry import Schema
    from typing_extensions import Self, TypeIs

    from .filters.sets import FilterSet
    from .optimizer.plans import PlannedWindow
    from .optimizer.selections import ConvertedSelection
    from .orders.sets import OrderSet
    from .types.base import DjangoType
    from .types.definition import DjangoTypeDefinition
    from .utils.connections import ConnectionWindowBounds
    from .utils.querysets import NormalizedSource

    #: One sidecar step: the set class and the input its ``apply_*`` receives.
    _SidecarStep: TypeAlias = tuple[type[FilterSet | OrderSet], object]

    class _SelectionPredicate(Protocol):
        """A per-selection observer: ``connection_total_count_selected`` and its sibling."""

        def __call__(self, selection: ConvertedSelection) -> bool: ...


NodeType = TypeVar("NodeType")
# A generated ``<TypeName>Connection`` (or the base): every helper below builds and
# returns instances of the class it is handed, in the base's universal parametrization.
# basedpyright: Strawberry's NodeType is invariant and resolve_connection's type[Self] meets
# no concrete parametrization, so only Any binds every generated connection class
_ConnectionT = TypeVar("_ConnectionT", bound="DjangoConnection[Any]")  # pyright: ignore[reportExplicitAny]
_ModelT = TypeVar("_ModelT", bound=models.Model)
# A queryset's row type, carried through unchanged (``object`` for an unchecked source).
_RowT = TypeVar("_RowT")
_DjangoTypeT = TypeVar("_DjangoTypeT", bound="DjangoType")

# The selected non-null count field requires a captured integer on the
# connection instance. The page builder and count helpers attach it only for
# a requested count (spec-030 Decision 4).
_TOTAL_COUNT_ATTR = "_django_total_count"


def _page_connection(
    cls: type[_ConnectionT],
    edges: list[relay.Edge[relay.Node]],
    *,
    has_previous_page: bool = False,
    has_next_page: bool = False,
    want_count: bool = False,
    total: int | None = 0,
) -> _ConnectionT:
    """Build one page of ``cls`` over ``edges``, its cursors read off the first and last edge."""
    conn = cls(
        edges=edges,
        page_info=relay.PageInfo(
            start_cursor=edges[0].cursor if edges else None,
            end_cursor=edges[-1].cursor if edges else None,
            has_previous_page=has_previous_page,
            has_next_page=has_next_page,
        ),
    )
    if want_count:
        setattr(conn, _TOTAL_COUNT_ATTR, total)
    return conn


@dataclass
class _WindowedConnectionRows:
    """Internal marker handing windowed prefetch rows to ``resolve_connection``.

    The synthesized relation-connection resolver (spec-033 Decision 5) returns this in
    place of the per-parent node iterable when the walker's windowed prefetch
    fired: ``rows`` is the ``_dst_<field>_connection`` ``to_attr`` list of
    annotated model instances (each carrying ``_dst_row_number`` /
    conditionally ``_dst_total_count``), and ``fallback`` re-runs the shipped
    per-parent pipeline only when the wrapper cannot be served safely. Planned
    ``first: 0``, overshot offset ``after:``, and exhausted counted keyset
    pages retain marker rows, an exhausted count-free keyset page has no rows,
    and all are served directly. The callable remains
    the defensive recovery seam for a window whose planned bounds differ from
    the ones ``resolve_connection``'s own arguments derive, a backward keyset
    wrapper, or missing required count/seek annotations.

    The resolver lacks the pagination arguments needed to classify the rows
    itself (Strawberry's ``ConnectionExtension.resolve`` consumes ``first`` /
    ``last`` / ``before`` / ``after`` and forwards them only to
    ``resolve_connection``), so all window classification happens there.

    NOT a connection instance and NOT exported (no public symbol - spec
    "adds no public symbol"); the ``resolve_connection`` paths
    ``isinstance``-detect it after the ``first`` + ``last`` guard.
    """

    rows: Sequence[object]
    fallback: Callable[[], object] = dataclass_field(repr=False)
    #: The bounds the window was fetched under and, for a keyset window, the
    #: cursor vocabulary it was ordered and sought under
    #: (``optimizer/plans.py::PlannedWindow``), published with the plan under the
    #: window's resolver key and read back by the resolver; ``None`` when the key
    #: has no published window, which ``_consume_window`` refuses to serve (the
    #: per-parent pipeline runs), as it refuses planned bounds that differ from
    #: its own arguments' and a keyset window planned without a vocabulary.
    planned: PlannedWindow | None = None


def _relation_pipeline(
    target_type: type[DjangoType],
    read_source: Callable[[], object],
    info: Info[object, object],
    definition: DjangoTypeDefinition,
    *,
    relation_field_name: str,
    declaring_type: type[DjangoType],
    reason: str,
    force_unplanned: bool = False,
    filter_input: object = None,
    order_by_input: object = None,
) -> AwaitableOrValue[object]:
    """Report a relation connection's per-parent read to strictness, then run its pipeline.

    Both per-parent entries of the synthesized relation connection run here: the
    resolver's own branch and the windowed fallback (``_build_windowed_fallback``).
    The report goes first, through ``types/resolvers.py::_check_n1`` with
    ``kind="connection_to_attr"``, which probes no instance (so no root is handed
    in): under strictness ``"raise"`` the read is refused before anything queries.
    ``read_source`` then builds the parent's related manager and its ``all()``
    (``utils/querysets.py::related_manager_rows``), which can query, so under the
    asynchronous executor it runs in one ``sync_to_async`` hop and the call returns
    the coroutine ``DjangoConnection.resolve_connection`` awaits, which then awaits
    ``_pipeline_async``. Under the synchronous executor it runs ``_pipeline_sync``.
    """
    _check_n1(
        info,
        None,
        relation_field_name,
        declaring_type,
        kind="connection_to_attr",
        reason=reason,
        force_unplanned=force_unplanned,
    )
    if async_execution():

        async def _resolve() -> object:
            return await _pipeline_async(
                target_type,
                await sync_to_async(read_source)(),
                info,
                definition=definition,
                filter_input=filter_input,
                order_by_input=order_by_input,
            )

        return _resolve()
    return _pipeline_sync(
        target_type,
        read_source(),
        info,
        definition=definition,
        filter_input=filter_input,
        order_by_input=order_by_input,
    )


def _build_windowed_fallback(
    target_type: type[DjangoType],
    source_factory: Callable[[], object],
    info: Info[object, object],
    definition: DjangoTypeDefinition,
    *,
    relation_field_name: str,
    declaring_type: type[DjangoType],
) -> Callable[[], object]:
    """Return a zero-arg callable re-running the per-parent pipeline.

    Carried on ``_WindowedConnectionRows`` so ``resolve_connection`` can recover
    the shipped per-parent queryset when a handed-off wrapper cannot be served
    safely, without the walker's slice helper or the live relation manager
    (which the resolver, not ``resolve_connection``, holds). Normal marker-only
    empty pages do not call it. ``source_factory`` is the resolver's own zero-arg
    reader of the relation's rows; it runs only when the fallback runs, so a
    served window constructs no queryset. An active sidecar value or a required
    own filter leaves the selection on the per-parent path, so this callback runs
    ``_relation_pipeline`` with empty sidecars.

    The relation is planned, so its resolver key sits in the published planned
    keys. The fallback reports the failed handoff with ``force_unplanned``, the
    same report the resolver's own per-parent branch makes.
    """
    return functools.partial(
        _relation_pipeline,
        target_type,
        source_factory,
        info,
        definition,
        relation_field_name=relation_field_name,
        declaring_type=declaring_type,
        reason="planned window unservable; resolving per-parent",
        force_unplanned=True,
    )


def _is_edge_class(value: object) -> TypeIs[type[relay.Edge[relay.Node]]]:
    """Return whether ``value`` is a ``relay.Edge`` subclass; its node parameter is erased at run time."""
    return is_class(value) and issubclass(value, relay.Edge)


@functools.cache
def _window_edge_class(cls: type[_ConnectionT]) -> type[relay.Edge[relay.Node]]:
    """Resolve the connection's edge class exactly as ``ListConnection`` does.

    ``get_object_definition`` -> ``edges`` field -> ``resolve_type`` -> unwrap
    the ``StrawberryContainer`` (``list[Edge[Node]]``) down to the concrete
    ``Edge`` subclass via the bounded, container-scoped
    ``peel_strawberry_containers`` (Power-of-Ten capped), so the fast path builds
    edges through Strawberry's own edge type (cursor PREFIX + base64 stay owned
    there - the fast path passes only the integer offset). Its ``CURSOR_PREFIX``
    is the prefix ``ListConnection`` mints and decodes under and the window mints
    under, so ``derive_connection_window_bounds`` and ``offset_engine_arguments``
    accept exactly the cursors this connection issues: ``arrayconnection`` for
    every generated connection, a consumer edge class's own ``CURSOR_PREFIX``
    otherwise.

    An edge class is fixed once its connection is a Strawberry type, so it is
    memoized per class rather than resolving the ``edges`` field type again on
    every page; the memo is cleared by ``registry.clear()`` (the documented
    test-only registry reset), beside the connection-type cache.
    """
    type_def = get_object_definition(cls, strict=True)
    field_def = require_instance(type_def.get_field("edges"), StrawberryField)
    return require(
        peel_strawberry_containers(field_def.resolve_type(type_definition=type_def))[1],
        _is_edge_class,
    )


register_subsystem_clear(_window_edge_class.cache_clear, owner="connection.edge_class")


def _keyset_edges(
    cls: type[_ConnectionT],
    rows: Iterable[object],
    columns: tuple[CursorColumn, ...],
    fingerprint: str,
    info: Info[object, object],
    kwargs: dict[str, object],
) -> list[relay.Edge[relay.Node]]:
    """Build a keyset page's edges, each cursor the row's ordering-column values.

    The cursors are minted through the canonical codec (opaque,
    authenticated-encrypted), never the row number. Edges are constructed
    directly: ``resolve_edge`` would re-encode the cursor under the edge class's
    offset ``CURSOR_PREFIX``. ``Edge`` annotates ``node`` with the GraphQL
    ``Node`` type the connection serves; the Python value is the model row the
    type resolves, so it is handed over verbatim.
    """
    edge_class = _window_edge_class(cls)
    return [
        edge_class(
            node=cast("relay.Node", object_result(cls.resolve_node, row, info=info, **kwargs)),
            cursor=encode_keyset_cursor(columns, row, fingerprint=fingerprint),
        )
        for row in rows
    ]


def _resolve_from_window(
    cls: type[_ConnectionT],
    window: _WindowedConnectionRows,
    *,
    info: Info[object, object],
    offset: int,
    limit: int | None,
    reverse: bool = False,
    want_count: bool,
    keyset_state: CursorState | None = None,
    keyset_after: str | None = None,
    **kwargs: object,
) -> _ConnectionT | None:
    """Build the Relay connection straight from the windowed prefetch rows.

    The single edge / cursor / ``pageInfo`` / ``totalCount`` derivation shared
    by the offset and keyset window branches (spec-033 Decision 5).

    Offset windows keep marker rows for otherwise ambiguous empty shapes
    (spec-033 Decision 5). A marked offset window keeps row 1 for an overshot
    ``after:`` or zero limit, so no rows means the parent has no children in
    those shapes. A marker-only list supplies the count annotation when present
    and can answer page flags without constructing edges. Offset flags match
    Strawberry's ``ListConnection`` arithmetic: ``has_previous_page = offset > 0``
    even for a childless parent, and ``has_next_page = total > offset`` when the
    count is available. A counted keyset seek keeps the absolute first row
    separately to carry the pre-seek count when no rows survive the seek.

    A page selecting ``pageInfo.hasNextPage`` but NOT ``totalCount`` is served
    count-free by the n+1 probe (``next_page_probe``) on the plain ``first: N``
    page AND the bounded forward offset page: the walker overfetched ONE sentinel
    row past the page instead of a per-partition ``COUNT(1) OVER`` scan, so
    ``hasNextPage`` is the sentinel's presence (``probe_row_seen`` from
    ``split_window_rows``) rather than ``row_number < total``. On the offset page
    the probe COMPOSES with the marker row, so the sentinel and the marker are
    both dropped from the page. This resolver reads the probe off the window's
    PHYSICAL shape - a probe-eligible window carrying no ``_dst_total_count``
    annotation was overfetched (or needs no count) - NOT off this response key's
    ``info``: same-argument aliases merge into one shared window whose shape was
    fixed at plan time from the merged selection, so a per-alias re-derivation
    would drift (an edges-only alias would keep the sentinel). The output is
    byte-identical (same edges, cursors, ``hasNextPage``; ``totalCount`` not
    selected); only the SQL cost changes. Unbounded forward pages and reversed
    ``last``-only pages serve ``hasNextPage=False`` as a CONSTANT (they end at the
    partition tail), count-free with no probe. ``split_window_rows``
    + the ``hasNextPage`` derivation here also serve the keyset-cursor
    (``Meta.cursor_field``) windows: a counted keyset seek makes
    ``_dst_row_number`` page-relative (so ``row_number < total`` does not hold)
    and takes ``hasNextPage`` from the per-partition post-seek count, a count-free
    keyset seek takes it from this same overfetch, and ``hasPreviousPage`` is
    "a cursor was supplied". A keyset window's edge cursors are minted under
    ``keyset_state``, the vocabulary the window was planned, ordered and sought
    under (``optimizer/plans.py::PlannedWindow.cursor_state``: the effective
    order's columns and fingerprint, ``optimizer/plans.py::effective_cursor_state``), so
    they are byte-identical to the root's and the per-parent pipeline's cursors
    for the same row.

    Returns ``None`` to tell the caller the window cannot be served and must
    fall back to the per-parent pipeline: a count-less window whose selection
    requests a count-derived field (the conditional-count drift guard - see the
    ``total`` read below).

    Offset windows encode the forward row number minus one, including reversed
    last-only pages. The plan uses ``_dst_row_number_reversed`` to select the tail
    and retains ``_dst_row_number`` so the absolute offset matches the per-parent
    ``ListConnection`` cursor. The edge class owns the prefix and encoding.
    Keyset windows encode values using the planned cursor state.
    """
    rows = window.rows
    # Derive the count-free ``hasNextPage`` probe from the window's PHYSICAL
    # shape, NOT this response key's selection. Same-argument aliases merge into
    # ONE shared window (spec-033 Decision 6) whose overfetch/count shape is
    # fixed at PLAN time from the MERGED (union) selection - so re-deriving the
    # probe per alias from ``info`` would drift from that shared shape: an
    # edges-only alias would keep the overfetched sentinel row, and a
    # ``hasNextPage``-only alias beside a ``totalCount`` alias would read a stale
    # flag off an un-overfetched, counted window. The ``_dst_total_count``
    # annotation's presence on the rows IS the materialized plan decision. On a
    # probe-eligible shape (the plain first page OR the bounded forward offset
    # page) its ABSENCE means the window was overfetched by the probe - or needs
    # no count at all - so ``hasNextPage`` is the sentinel's presence; a counted
    # window keeps ``row_number < total``. Reading ground truth, every alias
    # sharing the window resolves identically. ``window_range_plan`` is a pure
    # construction; the empty-``rows`` early return below never consults the probe
    # flag, so requiring ``rows`` here just avoids an inert probe request.
    #
    # LOAD-BEARING plan-time invariant: this "count-absent -> overfetched"
    # inference is sound only because the planner keeps ``FetchMode.PROBED`` and
    # ``FetchMode.COUNTED`` mutually exclusive - a count-free probe-eligible window
    # whose ``hasNextPage`` is OBSERVABLE is ALWAYS overfetched (``fetch_mode``
    # returns ``PROBED`` -> ``with_total_count=False``,
    # ``nested_planner.py::plan_connection_relation``). So count-absent here can
    # only mean overfetched OR no observer at all, never
    # observable-but-not-overfetched. A future optimization that produced a
    # count-free non-overfetched page while ``hasNextPage`` is selected would
    # under-report it - keep that invariant if the count/overfetch decision ever
    # changes. Only the physical overfetch signal (``count_absent``) is inferred
    # here. Passing it as ``next_page_probe`` lets ``window_range_plan`` honor it
    # only on a probe shape (``_is_probe_shape``, the planner's own test), so
    # ``add_marker_rows`` and the probe COMPOSE on the bounded offset page and
    # ``split_window_rows`` drops the marker (rn 1) and the sentinel together.
    count_absent = bool(rows) and getattr(rows[-1], WINDOW_TOTAL_COUNT, None) is None
    # A COUNTED keyset-seek window (a ``cursor_field`` page resolving
    # ``after:`` whose count is annotated) numbers rows PAGE-RELATIVELY (the
    # filtered running count; pre-seek rows carry 0) and keeps the abs-first
    # marker row - the plan takes the keyset semantics so the split below drops
    # the rn-0 rows and classifies markers. The count-FREE keyset seek needs
    # nothing here: its seek lives in the base WHERE, its rows number 1..N
    # natively, and ``next_page_probe=count_absent`` already covers it
    # (``window_range_plan`` drops a probe request off a non-probe shape).
    # Probe and counted-keyset cannot both fire: ``count_absent`` means the
    # annotation is missing, ``keyset_counted`` means it is present.
    keyset_seek_supplied = keyset_state is not None and is_supplied(keyset_after)
    previous = keyset_seek_supplied or offset > 0
    range_plan = window_range_plan(
        offset=offset,
        limit=limit,
        reverse=reverse,
        next_page_probe=count_absent,
        keyset_counted=bool(rows) and keyset_seek_supplied and not count_absent,
    )
    if not rows:
        # A count-free keyset seek can have an empty tail even when the
        # parent has earlier rows. The empty page has no next page. A supplied
        # keyset cursor sets the previous-page flag, just as a positive offset
        # does on an offset page.
        return _page_connection(cls, [], has_previous_page=previous, want_count=want_count)

    # Sentinel exclusion via the shared ``split_window_rows``: the window may
    # carry marker rows (ambiguous ``after:`` / ``first: 0`` / unbounded offset
    # shapes), one probe sentinel (the count-free ``hasNextPage`` overfetch), OR
    # BOTH composed on the bounded forward offset page - all dropped from the page
    # here, so cursors are untouched. ``probe_row_seen`` IS ``hasNextPage`` on the
    # probe shape (a row existed past the page); it is ``False`` for every other
    # shape. The splitter reads the range plan, so what the window PLANNED and
    # what this path CLASSIFIES cannot drift.
    page_rows, probe_row_seen = split_window_rows(rows, range_plan, row_number=WINDOW_ROW_NUMBER)
    if not page_rows:
        # Marker-only window: children exist (the marker is one) but the page
        # is empty. When the count IS annotated (``first: 0``, counted keyset,
        # or any counted overshoot), serve the true count and the pipeline's
        # flag arithmetic: ``has_next_page = total > offset`` (the overfetch
        # probe - for ``first: 0`` a row exists past the offset; for an overshot
        # ``after:`` ``total <= offset`` by construction, so it is False). A
        # keyset seek page's flags live in the value domain instead:
        # ``has_next_page`` is "any post-seek row exists" (the annotated seek
        # count - zero here by construction, since one such row would BE the
        # page), and a supplied cursor is the previous-page signal.
        total: int | None = getattr(rows[-1], WINDOW_TOTAL_COUNT, None)
        if total is None:
            # Count-free marker-only FORWARD shape (the probed offset overshoot
            # and the edges-only offset overshoot): the marker proves children
            # exist, but every one sits at or before the offset - any row with
            # ``rn > offset`` would have survived as a page row - so
            # ``total <= offset`` and ``hasNextPage`` is False by construction.
            # Serve the empty page directly (NO per-parent fallback). Only a
            # genuinely-observed ``totalCount`` with no annotation is real plan
            # drift, which cannot be answered count-free.
            if want_count:
                return None
            return _page_connection(cls, [], has_previous_page=previous)
        if keyset_seek_supplied:
            has_next_page = bool(getattr(rows[-1], WINDOW_KEYSET_SEEK_COUNT, 0))
        else:
            has_next_page = total > offset
        return _page_connection(
            cls,
            [],
            has_previous_page=previous,
            has_next_page=has_next_page,
            want_count=want_count,
            total=total,
        )
    # The count is annotated CONDITIONALLY (spec-033 Decision 4) - and NOT AT
    # ALL for the count-free ``hasNextPage`` probe. A count-less row with a count
    # observer requested that the probe does NOT serve means the plan-time
    # predicate and this resolve-time read have DRIFTED (they share the
    # selection walk in ``optimizer/selections.py``, so by construction this is
    # unreachable until they diverge) - fall back per-parent rather than serve a
    # wrong flag/count, checked BEFORE any edge is built so the fallback
    # discards no work. On the probe path the missing count is EXPECTED
    # (``hasNextPage`` comes from ``probe_row_seen``, ``totalCount`` is not
    # selected); without any observer the missing count is inert (the
    # ``has_next_page`` below is never serialized).
    last_row = page_rows[-1]
    total = getattr(last_row, WINDOW_TOTAL_COUNT, None)
    # Drift guard: a count-less page whose selection needs a count-derived answer
    # the window does not carry has DRIFTED and falls back per-parent. The
    # ``want_count`` clause is NEVER exempt (count-absent + ``totalCount`` is
    # always genuine drift). The ``hasNextPage`` clause is exempt for the probe
    # (``probe_row_seen`` answers it) AND for the constant-False shapes (an
    # unbounded forward page ends at the partition tail; a reversed ``last``-only
    # page is the partition tail) - those serve ``hasNextPage=False`` soundly with
    # no count, which the non-empty ``has_next_page`` below yields for free. The
    # shape half of that exemption DELEGATES to the shared
    # ``range_plan.constant_false_shape`` predicate (the SHAPE half of
    # ``FetchMode.CONSTANT_FALSE``) rather than re-spelling ``limit is None or
    # reverse``; only the physical ``total is None`` signal is read here.
    if total is None and (
        want_count
        or (
            not range_plan.next_page_probe
            and not range_plan.constant_false_shape
            and _connection_field_requested(info, connection_has_next_page_selected)
        )
    ):
        return None
    if (
        keyset_seek_supplied
        and total is not None
        and getattr(last_row, WINDOW_KEYSET_SEEK_COUNT, None) is None
        and _connection_field_requested(info, connection_has_next_page_selected)
    ):
        # The counted keyset drift guard, mirroring the count guard above: a
        # counted seek page whose ``hasNextPage`` is observable must carry the
        # post-seek count its flag reads from - fall back per-parent rather
        # than serve a page-relative-vs-pre-seek comparison.
        return None
    if keyset_state is not None:
        edges = _keyset_edges(
            cls,
            page_rows,
            keyset_state.columns,
            keyset_state.fingerprint,
            info,
            kwargs,
        )
    else:
        edge_class = _window_edge_class(cls)
        # The row stands for its Node type, as in ``_keyset_edges``.
        edges = [
            edge_class.resolve_edge(
                cast("relay.Node", object_result(cls.resolve_node, node, info=info, **kwargs)),
                cursor=require_instance(read_attr(node, WINDOW_ROW_NUMBER), int) - 1,
            )
            for node in page_rows
        ]
    # Row numbers are forward and the rows are forward-ordered, so the page
    # flags are the upstream forward-window comparisons against the partition's
    # total count (``resolve_optimized_connection_by_prefetch``): a previous page
    # exists when the first row is past row 1; a next page exists when the last
    # row is short of the total, OR - on the count-free probe path - when the
    # overfetch sentinel was present. These hold for the reversed ``last``-only
    # window too because its row numbers stay forward (``last: 2`` of 5 -> rows
    # 4, 5 -> hasPrevious True, hasNext False - matching the pipeline).
    #
    # Keyset seek pages fork BOTH flags into the value domain: the row numbers
    # are page-relative (1..N), so ``first_rn > 1`` can never fire - a supplied
    # cursor IS the previous-page signal - and ``rn < total`` compares
    # page-relative to pre-seek, so the counted shape reads the annotated
    # POST-SEEK count instead (missing annotation = plan drift: fall back
    # rather than serve a wrong flag).
    first_rn = require_instance(read_attr(page_rows[0], WINDOW_ROW_NUMBER), int)
    if range_plan.next_page_probe:
        has_next_page = probe_row_seen
    else:
        # With no probe or count, the guard above permits an unobserved flag
        # or a window that reaches the partition tail and can answer false.
        seek = getattr(last_row, WINDOW_KEYSET_SEEK_COUNT, None) if keyset_seek_supplied else total
        has_next_page = seek is not None and getattr(last_row, WINDOW_ROW_NUMBER) < seek
    return _page_connection(
        cls,
        edges,
        has_previous_page=keyset_seek_supplied or first_rn > 1,
        has_next_page=has_next_page,
        want_count=want_count,
        total=total,
    )


async def _resolve_awaited_source(
    source: Awaitable[object],
    resolve: Callable[[object], AwaitableOrValue[_ConnectionT]],
) -> _ConnectionT:
    """Await a connection source once, then hand the value to ``resolve`` and complete it.

    The one completion step both awaitable sources share: the pipeline coroutine a
    sync-shaped resolver returns under the asynchronous executor
    (``DjangoConnection.resolve_connection``) and the one the windowed fallback
    recovers (``_consume_window``). ``resolve`` answers an awaitable for an
    async-iterable source (Strawberry's own ``ListConnection`` and the count step
    do), so its result is awaited when it is one.
    """
    return await await_maybe(resolve(await source))


def _consume_window(
    cls: type[_ConnectionT],
    nodes: object,
    *,
    info: Info[object, object],
    before: str | None,
    after: str | None,
    first: int | None,
    last: int | None,
    max_results: int,
    want_count: bool,
    **kwargs: object,
) -> AwaitableOrValue[_ConnectionT]:
    """Detect the windowed-row wrapper and either fast-path it or fall back.

    Offset windows derive bounds with Strawberry's slice metadata.
    Keyset windows use forward bounds from the keyset helper. Both apply the
    same page-size cap as the planner and compare their derived bounds with
    ``_WindowedConnectionRows.planned`` (spec-033 Decision 4 / Decision 5).
    A usable window builds the page from ``_resolve_from_window``, including
    marker-only empty pages.

    An unwindowable offset wrapper propagates the bounds error. An unwindowable
    keyset wrapper recovers the per-parent source. Missing or mismatched planned
    bounds, a missing keyset cursor state, and missing required annotations also
    use that source. Non-wrapper sources and recovered per-parent sources enter
    the same ``_consume_fallback`` path with the pagination arguments.
    """
    fallback = functools.partial(
        _consume_fallback,
        cls,
        info=info,
        before=before,
        after=after,
        first=first,
        last=last,
        max_results=max_results,
        want_count=want_count,
        **kwargs,
    )
    if isinstance(nodes, _WindowedConnectionRows):
        # Derive the window through the SHARED contract the walker planned with
        # (``utils/connections.py::derive_connection_window_bounds`` - or its
        # keyset twin when the node type declares ``Meta.cursor_field``, since a
        # value cursor cannot pass through the offset ``SliceMetadata`` engine:
        # the bounds derivation FORKS AT THE CURSOR VOCABULARY), so the
        # resolve-time window matches the plan-time one by construction (the
        # cursor-parity invariant). Resolver arguments are already coerced by
        # Strawberry, so an invalid argument's ``PaginationArgumentError``
        # propagates as the field's own error (the walker, by contrast, catches
        # it to leave the selection unplanned).
        keyset_mode = cls._dst_keyset_state is not None
        # A keyset window mints under the vocabulary it was PLANNED with (the
        # effective order's columns and fingerprint, published beside the plan
        # and carried on the wrapper), never the class's declared one: a target
        # ``get_queryset`` / manager order makes the two differ, and a cursor
        # minted under one would seek wrongly under the other. No published
        # vocabulary -> the window is unservable; the per-parent pipeline runs.
        planned = nodes.planned
        keyset_state = planned.cursor_state if keyset_mode and planned is not None else None
        derive_bounds = (
            derive_keyset_window_bounds
            if keyset_mode
            else functools.partial(
                derive_connection_window_bounds,
                prefix=_window_edge_class(cls).CURSOR_PREFIX,
            )
        )
        bounds: ConnectionWindowBounds | None = None
        if not keyset_mode or keyset_state is not None:
            try:
                bounds = derive_bounds(
                    info,
                    before=before,
                    after=after,
                    first=first,
                    last=last,
                    max_results=max_results,
                )
            except UnwindowableConnection:
                # Offset: the walker never plans this shape, so a leaked wrapper
                # is a real pagination error - let it propagate. Keyset: a
                # backward shape over a windowed wrapper is defensive-only -
                # recover the per-parent queryset and let the keyset slicer
                # resolve it.
                if not keyset_mode:
                    raise
        # The window serves only the page it was fetched for: bounds derived
        # here that differ from the planned ones (or no published plan at all)
        # mean its rows belong to another page, so the per-parent pipeline runs.
        built = (
            None
            if bounds is None or planned is None or bounds != planned.bounds
            else _resolve_from_window(
                cls,
                nodes,
                info=info,
                offset=bounds.offset,
                limit=bounds.limit,
                reverse=bounds.reverse,
                want_count=want_count,
                keyset_state=keyset_state,
                keyset_after=(after if keyset_state is not None and is_supplied(after) else None),
                **kwargs,
            )
        )
        if built is not None:
            return built
        # Unservable window (planned-bounds drift, the conditional-count drift
        # guard, or a keyset window with no published vocabulary): recover the per-parent
        # queryset and run the shipped pipeline so the results stay
        # byte-identical. The pipeline picks its coloring per call, so under
        # the asynchronous executor the recovery is its coroutine.
        nodes = nodes.fallback()
        if is_awaitable(nodes):
            return _resolve_awaited_source(nodes, fallback)
    return fallback(nodes)


def _resolve_last_page(
    cls: type[_ConnectionT],
    page: Callable[[str], AwaitableOrValue[_ConnectionT]],
    nodes: models.QuerySet[models.Model, object],
    *,
    prefix: str,
    start: int,
    last: int,
    want_count: bool,
) -> AwaitableOrValue[_ConnectionT]:
    """Serve an offset ``last`` page with no ``before`` from a counted queryset.

    Without an end bound ``ListConnection`` fetches every row from ``start`` on to keep
    the final ``last``. The count is that bound: ``page`` slices with it as the
    ``before`` cursor, so the database returns the page's rows alone, under the same
    cursors. The engine then answers ``hasPreviousPage`` for the bounded slice (any row
    before it), so the flag is set to what the unbounded page reports: whether ``last``
    trimmed a row at or past ``start``. A selected ``totalCount`` is the same count.

    Django drops the ordering before it counts, so an order joining a to-many relation
    returns more rows than ``count()`` says. The engine's overfetched row
    (``hasNextPage``) or a ``start`` past the count shows it, and the page is cut again
    at the count of the ordered rows, which a sliced queryset keeps. ``totalCount``
    stays ``count()``, the value every other page of the connection reports.
    """
    ordered_rows = nodes.all()[: sys.maxsize]

    def _short(conn: _ConnectionT, total: int) -> bool:
        return conn.page_info.has_next_page or start > total

    def _finish(conn: _ConnectionT, total: int, end: int) -> _ConnectionT:
        conn.page_info.has_previous_page = end - start > last
        if want_count:
            setattr(conn, _TOTAL_COUNT_ATTR, total)
        return conn

    if async_execution():

        async def _resolve_async() -> _ConnectionT:
            total = end = await nodes.acount()
            conn = await await_maybe(page(to_base64(prefix, end)))
            if _short(conn, total):
                end = await ordered_rows.acount()
                conn = await await_maybe(page(to_base64(prefix, end)))
            return _finish(conn, total, end)

        return _resolve_async()

    total = end = nodes.count()
    # The synchronous executor's page is never awaitable.
    conn = require_instance(page(to_base64(prefix, end)), cls)
    if _short(conn, total):
        end = ordered_rows.count()
        conn = require_instance(page(to_base64(prefix, end)), cls)
    return _finish(conn, total, end)


def _consume_fallback(
    cls: type[_ConnectionT],
    nodes: object,
    *,
    info: Info[object, object],
    before: str | None,
    after: str | None,
    first: int | None,
    last: int | None,
    max_results: int,
    want_count: bool,
    **kwargs: object,
) -> AwaitableOrValue[_ConnectionT]:
    """Run the non-window keyset-or-offset path over a connection source.

    The one dispatch tail a non-wrapper source and the unservable-window
    recovery share: a KEYSET connection routes to the
    framework's codec-aware slicer (``ListConnection`` can neither decode a
    value cursor nor mint one, so this is also what keeps fallback cursor
    bytes identical to every windowed path's); an ordinary offset source
    reuses ``ListConnection`` slicing - no second offset-slice implementation
    - and the ``totalCount`` variant attaches the count when ``want_count``.
    Both slicers receive ``first`` / ``last`` through
    ``utils/connections.py::page_arguments``, so every page is bounded by the
    already-clamped ``max_results`` and ``last: 0`` is the ``first: 0`` page.
    An offset page's arguments pass
    ``utils/connections.py::offset_engine_arguments`` first, the validator and
    page-end bound the window derivation runs, so whatever the source shape
    (``QuerySet``, list, tuple, generator, sync or async) an invalid cursor or
    page size is the same ``PaginationArgumentError``, a negative or
    non-canonical cursor is never a slice position, and a page reaching past the
    largest index is the same past-the-end page the window serves.
    A page selecting neither ``edges`` nor ``pageInfo`` (``_page_requested``) is
    served empty before ``ListConnection`` slices, on both transports.
    A ``QuerySet`` page asking ``last`` with no ``before`` is counted first
    (``_resolve_last_page``), so it fetches the page's rows, not every row.
    ``ListConnection`` is then called with no ``try`` around it: once the
    arguments are valid, whatever it raises comes from the consumer's
    source or from row hydration, and travels as that exception for the error
    policy to classify, never re-raised as client-facing text.
    ``super(DjangoConnection, cls)`` reaches ``ListConnection`` even for a
    generated ``<TypeName>Connection`` subclass (the spec-032 concrete-class
    pin): the package override already ran the guard and window probe.
    """
    # Read before ``page_arguments`` fills a default ``first``: a ``before`` cursor answers a
    # keyset page's ``hasNextPage`` only where no client ``first`` bounds it.
    first_supplied = is_supplied(first)
    # The page carries the same ``first`` / ``last`` the window derivations
    # hand their engines, so no slicer serves a wider page than a planned
    # window would.
    first, last = page_arguments(first, last, cap=max_results)
    keyset_state = cls._dst_keyset_state
    if keyset_state is not None:
        return _resolve_keyset_connection(
            cls,
            nodes,
            info=info,
            want_count=want_count,
            state=keyset_state,
            first_supplied=first_supplied,
            before=before,
            after=after,
            first=first,
            last=last,
            max_results=max_results,
            **kwargs,
        )
    # Validated here, synchronously and for every offset source, because before
    # strawberry-graphql 0.343.2 ``ListConnection`` decodes the cursors with
    # ``int()`` alone and an async-iterable source (a ``QuerySet`` from an async
    # resolver) slices inside the coroutine it returns.
    prefix = _window_edge_class(cls).CURSOR_PREFIX
    before, after, first = offset_engine_arguments(
        before=before,
        after=after,
        first=first,
        last=last,
        cap=max_results,
        prefix=prefix,
        info=info,
    )
    if not _page_requested(info):
        # ``ListConnection``'s own empty page, served before it slices: its async branch never
        # asks the page check, so it would fetch rows a count-only or typename-only page skips.
        empty = _page_connection(cls, [])
        if isinstance(nodes, AsyncIterable) and operation_is_async():
            return _attach_count_async(empty, nodes, want_count=want_count)
        return _attach_count_sync(empty, nodes, want_count=want_count)

    # The cast states the source as ``ListConnection`` takes it.
    source = cast("NodeIterableType[relay.Node]", nodes)

    def _page(before: str | None) -> AwaitableOrValue[_ConnectionT]:
        return super(DjangoConnection, cls).resolve_connection(
            source,
            info=info,
            before=before,
            after=after,
            first=first,
            last=last,
            max_results=max_results,
            **kwargs,
        )

    if isinstance(last, int) and not before and is_queryset(nodes):
        position = decode_offset_cursor(after, argument="after", prefix=prefix, info=info)
        return _resolve_last_page(
            cls,
            _page,
            nodes,
            prefix=prefix,
            start=0 if position is None else position + 1,
            last=last,
            want_count=want_count,
        )
    conn = _page(before)
    if inspect.isawaitable(conn):
        return _attach_count_async(conn, nodes, want_count=want_count)
    return _attach_count_sync(conn, nodes, want_count=want_count)


def _keyset_order_state(
    state: CursorState,
    queryset: models.QuerySet[_ModelT, _RowT],
) -> tuple[tuple[CursorColumn, ...], str, models.QuerySet[_ModelT, _RowT]]:
    """Resolve the ROOT slicing state for a keyset queryset's effective order.

    The resolve-time caller of ``plans.py::effective_cursor_state`` - the one
    derivation the plan-time nested window also runs - over the order
    ``_finalize_queryset`` left on the queryset (a hook's ``extra(order_by=...)``
    ordering and ``.reverse()`` already materialized there as explicit terms
    under the forward flag, so the raw ``query.order_by`` read below is the
    compiled order): the declared
    ``Meta.cursor_field`` when no ``orderBy:`` / ``get_queryset`` order won
    (also the defensive no-order shape, which is ordered by it here), else the
    per-order columns and fingerprint of THAT order. An order a value cursor
    cannot anchor raises the shared keyset ``GraphQLError``.

    Also applies the related-path annotations and extends the queryset's
    ``.only()`` projection with the LOCAL cursor columns (the mint reads their
    attnames off the page rows) - related-path values ride their annotations.
    """
    effective = tuple(queryset.query.order_by)
    if not effective:
        queryset = queryset.order_by(*state.cursor_field)
    resolved, annotations = effective_cursor_state(state, effective)
    if annotations:
        queryset = queryset.annotate(**annotations)
    queryset = apply_projection(queryset, local_cursor_attnames(resolved), introduce=False)
    return resolved.columns, resolved.fingerprint, queryset


def _resolve_keyset_connection(
    cls: type[_ConnectionT],
    nodes: object,
    *,
    info: Info[object, object],
    want_count: bool,
    state: CursorState,
    first_supplied: bool,
    before: str | None = None,
    after: str | None = None,
    first: int | None = None,
    last: int | None = None,
    max_results: int | None = None,
    **kwargs: object,
) -> AwaitableOrValue[_ConnectionT]:
    """Slice a KEYSET (``Meta.cursor_field``) connection as the framework-owned slicer.

    Serves every non-window keyset path - root connections AND the
    per-parent fallback pipeline - through the one canonical codec, so a
    cursor minted anywhere replays everywhere (the cross-strategy parity
    invariant). Strawberry's ``ListConnection`` is never reached for a
    keyset connection: it speaks only the offset vocabulary (its edge
    class's ``CURSOR_PREFIX``).

    The Relay pagination algorithm, in the value domain:

    1. Resolve the effective-order cursor columns (``_keyset_order_state``);
       capture the PRE-seek queryset as the ``totalCount`` source (Relay's
       "count of the pre-pagination set" - the seek IS pagination).
    2. Apply the ``after:`` / ``before:`` seeks (they compose). The queryset
       arriving here is ALREADY visibility-scoped (the pipeline ran
       ``get_queryset`` / cascade permissions / filters first), so the
       decode filter inherits the viewer's visibility by construction - a
       cursor minted under one viewer replays under another without leaking
       rows (the permission-aware-decode contract).
    3. Fetch page+1: forward for ``first`` (or the ``relay_max_results`` cap
       when neither bound is given - ``ListConnection`` parity), through the
       REVERSED order for ``last``-only (restored to forward order in
       memory). The overfetch answers the flag in the page's direction; a
       supplied cursor answers under Relay's MAY rule, ``after``
       ``hasPreviousPage`` on a forward page and ``before`` ``hasNextPage`` on
       a page with no ``first``. So a ``first`` page's ``hasNextPage`` and a
       backward page's ``hasPreviousPage`` read the overfetch alone, as Relay's
       HasNextPage / HasPreviousPage do. ``first_supplied`` is whether the
       client sent ``first``, which ``page_arguments`` has already defaulted.

    Sync/async dispatch mirrors ``ListConnection.resolve_connection``: the
    queryset is async-iterable, so under async execution the page iterates
    with the async engine and counts via ``acount``; otherwise the sync path
    materializes it in the resolver's context.
    """
    if not isinstance(nodes, models.QuerySet):
        raise keyset_contract_error(
            "seek and mint from database rows; the connection resolver must "
            "return a QuerySet (or a Manager), not a plain iterable.",
        )
    # Model rows are not checked; a consumer-returned QuerySet's rows stay ``object``.
    source: models.QuerySet[models.Model, object] = nodes
    _guard_source_not_pre_sliced(source, info)
    columns, fingerprint, queryset = _keyset_order_state(state, source)
    count_source = queryset
    after_supplied = is_supplied(after)
    next_from_cursor = is_supplied(before) and not first_supplied
    for argument, value, flip in (("after", after, False), ("before", before, True)):
        if is_supplied(value):
            cursor = decode_keyset_cursor(
                value,
                columns,
                fingerprint=fingerprint,
                argument=argument,
                info=info,
            )
            queryset = queryset.filter(KeysetSeek(columns=columns, cursor=cursor, flip=flip).q())
    cap = resolve_relay_max_results(info, max_results)
    # SliceMetadata-parity bound check (shared with derive_keyset_window_bounds)
    # so a keyset connection's pagination errors do not fork from the offset
    # vocabulary or from the windowed keyset path. The slicer also validates
    # ``last`` because it serves backward pages; the window helper only sees
    # forward shapes (backward raises UnwindowableConnection upstream).
    for argument, value in (("first", first), ("last", last)):
        assert_relay_pagination_bound(argument, value, cap=cap, info=info)
    backward = is_backward_shape(first, last)
    # ``_consume_fallback``'s ``page_arguments`` bounds every page with an ``int``:
    # ``last`` on a backward page, ``first`` on every other.
    page_size = require_instance(last if backward else first, int)
    fetch_queryset = queryset.reverse() if backward else queryset
    # Materialized keyset pages overfetch one sentinel for the data-driven
    # flag: next page for forward iteration, previous page for backward.
    fetch_limit = page_size + NEXT_PAGE_PROBE_ROWS

    if not _page_requested(info):
        # ``ListConnection`` parity: nothing under ``edges`` / ``pageInfo``
        # is selected, so no row is fetched and the placeholder flags are
        # inert. ``totalCount`` is its own sibling selection and still
        # counts when requested. Upstream's wire-name check is not asked: it
        # misses renamed fields (see ``_page_requested``).
        empty = _page_connection(cls, [])
        # ``nodes`` was proven a QuerySet above, which is always async-iterable, so the
        # async arm is decided by the execution mode alone.
        if want_count and async_execution():
            return _attach_count_async(empty, count_source, want_count=True)
        return _attach_count_sync(empty, count_source, want_count=want_count)

    def _build(rows: list[object], total: int | None) -> _ConnectionT:
        overfetched = len(rows) == fetch_limit
        page_rows = rows[:page_size]
        if backward:
            page_rows.reverse()
        return _page_connection(
            cls,
            _keyset_edges(cls, page_rows, columns, fingerprint, info, kwargs),
            has_previous_page=overfetched if backward else after_supplied,
            has_next_page=(not backward and overfetched) or next_from_cursor,
            want_count=want_count,
            total=total,
        )

    # ``nodes`` was proven a QuerySet above, which is always async-iterable, so the
    # async arm is decided by the execution mode alone.
    if async_execution():

        async def _resolve_async() -> _ConnectionT:
            source = fetch_queryset[:fetch_limit]
            rows = [row async for row in source]
            total = await count_source.acount() if want_count else None
            return _build(rows, total)

        return _resolve_async()

    return _build(list(fetch_queryset[:fetch_limit]), count_source.count() if want_count else None)


def _connection_field_requested(info: Info[object, object], selected: _SelectionPredicate) -> bool:
    """Whether any direct connection selection matches ``selected``.

    One ``any(...)`` walk so ``totalCount`` and ``hasNextPage`` resolve-time
    observers cannot drift in how they iterate the selections. They read
    ``optimizer/selections.py::ast_to_converted_selections`` over the resolver's
    own field nodes, the converted selections that carry each field's Python
    name, so the observers match the connection's fields by the names they were
    declared under whatever wire names the schema publishes (``totalCount`` by
    default, ``total_count`` under ``auto_camel_case=False``, anything a
    ``NameConverter`` answers).

    The predicates are the per-selection primitives
    ``optimizer/selections.py::connection_total_count_selected`` and
    ``optimizer/selections.py::connection_has_next_page_selected``, the SAME
    implementations the plan-time ``nested_planner.py::plan_connection_relation``
    uses, so resolve-time detection cannot drift from the plan. They recurse only
    THROUGH fragment wrappers and never into a regular field's selections (unlike
    strawberry-django's ``_should_optimize_total_count``): a node-level
    ``totalCount`` inside ``edges { node { ... } }`` must not make the OUTER
    connection count (a spurious ``COUNT`` and, on a non-queryset source, a spurious
    spec-030 Decision 7 guard raise).
    """
    raw_info = _raw_resolve_info(info)
    selections = ast_to_converted_selections(raw_info, raw_info.field_nodes)
    return any(selected(field) for field in selections)


def _page_requested(info: Info[object, object]) -> bool:
    """Return whether the query selects the connection's ``edges`` or ``pageInfo``.

    Searched at any depth below the field ``info`` resolves, as Strawberry's
    ``strawberry/relay/utils.py::should_resolve_list_connection_edges`` searches,
    so a ``ListConnection.resolve_connection`` a parent field's resolver calls
    with its own ``info`` still finds the page selected a level or more down.
    Each level is matched by Python name through the shared per-selection
    primitive ``optimizer/selections.py::connection_page_selected``, so the
    answer holds under any wire names the schema publishes. Strawberry's check
    matches the wire names ``edges`` / ``pageInfo`` and answers ``False`` when a
    ``NameConverter`` respells each one the query selects (``page_info`` alone
    under ``auto_camel_case=False``), which serves an empty page with
    ``hasNextPage: false``; before strawberry-graphql 0.343.3 it also matches a
    fragment spread named ``edges``. The
    keyset page, the offset page's early empty page in ``_consume_fallback`` and
    the offset check ``_strawberry_patches.py::_edges_requested`` stands in for
    therefore ask this alone.
    """
    raw_info = _raw_resolve_info(info)
    pending: list[ConvertedSelection] = [
        *ast_to_converted_selections(raw_info, raw_info.field_nodes),
    ]
    while pending:
        selection = pending.pop()
        if connection_page_selected(selection):
            return True
        children: Sequence[ConvertedSelection] = getattr(selection, "selections", None) or []
        pending.extend(included_field_selections(children))
    return False


#: ``ListConnection``'s own definition, whose name and description ``DjangoConnection``
#: publishes under.
_LIST_CONNECTION_DEFINITION = get_object_definition(relay.ListConnection, strict=True)


# Strawberry refuses a schema type whose definition is only inherited
# (``strawberry/types/base.py::check_is_not_undecorated_subclass``), and a consumer's
# ``DjangoConnection[ItemType]`` annotation is resolved as one. Strawberry's own
# ``strawberry.type`` gives the base its definition, under ``ListConnection``'s name and
# description, so every connection the schema publishes keeps its SDL.
@strawberry.type(
    name=_LIST_CONNECTION_DEFINITION.name,
    description=_LIST_CONNECTION_DEFINITION.description,
)
# basedpyright: a ``Meta.interfaces`` node type becomes a ``relay.Node`` only at run time, so the
# package's ``NodeType`` stays unbounded; it rejects the unbounded ``NodeType`` against
# ``ListConnection``'s ``Node`` bound.
class DjangoConnection(relay.ListConnection[NodeType], Generic[NodeType]):  # pyright: ignore[reportInvalidTypeArguments]
    """Generic Relay connection base owning package pagination dispatch.

    Adds the spec-030 Decision 3 ``first`` + ``last`` guard, consumes optimized nested
    windows, and dispatches ``Meta.cursor_field`` sources to the framework-owned
    keyset slicer. Ordinary non-window offset sources still delegate cursor
    encoding, ``pageInfo``, edge wrapping, and slicing to
    ``strawberry.relay.ListConnection``. The base carries no ``total_count``
    field; that is the opt-in ``<TypeName>Connection`` variant's job (Decision 4).
    """

    # The ONE axis on which the opted ``totalCount`` variant differs from the
    # bare one at resolve time. Expressed as class DATA rather than as a second
    # ``resolve_connection`` override so the upstream-pinned signature and
    # the whole dispatch body are spelled exactly once: a generated variant that
    # re-declared the method could drift from this one (or from
    # ``ListConnection``'s signature) silently. ``ClassVar`` keeps it out of the
    # dataclass field set, so ``strawberry.type`` never surfaces it in the SDL.
    _resolves_total_count: ClassVar[bool] = False

    # The keyset vocabulary a declared ``Meta.cursor_field`` fixes for every
    # connection over the node type: ``_generate_connection_class`` derives it
    # from the field's ONE captured definition, so the cursors a request mints
    # and decodes are the ones the class was built with; nothing reads the node
    # type at resolve time. A page ordered otherwise derives its own from it
    # (``_keyset_order_state``; a planned window carries the one it was built
    # under on ``_WindowedConnectionRows.planned``). ``None`` is offset mode.
    _dst_keyset_state: ClassVar[CursorState | None] = None

    @classmethod
    @override
    def resolve_connection(
        cls,
        nodes: NodeIterableType[NodeType] | _WindowedConnectionRows,
        *,
        info: Info[object, object],
        before: str | None = None,
        after: str | None = None,
        first: int | None = None,
        last: int | None = None,
        max_results: int | None = None,
        **kwargs: object,
    ) -> AwaitableOrValue[Self]:
        """Guard pagination, consume optimized windows, then dispatch by cursor mode.

        The fast path (spec-033 Decision 5): after the guard and before Strawberry's list
        slicing, detect the internal ``_WindowedConnectionRows`` wrapper the
        synthesized relation-connection resolver returns when the walker's
        windowed prefetch fired, and build the Relay object straight from the
        row-number, conditional-count, keyset-seek, or probe annotations - one
        window query for every parent's page, zero per-parent queries, empty
        ``first: 0`` and overshot ``after:`` pages included.
        Non-window keyset sources use the package's codec-aware slicer;
        only ordinary offset sources fall through to ``ListConnection``.
        Correctness never depends on a plan having fired.

        The page-size clamp runs first. Supplying both ``first`` and ``last``
        raises ``PaginationArgumentError`` before the deadline check.
        Individual sizes and cursors are validated downstream. Only a connection
        type with ``totalCount`` checks the selection for that field, after the
        guard and deadline. The window branch then runs before the
        count work, so the ``_WindowedConnectionRows`` marker - which is NOT a
        queryset - is treated as an annotated optimized source: ``totalCount`` is
        read from ``_dst_total_count`` inside ``_resolve_from_window`` rather than
        counted, bypassing ``_guard_total_count_countable`` / ``.count()`` entirely
        (spec-033 Decision 5). Marker rows directly serve planned ``limit == 0`` /
        overshot-``offset`` pages; only unservable wrappers recover through
        ``_consume_fallback``. Pins:
        ``test_fast_path_total_count_from_annotation_no_query`` /
        ``test_fast_path_ambiguous_empty_served_from_marker_row`` /
        ``test_fast_path_last_zero_serves_the_first_zero_page``.

        An awaitable ``nodes`` is completed first, exactly as
        ``ConnectionExtension.resolve_async`` completes an ``async def``
        resolver's return before calling this method: Strawberry's sync
        ``ConnectionExtension.resolve`` hands a sync resolver's return over
        unawaited and returns whatever this method returns, and the asynchronous
        executor completes that coroutine. That is how the sync-shaped resolvers
        dispatch per call (``_pipeline_for_executor``, ``_relation_pipeline``):
        under the asynchronous executor they return a coroutine that runs
        ``_pipeline_async``, and every check below then runs on the pipeline's
        result in the same order an ``async def`` resolver's result meets them.
        """
        if is_awaitable(nodes):
            return _resolve_awaited_source(
                nodes,
                functools.partial(
                    cls.resolve_connection,
                    info=info,
                    before=before,
                    after=after,
                    first=first,
                    last=last,
                    max_results=max_results,
                    **kwargs,
                ),
            )
        # The request's ``ResourcePolicy.max_page_size`` is a CEILING over the
        # field's / schema's own ``relay_max_results`` (spec-047 Decision 7). Resolving it
        # once here, before any window or slicing path reads it, is what stops a
        # client from asking a root connection for a page wider than the policy -
        # the downstream paths all receive the already-clamped integer.
        max_results = resolve_relay_max_results(info, max_results)
        guard_first_and_last(first, last, info=info)
        # The cooperative deadline (spec-047 Decision 9), at the one seam every connection
        # shape passes through: a connection is about to slice, count, or window
        # a queryset, which is the last point before this field hands work to the
        # database. Supplying both ``first`` and ``last`` raises before this check.
        check_deadline(info)
        return _consume_window(
            cls,
            nodes,
            info=info,
            before=before,
            after=after,
            first=first,
            last=last,
            max_results=max_results,
            # ``and`` short-circuits: the bare shape never calls the selection
            # walk at all, and the opted shape only reaches it here, past the
            # guard.
            want_count=cls._resolves_total_count
            and _connection_field_requested(info, connection_total_count_selected),
            **kwargs,
        )


# The per-target generated-connection-class cache. Cleared by ``registry.clear()``
# (the documented test-only registry reset; production never reloads the schema) so a
# registry-clearing test or fixture also drops the generated ``<TypeName>Connection``
# classes.
_connection_type_cache: dict[
    type[DjangoType],
    type[DjangoConnection[DjangoType]],
] = {}
register_subsystem_clear(_connection_type_cache.clear, owner="connection.type_cache")


def _generate_connection_class(
    target_type: type[_DjangoTypeT],
    definition: DjangoTypeDefinition,
    populate: Callable[[dict[str, object]], None] | None = None,
    *,
    description: str | None = None,
) -> type[DjangoConnection[_DjangoTypeT]]:
    """Generate a concrete ``<TypeName>Connection`` subclass of ``DjangoConnection[target_type]``.

    The single-sited generation tail shared by both ``_connection_type_for``
    branches: ``populate`` (when given) fills the class namespace (the
    ``totalCount`` variant's members); ``description`` is forwarded to
    ``strawberry.type`` (the bare variant passes the parent's SDL description;
    the opted variant ships description-less).

    Name the generated connection from the node type's canonical GraphQL type
    name (``graphql_type_name`` - ``Meta.name`` when set, else the Python
    ``__name__``), NOT the raw Python ``__name__``. Two DjangoType classes may
    share a Python ``__name__`` while declaring distinct ``Meta.name`` values;
    naming from ``__name__`` would generate two connection classes with the
    SAME SDL type name, which Strawberry collapses into one - cross-wiring the
    two fields' ``edges`` / node types.
    ``graphql_type_name`` is the same surface-name source the finalizer and the
    filter / order input types derive from. The name is pinned with ``name=``:
    Strawberry re-cases a class ``__name__`` that carries an underscore, so an
    unpinned ``Meta.name = "Cat_Node"`` would publish ``CatNodeconnection``.

    Two targets may still share a ``graphql_type_name`` (a ``BranchType`` in each of two
    apps). Strawberry merges two classes of one module and qualname as one type, so
    each further connection of one name takes its own qualname (``BranchTypeConnection[1]``)
    and a schema serving both is refused with ``DuplicatedTypeName``; two schemas may each
    serve one.

    ``definition`` is the caller's captured read, never a fresh one: the name
    this class is generated under and the sidecar arguments the field publishes
    beside it come from the same object, so a stateful target cannot answer a
    second read with a different surface name.
    """

    def _populate(namespace: dict[str, object]) -> None:
        # The keyset vocabulary is FIXED HERE, from the captured definition,
        # not derived at first resolve from the target class: the cursors a
        # connection mints and the ones it decodes are the ones the class was
        # generated with.
        namespace["_dst_keyset_state"] = declared_cursor_state_for_definition(definition)
        if populate is not None:
            populate(namespace)

    name = f"{definition.graphql_type_name}Connection"
    generated = types.new_class(name, (DjangoConnection[target_type],), exec_body=_populate)
    taken = {held.__qualname__ for held in _connection_type_cache.values()}
    generated.__qualname__ = next(
        qualname
        for index in itertools.count()
        if (qualname := f"{name}[{index}]" if index else name) not in taken
    )
    return strawberry.type(generated, name=name, description=description)


def _build_total_count_connection(
    target_type: type[_DjangoTypeT],
    definition: DjangoTypeDefinition,
) -> type[DjangoConnection[_DjangoTypeT]]:
    """Generate the concrete ``<TypeName>Connection`` carrying ``totalCount``.

    The generated class subclasses ``DjangoConnection[target_type]`` (so it
    inherits the ``first`` + ``last`` guard AND the whole resolve dispatch),
    declares a ``total_count`` field whose resolver reads a private instance
    attribute, and flips ``_resolves_total_count`` so the inherited
    ``resolve_connection`` attaches the post-filter pre-slice count ONLY when
    ``totalCount`` is in the selection set. Optimized windows read the count
    annotation, keyset pages count through the framework slicer, and ordinary
    non-window offset querysets use sync ``.count()`` / async ``.acount()`` before
    or after delegating slicing to the base (spec-030 Decision 4).
    """

    def _total_count(self: object) -> int:
        # The field renders ``Int!`` (the ``__annotations__`` below win for the
        # SDL); ``-> int`` is the honest return type because the count path is
        # QuerySet-only (the connection field's spec-030 Decision 7 rule raises a ``GraphQLError``
        # before a non-queryset return can reach ``totalCount``). The attribute
        # is always set by ``resolve_connection`` when the field is selected
        # over a queryset source.
        return require_instance(read_attr(self, _TOTAL_COUNT_ATTR), int)

    total_count = strawberry.field(
        resolver=_total_count,
        description="Total number of nodes in the connection.",
    )

    def _populate(namespace: dict[str, object]) -> None:
        namespace["__annotations__"] = {"total_count": int}
        namespace["total_count"] = total_count
        # Opt this variant into the count half of the INHERITED
        # ``DjangoConnection.resolve_connection`` rather than re-declaring the
        # method: the dispatch and its upstream signature stay single-sited.
        # Declared as a ``ClassVar`` on the base, so Strawberry never reads it
        # as a field of the generated class.
        namespace["_resolves_total_count"] = True

    # ``description=None`` keeps the opted variant's shipped description-less
    # SDL shape (the bare/opted description asymmetry is shipped surface - see
    # ``_connection_type_for``).
    return _generate_connection_class(target_type, definition, _populate, description=None)


def _guard_total_count_countable(nodes: object) -> models.QuerySet[models.Model, object]:
    """Return the queryset to count; raise for a non-queryset.

    spec-030 Decision 7: ``totalCount`` renders ``Int!``, and a
    non-queryset iterable cannot be ``.count()``-ed. Rather than skip the count
    and let the ``Int!`` field return ``None`` (which surfaces as the engine's
    opaque ``Cannot return null for non-nullable field ...totalCount`` violation),
    raise a clear package error - symmetric with the sidecar-input rule in
    ``_guard_sidecar_input_against_non_queryset``. Single-sited so the sync and
    async count helpers share one rule.
    """
    if not is_queryset(nodes):
        raise GraphQLError(
            "`totalCount` was selected on a connection whose resolver returned a "
            "non-queryset iterable; `totalCount` requires a QuerySet source it "
            "can count. Return a QuerySet (or a Manager) from the connection "
            "resolver, or do not select `totalCount`.",
        )
    return nodes


def _attach_count_sync(conn: _ConnectionT, nodes: object, *, want_count: bool) -> _ConnectionT:
    """Attach the post-filter pre-slice count to a resolved connection (sync)."""
    # No ``totalCount`` selected: the source is never read, so a non-queryset
    # source without a ``.count`` attribute (a generator, a set, a one-shot
    # iterator - shapes the consumer-resolver contract admits) pages unchanged.
    if want_count:
        setattr(conn, _TOTAL_COUNT_ATTR, _guard_total_count_countable(nodes).count())
    return conn


async def _attach_count_async(
    conn_awaitable: AwaitableOrValue[_ConnectionT],
    nodes: object,
    *,
    want_count: bool,
) -> _ConnectionT:
    """Attach the post-filter pre-slice count to a resolved connection (async)."""
    # Await-before-raise (mirrors the close-before-raise discipline in
    # ``utils/querysets.py::apply_type_visibility_sync``, spec-030 Decision 10): resolve the
    # queued connection coroutine BEFORE the guard can raise, so a guard-raise
    # never leaves ``conn_awaitable`` unawaited (which would emit a
    # ``RuntimeWarning`` - a hard failure under ``-W error``). The guard's
    # decision depends only on ``nodes`` / ``want_count``, never on ``conn``,
    # so awaiting first is side-effect-safe.
    conn = await await_maybe(conn_awaitable)
    if want_count:
        setattr(conn, _TOTAL_COUNT_ATTR, await _guard_total_count_countable(nodes).acount())
    return conn


def _connection_type_for(
    target_type: type[DjangoType],
    definition: DjangoTypeDefinition,
) -> type[DjangoConnection[DjangoType]]:
    """Return (and cache) the connection class for a node ``DjangoType``.

    Always returns a generated concrete ``<TypeName>Connection`` subclass of
    ``DjangoConnection[target_type]``. ``target_type``'s ``definition.connection``
    slot (the validated ``Meta.connection`` value) only controls the shape:
    opting into ``total_count`` adds the ``totalCount`` members; otherwise the
    subclass adds nothing over the base. Cached on ``target_type`` identity -
    one connection shape per node type, no per-field override (spec-030 Decision 5), so
    the generated name is unique and regeneration is avoided.

    ``definition`` is the caller's captured read - the connection field factory's
    own (validated against the registry by
    ``list_field.py::_validate_djangotype_target``), or the finalizer's registry
    lookup for a synthesized relation. A cold cache generates the class from it.
    """
    cached = _connection_type_cache.get(target_type)
    if cached is not None:
        return cached

    connection_options = definition.connection
    if connection_options and connection_options.get("total_count"):
        connection_type = _build_total_count_connection(target_type, definition)
    else:
        # WHY concrete and not the ``DjangoConnection[target_type]`` alias:
        # Strawberry specializes an alias into a ``DjangoConnection`` subclass of
        # the same name that keeps ``resolve_connection`` but mints offset
        # cursors; the generated class mints keyset cursors from the
        # ``cursor_field`` in ``definition``, and an alias beside it in one
        # schema collides (``DuplicatedTypeName``). The description is
        # read from the parent's strawberry definition (never copied as a package
        # literal), so the SDL is byte-for-byte the bare alias's.
        connection_type = _generate_connection_class(
            target_type,
            definition,
            description=get_object_definition(DjangoConnection, strict=True).description,
        )
    # Standalone and finalized targets rely on the full cache clear.
    if not registry.is_finalized() and registry.get_definition(target_type) is not None:

        def evict() -> None:
            if _connection_type_cache.get(target_type) is connection_type:
                _ = _connection_type_cache.pop(target_type)

        registry.register_type_teardown(target_type, evict)
    _connection_type_cache[target_type] = connection_type
    return connection_type


def refuse_merged_connection_edges(schema: Schema) -> None:
    """Refuse a generated connection whose published edges hold another node type.

    ``DjangoSchema`` asks this once it is built. Strawberry names an edge type from the
    node's own name (``NameConverter.get_name_from_type``) and merges every
    ``relay.Edge`` specialisation published under one name, so a ``NameConverter`` that
    names two same-named node types and their connections apart, but not their edges, would
    serve one connection's rows as the other's node type.

    Raises:
        ConfigurationError: a published connection's edge type holds a node type other
            than the one the connection is generated for.

    """
    targets = {generated: target for target, generated in _connection_type_cache.items()}
    name_converter = schema.config.name_converter

    def published_type(
        owner: type[object],
        python_name: str,
        published: object,
    ) -> GraphQLNamedType:
        """Return the named type ``owner``'s ``python_name`` field returns on ``published``."""
        field = require_instance(
            get_object_definition(owner, strict=True).get_field(python_name),
            StrawberryField,
        )
        fields = graphql_fields(require_instance(published, GraphQLObjectType))
        return get_named_type(graphql_type_of(fields[name_converter.from_field(field)]))

    for name, concrete in schema.schema_converter.type_map.items():
        definition = concrete.definition
        if not isinstance(definition, StrawberryObjectDefinition):
            continue
        target = targets.get(definition.origin)
        if target is None:
            continue
        edge = published_type(definition.origin, "edges", concrete.implementation)
        node = published_type(relay.Edge, "node", edge)
        if node.name != published_node_type_name(schema, target):
            raise ConfigurationError(
                f"{name}: the connection of {target.__module__}.{target.__qualname__} publishes "
                f"{edge.name} edges of {node.name}, because this schema's name converter "
                f"({type(name_converter).__qualname__}) gives the edges of two node types one "
                "name, so one type's rows would be served as the other. Give the node types "
                "different Meta.name values, or name their relay.Edge specialisations apart.",
            )


# =============================================================================
# DjangoConnectionField - factory, sidecar arguments, resolver, pipeline
# =============================================================================


def _guard_sidecar_input_against_non_queryset(
    source: object,
    info: Info[object, object],
    *,
    has_sidecar_input: bool,
) -> None:
    """Raise ``GraphQLError`` when ``filter:`` / ``orderBy:`` is supplied over a non-queryset.

    The consumer-``resolver=`` contract (spec-030 Decision 7): a non-queryset iterable
    (list / generator) may be paginated only when NO ``filter:`` / ``orderBy:``
    input is supplied. The advertised Meta-driven filter/order behavior is a
    queryset operation and cannot apply to a plain iterable, so supplying
    sidecar input against one is a clear package error rather than a silently
    ignored argument. Symmetric with the ``totalCount`` rule in
    ``_guard_total_count_countable``. The message names both sidecars as
    ``info``'s schema published them.
    """
    if has_sidecar_input and not isinstance(source, models.QuerySet):
        filter_name = published_page_argument_name(info, CONNECTION_FILTER_KWARG)
        order_name = published_page_argument_name(info, CONNECTION_ORDER_KWARG, "orderBy")
        sidecars = f"`{filter_name}:` / `{order_name}:`"
        raise GraphQLError(
            f"{sidecars} was supplied to a connection whose resolver "
            "returned a non-queryset iterable; these arguments narrow a QuerySet "
            "and cannot apply to a plain iterable. Return a QuerySet (or a "
            f"Manager) from the connection resolver, or omit {sidecars}.",
        )


def _guard_source_not_pre_sliced(
    source: models.QuerySet[models.Model, object],
    info: Info[object, object],
) -> None:
    """Raise ``GraphQLError`` when the connection resolver returns an already-sliced QuerySet.

    The connection requires an unsliced queryset so visibility, ordering, and
    cursor pagination operate on the original source. Django rejects reordering after slicing.
    The guard runs even when the selection needs no page rows or the request
    supplies no sidecar input. It raises a package ``GraphQLError`` before the
    pipeline reaches Django's ordering error.

    Only that sliced verdict is the package's to state. Reading it runs the
    source's own ``query`` (on a related manager's queryset, the pending
    relation filter is applied there), so whatever that read raises comes from
    the consumer's source and travels as that exception for the error policy to
    classify, never re-raised as client-facing text.

    The visibility seal rejects this shape one step later with author-facing
    ``ConfigurationError``; this guard stays because the ``resolver=`` contract
    owes the wire its own ``GraphQLError`` before visibility runs. The message
    names the page arguments as ``info``'s schema published them.
    """
    if source.query.is_sliced:
        page_arguments = " / ".join(
            f"`{published_page_argument_name(info, name)}`"
            for name in (
                "first",
                "last",
                "before",
                "after",
            )
        )
        raise GraphQLError(
            "A connection resolver returned an already-sliced QuerySet (e.g. "
            "`qs[:10]`). A connection field manages its own ordering and cursor "
            "pagination, and Django forbids reordering or re-slicing a sliced "
            "query, so an already-sliced source cannot be paginated. Return an "
            "unsliced QuerySet (or a Manager) and let the connection's "
            f"{page_arguments} arguments paginate it.",
        )


def _finalize_queryset(
    target_type: type[DjangoType],
    qs: models.QuerySet[models.Model],
    info: Info[object, object],
    *,
    definition: DjangoTypeDefinition,
) -> models.QuerySet[models.Model]:
    """Apply the sync pipeline tail: deterministic total order, then optimizer plan.

    The ordering and planning tail of the spec-030 Decision 7 pipeline;
    ``_pipeline_async`` ends in the async pipeline's twin. Both colors share
    the total order through ``_ordered_for_window``, whose order is pure
    queryset-method calls on a lazy queryset. The plan is not I/O-free: building
    a plan runs each planned target's ``get_queryset``, so the async twin builds it
    off the event loop
    (``optimizer/extension.py::apply_connection_optimization_async``).

    - Deterministic TOTAL ordering - the connection's positional offset cursors
        (Strawberry's ``ListConnection``) are only stable across separate
        requests when the ``ORDER BY`` is a unique total order. The effective
        order comes from ``optimizer/plans.py::effective_connection_order``,
        which also supplies the plan-time window order (spec-033 Decision 4).
        The declared keyset order fills the default when the compiled queryset has no explicit order.
        An explicit order can come from a sidecar, hook, or manager. Offset
        connections add a primary-key tiebreaker when needed to make the order
        total. A target hook / manager ``extra(order_by=...)`` ordering is first
        rewritten as the ``order_by`` terms it compiles as, and a ``.reverse()``
        is materialized as the reverse of that forward total order under the
        forward flag (``optimizer/plans.py::normalize_order_direction``), after
        the sidecars, so an ``orderBy:`` beside it is inverted the way Django's
        ``order_by()`` inverts it, the tiebreaker extends the extra ordering
        rather than replacing it, and the order applied, sought and minted is
        the one compiled.
    - Optimizer plan - ``apply_connection_optimization`` applies
        ``select_related`` / ``prefetch_related`` / ``only()`` using the node
        type / model explicitly (the connection field's own cooperation
        point, spec-030 Decision 11), because the schema middleware never
        sees the pre-slice queryset behind ``ConnectionExtension``.

    ``definition`` is the field's captured construction-time read. The model the
    total order is derived over and the ``cursor_field`` that selects it come
    from that one object, so the order this resolve-time tail applies and the
    order the planner planned cannot be answered from two different reads.

    Nothing here is caught. The queryset arrives sealed, so the order read,
    the reversal and ``order_by`` read Django's query state and the model's
    declared ordering; what they raise (a ``FieldError`` for an unknown
    term, a ``TypeError`` for a ``Meta.ordering`` Django's ``models.E014``
    check rejects) travels as that exception for the error policy to classify,
    as it does when the plan-time window order reads the same declaration.
    """
    return apply_connection_optimization(
        target_type,
        _ordered_for_window(qs, definition=definition),
        info,
    )


def _ordered_for_window(
    qs: models.QuerySet[models.Model],
    *,
    definition: DjangoTypeDefinition,
) -> models.QuerySet[models.Model]:
    """Apply ``_finalize_queryset``'s deterministic total order, for both colors."""
    target_model = definition.model
    cursor_field = definition.cursor_field
    # A hook / manager ``extra(order_by=...)`` ordering becomes ``order_by`` terms, and a
    # ``.reverse()`` the reverse of the forward total order under the forward flag, before
    # any order is read or written here.
    qs = normalize_order_direction(qs, cursor_field, target_model)
    applied = selected_order(qs.query, target_model)[1]
    ordered = effective_connection_order(cursor_field, qs.query, target_model)
    if ordered != applied:
        qs = qs.order_by(*ordered)
    return qs


def _prepare_pipeline_source(
    source: object,
    target_type: type[DjangoType],
    info: Info[object, object],
    *,
    async_guard: Callable[[object, type[DjangoType]], None],
    filter_input: object,
    order_by_input: object,
) -> NormalizedSource:
    """Normalize the pipeline source and apply the connection's per-branch guards.

    The color-agnostic head shared by ``_pipeline_sync`` / ``_pipeline_async``.
    The refusal + coercion + is-queryset decision is
    ``utils/querysets.py::prepared_resolver_source``, shared with the list
    field's two runners - including the ORDER, because a value that slips past
    the async refusal lands in the non-queryset branch and is passed through
    with the ``get_queryset`` hook never run. What stays here are the
    connection's own GraphQL-specific guards, one per branch: a non-queryset
    iterable cannot answer ``filter:`` / ``orderBy:``, and a QuerySet must not
    arrive pre-sliced (the connection reorders and slices it, both illegal on an
    already-sliced query).

    Returns ``(source, is_queryset)`` rather than returning early itself so the
    sync and async pipelines keep their colored ``apply_type_visibility_*`` steps
    explicit, never hidden behind a maybe-await abstraction.
    """
    return prepared_resolver_source(
        source,
        target_type,
        async_guard=async_guard,
        non_queryset_guard=functools.partial(
            _guard_sidecar_input_against_non_queryset,
            info=info,
            has_sidecar_input=has_connection_sidecar_input(
                filter_input=filter_input,
                order_by_input=order_by_input,
            ),
        ),
        queryset_guard=functools.partial(_guard_source_not_pre_sliced, info=info),
    )


def _filter_step_runs(filterset_class: type[FilterSet], filter_input: object) -> bool:
    """Whether a connection's filter step runs ``filterset_class`` on ``filter_input``.

    It runs on a supplied ``filter:``, and on an omitted, ``null`` or unset one
    when the set has no unbound form (``FilterSet._requires_bound_form``: an own
    ``required`` filter), which ``apply_sync`` / ``apply_async`` bind with no
    data so the request answers what ``filter: {}`` answers (refused where a
    required field refuses an absent value).
    Any other set left without ``filter:`` runs no filter step: django-filter's
    unbound reading of a set built with no data (``FilterSet(data=None).qs``,
    every row).
    """
    return is_supplied(filter_input) or filterset_class._requires_bound_form()


def _sidecar_steps(
    definition: DjangoTypeDefinition,
    filter_input: object,
    order_by_input: object,
) -> tuple[_SidecarStep, ...]:
    """Return the ``(set_class, input)`` sidecar steps this call actually applies.

    The gate is one rule per step - a declared set whose step runs
    (``_filter_step_runs``: supplied, or a set with a ``required`` own filter),
    a declared order set given ``orderBy:`` - and the ORDER is contractual
    (filter narrows, then orderBy sorts). Both are written once here for both
    colored pipelines, so the halves cannot drift. The colored ``apply_sync`` /
    ``apply_async`` dispatch deliberately stays at each caller: the ``await`` is written where it
    happens, never hidden behind a maybe-await. Each caller hands every step
    to the one post-sidecar seal
    (``django_strawberry_framework/utils/querysets.py::apply_sidecar_sync`` /
    ``django_strawberry_framework/utils/querysets.py::apply_sidecar_async``).
    """
    steps: list[_SidecarStep] = []
    filterset_class = definition.filterset_class
    if filterset_class is not None and _filter_step_runs(filterset_class, filter_input):
        steps.append((filterset_class, filter_input))
    if is_supplied(order_by_input) and definition.orderset_class is not None:
        steps.append((definition.orderset_class, order_by_input))
    return tuple(steps)


#: The ``SyncMisuseError`` recourse ``_pipeline_sync`` appends when the target's
#: ``get_queryset`` is ``async def``: the field is driven by the synchronous
#: executor, and the asynchronous one awaits the same hook on every field shape.
_CONNECTION_ASYNC_RECOURSE = (
    "A connection field runs its synchronous pipeline under schema.execute_sync(), "
    "which cannot await an async get_queryset hook; run the operation with await "
    "schema.execute() (or the async view), or redefine get_queryset as a sync method."
)


def _pipeline_sync(
    target_type: type[DjangoType],
    source: object,
    info: Info[object, object],
    *,
    definition: DjangoTypeDefinition,
    filter_input: object,
    order_by_input: object,
) -> object:
    """Run the composition pipeline on the sync path (spec-030 Decision 7 / Decision 10).

    ``source`` is the base value (the consumer ``resolver=`` return or the
    captured-model default seed). A ``Manager`` is coerced to a ``QuerySet``;
    a ``QuerySet`` receives the rest of the pipeline (visibility -> filter -> orderBy ->
    default-order -> optimizer); a non-queryset iterable is passed through
    unchanged after the sidecar-input guard rejects ``filter:`` / ``orderBy:``.

    Awaitable sources are rejected before normalization. They can only come
    from a plain ``def`` consumer resolver that returns an awaitable, which
    ``_pipeline_for_executor`` never sends to the async pipeline (an awaitable
    is not a queryset). The list field enforces the same boundary through the
    same ``reject_awaitable_sync_source`` guard.

    ``definition`` is the target's ONE construction-time definition read, handed
    down from the factory: the sidecar arguments this pipeline applies and the
    ones the SDL published are derived from the same object, so a stateful
    target metaclass cannot answer a request-time read differently and silently
    drop a supplied ``filter:`` / ``orderBy:``.

    Both sidecar steps run the SAME post-sidecar seal the list field runs on
    its ordering step
    (``django_strawberry_framework/utils/querysets.py::apply_sidecar_sync``):
    routing intent is frozen before the override is handed the queryset, and
    the value it returns must still be a lazy, unsliced, unwindowed queryset of the
    captured model's rows on the captured connection,
    because every later step here (the next sidecar, default ordering,
    optimizer, the Relay window) can only NARROW it. The visibility seal runs
    under the one default policy whether or not a sidecar input is supplied, so
    ``get_queryset`` answers to one contract on every request: a combinator it
    returns is served as its primary-key set, which a sidecar can narrow and
    re-sort.
    """
    prepared = _prepare_pipeline_source(
        source,
        target_type,
        info,
        async_guard=reject_awaitable_sync_source,
        filter_input=filter_input,
        order_by_input=order_by_input,
    )
    if prepared[1] is False:
        return prepared[0]
    steps = _sidecar_steps(definition, filter_input, order_by_input)
    qs = apply_type_visibility_sync(
        target_type,
        prepared[0],
        info,
        async_recourse=_CONNECTION_ASYNC_RECOURSE,
        model=definition.model,
    )
    for set_class, step_input in steps:
        qs = apply_sidecar_sync(
            set_class,
            qs,
            step_input,
            info,
            model=definition.model,
        )
    return _finalize_queryset(target_type, qs, info, definition=definition)


async def _pipeline_async(
    target_type: type[DjangoType],
    source: object,
    info: Info[object, object],
    *,
    definition: DjangoTypeDefinition,
    filter_input: object,
    order_by_input: object,
) -> object:
    """Async sibling of ``_pipeline_sync`` - awaits the colored visibility / filter / order steps.

    Three entries reach it: the ``async def`` consumer-resolver branch, with the
    resolver's return already awaited once, ``_pipeline_for_executor``, with
    a sync-shaped resolver's ``QuerySet`` / ``Manager`` under the asynchronous
    executor, and ``_relation_pipeline``, with a relation connection's rows built
    in a worker. A ``Manager`` source is coerced to its ``QuerySet`` in one
    ``sync_to_async`` worker first (``utils/querysets.py::manager_queryset_async``),
    since its ``all()`` can query. A value that is STILL awaitable here can only
    be a nested async resolver's inner awaitable, which would otherwise pass the
    non-queryset sidecar guard and skip visibility entirely. The shared
    ``reject_residual_async_source`` guard (the same one the list field's
    ``list_field.py::DjangoListField._async_wrap`` applies) fails it closed
    before ``_prepare_pipeline_source`` can treat it as a plain iterable.

    ``definition`` is the factory's one construction-time read, exactly as the
    sync sibling takes it. Both sidecar steps run the same post-sidecar seal
    (``django_strawberry_framework/utils/querysets.py::apply_sidecar_async``), and
    the visibility seal takes the same one default policy the sync sibling uses.
    """
    prepared = _prepare_pipeline_source(
        await manager_queryset_async(source),
        target_type,
        info,
        async_guard=reject_residual_async_source,
        filter_input=filter_input,
        order_by_input=order_by_input,
    )
    if prepared[1] is False:
        return prepared[0]
    steps = _sidecar_steps(definition, filter_input, order_by_input)
    qs = await apply_type_visibility_async(
        target_type,
        prepared[0],
        info,
        model=definition.model,
    )
    for set_class, step_input in steps:
        qs = await apply_sidecar_async(
            set_class,
            qs,
            step_input,
            info,
            model=definition.model,
        )
    return await apply_connection_optimization_async(
        target_type,
        _ordered_for_window(qs, definition=definition),
        info,
    )


def _pipeline_for_executor(
    target_type: type[DjangoType],
    source: object,
    info: Info[object, object],
    *,
    definition: DjangoTypeDefinition,
    filter_input: object,
    order_by_input: object,
) -> AwaitableOrValue[object]:
    """Run the pipeline for a sync-shaped resolver, colored by the executor driving this call.

    Every connection resolver that is not ``async def`` enters here: the default
    field, a plain ``def`` ``resolver=`` and a declared async-generator resolver.
    The synthesized ``<field>Connection`` sibling and its windowed fallback build
    their source off the loop first (``_relation_pipeline``). A
    ``QuerySet`` or ``Manager`` source under the asynchronous executor
    (``utils/execution_mode.py::async_execution``) is handed back as
    ``_pipeline_async``'s coroutine, which coerces a ``Manager`` in a worker and
    which ``DjangoConnection.resolve_connection`` awaits before slicing, so the
    sidecar sets run ``apply_async`` (their permission checks, form validation and
    lazy ``.qs`` read in ``sync_to_async`` workers off the event loop) and an async
    ``get_queryset`` is awaited. Under the
    synchronous executor the same source runs ``_pipeline_sync``.

    Any other source takes ``_pipeline_sync`` under either executor, and the
    executor is not asked: a plain iterable or an async iterable is only guarded
    and passed through, which touches no database, and an awaitable is refused
    there by ``reject_awaitable_sync_source`` because a plain ``def`` that returns
    one is a resolver the field cannot await. Asking only for a queryset source
    keeps the synchronous executor under a running loop refusing exactly the
    sources it cannot complete, as the list field's sync wrapper does.
    """
    if (isinstance(source, models.QuerySet) or is_manager(source)) and async_execution():
        return _pipeline_async(
            target_type,
            source,
            info,
            definition=definition,
            filter_input=filter_input,
            order_by_input=order_by_input,
        )
    return _pipeline_sync(
        target_type,
        source,
        info,
        definition=definition,
        filter_input=filter_input,
        order_by_input=order_by_input,
    )


def _connection_arguments(definition: DjangoTypeDefinition) -> list[StrawberryArgument]:
    """Return the connection field's sidecar arguments for its ``StrawberryField.arguments``.

    spec-030 Decision 6: ``filter`` / ``order_by`` are published only for the
    sidecars the type declares, with the SAME ``filter_input_type(FS)`` /
    ``list[order_input_type(OS)]`` lazy ``LazyType`` shapes a hand-written
    filter/order resolver uses; ``ConnectionExtension.apply`` appends the
    pagination arguments after them. Calling those helpers ALSO registers the
    FilterSet / OrderSet against the ``_helper_referenced_filtersets`` /
    ``_helper_referenced_ordersets`` orphan ledgers, so ``finalize_django_types``
    orphan validation stays honest - no separate ``.add(...)`` is needed or
    wanted. The ``search:`` argument is NOT generated (search is the planned
    spec-062 surface).
    """
    # Imported at call time (schema build), not module scope: a module-level
    # import would make bare ``import django_strawberry_framework`` (which pulls
    # in ``connection`` via ``__init__``) eagerly import the ``filters`` /
    # ``orders`` subpackages, breaking the lazy-subpackage contract pinned by
    # ``tests/filters/test_finalizer.py`` and ``tests/orders/test_inputs.py``.
    from .filters import filter_input_type  # noqa: PLC0415 - keeps orders/filters out of the root graph

    arguments: dict[str, object] = {}
    if definition.filterset_class is not None:
        # ``filter_input_type`` returns a ``strawberry.LazyType``, whose ``__or__`` widens
        # with ``| None``
        arguments[CONNECTION_FILTER_KWARG] = optional_annotation(
            filter_input_type(definition.filterset_class),
        )
    if definition.orderset_class is not None:
        arguments[CONNECTION_ORDER_KWARG] = _order_by_annotation(definition.orderset_class)
    return _optional_arguments(arguments)


def _async_connection_resolver(
    target_type: type[DjangoType],
    resolver: Callable[..., Awaitable[object]],
    definition: DjangoTypeDefinition,
) -> Callable[..., object]:
    """Return ``_build_connection_resolver``'s async branch: await ``resolver``, then pipe."""

    async def _resolve(root: object, info: Info[object, object], **kwargs: object) -> object:
        source = await resolver(root, info)
        filter_input, order_by_input = connection_sidecar_inputs_from_kwargs(kwargs)
        return await _pipeline_async(
            target_type,
            source,
            info,
            definition=definition,
            filter_input=filter_input,
            order_by_input=order_by_input,
        )

    return _resolve


def _sync_connection_resolver(
    target_type: type[DjangoType],
    resolver: Callable[..., object] | None,
    definition: DjangoTypeDefinition,
) -> Callable[..., object]:
    """Return ``_build_connection_resolver``'s sync branch: seed or call, then pipe.

    ONE sync body serves the remaining three shapes - the default field (no
    resolver: the type's initial queryset), a plain ``def`` resolver, and a
    declared async-generator resolver (``is_async_callable`` is deliberately False
    for async-generator functions). The pipeline is colored per call
    (``_pipeline_for_executor``): under the asynchronous executor a queryset
    source comes back as the async pipeline's coroutine, which
    ``DjangoConnection.resolve_connection`` awaits. Strawberry's
    ConnectionExtension accepts the generator's AsyncIterable directly; the
    sync-shaped wrapper is intentional, letting the native async executor consume
    it while the shared
    ``utils/querysets.py::reject_async_iterable_in_sync_context`` guard turns
    execute_sync misuse into a typed package error. The guard is a no-op for the
    default branch (a QuerySet is synchronously iterable).
    """

    def _resolve(root: object, info: Info[object, object], **kwargs: object) -> object:
        source: object
        if resolver is None:
            source = base_queryset(definition.model)
        else:
            source = resolver(root, info)
            reject_async_iterable_in_sync_context(
                source,
                flavor_noun="connection",
                async_executor=operation_is_async(),
            )
        filter_input, order_by_input = connection_sidecar_inputs_from_kwargs(kwargs)
        return _pipeline_for_executor(
            target_type,
            source,
            info,
            definition=definition,
            filter_input=filter_input,
            order_by_input=order_by_input,
        )

    return _resolve


def _build_connection_resolver(
    target_type: type[DjangoType],
    resolver: Callable[..., object] | None,
    definition: DjangoTypeDefinition,
) -> Callable[..., object]:
    """Build the field resolver: the pipeline body plus its ``Iterable[target_type]`` return.

    The wrapper reads sidecar values from kwargs forwarded by
    ``ConnectionExtension`` and runs the composition pipeline (spec-030 Decision 10).
    Non-queryset iterables pass through after the source guards.
    Strawberry fixes a field's sync/async resolver chain at schema-build time from
    whether the resolver is ``async def``, so the resolver's SHAPE is chosen here
    once, while the pipeline's COLORING is chosen per call:

    - **Sync-shaped branch** (everything ``is_async_callable`` rejects): the
      default field (``resolver is None`` - the type's initial queryset), a plain
      ``def`` consumer resolver, and a declared async-generator resolver
      (``iscoroutinefunction`` is deliberately False for async-generator
      functions) all share ONE sync resolver running
      ``_pipeline_for_executor``. Under ``execute_sync`` that is
      ``_pipeline_sync``, returning a lazy queryset for queryset sources. Under
      ``await execute`` a queryset source is handed back as ``_pipeline_async``'s coroutine:
      ``ConnectionExtension.resolve`` (the sync chain) passes it to
      ``resolve_connection`` unawaited, ``DjangoConnection.resolve_connection``
      awaits it first, and the executor completes the coroutine that method
      returns. So the sidecar sets run their ``apply_async`` off the event loop
      and an async ``get_queryset`` is awaited, exactly as for an ``async def``
      resolver. An async generator's return is an ``AsyncIterable`` rather than
      a coroutine: Strawberry already consumes that shape on its async
      execution path, while the wrapper's runtime guard rejects it explicitly
      when a caller incorrectly uses ``execute_sync``.
    - **Async consumer-resolver** branch (``is_async_callable(resolver)``) is an
      ``async def`` resolver running ``_pipeline_async`` - being ``async def``
      makes the field async, so ``ConnectionExtension.resolve_async`` awaits
      its return and the async ``get_queryset`` / ``apply_async`` hooks run on
      the async path.
    """
    if is_async_callable(resolver):
        resolve = _async_connection_resolver(target_type, resolver, definition)
    else:
        resolve = _sync_connection_resolver(target_type, resolver, definition)
    # ``ConnectionExtension.apply`` reads the node type off the resolver's return annotation.
    resolve.__annotations__["return"] = GenericAlias(Iterable, (target_type,))
    return resolve


def _build_relation_connection_resolver(
    target_type: type[DjangoType],
    accessor_name: str,
    relation_field_name: str,
    declaring_type: type[DjangoType],
    definition: DjangoTypeDefinition,
) -> Callable[..., object]:
    """Build the resolver for a synthesized relation connection.

    Use the pipeline tail from ``_build_connection_resolver``'s default branch
    (spec-032 Decision 6), starting from the parent's relation manager
    (``utils/querysets.py::related_manager_rows``) - keeping Django's prefetch caches
    reachable as the cooperation seam window-pagination planning uses - instead of
    ``model._default_manager.all()``. ``accessor_name`` is the
    ``utils/relations.py::instance_accessor`` value the shipped many-side
    list resolver reads through the same ``related_manager_rows``
    (``types/resolvers.py::_make_relation_resolver``), so the list field and its
    connection sibling can never disagree about which manager they traverse.

    The fast-path handoff (spec-033 Decision 5): when the walker's windowed
    prefetch fired it lands the page under the package-reserved ``to_attr``
    ``_dst_<field>_connection`` (keyed on ``relation_field_name``, NOT the
    accessor - the two DIVERGE for a reverse relation without ``related_name``,
    ``book`` vs ``book_set``), or under another name where the relation is selected
    with several windows. The resolver cannot see the pagination arguments
    (``ConnectionExtension`` consumes them), so it reads the names off the window
    the plan published under this field's resolver key
    (``optimizer/plans.py::PlannedWindow.to_attrs``): rows another field's window
    loaded on the same row are never this field's page. An active sidecar value or a
    required own filter leaves the selection on the per-parent path. Otherwise, a list
    at the first of those attributes the row holds becomes a
    ``_WindowedConnectionRows`` marker. Strawberry passes the marker to
    ``resolve_connection``, which builds the Relay object. The marker
    also carries a fallback factory re-running this pipeline as a defensive
    recovery seam when the wrapper cannot be served (for example planned
    bounds that differ from the page's own arguments, a backward keyset
    wrapper, or required-annotation drift), and the window the plan published
    under this field's resolver key, so ``resolve_connection`` serves the rows
    only for the bounds they were fetched under, empty ``first: 0`` and
    overshot ``after:`` pages included. The resolver never
    sees the pagination arguments - ``ConnectionExtension`` consumes them.

    A sync resolver whose per-parent pipeline is colored per call
    (``_relation_pipeline``): under ``await execute`` it comes back as a coroutine
    ``DjangoConnection.resolve_connection`` awaits, which builds the related manager
    off the event loop before ``_pipeline_async`` runs. Strictness (spec-033
    Decision 8): before building the related manager, the resolver consults the
    union-published optimizer sentinels via the parameterized
    ``types/resolvers.py::_check_n1`` (``kind="connection_to_attr"``) - an
    unplanned, unserved nested-connection access fires ``OptimizerError`` under
    ``"raise"`` / a logged warning under ``"warn"`` through the SAME machinery
    list relations use, never a second checker. ``declaring_type`` is the
    ``DjangoType`` whose ``Meta`` declared this relation; it is the
    ``parent_type`` the walker keyed the planned connection under
    (``resolver_key(type_cls, relation_field_name, runtime_path)``), so passing
    it - paired with ``relation_field_name`` (NOT the generated connection name)
    and the resolve-time runtime path - is what makes the resolver-side key
    MATCH the walker's emission, the load-bearing parity for "planned -> silent".

    ``definition`` is the TARGET's definition, resolved once by the finalizer
    from the registry and handed in. The connection class the generated field
    publishes, the sidecar arguments the field publishes beside it, the ones
    its pipeline applies, and the model its visibility seals validate against
    all come from that one object; the resolver never reads
    ``__django_strawberry_definition__`` off the target class at all.

    Async-``get_queryset`` posture: the per-parent pipeline is colored per call,
    so under ``await execute`` a Relay target whose ``get_queryset`` is
    ``async def`` is awaited here and under ``execute_sync`` it raises
    ``SyncMisuseError`` (inherited from the sync pipeline, not new here). A
    relation the optimizer walker plans meets that hook at plan time instead,
    where the walker refuses it on both executors (it plans synchronously).
    """

    def _resolve(root: object, info: Info[object, object], **kwargs: object) -> object:
        # The window planned for this very field, published under the branch-sensitive
        # resolver key the plan recorded it under; its attributes hold its rows alone.
        planned = planned_window(
            resolver_key(declaring_type, relation_field_name, runtime_path_from_info(info)),
        )
        read_source = functools.partial(related_manager_rows, root, accessor_name)
        window_rows: object = next(
            (
                read_attr(root, to_attr)
                for to_attr in (() if planned is None else planned.to_attrs)
                if hasattr(root, to_attr)
            ),
            None,
        )
        filter_input, order_by_input = connection_sidecar_inputs_from_kwargs(kwargs)
        sidecar_input = has_connection_sidecar_input(
            filter_input=filter_input,
            order_by_input=order_by_input,
        )
        # A target set with a ``required`` own filter applies its filter step with
        # ``filter:`` omitted too, so its rows never come from the window.
        filterset_class = definition.filterset_class
        bound_filter = (
            not sidecar_input
            and filterset_class is not None
            and _filter_step_runs(filterset_class, filter_input)
        )
        no_sidecar = not sidecar_input and not bound_filter
        if is_list(window_rows) and no_sidecar:
            # Hand off the windowed page. The marker carries a fallback factory
            # (NOT a prebuilt connection - that would be fed back through
            # ``resolve_connection`` as the node iterable) so ``resolve_connection``
            # can recover this per-parent pipeline if defensive window
            # validation finds the wrapper unservable. Normal marker-only empty
            # pages are served directly and do not call the factory.
            return _WindowedConnectionRows(
                rows=window_rows,
                fallback=_build_windowed_fallback(
                    target_type,
                    read_source,
                    info,
                    definition,
                    relation_field_name=relation_field_name,
                    declaring_type=declaring_type,
                ),
                planned=planned,
            )
        # Strictness checks the union-published sentinels before running the
        # per-parent pipeline (spec-033 Decision 8). Whether the fallback reads
        # page rows or counts depends on the requested fields. An active sidecar
        # and a required own filter each get a distinct fallback reason.
        if sidecar_input:
            reason = "not window-planned: selection carries filter/orderBy; resolving per-parent"
        elif bound_filter:
            reason = (
                "not window-planned: target filter set has a required filter; resolving per-parent"
            )
        else:
            reason = "not window-planned; resolving per-parent"
        return _relation_pipeline(
            target_type,
            read_source,
            info,
            definition,
            relation_field_name=relation_field_name,
            declaring_type=declaring_type,
            reason=reason,
            filter_input=filter_input,
            order_by_input=order_by_input,
        )

    _resolve.__annotations__["return"] = GenericAlias(Iterable, (target_type,))
    return _resolve


def DjangoConnectionField(  # noqa: N802 - PascalCase for graphene-django parity
    target_type: type[NodeType],
    *,
    resolver: Callable[..., object] | None = None,
    description: str | None = None,
    deprecation_reason: str | None = None,
    directives: Sequence[object] = (),
) -> DjangoConnection[NodeType]:
    """Build a Relay connection field over a Relay-Node-shaped ``DjangoType``.

    The declared return type is the value the field resolves to, not the object
    returned: at run time this returns a ``StrawberryField``. The annotation states
    the resolved value, as ``strawberry.field``'s own overloads do, so a consumer's
    class-body ``items: DjangoConnection[T] = DjangoConnectionField(T)`` type-checks.

    Meta-only derivation (spec-030 Decision 5): the ``filter:`` / ``orderBy:`` arguments
    come from the type's ``Meta.filterset_class`` / ``Meta.orderset_class``, the
    ``totalCount`` opt-in from ``Meta.connection`` - there are no ``filters=`` /
    ``order=`` / ``total_count=`` keyword arguments. Runs the four
    ``DjangoListField``-style guards plus a Relay-Node guard, then returns
    ``relay.connection(_connection_type_for(target_type, definition), resolver=<synthesized>,
    ...)`` (spec-030 Decision 6 / Decision 7).

    Consumer ``resolver=`` contract: the resolver is invoked as
    ``resolver(root, info)`` and returns only the BASE queryset / manager /
    iterable. It never receives the ``filter:`` / ``orderBy:`` arguments - the
    synthesized resolver consumes those and the pipeline applies them to the
    resolver's return (the same shape as ``DjangoListField``). A resolver that
    declares its own ``filter`` / ``order_by`` parameters will not be handed
    them; use ``Meta.filterset_class`` / ``Meta.orderset_class`` to shape the
    sidecar arguments.
    """
    # The four shared ``DjangoType``-target guards plus the connection-specific
    # Relay-Node-shaped guard, single-sited in
    # ``list_field.py::_validate_relay_djangotype_target`` (shared with the node
    # fields). Its ``_is_relay_shaped`` check accepts
    # EITHER spelling at construction time: ``relay.Node`` in the declared
    # ``Meta.interfaces`` tuple (populated at class creation, before Phase 2.5
    # ``apply_interfaces`` injects it into ``__bases__`` -- a plain MRO check
    # would wrongly reject it here) OR direct ``relay.Node`` inheritance.
    definition = _validate_relay_djangotype_target(
        target_type,
        resolver,
        field="DjangoConnectionField",
        relay_error_message=(
            "a connection field requires a Relay-Node-shaped DjangoType; add "
            "`relay.Node` to `Meta.interfaces` (or inherit `relay.Node` directly)"
        ),
    )
    # The registry keys each definition by its own class, so ``origin`` is ``target_type``.
    node_type = definition.origin
    # The field object stands in for the value it resolves to (see the docstring).
    field = object_result(
        relay.connection,
        _connection_type_for(node_type, definition),
        resolver=_build_connection_resolver(node_type, resolver, definition),
        description=description,
        deprecation_reason=deprecation_reason,
        # One shared gate for every field factory (list, mutation, node, auth,
        # connection): a bare string would iterate char-wise into Strawberry;
        # see ``utils/directives.py``.
        directives=validated_field_directives("DjangoConnectionField", directives),
    )
    require_instance(field, StrawberryField).arguments = _connection_arguments(definition)
    return cast("DjangoConnection[NodeType]", field)

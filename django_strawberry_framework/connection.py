"""``DjangoConnection[T]`` + ``DjangoConnectionField`` - the Relay cursor-pagination surface.

- ``DjangoConnection[NodeType]``: the generic ``relay.ListConnection`` subclass every
  connection inherits. It refuses ``first`` with ``last``, serves optimized nested windows, and
  sends a ``Meta.cursor_field`` type to the package's keyset slicer; ``ListConnection`` slices
  the rest.
- ``_connection_type_for``: the one generated ``<TypeName>Connection`` per node type, with
  ``totalCount`` when ``Meta.connection`` opts in.
- ``DjangoConnectionField``: the field factory. Its resolver runs visibility, ``filter:``,
  ``orderBy:``, default order and the optimizer plan, in that order, before the slice.

spec-030 owns the field and its classes, spec-033 the nested windows, and spec-032 Decision 6
the synthesized relation connections.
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
    TypeVar,
    cast,
)

import strawberry
from asgiref.sync import sync_to_async
from django.db import models
from django.db.models.query import EmptyQuerySet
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
    validate_cursor_field_columns,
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
    connection_page_requested,
    connection_total_count_requested,
)
from .registry import register_subsystem_clear
from .resource_policy import check_deadline
from .types.relay import published_node_type_name
from .types.resolvers import RelationRead, relation_is_planned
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
    FetchMode,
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
    from .orders.sets import OrderSet
    from .types.base import DjangoType
    from .types.definition import DjangoTypeDefinition
    from .utils.connections import ConnectionWindowBounds
    from .utils.querysets import NormalizedSource

    #: One sidecar step: the set class and the input its ``apply_*`` receives.
    _SidecarStep: TypeAlias = tuple[type[FilterSet | OrderSet], object]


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

    The synthesized relation-connection resolver returns it in place of a node iterable.
    ``rows`` is the list the parent holds under one of the window's ``to_attrs``, each instance
    carrying ``_dst_row_number`` and, for a counted window, ``_dst_total_count``. ``fallback``
    re-runs the per-parent pipeline when ``_consume_window`` cannot serve them. The resolver
    never sees the page arguments, so every window is classified there (spec-033 Decision 5).

    NOT a connection instance and NOT exported.
    """

    rows: Sequence[object]
    fallback: Callable[[], object] = dataclass_field(repr=False)
    #: The bounds the window was fetched under and, for a keyset window, the cursor
    #: vocabulary it was ordered and sought under. ``None`` is a wrapper built by hand, which
    #: ``_consume_window`` never serves.
    planned: PlannedWindow | None = None


def _relation_pipeline(
    target_type: type[DjangoType],
    read_source: Callable[[], object],
    info: Info[object, object],
    definition: DjangoTypeDefinition,
    relation: RelationRead,
    *,
    sidecars: tuple[object, object] = (None, None),
) -> AwaitableOrValue[object]:
    """Run a relation connection's per-parent pipeline, and report its read to strictness.

    Both per-parent entries of the synthesized relation connection run here: the
    resolver's own branch and the windowed fallback (``_build_windowed_fallback``).
    ``read_source`` builds the parent's related manager and its ``all()``
    (``utils/querysets.py::related_manager_rows``), which can query, so under
    the asynchronous executor it runs in one ``sync_to_async`` hop and the call returns
    the coroutine ``DjangoConnection.resolve_connection`` awaits, which then awaits
    ``_pipeline_async``. Under the synchronous executor it runs ``_pipeline_sync``.

    The rows are read once ``resolve_connection`` has the page, so a read not reported yet is
    reported here, before it: ``"raise"`` refuses the read. Rows known to be none (a ``NULL``
    key, a hook's ``none()``) are never read.
    """

    def reported(rows: object) -> object:
        if not isinstance(rows, EmptyQuerySet):
            relation.report()
        return rows

    if async_execution():

        async def _resolve() -> object:
            rows = await _pipeline_async(
                target_type,
                await sync_to_async(relation.run)(read_source),
                info,
                definition=definition,
                sidecars=sidecars,
            )
            return reported(rows)

        return _resolve()
    return reported(
        _pipeline_sync(
            target_type,
            relation.run(read_source),
            info,
            definition=definition,
            sidecars=sidecars,
        ),
    )


def _build_windowed_fallback(
    target_type: type[DjangoType],
    read_source: Callable[[], object],
    info: Info[object, object],
    definition: DjangoTypeDefinition,
    field_name: str,
) -> Callable[[], object]:
    """Return a zero-arg callable re-running the per-parent pipeline.

    ``_consume_window`` calls it for a window it cannot serve (spec-033 Decision 5).
    ``read_source`` runs only then, so a served window constructs no queryset. A selection with
    a sidecar value or a required own filter is never handed off as a window, so the sidecars
    here are empty.
    """
    return functools.partial(
        _relation_pipeline,
        target_type,
        read_source,
        info,
        definition,
        RelationRead(info, field_name, "planned window unservable; resolving per-parent"),
    )


def _is_edge_class(value: object) -> TypeIs[type[relay.Edge[relay.Node]]]:
    """Return whether ``value`` is a ``relay.Edge`` subclass; its node parameter is erased at run time."""
    return is_class(value) and issubclass(value, relay.Edge)


@functools.cache
def _window_edge_class(cls: type[_ConnectionT]) -> type[relay.Edge[relay.Node]]:
    """Resolve the connection's edge class exactly as ``ListConnection`` does.

    Pages are built through Strawberry's own edge type, whose ``CURSOR_PREFIX`` is the one the
    window and the offset slicer mint and accept (spec-030 Decision 9). An edge class is fixed
    once its connection is a Strawberry type, so it is memoized per class.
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

    The one edge / cursor / ``pageInfo`` / ``totalCount`` derivation of the offset and keyset
    windows, whose rules spec-033 Decision 5 states. Returns ``None``, before any edge is
    built, when the window lacks a count this page needs; the caller then runs the per-parent
    pipeline.

    How the window was fetched is read off its rows, or off its plan where it has none, never
    off this response key's selection: aliases with equal arguments share one window planned
    from their merged selection, so an edges-only alias asking its own selection would keep the
    sentinel row fetched for its sibling. ``keyset_state`` is the vocabulary the window was
    ordered and sought under, and the one its cursors are minted under.
    """
    rows = window.rows
    keyset_seek_supplied = keyset_state is not None and is_supplied(keyset_after)
    previous = keyset_seek_supplied or offset > 0
    if not rows:
        # No children, or an uncounted keyset seek past the parent's last row, which
        # keeps no marker: only the plan says whether the window was counted.
        planned = window.planned
        if (
            want_count
            and keyset_seek_supplied
            and (planned is None or planned.page.mode is not FetchMode.COUNTED)
        ):
            return None
        return _page_connection(cls, [], has_previous_page=previous, want_count=want_count)
    total: int | None = getattr(rows[-1], WINDOW_TOTAL_COUNT, None)
    # A counted keyset seek numbers its rows from the cursor (rows before it carry 0),
    # keeps the partition's first row as the marker, and ends at the post-seek count. An
    # uncounted one seeks in the ``WHERE``, so its rows number from 1 like any first page's.
    counted_seek = keyset_seek_supplied and total is not None
    last_number: int | None = (
        getattr(rows[-1], WINDOW_KEYSET_SEEK_COUNT, None) if counted_seek else total
    )
    # The plan counts a window whose selection holds ``totalCount`` (spec-033
    # Decision 4) and gives a counted seek both counts, so rows without the one this
    # page needs mean the plan and this read disagree: run the per-parent pipeline
    # rather than answer wrong.
    if (total is None and want_count) or (counted_seek and last_number is None):
        return None
    # On a bounded forward page, no count means the sentinel was fetched or no alias
    # observes ``hasNextPage``: ``utils/connections.py::WindowRangePlan.fetch_mode``
    # answers ``PROBED`` for every uncounted probe shape that observes it. Nothing here
    # checks that, so a planner that fetched neither would under-report the flag.
    # ``window_range_plan`` drops the request on any other shape.
    range_plan = window_range_plan(
        offset=offset,
        limit=limit,
        reverse=reverse,
        next_page_probe=total is None,
        keyset_counted=counted_seek,
    )
    # A bounded offset page can hold both a marker and a sentinel; both go here.
    page_rows, probe_row_seen = split_window_rows(rows, range_plan, row_number=WINDOW_ROW_NUMBER)
    if not page_rows:
        # Marker only: the parent has children and the page is empty. A next page exists
        # when rows lie past the offset, 0 for a keyset seek (``first: 0`` leaves them off
        # the page). Uncounted, a row past it would be on the page, so there is none.
        return _page_connection(
            cls,
            [],
            has_previous_page=previous,
            has_next_page=last_number is not None and last_number > offset,
            want_count=want_count,
            total=total,
        )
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
    # Row numbers stay forward on a ``last``-only window: ``last: 2`` of 5 is rows 4
    # and 5, so it has a previous page and no next one.
    first_rn = require_instance(read_attr(page_rows[0], WINDOW_ROW_NUMBER), int)
    if range_plan.next_page_probe:
        has_next_page = probe_row_seen
    else:
        # With neither a sentinel nor a count, the page ends at the partition's last row.
        has_next_page = (
            last_number is not None and getattr(page_rows[-1], WINDOW_ROW_NUMBER) < last_number
        )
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

    A window serves only the page it was fetched for: the bounds derived here, by the helper the
    walker planned with, must equal the planned ones (spec-033 Decision 5). Any other wrapper,
    and one lacking a count the page needs, recovers its per-parent source, which enters
    ``_consume_fallback`` as a plain source does.
    An offset wrapper no window can express raises ``UnwindowableConnection``: the planner hands
    none off, so it is an internal error and not the client's.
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
        # A value cursor cannot pass through the offset ``SliceMetadata`` engine, so the bounds
        # derivation forks at the cursor vocabulary. An invalid argument's
        # ``PaginationArgumentError`` propagates as the field's own error (the walker, by
        # contrast, catches it to leave the selection unplanned).
        keyset_mode = cls._dst_keyset_state is not None
        # A keyset window mints under the vocabulary it was PLANNED with, never the class's
        # declared one: a target ``get_queryset`` / manager order makes the two differ, and a
        # cursor minted under one would seek wrongly under the other. Without a published
        # vocabulary the per-parent pipeline runs.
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
                # A keyset page recovers the per-parent queryset for the keyset slicer.
                if not keyset_mode:
                    raise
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
        # Under the asynchronous executor the recovery is the pipeline's coroutine.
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
    trimmed a row at or past ``start``. ``hasNextPage`` is ``False``, since the page ends where
    the list does: a ``start`` past the count crosses that ``before``, which the engine answers
    ``True`` for before strawberry-graphql 0.345.3. A selected ``totalCount`` is the same count.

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
        conn.page_info.has_next_page = False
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

    A keyset connection goes to the package's slicer. Any other goes to ``ListConnection``, its
    arguments validated first by ``utils/connections.py::offset_engine_arguments`` (spec-030
    Decision 9), and a page selecting neither ``edges`` nor ``pageInfo`` is served empty before
    the slice (spec-030 Decision 3).

    ``ListConnection`` is called with no ``try`` around it: once the arguments are valid,
    whatever it raises comes from the consumer's source or from row hydration, and travels as
    that exception for the error policy to classify, never re-raised as client-facing text.
    ``super(DjangoConnection, cls)`` skips the package override, which already ran its guard and
    the window check.
    """
    # Read before ``page_arguments`` fills a default ``first``: a ``before`` cursor answers a
    # keyset page's ``hasNextPage`` only where no client ``first`` bounds it. ``last: 0``
    # converts to the ``first: 0`` page there, so it bounds the page the same way.
    first_supplied = is_supplied(first) or last == 0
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
    if not connection_page_requested(_raw_resolve_info(info)):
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
    """Resolve the slicing state for a keyset queryset's effective order.

    ``optimizer/plans.py::effective_cursor_state`` derives the columns and fingerprint, as it
    does for a nested window. The raw ``query.order_by`` read below is the compiled order,
    because ``_ordered_for_window`` already wrote a hook's ``extra(order_by=...)`` or
    ``.reverse()`` ordering as explicit forward terms; a queryset that arrives with none is
    ordered by the declared ``Meta.cursor_field``. An order a value cursor cannot anchor raises
    the shared keyset ``GraphQLError``.

    The queryset comes back with the related-path annotations and with the LOCAL cursor columns
    in any ``.only()`` projection it has, since the mint reads both off the page rows.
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

    Serves every root and per-parent keyset page by the page rules of spec-030's "Keyset
    cursors" section: ``totalCount`` counts the queryset before any seek, the ``after:`` /
    ``before:`` seeks compose, and one extra row answers the flag in the page's direction. A
    ``last``-only page is fetched through the REVERSED order and restored in memory.

    The queryset arriving here is ALREADY visibility-scoped, so a cursor minted under one viewer
    replays under another over only the rows that viewer can see.

    ``first_supplied`` is whether the client bounded the page forward, with ``first`` or
    ``last: 0``; ``page_arguments`` has already defaulted ``first``. Only where it is false does a
    ``before`` cursor answer ``hasNextPage``.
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
    # The offset path's bound check, so the errors do not fork. ``last`` is checked too:
    # this slicer serves the backward pages the window helper refuses.
    for argument, value in (("first", first), ("last", last)):
        assert_relay_pagination_bound(argument, value, cap=cap, info=info)
    backward = is_backward_shape(first, last)
    # ``_consume_fallback``'s ``page_arguments`` bounds every page with an ``int``:
    # ``last`` on a backward page, ``first`` on every other.
    page_size = require_instance(last if backward else first, int)
    fetch_queryset = queryset.reverse() if backward else queryset
    fetch_limit = page_size + NEXT_PAGE_PROBE_ROWS

    if not connection_page_requested(_raw_resolve_info(info)):
        # Nothing under ``edges`` / ``pageInfo`` is selected, so no row is fetched and the
        # placeholder flags are inert; a selected ``totalCount`` still counts.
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

    if async_execution():

        async def _resolve_async() -> _ConnectionT:
            source = fetch_queryset[:fetch_limit]
            rows = [row async for row in source]
            total = await count_source.acount() if want_count else None
            return _build(rows, total)

        return _resolve_async()

    return _build(list(fetch_queryset[:fetch_limit]), count_source.count() if want_count else None)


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

    # The ``totalCount`` opt-in, as class DATA rather than a second ``resolve_connection``
    # override that could drift (spec-030 Decision 4). ``ClassVar`` keeps it out of the
    # dataclass field set, so ``strawberry.type`` never surfaces it in the SDL.
    _resolves_total_count: ClassVar[bool] = False

    # The keyset vocabulary a declared ``Meta.cursor_field`` fixes for every connection over
    # the node type; ``None`` is offset mode. ``_generate_connection_class`` derives it from
    # the captured definition, so nothing reads the node type at resolve time. A page ordered
    # otherwise derives its own from it (``_keyset_order_state``).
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

        The order is contract (spec-030 Decision 3): the page-size clamp, then the refusal of
        ``first`` with ``last`` (``PaginationArgumentError``), the deadline, the ``totalCount``
        selection walk, and only then the source. A usable ``_WindowedConnectionRows`` marker is
        served from its rows, its count included, with no query; a keyset source goes to the
        package's slicer and any other to ``ListConnection``. Correctness never depends on a
        plan having fired (spec-033 Decision 5).

        An awaitable ``nodes`` is completed first, so every check meets a sync-shaped resolver's
        coroutine in the order it meets an ``async def`` resolver's result (spec-030 Decision 10).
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
        # The request's ``ResourcePolicy.max_page_size`` is a CEILING over the field's /
        # schema's own ``relay_max_results`` (spec-047 Decision 7), resolved once here before
        # any window or slicing path reads it.
        max_results = resolve_relay_max_results(info, max_results)
        guard_first_and_last(first, last, info=info)
        # The cooperative deadline (spec-047 Decision 9), at the one seam every connection
        # shape passes through before this field hands work to the database.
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
            want_count=cls._resolves_total_count
            and connection_total_count_requested(_raw_resolve_info(info)),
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

    ``populate`` (when given) fills the class namespace with the ``totalCount`` variant's
    members; ``description`` is forwarded to ``strawberry.type``. The name comes from the node
    type's ``graphql_type_name``, never its Python ``__name__``, and each further connection of
    one name takes its own qualname (``BranchTypeConnection[1]``), so Strawberry refuses a schema
    serving both instead of merging them (spec-030 Decision 4). It is pinned with ``name=``
    because Strawberry re-cases a class ``__name__`` that carries an underscore: an unpinned
    ``Meta.name = "Cat_Node"`` would publish ``CatNodeconnection``.

    ``definition`` is the caller's captured read, never a fresh one (spec-050 Decision 1).
    """

    def _populate(namespace: dict[str, object]) -> None:
        namespace["_dst_keyset_state"] = declared_cursor_state_for_definition(definition)
        if populate is not None:
            populate(namespace)

    # A connection field declared before ``finalize_django_types()`` reads the
    # entries here first, so a bad one takes the same worded refusal.
    validate_cursor_field_columns(target_type.__name__, definition.model, definition.cursor_field)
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

    Declares ``total_count`` and flips ``_resolves_total_count``. The inherited
    ``resolve_connection`` then attaches the post-filter pre-slice count to the instance, ONLY
    when ``totalCount`` is in the selection set (spec-030 Decision 4).
    """

    def _total_count(self: object) -> int:
        # ``resolve_connection`` sets the attribute whenever the field is selected, or
        # raises first over a source it cannot count.
        return require_instance(read_attr(self, _TOTAL_COUNT_ATTR), int)

    total_count = strawberry.field(
        resolver=_total_count,
        description="Total number of nodes in the connection.",
    )

    def _populate(namespace: dict[str, object]) -> None:
        namespace["__annotations__"] = {"total_count": int}
        namespace["total_count"] = total_count
        namespace["_resolves_total_count"] = True

    # Only the bare variant publishes the base's SDL description.
    return _generate_connection_class(target_type, definition, _populate, description=None)


def _guard_total_count_countable(nodes: object) -> models.QuerySet[models.Model, object]:
    """Return the queryset to count; raise for a non-queryset.

    ``totalCount`` renders ``Int!`` and only a queryset can be counted, so selecting it over any
    other source is a ``GraphQLError`` (spec-030 Decision 7).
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
    # Awaited BEFORE the guard can raise, so a refusal never leaves ``conn_awaitable``
    # unawaited (a ``RuntimeWarning``, a hard failure under ``-W error``). Over an async
    # iterable this reads the page's rows before the refusal.
    conn = await await_maybe(conn_awaitable)
    if want_count:
        setattr(conn, _TOTAL_COUNT_ATTR, await _guard_total_count_countable(nodes).acount())
    return conn


def _connection_type_for(
    target_type: type[DjangoType],
    definition: DjangoTypeDefinition,
) -> type[DjangoConnection[DjangoType]]:
    """Return (and cache) the connection class for a node ``DjangoType``.

    One generated class per node type, cached on ``target_type`` identity. The definition's
    ``connection`` slot (the validated ``Meta.connection``) decides whether it carries
    ``totalCount`` (spec-030 Decision 4). ``definition`` is the caller's captured read: the
    field factory's own, or the finalizer's registry lookup for a synthesized relation.
    """
    cached = _connection_type_cache.get(target_type)
    if cached is not None:
        return cached

    connection_options = definition.connection
    if connection_options and connection_options.get("total_count"):
        connection_type = _build_total_count_connection(target_type, definition)
    else:
        # Never the ``DjangoConnection[target_type]`` alias, which mints offset cursors
        # (spec-030 Decision 4). The description is read from the parent's strawberry
        # definition, so the SDL is byte-for-byte the bare alias's.
        connection_type = _generate_connection_class(
            target_type,
            definition,
            description=get_object_definition(DjangoConnection, strict=True).description,
        )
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

    Both narrow a QuerySet, so over a plain iterable they are refused rather than silently
    ignored (spec-030 Decision 7). The message names both as ``info``'s schema published them.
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

    Raised whatever the selection and the arguments, because the field reorders and re-slices
    its source (spec-030 Decision 7). The visibility seal rejects this shape one step later with
    an author-facing ``ConfigurationError``; this guard stays because the ``resolver=`` contract
    owes the wire its own ``GraphQLError`` before visibility runs. The message names the page
    arguments as ``info``'s schema published them.

    Only that sliced verdict is the package's to state. Reading it runs the source's own
    ``query``, so whatever that read raises comes from the consumer's source and travels as that
    exception for the error policy to classify, never re-raised as client-facing text.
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

    The default-order and optimizer steps of spec-030 Decision 7. Both colors order through
    ``_ordered_for_window``. The async pipeline ends in its own plan step
    (``optimizer/extension.py::apply_connection_optimization_async``) because building a plan
    runs each planned target's ``get_queryset``, which it keeps off the event loop.

    Nothing here is caught: what reading or writing the order raises (a ``FieldError`` for an
    unknown term, a ``TypeError`` for a ``Meta.ordering`` Django's ``models.E014`` check rejects)
    travels as that exception for the error policy to classify, as it does when the plan-time
    window order reads the same declaration.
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
    # Django drops ``Meta.ordering`` from a grouped query, so an order already total is
    # written out there too.
    if ordered != applied or not qs.ordered:
        qs = qs.order_by(*ordered)
    return qs


def _prepare_pipeline_source(
    source: object,
    target_type: type[DjangoType],
    info: Info[object, object],
    *,
    async_guard: Callable[[object, type[DjangoType]], None],
    sidecars: tuple[object, object],
) -> NormalizedSource:
    """Normalize the pipeline source and apply the connection's per-branch guards.

    ``utils/querysets.py::prepared_resolver_source`` owns the order: the async refusal comes
    first, because a value that slips past it is passed through as a plain iterable with the
    ``get_queryset`` hook never run. The connection adds one guard per branch: a non-queryset
    iterable cannot answer ``filter:`` / ``orderBy:``, and a QuerySet must not arrive pre-sliced.

    Returns ``(source, is_queryset)`` so each pipeline keeps its colored visibility step explicit.
    """
    return prepared_resolver_source(
        source,
        target_type,
        async_guard=async_guard,
        non_queryset_guard=functools.partial(
            _guard_sidecar_input_against_non_queryset,
            info=info,
            has_sidecar_input=has_connection_sidecar_input(*sidecars),
        ),
        queryset_guard=functools.partial(_guard_source_not_pre_sliced, info=info),
    )


def _filter_step_runs(filterset_class: type[FilterSet], filter_input: object) -> bool:
    """Whether a connection's filter step runs ``filterset_class`` on ``filter_input``.

    It runs on a supplied ``filter:``, and on an omitted, ``null`` or unset one when the set has
    a ``required`` own filter, so the request answers what ``filter: {}`` answers (spec-030
    Decision 7).
    """
    return is_supplied(filter_input) or filterset_class._requires_bound_form()


def _sidecar_steps(
    definition: DjangoTypeDefinition,
    filter_input: object,
    order_by_input: object,
) -> tuple[_SidecarStep, ...]:
    """Return the ``(set_class, input)`` sidecar steps this call actually applies.

    The ORDER is contractual: filter narrows, then orderBy sorts (spec-030 Decision 7). Both
    colored pipelines and the relation resolver's window test read this one gate, so they cannot
    drift. The ``apply_*`` call stays in each pipeline, where its ``await`` is written, never
    hidden behind a maybe-await.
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
    sidecars: tuple[object, object],
) -> object:
    """Run the composition pipeline on the sync path (spec-030 Decision 7 / Decision 10).

    ``source`` is the consumer ``resolver=`` return or the captured-model default seed. A
    ``Manager`` is coerced to a ``QuerySet``; a ``QuerySet`` runs visibility -> filter ->
    orderBy -> default-order -> optimizer; any other iterable passes through unchanged once the
    guard has refused ``filter:`` / ``orderBy:`` over it. An awaitable is refused before
    normalization: only a plain ``def`` consumer resolver can return one here, and nothing
    would await it.

    ``definition`` is the factory's ONE construction-time read, so the sidecars applied are the
    ones the SDL published (spec-050 Decision 1).
    """
    prepared = _prepare_pipeline_source(
        source,
        target_type,
        info,
        async_guard=reject_awaitable_sync_source,
        sidecars=sidecars,
    )
    if prepared[1] is False:
        return prepared[0]
    qs = apply_type_visibility_sync(
        target_type,
        prepared[0],
        info,
        async_recourse=_CONNECTION_ASYNC_RECOURSE,
        model=definition.model,
    )
    for set_class, step_input in _sidecar_steps(definition, *sidecars):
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
    sidecars: tuple[object, object],
) -> object:
    """Async sibling of ``_pipeline_sync`` - awaits the colored visibility / filter / order steps.

    spec-030 Decision 10 names the resolvers that reach it. A ``Manager`` source is coerced in
    one ``sync_to_async`` worker first, since its ``all()`` can query. A value that is STILL
    awaitable here is a nested async resolver's inner awaitable: it would pass the non-queryset
    guard and skip visibility entirely, so ``reject_residual_async_source`` refuses it first.
    """
    prepared = _prepare_pipeline_source(
        await manager_queryset_async(source),
        target_type,
        info,
        async_guard=reject_residual_async_source,
        sidecars=sidecars,
    )
    if prepared[1] is False:
        return prepared[0]
    qs = await apply_type_visibility_async(
        target_type,
        prepared[0],
        info,
        model=definition.model,
    )
    for set_class, step_input in _sidecar_steps(definition, *sidecars):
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
    sidecars: tuple[object, object],
) -> AwaitableOrValue[object]:
    """Run the pipeline for a sync-shaped resolver, colored by the executor driving this call.

    A ``QuerySet`` or ``Manager`` source under the asynchronous executor is handed back as
    ``_pipeline_async``'s coroutine, which ``DjangoConnection.resolve_connection`` awaits before
    slicing; anything else runs ``_pipeline_sync`` (spec-030 Decision 10). The executor is asked
    only for a queryset source, which keeps the synchronous executor under a running loop
    refusing exactly the sources it cannot complete, as the list field's sync wrapper does.
    """
    queries = isinstance(source, models.QuerySet) or is_manager(source)
    pipeline = _pipeline_async if queries and async_execution() else _pipeline_sync
    return pipeline(
        target_type,
        source,
        info,
        definition=definition,
        sidecars=sidecars,
    )


def _connection_arguments(definition: DjangoTypeDefinition) -> list[StrawberryArgument]:
    """Return the connection field's sidecar arguments for its ``StrawberryField.arguments``.

    ``filter`` / ``order_by``, each published only for a sidecar the type declares (spec-030
    Decision 6). The two input-type helpers also record the set in the orphan-validation
    ledgers, so no separate ``.add(...)`` is needed or wanted.
    The ``search:`` argument is NOT generated (search is the planned spec-063 surface).
    """
    # Imported when a field is built, not at module scope: ``import
    # django_strawberry_framework`` pulls in ``connection`` via ``__init__``, so it would
    # import ``filters`` too, breaking the lazy-subpackage contract pinned by
    # ``tests/filters/test_finalizer.py::test_registry_clear_works_without_filters_imported``.
    # ``list_field.py::_order_by_annotation`` defers ``orders`` the same way.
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
        return await _pipeline_async(
            target_type,
            await resolver(root, info),
            info,
            definition=definition,
            sidecars=connection_sidecar_inputs_from_kwargs(kwargs),
        )

    return _resolve


def _sync_connection_resolver(
    target_type: type[DjangoType],
    resolver: Callable[..., object] | None,
    definition: DjangoTypeDefinition,
) -> Callable[..., object]:
    """Return ``_build_connection_resolver``'s sync branch: seed or call, then pipe.

    ONE sync body serves the default field, a plain ``def`` resolver and a declared
    async-generator resolver, for which ``is_async_callable`` is deliberately False: Strawberry's
    async executor consumes its ``AsyncIterable`` directly, and
    ``utils/querysets.py::reject_async_iterable_in_sync_context`` refuses it under
    ``execute_sync``.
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
        return _pipeline_for_executor(
            target_type,
            source,
            info,
            definition=definition,
            sidecars=connection_sidecar_inputs_from_kwargs(kwargs),
        )

    return _resolve


def _build_connection_resolver(
    target_type: type[DjangoType],
    resolver: Callable[..., object] | None,
    definition: DjangoTypeDefinition,
) -> Callable[..., object]:
    """Build the field resolver: the pipeline body plus its ``Iterable[target_type]`` return.

    Strawberry fixes a field's sync/async resolver chain at schema-build time from whether the
    resolver is ``async def``, so the resolver's SHAPE is chosen here once, while the pipeline's
    COLORING is chosen per call (spec-030 Decision 10).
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

    It hands ``resolve_connection`` the window the walker prefetched, or runs the per-parent
    pipeline from the parent's relation manager (spec-032 Decision 6, spec-033 Decision 5):

    - ``accessor_name`` reads the rows off the instance and ``relation_field_name`` keys the
      window. The two DIVERGE for a reverse relation without ``related_name`` (``book_set`` and
      ``book``).
    - ``declaring_type`` is the ``DjangoType`` whose ``Meta`` declared this relation, the
      ``parent_type`` the walker keyed the planned connection under.
    - ``definition`` is the TARGET's, resolved once by the finalizer; the resolver never reads
      the target class.

    Only the window published under this field's own resolver key is read: rows another field's
    window loaded on the same row are never this field's page. An active sidecar value or a
    required own filter takes the per-parent pipeline, whose read is reported to strictness
    (spec-033 Decision 8). The one silent case is a relation planned without a window, whose
    malformed pagination arguments the field answers with its own error.
    """

    def _resolve(root: object, info: Info[object, object], **kwargs: object) -> object:
        # The window planned for this very field, published under the branch-sensitive
        # resolver key the plan recorded it under; its attributes hold its rows alone.
        planned = planned_window(
            resolver_key(declaring_type, relation_field_name, runtime_path_from_info(info)),
        )
        read_source = functools.partial(related_manager_rows, root, accessor_name, hooked=True)
        window_rows: object = next(
            (
                read_attr(root, to_attr)
                for to_attr in (() if planned is None else planned.to_attrs)
                if hasattr(root, to_attr)
            ),
            None,
        )
        sidecars = connection_sidecar_inputs_from_kwargs(kwargs)
        # A window holds the rows no filter or order step narrows or sorts. A target set
        # with a ``required`` own filter runs its filter step with ``filter:`` omitted too.
        steps = _sidecar_steps(definition, *sidecars)
        if is_list(window_rows) and not steps:
            # The marker carries a fallback factory, NOT a prebuilt connection: that would be
            # fed back through ``resolve_connection`` as the node iterable.
            return _WindowedConnectionRows(
                rows=window_rows,
                fallback=_build_windowed_fallback(
                    target_type,
                    read_source,
                    info,
                    definition,
                    relation_field_name,
                ),
                planned=planned,
            )
        # Whether the per-parent pipeline reads page rows or counts depends on the
        # requested fields; strictness hears why it runs (spec-033 Decision 8).
        reason = "not window-planned; resolving per-parent"
        if has_connection_sidecar_input(*sidecars):
            reason = "not window-planned: selection carries filter/orderBy; resolving per-parent"
        elif steps:
            reason = (
                "not window-planned: target filter set has a required filter; resolving per-parent"
            )
        elif planned is not None:
            reason = "planned window not loaded on this row; resolving per-parent"
        known = planned is None and relation_is_planned(info, declaring_type, relation_field_name)
        relation = RelationRead(info, relation_field_name, reason, reported=known)
        if planned is None:
            relation.report()
        return _relation_pipeline(
            target_type,
            read_source,
            info,
            definition,
            relation,
            sidecars=sidecars,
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

    The annotation states the resolved value, as ``strawberry.field``'s own overloads
    do, so a consumer's class-body ``items: DjangoConnection[T] = DjangoConnectionField(T)``
    type-checks.

    Meta-only derivation (spec-030 Decision 5): the ``filter:`` / ``orderBy:`` arguments come
    from the type's ``Meta.filterset_class`` / ``Meta.orderset_class`` and the ``totalCount``
    opt-in from ``Meta.connection``; no keyword argument overrides them. A target that is not a
    registered, Relay-Node-shaped ``DjangoType`` raises ``ConfigurationError`` here.

    Consumer ``resolver=`` contract: the resolver is invoked as ``resolver(root, info)`` and
    returns only the BASE queryset / manager / iterable, to which the pipeline applies
    visibility and the ``filter:`` / ``orderBy:`` arguments. A resolver that declares its own
    ``filter`` / ``order_by`` parameters will not be handed them.
    """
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

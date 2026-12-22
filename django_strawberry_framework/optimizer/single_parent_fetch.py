"""Runtime single-parent degenerate fast path for the windowed nested prefetch.

The ORM window filters child rows by their partitioned row number
(``plans.py::apply_window_pagination``). A single-parent page can run a plain
filtered, ordered ``LIMIT``, which can stop early with a compatible index.

For an eligible plan, ``WindowedPrefetchStrategy.plan`` wraps the windowed
queryset as a ``SingleParentWindowQuerySet`` and caches it with its spec in
the ``Prefetch``.
On each fetch the wrapper checks the current setting, the query shape and
the effective parent link values. One value after removing NULLs and
duplicates can qualify for the plain page query. ``_fetch_single_parent_rows``
runs it from the pristine child queryset and synthesizes ``_dst_row_number``.
The superclass runs the prepared ORM window whenever recognition declines.

A keyset first page uses the planned order, including order from a target
``get_queryset`` hook or manager, and the same cursor vocabulary as the window
(``plans.py::effective_cursor_state`` and ``connection.py::_consume_window``).

The default ``node(id:)`` resolver (``types/relay.py::_resolve_nodes_default``)
returns model instances for the explicit IDs. The extension plans queryset
results, so a root connection or filtered list that yields one parent can
reach this optimization.

The shortcut requires a direct child foreign key. Django attaches M2M rows
using through-table values selected by its prefetch manager. The plain
child queryset does not supply those values.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, ClassVar

from django.db.models import QuerySet
from typing_extensions import override

from django_strawberry_framework.conf import SINGLE_PARENT_FAST_PATH_KEY, settings
from django_strawberry_framework.utils._narrowing import is_str, read_attr, require
from django_strawberry_framework.utils.connections import window_range_plan

from . import logger
from .join_taxonomy import LateralJoinShape
from .nested_fetch import (
    NestedConnectionRequest,
    RecognizedFetchQuerySet,
    selected_cols,
    unwindowable_child_queryset_reason,
)
from .plans import WINDOW_ROW_NUMBER

if TYPE_CHECKING:
    from django.db import models

    from .plans import OrderEntry


@dataclass(frozen=True)
class SingleParentWindowSpec:
    """Planned inputs and comparison values for the plain page query.

    The pristine child queryset carries the projection and deeper prefetches
    from before pagination. The fetch filters the child FK attname by the
    declared target field value on the parent and reapplies the planned order
    with ``order_by()``. The link's table and column identify Django's fetch-time
    parent ``__in``. The bound includes an extra row when the plan requests a
    next-page probe.

    The planned ``select_related`` and ``(table, attname, column)`` projection let the
    recognizer compare the prepared window with the pristine re-query, including
    fields stored on a multi-table inheritance parent. A keyset first page
    without a seek can use this spec.
    """

    pristine_child_queryset: QuerySet[models.Model]
    order_by: tuple[OrderEntry, ...]
    parent_link_attname: str
    parent_link_column: str
    parent_link_table: str
    fetch_limit: int
    select_related: bool | dict[str, object]
    select_projection: tuple[tuple[str, str, str], ...]


def single_parent_spec(request: NestedConnectionRequest) -> SingleParentWindowSpec | None:
    """Resolve the plain first-page spec or leave the request to the ORM window.

    Spec-033 Decision 4 limits the shortcut to a forward, bounded positive
    page starting at offset zero, with no seek or partition count. Counted
    pages need the window's partition count.

    Class rebinding requires a plain Django ``QuerySet`` to preserve its cloning
    and iteration behavior. The join classifier must resolve a direct,
    single-column child ``ForeignKey`` for the plain filter.
    """
    if request.keyset_seek is not None:
        return None
    if request.with_total_count or request.reverse:
        return None
    if type(request.child_queryset) is not QuerySet:
        return None
    join = request.join
    if join.lateral_shape is not LateralJoinShape.DIRECT_FK or join.parent_link_field is None:
        return None
    range_plan = window_range_plan(
        offset=request.offset,
        limit=request.limit,
        reverse=request.reverse,
        next_page_probe=request.next_page_probe,
    )
    # ``plain_first_page`` implies a bounded ``limit``, so the fetch limit is set.
    fetch_limit = range_plan.fetch_limit
    if not range_plan.plain_first_page or fetch_limit is None:
        return None
    parent_link_field = join.parent_link_field
    return SingleParentWindowSpec(
        pristine_child_queryset=request.child_queryset,
        order_by=tuple(request.order_by),
        parent_link_attname=parent_link_field.attname,
        parent_link_column=parent_link_field.column,
        parent_link_table=request.child_queryset.model._meta.db_table,
        fetch_limit=fetch_limit,
        select_related=request.child_queryset.query.select_related,
        select_projection=_select_projection(request.child_queryset),
    )


class SingleParentWindowQuerySet(RecognizedFetchQuerySet):
    """A windowed-prefetch queryset that runs the plain page query when it can.

    Constructed only by ``WindowedPrefetchStrategy`` (via
    ``RecognizedFetchQuerySet.rebind``). The clone-surviving spec + the
    recognized-rows-or-windowed-body ``_fetch_all`` contract is the shared
    ``nested_fetch.py::RecognizedFetchQuerySet`` skeleton; this subclass
    supplies the single-parent spec slot and the
    ``_fetch_single_parent_rows`` recognizer (a multi-parent fetch is just
    another unrecognized shape - the windowed body runs).
    """

    _dst_spec_attr: ClassVar[str] = "_dst_single_parent_spec"
    _dst_single_parent_spec: SingleParentWindowSpec | None = None

    @override
    def _fetch_recognized_rows(self) -> list[models.Model] | None:
        return _fetch_single_parent_rows(self)


def _fetch_single_parent_rows(queryset: SingleParentWindowQuerySet) -> list[models.Model] | None:
    """Execute the plain page when one parent link and the planned query match.

    The shortcut requires the live setting, the planned order and row-number
    annotation name, the captured range predicates, and the planned
    ``select_related``. After recognizing one effective parent link, compare the
    projection before re-querying.
    The shared wrapper runs the prepared window when this returns ``None``.
    """
    spec = queryset._dst_single_parent_spec
    if spec is None:
        return None
    # Reused plans also observe changes to the setting at fetch time.
    if not read_attr(settings, SINGLE_PARENT_FAST_PATH_KEY, True):
        return None
    if unwindowable_child_queryset_reason(queryset) is not None:
        return None
    query = queryset.query
    if query.extra or query.extra_tables or query.group_by is not None:
        return None
    if set(query.annotations) != {WINDOW_ROW_NUMBER}:
        return None
    # The pristine child queryset must load the same related objects as the window.
    if query.select_related != spec.select_related:
        return None
    planned = queryset._planned_parent_in(
        spec.order_by,
        column=spec.parent_link_column,
        table=spec.parent_link_table,
    )
    if planned is None:
        return None
    unique, residue = planned
    if residue or len(unique) != 1:
        return None
    # Only the plain re-query needs the comparison with the prepared window.
    if _select_projection(queryset) != spec.select_projection:
        return None
    (pid,) = unique
    # ``.using`` honors the prefetch/router alias the fetch runs under; the
    # pristine clone carries the same projection/nested prefetches the windowed
    # body would, so the synthesized rows satisfy the same ``to_attr`` contract.
    child_qs = spec.pristine_child_queryset.using(queryset.db)
    rows = list(
        child_qs.filter(**{spec.parent_link_attname: pid}).order_by(*spec.order_by)[
            : spec.fetch_limit
        ],
    )
    # At offset zero, forward row numbers match the window's absolute numbers.
    # A requested probe raises the SQL limit by one. An extra row, if returned,
    # has number limit + 1. The shared consumer applies its count-free rules
    # to the rows and the planned range.
    for index, row in enumerate(rows):
        setattr(row, WINDOW_ROW_NUMBER, index + 1)
    logger.debug(
        "Optimizer: single-parent fast path fetched %d row(s) for parent %r via %s",
        len(rows),
        pid,
        spec.parent_link_attname,
    )
    return rows


def _select_projection(queryset: QuerySet[models.Model]) -> tuple[tuple[str, str, str], ...]:
    """Return the loaded ``(table, attname, column)`` projection in concrete-field order.

    The fingerprint of what the windowed body loads for ``queryset``, multi-table
    inheritance parent columns included: each ``Col`` is keyed by the table its
    join alias names, since an alias is per-query state and a table is not.
    """
    query, cols = selected_cols(queryset)
    return tuple(
        (
            query.alias_map[column.alias].table_name,
            column.target.attname,
            require(column.target.column, is_str),
        )
        for column in cols
    )

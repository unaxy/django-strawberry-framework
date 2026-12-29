"""Shared connection contracts for sidecars, fetch modes, offset cursors, windows, and page bounds.

The nested connection planner and the Relay resolver read a connection's arguments through
these rules, so the window planned is the window read: the window bounds, the offset page
validator, the ``first`` + ``last`` guard, the sidecar activity predicates and the window
``to_attr`` grammar. A ``to_attr`` the two spell differently reads as an unplanned connection
and silently falls back per parent.

The nested planner and resolver import this module without a dependency cycle. The resolver
reads Strawberry's coerced arguments. The planner reads graphql-core's coerced arguments
through ``optimizer/selections.py::python_arguments``.
"""

from __future__ import annotations

import re
import sys
from bisect import bisect_right
from dataclasses import dataclass
from enum import Enum
from operator import attrgetter
from typing import TYPE_CHECKING, TypeGuard, TypeVar, cast

from graphql import GraphQLError
from strawberry import Info
from strawberry.relay.utils import SliceMetadata, from_base64, to_base64
from strawberry.schema.config import StrawberryConfig

from django_strawberry_framework.exceptions import DjangoStrawberryFrameworkError, OptimizerError
from django_strawberry_framework.resource_policy import effective_bound, policy_from_info

from ._queryset_private import WINDOW_ATTR_PREFIX
from .errors import PAGINATION_INVALID_ERROR_CODE, coded_error_extensions
from .input_values import is_inactive_value
from .typing import published_argument_wire_name, schema_config_from_info

if TYPE_CHECKING:
    from collections.abc import Iterable, Mapping

    from strawberry.types.unset import UnsetType

    from .typing import EitherInfo

_FirstT = TypeVar("_FirstT")
_LastT = TypeVar("_LastT")
_RowT = TypeVar("_RowT")
_SuppliedT = TypeVar("_SuppliedT")

# The connection sidecar arguments' Python names: the keys of a resolver's
# ``**kwargs`` and of the planner's ``python_arguments`` alike, whatever wire
# names the schema's ``NameConverter`` publishes them under.
CONNECTION_FILTER_KWARG = "filter"
CONNECTION_ORDER_KWARG = "order_by"

#: The Relay pagination arguments' Python names. A nested connection's plan bakes their
#: values, so on a non-root field they key the plan cache (spec-033 Decision 7).
PAGINATION_KWARGS = frozenset(
    {
        "first",
        "last",
        "before",
        "after",
    },
)

#: Rows overfetched to detect another row in the fetch direction. A window probe
#: answers ``hasNextPage``. A materialized keyset page uses the extra row for
#: ``hasNextPage`` in forward order or ``hasPreviousPage`` in backward order.
NEXT_PAGE_PROBE_ROWS = 1


# basedpyright: ``GraphQLError.__init__`` calls ``super().__init__(message)``, which reaches
# ``BaseException.__init__`` through the package base (it defines no ``__init__``)
class PaginationArgumentError(GraphQLError, DjangoStrawberryFrameworkError):  # pyright: ignore[reportUnsafeMultipleInheritance]
    """A connection's pagination argument was invalid.

    Raised for an offset or keyset ``after`` / ``before`` cursor the connection does not
    accept, a negative or over-cap ``first`` / ``last``, and ``first`` supplied together with
    ``last``.

    Dual-inherits ``GraphQLError`` (so the rejection travels the wire as the field's own error
    entry, which the production error policy treats as a deliberate client-facing statement)
    and ``DjangoStrawberryFrameworkError`` (so consumers can catch it alongside any other
    framework error). Every instance carries ``extensions={"code": "PAGINATION_INVALID"}``, set
    here so no raise site spells it, and a client branches on the code rather than the prose.

    Raised only where the package validates an argument, never by catching an exception and
    re-raising its text: an exception from a consumer source or from row hydration is not a
    pagination statement, so the policy masks it.
    """

    def __init__(self, message: str) -> None:
        """Build the rejection with ``message`` and the pagination error code."""
        super().__init__(message, extensions=coded_error_extensions(PAGINATION_INVALID_ERROR_CODE))


class UnwindowableConnection(Exception):  # noqa: N818 - control-flow signal, not a surfaced error
    """Internal signal: this pagination shape cannot be served by a windowed prefetch.

    Raised for a page the SQL row-number window cannot reproduce: ``after`` + ``last`` with no
    ``before``, an inverted ``after`` / ``before`` interval, and a keyset page with ``before``
    or a ``last``-only shape. It falls back per parent rather than being approximated (spec-033
    Decision 6).

    A control-flow sentinel, deliberately NOT a ``DjangoStrawberryFrameworkError`` and NOT a
    ``PaginationArgumentError``: the planner catches the pagination *error* to leave a
    selection unplanned while still recording the field as accounted for (it will raise its OWN
    error), but must leave THIS shape with no ``planned_resolver_keys`` entry, so the
    per-parent access stays visible to the strictness contract.
    """


def connection_sidecar_inputs_from_kwargs(
    kwargs: Mapping[str, object],
) -> tuple[object, object]:
    """Extract ``(filter_input, order_by_input)`` from a kwargs/arguments dict.

    Both callers key by Python name: a resolver passes its ``**kwargs``, the planner a
    selection's ``python_arguments``.
    """
    return kwargs.get(CONNECTION_FILTER_KWARG), kwargs.get(CONNECTION_ORDER_KWARG)


def is_supplied(value: _SuppliedT | UnsetType | None) -> TypeGuard[_SuppliedT]:
    """Return whether the effective argument value is active.

    ``None`` and Strawberry UNSET are inactive. A non-null GraphQL variable default
    is active even when the variables payload omits it. See
    ``utils/input_values.py::is_inactive_value`` for the shared inactive-value rule.

    Only a ``True`` answer narrows the value, excluding ``UnsetType`` and ``None``.
    """
    return not is_inactive_value(value)


def is_backward_shape(first: object, last: object) -> bool:
    """Return whether the pagination arguments describe a BACKWARD (``last``-only) page.

    ``last`` was given as an ``int`` and ``first`` was not. A site that reads ``before``
    differently adds that term at its own call site.
    """
    return isinstance(last, int) and not isinstance(first, int)


def guard_first_and_last(first: object, last: object, *, info: EitherInfo | None = None) -> None:
    """Raise ``PaginationArgumentError`` when both ``first`` and ``last`` are supplied.

    Strawberry's ``SliceMetadata.from_arguments`` applies ``first`` then ``last`` without a
    mutual-exclusivity check (spec-030 Decision 3).
    ``connection.py::DjangoConnection.resolve_connection`` runs this before any page is built,
    and both window derivations run it first, so the planner plans no window for the pair.
    """
    if is_supplied(first) and is_supplied(last):
        first_name = published_page_argument_name(info, "first")
        last_name = published_page_argument_name(info, "last")
        raise PaginationArgumentError(
            f"Connection arguments `{first_name}` and `{last_name}` are mutually exclusive; "
            "supply only one.",
        )


def page_arguments(
    first: _FirstT,
    last: _LastT,
    *,
    cap: int,
) -> tuple[_FirstT | int, _LastT | None]:
    """Return the ``(first, last)`` every connection page is sliced with, offset and keyset alike.

    ``last: 0`` with no ``int`` ``first`` is the ``first: 0`` page (before strawberry-graphql
    0.343.1 the engine slices ``edges[-0:]``, the whole list). Before 0.343.2 ``SliceMetadata``
    applies its default page only when no ``before`` cursor set ``end``; with neither page
    argument an ``int``, the page is ``first = cap`` (graphene-django's rule), so every page is
    bounded by ``cap``.
    """
    if last == 0 and not isinstance(first, int):
        return 0, None
    if isinstance(first, int) or isinstance(last, int):
        return first, last
    return cap, last


def has_connection_sidecar_input(filter_input: object, order_by_input: object) -> bool:
    """Return whether either effective sidecar input is active."""
    return is_supplied(filter_input) or is_supplied(order_by_input)


def has_connection_sidecar_kwargs(kwargs: Mapping[str, object]) -> bool:
    """Return whether the effective arguments contain an active sidecar.

    The nested planner's fallback predicate and the resolver's window gate share
    this rule. Both read a target set's ``required`` own filter separately because
    it runs its filter step even without a ``filter:`` argument
    (``django_strawberry_framework/filters/sets.py::FilterSet._requires_bound_form``).
    """
    return has_connection_sidecar_input(*connection_sidecar_inputs_from_kwargs(kwargs))


def relation_connection_to_attr(relation_field_name: str, response_key: str | None = None) -> str:
    """Return the package-reserved ``to_attr`` a relation connection window lands on.

    The one owner of the attribute grammar (spec-033 Decision 4). The planner names each window
    with it (``optimizer/plans.py::OptimizationPlan.name_window``, which numbers a name another
    window holds) and publishes the name, which the resolver reads back.

    The name must never hold ``__``: Django splits ``prefetch_to`` on ``LOOKUP_SEP``. So ``$``
    delimits the response key, and the key's underscores and a leading underscore of the
    relation name (which would meet the ``_dst_`` prefix) are escaped to ``$``. Django's checks
    refuse a field or reverse query name that contains ``__`` or ends in ``_``, so nothing else
    can spell one.
    """
    field = (
        f"${relation_field_name[1:]}"
        if relation_field_name.startswith("_")
        else relation_field_name
    )
    if response_key is None:
        return f"{WINDOW_ATTR_PREFIX}{field}_connection"
    escaped_key = response_key.replace("_", "$")
    return f"{WINDOW_ATTR_PREFIX}{field}${escaped_key}_connection"


class FetchMode(Enum):
    """The single fetch policy one window shape + its selection observers imply.

    The planner derives ``with_total_count`` (``COUNTED``) and ``next_page_probe`` (``PROBED``)
    from it, so count and probe are mutually exclusive. The resolver never recomputes it
    (``WindowRangePlan.fetch_mode``).

    * ``COUNTED``: annotate the per-partition count. ``totalCount`` is observed, or the page is
      ``first: 0``, whose marker row carries the count of an empty page.
    * ``PROBED``: ``hasNextPage`` is observed but ``totalCount`` is not, on a forward page with
      a positive ``limit``. One overfetched row answers it.
    * ``CONSTANT_FALSE``: neither. An unbounded forward page ends at the partition tail and a
      reversed ``last``-only page IS the tail, so an observed ``hasNextPage`` is ``False``.
    * ``NONE``: neither. A bounded forward page with no count-derived field observed.
    """

    COUNTED = "counted"
    PROBED = "probed"
    CONSTANT_FALSE = "constant_false"
    NONE = "none"

    def answers(self, other: FetchMode) -> bool:
        """Whether a window fetched in this mode answers a page of the same window needing ``other``.

        A count answers every observer, and a page observing nothing is answered by any
        fetch. One window is never both ``PROBED`` and ``CONSTANT_FALSE``: its shape decides.
        """
        return other in (self, FetchMode.NONE) or self is FetchMode.COUNTED


def _is_probe_shape(*, limit: int | None, reverse: bool) -> bool:
    """Whether a window SHAPE can answer ``hasNextPage`` from an n+1 probe.

    Every forward page with a positive ``limit``, at any offset (``window_range_plan`` refuses
    a negative one).
    """
    return not reverse and limit is not None and limit > 0


@dataclass(frozen=True)
class WindowRangePlan:
    """The pure window-range decisions one ``(offset, limit, reverse)`` slice implies.

    Shared by the ORM window renderer and lateral SQL renderer so bounds and marker rows cannot
    drift. ``limit`` is normalized (Relay's ``sys.maxsize`` sentinel becomes ``None`` = no
    upper bound); ``lower_bound`` is the exclusive forward-row-number floor; ``upper_bound`` is
    the inclusive ceiling; ``add_marker_rows`` keeps each partition's absolute first row, which
    tells an empty page from a childless parent; ``plain_first_page`` marks the offset-0
    ``first: N`` shape a renderer may express as plain ``ORDER BY`` / ``LIMIT``. A counted
    keyset window has that shape too and is never rendered that way.

    ``next_page_probe`` marks a window that fetches ONE sentinel row past the page, whose
    presence answers ``hasNextPage`` without a count that scans the whole partition. The
    renderers use ``fetch_upper_bound`` and ``fetch_limit``, which include the sentinel;
    ``split_window_rows`` reads the page bounds, which do not. The count policy is NOT a stored
    field: the planner derives it from ``fetch_mode``.
    """

    offset: int
    limit: int | None
    reverse: bool
    lower_bound: int | None
    upper_bound: int | None
    add_marker_rows: bool
    plain_first_page: bool
    next_page_probe: bool = False

    @property
    def _probe_increment(self) -> int:
        """The extra row count added to each fetch bound.

        The increment is zero when the window probe is off. The fallback keyset page
        adds the same constant whenever it fetches page rows.
        """
        return NEXT_PAGE_PROBE_ROWS if self.next_page_probe else 0

    @property
    def fetch_upper_bound(self) -> int | None:
        """The inclusive row-number ceiling: the page bound, plus the probe row if active."""
        if self.upper_bound is None:
            return None
        return self.upper_bound + self._probe_increment

    @property
    def fetch_limit(self) -> int | None:
        """The lateral first-page ``LIMIT``: the page limit, plus the probe row if active."""
        if self.limit is None:
            return None
        return self.limit + self._probe_increment

    @property
    def probe_shape(self) -> bool:
        """Whether this window's SHAPE can answer ``hasNextPage`` from an n+1 probe.

        Observer-free: ``fetch_mode`` layers the selection observers on.
        """
        return _is_probe_shape(limit=self.limit, reverse=self.reverse)

    @property
    def constant_false_shape(self) -> bool:
        """Whether this window's SHAPE serves ``hasNextPage`` as a constant ``False``.

        True for the unbounded forward page and the reversed ``last``-only page. ``fetch_mode``
        checks this only after ``COUNTED``.
        """
        return self.limit is None or self.reverse

    def fetch_mode(self, *, has_next_selected: bool, total_selected: bool) -> FetchMode:
        """Resolve the ONE ``FetchMode`` this window + selection observers imply.

        The planner calls it with the ``totalCount`` / ``hasNextPage`` observers of the merged
        selection. The resolver deliberately does NOT: same-argument aliases share one window
        planned from the MERGED selection, so a mode derived again from one response key's
        ``info`` would drift from the one fetched. It reads the window's rows, or the published
        plan's mode where there are none (``connection.py::_resolve_from_window``).
        """
        if total_selected or self.limit == 0:
            return FetchMode.COUNTED
        if self.probe_shape and has_next_selected:
            return FetchMode.PROBED
        if self.constant_false_shape:
            return FetchMode.CONSTANT_FALSE
        return FetchMode.NONE


def window_range_plan(
    *,
    offset: int,
    limit: int | None,
    reverse: bool,
    next_page_probe: bool = False,
    keyset_counted: bool = False,
) -> WindowRangePlan:
    """Resolve one slice window into its shared ``WindowRangePlan``.

    ``limit`` of ``None`` or Relay's ``sys.maxsize`` means "no upper bound" (the offset floor
    still applies). A negative ``limit`` or ``offset`` raises ``OptimizerError``: read as
    unbounded, or as an absolute SQL row-number floor, it would fetch the wrong rows in both
    renderers.

    ``next_page_probe`` is honored on a forward page with a positive ``limit`` that is not
    ``keyset_counted``, and ignored everywhere else, so a caller may pass the raw decision
    through without re-checking the shape.

    ``keyset_counted`` marks the COUNTED keyset-seek window. Its row numbers are PAGE-RELATIVE
    (a filtered running count: pre-seek rows carry 0), so it keeps an EXCLUSIVE FLOOR at row 0
    even when the offset is 0, and its empty page is AMBIGUOUS exactly like an overshot
    ``after:`` offset, so it plans marker rows. The count-free keyset window seeks in the base
    ``WHERE`` instead (its rows number 1..N natively) and never sets this flag.
    """
    if offset < 0:
        raise OptimizerError("A connection window offset cannot be negative.")
    if limit is not None and limit < 0:
        raise OptimizerError("A connection window limit cannot be negative.")
    if limit == sys.maxsize:
        limit = None
    lower_bound = offset if (offset or keyset_counted) else None
    upper_bound = (limit if reverse else offset + limit) if limit is not None else None
    # An overshot ``after:`` (``offset > 0``) and ``first: 0`` (``limit == 0``) both
    # yield an empty page for a parent whose children all sit outside the range AND
    # for a parent with no children at all; spec-033 Decision 5 disambiguates these
    # AMBIGUOUS shapes with marker rows. Reversed (``last``-only) windows never plan
    # markers.
    ambiguous = keyset_counted or (not reverse and (offset > 0 or limit == 0))
    plain_first_page = not reverse and offset == 0 and limit is not None and limit > 0
    probe_shape = _is_probe_shape(limit=limit, reverse=reverse)
    return WindowRangePlan(
        offset=offset,
        limit=limit,
        reverse=reverse,
        lower_bound=lower_bound,
        upper_bound=upper_bound,
        add_marker_rows=ambiguous and (lower_bound is not None or upper_bound is not None),
        plain_first_page=plain_first_page,
        next_page_probe=next_page_probe and probe_shape and not keyset_counted,
    )


def assert_window_fetch_mode(range_plan: WindowRangePlan, *, with_total_count: bool) -> None:
    """Enforce the probe/count mutual-exclusion contract on a RESOLVED window plan.

    A window that engages the ``hasNextPage`` probe must NOT also annotate the partition count:
    the resolver infers "no probe" from a present ``_dst_total_count`` and would pass the
    sentinel through as a real edge (``connection.py::_resolve_from_window``). The check reads
    the EFFECTIVE flag: a request ``window_range_plan`` dropped may coexist with the count.

    Raises the loud ``OptimizerError`` rather than silently normalizing one flag. It is not a
    ``ValueError`` / ``TypeError``, so the planner's leave-unplanned pagination handlers
    (``optimizer/nested_planner.py``) cannot swallow it.
    """
    if with_total_count and range_plan.next_page_probe:
        raise OptimizerError(
            "A count-free hasNextPage probe window (next_page_probe) cannot also "
            "annotate the partition count (with_total_count): the resolver would "
            "pass the overfetched sentinel row through as a real edge. These fetch "
            "modes are mutually exclusive.",
        )


def split_window_rows(
    rows: Iterable[_RowT],
    range_plan: WindowRangePlan,
    *,
    row_number: str,
) -> tuple[list[_RowT], bool]:
    """Split annotated window ``rows`` into page rows and dropped sentinel rows.

    Return ``(page_rows, probe_row_seen)``. A bounded forward offset page can
    carry both the partition marker and the probe sentinel.

    - ``add_marker_rows`` and ``next_page_probe`` (the composed offset page): the
      page proper is ``offset < rn <= upper_bound``; the marker (``rn == 1``) and
      the probe sentinel (``rn == fetch_upper_bound``) are both excluded from it.
      Every non-empty partition returns its marker, so a second dropped row is
      the sentinel. ``probe_row_seen`` reports it, which IS ``hasNextPage``.
    - ``add_marker_rows`` alone: the marker distinguishes an empty page from a
      childless parent. The page includes rows past the offset, and a zero limit
      returns no edges. A counted keyset page uses a page-relative row number
      and a floor of zero, keeping the partition's first row when it belongs
      to that page. ``probe_row_seen`` is ``False``.
    - ``next_page_probe`` alone (the count-free plain-first-page overfetch): the
      window fetched one row past the page (``rn == upper_bound + 1``). The page
      is the rows up to ``upper_bound``; ``probe_row_seen`` reports whether the
      sentinel was present, which IS ``hasNextPage`` - no ``_dst_total_count``
      needed.

    Render-agnostic: works identically for the ORM window and the lateral SQL
    because both keep FORWARD row numbers and the lateral fast branch computes
    ``rn`` BEFORE its ``LIMIT`` applies, so the sentinel is always the
    ``rn == upper_bound + 1`` row regardless of which renderer produced it.
    """
    # The outer ``ORDER BY`` may return copies of one row in either order; their numbers decide.
    rank = attrgetter(row_number)
    row_list = sorted(rows, key=rank)
    offset, upper_bound = range_plan.offset, range_plan.upper_bound
    if range_plan.next_page_probe and upper_bound is not None:
        start = bisect_right(row_list, offset, key=rank)
        stop = bisect_right(row_list, upper_bound, lo=start, key=rank)
        page_rows = row_list[start:stop]
        # Rows outside the page are the marker (offset pages) and the sentinel.
        return page_rows, len(page_rows) + int(range_plan.add_marker_rows) < len(row_list)
    if range_plan.add_marker_rows:
        if range_plan.limit == 0:
            return [], False
        return row_list[bisect_right(row_list, offset, key=rank) :], False
    return row_list, False


@dataclass(frozen=True)
class ConnectionWindowBounds:
    """The slice window ``(offset, limit, reverse)`` derived from pagination args.

    ``limit is None`` means no upper bound, which neither derivation below returns, since
    ``page_arguments`` bounds every page. ``reverse`` marks the ``last``-only backward window
    whose bound is the literal ``last`` rather than the unbounded ``SliceMetadata.expected``.
    """

    offset: int
    limit: int | None
    reverse: bool


#: The canonical index an offset cursor carries, matched in full. ``[0-9]`` is the ten ASCII
#: digits only: ``str.isdigit`` also accepts digits ``int()`` raises on (a superscript such as
#: ``U+00B2``), and Unicode ``\d`` digits ``int()`` reads as a second spelling of an index
#: (``U+0661`` for ``1``). At most as many digits as ``sys.maxsize``, the exclusive upper bound
#: of an index, so a longer payload is rejected before ``int()`` converts it.
_OFFSET_CURSOR_INDEX_PATTERN = re.compile(rf"0|[1-9][0-9]{{0,{len(str(sys.maxsize)) - 1}}}")

#: ``SliceMetadata``'s foreign-cursor rejection, worded as Strawberry words it.
_NON_EXISTING_VALUE = "contains a non-existing value."


def published_page_argument_name(
    info: EitherInfo | None,
    argument: str,
    default: str | None = None,
) -> str:
    """Return the name a client sent connection argument ``argument`` under.

    The name the executing schema's ``NameConverter`` published for the Python name
    ``argument`` (``utils/typing.py::published_argument_wire_name``). Read only while a
    rejection is being built, so an accepted page never pays the lookup. ``default`` (else
    ``argument``) answers where no Strawberry ``Info`` is at hand: the plan-time walker's
    graphql-core info, whose rejections it discards, and a direct call with no ``info``.
    """
    fallback = argument if default is None else default
    if not isinstance(info, Info):
        return fallback
    return published_argument_wire_name(info, argument, fallback)


def decode_offset_cursor(
    value: str | None,
    *,
    argument: str,
    prefix: str,
    info: EitherInfo | None = None,
) -> int | None:
    """Decode one ``after`` / ``before`` offset cursor into the row index it names.

    Returns ``None`` when the cursor is absent by the engine's truthiness (``None``, ``""``, or
    a falsy sentinel such as ``UNSET``): ``SliceMetadata`` reads ``if after:``, so an empty
    string sets no bound. Otherwise accepts only the form the package and ``ListConnection``
    mint: ``prefix`` (the connection's edge-class ``CURSOR_PREFIX``), a colon, and a canonical
    decimal in ``0 <= index < sys.maxsize``. Before strawberry-graphql 0.343.2 the engine
    checks only the prefix and runs the payload through ``int()``, so a negative index would
    reach Python, ``islice`` or ``QuerySet`` slicing as a position (spec-030 Decision 9).

    The pattern, which bounds the length too, is checked before ``int()`` runs, so no
    undecodable payload escapes as ``ValueError`` and an arbitrarily long digit string is never
    converted. Any other value raises ``PaginationArgumentError`` with Strawberry's own
    foreign-prefix wording, naming ``argument`` (its Python name) as ``info``'s schema
    published it.
    """
    if not value:
        return None
    try:
        cursor_prefix, raw = from_base64(value)
    except ValueError:
        raise pagination_argument_error(info, argument, _NON_EXISTING_VALUE) from None
    if cursor_prefix != prefix or not _OFFSET_CURSOR_INDEX_PATTERN.fullmatch(raw):
        raise pagination_argument_error(info, argument, _NON_EXISTING_VALUE)
    position = int(raw)
    if position >= sys.maxsize:
        raise pagination_argument_error(info, argument, _NON_EXISTING_VALUE)
    return position


def pagination_argument_error(
    info: EitherInfo | None,
    argument: str,
    detail: str,
) -> PaginationArgumentError:
    """Build ``Argument '<name>' <detail>``, naming ``argument`` as ``info``'s schema published it."""
    return PaginationArgumentError(
        f"Argument '{published_page_argument_name(info, argument)}' {detail}",
    )


def derive_connection_window_bounds(
    info: EitherInfo | None,
    *,
    before: str | None,
    after: str | None,
    first: int | None,
    last: int | None,
    max_results: int | None = None,
    prefix: str,
) -> ConnectionWindowBounds:
    """Derive the window ``(offset, limit, reverse)`` from pagination arguments.

    The planner and the resolver both call it. ``max_results`` is the caller's resolved cap, or
    ``None`` to read the schema config (the planner's graphql-core ``info.schema`` has no
    ``.config`` for the engine to read); ``resolve_relay_max_results`` narrows either through
    the request policy. ``prefix`` is the connection's edge-class ``CURSOR_PREFIX``, which the
    window mints its cursors under.

    ``first`` supplied with ``last``, an invalid cursor and a negative / over-cap ``first`` /
    ``last`` raise ``PaginationArgumentError`` before the engine runs. The planner catches it
    to leave the selection unplanned; the resolver lets it surface as the field's own error.

    ``last`` with no ``first`` and no ``before`` needs the reversed-row-number window, bounded
    by the literal ``last``: ``SliceMetadata`` sets ``end = sys.maxsize`` there, so
    ``expected`` is ``None`` and passing it would fetch every child row. ``before`` + ``last``
    is a forward offset window.

    Two valid shapes raise ``UnwindowableConnection`` and are served per parent. ``after`` +
    ``last`` with no ``before``: the reversed row number partitions over the WHOLE parent
    partition, not the ``after``-filtered subset, so ``hasPreviousPage`` and the cursors would
    diverge from the per-parent pipeline whenever the after-remainder is ``<= last`` rows. An
    inverted ``after`` + ``before`` interval: an empty Python slice, not an unbounded SQL tail
    or a ``first: 0`` page. The engine reports it as a negative ``expected``, or from
    strawberry-graphql 0.345.3 on as the slice ``0:0``.
    """
    guard_first_and_last(first, last, info=info)
    effective_max_results = resolve_relay_max_results(info, max_results)
    first, last = page_arguments(first, last, cap=effective_max_results)
    engine_before, engine_after, first = offset_engine_arguments(
        before=before,
        after=after,
        first=first,
        last=last,
        cap=effective_max_results,
        prefix=prefix,
        info=info,
    )
    slice_meta = SliceMetadata.from_arguments(
        # The engine reads ``info`` only to find a cap when ``max_results`` is
        # ``None``, and ``effective_max_results`` is always an ``int``.
        cast("Info[object, object]", info),
        before=engine_before,
        after=engine_after,
        first=first,
        last=last,
        max_results=effective_max_results,
        prefix=prefix,
    )
    # Cursor presence is the engine's truthiness, deliberately NOT the
    # package's ``is_supplied`` rule (under which ``""`` is active):
    # ``SliceMetadata.from_arguments`` reads ``if before:`` / ``if after:``, so
    # an empty-string cursor is absent from the slice it builds. Reading it as
    # present here would plan ``last: N, before: ""`` as a forward window while
    # the engine serves the backward tail.
    before_supplied = bool(before)
    after_supplied = bool(after)
    reverse = is_backward_shape(first, last) and not before_supplied
    if reverse and after_supplied:
        # Offset-bearing backward window: the reversed window's whole-partition
        # row numbering cannot honor the ``after`` offset (spec-033 Decision 5).
        raise UnwindowableConnection
    if slice_meta.expected is not None and (
        slice_meta.expected < 0 or (after_supplied and slice_meta.start == 0)
    ):
        # SQL row numbers cannot reproduce an inverted Python slice. Fall back
        # instead of approximating it as an unbounded forward tail or, where the
        # engine empties it to ``0:0``, as the ``first: 0`` page: a page after a
        # cursor starts at 1 or later.
        raise UnwindowableConnection
    limit = last if reverse else slice_meta.expected
    return ConnectionWindowBounds(slice_meta.start, limit, reverse)


def assert_relay_pagination_bound(
    argument: str,
    value: object,
    *,
    cap: int,
    info: EitherInfo | None = None,
) -> None:
    """Raise ``SliceMetadata``'s ``PaginationArgumentError`` for a negative or over-cap page size.

    The ONE spelling of the Relay ``first`` / ``last`` bound check. The keyset fork calls it
    directly, since a keyset cursor is not an offset ``SliceMetadata`` can parse, and the
    offset fork through ``offset_engine_arguments``, so their errors cannot differ. Non-``int``
    values are ignored, matching the engine's ``isinstance(..., int)`` gate.
    """
    if not isinstance(value, int):
        return
    if value < 0:
        raise pagination_argument_error(info, argument, "must be a non-negative integer.")
    if value > cap:
        raise pagination_argument_error(info, argument, f"cannot be higher than {cap}.")


#: The largest exclusive end an offset page hands the engine. ``SliceMetadata``
#: reads an ``end`` of ``sys.maxsize`` as its last-only sentinel (with no ``last``,
#: ``ListConnection`` then fails its ``assert last is not None``) and overfetches
#: every other page to ``end + 1``, which ``itertools.islice`` refuses past
#: ``sys.maxsize``; one below the sentinel keeps both, and a SQL ``LIMIT`` /
#: ``OFFSET``, inside 64 bits.
_OFFSET_PAGE_END_CEILING = sys.maxsize - 1

#: The largest cursor index the engine takes: from strawberry-graphql 0.343.2 on
#: ``SliceMetadata`` refuses a greater one (``strawberry/relay/utils.py::_MAX_CURSOR_OFFSET``).
_ENGINE_CURSOR_CEILING = sys.maxsize // 2


def offset_engine_arguments(
    *,
    before: str | None,
    after: str | None,
    first: _FirstT,
    last: object,
    cap: int,
    prefix: str,
    info: EitherInfo | None = None,
) -> tuple[str | None, str | None, _FirstT | int]:
    """Validate an offset page and return the ``(before, after, first)`` the engine is handed.

    The one owner of the arguments both offset slicers pass to Strawberry: the window
    derivation (``derive_connection_window_bounds``) and the non-window slicing tail
    (``connection.py::_consume_fallback``). ``first`` / ``last`` are the ``page_arguments``
    values; their mutual exclusivity is ``guard_first_and_last``'s, run before this. ``cap``
    and ``prefix`` are the ones the engine is handed.

    First it rejects every invalid argument ``SliceMetadata.from_arguments`` rejects, in the
    engine's check order (``after``, ``before``, ``first``, ``last``) and wording. Once
    validated, the engine rejects none of them, so both slicers call the engine and
    ``ListConnection`` without a ``try``: anything they still raise comes from the source or
    the rows, not from the client's arguments.

    Then a cursor past ``_ENGINE_CURSOR_CEILING`` is re-minted at it, and a forward page (an
    ``int`` ``first`` and no ``before`` bound) whose end ``start + first`` passes
    ``_OFFSET_PAGE_END_CEILING`` keeps only the rows below that end. No node source holds
    ``sys.maxsize // 2`` rows, so the rows, cursors and page flags are the requested page's.
    With a ``before`` bound the engine ends the page at the smaller of ``before`` and ``start +
    first``; a ``last``-only page reaches the sentinel by design, with its ``last`` set.
    """
    position = decode_offset_cursor(after, argument="after", prefix=prefix, info=info)
    bound = decode_offset_cursor(before, argument="before", prefix=prefix, info=info)
    assert_relay_pagination_bound("first", first, cap=cap, info=info)
    assert_relay_pagination_bound("last", last, cap=cap, info=info)
    if bound is not None:
        before = to_base64(prefix, min(bound, _ENGINE_CURSOR_CEILING))
    if position is not None:
        position = min(position, _ENGINE_CURSOR_CEILING)
        after = to_base64(prefix, position)
    if before or not isinstance(first, int):
        return before, after, first
    start = 0 if position is None else position + 1
    return before, after, min(first, _OFFSET_PAGE_END_CEILING - start)


def resolve_relay_max_results(info: EitherInfo | None, max_results: int | None) -> int:
    """Resolve the effective ``relay_max_results`` cap of one connection page.

    An explicit ``max_results`` wins, then the schema config's ``relay_max_results``, then
    ``StrawberryConfig``'s own default. The request policy's ``max_page_size`` is a CEILING
    over whichever won, never a replacement for it: a connection can be narrower than the
    policy and never wider (spec-047 Decision 7). The planner and the resolver both read the
    cap here, so their windows agree.
    """
    if is_supplied(max_results):
        cap = max_results
    else:
        configured = getattr(schema_config_from_info(info), "relay_max_results", None)
        cap = configured if is_supplied(configured) else StrawberryConfig.relay_max_results
    return effective_bound(policy_from_info(info).max_page_size, cap)


def derive_keyset_window_bounds(
    info: EitherInfo | None,
    *,
    before: object,
    after: object,
    first: int | None,
    last: object,
    max_results: int | None = None,
) -> ConnectionWindowBounds:
    """Derive the window bounds for a KEYSET (``cursor_field``) connection.

    The keyset twin of ``derive_connection_window_bounds``, called by the planner and the
    resolver alike. Cursor DECODING is not done here (``keyset.py::decode_keyset_cursor`` owns
    it).

    A keyset window is FORWARD-ONLY and always starts at offset 0: the seek predicate, not a
    row offset, positions the page. ``limit`` is ``first`` when supplied, else the effective
    cap. ``last`` with no ``first`` (``last: 0`` excepted, the ``first: 0`` page) and any
    supplied ``before`` raise ``UnwindowableConnection``; the per-parent keyset slicer serves
    them. ``first`` supplied with ``last`` and a negative / over-cap ``first`` raise
    ``PaginationArgumentError``.
    """
    del after  # keyword parity with the offset twin; the seek, not the bounds, consumes it
    guard_first_and_last(first, last, info=info)
    cap = resolve_relay_max_results(info, max_results)
    first, last = page_arguments(first, last, cap=cap)
    if is_supplied(before) or is_backward_shape(first, last):
        raise UnwindowableConnection
    assert_relay_pagination_bound("first", first, cap=cap, info=info)
    return ConnectionWindowBounds(offset=0, limit=first, reverse=False)

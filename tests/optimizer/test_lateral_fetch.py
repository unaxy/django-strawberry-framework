"""Tests for the Postgres lateral fetch strategy (``optimizer/lateral_fetch.py``).

Everything here runs on SQLite (the coverage tier): ``build_lateral_sql``
compiles the branch with the SQLite compiler, plan-time spec building and
downgrades never touch the DB, fetch-time recognition runs against real
querysets shaped by Django's own ``_filter_prefetch_queryset``, and the
execution path runs through a Postgres facade over the real connection with a
scripted cursor. The
``@pytest.mark.pg`` live tier re-proves the same SQL against a real Postgres
server through ``examples/fakeshop/test_query/test_lateral_strategy_api.py``.
``tests/test_lateral_pg_parity.py`` keeps internal JSON adapters, connection
cleanup and EXPLAIN checks; routed strategy selection over HTTP is also in
``examples/fakeshop/test_query/test_optimizer_auto_api.py``.
"""

import dataclasses
import json
from collections.abc import Callable, Iterator, Sequence
from types import SimpleNamespace
from typing import TYPE_CHECKING

import pytest
from apps.library.models import Book, Genre, KioskFault, LendingDesk, SelfServeDesk, Shelf
from apps.scalars.models import ScalarSpecimen
from django.core.exceptions import FieldDoesNotExist, FieldError
from django.db import connections, models
from django.db.models import F, Prefetch, Q, QuerySet, Value
from django.db.models.functions import Lower
from typing_extensions import Self

from django_strawberry_framework.keyset import (
    KeysetCursor,
    KeysetSeek,
    cursor_columns_for,
)
from django_strawberry_framework.optimizer import lateral_fetch
from django_strawberry_framework.optimizer.join_taxonomy import (
    LateralJoinShape,
    classify_relation_join,
)
from django_strawberry_framework.optimizer.lateral_fetch import (
    LATERAL_PARENT_ALIAS,
    LATERAL_SQL_STEM,
    LATERAL_WINDOW_ALIAS,
    LateralPrefetchStrategy,
    LateralQuerySet,
    LateralWindowSpec,
    _build_lateral_spec,
    _fetch_lateral_rows,
    _order_columns,
    _plain_single_table_where,
    _reads_own_columns,
    _recognize_lateral_fetch,
    build_lateral_sql,
)
from django_strawberry_framework.optimizer.nested_fetch import (
    NestedConnectionRequest,
    _deduplicate_parent_ids,
    _parent_in_values,
    _window_state,
)
from django_strawberry_framework.optimizer.plans import (
    WINDOW_ROW_NUMBER,
    WINDOW_TOTAL_COUNT,
    OptimizationPlan,
    apply_window_pagination,
)
from django_strawberry_framework.utils._narrowing import is_str, read_attr, require
from django_strawberry_framework.utils._queryset_private import (
    is_scoped_for,
    mark_scoped,
    super_clone_queryset,
)
from tests._idioms import instances_of, saved_pk
from tests.optimizer._builders import filter_prefetch_queryset
from tests.optimizer._builders import nested_connection_request as _request

if TYPE_CHECKING:
    from django.db.models.sql import Query

    from django_strawberry_framework.optimizer.lateral_fetch import CompiledSQL


#: The column an M2M prefetch from ``Genre`` attaches each row's parent id under.
_GENRE_PREFETCH_COLUMN = "_prefetch_related_val_genre_id"


def _shelf_books_request(**overrides: object) -> NestedConnectionRequest:
    """Reverse FK ``Shelf.books`` with the walker's ``.only()`` projection."""
    overrides.setdefault(
        "child_queryset",
        Book.objects.only("id", "title", "shelf_id"),
    )
    overrides.setdefault("order_by", ("title", "id"))
    return _request(Shelf, "books", **overrides)


def _lateral_spec(queryset: LateralQuerySet) -> LateralWindowSpec:
    """The spec a planned lateral queryset carries."""
    spec = queryset._dst_lateral_spec
    assert spec is not None
    return spec


def _planned_lateral_queryset(request: NestedConnectionRequest) -> LateralQuerySet:
    """Run the strategy and return the planned ``LateralQuerySet``."""
    plan = OptimizationPlan()
    assert LateralPrefetchStrategy().plan(request, plan) is True
    (entry,) = plan.prefetch_related
    assert isinstance(entry, Prefetch)
    assert isinstance(entry.queryset, LateralQuerySet)
    return entry.queryset


# ---------------------------------------------------------------------------
# Spec building (plan time)
# ---------------------------------------------------------------------------


def test_spec_direct_fk_reverse_foreign_key() -> None:
    """Reverse FK: the child table itself carries the parent-id column."""
    spec = _build_lateral_spec(_shelf_books_request())
    assert spec is not None
    assert spec.model is Book
    assert spec.parent_link_table == "library_book"
    assert spec.parent_link_field.column == "shelf_id"
    assert spec.prefetch_value_aliases == ()
    assert (
        spec.range_plan.offset,
        spec.range_plan.limit,
        spec.range_plan.reverse,
    ) == (0, 2, False)


def test_spec_forward_m2m_through_table() -> None:
    """Forward M2M (``Book.genres``): the through table owns the parent link."""
    spec = _build_lateral_spec(_request(Book, "genres"))
    assert spec is not None
    assert spec.model is Genre
    assert spec.parent_link_table == "library_book_genres"
    assert spec.parent_link_field.column == "book_id"
    assert spec.prefetch_value_aliases == ("_prefetch_related_val_book_id",)


def test_spec_reverse_m2m_swaps_the_through_sides() -> None:
    """Reverse M2M (``Genre.books``): the same through table, sides swapped."""
    spec = _build_lateral_spec(_request(Genre, "books"))
    assert spec is not None
    assert spec.model is Book
    assert spec.parent_link_table == "library_book_genres"
    assert spec.parent_link_field.column == "genre_id"
    assert spec.prefetch_value_aliases == ("_prefetch_related_val_genre_id",)


def test_spec_downgrades_for_unresolvable_through_link_fields() -> None:
    """Incomplete or cross-table through metadata cannot be rendered safely."""
    request = _request(Book, "genres")
    assert (
        _build_lateral_spec(
            dataclasses.replace(
                request,
                join=dataclasses.replace(request.join, parent_link_field=None),
            ),
        )
        is None
    )
    assert (
        _build_lateral_spec(
            dataclasses.replace(
                request,
                join=dataclasses.replace(request.join, through_child_field=None),
            ),
        )
        is None
    )
    cross_table_field = SimpleNamespace(
        target_field=SimpleNamespace(model=Shelf, column="id"),
    )
    assert (
        _build_lateral_spec(
            dataclasses.replace(
                request,
                join=dataclasses.replace(
                    request.join,
                    through_child_field=cross_table_field,
                ),
            ),
        )
        is None
    )


def test_order_columns_map_pk_alias_and_descending_order() -> None:
    """``"pk"`` resolves to the pk column; a ``-`` prefix flips to DESC."""
    assert _order_columns(("-title", "pk"), Book.objects.all()) == (("title", True), ("id", False))


# ---------------------------------------------------------------------------
# Single-table visibility WHERE carried on the spec
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "child_queryset",
    [
        pytest.param(
            Book.objects.only("id", "title", "shelf_id").exclude(circulation_status="repair"),
            id="exclude",
        ),
        pytest.param(
            Book.objects.only("id", "title", "shelf_id").filter(title__startswith="A"),
            id="filter",
        ),
    ],
)
def test_spec_carries_single_table_visibility_where(child_queryset: models.QuerySet[Book]) -> None:
    """A DIRECT_FK single-table plain-column scope plans lateral and rides the spec.

    The common anonymous-traffic shape: a target-type ``get_queryset``
    ``exclude``/``filter`` on a base column does not downgrade - the windowed
    body's scope is the ``planned_where`` the fetch-time residue must equal.
    """
    spec = _lateral_spec(
        _planned_lateral_queryset(_shelf_books_request(child_queryset=child_queryset)),
    )
    assert spec.planned_where
    assert spec.planned_where == tuple(child_queryset.query.where.children)


def test_spec_refuses_visibility_where_on_m2m_through() -> None:
    """The visibility WHERE is DIRECT_FK-only: an M2M through filter downgrades."""
    request = _request(Genre, "books", child_queryset=Book.objects.filter(title="x"))
    assert _build_lateral_spec(request) is None


def test_spec_refuses_visibility_where_with_a_keyset_seek() -> None:
    """A keyset shape carrying a filter downgrades (the matchers do not combine)."""
    seek = KeysetSeek(
        columns=cursor_columns_for(Book, ("title", "id")),
        cursor=KeysetCursor(values=("m", 1)),
    )
    request = _shelf_books_request(
        child_queryset=Book.objects.only("id", "title", "shelf_id").filter(title__startswith="A"),
        with_total_count=False,
        next_page_probe=True,
        keyset_seek=seek,
    )
    assert _build_lateral_spec(request) is None


def test_plain_single_table_where_rejects_relation_and_expression_quals() -> None:
    """The admission helper's defensive tail, pinned directly.

    A base-column ``exclude`` (nested negated node) is admitted; a
    relation-traversal Col (a joined alias, not the base table) and an
    expression right-hand side (a ``Subquery``/queryset rhs, single-alias but
    inexpressible against the unaliased branch) both fail closed.
    """
    assert _plain_single_table_where(
        Book.objects.exclude(circulation_status="repair").query.where,
        "library_book",
    )
    assert not _plain_single_table_where(
        Book.objects.filter(shelf__code="A").query.where,
        "library_book",
    )
    assert not _plain_single_table_where(
        Book.objects.filter(shelf__in=Shelf.objects.all()).query.where,
        "library_book",
    )
    # A NESTED subtree (exclude wraps a negated WhereNode) whose leaf is a
    # relation-traversal Col: the recursion into the subtree fails closed.
    assert not _plain_single_table_where(
        Book.objects.exclude(shelf__code="A").query.where,
        "library_book",
    )


@pytest.mark.parametrize(
    ("overrides", "reason"),
    [
        (
            {"child_queryset": Book.objects.filter(shelf__code="A")},
            "multi-table WHERE (join traversal reaches another alias)",
        ),
        (
            {"child_queryset": Book.objects.filter(shelf__in=Shelf.objects.all())},
            "a Subquery-rhs qual is refused even though it is single-alias",
        ),
        (
            {"child_queryset": Book.objects.none()},
            "an is_empty() (qs.none()) hook degrades rather than raising at compile",
        ),
        (
            {"child_queryset": Book.objects.select_related("shelf")},
            "select_related joins are not reproduced in the lateral subquery",
        ),
        (
            {"child_queryset": Book.objects.annotate(marker=Value(1))},
            "child annotations are not reproduced",
        ),
        (
            {"child_queryset": Book.objects.extra(select={"marker": "1"})},
            "extra(select=...) is not reproduced",
        ),
        ({"order_by": ("shelf__code", "id")}, "relation-traversal ordering"),
        ({"order_by": (F("title").desc(nulls_last=True), "id")}, "explicit nulls placement"),
        ({"order_by": (Lower("title"), "id")}, "a non-column order expression"),
    ],
)
def test_spec_downgrades_to_windowed(overrides: dict[str, object], reason: str) -> None:
    """Inexpressible shapes plan the plain windowed prefetch (still planned)."""
    plan = OptimizationPlan()
    assert LateralPrefetchStrategy().plan(_request(Shelf, "books", **overrides), plan) is True
    (entry,) = plan.prefetch_related
    assert isinstance(entry, Prefetch)
    assert not isinstance(entry.queryset, LateralQuerySet), reason
    assert entry.queryset is not None
    assert WINDOW_ROW_NUMBER in entry.queryset.query.annotations


@pytest.mark.parametrize(
    ("overrides", "columns", "order_columns"),
    [
        pytest.param(
            {"child_queryset": Book.objects.defer("subtitle")},
            (
                "id",
                "title",
                "circulation_status",
                "shelf_id",
            ),
            (("title", False), ("id", False)),
            id="defer-projection",
        ),
        pytest.param(
            {"order_by": (F("title").asc(), F("id").desc())},
            ("id", "title", "shelf_id"),
            (("title", False), ("id", True)),
            id="expression-order",
        ),
        pytest.param(
            {"order_by": ("shelf__pk", "id")},
            ("id", "title", "shelf_id"),
            (("shelf_id", False), ("id", False)),
            id="trimmed-relation-key-order",
        ),
    ],
)
def test_spec_plans_lateral_for_shapes_django_compiles_onto_the_child_table(
    overrides: dict[str, object],
    columns: tuple[str, ...],
    order_columns: tuple[tuple[str, bool], ...],
) -> None:
    """A projection or order Django compiles to child-table columns plans lateral.

    The branch selects the projection Django compiles (a ``defer()`` shape loads
    every other column) beside the window, and each order term is the
    ``Col`` ``get_order_by`` resolves (an ``asc()`` / ``desc()`` expression, a
    relation key trimmed to the local ``shelf_id``).
    """
    request = _shelf_books_request(**overrides)
    sql, _params = _lateral_sql(request, [1])
    projection = ", ".join(f'"library_book"."{column}"' for column in columns)
    assert f"CROSS JOIN LATERAL (SELECT {projection}, ROW_NUMBER() OVER" in sql
    assert _order_columns(request.order_by, request.child_queryset) == order_columns


def test_order_columns_reject_random_and_raise_on_unresolvable_names() -> None:
    """A random term is not a column; a name Django cannot resolve raises Django's error.

    Neither is a walker product (``deterministic_order`` starts from a validated
    queryset ordering, and the planner leaves a random order to the per-parent
    pipeline), so they are pinned on the helper rather than through the
    strategy - the windowed fallback could not ``order_by`` the name either.
    """
    assert _order_columns(("?",), Book.objects.all()) is None
    with pytest.raises(FieldError, match="no_such_field"):
        _ = _order_columns(("no_such_field",), Book.objects.all())


def test_order_columns_downgrade_an_order_over_an_empty_subquery() -> None:
    """A term that can match nothing compiles to ``EmptyResultSet``, which downgrades.

    The windowed body answers it as Django does, no rows, so the lateral branch
    never raises it on PostgreSQL where SQLite would answer an empty page.
    """
    empty = models.Subquery(Genre.objects.none().values("pk")[:1])
    assert _order_columns((empty.asc(), "pk"), Book.objects.all()) is None


def test_order_columns_reject_an_empty_order() -> None:
    """An empty order downgrades to the windowed body.

    Not a planner product (``deterministic_order`` always ends in the pk), but
    the strategy seam accepts hand-built requests - and unlike unresolvable
    names the windowed fallback renders a valid orderless window for this
    shape, so the downgrade keeps the request planned.
    """
    assert _order_columns((), Book.objects.all()) is None
    plan = OptimizationPlan()
    assert LateralPrefetchStrategy().plan(_shelf_books_request(order_by=()), plan) is True
    (entry,) = plan.prefetch_related
    assert isinstance(entry, Prefetch)
    assert not isinstance(entry.queryset, LateralQuerySet)
    assert entry.queryset is not None
    assert WINDOW_ROW_NUMBER in entry.queryset.query.annotations


def test_spec_downgrades_on_columnless_primary_key() -> None:
    """A composite (columnless) child pk has no single default join column."""
    fake_queryset = SimpleNamespace(
        query=SimpleNamespace(
            where=SimpleNamespace(children=[]),
            select_related=False,
            annotations={},
            extra={},
            extra_tables=(),
            group_by=None,
        ),
        model=SimpleNamespace(_meta=SimpleNamespace(pk=SimpleNamespace(column=None))),
    )
    assert _build_lateral_spec(_request(Shelf, "books", child_queryset=fake_queryset)) is None


def test_spec_downgrades_for_multi_table_inherited_order_column() -> None:
    """Parent-table order columns cannot be rendered against the child table.

    ``LendingDesk.opened_on`` lives on the ``Venue`` table, one parent-link join
    away from the child table the lateral branch reads; the child-local
    ``window_count`` beside it maps onto the child's own columns, and the
    inherited ``id`` is ordered by the parent link Django trims it to.
    """
    desks = LendingDesk.objects.all()
    assert _order_columns(("window_count", "pk"), desks) == (
        ("window_count", False),
        ("venue_ptr_id", False),
    )
    assert _order_columns(("id",), desks) == (("venue_ptr_id", False),)
    assert _order_columns(("opened_on", "pk"), desks) is None
    request = _shelf_books_request(
        child_queryset=LendingDesk.objects.only("window_count"),
        order_by=("opened_on", "pk"),
    )
    assert _build_lateral_spec(request) is None


def test_spec_downgrades_for_selected_multi_table_parent_column() -> None:
    """A parent-table projection needs Django's join, so raw lateral SQL downgrades.

    The order ``("window_count", "pk")`` is child-local and renderable, so the
    refusal is the projection's: ``.only("name", "window_count")`` selects the
    inherited ``name``, which lives on the ``Venue`` parent table.
    """
    child_queryset = LendingDesk.objects.only("name", "window_count")
    assert not _reads_own_columns(child_queryset)
    request = _shelf_books_request(
        child_queryset=child_queryset,
        order_by=("window_count", "pk"),
    )
    assert _build_lateral_spec(request) is None


def test_reads_own_columns_accepts_a_child_local_projection_of_an_inherited_child() -> None:
    """A child-local ``.only()`` on a multi-table child selects no parent-table column.

    ``LendingDesk.only("window_count")`` loads the child table's own
    ``venue_ptr_id`` (its pk) beside ``window_count``; the inherited
    ``Venue.id`` stays on the parent table Django does not join.
    """
    assert _reads_own_columns(LendingDesk.objects.only("window_count"))


def test_reads_own_columns_rejects_a_column_name_two_inheritance_levels_share(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A child column named as its multi-table parent's cannot be read back by name.

    Django allows it, since the two columns live on two tables, and selects either by
    its table. The raw rows know only the name, which would fill both fields.
    """
    monkeypatch.setattr(LendingDesk._meta.get_field("window_count"), "column", "name")
    assert not _reads_own_columns(LendingDesk.objects.only("window_count"))


def test_reads_own_columns_raises_djangos_refusal() -> None:
    """An unknown ``.only()`` name raises Django's own error."""
    with pytest.raises(FieldDoesNotExist, match="no_such_field"):
        _ = _reads_own_columns(Book.objects.only("no_such_field"))


# ---------------------------------------------------------------------------
# Building the lateral SQL
# ---------------------------------------------------------------------------


def _lateral_sql(
    request: NestedConnectionRequest,
    parent_ids: list[int],
    parent_cast: str | None = None,
) -> "CompiledSQL":
    """The lateral SQL for a reverse-FK ``request`` over shelves ``parent_ids``."""
    queryset = _prefetch_filtered(request, "shelf", [Shelf(pk=pk) for pk in parent_ids])
    spec = _lateral_spec(queryset)
    ids, branch = _recognized(queryset, spec)
    return build_lateral_sql(spec, ids, branch, using="default", parent_cast=parent_cast)


def test_sql_forward_page_shape() -> None:
    """``first: 2``: Django's compiled branch keeps its ORDER BY and gains a LIMIT.

    The unambiguous forward page paginates INSIDE the lateral branch - a
    ``LIMIT`` the Postgres planner can cost (it picks an order-satisfying
    index and stops each branch after the page, where an outer ``rn <= N``
    filter relies on the uncosted window run condition and degrades to a
    full per-partition sort). The prefetch ``__in`` is swapped for an
    equality on the parent relation's column.
    """
    sql, params = _lateral_sql(_shelf_books_request(), [1, 2, 3], parent_cast="bigint")
    assert sql.startswith(
        'SELECT "__dst_window".* FROM unnest(%s::bigint[]) AS "__dst_parents"("shelf_id")'
        " CROSS JOIN LATERAL (SELECT",
    )
    assert (
        'FROM "library_book" WHERE "library_book"."shelf_id" = ("__dst_parents"."shelf_id")' in sql
    )
    assert sql.endswith(
        ' ORDER BY "library_book"."title" ASC, "library_book"."id" ASC LIMIT 2)'
        ' "__dst_window"'
        ' ORDER BY "__dst_parents"."shelf_id", "__dst_window"."_dst_row_number"',
    )
    assert " IN (" not in sql
    assert '"__dst_window" WHERE' not in sql  # the page is bounded in-branch.
    assert params == [[1, 2, 3], 1]  # the parent array, then the branch's COUNT(1).


def test_sql_count_free_page_omits_the_count_window() -> None:
    """``with_total_count=False`` drops the count from the branch."""
    sql, params = _lateral_sql(_shelf_books_request(with_total_count=False), [1])
    assert "_dst_total_count" not in sql
    assert "FROM (VALUES (%s))" in sql  # no cast when the caller has none.
    assert params == [1]


def test_sql_next_page_probe_overfetches_one_row_in_branch() -> None:
    """The count-free ``hasNextPage`` probe: in-branch ``LIMIT limit + 1``, no count.

    A ``first: 2`` page reads ~3 rows per partition instead of scanning it to
    ``COUNT``. The resolver drops the sentinel and derives ``hasNextPage`` from
    its presence.
    """
    sql, params = _lateral_sql(
        _shelf_books_request(with_total_count=False, next_page_probe=True),
        [7],
    )
    assert "_dst_total_count" not in sql
    assert sql.endswith(
        ' ORDER BY "library_book"."title" ASC, "library_book"."id" ASC LIMIT 3)'
        ' "__dst_window"'
        ' ORDER BY "__dst_parents"."shelf_id", "__dst_window"."_dst_row_number"',
    )
    assert '"__dst_window" WHERE' not in sql  # bounded in-branch, no outer filter.
    assert params == [7]


def test_sql_offset_shape_keeps_the_marker_row() -> None:
    """Overshot ``after:``: the ambiguous-shape ``OR rn = 1`` marker survives."""
    sql, params = _lateral_sql(_shelf_books_request(offset=3, limit=2), [7])
    assert (
        ') "__dst_window" WHERE ("__dst_window"."_dst_row_number" > %s'
        ' AND "__dst_window"."_dst_row_number" <= %s)'
        ' OR "__dst_window"."_dst_row_number" = 1' in sql
    )
    assert " LIMIT " not in sql
    assert 'ASC) "__dst_window"' not in sql  # no branch ORDER BY: the outer query orders.
    assert params == [
        7,
        1,
        3,
        5,
    ]


def test_sql_offset_probe_composes_marker_and_fetch_upper_bound() -> None:
    """The bounded offset page binds ``fetch_upper_bound`` and keeps the marker.

    The rn-filter upper bound is ``fetch_upper_bound`` (page bound
    ``offset + limit`` plus the probe sentinel), NOT the raw ``upper_bound`` -
    otherwise the lateral offset page would never fetch the sentinel and
    ``hasNextPage`` would read constantly False on PG only. ``after: 3``,
    ``first: 2`` with the probe: ``(rn > 3 AND rn <= 6) OR rn = 1``.
    """
    sql, params = _lateral_sql(
        _shelf_books_request(offset=3, limit=2, with_total_count=False, next_page_probe=True),
        [7],
    )
    assert "_dst_total_count" not in sql
    assert (
        'WHERE ("__dst_window"."_dst_row_number" > %s'
        ' AND "__dst_window"."_dst_row_number" <= %s)'
        ' OR "__dst_window"."_dst_row_number" = 1' in sql
    )
    assert params == [7, 3, 6]  # lower 3, fetch ceiling 5 + 1 sentinel.


def test_sql_first_zero_shape_keeps_the_marker_row() -> None:
    """``first: 0``: upper bound zero plus the marker row."""
    sql, params = _lateral_sql(_shelf_books_request(offset=0, limit=0), [7])
    assert (
        'WHERE ("__dst_window"."_dst_row_number" <= %s)'
        ' OR "__dst_window"."_dst_row_number" = 1' in sql
    )
    assert params == [7, 1, 0]


def test_sql_unbounded_shape_has_no_range_predicate() -> None:
    """``limit=None`` (or the relay maxsize sentinel): every row, no WHERE."""
    sql, params = _lateral_sql(_shelf_books_request(limit=None), [7])
    assert ') "__dst_window" ORDER BY' in sql
    assert params == [7, 1]


def test_sql_reverse_shape_filters_the_reversed_row_number() -> None:
    """``last: 2``: a reversed row number bounds the page; forward rn returns."""
    sql, params = _lateral_sql(_shelf_books_request(reverse=True, limit=2), [7])
    # Counted back in the forward order, so tied rows keep one numbering.
    assert " DESC" not in sql
    assert (
        'ORDER BY "library_book"."title", "library_book"."id"'
        ' ROWS BETWEEN CURRENT ROW AND UNBOUNDED FOLLOWING) AS "_dst_row_number_reversed"' in sql
    )
    assert 'WHERE "__dst_window"."_dst_row_number_reversed" <= %s' in sql
    assert 'ASC) "__dst_window"' not in sql  # no forward branch ORDER BY over the reversed window.
    # The returned order stays FORWARD (cursor parity with the windowed body).
    assert sql.endswith(
        'ORDER BY "__dst_parents"."shelf_id", "__dst_window"."_dst_row_number"',
    )
    assert params == [
        7,
        1,
        1,
        2,
    ]


def test_sql_reverse_shape_applies_the_offset_filter_when_present() -> None:
    """The reverse branch mirrors ``apply_window_pagination``'s offset filter."""
    sql, params = _lateral_sql(_shelf_books_request(reverse=True, offset=1, limit=2), [7])
    assert (
        'WHERE "__dst_window"."_dst_row_number" > %s'
        ' AND "__dst_window"."_dst_row_number_reversed" <= %s' in sql
    )
    assert params == [
        7,
        1,
        1,
        1,
        2,
    ]


def test_sql_non_scalar_parent_keys_keep_typed_values_rows() -> None:
    """Structured parent keys avoid the value-changing array-of-values adapter.

    Each key still binds as the link's field adapts it, here to a JSON key's text.
    """

    def as_text(value: object, _connection: object, *, prepared: bool) -> str:
        assert not prepared
        return json.dumps(value)

    queryset = _prefetch_filtered(_shelf_books_request(), "shelf", [Shelf(pk=1)])
    spec = _lateral_spec(queryset)
    _ids, branch = _recognized(queryset, spec)
    key = ScalarSpecimen._meta.get_field("payload")
    assert isinstance(key, models.JSONField)
    spec = dataclasses.replace(
        spec,
        parent_link_field=SimpleNamespace(
            column=spec.parent_link_field.column,
            target_field=key,
            get_db_prep_value=as_text,
        ),
    )
    sql, params = build_lateral_sql(
        spec,
        [{"tenant": 1}, {"tenant": 2}],
        branch,
        using="default",
        parent_cast="jsonb",
    )
    assert "FROM (VALUES (%s::jsonb), (%s::jsonb))" in sql
    assert params == ['{"tenant": 1}', '{"tenant": 2}', 1]


# ---------------------------------------------------------------------------
# LateralQuerySet plumbing
# ---------------------------------------------------------------------------


def test_lateral_queryset_clones_carry_the_spec() -> None:
    """Every clone Django's prefetch machinery makes keeps the lateral spec."""
    queryset = _planned_lateral_queryset(_shelf_books_request())
    spec = queryset._dst_lateral_spec
    assert spec is not None
    filtered = queryset.using("default").filter(pk__gt=0)
    assert isinstance(filtered, LateralQuerySet)
    assert filtered._dst_lateral_spec is spec
    # The planned window state rides every clone too.
    assert filtered._dst_window_state is queryset._dst_window_state
    assert queryset._dst_window_state == _window_state(queryset.query)
    # The windowed body rode along verbatim (the in-object fallback).
    assert WINDOW_ROW_NUMBER in queryset.query.annotations
    assert WINDOW_TOTAL_COUNT in queryset.query.annotations


def test_fetch_returns_none_without_a_spec() -> None:
    """A ``LateralQuerySet`` built outside the strategy falls straight back."""
    assert _fetch_lateral_rows(LateralQuerySet(model=Book)) is None


def test_fetch_returns_none_off_postgres(monkeypatch: pytest.MonkeyPatch) -> None:
    """The vendor guard: a non-Postgres connection executes the windowed body.

    Scripted (rather than read off the real connection) so the pin holds on
    BOTH tiers - on the pg tier the real vendor IS postgresql.
    """
    queryset = _prefetch_filtered(_shelf_books_request(), "shelf", [Shelf(pk=1)])
    facade = _PostgresFacade()
    facade.vendor = "sqlite"
    facade.install(monkeypatch)
    assert _fetch_lateral_rows(queryset) is None
    assert facade.scripted_cursor.executed is None


# ---------------------------------------------------------------------------
# Fetch-time recognition
# ---------------------------------------------------------------------------


def _prefetch_filtered(
    request: NestedConnectionRequest,
    field_name: str,
    parents: list[models.Model],
) -> LateralQuerySet:
    """The planned queryset exactly as Django's prefetch hands it to ``_fetch_all``."""
    queryset = _planned_lateral_queryset(request)
    filtered = filter_prefetch_queryset(queryset, field_name, parents)
    assert isinstance(filtered, LateralQuerySet)
    return filtered


def _recognized(
    queryset: LateralQuerySet,
    spec: LateralWindowSpec,
) -> "tuple[list[object], Query]":
    """Recognize ``queryset`` against ``spec``, failing when the recognizer declines it."""
    recognized = _recognize_lateral_fetch(queryset, spec)
    assert recognized is not None
    return recognized


def test_extract_reverse_fk_parent_ids() -> None:
    """The happy path: window quals plus the prefetch ``__in`` on the FK column."""
    queryset = _prefetch_filtered(
        _shelf_books_request(),
        "shelf",
        [Shelf(pk=1), Shelf(pk=2), Shelf(pk=3)],
    )
    assert _recognized(queryset, _lateral_spec(queryset))[0] == [1, 2, 3]


def test_extract_recognizes_the_marker_or_node() -> None:
    """The ambiguous-shape marker filter arrives as a nested OR of window quals."""
    queryset = _prefetch_filtered(
        _shelf_books_request(offset=3, limit=2),
        "shelf",
        [Shelf(pk=4)],
    )
    assert _recognized(queryset, _lateral_spec(queryset))[0] == [4]


def test_extract_recognizes_the_reversed_window_qual() -> None:
    """``last``-only windows filter on the reversed row number - still a window qual."""
    queryset = _prefetch_filtered(
        _shelf_books_request(reverse=True, limit=2),
        "shelf",
        [Shelf(pk=4)],
    )
    assert _recognized(queryset, _lateral_spec(queryset))[0] == [4]


def _shelf_books_visibility_request(**overrides: object) -> NestedConnectionRequest:
    """A ``Shelf.books`` request whose child carries a single-table scope."""
    overrides.setdefault(
        "child_queryset",
        Book.objects.only("id", "title", "shelf_id").exclude(circulation_status="repair"),
    )
    return _shelf_books_request(**overrides)


def test_extract_recognizes_the_planned_visibility_scope() -> None:
    """The planned single-table scope is the residue; the branch keeps it beside the parent link."""
    queryset = _prefetch_filtered(
        _shelf_books_visibility_request(),
        "shelf",
        [Shelf(pk=1), Shelf(pk=2)],
    )
    spec = _lateral_spec(queryset)
    assert spec.planned_where
    parent_ids, branch = _recognized(queryset, spec)
    assert parent_ids == [1, 2]
    assert tuple(branch.where.children[:-1]) == spec.planned_where


def test_extract_returns_none_for_an_unmatched_visibility_residue() -> None:
    """An extra consumer filter beyond the planned scope is not the planned residue.

    The recognizer degrades to the windowed body.
    """
    queryset = _prefetch_filtered(_shelf_books_visibility_request(), "shelf", [Shelf(pk=1)])
    spec = _lateral_spec(queryset)
    mutated = queryset.filter(title="x")  # a qual the plan never carried.
    assert _recognize_lateral_fetch(mutated, spec) is None


def test_extract_returns_none_when_the_planned_visibility_scope_is_missing() -> None:
    """A visibility spec whose fetch-time tree lost the scope is not the planned shape.

    Only the parent filter remains, so the recognizer falls back.
    """
    plain = _prefetch_filtered(_shelf_books_request(), "shelf", [Shelf(pk=1)])
    visibility_spec = _lateral_spec(_planned_lateral_queryset(_shelf_books_visibility_request()))
    assert visibility_spec.planned_where
    # The plain queryset's residue is empty; the spec expects the scope.
    assert _recognize_lateral_fetch(plain, visibility_spec) is None


def test_fetch_returns_none_when_the_scope_compiles_to_an_empty_result_set(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A single-table scope that compiles to ``EmptyResultSet`` degrades to the windowed body.

    The scope (an ``__in=[]``) passes the spec-time ``is_empty()`` gate (the
    queryset is not ``.none()``); compiling the branch raises and nothing executes.
    """
    child = Book.objects.only("id", "title", "shelf_id").filter(pk__in=[])
    assert not child.query.is_empty()  # slips past the spec-time is_empty() gate.
    queryset = _prefetch_filtered(
        _shelf_books_request(child_queryset=child, with_total_count=False),
        "shelf",
        [Shelf(pk=1)],
    )
    facade = _PostgresFacade()
    facade.install(monkeypatch)
    assert _fetch_lateral_rows(queryset) is None
    assert facade.scripted_cursor.executed is None


def test_extract_m2m_requires_the_predicted_extra_select() -> None:
    """M2M fetch time carries Django's ``_prefetch_related_val`` extra select."""
    queryset = _prefetch_filtered(_request(Genre, "books"), "genres", [Genre(pk=5)])
    spec = _lateral_spec(queryset)
    # Before the manager's extra(select=...): the alias set mismatches -> None.
    assert _recognize_lateral_fetch(queryset, spec) is None
    with_extra = queryset.extra(
        select={"_prefetch_related_val_genre_id": '"library_book_genres"."genre_id"'},
    )
    assert isinstance(with_extra, LateralQuerySet)
    assert _recognized(with_extra, spec)[0] == [5]


def test_extract_empty_parent_list_short_circuits_to_no_rows() -> None:
    """Zero parents extract as ``[]`` and fetch as ``[]`` without touching SQL."""
    queryset = _prefetch_filtered(_shelf_books_request(), "shelf", [])
    assert _recognized(queryset, _lateral_spec(queryset))[0] == []


# ---------------------------------------------------------------------------
# The shared window state (the recognizer-safety boundary)
# ---------------------------------------------------------------------------


def _window_body(
    *,
    offset: int = 0,
    limit: int | None = None,
    reverse: bool = False,
    next_page_probe: bool = False,
) -> models.QuerySet[Book]:
    """A bare count-free windowed ``Book`` queryset for window-state shape unit tests."""
    return apply_window_pagination(
        Book.objects.only("id", "title", "shelf_id"),
        partition_by="shelf_id",
        order_by=("title", "id"),
        offset=offset,
        limit=limit,
        reverse=reverse,
        with_total_count=False,
        next_page_probe=next_page_probe,
    )


def test_window_state_is_equal_for_one_shape() -> None:
    """Two independent builds of the same window shape compare equal (the match path)."""
    assert _window_state(_window_body(limit=2).query) == _window_state(_window_body(limit=2).query)
    assert _window_state(_window_body(offset=3, limit=2).query) == _window_state(
        _window_body(offset=3, limit=2).query,
    )


@pytest.mark.parametrize(
    "other",
    [
        pytest.param(_window_body(limit=3), id="changed-bound"),
        pytest.param(_window_body(limit=None), id="dropped-bound"),
        pytest.param(_window_body(limit=2, reverse=True), id="reversed-row-number"),
        pytest.param(_window_body(offset=3, limit=2, next_page_probe=True), id="marker-or"),
        pytest.param(
            _window_body(limit=2).filter(**{f"{WINDOW_ROW_NUMBER}__lte": 2}),
            id="duplicated-bound",
        ),
        pytest.param(
            _window_body(limit=2).filter(**{f"{WINDOW_ROW_NUMBER}__lte": F("id")}),
            id="expression-bound",
        ),
        pytest.param(
            _window_body(limit=2).annotate(**{WINDOW_ROW_NUMBER: Value(1)}),
            id="replaced-annotation",
        ),
    ],
)
def test_window_state_distinguishes_every_other_shape(other: models.QuerySet[Book]) -> None:
    """A changed, dropped, added or duplicated bound and a replaced window each compare unequal."""
    assert _window_state(_window_body(limit=2).query) != _window_state(other.query)


def test_window_state_outlives_a_change_to_the_query_it_was_read_from() -> None:
    """The captured annotations are a copy, so mutating the query's own dict shows as drift."""
    queryset = _planned_lateral_queryset(_shelf_books_request())
    queryset.query.annotations["marker"] = Value(1)
    assert queryset._dst_window_state is not None
    assert "marker" not in queryset._dst_window_state[0]
    assert _window_state(queryset.query) != queryset._dst_window_state


def _without_window_quals(queryset: LateralQuerySet) -> LateralQuerySet:
    """``queryset`` with the planned row-number bound dropped from its WHERE."""
    clone = queryset.all()
    where = clone.query.where
    where.children = [
        child for child in where.children if not read_attr(child, "contains_over_clause")
    ]
    return clone


_UNRECOGNIZED_LATERAL_SHAPES: list[
    tuple[Callable[[LateralQuerySet], QuerySet[models.Model, object]], str]
] = [
    (lambda qs: qs.filter(title="x"), "an unexpected consumer filter"),
    (lambda qs: qs.filter(pk__in=[1]), "an IN lookup on the wrong column"),
    (
        lambda qs: qs.exclude(subtitle="x"),
        "a negated node is never a window qual or a parent filter",
    ),
    (lambda qs: qs.annotate(marker=Value(1)), "a non-window annotation"),
    (lambda qs: qs.extra(select={"marker": "1"}), "an unpredicted extra select"),
    (lambda qs: qs.order_by("-title", "id"), "fetch-time ordering drift"),
    (lambda qs: qs.reverse(), "fetch-time ordering reversal"),
    (lambda qs: qs.extra(tables=["shadow_table"]), "an unexpected extra table"),
    (lambda qs: qs.select_for_update(), "fetch-time row locking"),
    (lambda qs: qs[:5], "a sliced queryset"),
    (lambda qs: qs.distinct(), "a DISTINCT queryset"),
    (lambda qs: qs.select_related("shelf"), "a select_related graft"),
    (
        lambda qs: qs.filter(shelf__in=Shelf.objects.all()),
        "a queryset rhs is not a plain value list",
    ),
    (
        lambda qs: qs.filter(**{f"{WINDOW_ROW_NUMBER}__lte": 1}),
        "a tightened window upper bound (an extra/changed row-number lookup)",
    ),
    (
        lambda qs: qs.filter(**{f"{WINDOW_ROW_NUMBER}__gt": 1}),
        "an added window lower bound the plan never carried",
    ),
    (_without_window_quals, "a dropped window bound"),
]


@pytest.mark.parametrize(("mutate", "reason"), _UNRECOGNIZED_LATERAL_SHAPES)
def test_extract_returns_none_for_unrecognized_shapes(
    mutate: Callable[[LateralQuerySet], LateralQuerySet],
    reason: str,
) -> None:
    """Every unrecognized fetch-time mutation falls back to the windowed body.

    Includes the shared window-state guard: a leaf whose ``lhs``
    is the planned ``Window`` annotation but whose bound / multiplicity differs
    from the captured plan is caught here even though ``contains_over_clause`` would
    structurally accept it - the recognizer must execute the range it PLANNED, not
    an arbitrary row-number predicate the ORM query was mutated into.
    """
    queryset = _prefetch_filtered(_shelf_books_request(), "shelf", [Shelf(pk=1)])
    mutated = mutate(queryset)
    assert isinstance(mutated, LateralQuerySet)
    assert _recognize_lateral_fetch(mutated, _lateral_spec(queryset)) is None, reason


def test_extract_carries_a_fetch_time_projection_into_the_branch() -> None:
    """A projection narrowed after planning is the branch's own: Django compiles it there."""
    queryset = _prefetch_filtered(_shelf_books_request(), "shelf", [Shelf(pk=1)])
    narrowed = queryset.only("id", "shelf_id")
    assert isinstance(narrowed, LateralQuerySet)
    spec = _lateral_spec(queryset)
    ids, branch = _recognized(narrowed, spec)
    sql, _params = build_lateral_sql(spec, ids, branch, using="default")
    assert '(SELECT "library_book"."id", "library_book"."shelf_id", ROW_NUMBER() OVER' in sql


def test_extract_returns_none_without_a_parent_filter() -> None:
    """The bare planned queryset (no prefetch filter yet) has no parent list."""
    queryset = _planned_lateral_queryset(_shelf_books_request())
    assert _recognize_lateral_fetch(queryset, _lateral_spec(queryset)) is None


def test_extract_returns_none_for_an_ored_parent_filter() -> None:
    """A parent filter nested under OR is neither a window qual nor extractable."""
    queryset = _planned_lateral_queryset(_shelf_books_request(limit=None))
    queryset = queryset.filter(Q(shelf__in=[1]) | Q(title="x"))
    assert _recognize_lateral_fetch(queryset, _lateral_spec(queryset)) is None


def test_extract_returns_none_for_a_mutated_root_node() -> None:
    """A negated or OR-connected root is not the planner's shape - fall back."""
    queryset = _prefetch_filtered(_shelf_books_request(), "shelf", [Shelf(pk=1)])
    spec = _lateral_spec(queryset)
    or_root = queryset.all()
    or_root.query.where.connector = "OR"
    assert _recognize_lateral_fetch(or_root, spec) is None
    negated_root = queryset.all()
    negated_root.query.where.negated = True
    assert _recognize_lateral_fetch(negated_root, spec) is None


def test_parent_in_values_guards_target_and_rhs_shapes() -> None:
    """The ``__in`` matcher's defensive tail, pinned with synthetic nodes.

    ``_parent_in_values`` matches the requested target column and table and
    declines expressions or subqueries instead of treating them as parent ids.
    """
    no_target = SimpleNamespace(lookup_name="in", lhs=None, rhs=[1])
    assert _parent_in_values(no_target, column="shelf_id", table="library_book") is None
    unresolved_rhs = SimpleNamespace(
        lookup_name="in",
        lhs=SimpleNamespace(
            target=SimpleNamespace(
                column="shelf_id",
                model=SimpleNamespace(_meta=SimpleNamespace(db_table="library_book")),
            ),
        ),
        rhs=Shelf.objects.all(),  # a subquery rhs is not a plain value list.
    )
    assert _parent_in_values(unresolved_rhs, column="shelf_id", table="library_book") is None
    wrong_table = SimpleNamespace(
        lookup_name="in",
        lhs=SimpleNamespace(
            target=SimpleNamespace(
                column="shelf_id",
                model=SimpleNamespace(_meta=SimpleNamespace(db_table="other_table")),
            ),
        ),
        rhs=[1],
    )
    assert _parent_in_values(wrong_table, column="shelf_id", table="library_book") is None
    matching_target = SimpleNamespace(
        column="shelf_id",
        model=SimpleNamespace(_meta=SimpleNamespace(db_table="library_book")),
    )
    expression_member = SimpleNamespace(
        lookup_name="in",
        lhs=SimpleNamespace(target=matching_target),
        rhs=[1, F("id")],
    )
    assert _parent_in_values(expression_member, column="shelf_id", table="library_book") is None
    tuple_rhs = SimpleNamespace(
        lookup_name="in",
        lhs=SimpleNamespace(target=matching_target),
        rhs=(1, 2),
    )
    assert _parent_in_values(tuple_rhs, column="shelf_id", table="library_book") == [1, 2]


# ---------------------------------------------------------------------------
# Execution (scripted cursor over a Postgres facade)
# ---------------------------------------------------------------------------


class _ScriptedCursor:
    def __init__(self, columns: tuple[str, ...], rows: list[tuple[object, ...]]) -> None:
        self.rows = rows
        self.description = [(column,) for column in columns]
        self.executed: tuple[str, object] | None = None
        self.closed = False

    def execute(self, sql: str, params: object) -> None:
        self.executed = (sql, params)

    def __iter__(self) -> Iterator[tuple[object, ...]]:
        return iter(self.rows)

    def close(self) -> None:
        self.closed = True

    def executed_call(self) -> tuple[str, object]:
        """The one ``(sql, params)`` the code under test executed."""
        assert self.executed is not None
        return self.executed


class _PostgresFacade:
    """The real connection with the vendor flipped and the cursor scripted.

    Delegation keeps ``ops.quote_name`` and ``Field.db_type`` real, so the
    executed SQL in these tests is byte-for-byte what a Postgres connection
    would receive (modulo the backend's identical double-quote quoting). Django's
    raw query opens its cursor on the real connection, so ``install`` scripts that too.
    """

    vendor = "postgresql"

    def __init__(
        self,
        columns: tuple[str, ...] = ("id",),
        rows: Sequence[tuple[object, ...]] = (),
    ) -> None:
        self._real = connections["default"]
        self.scripted_cursor = _ScriptedCursor(columns, list(rows))

    def install(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """Serve ``default`` from this facade for the rest of the test."""
        monkeypatch.setattr(lateral_fetch, "connections", {"default": self})
        monkeypatch.setattr(self._real, "cursor", lambda: self.scripted_cursor)

    def __getattr__(self, name: str) -> object:
        return read_attr(self._real, name)


#: The columns the ``Shelf.books`` lateral query returns for the walker's projection.
_BOOK_PAGE_COLUMNS = (
    "id",
    "title",
    "shelf_id",
    WINDOW_ROW_NUMBER,
    WINDOW_TOTAL_COUNT,
)


def test_lateral_execution_instantiates_window_rows(monkeypatch: pytest.MonkeyPatch) -> None:
    """The full lateral fetch: extraction, SQL, params, and row instantiation."""
    queryset = _prefetch_filtered(_shelf_books_request(), "shelf", [Shelf(pk=1), Shelf(pk=2)])
    facade = _PostgresFacade(
        _BOOK_PAGE_COLUMNS,
        [
            (
                101,
                "Alpha",
                1,
                1,
                3,
            ),
            (
                102,
                "Beta",
                1,
                2,
                3,
            ),
            (
                201,
                "Gamma",
                2,
                1,
                1,
            ),
        ],
    )
    facade.install(monkeypatch)
    # Iterate the queryset itself (not the extraction helper): the pin covers
    # ``_fetch_all`` landing the lateral rows in the result cache.
    rows = list(queryset)
    sql, params = facade.scripted_cursor.executed_call()
    assert "CROSS JOIN LATERAL" in sql
    assert "unnest(%s::bigint[])" in sql  # the FK db_type drives the parent array cast.
    assert params == ([1, 2], 1)
    assert facade.scripted_cursor.closed
    assert [type(row) for row in rows] == [Book, Book, Book]
    assert [(saved_pk(row), row.title, row.shelf_id) for row in instances_of(Book, rows)] == [
        (101, "Alpha", 1),
        (102, "Beta", 1),
        (201, "Gamma", 2),
    ]
    assert [getattr(row, WINDOW_ROW_NUMBER) for row in rows] == [1, 2, 1]
    assert [getattr(row, WINDOW_TOTAL_COUNT) for row in rows] == [3, 3, 1]
    # The projection matches the windowed ``.only()`` shape: unfetched columns defer.
    assert rows[0].get_deferred_fields() == {"subtitle", "circulation_status"}
    assert rows[0]._state.db == "default"


def test_lateral_rows_carry_the_mark_of_the_queryset_that_loaded_them(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Rows built outside the queryset's own row iterable are marked for the hooked type as its rows are.

    What the mark saves a response needs a PostgreSQL server:
    ``test_lateral_strategy_api.py::test_a_lateral_shelf_answers_the_way_back_to_it_without_its_hook_running_again``.
    """
    queryset = _prefetch_filtered(_shelf_books_request(), "shelf", [Shelf(pk=1)])
    mark_scoped(queryset, Book)
    row = (
        101,
        "Alpha",
        1,
        1,
        1,
    )
    facade = _PostgresFacade(_BOOK_PAGE_COLUMNS, [row])
    facade.install(monkeypatch)

    assert [is_scoped_for(book, Book) for book in queryset] == [True]
    assert facade.scripted_cursor.executed is not None


def test_lateral_execution_compiles_the_visibility_scope_into_the_branch(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The recognized visibility scope rides Django's compiled branch at execution.

    The full path over the facade: a DIRECT_FK spec carrying a single-table
    ``exclude`` scope executes it beside the parent-link equality, with its
    bind value after the parent ids.
    """
    queryset = _prefetch_filtered(
        _shelf_books_visibility_request(with_total_count=False),
        "shelf",
        [Shelf(pk=1)],
    )
    facade = _PostgresFacade()
    facade.install(monkeypatch)
    assert _fetch_lateral_rows(queryset) == []
    sql, params = facade.scripted_cursor.executed_call()
    assert "CROSS JOIN LATERAL" in sql
    assert (
        'WHERE (NOT ("library_book"."circulation_status" = %s)'
        ' AND "library_book"."shelf_id" = ("__dst_parents"."shelf_id"))' in sql
    )
    assert params == ([1], "repair")  # parent array, scope bind.


def test_lateral_execution_sets_m2m_prefetch_values(monkeypatch: pytest.MonkeyPatch) -> None:
    """M2M rows carry the ``_prefetch_related_val_*`` parent id Django attaches by.

    Django's one through join stays in the compiled branch and carries the
    parent match.
    """
    queryset = _prefetch_filtered(
        _request(Genre, "books", with_total_count=False),
        "genres",
        [Genre(pk=5)],
    )
    queryset = queryset.extra(
        select={"_prefetch_related_val_genre_id": '"library_book_genres"."genre_id"'},
    )
    assert isinstance(queryset, LateralQuerySet)
    fields = [require(field.column, is_str) for field in Book._meta.concrete_fields]
    facade = _PostgresFacade(
        (_GENRE_PREFETCH_COLUMN, *fields, WINDOW_ROW_NUMBER),
        [(5, *range(100, 100 + len(fields)), 1)],
    )
    facade.install(monkeypatch)
    fetched = _fetch_lateral_rows(queryset)
    assert fetched is not None
    (instance,) = fetched
    # extra(select=...) sets the column on each row at run time; the model class does not declare it
    assert getattr(instance, _GENRE_PREFETCH_COLUMN) == 5
    assert getattr(instance, WINDOW_ROW_NUMBER) == 1
    assert not hasattr(instance, WINDOW_TOTAL_COUNT)
    sql, params = facade.scripted_cursor.executed_call()
    assert "_dst_total_count" not in sql
    assert sql.count("INNER JOIN") == 1
    assert (
        'FROM "library_book" INNER JOIN "library_book_genres"'
        ' ON ("library_book"."id" = "library_book_genres"."book_id")'
        ' WHERE "library_book_genres"."genre_id" = ("__dst_parents"."genre_id")' in sql
    )
    assert params == ([5],)


def test_lateral_execution_reads_a_column_name_postgresql_cuts(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A name over the backend's identifier limit comes back cut and still lands under its own.

    PostgreSQL cuts ``_prefetch_related_val_<attname>`` at 63 bytes for a long through
    field, and Django's M2M attachment reads the whole name off each row.
    """
    queryset = _prefetch_filtered(
        _request(Genre, "books", with_total_count=False),
        "genres",
        [Genre(pk=5)],
    )
    queryset = queryset.extra(
        select={"_prefetch_related_val_genre_id": '"library_book_genres"."genre_id"'},
    )
    assert isinstance(queryset, LateralQuerySet)
    limit = len(_GENRE_PREFETCH_COLUMN) - 3
    facade = _PostgresFacade(
        (_GENRE_PREFETCH_COLUMN[:limit], "id", WINDOW_ROW_NUMBER),
        [(5, 101, 1)],
    )
    facade.install(monkeypatch)
    monkeypatch.setattr(connections["default"].ops, "max_name_length", lambda: limit)
    fetched = _fetch_lateral_rows(queryset)
    assert fetched is not None
    (instance,) = fetched
    assert getattr(instance, _GENRE_PREFETCH_COLUMN) == 5
    assert instance == Book(pk=101)


def test_lateral_execution_deduplicates_parent_ids(monkeypatch: pytest.MonkeyPatch) -> None:
    """Repeated parent ids execute one lateral branch instead of duplicating child rows."""
    queryset = _prefetch_filtered(
        _shelf_books_request(),
        "shelf",
        [Shelf(pk=1), Shelf(pk=1), Shelf(pk=2)],
    )
    facade = _PostgresFacade()
    facade.install(monkeypatch)
    assert _fetch_lateral_rows(queryset) == []
    _sql, params = facade.scripted_cursor.executed_call()
    assert params == ([1, 2], 1)


def test_lateral_execution_binds_a_relation_typed_parent_key_as_one_array(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A key stored two multi-table links down binds its ids as one typed array.

    ``KioskFault.kiosk`` targets ``SelfServeDesk.lendingdesk_ptr``, a relation whose
    column stores ``Venue.id``: the SQL text stays one ``unnest`` parameter whatever the
    parent count.
    """
    queryset = _prefetch_filtered(
        _request(
            SelfServeDesk,
            "faults",
            child_queryset=KioskFault.objects.only("id", "kiosk_id"),
            order_by=("id",),
        ),
        "kiosk",
        [SelfServeDesk(pk=4), SelfServeDesk(pk=7), SelfServeDesk(pk=9)],
    )
    facade = _PostgresFacade()
    facade.install(monkeypatch)
    assert _fetch_lateral_rows(queryset) == []
    sql, params = facade.scripted_cursor.executed_call()
    assert 'FROM unnest(%s::bigint[]) AS "__dst_parents"("kiosk_id")' in sql
    assert "VALUES" not in sql
    assert params == ([4, 7, 9], 1)


def test_parent_id_deduplication_handles_hashable_and_unhashable_values() -> None:
    """Hashable values de-duplicate; unhashable values retain their input order."""
    assert _deduplicate_parent_ids(
        [
            1,
            None,
            1,
            2,
        ],
    ) == [1, 2]
    assert _deduplicate_parent_ids(
        [
            [1],
            None,
            [1],
            [2],
        ],
    ) == [[1], [1], [2]]


def test_lateral_rows_run_through_django_field_converters(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Raw JSON text is converted exactly as ORM-compiled model rows are."""
    request = _request(
        ScalarSpecimen,
        "children",
        child_queryset=ScalarSpecimen.objects.only("id", "payload", "parent_id"),
        with_total_count=False,
    )
    queryset = _prefetch_filtered(request, "parent", [ScalarSpecimen(pk=1)])
    facade = _PostgresFacade(
        (
            "id",
            "payload",
            "parent_id",
            WINDOW_ROW_NUMBER,
        ),
        [
            (
                2,
                '{"rank": 2}',
                1,
                1,
            ),
        ],
    )
    facade.install(monkeypatch)
    (specimen,) = instances_of(ScalarSpecimen, queryset)
    assert specimen.payload == {"rank": 2}


def test_lateral_execution_serves_zero_parents_without_sql(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """An empty parent list returns an empty page without executing anything."""
    queryset = _prefetch_filtered(_shelf_books_request(), "shelf", [])
    facade = _PostgresFacade()
    facade.install(monkeypatch)
    assert _fetch_lateral_rows(queryset) == []
    assert facade.scripted_cursor.executed is None


def test_fetch_returns_none_when_extraction_fails_on_postgres(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Unextractable state on a real-vendor connection still falls back."""
    # The bare planned queryset carries no parent filter -> extraction None.
    queryset = _planned_lateral_queryset(_shelf_books_request())
    facade = _PostgresFacade()
    facade.install(monkeypatch)
    assert _fetch_lateral_rows(queryset) is None
    assert facade.scripted_cursor.executed is None


def test_fetch_returns_none_for_values_iteration(monkeypatch: pytest.MonkeyPatch) -> None:
    """``values_list()`` changes row shape - never intercepted."""
    queryset = _prefetch_filtered(_shelf_books_request(), "shelf", [Shelf(pk=1)])
    facade = _PostgresFacade()
    facade.install(monkeypatch)
    values_queryset = queryset.values_list("id")
    assert isinstance(values_queryset, LateralQuerySet)
    assert _fetch_lateral_rows(values_queryset) is None


def test_fetch_vendor_follows_the_queryset_alias_not_default(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A routed non-Postgres alias windows even when ``default`` is Postgres."""
    queryset = _prefetch_filtered(
        _shelf_books_request(),
        "shelf",
        [Shelf(pk=1)],
    ).using("archive")
    default = _PostgresFacade()
    archive = SimpleNamespace(vendor="sqlite")
    monkeypatch.setattr(
        lateral_fetch,
        "connections",
        {"default": default, "archive": archive},
    )

    assert queryset.db == "archive"
    assert _fetch_lateral_rows(queryset) is None
    assert default.scripted_cursor.executed is None


# ---------------------------------------------------------------------------
# The in-object windowed fallback for a queryset the lateral spec refuses
# ---------------------------------------------------------------------------


def test_spec_downgrades_for_custom_queryset_subclasses() -> None:
    """A custom ``QuerySet`` subclass keeps the windowed strategy.

    ``RecognizedFetchQuerySet.rebind`` swaps the queryset class, which would erase a
    manager/visibility subclass's ``_clone`` state and iterator behavior.
    The lateral spec refuses anything but a plain ``QuerySet``; the windowed
    downgrade preserves the subclass AND its clone-carried state through the
    window annotations.
    """

    class _StatefulQuerySet(QuerySet[Book]):
        marker: str | None = None

        def _clone(self) -> Self:
            clone = super_clone_queryset(_StatefulQuerySet, self)
            assert isinstance(clone, type(self))
            clone.marker = self.marker
            return clone

    stateful = _StatefulQuerySet(model=Book).only("id", "title", "shelf_id")
    stateful.marker = "visibility-scope"
    plan = OptimizationPlan()
    assert (
        LateralPrefetchStrategy().plan(
            _shelf_books_request(child_queryset=stateful),
            plan,
        )
        is True
    )
    (entry,) = plan.prefetch_related
    assert isinstance(entry, Prefetch)
    assert not isinstance(entry.queryset, LateralQuerySet)
    assert isinstance(entry.queryset, _StatefulQuerySet)
    assert entry.queryset.marker == "visibility-scope"
    assert WINDOW_ROW_NUMBER in entry.queryset.query.annotations


def test_spec_refuses_unsupported_lateral_join_shape() -> None:
    """An unsupported join shape cannot build a LateralWindowSpec."""
    req = _shelf_books_request()
    unsupported_join = dataclasses.replace(
        classify_relation_join(Book._meta.get_field("shelf")),
        lateral_shape=LateralJoinShape.UNSUPPORTED,
    )
    req = dataclasses.replace(req, join=unsupported_join)
    assert _build_lateral_spec(req) is None


@pytest.mark.parametrize(
    ("order", "values", "other"),
    [
        pytest.param(("id",), (100,), (99,), id="one-column"),
        pytest.param(("title", "-id"), ("Dune", 50), ("Dune", 49), id="two-column"),
        pytest.param(
            ("circulation_status", "title", "id"),
            ("available", "Dune", 50),
            ("available", "Different", 99),
            id="three-column",
        ),
    ],
)
def test_lateral_fetch_recognizes_planned_seek_residue_by_width(
    order: tuple[str, ...],
    values: tuple[object, ...],
    other: tuple[object, ...],
) -> None:
    """A count-free seek of any width is the planned residue; another cursor's is not."""

    def seek_request(cursor_values: tuple[object, ...]) -> NestedConnectionRequest:
        seek = KeysetSeek(
            columns=cursor_columns_for(Book, order),
            cursor=KeysetCursor(values=cursor_values),
        )
        return _shelf_books_request(
            child_queryset=Book.objects.only("id", "title", "circulation_status", "shelf_id"),
            keyset_seek=seek,
            order_by=order,
            with_total_count=False,
        )

    prefetched = _prefetch_filtered(seek_request(values), "shelf_id", [Shelf(id=1), Shelf(id=2)])
    spec = _lateral_spec(prefetched)
    assert _recognized(prefetched, spec)[0] == [1, 2]
    other_spec = _lateral_spec(_planned_lateral_queryset(seek_request(other)))
    assert _recognize_lateral_fetch(prefetched, other_spec) is None


def test_build_window_spec_unsupported_shape_returns_none() -> None:
    req = _shelf_books_request()
    bad_join = dataclasses.replace(req.join, lateral_shape="UNSUPPORTED_SHAPE")
    req_bad = dataclasses.replace(req, join=bad_join)
    assert _build_lateral_spec(req_bad) is None


def test_lateral_sql_namespace_derivation() -> None:
    """All lateral SQL aliases derive from the single LATERAL_SQL_STEM."""
    assert f"{LATERAL_SQL_STEM}_parents" == LATERAL_PARENT_ALIAS
    assert f"{LATERAL_SQL_STEM}_window" == LATERAL_WINDOW_ALIAS

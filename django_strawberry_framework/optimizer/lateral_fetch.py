"""Postgres ``CROSS JOIN LATERAL`` fetch strategy for nested connections.

The second ``NestedConnectionStrategy`` backend (``optimizer/nested_fetch.py``
owns the seam contract). The windowed default computes ``ROW_NUMBER()`` over
EVERY child of every selected parent before filtering to the page; a lateral
join instead runs the page query once per parent id::

    SELECT "__dst_parents".<link>, w.<cols>, w."_dst_row_number", ...
    FROM unnest(%s::bigint[]) AS "__dst_parents"(<link>)
    CROSS JOIN LATERAL (<the windowed child query>) "__dst_window"
    WHERE <the exact row-number range ``apply_window_pagination`` plans>
    ORDER BY "__dst_parents".<link>, "__dst_window"."_dst_row_number"

Django's compiler writes the branch: the fetch-time windowed queryset's own
query, its window-range quals dropped and its prefetch ``__in`` swapped for an
equality against the parent relation's column, named after the parent-link
column ``<link>``. The projection, the
window annotations, an M2M through join, a keyset seek and a visibility scope
are the planned body's, compiled as the windowed strategy compiles them; a
uniform-direction seek becomes one row-value comparison, the tight index
condition a ``(parent link, order columns...)`` index serves.
A bounded positive first page starting at offset zero keeps the branch's
``ORDER BY`` with a ``LIMIT`` that includes any next-page probe row. For a
count-free page, a compatible ordered access path can stop at that bound.
A counted page still evaluates the full partition. The other page shapes
use the row-number range.
The row numbers, marker rows (spec-033 Decision 5) and forward order agree
with ``plans.py::apply_window_pagination``, so the prefetched rows satisfy
``connection.py::_resolve_from_window``'s attachment contract.

``LateralPrefetchStrategy.plan`` builds the SAME windowed queryset the default
strategy would and carries the lateral spec alongside it on a
``LateralQuerySet``. At fetch time the queryset swaps in the lateral SQL only
when everything it expects holds - Postgres vendor, plain model iteration
under Django's default fetch mode, and a query matching the planned window:
the projection, the window predicates, Django's prefetch ``__in`` lookup (it
contains values of the relation's parent-side target field, commonly the
primary key) and a WHERE residue equal to the planned body's. Anything
unrecognized - a Django-internals drift, a consumer mutation, a non-Postgres
``.using()`` route - falls through to the superclass ``_fetch_all``, which
executes the windowed body: a performance downgrade, never a correctness
cliff.

Plan-time shapes the lateral strategy does not take (``select_related``, child
annotations, an order term Django does not compile to a bare child-table column,
a composite primary key, selected/ordered columns from a multi-table
inheritance parent, or a through model holding its two keys on different
multi-table-inheritance levels) downgrade INSIDE the strategy to the windowed
plan - the selection is still planned, so spec-033 Decision 6 strictness
visibility is unaffected. A child ``get_queryset`` visibility scope goes
lateral when it is a single-table plain-column WHERE on the DIRECT_FK
non-keyset shape (the common anonymous-traffic case). A multi-table /
``Exists`` / ``Subquery`` / expression qual, an ``is_empty()`` (``qs.none()``)
hook, an M2M through filter, or a keyset shape's filter downgrades.
The refusal arms decided before any strategy runs - among them sidecar input,
``OptimizerHint.SKIP``, an unwindowable child queryset, a window the slice
arithmetic cannot express, and an unwindowable relation kind - never reach any
strategy; divergent aliases arrive as one request per response key, each
self-contained.

SQL-injection surface: Django compiles the branch with its own parameters;
every identifier the outer query adds passes through
``connection.ops.quote_name`` and every VALUE (parent ids, row-number bounds)
is a query parameter; nothing user-controlled is interpolated.

Scalar parent keys use one typed Postgres array parameter, keeping SQL text and
parameter count constant as the parent page grows. JSON, array, range, and
other non-scalar/custom key types use individually prepared typed ``VALUES``
rows instead: wrapping those values in a second array changes psycopg's
adaptation semantics and was the source of incorrect parent-key fidelity.
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from typing import TYPE_CHECKING, ClassVar

from django.core.exceptions import EmptyResultSet
from django.db import connections
from django.db.models import F, Field, Func, Q, QuerySet, Value
from django.db.models.expressions import Col, OrderBy
from django.db.models.lookups import Exact, GreaterThan, LessThan
from django.db.models.sql.where import AND, WhereNode
from django.utils.tree import Node
from typing_extensions import override

from django_strawberry_framework.keyset import keyset_seek_greater
from django_strawberry_framework.utils._narrowing import (
    call_method,
    is_iterable,
    is_str,
    list_of,
    read_attr,
    require,
)
from django_strawberry_framework.utils._queryset_private import queryset_uses_default_fetch_mode
from django_strawberry_framework.utils.connections import (
    window_range_plan,
)
from django_strawberry_framework.utils.typing import object_result

from .join_taxonomy import LateralJoinShape
from .nested_fetch import (
    WINDOWED_STRATEGY,
    NestedConnectionRequest,
    RecognizedFetchQuerySet,
    _is_window_qual,
    _parent_in_values,
    attach_windowed_prefetch,
    selected_cols,
    unwindowable_child_queryset_reason,
)
from .plans import (
    WINDOW_ROW_NUMBER,
    WINDOW_ROW_NUMBER_REVERSED,
    WINDOW_TOTAL_COUNT,
    OptimizationPlan,
    _query_compiler,
)

if TYPE_CHECKING:
    from collections.abc import Callable, Iterable, Sequence
    from typing import TypeAlias

    from django.db import models
    from django.db.models.expressions import Expression
    from django.db.models.sql import Query
    from django.db.models.sql.compiler import SQLCompiler

    from django_strawberry_framework.keyset import KeysetSeek
    from django_strawberry_framework.utils.typing import ConcreteField, ForeignKeyField

    from .plans import OrderEntry

    #: A compiled SQL fragment: ``(sql, params)``.
    CompiledSQL: TypeAlias = tuple[str, list[object]]
    #: A field's database-value adapter (``Field.get_db_prep_value`` bound to a connection).
    PrepareValue: TypeAlias = Callable[[ConcreteField, object], object]

#: The stem prefix for synthesized lateral SQL table aliases.
#: Single root source of truth for the package-owned lateral SQL namespace.
LATERAL_SQL_STEM = "__dst"

#: The typed parent relation the lateral SQL binds parent ids to (its one column
#: is named after the parent-link column) and the branch's alias. Derived from
#: ``LATERAL_SQL_STEM`` so changing the SQL namespace is a single edit.
LATERAL_PARENT_ALIAS = f"{LATERAL_SQL_STEM}_parents"
LATERAL_WINDOW_ALIAS = f"{LATERAL_SQL_STEM}_window"

# Django scalar field identities that psycopg can safely adapt as one Postgres
# array parameter after per-element ``get_db_prep_value``. Unknown/custom and
# structured field types deliberately take the typed ``VALUES`` fallback.
_ARRAY_BINDABLE_PARENT_FIELD_TYPES = frozenset(
    {
        "AutoField",
        "BigAutoField",
        "BigIntegerField",
        "BinaryField",
        "BooleanField",
        "CharField",
        "DateField",
        "DateTimeField",
        "DecimalField",
        "DurationField",
        "EmailField",
        "FilePathField",
        "FloatField",
        "GenericIPAddressField",
        "IntegerField",
        "PositiveBigIntegerField",
        "PositiveIntegerField",
        "PositiveSmallIntegerField",
        "SlugField",
        "SmallAutoField",
        "SmallIntegerField",
        "TextField",
        "TimeField",
        "URLField",
        "UUIDField",
    },
)

#: Annotations the planned windowed body owns; any OTHER annotation on the
#: queryset at fetch time means someone mutated it - fall back.
_WINDOW_ANNOTATIONS = frozenset(
    {WINDOW_ROW_NUMBER, WINDOW_TOTAL_COUNT, WINDOW_ROW_NUMBER_REVERSED},
)


@dataclass(frozen=True)
class LateralWindowSpec:
    """Everything the lateral fetch needs beyond the windowed body, resolved at plan time.

    ``select_columns`` is the ``(attname, db column)`` projection in
    ``concrete_fields`` order (the ``Model.from_db`` deferred-instance
    contract); ``parent_link_field`` is the FK whose column matches the
    declared parent-side target field's value. The FK lives on the child
    table for ``DIRECT_FK`` and on the through table for ``THROUGH_TABLE``.
    Its ``db_type`` provides the cast, and its target field provides the
    converter for each parent-link value. The
    ``_prefetch_related_val_<attname>`` attributes in ``prefetch_value_aliases``
    carry the same value for Django's M2M attachment. ``query_order_by`` freezes
    the planned ordering. ``select_fields`` holds the field of each
    ``select_columns`` entry; its ``get_col`` builds the column expression
    Django's converter chain reads. ``planned_where`` is the windowed body's
    WHERE beyond its window-range quals (a count-free keyset seek or a
    single-table visibility scope), which the fetch-time residue must equal.
    ``branch_seek`` is a uniform-direction seek's row-value form, which the
    branch carries in place of that residue.
    """

    model: type[models.Model]
    db_table: str
    select_columns: tuple[tuple[str, str], ...]
    select_fields: tuple[ConcreteField, ...]
    query_order_by: tuple[OrderEntry, ...]
    parent_link_field: ForeignKeyField
    parent_link_table: str
    parent_link_column: str
    prefetch_value_aliases: tuple[str, ...]
    offset: int
    limit: int | None
    reverse: bool
    with_total_count: bool
    next_page_probe: bool = False
    planned_where: tuple[object, ...] = ()
    branch_seek: Q | None = None


def build_lateral_sql(
    spec: LateralWindowSpec,
    parent_ids: Sequence[object],
    branch: Query,
    *,
    using: str,
    parent_cast: str | None = None,
    prepare_value: PrepareValue | None = None,
) -> CompiledSQL:
    """Render the lateral page query for ``spec`` over ``parent_ids``.

    ``branch`` is the windowed child query ``_recognize_lateral_fetch`` reduced
    to the planned residue plus the parent-link equality; Django's compiler for
    ``using`` writes it, so a scope or seek it carries binds through Django's
    own lookups and field adapters. Raises ``EmptyResultSet`` when that residue
    matches no row. Every value the outer query adds - the parent ids and every
    row-number bound - is a parameter. ``parent_cast`` (the parent link
    column's ``db_type``, e.g. ``"bigint"``) types the parent relation.
    Scalar target fields bind all ids as one typed array parameter through
    ``unnest``; structured or unknown target fields use one typed ``VALUES``
    parameter per id so field-specific adapters retain their value semantics.
    ``None`` leaves parent values to the driver's parameter typing and thus
    uses ``VALUES``. ``prepare_value`` applies the parent-link field's
    database adapter to each id. Production passes
    ``Field.get_db_prep_value``; tests may omit it for already-adaptable
    scalar values.

    The row-number range predicate reproduces ``apply_window_pagination``
    branch for branch (forward bounds, the ``OR rn = 1`` marker row for the
    ambiguous shapes, the reversed row number for ``last``-only
    windows, ``None``/``sys.maxsize`` as "no upper bound") so a lateral page
    is row-for-row the windowed page.

    A forward page with zero offset and a bounded positive limit keeps the
    branch's ``ORDER BY`` and adds ``LIMIT`` (the probe row included) instead
    of an outer row-number filter: the same rows and row numbers, but a
    ``LIMIT`` the Postgres planner can cost, so it picks an order-satisfying
    index and stops each branch at the bound, where an ``rn <= N`` filter relies
    on the uncosted window run condition. With ``with_total_count`` the branch
    still evaluates the full partition. Every other shape drops the branch's
    ``ORDER BY``: the outer query orders the rows.
    """
    qn = connections[using].ops.quote_name
    pid = f"{qn(LATERAL_PARENT_ALIAS)}.{qn(spec.parent_link_column)}"
    window = qn(LATERAL_WINDOW_ALIAS)
    rn = f"{window}.{qn(WINDOW_ROW_NUMBER)}"
    prepared_parent_ids = [
        prepare_value(spec.parent_link_field, value) if prepare_value is not None else value
        for value in parent_ids
    ]
    use_parent_array = (
        parent_cast is not None
        and spec.parent_link_field.target_field.get_internal_type()
        in _ARRAY_BINDABLE_PARENT_FIELD_TYPES
    )
    params: list[object] = [prepared_parent_ids] if use_parent_array else list(prepared_parent_ids)
    range_plan = window_range_plan(
        offset=spec.offset,
        limit=spec.limit,
        reverse=spec.reverse,
        next_page_probe=spec.next_page_probe,
    )
    if range_plan.plain_first_page:
        # ``first: N``: in-branch ORDER BY + LIMIT (see the docstring). The row
        # numbers are computed BEFORE the limit applies, so the returned rows
        # carry rn 1..N exactly as the filtered shape would. ``fetch_limit`` is
        # the page size plus the one ``next_page_probe`` sentinel row the
        # resolver drops.
        branch.set_limits(high=range_plan.fetch_limit)
    else:
        branch.clear_ordering(force=True)
    branch_sql, branch_params = _query_compiler(branch, using).as_sql()
    params.extend(branch_params)
    # The range predicate: the shared ``window_range_plan`` decisions (the
    # same plan ``apply_window_pagination`` renders as ``Q`` objects), here
    # rendered as raw SQL - only the rendering is lateral-specific.
    range_parts: list[str] = []
    if range_plan.lower_bound is not None:
        range_parts.append(f"{rn} > %s")
        params.append(range_plan.lower_bound)
    if range_plan.fetch_upper_bound is not None and not range_plan.plain_first_page:
        # Bind the FETCH ceiling (page bound plus the probe sentinel) so the
        # composed offset page fetches the ``rn == upper_bound + 1`` sentinel
        # the resolver reads ``hasNextPage`` from; equals ``upper_bound`` when
        # the probe is off (reverse pages never probe). Matches the ORM
        # renderer's ``fetch_upper_bound`` bind - the two dialects must not
        # diverge (a raw ``upper_bound`` here would leave ``hasNextPage``
        # constantly False on PG only).
        bound_column = f"{window}.{qn(WINDOW_ROW_NUMBER_REVERSED)}" if range_plan.reverse else rn
        range_parts.append(f"{bound_column} <= %s")
        params.append(range_plan.fetch_upper_bound)
    where_sql = " AND ".join(range_parts)
    if range_plan.add_marker_rows:
        # The ambiguous-shape marker row (spec-033 Decision 5): keep each
        # parent's row 1 so an empty page and a childless parent stay
        # distinguishable.
        where_sql = f"({where_sql}) OR {rn} = 1"
    outer_select = [pid]
    outer_select.extend(f"{window}.{qn(column)}" for _, column in spec.select_columns)
    outer_select.append(rn)
    if spec.with_total_count:
        outer_select.append(f"{window}.{qn(WINDOW_TOTAL_COUNT)}")
    if use_parent_array:
        parent_relation = f"unnest(%s::{parent_cast}[])"
    else:
        parent_param = "%s" if parent_cast is None else f"%s::{parent_cast}"
        parent_relation = f"(VALUES {', '.join(f'({parent_param})' for _ in prepared_parent_ids)})"
    sql = (
        f"SELECT {', '.join(outer_select)}"  # noqa: S608 - quote_name identifiers, bound values
        f" FROM {parent_relation} AS {qn(LATERAL_PARENT_ALIAS)}({qn(spec.parent_link_column)})"
        f" CROSS JOIN LATERAL ({branch_sql}) {window}"
    )
    if where_sql:
        sql += f" WHERE {where_sql}"
    return f"{sql} ORDER BY {pid}, {rn}", params


class LateralQuerySet(RecognizedFetchQuerySet):
    """A windowed-prefetch queryset that executes lateral SQL when it can.

    Constructed only by ``LateralPrefetchStrategy`` (via
    ``RecognizedFetchQuerySet.rebind``). The clone-surviving spec + the
    recognized-rows-or-windowed-body ``_fetch_all`` contract is the shared
    ``nested_fetch.py::RecognizedFetchQuerySet`` skeleton; this subclass
    supplies the lateral spec slot and the ``_fetch_lateral_rows`` recognizer.
    """

    _dst_spec_attr: ClassVar[str] = "_dst_lateral_spec"
    _dst_lateral_spec: LateralWindowSpec | None = None

    @override
    def _fetch_recognized_rows(self) -> list[models.Model] | None:
        return _fetch_lateral_rows(self)


def _fetch_lateral_rows(queryset: LateralQuerySet) -> list[models.Model] | None:
    """Execute the lateral SQL for ``queryset`` if its state is recognized.

    The superclass runs the windowed body when the spec is missing, the
    connection is routed off Postgres, Django's fetch mode needs its ORM
    iterator, ``_recognize_lateral_fetch`` declines the query, or the branch's
    residue compiles to ``EmptyResultSet``.
    """
    spec = queryset._dst_lateral_spec
    if spec is None:
        return None
    db = queryset.db
    connection = connections[db]
    if connection.vendor != "postgresql" or not queryset_uses_default_fetch_mode(queryset):
        return None
    recognized = _recognize_lateral_fetch(queryset, spec)
    if recognized is None:
        return None
    parent_ids, branch = recognized
    if not parent_ids:
        return []
    try:
        sql, params = build_lateral_sql(
            spec,
            parent_ids,
            branch,
            using=db,
            parent_cast=spec.parent_link_field.db_type(connection),
            prepare_value=lambda field, value: object_result(
                field.get_db_prep_value,
                value,
                connection,
                prepared=False,
            ),
        )
    except EmptyResultSet:
        return None
    with connection.cursor() as cursor:
        # basedpyright: django-stubs admits a closed set of Python scalars as ``execute`` params;
        # ``Field.get_db_prep_value`` returns whatever value the backend adapts, which the driver
        # binds, so the params stay ``object``. It rejects ``list[object]`` as
        # ``_ExecuteParameters``
        cursor.execute(sql, params)  # pyright: ignore[reportArgumentType]
        # DB-API ``fetchall`` returns the result rows as sequences of column values.
        raw_rows = call_method(cursor, "fetchall")
        fetched = _apply_lateral_converters(
            spec,
            require(raw_rows, is_iterable),
            _query_compiler(queryset.query, db),
        )
    return [_instantiate_row(spec, row, db) for row in fetched]


def _apply_lateral_converters(
    spec: LateralWindowSpec,
    rows: Iterable[object],
    compiler: SQLCompiler,
) -> list[tuple[object, ...]]:
    """Apply Django's backend + field converter chain to raw cursor rows."""
    expressions: list[Expression] = [
        spec.parent_link_field.target_field.get_col(spec.parent_link_table),
        *(field.get_col(spec.db_table) for field in spec.select_fields),
    ]
    converters = compiler.get_converters(expressions)
    return [
        tuple(row) for row in compiler.apply_converters((list_of(row) for row in rows), converters)
    ]


def _recognize_lateral_fetch(
    queryset: LateralQuerySet,
    spec: LateralWindowSpec,
) -> tuple[list[object], Query] | None:
    """Prove the fetch-time query IS the planned window; return its parent ids and branch.

    The fetch-time query must be EXACTLY the planned windowed body plus
    ``_filter_prefetch_queryset``'s additions: annotations limited to the
    window names, ``extra(select=...)`` limited to the M2M
    ``_prefetch_related_val_*`` aliases the spec predicted, and a WHERE tree
    whose children are window-range quals (their ``lhs`` is the cloned
    ``Window`` expression - including the nested marker-row OR node), ONE
    ``__in`` lookup on the spec's parent link column with an
    already-normalized value list (``RelatedIn`` reads the relation's
    declared parent-side target field, commonly its primary key), and a
    residue equal to the spec's ``planned_where``. The window quals must
    match the planned range through the shared queryset wrapper's normalized
    comparison. Anything else - an unexpected filter, a second IN, an
    expression rhs, a slice - returns ``None`` (the windowed body runs).

    The branch is a clone of the query whose WHERE is that residue (or the
    spec's ``branch_seek``) plus the ``__in`` lookup's own column compared
    ``exact`` to the lateral parent column, so Django keeps an M2M prefetch's
    through join.
    """
    if unwindowable_child_queryset_reason(queryset) is not None:
        return None
    query = queryset.query
    if query.select_related or query.extra_tables or query.group_by is not None:
        return None
    if _select_columns(queryset) != spec.select_columns:
        return None
    if set(query.annotations) - _WINDOW_ANNOTATIONS:
        return None
    if set(query.extra or ()) != set(spec.prefetch_value_aliases):
        return None
    column, table = spec.parent_link_column, spec.parent_link_table
    planned = queryset._planned_parent_in(spec.query_order_by, column=column, table=table)
    if planned is None or tuple(planned[1]) != spec.planned_where:
        return None
    parent_in = next(
        child
        for child in query.where.children
        if _parent_in_values(child, column=column, table=table) is not None
    )
    parent_ref = Col(LATERAL_PARENT_ALIAS, spec.parent_link_field)
    branch = query.clone()
    branch.where = WhereNode(planned[1] if spec.branch_seek is None else [], AND)
    if spec.branch_seek is not None:
        branch.add_q(spec.branch_seek)
    _ = object_result(branch.where.add, Exact(read_attr(parent_in, "lhs"), parent_ref), AND)
    return planned[0], branch


def _instantiate_row(spec: LateralWindowSpec, row: tuple[object, ...], db: str) -> models.Model:
    """Build one model instance from a lateral result row.

    Column order is fixed by ``build_lateral_sql``: parent id, the
    ``select_columns`` projection, ``_dst_row_number``, then
    ``_dst_total_count`` when planned. ``Model.from_db`` yields the same
    deferred-instance shape the windowed ``.only()`` path produces; the
    window attributes and (for M2M) the ``_prefetch_related_val_*``
    parent-id attributes are set exactly as Django's iterators would.
    """
    width = len(spec.select_columns)
    parent_id = row[0]
    instance = spec.model.from_db(
        db,
        [attname for attname, _ in spec.select_columns],
        row[1 : 1 + width],
    )
    setattr(instance, WINDOW_ROW_NUMBER, row[1 + width])
    if spec.with_total_count:
        setattr(instance, WINDOW_TOTAL_COUNT, row[2 + width])
    for alias in spec.prefetch_value_aliases:
        setattr(instance, alias, parent_id)
    return instance


class LateralPrefetchStrategy:
    """Plan nested connections as lateral-capable windowed prefetches.

    A shape that cannot build a lateral spec delegates to the windowed
    strategy during planning. That strategy can wrap an eligible single-parent
    request. A planned ``LateralQuerySet`` carries the ORM window it executes
    when the fetch alias, Django fetch mode or queryset shape rules out
    native lateral SQL.
    """

    name: str = "lateral"

    def plan(self, request: NestedConnectionRequest, plan: OptimizationPlan) -> bool:
        """Attach the lateral-capable windowed prefetch (or downgrade)."""
        spec = _build_lateral_spec(request)
        if spec is None:
            return WINDOWED_STRATEGY.plan(request, plan)

        def wrap(queryset: QuerySet[models.Model]) -> QuerySet[models.Model]:
            # The window-range quals aside, the windowed body's WHERE is the scope or
            # seek it planned (Django's prefetch ``__in`` arrives at fetch time).
            where = queryset.query.where.children
            planned_where = tuple(child for child in where if not _is_window_qual(child))
            return LateralQuerySet.rebind(queryset, replace(spec, planned_where=planned_where))

        # The shared windowed floor (``attach_windowed_prefetch``) with the
        # lateral spec riding alongside: the lateral body IS the windowed body.
        return attach_windowed_prefetch(request, plan, wrap=wrap)


#: The shared lateral-strategy singleton (stateless, like the windowed one).
LATERAL_STRATEGY = LateralPrefetchStrategy()


def _plain_single_table_where(node: Node, base_table: str) -> bool:
    """Return whether every leaf qual under ``node`` is a plain ``base_table`` column qual.

    The visibility-WHERE admission test: each leaf lookup's ``lhs`` must be a
    bare ``Col`` on the base child table (``base_table`` is the ``Col.alias``
    Django assigns the base relation) and its ``rhs`` must be a plain value, not
    an expression. Nested ``WhereNode`` subtrees - including the negated node
    Django wraps an ``exclude()`` in - recurse. A relation-traversal Col (whose
    alias is a joined table), a transform ``lhs``, or an ``Exists``/``Subquery``/
    expression ``rhs`` all fail closed, so the combined gate keeps refusing the
    shapes the lateral SQL cannot splice against the real, unaliased table.
    """
    for child in node.children:
        if isinstance(child, Node):
            if not _plain_single_table_where(child, base_table):
                return False
            continue
        lhs = getattr(child, "lhs", None)
        if not isinstance(lhs, Col) or lhs.alias != base_table:
            return False
        if hasattr(getattr(child, "rhs", None), "resolve_expression"):
            return False
    return True


def _build_lateral_spec(request: NestedConnectionRequest) -> LateralWindowSpec | None:
    """Resolve the request into a lateral spec, or ``None`` to downgrade.

    ``None`` for every plan-time shape the lateral strategy does not take:

    - a custom ``QuerySet`` subclass (a manager or visibility hook's own
      class) - ``RecognizedFetchQuerySet.rebind``'s class swap would erase subclass
      ``_clone`` state and iterator behavior, so anything but a plain
      ``QuerySet`` keeps the windowed strategy, which preserves the class;
    - a child queryset carrying ``select_related``, annotations, or ``extra``.
      A single-table plain-column visibility WHERE (a DIRECT_FK non-keyset
      ``get_queryset`` scope) is the ONE child filter it takes. A multi-table /
      ``Exists`` / ``Subquery`` / expression qual, an ``is_empty()`` hook, an
      M2M through filter, or a keyset shape's filter downgrades;
    - an ordering whose compiled terms are not bare child-table columns
      (``_order_columns``: a non-column expression, explicit nulls placement, a
      joined alias - a relation traversal or a multi-table parent column), a
      relation name the compiler orders by its model's ``Meta.ordering``
      included: it arrives expanded into those terms
      (``utils/querysets.py::expand_relation_order``);
    - a projection Django selects from a multi-table parent table
      (``_select_columns``), or a composite/columnless primary key;
    - a many-to-many whose through model holds its two keys on different
      multi-table-inheritance levels - no one through table carries both
      columns; the windowed body leaves the join to Django.
    """
    if request.keyset_seek is not None and request.with_total_count:
        # Counted keyset seek: the ORM's qualify-wrapped filtered-count window
        # (``plans.py::_apply_keyset_counted_window``) is already the
        # whole-partition scan the pre-seek count forces - a raw-SQL dialect
        # of the same scan buys nothing, so downgrade to windowed rather than
        # grow a second marker/count arithmetic.
        return None
    child_queryset = request.child_queryset
    query = child_queryset.query
    if (
        query.select_related
        or query.annotations
        or query.extra
        or query.extra_tables
        or query.group_by is not None
    ):
        return None
    if query.where.children and (
        # A single-table plain-column visibility WHERE (a target type's
        # ``get_queryset`` scope) is the one child filter the lateral strategy
        # takes; a keyset seek, a THROUGH_TABLE M2M, an ``is_empty()`` hook and
        # any multi-table / ``Exists`` / ``Subquery`` / expression qual downgrade.
        request.keyset_seek is not None
        or request.join.lateral_shape is not LateralJoinShape.DIRECT_FK
        or query.is_empty()
        or not _plain_single_table_where(query.where, child_queryset.model._meta.db_table)
    ):
        return None
    child_meta = child_queryset.model._meta
    # A composite primary key carries no single ``column``.
    if getattr(child_meta.pk, "column", None) is None:
        return None
    if type(child_queryset) is not QuerySet:
        return None  # custom subclass - the lateral class rebind would erase it.
    order_columns = _order_columns(request.order_by, child_queryset)
    if order_columns is None:
        return None
    if request.keyset_seek is not None:
        seek_signature = tuple(
            (column.field.column, column.descending) for column in request.keyset_seek.columns
        )
        if seek_signature != order_columns or len(order_columns) != len(
            request.keyset_seek.cursor.values,
        ):
            # The seek rides the order columns index-for-index (the planner
            # derives both from the window's effective order); an arity/order
            # mismatch means the two drifted - downgrade.
            return None
    select_columns = _select_columns(child_queryset)
    if select_columns is None:
        return None
    fields_by_attname = {field.attname: field for field in child_meta.concrete_fields}
    select_fields = tuple(fields_by_attname[attname] for attname, _column in select_columns)
    # Only the link-shaped fields differ between the two join shapes;
    # the resolved link FIELD OBJECTS come from the request's join descriptor
    # (``join_taxonomy.classify_relation_join`` owns everything join-shaped a
    # relation field implies - this function only READS it).
    join = request.join
    parent_link_field = join.parent_link_field
    if parent_link_field is None:
        return None
    if join.lateral_shape is LateralJoinShape.THROUGH_TABLE:
        through_child_field = join.through_child_field
        if through_child_field is None:
            return None
        if through_child_field.target_field.model._meta.db_table != child_meta.db_table:
            return None
        parent_link_table = parent_link_field.model._meta.db_table
        if through_child_field.model._meta.db_table != parent_link_table:
            return None  # keys on two inheritance levels: no one through table holds both.
        prefetch_value_aliases: tuple[str, ...] = (
            f"_prefetch_related_val_{parent_link_field.attname}",
        )
    elif join.lateral_shape is LateralJoinShape.DIRECT_FK:
        # DIRECT_FK: the child table itself carries the parent id (reverse FK /
        # reverse one-to-one; the walker never plans forward-single relations).
        parent_link_table = child_meta.db_table
        prefetch_value_aliases = ()
    else:
        return None
    return LateralWindowSpec(
        model=child_queryset.model,
        db_table=child_meta.db_table,
        select_columns=select_columns,
        select_fields=select_fields,
        query_order_by=tuple(request.order_by),
        parent_link_field=parent_link_field,
        parent_link_table=parent_link_table,
        parent_link_column=parent_link_field.column,
        prefetch_value_aliases=prefetch_value_aliases,
        offset=request.offset,
        limit=request.limit,
        reverse=request.reverse,
        with_total_count=request.with_total_count,
        next_page_probe=request.next_page_probe,
        branch_seek=None if request.keyset_seek is None else _row_value_seek(request.keyset_seek),
    )


def _row_value_seek(seek: KeysetSeek) -> Q | None:
    """Return a uniform-direction seek as one row-value comparison, or ``None`` when mixed.

    Postgres turns ``(a, b) > (x, y)`` into a tight index condition on an index
    leading ``(parent link, a, b)``, where ``KeysetSeek.q``'s portable OR
    expansion seeks on ``a >= x`` alone and filters every tie of the lead value.
    Each cursor value binds through its column's field.
    """
    greater = {keyset_seek_greater(descending=c.descending, flip=seek.flip) for c in seek.columns}
    if len(greater) != 1:
        return None

    def row(expressions: Iterable[F | Value]) -> Func:
        return Func(*expressions, template="(%(expressions)s)", output_field=Field())

    values = zip(seek.columns, seek.cursor.values, strict=True)
    lookup = GreaterThan if greater.pop() else LessThan
    return Q(
        lookup(
            row(F(column.name) for column in seek.columns),
            row(Value(value, output_field=column.field) for column, value in values),
        ),
    )


def _order_columns(
    order_by: tuple[OrderEntry, ...],
    queryset: QuerySet[models.Model],
) -> tuple[tuple[str, bool], ...] | None:
    """Map the deterministic order onto the child table's own columns, or ``None``.

    The terms are compiled the way the windowed body compiles them:
    ``SQLCompiler.get_order_by`` runs on a clone of ``queryset``'s query ordered
    by ``order_by`` alone, so a name, an ``F``, an ``asc()`` / ``desc()``
    expression and a trimmed relation key (``shelf__pk`` is ``shelf_id``) each
    resolve to the ``Col`` Django orders by. The lateral builder renders plain
    ``"column ASC/DESC"`` entries (what Django emits on Postgres for those
    terms, so window row numbers cannot drift from the windowed body's); a term
    that resolves to anything else downgrades to windowed: an expression that
    is not a bare column, explicit ``nulls_first`` / ``nulls_last``, or a column
    on a joined alias (a relation traversal, a multi-table inheritance parent
    column). An EMPTY order downgrades too: the lateral branch cannot render
    ``OVER (ORDER BY )`` (or an ``ORDER BY  LIMIT`` page), while the windowed
    body it mirrors renders a valid orderless window for the same request. A
    relation name arrives as the planner expanded it
    (``utils/querysets.py::expand_relation_order``); an order the compiler
    refuses raises Django's own error here, and one holding a term that can match
    nothing (``EmptyResultSet``) downgrades. A random order never arrives: the
    planner leaves it to the per-parent pipeline
    (``optimizer/plans.py::has_random_term``).
    """
    probe = queryset.query.clone()
    probe.clear_ordering(force=True)
    probe.order_by = order_by
    try:
        compiled = _query_compiler(probe, queryset.db).get_order_by()
    except EmptyResultSet:
        # A term that can match nothing (a subquery over ``.none()``) is no column;
        # the windowed body compiles the statement as no rows, as Django does.
        return None
    base_alias = probe.get_initial_alias()
    columns: list[tuple[str, bool]] = []
    for term, _sql in compiled:
        if not isinstance(term, OrderBy) or term.nulls_first or term.nulls_last:
            return None
        column = term.expression
        if not isinstance(column, Col) or column.alias != base_alias:
            return None
        # A column's target is a concrete field, whose ``column`` is its db column name.
        columns.append((require(column.target.column, is_str), term.descending))
    return tuple(columns) or None


def _select_columns(queryset: QuerySet[models.Model]) -> tuple[tuple[str, str], ...] | None:
    """Return the loaded ``(attname, column)`` projection in concrete-field order, or ``None``.

    The columns are ``selected_cols``'s, the ones the windowed body selects for
    the same queryset. ``None`` when a selected column lives on a multi-table
    inheritance parent (its ``Col`` carries the parent-link join's alias, which
    the lateral branch does not join).
    """
    query, cols = selected_cols(queryset)
    base_alias = query.get_initial_alias()
    if any(column.alias != base_alias for column in cols):
        return None
    # A column's target is a concrete field, whose ``column`` is its db column name.
    return tuple((column.target.attname, require(column.target.column, is_str)) for column in cols)

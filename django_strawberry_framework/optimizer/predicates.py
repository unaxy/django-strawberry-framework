"""Row-preserving ORM predicate primitives.

These builders supply ORM correlation for to-many relational filters. The
FilterSet flat-leaf applicator (``filters/sets.py::FilterSet._apply_flat_leaves``)
runs routed generated filters inside ``correlated_inner_root``, correlated
to the outer row by primary key. It attaches an ``Exists`` test when the
filter returns a different queryset and skips the test when it returns
the inner root unchanged. The target-side builder adds link predicates to
the supplied related queryset. The optimizer's cross-request
``OptimizationPlan`` cache holds no request filter values.

Multiset contract: attaching an existence test preserves each matching
occurrence in the outer queryset without adding fan-out or root ``DISTINCT``.
Each constraining routed leaf has its own existence test, so different
related rows can satisfy different leaves.

``related_rows_exist`` is the target-side sibling: "the outer row reaches a row
of THIS queryset through a relation path", built from the given rows and
correlated to the outer row by the relation's own link columns. A declared
``RelatedFilter`` branch restricts its parent with it
(``filters/sets.py::FilterSet._apply_related_constraints``), so a nested branch and a flat leaf
walking the branch read the related rows the same way.

``visible_row_exists`` is the order-side sibling: "the row an outer join
already reached is one of THESE rows", correlated by that joined row's primary
key. An order value belongs to one joined row, not to the outer row, so the
test reuses the join the value is read through instead of re-walking the path
from the outer row. A relation keyed by columns other than the related pk is
read by its carrier columns instead, wherever the path goes on: Django trims a
value read from a target column to its carrier, and ``<relation>__pk`` would add
the inner join that drops a row whose carriers match nothing, so the test
correlates on the carrier / target pairs and never adds that join; rows lacking
a target column are matched to the related row those carriers name inside the
subquery instead. Its exact type is
``utils/querysets.py::VisibleRowExists``. ``correlates_joined_rows`` answers
which models' rows that primary-key test reads as the joined rows, as
``correlates_related_rows`` answers it for ``related_rows_exist``.

``related_extreme`` is the to-many value an order reads: the smallest or largest related
value of the outer row, over joins of its own.

``row_among`` and ``row_among_any`` test the outer row itself against rows of its own
model, for the ``not`` and ``or`` a filter input composes
(``filters/inputs.py::LogicOperatorDescriptor``), in the form PostgreSQL plans as a join.
``link_among`` tests the row a forward key names against rows of the key's target, for the
nullable edge of an outermost cascade (``permissions.py::_walk``), beside its null test.

Implementation invariant: the INNER queryset built here is correlated with
``OuterRef`` and compiles inside the outer statement - it must never execute
independently. An evaluated OUTER queryset is still valid input (``.filter()``
clones the query and runs a fresh statement; a cached outer result
is never embedded in SQL), so there is no evaluated-outer input guard.

No ``negated`` parameter: negation placement is a boolean-composition decision
that belongs to the caller whose semantics are proven, not to this module.

Identity / no-op short-circuits (a filter invocation that returns its
correlated inner root unchanged) live in the caller, above this module.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, TypeVar

from django.core.exceptions import FieldDoesNotExist
from django.db.models import (
    Case,
    Exists,
    F,
    FilteredRelation,
    ForeignKey,
    OuterRef,
    Q,
    QuerySet,
    Subquery,
    When,
)
from django.db.models.constants import LOOKUP_SEP
from django.db.models.expressions import BaseExpression, Col, RawSQL, ResolvedOuterRef
from django.db.models.fields.reverse_related import ForeignObjectRel
from django.db.models.query_utils import PathInfo, refs_expression
from django.db.models.sql.datastructures import Join
from django.db.models.sql.query import Query
from django.db.models.sql.where import ExtraWhere, WhereNode

from django_strawberry_framework.exceptions import ConfigurationError
from django_strawberry_framework.utils._narrowing import (
    call_method,
    instance_state,
    is_concrete_field,
    is_dict,
    is_list_or_tuple,
    is_str,
    is_tuple,
    list_of,
    read_attr,
    require,
    require_instance,
)
from django_strawberry_framework.utils._queryset_private import queryset_db
from django_strawberry_framework.utils.querysets import VisibleRowExists
from django_strawberry_framework.utils.relations import (
    holds_row_primary_key,
    is_model_class,
    m2m_through_link_fields,
    non_pk_forward_link,
    relation_bool,
    relation_kind,
    relation_name,
    root_key_column,
)
from django_strawberry_framework.utils.typing import object_result

if TYPE_CHECKING:
    from collections.abc import Iterator, Mapping, Sequence

    from django.db import models

    from django_strawberry_framework.utils.typing import ConcreteField, ForeignKeyField, ModelField

_M = TypeVar("_M", bound="models.Model")
_RowT = TypeVar("_RowT")


def correlated_inner_root(queryset: QuerySet[_M]) -> QuerySet[_M]:
    """Return an unevaluated inner root correlated to the outer row's pk.

    Built as ``model._base_manager.using(queryset.db).filter(pk=OuterRef("pk"))``.

    - ``_base_manager``: the outer queryset already applied visibility and the
      consumer manager; the inner row exists only to test relation existence for
      an already-qualified outer pk, so replaying a filtered default manager here
      could only introduce false negatives.
    - ``queryset.db``: pins the outer queryset's resolved database alias onto the
      inner root (on a hint-less outer queryset ``.db`` invokes the router at
      build time). The inner never executes independently - the pin keeps the
      alias pair consistent, it does not re-run routing.
    - ``pk=OuterRef("pk")`` is this OUTER-SIDE builder's only correlation: the
      inner root is the outer model again, so a caller replays a filter written
      against the outer model inside it; composite primary keys compile to a
      tuple comparison on supported Django. ``related_rows_exist`` is the
      TARGET-SIDE builder, built from related rows and correlated on each
      link's own columns.
    """
    model = queryset.model
    return resolving_filtered_relations(
        model._base_manager.using(queryset.db).filter(pk=OuterRef("pk")),
        queryset,
    )


def _held_nodes(query: Query) -> Iterator[tuple[object, bool]]:
    """Yield ``query`` and each node its rows depend on, at any depth, and if it is computed whole.

    A query a planner computes whole reads rows beside the one a key test asks for, so the
    test cannot narrow it: a slice, a ``DISTINCT ON``, a grouping, a window function. The
    one-row limit Django gives the query an ``Exists`` holds is no such slice. Only in such a
    query can an annotation or an ordering decide which rows it keeps.
    """
    pending: list[tuple[object, bool]] = [(query, False)]
    while pending:
        node, tested = pending.pop()
        if isinstance(node, Query):
            whole = bool(
                (node.is_sliced and not tested)
                or node.distinct_fields
                or node.group_by is not None
                or node.where.contains_over_clause,
            )
            yield node, whole
            held = [node.where, *node.combined_queries]
            if whole:
                held += [*node.annotations.values(), *node.order_by]
            pending.extend((part, False) for part in held)
            continue
        yield node, False
        if isinstance(node, BaseExpression | WhereNode):
            tested = isinstance(node, Exists)
            pending.extend((part, tested) for part in list_of(node.get_source_expressions()))


def _stands_apart(rows: QuerySet[models.Model, object]) -> bool:
    """Whether ``rows`` is tested by a ``pk__in`` of its own, never inside a union.

    Raw SQL (``extra()``, ``RawSQL``) may name the model's table, which in a subquery is the
    outer row, so a union holding it is computed again for every outer row; SQL inside a ``Func``
    template, a ``FilteredRelation`` condition or a ``Meta.ordering`` is not seen. A composite key's
    ``IN`` Django 5.2 rewrites, where the database compares no tuples (SQLite), as a test
    added to the subquery, which a union does not read.
    """
    return rows.model._meta.is_composite_pk or any(
        isinstance(node, ExtraWhere | RawSQL)
        or (whole and isinstance(node, Query) and bool(node.extra or node.extra_order_by))
        for node, whole in _held_nodes(rows.query)
    )


def _pinned_elsewhere(rows: QuerySet[models.Model, object], using: str | None) -> bool:
    """Whether ``rows`` is pinned to an alias other than the outer statement's ``using``.

    Django refuses another database's rows inside the statement, so each caller falls
    back to its ``pk__in`` form. Unpinned rows (``None``) follow the outer statement
    wherever it runs. Pure; reads no state beyond the pin.
    """
    return queryset_db(rows) not in (None, using)


def row_among(rows: QuerySet[models.Model, object], *, using: str | None) -> Q:
    """Return "the outer row is one of ``rows``", rows of its own model, for a test that is negated.

    ``using`` is the alias the outer queryset is pinned to, ``None`` when the router picks it.
    ``EXISTS`` over ``rows`` by the outer row's key, whose ``NOT`` PostgreSQL plans as an
    anti-join, where it reruns a ``NOT IN`` subquery too large to hash in ``work_mem`` once per
    outer row. Rows a key test would change or recompute for every outer row (a set operation, a
    query computed whole, ``_held_nodes``) stay Django's ``pk__in``, as do rows pinned to
    another alias, which Django refuses there when they are another database's. Unpinned rows
    are read wherever the outer statement runs.
    """
    if (
        _pinned_elsewhere(rows, using)
        or rows.query.combinator
        or any(whole for _node, whole in _held_nodes(rows.query))
    ):
        return Q(pk__in=rows.values("pk"))
    return Q(Exists(rows.filter(pk=OuterRef("pk"))))


def link_among(link: ForeignKeyField, rows: QuerySet[models.Model, object]) -> Q:
    """Return "``link`` names one of ``rows``", for a test that stands under ``OR``.

    ``rows`` are of the link's target model and select its target column, already reading on
    the outer statement's alias: the sole consumer seals routing before asking
    (``permissions.py::_walk``), so no alias fallback is spelled here. ``EXISTS`` over them by
    that column, where PostgreSQL scans an ``IN`` too large to hash in ``work_mem`` once per outer
    row. Rows holding a query of their own (a hook that cascades), which PostgreSQL would price or
    run once per outer row, and ``FOR UPDATE`` rows, of which it would lock only the named ones,
    stay Django's ``__in``. So does every edge of a nested cascade, which never asks: the ``IN``
    around it computes its rows whole. The key test is Django's own ``filter``, since the rows'
    class's could narrow them again.
    """
    held = (node for node, _whole in _held_nodes(rows.query) if node is not rows.query)
    if rows.query.select_for_update or any(isinstance(node, Query) for node in held):
        return Q(**{f"{link.name}__in": rows})
    keyed: QuerySet[models.Model] = QuerySet(model=rows.model, query=rows.query)
    return Q(Exists(keyed.filter(**{link.target_field.attname: OuterRef(link.name)})))


#: Arms one ``UNION ALL`` takes: SQLite's ``SQLITE_MAX_COMPOUND_SELECT``.
_MAX_UNION_ARMS = 500


def row_among_any(
    row_sets: Sequence[QuerySet[models.Model, object]],
    *,
    outer: QuerySet[models.Model, object],
) -> Q:
    """Return "the row of ``outer`` is one any of ``row_sets`` holds", at least one set.

    One ``pk__in`` over the model's rows in the sets' ``UNION ALL``, which PostgreSQL plans as a
    semi-join: it plans none for an ``IN`` under ``OR``, and reruns a subquery there too large to
    hash in ``work_mem`` once per outer row. A set a compound statement does not take as it is (a
    slice, a ``DISTINCT ON``, a ``FOR UPDATE``) is read one subquery down, and so are rows pinned
    to another alias than ``outer``, which Django refuses there when they are another database's.
    A set that stands apart (``_stands_apart``) and a set alone are each a ``pk__in`` of their own.
    """
    using = queryset_db(outer)
    # The model of ``outer``, since a set may hold a child model's rows, and Django's own class,
    # since a project queryset's ``filter`` may drop rows.
    model_rows: QuerySet[models.Model] = QuerySet(model=outer.model, using=using)
    condition = Q()
    arms: list[QuerySet[models.Model, object]] = []
    for rows in row_sets:
        query, keys = rows.query, rows.values("pk")
        if len(row_sets) == 1 or _stands_apart(rows):
            condition |= Q(pk__in=keys)
            continue
        if (
            _pinned_elsewhere(rows, using)
            or query.is_sliced
            or query.distinct_fields
            or query.select_for_update
        ):
            keys = model_rows.filter(pk__in=keys).values("pk")
        # Before Django 6.1 a compound statement keeps its arms' orderings, which SQLite refuses.
        arms.append(keys.order_by())
    for start in range(0, len(arms), _MAX_UNION_ARMS):
        first, *rest = arms[start : start + _MAX_UNION_ARMS]
        # Not read directly: PostgreSQL's check of a row whose lock it waited for would skip it.
        union = first.union(*rest, all=True)
        condition |= Q(pk__in=model_rows.filter(pk__in=union).values("pk"))
    return condition


def resolving_filtered_relations(
    rows: QuerySet[_M],
    source: QuerySet[models.Model, object],
) -> QuerySet[_M]:
    """Clone ``rows`` with the source's filtered relations and additional annotations.

    Source filtered relations replace same-named aliases and carry their join
    conditions. The clone keeps the annotations and selected annotation names
    from ``rows``. Additional source annotations can resolve an ``F()``
    expression and stay unselected.

    Both queries share each condition, and Django resolves a subquery's lookups in place
    unless it first renames a table alias of that subquery. A condition subquery that joined
    no table is therefore given its own table's alias, as Django's compiler gives it, so
    resolving the condition for one query leaves its outer references to the other.
    """
    # Adapted from django/db/models/sql/query.py::Query.split_exclude (BSD; LICENSE.django):
    # Django's own subquery for an exclude across a relation resolves the outer query's
    # aliases by handing it the outer ``_filtered_relations``. Beyond it, the outer
    # annotations are handed over too, so a condition reading one resolves, where
    # ``split_exclude`` raises ``FieldError``: the copy is correlated to the outer row's
    # pk, so a per-row annotation reads that row's value.
    rows = rows.all()
    query = rows.query
    state = instance_state(query)
    state["_filtered_relations"] = {
        **require(state.get("_filtered_relations"), is_dict),
        **require(read_attr(source.query, "_filtered_relations", None), is_dict),
    }
    own = require(state.get("annotations"), is_dict)
    selected = list(query.annotation_select)
    outer = require(source.query.annotations, is_dict)
    state["annotations"] = {**outer, **own}
    _ = query.set_annotation_mask(selected)
    for relation in state["_filtered_relations"].values():
        for node in _condition_nodes(require_instance(relation, FilteredRelation).condition):
            if isinstance(node, Query) and not node.alias_map:
                _ = node.get_initial_alias()
    return rows


def refuse_rebound_annotations(
    rows: QuerySet[_M, _RowT],
    source: QuerySet[models.Model, object],
) -> QuerySet[_M, _RowT]:
    """Return ``rows`` (a ``resolving_filtered_relations`` copy, filtered), refusing a rebound annotation.

    A handed-over annotation reads the outer query's table aliases, and Django renames the
    copy's own joins, the annotations it holds included, when it nests the copy: an
    annotation an alias's condition reads that names a table alias the copy's filter
    joined itself (``Query.alias_map``) would read the copy's row there, not the outer
    row's, so the alias is refused with ``ConfigurationError``, unless that join is the
    outer's own row there (``_same_forward_chain``). A subquery's references to the query it
    is nested in count as reads of the condition or annotation holding it. Each base table
    is its query's own row: the outer row itself, correlated by its pk, and, over rows no
    pk correlates (``_LeafChain.terminal_value``'s build, never executed), rows nothing
    reads.
    """
    filtered = require(read_attr(source.query, "_filtered_relations", None), is_dict)
    annotations = require(source.query.annotations, is_dict)
    # The base table's alias is its table's name; never ``Query.base_table``, a cached
    # property whose read before the query joins anything caches ``None``.
    base = source.model._meta.db_table
    joined = {str(name) for name in rows.query.alias_map} - {base, rows.model._meta.db_table}
    for alias, relation in filtered.items():
        filtered_relation = require_instance(relation, FilteredRelation)
        for name in sorted(_condition_names(filtered_relation.condition, source.query)):
            annotation = annotations.get(name)
            if annotation is None:
                continue
            for table in sorted(_read_tables(annotation) & joined):
                if _same_forward_chain(source.query.alias_map, rows.query.alias_map, table, base):
                    continue
                raise ConfigurationError(
                    f"FilteredRelation alias {alias!r} reads annotation {name!r}, which reads "
                    f"{table!r}; a filter over the alias joins {table!r} again to reach "
                    f"{filtered_relation.relation_name!r}, which would rebind the annotation "
                    "to that join, so no filter can scope the alias.",
                )
    return rows


def _same_forward_chain(
    outer: Mapping[str, object],
    inner: Mapping[str, object],
    alias: str,
    base: str,
) -> bool:
    """Whether table alias ``alias`` joins the same row in both queries, the outer's own row.

    Walked up each join's ``parent_alias`` to the base: every step is the same ``Join``
    (Django's own equality, its ``identity``: table, parent alias, join field and
    ``FilteredRelation``, whatever its join type) over a forward many-to-one or
    one-to-one key, so from the pk-correlated base row each step reaches one row, the one
    the outer reached.
    """
    while alias != base:
        join = outer.get(alias)
        if not isinstance(join, Join) or join != inner.get(alias):
            return False
        field = read_attr(join, "join_field")
        if isinstance(field, ForeignObjectRel) or not (
            read_attr(field, "many_to_one", None) is True
            or read_attr(field, "one_to_one", None) is True
        ):
            return False
        alias = require(read_attr(join, "parent_alias"), is_str)
    return True


def _condition_nodes(condition: Q) -> Iterator[object]:
    """Yield each node ``Q.flatten`` reaches in ``condition``, a list operand's members included."""
    pending = list_of(call_method(condition, "flatten"))
    while pending:
        node = pending.pop()
        if is_list_or_tuple(node):
            # Query.resolve_lookup_value resolves these members separately, but Q.flatten
            # yields the container whole. Ask each member for its own expression walk.
            for member in node:
                if callable(flatten := read_attr(member, "flatten", None)):
                    pending.extend(list_of(object_result(flatten)))
                else:
                    pending.append(member)
        else:
            yield node


def _condition_names(condition: Q, query: Query) -> set[str]:
    """Read annotation names with Django's distinct lookup-key and ``F()`` precedence."""
    names: set[str] = set()
    pending = list(_condition_nodes(condition))
    while pending:
        node = pending.pop()
        if isinstance(node, F):
            # Adapted from django/db/models/sql/query.py::Query.resolve_ref (BSD; LICENSE.django):
            # first read the exact name, then a leading annotation followed by transforms.
            # Lookup keys instead use refs_expression's prefixes.
            name = require(read_attr(node, "name"), is_str)
            names.add(name if name in query.annotations else name.split(LOOKUP_SEP)[0])
        elif isinstance(node, Query):
            # Q.flatten stops at a ``Subquery``'s ``Query`` (Django refuses a queryset
            # value here); its outer references read this condition's query. One an earlier
            # use of the alias resolved in place is the annotation ``Query.resolve_ref`` returned.
            for read in _subquery_nodes(node):
                if isinstance(read, ResolvedOuterRef):
                    pending.append(read)
                names.update(name for name, held in query.annotations.items() if held is read)
        elif isinstance(node, Q):
            # Q.flatten visits nested Q nodes and expressions but drops tuple keys.
            for child in list_of(read_attr(node, "children")):
                if is_tuple(child):
                    lookup = require(child[0], is_str)
                    claimed, _rest = refs_expression(lookup.split(LOOKUP_SEP), query.annotations)
                    if claimed:
                        names.add(require(claimed, is_str))
    return names


def _subquery_nodes(query: Query) -> Iterator[object]:
    """Yield each node ``query`` holds, those of queries nested in it included.

    Read from the roots Django's ``Query.get_external_cols`` reads (annotations and
    ``where``) through ``get_source_expressions``, and in a union's arms. Django resolves an
    ``OuterRef`` one nesting level at a time, so each ``ResolvedOuterRef`` left reads the
    query ``query`` is nested in.
    """
    pending: list[object] = [query]
    while pending:
        node = pending.pop()
        yield node
        if isinstance(node, Query):
            pending.extend(require(node.annotations, is_dict).values())
            pending.extend(list_of(read_attr(node.where, "children")))
            pending.extend(node.combined_queries)
        elif callable(sources := read_attr(node, "get_source_expressions", None)):
            pending.extend(list_of(object_result(sources)))


def _read_tables(expression: object) -> set[str]:
    """Return the table alias of each column ``expression`` reads, a subquery's outer columns included.

    ``flatten`` stops at a subquery; Django's own ``get_external_cols`` names the columns
    of the enclosing query a subquery reads.
    """
    nodes = list_of(call_method(expression, "flatten"))
    columns: list[object] = [node for node in nodes if isinstance(node, Col)]
    for node in nodes:
        if callable(external := read_attr(node, "get_external_cols", None)):
            columns.extend(list_of(object_result(external)))
    return {require_instance(read_attr(column, "alias"), str) for column in columns}


@dataclass(frozen=True)
class _CorrelationStep:
    """One link of a relation path: rows of ``model`` whose ``pairs`` columns equal the outer row's.

    ``pairs`` are ``(inner column, outer column's lookup name)`` pairs, index for index;
    ``restriction`` is the constant filter the link carries on the inner rows
    (a ``GenericRelation``'s content type), empty for every other link.
    ``outer_restriction`` is the content-type test the reverse ``GenericRel`` of
    a ``GenericRelation`` puts on the OUTER row, whose own content-type column
    must name the relation's declaring model: ``(content-type model, the outer
    column's attname, app_label, model name)``; ``None`` for every other link.
    ``segment`` is the index of the path segment whose target rows the link
    reads, ``None`` for a many-to-many's join-table link. ``referenced`` marks a
    link whose outer columns are a foreign key the database enforces onto the
    inner ones (a forward single relation, a many-to-many's target link;
    ``_enforces_reference``), so a set outer link names an existing inner row;
    never a reverse ``GenericRel``, whose ``object_id`` carrier constrains nothing,
    nor a ``db_constraint=False`` key or a bare ``ForeignObject``.
    """

    model: type[models.Model]
    pairs: tuple[tuple[ConcreteField, str], ...]
    restriction: tuple[tuple[str, object], ...] = ()
    segment: int | None = None
    referenced: bool = False
    outer_restriction: tuple[type[models.Model], str, str, str] | None = None


def _enforces_reference(field: ModelField | ForeignKeyField | None) -> bool:
    """Whether ``field`` is a foreign key the database enforces, so a set value names a target row.

    A ``db_constraint=False`` key and a ``ForeignObject`` that is no ``ForeignKey`` create
    no constraint: their columns may hold a value no target row carries. A many-to-many's
    join-table key carries the many-to-many's own ``db_constraint`` (an auto-created
    through) or the custom through's.
    """
    return isinstance(field, ForeignKey) and read_attr(field, "db_constraint", None) is True


def _column_ref(field: ConcreteField, model: type[models.Model]) -> str:
    """Name ``field`` for a lookup on ``model``: ``pk`` for its rows' key, the attname otherwise.

    ``pk`` resolves on every model of the key's inheritance chain (a
    multi-table-inheritance child, a proxy) without the join to the parent
    table the parent's own attname would add. The key of a parent the rows do
    not share (a second concrete parent's) is another value than theirs.
    """
    return "pk" if holds_row_primary_key(field, model) else field.attname


def _correlation_steps(
    model: type[models.Model],
    relation_path: str,
    *,
    correlated: bool = False,
) -> tuple[_CorrelationStep, ...]:
    """Read ``relation_path`` from ``model`` as the links an existence test crosses.

    Each segment is read off the link columns of Django's own join plan for it (its
    ``path_infos``), never a reverse query name, so a relation whose reverse side is hidden
    (``related_name="+"``) correlates like any other. A forward single relation
    (and the reverse ``GenericRel`` of a ``GenericRelation``, whose ``object_id``
    carrier is an outer-row column) is one link whose carriers sit on the outer
    row; a reverse relation and a
    ``GenericRelation`` are one link whose carriers sit on the related row (the
    latter also restricted to the declaring model's content type, which the
    reverse ``GenericRel`` instead requires of the outer row's content-type
    column, as Django's own join does); a
    many-to-many in either direction is two links, through its join table.
    A segment that names no such link (a ``GenericForeignKey``) raises
    ``ConfigurationError``: an uncorrelated existence test would match every
    outer row that has any related row at all; so does a many-to-many through key that is
    no ``ForeignKey`` (``utils/relations.py::m2m_through_link_fields``) and, for a
    ``correlated`` caller (``related_rows_exist``), a through model
    ``utils/relations.py::m2m_through_join_path`` refuses.
    """
    steps: list[_CorrelationStep] = []
    current = model
    for index, segment in enumerate(relation_path.split(LOOKUP_SEP)):
        field = current._meta.get_field(segment)
        kind = relation_kind(field)
        infos = [
            require_instance(i, PathInfo) for i in list_of(read_attr(field, "path_infos", ()))
        ]
        if not infos:
            raise ConfigurationError(
                f"{model.__qualname__}.{relation_path}: segment {segment!r} is not a "
                "relation with link columns, so a related row cannot be correlated to "
                "the outer row.",
            )
        if kind == "many":
            _ = m2m_through_link_fields(field, correlated=correlated)
        # Django's join plan for the segment, its own link (a many-to-many's two through
        # keys) read off each join's ``get_joining_fields`` as ``Join`` reads it, ``(outer,
        # inner)``; a parent-link join Django adds between them is no link of its own, the
        # link's rows reading the ancestor's columns as inherited ones.
        hops = (infos[0], infos[-1]) if kind == "many" else (infos[0],)
        for info in hops:
            joins = list_of(call_method(info.join_field, "get_joining_fields"))
            pairs = tuple(
                (
                    require(inner, is_concrete_field),
                    _column_ref(require(outer, is_concrete_field), current),
                )
                for outer, inner in (require(pair, is_tuple) for pair in joins)
            )
            last = info is hops[-1]
            link_model = (infos[-1] if last else info).to_opts.model
            restriction: tuple[tuple[str, object], ...] = ()
            outer_restriction: tuple[type[models.Model], str, str, str] | None = None
            if kind == "generic":
                # ``relation_kind`` reads ``"generic"`` off ``GenericRelation``'s own slots.
                content_type_field = relation_name(field, "content_type_field_name")
                declaring = _generic_declaring_model(field)
                # The content type by natural key, not ``get_extra_restriction``'s pk:
                # pks differ per database and the join resolves on the statement's
                # alias, and this also runs at declaration time, where a lookup is I/O.
                restriction = (
                    (f"{content_type_field}__app_label", declaring._meta.app_label),
                    (f"{content_type_field}__model", declaring._meta.model_name),
                )
            elif kind == "reverse_generic":
                # The ``GenericRel``'s ``field`` is the ``GenericRelation`` it reverses; the
                # content-type column it names sits on ``current``, the outer row.
                generic_relation = read_attr(field, "field")
                declaring = _generic_declaring_model(generic_relation)
                content_type_name = require(
                    relation_name(generic_relation, "content_type_field_name"),
                    is_str,
                )
                content_type_column = require(
                    current._meta.get_field(content_type_name),
                    is_concrete_field,
                )
                outer_restriction = (
                    require(content_type_column.related_model, is_model_class),
                    content_type_column.attname,
                    declaring._meta.app_label,
                    require(declaring._meta.model_name, is_str),
                )
            steps.append(
                _CorrelationStep(
                    link_model,
                    pairs,
                    restriction,
                    index if last else None,
                    # A reverse join's field is a relation object, never a ``ForeignKey``.
                    _enforces_reference(info.join_field),
                    outer_restriction,
                ),
            )
        current = steps[-1].model
    return tuple(steps)


def _generic_declaring_model(generic: object) -> type[models.Model]:
    """Return the model whose content type a ``GenericRelation``'s rows carry.

    Its declaring model, or that model's concrete model under ``for_concrete_model``
    (Django's ``GenericRelation.get_extra_restriction`` reads the same).
    """
    declaring = require(read_attr(generic, "model"), is_model_class)
    if relation_bool(generic, "for_concrete_model"):
        declaring = require(declaring._meta.concrete_model, is_model_class)
    return declaring


def _correlated(rows: QuerySet[models.Model], step: _CorrelationStep) -> QuerySet[models.Model]:
    """Keep the ``rows`` whose ``step`` link columns equal the outer row's.

    A step with an ``outer_restriction`` also requires the outer row's content-type
    column to name the restriction's model, by natural key through a nested
    ``EXISTS`` on the content-type table (``OuterRef(OuterRef(...))`` is the outer row).
    """
    lookups: dict[str, object] = {
        _column_ref(inner, step.model): OuterRef(outer) for inner, outer in step.pairs
    }
    lookups.update(step.restriction)
    if step.outer_restriction is None:
        return rows.filter(**lookups)
    content_type_model, attname, app_label, model_name = step.outer_restriction
    content_type = content_type_model._base_manager.filter(
        pk=OuterRef(OuterRef(attname)),
        app_label=app_label,
        model=model_name,
    )
    return rows.filter(Exists(content_type), **lookups)


def related_rows_exist(
    model: type[models.Model],
    relation_path: str,
    rows: QuerySet[models.Model],
    *,
    using: str,
    via: Sequence[QuerySet[models.Model] | None] = (),
) -> Exists:
    """Return ``EXISTS`` "the outer ``model`` row reaches a row of ``rows`` through ``relation_path``".

    The builder nests ``rows`` (the target side) and correlates each link by
    its own columns (``_correlation_steps``). The incoming outer queryset and
    its existing conditions stay outside the subquery.
    Each link adds a nested ``EXISTS``. A reverse generic link adds a separate
    content-type existence test. ``via`` is empty or holds, index for index,
    the rows each segment before the last may pass through
    (the intermediate rows a visibility hook lets the request see); a segment
    whose entry is ``None``, every segment when ``via`` is empty, and a
    many-to-many's join table are read through ``_base_manager`` on ``using``
    (a join applies no manager either).
    Any ``DISTINCT`` on ``rows`` stays inside its subquery. Matching outer rows
    keep their existing multiplicity. Negated (``~``), the test is the relation's
    ``NOT EXISTS``, which a ``NULL`` link column cannot empty the way it empties a
    ``NOT IN``.
    """
    *outer_steps, last = _correlation_steps(model, relation_path, correlated=True)
    query = _correlated(rows, last)
    for step in reversed(outer_steps):
        through = via[step.segment] if via and step.segment is not None else None
        if through is None:
            through = step.model._base_manager.using(using)
        query = _correlated(through, step).filter(Exists(query))
    return Exists(query)


def correlates_related_rows(
    model: type[models.Model],
    relation_path: str,
    rows_model: type[models.Model],
) -> bool:
    """Check whether ``rows_model`` can supply target rows for the path's final link.

    The compatibility check uses model ancestry and stored field metadata.
    Each column pair in the final link connects a target column to one on the
    preceding row in the path. The builder names each column by ``pk`` or its
    attname (``_column_ref``). The model qualifies when both conditions hold:

    - each row is one of the link's target rows: ``rows_model`` is the target,
      a proxy on its table, or a multi-table-inheritance descendant of it. An
      ancestor's rows include rows no target row extends, so it qualifies only
      when the preceding row references the target by a key the database enforces
      (``_CorrelationStep.referenced``: a forward link, or a many-to-many's join
      row), which proves the target row exists; on a reverse link its own row
      would match itself, and an unconstrained key may name a missing target row.
    - each column name means the same stored column on ``rows_model``: ``pk``
      the column the target's key is stored in (``root_key_column``, following
      parent links, so a descendant keyed on a column of its own fails), any
      other name the very field the target carries (an ancestor lacks one the
      target declares below it).
    """
    last = _correlation_steps(model, relation_path)[-1]
    rows = require(rows_model._meta.concrete_model, is_model_class)
    target = require(last.model._meta.concrete_model, is_model_class)
    if not issubclass(rows, target) and not (last.referenced and issubclass(target, rows)):
        return False
    return all(
        root_key_column(rows_model._meta.pk) is root_key_column(inner)
        if inner.primary_key
        else carries_field(rows_model, inner)
        for inner, _outer in last.pairs
    )


def carries_field(rows_model: type[models.Model], field: ModelField) -> bool:
    """Return whether ``rows_model`` resolves ``field``'s name to ``field`` itself (own or inherited)."""
    try:
        return rows_model._meta.get_field(field.name) is field
    except FieldDoesNotExist:
        return False


def visible_row_exists(
    rows: QuerySet[models.Model],
    joined_path: str,
    relation: ModelField,
) -> VisibleRowExists:
    """Return ``EXISTS`` "the row the outer query reaches through ``joined_path`` is one of ``rows``".

    Correlated by primary key to the row the outer query's own join over
    ``joined_path`` reaches, so an ordering whose value is read through that join
    adds no join of its own: a to-one value reuses its join, and inside a to-many
    aggregate the test reads the same joined row the aggregate does. ``rows``
    keep any ``DISTINCT`` inside the subquery, where it changes no answer.

    ``relation`` is the relation ``joined_path`` ends on. When it is keyed by
    columns other than the related pk (``utils/relations.py::non_pk_forward_link``)
    the test correlates each target column to its carrier on the row before the
    relation instead, whatever the value reads past it: ``<relation>__pk`` names a
    column only a join reaches, and Django cannot trim it the way it trims a value
    read from a target column (``shelf__code``, or two joins at once when the
    target column is itself a key), so the test would add an inner join that drops
    a row whose carriers match no related row, where the plain value keeps it.
    Such a row fails the test, so its value reads as a missing related row's; a
    value read from the related row's other columns takes the join from the value
    itself, exactly where the plain term takes it. Rows of a model that does not
    carry every target column, or of a proper multi-table-inheritance ancestor of
    the related model, cannot be correlated to the carriers directly: even when
    an ancestor carries the target columns, its matching row need not have a
    related child. Their test keeps the rows whose key is the key of the
    related row the carriers name, read from the related model's base manager
    inside the subquery, so it adds no join either. The related model, not the
    model declaring a target column: a ``ForeignObject`` whose ``to_fields`` name
    a column an intermediate parent declares reaches only the child's rows, and
    a code only an intermediate row holds names no related row.
    """
    link = non_pk_forward_link(relation)
    if link is None:
        return VisibleRowExists(rows.filter(pk=OuterRef(f"{joined_path}{LOOKUP_SEP}pk")))
    head, _sep, _tail = joined_path.rpartition(LOOKUP_SEP)
    prefix = f"{head}{LOOKUP_SEP}" if head else ""
    pairs = list(zip(link.carriers, link.targets, strict=True))
    related = require(read_attr(relation, "related_model", None), is_model_class)
    related_concrete = require(related._meta.concrete_model, is_model_class)
    rows_concrete = require(rows.model._meta.concrete_model, is_model_class)
    if related_concrete._meta.get_ancestor_link(rows_concrete) is None and all(
        carries_field(rows.model, target) for _carrier, target in pairs
    ):
        return VisibleRowExists(
            rows.filter(
                **{target.name: OuterRef(f"{prefix}{carrier.name}") for carrier, target in pairs},
            ),
        )
    keys = related._base_manager.filter(
        **{
            target.name: OuterRef(OuterRef(f"{prefix}{carrier.name}")) for carrier, target in pairs
        },
    ).values("pk")
    return VisibleRowExists(rows.filter(pk__in=keys))


def correlates_joined_rows(
    joined_model: type[models.Model],
    rows_model: type[models.Model],
) -> bool:
    """Return whether ``visible_row_exists`` reads ``rows_model`` rows as joined ``joined_model`` rows.

    The test keeps the given rows whose primary key equals the joined row's
    (``<joined path>__pk``), a row of ``joined_model``'s table the outer query's
    own join reached, whatever direction the relation runs and whether its key is
    constrained. Over a relation keyed by other columns it keeps the rows whose
    link columns equal the carriers instead, which name that same row when one
    exists (the targets are unique) and none when the carriers match nothing.
    Rows of ``rows_model`` answer for it when both hold:

    - ``rows_model`` shares its rows with ``joined_model``: one concrete model, a
      proxy, or a multi-table-inheritance ancestor or descendant. A sibling
      descendant, or an unrelated model, numbers different rows.
    - both keys are stored in one column (``root_key_column``, following parent
      links), so the equality compares one row's key with itself; a descendant
      keyed on a column of its own does not.
    """
    rows = require(rows_model._meta.concrete_model, is_model_class)
    joined = require(joined_model._meta.concrete_model, is_model_class)
    if not (issubclass(rows, joined) or issubclass(joined, rows)):
        return False
    return root_key_column(rows_model._meta.pk) is root_key_column(joined_model._meta.pk)


def visible_value(field_path: str, tests: Sequence[VisibleRowExists]) -> Case:
    """Return ``field_path``'s value where every test holds and ``NULL`` where any fails.

    One ``CASE WHEN`` per test, nested so each condition is a ``VisibleRowExists``
    itself rather than a composed predicate. ``tests`` must be non-empty (an empty
    sequence is the ``ValueError`` of unpacking it).
    """
    *outer, innermost = tests
    value = Case(When(innermost, then=F(field_path)))
    for test in reversed(outer):
        value = Case(When(test, then=value))
    return value


def related_extreme(
    model: type[models.Model],
    value: str | Case,
    aggregate: type[models.Min | models.Max],
) -> Subquery:
    """Return the ``aggregate`` of ``value`` over the related rows of the outer ``model`` row.

    ``value`` is a path of ``model`` that crosses a to-many relation, or a ``visible_value`` over
    one. The subquery reads the parent row again by primary key, through Django's own queryset
    since a project's base manager may drop the row, and makes every join of the path itself. An
    aggregate over the outer query would share its joins: Django reuses one the query has, which
    holds only the related rows it kept, and adds one it lacks, which multiplies the rows another
    aggregate there counts. A parent with no related row reads ``NULL``. The outer query's
    annotations are not handed over, as ``correlated_inner_root`` does: a path names model fields
    alone, and Django adds the outer columns an annotation in a subquery reads to the outer
    ``GROUP BY``, which would split a counting hook's groups.
    """
    rows: QuerySet[models.Model] = QuerySet(model=model)
    parent = rows.filter(pk=OuterRef("pk")).values("pk")
    return Subquery(parent.annotate(_dst_value=aggregate(value)).values("_dst_value"))


def visible_value_path(expression: object) -> str | None:
    """Return the field path a ``visible_value`` inside ``expression`` reads, or ``None``.

    Reads ``expression``'s tree through Django's ``BaseExpression.flatten``,
    which never enters a subquery such as a ``VisibleRowExists`` (its rows are
    the target type's, not part of the value). ``None`` when no such test
    guards a value anywhere in the tree.
    """
    nodes = (
        list_of(call_method(expression, "flatten"))
        if isinstance(expression, BaseExpression)
        else []
    )
    path: str | None = None
    for node in nodes:
        result = read_attr(node, "result") if type(node) is When else None
        if type(result) is F and is_str(name := read_attr(result, "name", None)):
            path = name
    return path if any(type(node) is VisibleRowExists for node in nodes) else None

"""Row-preserving ORM predicate primitives.

A pure ORM utility that compiles to-many relational predicates as a correlated
``EXISTS`` subquery instead of the row-multiplying ``JOIN`` + ``DISTINCT`` idiom.
It knows NOTHING about django-filter or Strawberry selections, builds NO
predicate bodies, does NO ``OR`` grouping, and never calls ``.filter()``,
``.exclude()``, or ``.distinct()`` on the outer queryset - ``.alias()`` is its
only outer mutation. Predicate meaning stays with the caller: the FilterSet
flat-leaf applicator (``filters/sets.py::FilterSet._apply_flat_leaves``) applies
one original filter invocation inside the outer-side correlated root
(``correlated_inner_root``, correlated on the outer pk), and the search-fields
feature (docs/SPECS/spec-062-search_fields-0_1_2.md) builds its own same-value search
disjunctions. Keeping those semantics outside this module also keeps request
values out of the selection optimizer's cross-request ``OptimizationPlan`` cache.

Multiset contract: attaching an existence test does not multiply outer rows, so
a caller composing framework-generated relational predicates preserves the outer
queryset's row multiplicity (no framework fan-out, no injected ``DISTINCT``, and
no framework dedup of consumer duplicates). That is the production row-semantics
contract the applicator and live tiers assert. Generated to-many leaves are
never globally deduplicated.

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

Implementation invariant: the INNER queryset built here is correlated with
``OuterRef`` and compiles inside the outer statement - it must never execute
independently. An evaluated OUTER queryset is still valid input (``.alias()`` /
``.filter()`` clone the query and run a fresh statement; a cached outer result
is never embedded in SQL), so there is no evaluated-outer input guard.

No ``negated`` parameter: negation placement is a boolean-composition decision
that belongs to the caller whose semantics are proven, not to this primitive.

Identity / no-op short-circuits (a filter invocation that returns its
correlated inner root unchanged) live in callers, above this module - there is
no empty or no-op input to ``attach_exists``; calling it always performs an
attachment.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, TypeVar, cast

from django.core.exceptions import FieldDoesNotExist
from django.db.models import (
    Case,
    Exists,
    F,
    FilteredRelation,
    ForeignKey,
    OuterRef,
    Q,
    Subquery,
    When,
)
from django.db.models.constants import LOOKUP_SEP
from django.db.models.expressions import Col
from django.db.models.fields.reverse_related import ForeignObjectRel
from django.db.models.query_utils import refs_expression
from django.db.models.sql.constants import INNER
from django.db.models.sql.datastructures import Join
from django.db.models.sql.query import Query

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
from django_strawberry_framework.utils.querysets import VisibleRowExists
from django_strawberry_framework.utils.relations import (
    is_model_class,
    is_source_carried_relation_kind,
    m2m_through_link_fields,
    non_pk_forward_link,
    relation_bool,
    relation_kind,
    relation_link,
    relation_name,
)
from django_strawberry_framework.utils.typing import object_result

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence

    from django.contrib.contenttypes.fields import GenericRelation
    from django.db import models
    from django.db.models import QuerySet

    from django_strawberry_framework.utils.typing import ConcreteField, ForeignKeyField, ModelField

_M = TypeVar("_M", bound="models.Model")
_RowT = TypeVar("_RowT")

_RESERVED_ALIAS_PREFIX = "_dst_predicate_"


def inner_join_chains(
    query: Query,
    using: str,
    *,
    prepare: bool = True,
) -> tuple[tuple[Join, ...], ...]:
    """Read active INNER joins with their ancestry after native compiler setup on a clone.

    An alias is local to one query: Django can allocate the same string to different
    joins. Tuple comparison asks Django's own ``Join`` equality at every ancestor,
    including an outer ancestor, after native relabeling gives each depth a shared name.
    The prepared clone is inspected only; no execution depends on its join refcounts.
    Keep tuples rather than hashing Join: Django's FilteredRelation is not hashable.
    """
    prepared = query.clone()
    if prepare:
        _ = call_method(call_method(prepared, "get_compiler", using), "pre_sql_setup")
    chains: list[tuple[Join, ...]] = []
    for alias, join in prepared.alias_map.items():
        if not prepared.alias_refcount[alias] or join.join_type != INNER:
            continue
        chain: list[Join] = []
        current = join
        while isinstance(current, Join):
            chain.append(current)
            current = prepared.alias_map[require(read_attr(current, "parent_alias"), is_str)]
        aliases: dict[str | None, str] = {
            require(read_attr(part, "table_alias"), is_str): f"_dst_chain_{depth}"
            for depth, part in enumerate(chain)
        }
        aliases[require(read_attr(current, "table_alias"), is_str)] = "_dst_chain_base"
        chains.append(tuple(part.relabeled_clone(aliases) for part in chain))
    return tuple(chains)


def _compound_compiler_inner_joins(query: Query, using: str) -> bool:
    """Whether any native compound arm gains an INNER chain only during compilation.

    Native compound projection prepares temporary arm queries inside the compiler,
    so the package cannot establish preserved membership through its supported seams.
    Spec-027 refuses this combination instead of adapting that compiler body.
    Already materialized joins and plain compound rows keep their native path.
    """
    existing = inner_join_chains(query, using, prepare=False)
    introduced = any(chain not in existing for chain in inner_join_chains(query, using))
    return introduced or any(
        _compound_compiler_inner_joins(require_instance(arm, Query), using)
        for arm in list_of(read_attr(query, "combined_queries"))
    )


def validate_retained_rowset(
    rows: QuerySet[models.Model, object],
    narrowed: Query | None = None,
    *,
    using: str | None = None,
) -> bool:
    """Refuse unsupported post-result membership only when INNER joins need retaining.

    Correlating ordinary model rows before taking their first row preserves existence.
    Window qualification, DISTINCT ON, explicit grouping/projection, slicing and set
    operations instead select a result before membership, so that correlation is not
    an equivalent replacement for native IN. Spec-027 documents this narrow limit.

    Whether native EXISTS would discard a contributing INNER join is read on independent
    compiler clones, never carried into execution. Django's native membership rewrite owns
    the comparison statement: EXISTS by default, or the IN lookup's prepared right side
    the caller supplies as ``narrowed``.
    """
    alias = rows.db if using is None else using
    query = rows.query
    if query.combinator is not None:
        needed = _compound_compiler_inner_joins(query, alias)
    else:
        original = inner_join_chains(query, alias)
        retained = inner_join_chains(Exists(rows).query if narrowed is None else narrowed, alias)
        needed = any(chain not in retained for chain in original)
    if needed and (
        query.is_sliced
        or query.combinator is not None
        or query.distinct_fields
        or query.has_select_fields
        or isinstance(query.group_by, tuple)
        or query.where.contains_over_clause
    ):
        raise ConfigurationError(
            "Filter membership cannot preserve a compiler-only INNER join together with "
            "a window, DISTINCT ON, explicit grouping or projection, slicing, or a set "
            "operation. Return ordinary unsliced model rows, or express the join constraint "
            "as a queryset filter before selecting the result (spec-027).",
        )
    return needed


class _RetainedRowExists(Exists):
    """Native EXISTS formatting over the original public Subquery input.

    Initialize through Subquery to retain the projection and ordering rather than
    applying Exists' membership rewrite. The public first-row slice preserves truth
    and keeps ordering on backends that otherwise remove it inside a subquery.
    Empty results and Boolean/backend formatting remain Django's own Exists methods.
    """

    def __init__(self, rows: QuerySet[models.Model, object]) -> None:
        Subquery.__init__(self, rows.all()[:1])


def rowset_exists(rows: QuerySet[models.Model, object], *, retain: bool | None = None) -> Exists:
    """Read membership without losing ordinary model rows' compiler-only INNER joins."""
    if retain is None:
        retain = validate_retained_rowset(rows)
    return _RetainedRowExists(rows) if retain else Exists(rows)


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


def resolving_filtered_relations(
    rows: QuerySet[_M],
    source: QuerySet[models.Model, object],
) -> QuerySet[_M]:
    """Return a copy of ``rows`` resolving every ``FilteredRelation`` alias ``source`` holds.

    A filter written against ``source`` may start its path at one of its aliases; over the
    copy it joins the alias as over ``source``, its condition included, an ``F()`` naming
    one of ``source``'s annotations too: the copy holds each annotation ``rows`` lacks,
    unselected.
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
    outer's own row there (``_same_forward_chain``). Each base table is its query's own
    row: the outer row itself, correlated by its pk, and, over rows no pk correlates
    (``_LeafChain.terminal_value``'s build, never executed), rows nothing reads.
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


def _condition_names(condition: Q, query: Query) -> set[str]:
    """Read annotation names with Django's distinct lookup-key and ``F()`` precedence."""
    names: set[str] = set()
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
        elif isinstance(node, F):
            # Adapted from django/db/models/sql/query.py::Query.resolve_ref (BSD; LICENSE.django):
            # first read the exact name, then a leading annotation followed by transforms.
            # Lookup keys instead use refs_expression's prefixes.
            name = require(read_attr(node, "name"), is_str)
            names.add(name if name in query.annotations else name.split(LOOKUP_SEP)[0])
        elif isinstance(node, Q):
            # Q.flatten visits nested Q nodes and expressions but drops tuple keys.
            for child in list_of(read_attr(node, "children")):
                if is_tuple(child):
                    lookup = require(child[0], is_str)
                    claimed, _rest = refs_expression(lookup.split(LOOKUP_SEP), query.annotations)
                    if claimed:
                        names.add(require(claimed, is_str))
    return names


def _read_tables(expression: object) -> set[str]:
    """Return the table alias of each column ``expression`` reads."""
    return {
        require_instance(read_attr(node, "alias"), str)
        for node in list_of(call_method(expression, "flatten"))
        if isinstance(node, Col)
    }


def _effective_alias_names(queryset: QuerySet[models.Model]) -> set[str]:
    """Return the effective alias namespace the reserved alias must avoid.

    Django refuses an alias that clashes with a model field name or attname
    (``QuerySet._annotate``) but is lax in the dangerous direction elsewhere - a
    duplicate ``.alias()`` silently overwrites, and an ``extra(select=)`` name
    collision compiles ambiguous SQL - so this covers the namespaces Django leaves
    open:

    - ``query.annotations`` (covers both ``annotate`` and ``alias``);
    - ``query.extra`` names (``extra(select=...)``);
    - ``query.values_select`` (``values()`` / ``only()`` projected names).
    """
    query = queryset.query
    return {*query.annotations, *query.extra, *query.values_select}


def _next_reserved_alias(queryset: QuerySet[models.Model]) -> str:
    """Advance a deterministic counter past every occupied effective alias name.

    Yields ``_dst_predicate_0``, ``_dst_predicate_1``, ... skipping any name
    already present in ``_effective_alias_names(queryset)``. Recomputed from the
    current queryset on every attachment so repeated invocations and existing
    ``_dst_order_*`` / window aliases safely coexist.
    """
    occupied = _effective_alias_names(queryset)
    index = 0
    while f"{_RESERVED_ALIAS_PREFIX}{index}" in occupied:
        index += 1
    return f"{_RESERVED_ALIAS_PREFIX}{index}"


def attach_exists(
    queryset: QuerySet[_M],
    inner_queryset: QuerySet[models.Model, object],
) -> tuple[QuerySet[_M], Q]:
    """Attach ``Exists(inner_queryset)`` under a reserved alias, row-preservingly.

    Returns ``(new_queryset, Q(<alias>=True))``: the caller owns boolean
    placement and applies the returned positive branch. This function never calls
    ``filter()``, ``exclude()``, ``distinct()``, or builds a predicate body -
    ``.alias()`` is its only outer mutation.

    The caller builds ``inner_queryset`` over ``queryset``'s own model and
    database alias (``correlated_inner_root``). A combined OUTER queryset
    (union / intersection / difference) is refused by Django's own
    ``.alias()`` (``NotSupportedError``).

    An evaluated OUTER queryset is valid input (see module docstring). The INNER
    queryset must never execute independently (module invariant).
    """
    alias = _next_reserved_alias(queryset)
    new_queryset = queryset.alias(**{alias: Exists(inner_queryset)})
    return new_queryset, Q(**{alias: True})


@dataclass(frozen=True)
class _CorrelationStep:
    """One link of a relation path: rows of ``model`` whose ``pairs`` columns equal the outer row's.

    ``pairs`` are ``(inner column, outer column)`` pairs, index for index;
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
    pairs: tuple[tuple[ConcreteField, ConcreteField], ...]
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


def _column_ref(field: ConcreteField) -> str:
    """Name ``field`` for a lookup: ``pk`` for a primary key, its attname otherwise.

    ``pk`` resolves on every model of the key's inheritance chain (a
    multi-table-inheritance child, a proxy) without the join to the parent
    table the parent's own attname would add.
    """
    return "pk" if field.primary_key else field.attname


def _correlation_steps(
    model: type[models.Model],
    relation_path: str,
) -> tuple[_CorrelationStep, ...]:
    """Read ``relation_path`` from ``model`` as the links an existence test crosses.

    Each segment is read off its own link columns (``utils/relations.py::relation_link``),
    never a reverse query name, so a relation whose reverse side is hidden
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
    outer row that has any related row at all.
    """
    steps: list[_CorrelationStep] = []
    current = model
    for index, segment in enumerate(relation_path.split(LOOKUP_SEP)):
        field = current._meta.get_field(segment)
        kind = relation_kind(field)
        if kind == "many":
            source_fk, target_fk = m2m_through_link_fields(field)
            source, target = relation_link(source_fk), relation_link(target_fk)
            links = [
                (
                    getattr(source_fk, "model", None),
                    tuple(zip(source.carriers, source.targets, strict=True)),
                    None,
                    False,
                ),
                (
                    field.related_model,
                    tuple(zip(target.targets, target.carriers, strict=True)),
                    index,
                    _enforces_reference(target_fk),
                ),
            ]
        else:
            link = relation_link(field)
            source_carried = is_source_carried_relation_kind(kind)
            pairs = (
                zip(link.targets, link.carriers, strict=True)
                if source_carried
                else zip(link.carriers, link.targets, strict=True)
            )
            links = [
                (
                    field.related_model,
                    tuple(pairs),
                    index,
                    # A reverse ``GenericRel``'s ``object_id`` is no foreign key, so it
                    # proves no target row exists.
                    kind == "forward_single" and _enforces_reference(field),
                ),
            ]
        for link_model, pairs, link_segment, referenced in links:
            if not pairs or not isinstance(link_model, type):
                raise ConfigurationError(
                    f"{model.__qualname__}.{relation_path}: segment {segment!r} is not a "
                    "relation with link columns, so a related row cannot be correlated to "
                    "the outer row.",
                )
            restriction: tuple[tuple[str, object], ...] = ()
            outer_restriction: tuple[type[models.Model], str, str, str] | None = None
            if kind == "generic":
                # ``relation_kind`` reads ``"generic"`` off ``GenericRelation``'s own slots.
                generic = cast("GenericRelation", field)
                content_type_field = generic.content_type_field_name
                declaring = _generic_declaring_model(generic)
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
                    link_segment,
                    referenced,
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
        _column_ref(inner): OuterRef(_column_ref(outer)) for inner, outer in step.pairs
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
    preserve_rows: bool = False,
) -> Exists:
    """Return ``EXISTS`` "the outer ``model`` row reaches a row of ``rows`` through ``relation_path``".

    Built from ``rows`` (the target side) and correlated to the outer row by
    each link's own columns (``_correlation_steps``): the outer table is never
    re-scanned and nothing the outer queryset already applied is embedded, so
    every restriction an outer queryset carries costs one semi-join on its own.
    A multi-link path nests one ``EXISTS`` per link. ``via`` is empty or holds,
    index for index, the rows each segment before the last may pass through
    (the intermediate rows a visibility hook lets the request see); a segment
    whose entry is ``None``, every segment when ``via`` is empty, and a
    many-to-many's join table are read through ``_base_manager`` on ``using``
    (a join applies no manager either).
    The test is row-preserving and keeps any ``DISTINCT`` ``rows`` carry inside
    the subquery, where it changes no answer. Negated (``~``), it is the
    relation's ``NOT EXISTS``, which a ``NULL`` link column cannot empty the way
    it empties a ``NOT IN``.
    """
    *outer_steps, last = _correlation_steps(model, relation_path)
    retain = preserve_rows and validate_retained_rowset(rows)
    query = _correlated(rows, last)
    for step in reversed(outer_steps):
        through = via[step.segment] if via and step.segment is not None else None
        if through is None:
            through = step.model._base_manager.using(using)
        condition = _RetainedRowExists(query) if retain else Exists(query)
        retain = preserve_rows and validate_retained_rowset(through)
        query = _correlated(through, step).filter(condition)
    return _RetainedRowExists(query) if retain else Exists(query)


def correlates_related_rows(
    model: type[models.Model],
    relation_path: str,
    rows_model: type[models.Model],
) -> bool:
    """Return whether ``related_rows_exist`` reads rows of ``rows_model`` as rows ``relation_path`` reaches.

    The test keeps the given rows whose target-side columns of the path's last
    link equal the outer row's, each named ``pk`` or by its attname
    (``_column_ref``). Rows of ``rows_model`` answer for the rows the link
    reaches when both hold:

    - each row is one of the link's target rows: ``rows_model`` is the target,
      a proxy on its table, or a multi-table-inheritance descendant of it. An
      ancestor's rows include rows no target row extends, so it qualifies only
      when the outer row references the target by a key the database enforces
      (``_CorrelationStep.referenced``: a forward link, or a many-to-many's join
      row), which proves the target row exists; on a reverse link its own row
      would match itself, and an unconstrained key may name a missing target row.
    - each column name means the same stored column on ``rows_model``: ``pk``
      the column the target's key is stored in (``_stored_column``, following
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
        _stored_column(rows_model._meta.pk) is _stored_column(inner)
        if inner.primary_key
        else _carries(rows_model, inner)
        for inner, _outer in last.pairs
    )


def _stored_column(field: ConcreteField | None) -> ConcreteField | None:
    """Return the field whose column stores ``field``'s value, following parent links upward."""
    while (
        field is not None
        and isinstance(field, ForeignKey)
        and relation_bool(field.remote_field, "parent_link")
    ):
        field = field.target_field
    return field


def _carries(rows_model: type[models.Model], field: ModelField) -> bool:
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
        _carries(rows.model, target) for _carrier, target in pairs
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
    - both keys are stored in one column (``_stored_column``, following parent
      links), so the equality compares one row's key with itself; a descendant
      keyed on a column of its own does not.
    """
    rows = require(rows_model._meta.concrete_model, is_model_class)
    joined = require(joined_model._meta.concrete_model, is_model_class)
    if not (issubclass(rows, joined) or issubclass(joined, rows)):
        return False
    return _stored_column(rows_model._meta.pk) is _stored_column(joined_model._meta.pk)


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


def visible_value_path(expression: object) -> str | None:
    """Return the field path a ``visible_value`` inside ``expression`` reads, or ``None``.

    Walks ``expression``'s source tree without entering a ``VisibleRowExists``
    (its subquery is the target type's rows, not part of the value). ``None``
    when no such test guards a value anywhere in the tree.
    """
    stack: list[object] = [expression]
    guarded = False
    path: str | None = None
    while stack:
        node = stack.pop()
        if type(node) is VisibleRowExists:
            guarded = True
            continue
        if type(node) is When:
            result = read_attr(node, "result")
            name = read_attr(result, "name", None)
            if type(result) is F and type(name) is str:
                path = name
        sources = getattr(node, "get_source_expressions", None)
        if callable(sources):
            children = list_of(call_method(node, "get_source_expressions"))
            stack.extend(source for source in children if source is not None)
    return path if guarded else None

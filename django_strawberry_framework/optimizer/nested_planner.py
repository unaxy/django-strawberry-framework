"""Transactional planner for nested Relay connection selections.

The general walker normalizes selections and resolves model/type metadata, then
delegates one recognized nested connection here. This component owns pagination
normalization, fallback classification, child-queryset construction, fetch
strategy dispatch, and acceptance bookkeeping. It builds a private result plan
and returns it only after orchestration completes, so refusal or an exception
cannot leak partial directives into the walker's parent plan.
"""

from __future__ import annotations

from dataclasses import replace
from functools import lru_cache, partial
from types import SimpleNamespace
from typing import TYPE_CHECKING, TypeVar, cast

from django.contrib.postgres.indexes import BTreeIndex
from django.core.exceptions import FieldDoesNotExist, FieldError
from django.db import connections, models
from django.db.models.expressions import Col
from django.db.models.sql.query import Query
from graphql import GraphQLError
from strawberry import relay

from django_strawberry_framework.conf import django_setting
from django_strawberry_framework.exceptions import ConfigurationError
from django_strawberry_framework.keyset import (
    CursorState,
    KeysetSeek,
    declared_cursor_state_for_definition,
    decode_keyset_cursor,
)
from django_strawberry_framework.registry import registry
from django_strawberry_framework.utils import introspection
from django_strawberry_framework.utils._narrowing import (
    is_concrete_field,
    is_str,
    list_of,
    require,
)
from django_strawberry_framework.utils.connections import (
    ConnectionWindowBounds,
    FetchMode,
    PaginationArgumentError,
    UnwindowableConnection,
    derive_connection_window_bounds,
    derive_keyset_window_bounds,
    has_connection_sidecar_kwargs,
    relation_connection_to_attr,
    window_range_plan,
)
from django_strawberry_framework.utils.querysets import (
    expand_relation_order,
    manager_overrides_get_queryset,
)
from django_strawberry_framework.utils.relations import instance_accessor, is_model_class

from . import logger
from .hints import hint_is_skip
from .join_taxonomy import RelationJoinDescriptor, classify_relation_join
from .nested_fetch import (
    NestedConnectionRequest,
    active_strategy,
    resolve_strategy,
    unwindowable_child_queryset_reason,
)
from .plans import (
    JoinPrefix,
    OptimizationPlan,
    PlannedWindow,
    WindowFetch,
    append_unique,
    append_unique_many,
    apply_projection,
    effective_connection_order,
    effective_cursor_state,
    has_random_term,
    local_cursor_attnames,
    normalize_order_direction,
    order_entry_has_explicit_nulls,
    order_entry_name_and_direction,
    resolver_key,
    row_loads,
)
from .selections import (
    RESPONSE_KEY_ARGUMENT_CONFLICT_ATTR,
    RESPONSE_KEY_ARGUMENTS_ATTR,
    RESPONSE_KEY_COMPARES_VARIABLES_ATTR,
    RUNTIME_PREFIXES_ATTR,
    connection_has_next_page_selected,
    connection_node_children,
    connection_total_count_selected,
    python_arguments,
    response_keys,
)

if TYPE_CHECKING:
    from collections.abc import Callable, Iterable, Mapping, Sequence
    from typing import TypeAlias

    from django.db.models import QuerySet
    from graphql.type.definition import GraphQLResolveInfo

    from django_strawberry_framework.keyset import CursorColumn
    from django_strawberry_framework.types.base import DjangoType
    from django_strawberry_framework.types.definition import DjangoTypeDefinition
    from django_strawberry_framework.utils.typing import ConcreteField, _OptionsAny

    from .field_meta import FieldMeta
    from .plans import OrderEntry
    from .selections import FieldSelection

    #: One planned window: its response key, bounds, and decoded keyset seek.
    _KeyedWindow: TypeAlias = tuple[str | None, ConnectionWindowBounds, KeysetSeek | None]
    #: One ``_divergent_key_windows`` pass: ``(planned, malformed, fallbacks)``.
    _WindowPass: TypeAlias = tuple[
        list[_KeyedWindow],
        list[str | None],
        list[tuple[str | None, str]],
    ]

_M = TypeVar("_M", bound=models.Model)


def _every_backend_supports_index_column_ordering() -> bool:
    """Return whether every configured backend can store index column directions.

    A cached plan may run on any alias selected by the parent queryset or
    router. A declared descending index term is understood only when every
    configured backend supports index-column ordering. Django may otherwise
    create that term in ascending order. An empty configuration or a failure to
    enumerate aliases leaves support unproven.
    """
    try:
        aliases = list(connections)
        return bool(aliases) and all(
            connections[alias].features.supports_index_column_ordering for alias in aliases
        )
    except Exception:  # noqa: BLE001 - consumer code may raise anything
        return False


def _concrete_order_columns(order_by: Sequence[object], model: type[models.Model]) -> list[str]:
    """Return the LOCAL concrete column attnames referenced by ``order_by``.

    Related-span lookups (``author__name``) and unresolvable expressions are
    skipped: the window's ``OVER (ORDER BY ...)`` and the queryset ``ORDER BY``
    reference those columns in SQL regardless of the ``.only()`` projection, so a
    skipped column only forgoes loading an attribute a scalar-only selection
    never reads. The result keeps the scalar-only window projection minimal yet
    order-complete (spec-033 Decision 4 scalar-only bullet: the
    "pk/connector/order-only child projection").
    """
    columns: list[str] = []
    for entry in order_by:
        parsed = order_entry_name_and_direction(entry)
        if parsed is None or "__" in parsed[0]:
            continue
        try:
            field = model._meta.get_field(parsed[0])
        except FieldDoesNotExist:
            continue
        if is_concrete_field(field) and field.concrete:
            append_unique(columns, field.attname)
    return columns


def _target_has_custom_get_queryset(target_definition: DjangoTypeDefinition | None) -> bool:
    """Report whether a relation target overrides ``get_queryset``.

    Answers from the CAPTURED definition the walk resolved (``None``: no
    registered target), so the verdict that decides ``select_related`` versus
    ``Prefetch`` - and, through ``_build_child_queryset``, whether the child's
    visibility hook runs at all - comes from the same object the relation was
    resolved through, not from a second request-time read of the target class.
    """
    return target_definition is not None and target_definition.has_custom_get_queryset


def _resolve_relation_target(
    definition: DjangoTypeDefinition | None,
    django_name: str,
    django_field: FieldMeta,
) -> DjangoTypeDefinition | None:
    """Return one relation target's ``DjangoTypeDefinition``; ``None`` when none is registered.

    The owner definition's ``published_relation_target`` already resolved the child
    definition (the type the owner publishes the relation as: the registered target,
    or the secondary an annotation override names), and its ``origin`` is the target
    class, so every later decision about the target - the ``get_queryset``
    downgrade, the child visibility model, the child level's field map and hints,
    the declared cursor vocabulary - spends this one resolution instead
    of asking the target class again at request time; a target whose metadata
    changes between two such reads is exactly the threat the one-definition
    rule exists for. The unresolved-relation fallback stays registry-only: the
    registry's definition for the related model's registered type.
    """
    if definition is not None:
        resolved = definition.published_relation_target(django_name)
        if resolved is not None:
            return resolved
    related_model = django_field.related_model
    origin = None if related_model is None else registry.get(related_model)
    return None if origin is None else registry.get_definition(origin)


def _resolver_identities_for(
    sel: FieldSelection,
    field_name: str,
    type_cls: type[DjangoType] | None,
    runtime_prefixes: tuple[tuple[str, ...], ...],
) -> tuple[tuple[tuple[str, ...], ...], tuple[str, ...]]:
    """Return ``(runtime_paths, resolver_identities)`` for one selection.

    The walker and nested planner use the underlying Django field name with
    the actual response paths. The resolver reconstructs the same key from
    its type, field name and runtime path.

    Connection extraction and the walker's selection merge supply any more
    specific prefixes. Pair each carried or inherited prefix with every
    response key of the selection.
    """
    carried_prefixes = _selection_runtime_prefixes(sel)
    selection_runtime_prefixes: tuple[tuple[str, ...], ...] = (
        tuple(carried_prefixes) if carried_prefixes is not None else runtime_prefixes
    )
    runtime_paths = tuple(
        (*runtime_prefix, response_key)
        for runtime_prefix in selection_runtime_prefixes
        for response_key in response_keys(sel)
    )
    resolver_identities = tuple(
        resolver_key(type_cls, field_name, runtime_path) for runtime_path in runtime_paths
    )
    return runtime_paths, resolver_identities


def _aliased_arguments_diverge(selection: FieldSelection) -> bool:
    """Return whether a merged selection's aliases carry divergent arguments.

    ``True`` when two response keys of the same field were selected with
    different argument payloads (e.g. ``a: books(first: 2)`` +
    ``b: books(first: 5)``). The planner evaluates each divergent response key
    separately and gives each accepted window its own ``to_attr``. Agreeing
    aliases use one shared candidate window. Payloads are graphql-core-coerced,
    so the literal ``first: 2`` and a variable resolving to ``2`` agree. Selections
    built outside ``_merge_aliased_selections`` (direct test/helper callers) carry
    no per-response-key map and never diverge.
    """
    # ``_merge_aliased_selections`` built this map from response keys to payloads.
    per_key: dict[str, Mapping[str, object]] | None = getattr(
        selection,
        RESPONSE_KEY_ARGUMENTS_ATTR,
        None,
    )
    if not per_key:
        return False
    payloads = list(per_key.values())
    first = payloads[0]
    return any(payload != first for payload in payloads[1:])


def _selection_runtime_prefixes(selection: FieldSelection) -> list[tuple[str, ...]] | None:
    """Return selection-specific runtime prefixes carried by connection extraction."""
    # Every writer (``with_runtime_prefix`` and the merge below) stores a list of
    # runtime-path tuples.
    prefixes: Iterable[tuple[str, ...]] | None = getattr(selection, RUNTIME_PREFIXES_ATTR, None)
    if prefixes is None:
        return None
    return list(prefixes)


def _concrete_order_terms(
    order_by: Sequence[object],
    model: type[models.Model],
) -> list[tuple[str, bool]] | None:
    """Return the child-table ``(attname, descending)`` order terms, or ``None`` if any is not.

    The direction-carrying counterpart of ``_concrete_order_columns``: a B-tree
    can serve a requested ordering (or its full reverse) only when the index
    terms match the requested ``(column, direction)`` sequence, so the
    composite-index advisory must compare directions, not bare attnames (a mixed
    ``title ASC, id DESC`` is NOT served by ``(title, id)`` ascending). Each
    term's column is the one the window's ``ORDER BY`` names
    (``_window_column``): ``"pk"`` is the child's pk column, and on a
    multi-table-inheritance child the inherited pk name ``"id"`` is the child's
    own parent-link column.

    The fail-soft tri-state begins HERE, not only at index parsing: the SQL
    ``ORDER BY`` references EVERY effective ordering term regardless of the
    ``.only()`` projection, so a term that is not a column of the child's own
    table - a related span through a join (``author__name``), a column a
    multi-table-inheritance child inherits from a parent table, an arbitrary
    expression (``Lower("title")``), an alias, an unresolvable name - means the
    order is only PARTIALLY understood by any index the child's table can hold.
    Silently dropping it and coverage-checking the remaining suffix would let
    ``(Lower("title"), "id")`` be declared served by ``(parent_id, id)`` (a false
    positive) or recommend that incomplete index as the serving shape, and
    keeping an inherited column would recommend an index no table can hold.
    Return ``None`` the moment ANY term cannot be represented as a child-table
    ``(attname, direction)`` so the advisory stays SILENT for that plan shape -
    this UNKNOWN dominates the index-parsing tri-state exactly as an
    uninspectable index leaves absence unproven. (The projection helper
    ``_concrete_order_columns`` may still skip or keep such terms: ``.only()``
    accepts an inherited column and forgoing a column a scalar-only selection
    never reads is harmless, whereas a coverage CLAIM from a partial order is
    not.)

    Explicit NULLS placement is likewise UNKNOWN: an ``OrderBy`` carrying
    ``nulls_first`` / ``nulls_last`` executes ``title ASC NULLS FIRST`` (etc.),
    which a plain ``Meta.indexes`` term (whose NULL ordering is the backend
    default) cannot be PROVEN to serve, so any such term returns ``None`` rather
    than collapse to a bare ``(attname, direction)`` that would falsely read as
    covered (``plans.py::order_entry_has_explicit_nulls``).
    """
    terms: dict[str, bool] = {}
    for entry in order_by:
        if order_entry_has_explicit_nulls(entry):
            return None
        parsed = order_entry_name_and_direction(entry)
        if parsed is None:
            return None
        name, descending = parsed
        field = _window_column(model, name)
        if field is None:
            return None
        _ = terms.setdefault(field.attname, descending)
    return list(terms.items())


def _window_column(related_model: type[models.Model], ref: str) -> ConcreteField | None:
    """Return the child-table column a nested window reference resolves to, or ``None``.

    Resolved exactly as the window resolves it:
    ``plans.py::apply_window_pagination`` hands the partition expression to
    ``Window(partition_by=...)`` and the order entries to
    ``Window(order_by=...)``; each string becomes ``F(ref)`` (under an
    ``OrderBy`` for a ``-`` prefix), and ``F.resolve_expression`` is
    ``Query.resolve_ref`` against the child model's query, which trims a join it
    can answer from the child's own row (a forward relation's local column, the
    inherited pk name on a multi-table-inheritance child).

    One index serves the page only when every column the window names sits on
    the child's own table, so the resolved column must belong to the query's
    base table. A column reached through a join carries another alias and
    returns ``None``: an M2M's through-table foreign key, a column a
    multi-table-inheritance child inherits from a parent table (a generic link
    the parent declares, an inherited order column), a related row's column
    (a self-referential relation joins the same table under a second alias).
    ``None`` too when the reference does not resolve (``resolve_ref`` raises
    ``FieldError``) or resolves to something other than one column (a
    transform, a composite primary key's column pair).
    """
    query = Query(related_model)
    try:
        resolved = query.resolve_ref(ref)
    except FieldError:
        return None
    if not isinstance(resolved, Col) or resolved.alias != query.get_initial_alias():
        return None
    return resolved.target


def _index_leading_terms(meta: _OptionsAny, index: object) -> list[tuple[str, bool]] | None:
    """Return an index's leading ``(attname, descending)`` terms, or ``None`` when uninspectable.

    ``Meta.indexes`` entries carry field NAMES (optionally ``-``-prefixed for a
    descending column), so each is mapped to its concrete attname AND direction
    for comparison with the window's leading terms. Several shapes are
    UNINSPECTABLE and return ``None`` so the caller leaves absence UNPROVEN
    rather than either concluding an index is absent OR trusting it to cover:

    - a NON-B-TREE / CUSTOM access method: ``GinIndex`` / ``GistIndex`` /
      ``HashIndex`` / ``BrinIndex`` / ``SpGistIndex`` (and any custom ``Index``
      subclass) all inherit ``.fields`` yet do not build an ordinary ordered
      B-tree, so only the exact ``models.Index`` / PostgreSQL ``BTreeIndex``
      types may claim to serve a multi-column ``ORDER BY`` (else a false ``covered``);
    - a NON-DEFAULT OPCLASS (``varchar_pattern_ops`` etc.): an explicit opclass
      is chosen for a lookup semantics (prefix search) that need not provide the
      query's ordinary ordering, so the term cannot be PROVEN covering;
    - an EXPRESSION index exposes no ``.fields``;
    - a PARTIAL index carries a ``.condition`` - PostgreSQL uses it only for
      queries whose predicate implies that condition, which the nested window
      does not, so a partial index on the right columns must NOT be read as
      covering the general page;
    - a name that no longer resolves is a migration lag;
    - a DESCENDING index column when any configured backend cannot store
      index-column ordering (Django then silently builds a plain ascending index,
      so the ``("id", True)`` reading would be wrong; the plan is backend-neutral,
      so the direction is trusted only when EVERY alias supports it -
      ``_every_backend_supports_index_column_ordering``).
    """
    if type(index) not in (models.Index, BTreeIndex):
        return None
    if getattr(index, "condition", None) is not None:
        return None
    if getattr(index, "opclasses", None):
        return None
    # The exact-type gate above admits only ``models.Index`` / ``BTreeIndex``, whose
    # ``__init__`` stores ``fields`` as a list of field-name strings.
    field_names: Sequence[str] | None = getattr(index, "fields", None)
    if not field_names:
        return None
    descending = [name.startswith("-") for name in field_names]
    ascending = _plain_field_terms(meta, [name.removeprefix("-") for name in field_names])
    if ascending is None:
        return None
    if any(descending) and not _every_backend_supports_index_column_ordering():
        return None
    return [(attname, flag) for (attname, _), flag in zip(ascending, descending, strict=True)]


# Tri-state result of index inspection: a covering index is present, no index in
# the represented model metadata covers the shape, or the metadata cannot be
# classified (a non-B-tree / expression / partial index, or a shape only a
# DBA-created index outside all Django model metadata could satisfy) so absence
# is UNPROVEN. "Represented model metadata" spans ``Meta.indexes``,
# ``Meta.constraints`` unique constraints, ``unique_together``, and field-level
# pk/unique/db_index - see ``_model_index_shapes``.
_INDEX_COVERED = "covered"
_INDEX_ABSENT = "absent"
_INDEX_UNKNOWN = "unknown"


def _index_serves_window(
    index_terms: Sequence[tuple[str, bool]],
    equality: Sequence[str],
    order_terms: Sequence[tuple[str, bool]],
) -> bool:
    """Return whether an index serves the window's equality prefix and order.

    The window equality-constrains the ``equality`` columns (the partition
    column, and for a ``GenericRelation`` the ``content_type_id`` morph column),
    so any permutation of them at the index head is acceptable; direction on an
    equality column is irrelevant. A B-tree then yields rows in the requested
    order only when its terms AFTER that prefix equal the requested
    ``(attname, direction)`` sequence, or equal it with EVERY direction flipped
    (a backward index scan). A partial flip cannot be served without a sort -
    the false-negative the advisory must still flag.
    """
    prefix_len = len(equality)
    lead = list(index_terms[:prefix_len])
    if len(lead) < prefix_len:
        return False
    if {attname for attname, _ in lead} != set(equality):
        return False
    wanted = list(order_terms)
    head = list(index_terms[prefix_len:][: len(wanted)])
    flipped = [(attname, not descending) for attname, descending in wanted]
    return len(head) == len(wanted) and head in (wanted, flipped)


def _plain_field_terms(meta: _OptionsAny, names: Sequence[str]) -> list[tuple[str, bool]] | None:
    """Map DIRECTIONLESS field names to ascending ``(attname, False)`` terms, or ``None``.

    For ``UniqueConstraint`` / ``unique_together`` entries, which carry no
    per-column direction (and for an ``Index``'s names with their ``-`` prefix
    stripped, ``_index_leading_terms``): the unique btree is ascending, and
    ``_index_serves_window`` still admits a FULL backward scan, so ascending terms
    correctly cover the requested order or its full reverse. ``None`` when any
    name does not resolve to a field (a migration lag), so the caller leaves
    absence unproven rather than trusting a stale shape.
    """
    terms: list[tuple[str, bool]] = []
    for name in names:
        try:
            field = meta.get_field(name)
        except FieldDoesNotExist:
            return None
        # Django's model checks admit only concrete local fields in unique sets and
        # ``Meta.indexes``; a name resolving to a reverse relation cannot be proven a column.
        if not is_concrete_field(field):
            return None
        terms.append((field.attname, False))
    return terms


def _model_index_shapes(meta: _OptionsAny) -> list[list[tuple[str, bool]] | None]:
    """Return the leading-term shape of every index of a table-owning model.

    The coverage inventory built from every PHYSICAL index shape model metadata
    represents inspectably, so the advisory reasons about the indexes PostgreSQL
    can actually use for a nested window - not only ``Meta.indexes``. ``meta`` is
    the options of the model that owns the table (``_meta.concrete_model``): a
    proxy's own ``Meta.indexes`` / ``constraints`` / ``unique_together`` are
    always empty (Django keeps them on the declaring class, and ``models.E016``
    refuses a proxy declaring any), so read through a proxy they would hide every
    index its table holds:

    - unconditional field-based ``Meta.indexes`` entries (direction-carrying);
    - unconditional field-based ``UniqueConstraint`` entries and legacy
      ``unique_together`` (a unique btree is a usable ascending composite);
    - single-field ``primary_key`` / ``unique`` / ``db_index`` columns on the
      model's own table (one shared field-index predicate - this is what makes
      the FK auto-index cover the partition-column-only window). A
      multi-table-inheritance child's ``concrete_fields`` also lists the fields
      it inherits, whose indexes sit on the parent's table; Django never copies a
      concrete parent's ``Meta.indexes`` / ``constraints`` / ``unique_together``
      onto the child, and its model checks (``models.E016``) refuse a child entry
      naming an inherited field, so every shape here is an index on the child's
      own table.

    A conditional or expression index or unique constraint, or a name that
    no longer resolves, produces an unknown entry. A general nested window
    cannot prove its query predicate implies a conditional index's predicate.
    Check constraints and other non-unique constraints do not enter the inventory.
    """
    shapes: list[list[tuple[str, bool]] | None] = [
        _index_leading_terms(meta, index) for index in list_of(meta.indexes)
    ]
    total_unique = meta.total_unique_constraints
    # A conditional or expression ``UniqueConstraint`` is absent from Django's
    # total list; its index still exists, so it leaves absence unprovable.
    # ``CheckConstraint`` / ``ExclusionConstraint`` are not coverage shapes.
    if sum(
        isinstance(constraint, models.UniqueConstraint) for constraint in meta.constraints
    ) > len(total_unique):
        shapes.append(None)
    # A non-default opclass (``varchar_pattern_ops`` etc.) is chosen for a lookup
    # semantics that need not provide the window's ordinary ordering, exactly as
    # ``_index_leading_terms`` rejects an ``Index`` opclass - so route it through
    # the SAME capability gate rather than letting the constraint claim an
    # ordinary ascending B-tree.
    shapes.extend(
        None
        if getattr(constraint, "opclasses", None)
        else _plain_field_terms(meta, constraint.fields)
        for constraint in total_unique
    )
    shapes.extend(_plain_field_terms(meta, names) for names in meta.unique_together or ())
    shapes.extend(
        [(field.attname, False)]
        for field in meta.concrete_fields
        if field.model._meta.db_table == meta.db_table
        and (
            field.primary_key
            or getattr(field, "unique", False)
            or getattr(field, "db_index", False)
        )
    )
    return shapes


def _index_coverage(
    table_model: type[models.Model],
    equality: Sequence[str],
    order_terms: Sequence[tuple[str, bool]],
) -> str:
    """Tri-state classify whether a represented index covers the window's leading shape.

    ``table_model`` is the model that owns the window's table, never a proxy of
    it (``_model_index_shapes``). Returns ``_INDEX_COVERED`` when some
    inspectable physical index shape (``_model_index_shapes``: an
    unconditional field-based ``Index`` / ``UniqueConstraint`` /
    ``unique_together``, or a single equality column's
    field-level ``db_index`` / ``unique`` / FK auto-index) serves the
    ``(equality prefix, order terms)`` shape; ``_INDEX_UNKNOWN`` when a covering
    index is not represented but at least one index could not be classified
    (expression / partial index, migration-lagged field), so absence is
    unproven; ``_INDEX_ABSENT`` only when every represented index is inspectable
    and none covers. Only that last outcome can emit an advisory. Physical
    indexes outside model metadata are invisible to this check.
    """
    shapes = _model_index_shapes(table_model._meta)
    if any(t is not None and _index_serves_window(t, equality, order_terms) for t in shapes):
        return _INDEX_COVERED
    return _INDEX_UNKNOWN if None in shapes else _INDEX_ABSENT


# Deduplicate by table-owning model, equality columns and order terms, even
# when the same shape is rebuilt per request or accepted by a different strategy.
# Eviction allows a later emission. Select the level at each actual emission.
@lru_cache(maxsize=512)
def _emit_index_advisory(
    app_label: str,
    object_name: str,
    equality: tuple[str, ...],
    effective_order: tuple[tuple[str, bool], ...],
) -> None:
    """Log a composite-index recommendation for a shape entering the cache.

    Equality columns carry no direction (an equality predicate is
    direction-agnostic); each order column shows ``DESC`` when the requested
    ordering is descending so the advisory names the exact B-tree shape.
    """
    columns = [
        *equality,
        *(f"{attname} DESC" if descending else attname for attname, descending in effective_order),
    ]
    log = logger.warning if django_setting("DEBUG") else logger.debug
    log(
        "Optimizer: nested connection on %s.%s has no represented index covering the "
        "window's leading columns %s; a composite index on (%s) would let the database "
        "serve each page from the index instead of sorting per partition. Advisory only "
        "(an index absent from Django model metadata is not visible here).",
        app_label,
        object_name,
        columns,
        ", ".join(columns),
    )


def _advise_composite_index(
    related_model: type[models.Model],
    join: RelationJoinDescriptor,
    order_by: Sequence[object],
) -> None:
    """Recommend an index when inspectable model metadata lacks a covering shape.

    A windowed or lateral nested connection equality-constrains its partition
    column (``join.partition_expr``, resolved to its concrete column by
    ``_window_column``) - and, for a ``GenericRelation``, the
    ``content_type_id`` morph column (``join.content_type_column``) ahead of it -
    then orders by the deterministic order terms, so a composite index whose
    leading columns mirror ``(content_type_id?, partition column, order terms...,
    pk)`` lets the database serve each partition's page from the index instead of
    sorting per partition (the keyset composite mirrors
    ``keyset.py::KeysetSeek.q``'s redundant-leading-bound design). Direction is
    load-bearing: a B-tree serves only the requested order or its FULL reverse
    after the equality prefix.

    One index can serve the page only when the morph column, the partition
    column and the order columns all live on the child's table. When any of them
    lives on another table - an M2M's through table, or a
    multi-table-inheritance parent table holding a column the child inherits (a
    generic link the parent declares, an inherited order column such as a
    parent's ``name``) - the window spans two tables, no single B-tree holds every
    column, and the advisory stays silent, as it does when the partition
    expression does not resolve. Every column is resolved as the window resolves
    it (``_window_column``), so the recommendation names the child-table column
    the SQL reads (``"pk"`` and an inherited pk name read as the child's own pk
    column).

    Coverage is inspected against every physical index shape Django model
    metadata REPRESENTS, not only ``Meta.indexes``: unconditional field-based
    ``Meta.indexes``, ``Meta.constraints`` unique constraints, legacy
    ``unique_together``, and field-level primary-key / unique / ``db_index``
    columns (``_model_index_shapes``). A covering ``UniqueConstraint`` therefore
    correctly silences the advisory. That metadata is the table-owning model's
    (``_meta.concrete_model``): a proxy target (or a proxy of a proxy) declares
    none of its own, so its window is inspected, recommended and deduplicated as
    its concrete model's.

    This is advisory ONLY: it never raises, and logs at ``WARNING`` only under
    ``settings.DEBUG`` (``DEBUG`` off -> ``debug``). It stays SILENT unless
    absence is proven from fully-inspectable metadata. That fail-soft tri-state
    spans BOTH ends of the comparison: a non-B-tree / expression / partial index
    (or any shape the represented metadata cannot classify) leaves index
    coverage UNKNOWN, AND an effective ORDER term that is not a child-table
    column (a related span through a join, an inherited column, a
    ``Lower("title")`` expression, an alias, an unresolvable name -
    ``_concrete_order_terms`` returns ``None``) leaves the SQL order only
    partially understood; either UNKNOWN keeps the advisory silent
    so it never claims coverage from - or recommends an index covering only - the
    remaining suffix. A DBA-created index absent from Django model metadata is
    never visible here, so the wording frames the recommendation as advisory
    rather than asserting the index does not exist.

    ``plan_connection_relation`` checks metadata after the first window the
    strategy accepts. The bounded ``_emit_index_advisory`` cache deduplicates
    emissions while a shape is resident, independent of strategy. A shape can
    be logged again after eviction.
    """
    if join.partition_expr is None:
        return
    # A proxy shares its concrete model's table, but Django keeps ``Meta.indexes``,
    # ``Meta.constraints`` and ``unique_together`` only on the declaring class, and
    # ``models.E016`` refuses a proxy declaring any: the table's indexes, the model the
    # recommendation names and the dedup identity are all the concrete model's.
    table_model = require(related_model._meta.concrete_model, is_model_class)
    partition_field = _window_column(table_model, join.partition_expr)
    if partition_field is None:
        return
    equality: list[str] = []
    if join.content_type_column is not None:
        content_type_field = _window_column(table_model, join.content_type_column)
        if content_type_field is None:
            return
        append_unique(equality, content_type_field.attname)
    append_unique(equality, partition_field.attname)
    order_terms = _concrete_order_terms(order_by, table_model)
    if order_terms is None:
        # Order-parsing UNKNOWN dominates: some effective ordering term is not a
        # child-table ``(attname, direction)`` (or carries explicit NULLS
        # placement), so no index on the child's table serves the SQL order - stay
        # silent rather than claim a false coverage or recommend an index that
        # omits or misplaces the unrepresented term.
        return
    # The window equality-constrains every ``equality`` column (the partition
    # column, and for a ``GenericRelation`` the ``content_type_id`` morph
    # column), so each is CONSTANT within a partition and contributes nothing to
    # the within-partition order. Strip them to the EFFECTIVE order before
    # comparison and rendering, or an order like ``parent_id, title, id`` would
    # be checked against - and recommended as - ``(parent_id, parent_id, title,
    # id)``, falsely reporting the real ``(parent_id, title, id)`` index absent
    # and naming a duplicated column.
    equality_columns = set(equality)
    effective_order = [term for term in order_terms if term[0] not in equality_columns]
    if _index_coverage(table_model, equality, effective_order) != _INDEX_ABSENT:
        return
    _emit_index_advisory(
        table_model._meta.app_label,
        table_model._meta.object_name,
        tuple(equality),
        tuple(effective_order),
    )


def _project_scalar_only_window(
    child_queryset: QuerySet[_M],
    django_field: FieldMeta,
    join: RelationJoinDescriptor,
    order_by: Sequence[object],
    *,
    introduce_projection: bool,
) -> QuerySet[_M]:
    """Restrict a scalar-only connection window to pk, attach and order columns.

    A ``pageInfo``-only or ``totalCount``-only selection unwraps to ``[]`` node
    children. The child plan adds no ``.only()``, so the window would fetch full
    rows to serve the target pk for Relay edge identity, the related-row attnames
    in ``join.prefetch_attach_columns``, and the deterministic order's concrete
    columns (spec-033 Decision 4 / Decision 6). Django attaches a generic relation
    by both its object-ID and content-type attnames. The ``_dst_*`` window annotations
    compose with ``.only()`` (annotations, not deferred columns). The projection is written
    through ``apply_projection``, so a JOIN the child type's hook added keeps the connector
    it traverses.

    This direct projection never touches ``OptimizationPlan.only_fields``, so it
    carries the plan's ``introduce_projection`` itself: under a non-``QUERY``
    operation it only widens a projection the child queryset already carries.
    """
    related_model = require(django_field.related_model, is_model_class)
    fields: list[str] = []
    append_unique(fields, related_model._meta.pk.attname)
    for column in join.prefetch_attach_columns:
        append_unique(fields, column)
    for column in _concrete_order_columns(order_by, related_model):
        append_unique(fields, column)
    return apply_projection(child_queryset, fields, introduce=introduce_projection)


def _int_argument(arguments: Mapping[str, object], name: str) -> int | None:
    """Return the Python-named ``Int`` page argument ``name``, ``None`` when it was not given.

    The payload is graphql-core-coerced (``selections.py::python_arguments``), so a
    given ``Int`` argument is already an ``int``.
    """
    value = arguments.get(name)
    return value if isinstance(value, int) else None


def _cursor_argument(arguments: Mapping[str, object], name: str) -> str | None:
    """Return the Python-named ``String`` cursor argument ``name``, ``None`` when it was not given.

    The payload is graphql-core-coerced, so a given ``String`` argument is a ``str``.
    """
    value = arguments.get(name)
    return value if is_str(value) else None


def _connection_window_slice_from_arguments(
    arguments: Mapping[str, object],
    info: GraphQLResolveInfo[object] | None,
) -> ConnectionWindowBounds | None:
    """Return the shared offset bounds for one argument payload.

    Both window schemes pass graphql-core-coerced Python arguments to
    ``utils/connections.py::derive_connection_window_bounds``. The shared
    helper owns the bounds and applies the schema's page cap.

    A ``PaginationArgumentError`` produces no window. The planner records the
    affected field identities so the resolver can report the pagination error.
    A valid shape the planner cannot batch propagates
    ``UnwindowableConnection`` and remains visible to strictness when it resolves
    per parent (spec-033 Decisions 5 and 6).
    """
    try:
        return derive_connection_window_bounds(
            info,
            before=_cursor_argument(arguments, "before"),
            after=_cursor_argument(arguments, "after"),
            first=_int_argument(arguments, "first"),
            last=_int_argument(arguments, "last"),
            # Only generated connections are planned, and each inherits the stock edge class.
            prefix=relay.Edge.CURSOR_PREFIX,
        )
    except PaginationArgumentError:
        return None


def _keyset_window_slice_from_arguments(
    arguments: Mapping[str, object],
    info: GraphQLResolveInfo[object] | None,
    *,
    columns: tuple[CursorColumn, ...],
    fingerprint: str,
) -> tuple[ConnectionWindowBounds, KeysetSeek | None] | None:
    """Resolve one keyset window ``(bounds, seek)`` per payload.

    The keyset twin of ``_connection_window_slice_from_arguments``, forking
    BEFORE the offset engine (``SliceMetadata`` cannot parse a value cursor):
    bounds come from the shared ``derive_keyset_window_bounds`` (the same
    helper the resolve side consumes, so the two windows agree by
    construction) and the ``after:`` cursor decodes through the canonical
    codec. Error contract mirrors the offset adapter:

    - ``None`` for malformed pagination - ``first`` with ``last``, a negative /
      over-cap ``first``, or an invalid / tampered / wrong-order cursor (each a
      ``PaginationArgumentError``). The caller records the field as
      accounted-for and the per-parent pipeline raises the SAME error at
      the field's own locality.
    - Valid backward pages propagate ``UnwindowableConnection`` and resolve
      per parent with strictness still active. Argument normalization treats
      ``last: 0`` as the forward ``first: 0`` bound. A supplied ``before:`` cursor
      still requires per-parent resolution.
    """
    first = _int_argument(arguments, "first")
    last = _int_argument(arguments, "last")
    after = _cursor_argument(arguments, "after")
    before = _cursor_argument(arguments, "before")
    seek: KeysetSeek | None = None
    try:
        # Validate both cursors before classifying a valid backward shape as
        # unwindowable. Otherwise strictness can mask malformed ``before:``
        # (or ``after:`` + ``last``) input as an unplanned N+1.
        if after is not None:
            cursor = decode_keyset_cursor(
                after,
                columns,
                fingerprint=fingerprint,
                argument="after",
            )
            seek = KeysetSeek(columns=columns, cursor=cursor)
        if before is not None:
            _ = decode_keyset_cursor(
                before,
                columns,
                fingerprint=fingerprint,
                argument="before",
            )
        bounds = derive_keyset_window_bounds(
            info,
            before=before,
            after=after,
            first=first,
            last=last,
        )
    except (GraphQLError, ValueError, TypeError):
        return None
    return bounds, seek


def _divergent_key_windows(
    response_key_arguments: Mapping[str | None, Mapping[str, object]],
    info: GraphQLResolveInfo[object] | None,
    keyset_context: CursorState | None = None,
) -> _WindowPass:
    """Collect candidate bounds for each eligible nested connection payload.

    The arguments-derived window pass for both schemes. The caller supplies
    the payload map: per-response-key arguments
    (``RESPONSE_KEY_ARGUMENTS_ATTR``) when aliases diverge, or
    ``{None: arguments}`` for the shared-window scheme (unmerged selections
    never grow that attribute, so this helper must not read it off ``sel``).

    Apply the argument gates separately to each response key, or to the
    shared payload under ``None``. An eligible payload supplies a candidate
    window for the later strategy call. A declined key resolves per parent
    independently of its siblings:

    - sidecar input (``filter`` / ``order_by``) -> that key stays UNPLANNED
      (per-parent, strictness-visible), siblings unaffected;
    - ``UnwindowableConnection`` (``after`` + ``last``; inverted offset interval;
      every backward keyset shape) -> likewise that key alone falls back
      per-parent;
    - malformed pagination -> that key is returned in ``malformed`` so the
      caller records ONLY its identities (per-key error locality: the
      per-parent pipeline raises that alias's own validation error). A
      ``None`` key is the shared-window scheme: the caller records every
      identity, matching the single-window write;
    - otherwise the key's candidate ``ConnectionWindowBounds`` joins ``planned``.

    ``keyset_context`` - the cursor vocabulary of the window's effective
    order (``plans.py::effective_cursor_state``) - routes every key through
    the keyset window adapter instead (each alias decodes its OWN ``after:``
    cursor into its own seek under that vocabulary); the entry shape gains
    that seek (``None`` under the offset vocabulary and for keyset first
    pages alike).

    Returns ``(planned, malformed, fallbacks)``; each fallback carries its
    stable reason for the caller's debug log. Relation-level gates (hint
    SKIP, join windowability, child-queryset safety) stay whole-relation in
    ``plan_connection_relation``.
    """
    planned: list[_KeyedWindow] = []
    malformed: list[str | None] = []
    fallbacks: list[tuple[str | None, str]] = []
    for resp_key, key_arguments in response_key_arguments.items():
        if has_connection_sidecar_kwargs(key_arguments):
            fallbacks.append((resp_key, "sidecar arguments"))
            continue
        seek: KeysetSeek | None = None
        try:
            if keyset_context is not None:
                keyed = _keyset_window_slice_from_arguments(
                    key_arguments,
                    info,
                    columns=keyset_context.columns,
                    fingerprint=keyset_context.fingerprint,
                )
                window = keyed[0] if keyed is not None else None
                seek = keyed[1] if keyed is not None else None
            else:
                window = _connection_window_slice_from_arguments(key_arguments, info)
        except UnwindowableConnection:
            fallbacks.append((resp_key, "unsupported pagination window"))
            continue
        if window is None:
            malformed.append(resp_key)
            continue
        planned.append((resp_key, window, seek))
    return planned, malformed, fallbacks


def _log_connection_fallback(
    relation_field_name: str,
    response_keys: Sequence[str | None],
    reason: str,
) -> None:
    """Log each response key that will use the per-parent connection pipeline."""
    for resp_key in dict.fromkeys(response_keys):
        logger.debug(
            "Optimizer: nested connection %s response key %r falls back "
            "to per-parent resolution (%s).",
            relation_field_name,
            resp_key,
            reason,
        )


def _identities_for_response_keys(
    runtime_paths: tuple[tuple[str, ...], ...],
    resolver_identities: tuple[str, ...],
    response_keys: list[str | None],
) -> tuple[str, ...]:
    """Filter parallel ``(runtime_paths, resolver_identities)`` to given keys.

    ``_resolver_identities_for`` already builds identities per response key
    (the cartesian ``runtime_prefixes x response_keys(sel)``; each runtime
    path ENDS in its response key), so per-key selection is a filter over the
    parallel tuples, never a re-derivation. Used by the divergent-alias scheme
    to record identities only for the keys actually planned (or, for
    malformed keys, accounted-for).
    """
    wanted = set(response_keys)
    return tuple(
        identity
        for runtime_path, identity in zip(runtime_paths, resolver_identities, strict=True)
        if runtime_path[-1] in wanted
    )


def plan_connection_relation(
    sel: FieldSelection,
    definition: DjangoTypeDefinition | None,
    *,
    relation_field_name: str,
    field_map: Mapping[str, FieldMeta],
    prefix: JoinPrefix,
    info: GraphQLResolveInfo[object] | None,
    runtime_prefixes: tuple[tuple[str, ...], ...],
    type_cls: type[DjangoType] | None,
    model: type[models.Model],
    introduce_projection: bool,
    window_fetches: dict[object, list[WindowFetch]],
    build_child_queryset: Callable[..., QuerySet[models.Model]],
    build_prefetch_child_queryset_from_base: Callable[..., QuerySet[models.Model]],
) -> OptimizationPlan:
    """Plan one recognized nested connection as a windowed ``Prefetch``.

    Schedule each accepted window through the fetch strategy (spec-033
    Decision 4). Valid refused windows remain visible to strictness with no
    prefetch or planned resolver identity (spec-033 Decision 6). Malformed
    pagination records the affected identities without a window so the field
    reports its own error. Delegate child-queryset construction to the same
    helper the list path uses (``_build_child_queryset``, reached here through
    ``_build_connection_child_queryset`` so the child's visibility seal spends the
    slice licence this path's own gate below answers for); the only addition is
    the window applied after ``child_plan.apply``.

    ``prefix`` spells the JOIN path above the relation in the two vocabularies
    the walker carries (``plans.py::JoinPrefix``): query names for the
    parent-row link columns, accessors for the window's ``Prefetch`` lookup.

    Every decision about the relation TARGET spends one resolution.
    ``_resolve_relation_target`` answers with the child definition, and that
    object - never a fresh read of the target class - decides the
    ``get_queryset`` downgrade, supplies the model the child's visibility
    seal validates against, and fixes the declared cursor vocabulary each
    window's effective-order vocabulary derives from. A synthesized relation
    connection's resolver already takes its definition from the registry at
    finalization; planning the same field at request time reads the same
    one answer, so a target whose metadata changed after acceptance cannot
    answer the plan differently from the resolver - including on the
    ``has_custom_get_queryset`` verdict that decides whether the child's
    visibility hook runs before the window is built.
    """
    plan = OptimizationPlan(
        introduce_projection=introduce_projection,
        window_fetches=window_fetches,
    )
    fallback = partial(_log_connection_fallback, relation_field_name)
    django_field = field_map.get(relation_field_name)
    if django_field is None:
        return plan
    # Parent-row link columns (``FieldMeta.source_link_attnames``). The window's
    # attach reads them off each parent row, and so does the per-parent
    # resolution every refusal arm below - and a SKIP hint - leaves the relation
    # to, so they load before the first of those arms, as in
    # ``walker.py::_record_relation_carriers``. Only a field the map does not
    # carry leaves them unloaded.
    append_unique_many(
        plan.only_fields,
        [f"{prefix.query}{attname}" for attname in django_field.source_link_attnames],
    )
    hints_map = definition.optimizer_hints if definition is not None else {}
    hint = hints_map.get(relation_field_name)
    if hint_is_skip(hint):
        return plan
    if hint is not None and hint.prefetch_obj is not None:
        # A consumer Prefetch is an ordinary-relation leaf
        # (``optimizer/hints.py::OptimizerHint.prefetch``); a connection selects
        # its own fetch backend through ``OptimizerHint.strategy(...)``. Honoring
        # the hint would need the window seeded from its queryset, and ignoring
        # it would silently serve the connection's unfiltered rows while the same
        # hint filters the relation's list shape. Refuse at plan time, like the
        # walker's ``to_attr`` refusal, instead of dropping the consumer's rows.
        raise ConfigurationError(
            f"OptimizerHint.prefetch(obj) on {introspection.name(type_cls)}.{relation_field_name}: "
            "a Relay connection selects its own fetch backend "
            "(OptimizerHint.strategy(...)), so a consumer Prefetch cannot seed its window. "
            "Drop the prefetch hint from this field, or use OptimizerHint.SKIP to leave "
            "the connection unplanned.",
        )
    if getattr(sel, RESPONSE_KEY_COMPARES_VARIABLES_ATTR, False):
        # The walker marked a repeated key whose optional combined sidecar
        # stamps differ. Plan for this request because shared cache keys omit
        # resolved sidecar values (spec-033 Decision 7).
        plan.cacheable = False
    if getattr(sel, RESPONSE_KEY_ARGUMENT_CONFLICT_ATTR, False):
        fallback(response_keys(sel), "conflicting arguments for one response key")
        # ONE response key carries two different argument payloads - reachable
        # only when different parent-alias subtrees were union-merged (their
        # same-named children land in one merged selection). Neither scheme
        # can serve it: the shared window has one payload slot, and the
        # per-key scheme routes by response key, which is the very thing that
        # collides. Stay FULLY unplanned (no window, no resolver identities)
        # so each alias subtree's per-parent resolution applies its OWN
        # arguments and the access stays strictness-visible, like the sidecar
        # shapes. A silent first-payload-wins window here served the sibling
        # alias a wrong page.
        return plan
    # Scheme selector only (payload map + identity writes). Arguments-derived
    # gates including sidecar run per payload inside ``_divergent_key_windows``,
    # after the relation-level identities / related_model gates below.
    divergent = _aliased_arguments_diverge(sel)

    target_definition = _resolve_relation_target(definition, relation_field_name, django_field)
    has_custom_get_queryset = _target_has_custom_get_queryset(target_definition)

    runtime_paths, resolver_identities = _resolver_identities_for(
        sel,
        relation_field_name,
        type_cls,
        runtime_prefixes,
    )

    if django_field.related_model is None:
        return plan

    # Keyset context (the ``cursor_field`` opt-in): when the relation target
    # is keyset-mode, every window below derives through the keyset adapter
    # (value-cursor decode + forward-only bounds) instead of the offset
    # engine, under the cursor vocabulary of the window's EFFECTIVE order
    # - the declared ``cursor_field`` when nothing else orders
    # the child queryset, else the order a target ``get_queryset`` / manager
    # imposed, exactly as the root slicer resolves it.
    keyset_context = declared_cursor_state_for_definition(target_definition)

    # A target set with a ``required`` own filter has no unbound form
    # (``FilterSet._requires_bound_form``): its filter step runs on every
    # request, ``filter:`` supplied or not, so no payload can be served from a
    # window. The relation stays UNPLANNED and strictness-visible, like the
    # sidecar shapes.
    filterset_class = None if target_definition is None else target_definition.filterset_class
    if filterset_class is not None and filterset_class._requires_bound_form():
        fallback(response_keys(sel), "target filter set has a required filter")
        return plan

    # Derive window bounds before building the child queryset. Malformed
    # pagination is accounted for without applying a child plan.
    # Both schemes feed ``_divergent_key_windows``: per-key payloads when
    # aliases diverge, ``{None: arguments}`` for the shared window (unmerged
    # selections never grew ``RESPONSE_KEY_ARGUMENTS_ATTR``).
    # ``keyed_windows`` stays the scheme-agnostic hand-off: ``None`` keeps the
    # shared ``to_attr``; a real key namespaces it. ``seek`` is the
    # decoded keyset value seek, ``None`` under the offset vocabulary and for
    # keyset first pages alike.
    response_key_arguments: Mapping[str | None, Mapping[str, object]] = (
        # Diverging aliases exist only on the walker's merged ``SimpleNamespace``, whose
        # alias merge stored this map; read by name because the other selection shape
        # declares no such attribute.
        getattr(sel, RESPONSE_KEY_ARGUMENTS_ATTR) if divergent else {None: python_arguments(sel)}
    )
    argument_pass = _divergent_key_windows(response_key_arguments, info, keyset_context)

    def account(keys: list[str | None]) -> None:
        # Record ``keys`` as planned: per-key under the divergent scheme; every
        # identity for the shared window (``None`` is not a runtime_path suffix,
        # so the filter would drop them all). No keys records nothing.
        if keys:
            append_unique_many(
                plan.planned_resolver_keys,
                _identities_for_response_keys(runtime_paths, resolver_identities, keys)
                if divergent
                else resolver_identities,
            )

    def settle(window_pass: _WindowPass) -> list[_KeyedWindow]:
        # Log declined windows and return the accepted bounds. Record only
        # malformed identities so the field reports its pagination error before
        # strictness can classify that access (spec-033 Decision 8).
        keyed_windows, malformed_keys, fallback_keys = window_pass
        for fallback_key, reason in fallback_keys:
            fallback([fallback_key] if fallback_key is not None else response_keys(sel), reason)
        if malformed_keys:
            fallback(malformed_keys if divergent else response_keys(sel), "malformed pagination")
            account(malformed_keys)
        return keyed_windows

    # The offset vocabulary is fixed, so its pass settles here. A keyset pass
    # decodes cursors under the declared vocabulary. With no planned or
    # malformed keys, the outcome is final without building the child queryset.
    # Otherwise settle using the declared order at a refusal or rerun the pass
    # when the built queryset supplies a different effective order.
    keyed_windows: list[_KeyedWindow] = []
    if keyset_context is None or not (argument_pass[0] or argument_pass[1]):
        keyed_windows = settle(argument_pass)
        if not keyed_windows:
            return plan

    # Classify the raw Django relation before building child work. Its
    # metadata supplies the partition and through links, including a forward
    # M2M's reverse query name (spec-033 Decision 4). The request exposes the
    # original relation. The built-in correlated strategies use the resolved
    # join descriptor.
    raw_relation_field = model._meta.get_field(relation_field_name)
    join = classify_relation_join(raw_relation_field)
    if not join.windowable:
        if keyset_context is not None:
            _ = settle(argument_pass)
        return plan

    # Unwrap edges { node }. Scalar-only selections have no node children.
    # ``runtime_paths`` spans ALL response keys (per-key child selections are
    # not preserved by the merge), so under the divergent scheme the child
    # plan records nested identities under an UNPLANNED sibling key's paths
    # too. Deliberate conservatism: that sibling's per-parent pipeline plans
    # its own subtree, so those nested accesses never lazy-load - the
    # imprecision can only mask a strictness flag, never serve wrong data. The
    # unwrap and both count observers below match the connection's own fields by
    # Python name (``selections.py::selection_python_name``), whatever wire names
    # the schema's ``NameConverter`` publishes them under.
    node_selections = connection_node_children(sel, runtime_prefixes=runtime_paths)
    scalar_only = not node_selections
    node_sel = SimpleNamespace(selections=node_selections)

    # Pre-build safety gate: the base child queryset comes from consumer
    # code even without a target ``get_queryset``: a custom default manager's
    # ``.all()`` can still return distinct/sliced/combined/values/locking
    # shapes no fetch strategy can window. Build that base exactly once,
    # classify it unconditionally, and feed the same value into child-plan
    # application on the success path.
    base_queryset = build_child_queryset(django_field, info, target_definition=target_definition)
    # A target ``get_queryset``, or a default manager's own, built that base for THIS
    # request, and everything decided below - window or refusal - follows from it, so
    # the plan is request-scoped whether or not it windows.
    if has_custom_get_queryset or manager_overrides_get_queryset(django_field.related_model):
        plan.cacheable = False
    if unwindowable_child_queryset_reason(base_queryset) is not None:
        if keyset_context is not None:
            _ = settle(argument_pass)
        return plan

    # Build the child plan/queryset exactly like the list prefetch path, but
    # against a THROWAWAY sub-plan so a strategy refusal below (spec-033 Decision 6,
    # the every-response-key strategy refusal) can fall back without leaking the child
    # plan's resolver keys / fk-id elisions / cacheable flip into the parent. The
    # parent plan absorbs the child metadata only on the success path.
    sub_plan = OptimizationPlan(
        introduce_projection=introduce_projection,
        window_fetches=window_fetches,
    )
    child_queryset = build_prefetch_child_queryset_from_base(
        node_sel,
        raw_relation_field,
        sub_plan,
        info,
        runtime_paths,
        base_queryset=base_queryset,
        target_definition=target_definition,
    )
    # GenericRelation morph predicate: NOT injected at plan time. The window
    # partitions by the child ``object_id`` column alone, so the parent's morph
    # content type must still constrain the scan - but resolving a ``ContentType``
    # here is alias-EARLY and DB I/O in the planner: the child queryset is
    # unrouted (``_default_manager.all()``, ``_db is None``), so ``.db`` asks the
    # router without the parent-instance hint and commonly returns ``default``,
    # baking a constant that is wrong under a divergent router (the ct pk can
    # differ per shard) AND a cached plan preserves; on a cold ``ContentType``
    # cache under async execution the lookup can raise ``SynchronousOnlyOperation``.
    # Django's own ``GenericRelatedObjectManager.get_prefetch_querysets`` adds the
    # correct alias-late predicate at fetch time - ``.using(queryset._db or
    # self._db)`` picks the parent instances' alias, ``get_content_type(obj)``
    # resolves the ct against THAT alias, and ``queryset.filter(
    # content_type__pk=..., object_id__in=...)`` is a base-column WHERE that
    # Django's qualify wrapping keeps INSIDE the window subquery (verified against
    # the compiled SQL: the morph predicate lands in the ``FROM`` the
    # ``ROW_NUMBER``/``COUNT`` windows partition over, only the row-number range
    # filter is pushed outside). Re-deriving it here would only DUPLICATE that
    # predicate with a possibly-wrong constant; the lateral backend refuses the
    # generic join (``parent_link_field=None``) and runs this same windowed body,
    # so both paths inherit Django's fetch-time morph. The ``for_concrete_model``
    # an MTI parent needs is honored by Django's manager too.
    # No post-build re-check: the classified base queryset is the single
    # strategy-independent gate; later child-plan application only adds the
    # package's optimizer directives.

    # Deterministic total order shared with the resolve-time pipeline. The
    # precedence ladder - a keyset target's declared ``cursor_field`` when
    # nothing orders the child queryset (a sidecar-bearing connection is never
    # window-planned, so the only other order here is a target ``get_queryset``
    # / manager ``order_by``), else child-queryset / model ``Meta.ordering``
    # through ``deterministic_order`` - lives ONCE in
    # ``plans.py::effective_connection_order`` so this plan-time window order
    # and ``connection.py::_finalize_queryset`` cannot drift (the cursor-parity
    # invariant). ``QuerySet.order_by`` admits only a field-name string or an
    # expression (Django requires ``resolve_expression`` of anything else), which
    # django-stubs spells ``str | Combinable``; the window takes it as ``OrderEntry``.
    # A target ``get_queryset`` / manager ``extra(order_by=...)`` ordering is first
    # rewritten as the ``order_by`` terms it compiles as, and a ``.reverse()``
    # materialized as the reverse of the forward total order under the forward flag
    # (``plans.py::normalize_order_direction``), so the order read below is the
    # order the window's ``RowNumber`` and its ``ORDER BY`` both compile.
    window_cursor_field = keyset_context.cursor_field if keyset_context is not None else None
    child_queryset = normalize_order_direction(
        child_queryset,
        window_cursor_field,
        django_field.related_model,
    )
    order_by = cast(
        "list[OrderEntry]",
        list(
            effective_connection_order(
                window_cursor_field,
                child_queryset.query,
                django_field.related_model,
            ),
        ),
    )

    # The keyset cursor vocabulary of THAT order (``plans.py::effective_cursor_state``,
    # the one derivation the root slicer runs): the columns every ``after:``
    # cursor decodes into and seeks by, and the fingerprint every minted cursor
    # carries, so a window cursor is byte-identical to the root's and the
    # per-parent pipeline's for the same row. An order no value cursor can
    # anchor (an expression, a nullable or hidden-related column) leaves the
    # relation UNPLANNED: the per-parent pipeline resolves it and raises the
    # same keyset ``GraphQLError`` at the field the root path would.
    keyset_window_state: CursorState | None = None
    if keyset_context is not None:
        try:
            keyset_window_state, cursor_annotations = effective_cursor_state(
                keyset_context,
                order_by,
            )
        except GraphQLError:
            _ = settle(argument_pass)
            fallback(response_keys(sel), "keyset order cannot anchor cursors")
            # Every key this order governs raises that keyset error per parent,
            # so it is recorded as accounted for (like malformed pagination):
            # strictness must not preempt the field's own error with an N+1
            # error. A sidecar key stays strictness-visible: its ``orderBy:`` /
            # ``filter:`` is the shipped per-parent fallback.
            sidecar_keys = {
                key for key, reason in argument_pass[2] if reason == "sidecar arguments"
            }
            account([key for key in response_key_arguments if key not in sidecar_keys])
            return plan
        if cursor_annotations:
            child_queryset = child_queryset.annotate(**cursor_annotations)
        # The declared vocabulary IS the window's (the same object) -> the
        # argument pass already decoded under it; otherwise re-decode every
        # key's cursors under the effective order's columns and fingerprint.
        keyed_windows = settle(
            argument_pass
            if keyset_window_state is keyset_context
            else _divergent_key_windows(response_key_arguments, info, keyset_window_state),
        )
        if not keyed_windows:
            return plan

    # The window numbers its rows by ``Query.resolve_ref``, which reads a relation
    # name as its key column, while the statement's ``ORDER BY`` (and the
    # per-parent pipeline) compile it into the related model's ``Meta.ordering``:
    # every reader below takes the order as the compiler runs it
    # (``utils/querysets.py::expand_relation_order``). The keyset vocabulary
    # above keeps the terms as written, as the root slicer does.
    order_by = expand_relation_order(order_by, child_queryset.query)
    # A random order (``"?"`` or ``Random()``, ``plans.py::has_random_term``) is
    # a fresh draw each time the database evaluates it, and the window evaluates
    # its order more than once per statement, so no window can serve one page of
    # ONE permutation. The per-parent pipeline orders each page query once:
    # leave the relation to it. A keyset order never reaches here random - the
    # cursor vocabulary above refuses it first, with its own error.
    if has_random_term(order_by, child_queryset):
        fallback(response_keys(sel), "random order")
        return plan

    # A scalar-only (pageInfo/totalCount) selection unwrapped to [] node children,
    # so the child plan added no `.only()` projection; restrict it to the minimal
    # pk/connector/order columns now that the deterministic order is known
    # (spec-033 Decision 4 / Decision 6 scalar-only contract) rather than fetching full child rows.
    if scalar_only:
        child_queryset = _project_scalar_only_window(
            child_queryset,
            django_field,
            join,
            order_by,
            introduce_projection=introduce_projection,
        )
    elif keyset_window_state is not None:
        # Keyset edges mint cursors from the rows' ORDERING-COLUMN VALUES
        # (not the row-number annotation), so the local cursor columns must be
        # loaded on every page row - extend a node-selection ``.only()``
        # projection that did not select them as GraphQL fields (the
        # scalar-only branch above already carries its order columns; a
        # related-path column rides its annotation instead).
        child_queryset = apply_projection(
            child_queryset,
            local_cursor_attnames(keyset_window_state),
            introduce=False,
        )

    # Conditional total count (spec-033 Decision 4) + count-free ``hasNextPage``
    # (the n+1 overfetch probe): annotate the per-partition ``Count(1) OVER``
    # only when something needs it. The two selection observers come from the
    # shared per-selection walks (``selections.py``), computed ONCE here and
    # reused for each window's fetch mode. Both the count and the probe are
    # DERIVED from one ``WindowRangePlan.fetch_mode`` value per window, so the
    # two decisions cannot drift from each other. The decision is made HERE only:
    # ``sel`` is the merged (union) selection when aliases share this relation,
    # so the resolver must not re-derive the mode per response key - it reads it
    # back off the window's physical shape (count annotation absent on a
    # probe-eligible page), or off the published plan where the window has no rows.
    # The shape stays truthful only while ``FetchMode``'s ``PROBED`` and ``COUNTED``
    # stay mutually exclusive (``assert_window_fetch_mode`` enforces it where a window
    # is applied). Under the divergent scheme the observers stay UNION-conservative on
    # purpose: a sibling alias selecting ``totalCount`` keeps every per-key window on
    # the count (no probe) - correct for each window, one shared decision input.
    total_selected = connection_total_count_selected(sel)
    has_next_selected = connection_has_next_page_selected(sel)
    # The active strategy receives one shared request for the common window
    # or one request per divergent response key that passes the planner's
    # eligibility checks. Each accepted divergent window uses that key's
    # namespaced ``to_attr``. A strategy returning ``False`` leaves the window
    # unplanned and records no resolver identities for it (spec-033 Decision 6).
    # Resolve the field hint or extension default once for all keyed windows.
    # Check index metadata after the first accepted window. The same
    # recommendation would apply to each accepted key. The bounded emission
    # cache deduplicates the shape while it is resident, even when a custom
    # queryset causes the plan to be rebuilt on each request.
    # ``OptimizerHint.strategy(name)`` overrides the active extension's default
    # (``nested_fetch.py::active_strategy``) for this one field; the name was
    # validated through ``nested_fetch.py::resolve_strategy`` at
    # ``Meta.optimizer_hints`` build time, so resolving it cannot raise. The knob
    # is schema-static, so it never enters the plan cache key.
    name = hint.nested_strategy if hint is not None else None
    strategy = active_strategy() if name is None else resolve_strategy(name)
    planned_keys: list[str | None] = []
    advised = False
    for resp_key, bounds, window_seek in keyed_windows:
        range_plan = window_range_plan(
            offset=bounds.offset,
            limit=bounds.limit,
            reverse=bounds.reverse,
        )
        # Count policy, derived
        # from the ONE shared ``FetchMode`` value instead of two independent
        # expressions: ``COUNTED`` annotates the per-partition ``Count(1) OVER``
        # (``totalCount`` observed, or the ``first: 0`` marker shape); ``PROBED``
        # overfetches one sentinel row (``fetch_*`` bounds) so its presence
        # answers ``hasNextPage`` without a partition scan (plain-first / bounded
        # offset page); ``CONSTANT_FALSE`` / ``NONE`` need neither (unbounded
        # forward and reversed pages end at the partition tail; an edges-only page
        # observes no count-derived field). ``fetch_mode`` reads ``range_plan``'s
        # already-normalized ``limit`` (``window_range_plan`` folded the loop-local
        # ``sys.maxsize`` bound to ``None``), so the ``first: 0`` check is exact.
        mode = range_plan.fetch_mode(
            has_next_selected=has_next_selected,
            total_selected=total_selected,
        )
        # A window is one set of rows: the relation, the bounds, and the cursor a keyset
        # window seeks past (its text, since a decoded value need not be hashable).
        page = WindowFetch(
            relation_connection_to_attr(relation_field_name, resp_key),
            mode,
            frozenset()
            if scalar_only or bounds.limit == 0
            else row_loads(child_queryset).difference(join.prefetch_attach_columns),
            child_queryset,
        )
        fetch, fetches = plan.name_window(
            (
                raw_relation_field,
                bounds,
                None if window_seek is None else response_key_arguments[resp_key]["after"],
            ),
            page,
        )
        request = NestedConnectionRequest(
            django_field=raw_relation_field,
            relation_field_name=relation_field_name,
            prefix=prefix.query,
            child_queryset=fetch.child_queryset,
            join=join,
            order_by=tuple(order_by),
            offset=bounds.offset,
            limit=bounds.limit,
            reverse=bounds.reverse,
            with_total_count=fetch.mode is FetchMode.COUNTED,
            next_page_probe=fetch.mode is FetchMode.PROBED,
            keyset_seek=window_seek,
            to_attr=fetch.to_attr,
            lookup=f"{prefix.accessor}{instance_accessor(django_field)}",
        )
        strategy_plan = OptimizationPlan()
        if strategy.plan(request, strategy_plan):
            plan.merge_from(strategy_plan)
            planned_keys.append(resp_key)
            # The bounds this window was fetched under (and, for a keyset
            # window, the vocabulary its cursors must be minted under),
            # published with the plan under each resolver key the window
            # serves (the same keys ``planned_resolver_keys`` records), so the
            # relation-connection resolver reads back its own window however
            # its relation name repeats elsewhere.
            plan.planned_windows.update(
                dict.fromkeys(
                    resolver_identities
                    if resp_key is None
                    else _identities_for_response_keys(
                        runtime_paths,
                        resolver_identities,
                        [resp_key],
                    ),
                    PlannedWindow(
                        bounds,
                        keyset_window_state,
                        replace(page, to_attr=fetch.to_attr),
                        fetches,
                    ),
                ),
            )
            if not advised:
                # First accepted window: emit the field-static composite-index
                # advisory exactly once (see the note above the loop).
                _advise_composite_index(django_field.related_model, join, order_by)
                advised = True
        else:
            fallback(
                [resp_key] if resp_key is not None else response_keys(sel),
                f"strategy {getattr(strategy, 'name', introspection.name(type(strategy)))!r} "
                "refused the window",
            )
    if not planned_keys:
        return plan
    # Success path: absorb the child metadata the sub-plan collected into the
    # parent only now - a strategy that refused every window (like each earlier
    # refusal arm) must leak no child resolver keys / fk-id elisions /
    # cacheable flip into the parent plan (the spec-033 Decision 6 no-leakage contract).
    # The child queryset / node selections / order were built ONCE from the
    # merged UNION children and are shared by every per-key window, so one
    # absorb covers all planned keys.
    plan.merge_metadata_from(sub_plan)
    # Record resolver identities so strictness sees the field as
    # planned - all identities for the shared window; only the planned keys'
    # identities under the divergent scheme (an unplanned sibling alias stays
    # strictness-visible as a real per-parent access).
    account(planned_keys)
    return plan

"""Selection walker that emits the ``OptimizationPlan``, delegating nested Relay connections."""

from __future__ import annotations

import copy
from dataclasses import dataclass, field, replace
from functools import cache, partial
from types import SimpleNamespace
from typing import TYPE_CHECKING

from django.db import models
from django.db.models import Prefetch
from django.db.models.constants import LOOKUP_SEP
from graphql import OperationType
from strawberry import relay
from strawberry.schema.config import StrawberryConfig
from strawberry.schema.schema_converter import GraphQLCoreConverter
from strawberry.types.base import get_object_definition
from strawberry.types.field import StrawberryField

from django_strawberry_framework.exceptions import ConfigurationError, OptimizerError
from django_strawberry_framework.registry import register_subsystem_clear, registry
from django_strawberry_framework.types.definition import _class_has_custom_id_resolver, has_guards
from django_strawberry_framework.types.relay import _node_id_slot, implements_relay_node
from django_strawberry_framework.utils import introspection
from django_strawberry_framework.utils._narrowing import (
    get_item,
    is_list,
    read_attr,
    require,
    require_instance,
)
from django_strawberry_framework.utils._queryset_private import mark_scoped, unshared_lookups
from django_strawberry_framework.utils.connections import (
    PAGINATION_KWARGS,
    connection_sidecar_inputs_from_kwargs,
    has_connection_sidecar_kwargs,
)
from django_strawberry_framework.utils.querysets import (
    _COMBINED_WHAT,
    _LIST_RELATION_CHILD_POLICY,
    _PREFETCH_CHILD_POLICY,
    _pk_membership_query_or_defect,
    _SealPolicy,
    apply_type_visibility_sync,
    base_queryset,
    manager_answers_per_request,
    model_for,
    queryset_as,
    related_queryset,
)
from django_strawberry_framework.utils.relations import (
    instance_accessor,
    is_model_class,
    is_source_carried_relation_kind,
)
from django_strawberry_framework.utils.typing import graphql_fields, schema_config_from_info

from .field_meta import FieldMeta
from .hints import OptimizerHint, _PrefetchAny, hint_is_skip
from .join_taxonomy import classify_relation_join
from .nested_planner import (
    _resolve_relation_target,
    _resolver_identities_for,
    _selection_runtime_prefixes,
    _target_has_custom_get_queryset,
    plan_connection_relation,
)
from .plans import (
    JoinPrefix,
    OptimizationPlan,
    PrefetchSeal,
    _consumer_projection,
    _release_select_related_to_prefetches,
    append_prefetch_unique,
    append_unique,
    append_unique_many,
    diff_plan_for_queryset,
    lookups_fill_rows,
    record_path_resolver_keys,
    runtime_path_from_info,
    supplied_rows,
)
from .selections import (
    PYTHON_ARGUMENTS_ATTR,
    PYTHON_NAME_ATTR,
    RESPONSE_KEY_ARGUMENTS_ATTR,
    RESPONSE_KEY_SIDECAR_TEXTS_ATTR,
    RESPONSE_KEYS_ATTR,
    RUNTIME_PREFIXES_ATTR,
    ast_to_converted_selections,
    included_field_selections,
    node_children_with_runtime_prefix,
    python_arguments,
    response_key,
    selection_python_name,
    sidecar_variable_text,
    with_runtime_prefix,
)

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence

    from django.db.models import QuerySet
    from graphql.type.definition import GraphQLResolveInfo
    from strawberry.types import Info

    from django_strawberry_framework.types.base import DjangoType
    from django_strawberry_framework.types.definition import DjangoTypeDefinition
    from django_strawberry_framework.utils._queryset_private import PrefetchLookup
    from django_strawberry_framework.utils.typing import ConcreteField, ModelField

    from .nested_fetch import NestedConnectionStrategy
    from .plans import SuppliedRows
    from .selections import ConvertedSelection, FieldSelection


def plan_optimizations(
    selected_fields: Sequence[ConvertedSelection],
    model: type[models.Model],
    info: GraphQLResolveInfo[object] | None = None,
    *,
    source_type: type[DjangoType] | None = None,
    rows_apart: bool = False,
    supplied: SuppliedRows | None = None,
    strategy: NestedConnectionStrategy | None = None,
) -> OptimizationPlan:
    """Walk the selection tree and produce an ``OptimizationPlan``.

    ``source_type`` is the resolver's actual Strawberry return type
    (``origin``). Threaded into the root ``_walk_selections`` call so the
    root ``_resolve_field_map(...)`` uses that type's ``field_map`` /
    ``optimizer_hints`` instead of ``registry.get(model)`` (which
    returns the primary). Each nested level is planned against the type its
    parent publishes the relation as (``nested_planner.py::_resolve_relation_target``).
    ``rows_apart`` is the plan's own (``plans.py::OptimizationPlan``).
    ``supplied`` names the rows the root queryset's own lookups supply (``plans.py::supplied_rows``).
    ``strategy`` fetches the nested connections (``plans.py::OptimizationPlan``).
    """
    # The operation decides once, here, whether the plan may introduce a
    # projection: only a ``QUERY`` (or a walk with no resolve info) turns a
    # queryset that carried no ``.only()`` / ``.defer()`` into a projected one.
    # ``MUTATION`` and ``SUBSCRIPTION`` plans record the same columns but only
    # widen a projection the queryset already carries (``OptimizationPlan.apply``),
    # so a mutation-returned queryset never gains a deferred-field set of the
    # optimizer's making. The plan carries the flag (cached with the plan under a
    # key that already names the operation), and every ``Prefetch`` child plan and
    # scalar-only connection window reads it from its parent plan.
    plan = OptimizationPlan(rows_apart=rows_apart, supplied=supplied, strategy=strategy)
    plan.introduce_projection = info is None or info.operation.operation is OperationType.QUERY
    _walk_selections(
        selected_fields,
        model,
        plan,
        info=info,
        runtime_prefixes=(runtime_path_from_info(info),),
        source_type=source_type,
    )
    # Finalise at handoff: list fields become tuples so post-walker
    # mutation (by callers, the plan cache, or downstream resolvers)
    # raises ``AttributeError`` instead of silently corrupting the
    # cached plan for subsequent requests.
    return plan.finalize()


# The GlobalID field ``relay.Node`` declares, its only field. Every Relay type's definition
# holds this same field object, so a selection of it carries the Python name the field
# was declared under whatever wire name the schema's converter publishes; a Strawberry
# that gives ``Node`` a second field fails here.
(_RELAY_ID_FIELD,) = get_object_definition(relay.Node, strict=True).fields
_RELAY_ID_PYTHON_NAME: str = _RELAY_ID_FIELD.python_name
# The name ``relay.Node`` declares the field under (``id``), fixed by the declaration and
# never a converter's answer: an id no column holds resolves through the field map under it.
_RELAY_ID_DECLARED_NAME: str = require_instance(_RELAY_ID_FIELD.graphql_name, str)


def _resolve_field_map(
    model: type[models.Model],
    *,
    source_type: type[DjangoType] | None = None,
    row: _Row | None = None,
) -> tuple[type[DjangoType] | None, DjangoTypeDefinition | None, dict[str, FieldMeta]]:
    """Return ``(registered DjangoType, definition, field_map)`` for ``model``.

    Prefers the canonical ``DjangoTypeDefinition.field_map`` registered
    for the ``DjangoType`` subclass; falls back to a fresh
    ``model._meta.get_fields()`` walk stamped through
    ``FieldMeta.from_django_field`` when the model has no registered
    definition. Both paths key the map by the raw Django
    ``f.name``, the Python name a ``DjangoType`` publishes the field from, so
    ``_walk_selections`` matches a selection's published Python name
    against it.

    ``source_type`` carries the root resolver's actual return type when
    the call comes from ``plan_optimizations`` - that type's field_map /
    optimizer_hints are used so a secondary-return resolver plans
    against the secondary's metadata rather than the primary's.
    Nested ``_walk_selections`` calls pass the relation target the parent
    publishes (the primary, or the secondary an annotation override names);
    ``None`` (no registered target) routes through ``registry.get(model)``.

    Map values are ``FieldMeta`` on both paths. A way back to a multi-table child's ``row``
    selects it as its parent ``model``, but Django reads each link off the child instance, so
    the values are then those of the child's model, with what the type itself decided
    (``consumer_assigned``) carried over.
    """
    type_cls = source_type if source_type is not None else registry.get(model)
    definition = registry.get_definition(type_cls) if type_cls is not None else None
    if definition is not None:
        field_map = definition.field_map
    else:
        field_map = {
            f.name: FieldMeta.from_django_field(f, model) for f in model._meta.get_fields()
        }
    if row is not None and row.model is not model and issubclass(row.model, model):
        own_map = field_map
        field_map = {
            name: FieldMeta.from_django_field(model._meta.get_field(name), row.model)
            for name in own_map
        }
        for name, own in own_map.items():
            if own.consumer_assigned:
                field_map[name] = replace(field_map[name], consumer_assigned=True)
    return type_cls, definition, field_map


def _hook_info(info: GraphQLResolveInfo[object] | None, target_type: type[DjangoType]) -> Info:
    """Return the Strawberry ``Info`` the resolver that owns ``info`` was handed.

    The plan walk reads graphql-core's ``GraphQLResolveInfo`` (the schema
    middleware hands the extension nothing else, and the connection and mutation
    entries unwrap to it), but a consumer ``get_queryset`` is called with
    ``strawberry.Info`` on every resolver surface. This rebuilds the object
    Strawberry built for the resolver whose plan is being walked, the way
    Strawberry's own resolver wrapper does: the schema's ``info_class`` over the
    raw info and the ``StrawberryField`` the executable schema filed under its
    definition backref for that field. The hook therefore reads one coherent
    field (``field_name``, ``python_name``, ``return_type``,
    ``selected_fields``) and the same ``context`` / ``schema`` it reads on the
    root path.

    A walk with no resolve info is a direct caller planning outside any
    operation; the hook has no ``Info`` to receive there, so a relation whose
    target declares one fails loudly instead of handing it ``None``.
    """
    if info is None:
        raise OptimizerError(
            f"{introspection.name(target_type)}.get_queryset runs under an executing operation; a "
            f"relation to it cannot be planned without that operation's resolve info.",
        )
    strawberry_field = require_instance(
        get_item(
            graphql_fields(info.parent_type)[info.field_name].extensions,
            GraphQLCoreConverter.DEFINITION_BACKREF,
        ),
        StrawberryField,
    )
    config = require_instance(schema_config_from_info(info), StrawberryConfig)
    return config.info_class(_raw_info=info, _field=strawberry_field)


_WALKER_ASYNC_RECOURSE = (
    "The optimizer walker plans prefetch children synchronously on both the sync "
    "and async surfaces, so it cannot await an async get_queryset hook; redefine "
    "the target type's get_queryset as a sync method."
)


def _build_child_queryset(
    field: FieldMeta,
    info: GraphQLResolveInfo[object] | None,
    *,
    target_definition: DjangoTypeDefinition | None = None,
    policy: _SealPolicy[models.Model] = _LIST_RELATION_CHILD_POLICY,
    seed: QuerySet[models.Model] | None = None,
) -> QuerySet[models.Model]:
    """Build the queryset used inside a generated or hinted ``Prefetch`` object.

    ``policy`` is the seal the child's ``get_queryset`` return is held to. It
    defaults to ``_LIST_RELATION_CHILD_POLICY``, the plain-list-relation seal;
    the nested-connection planner takes ``_PREFETCH_CHILD_POLICY`` through
    ``_build_connection_child_queryset``. The two differ on ``reject_sliced``
    and on nothing else, because one thing differs between the paths: only the
    connection path has a gate that classifies a sliced child.

    Whether the target's hook runs is answered from the captured child
    definition (``nested_planner.py::_target_has_custom_get_queryset``), the same
    verdict every caller reads for the relation.

    ``target_definition`` is that same definition, spent here for its model:
    both seals of this visibility call validate against the model the
    relation was resolved through. The read lives here - the builder is its
    only consumer - rather than once per caller, so the two child paths
    cannot name two validation subjects.

    The custom ``get_queryset`` visibility hook receives the Strawberry ``Info``
    of the resolver whose plan is walked (``_hook_info``), never the walk's raw
    graphql-core info, and runs through the shared
    ``utils/querysets.py::apply_type_visibility_sync`` so
    plan-time prefetch visibility uses the SAME sync routing the resolver
    surfaces do: an async-only related ``get_queryset`` surfaces a clean
    ``SyncMisuseError`` here (the optimizer walker is sync; a coroutine would
    otherwise leak into ``OptimizationPlan.apply``) whatever shape the relation
    takes; the recourse is a sync hook (``_WALKER_ASYNC_RECOURSE``). The base
    queryset is the one Django reads the relation through, keyed on
    ``field.related_model`` (NOT ``initial_queryset`` of the target type), and the
    hook gets it as its own type's model (``utils/querysets.py::queryset_as``), so a
    planned child reads the rows the unplanned path reads: a many-side relation
    (reverse FK, many-to-many, generic relation) reads through a related manager,
    which subclasses the target's default manager class, so its child seeds from
    that manager (``utils/querysets.py::base_queryset``); a single-valued relation's descriptor
    loads its row through ``_base_manager``, so its child seeds from every row, in
    the default manager's class (``utils/querysets.py::related_queryset``,
    ``types/resolvers.py::_visible_related_object``). It carries no explicit
    ``.using(...)``, and on a read nothing pins an alias ahead of it: the child's
    effective alias entering the hook is ``None``, and the hook cannot pin one of
    its own. A mutation's payload is walked inside its write pipeline, whose alias
    pins the hook's source and result.

    ``seed`` replaces that base with the queryset of a consumer
    ``OptimizerHint.prefetch(Prefetch(...))``: the hint chooses how the relation
    is fetched, never which rows the target type admits, so the hook narrows the
    consumer's queryset exactly as it narrows the generated base. Under a custom
    hook the seed is sealed like the generated base, with no alias pinned, so a
    seed routed by an explicit ``.using(...)`` is refused as an ``alias`` defect
    before the hook runs; without a hook the seed is installed as given.
    """
    if seed is not None:
        queryset = seed
    else:
        related_model = require(field.related_model, is_model_class)
        queryset = (
            base_queryset(related_model) if field.is_many_side else related_queryset(related_model)
        )
    if target_definition is not None and _target_has_custom_get_queryset(target_definition):
        # The slice axis is the one axis the two child policies differ on, and it
        # differs because the paths do.
        #
        # ``_PREFETCH_CHILD_POLICY`` (``reject_sliced=False``, the nested-connection
        # child): a nested-connection child may legitimately return a sliced
        # queryset, and the plan's own gate
        # (``nested_fetch.py::unwindowable_child_queryset_reason``) detects that shape
        # and degrades to the fully-unplanned per-parent fallback WITHOUT recomposing
        # filters / ordering, so the seal's slice rejection (which exists because
        # recomposing surfaces would raise a raw ``TypeError``) must not pre-empt the
        # designed degradation (``spec-045-visibility_boundary-0_0_14`` Decision 5
        # degrade-to-unplanned).
        #
        # ``_LIST_RELATION_CHILD_POLICY`` (``reject_sliced`` kept, the plain list
        # relation): nothing downstream classifies this child. It is installed as
        # ``Prefetch(<lookup>, queryset=...)`` with no ``to_attr``, and Django then
        # re-applies the relation's own filters to it at fetch time
        # (``prefetch_one_level`` -> ``RelatedManager._apply_rel_filters``), raising a
        # raw ``TypeError`` on a sliced query. The hook therefore gets the seal's
        # typed ``sliced`` defect instead, naming itself the way every other
        # bad-hook shape is named here.
        #
        # ``require_shared_alias=True`` (both): the value built here is installed as the
        # ``Prefetch`` queryset of a parent this walk never holds, and the plan
        # carrying it is reused across requests, so the child must leave this call
        # UNROUTED. Its effective alias is the unpinned seed's ``None``, and a hook
        # returning an explicitly routed queryset therefore fails closed instead of
        # scheduling the parent and its related rows on two connections; an unrouted
        # child inherits the parent's connection at fetch time, so a routed parent
        # still carries its children.
        source = queryset
        queryset = apply_type_visibility_sync(
            target_definition.origin,
            queryset_as(source, target_definition.model),
            _hook_info(info, target_definition.origin),
            async_recourse=_WALKER_ASYNC_RECOURSE,
            model=target_definition.model,
            policy=replace(policy, link_table=field.link_table),
        )
        # A field publishing the relation as another type starts from the same source.
        mark_scoped(queryset, target_definition.origin, source)
    else:
        # A connection beside the list starts from the rows, not from the list's selection.
        source, queryset = queryset, queryset.all()
        mark_scoped(queryset, None, source)
    return queryset


#: The nested-connection planner's child builder. The slice licence is spent at
#: the one call site whose premise holds: the planner classifies the child with
#: ``nested_fetch.py::unwindowable_child_queryset_reason`` and degrades a sliced
#: child to the per-parent fallback, so the planner holds no seal-policy vocabulary.
_build_connection_child_queryset = partial(_build_child_queryset, policy=_PREFETCH_CHILD_POLICY)


@cache
def _relay_id_field(type_cls: type[DjangoType] | None) -> ConcreteField | None:
    """Return the concrete model field a Relay type's GlobalID is read from.

    ``types/relay.py::_node_id_slot`` names the model field behind the id, over the
    model's own fields (so a ``relay.NodeID`` column ``Meta.fields`` leaves out,
    or a primary key it leaves out, is still found). ``None`` for a type that is no
    ``relay.Node``, and when the id is not read from a column: a consumer ``resolve_id``
    anywhere in the type's MRO, or an id attribute no concrete model field holds (a
    property, an attribute ``get_queryset`` annotates). The one answer both GlobalID
    readers in this module share: ``_walk_selections`` projects the field's column (its
    ``attname``: a forward key's column, or the key column of a primary key that
    is a one-to-one key; spec-015 Decision 7), and ``_selected_scalar_names``
    counts the selection as that column.
    """
    if type_cls is None or not implements_relay_node(type_cls):
        return None
    if any(_class_has_custom_id_resolver(cls, "resolve_id") for cls in type_cls.__mro__):
        return None
    _id_attr, field = _node_id_slot(type_cls)
    if isinstance(field, models.Field) and field.concrete:
        return field
    return None


register_subsystem_clear(_relay_id_field.cache_clear, owner="optimizer.walker.relay_id_field")


@dataclass(eq=False)
class _Row:
    """One of the rows that one-to-ones join, with all a query selects of it.

    Django points the row a one-to-one loads back at the row it was reached from, so the
    same one-to-one taken back (``back``) leads to that very row, ``source``. ``reads``
    holds the selections of every path to the row, under their own runtime prefixes,
    ``columns`` what they read of the row itself, and ``beyond`` the rows it leads to. A path
    to a ``whole`` row names no column of it, or sends it as a type it is not planned as
    (``_columns_off_plan``), so all are loaded. A row ``fetched`` by a
    ``Prefetch`` has a ``base`` queryset; one a multi-table link leads to is ``linked``.

    ``others`` holds the rows each other relation leads to, with the ``ways`` that select it,
    each with what it asks for (``_asked``) if it takes arguments; ``behind`` tells that one
    came back to a row, and ``trail`` holds the one-to-ones they took.

    The first row tells whether any path comes back to a row (``taken_back``), whether the
    paths are planned ``apart``, and whether they meet a hint's queryset (``hinted``) or a
    ``SKIP`` (``skips``). ``hooks`` and ``hints`` name the one-to-ones beyond which a path
    meets a type's ``get_queryset``, or a hint's queryset.
    """

    model: type[models.Model]
    type_cls: type[DjangoType] | None
    source: _Row | None = None
    back: object = None
    fetched: tuple[FieldMeta, DjangoTypeDefinition | None] | None = None
    base: QuerySet[models.Model] | None = None
    reads: list[SimpleNamespace] = field(default_factory=list)
    columns: list[str] = field(default_factory=list)
    beyond: dict[str, _Row] = field(default_factory=dict)
    others: dict[str, _Row] = field(default_factory=dict)
    trail: list[tuple[_Row, str]] = field(default_factory=list)
    hooks: set[str] = field(default_factory=set)
    hints: set[str] = field(default_factory=set)
    ways: list[tuple[object, object]] = field(default_factory=list)
    behind: bool = False
    whole: bool = False
    taken_back: bool = False
    linked: bool = False
    hinted: bool = False
    skips: bool = False
    apart: bool = False


def _joined_rows(
    first: _Row,
    selections: Sequence[ConvertedSelection],
    runtime_prefixes: tuple[tuple[str, ...], ...],
    info: GraphQLResolveInfo[object] | None,
) -> _Row | None:
    """Return ``first``, the row a level selects, joined to those its one-to-ones lead to.

    ``None`` where no one-to-one is taken back: each path then has rows of its own. A hint's
    queryset picks no row behind a way back, nor one read again as a deferred column loads,
    and a relation skipped behind one loads per row, as strictness reports.
    """
    _read_row(first, first, first.model, first.type_cls, selections, runtime_prefixes)
    if not (first.taken_back or first.ways):
        return None
    rows = [first]
    for row in rows:
        rows.extend(beyond for beyond in row.beyond.values() if beyond is not row.source)
        for name, level in row.others.items():
            _ = _joined_rows(level, tuple(level.reads), runtime_prefixes, info)
            (way, asked), *others = level.ways
            if any(other != way for other, _ in others):
                # One merged selection cannot ask for two pages, nor hold paths planned apart.
                first.apart |= level.apart or any(wanted != asked for _, wanted in others)
            first.apart |= level.behind and (level.hinted or level.skips)
            first.hinted |= level.hinted
            first.skips |= level.skips
            for passed, hop_name in level.trail if level.hinted else ():
                passed.hints.add(hop_name)
            row.beyond[name] = level
        if first.taken_back:
            first.apart |= row.linked
            if row.fetched is not None and not first.apart:
                relation, target = row.fetched
                row.base = _build_child_queryset(relation, info, target_definition=target)
                first.apart = lookups_fill_rows(row.base)
    first.apart |= any(key.name in row.hints for row in rows for key in row.model._meta.pk_fields)
    return first


def _read_row(
    first: _Row,
    row: _Row,
    model: type[models.Model],
    source_type: type[DjangoType] | None,
    selections: Sequence[ConvertedSelection],
    runtime_prefixes: tuple[tuple[str, ...], ...],
    *,
    behind: bool = False,
    trail: tuple[tuple[_Row, str], ...] = (),
) -> None:
    """Collect what one path, which reads ``row`` as ``source_type``, selects of it and beyond.

    ``behind`` says that the path came back to a row on its way here, by the one-to-ones of
    its ``trail``.
    """
    type_cls, definition, field_map = _resolve_field_map(model, source_type=source_type, row=row)
    connections = {} if definition is None else definition.relation_connections
    hints_map = {} if definition is None else definition.optimizer_hints
    for passed, hop_name in trail if _target_has_custom_get_queryset(definition) else ():
        passed.hooks.add(hop_name)
    named = False
    for sel in included_field_selections(selections):
        prefixes = tuple(_selection_runtime_prefixes(sel) or runtime_prefixes)
        row.reads.append(with_runtime_prefix(sel, prefixes))
        python_name = selection_python_name(sel)
        if python_name is None:
            continue
        name = connections.get(python_name, python_name)
        django_field = field_map.get(name)
        links = _selected_columns(python_name, django_field, type_cls)
        row.columns.extend(links)
        named |= bool(links)
        if django_field is None or django_field.related_model is None:
            continue
        related = django_field.related_model
        target = _resolve_relation_target(definition, name, django_field)
        origin = None if target is None else target.origin
        hint = hints_map.get(name)
        prefetched = _takes_prefetch(definition, hint, target, django_field, sel.selections)
        fetched = (django_field, target) if prefetched else None
        paths = tuple((*prefix, response_key(sel)) for prefix in prefixes)
        if hint is None:
            if django_field.consumer_assigned:
                continue
        else:
            first.hinted |= hint.prefetch_obj is not None
            for passed, hop_name in trail if hint.prefetch_obj is not None else ():
                passed.hints.add(hop_name)
            first.skips |= hint_is_skip(hint)
            own = django_field.consumer_assigned
            first.apart |= hint_is_skip(hint) or hint.prefetch_obj is not None or own
        if not django_field.one_to_one:
            level = row.others.setdefault(python_name, _Row(related, origin, fetched=fetched))
            level.behind |= behind
            level.trail.extend(trail)
            level.ways.append((prefixes, python_arguments(sel) and _asked(sel)))
            # Of a connection this is its ``edges``, no field of the rows: it plans its own page.
            level.reads.extend(node_children_with_runtime_prefix(sel, runtime_prefixes=paths))
        else:
            hop = model._meta.get_field(name)
            beyond = row.source if hop == row.back else row.beyond.get(name)
            if beyond is None:
                beyond = _Row(related, origin, row, read_attr(hop, "remote_field"), fetched)
                beyond.linked = issubclass(related, model) != issubclass(model, related)
            row.beyond[name] = beyond
            beyond.whole |= _columns_off_plan(definition, django_field) is not None
            returns = beyond is row.source
            first.taken_back |= returns
            first.apart |= beyond.type_cls is not origin
            on = behind or returns
            hops = (*trail, (row, name))
            below = sel.selections
            _read_row(first, beyond, related, origin, below, paths, behind=on, trail=hops)
    row.whole |= not named


def _columns_off_plan(
    definition: DjangoTypeDefinition | None,
    django_field: FieldMeta,
) -> tuple[str, ...] | None:
    """Return every column of a relation's row, if a type its level is not planned as can read it.

    Such a type (``DjangoTypeDefinition.publishes_off_key``) reads columns the plan of the
    published target does not name, a multi-table parent's own key among them.
    """
    related = django_field.related_model
    if (
        definition is None
        or related is None
        or not definition.publishes_off_key(django_field.name)
    ):
        return None
    return tuple(column.attname for column in related._meta.concrete_fields)


def _selected_columns(
    python_name: str,
    django_field: FieldMeta | None,
    type_cls: type[DjangoType] | None,
) -> Sequence[str]:
    """Return the columns of its own row a selected field reads (a relation's: its link).

    ``Meta.fields`` need not name the field: Strawberry reads one an interface or the type's
    own annotation declares, with no resolver, off the row by its name, a key's ``attname`` too.
    """
    if django_field is not None:
        return django_field.source_link_attnames if django_field.is_relation else (python_name,)
    if python_name == _RELAY_ID_PYTHON_NAME:
        column = _relay_id_field(type_cls)
        return () if column is None else (column.attname,)
    held = None if type_cls is None else get_object_definition(type_cls)
    published = None if held is None else held.get_field(python_name)
    if type_cls is None or published is None or read_attr(published, "base_resolver") is not None:
        return ()
    columns = model_for(type_cls)._meta.concrete_fields
    return tuple(column.attname for column in columns if column.attname == python_name)


def _asked(selection: FieldSelection) -> tuple[object, ...]:
    """Return the page and the sidecar a connection asks for, with what is asked beneath it.

    Each is fixed by the document and the variables that key a cached plan (spec-033
    Decision 7), so requests that share a plan are answered alike. A field that does not
    declare every page argument is no connection, and the planner reads none of its own.
    """
    passed = python_arguments(selection)
    page: dict[str, object] = {}
    sidecar: object = None
    if passed.keys() >= PAGINATION_KWARGS:
        page = {name: passed[name] for name in PAGINATION_KWARGS if passed[name] is not None}
        if has_connection_sidecar_kwargs(passed):
            read = sidecar_variable_text(selection)
            sidecar = read or connection_sidecar_inputs_from_kwargs(passed)
    below = [_asked(sel) for sel in included_field_selections(selection.selections)]
    return selection.name, page, sidecar, [ask for ask in below if any(ask[1:])]


def _takes_prefetch(
    definition: DjangoTypeDefinition | None,
    hint: OptimizerHint | None,
    target_definition: DjangoTypeDefinition | None,
    django_field: FieldMeta,
    selections: Sequence[ConvertedSelection],
    *,
    back: bool = False,
) -> bool:
    """Whether a relation is planned as a ``Prefetch`` of its own rather than joined.

    A multi-table parent link is, unless the row at hand answers it: ``back`` to the row the
    child was joined from, or a key ``_elides_key`` builds the target from.
    """
    return (
        (hint is not None and hint.force_prefetch)
        or _target_has_custom_get_queryset(target_definition)
        or django_field.is_many_side
        or not (
            django_field.joinable
            or (back and is_source_carried_relation_kind(django_field.relation_kind))
            or _elides_key(definition, django_field, target_definition, selections)
        )
    )


def _elides_key(
    definition: DjangoTypeDefinition | None,
    django_field: FieldMeta,
    target_definition: DjangoTypeDefinition | None,
    selections: Sequence[ConvertedSelection],
) -> bool:
    """Whether the relation is served as a stub built from the key its source row holds.

    Only the generated resolver builds the stub. One the consumer assigned reads the relation, so
    a hint that plans it loads the row whatever is selected. A target key that is a relation is
    asked as one (``pk_is_relation``): its own name holds the relation resolver the framework
    installs rather than an id resolver. ``definition`` is the source row's: the annotation it
    publishes the relation by can send the row as a type whose id the key does not hold, and code
    handed the row (``relation_hands_out_row``) would find only its key.
    """
    if django_field.consumer_assigned or not django_field.fk_id_elision_eligible:
        return False
    if definition is not None and (
        definition.publishes_off_key(django_field.name)
        or definition.relation_hands_out_row(django_field.name)
    ):
        return False
    if target_definition is not None:
        key = target_definition.model._meta.pk
        if target_definition.has_custom_id_resolver_for(key.name, pk_is_relation=key.is_relation):
            return False
    return _selects_only_target_key(selections, django_field, target_definition)


def _walk_selections(
    selections: Sequence[ConvertedSelection],
    model: type[models.Model],
    plan: OptimizationPlan,
    prefix: str = "",
    *,
    info: GraphQLResolveInfo[object] | None,
    runtime_prefixes: tuple[tuple[str, ...], ...],
    lookup_prefix: str = "",
    source_type: type[DjangoType] | None = None,
    row: _Row | None = None,
) -> None:
    """Recursive workhorse: descend one normalized level of the selection tree.

    ``prefix`` and ``lookup_prefix`` both name the ``select_related`` JOIN path
    this level hangs beneath, each in the vocabulary of the ledgers it builds
    (``utils/relations.py::RelationSpelling``). ``prefix`` is the query-name
    spelling Django's ``select_related`` and ``only()`` read: the plan's
    ``select_related``, ``only_fields`` and ``select_path_resolver_keys``.
    ``lookup_prefix`` is the accessor spelling ``prefetch_related`` resolves on
    the instance: every prefetch lookup planned beneath the JOIN, with its
    ``prefetch_path_resolver_keys`` and ``prefetch_path_seals`` entries and a
    hinted ``Prefetch``'s rebase. A reverse relation whose ``related_query_name``
    differs from its accessor spells one JOIN hop two ways.

    ``source_type`` on the root invocation from ``plan_optimizations`` is the
    resolver's actual Strawberry return type, which drives the root
    ``_resolve_field_map`` lookup. Recursive nested calls
    (``_plan_select_relation`` and ``_build_prefetch_child_queryset_from_base``
    below) pass the relation target the parent level resolved, so a relation an
    annotation override publishes as a secondary type plans that type's level.

    ``row`` is the row this level selects when an enclosing level joined it to its own
    (``_joined_rows``). The level is planned once for every path to the row, and a one-to-one
    that leads back to a planned row plans nothing. Under ``plan.rows_apart`` it is planned
    for its own path alone, and shares only the columns the others read of the row.

    Every writer records its columns whatever the operation; whether the plan
    may introduce a projection is ``plan.introduce_projection``, read where the
    plan is applied.
    """
    type_cls, definition, field_map = _resolve_field_map(model, source_type=source_type, row=row)
    hints_map = definition.optimizer_hints if definition is not None else {}
    # TODO(BACKLOG polymorphic_interface_connections - the abstract-return optimizer entry card): supply
    # a registry-only type-condition classifier to ``included_field_selections`` at this planning
    # seam. Design contract: spec-035 Decision 6 (the tri-state classifier and its accept set) and
    # Decision 7 (narrow, do not multi-plan). That card must first build the abstract-return
    # production-entry contract (spec-035 Decision 6); until it exists no abstract root field
    # reaches this walker, so the classifier has nothing to narrow.
    # Pseudocode: accept the planning type's GraphQL name plus declared and
    # MRO-inherited interface names; skip known sibling concrete types; recurse
    # fragments-only for unknown composite/union names; never accept the model
    # primary type merely because the Django model matches. The classifier must
    # not call into graphql-core schema introspection.
    around = plan.rows_apart
    if row is None and any(meta.one_to_one for meta in field_map.values()):
        row = _joined_rows(_Row(model, type_cls), selections, runtime_prefixes, info)
    plan.rows_apart = around or (row is not None and row.apart)
    merged = _merge_aliased_selections(
        included_field_selections(selections) if row is None or plan.rows_apart else row.reads,
    )
    relation_connections = {} if definition is None else definition.relation_connections
    # On a ``relay.Node`` type the GlobalID is the field ``relay.Node`` declares, selected
    # under whatever name the executing schema's converter publishes for it and matched
    # by the Python name it was declared under, never a model field named ``id``: when
    # the id is read from a column it projects that column whatever the field map holds
    # (spec-015 Decision 7); an id no column holds resolves through the field map under
    # the name ``relay.Node`` declares the field as, like any selection.
    relay_id_field = _relay_id_field(type_cls)
    for sel in merged:
        python_name = selection_python_name(sel)
        if python_name == _RELAY_ID_PYTHON_NAME:
            if relay_id_field is not None:
                append_unique(plan.only_fields, f"{prefix}{relay_id_field.attname}")
                continue
            python_name = _RELAY_ID_DECLARED_NAME
        if python_name is None:
            continue
        # Resolve generated connection names against the active definition before
        # visiting model fields (spec-033 Decision 3). A supplied concrete return
        # type owns the entry-level metadata, and a recursive level the type its
        # parent publishes the relation as.
        relation_field_name = relation_connections.get(python_name)
        if relation_field_name is not None:
            _plan_connection_relation(
                sel,
                definition,
                relation_field_name=relation_field_name,
                field_map=field_map,
                plan=plan,
                prefix=prefix,
                lookup_prefix=lookup_prefix,
                info=info,
                runtime_prefixes=runtime_prefixes,
                type_cls=type_cls,
                model=model,
            )
            continue
        django_field = field_map.get(python_name)
        if django_field is None:
            # Neither namespace matched: a name that is no column of the row plans nothing.
            read = _selected_columns(python_name, None, type_cls)
            append_unique_many(plan.only_fields, [f"{prefix}{column}" for column in read])
            continue
        django_name = python_name
        if not django_field.is_relation:
            append_unique(plan.only_fields, f"{prefix}{django_name}")
            continue

        # Consumer-assigned relation fields leave traversal to their own resolver
        # when no hint is declared. Keep the source link columns for that read.
        # Skipping speculative prefetch also keeps the unplanned subtree out of
        # resolver accounting. An explicit OptimizerHint() enters ordinary
        # cardinality dispatch with no fetch or strategy override.
        if django_field.consumer_assigned and hints_map.get(django_name) is None:
            _record_relation_carriers(plan, django_field, prefix)
            continue

        full_path = f"{prefix}{django_name}"
        runtime_paths, resolver_identities = _resolver_identities_for(
            sel,
            django_name,
            type_cls,
            runtime_prefixes,
        )
        target_definition = _resolve_relation_target(definition, django_name, django_field)

        hint = hints_map.get(django_name)
        if hint is not None and _apply_hint(
            hint,
            django_field=django_field,
            django_name=django_name,
            type_cls=type_cls,
            target_definition=target_definition,
            plan=plan,
            prefix=prefix,
            lookup_prefix=lookup_prefix,
            info=info,
            resolver_identities=resolver_identities,
        ):
            continue

        beyond = None if row is None else row.beyond.get(django_name)
        back = row is not None and beyond is not None and beyond is row.source
        if back and not plan.rows_apart:
            # The way back: ``row.source`` is planned with what is selected here. Its mark
            # (``utils/_queryset_private.py::mark_scoped``) serves it as a hooked type.
            _record_relation_carriers(plan, django_field, prefix)
            append_unique_many(plan.planned_resolver_keys, resolver_identities)
        elif _takes_prefetch(
            definition,
            hint,
            target_definition,
            django_field,
            sel.selections,
            back=back,
        ):
            _plan_prefetch_relation(
                sel,
                django_field,
                target_definition,
                plan,
                prefix,
                info,
                runtime_paths,
                resolver_identities,
                definition=definition,
                lookup_prefix=lookup_prefix,
                model=model,
                row=beyond,
            )
        else:
            _plan_select_relation(
                sel,
                django_field,
                target_definition,
                plan,
                prefix,
                full_path,
                info,
                runtime_paths,
                resolver_identities,
                definition=definition,
                lookup_prefix=lookup_prefix,
                model=model,
                row=beyond,
            )
    if row is not None:
        # Loading a deferred column, Django drops the row a primary key leads to, and the one
        # read in its place is picked anew: such a row stays as its path selects it. So does one
        # a multi-table child is joined from, since the child takes its columns, if the plan came
        # with ``rows_apart``: its rows may be ones no hook let through.
        dropped = {key.name for key in model._meta.pk_fields}
        if around:
            children = (name for name, beyond in row.beyond.items() if beyond.linked)
            dropped.update(name for name in children if f"{prefix}{name}" in plan.select_related)
        if model is row.model and dropped.isdisjoint(row.hooks | row.hints):
            every = [column.attname for column in model._meta.concrete_fields]
            # A child's root row, read back as ``model``'s, defers this key unless it is named.
            keys = [key.attname for key in model._meta.pk_fields]
            columns = every if row.whole else [*row.columns, *keys]
            append_unique_many(plan.only_fields, [f"{prefix}{name}" for name in columns])
    plan.rows_apart = around


def _plan_select_relation(
    sel: FieldSelection,
    django_field: FieldMeta,
    target_definition: DjangoTypeDefinition | None,
    plan: OptimizationPlan,
    prefix: str,
    full_path: str,
    info: GraphQLResolveInfo[object] | None,
    runtime_paths: tuple[tuple[str, ...], ...],
    resolver_identities: tuple[str, ...],
    *,
    definition: DjangoTypeDefinition | None,
    lookup_prefix: str,
    model: type[models.Model],
    row: _Row | None = None,
) -> None:
    """Plan a same-query single-valued relation traversal.

    ``full_path`` (field-name vocabulary) is correct here: Django's
    ``select_related`` and ``only()`` resolve QUERY paths. A reverse one-to-one
    is joined under its query name (``FieldMeta.name``) but reached on the
    instance through its accessor (``FieldMeta.accessor_name``), and the two
    differ for a relation declared without ``related_name`` or with a
    ``related_query_name`` of its own; the child level therefore carries the
    JOIN in both spellings, the accessor one for every prefetch lookup planned
    beneath it (``_walk_selections``).
    """
    # The carrier append MUST run before the FK-id elision check below: the
    # elided relation resolves to a pk-only stub built from ``obj.<fk>_id``, so
    # dropping the FK column on that path reintroduces the N+1.
    _record_relation_carriers(plan, django_field, prefix)
    append_unique_many(plan.planned_resolver_keys, resolver_identities)
    # Both outcomes below serve the relation without a prefetch, so a consumer
    # ``Prefetch`` that takes this path over withdraws these keys with them.
    record_path_resolver_keys(plan.select_path_resolver_keys, full_path, resolver_identities)
    if _elides_key(definition, django_field, target_definition, sel.selections):
        append_unique_many(plan.fk_id_elisions, resolver_identities)
        return
    append_unique(plan.select_related, full_path)
    if django_field.related_model is not None:
        child_prefix = f"{full_path}__"
        _walk_selections(
            sel.selections,
            django_field.related_model,
            plan,
            prefix=child_prefix,
            info=info,
            runtime_prefixes=runtime_paths,
            lookup_prefix=f"{lookup_prefix}{instance_accessor(django_field)}__",
            source_type=None if target_definition is None else target_definition.origin,
            row=row,
        )
        every = _columns_off_plan(definition, django_field) or ()
        append_unique_many(plan.only_fields, [f"{child_prefix}{column}" for column in every])
        if is_source_carried_relation_kind(django_field.relation_kind):
            return
        read = [
            f.removeprefix(child_prefix) for f in plan.only_fields if f.startswith(child_prefix)
        ]
        if issubclass(django_field.related_model, model):
            # A multi-table child joined from its parent row: Django reads the columns both hold
            # off that row alone (``SQLCompiler.get_default_columns``), so it loads them too.
            held = {n for f in model._meta.concrete_fields for n in (f.name, f.attname)}
            append_unique_many(plan.only_fields, [f"{prefix}{n}" for n in read if n in held])
        # A reverse one-to-one JOIN (an MTI parent link included) has no column
        # on this row, so a selection that reads no column of the related row
        # (``__typename`` only, say) leaves nothing projected under the path:
        # Django's select mask then reads it as deferred and refuses the JOIN
        # (``cannot be both deferred and traversed using select_related``). The
        # target pk is the narrowest column that keeps it valid. A join carried by
        # this row (a forward relation's FK column, recorded above) needs no floor.
        if not read:
            append_unique(
                plan.only_fields,
                f"{child_prefix}{django_field.related_model._meta.pk.attname}",
            )


def _plan_prefetch_relation(
    sel: FieldSelection,
    django_field: FieldMeta,
    target_definition: DjangoTypeDefinition | None,
    plan: OptimizationPlan,
    prefix: str,
    info: GraphQLResolveInfo[object] | None,
    runtime_paths: tuple[tuple[str, ...], ...],
    resolver_identities: tuple[str, ...],
    *,
    definition: DjangoTypeDefinition | None,
    lookup_prefix: str,
    model: type[models.Model],
    row: _Row | None = None,
) -> None:
    """Plan a queryset-boundary relation traversal with optional child optimization.

    The prefetch LOOKUP is spelled in accessors throughout: ``lookup_prefix``
    (the JOINs above, ``_walk_selections``) plus the relation's instance
    accessor (``django_strawberry_framework/utils/relations.py::instance_accessor``),
    not ``field.name``. Django's ``prefetch_related`` resolves lookups via
    ``getattr`` on the instance, and for a reverse relation without
    ``related_name`` the field name is the related QUERY name (``"book"``)
    while the accessor is ``"book_set"``; a query name in any hop fails with
    ``AttributeError: ... invalid parameter to prefetch_related()``. Resolver
    identities stay in field-name vocabulary; the lookup string Django consumes
    and the ledgers keyed by it use the accessor.
    """
    _record_relation_carriers(plan, django_field, prefix)
    if not django_field.prefetchable:
        # Left to the per-parent read, and so to strictness, as a ``SKIP`` hint is.
        return
    lookup_path = f"{lookup_prefix}{instance_accessor(django_field)}"
    has_custom_get_queryset = _target_has_custom_get_queryset(target_definition)
    if has_custom_get_queryset or (
        django_field.related_model is not None
        and manager_answers_per_request(django_field.related_model)
    ):
        plan.cacheable = False
    if django_field.related_model is None:
        append_unique_many(plan.planned_resolver_keys, resolver_identities)
        record_path_resolver_keys(
            plan.prefetch_path_resolver_keys,
            lookup_path,
            resolver_identities,
        )
        append_unique(plan.prefetch_related, lookup_path)
        return
    base_queryset = None if row is None else row.base
    if base_queryset is None:
        base_queryset = _build_child_queryset(
            django_field,
            info,
            target_definition=target_definition,
        )
    if target_definition is not None and base_queryset.query.where.contains_over_clause:
        # One batch would rank its parents' rows together: the per-parent read refuses them.
        return
    append_unique_many(plan.planned_resolver_keys, resolver_identities)

    # Snapshot before the child absorb so nested PLANNED keys that land on
    # the parent are attributed to THIS prefetch lookup (queryset diffing's
    # consumer-wins drop must strip them with the dropped Prefetch, so strictness re-sees the
    # now-lazy relation). Nested FK-id elisions are deliberately NOT recorded
    # here: an elision reads a column already on the parent row (``obj.<fk>_id``)
    # and adds no query whether or not this prefetch survives, so it must
    # never be stripped.
    prior_planned = frozenset(plan.planned_resolver_keys)
    relation_field = model._meta.get_field(django_field.name)
    child_queryset = _build_prefetch_child_queryset_from_base(
        sel,
        relation_field,
        plan,
        info,
        runtime_paths,
        base_queryset=base_queryset,
        target_definition=target_definition,
        lookup_path=lookup_path if relation_field.one_to_one else None,
        row=row,
        attach_columns=_columns_off_plan(definition, django_field),
    )
    nested_keys = tuple(k for k in plan.planned_resolver_keys if k not in prior_planned)
    record_path_resolver_keys(
        plan.prefetch_path_resolver_keys,
        lookup_path,
        (*resolver_identities, *nested_keys),
    )
    if has_custom_get_queryset:
        _record_prefetch_seal(
            plan,
            lookup_path,
            django_field,
            target_definition,
            resolver_identities,
        )
    append_prefetch_unique(plan.prefetch_related, Prefetch(lookup_path, queryset=child_queryset))


def _record_prefetch_seal(
    plan: OptimizationPlan,
    lookup_path: str,
    django_field: FieldMeta,
    target_definition: DjangoTypeDefinition | None,
    resolver_identities: tuple[str, ...],
) -> None:
    """Record how a consumer queryset on ``lookup_path`` is scoped by the target's hook.

    The seal is ``_build_child_queryset`` seeded with the consumer's queryset, the
    move ``_scoped_hint_prefetch`` makes for a hinted ``Prefetch``: the consumer
    chooses how the relation is fetched, the hook which rows the target type
    admits. It binds only the relation's static field and target metadata; the
    reconciliation hands it the request's resolve info
    (``plans.py::diff_plan_for_queryset``).
    """
    _ = plan.prefetch_path_seals.setdefault(
        lookup_path,
        PrefetchSeal(
            own_keys=resolver_identities,
            model=django_field.related_model,
            seal=lambda seed, info: _build_child_queryset(
                django_field,
                info,
                target_definition=target_definition,
                seed=seed,
            ),
        ),
    )


def _record_relation_carriers(
    plan: OptimizationPlan,
    django_field: FieldMeta,
    prefix: str,
) -> None:
    """Keep the source-row link columns of a relation the selection touches loaded.

    Every relation a selection reaches is traversed at resolve time, planned or
    not: a planned one by Django's JOIN or prefetch attach, an unplanned one (a
    ``SKIP`` hint, a consumer-assigned resolver) by the per-row access the plan
    leaves to the resolver. Each read ``FieldMeta.source_link_attnames`` on the
    source row, and a projected row that defers them pays a second query per row
    before the relation's own. So the carriers are recorded for every traversal
    while ``planned_resolver_keys`` stay with the planned ones only, keeping an
    unplanned relation strictness-visible.
    """
    append_unique_many(
        plan.only_fields,
        [f"{prefix}{attname}" for attname in django_field.source_link_attnames],
    )


def _build_prefetch_child_queryset_from_base(
    sel: FieldSelection,
    relation_field: ModelField,
    parent_plan: OptimizationPlan,
    info: GraphQLResolveInfo[object] | None,
    runtime_paths: tuple[tuple[str, ...], ...],
    *,
    base_queryset: QuerySet[models.Model],
    target_definition: DjangoTypeDefinition | None,
    lookup_path: str | None = None,
    row: _Row | None = None,
    attach_columns: tuple[str, ...] | None = None,
) -> QuerySet[models.Model]:
    """Apply the child optimization plan to an already-built base queryset.

    This is the queryset-boundary abstraction: the visibility/default-manager
    base queryset is built once by the caller, then every child-plan writer
    operates on that single value. Nested connections classify that base before
    this helper runs so unsafe manager or hook shapes fall back before
    projection or window planning can touch them. ``target_definition`` is the
    relation target the caller resolved, whose field map and hints plan the
    child level. ``lookup_path``, the child's lookup on the parent plan, moves the child's
    ``hinted_below`` lookups to the parent (``plans.py::OptimizationPlan``). Only a
    one-to-one passes it: Django points those rows back at the parent rows whatever they
    loaded. Any other child keeps its lookups, which then load whole rows of their own.
    """
    above = None if lookup_path is None else parent_plan.supplied
    child_plan = OptimizationPlan(
        introduce_projection=parent_plan.introduce_projection,
        window_fetches=parent_plan.window_fetches,
        strategy=parent_plan.strategy,
        rows_apart=parent_plan.rows_apart or lookups_fill_rows(base_queryset),
        supplied=supplied_rows(
            base_queryset,
            above and (lambda path: above(f"{lookup_path}{LOOKUP_SEP}{path}")),
        ),
    )
    _walk_selections(
        sel.selections,
        require(relation_field.related_model, is_model_class),
        child_plan,
        prefix="",
        info=info,
        runtime_prefixes=runtime_paths,
        source_type=None if target_definition is None else target_definition.origin,
        row=row,
    )
    _ensure_connector_only_fields(
        child_plan,
        relation_field,
        base_queryset=base_queryset,
        attach_columns=attach_columns,
    )
    # The base is a consumer queryset too (the target type's hook, its default
    # manager), reconciled exactly as the root reconciles the resolver's: a
    # generated ``Prefetch`` never collides with a lookup the hook added
    # (Django's "lookup was already seen with a different queryset"), a
    # ``Prefetch(queryset=...)`` the hook added keeps the rows of its path over
    # a planned JOIN or elision, or is sealed through its own target type's
    # hook, a consumer-wins drop strips its resolver keys before the parent
    # absorbs them, and ``apply`` writes the union of the hook's projection and
    # the child selection's.
    child_plan, base_queryset = diff_plan_for_queryset(child_plan, base_queryset, info=info)
    # Absorb the ACCEPTED child plan
    # (``optimizer/plans.py::OptimizationPlan.merge_metadata_from``): a non-cacheable
    # child must poison the parent's cacheability or the plan cache could serve one
    # request's child queryset to the next.
    parent_plan.merge_metadata_from(child_plan)
    if lookup_path is not None and child_plan.hinted_below:
        kept: list[PrefetchLookup] = []
        for entry in child_plan.prefetch_related:
            if isinstance(entry, str) or entry.prefetch_to not in child_plan.hinted_below:
                kept.append(entry)
                continue
            base_queryset = _release_select_related_to_prefetches(base_queryset, [entry])
            moved = _respelled_prefetch(
                entry,
                f"{lookup_path}{LOOKUP_SEP}{entry.prefetch_through}",
            )
            append_prefetch_unique(parent_plan.prefetch_related, moved)
            append_unique(parent_plan.hinted_below, moved.prefetch_to)
        child_plan = replace(child_plan, prefetch_related=kept)
    return child_plan.apply(base_queryset)


def _apply_hint(
    hint: OptimizerHint,
    *,
    django_field: FieldMeta,
    django_name: str,
    type_cls: type[DjangoType] | None,
    target_definition: DjangoTypeDefinition | None,
    plan: OptimizationPlan,
    prefix: str,
    lookup_prefix: str,
    info: GraphQLResolveInfo[object] | None,
    resolver_identities: tuple[str, ...],
) -> bool:
    """Apply a Meta-level ``OptimizerHint`` to ``plan``; return ``True`` when handled.

    Plans the ``SKIP`` and ``prefetch_obj`` shapes (returns ``True``) and
    refuses ``force_select`` on a many-side relation. Every other hint returns
    ``False`` to the caller's cardinality dispatch, which reads
    ``force_prefetch`` itself; a ``force_select`` on a single relation selects
    there unless the target's custom ``get_queryset`` or a JOIN Django misreads
    (``FieldMeta.joinable``) downgrades it. An empty ``OptimizerHint()`` enters ordinary
    cardinality dispatch with no override. ``OptimizerHint.__post_init__`` already
    rejects conflicting flag combinations, so the priority order is documentation,
    not collision arbitration.

    A relation whose resolver the consumer supplied (``FieldMeta.consumer_assigned``) is the
    one shape allowed to hint a ``Prefetch(..., to_attr=...)``, because only the
    consumer's own resolver can honor the attribute contract.
    """
    if hint_is_skip(hint):
        # Unplanned: no Prefetch, no JOIN, no resolver keys. The parent row still
        # carries the link columns the per-row access reads.
        _record_relation_carriers(plan, django_field, prefix)
        return True
    if hint.prefetch_obj is not None:
        hinted_to_attr = hint.prefetch_obj.to_attr
        if hinted_to_attr and not django_field.consumer_assigned:
            # Django lands ``to_attr`` rows on that attribute instead of its
            # prefetch cache (``_prefetched_objects_cache``) - which is what the
            # GENERATED relation resolver reads. Accepting the hint
            # would record the relation as planned (silencing strictness)
            # while every row still lazy-loads. Only a consumer-assigned
            # resolver can consume the attribute, so anything else fails
            # loud at plan time with the fix spelled out.
            raise ConfigurationError(
                f"OptimizerHint.prefetch(Prefetch(..., to_attr={hinted_to_attr!r})) on "
                f"{introspection.name(type_cls)}.{django_name}: the generated relation resolver "
                "reads Django's prefetch cache (_prefetched_objects_cache) and would "
                "ignore rows landed on the to_attr (per-row lazy loads behind a plan strictness "
                "trusts). Drop to_attr from the hinted Prefetch, or assign your own "
                "resolver for the field (consumer-assigned relations may hint with "
                "to_attr because their resolver owns the attribute contract).",
            )
        # Validate the consumer-supplied Prefetch BEFORE mutating ``plan``:
        # ``_prefetch_hint_for_path`` may raise ``ConfigurationError`` for
        # a lookup that does not target the hinted relation. Recording the
        # resolver identity / non-cacheable flip before validation would
        # leave the plan with phantom connector columns and resolver keys
        # for a relation that was never actually planned, which any future
        # caller catching ``ConfigurationError`` at this layer would
        # consume. Compute the planned Prefetch first, mutate only on
        # success, from a copy: ``Meta`` keeps the hint for every request.
        relation_path = f"{lookup_prefix}{instance_accessor(django_field)}"
        planned_prefetch, *below = _scoped_hint_prefetch(
            _prefetch_hint_for_path(
                *unshared_lookups((hint.prefetch_obj,)),
                django_name=django_name,
                accessor=instance_accessor(django_field),
                full_path=relation_path,
                type_name=introspection.name(type_cls),
            ),
            relation_path=relation_path,
            django_field=django_field,
            django_name=django_name,
            type_name=introspection.name(type_cls),
            target_definition=target_definition,
            info=info,
        )
        _record_relation_carriers(plan, django_field, prefix)
        append_unique_many(plan.planned_resolver_keys, resolver_identities)
        # Consumer-supplied Prefetch objects commonly close over a queryset
        # built with request- or user-scoped filters; matching the
        # has_custom_get_queryset discipline in _plan_prefetch_relation, mark
        # the plan non-cacheable so the plan cache cannot serve one
        # request's queryset to the next.
        plan.cacheable = False
        # Queryset-diffing coupling: attribute the relation's resolver keys to the planned
        # lookup so a later consumer-wins drop strips them from strictness.
        hinted_lookup = planned_prefetch.prefetch_to or planned_prefetch.prefetch_through
        record_path_resolver_keys(
            plan.prefetch_path_resolver_keys,
            hinted_lookup,
            resolver_identities,
        )
        # A consumer ``Prefetch`` that wins on this path is sealed through the
        # target's hook only when the generated resolver reads the relation
        # itself: a consumer-assigned resolver owns its rows (and may read a
        # ``to_attr`` or a deeper lookup), so its winner stays as written.
        if (
            _target_has_custom_get_queryset(target_definition)
            and not django_field.consumer_assigned
            and hinted_lookup == relation_path
        ):
            _record_prefetch_seal(
                plan,
                hinted_lookup,
                django_field,
                target_definition,
                resolver_identities,
            )
        for entry in (planned_prefetch, *below):
            append_prefetch_unique(plan.prefetch_related, entry)
            if entry.prefetch_through != relation_path:
                append_unique(plan.hinted_below, entry.prefetch_to)
        return True
    if hint.force_select and django_field.is_many_side:
        raise ConfigurationError(
            f"OptimizerHint.select_related() on {introspection.name(type_cls)}.{django_name}: "
            f"Django requires prefetch_related for {django_field.relation_kind} relations; "
            "use OptimizerHint.prefetch_related() or OptimizerHint.prefetch(obj) instead.",
        )
    return False


def _scoped_hint_prefetch(
    prefetch: _PrefetchAny,
    *,
    relation_path: str,
    django_field: FieldMeta,
    django_name: str,
    type_name: str,
    target_definition: DjangoTypeDefinition | None,
    info: GraphQLResolveInfo[object] | None,
) -> tuple[_PrefetchAny, ...]:
    """Return the entries planning a hint, its relation's rows held to the target's visibility.

    ``prefetch`` is spelled from the plan's root (``_prefetch_hint_for_path``) and
    ``relation_path`` is the hinted relation's own lookup. A target whose type
    overrides ``get_queryset`` gets its hook over the relation's rows through the same
    sealed child builder a generated ``Prefetch`` uses (``_build_child_queryset``), so
    the relation's resolver keys, which the hint records as optimizer-planned, are as
    scoped as a planned relation's. The hook narrows the queryset of the relation it
    belongs to:

    - a lookup naming the relation itself carries that queryset. The seal also serves a
      combined one as its primary-key set and fails a sliced or windowed one closed,
      because the hook narrows what it is handed; a ``DISTINCT ON`` the hint carries is served;
    - a lookup below the relation carries the rows of its last hop, another relation's.
      The relation's own rows are the generated ones, planned as an entry ahead of the
      hinted lookup, which is reconciled with the hook's own lookups like a planned
      child (``plans.py::diff_plan_for_queryset``) and left out where those win. No
      resolver key is recorded for a relation below, so its generated resolver reads it
      through its own type's hook.

    A hinted queryset no hook narrows here is kept as given, rewritten only when it is
    combined: Django's reverse-FK prefetch adds the parent-batch predicate to the child
    queryset with ``query.add_q()``, which the combinator compiler drops, so a
    hinted ``Prefetch(..., queryset=<union>)`` would scan the whole table and then
    fail on the unmatched rows. It therefore takes the same
    rewrite a sealed ``get_queryset`` result takes
    (``utils/querysets.py::_pk_membership_query_or_defect``), keeping its
    database alias, routing hints and nested prefetches, and a combinator the
    rewrite would serve different rows for fails at plan time.
    """
    hooked = _target_has_custom_get_queryset(target_definition)
    lookup = prefetch.prefetch_through
    if hooked and lookup == relation_path:
        scoped = _build_child_queryset(
            django_field,
            info,
            target_definition=target_definition,
            seed=prefetch.queryset,
        )
        return (Prefetch(lookup, queryset=scoped, to_attr=prefetch.to_attr),)
    inner = prefetch.queryset
    if inner is not None and inner.query.combinator:
        rewritten = _pk_membership_query_or_defect(inner.query, inner.model)
        if rewritten[1] is not None:
            detail = rewritten[1][1]
            raise ConfigurationError(
                f"OptimizerHint.prefetch(obj) on {type_name}.{django_name}: the hinted "
                f"Prefetch queryset is combined ({detail}); "
                + _COMBINED_WHAT.format(model=introspection.name(inner.model), detail=detail),
            )
        served = inner.all()
        served.query = rewritten[0]
        prefetch = Prefetch(lookup, queryset=served, to_attr=prefetch.to_attr)
    if not hooked:
        return (prefetch,)
    below = _respelled_prefetch(prefetch, lookup.removeprefix(f"{relation_path}{LOOKUP_SEP}"))
    child_plan, relation_rows = diff_plan_for_queryset(
        OptimizationPlan(prefetch_related=(below,)),
        _build_child_queryset(django_field, info, target_definition=target_definition),
        info=info,
    )
    if not child_plan.prefetch_related:
        return (Prefetch(relation_path, queryset=relation_rows),)
    relation_rows = _release_select_related_to_prefetches(relation_rows, [below])
    return Prefetch(relation_path, queryset=relation_rows), prefetch


def _respelled_prefetch(prefetch: _PrefetchAny, lookup: str) -> _PrefetchAny:
    """Return a copy of ``prefetch`` that traverses ``lookup``.

    A copy, as Django rebases a nested ``Prefetch`` (``prefetch_one_level`` copies it
    before prefixing its paths), so a ``Prefetch`` subclass keeps its class and state, a
    ``GenericPrefetch``'s per-model querysets included. ``Prefetch`` itself derives the
    two paths from the lookup and the attachment attribute.
    """
    paths = Prefetch(lookup, to_attr=prefetch.to_attr)
    respelled = copy.copy(prefetch)
    respelled.prefetch_through, respelled.prefetch_to = paths.prefetch_through, paths.prefetch_to
    return respelled


def _prefetch_hint_for_path(
    prefetch: _PrefetchAny,
    *,
    django_name: str,
    accessor: str,
    full_path: str,
    type_name: str,
) -> _PrefetchAny:
    """Keep a rooted hint or rebase its relative lookup onto the accessor path.

    Accept a relative prefix by accessor or query name. Preserve any descendant
    segments and the rest of the supplied object (``_respelled_prefetch``).
    """
    lookup = prefetch.prefetch_through or ""
    if lookup == full_path or lookup.startswith(f"{full_path}__"):
        return prefetch
    for spelled in dict.fromkeys((accessor, django_name)):
        if lookup == spelled or lookup.startswith(f"{spelled}__"):
            return _respelled_prefetch(prefetch, f"{full_path}{lookup.removeprefix(spelled)}")
    raise ConfigurationError(
        f"OptimizerHint.prefetch(obj) lookup on {type_name}.{django_name} "
        f"must target the hinted relation {django_name!r}; got {lookup!r}.",
    )


def _selected_scalar_names(
    selections: Sequence[ConvertedSelection],
    model: type[models.Model] | None,
    target: DjangoTypeDefinition | None,
) -> set[str] | None:
    """Return the ``attname`` of each selected column, or ``None`` when elision is unsafe.

    Each selection resolves by the Python name the schema published its field
    from, on ``target``, the type the relation is published as, and counts as the column
    it reads (``_selected_columns``), whether or not ``Meta.fields`` lists it: a GlobalID as
    the column its id is read from, so it equals the target key exactly when it reads the key.
    A field that reads no column is refused, and so is one with permission classes or
    extensions, which are handed the row and would find only its key.
    """
    if model is None:
        return None
    type_cls, _definition, field_map = _resolve_field_map(
        model,
        source_type=None if target is None else target.origin,
    )
    # TODO(BACKLOG polymorphic_interface_connections - the abstract-return optimizer entry card): audit
    # this FK-id-elision helper as the walker's second ``included_field_selections`` consumer. This
    # is a requirement spec-035 Decision 6 sets that card, and it is unreachable until the same
    # card builds the abstract-return production-entry contract.
    # Pseudocode: either share the same type-condition classifier used by
    # ``_walk_selections`` or prove the helper only receives concretely typed
    # relation child selections where sibling fragments are GraphQL-invalid.
    #
    # No ``_merge_aliased_selections`` here (unlike ``_walk_selections``): this
    # helper only builds a SET of scalar field names, and merging aliased
    # duplicates before set insertion cannot change that set - two aliases of one
    # field collapse to a single name either way, and merging never turns a
    # scalar into a relation. Skipping the merge avoids a redundant second pass
    # over the same child selections the caller re-walks when elision does not
    # fire (the common case: any non-pk scalar selected).
    held = None if type_cls is None else get_object_definition(type_cls)
    scalar_names: set[str] = set()
    for sel in included_field_selections(selections):
        python_name = selection_python_name(sel)
        if python_name is None:
            return None
        django_field = field_map.get(python_name)
        published = None if held is None else held.get_field(python_name)
        if (django_field is not None and django_field.is_relation) or (
            published is not None and has_guards(published)
        ):
            return None
        columns = _selected_columns(python_name, django_field, type_cls)
        if not columns:
            return None
        scalar_names.update(columns)
    return scalar_names


def _selects_only_target_key(
    selections: Sequence[ConvertedSelection],
    django_field: FieldMeta,
    target: DjangoTypeDefinition | None,
) -> bool:
    """Return whether ``selections`` below a relation read its target key and nothing else."""
    names = _selected_scalar_names(selections, django_field.related_model, target)
    return names == {django_field.target_pk_attname}


def field_node_is_key_only(
    info: GraphQLResolveInfo[object] | None,
    django_field: FieldMeta,
    target: DjangoTypeDefinition | None,
) -> bool:
    """Return whether the relation ``info`` resolves selects its target key and nothing else.

    A resolver key carries the response path without the type each segment ran on,
    so an elision one concrete branch of an abstract field published is read by
    every sibling branch under that path. The forward resolver asks here whether
    its own field nodes would elide, by the rule the plan elided on
    (``_selects_only_target_key``). A relation in a validated document always
    carries a selection set; a resolver called directly, with none, keeps the stub.
    So does a node whose every selection a directive leaves out: it reads nothing of
    the row, while another path that shares its plan (``_joined_rows``) reads the key.
    """
    if info is None or all(node.selection_set is None for node in info.field_nodes):
        return True
    relation = ast_to_converted_selections(info, info.field_nodes)
    children = included_field_selections([child for node in relation for child in node.selections])
    return not children or _selects_only_target_key(children, django_field, target)


def field_node_reads_deferred_column(
    info: GraphQLResolveInfo[object] | None,
    row: models.Model,
    target: DjangoTypeDefinition | None,
) -> bool:
    """Return whether the relation ``info`` resolves selects a column ``row`` has deferred.

    Each one loads for ``row`` alone as its field resolves. ``target`` is the type the
    relation is published as: a field whose resolver the consumer assigned reads what it
    likes, and a relation below answers for its own read.
    """
    deferred = row.get_deferred_fields()
    if info is None or not deferred:
        return False
    type_cls, _definition, field_map = _resolve_field_map(
        type(row),
        source_type=None if target is None else target.origin,
    )
    relation = ast_to_converted_selections(info, info.field_nodes)
    children = included_field_selections([child for node in relation for child in node.selections])
    for sel in children:
        name = selection_python_name(sel)
        django_field = None if name is None else field_map.get(name)
        if name is None or (
            django_field and (django_field.is_relation or django_field.consumer_assigned)
        ):
            continue
        if not deferred.isdisjoint(_selected_columns(name, django_field, type_cls)):
            return True
    return False


def _ensure_connector_only_fields(
    plan: OptimizationPlan,
    parent_field: ModelField,
    *,
    base_queryset: QuerySet[models.Model],
    attach_columns: tuple[str, ...] | None = None,
) -> None:
    """Inject columns Django needs to attach prefetched rows to parents.

    Uses ``RelationJoinDescriptor.prefetch_attach_columns`` so a
    ``GenericRelation`` list prefetch (and every nested-connection child plan
    that shares this writer) loads both the ``object_id`` connector and the
    ``content_type_id`` morph half of Django's attach key - the same completeness
    ``_project_scalar_only_window`` already applied for scalar-only windows.

    The columns are recorded whenever the child rows will be projected: the child
    plan reads a column of its own, or ``base_queryset`` (the target type's hook
    or default manager) already carries an ``.only()`` / ``.defer()``, which a
    selection reading no column (``{ items { __typename } }``) would otherwise
    leave deferring the connector, so the attach would load it once per row. A
    plan reading no column over an unprojected base records nothing and the child
    rows load whole. Connections supply the planner's attach columns, even
    when empty, and a relation sent as a type its level is not planned as every column
    (``_columns_off_plan``). Other prefetches classify the relation here only if projected.
    """
    if not plan.only_fields and _consumer_projection(base_queryset) is None:
        return
    if attach_columns is None:
        attach_columns = classify_relation_join(parent_field).prefetch_attach_columns
    append_unique_many(plan.only_fields, attach_columns)


class _MergedSelection(SimpleNamespace):
    """Selections for one GraphQL field, with ordered response keys and their payloads."""

    selections: list[ConvertedSelection]
    _optimizer_response_key_arguments: dict[str, Mapping[str, object]]
    _optimizer_response_key_sidecar_texts: dict[str, str | None]
    _optimizer_response_key_argument_conflict: bool
    _optimizer_response_key_compares_variables: bool


def _merge_aliased_selections(selections: Sequence[FieldSelection]) -> Sequence[FieldSelection]:
    """Merge same-field selections while preserving all represented response keys.

    The walker passes fragment-inlined field selections here
    (``included_field_selections``), so duplicate relation branches are
    combined before planning.

    Fast path: when no two selections share an exact GraphQL field name (the
    overwhelmingly common query shape - each field selected once), there is
    nothing to merge, so the input list is returned unchanged instead of
    rebuilding it into per-selection ``SimpleNamespace`` clones. Downstream
    readers (``response_keys`` / ``_selection_runtime_prefixes`` /
    ``_aliased_arguments_diverge``) all ``getattr``-default the ``_optimizer_*``
    markers a raw selection lacks, so the passthrough is shape-compatible.
    """
    if len({sel.name for sel in selections}) == len(selections):
        return selections
    seen: dict[str, _MergedSelection] = {}
    result: list[FieldSelection] = []
    for sel in selections:
        key = sel.name
        if key in seen:
            merged = seen[key]
            merged.selections.extend(sel.selections)
            key_name = response_key(sel)
            # The first-seen branch below built this as a list of response keys.
            merged_keys = require(read_attr(merged, RESPONSE_KEYS_ATTR), is_list)
            if key_name not in merged_keys:
                merged_keys.append(key_name)
            _merge_runtime_prefixes(merged, sel)
            # Matching aliases offer one shared window candidate. Divergent keys
            # offer separate candidates, with a separate attachment for each
            # accepted window. Conflicting payloads on one key take the per-parent
            # path (spec-033 Decision 6). The first occurrence supplies the merged
            # argument views. The per-key map lets the planner compare aliases.
            _record_response_key_arguments(merged, sel, key_name)
        else:
            key_name = response_key(sel)
            merged = _MergedSelection(
                name=sel.name,
                alias=getattr(sel, "alias", None),
                directives=getattr(sel, "directives", None) or {},
                arguments=getattr(sel, "arguments", None) or {},
                selections=list(getattr(sel, "selections", None) or []),
                **{
                    RESPONSE_KEYS_ATTR: [key_name],
                    RUNTIME_PREFIXES_ATTR: _selection_runtime_prefixes(sel),
                    PYTHON_NAME_ATTR: selection_python_name(sel),
                    PYTHON_ARGUMENTS_ATTR: python_arguments(sel),
                    # Per-response-key argument payloads (spec-033 Decision 6), by
                    # Python name; see the merge branch above and
                    # ``_aliased_arguments_diverge``.
                    RESPONSE_KEY_ARGUMENTS_ATTR: {key_name: python_arguments(sel)},
                    RESPONSE_KEY_SIDECAR_TEXTS_ATTR: {key_name: sidecar_variable_text(sel)},
                },
            )
            seen[key] = merged
            result.append(merged)
    return result


def _record_response_key_arguments(
    merged: _MergedSelection,
    selection: FieldSelection,
    key: str,
) -> None:
    """Record a repeated field occurrence's arguments under its response key.

    Children from independently valid parent aliases can merge under the same
    response key. Flag a conflict when its coerced payloads differ. The map
    retains the latest payload, and the merged field keeps the first
    occurrence's argument views.

    Compare each occurrence's optional combined sidecar stamp with the first
    stamp for that response key and flag any mismatch, because the shared
    cache omits resolved sidecar values (spec-033 Decision 7). The nested connection
    planner alone reads these flags. A payload conflict leaves the connection
    unplanned. A stamp mismatch makes the plan request-local.
    """
    payload = python_arguments(selection)
    per_key = merged._optimizer_response_key_arguments
    if key in per_key and per_key[key] != payload:
        merged._optimizer_response_key_argument_conflict = True
    per_key[key] = payload
    text = sidecar_variable_text(selection)
    if merged._optimizer_response_key_sidecar_texts.setdefault(key, text) != text:
        merged._optimizer_response_key_compares_variables = True


def _merge_runtime_prefixes(merged: SimpleNamespace, selection: FieldSelection) -> None:
    """Union connection-carried runtime prefixes while preserving order."""
    incoming = _selection_runtime_prefixes(selection)
    if incoming is not None:
        carried = _selection_runtime_prefixes(merged) or []
        setattr(merged, RUNTIME_PREFIXES_ATTR, list(dict.fromkeys((*carried, *incoming))))


def _plan_connection_relation(
    sel: FieldSelection,
    definition: DjangoTypeDefinition | None,
    *,
    relation_field_name: str,
    field_map: Mapping[str, FieldMeta],
    plan: OptimizationPlan,
    prefix: str,
    lookup_prefix: str,
    info: GraphQLResolveInfo[object] | None,
    runtime_prefixes: tuple[tuple[str, ...], ...],
    type_cls: type[DjangoType] | None,
    model: type[models.Model],
) -> None:
    """Delegate one normalized nested connection and atomically merge its result."""
    nested_plan = plan_connection_relation(
        sel,
        definition,
        relation_field_name=relation_field_name,
        field_map=field_map,
        prefix=JoinPrefix(query=prefix, accessor=lookup_prefix),
        info=info,
        runtime_prefixes=runtime_prefixes,
        type_cls=type_cls,
        model=model,
        parent=plan,
        build_child_queryset=_build_connection_child_queryset,
        build_prefetch_child_queryset_from_base=_build_prefetch_child_queryset_from_base,
    )
    plan.merge_from(nested_plan)

"""Generated relation and file-field resolvers for finalized ``DjangoType`` classes.

Strawberry's default resolver for an annotated class attribute does
``getattr(source, name)``. For Django relations that returns a
``RelatedManager`` (M2M, reverse FK), which Strawberry rejects with
"Expected Iterable" for list-typed fields. This module attaches a
cardinality-aware resolver per relation field at ``DjangoType``
finalization time so Strawberry's iteration / scalar resolution sees
the right shape.

Forward FK / OneToOne fields would technically work without a custom
resolver (``getattr`` returns the related instance), but they get the
same treatment for consistency and to centralize the prefetch-cache
contract used by the optimizer.

Layered as a sibling of ``types.base`` so the finalizer can import
``_attach_generated_resolvers`` without a circular back-reference
(``resolvers.py`` imports nothing from ``base.py`` at runtime; the attacher
walks the definition's ``selected_fields``, which
``base._select_fields(model, fields_spec, exclude_spec)`` pre-computed).
"""

from contextlib import ExitStack
from copy import copy
from dataclasses import dataclass
from functools import cache, partial
from typing import TYPE_CHECKING, TypeVar

import strawberry
from asgiref.sync import sync_to_async
from django.db import connections, models, router
from django.db.models.fields.mixins import FieldCacheMixin
from graphql import get_named_type, is_abstract_type, is_type
from strawberry.types import Info
from strawberry.utils.await_maybe import AwaitableOrValue, await_maybe

from django_strawberry_framework.exceptions import OptimizerError

# Share the optimizer subpackage's logger so consumers configuring
# "django_strawberry_framework" see N+1 warnings. The optimizer subpackage
# owns the canonical N+1-warning logger; this module re-exports it under a
# "_resolver_logger" alias so the surfacing site reads explicitly as
# "_resolver_logger.warning(...)" rather than as "logger.warning(...)"
# (which would mask the cross-subpackage origin).
from django_strawberry_framework.optimizer import logger as _resolver_logger
from django_strawberry_framework.optimizer._context import (
    active_strictness,
    fk_id_elision_keys,
    planned_resolver_keys,
    relation_is_optimizer_scoped,
    stashed_strictness,
)
from django_strawberry_framework.optimizer.plans import resolver_key, runtime_path_from_info
from django_strawberry_framework.optimizer.walker import (
    field_node_is_key_only,
    field_node_reads_deferred_column,
)
from django_strawberry_framework.registry import registry
from django_strawberry_framework.resource_policy import (
    bounded_rows,
    check_deadline,
)
from django_strawberry_framework.utils._narrowing import (
    instance_state,
    is_awaitable,
    is_list,
    optional_instance,
    read_attr,
    require,
    require_instance,
)
from django_strawberry_framework.utils._queryset_private import (
    is_scoped_for,
    model_row_peers,
    scoped_source,
)
from django_strawberry_framework.utils.execution_mode import async_execution
from django_strawberry_framework.utils.lazy import unwrap_lazy_object
from django_strawberry_framework.utils.querysets import (
    apply_type_visibility_async,
    apply_type_visibility_sync,
    model_for,
    queryset_as,
    reject_async_in_sync_context,
    related_manager_rows,
    related_queryset,
    row_as,
    sync_execute_recourse,
)
from django_strawberry_framework.utils.relations import instance_accessor, is_model_class
from django_strawberry_framework.utils.typing import definition_backref

from .converters import _field_output_type_for
from .definition import DjangoTypeDefinition
from .relay import route_refetched_row

if TYPE_CHECKING:
    from collections.abc import Callable, Iterable, Mapping

    from strawberry.types.field import StrawberryField

    from django_strawberry_framework.optimizer.field_meta import FieldMeta
    from django_strawberry_framework.utils.typing import ModelField

    from .base import DjangoType

_ReadT = TypeVar("_ReadT")

# Module-level immutable sentinel for the "no elisions registered" branch so
# the forward-resolver dispatch does not allocate a fresh empty set per call.
_EMPTY_ELISIONS: frozenset[str] = frozenset()


# Sentinel returned by ``_build_fk_id_stub`` when the FK ``attname`` is deferred
# on ``root`` (spec-035 Decision 5). FK-id elision reads the FK column off the
# parent row. A plan applied to a queryset loads that column whatever the
# operation (the plan records it and widens any consumer projection), but a row
# the plan never projected can still defer it: a consumer-owned
# ``Prefetch(queryset=...only(...))`` loads its rows as the consumer wrote them
# while the plan carries the elision for the relation below. Reading the
# deferred column here would silently lazy-load per row. The stub signals
# "elision unsafe" instead of reading the column; ``forward_resolver`` treats the
# sentinel as not-elided and falls through to the normal related-object read,
# which strictness watches (``RelationRead``). The same sentinel reports a target
# model that refuses the pk-only stub.
_FK_ELISION_UNSAFE: object = object()


def _build_fk_id_stub(root: object, field_meta: "FieldMeta", proxy: type | None = None) -> object:
    """Build a target-model stub from ``root.<attname>`` for FK-id elision's id-only selections.

    Returns ``_FK_ELISION_UNSAFE`` when ``field_meta.attname`` is deferred on
    ``root`` (spec-035 Decision 5): a row the plan did not project, such as one a
    consumer-owned ``Prefetch(queryset=...only(...))`` loaded without the FK
    column, while the plan still carries the elision. In that case the column is
    NOT read (which would be the silent per-row lazy load Decision 5 forbids);
    the caller falls back loudly so strictness sees the access. A loaded column
    (every row of a queryset the plan was applied to, and a consumer projection
    that includes the FK) builds the stub.

    The stub, of ``proxy`` where the published type is over one, is speculative: a pk-only row the
    consumer never asked for, handed to a target model whose ``__init__`` or
    ``post_init`` receivers may legitimately assume populated columns. When the
    model refuses that instance (any ``Exception``), elision is unavailable for
    the row and the same ``_FK_ELISION_UNSAFE`` sentinel sends the caller to the
    ordinary related-object load, which builds a fully populated instance.
    ``BaseException`` (cancellation, interpreter exit) is not an elision outcome
    and propagates.
    """
    if field_meta.attname is None or field_meta.related_model is None:
        return None
    # Deferral is confirmed only by a Django instance whose ``get_deferred_fields()``
    # lists the column; a row without that method counts as loaded.
    get_deferred_fields = getattr(root, "get_deferred_fields", None)
    if get_deferred_fields is not None and field_meta.attname in get_deferred_fields():
        return _FK_ELISION_UNSAFE
    try:
        related_id = read_attr(root, field_meta.attname)
    except AttributeError:
        return None
    if related_id is None:
        return None
    try:
        stub = (proxy or field_meta.related_model)(pk=related_id)
    except Exception:  # noqa: BLE001 - consumer code may raise anything
        return _FK_ELISION_UNSAFE
    stub._state.adding = False
    instance = root if getattr(root, "_state", None) is not None else None
    stub._state.db = router.db_for_read(field_meta.related_model, instance=instance)
    return stub


def _strictness(info: object) -> str:
    """Return the strictness in force where ``info`` resolves.

    Read from the execution frame, so it stays armed without
    a writable ``context_value`` or a plannable root. Outside a managed operation, the
    ``DST_OPTIMIZER_STRICTNESS`` context stash remains the channel for direct resolver callers.
    """
    return active_strictness() or stashed_strictness(getattr(info, "context", None))


def _check_n1(info: object, field_name: str, *, reason: str | None = None) -> None:
    """Strictness: warn or raise for a relation read that runs a query for its own row.

    Callers arrive with a read that does (``RelationRead``), whatever the plan says of the
    relation. ``field_name`` is the relation's, also for its ``<field>Connection``, and
    ``reason`` is appended to the message when present.
    """
    strictness = _strictness(info)
    suffix = f" ({reason})" if reason is not None else ""
    if strictness == "raise":
        raise OptimizerError(f"Unplanned N+1: {field_name}{suffix}")
    if strictness == "warn":
        _resolver_logger.warning("Potential N+1 on %s%s", field_name, suffix)


@dataclass
class RelationRead:
    """One resolver's read of a relation for one row, reported to strictness once if it queries.

    What a plan names says nothing of what a row holds: Django keeps none of what was planned
    for a row it replaces by the parent it points back at. What a cache lacks says little more:
    Django builds a multi-table parent link from loaded columns, finds an inherited foreign key
    on the ancestor instance, and answers a ``NULL`` key and a ``none()`` without asking the
    database. So the read is run and watched, through Django's own ``execute_wrapper``: its
    first statement is the report, and ``"raise"`` refuses that statement. A relation the row
    ``held`` is not watched, though a hook may read its rows again.
    """

    info: object
    field_name: str
    reason: str | None = None
    held: bool = False
    reported: bool = False

    def report(self) -> None:
        """Report the read to strictness, unless it was."""
        if not self.reported:
            self.reported = True
            _check_n1(self.info, self.field_name, reason=self.reason)

    def _statement(self, execute: "Callable[..., object]", *statement: object) -> object:
        self.report()
        return execute(*statement)

    def run(self, read: "Callable[..., _ReadT]", *args: object) -> "_ReadT":
        """Return ``read(*args)``, run in the thread this is called in."""
        if self.held or self.reported or _strictness(self.info) == "off":
            return read(*args)
        with ExitStack() as watched:
            for connection in connections.all():
                watched.enter_context(connection.execute_wrapper(self._statement))
            return read(*args)


def relation_is_planned(info: object, parent_type: "type[DjangoType]", field_name: str) -> bool:
    """Return whether a published plan names the relation ``info`` resolves on ``parent_type``.

    EITHER publish channel answers: the per-execution scoped-relation set, or the
    ``DST_OPTIMIZER_PLANNED`` stash, which alone answers for a direct caller's context.
    It says nothing of what the row holds.
    """
    key = resolver_key(parent_type, field_name, runtime_path_from_info(info))
    planned = planned_resolver_keys(getattr(info, "context", None))
    return relation_is_optimizer_scoped(key) or (planned is not None and key in planned)


def _loads_with_peers(row: object) -> bool:
    """Whether Django loads what ``row`` lacks for all its peers in one query (``FETCH_PEERS``)."""
    row = unwrap_lazy_object(row)
    peers = model_row_peers(row) if isinstance(row, models.Model) else None
    return is_list(peers) and len(peers) > 1


#: The ``SyncMisuseError`` recourse ``_visible_related_object`` / ``_visible_many_rows``
#: append when a relation target's ``get_queryset`` is ``async def``: the relation is read
#: by the synchronous executor, and the asynchronous one awaits the same hook.
_RELATION_ASYNC_RECOURSE = sync_execute_recourse(
    "A generated relation resolver reads its target type's get_queryset",
)


def _visible_related_object(
    related: object,
    target_type: "type[DjangoType]",
    info: Info[object, object],
    relation: RelationRead | None = None,
    *,
    resolved: bool = False,
) -> AwaitableOrValue[models.Model | None]:
    """Re-check one relation object through its target visibility hook.

    ``relation`` is the read this one belongs to, for strictness. ``resolved`` says the schema
    named ``target_type`` from ``related`` itself (a generic key's), so the row read in its place
    is published as that type or as none (``_as_resolved``).
    The hook runs over every target row, as Django's descriptor loads
    ``related`` (``utils/querysets.py::related_queryset``), so only the hook
    decides. Returns the row when the target type's ``get_queryset`` admits it
    and ``None`` when it hides it, so a hidden target reads as a missing row
    and never leaks past the hook. A parent type that does not cascade its own
    hook can still hold a key naming such a row; a non-null relation field then
    reports the ``None`` as a completion error. The optimizer's planned
    ``Prefetch`` child, which runs the same hook, answers the relation instead
    when it plans one.
    """
    alias = optional_instance(read_attr(read_attr(related, "_state"), "db"), str)
    source = related_queryset(model_for(target_type), using=alias)
    # A row of a multi-table child is keyed in the target's table by the target's own key.
    source = source.filter(pk=read_attr(related, source.model._meta.pk.attname))
    run = (relation or RelationRead(info, "")).run

    def served(row: models.Model | None) -> models.Model | None:
        if row is None or not resolved:
            return row
        return _as_resolved(row, related, target_type, info)

    if async_execution():

        async def _resolve() -> models.Model | None:
            visible = await apply_type_visibility_async(target_type, source, info)
            return served(await sync_to_async(run)(visible.first))

        return _resolve()
    visible = apply_type_visibility_sync(target_type, source, info, _RELATION_ASYNC_RECOURSE)
    return served(run(visible.first))


def _as_resolved(
    row: models.Model,
    related: object,
    target_type: "type[DjangoType]",
    info: Info[object, object],
) -> models.Model:
    """Return ``row``, re-read in place of ``related``, to be published as ``target_type``.

    The schema resolves the type again from the row it is handed. ``row`` takes what only
    ``related`` carries, a ``strawberry.cast`` or an annotation the type was picked by, and any
    other type refuses it at this position (``types/relay.py::route_refetched_row``).
    """
    held = instance_state(row)
    held.update(
        {name: value for name, value in instance_state(related).items() if name not in held},
    )
    route_refetched_row(row, target_type, info.path)
    return row


def _row_type_name(row: object, info: Info[object, object]) -> AwaitableOrValue[object]:
    """Return the name of the type a generic key's union or interface resolves ``row`` to.

    ``None`` where the annotation names one type, or none. An interface's own ``async def
    resolve_type`` answers an awaitable under async, and is refused under sync.
    """
    raw_info = read_attr(info, "_raw_info")
    published = get_named_type(require(read_attr(raw_info, "return_type"), is_type))
    if not is_abstract_type(published):
        return None
    name = require(published.resolve_type, callable)(row, raw_info, published)
    if async_execution():
        return name
    return reject_async_in_sync_context(
        name,
        owner=published.name,
        method="resolve_type",
        context="GenericForeignKey",
        recourse="Await schema.execute(...), or make it a plain method.",
    )


def _row_published_as(
    row: object,
    info: Info[object, object],
    type_name: object,
) -> "tuple[type[DjangoType] | None, type[models.Model] | None]":
    """Return the hooked type a generic key's ``row`` is published as, and the proxy it is over.

    A ``GenericForeignKey`` names no target model, so the field's annotation decides: its one
    type, or the member of its union or interface the schema itself resolves ``row`` to,
    ``type_name`` (``_row_type_name``). An
    annotation naming no ``DjangoType`` (``str``) leaves the type registered for ``row``'s model,
    as it does on any relation. Neither for a type over another model, which refuses ``row``.
    """
    raw_info = read_attr(info, "_raw_info")
    published = get_named_type(require(read_attr(raw_info, "return_type"), is_type))
    definition = definition_backref(published)
    if is_abstract_type(published):
        definition = info.schema.get_type_by_name(optional_instance(type_name, str) or "")
    origin = read_attr(definition, "origin", None)
    row_type = registry.get(type(require_instance(row, models.Model)))
    target = registry.get_definition(origin) or registry.get_definition(row_type)
    if target is None or not isinstance(
        row,
        require(target.model._meta.concrete_model, is_model_class),
    ):
        return None, None
    row_model = None if isinstance(row, target.model) else target.model
    return target.origin if target.has_custom_get_queryset else None, row_model


def _visible_many_rows(
    read_source: "Callable[[], models.QuerySet[models.Model]]",
    target_type: "type[DjangoType]",
    info: Info[object, object],
    relation: RelationRead,
) -> AwaitableOrValue[list[object]]:
    """Build a many-side relation's queryset, apply target visibility, bound and materialize.

    ``read_source`` builds the related manager and its ``all()``. Building them can
    query (a deferred ``to_field`` key reloads, a ``GenericRelation`` manager looks up
    its content type), so under async it runs in one ``sync_to_async`` hop before the
    hook, which ``apply_type_visibility_async`` runs in a worker of its own when it is
    synchronous and awaits on the loop when it is ``async def``. The visible queryset, a fresh
    unevaluated clone (``querysets.py::_normalized_visibility_result``), is bounded and
    evaluated in another. ``relation`` watches both reads for strictness.
    """

    def rows(visible: models.QuerySet[models.Model]) -> list[object]:
        return relation.run(lambda: list(bounded_rows(visible, info)))

    model = model_for(target_type)
    if async_execution():

        async def _resolve() -> list[object]:
            source = queryset_as(await sync_to_async(relation.run)(read_source), model)
            visible = await apply_type_visibility_async(target_type, source, info)
            return await sync_to_async(rows)(visible)

        return _resolve()
    source = queryset_as(relation.run(read_source), model)
    return rows(
        apply_type_visibility_sync(target_type, source, info, _RELATION_ASYNC_RECOURSE),
    )


def _unwindowed_rows(
    source: models.QuerySet[models.Model],
    target: DjangoTypeDefinition | None,
    info: Info[object, object],
) -> models.QuerySet[models.Model]:
    """Return ``source``, or have the seal refuse a window filter in it (spec-045 Decision 5).

    Rows a prefetch already loaded, an ancestor's of a multi-table child included, are kept.
    """
    fetched = source._result_cache is not None
    if target is None or fetched or not source.query.where.contains_over_clause:
        return source
    return apply_type_visibility_sync(target.origin, source, info, _RELATION_ASYNC_RECOURSE)


def _optimizer_scoped_relation(
    parent_type: "type[DjangoType]",
    field_name: str,
    info: Info[object, object],
    loaded: object,
    hook_type: "type[DjangoType]",
    precomputed_key: str | None = None,
) -> bool:
    """Return whether ``loaded``, THIS relation's cached rows, came through ``hook_type``'s hook.

    The trust boundary for skipping a target's custom ``get_queryset`` here is
    per-relation, not per-request. The optimizer downgrades a custom-visibility
    target's traversal to a ``Prefetch`` and applies the hook to that child
    queryset (``optimizer/walker.py::_walk_selections``), so a relation that
    ``Prefetch`` loaded arrives already scoped and re-filtering it would only
    repeat the query. A consumer ``Prefetch`` carrying a queryset on such a planned path is
    sealed through the same hook in place of the planned one
    (``optimizer/plans.py::diff_plan_for_queryset``), so the relation stays
    planned. Nothing else in the request carries that guarantee: a relation the
    walker never planned still lazy-loads unscoped, and a cache the CONSUMER
    populated with its own ``prefetch_related`` that no seal reached (a seed over
    another model than the relation's target, a path the walker did not plan)
    was never offered to the hook at all.

    A planned key does not say what filled the relation: Django skips a planned
    ``Prefetch`` where the row already holds the relation, and replaces planned
    rows by the parents it points back at, whose own relations then load lazily.
    So ``loaded`` must also carry the mark of ``hook_type``
    (``utils/_queryset_private.py::mark_scoped``), which a queryset built through
    that type's hook leaves on itself and on each row, as ``apply_to`` leaves the
    root type's on the root rows it serves. A row marked for another type of the
    same model has not met this type's hook.

    Answered from the optimizer's per-execution scoped-relation set
    (``optimizer/_context.py::relation_is_optimizer_scoped``). None of the
    request-context sentinels can answer it: ``DST_OPTIMIZER_PLANNED`` carries
    the right keys but only under a non-default ``strictness``,
    ``DST_OPTIMIZER_PLAN`` is last-wins introspection data a nested connection's
    fallback publish can replace, and neither exists at all for an execution
    given no ``context_value``. An empty set means no optimizer planned this
    relation, so it is re-checked - one query where the alternative is serving a
    row the target type excludes.

    ``precomputed_key`` is the resolver key where the forward resolver already built it,
    reused instead of re-walking ``info.path``.
    """
    if not is_scoped_for(loaded, hook_type):
        return False
    key = precomputed_key or resolver_key(parent_type, field_name, runtime_path_from_info(info))
    return relation_is_optimizer_scoped(key)


def _make_relation_resolver(
    field: "ModelField",
    parent_type: "type[DjangoType]",
) -> "Callable[[object, Info[object, object]], object]":
    """Generate a resolver for a Django relation field of the registered ``parent_type``.

    ``parent_type`` keys the branch-sensitive resolver key the optimizer walker
    emits, and its ``DjangoTypeDefinition.field_map`` supplies the field's
    ``FieldMeta``.

    Every generated relation resolver checks the request deadline
    (``resource_policy.py::check_deadline``) on every call, whether or not the
    relation is already loaded, as ``DjangoConnection.resolve_connection`` and
    the Relay refetch fields do: a hop served from memory still starts the
    rest of the subtree below it, and a lazy hop is a query of its own.

    Cardinality-specific shapes:

    - Many-side (M2M, reverse FK): ``list(getattr(root, name).all())``,
      row-bounded by ``resource_policy.py::bounded_rows``.
      Read materialized rows from the current instance's prefetch cache
      to skip the manager lookup and list copy. On a miss, Django's manager
      can still return an already-evaluated queryset from an ancestor.
      A raw relation list has no cursor and therefore no Relay cap of its
      own, so the request policy's ``max_list_rows`` is its only ceiling.
      The deadline check rides the bound: every path through it reaches
      ``bounded_rows``.
    - Reverse OneToOne (a non-concrete ``OneToOneRel`` descriptor):
      ``check_deadline`` first, then ``getattr(root, name)`` wrapped in
      ``try/except DoesNotExist`` so the resolver returns ``None`` when the
      reverse row is absent.
    - Forward FK / forward OneToOne: ``check_deadline`` first, ahead of the
      sentinel reads, so it covers the FK-id elision stub, the planned path and
      the visibility re-check alike. Then ``getattr(root, name)`` - returns
      the related instance, or ``None`` if the FK is nullable and unset or
      does not resolve to a row (a populated dangling key raises the target's
      ``DoesNotExist``; an unset non-null key raises the descriptor's
      ``RelatedObjectDoesNotExist`` subclass). The catch is the target's
      ``DoesNotExist`` ONLY - never a bare ``AttributeError``, which is a
      consumer's programming error and not an absent row. On a non-nullable
      wire field the ``None`` still fails graphql-core's non-null completion,
      so a real absence stays an error, never a silent empty answer.

    Strictness: every resolver accepts ``info`` (Strawberry injects it automatically) and
    runs what it reads for its own row through ``RelationRead``, which reports it if it
    queries. A single-valued relation served as held is reported as well when its row has
    deferred a column the field selects (a relation a ``SKIP`` hint leaves to Django, whose
    row is the one it was reached from), unless its peers load that column with it.

    A single-valued relation the row lacks is read in one ``sync_to_async`` hop under async.
    A populated one (optimizer ``select_related``, a warm ``fields_cache``) is asked for
    first and stays on the direct read, so the optimized path pays no hop per row.

    A loaded NULL nullable forward FK answers ``None`` with no probe and no hop (Django's
    descriptor answers it in memory). A many-side read no prefetch entry of the instance
    serves (with a hook, no entry the optimizer planned) builds the manager queryset in a
    ``sync_to_async`` hop under async, since building it can query (a deferred ``to_field``
    key reloads, a ``GenericRelation`` manager looks up its content type): without a hook
    that hop also evaluates it, and with one ``_visible_many_rows`` then runs the hook and
    the fetch.
    """
    field_name = field.name
    # Instance reads go through the accessor; ``field_name`` stays the
    # GraphQL-surface / optimizer-key vocabulary. They diverge for reverse
    # relations without ``related_name``.
    accessor_name = instance_accessor(field)
    parent_definition = require_instance(
        registry.get_definition(parent_type),
        DjangoTypeDefinition,
    )
    field_meta = parent_definition.field_map[field.name]
    kind = field_meta.relation_kind
    # The type whose custom ``get_queryset`` this resolver applies: the type
    # ``parent_type`` publishes the relation as (``published_relation_target``: the
    # registered target, or the secondary an annotation override names); a generic key,
    # which names no target model, is asked per row (``_row_published_as``). Optimizer
    # prefetch planning applies the same type's hook to the child querysets of
    # relations it PLANS and to a consumer ``Prefetch`` it seals there; anything else
    # (no optimizer, an unplanned relation, a consumer's own unsealed cache) has not
    # passed through it (``_optimizer_scoped_relation`` draws that line). Identity
    # hooks stay on the fast path, keeping prefetched-cache behaviour. Beside it, the
    # model ``row_as`` builds a row as, where Django can hold it as another's. Read once, at the
    # first call: the published annotation exists only once Strawberry has decorated ``parent_type``,
    # after this resolver is attached.
    arrived_scoped = partial(_optimizer_scoped_relation, parent_type, field_name)
    related_model = field_meta.related_model

    @cache
    def published_as() -> "tuple[type[DjangoType] | None, type[models.Model] | None]":
        target = parent_definition.published_relation_target(field_name)
        if target is None or related_model is None:
            return None, None
        hooked = target.has_custom_get_queryset
        # A single relation can lead back to the row it was reached from, which a consumer's
        # queryset loads as a proxy's or a multi-table child's: a row of another type than asked.
        held = hooked and not field_meta.is_many_side
        row_model = target.model if held or not issubclass(related_model, target.model) else None
        return target.origin if hooked else None, row_model

    if field_meta.is_many_side:
        # A related manager keys its ``prefetch_related`` result by its own cache
        # name, not by the instance attribute it is reached through. The forward
        # ``ManyToManyField`` and ``GenericRelation`` managers key by the field name
        # and the reverse-FK manager by ``ForeignObjectRel.cache_name``, all of which
        # equal the accessor. The reverse side of a ``ManyToManyField`` keys by the
        # field's ``related_query_name()`` (``prefetch_cache_name`` in
        # ``django/db/models/fields/related_descriptors.py::create_forward_many_to_many_manager``),
        # which differs from its accessor whenever ``related_name`` is unset
        # (``venuesponsor`` against ``venuesponsor_set``) or ``related_query_name``
        # names something else.
        prefetch_cache_name = (
            field.field.related_query_name()
            if isinstance(field, models.ManyToManyRel)
            else accessor_name
        )

        def built_as(rows: "Iterable[object]", row_model: type[models.Model] | None) -> object:
            return rows if row_model is None else [row_as(row, row_model) for row in rows]

        def read_many(root: object, info: Info[object, object]) -> object:
            # Bound the queryset, not the list, so the LIMIT reaches SQL; rows Django
            # already fetched are bounded from memory (``resource_policy.py::bounded_rows``).
            target = parent_definition.published_relation_target(field_name)
            source = _unwindowed_rows(related_manager_rows(root, accessor_name), target, info)
            return built_as(list(bounded_rows(source, info)), published_as()[1])

        def many_resolver(root: object, info: Info[object, object]) -> object:
            # Prefetched path (the optimized norm): Django stores the rows under
            # ``_prefetched_objects_cache[prefetch_cache_name]``. Read it directly and
            # return Django's materialized list, skipping the ``manager.all()`` QuerySet clone and
            # the ``list(...)`` copy this otherwise pays per parent row.
            # Same rows, same order. Any miss falls through to the manager path.
            # Django's per-instance prefetch cache: cache name -> fetched queryset.
            prefetched: Mapping[str, models.QuerySet[models.Model]] = getattr(
                root,
                "_prefetched_objects_cache",
                {},
            )
            cached = prefetched.get(prefetch_cache_name)
            # With a hook, only a cache the optimizer's planned ``Prefetch`` filled was
            # offered to it (``_optimizer_scoped_relation``). Anything else -
            # a consumer's own ``prefetch_related``, an unprefetched read, or a cache
            # the instance does not own (from Django 6.0 a many-to-many manager also
            # answers from the prefetch of an MTI ancestor the instance was reached
            # through) - is re-read through the boundary rather than trusted.
            hook_type, row_model = published_as()
            if hook_type is not None and not arrived_scoped(info, cached, hook_type):
                source = partial(related_manager_rows, root, accessor_name, hook_type, hooked=True)
                relation = RelationRead(info, field_name, held=cached is not None)
                return _visible_many_rows(source, hook_type, info, relation)
            # Without a hook the cache is served too, unless another type's hook narrowed it.
            if cached is not None and (hook_type is not None or scoped_source(cached) is None):
                # The cache entry is a queryset holding the rows Django
                # fetched, so the prefetched path costs no query whichever
                # class the relation manager built.
                return built_as(bounded_rows(cached, info), row_model)
            # Building the manager queryset can read a deferred key column, so under
            # async the whole read takes one worker hop.
            relation = RelationRead(info, field_name, held=cached is not None)
            read = partial(relation.run, read_many, root, info)
            return sync_to_async(read)() if async_execution() else read()

        return many_resolver

    # Absence containment for every single-valued descriptor read: the target's
    # ``DoesNotExist`` is the whole catch - never a bare ``AttributeError``, which
    # would swallow a consumer's own bug; a relation with no target model catches nothing.
    does_not_exist = () if related_model is None else (related_model.DoesNotExist,)

    def visible(
        related: object,
        info: Info[object, object],
        key: str | None,
        relation: RelationRead,
    ) -> object:
        # ``related`` is served as read when it is an absent row, its target has no
        # custom hook, or it arrived already scoped by the optimizer's planned
        # ``Prefetch``; else it is re-checked through the hook.
        if related is None:
            return None
        if related_model is not None:
            return served(related, info, key, relation, published_as())
        type_name = _row_type_name(related, info)
        if is_awaitable(type_name):

            async def _resolve_async() -> object:
                published = _row_published_as(related, info, await type_name)
                return await await_maybe(served(related, info, key, relation, published))

            return _resolve_async()
        published = _row_published_as(related, info, type_name)
        return served(related, info, key, relation, published)

    def served(
        related: object,
        info: Info[object, object],
        key: str | None,
        relation: RelationRead,
        published: "tuple[type[DjangoType] | None, type[models.Model] | None]",
    ) -> object:
        hook_type, row_model = published
        if hook_type is not None and not arrived_scoped(info, related, hook_type, key):
            return _visible_related_object(
                related,
                hook_type,
                info,
                relation,
                resolved=related_model is None,
            )
        if (
            isinstance(related, models.Model)
            and _strictness(info) != "off"
            and not _loads_with_peers(related)
            and field_node_reads_deferred_column(
                getattr(info, "_raw_info", None),
                related,
                parent_definition.published_relation_target(field_name),
            )
        ):
            relation.reason = "its row deferred a selected column"
            relation.report()
        return related if row_model is None else row_as(related, row_model)

    def read_single(
        root: object,
        info: Info[object, object],
        attr: str,
        key: str | None,
    ) -> object:
        # ``key`` is the resolver key a caller already built, threaded so
        # ``info.path`` is walked once; ``None`` builds it on demand.
        held = (
            isinstance(root, models.Model)
            and isinstance(field, FieldCacheMixin)
            and field.is_cached(root)
        )
        relation = RelationRead(info, field_name, held=held)
        read = partial(relation.run, read_attr, root, attr)
        if not held:
            # A planned relation the rows load together is no load of this row's own.
            if _loads_with_peers(root) and relation_is_planned(info, parent_type, field_name):
                read = partial(read_attr, root, attr)
            if async_execution():

                async def _resolve_async() -> object:
                    try:
                        related = await sync_to_async(read)()
                    except does_not_exist:
                        return None
                    return await await_maybe(visible(related, info, key, relation))

                return _resolve_async()

        try:
            related = read()
        except does_not_exist:
            return None
        return visible(related, info, key, relation)

    if kind == "reverse_one_to_one":

        def reverse_one_to_one_resolver(root: object, info: Info[object, object]) -> object:
            check_deadline(info)
            return read_single(root, info, accessor_name, None)

        return reverse_one_to_one_resolver

    # Django's descriptor answers a loaded NULL key with ``None`` and no query; a key
    # missing from ``__dict__`` is deferred (``Model.get_deferred_fields``). The
    # ``__dict__`` read is the row's own, so a root served through a Django lazy proxy
    # (``request.user`` under ``me``) is unwrapped first: the proxy's ``__dict__`` holds none.
    null_fk_attname = (
        field.attname if isinstance(field, models.ForeignKey) and field.null else None
    )

    def forward_resolver(root: object, info: Info[object, object]) -> object:
        check_deadline(info)
        if (
            null_fk_attname is not None
            and vars(unwrap_lazy_object(root)).get(null_fk_attname, ...) is None
        ):
            return None
        # FK-id elision (spec-015 Decision 7) keys off the resolver key, which requires an
        # ``info.path`` walk: it is walked only when an elision was published.
        elisions = (
            fk_id_elision_keys(getattr(info, "context", None))
            if field_meta.attname is not None
            else _EMPTY_ELISIONS
        )
        if not elisions:
            return read_single(root, info, field_name, None)
        key = resolver_key(parent_type, field_name, runtime_path_from_info(info))
        # The stash key proves some plan under this runtime path elided the
        # relation; a sibling concrete branch of an abstract ancestor selects
        # under the same path without a typename, so the stub serves only
        # when this field node's own selection is id-only as well.
        if key in elisions and field_node_is_key_only(
            getattr(info, "_raw_info", None),
            field_meta,
            parent_definition.published_relation_target(field_name),
        ):
            # spec-035 Decision 5: ``_FK_ELISION_UNSAFE`` is not-elided, and the normal
            # read below is the one strictness watches.
            stub = _build_fk_id_stub(root, field_meta, published_as()[1])
            if stub is not _FK_ELISION_UNSAFE:
                return visible(stub, info, key, RelationRead(info, field_name))
        return read_single(root, info, field_name, key)

    return forward_resolver


def _make_file_resolver(field: "ModelField") -> "Callable[[object], object]":
    """Generate the parent resolver for a ``FileField`` / ``ImageField`` column.

    Object nullability ONLY (spec-037 Decision 4): a Django file column reads
    as a bound ``FieldFile`` that is falsy when no file is attached, so the
    resolver returns ``None`` for a falsy one and otherwise the bound
    ``FieldFile`` itself. Strawberry then
    resolves each selected subfield off that ``FieldFile`` through
    ``DjangoFileType`` / ``DjangoImageType``'s own resolver-backed fields, whose
    per-subfield ``_safe_file_attr`` guard owns storage-failure degradation.
    This resolver does NOT touch any subfield and carries NO ``try/except`` --
    the storage-property accesses that raise happen later, in Strawberry's
    per-subfield resolution, outside this resolver's reach.

    It takes only ``root``: it reads nothing off ``info``, so it declares none and
    Strawberry binds none.
    """
    field_name = field.name

    def file_resolver(root: object) -> object:
        value = read_attr(root, field_name)
        return value or None

    return file_resolver


def _await_under_async_extensions(field: "StrawberryField") -> None:
    """Make the resolver of ``field`` a coroutine function if an extension is async-only.

    Strawberry awaits a sync resolver under one (an ``async def has_permission`` makes one) for
    the extension's sake only, so an awaitable the resolver itself returned would be the value.
    Asked of a decorated type's field, which then has the permission classes it inherits.
    """
    resolver = require(read_attr(field, "base_resolver"), callable)
    if any(e.has_resolver and not e.supports_sync for e in field.extensions):

        async def awaiting_resolver(root: object, info: Info[object, object]) -> object:
            return await await_maybe(resolver(root, info))

        _ = field(awaiting_resolver)


def _attach_generated_resolvers(cls: "type[DjangoType]", definition: DjangoTypeDefinition) -> None:
    """Attach the generated resolver of every selected relation and file / image column.

    ``finalize_django_types()`` calls this in Phase 2, after pending relation
    annotations are resolved. A relation skips
    ``consumer_assigned_relation_fields``, so a ``strawberry.field(resolver=...)`` /
    ``@strawberry.field`` override is never clobbered; a relation in ``relation_options``
    gets the resolver on a copy of the consumer's field, options kept. A column skips the BROADER
    ``consumer_authored_fields``: an annotation-only override such as
    ``attachment: str`` keeps its ``str`` shape (already honored by
    ``_build_annotations``) and gets no generated file resolver either (spec-037
    Decision 3). Only a column resolving through ``FIELD_OUTPUT_TYPE_MAP`` gets the
    file parent resolver.
    """
    for field in definition.selected_fields:
        if field.is_relation:
            if field.name not in definition.consumer_assigned_relation_fields:
                resolver = _make_relation_resolver(field, parent_type=cls)
                options = definition.relation_options.get(field.name)
                generated = strawberry.field() if options is None else copy(options)
                setattr(cls, field.name, generated(resolver))
        elif (
            field.name not in definition.consumer_authored_fields
            and _field_output_type_for(field) is not None
        ):
            setattr(cls, field.name, strawberry.field(resolver=_make_file_resolver(field)))

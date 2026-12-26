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

from copy import copy
from enum import Enum
from functools import partial
from typing import TYPE_CHECKING, Final, Literal

import strawberry
from asgiref.sync import sync_to_async
from django.db import models, router
from django.db.models.query import EmptyQuerySet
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
from django_strawberry_framework.optimizer.walker import field_node_is_key_only
from django_strawberry_framework.registry import registry
from django_strawberry_framework.resource_policy import (
    bounded_rows,
    bounded_rows_async,
    check_deadline,
)
from django_strawberry_framework.utils._narrowing import (
    is_queryset,
    read_attr,
    require,
    require_instance,
)
from django_strawberry_framework.utils._queryset_private import is_scoped_for, scoped_source
from django_strawberry_framework.utils.execution_mode import async_execution
from django_strawberry_framework.utils.lazy import unwrap_lazy_object
from django_strawberry_framework.utils.querysets import (
    apply_type_visibility_async,
    apply_type_visibility_sync,
    model_for,
    related_manager_rows,
    related_queryset,
)
from django_strawberry_framework.utils.relations import (
    RelationKind,
    instance_accessor,
    is_many_side_relation_kind,
    relation_link,
)

from .converters import _field_output_type_for
from .definition import DjangoTypeDefinition

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping
    from collections.abc import Set as AbstractSet

    from strawberry.types.field import StrawberryField

    from django_strawberry_framework.optimizer.field_meta import FieldMeta
    from django_strawberry_framework.utils.typing import ModelField

    from .base import DjangoType

# Module-level immutable sentinel for the "no elisions registered" branch so
# the forward-resolver dispatch does not allocate a fresh empty set per call.
_EMPTY_ELISIONS: frozenset[str] = frozenset()


class _PlanUnread(Enum):
    """The one-member type of ``_PLAN_UNREAD``, so an ``is`` check narrows it away."""

    UNREAD = "unread"


# Sentinel distinguishing "caller did not read the PLAN sentinel" from a real
# ``planned is None``. ``forward_resolver`` reads the plan once and threads it
# (plus the resolver key) into ``_check_n1`` so the runtime-path walk is not
# repeated when both the FK-id-elision and N+1 checks need it. A one-member enum
# member, so ``_check_n1``'s ``is`` check narrows it out of ``planned``'s type.
_PLAN_UNREAD: Final = _PlanUnread.UNREAD

# Sentinel returned by ``_build_fk_id_stub`` when the FK ``attname`` is deferred
# on ``root`` (spec-035 Decision 5). FK-id elision reads the FK column off the
# parent row. A plan applied to a queryset loads that column whatever the
# operation (the plan records it and widens any consumer projection), but a row
# the plan never projected can still defer it: a consumer-owned
# ``Prefetch(queryset=...only(...))`` loads its rows as the consumer wrote them
# while the plan carries the elision for the relation below. Reading the
# deferred column here would silently lazy-load per row - and because the
# relation is recorded as planned, strictness would never see it. The stub
# signals "elision unsafe" instead of reading the column; ``forward_resolver``
# treats the sentinel as not-elided and falls through to the normal
# related-object resolve so ``_check_n1`` (strictness) sees the access. The
# same sentinel reports a target model that refuses the pk-only stub.
_FK_ELISION_UNSAFE: object = object()


def _build_fk_id_stub(root: object, field_meta: "FieldMeta") -> object:
    """Build a target-model stub from ``root.<attname>`` for FK-id elision's id-only selections.

    Returns ``_FK_ELISION_UNSAFE`` when ``field_meta.attname`` is deferred on
    ``root`` (spec-035 Decision 5): a row the plan did not project, such as one a
    consumer-owned ``Prefetch(queryset=...only(...))`` loaded without the FK
    column, while the plan still carries the elision. In that case the column is
    NOT read (which would be the silent per-row lazy load Decision 5 forbids);
    the caller falls back loudly so strictness sees the access. A loaded column
    (every row of a queryset the plan was applied to, and a consumer projection
    that includes the FK) builds the stub.

    The stub is the framework's own speculative instance: a pk-only row the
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
        stub = field_meta.related_model(pk=related_id)
    except Exception:  # noqa: BLE001 - consumer code may raise anything
        return _FK_ELISION_UNSAFE
    state = getattr(stub, "_state", None)
    if state is not None:
        state.adding = False
        instance = root if getattr(root, "_state", None) is not None else None
        state.db = router.db_for_read(field_meta.related_model, instance=instance)
    return stub


def _will_lazy_load_single(root: object, field_name: str) -> bool:
    """Return whether the instance lacks a cached single-valued relation.

    Forward FK, forward OneToOne, and reverse OneToOne. Django's
    descriptor populates ``root._state.fields_cache`` after a load or an
    assignment of the related instance.
    """
    state = getattr(root, "_state", None)
    fields_cache = getattr(state, "fields_cache", {})
    return field_name not in fields_cache


def _will_lazy_load_many(root: object, field_name: str) -> bool:
    """Return whether the current instance lacks the many-side prefetch cache entry."""
    prefetch_cache = getattr(root, "_prefetched_objects_cache", {})
    return field_name not in prefetch_cache


def _check_n1(
    info: object,
    root: object,
    field_name: str,
    parent_type: "type[DjangoType] | None" = None,
    *,
    kind: RelationKind | Literal["connection_to_attr"],
    cache_name: str | None = None,
    reason: str | None = None,
    planned: "AbstractSet[object] | _PlanUnread | None" = _PLAN_UNREAD,
    precomputed_key: str | None = None,
    force_unplanned: bool = False,
    strictness: str | None = None,
) -> None:
    """Strictness: warn or raise if the relation is not planned and would lazy-load.

    ``kind`` is required (keyword-only) and accepts the ``relation_kind``
    of the field being resolved. ``"many"``, ``"reverse_many_to_one"`` and
    ``"generic"`` (``utils/relations.py::is_many_side_relation_kind``) use the
    many-side cache check; the special ``"connection_to_attr"``
    value (spec-033 Decision 8) probes nothing, because its caller has
    already decided the windowed page was not served; every other known
    relation shape uses the single-valued cache check.

    ``field_name`` keys the PLAN lookup (the optimizer walker emits
    resolver keys in field-name vocabulary); ``cache_name`` keys the
    instance CACHE probes - the key Django stores the loaded relation under:
    the instance accessor in ``fields_cache`` for a single-valued relation, and
    the related manager's prefetch cache name in ``_prefetched_objects_cache``
    for a many side. Both diverge from ``field.name`` for reverse relations without
    ``related_name``. ``None`` falls back to ``field_name``.

    Connection contract (spec-033 Decision 8): the synthesized
    relation-connection resolver calls this with ``kind="connection_to_attr"``
    on its per-parent branch, after it refused to serve whatever sits under
    the windowed-prefetch ``to_attr`` (absent, not a list, a sidecar
    ``filter`` / ``order_by`` kwarg, or a ``required`` own filter), and the
    handed-off window's fallback calls it with ``force_unplanned`` when
    ``resolve_connection`` refuses the window
    (``connection.py::_build_windowed_fallback``), both through
    ``connection.py::_relation_pipeline`` before it builds the related manager.
    Both always query, so the access counts as lazy without probing ``root`` (none
    is handed in): an attribute that is present but refused is still a per-parent
    query. ``reason`` (the per-parent-fallback cause, supplied by
    the connection call site) is appended to the ``"raise"`` / ``"warn"``
    message when present so a flagged fallback reads as actionable rather
    than as an optimizer defect; the list-relation calls pass no ``reason``
    and produce the message without a reason clause.

    ``planned`` / ``precomputed_key`` / ``strictness`` (keyword-only): a caller
    that already read the ``DST_OPTIMIZER_PLANNED`` sentinel, computed the resolver
    key, and resolved the in-force strictness (``forward_resolver``) threads all
    three so this function neither re-reads a sentinel nor re-walks ``info.path``.
    Omitting them (every other call site) keeps the read-and-compute behavior.

    Strictness reads the execution frame or subscription resolver scope, so it
    stays armed without a writable ``context_value`` or a plannable root. Both
    scopes read operation-owned stashes and belong to the runner active here.
    Outside a managed operation, the ``DST_OPTIMIZER_STRICTNESS`` context stash
    remains the compatibility channel for direct resolver callers.

    A relation counts as planned when EITHER publish channel names its key -
    the ``DST_OPTIMIZER_PLANNED`` stash or the per-execution scoped-relation set,
    which carry the same resolver-key vocabulary. The stash alone
    answers for a subscription's resolver scope, which has no execution frame,
    and for a direct caller's context.

    ``force_unplanned`` (keyword-only, spec-035 Decision 5): when ``True`` the
    ``key in planned`` short-circuit is bypassed so the lazy-load probe runs even
    for a relation the plan recorded as planned. ``forward_resolver`` sets it when
    FK-id elision turned out unsafe (the consumer ``.only(...)`` deferred the FK
    column, or the target model refused the pk-only stub): the relation IS in
    ``planned`` because the elision branch recorded it, but the access will
    genuinely lazy-load, so strictness must see it rather than mistake the planned
    key for a satisfied relation. The loaded common path
    never reaches this call with the flag set, so it stays a no-op there.
    """
    context = getattr(info, "context", None)
    # Strictness gates everything below, so read it FIRST: an absent planned
    # sentinel means "the walker planned nothing here", which is precisely the
    # case strictness exists to report, not a reason to stay silent.
    if strictness is None:
        strictness = active_strictness() or stashed_strictness(context)
    if strictness == "off":
        return
    # ``forward_resolver`` may have already read the PLAN sentinel and computed
    # the resolver key; reuse them when threaded so the ``info.path`` walk runs
    # once per row, not once per consumer. Other call sites omit
    # both, and this reads the sentinel and computes the key itself.
    if planned is _PLAN_UNREAD:
        planned = planned_resolver_keys(context)
    key = precomputed_key or resolver_key(parent_type, field_name, runtime_path_from_info(info))
    if not force_unplanned and (
        (planned is not None and key in planned) or relation_is_optimizer_scoped(key)
    ):
        return
    # A connection caller arrives only on its per-parent branch, which always
    # queries; every other kind asks the instance cache whether it will load
    # (a many-side caller has already ruled out a read its manager answers
    # without a query).
    if kind != "connection_to_attr":
        probe_name = cache_name or field_name
        if is_many_side_relation_kind(kind):
            lazy = _will_lazy_load_many(root, probe_name)
        else:
            lazy = _will_lazy_load_single(root, probe_name)
        if not lazy:
            return
    suffix = f" ({reason})" if reason is not None else ""
    if strictness == "raise":
        raise OptimizerError(f"Unplanned N+1: {field_name}{suffix}")
    if strictness == "warn":
        _resolver_logger.warning("Potential N+1 on %s%s", field_name, suffix)


#: The ``SyncMisuseError`` recourse ``_visible_related_object`` / ``_visible_many_rows``
#: append when a relation target's ``get_queryset`` is ``async def``: the relation is read
#: by the synchronous executor, and the asynchronous one awaits the same hook.
_RELATION_ASYNC_RECOURSE = (
    "A generated relation resolver reads its target type's get_queryset under "
    "schema.execute_sync(), which cannot await an async get_queryset hook; run the "
    "operation with await schema.execute() (or the async view), or redefine "
    "get_queryset as a sync method."
)


def _visible_related_object(
    related: object,
    target_type: "type[DjangoType]",
    info: Info[object, object],
) -> AwaitableOrValue[models.Model | None]:
    """Re-check one relation object through its target visibility hook.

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
    if related is None:
        return None
    source = related_queryset(model_for(target_type))
    alias = read_attr(read_attr(related, "_state", None), "db", None)
    if isinstance(alias, str):
        source = source.using(alias)
    pk = getattr(related, "pk", None)
    source = source.filter(pk=pk)
    if async_execution():

        async def _resolve() -> models.Model | None:
            visible = await apply_type_visibility_async(target_type, source, info)
            return await visible.afirst()

        return _resolve()
    return apply_type_visibility_sync(target_type, source, info, _RELATION_ASYNC_RECOURSE).first()


def _visible_many_rows(
    read_source: "Callable[[], models.QuerySet[models.Model]]",
    target_type: "type[DjangoType]",
    info: Info[object, object],
) -> AwaitableOrValue[list[object]]:
    """Build a many-side relation's queryset, apply target visibility, bound and materialize.

    ``read_source`` builds the related manager and its ``all()``. Building them can
    query (a deferred ``to_field`` key reloads, a ``GenericRelation`` manager looks up
    its content type), so under async it runs in one ``sync_to_async`` hop before the
    hook, which ``apply_type_visibility_async`` runs in a worker of its own when it is
    synchronous and awaits on the loop when it is ``async def``.

    The async branch materializes with ``async for`` unconditionally: the visibility
    boundary normalizes every hook return to a fresh, unsliced clone of a ``QuerySet``
    (``querysets.py::_normalized_visibility_result`` fails closed on a list, and its seal
    is a clone, which drops ``_result_cache``), so a sync-iterable fallback here would be
    unreachable. Slicing one keeps it a ``QuerySet``, and every ``QuerySet`` is
    ``AsyncIterable``, so iterating it never runs the query on the event-loop thread.
    """
    if async_execution():

        async def _resolve() -> list[object]:
            source = await sync_to_async(read_source)()
            visible = await apply_type_visibility_async(target_type, source, info)
            bounded = require(await bounded_rows_async(visible, info), is_queryset)
            return [row async for row in bounded]

        return _resolve()
    visible = apply_type_visibility_sync(
        target_type,
        read_source(),
        info,
        _RELATION_ASYNC_RECOURSE,
    )
    return list(bounded_rows(visible, info))


def _optimizer_scoped_relation(
    info: Info[object, object],
    parent_type: "type[DjangoType] | None",
    field_name: str,
    loaded: object,
    hook_type: "type[DjangoType]",
    *,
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

    ``precomputed_key`` mirrors ``_check_n1``'s threading convention - the
    forward resolver already built the resolver key, so it is reused instead of
    re-walking ``info.path``.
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
      ``bounded_rows`` / ``bounded_rows_async``.
    - Reverse OneToOne (a non-concrete ``OneToOneRel`` descriptor):
      ``check_deadline`` first, then ``getattr(root, name)`` wrapped in
      ``try/except DoesNotExist`` so the resolver returns ``None`` when the
      reverse row is absent.
    - Forward FK / forward OneToOne: ``check_deadline`` first, ahead of the
      sentinel reads, so it covers the fast path, the FK-id elision stub,
      the planned path and the visibility re-check alike; the async
      closures built after it carry no check of their own, because the
      head has already run in both execution modes before any closure
      exists. Then ``getattr(root, name)`` - returns
      the related instance, or ``None`` if the FK is nullable and unset,
      or ``None`` when the FK does not resolve to a row (the same
      absence-containment class the reverse OneToOne branch applies:
      a populated dangling key raises the target's ``DoesNotExist``; an
      unset non-null key raises the descriptor's ``RelatedObjectDoesNotExist``
      subclass). The catch is
      the target's ``DoesNotExist`` ONLY - never a bare ``AttributeError``
      - so a consumer's own descriptor or property raising one keeps
      raising: that is a programming error, not an absent row. On a
      non-nullable wire field the ``None`` return still surfaces through
      graphql-core's non-null completion guard, so a real absence stays an
      error, never a silent empty answer.

    Strictness: every resolver accepts ``info`` (Strawberry injects it
    automatically) and calls ``_check_n1`` whenever a strictness other
    than ``"off"`` is in force for the execution. ``_check_n1`` receives a
    ``FieldMeta``-derived relation-kind key so the many-side dispatch uses
    ``_prefetched_objects_cache`` exclusively and does not mis-classify
    a consumer-assigned attribute as "already loaded". A many side without its
    own prefetch entry is reported when its key column is deferred (building the
    manager reloads it); with the key loaded it asks the manager's ``all()``:
    an ``EmptyQuerySet`` (a NULL key) runs no query, and without a hook neither
    do rows Django already fetched (an MTI ancestor's prefetch), so neither is
    reported.

    Every single-valued branch that would otherwise reach a SYNCHRONOUS descriptor
    read under an async execution is gated on ``_will_lazy_load_single(...) and
    async_execution()`` and routed through one
    ``sync_to_async(thread_sensitive=True)`` hop.
    The lazy-load predicate is load-bearing, not
    belt-and-braces: an already-populated relation (optimizer ``select_related``
    or a warm ``fields_cache``) must stay on the direct read so the common
    optimized path does not pay a thread hop per row, and only the genuinely
    unloaded descriptor - the one that would raise
    ``SynchronousOnlyOperation`` - is offloaded. It is also asked FIRST, so a
    relation that needs no query is answered directly whatever executor is
    driving, and the executor is only consulted where a coroutine would
    actually be built.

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
    # registered target, or the secondary an annotation override names). Optimizer
    # prefetch planning applies the same type's hook to the child querysets of
    # relations it PLANS and to a consumer ``Prefetch`` it seals there; anything else
    # (no optimizer, an unplanned relation, a consumer's own unsealed cache) has not
    # passed through it (``_optimizer_scoped_relation`` draws that line). Identity
    # hooks stay on the fast path, keeping prefetched-cache behaviour. Read once, at
    # the first call: the published annotation exists only once Strawberry has
    # decorated ``parent_type``, after this resolver is attached.
    related_model = field_meta.related_model
    hook_types: list[type[DjangoType] | None] = []

    def visibility_type() -> "type[DjangoType] | None":
        if not hook_types:
            target = parent_definition.published_relation_target(field_name)
            hook_types.append(
                target.origin if target is not None and target.has_custom_get_queryset else None,
            )
        return hook_types[0]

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

        # The root's own columns the related manager reads its key from.
        key_attnames = relation_link(field).target_attnames

        def manager_source(
            root: object,
            info: Info[object, object],
            hook_type: "type[DjangoType] | None" = None,
        ) -> models.QuerySet[models.Model]:
            """Return the manager's ``all()``, reporting the read to strictness when it queries.

            The rows come from ``utils/querysets.py::related_manager_rows``, the read the
            ``<field>Connection`` sibling shares. Called for a read no prefetch entry of the
            instance serves, and for a hook re-read of one the optimizer did not plan, whose
            cache entry keeps strictness silent. A deferred key column is reported before
            the manager is built, since building it (many-to-many) or its ``all()`` (reverse
            FK) reloads the key. With the key loaded, an ``EmptyQuerySet`` (a NULL key) runs
            no query, and without a ``hook_type`` neither do rows Django already fetched (from
            Django 6.0, an MTI ancestor's many-to-many prefetch); a hook re-read queries those
            rows again.
            """
            deferred_fields: set[str] = (
                root.get_deferred_fields() if isinstance(root, models.Model) else set()
            )
            deferred = not deferred_fields.isdisjoint(key_attnames)
            report = partial(
                _check_n1,
                info,
                root,
                field_name,
                parent_type,
                kind=kind,
                cache_name=prefetch_cache_name,
            )
            if deferred:
                report()
            source = related_manager_rows(root, accessor_name, hook_type)
            if not deferred and not (
                isinstance(source, EmptyQuerySet)
                or (hook_type is None and source._result_cache is not None)
            ):
                report()
            return source

        def read_many(root: object, info: Info[object, object]) -> object:
            # Bound the queryset, not the list, so the LIMIT reaches SQL; rows Django
            # already fetched are bounded from memory (``resource_policy.py::bounded_rows``).
            return list(bounded_rows(manager_source(root, info), info))

        def many_resolver(root: object, info: Info[object, object]) -> object:
            # Prefetched path (the optimized norm): Django stores the rows under
            # ``_prefetched_objects_cache[prefetch_cache_name]`` - the same key the
            # N+1 probe uses. Read it directly and return Django's
            # materialized list, skipping the ``manager.all()`` QuerySet clone and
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
            hook_type = visibility_type()
            if hook_type is not None and not _optimizer_scoped_relation(
                info,
                parent_type,
                field_name,
                cached,
                hook_type,
            ):
                read_source = partial(manager_source, root, info, hook_type)
                return _visible_many_rows(read_source, hook_type, info)
            # Without a hook the cache is served too, unless another type's hook narrowed it.
            if cached is not None and (hook_type is not None or scoped_source(cached) is None):
                # The cache entry is a queryset holding the rows Django
                # fetched, so the prefetched path costs no query whichever
                # class the relation manager built.
                return bounded_rows(cached, info)
            # Building the manager queryset can read a deferred key column, so under
            # async the whole read takes one worker hop.
            if async_execution():
                return sync_to_async(read_many)(root, info)
            return read_many(root, info)

        return many_resolver

    # Absence containment for every single-valued descriptor read: the target's
    # ``DoesNotExist`` is the whole catch - never a bare ``AttributeError``, which
    # would swallow a consumer's own bug; a relation with no target model catches nothing.
    does_not_exist = () if related_model is None else (related_model.DoesNotExist,)

    def visible(related: object, info: Info[object, object], key: str | None) -> object:
        # ``related`` is served as read when it is an absent row, its target has no
        # custom hook, or it arrived already scoped by the optimizer's planned
        # ``Prefetch``; else it is re-checked through the hook. Strictness says nothing about
        # what the optimizer planned, so the scoped set decides in every mode.
        hook_type = visibility_type()
        if (
            hook_type is None
            or related is None
            or _optimizer_scoped_relation(
                info,
                parent_type,
                field_name,
                related,
                hook_type,
                precomputed_key=key,
            )
        ):
            return related
        return _visible_related_object(related, hook_type, info)

    def read_single(
        root: object,
        info: Info[object, object],
        attr: str,
        key: str | None,
    ) -> object:
        # ``key`` is the resolver key a caller already built, threaded so
        # ``info.path`` is walked once; ``None`` builds it on demand.
        if _will_lazy_load_single(root, attr) and async_execution():

            async def _resolve_async() -> object:
                try:
                    related: object = await sync_to_async(read_attr)(root, attr)
                except does_not_exist:
                    return None
                return await await_maybe(visible(related, info, key))

            return _resolve_async()

        try:
            related = read_attr(root, attr)
        except does_not_exist:
            return None
        return visible(related, info, key)

    if kind == "reverse_one_to_one":

        def reverse_one_to_one_resolver(root: object, info: Info[object, object]) -> object:
            check_deadline(info)
            _check_n1(info, root, field_name, parent_type, kind=kind, cache_name=accessor_name)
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
        context = getattr(info, "context", None)
        # FK-id elision (spec-015 Decision 7) and the N+1 probe both key off the
        # resolver key, which requires an ``info.path`` walk. Read both sentinels
        # first; when neither is active - the common request shape - skip the walk
        # entirely. When at least one is active, walk once and share the key
        # across both checks.
        elisions = (
            fk_id_elision_keys(context) if field_meta.attname is not None else _EMPTY_ELISIONS
        )
        planned = planned_resolver_keys(context)
        # The execution frame or subscription resolver scope supplies the mode
        # without another stash dispatch. Only when no scope is live does the
        # context stash answer - the direct-caller channel ``_check_n1`` reads,
        # so the fast path must not skip a mode that channel armed. ``None``
        # plus an absent plan means nothing armed the guard and there is no
        # plan to compare against, so the resolver-key walk is skipped. The
        # resolved mode threads into ``_check_n1`` below, which then re-reads
        # nothing.
        live_strictness = active_strictness()
        if live_strictness is None:
            live_strictness = stashed_strictness(context)
        if not elisions and planned is None and live_strictness == "off":
            return read_single(root, info, field_name, None)
        key = resolver_key(parent_type, field_name, runtime_path_from_info(info))
        elision_unsafe = False
        # The stash key proves some plan under this runtime path elided the
        # relation; a sibling concrete branch of an abstract ancestor selects
        # under the same path without a typename, so the stub serves only
        # when this field node's own selection is id-only as well.
        if (
            elisions
            and key in elisions
            and field_node_is_key_only(getattr(info, "_raw_info", None), field_meta)
        ):
            # spec-035 Decision 5: ``_build_fk_id_stub`` returns
            # ``_FK_ELISION_UNSAFE`` when the FK column is deferred (a consumer
            # ``.only(...)`` that dropped it) or the target model refuses the
            # pk-only stub. Treat that as not-elided and fall
            # through to the normal resolve so ``_check_n1`` (strictness) sees
            # the access instead of a silent per-row lazy load.
            stub = _build_fk_id_stub(root, field_meta)
            if stub is not _FK_ELISION_UNSAFE:
                return visible(stub, info, key)
            # The relation is in ``planned`` (the elision branch recorded it), so
            # ``_check_n1`` would short-circuit on the planned key and stay silent.
            # Force the lazy-load probe so the fallback is strictness-visible
            # rather than a silent planned-relation lazy load (Decision 5).
            elision_unsafe = True
        _check_n1(
            info,
            root,
            field_name,
            parent_type,
            kind=kind,
            cache_name=accessor_name,
            planned=planned,
            precomputed_key=key,
            force_unplanned=elision_unsafe,
            strictness=live_strictness,
        )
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

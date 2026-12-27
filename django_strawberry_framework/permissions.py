"""Call-time cascade visibility: ``apply_cascade_permissions`` (sync + async).

A consumer calls ``apply_cascade_permissions(cls, queryset, info)`` inside its
``DjangoType.get_queryset`` to make every single-column concrete forward
relation of ``cls``'s model respect its target type's own visibility: the type
``cls`` publishes the relation as (``published_relation_target``). The walk
is depth-1; transitive cascade (``Entry -> Item -> Category``) emerges because
each target's ``get_queryset`` may itself call the helper.

The traversal contract is fail-closed on every boundary the composed SQL
depends on:

- **Immutable traversal state.** A module-level ``ContextVar`` holds a frozen
  ``_TraversalState`` (root DB alias, active type tuple, edge-path frames).
  Each installed root, edge, or nested frame has a token reset in a
  ``finally``. The permitted zero-edge re-entry installs no frame. Request
  isolation holds under WSGI and ASGI. The async variant's ``sync_to_async``
  worker sees a copied context. The walk resets its tokens before asgiref
  restores the worker's resulting context to the awaiting task. On a
  cancellation asgiref before 3.14.0 restores the worker's context while the
  walk still runs, so the async wrapper puts its pre-call state back.
- **Cycles fail closed.** Re-entry into a type already on the active tuple
  raises a path-rich ``ConfigurationError`` (``AType.b -> BType.a -> AType``),
  because returning the queryset un-narrowed on re-entry would let a recursive
  graph skip the re-entered type's *outgoing* visibility edges -- a root row
  whose hidden relation was only reachable through the re-entry could
  survive. Recursive graphs are a consumer error; the recourse is
  ``fields=`` scoping on one participating hook. The one permitted re-entrant
  shape is an explicit zero-edge scope (``fields=[]``): it walks nothing and
  composes nothing, so a self-referential type's hook can cascade with
  ``fields=[]`` and the enclosing edge still binds the hook's direct
  narrowing.
- **Every registered target composes.** Each edge a registered type answers
  contributes a subquery built from every row of that type's model, in the
  class its default manager returns
  (``utils/querysets.py::related_queryset``, the rows the edge's forward
  descriptor loads, so a row the cascade keeps resolves its relation), and
  run through its ``get_queryset`` -- *including* identity hooks:
  registration, not a custom hook, puts a target inside the contract, and an
  identity target's subquery still drops a row whose key names no target row.
  A filtered ``_default_manager`` is not a visibility policy; a type that
  needs one declares it in its hook. Only an edge that resolves to no
  registered type is outside the visibility contract.
- **Hook returns are validated, then normalized.** The root source must be a
  ``QuerySet`` over the root type's concrete table, unsliced and without a
  filter on a window function value; a ``union()`` etc. is walked as its
  primary-key set, or refused when that set would change its rows. An
  ``annotate(...)`` / ``alias(...)`` on the root named like a walked edge is
  refused, since Django would test that alias in place of the key. A target
  hook may return a ``QuerySet`` or a ``Manager``, which is converted through
  ``.all()`` before validation. The hook queryset must be over the edge
  target's concrete table (proxy / concrete siblings are compatible; unrelated
  models and MTI child querysets are not), without a filter on a window
  function value (the refusal names the ``pk__in`` remedy), without a
  field-specific ``distinct(...)`` (likewise), unsliced (a ``union()`` etc. is
  served or refused as at the root), ungrouped (no aggregate ``annotate`` /
  ``values()`` grouping), and without an ``annotate(...)`` or
  ``extra(select=...)`` alias shadowing the target column. Re-projection is
  only sound where ``.values(...)`` changes the selected column, not the
  query's semantics. The annotation-alias check is security-critical: Django
  blocks a bare ``annotate(id=Value(pk))`` but permits
  ``values("x").annotate(id=Value(pk))`` (ungrouped, since ``Value`` is no
  aggregate), which would otherwise re-project to the injected constant and
  let a row pointing at a hidden target survive.
  The accepted queryset is re-projected to ``.values(target_field.attname)``
  so the membership test always binds the FK's actual target column --
  a consumer ``.values("name")`` / ``.values_list(...)`` projection (or a
  ``ForeignKey(to_field=...)`` edge fed a pk projection) cannot compare the
  wrong column.
- **One database.** The root alias is the root queryset's EXPLICIT alias (its
  ``.using(...)`` routing, or the active write pipeline's alias), never the
  router's answer to ``queryset.db``: each subquery compiles inline on
  whatever connection the outer query finally runs on, and Django refuses only
  an ``__in`` whose explicit alias differs from that connection (never an ``EXISTS``:
  a cascade of those alone follows a root moved to another alias after the walk). A
  pinned root seeds every edge base on its alias. An unrouted root (``None``) leaves
  manager routing in effect. A nested application's prepared source must
  match the outer root's explicit alias, including ``None``. An unrouted
  hook return under a pinned root is repinned to that alias. An explicitly
  routed hook return must match the root alias. Explicit routing under an
  unrouted root raises ``ConfigurationError`` for either source or return.
- **MTI parent links cascade.** The auto-generated ``<parent>_ptr``
  ``OneToOneField(parent_link=True)`` is a real single-column concrete forward
  edge; a child row whose MTI parent the parent type hides is dropped
  (excluding parent links would leave a hidden parent reachable through its
  child type).
- **Unsupported forward relations preflight.** A ``GenericForeignKey`` (or a
  forward ``ForeignObject`` that is not a ``ForeignKey``, of any width) can
  neither be composed as a single-column subquery nor safely skipped, so a full
  walk (``fields=None``) over a model carrying one fails before any visibility
  hook runs, and naming one in ``fields=`` fails at validation. The GFK's
  *backing* ``content_type`` FK is an ordinary single-column edge and may be
  selected explicitly; ``object_id`` is a scalar and never an edge. Reverse FK / reverse OneToOne,
  M2M, and ``GenericRelation`` stay outside parent-row cascade semantics and
  are skipped.
- **Only nullable edges get the null disjunct.** ``| Q(<edge>=None)`` (Django's null
  test of the link, which a target column named ``isnull`` cannot shadow as it shadows
  ``<edge>__isnull``) is added only when the Django field is nullable. The
  outermost walk tests such an edge by ``optimizer/predicates.py::link_among``, an
  ``EXISTS`` unless the hook's rows hold a query of their own or are locked by
  ``select_for_update()``; every other test is an ``__in``.

The per-edge target-hook invocation is delegated to
``utils/querysets.py::apply_type_visibility_sync`` so the package has ONE place
that runs a sync ``get_queryset`` and rejects an async hook with
``SyncMisuseError`` (the coroutine is closed first) -- a visibility-hook-routing
mistake is a data-leak bug, so the routing is not re-decided here. The async
twin wraps the single sync walk in one
``sync_to_async(thread_sensitive=True)`` worker so
blocking consumer-hook work (e.g. ``user.has_perm(...)`` permission-table
reads) stays off the event loop; there is no second async walk implementation.
An ``async def`` target hook therefore raises ``SyncMisuseError`` from both
variants -- inside the wrapped worker thread there is still no awaiting
context.
"""

from __future__ import annotations

import dataclasses
from contextvars import ContextVar
from functools import lru_cache
from typing import TYPE_CHECKING, NamedTuple, TypeVar

from asgiref.sync import sync_to_async
from django.db import models
from django.db.models import Q

from .exceptions import ConfigurationError
from .optimizer.predicates import link_among
from .utils import introspection
from .utils._narrowing import is_str, is_text_atom, iter_of
from .utils._queryset_private import queryset_db
from .utils.lazy import unwrap_lazy_object

# ``apply_type_visibility_sync`` runs a target's ``get_queryset`` and rejects an
# async hook with ``SyncMisuseError`` (the coroutine closed first); the cascade
# reuses it as the per-edge probe so the package keeps ONE sync-misuse site
# (spec-034 Decision 10). The runner is also the shared sealed visibility boundary:
# it owns the hook-result shape / concrete-table / alias contract (Manager
# coercion, the shape checks, a fresh clone of the hook's return, alias pinned at
# construction, explicit cross-alias rejection), its defect codes rendered through the
# cascade's per-edge error seam (``_edge_error_renderer``). Two checks of a return stay
# cascade-local: the RE-PROJECTION battery (the rejections that exist because the cascade calls
# ``.values(...)``) and the refusal of an explicitly routed return under an unrouted
# root, whose routing the boundary keeps.
from .utils.querysets import (
    _CASCADE_SEAL_POLICY,
    SyncMisuseError,
    _defect_message,
    _prepared_visibility_source,
    apply_type_visibility_sync,
    model_for,
    related_queryset,
)
from .utils.relations import is_forward_single_relation, is_single_column_foreign_key

if TYPE_CHECKING:
    from collections.abc import Callable, Iterable
    from collections.abc import Set as AbstractSet

    from .types.base import DjangoType
    from .utils.typing import ForeignKeyField

# ``SyncMisuseError`` is re-exported so the cascade's own error surface is
# importable from this module (``from django_strawberry_framework.permissions
# import SyncMisuseError``) without reaching into the private ``utils`` package.
# It is already in the package-root ``__all__`` via ``types``, so this adds no new
# public name.
__all__ = ("SyncMisuseError", "aapply_cascade_permissions", "apply_cascade_permissions")

_QS = TypeVar("_QS", bound=models.QuerySet[models.Model, object])

_ASYNC_RECOURSE = (
    "apply_cascade_permissions walks target hooks synchronously and "
    "aapply_cascade_permissions wraps that same sync walk, so neither "
    "can await an async target hook; make this target type's "
    "get_queryset sync, or pass fields= to skip the async-hooked edge."
)


@dataclasses.dataclass(frozen=True)
class _TraversalState:
    """Immutable per-walk traversal state carried by the ``ContextVar``.

    ``alias`` is the root call's explicit DB alias (the sealed root's ``_db``
    or the write pipeline's alias; ``None`` for an unrouted root) -- every edge
    base is seeded on it and every nested application and hook return is
    validated against it. ``active`` is
    the ordered tuple of in-flight ``DjangoType`` classes; re-entry into a
    member raises the fail-closed cycle error. ``path`` is the ordered
    ``"TypeName.edge"`` frame tuple rendering the path-rich cycle message.
    Frozen so a frame can only *replace* the state through a token-scoped
    ``set``/``reset`` pair -- no in-place mutation can survive an exception or
    leak into a sibling frame.
    """

    alias: str | None
    active: tuple[type[DjangoType], ...]
    path: tuple[str, ...]


# ``None`` means "no walk in flight" -- the next call is the root and installs a
# fresh state. A ``_TraversalState`` means "walk in flight". Every installed
# frame's token is reset in a ``finally``, including if a consumer hook raises.
# The permitted zero-edge re-entry installs no frame. In the async variant
# asgiref copies the context to the worker, then restores the resulting
# context to the awaiting task after the walk's token resets. When the task is
# cancelled, asgiref before 3.14.0 restores it while the walk still runs:
# ``aapply_cascade_permissions`` puts the pre-call state back then.
_cascade_state: ContextVar[_TraversalState | None] = ContextVar("_cascade_state", default=None)


class _EdgePlan(NamedTuple):
    """One model's cached relation-descriptor classification.

    ``cascadable`` is the tuple of single-column concrete forward FK / OneToOne
    fields (MTI parent links included) the walk composes. ``unsupported`` is
    the tuple of forward-relation *names* the cascade can neither compose nor
    safely skip (``GenericForeignKey``, a forward ``ForeignObject`` that is not
    a ``ForeignKey`` of any width): a full walk over a model carrying one fails closed before any
    hook runs, and ``fields=`` naming one fails at validation.
    """

    cascadable: tuple[ForeignKeyField, ...]
    unsupported: tuple[str, ...]


@lru_cache(maxsize=1024)
def _edge_plan(model: type[models.Model]) -> _EdgePlan:
    """Return ``model``'s cached relation-descriptor plan.

    Django model metadata is immutable after app loading, while cascade hooks
    run per request. Classify ``model._meta.get_fields()`` once per model so
    ``fields=`` validation, the preflight, and the walk share one metadata
    slice. The bounded cache keeps synthetic/dynamic test models from growing
    this process-wide helper without limit; eviction is correctness-neutral
    because the plan can always be recomputed.

    This is the single definition of "cascadable edge" -- the full walk, the
    ``fields=`` validator, and the preflight all key off this plan, so scope
    cannot drift. The edge test is ``utils/relations.py::is_single_column_foreign_key``:
    a cascade edge is one membership test over one column, the same one-column
    contract the optimizer's correlated fetch links gate on. MTI ``<parent>_ptr``
    parent links pass it (a hidden MTI parent must hide its child row, so the
    parent link cascades like any other O2O edge); reverse relations, M2M,
    ``GenericForeignKey``, ``GenericRelation`` and plain ``ForeignObject``
    relations of any width do not.
    """
    cascadable: list[ForeignKeyField] = []
    unsupported: list[str] = []
    for field in model._meta.get_fields():
        if is_single_column_foreign_key(field):
            cascadable.append(field)
        elif is_forward_single_relation(field):
            unsupported.append(field.name)
    return _EdgePlan(cascadable=tuple(cascadable), unsupported=tuple(unsupported))


def _validate_fields(model: type[models.Model], fields: Iterable[str] | None) -> set[str] | None:
    """Resolve ``fields`` to the set of edge names to walk, validating loudly.

    ``None`` returns ``None`` (a sentinel meaning "walk every cascadable edge",
    distinct from ``fields=[]`` which returns an empty set -- a defined no-op). A
    bare string is rejected up front: a string iterates as its characters, so
    ``fields="item"`` would otherwise validate ``'i'``, ``'t'``, ``'e'``,
    ``'m'`` and surface a misleading per-character error that hides the missing
    brackets. The refusal covers every text atom (``utils/_narrowing.py::is_text_atom``):
    text, a bytes-like value, and a lazy translation ``Promise`` such as
    ``gettext_lazy("item")``, which walks its text the same way; every ``Promise``
    counts whatever result class it wraps, so a ``lazy(..., list)`` value is
    refused too. A ``SimpleLazyObject`` is judged as the object it stands for
    (``utils/lazy.py::unwrap_lazy_object``), so one over a list is that list and
    one over text the bare-string refusal. A non-iterable value (``fields=1``) or a non-string entry
    (``fields=[1]`` / ``fields=[["item"]]``) likewise raises ``ConfigurationError``
    naming the field-name-iterable contract rather than escaping as a raw
    ``TypeError`` from ``set(...)``. The iterator ``iter()`` returns is the consumer's
    and runs untouched: whatever it raises, a ``TypeError`` included, propagates.
    Otherwise every supplied name must be a cascadable edge. A name matching an
    *unsupported* forward relation (``GenericForeignKey`` / ``ForeignObject``) raises
    the dedicated no-cascade-semantics error; other unknown or
    known-but-non-cascadable names raise ``ConfigurationError`` naming the
    offending entry, the model, and the cascadable set. A cascadable name whose
    edge resolves to no registered type validates clean here and is skipped by the
    walk's per-edge gate (spec-034 Decision 9).
    """
    unwrapped = unwrap_lazy_object(fields)
    if unwrapped is None:
        return None
    if is_text_atom(unwrapped):
        raise ConfigurationError(
            f"apply_cascade_permissions fields= must be a non-string iterable of "
            f"field names, not the bare string {unwrapped!r}; wrap it in a list "
            f"(fields=[{unwrapped!r}]).",
        )
    try:
        # ``iter()`` alone answers the shape: a non-iterable (``fields=1``) raises here,
        # while an iterable with unhashable entries (``fields=[["item"]]``) iterates
        # fine and is caught by the string check below -- so a malformed shape never
        # escapes as a raw ``TypeError`` from ``set(...)``.
        iterator = iter_of(unwrapped)
    except TypeError as exc:
        raise ConfigurationError(
            f"apply_cascade_permissions fields= must be a non-string iterable of "
            f"field names; got {unwrapped!r}.",
        ) from exc
    # The consumer's iterator runs outside the arm, so what it raises propagates.
    entries = list(iterator)
    # ``fields`` is the public ``Iterable[str]`` contract of ``apply_cascade_permissions``;
    # this validates a caller breaking it
    non_strings = [entry for entry in entries if not is_str(entry)]
    if non_strings:
        raise ConfigurationError(
            f"apply_cascade_permissions fields= entries must be field-name strings; "
            f"got non-string entries {non_strings!r}.",
        )
    requested: set[str] = {entry for entry in entries if is_str(entry)}
    plan = _edge_plan(model)
    unsupported = requested.intersection(plan.unsupported)
    if unsupported:
        raise ConfigurationError(
            f"apply_cascade_permissions fields={sorted(unsupported)!r} on "
            f"{introspection.name(model)} have no single-column cascade semantics: a "
            f"GenericForeignKey or a ForeignObject that is not a ForeignKey cannot "
            f"be composed as a visibility subquery. Select a real backing FK edge "
            f"where it has one (for a GFK, the content_type edge) or drop the entry.",
        )
    cascadable = frozenset(field.name for field in plan.cascadable)
    unknown = requested - cascadable
    if unknown:
        raise ConfigurationError(
            f"apply_cascade_permissions fields={sorted(unknown)!r} on "
            f"{introspection.name(model)} are not cascadable; the cascadable edges are "
            f"{sorted(cascadable)!r}.",
        )
    return requested


def _root_error_renderer(
    cls: type[DjangoType],
    model: type[models.Model],
) -> Callable[[str, str], str]:
    """Build the cascade's error renderer for the shared visibility SOURCE boundary.

    The twin of :func:`_edge_error_renderer`, for the other end of the helper:
    ``apply_cascade_permissions`` seals its root through
    ``utils/querysets.py::_prepared_visibility_source``, which owns the
    shape / concrete-table / composability contract but words its
    defaults for ``apply_type_visibility``. The consumer never called that
    function -- they called this one, from inside their own ``get_queryset`` --
    so this seam attributes every defect the seal reports to this call.

    The cascade seals under ``_CASCADE_SEAL_POLICY``: ``require_model_rows``
    off (a ``.values()`` root is the cascade's supported input, exactly as it is
    for a hook return), ``reject_sliced`` on (the walk narrows by
    ``.filter(...)``, which Django refuses after a slice, so accepting one would
    leak a raw ``TypeError`` mid-walk instead of the fail-closed configuration
    error); a combinator is walked as its primary-key set, which takes
    ``.filter(...)``, and a combinator that set would change fails closed. The
    reachable codes are therefore ``type``, ``table``, ``sliced``, ``windowed`` and
    ``combined``, and ``prefetch``: the first three are worded here, the others by
    ``_defect_message`` for every site.
    """

    def _render(code: str, detail: str) -> str:
        name = introspection.name(cls)
        return _defect_message(
            {
                "type": (
                    f"apply_cascade_permissions requires a QuerySet of {introspection.name(model)} "
                    f"rows for {name}; got {detail}. Pass the "
                    f"get_queryset hook's queryset (a Manager needs .all(); a list has "
                    f"no lazy query to compose into)."
                ),
                "table": (
                    f"apply_cascade_permissions for {name} requires a QuerySet "
                    f"over {introspection.name(model)}'s concrete table; got a {detail} queryset."
                ),
                "sliced": (
                    f"apply_cascade_permissions for {name} got a sliced "
                    f"queryset; the cascade narrows by .filter(...), which cannot be "
                    f"applied after a slice. Cascade first, slice after."
                ),
            },
            (code, detail),
            f"The apply_cascade_permissions root for {name}",
            (f"apply_cascade_permissions for {name} got", "root queryset", model),
        )

    return _render


def _edge_error_renderer(
    target_type: type[DjangoType],
    field: ForeignKeyField,
    alias: str | None,
) -> Callable[[str, str], str]:
    """Build the cascade's error renderer for the shared visibility boundary.

    The boundary owns the hook-result shape / concrete-table / alias /
    composability checks (``utils/querysets.py::_normalized_visibility_result``);
    this seam keeps the cascade's path-rich per-edge prose on those failures, but for
    a ``Manager`` whose ``all()`` returns no ``QuerySet``, which the coercion words.
    The ``type`` / ``table`` / ``alias`` / ``sliced`` wordings are the
    cascade's established strings, ``combined``, ``windowed`` and ``distinct_on`` share
    the boundary's texts (``utils/querysets.py::_SHARED_CLAUSES``). The cascade runs
    under ``_CASCADE_SEAL_POLICY``, whose ``require_model_rows=False`` means the
    boundary never raises the ``projection`` code here - a ``.values()`` return
    is the cascade's supported input, not a defect - while its
    ``reject_sliced`` surfaces the sliced shape. The seal refuses a combinator
    whose primary-key set would change its rows, under every policy. ``_walk``
    renders the ``alias`` wording itself for an unrouted root.
    """

    def _render(code: str, detail: str) -> str:
        edge = f"{introspection.name(field.model)}.{field.name}"
        name = introspection.name(target_type)
        return _defect_message(
            {
                "type": (
                    f"{name}.get_queryset must return a QuerySet for "
                    f"the cascade subquery on {edge}; "
                    f"got {detail}."
                ),
                "table": (
                    f"{name}.get_queryset returned a {detail} "
                    f"queryset for the cascade subquery on "
                    f"{edge}, which targets "
                    f"{introspection.name(field.related_model)}; the subquery must stay on the "
                    f"target's concrete table (proxy siblings are compatible, MTI "
                    f"children are not)."
                ),
                "sliced": (
                    f"{name}.get_queryset returned a sliced queryset "
                    f"for the cascade subquery on "
                    f"{edge}; a LIMIT/OFFSET visibility "
                    f"predicate is row-order-dependent and cannot compose as a "
                    f"visibility subquery."
                ),
                "alias": (
                    f"{name}.get_queryset returned a queryset on alias "
                    f"{detail!r} for the cascade subquery on "
                    f"{edge}, but {_root_alias_phrase(alias)}; a cascade cannot "
                    f"compose cross-database subqueries."
                ),
            },
            (code, detail),
            f"The {name}.get_queryset return for the cascade subquery on {edge}",
            (
                f"{name}.get_queryset returned",
                f"queryset for the cascade subquery on {edge}",
                field.related_model,
            ),
        )

    return _render


def _validated_target_subquery(
    target_type: type[DjangoType],
    target_qs: models.QuerySet[models.Model, object],
    field: ForeignKeyField,
) -> models.QuerySet[models.Model, dict[str, object]]:
    """Validate a hook return's SQL composability and normalize it to the edge's target column.

    The hook return becomes the rows of the edge's membership test -- a row-visibility
    predicate -- so a shape that would compare the wrong column is re-projected
    to the right one or fails closed here, before composition. The shared visibility boundary
    (``utils/querysets.py::_normalized_visibility_result``, reached through
    ``apply_type_visibility_sync`` with the cascade's error renderer) already
    owns the shape / concrete-table contract, the alias contract of a pinned
    root, and the composability answers that are not re-projection-specific: it
    refuses ``sliced`` under ``_CASCADE_SEAL_POLICY`` and, under every policy,
    ``windowed`` and ``distinct_on``, and it rewrites a combinator to its
    primary-key set, or refuses it as ``combined`` when that set would change
    its rows. ``_walk`` refuses an explicitly routed return under an unrouted
    root. By the time a return reaches this function it is a real ``QuerySet``
    on the target's concrete table, on the root's explicit alias, unsliced,
    unwindowed, without ``DISTINCT ON`` and never a combinator. What this
    function adds is the RE-PROJECTION battery, the rejections that exist only
    because it calls ``.values(...)``. The accepted queryset is re-projected to
    ``.values(field.target_field.attname)`` so the membership test always
    binds the FK's actual target column: a consumer ``.values(...)`` /
    ``.values_list(...)`` projection is overridden rather than trusted, and a
    ``ForeignKey(to_field=...)`` edge compares its ``to_field`` column, never
    a stray pk projection.

    Re-projection is only sound where ``.values(...)`` merely changes the
    selected column. Shapes where it changes *semantics* are rejected instead
    of "repaired": a grouped queryset (aggregate ``annotate`` / ``values()``
    grouping) would gain a different ``GROUP BY``, which can widen the
    visible set; an ``extra(select={...})`` or ``annotate(...)`` alias shadowing
    the target column would make ``.values(...)`` select the alias expression, not
    the model column. The combined-queryset case is answered one layer up, in the
    seal, because a combinator also blocks the cascade's ``.filter(...)``
    narrowing at the root: the seal hands the cascade the combinator's
    primary-key set, whose ``.values(...)`` re-projection binds one column of
    one table, and refuses a combinator whose row set that rewrite would
    change.
    """
    if target_qs.query.group_by is not None:
        raise ConfigurationError(
            f"{introspection.name(target_type)}.get_queryset returned a grouped "
            f"(aggregate-annotated) queryset for the cascade subquery on "
            f"{introspection.name(field.model)}.{field.name}; re-projecting a grouped "
            f"queryset changes its GROUP BY and can widen the visible set. "
            f"Return plain rows and let the cascade project the edge's target "
            f"column.",
        )
    attname = field.target_field.attname
    if attname in target_qs.query.annotations or attname in target_qs.query.extra:
        # A non-aggregate annotation (or extra-select) aliased to the edge's
        # target column shadows it on re-projection: ``.values(attname)`` would
        # emit the alias expression, not the model column. ``annotate`` is the
        # security-critical vector -- Django blocks a bare
        # ``annotate(id=Value(pk))`` (name conflicts with the field), but
        # ``values("name").annotate(id=Value(pk))`` is permitted, stays
        # ungrouped (``Value`` is not an aggregate, so ``group_by`` is None),
        # and would otherwise compose ``target_id IN (SELECT <pk> AS id ...)``,
        # letting a row pointing at a hidden target survive. Fail closed; a
        # differently-named annotation (never re-projected) is unaffected.
        source = "annotate(...)" if attname in target_qs.query.annotations else "extra(select=...)"
        raise ConfigurationError(
            f"{introspection.name(target_type)}.get_queryset returned a queryset whose "
            f"{source} alias shadows the {attname!r} column for the cascade "
            f"subquery on {introspection.name(field.model)}.{field.name}; re-projecting to "
            f"{attname!r} would select the alias expression, not the model "
            f"column. Return plain rows and let the cascade project the edge's "
            f"target column.",
        )
    return target_qs.values(attname)


def _root_alias_phrase(alias: str | None) -> str:
    """Describe the cascade root's explicit alias for an off-alias error."""
    if alias is None:
        return (
            "the root cascade is unrouted, so its subqueries compile on whichever "
            "database the outer query runs on and must stay unrouted too"
        )
    return f"the root cascade is pinned to {alias!r}"


def _cycle_error(state: _TraversalState, cls: type[DjangoType]) -> ConfigurationError:
    """Build the path-rich fail-closed cycle error for re-entry into ``cls``."""
    path = " -> ".join((*state.path, introspection.name(cls)))
    return ConfigurationError(
        f"apply_cascade_permissions detected a cascade visibility cycle: {path}. "
        f"A recursive cascade graph fails closed (a silently broken cycle would "
        f"skip the re-entered type's outgoing visibility edges); pass fields= in "
        f"one participating hook to break the cycle explicitly.",
    )


def apply_cascade_permissions(
    cls: type[DjangoType],
    queryset: _QS,
    info: object,
    fields: Iterable[str] | None = None,
) -> _QS:
    """Narrow ``queryset`` so each forward relation respects its target visibility.

    Call from inside a ``DjangoType.get_queryset`` (spec-034 Decision 5). Walks
    ``cls``'s model single-column concrete forward FK / OneToOne edges (MTI
    parent links included), asks for each edge the type ``cls`` publishes the relation
    as (``types/definition.py::DjangoTypeDefinition.published_relation_target``: the
    secondary its annotation names, else the target model's primary or only type, for a
    relation left out of ``Meta.fields`` too), runs that type's ``get_queryset`` against every
    target model row, the ones the edge's descriptor loads (seeded on the root
    call's explicit DB alias when pinned, otherwise leaving manager routing in
    effect -- identity hooks included), and intersects ``Q(<edge>__in=<visible>)`` into
    ``queryset``. A nullable edge adds ``| Q(<edge>=None)``, and its membership test may be
    an ``EXISTS`` over the same rows (spec-034 Decision 7).
    Edges that resolve to no registered type are skipped -- there is no
    visibility policy to apply. Returns a fresh instance of ``queryset``'s own
    class, same model and row type (a project ``QuerySet`` subclass in, that
    subclass out), so a project ``QuerySet`` method chains after the cascade;
    the narrowing is that class's own ``filter``. The helper leaves evaluation,
    ordering, and projection of the caller's queryset to the caller. Visibility
    predicates compile as inline subqueries in the caller's ``SELECT``
    (spec-034 Decision 7). Target hooks run while building the queryset and
    may perform their own database reads.

    Args:
        cls: the owning ``DjangoType`` (its ``.model`` is the walk root).
        queryset: the caller's already-visibility-filtered queryset (a real
            ``QuerySet`` over the model's concrete table).
        info: the Strawberry resolver ``info`` (threaded into each target hook).
        fields: optional iterable of model field names scoping the walk to those
            edges; ``None`` walks every cascadable edge, ``[]`` cascades nothing.
            A bare string raises (spec-034 Decision 9).

    Raises:
        ConfigurationError: a ``queryset`` that is not a ``QuerySet``, is over
            another concrete table, is sliced (the walk narrows by
            ``.filter(...)``, which Django refuses after a slice), filters on a
            window function's value, is a combinator whose primary-key set would
            change its rows, has an ``annotate(...)`` / ``alias(...)`` named like
            an edge the walk narrows by, or is explicitly routed off an open
            write pipeline's alias; a ``fields=`` that is a bare string, is not
            iterable, or holds a non-string entry or a name that is unknown,
            non-cascadable, or an unsupported forward relation; a full walk over
            a model carrying an unsupported forward relation
            (``GenericForeignKey`` / ``ForeignObject`` -- preflighted before any
            hook runs); a cascade cycle (fail-closed, path-rich); a nested
            application's prepared source with an alias differing from the
            outer root's explicit alias (including ``None``); a hook return
            explicitly routed off that alias, including under an unrouted root
            (an unrouted return under a pinned root is repinned to it); a hook
            return that is not an unsliced, ungrouped, non-column-shadowing
            queryset over the edge target's concrete table, that adds a
            field-specific ``distinct(...)``, that filters on a window function's
            value, or that is a combinator whose primary-key set would change its
            rows; a ``Prefetch`` child, on ``queryset`` or on a hook return, that
            the visibility boundary refuses.
        SyncMisuseError: a target type's ``get_queryset`` is ``async def``. The
            async twin ``aapply_cascade_permissions`` wraps this same sync walk, so
            it raises identically -- the recourse is to make the target hook sync,
            or pass ``fields=`` to skip the async-hooked edge (spec-034 Decision 10).

    """
    model = model_for(cls)
    # The root runs through the shared visibility source check before the walk
    # narrows it, so a refused shape fails as a typed configuration error rather
    # than mid-walk. The cascade's own renderer keeps the seal's defects
    # attributed to THIS call. ``_CASCADE_SEAL_POLICY`` makes a
    # ``.values()`` root supported input and keeps the seal's refusal of a sliced
    # one, which ``.filter(...)`` cannot narrow. Under every policy the seal refuses
    # a windowed root and serves a combined one as its primary-key set, or refuses
    # it when that set would change its rows.
    sealed, root_alias = _prepared_visibility_source(
        cls,
        queryset,
        render_error=_root_error_renderer(cls, model),
        policy=_CASCADE_SEAL_POLICY,
    )
    names_to_walk = _validate_fields(model, fields)
    plan = _edge_plan(model)
    if names_to_walk is None and plan.unsupported:
        # Preflight: fail before any visibility hook runs. A full walk cannot
        # compose these edges and must not silently skip them.
        raise ConfigurationError(
            f"apply_cascade_permissions cannot walk every edge of {introspection.name(model)}: "
            f"forward relation(s) {sorted(plan.unsupported)!r} have no "
            f"single-column cascade semantics (a GenericForeignKey or a ForeignObject "
            f"that is not a ForeignKey cannot be composed as a visibility subquery, and "
            f"skipping one would leak rows pointing at hidden targets); pass "
            f"fields= naming the edges to walk explicitly.",
        )

    state = _cascade_state.get()
    if state is None:
        # The EXPLICIT alias, never ``queryset.db``: an unrouted root's router
        # answer here is not where the composed query runs once a caller (a
        # ``Prefetch`` onto a sharded parent) binds it, and an ``__in`` pinned
        # to that answer would be refused there as cross-database.
        state = _TraversalState(alias=root_alias, active=(cls,), path=())
    else:
        if root_alias != state.alias:
            raise ConfigurationError(
                f"apply_cascade_permissions nested walk for {introspection.name(cls)} runs on "
                f"alias {root_alias!r} but {_root_alias_phrase(state.alias)}; a cascade "
                f"cannot compose cross-database subqueries.",
            )
        if cls in state.active:
            if names_to_walk == set():
                # The documented cycle-breaking recourse: an explicit zero-edge
                # scope (``fields=[]``) walks nothing and composes nothing, so
                # a re-entrant application of it is provably non-recursive --
                # the enclosing edge's subquery carries exactly the hook's own
                # direct narrowing. Any re-entry that would walk an edge (a
                # full walk or a non-empty subset) stays fail-closed below.
                return sealed
            raise _cycle_error(state, cls)
        state = dataclasses.replace(state, active=(*state.active, cls))
    token = _cascade_state.set(state)
    try:
        return _walk(cls, model, sealed, info, names_to_walk, state)
    finally:
        _cascade_state.reset(token)


def _walk(
    cls: type[DjangoType],
    model: type[models.Model],
    queryset: _QS,
    info: object,
    names_to_walk: AbstractSet[str] | None,
    state: _TraversalState,
) -> _QS:
    """Intersect one visibility constraint per qualifying edge of ``model``.

    The caller owns the walk-frame lifecycle (state install / cycle raise /
    token reset); this function composes the per-edge subqueries and owns the
    per-edge frame: each target-hook invocation runs under a token-scoped state
    carrying the ``"TypeName.edge"`` path frame, so a nested cascade inside the
    hook renders the full path on a cycle and the frame unwinds on any
    exception. A root alias named like a walked edge is refused before the
    first target hook runs. ``names_to_walk`` is ``None`` for the full walk or a validated
    edge-name set for the ``fields=`` scoped walk.
    """
    # The owner of "which type serves this relation", so the edge and the field agree.
    published = cls.__django_strawberry_definition__.published_relation_target
    walked = [
        (field, target)
        for field in _edge_plan(model).cascadable
        if (names_to_walk is None or field.name in names_to_walk)
        and (target := published(field.name)) is not None
    ]
    # Django reads a condition's first name as an annotation before a field, so the edge's
    # test would compare the alias's value and let a hidden target's row stay.
    for field, _target in walked:
        if field.name in queryset.query.annotations:
            raise ConfigurationError(
                f"The apply_cascade_permissions root for {introspection.name(cls)} has an "
                f"annotate(...) or alias(...) name {field.name!r}, which shadows the relation "
                "the cascade narrows by. Rename it, or annotate after the cascade.",
            )
    conditions: list[Q] = []
    for field, target in walked:
        render = _edge_error_renderer(target.origin, field, state.alias)
        edge_state = dataclasses.replace(
            state,
            path=(*state.path, f"{introspection.name(cls)}.{field.name}"),
        )
        edge_token = _cascade_state.set(edge_state)
        try:
            target_qs = apply_type_visibility_sync(
                target.origin,
                related_queryset(target.model, using=state.alias),
                info,
                async_recourse=_ASYNC_RECOURSE,
                render_error=render,
                policy=_CASCADE_SEAL_POLICY,
            )
        finally:
            _cascade_state.reset(edge_token)
        # The seal repins an unrouted return onto a pinned root and refuses a
        # divergent one; under an unrouted root it keeps the hook's own routing,
        # which an inline subquery cannot honor, so refuse it here.
        routed = queryset_db(target_qs)
        if state.alias is None and routed is not None:
            raise ConfigurationError(render("alias", routed))
        subquery = _validated_target_subquery(target.origin, target_qs, field)
        condition = (
            link_among(field, subquery)
            if field.null and not state.path
            else Q(**{f"{field.name}__in": subquery})
        )
        conditions.append(condition | Q(**{field.name: None}) if field.null else condition)
    # One `.filter` call: each call clones the whole outer query, so compose once
    # after the walk instead of once per edge.
    if conditions:
        queryset = queryset.filter(*conditions)
    return queryset


async def aapply_cascade_permissions(
    cls: type[DjangoType],
    queryset: _QS,
    info: object,
    fields: Iterable[str] | None = None,
) -> _QS:
    """Run the ``apply_cascade_permissions`` walk off the event loop.

    Wraps the single sync walk in ``sync_to_async`` so blocking
    consumer-hook work (permission-table reads inside a target type's
    ``get_queryset``) never runs on the event loop. Asgiref copies the context
    to the worker thread. The sync walk resets the tokens for each installed
    cascade frame before asgiref restores the resulting context to the awaiting
    task. On a cancellation asgiref before 3.14.0 restores the worker's
    context while the walk is still running, which would copy the installed
    traversal frames into the awaiting task; from 3.14.0 it restores only a
    finished worker's context. The pre-call traversal state is restored here
    before a cancellation propagates, so a later cascade in the same task starts
    clean on every version. The permitted zero-edge re-entry
    installs no frame. An ``async def``
    target hook still raises ``SyncMisuseError`` (no awaiting
    context inside the thread); narrow with ``fields=`` to skip an
    async-hooked edge (spec-034 Decision 10).
    """
    state_before = _cascade_state.get()
    try:
        return await sync_to_async(apply_cascade_permissions)(cls, queryset, info, fields)
    except BaseException:
        # Incl. asyncio.CancelledError: asgiref before 3.14.0 then restores the
        # running worker's context, copying installed frames into this task. From
        # 3.14.0 no frame reaches it and this sets the value it already holds.
        _ = _cascade_state.set(state_before)
        raise

"""Optimizer <-> resolver context hand-off: the optimizer's stash keys and its per-execution frame.

The shape-agnostic read / write / delete dispatch lives in
``utils/context.py`` and is shared with the request resource policy
(``resource_policy.py``); this module owns the optimizer's key vocabulary, its
request-context mirror reset, and the per-execution frame every other module in the
subpackage reads its own scratch out of. ``get_context_value`` and
``stash_on_context`` are re-exported so the whole hand-off is addressable from
this module.

Subscription resolvers also bind a lightweight correctness scope after the
execution frame closes. It carries strictness and operation-owned stashes only;
execution and graph memo lifetimes stay with their executing hooks. Both scopes
are tied to the current native runner so nested operations without an optimizer
cannot inherit an enclosing operation's declarations.

The frame is here rather than in ``extension.py`` because its readers cannot
import that module: the walker, the selection adapter and the nested-fetch
strategy are all below the extension in the dependency order, and none owns a
``ContextVar`` of its own for state whose lifetime is the extension's to
decide. One frame, opened and closed at ``on_execute``, is that lifetime written
once.
"""

from __future__ import annotations

import contextlib
from contextvars import ContextVar, Token
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, NamedTuple

from django_strawberry_framework.extensions.operation_state import operation_scope
from django_strawberry_framework.utils._narrowing import (
    is_set_or_frozenset,
    require,
    require_instance,
)
from django_strawberry_framework.utils.context import (
    clear_context_key,
    get_context_value,
    stash_on_context,
)

if TYPE_CHECKING:
    from collections.abc import Callable, Generator, Iterable, Mapping, Sequence
    from collections.abc import Set as AbstractSet
    from typing import TypeAlias

    from django.db import models
    from graphql import FieldNode, GraphQLResolveInfo, GraphQLType
    from strawberry.types.nodes import Selection

    from django_strawberry_framework.types.base import DjangoType

    from .extension import DjangoOptimizerExtension
    from .nested_fetch import NestedConnectionStrategy
    from .plans import OptimizationPlan, PlannedWindow

    #: One variable value frozen for the plan-cache key
    #: (``extension.py::_hashable_variable_value``): a ``(tag, type id, payload)``
    #: triple whose payload is the hashable value itself, a nested frozen
    #: structure, or an opaque ``object()`` token.
    FrozenVariableValue: TypeAlias = tuple[str, int, object]
    #: The operation-constant plan-cache-key parts: the rendered document key, the
    #: frozen ``(variable name, value)`` pairs that can change a plan, the effective
    #: connection cap and the executing schema's token.
    CacheKeyParts: TypeAlias = tuple[str, frozenset[tuple[str, FrozenVariableValue]], int, object]
    #: The full plan-cache key (``extension.py::DjangoOptimizerExtension._build_cache_key``).
    PlanCacheKey: TypeAlias = tuple[
        str,
        frozenset[tuple[str, FrozenVariableValue]],
        type[models.Model],
        tuple[tuple[str, str | None], ...],
        type[DjangoType] | None,
        int,
        object,
        bool,
    ]
    #: A converted-selection memo key: one field node's id, or a group's ids.
    ConvertedMemoKey: TypeAlias = int | tuple[int, ...]
    #: What a resolving connection asks of its own selection.
    SelectionQuestion: TypeAlias = Callable[[GraphQLResolveInfo[object]], bool]
    #: A kept answer's key: the question, the resolved field's return type, the id of
    #: the operation's variable values and the ids of the field nodes.
    SelectionAnswerKey: TypeAlias = tuple[SelectionQuestion, GraphQLType, int, tuple[int, ...]]
    #: A kept answer, with the variable values and field nodes whose ids its key holds.
    SelectionAnswer: TypeAlias = tuple[bool, object, Sequence[FieldNode]]

__all__ = (
    "DST_OPTIMIZER_FK_ID_ELISIONS",
    "DST_OPTIMIZER_KEYS",
    "DST_OPTIMIZER_LOOKUP_PATHS",
    "DST_OPTIMIZER_PLAN",
    "DST_OPTIMIZER_PLANNED",
    "DST_OPTIMIZER_STRICTNESS",
    "active_nested_strategy",
    "active_optimizer",
    "active_strictness",
    "begin_execution_frame",
    "cache_key_parts_memo",
    "clear_optimizer_context",
    "converted_selections_memo",
    "end_execution_frame",
    "execution_plan_memo",
    "fk_id_elision_keys",
    "get_context_value",
    "operation_publishes_to_context",
    "optimizer_value",
    "planned_resolver_keys",
    "planned_window",
    "publish_planned_windows",
    "publish_scoped_relations",
    "relation_is_optimizer_scoped",
    "resolver_read_scope",
    "selection_answers_memo",
    "stash_for_optimizer",
    "stash_on_context",
    "stashed_strictness",
)

DST_OPTIMIZER_PLAN = "dst_optimizer_plan"
DST_OPTIMIZER_FK_ID_ELISIONS = "dst_optimizer_fk_id_elisions"
DST_OPTIMIZER_PLANNED = "dst_optimizer_planned"
DST_OPTIMIZER_LOOKUP_PATHS = "dst_optimizer_lookup_paths"
DST_OPTIMIZER_STRICTNESS = "dst_optimizer_strictness"

#: The key set an absent or non-set elision stash reads as.
_NO_KEYS: frozenset[object] = frozenset()

#: One managed execution's scratch, bound in one ``ContextVar`` for the
#: execution's lifetime and cleared at its end.
#:
#: The frame carries what one execution publishes to itself:
#:
#: - ``optimizer`` is the running extension instance, which
#:   ``apply_connection_optimization`` discovers so a connection field shares
#:   the instance-bound plan cache (spec-030 Decision 11). Its presence is also
#:   the sole "an optimizer is running here" signal, which is why it belongs to
#:   the frame rather than beside it.
#: - ``strategy`` is that instance's nested-connection fetch strategy, published
#:   for the walker, which cannot import the extension module (the dependency
#:   points the other way; see ``nested_fetch.py::active_strategy``).
#: - ``strictness`` is armed for the whole operation before any planning runs,
#:   so a relation the walker never planned - including one on an operation it
#:   could not plan at all - is still visible to ``types/resolvers.py``'s N+1
#:   check. Neither the strictness stash nor the published plan can answer that:
#:   both are written at plan-publish time, which an operation whose root
#:   resolver returns a materialized list never reaches.
#: - ``scoped_relations`` records which relations the walker PLANNED, for the
#:   generated relation resolvers to tell an optimizer-built child cache - one
#:   that therefore passed through the target type's ``get_queryset`` - from one
#:   a consumer populated with its own ``prefetch_related``. A mutable set
#:   updated in place, so a nested connection's fallback publish adds to the
#:   keys rather than replacing them.
#: - ``planned_windows`` records, per planned connection window's resolver
#:   key, the bounds it was fetched under and, for a keyset window, the cursor
#:   vocabulary (``plans.py::effective_cursor_state``) it was ordered, sought and
#:   must be minted under (``plans.py::PlannedWindow``), for the
#:   relation-connection resolver that hands the window's rows to
#:   ``resolve_connection``. Published with the plan, like
#:   ``scoped_relations``, and updated in place for the same reason.
#: - ``plans`` memoizes plans this execution BUILT, which is the job the
#:   cross-request plan cache deliberately refuses: an uncacheable plan (one
#:   whose content may depend on the request) is rebuilt per parent row without
#:   it, every row sharing one cache key. Safe because one execution has a
#:   single fixed ``info.context``, so such a plan comes out the same for every
#:   parent.
#: - ``key_parts`` memoizes the operation-constant cache-key parts - the
#:   rendered document key and the resolved variable frozenset - keyed by
#:   ``id(operation)``. Reusing one frozenset also means its hash is computed
#:   once, which keeps the per-row plan-cache key cheap.
#: - ``converted`` memoizes the converted-selection tree by field-node ids, for
#:   two readers: the plans built at several paths (one fragment spread under two
#:   aliases), and ``walker.py::field_node_is_key_only``, asked up to once per
#:   row. The ids are good for the document of the operation that opened the frame.
#: - ``selection_answers`` keeps the answer to each question a resolving connection
#:   asks of its own selection (``selections.py::connection_page_requested``,
#:   ``selections.py::connection_total_count_requested``), so one field's
#:   connections walk the document once, however many parents they hang off. The
#:   key is the question, the field's return type, the operation's variable values
#:   and the field nodes, the last two by id. The value holds both, so no id is
#:   reused while the entry lives.
#: - ``stashes`` is the operation's own optimizer stash store, and the one
#:   member the frame borrows rather than owns: it belongs to the extension's
#:   operation state, which the runner owns and which dies with the request.
#:   The keys it mirrors live on ``info.context``, and that object belongs to
#:   the REQUEST rather than to one operation - a resolver that runs an inner
#:   ``info.schema.execute_sync(..., context_value=info.context)`` would
#:   otherwise hand the inner optimizer the outer operation's store, where its
#:   start-of-execution clear erases the outer plan, the FK-id elisions a stub
#:   read depends on, and the planned-relation keys an N+1 guard reads.
#:
#: ``publishes_to_context`` says whether the operation holding the frame is the
#: one the request context describes. A task's outermost managed operation is,
#: and publishes every stash there as well, because a published plan is
#: introspection a consumer may read off their own request. An operation nested
#: inside that one keeps its publishes to its own mapping, which is what leaves
#: the outer operation's values readable to the outer resolvers that have not
#: run yet - and leaves them readable after the outer operation ends, for the
#: consumer holding the request.
#:
#: Nesting is a fact about the RUNNER that owns the operation
#: (``extensions/operation_state.py::operation_is_nested``), not about which
#: optimizer hook happens to be running: an operation started from a consumer
#: extension's teardown or from result collection begins after the outer
#: optimizer's own executing hook has closed its frame, and is still inside the
#: outer operation. A live matching execution frame covers plain Strawberry
#: nesting. A live subscription resolver scope can also enclose a nested call
#: after the subscription's execution frame has closed.


@dataclass(slots=True, kw_only=True)
class _ExecutionFrame:
    """The scratch one managed execution publishes to itself.

    Slotted because every member is reached from the optimizer's hot path
    and an attribute grown by a typo is a memo nothing would ever read back.
    """

    stashes: dict[str, object]
    runner: object | None
    publishes_to_context: bool
    optimizer: DjangoOptimizerExtension | None
    strategy: NestedConnectionStrategy | None
    strictness: str | None
    scoped_relations: set[object] = field(default_factory=set)
    planned_windows: dict[str, PlannedWindow] = field(default_factory=dict)
    plans: dict[PlanCacheKey, OptimizationPlan] = field(default_factory=dict)
    key_parts: dict[int, CacheKeyParts] = field(default_factory=dict)
    converted: dict[ConvertedMemoKey, list[Selection]] = field(default_factory=dict)
    selection_answers: dict[SelectionAnswerKey, SelectionAnswer] = field(default_factory=dict)

    def clear(self) -> None:
        """Empty every store this frame owns, at the end of the execution.

        A memo handed to a caller that kept it - the walker's converted
        selections, a built plan - is emptied rather than left holding a
        request's querysets for as long as that caller lives. The kept selection
        answers release the variable values and field nodes they hold.

        Preserve the supplied ``stashes`` mapping for its owning operation.
        """
        self.scoped_relations.clear()
        self.planned_windows.clear()
        self.plans.clear()
        self.key_parts.clear()
        self.converted.clear()
        self.selection_answers.clear()


class _FrameScope(NamedTuple):
    """One execution frame and the token that restores the enclosing one."""

    frame: _ExecutionFrame
    token: Token[_ExecutionFrame | None]


_execution_frames: ContextVar[_ExecutionFrame | None] = ContextVar(
    "django_strawberry_framework_optimizer_execution_frame",
    default=None,
)


def _active_frame() -> _ExecutionFrame | None:
    """Return the execution frame when its runner matches the current runner."""
    frame = _execution_frames.get()
    return frame if frame is not None and frame.runner is operation_scope() else None


def begin_execution_frame(
    stashes: dict[str, object],
    *,
    nested: bool,
    optimizer: DjangoOptimizerExtension | None = None,
    strategy: NestedConnectionStrategy | None = None,
    strictness: str | None = None,
) -> _FrameScope:
    """Open this execution's frame; returns the scope :func:`end_execution_frame` closes.

    The runner can mark the operation nested. A matching execution frame
    also covers plain Strawberry nesting. A live enclosing subscription
    resolver keeps ownership of the mirror even when the inner runner is
    already bound. The new frame always uses its own operation's stashes.
    """
    enclosing_resolver = _resolver_reads.get()
    frame = _ExecutionFrame(
        stashes=stashes,
        runner=operation_scope(),
        publishes_to_context=not (
            nested
            or _active_frame() is not None
            or (enclosing_resolver is not None and enclosing_resolver.live)
        ),
        optimizer=optimizer,
        strategy=strategy,
        strictness=strictness,
    )
    return _FrameScope(frame, _execution_frames.set(frame))


def end_execution_frame(scope: _FrameScope) -> None:
    """Close the frame opened by :func:`begin_execution_frame`.

    Clearing first, and unconditionally: it works from whichever task is
    running this teardown. The reset restores an enclosing execution's frame to
    this context alone, and a token created in another context has nothing here
    to restore.
    """
    scope.frame.clear()
    with contextlib.suppress(ValueError):  # token created in a different Context
        _execution_frames.reset(scope.token)


@dataclass(slots=True)
class _ResolverReadScope:
    """Resolver correctness declarations, without execution or graph memos."""

    stashes: dict[str, object]
    strictness: str
    publishes_to_context: bool
    runner: object | None
    live: bool = True


_resolver_reads: ContextVar[_ResolverReadScope | None] = ContextVar(
    "django_strawberry_framework_optimizer_resolver_reads",
    default=None,
)


def _active_resolver_reads() -> _ResolverReadScope | None:
    """Read only the resolver scope belonging to the runner active here."""
    scope = _resolver_reads.get()
    return scope if scope is not None and scope.runner is operation_scope() else None


@contextlib.contextmanager
def resolver_read_scope(
    stashes: dict[str, object],
    strictness: str,
    *,
    nested: bool,
) -> Generator[None]:
    """Bind operation-owned correctness state around one resolver continuation.

    Subscription event execution runs after ``on_execute`` closes its frame.
    Middleware still brackets each resolver, including its awaited continuation,
    so it can provide strictness and stashes without extending memo lifetimes.
    """
    enclosing = _active_resolver_reads()
    scope = _ResolverReadScope(
        stashes,
        strictness,
        not (nested or (enclosing is not None and enclosing.stashes is not stashes)),
        operation_scope(),
    )
    token = _resolver_reads.set(scope)
    try:
        yield
    finally:
        # A task can retain a copy of the context after the resolver returns.
        scope.live = False
        _resolver_reads.reset(token)


def _active_read_scope() -> _ExecutionFrame | _ResolverReadScope | None:
    """Prefer the execution frame, then the subscription resolver's declarations."""
    return _active_frame() or _active_resolver_reads()


def active_optimizer() -> DjangoOptimizerExtension | None:
    """Return the extension instance running this execution, or ``None`` outside one."""
    frame = _active_frame()
    return None if frame is None else frame.optimizer


def active_nested_strategy() -> NestedConnectionStrategy | None:
    """Return the nested-connection strategy this execution planned with, or ``None``."""
    frame = _active_frame()
    return None if frame is None else frame.strategy


def active_strictness() -> str | None:
    """Return the strictness in force this execution, or ``None`` if no optimizer runs."""
    scope = _active_read_scope()
    return None if scope is None else scope.strictness


def execution_plan_memo() -> dict[PlanCacheKey, OptimizationPlan] | None:
    """Return the execution's built-plan memo, or ``None`` outside a managed execution."""
    frame = _active_frame()
    return None if frame is None else frame.plans


def cache_key_parts_memo() -> dict[int, CacheKeyParts] | None:
    """Return the execution's cache-key-parts memo, or ``None`` outside a managed execution."""
    frame = _active_frame()
    return None if frame is None else frame.key_parts


def converted_selections_memo() -> dict[ConvertedMemoKey, list[Selection]] | None:
    """Return the execution's converted-selection memo, or ``None`` outside a managed execution."""
    frame = _active_frame()
    return None if frame is None else frame.converted


def selection_answers_memo() -> dict[SelectionAnswerKey, SelectionAnswer] | None:
    """Return the execution's kept selection answers, or ``None`` outside a managed execution."""
    frame = _active_frame()
    return None if frame is None else frame.selection_answers


def publish_scoped_relations(keys: Iterable[object]) -> None:
    """Record ``keys`` as optimizer-planned for this execution (idempotent union)."""
    frame = _active_frame()
    if frame is not None:
        frame.scoped_relations.update(keys)


def publish_planned_windows(windows: Mapping[str, PlannedWindow]) -> None:
    """Record each planned connection window by resolver key (in-place update)."""
    frame = _active_frame()
    if frame is not None:
        frame.planned_windows.update(windows)


def planned_window(key: str) -> PlannedWindow | None:
    """Return the bounds and vocabulary the window under resolver ``key`` was planned with.

    ``None`` outside an execution and for a key no published plan windowed.
    """
    frame = _active_frame()
    return None if frame is None else frame.planned_windows.get(key)


def relation_is_optimizer_scoped(key: str) -> bool:
    """Return whether ``key`` names a relation the optimizer planned this execution."""
    frame = _active_frame()
    if frame is None:
        return False
    return key in frame.scoped_relations


def operation_publishes_to_context() -> bool:
    """Return whether the active frame or resolver scope publishes to context.

    A direct caller with neither a runner nor a scope uses the context through
    :func:`optimizer_value` and :func:`stash_for_optimizer`. A runner without
    an optimizer scope reads defaults and makes no optimizer mirror write.
    """
    scope = _active_read_scope()
    return scope is not None and scope.publishes_to_context


def optimizer_value(context: object, key: str, default: object = None) -> object:
    """Read one optimizer stash for the operation running here.

    The running operation's own mapping answers, without falling through to the
    context object: a value another operation published there is not this
    operation's, and a value this operation published is not on the object at
    all when the context is read-only. Outside a managed operation the context
    object answers, which is the only store a direct caller has. A native runner
    without an optimizer reads only the default, even if a request context
    mirrors another operation's plan.
    """
    scope = _active_read_scope()
    if scope is not None:
        return scope.stashes.get(key, default)
    if operation_scope() is not None:
        return default
    return get_context_value(context, key, default)


def planned_resolver_keys(context: object) -> AbstractSet[object] | None:
    """Return the planned resolver-key set the optimizer stashed, or ``None`` when absent.

    The extension stashes a ``frozenset`` (``_stash_union`` merges into a ``set`` or
    ``frozenset``); any other value under the key raises ``TypeError`` rather than
    reading as absent, which would skip the N+1 guard a stashed strictness arms.
    """
    value = optimizer_value(context, DST_OPTIMIZER_PLANNED)
    return None if value is None else require(value, is_set_or_frozenset)


def fk_id_elision_keys(context: object) -> AbstractSet[object]:
    """Return the FK-id-elided resolver-key set the optimizer stashed (empty when absent).

    Any other value under the key than a ``set`` / ``frozenset`` raises ``TypeError``
    rather than reading as no elisions.
    """
    value = optimizer_value(context, DST_OPTIMIZER_FK_ID_ELISIONS)
    return _NO_KEYS if value is None else require(value, is_set_or_frozenset)


def stashed_strictness(context: object) -> str:
    """Return the strictness string the optimizer stashed (``"off"`` when absent).

    The extension stashes its validated ``strictness`` string; any other value under
    the key raises ``TypeError`` rather than reading as ``"off"``, which would silence
    the N+1 guard a hand-built context meant to arm.
    """
    return require_instance(optimizer_value(context, DST_OPTIMIZER_STRICTNESS, "off"), str)


def stash_for_optimizer(context: object, key: str, value: object) -> None:
    """Publish one optimizer stash for this operation, and on the request context.

    Two destinations with two different jobs: the operation's mapping is what
    the package reads back, and the context object keeps the published values
    visible to a consumer inspecting their own request. Only the operation that
    object describes writes there, so an inner execution sharing it replaces
    nothing the outer one published. A frozen or absent context silently takes
    nothing, exactly as ``stash_on_context`` documents, and the operation still
    has its own copy.
    """
    owner = _active_read_scope()
    if owner is not None:
        owner.stashes[key] = value
        if owner.publishes_to_context:
            stash_on_context(context, key, value)
    elif operation_scope() is None:
        stash_on_context(context, key, value)


# The optimizer keys mirrored onto the request context for introspection.
DST_OPTIMIZER_KEYS: tuple[str, ...] = (
    DST_OPTIMIZER_PLAN,
    DST_OPTIMIZER_FK_ID_ELISIONS,
    DST_OPTIMIZER_PLANNED,
    DST_OPTIMIZER_LOOKUP_PATHS,
    DST_OPTIMIZER_STRICTNESS,
)


def clear_optimizer_context(context: object) -> None:
    """Remove the optimizer keys from the request context mirror.

    The owning ordinary operation resets the mirror on execution entry. An
    owning subscription also resets it at each event root, where the optimizer
    separately clears the operation stash. Nested executions preserve what
    the enclosing operation published.

    During execution and subscription resolution, ``optimizer_value`` reads
    the active operation's stashes. A direct call without a runner or scope
    can read the context mirror. This reset affects only that mirror.

    ``utils/context.py::clear_context_key`` handles each deletion and skips
    missing keys and read-only contexts.
    """
    for key in DST_OPTIMIZER_KEYS:
        clear_context_key(context, key)

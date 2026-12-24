"""One operation's state, for extensions the engine hands the same object to twice.

Strawberry resolves an ``extensions=[...]`` entry per operation, and two of the
three accepted spellings resolve to the SAME object every time: an instance
entry is passed through unchanged, and a factory that returns a module-level
singleton - the shape the optimizer documents, because its plan cache is
deliberately shared - returns that singleton to every operation. The engine then
assigns ``extension.execution_context`` on every resolved member before it
builds the runner, and brackets ``on_operation``, parsing, validation,
execution, the streaming-result hooks and result collection on that same member.
It neither restores the attribute afterwards nor wraps a pass-through instance.

So an ordinary ``self.execution_context`` on a shared extension is one slot two
operations write: a nested ``info.schema.execute_sync(...)`` leaves the inner
document in it after the inner call returned, and two overlapping requests
leave whichever assigned last. Everything the package reads through that
attribute - the document a resource policy charges, the result an error policy
masks, the payload a debug extension publishes - is then read for the wrong
operation, which is a security question rather than a bookkeeping one: the
charge lands on a benign document while the oversized one executes, and the
mask lands on a result that is not the one going to the client.

**The boundary is one state object per (resolved extension, runner), reachable
only through a task-local binding while that runner owns it.** Two kinds of
state separate here and never merge:

- **Configuration** is long-lived and belongs to the extension or the schema,
  which holds it as set at construction.
- **One operation's mutable state** belongs to the runner created for that
  operation: the engine context, and whatever scratch that extension keeps for
  the operation it is answering.

:class:`_OperationBoundExtension` is the base every framework extension whose
state is per-operation derives from, and ``execution_context`` becomes a read of
the state bound to that extension here. **The engine's assignment is compatibility
glue rather than an authority**: the runner is handed the same
``ExecutionContext`` directly, upstream runs no hook between the assignment loop
and ``schema.py::DjangoSchema.create_extensions_runner``, and so nothing is
recorded when a ``DjangoSchema`` operation assigns. A protocol that instead made
the assignment readable would have to survive a consumer entry's setter raising
midway through that loop - a failure with no package teardown to run, because no
runner exists yet - and would hold the refused request's context, its variables
and its schema for as long as the task lived.

The binding carrier is one ``ContextVar`` per extension, created in its
``__init__`` and held on the instance.

**What a carrier holds is a weak reference to the state, and the runner is the
state's one strong owner,** so the state lives exactly as long as the runner
that built it. Every scope here resets its bindings on the way out, in the task
that made them; a task created while a binding is in force gets a copy of that
context, which no later reset rewrites. An extension whose state holds something
to release overrides :meth:`OperationState.close`, which the runner calls on every
state when the operation scope ends, and also when that scope fails to open
because a hook's setup raised.

A runner also publishes the scope it is active in, because "nested" is a fact
about runners rather than about hook ordering: an operation started anywhere
inside another one - from a resolver, from a consumer extension's teardown, from
result collection - opens its first binding in a context carrying the outer scope,
and :func:`operation_is_nested` is how the optimizer knows not to treat the
outer request's context object as its own to clear and publish to. It is settled
at that first binding rather than at construction, because what a runner is
inside is decided where it starts running: a stream built inside one operation
and driven after that operation's scope was reset is inside nothing by then.

The runner also binds the operation's EXECUTOR MODE, for the same reason and
with the opposite timing. Which executor is driving is settled by the entry
point the caller chose, before anything runs, and the schema puts it in the
chain it built for this operation (:class:`_OperationModeMarker`); the runner
reads it once and binds it everywhere it binds state. It is bound rather than
sampled because ``execute_sync`` is callable while an event loop is running -
from a resolver inside an asynchronous operation, among other places - so the
ambient loop and the executor disagree exactly where a field factory must not
guess (``utils/execution_mode.py``).

**A stream is bound in the task that drives it.** An async iterator may be
advanced, thrown into and closed by whatever task holds it, and Python runs an
async generator's body in the context of the caller that resumed it - so every
binding made while one frame was produced is gone by the next, and a token
created for the first is not resettable from the second. The runner therefore
re-binds everything it owns around each ``__anext__``, ``asend``, ``athrow`` and
``aclose`` (:meth:`DjangoExtensionsRunner.resumed`), and the long-lived scopes
inside the generator bind nothing while the runner's own scope is already in
force. No token spans a yield, a frame produced in a second task enforces the
budget the first one armed, and a close from a third task tears that budget down
instead of leaving it armed.

**A plain ``strawberry.Schema`` is outside the runner's reach and is not
promised what it cannot be given.** That schema never calls the package's runner
factory, so the setter creates the state immediately and holds it on the
instance, which makes it operation-local exactly for the entries that are fresh
per operation - a class entry and a factory that builds one. A shared instance
on a raw schema remains outside the isolation guarantee; the documented spelling
for that schema is a class or a fresh factory. Nothing there calls
:meth:`OperationState.close` either: what a state holds is released only by its
own extension's teardown.
"""

from __future__ import annotations

import contextlib
import functools
from contextvars import ContextVar, Token
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, Generic, NamedTuple, TypeVar, cast, final
from weakref import ref

from strawberry.extensions.base_extension import SchemaExtension
from strawberry.extensions.runner import SchemaExtensionsRunner
from typing_extensions import override

from django_strawberry_framework.exceptions import ConfigurationError
from django_strawberry_framework.utils import introspection
from django_strawberry_framework.utils.execution_mode import OperationMode, bind_operation_mode
from django_strawberry_framework.utils.typing import call_forwarded

if TYPE_CHECKING:
    from collections.abc import AsyncGenerator, Callable, Generator
    from types import TracebackType
    from typing import TypeAlias

    from strawberry.extensions.context import ExtensionContextManagerBase
    from strawberry.types import ExecutionContext
    from typing_extensions import TypeIs

    #: The reset that undoes one binding a scope made.
    _Binding: TypeAlias = Callable[[], None]

#: The value type of whichever context variable a binding sets and resets.
_ValueT = TypeVar("_ValueT")

__all__ = ("DjangoExtensionsRunner", "OperationState")


class OperationState:
    """One operation's mutable state, for one extension answering it.

    The engine context is common to all operation-bound extension state.
    Subclasses can add data scoped to this operation.
    Configuration and intentionally shared caches keep their own
    lifetimes on the extension or schema.

    ``__slots__`` rather than a plain namespace, because this object is reached
    from every hook of the operation it belongs to and a typo that silently
    grows an attribute here is a value the next operation would not have.
    ``__weakref__`` is declared because the binding a hook reads through is a
    weak reference to this object, which is what makes the runner that built it
    the only thing keeping it - and the request it names - alive.
    """

    __slots__: tuple[str, ...] = ("__weakref__", "_resumed_bindings", "execution_context")
    __weakref__: object

    def __init__(self, execution_context: ExecutionContext) -> None:
        """Hold the operation's engine ``execution_context`` and start with no resumed bindings."""
        self.execution_context: ExecutionContext = execution_context
        self._resumed_bindings: list[Callable[[], _Binding]] = []

    def rebind_on_resume(
        self,
        variable: ContextVar[_ValueT],
        value: _ValueT,
        token: Token[_ValueT],
    ) -> bool:
        """Have the runner bind ``variable`` to ``value`` again on every resume.

        For the task-local state an extension arms for the WHOLE operation
        rather than for one hook - the resource budget is the one the package
        arms - because a streamed operation's later frames run in whatever task
        drives them and inherit none of it. The runner re-binds the value, and
        the scope that armed it is what ends it.

        Registered on the state rather than on the runner, because the state is
        what an extension has a handle on, and because a registration is then
        scoped to exactly one operation by construction.

        ``token`` is the one that armed the value, and the registration hands it
        to the resume this arming is happening inside. Whole-operation state is
        armed DURING a frame rather than before one, so a resume that only bound
        what was registered before it started would leave this value set in the
        task that drove the frame, with no token to take it back: the caller
        would go on answering with a paused operation's budget while no operation
        of its own was running. Resume lifetime and operation lifetime are
        different things, and this is the point they are told apart at - the
        value stays armed for the operation, and stays bound only while some
        task is driving it.

        Return True only when this state's runner takes responsibility for
        resetting the binding. A nested operation on a plain ``strawberry.Schema``
        ends its own binding even when a streamed resolver called it.
        """
        self._resumed_bindings.append(functools.partial(_bind_resumed, variable, value))
        registrar = _RESUME_REGISTRARS.get()
        if registrar is None or all(owner() is not self for owner in registrar.owners):
            return False
        _ = registrar.stack.callback(_reset_adopted_binding, variable, token)
        return True

    def close(self) -> None:
        """Release resources on operation exit, including when a later setup fails.

        Subclasses must tolerate a second close after their own teardown.
        """

    def resumed_bindings(self) -> tuple[Callable[[], _Binding], ...]:
        """One rebind per variable an extension asked the runner to bind again on resume.

        Calling a rebind sets its variable and returns the binding that undoes it.
        """
        return tuple(self._resumed_bindings)


# The state type one operation-bound extension builds and reads back: the
# ``OperationState`` subclass its ``_new_operation_state`` returns.
_StateT_co = TypeVar("_StateT_co", bound=OperationState, covariant=True)
#: One frame a streamed operation yields: whatever the stream it wraps yields.
_FrameT = TypeVar("_FrameT")

if TYPE_CHECKING:
    #: Each operation-bound extension paired with the state built for this operation.
    _OperationStates = tuple[
        tuple["_OperationBoundExtension[OperationState]", OperationState],
        ...,
    ]


class _RunnerScope(NamedTuple):
    """The scope one runner binds around everything it owns.

    ``nested`` is settled when the runner opens its FIRST binding, from whether
    an outer scope was bound in that task. It is a property of the RUNNER
    rather than of the hook asking, so an operation started from a resolver,
    from a consumer extension's teardown and from result collection all answer
    the same way.

    ``mode`` is the opposite kind of fact and is settled at construction: which
    executor is driving this operation is decided by the entry point the caller
    chose, before anything runs, and the schema puts it in the chain
    (:class:`_OperationModeMarker`). A chain without a marker does not install a new mode
    binding. Its runner's mode is ``None``. Mode readers use ambient dispatch when no
    mode is bound.

    One object per runner, identity included: a scope already bound to this
    exact object is this runner's own, which is how a scope inside the runner's
    stream resume - or inside its own operation - knows it has nothing to bind.
    """

    nested: bool
    mode: OperationMode | None


#: The runner scope bound in this task, or ``None`` outside every runner.
#:
#: One variable for every runner rather than one per runner, because the
#: question it answers is about the innermost one: an operation runs nested when
#: a scope was already bound as its runner opened its first binding.
_RUNNER_SCOPES: ContextVar[_RunnerScope | None] = ContextVar(
    "django_strawberry_framework_runner_scope",
    default=None,
)


class _ResumeRegistrar(NamedTuple):
    """A resume accepts bindings only from its runner's states.

    A child task can outlive the resume with a copy of its context. Keep the
    same weak references here as on the extension carriers.
    """

    stack: contextlib.ExitStack
    owners: tuple[ref[OperationState], ...]


#: The bindings the resume running in this task is accountable for, with the
#: states its runner built, or ``None`` when no resume is driving anything here.
#:
#: A resume binds what the operation registered BEFORE it started, and an
#: operation registers its whole-operation state during its first frame - so the
#: first resume of every streamed operation ends with one binding it never made.
#: The registrar is how it finds out: an extension arming such a value on one of
#: those states while this is set hands over the token, and the resume takes the
#: value back on its way out along with everything it bound itself.
_RESUME_REGISTRARS: ContextVar[_ResumeRegistrar | None] = ContextVar(
    "django_strawberry_framework_resume_registrar",
    default=None,
)


class _OperationModeMarker(SchemaExtension):
    """The operation's executor mode, carried into the chain the schema built.

    ``schema.py::DjangoSchema.get_extensions`` is the one place that is handed
    the authoritative ``sync`` flag, and ``create_extensions_runner`` is the one
    place that sees the resolved chain and this operation's engine context
    together. Nothing upstream passes the flag from the first to the second, and
    recording it on the schema would be one slot two concurrent operations
    write - the defect this whole module exists to close. So the fact travels
    the way every other per-operation fact travels: as a member of the chain
    that was built for this operation and nothing else.

    It implements no hook. Upstream assigns ``execution_context`` on it with
    every other resolved member and then finds nothing to call, which is the
    whole contract: the marker is read once, by the runner, out of the list it
    arrived in.
    """

    def __init__(self, mode: OperationMode) -> None:
        super().__init__()
        self.mode: OperationMode = mode


def operation_scope() -> object | None:
    """Return the current runner identity, or ``None`` outside a package runner."""
    return _RUNNER_SCOPES.get()


def operation_is_nested() -> bool:
    """Whether the operation running here belongs to a runner inside another one.

    ``False`` outside every package runner. A direct call into a resolver and a plain
    ``strawberry.Schema`` operation have no runner of their own, so inside another
    operation each reads the answer of the runner around it.
    """
    scope = _RUNNER_SCOPES.get()
    return scope is not None and scope.nested


def _is_operation_bound(extension: object) -> TypeIs[_OperationBoundExtension[OperationState]]:
    """Whether ``extension`` is one of this package's operation-bound extensions.

    The class test reads the real ``type()``, since this predicate decides whose
    state the runner binds.
    """
    return issubclass(type(extension), _OperationBoundExtension)


class _OperationBoundExtension(SchemaExtension, Generic[_StateT_co]):
    """A ``SchemaExtension`` whose per-operation state is bound, not stored on it.

    Subclasses keep their configuration on the instance and put every value
    that belongs to ONE operation on the state :meth:`_new_operation_state`
    builds. What they must not do is call
    ``__init__`` without reaching this one: the carrier created here is what
    makes ``execution_context`` answer for the operation being served rather
    than for the last one that assigned.
    """

    def __init__(self) -> None:
        """Create this extension's binding carrier."""
        self._operation_carrier: ContextVar[ref[OperationState] | None] = ContextVar(
            "django_strawberry_framework_operation_state",
            default=None,
        )
        super().__init__()

    @property
    @override
    def execution_context(self) -> ExecutionContext | None:
        """Return the engine context from the extension's current state.

        Prefer state bound by the package runner. A plain
        ``strawberry.Schema`` supplies state on the instance until the engine
        replaces or clears it. Return ``None`` when neither source supplies state.
        """
        state = self._operation_state()
        return None if state is None else state.execution_context

    def _hook_context(self) -> ExecutionContext:
        """Return the engine context used by the hook.

        Raise ``ConfigurationError`` when neither state source supplies a context.
        """
        context = self.execution_context
        if context is None:
            raise ConfigurationError(
                f"{introspection.kind(self)} read its operation context outside an operation; "
                "only its hooks run inside one.",
            )
        return context

    @execution_context.setter
    @override
    # basedpyright: rejects any property overriding a base class attribute, settable or
    # not, without comparing its getter and setter types
    def execution_context(  # pyright: ignore[reportIncompatibleVariableOverride]
        self,
        value: ExecutionContext | None,
    ) -> None:
        """Take the engine's assignment for the schemas it is the only signal for.

        Under a ``DjangoSchema`` the runner is handed this same context and
        builds every operation state from it, so the assignment records
        nothing: what is not written cannot be read for the wrong operation,
        cannot be left behind by a failure upstream, and cannot be forged by a
        resolver assigning a context of its own.

        For any other schema this IS the only signal, so the state is created
        here and held on the instance. That is operation-local for the entries a
        raw ``strawberry.Schema`` is documented to use - a class, or a factory
        that builds a fresh extension - because the instance itself is per
        operation.
        """
        # Deferred: ``schema.py`` builds on this module. ``schema`` is read as the context
        # answers and judged by its real class.
        from django_strawberry_framework.schema import DjangoSchema  # noqa: PLC0415 - import cycle

        schema = getattr(value, "schema", None)
        if issubclass(type(schema), DjangoSchema):
            return
        # A binding whose state no longer exists - one this context copied from
        # a runner that has ended - must not shadow the state this assignment
        # is about to make: clearing it lets reads here fall back to that
        # state, while a copied context that never runs this setter still
        # answers for no operation through the dead binding.
        binding = self._operation_carrier.get()
        if binding is not None and binding() is None:
            _ = self._operation_carrier.set(None)
        namespace = self.__dict__
        namespace["_compatibility_state"] = (
            None if value is None else self._new_operation_state(value)
        )

    def _new_operation_state(self, execution_context: ExecutionContext) -> _StateT_co:
        """Build the state one operation on this extension is answered from."""
        # A subclass that keeps this default declares ``OperationState`` as its state type.
        return cast("_StateT_co", OperationState(execution_context))

    def _operation_state(self) -> _StateT_co | None:
        """Return the bound state, falling back to the plain-schema instance state.

        The runner owns the bound state. The extension holds a weak reference
        to it. Instance state lasts until the engine replaces or clears it.

        A binding present in this context always answers, dead or alive: a
        copied context whose runner has ended reads no state at all, rather
        than whatever instance state a later operation on another schema
        left behind. The fallback stands only where no binding was made here.
        """
        binding = self._operation_carrier.get()
        # The carrier is only ever set to a reference to the state this extension's own
        # ``_new_operation_state`` built (``_bind`` over ``_operation_states``).
        if binding is not None:
            return cast("_StateT_co | None", binding())
        return self.__dict__.get("_compatibility_state")


def _bind_resumed(variable: ContextVar[_ValueT], value: _ValueT) -> _Binding:
    """Bind ``variable`` to ``value`` again for one resume."""
    return functools.partial(variable.reset, variable.set(value))


def _bind(
    scope: _RunnerScope,
    states: _OperationStates,
    *,
    registrar: bool = False,
) -> contextlib.ExitStack:
    """Bind the runner scope and every state; exiting the stack resets them, last first.

    Nothing is bound when ``scope`` is already the live scope here, which is the
    runner meeting its own bindings: the stream resume holds them while the
    generator's operation scope enters. Rebinding would be harmless; the tokens it
    would leave are not, because the inner scope's exit can run in a task that
    cannot reset them - and every one of those cases is a scope that spans a
    ``yield``.

    ``registrar`` opens this scope to bindings made inside it on one of
    ``states`` and handed over, which only a resume needs: it is the one scope
    whose body arms whole-operation state the scope did not bind itself. It is
    set last, so the handed-over bindings sit after everything bound here and
    come off first.

    The reset is what gives THIS context its enclosing operation back. A reset that
    cannot run here is a bookkeeping defect Python's own ``ValueError`` /
    ``RuntimeError`` answers; the remaining resets still run and the last failure
    propagates.
    """
    stack = contextlib.ExitStack()
    # Identity, not equality: one runner has one scope object.
    if _RUNNER_SCOPES.get() is scope:
        return stack
    _ = stack.callback(_bind_resumed(_RUNNER_SCOPES, scope))
    if scope.mode is not None:
        mode_variable, mode_token = bind_operation_mode(scope.mode)
        _ = stack.callback(mode_variable.reset, mode_token)
    for extension, state in states:
        _ = stack.callback(_bind_resumed(extension._operation_carrier, ref(state)))
        for rebind in state.resumed_bindings():
            _ = stack.callback(rebind())
    if registrar:
        owners = tuple(ref(state) for _, state in states)
        _ = stack.callback(_bind_resumed(_RESUME_REGISTRARS, _ResumeRegistrar(stack, owners)))
    return stack


def _reset_adopted_binding(variable: ContextVar[_ValueT], token: Token[_ValueT]) -> None:
    """Take back a binding this scope adopted, restoring its exact predecessor.

    The token was made in this task, so the reset belongs here and restores
    whatever the caller had - the enclosing operation's value for a stream
    driven inside another operation, and nothing bound for an ordinary caller.

    Already used is the one tolerated answer, and it means the scope that armed
    the value also ENDED it inside this same resume: a streamed operation whose
    whole life fits in one frame arms and disarms between the same pair of
    ``yield``s. The variable is already back at the value this reset would put
    there, so there is nothing left to do and nothing wrong.
    """
    # RuntimeError: the arming scope ended inside this one and reset it already.
    with contextlib.suppress(RuntimeError):
        variable.reset(token)


@final
@dataclass(slots=True, eq=False, repr=False)
class _BoundScope:
    """One upstream extension scope, with this runner's bindings around it.

    Both context-manager protocols, over ONE binding primitive. A synchronous
    generator hook runs during asynchronous execution, so two implementations
    that each decided when to bind would be two chances to decide differently;
    the async methods here differ from the sync ones only in how they enter and
    exit the scope they wrap.

    Teardown order is fixed: the wrapped scope exits FIRST, so the LIFO unwind
    of every extension teardown still reads its own operation state; each bound
    state's ``OperationState.close`` runs next; and the bindings are reset only
    once nothing is left to read them. When entering the wrapped scope raises,
    the states are closed and the bindings reset all the same.
    """

    _runner_scope: _RunnerScope
    _states: _OperationStates
    _scope: ExtensionContextManagerBase
    _exit: contextlib.ExitStack = field(init=False)
    _aexit: contextlib.AsyncExitStack = field(init=False)

    def _operation_bindings(self) -> contextlib.ExitStack:
        """Close each state before resetting the bindings in either execution mode."""
        stack = _bind(self._runner_scope, self._states)
        for _extension, state in self._states:
            _ = stack.callback(state.close)
        return stack

    def __enter__(self) -> None:
        with contextlib.ExitStack() as stack:
            _ = stack.enter_context(self._operation_bindings())
            stack.enter_context(self._scope)
            self._exit = stack.pop_all()

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc_val: BaseException | None,
        exc_tb: TracebackType | None,
    ) -> None:
        _ = self._exit.__exit__(exc_type, exc_val, exc_tb)

    async def __aenter__(self) -> None:
        async with contextlib.AsyncExitStack() as stack:
            _ = stack.enter_context(self._operation_bindings())
            await stack.enter_async_context(self._scope)
            self._aexit = stack.pop_all()

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc_val: BaseException | None,
        exc_tb: TracebackType | None,
    ) -> None:
        _ = await self._aexit.__aexit__(exc_type, exc_val, exc_tb)


@dataclass(slots=True, eq=False, repr=False)
class _ResumedStream(Generic[_FrameT]):
    """A streamed operation's frames, each produced with the runner bound.

    An async iterator belongs to whoever holds it: a transport may advance it
    from one task, close it from another, and cancel it from a third. Python
    runs an async generator's body in the context of the caller that resumed it,
    so a binding made while frame one was produced is simply absent for frame
    two, and the token that made it is not resettable from there. Without this
    wrapper the second frame runs with no armed budget and no runner scope - the
    operation's own resolvers enforcing the fallback rather than the policy the
    request was admitted under - and the close runs with nothing to tear down.

    So the runner is bound around every method that can drive the generator, in
    the task that drives it. Nothing here enters an extension hook: the scopes
    inside the generator are upstream's, they run exactly as often as upstream
    runs them, and they bind nothing while this wrapper's bindings are in force.

    ``slots=True`` because this object stands where a transport expects an async
    generator, and an attribute it grows by accident is one nobody reads back.
    """

    _source: AsyncGenerator[_FrameT, None]
    _resume: Callable[[], contextlib.AbstractContextManager[None]]
    _escape_frame: Callable[[Exception], _FrameT | None]
    _delivered: bool = False

    def __aiter__(self) -> _ResumedStream[_FrameT]:
        """Answer for itself, so the bindings cover every frame the caller pulls."""
        return self

    async def __anext__(self) -> _FrameT:
        """Produce the next frame with this operation bound in the calling task."""
        return await self.asend(None)

    async def asend(self, value: None) -> _FrameT:
        """Offer only a failure producing the first frame to the schema's error policy."""
        with self._resume():
            try:
                frame = await self._source.asend(value)
            except StopAsyncIteration:
                raise
            except Exception as error:
                if self._delivered:
                    raise
                replacement = self._escape_frame(error)
                if replacement is None:
                    raise
                frame = replacement
            self._delivered = True
            return frame

    async def athrow(self, *args: object, **kwargs: object) -> _FrameT:
        """Throw into the stream, bound so its teardown reads its own operation.

        Forwarded verbatim: spelling the parameters out would hand the source
        the ``(type, value, traceback)`` form Python 3.12 deprecates for a
        caller that used the one-argument form.
        """
        with self._resume():
            frame = await call_forwarded(self._source.athrow, args, kwargs)
            self._delivered = True
            return frame

    async def aclose(self) -> None:
        """Close the stream, bound so every scope it unwinds tears its own state down.

        The one method whose caller is routinely not the task that produced a
        frame - a cancelled subscription is closed by the connection - and the
        one where being unbound is not a stale read but a scope that never ends:
        the budget stays armed and the operation's state stays reachable in
        whatever context does the closing.
        """
        with self._resume():
            return await self._source.aclose()


class DjangoExtensionsRunner(SchemaExtensionsRunner):
    """The runner ``DjangoSchema`` builds, and the owner of every operation binding.

    The runner is the only central point that sees the exact resolved extension
    list and the exact ``ExecutionContext`` together, after the engine's
    assignment loop and without calling a factory a second time - which is what
    lets one implementation cover a class entry, an accepted instance and a
    singleton-returning factory alike. It is also the one object that knows the
    operation's full lifetime, so the states it builds live exactly as long as
    it does, every carrier binding is a weak reference to one of them, and its
    operation scope closes each of them on the way out (``OperationState.close``).

    Every scope the engine can read an extension's state through is bound here:
    the operation, which covers parsing, validation, execution, resolver
    middleware and every ordinary exception path; result collection, which
    upstream performs inside the operation scope for a stream and on a parse or
    validation early return, and AFTER its teardown otherwise;
    and every resumption of a streamed operation, which is the only one of them
    that can happen in a task the operation never started in. Upstream enters
    every streaming-result hook inside the operation scope, and each resumption
    holds the bindings across the frame's ``yield``, so those hooks need none of
    their own.
    """

    def __init__(
        self,
        execution_context: ExecutionContext,
        extensions: list[SchemaExtension] | None = None,
    ) -> None:
        """Build the runner and file each operation-bound extension's state for this operation."""
        super().__init__(execution_context=execution_context, extensions=extensions)
        # Only the package's own operation-bound extensions get state; a consumer extension
        # keeps whatever upstream assigned it. Building the state also drops whatever a plain
        # ``strawberry.Schema`` left on the instance, so a read outside an operation never
        # answers with an earlier schema's context.
        bound = tuple(extension for extension in self.extensions if _is_operation_bound(extension))
        for extension in bound:
            extension.__dict__.pop("_compatibility_state", None)
        self._operation_states: _OperationStates = tuple(
            (extension, extension._new_operation_state(execution_context)) for extension in bound
        )
        # Exact type, first found: a consumer extension with a ``mode`` attribute declares
        # nothing, and a chain the package built carries exactly one marker.
        self._operation_mode: OperationMode | None = next(
            (ext.mode for ext in self.extensions if type(ext) is _OperationModeMarker),
            None,
        )
        self._runner_scope: _RunnerScope | None = None

    def _scope(self) -> _RunnerScope:
        """Return the runner's scope, settled the first time it binds anything.

        Not at construction. Upstream builds the runner before the operation
        begins and a streamed one is driven long afterwards, so construction is
        neither where the operation starts nor, for a stream, in the task that
        will run it. The first binding is both, and what it reads is the outer
        scope bound in that task.
        """
        if self._runner_scope is None:
            self._runner_scope = _RunnerScope(
                nested=_RUNNER_SCOPES.get() is not None,
                mode=self._operation_mode,
            )
        return self._runner_scope

    @override
    # basedpyright: returns _BoundScope, not the base's OperationContextManager
    def operation(self) -> Any:  # pyright: ignore[reportExplicitAny, reportAny]
        """Return the operation scope, with this operation's bindings around it."""
        return _BoundScope(self._scope(), self._operation_states, super().operation())

    @contextlib.contextmanager
    def resumed(self) -> Generator[None, None, None]:
        """Hold this operation bound for one resumption of its streamed result.

        What :class:`_ResumedStream` wraps every drive of the generator in, and
        the only binding scope whose caller is not the operation's own machinery
        - which is why it exists: the task that pulls a frame, throws into the
        stream, or closes it is the transport's, and every binding the previous
        frame made lives in a context that task does not have.
        """
        with _bind(self._scope(), self._operation_states, registrar=True):
            yield

    @override
    def get_extensions_results_sync(self) -> dict[str, object]:
        """Collect results with the operation's bindings in force.

        Upstream calls this after the synchronous operation teardown has already
        unwound, except on a parse or validation early return, which collects
        inside it. Without this scope an extension whose payload is
        operation state would answer for no operation at all - and the way back
        from that is to leave the payload on the shared extension, which is the
        stale-payload disclosure itself.
        """
        with _bind(self._scope(), self._operation_states):
            return super().get_extensions_results_sync()

    @override
    async def get_extensions_results(self, ctx: ExecutionContext) -> dict[str, object]:
        """Collect results with the operation's bindings in force, on the async path."""
        with _bind(self._scope(), self._operation_states):
            return await super().get_extensions_results(ctx)

"""One operation's state, for an extension object that Strawberry can give to several operations.

Strawberry resolves each ``extensions=[...]`` entry per operation. An instance entry, and a
factory that returns a module-level singleton, resolve to the same object every time; the
optimizer documents the second, because its plan cache is shared. Strawberry assigns
``extension.execution_context`` on that object for each operation, so a nested
``info.schema.execute_sync(...)`` or an overlapping request replaces what the first operation
reads there: a resource policy would charge the wrong document, and an error policy mask the
wrong result.

**The boundary is one state object per (resolved extension, runner), read through a
task-local binding** (spec-050 Decision 15). Configuration stays on the extension or the
schema. The engine context, and what an extension keeps for the operation it is answering,
go on the :class:`OperationState`. :class:`_OperationBoundExtension` is the base of every
framework extension with such state, and its ``execution_context`` reads the bound one.
The runner builds each state from the ``ExecutionContext`` it is handed, so under a
``DjangoSchema`` the engine's assignment records nothing (spec-050 Decision 13).

Each extension has one ``ContextVar`` as its carrier, and the carrier holds a weak reference.
A task that copied an operation's context therefore does not keep that operation's state
once its runner is gone.

The runner also binds whether it runs inside another operation (:func:`operation_is_nested`)
and which executor drives it (``utils/execution_mode.py``).

What an extension holds for an operation it releases in the teardown of the hook that took it.
The operation and execution scopes unwind every hook they entered, also when a later hook's
setup raises (:class:`_UnwoundScope`).

**A stream is bound in the task that drives it.** Python runs an async generator's body in the
context of whoever resumes it, and a transport may do that from several tasks. A binding left
in force between frames would stay in the task that drove the last frame, and could be missing
in another task that drives the next. So the runner binds everything it owns around each
``__anext__``, ``asend``, ``athrow`` and ``aclose``, and takes it back before the frame is
handed over (:meth:`DjangoExtensionsRunner.resumed`).

**A plain ``strawberry.Schema`` never builds the package's runner.** There the engine's
assignment creates the state, and the instance holds it. That isolates a class entry and a
factory that builds an extension per call, whose object is per operation; a shared instance
is not isolated. Upstream's own scopes leave an entered hook suspended when a later one's
setup raises.
"""

from __future__ import annotations

import contextlib
import functools
from contextvars import ContextVar, Token
from dataclasses import dataclass
from typing import TYPE_CHECKING, Generic, NamedTuple, TypeVar, cast
from weakref import ref

from strawberry.extensions.base_extension import SchemaExtension
from strawberry.extensions.context import (
    ExecutingContextManager,
    ExtensionContextManagerBase,
    OperationContextManager,
)
from strawberry.extensions.runner import SchemaExtensionsRunner
from typing_extensions import override

from django_strawberry_framework import logger
from django_strawberry_framework.exceptions import ConfigurationError
from django_strawberry_framework.utils import introspection
from django_strawberry_framework.utils.execution_mode import OperationMode, bind_operation_mode
from django_strawberry_framework.utils.typing import call_forwarded

if TYPE_CHECKING:
    from collections.abc import AsyncGenerator, Callable, Generator
    from typing import TypeAlias

    from strawberry.types import ExecutionContext
    from typing_extensions import TypeIs

    #: The reset that undoes one binding a scope made.
    _Binding: TypeAlias = Callable[[], None]

#: The value type of whichever context variable a binding sets and resets.
_ValueT = TypeVar("_ValueT")

__all__ = ("DjangoExtensionsRunner", "OperationState")

_TEARDOWN_FAILED = "An extension's %s teardown failed after a later one's setup did."


class OperationState:
    """One operation's mutable state, for one extension answering it.

    The engine context is common to every extension's state. A subclass adds what its
    extension keeps for one operation; configuration and shared caches stay on the
    extension or the schema.

    ``__slots__`` makes a misspelled attribute an error, in a subclass that declares its own
    too. ``__weakref__`` lets a carrier refer to the state weakly.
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

        For task-local state an extension arms for the whole operation, such as the resource
        budget. A stream arms it while the first frame is produced, and another task may
        drive the next one.

        ``token`` is the one that armed the value. While this state's runner is resuming a
        stream, that resume resets the token before it hands the frame over, so the task
        that drove the frame is not left with a paused operation's value. The answer is
        then True, and the caller leaves the token to the resume.

        Otherwise the answer is False, and the scope that armed the value resets it. That
        includes an operation executed inside a streamed frame: the resume there is the
        outer runner's.
        """
        self._resumed_bindings.append(functools.partial(_bind_resumed, variable, value))
        registrar = _RESUME_REGISTRARS.get()
        if registrar is None or all(owner() is not self for owner in registrar.owners):
            return False
        _ = registrar.stack.callback(variable.reset, token)
        return True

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

    ``nested`` is whether another runner's scope was bound when this one was created
    (:meth:`DjangoExtensionsRunner._scope`). ``mode`` is the executor mode the schema put in
    the chain (:class:`_OperationModeMarker`), or ``None`` for a chain without a marker,
    whose runner binds no mode.

    Each runner has one object. A runner that finds its own already bound binds nothing
    (:func:`_bind`).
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
    """The reset stack of one resume, and the states whose bindings it takes over.

    A child task can outlive the resume with a copy of its context, so the states are weak
    references, as on the extension carriers.
    """

    stack: contextlib.ExitStack
    owners: tuple[ref[OperationState], ...]


#: The registrar of the resume running here, or ``None`` when no resume is driving anything
#: (:meth:`OperationState.rebind_on_resume`).
_RESUME_REGISTRARS: ContextVar[_ResumeRegistrar | None] = ContextVar(
    "django_strawberry_framework_resume_registrar",
    default=None,
)


class _OperationModeMarker(SchemaExtension):
    """The operation's executor mode, as a member of the chain the schema built for it.

    ``schema.py::DjangoSchema.get_extensions`` is handed the ``sync`` flag, and
    ``create_extensions_runner`` is not. Recorded on the schema, the flag would be one slot
    two concurrent operations write. The runner reads the marker out of the chain; the
    marker implements no hook.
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
    operation each reads the answer of the runner around it. A task that copied the context
    inside an operation keeps the scope: a ``DjangoSchema`` operation it starts is nested,
    also after the outer one ended.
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
    builds. A subclass's own ``__init__`` must call this one: it creates the
    carrier that every read of the bound state goes through.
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
        """The engine context of the extension's state here, or ``None`` when it has none."""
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
        """Hold the engine's assignment on the instance, unless it names a ``DjangoSchema``.

        A ``DjangoSchema``'s runner is handed the same context and builds every state from
        it, so the assignment records nothing, and a failure before the runner exists leaves
        no request behind on a shared extension. For any other schema this is the only
        signal, so the state is created here.
        """
        # Deferred: ``schema.py`` builds on this module. ``schema`` is read as the context
        # answers and judged by its real class.
        from django_strawberry_framework.schema import DjangoSchema  # noqa: PLC0415 - import cycle

        schema = getattr(value, "schema", None)
        if issubclass(type(schema), DjangoSchema):
            return
        namespace = self.__dict__
        namespace["_compatibility_state"] = (
            None if value is None else self._new_operation_state(value)
        )

    def _new_operation_state(self, execution_context: ExecutionContext) -> _StateT_co:
        """Build the state one operation on this extension is answered from."""
        # A subclass that keeps this default declares ``OperationState`` as its state type.
        return cast("_StateT_co", OperationState(execution_context))

    def _operation_state(self) -> _StateT_co | None:
        """Return the state the runner bound here, else the one a plain schema left on the instance.

        A plain schema's state outlives its operation, until a plain schema assigns again.
        """
        binding = self._operation_carrier.get()
        # The carrier is only ever set to a reference to the state this extension's own
        # ``_new_operation_state`` built (``_bind`` over ``_operation_states``).
        state = None if binding is None else cast("_StateT_co | None", binding())
        if state is not None:
            return state
        return self.__dict__.get("_compatibility_state")


def _bind_resumed(variable: ContextVar[_ValueT], value: _ValueT) -> _Binding:
    """Bind ``variable`` to ``value`` here and return the reset that undoes it."""
    return functools.partial(variable.reset, variable.set(value))


def _bind(
    scope: _RunnerScope,
    states: _OperationStates,
    *,
    registrar: bool = False,
) -> contextlib.ExitStack:
    """Bind the runner scope and every state; exiting the stack resets them, last first.

    Nothing is bound when ``scope`` is already bound here, as when a stream's resume holds
    the bindings and the generator's own operation scope enters. That scope can exit in
    another task, which could not reset a token made on entry.

    ``registrar`` is for a resume: it lets one of ``states`` hand over a binding made inside
    it (:meth:`OperationState.rebind_on_resume`). It is bound last, so a binding handed over
    is reset first.

    When a reset fails, the remaining ones still run and the last failure propagates.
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


class _OperationBindings(SchemaExtension):
    """The runner's bindings as the first hook of its operation scope, so they come off last."""

    def __init__(self, runner_scope: _RunnerScope, states: _OperationStates) -> None:
        super().__init__()
        self._runner_scope: _RunnerScope = runner_scope
        self._states: _OperationStates = states

    @override
    def on_operation(self) -> Generator[None, None, None]:
        """Hold this operation bound until every other hook has torn down."""
        with _bind(self._runner_scope, self._states):
            yield


class _UnwoundScope(ExtensionContextManagerBase):
    """An upstream hook scope that unwinds the hooks it entered when a later one's setup raises.

    Upstream leaves those hooks suspended at their ``yield``. The setup failure is the
    one reported: an entered hook that fails its own teardown is logged beside it.
    """

    @override
    def __enter__(self) -> None:
        try:
            super().__enter__()
        except BaseException as error:
            try:
                _ = self.exit_stack.__exit__(type(error), error, error.__traceback__)
            except Exception:
                logger.exception(_TEARDOWN_FAILED, self.HOOK_NAME)
            raise

    @override
    async def __aenter__(self) -> None:
        try:
            await super().__aenter__()
        except BaseException as error:
            try:
                _ = await self.async_exit_stack.__aexit__(type(error), error, error.__traceback__)
            except Exception:
                logger.exception(_TEARDOWN_FAILED, self.HOOK_NAME)
            raise


class _OperationScope(_UnwoundScope, OperationContextManager):
    """The scope of every ``on_operation`` hook."""


class _ExecutingScope(_UnwoundScope, ExecutingContextManager):
    """The scope of every ``on_execute`` hook; the optimizer holds its execution frame in one."""


@dataclass(slots=True, eq=False, repr=False)
class _ResumedStream(Generic[_FrameT]):
    """A streamed operation's frames, each produced with the runner bound.

    Each method that drives the generator holds the bindings while it does, in the task that
    calls it; the module docstring says why. The operation scope inside the generator finds
    the runner bound and binds nothing.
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
            return await call_forwarded(self._source.athrow, args, kwargs)

    async def aclose(self) -> None:
        """Close the stream, bound so every hook it unwinds reads its own operation.

        The caller can be another task than the one that drove a frame: Strawberry's
        ``graphql-ws`` handler closes a stopped subscription from the connection's task.
        """
        with self._resume():
            return await self._source.aclose()


class DjangoExtensionsRunner(SchemaExtensionsRunner):
    """The runner ``DjangoSchema`` builds, and the owner of every operation binding.

    ``schema.py::DjangoSchema.create_extensions_runner`` says why the boundary is here.

    Three scopes are bound: the operation, which covers parsing, validation, execution and
    every hook's teardown; result collection, which upstream runs after that teardown, except
    for a stream and for a document that parsing or validation refuses; and every resume of a
    stream. Upstream enters the streaming-result hooks inside the operation scope, and each
    half of such a hook runs within a resume, so they need no binding of their own.
    """

    def __init__(
        self,
        execution_context: ExecutionContext,
        extensions: list[SchemaExtension] | None = None,
    ) -> None:
        """Build the runner and file each operation-bound extension's state for this operation."""
        super().__init__(execution_context=execution_context, extensions=extensions)
        # Only the package's own operation-bound extensions get state; a consumer extension
        # keeps whatever upstream assigned it.
        self._operation_states: _OperationStates = tuple(
            (extension, extension._new_operation_state(execution_context))
            for extension in self.extensions
            if _is_operation_bound(extension)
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

        Not at construction: a stream built inside one operation and driven outside it is
        not nested.
        """
        if self._runner_scope is None:
            self._runner_scope = _RunnerScope(
                nested=_RUNNER_SCOPES.get() is not None,
                mode=self._operation_mode,
            )
        return self._runner_scope

    @override
    def operation(self) -> OperationContextManager:
        """Return the operation scope, with this operation's bindings around it."""
        bindings = _OperationBindings(self._scope(), self._operation_states)
        return _OperationScope([bindings, *self.extensions])

    @override
    def executing(self) -> ExecutingContextManager:
        """Return the execution scope, which unwinds as the operation scope does."""
        return _ExecutingScope(self.extensions)

    @contextlib.contextmanager
    def resumed(self) -> Generator[None, None, None]:
        """Hold this operation bound for one resumption of its streamed result.

        :class:`_ResumedStream` enters it around every drive of the generator.
        """
        with _bind(self._scope(), self._operation_states, registrar=True):
            yield

    @override
    def get_extensions_results_sync(self) -> dict[str, object]:
        """Collect results with the operation's bindings in force.

        Collected after the operation's teardown, an extension whose payload is operation
        state would otherwise answer for no operation.
        """
        with _bind(self._scope(), self._operation_states):
            return super().get_extensions_results_sync()

    @override
    async def get_extensions_results(self, ctx: ExecutionContext) -> dict[str, object]:
        """Collect results with the operation's bindings in force, on the async path."""
        with _bind(self._scope(), self._operation_states):
            return await super().get_extensions_results(ctx)

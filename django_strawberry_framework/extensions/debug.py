"""``DjangoDebugExtension`` - Django query-log SQL and execution exceptions in the response.

A Strawberry :class:`~strawberry.extensions.SchemaExtension` that captures the
Django-recorded query-log SQL and the execution exceptions for the in-flight
GraphQL operation and attaches them to the response's ``extensions`` map under
the ``debug`` key - the in-response counterpart to the server-side
debug-toolbar middleware (``middleware/debug_toolbar.py``), carrying the
capability of graphene-django's ``DjangoDebug`` subsystem through the engine's
native response-extensions seam.

Off by default, and **fails closed under ``settings.DEBUG = False``**: an
instance constructed without the ``allow_unsafe_production=True``
acknowledgement withholds the whole payload on a non-debug deployment and logs
the misconfiguration, so an unacknowledged entry left in a production schema's
list discloses nothing. The payload is also capped - bounded row
counts and a bounded total of row string characters, with deterministic marked
truncation - so the diagnostic cannot amplify a large operation into an enormous response.

The opt-in is passing the **class** in ``DjangoSchema``'s
``extensions=`` list (one fresh instance per operation)::

    _optimizer = DjangoOptimizerExtension()
    schema = DjangoSchema(
        query=Query,
        config=strawberry_config(),
        extensions=[
            # singleton-in-a-factory: preserves the plan cache
            lambda: _optimizer,
            # the CLASS: one fresh instance per operation
            DjangoDebugExtension,
        ],
    )

Every executed query or mutation then carries ``extensions["debug"]`` with two lists,
both always present: ``sql`` rows (``vendor`` / ``alias`` / ``sql`` /
``duration`` / ``isSlow`` / ``isSelect`` - graphene's wire names) and
``exceptions`` rows (``excType`` / ``message`` / ``stack``). Parse and
validation failures carry **no** ``debug`` key: nothing executed, and the stash writer publishes
only for a graphql-core ``ExecutionResult`` (sync assigns strawberry's own ``ExecutionResult``,
async a strawberry ``PreExecutionError``).

Security - development schemas ONLY, never internet-facing production:

* ``exceptions`` rows expose the **unmasked** exception type, message, and
  full traceback (with server filesystem/source paths) even when a masking
  extension sanitized ``errors``.
* ``sql`` strings are Django's ``last_executed_query`` output, which
  **interpolates parameter values** - secrets, tokens, email addresses, and
  other PII included.
* the response carrying both is routinely copied downstream (browser
  DevTools, HTTP logs, tracing systems, caches, bug reports, test
  snapshots), and captured rows also persist in Django's in-process
  per-connection query log after the response (over HTTP the
  ``request_started`` signal resets the log before the next view; non-HTTP
  in-process execution has no such reset).

Capture mechanism and its documented boundaries:

* SQL fidelity is Django's own debug cursor: each configured database
  connection's ``force_debug_cursor`` is enabled for the operation through a
  module-private, lock-protected, reference-counted coordinator (the
  ``CaptureQueriesContext`` mechanism, made overlap-safe), so capture works
  independent of ``settings.DEBUG``. The saved flag value is restored - not
  ``False`` - so the bracket nests inside a consumer's own capture context.
  The hook's teardown releases the bracket tokens. A ``DjangoSchema`` runs it
  also when an extension listed after this one raises during its
  ``on_operation`` setup; a plain ``strawberry.Schema`` does not.
* Django selects the cursor wrapper at ``connection.cursor()`` time and never
  re-checks: a normal cursor opened **before** the operation stays silent
  inside it, and a debug cursor retained past teardown keeps logging after
  the flag restores. Short-lived cursors (every ordinary ORM call) are the
  guaranteed case.
* ``CursorDebugWrapper`` does not instrument ``callproc()``; stored-procedure
  calls produce no row.
* Transaction rows (``BEGIN`` / ``COMMIT`` / savepoints) appear only when
  their logging completes while the hook is active: a resolver-owned
  ``atomic()`` block is in scope, an enclosing ``ATOMIC_REQUESTS`` /
  middleware transaction is not.
* The per-connection ``queries_log`` is a bounded deque (default 9000);
  slicing from a length snapshot is best effort after rollover.
* Nested same-thread sync operations share one wrapper and log: restoration
  stays correct, but the outer payload intentionally includes the inner
  operation's rows.
* Async execution: exception capture is color-agnostic, but Django
  connections are per-thread, so ``sync_to_async`` executor-thread queries
  escape a bracket set on the event-loop thread - expect an **empty** ``sql``
  list under async execution. Overlapping async operations restore safely
  when they share pre-materialized wrapper objects; rows are not
  operation-local on a shared log.
* Ordering with a masking extension is load-bearing: ``on_operation``
  teardowns unwind LIFO and ``MaskErrors`` strips ``original_error`` in its
  teardown, so list ``DjangoDebugExtension`` **after** the masking extension
  (torn down first, reading the originals). Listed before it, ``exceptions``
  reads ``[]`` on the non-streaming paths; the streaming seam carries the pre-masking
  payload whatever the order (see the class docstring).
"""

import sys
import threading
import traceback
from contextlib import ExitStack
from dataclasses import dataclass
from itertools import accumulate
from typing import TYPE_CHECKING, TypedDict

from django.db import connections
from graphql import ExecutionResult as GraphQLExecutionResult
from graphql import GraphQLError
from typing_extensions import override

from django_strawberry_framework import logger
from django_strawberry_framework.conf import django_setting
from django_strawberry_framework.exceptions import ConfigurationError
from django_strawberry_framework.utils import introspection
from django_strawberry_framework.utils._narrowing import list_of, read_attr

from .operation_state import OperationState, _OperationBoundExtension

if TYPE_CHECKING:
    from collections.abc import Iterator, Mapping, Sequence

    from django.db.backends.base.base import BaseDatabaseWrapper
    from strawberry.types import ExecutionContext

__all__ = ["DjangoDebugExtension"]

# graphene's slow-query threshold (``DjangoDebugSQL.is_slow`` is
# ``duration > 10``), kept equal so a graphene migrant's tooling reads the
# same ``isSlow`` semantics.
_SLOW_QUERY_SECONDS = 10

# Payload caps (spec-048 Decision 6). The row counts bound how many rows one operation
# publishes, and the per-row limits bound a row's statement, message and traceback.
# ``_MAX_PAYLOAD_TEXT_CHARS`` bounds the string values (``_row_cost``) of all the rows
# together: a full set of rows, each inside its own limits, can hold more.
# Each text limit counts characters before encoding, so none is a byte ceiling.
_MAX_SQL_ROWS = 100
_MAX_EXCEPTION_ROWS = 25
_MAX_SQL_TEXT_CHARS = 4096
_MAX_EXCEPTION_MESSAGE_CHARS = 4096
_MAX_EXCEPTION_STACK_CHARS = 16384
_MAX_PAYLOAD_TEXT_CHARS = 262144

# The single marker appended to every cut string, so a truncated value reads as truncated.
_TRUNCATION_MARKER = "... [truncated]"


class _DebugSQLRow(TypedDict):
    """One captured Django query-log entry, in graphene's wire casing."""

    vendor: str
    alias: str
    sql: str
    duration: float
    isSlow: bool
    isSelect: bool


class _DebugExceptionRow(TypedDict):
    """One captured execution exception, in graphene's wire casing."""

    excType: str
    message: str
    stack: str


class _DebugPayload(TypedDict):
    """The completed ``extensions["debug"]`` map - both lists always present."""

    sql: "list[_DebugSQLRow]"
    exceptions: "list[_DebugExceptionRow]"


@dataclass(frozen=True)
class _CaptureToken:
    """Names the exact concrete database connection wrapper one acquire bracketed."""

    database_connection: "BaseDatabaseWrapper"


@dataclass(frozen=True)
class _ConnectionSnapshot:
    """One acquired database connection plus its query-log length at acquisition."""

    database_connection: "BaseDatabaseWrapper"
    query_log_start: int


class _CursorCaptureCoordinator:
    """Overlap-safe ownership of every bracketed ``force_debug_cursor`` flag.

    The only code that touches the bracket depths, the saved flag values,
    and ``connection.force_debug_cursor`` (its two seams are ``acquire`` /
    ``release``). Both maps are keyed by the concrete database connection
    wrapper object - never by alias, because one alias names distinct
    per-thread wrapper objects - and the first bracket on a wrapper saves and
    enables the flag, overlapping brackets deepen it, and only the final
    release restores the exact saved value. The lock covers each state
    transition together with its flag write, so overlapping async operation
    teardowns cannot restore out of order.

    The coordinator protects flag **restoration**, not query-row attribution:
    same-thread nested operations share one ``queries_log``, so an outer
    capture intentionally includes the nested interval.
    """

    def __init__(self) -> None:
        self._lock: threading.Lock = threading.Lock()
        self._active: dict[BaseDatabaseWrapper, int] = {}
        self._saved: dict[BaseDatabaseWrapper, bool] = {}

    def acquire(self, database_connection: "BaseDatabaseWrapper") -> _CaptureToken:
        """Enable debug-cursor logging on ``database_connection`` and return the token."""
        with self._lock:
            depth = self._active.get(database_connection, 0)
            if not depth:
                self._saved[database_connection] = database_connection.force_debug_cursor
                database_connection.force_debug_cursor = True
            self._active[database_connection] = depth + 1
        return _CaptureToken(database_connection)

    def release(self, token: _CaptureToken) -> None:
        """Release one bracket; the final overlapping release restores the saved flag."""
        database_connection = token.database_connection
        with self._lock:
            depth = self._active[database_connection]
            if depth > 1:
                self._active[database_connection] = depth - 1
            else:
                database_connection.force_debug_cursor = self._saved.pop(database_connection)
                del self._active[database_connection]


_coordinator = _CursorCaptureCoordinator()


def _serialize_sql_row(
    database_connection: "BaseDatabaseWrapper",
    entry: "Mapping[str, str]",
) -> _DebugSQLRow:
    """Serialize one Django query-log ``entry`` to the six-key wire row.

    The wire keys are deliberate literals (a graphene client's existing
    tooling parses these exact bytes - never derive them through a casing
    helper), and ``isSlow`` / ``isSelect`` derive here, never at a call site.
    The logged statement is preserved verbatim: ``execute()`` entries arrive
    interpolated via ``ops.last_executed_query``; ``executemany()`` entries
    keep Django's raw ``"<N> times: <parameterized sql>"`` form (and are
    never a select).
    """
    sql = str(entry["sql"])
    duration = float(entry["time"])
    return {
        "vendor": database_connection.vendor,
        "alias": database_connection.alias,
        "sql": sql,
        "duration": duration,
        "isSlow": duration > _SLOW_QUERY_SECONDS,
        "isSelect": sql.lower().strip().startswith("select"),
    }


def _serialize_exception(exception: BaseException) -> _DebugExceptionRow:
    """Serialize ``exception`` to graphene's ``wrap_exception``-shaped triple.

    ``format_exception(exception)`` reads the exception's own ``__traceback__``:
    serialization happens after graphql-core's ``except`` block finished, so
    ambient state (``traceback.format_exc()`` / ``sys.exc_info()``) is gone.

    An exception raised again keeps its earlier frames behind the newest, so the traceback
    of one stored and raised by many rows grows without end. The limit keeps the newest
    frames, enough for a raise that crosses a worker thread's full stack and the waiting
    one. A project's own ``sys.tracebacklimit`` replaces it.
    """
    limit = None if hasattr(sys, "tracebacklimit") else 2 * sys.getrecursionlimit()
    return {
        "excType": str(type(exception)),
        "message": str(exception),
        "stack": "".join(traceback.format_exception(exception, limit=limit)),
    }


def _terminal_original_error(original: Exception) -> BaseException:
    """Walk nested ``GraphQLError.original_error`` links from ``original`` to the terminal exception.

    ``original`` is a result error's ``original_error``: the walk starts on it.
    A terminal ``GraphQLError`` is retained: graphql-core uses that exact shape
    when a resolver explicitly raises ``GraphQLError``.
    """
    candidate = original
    while isinstance(candidate, GraphQLError) and candidate.original_error is not None:
        candidate = candidate.original_error
    return candidate


def _collect_exceptions(execution_result: object) -> "list[_DebugExceptionRow]":
    """Serialize the execution exceptions represented by ``execution_result``'s errors.

    Reads the result's ``errors``, where ``None`` (a ``None`` result reads the
    same) is no errors, and owns the filter that keeps a ``GraphQLError`` whose ``original_error``
    is not ``None`` (graphql-core's marker distinguishing an execution exception
    from a pure parse/validation error; a result's errors are always
    ``GraphQLError`` instances). Result-error order is preserved and distinct outer errors are
    never speculatively deduplicated: an exception several of them share fills a row for each
    and is serialized once.
    """
    errors = read_attr(execution_result, "errors", None)
    if errors is None:
        return []
    originals: list[Exception] = []
    for error in list_of(errors):
        if not isinstance(error, GraphQLError) or error.original_error is None:
            continue
        originals.append(error.original_error)
        if len(originals) >= _MAX_EXCEPTION_ROWS:
            break
    terminals = [_terminal_original_error(original) for original in originals]
    unique = {id(terminal): terminal for terminal in terminals}
    rows = {key: _serialize_exception(terminal) for key, terminal in unique.items()}
    return [rows[id(terminal)] for terminal in terminals]


def _query_log_entries_since(
    snapshot: _ConnectionSnapshot,
    budget: int = _MAX_SQL_ROWS,
) -> list[dict[str, str]]:
    """Return the query-log entries appended since ``snapshot`` was taken.

    Reads at most ``budget`` entries via indexed tail access over the clamped
    window, mirroring Django's own length-snapshot approach: it cannot
    raise when ``reset_queries()`` shortened the log, and it is explicitly
    **best effort after rollover** - once a full deque evicts old rows while
    staying the same length, a length snapshot cannot distinguish old from
    new entries and may omit some or all operation queries
    (``CaptureQueriesContext`` shares the limitation). The bound keeps a deep
    stale log from costing a full copy when only the earliest rows can publish.
    """
    log = snapshot.database_connection.queries_log
    length = len(log)
    start = min(snapshot.query_log_start, length)
    end = min(start + budget, length)
    return [log[index] for index in range(start, end)]


def _truncate(text: str, limit: int) -> str:
    """Cut ``text`` to ``limit`` characters, marking it when anything was dropped.

    The one truncation primitive both row families use, so the SQL and
    exception paths cannot drift in either the cut point or the marker.
    """
    if len(text) <= limit:
        return text
    return text[:limit] + _TRUNCATION_MARKER


def _row_cost(row: "Mapping[str, object]") -> int:
    """Return the total characters in one row's string values.

    Numbers and booleans are bounded by their types, so a row's variable cost is its
    strings; counting them would make the budget depend on the repr of a float.
    """
    return sum(len(value) for value in row.values() if isinstance(value, str))


def _affordable(rows: "Sequence[Mapping[str, object]]", budget: int) -> int:
    """Return how many leading ``rows`` fit ``budget`` characters together."""
    return sum(total <= budget for total in accumulate(map(_row_cost, rows)))


def _apply_payload_caps(
    sql_rows: "list[_DebugSQLRow]",
    exception_rows: "list[_DebugExceptionRow]",
) -> _DebugPayload:
    """Bound the assembled rows to the payload caps, deterministically (spec-048 Decision 6).

    For the same assembled rows this yields the same payload.

    1. Keep the earliest rows in each list up to its row-count cap. The
       first queries explain how the operation started.
    2. Truncate the selected SQL, message, and traceback fields as needed
       and append the marker to each truncated field.
    3. Admit whole rows within ``_MAX_PAYLOAD_TEXT_CHARS``, counting every
       string value in each row. Exception rows draw from the shared budget
       first because they explain a failure. SQL rows use the remainder.
       Admission stops at the first unaffordable row in each list.

    The returned map always contains both lists.
    """
    truncated_sql: list[_DebugSQLRow] = [
        {**row, "sql": _truncate(row["sql"], _MAX_SQL_TEXT_CHARS)}
        for row in sql_rows[:_MAX_SQL_ROWS]
    ]
    truncated_exceptions: list[_DebugExceptionRow] = [
        {
            **row,
            "message": _truncate(row["message"], _MAX_EXCEPTION_MESSAGE_CHARS),
            "stack": _truncate(row["stack"], _MAX_EXCEPTION_STACK_CHARS),
        }
        for row in exception_rows[:_MAX_EXCEPTION_ROWS]
    ]
    exceptions = truncated_exceptions[: _affordable(truncated_exceptions, _MAX_PAYLOAD_TEXT_CHARS)]
    remaining = _MAX_PAYLOAD_TEXT_CHARS - sum(map(_row_cost, exceptions))
    sql = truncated_sql[: _affordable(truncated_sql, remaining)]
    return {"sql": sql, "exceptions": exceptions}


def _build_payload(
    snapshots: "list[_ConnectionSnapshot]",
    execution_result: object,
) -> _DebugPayload:
    """Assemble the completed ``debug`` payload from the captured logs and the result.

    Every call returns fresh list containers. The two collection phases each
    degrade independently - a failure is caught as ``Exception``, logged
    server-side, and costs only its own list - so the wire contract is unchanged
    (both lists are always present) and the operation's real ``data`` / ``errors``
    are never put at risk by a diagnostic. SQL collection keeps the rows serialized
    so far. ``_collect_exceptions`` returns its own list, so a failure inside it
    leaves an empty one.

    A degraded exception list also hands the whole text budget to the SQL rows,
    since ``_apply_payload_caps`` spends it on exceptions first. The assembled
    rows then pass through that helper, so every payload this function returns is
    already bounded.
    """
    sql_rows: list[_DebugSQLRow] = []
    try:
        for snapshot in snapshots:
            remaining = _MAX_SQL_ROWS - len(sql_rows)
            sql_rows.extend(
                _serialize_sql_row(snapshot.database_connection, entry)
                for entry in _query_log_entries_since(snapshot, remaining)
            )
    except Exception:
        logger.exception(
            "DjangoDebugExtension: SQL diagnostic collection failed; the debug payload "
            "degrades to the rows serialized so far. The operation result is unaffected.",
        )
    try:
        exception_rows = _collect_exceptions(execution_result)
    except Exception:
        logger.exception(
            "DjangoDebugExtension: exception diagnostic collection failed; the debug "
            "payload degrades to an empty exceptions list. The operation result is "
            "unaffected.",
        )
        exception_rows = []
    return _apply_payload_caps(sql_rows, exception_rows)


class _DebugOperationState(OperationState):
    """One operation's capture, for the extension answering it.

    ``snapshots`` is the bracket this operation took: ``None`` until every
    connection is bracketed, and for good when the fail-closed gate withheld it.
    ``payload`` is what the teardowns build and ``get_results`` publishes.
    """

    __slots__: tuple[str, ...] = ("payload", "snapshots")

    def __init__(self, execution_context: "ExecutionContext") -> None:
        super().__init__(execution_context)
        self.payload: _DebugPayload | None = None
        self.snapshots: list[_ConnectionSnapshot] | None = None


def _required_acknowledgement(value: object) -> bool:
    """Return ``allow_unsafe_production`` as the real ``bool`` it must be, else raise.

    An environment variable read straight through is a string, and ``"false"`` is truthy: a
    truthiness test would arm the disclosure the deployment meant to refuse.
    """
    if type(value) is not bool:
        raise ConfigurationError(
            "DjangoDebugExtension(allow_unsafe_production=...) must be a bool; got "
            f"{introspection.describe(value)}. A truthy non-bool would arm "
            "the production disclosure, so it is refused rather than interpreted.",
        )
    return value


class DjangoDebugExtension(_OperationBoundExtension[_DebugOperationState]):
    """Development-only extension publishing query-log SQL and exceptions under ``extensions["debug"]``.

    Development tool - NEVER enable on an internet-facing schema: the payload
    carries unmasked exception details (type, message, traceback with server
    paths) and interpolated SQL parameter values, and the response containing
    them is routinely copied downstream (see the module docstring for the
    full disclosure surface).

    **Fails closed under ``settings.DEBUG = False``** (spec-048 Decision 5).
    At operation start the extension checks the setting; when it is anything but
    ``True`` and the deployment has not acknowledged the disclosure, the extension is inert
    - it acquires no debug cursor, snapshots no query log, builds no payload,
    and ``get_results`` returns ``{}`` - and logs one warning naming the
    misconfiguration. The operation itself still runs normally: a diagnostic
    that refuses to disclose must not also refuse the request.

    Opt-in is the **class** in ``extensions=[..., DjangoDebugExtension]``:
    Strawberry constructs class entries per operation with zero arguments and
    assigns ``execution_context`` afterward. The ``__init__`` takes exactly one
    keyword-only argument, ``allow_unsafe_production``, whose ``False`` default
    is what a zero-argument class entry gets; acknowledging the disclosure is
    spelled as a factory entry,
    ``lambda: DjangoDebugExtension(allow_unsafe_production=True)``, which keeps
    the fresh-per-operation instance. This deliberately differs from the
    optimizer's singleton-in-a-factory shape - the optimizer preserves a
    cross-request plan cache; this extension has no cross-request state at all.

    **The capture belongs to the operation, not to this object.** The
    snapshots and the payload live on the state
    ``extensions/operation_state.py`` binds for the operation being answered,
    which is what lets even a shared entry under a ``DjangoSchema`` answer each
    operation with its own - and what makes a parse failure publish no payload
    rather than the last successful operation's SQL and exception text. On a
    plain ``strawberry.Schema`` there is no package runner to bind anything, so
    the state is the fresh instance's own: a class entry and a factory that
    builds one are operation-local there, and a pre-built instance (the
    deprecated form the engine warns about at schema construction) is outside
    the guarantee.

    List this class **after** any masking extension (``MaskErrors``):
    teardowns unwind LIFO, and masking strips ``original_error`` in its own
    teardown, so debug must tear down first to read the originals. Listed
    before it, ``exceptions`` reads ``[]``. (This governs the refresh build
    below - see ``on_execute`` for the streaming seam, where the payload is
    necessarily assembled before any masking teardown runs.)

    Lifecycle: ``on_operation`` brackets every configured database connection
    with Django's own debug cursor (``force_debug_cursor``, saved-value
    restore, overlap-safe) pre-yield, and at teardown - inside ``finally`` -
    slices each database connection's
    query log, serializes the rows and the result's ``original_error``
    chain, and stashes the payload **only when** ``execution_context.result``
    is a graphql-core ``ExecutionResult`` (GraphQL execution ran). Sync
    parse/validation early-returns assign strawberry's own ``ExecutionResult`` to ``result``;
    the async path assigns a strawberry ``PreExecutionError``
    before teardown - neither is a graphql-core execution result, so the stash stays absent
    and ``get_results`` keeps returning ``{}`` even if the engine's
    early-result plus teardown-failure recovery path calls it a second
    time after teardown. ``get_results`` is a pure, idempotent read of that
    stash: ``{"debug": <payload>}`` once a teardown published it, ``{}``
    otherwise.

    The stash is written by TWO teardowns. ``on_execute``'s teardown runs the
    moment graphql-core returned - execution data is complete there, and on
    the engine's streaming path (``Schema.stream``, which the package's
    ``graphql-transport-ws`` consumer calls for every operation type) the
    engine reads the extension results INSIDE the still-open operation
    context, BEFORE ``on_operation`` teardown runs - so without an
    ``on_execute`` stash the streaming seam could never carry
    ``extensions["debug"]`` at all. On the non-streaming paths ``on_operation``
    teardown then REBUILDS the stash from the completed log, and the engine
    reads the results after that rebuild, so the masking-extension
    list-order contract above keeps governing what execute/execute_sync
    publish, while streaming transports receive the pre-masking payload the
    executing hook saw (each frame's ``errors`` are masked after it was read; the
    diagnostic keeping originals is its documented purpose).
    """

    def __init__(self, *, allow_unsafe_production: bool = False) -> None:
        """Record the deployment's acknowledgement, defaulting to the safe answer.

        Keyword-only and defaulting to ``False`` so Strawberry's zero-argument
        construction of a bare class entry produces the fail-closed instance.
        Acknowledging is therefore something a deployment must SPELL, through
        the factory form ``lambda: DjangoDebugExtension(allow_unsafe_production=True)``
        - which keeps the fresh-per-operation instance a bare class entry gives.

        A non-bool raises ``ConfigurationError`` here (``_required_acknowledgement``).
        The engine calls a factory entry per operation, so its error comes with each
        operation and not when the schema is built.
        """
        super().__init__()
        self.allow_unsafe_production: bool = _required_acknowledgement(allow_unsafe_production)

    @override
    def _new_operation_state(self, execution_context: "ExecutionContext") -> _DebugOperationState:
        """Build this operation's capture state."""
        return _DebugOperationState(execution_context)

    @override
    def on_operation(self) -> "Iterator[None]":
        """Bracket the operation with the debug cursor; assemble the payload at teardown.

        One synchronous generator serves both execution colors (the engine
        enters sync generator hooks on the async path too). The fail-closed
        gate is the first thing pre-yield, so a withheld operation pays for no
        bracket and no snapshot. Otherwise, pre-yield, an ``ExitStack``
        acquires a reference-counted bracket token and a
        query-log snapshot for every configured database connection - and
        unwinds the already-acquired connections if a later acquisition fails
        (setup stays fail-loud; nothing executed yet). Post-yield, inside
        ``finally``, the payload builder runs only when
        ``execution_context.result`` is a graphql-core ``ExecutionResult``
        (its diagnostic failures degrade, never raise) and the stack
        releases every token, the last overlapping release restoring each
        database connection's saved ``force_debug_cursor`` value.
        """
        state = self._operation_state()
        # ``settings.DEBUG`` is read per operation (a test may flip it between two); only the
        # exact boolean ``True`` opens the disclosure path (spec-048 Decision 5).
        if state is None or not (self.allow_unsafe_production or django_setting("DEBUG") is True):
            # With no state bound there is no operation to capture for, or to warn about.
            if state is not None:
                logger.warning(
                    "DjangoDebugExtension is installed on a schema running without "
                    "settings.DEBUG = True or an allow_unsafe_production acknowledgement; "
                    "the debug payload is withheld. Remove the extension from this schema's "
                    "extensions list, or pass "
                    "lambda: DjangoDebugExtension(allow_unsafe_production=True) if the "
                    "disclosure is deliberate.",
                )
            yield
            return
        snapshots: list[_ConnectionSnapshot] = []
        with ExitStack() as stack:
            for database_connection in connections.all():
                token = _coordinator.acquire(database_connection)
                _ = stack.callback(_coordinator.release, token)
                snapshots.append(
                    _ConnectionSnapshot(
                        database_connection=database_connection,
                        query_log_start=len(database_connection.queries_log),
                    ),
                )
            state.snapshots = snapshots
            try:
                yield
            finally:
                # What ``execute`` and ``execute_sync`` publish. A streamed operation has
                # read its payload already, from the ``on_execute`` stash.
                self._stash_payload_if_executed(state)

    @override
    def on_execute(self) -> "Iterator[None]":
        """Stash the payload the moment graphql-core returns, before any operation teardown.

        The engine's streaming path reads the extension results inside the
        still-open operation context (``Schema._handle_execution_result``
        runs there), so a stash built only at ``on_operation`` teardown never
        reaches a streaming transport. This teardown runs once the engine has
        assigned graphql-core's result, so the payload built here is the one a
        streamed query or mutation publishes. A subscription has no result yet, so
        nothing is stashed for it. The non-streaming paths read the results after
        ``on_operation``'s rebuild overwrites this stash, so their published payload
        is unchanged. Inert (fail-closed) instances never bracketed:
        ``state.snapshots`` is ``None`` and the hook contributes nothing.
        """
        state = self._operation_state()
        if state is None or state.snapshots is None:
            yield
            return
        try:
            yield
        finally:
            self._stash_payload_if_executed(state)

    def _stash_payload_if_executed(self, state: _DebugOperationState) -> None:
        """Build and stash the payload when GraphQL execution assigned a result.

        The one stash writer, shared by the two teardowns. Publish only when
        ``execution_context.result`` is a graphql-core ``ExecutionResult``:
        parse/validation early-returns leave ``result`` as strawberry's own
        ``ExecutionResult`` (sync) or a strawberry ``PreExecutionError``
        (async ``_handle_execution_result``); stashing an empty payload for those shapes
        would let the engine's
        early-return + teardown-failure recovery path's second ``get_results``
        call publish ``debug`` for an operation that never executed (the
        no-``debug``-key contract). The diagnostic's own failures degrade
        inside ``_build_payload`` and never raise from here.
        """
        result = state.execution_context.result
        if isinstance(result, GraphQLExecutionResult):
            state.payload = _build_payload(state.snapshots or [], result)

    @override
    def get_results(self) -> dict[str, _DebugPayload]:
        """Return ``{"debug": <payload>}`` once the stash exists, else ``{}``.

        A pure, idempotent read: never a mutate-or-pop, never a write to
        ``execution_context`` or an existing result-extensions map. Absent
        stash (the parse/validation early-return paths call this before the
        hook's teardown) contributes ``{}`` so no ``debug`` key is published
        for an operation that never executed.
        """
        state = self._operation_state()
        payload = None if state is None else state.payload
        if payload is None:
            return {}
        return {"debug": payload}

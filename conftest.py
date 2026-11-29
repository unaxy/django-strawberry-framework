"""Repo-root pytest hooks shared by every test tree in ``testpaths``.

Owns five concerns, all repo-root because each spans every test tree -
``tests/``, ``examples/fakeshop/test_query/``, per-app
``examples/fakeshop/apps/*/tests/`` - while ``tests/conftest.py`` loads only
when ``tests/`` is collected:

1. The ``pg`` marker (registered in ``pytest.ini``): Postgres-only tests -
   vendor-specific SQL such as the LATERAL-join nested-fetch strategy -
   are auto-skipped unless the suite runs against Postgres (the
   ``FAKESHOP_PG_DSN`` settings branch in
   ``examples/fakeshop/config/settings.py``; the ``test-postgres`` CI job).

2. The "async + database => transactional" collection rule. An async test
   reaches the ORM on asgiref's executor thread, outside the transaction
   pytest-django opens on the main thread, so a non-transactional async test
   commits rows into the shared database and leaks them into later tests.
   Collection fails and names every offender, whichever tree it sits in.

3. Stray-connection tracking for the Postgres tier. Async tests open ORM
   connections in asgiref's thread-sensitive executor threads and (under
   ``DJANGO_ALLOW_ASYNC_UNSAFE``) in per-asyncio-task contextvar contexts.
   pytest-django's teardown runs ``connections.close_all()`` on the MAIN
   thread only, so those handles stay open for the life of the worker - on
   SQLite that surfaces as ``ResourceWarning`` (the root-installed
   ``tests/_db_connections.py`` plugin closes those handles); on Postgres it
   holds the per-worker test database
   open and xdist teardown intermittently fails with ``DROP DATABASE
   test_fakeshop_gwN ... is being accessed by other users``. The tracking
   here mirrors the SQLite wrapper but closes at SESSION teardown (executor
   threads legitimately REUSE their thread-local connection across tests,
   so per-test closing would break the live wrapper), ordered BEFORE
   pytest-django drops the databases via the ``django_db_setup``
   dependency. Backend modules stay separate: this touches only
   ``django.db.backends.postgresql``.

4. Model-registry restoration, installed through ``tests/_app_registry.py`` as
   an autouse plugin so function-local model declarations in every test tree
   are removed before later tests inspect Django's relation graph.

5. The shared-checkout guard. Loading the shared checkout's conftest (in the
   folder that holds ``.work/``) stops pytest before collection unless the
   maintainer explicitly overrides the guard. Agents run pytest in a private
   copy through ``scripts/work.py``
   (``scripts/shared_checkout_guard.py::pytest_refusal``).
"""

import asyncio
import contextlib
import copy
import inspect
import json
import os
import threading
from pathlib import Path
from typing import TYPE_CHECKING, Protocol, TypeVar

import pytest
from django.core.exceptions import ImproperlyConfigured
from django.db import connection
from django.test import SimpleTestCase

from scripts import shared_checkout_guard

pytest_plugins = ["tests._app_registry", "tests._db_connections"]

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator, Mapping


class _Closeable(Protocol):
    """A raw DB-API connection, as far as the session-teardown drain needs it."""

    def close(self) -> None: ...


_Wrapper = TypeVar("_Wrapper")

#: Raw psycopg connections opened from an executor thread or under a running
#: event loop - the handles main-thread ``close_all()`` can never reach.
#: ``list.append`` is GIL-atomic, so cross-thread appends need no lock; the
#: drain runs single-threaded at session teardown.
_stray_postgres_connections: list[_Closeable] = []

#: Attribute of ``django.db.backends.postgresql.base`` that holds
#: ``_stray_postgres_connections``: pg-tier tests read the registry there without
#: importing this conftest by module path, and its presence marks the tracking
#: wrapper as installed.
_STRAY_REGISTRY_ATTR = "_dst_stray_connection_registry"


def _opened_outside_main_thread_sync_context() -> bool:
    """Return whether the caller cannot be closed by main-thread teardown."""
    if threading.current_thread() is not threading.main_thread():
        return True
    try:
        _ = asyncio.get_running_loop()
    except RuntimeError:
        return False
    return True


def _open_tracked(
    original: "Callable[[_Wrapper, object], _Closeable]",
    wrapper: _Wrapper,
    conn_params: object,
) -> _Closeable:
    """Open a connection through ``original``, recording it when it is a stray one."""
    connection = original(wrapper, conn_params)
    if _opened_outside_main_thread_sync_context():
        _stray_postgres_connections.append(connection)
    return connection


def _install_postgres_connection_tracking() -> None:
    """Wrap the Postgres backend's connection factory with stray tracking."""
    try:
        from django.db.backends.postgresql import base as postgres_base  # noqa: PLC0415 - psycopg is optional
    except ImportError:
        return
    except ImproperlyConfigured as error:
        if str(error) != "Error loading psycopg2 or psycopg module":
            raise
        # psycopg absent: the sqlite-only coverage tier.
        return
    if getattr(postgres_base, _STRAY_REGISTRY_ATTR, None) is not None:
        return  # already installed (defensive against double import).
    original = postgres_base.DatabaseWrapper.get_new_connection

    def _tracking_get_new_connection(
        self: postgres_base.DatabaseWrapper,
        conn_params: object,
    ) -> _Closeable:
        return _open_tracked(original, self, conn_params)

    postgres_base.DatabaseWrapper.get_new_connection = _tracking_get_new_connection
    # The backend module declares no such attribute; it is the registry's shared
    # anchor (see ``_STRAY_REGISTRY_ATTR``), so it is written by name.
    setattr(postgres_base, _STRAY_REGISTRY_ATTR, _stray_postgres_connections)


_install_postgres_connection_tracking()


@pytest.fixture(autouse=True, scope="session")
def _close_stray_postgres_connections(
    django_db_setup: None,
) -> "Iterator[None]":
    """Close tracked stray Postgres connections before the test DBs drop.

    Depending on ``django_db_setup`` orders this fixture's teardown BEFORE
    pytest-django's database teardown (finalizers run in reverse setup
    order), so every executor-thread / task-context connection is closed
    before ``DROP DATABASE`` needs the database free. Already-closed or
    still-wrapped handles close idempotently; errors are irrelevant by this
    point and suppressed.
    """
    del (
        django_db_setup
    )  # requested for its teardown order; pytest rejects usefixtures on a fixture
    yield
    while _stray_postgres_connections:
        stray = _stray_postgres_connections.pop()
        with contextlib.suppress(Exception):
            stray.close()


def _django_db_signature(
    transaction: object = False,  # noqa: FBT002 - pytest-django's django_db signature
    reset_sequences: object = False,  # noqa: FBT002 - pytest-django's django_db signature
    databases: object = None,
    serialized_rollback: object = False,  # noqa: FBT002 - pytest-django's django_db signature
    available_apps: object = None,
) -> tuple[object, object, object, object, object]:
    """Bind a ``django_db`` marker's arguments exactly as pytest-django's signature does.

    ``transaction`` and ``reset_sequences`` are the first two positional parameters, so
    ``django_db(True)`` and ``django_db(transaction=True)`` mean the same thing; an argument
    pytest-django would reject raises the same ``TypeError`` here. Returns the five bound
    values in signature order, as pytest-django's own binding does.
    """
    return transaction, reset_sequences, databases, serialized_rollback, available_apps


def _uses_db_and_is_transactional(item: pytest.Item) -> tuple[bool, bool]:
    """Resolve a test's database setup the way pytest-django orders and runs it.

    Returns ``(uses_db, transactional)``. A ``django_db`` marker means database access, and
    it is transactional when ``transaction`` or ``reset_sequences`` is set (pytest-django
    runs a ``reset_sequences`` test as a ``TransactionTestCase``). Independently of any
    marker, requesting ``db`` means database access, and requesting ``transactional_db`` or
    ``live_server`` (directly or through another fixture, so ``django_db_reset_sequences``
    counts) makes the test transactional whatever the marker says.
    """
    marker = item.get_closest_marker("django_db")
    if marker is None:
        uses_db = transactional = False
    else:
        marker_args: tuple[object, ...] = marker.args
        marker_kwargs: Mapping[str, object] = marker.kwargs
        transaction, reset_sequences, *_ = _django_db_signature(*marker_args, **marker_kwargs)
        uses_db = True
        transactional = bool(transaction or reset_sequences)
    fixtures = getattr(item, "fixturenames", ())
    transactional = transactional or "transactional_db" in fixtures or "live_server" in fixtures
    uses_db = uses_db or "db" in fixtures
    return uses_db, transactional


def _refuse_nontransactional_async_db_tests(items: list[pytest.Item]) -> None:
    """Fail collection for an ``async`` test that uses the database non-transactionally.

    An async test reaches the ORM through ``sync_to_async`` (or Django's ``a*`` methods),
    which run on asgiref's thread-sensitive executor thread. That thread's connection sits
    outside the transaction pytest-django opens on the main thread for a plain ``django_db``
    test or a ``db`` fixture, so rows written there are committed to the shared in-memory
    SQLite database and leak into every later test in the process. A transactional test
    flushes after the test, so the rule is "async + database => transactional". Enforcing it
    at collection makes the failure deterministic and names the offending test, instead of
    surfacing later as a nondeterministic row-count failure in an unrelated module.

    Every offender is collected before raising so one run reports them all. ``asyncio_mode =
    auto`` means async tests carry no explicit asyncio marker, so the coroutine check is the
    only signal; ``get_closest_marker`` covers module-level ``pytestmark`` and lets a
    per-test marker override it. Methods of Django's own test classes are skipped:
    pytest-django ignores ``django_db`` on them, and Django runs an async test method
    through ``async_to_sync``, which keeps its ORM calls on the thread holding the test's
    transaction.
    """
    offenders: list[str] = []
    for item in items:
        function: object = getattr(item, "obj", None)
        if function is None or not inspect.iscoroutinefunction(function):
            continue
        test_class = getattr(item, "cls", None)
        if test_class is not None and issubclass(test_class, SimpleTestCase):
            continue
        uses_db, transactional = _uses_db_and_is_transactional(item)
        if uses_db and not transactional:
            offenders.append(item.nodeid)
    if offenders:
        listing = "\n".join(f"  {nodeid}" for nodeid in offenders)
        raise pytest.UsageError(
            "async tests that use the database must be transactional - a plain django_db "
            "marker or db fixture opens its transaction on the main thread and cannot contain "
            "ORM writes made on asgiref's executor thread, so those rows leak into later "
            "tests. Mark @pytest.mark.django_db(transaction=True) (or request "
            "transactional_db) on:\n" + listing,
        )


def _skip_pg_tests_off_postgres(items: list[pytest.Item]) -> None:
    """Skip ``pg``-marked tests when the default DB vendor is not Postgres.

    ``connection.vendor`` is a static attribute of the configured backend -
    reading it opens no database connection, so this is safe at collection
    time under pytest-django (Django is already set up by then).
    """
    if connection.vendor == "postgresql":
        return
    skip_pg = pytest.mark.skip(reason="requires the Postgres tier (FAKESHOP_PG_DSN)")
    for item in items:
        if "pg" in item.keywords:
            item.add_marker(skip_pg)


def pytest_configure(config: pytest.Config) -> None:
    """Stop a run that loads this conftest from the shared checkout (``--rootdir`` aside)."""
    if hasattr(config, "workerinput"):
        return
    # The module, not its names: pluggy reads every ``pytest_*`` name in a conftest as a hook.
    reason = shared_checkout_guard.pytest_refusal(Path(__file__).parent, os.environ)
    if reason is not None:
        pytest.exit(reason, returncode=pytest.ExitCode.USAGE_ERROR)


def pytest_collection_modifyitems(items: list[pytest.Item]) -> None:
    """Apply the collection rules to every collected item, whichever tree it came from."""
    _refuse_nontransactional_async_db_tests(items)
    _skip_pg_tests_off_postgres(items)


# ---------------------------------------------------------------------------
# Interpreter-derived nesting depths for the transport depth guards.
#
# Three test trees drive the same two guards with a pathologically nested
# document, and each takes it from the session fixtures below rather than
# hard-coding a depth. Both bounds are properties of the RUNNING interpreter,
# not constants:
#
# * ``json.loads``' scanner is bounded by the C stack. ``sys.setrecursionlimit``
#   does not move it (lowering the limit changes nothing), and the budget varies
#   by platform and interpreter - CPython 3.14 overflows near 74k depth on macOS
#   and tolerates well past 120k on the Linux CI runner.
# * ``copy.deepcopy`` recurses in pure Python, so IT is bounded by
#   ``sys.getrecursionlimit()`` and overflows around depth 500 everywhere.
#
# A hard-coded depth is therefore a document that overflows on whoever tuned it
# and parses cleanly everywhere else - and a depth guard whose input no longer
# overflows is a test that passes without exercising anything. Probe instead,
# once per session, and fail loudly when the interpreter offers no usable depth
# rather than skipping into a silent pass.
# ---------------------------------------------------------------------------

#: Ceiling for both probes. The array text is two bytes per level, so this
#: caps a document at 512 KiB - still under the package's own 1 MiB
#: request-body cap, which the live POST tiers actually hit.
_MAX_NESTING_PROBE_DEPTH = 262_144


def _nested_array_text(depth: int) -> str:
    """Return a syntactically valid JSON array nested ``depth`` levels deep."""
    return "[" * depth + "]" * depth


def _json_loads_overflow_depth() -> int | None:
    """Return the shallowest probed depth whose parse overflows ``json.loads``, if any.

    ``None`` when every probed depth parses: an interpreter whose parser
    tolerates the whole probe range offers no overflowing document within the
    request-body cap.
    """
    depth = 1024
    while depth <= _MAX_NESTING_PROBE_DEPTH:
        try:
            json.loads(_nested_array_text(depth))
        except RecursionError:
            return depth
        depth *= 2
    return None


def _deepcopy_overflow_depth() -> int:
    """Return the shallowest probed depth whose copy overflows ``copy.deepcopy``."""
    depth = 64
    while depth <= _MAX_NESTING_PROBE_DEPTH:
        nested: list[object] = []
        for _ in range(depth):
            nested = [nested]
        try:
            _ = copy.deepcopy(nested)
        except RecursionError:
            return depth
        depth *= 2
    msg = (
        f"copy.deepcopy walked a {_MAX_NESTING_PROBE_DEPTH}-deep value without "
        "overflowing, so the upload utility's RecursionError guard cannot be "
        "exercised."
    )
    raise RuntimeError(msg)


@pytest.fixture(scope="session")
def pathological_json_text() -> str:
    """Return a JSON array this interpreter's ``json.loads`` answers with ``RecursionError``.

    The input for the ``parse_json`` / ``parse_query_params`` depth guards: the
    document is syntactically valid, so nothing short of the parser's own stack
    budget rejects it.
    """
    depth = _json_loads_overflow_depth()
    if depth is None:
        msg = (
            f"json.loads parsed a {_MAX_NESTING_PROBE_DEPTH}-deep document without "
            "overflowing, so the transport's RecursionError guard cannot be exercised "
            "under a body this interpreter would accept. Raise "
            "_MAX_NESTING_PROBE_DEPTH only if the resulting body still fits the 1 MiB "
            "request-body cap."
        )
        raise RuntimeError(msg)
    return _nested_array_text(depth)


@pytest.fixture(scope="session")
def pathological_json_body(pathological_json_text: str) -> bytes:
    """``pathological_json_text`` as request-body bytes for the live tiers."""
    return pathological_json_text.encode()


@pytest.fixture(scope="session")
def deepcopy_overflow_operations_text() -> str:
    """Return an ``operations`` document ``json.loads`` accepts but ``copy.deepcopy`` cannot walk.

    The multipart guard needs the WINDOW between the two bounds: the envelope
    check must pass the document as a well-typed object, and the upload
    utility's unconditional ``copy.deepcopy`` must then overflow inside its own
    frame. The text is emitted directly rather than through ``json.dumps``
    because the ENCODER recurses too, and on the 3.10 floor - where both it and
    ``copy.deepcopy`` answer to the same ``sys.getrecursionlimit()`` - building
    the fixture overflowed before the test could run. When ``json.loads``
    overflows nowhere in the probe range the window is unbounded - the emitted
    text is still proven parseable below.
    """
    depth = _deepcopy_overflow_depth()
    loads_limit = _json_loads_overflow_depth()
    if loads_limit is not None and depth >= loads_limit:
        msg = (
            f"copy.deepcopy overflows at depth {depth} but json.loads already "
            f"overflows at {loads_limit}, so no document can reach the upload "
            "utility intact. The multipart depth guard has no exercisable input "
            "on this interpreter."
        )
        raise RuntimeError(msg)
    text = '{"0": ' + _nested_array_text(depth) + "}"
    # Prove the precondition rather than assume it: the guard under test only
    # matters for a document the envelope check has already accepted.
    json.loads(text)
    return text

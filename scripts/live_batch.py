"""Send many of fakeshop's live tests to one real server at the same time.

A pytest plugin. Everywhere else a live test calls the project inside its own process, one
request at a time. ``--live-batch`` starts fakeshop in a server process on PostgreSQL and runs
the tests ``scripts/live_batch_tests.json`` names on threads, a wave at a time: every test of a
wave writes its rows, waits at a gate for the others, and then all their requests leave
together. Each test checks its own answers as it always does, so a wrong answer, a request the
server keeps waiting and a server out of connections all fail it.

The tests are the live suites' own, unchanged. ``django.test.Client`` hands each request to a
handler; here that handler is ``LiveHandler``, which sends it over HTTP.

Every test has a database of its own, a copy of the migrated empty one, and names it in a
request header. The tests expect exact rows and reuse names, so they cannot share tables. The
server process, its schema, caches and threads are what they share: a test fails when it is
answered from another client's rows, or from state another request left, unless the answer
reads the same. Every copy counts its keys from a start of its own, so two tests that write the
same rows still get different ids. Clients competing for the same rows are not covered.

A listed test takes no fixture, sends at least one request, reads the shipped URLs and
settings, and leaves nothing for the server to see but committed rows: a patch, a signal
receiver or an open transaction in this process never reaches it, and a receiver also fires for
the tests beside it. ``refusal`` names what rules a test out by its shape. A listed test that
skips, sends nothing or gets an answer of status 500 or above fails. A warning is an error in
the server too.

The run needs PostgreSQL (``FAKESHOP_PG_DSN``) and a runner to itself, so it is refused off
GitHub Actions::

    python -m pytest -p scripts.live_batch --live-batch -o addopts=""
"""

from __future__ import annotations

import argparse
import inspect
import json
import os
import subprocess
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from dataclasses import dataclass, field
from http.client import HTTPConnection
from http.cookies import SimpleCookie
from itertools import count, repeat
from pathlib import Path
from typing import TYPE_CHECKING
from urllib.parse import quote, urlsplit, urlunsplit

import django.test.client
import pytest
from django.conf import settings
from django.core.handlers.wsgi import WSGIRequest
from django.core.servers.basehttp import ThreadedWSGIServer, WSGIRequestHandler
from django.core.wsgi import get_wsgi_application
from django.db import DEFAULT_DB_ALIAS, connection, connections
from django.http import HttpResponse
from django.test.utils import setup_databases, setup_test_environment
from django.urls import resolve
from django.utils.crypto import get_random_string
from pytest_django.plugin import blocking_manager_key
from typing_extensions import TypeIs, final

if TYPE_CHECKING:
    from collections.abc import Callable, Generator, Iterable, Sequence

    from _typeshed.wsgi import StartResponse, WSGIEnvironment
    from django.db.backends.utils import CursorWrapper

REPO_ROOT = Path(__file__).resolve().parent.parent
TESTS_FILE = "scripts/live_batch_tests.json"
SERVER_LOG = "live-server.log"
#: The request header that names the database a test has to itself.
DATABASE_HEADER = "X-Live-Database"
_DATABASE_KEY = f"HTTP_{DATABASE_HEADER.upper().replace('-', '_')}"
#: Seconds a request, or a test waiting at the gate, may take before it fails.
PATIENCE_SECONDS = 120.0
#: The tests that run at the same time.
WAVE = 200
#: The keys one test's database may hand out before they meet the next one's.
KEYS_PER_DATABASE = 100_000
#: The marks a listed test may carry; any other changes how the test is set up or whether it runs.
_PLAIN_MARKS = frozenset({"django_db", "parametrize"})
#: Response headers the server adds for the connection, which no in-process response carries.
_CONNECTION_HEADERS = frozenset({"connection", "date", "server"})
#: One row per connection a client holds.
_COUNT_CONNECTIONS = "SELECT 1 FROM pg_stat_activity WHERE backend_type = 'client backend'"
#: Makes every sequence of a database go on from one number.
_START_KEYS = (
    "SELECT setval(format('%%I.%%I', schemaname, sequencename)::regclass, %s) FROM pg_sequences"
)


@final
class Gate:
    """Hold the first request of every test in a wave until the whole wave has one ready."""

    def __init__(self, tests: int) -> None:
        """Expect ``tests`` arrivals."""
        self._awaited = tests
        self._lock = threading.Lock()
        self._open = threading.Event()

    def arrive(self) -> None:
        """Count one test as ready, or as finished without a request."""
        with self._lock:
            self._awaited -= 1
            if self._awaited <= 0:
                self._open.set()

    def wait(self) -> None:
        """Wait for the last arrival."""
        if not self._open.wait(PATIENCE_SECONDS):
            raise TimeoutError("the wave's other tests never reached the gate")


@dataclass
class Tally:
    """What the clients saw: each request's seconds, and the most in flight at once."""

    seconds: list[float] = field(default_factory=list)
    peak: int = 0
    _in_flight: int = 0
    _lock: threading.Lock = field(default_factory=threading.Lock)

    @contextmanager
    def request(self) -> Generator[None]:
        """Time one request."""
        with self._lock:
            self._in_flight += 1
            self.peak = max(self.peak, self._in_flight)
        started = time.perf_counter()
        try:
            yield
        finally:
            with self._lock:
                self._in_flight -= 1
                self.seconds.append(time.perf_counter() - started)

    def within(self, share: float) -> float:
        """Return the seconds that ``share`` of the requests finished within."""
        ordered = sorted(self.seconds)
        return ordered[min(int(len(ordered) * share), len(ordered) - 1)] if ordered else 0.0


class _Seat(threading.local):
    """What the test running on this thread owns: its gate until it sends, and its database."""

    gate: Gate | None = None
    database: str = ""
    sent: bool = False


_SEAT = _Seat()


def request_headers(environ: dict[str, object], *, enforce_csrf_checks: bool) -> dict[str, str]:
    """Return the HTTP headers that carry ``environ``, a test client's WSGI environ.

    ``Client`` turns the CSRF check off by marking the request object, which no wire carries, so
    a client that did not ask for the check sends a matching cookie and header, as a browser does.
    """
    headers = {
        key.removeprefix("HTTP_").replace("_", "-").title(): str(value)
        for key, value in environ.items()
        if key.startswith("HTTP_")
    }
    _ = headers.setdefault("Host", str(environ["SERVER_NAME"]))
    if environ.get("CONTENT_TYPE"):
        headers["Content-Type"] = str(environ["CONTENT_TYPE"])
    if not enforce_csrf_checks and "X-Csrftoken" not in headers:
        cookies = SimpleCookie(headers.get("Cookie", ""))
        if "csrftoken" not in cookies:
            cookies["csrftoken"] = get_random_string(32)
        headers["Cookie"] = "; ".join(f"{name}={cookies[name].coded_value}" for name in cookies)
        headers["X-Csrftoken"] = cookies["csrftoken"].value
    return headers


class LiveResponse(HttpResponse):
    """A response read off the wire, with the request a test client keeps beside it."""

    wsgi_request: WSGIRequest


def build_response(
    status: int,
    reason: str,
    headers: Iterable[tuple[str, str]],
    body: bytes,
) -> LiveResponse:
    """Return the response a test reads, made from what the server sent."""
    response = LiveResponse(body, status=status, reason=reason)
    del response.headers["Content-Type"]
    for name, value in headers:
        if name.lower() == "set-cookie":
            response.cookies.load(value)
        elif name.lower() not in _CONNECTION_HEADERS:
            earlier = response.headers.get(name)
            response.headers[name] = value if earlier is None else f"{earlier}, {value}"
    return response


@final
class LiveHandler:
    """The ``ClientHandler`` of a live batch: it sends each request to the server at ``port``."""

    def __init__(
        self,
        port: int,
        tally: Tally,
        *,
        enforce_csrf_checks: bool,
    ) -> None:
        """Take the server's port, the run's tally and what the client asked about CSRF."""
        self._port = port
        self._tally = tally
        self._enforce_csrf_checks = enforce_csrf_checks

    def __call__(self, environ: dict[str, object]) -> LiveResponse:
        """Send ``environ``'s request, the test's first one when the whole wave is ready."""
        if environ["wsgi.url_scheme"] != "http":
            raise ValueError("the live server speaks plain HTTP")
        headers = request_headers(environ, enforce_csrf_checks=self._enforce_csrf_checks)
        headers[DATABASE_HEADER] = _SEAT.database
        _SEAT.sent = True
        url = quote(str(environ["PATH_INFO"]).encode("latin-1"))
        if environ.get("QUERY_STRING"):
            url = f"{url}?{environ['QUERY_STRING']}"
        request = WSGIRequest(environ)
        body = request.body
        gate = _SEAT.gate
        if gate is not None:
            _leave()
            gate.wait()
        connection = HTTPConnection("127.0.0.1", self._port, timeout=PATIENCE_SECONDS)
        try:
            with self._tally.request():
                connection.request(str(environ["REQUEST_METHOD"]), url, body or None, headers)
                answer = connection.getresponse()
                content = answer.read()
        finally:
            connection.close()
        if answer.status >= 500:
            pytest.fail(f"the server answered {answer.status}; see {SERVER_LOG}")
        response = build_response(answer.status, answer.reason, answer.getheaders(), content)
        response.wsgi_request = request
        return response


#: ``json.loads`` typed as the ``object`` a decode returns.
_loads: Callable[[str], object] = json.loads


def _is_object_dict(value: object) -> TypeIs[dict[object, object]]:
    return isinstance(value, dict)


def _is_listing(value: object) -> TypeIs[dict[str, list[str]]]:
    """Whether ``value`` maps each module's path to the names of its tests."""
    return _is_object_dict(value) and all(isinstance(names, list) for names in value.values())


def load_tests(root: Path) -> set[str]:
    """Return the node ids, without their parameters, the batch runs."""
    listed = _loads((root / TESTS_FILE).read_text(encoding="utf-8"))
    if not _is_listing(listed):
        raise pytest.UsageError(f"{TESTS_FILE} is not an object of module paths and test names")
    return {f"{module}::{name}" for module, names in listed.items() for name in names}


def refusal(item: pytest.Item, plain_fixtures: frozenset[str]) -> str:
    """Return why ``item`` cannot run on a thread against the server, or an empty string.

    ``plain_fixtures`` are the ones every test of the live suites takes: they prepare this
    process, which serves nothing here.
    """
    if not isinstance(item, pytest.Function) or item.cls is not None:
        return "is not a plain function"
    if inspect.iscoroutinefunction(_function(item)):
        return "is async, and only the sync client is sent to the server"
    marks = {mark.name for mark in item.iter_markers()} - _PLAIN_MARKS
    if marks:
        return f"is marked {', '.join(sorted(marks))}"
    given = set(_arguments(item))
    asked = set(inspect.signature(_function(item)).parameters)
    fixtures = ((set(item.fixturenames) - plain_fixtures) | asked) - given
    return f"takes the fixtures {', '.join(sorted(fixtures))}" if fixtures else ""


def _function(item: pytest.Function) -> Callable[..., object]:
    """Return the function ``item`` calls."""
    function: object = getattr(item, "obj", None)
    if not callable(function):
        raise TypeError(f"{item.nodeid} holds no function")
    return function


def _arguments(item: pytest.Function) -> dict[str, object]:
    """Return the arguments ``parametrize`` gives this case."""
    return dict(item.callspec.params) if hasattr(item, "callspec") else {}


def _plain_fixtures(items: Iterable[pytest.Item]) -> frozenset[str]:
    """Return the fixtures all of ``items`` take."""
    taken = [set(item.fixturenames) for item in items if isinstance(item, pytest.Function)]
    return frozenset(set[str].intersection(*taken)) if taken else frozenset()


def _wanted(config: pytest.Config) -> bool:
    return bool(config.getoption("--live-batch"))


def pytest_addoption(parser: pytest.Parser) -> None:
    """Add ``--live-batch``."""
    parser.addoption("--live-batch", action="store_true", help="run the live batch")


def pytest_configure(config: pytest.Config) -> None:
    """Refuse a batch off GitHub Actions or without PostgreSQL, before collection starts."""
    if not _wanted(config):
        return
    if os.environ.get("GITHUB_ACTIONS") != "true":
        message = "--live-batch runs on GitHub Actions only; run the tests themselves here instead"
        raise pytest.UsageError(message)
    if not os.environ.get("FAKESHOP_PG_DSN"):
        message = "--live-batch needs PostgreSQL; set FAKESHOP_PG_DSN"
        raise pytest.UsageError(message)


@pytest.hookimpl(trylast=True)
def pytest_collection_modifyitems(config: pytest.Config, items: list[pytest.Item]) -> None:
    """Keep the listed tests, and refuse a list that names one the batch cannot run."""
    if not _wanted(config):
        return
    listed = load_tests(config.rootpath)
    plain = _plain_fixtures(items)
    mine = [item for item in items if item.nodeid.partition("[")[0] in listed]
    missing = listed - {item.nodeid.partition("[")[0] for item in mine}
    problems = [f"{nodeid} was not collected" for nodeid in sorted(missing)]
    problems += [f"{item.nodeid} {reason}" for item in mine if (reason := refusal(item, plain))]
    if problems:
        raise pytest.UsageError(
            f"{TESTS_FILE} names tests the batch cannot run:\n" + "\n".join(problems),
        )
    config.hook.pytest_deselected(items=[item for item in items if item not in set(mine)])
    items[:] = mine


@contextmanager
def _server(dsn: str) -> Generator[int]:
    """Serve fakeshop from the database ``dsn`` names; yield its port."""
    environ = {**os.environ, "FAKESHOP_PG_DSN": dsn}
    with (
        (REPO_ROOT / SERVER_LOG).open("w", encoding="utf-8") as log,
        subprocess.Popen(
            [
                sys.executable,
                "-W",
                "error",
                str(Path(__file__).resolve()),
                "serve",
            ],
            env=environ,
            stdout=subprocess.PIPE,
            stderr=log,
            text=True,
        ) as process,
    ):
        try:
            line = process.stdout.readline() if process.stdout else ""
            if not line.strip().isdigit():
                raise RuntimeError(f"the server did not start; see {SERVER_LOG}")
            yield int(line)
        finally:
            process.terminate()


@contextmanager
def _maintenance() -> Generator[CursorWrapper]:
    """Yield a cursor on a connection beside the tests' own."""
    maintenance = connections.create_connection(DEFAULT_DB_ALIAS)
    maintenance.settings_dict = {**maintenance.settings_dict, "NAME": "postgres"}
    try:
        with maintenance.cursor() as cursor:
            yield cursor
    finally:
        maintenance.close()


@contextmanager
def _peak_connections(peaks: list[int]) -> Generator[None]:
    """Append the most database connections open at once during the block to ``peaks``."""
    done = threading.Event()

    def watch() -> None:
        most = 0
        with _maintenance() as cursor:
            while not done.wait(0.1):
                cursor.execute(_COUNT_CONNECTIONS)
                most = max(most, sum(1 for _ in cursor))
        peaks.append(most)

    watcher = threading.Thread(target=watch)
    watcher.start()
    try:
        yield
    finally:
        done.set()
        watcher.join()


def _use_database(name: str) -> None:
    """Point this thread's default connection at the database ``name``."""
    mine = connections[DEFAULT_DB_ALIAS]
    if mine.settings_dict["NAME"] != name:
        mine.close()
        mine.settings_dict = {**mine.settings_dict, "NAME": name}


def _leave() -> None:
    """Count this thread's test at its gate if it finished without a request."""
    gate, _SEAT.gate = _SEAT.gate, None
    if gate is not None:
        gate.arrive()


@contextmanager
def _own_database(index: int, template: str) -> Generator[str]:
    """Give this thread a copy of ``template`` for the run's ``index``-th test; yield its name."""
    name = f"live_{index}"
    with _maintenance() as cursor:
        cursor.execute(f'CREATE DATABASE "{name}" TEMPLATE "{template}"')
    _use_database(name)
    try:
        with connection.cursor() as cursor:
            cursor.execute(_START_KEYS, [(index + 1) * KEYS_PER_DATABASE])
        yield name
    finally:
        connections.close_all()
        with _maintenance() as cursor:
            cursor.execute(f'DROP DATABASE "{name}" WITH (FORCE)')


def _run_test(
    item: pytest.Function,
    index: int,
    template: str,
    gate: Gate,
) -> pytest.CallInfo[None]:
    """Run the run's ``index``-th test on this thread; its first request waits for the wave."""
    _SEAT.gate, _SEAT.sent = gate, False

    def call() -> None:
        with _own_database(index, template) as _SEAT.database:
            try:
                _ = _function(item)(**_arguments(item))
            except pytest.skip.Exception as skipped:
                pytest.fail(f"it skipped ({skipped}); take it out of {TESTS_FILE}")
        if not _SEAT.sent:
            pytest.fail(f"it sent no request; take it out of {TESTS_FILE}")

    try:
        return pytest.CallInfo[None].from_call(call, when="call")
    finally:
        _leave()


def _run_waves(items: Sequence[pytest.Function], template: str) -> None:
    """Run ``items``, ``WAVE`` at the same time, each on its own copy of ``template``; report each."""
    for first in range(0, len(items), WAVE):
        wave = items[first : first + WAVE]
        gate = Gate(len(wave))
        with ThreadPoolExecutor(len(wave)) as pool:
            calls = pool.map(_run_test, wave, count(first), repeat(template), repeat(gate))
            for item, call in zip(wave, calls, strict=True):
                report = pytest.TestReport.from_item_and_call(item, call)
                item.ihook.pytest_runtest_logreport(report=report)


def _summary(
    tests: int,
    seconds: float,
    tally: Tally,
    open_connections: int,
) -> list[str]:
    """Return the run's figures, one per line."""
    return [
        f"{tests} tests in {seconds:.1f} s",
        f"{len(tally.seconds)} requests, at most {tally.peak} at once",
        (
            f"request seconds: half within {tally.within(0.5):.2f}, "
            f"95% within {tally.within(0.95):.2f}, slowest {tally.within(1):.2f}"
        ),
        f"at most {open_connections} database connections open at once",
    ]


_SUMMARY = pytest.StashKey[list[str]]()


def _run_batch(session: pytest.Session, items: Sequence[pytest.Function]) -> None:
    """Start the server, run every wave and report each test."""
    setup_test_environment(debug=False)
    _ = setup_databases(verbosity=0, interactive=False)
    database = f"{connection.settings_dict['NAME']}"
    connection.close()
    dsn = urlunsplit(urlsplit(os.environ["FAKESHOP_PG_DSN"])._replace(path=f"/{database}"))
    tally = Tally()
    peaks: list[int] = []
    started = time.perf_counter()
    with _server(dsn) as port, _peak_connections(peaks):

        def handler(*enforce_csrf_checks: bool) -> LiveHandler:
            return LiveHandler(port, tally, enforce_csrf_checks=all(enforce_csrf_checks))

        django.test.client.ClientHandler = handler
        _run_waves(items, database)
    seconds = time.perf_counter() - started
    session.config.stash[_SUMMARY] = _summary(len(items), seconds, tally, peaks[0])


@pytest.hookimpl(tryfirst=True)
def pytest_runtestloop(session: pytest.Session) -> bool | None:
    """Run the batch in place of pytest's own loop, which runs one test at a time."""
    if not _wanted(session.config) or bool(session.config.getoption("--collect-only")):
        return None
    if session.testsfailed:
        raise session.Interrupted(f"{session.testsfailed} errors during collection")
    with session.config.stash[blocking_manager_key].unblock():
        _run_batch(session, [item for item in session.items if isinstance(item, pytest.Function)])
    return True


def pytest_terminal_summary(
    terminalreporter: pytest.TerminalReporter,
    config: pytest.Config,
) -> None:
    """Print the run's figures, and add them to the job's page."""
    lines = config.stash.get(_SUMMARY, None)
    if lines is None:
        return
    terminalreporter.section("live batch")
    for line in lines:
        terminalreporter.write_line(line)
    page = os.environ.get("GITHUB_STEP_SUMMARY")
    if page:
        with Path(page).open("a", encoding="utf-8") as handle:
            _ = handle.write("".join(f"- {line}\n" for line in lines))


def serve() -> None:
    """Serve fakeshop on a free port, print the port, and stop when the parent says so.

    Django's threaded server, in one process: one thread and one database connection per request.
    """
    sys.path[:0] = [str(REPO_ROOT), str(REPO_ROOT / "examples" / "fakeshop")]
    _ = os.environ.setdefault("DJANGO_SETTINGS_MODULE", "config.test_settings")
    settings.DEBUG = False
    settings.ALLOWED_HOSTS = ["testserver"]
    application = get_wsgi_application()

    def on_the_clients_database(
        environ: WSGIEnvironment,
        start_response: StartResponse,
    ) -> Iterable[bytes]:
        _use_database(f"{environ.pop(_DATABASE_KEY)}")
        return application(environ, start_response)

    _ = resolve("/graphql/")  # builds the schema before the first client arrives

    class Server(ThreadedWSGIServer):
        request_queue_size: int = 4096

    server = Server(("127.0.0.1", 0), WSGIRequestHandler)
    server.set_app(on_the_clients_database)
    print(server.server_port, flush=True)
    server.serve_forever()


def main(argv: Sequence[str] | None = None) -> int:
    """Run the command line."""
    parser = argparse.ArgumentParser(description="Serve fakeshop for the live batch.")
    _ = parser.add_argument("command", choices=["serve"])
    _ = parser.parse_args(argv)
    serve()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

"""Send many of fakeshop's live tests to one real server at the same time.

A pytest plugin. Everywhere else a live test calls the project inside its own process, one
request at a time. ``--live-batch`` starts fakeshop in a server process on PostgreSQL and runs
the tests ``scripts/live_batch_tests.json`` names on threads, a wave at a time: every test of a
wave writes its rows, waits at a gate for the others, and then all their requests leave
together. Each test checks its own answers as it always does, so a wrong answer, a request left
waiting on another and a server out of connections all fail it.

The tests are the live suites' own, unchanged. ``django.test.Client`` hands each request to a
handler; here that handler is ``LiveHandler``, which sends it over HTTP.

``--live-data`` chooses what the tests of a wave share besides the server:

- ``own``: each test has a database of its own, a copy of the migrated empty one, and names it
  in a request header. A request answered from another client's rows fails its test.
- ``shared``: one database for every test, never emptied, so they also share tables and locks.

A listed test takes no fixture, reads the shipped URLs and settings, and patches nothing, since
a patch in this process never reaches the server. ``refusal`` names what rules a test out.

The run needs PostgreSQL (``FAKESHOP_PG_DSN``) and a runner to itself, so it is refused off
GitHub Actions::

    python -m pytest -p scripts.live_batch --live-batch --live-data own -o addopts=""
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
from functools import partial
from http.client import HTTPConnection
from http.cookies import SimpleCookie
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

if TYPE_CHECKING:
    from collections.abc import Callable, Iterable, Iterator, Sequence

REPO_ROOT = Path(__file__).resolve().parent.parent
TESTS_FILE = "scripts/live_batch_tests.json"
SERVER_LOG = "live-server.log"
#: The request header that names the database a test of an ``own`` run has to itself.
DATABASE_HEADER = "X-Live-Database"
#: Seconds a request, or a test waiting at the gate, may take before it fails.
PATIENCE_SECONDS = 120.0
#: The marks a listed test may carry; any other changes how the test is set up or whether it runs.
_PLAIN_MARKS = frozenset({"django_db", "parametrize"})
#: Response headers the server adds for the connection, which no in-process response carries.
_CONNECTION_HEADERS = frozenset({"connection", "date", "server"})


_COUNT_CONNECTIONS = "SELECT count(*) FROM pg_stat_activity WHERE backend_type = 'client backend'"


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
    server_errors: int = 0
    peak: int = 0
    _in_flight: int = 0
    _lock: threading.Lock = field(default_factory=threading.Lock)

    @contextmanager
    def request(self) -> Iterator[None]:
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

    def answered(self, status: int) -> None:
        """Count a response the server failed to produce."""
        if status >= 500:
            with self._lock:
                self.server_errors += 1

    def within(self, share: float) -> float:
        """Return the seconds that ``share`` of the requests finished within."""
        ordered = sorted(self.seconds)
        return ordered[min(int(len(ordered) * share), len(ordered) - 1)] if ordered else 0.0


class _Seat(threading.local):
    """What the test running on this thread owns: its gate until it sends, and its database."""

    gate: Gate | None = None
    database: str = ""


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


def build_response(
    status: int,
    reason: str,
    headers: Iterable[tuple[str, str]],
    body: bytes,
) -> HttpResponse:
    """Return the ``HttpResponse`` a test reads, made from what the server sent."""
    response = HttpResponse(body, status=status, reason=reason)
    del response.headers["Content-Type"]
    for name, value in headers:
        if name.lower() == "set-cookie":
            response.cookies.load(value)
        elif name.lower() not in _CONNECTION_HEADERS:
            earlier = response.headers.get(name)
            response.headers[name] = value if earlier is None else f"{earlier}, {value}"
    return response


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

    def __call__(self, environ: dict[str, object]) -> HttpResponse:
        """Send ``environ``'s request, the test's first one when the whole wave is ready."""
        if environ["wsgi.url_scheme"] != "http":
            raise ValueError("the live server speaks plain HTTP")
        headers = request_headers(environ, enforce_csrf_checks=self._enforce_csrf_checks)
        if _SEAT.database:
            headers[DATABASE_HEADER] = _SEAT.database
        url = quote(str(environ["PATH_INFO"]).encode("latin-1"))
        if environ.get("QUERY_STRING"):
            url = f"{url}?{environ['QUERY_STRING']}"
        request = WSGIRequest(environ)
        body = request.body
        if _SEAT.gate is not None:
            gate, _SEAT.gate = _SEAT.gate, None
            gate.arrive()
            gate.wait()
        connection = HTTPConnection("127.0.0.1", self._port, timeout=PATIENCE_SECONDS)
        try:
            with self._tally.request():
                connection.request(str(environ["REQUEST_METHOD"]), url, body or None, headers)
                answer = connection.getresponse()
                content = answer.read()
        finally:
            connection.close()
        self._tally.answered(answer.status)
        response = build_response(answer.status, answer.reason, answer.getheaders(), content)
        response.wsgi_request = request
        return response


def load_tests(root: Path) -> set[str]:
    """Return the node ids, without their parameters, the batch runs."""
    listed: dict[str, list[str]] = json.loads((root / TESTS_FILE).read_text(encoding="utf-8"))
    return {f"{module}::{name}" for module, names in listed.items() for name in names}


def refusal(item: pytest.Item, plain_fixtures: frozenset[str]) -> str:
    """Return why ``item`` cannot run on a thread against the server, or an empty string.

    ``plain_fixtures`` are the ones every test of the live suites takes: they prepare this
    process, which serves nothing here.
    """
    if not isinstance(item, pytest.Function) or item.cls is not None:
        return "is not a plain function"
    if inspect.iscoroutinefunction(item.obj):
        return "is async, and only the sync client is sent to the server"
    marks = {mark.name for mark in item.iter_markers()} - _PLAIN_MARKS
    if marks:
        return f"is marked {', '.join(sorted(marks))}"
    fixtures = set(item.fixturenames) - plain_fixtures - set(_arguments(item))
    return f"takes the fixtures {', '.join(sorted(fixtures))}" if fixtures else ""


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
    """Add the batch's options."""
    group = parser.getgroup("live batch")
    group.addoption("--live-batch", action="store_true", help="run the live batch")
    group.addoption(
        "--live-data",
        choices=["own", "shared"],
        default="own",
        help="what a wave shares",
    )
    group.addoption("--live-clients", type=int, default=200, help="the tests of one wave")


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
def _server(dsn: str) -> Iterator[int]:
    """Serve fakeshop from the database ``dsn`` names; yield its port."""
    environ = {**os.environ, "FAKESHOP_PG_DSN": dsn}
    with (REPO_ROOT / SERVER_LOG).open("w", encoding="utf-8") as log:
        process = subprocess.Popen(
            [sys.executable, str(Path(__file__).resolve()), "serve"],
            env=environ,
            stdout=subprocess.PIPE,
            stderr=log,
            text=True,
        )
        try:
            line = process.stdout.readline() if process.stdout else ""
            if not line.strip().isdigit():
                raise RuntimeError(f"the server did not start; see {SERVER_LOG}")
            yield int(line)
        finally:
            process.terminate()
            _ = process.wait(timeout=30)


@contextmanager
def _maintenance() -> Iterator[Callable[[str], int]]:
    """Yield a callable that runs one statement beside the tests and returns its first number."""
    maintenance = connections.create_connection(DEFAULT_DB_ALIAS)
    maintenance.settings_dict = {**maintenance.settings_dict, "NAME": "postgres"}

    def run(statement: str) -> int:
        with maintenance.cursor() as cursor:
            cursor.execute(statement)
            row: tuple[int, ...] | None = cursor.fetchone() if cursor.description else None
        return row[0] if row else 0

    try:
        yield run
    finally:
        maintenance.close()


@contextmanager
def _peak_connections(peaks: list[int]) -> Iterator[None]:
    """Append the most database connections open at once during the block to ``peaks``."""
    done = threading.Event()

    def watch() -> None:
        most = 0
        with _maintenance() as run:
            while not done.wait(0.1):
                most = max(most, run(_COUNT_CONNECTIONS))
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


def _run_test(item: pytest.Function, gate: Gate, database: str) -> pytest.CallInfo[None]:
    """Run one test on this thread; its first request waits for the wave."""
    _SEAT.gate, _SEAT.database = gate, database
    if database:
        _use_database(database)
    test: Callable[..., object] = item.obj

    def call() -> None:
        _ = test(**_arguments(item))

    try:
        return pytest.CallInfo[None].from_call(call, when="call")
    finally:
        if _SEAT.gate is not None:
            _SEAT.gate = None
            gate.arrive()
        connections.close_all()


def _run_wave(items: Sequence[pytest.Function], template: str) -> list[pytest.CallInfo[None]]:
    """Run ``items`` at the same time, each on a copy of ``template`` when it names one."""
    databases = [f"live_{index}" if template else "" for index in range(len(items))]
    with _maintenance() as run:
        for name in filter(None, databases):
            _ = run(f'CREATE DATABASE "{name}" TEMPLATE "{template}"')
        gate = Gate(len(items))
        try:
            with ThreadPoolExecutor(len(items)) as pool:
                return list(pool.map(partial(_run_test, gate=gate), items, databases))
        finally:
            for name in filter(None, databases):
                _ = run(f'DROP DATABASE "{name}" WITH (FORCE)')


def _summary(
    mode: str,
    tests: int,
    seconds: float,
    tally: Tally,
    connections: int,
) -> list[str]:
    """Return the run's figures, one per line."""
    return [
        f"{tests} tests in {seconds:.1f} s, {mode} data",
        f"{len(tally.seconds)} requests, at most {tally.peak} at once",
        (
            f"request seconds: half within {tally.within(0.5):.2f}, "
            f"95% within {tally.within(0.95):.2f}, slowest {tally.within(1):.2f}"
        ),
        f"{tally.server_errors} answers of status 500 or above",
        f"at most {connections} database connections open at once",
    ]


_SUMMARY = pytest.StashKey[list[str]]()


def _run_batch(session: pytest.Session, items: Sequence[pytest.Function]) -> None:
    """Start the server, run every wave and report each test."""
    config = session.config
    mode: str = config.getoption("--live-data")
    wave: int = config.getoption("--live-clients")
    setup_test_environment(debug=False)
    _ = setup_databases(verbosity=0, interactive=False)
    database = str(connection.settings_dict["NAME"])
    connection.close()
    dsn = urlunsplit(urlsplit(os.environ["FAKESHOP_PG_DSN"])._replace(path=f"/{database}"))
    tally = Tally()
    peaks: list[int] = []
    started = time.perf_counter()
    with _server(dsn) as port, _peak_connections(peaks):

        def handler(*enforce_csrf_checks: bool) -> LiveHandler:
            return LiveHandler(port, tally, enforce_csrf_checks=all(enforce_csrf_checks))

        django.test.client.ClientHandler = handler
        for first in range(0, len(items), wave):
            group = items[first : first + wave]
            for item, call in zip(
                group,
                _run_wave(group, database if mode == "own" else ""),
                strict=True,
            ):
                report = pytest.TestReport.from_item_and_call(item, call)
                item.ihook.pytest_runtest_logreport(report=report)
    seconds = time.perf_counter() - started
    config.stash[_SUMMARY] = _summary(mode, len(items), seconds, tally, peaks[0])


@pytest.hookimpl(tryfirst=True)
def pytest_runtestloop(session: pytest.Session) -> bool | None:
    """Run the batch in place of pytest's own loop, which runs one test at a time."""
    if not _wanted(session.config) or session.config.option.collectonly:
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
    lines = config.stash.get(_SUMMARY, [])
    if not lines:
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
        environ: dict[str, object],
        start_response: Callable[..., object],
    ) -> Iterable[bytes]:
        name = environ.pop(f"HTTP_{DATABASE_HEADER.upper().replace('-', '_')}", "")
        if name:
            _use_database(str(name))
        return application(environ, start_response)

    _ = resolve("/graphql/")  # builds the schema before the first client arrives

    class Server(ThreadedWSGIServer):
        request_queue_size = 4096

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

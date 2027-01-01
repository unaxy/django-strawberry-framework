"""Script tests for ``scripts/live_batch.py``, which sends live tests to one real server.

The batch itself runs on GitHub Actions only (``live-batch.yml``), so these cover what decides
whether its green means anything: the list names real tests, a wave leaves together, a request
and its answer cross the wire whole, and a test the server cannot serve is refused. The subject
is the runner, which no GraphQL request reaches, so no row can move to
``examples/fakeshop/test_query/``.
"""

from __future__ import annotations

import ast
import json
import os
import re
import subprocess
import sys
import threading
from concurrent.futures import ThreadPoolExecutor, wait
from contextlib import nullcontext
from pathlib import Path
from typing import TYPE_CHECKING
from wsgiref.simple_server import WSGIRequestHandler, make_server

import pytest
from django.test import Client
from typing_extensions import override

from scripts import live_batch
from scripts._fakeshop_server import REPO_ROOT

if TYPE_CHECKING:
    from collections.abc import Callable, Generator, Iterable, Sequence
    from contextlib import AbstractContextManager

    from _typeshed.wsgi import StartResponse, WSGIEnvironment


@pytest.fixture(scope="module")
def tests_by_module() -> dict[str, set[str]]:
    """The test functions of every module the list names."""
    modules = {nodeid.partition("::")[0] for nodeid in live_batch.load_tests(REPO_ROOT)}
    return {
        module: {
            node.name
            for node in ast.parse((REPO_ROOT / module).read_text(encoding="utf-8")).body
            if isinstance(node, ast.FunctionDef)
        }
        for module in modules
    }


def test_the_list_names_tests_that_exist(tests_by_module: dict[str, set[str]]) -> None:
    """A renamed or deleted test leaves the list in the same change, not in a failed batch."""
    listed = live_batch.load_tests(REPO_ROOT)
    defined = {f"{module}::{name}" for module, names in tests_by_module.items() for name in names}

    assert listed
    assert listed - defined == set()


def _always(_config: pytest.Config) -> bool:
    return True


def test_a_batch_is_refused_off_github_actions(
    monkeypatch: pytest.MonkeyPatch,
    pytestconfig: pytest.Config,
) -> None:
    """Off a runner the option stops the run and says what to do."""
    monkeypatch.setattr(live_batch, "_wanted", _always)
    monkeypatch.setenv("FAKESHOP_PG_DSN", "postgres://u:p@127.0.0.1/x")
    monkeypatch.setenv("GITHUB_ACTIONS", "true")
    live_batch.pytest_configure(pytestconfig)

    monkeypatch.delenv("FAKESHOP_PG_DSN")
    with pytest.raises(pytest.UsageError, match="needs PostgreSQL"):
        live_batch.pytest_configure(pytestconfig)
    monkeypatch.delenv("GITHUB_ACTIONS")
    with pytest.raises(pytest.UsageError, match="runs on GitHub Actions only"):
        live_batch.pytest_configure(pytestconfig)


def test_a_gate_opens_for_all_when_the_last_test_arrives() -> None:
    """Two tests wait at a gate for three until the third is counted."""
    gate = live_batch.Gate(3)
    through = threading.Semaphore(0)

    def test() -> None:
        gate.arrive()
        gate.wait()
        through.release()

    with ThreadPoolExecutor(2) as pool:
        waiting = [pool.submit(test) for _ in range(2)]
        assert not through.acquire(timeout=0.2)
        gate.arrive()
        for test_run in waiting:
            test_run.result(timeout=10)


def test_a_gate_whose_last_test_never_arrives_gives_up(monkeypatch: pytest.MonkeyPatch) -> None:
    """A test waiting for the rest of its wave fails instead of sending alone."""
    monkeypatch.setattr(live_batch, "PATIENCE_SECONDS", 0.01)

    with pytest.raises(TimeoutError, match="never reached the gate"):
        live_batch.Gate(1).wait()


def test_a_client_that_skips_the_csrf_check_sends_the_pair_the_check_wants() -> None:
    """The cookie and the header match; a token the client already holds is the one repeated."""
    environ: dict[str, object] = {"SERVER_NAME": "testserver"}
    held: dict[str, object] = {**environ, "HTTP_COOKIE": "sessionid=s; csrftoken=mine"}

    fresh = live_batch.request_headers(environ, enforce_csrf_checks=False)
    kept = live_batch.request_headers(held, enforce_csrf_checks=False)
    checked = live_batch.request_headers(held, enforce_csrf_checks=True)

    assert fresh["Cookie"] == f"csrftoken={fresh['X-Csrftoken']}"
    assert len(fresh["X-Csrftoken"]) == 32
    assert (kept["Cookie"], kept["X-Csrftoken"]) == ("sessionid=s; csrftoken=mine", "mine")
    assert "X-Csrftoken" not in checked


def _call(owner: object, method: str, *args: object, **kwargs: object) -> object:
    """Call a method its stubs leave untyped, its answer typed ``object``."""
    bound: object = getattr(owner, method, None)
    assert callable(bound)
    return bound(*args, **kwargs)


class _QuietHandler(WSGIRequestHandler):
    """A request handler that logs nothing."""

    @override
    def log_message(self, format: str, *args: object) -> None:
        """Drop the line."""


def _echo(environ: WSGIEnvironment, start_response: StartResponse) -> Iterable[bytes]:
    """Answer with the request as it arrived, two cookies and a header sent twice."""
    length = int(f"{environ['CONTENT_LENGTH'] or 0}")
    body = _call(_call(environ, "get", "wsgi.input"), "read", length)
    assert isinstance(body, bytes)
    answer = [f"{environ[key]}" for key in ("REQUEST_METHOD", "PATH_INFO", "QUERY_STRING")]
    sent = (
        "HTTP_X_LIVE_DATABASE",
        "CONTENT_TYPE",
        "HTTP_HOST",
        "HTTP_X_EXTRA",
    )
    answer += [body.decode(), *(f"{environ[key]}" for key in sent)]
    twice = [("Set-Cookie", "a=1; Path=/"), ("Set-Cookie", "b=2; Path=/")]
    twice += [("Vary", "Cookie"), ("Vary", "Origin")]
    _ = start_response("201 Created", twice)
    return ["\n".join(answer).encode()]


@pytest.fixture
def echo_port() -> Generator[int]:
    """The port of a real server running ``_echo``."""
    with make_server("127.0.0.1", 0, _echo, handler_class=_QuietHandler) as server:
        thread = threading.Thread(target=server.serve_forever)
        thread.start()
        yield server.server_port
        server.shutdown()
        thread.join()


def test_a_request_and_its_answer_cross_the_wire_whole(
    echo_port: int,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Method, quoted path, query, body and headers go out; status, body and headers come back."""
    tally = live_batch.Tally()
    handler = live_batch.LiveHandler(echo_port, tally, enforce_csrf_checks=False)
    client = Client()
    monkeypatch.setattr(client, "handler", handler)
    monkeypatch.setattr(live_batch._SEAT, "database", "live_7")

    response = client.post(
        "/a b/\u00e9/?x=1&y=%20",
        data="{}",
        content_type="application/json",
        headers={"X-Extra": "more"},
    )

    assert response.status_code == 201
    assert response.content.decode().split("\n")[2:] == [
        "x=1&y=%20",
        "{}",
        "live_7",
        "application/json",
        "testserver",
        "more",
    ]
    assert response.content.decode().split("\n")[:2] == [
        "POST",
        "/a b/\u00e9/".encode().decode("latin-1"),
    ]
    assert {name: morsel.value for name, morsel in client.cookies.items()} == {"a": "1", "b": "2"}
    length = f"{len(response.content)}"
    assert dict(response.headers) == {"Vary": "Cookie, Origin", "Content-Length": length}
    assert (len(tally.seconds), tally.peak) == (1, 1)
    with pytest.raises(ValueError, match="plain HTTP"):
        _ = client.get("/", secure=True)


def test_a_first_request_waits_for_the_wave_and_the_next_one_does_not(echo_port: int) -> None:
    """Nothing reaches the server until the last test of the wave is ready."""
    tally = live_batch.Tally()
    gate = live_batch.Gate(2)

    def test() -> None:
        live_batch._SEAT.gate = gate
        client = Client(headers={"X-Extra": ""})
        vars(client)["handler"] = live_batch.LiveHandler(
            echo_port,
            tally,
            enforce_csrf_checks=False,
        )
        for _ in range(2):
            assert client.get("/", content_type="text/plain").status_code == 201

    with ThreadPoolExecutor(1) as pool:
        running = pool.submit(test)
        assert not wait([running], timeout=0.5).done
        assert (tally.peak, tally.seconds) == (0, [])
        gate.arrive()
        running.result(timeout=10)
    assert len(tally.seconds) == 2


def test_a_plain_test_is_accepted_and_a_fixture_or_a_mark_refuses_it(
    request: pytest.FixtureRequest,
) -> None:
    """What every live test takes is accepted; anything a test adds names itself."""

    def plain() -> None:
        """Take nothing."""

    def asking(request: pytest.FixtureRequest) -> None:
        """Ask for a fixture that every test takes anyway."""
        del request

    item = _case(request, plain)
    item.fixturenames.append("request")
    shared = frozenset(item.fixturenames)

    assert live_batch.refusal(item, shared) == ""
    assert live_batch.refusal(item, shared - {"request"}) == "takes the fixtures request"
    assert live_batch.refusal(_case(request, asking), shared) == "takes the fixtures request"
    item.add_marker(pytest.mark.urls("elsewhere"))
    assert live_batch.refusal(item, shared) == "is marked urls"


def _case(request: pytest.FixtureRequest, function: Callable[..., object]) -> pytest.Function:
    """A test of this module that calls ``function``."""
    module = _call(pytest.Module, "from_parent", request.session, path=Path(__file__))
    item = _call(pytest.Function, "from_parent", module, name="test_case", callobj=function)
    assert isinstance(item, pytest.Function)
    return item


def test_an_async_test_is_refused(request: pytest.FixtureRequest) -> None:
    """Its client is ``AsyncClient``, which the batch does not send to the server."""

    async def test_case() -> None:
        """Do nothing."""

    assert live_batch.refusal(_case(request, test_case), frozenset()).startswith("is async")


#: The batch's own plumbing around a small tree, with no PostgreSQL: a server that answers 500 on
#: ``/500`` and 200 elsewhere, and no databases.
_TREE_CONFTEST = """
import os
import threading
from contextlib import contextmanager, nullcontext
from wsgiref.simple_server import make_server

from scripts import live_batch

os.environ["FAKESHOP_PG_DSN"] = "postgres://u:p@127.0.0.1/x"


def answer(environ, start_response):
    status = "500 No" if environ["PATH_INFO"] == "/500" else "200 OK"
    start_response(status, [("Content-Type", "text/plain")])
    return [b"ok"]


@contextmanager
def server(dsn):
    with make_server("127.0.0.1", 0, answer) as httpd:
        threading.Thread(target=httpd.serve_forever).start()
        yield httpd.server_port
        httpd.shutdown()


@contextmanager
def peaks(found):
    found.append(0)
    yield


live_batch._server = server
live_batch._peak_connections = peaks
live_batch._own_database = lambda index, template: nullcontext(f"live_{index}")
live_batch.setup_databases = lambda **options: None
live_batch.WAVE = 2
"""
_TREE_TESTS = """
import pytest
from django.test import Client


def test_right():
    assert Client().get("/").content == b"ok"


def test_wrong():
    assert Client().get("/").content == b"no"


def test_server_error():
    Client().get("/500")


def test_skipped():
    Client().get("/")
    pytest.skip("not today")


def test_silent():
    pass


def test_unlisted():
    raise AssertionError


@pytest.mark.urls("elsewhere")
def test_marked():
    Client().get("/")


class TestGroup:
    def test_method(self):
        Client().get("/")
"""


def _run_tree(root: Path, *names: str) -> subprocess.CompletedProcess[str]:
    """Run the batch over the small tree with a list of ``names``."""
    files = {
        "pytest.ini": "[pytest]\n",
        "conftest.py": _TREE_CONFTEST,
        "test_tree.py": _TREE_TESTS,
        live_batch.TESTS_FILE: json.dumps({"test_tree.py": names}),
    }
    for name, text in files.items():
        (root / name).parent.mkdir(exist_ok=True)
        _ = (root / name).write_text(text, encoding="utf-8")
    dropped = (
        "PYTEST",
        "COV",
        "FAKESHOP",
        "FORCE_COLOR",
    )
    env = {key: value for key, value in os.environ.items() if not key.startswith(dropped)}
    repo = REPO_ROOT
    env |= {
        "PYTHONPATH": os.pathsep.join([str(repo), str(repo / "examples/fakeshop")]),
        "DJANGO_SETTINGS_MODULE": "config.test_settings",
        "GITHUB_ACTIONS": "true",
        "COLUMNS": "200",
    }
    plugins = (
        "-p",
        "scripts.live_batch",
        "-p",
        "no:cacheprovider",
        "--live-batch",
    )
    return subprocess.run(
        [
            sys.executable,
            "-m",
            "pytest",
            "-rA",
            *plugins,
        ],
        cwd=root,
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )


class _Recorder:
    """A database connection and its cursor in one, which keeps what it is told to execute."""

    def __init__(self) -> None:
        """Start with nothing executed."""
        self.executed: list[tuple[object, ...]] = []

    def cursor(self) -> AbstractContextManager[_Recorder]:
        """Return itself as the cursor."""
        return nullcontext(self)

    def execute(self, *statement: object) -> None:
        """Keep the statement and its parameters."""
        self.executed.append(statement)

    def close_all(self) -> None:
        """Close nothing."""


@pytest.mark.parametrize(("index", "start"), [(0, 100_000), (1, 200_000)])
def test_two_tests_count_their_keys_from_different_starts(
    monkeypatch: pytest.MonkeyPatch,
    index: int,
    start: int,
) -> None:
    """Equal keys would let an answer from another client's database read as the right one."""
    database = _Recorder()
    monkeypatch.setattr(live_batch, "connection", database)
    monkeypatch.setattr(live_batch, "connections", database)
    monkeypatch.setattr(live_batch, "_maintenance", _Recorder().cursor)
    monkeypatch.setattr(live_batch, "_use_database", str)

    with live_batch._own_database(index, "empty") as name:
        assert name == f"live_{index}"

    assert database.executed == [(live_batch._START_KEYS, [start])]


def test_a_warning_is_an_error_in_the_server(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    """The suites' own run fails on a warning, and nobody reads a passing server's log."""
    commands: list[Sequence[str]] = []

    def start(command: Sequence[str], **_options: object) -> None:
        commands.append(command)
        raise InterruptedError

    monkeypatch.setattr(subprocess, "Popen", start)
    monkeypatch.setattr(live_batch, "REPO_ROOT", tmp_path)

    with pytest.raises(InterruptedError), live_batch._server("postgres://u:p@127.0.0.1/x"):
        pass

    assert [command[1:3] for command in commands] == [["-W", "error"]]


def test_a_batch_reports_each_listed_test_by_what_the_server_answered(tmp_path: Path) -> None:
    """Three waves: one test passes, four fail each for a reason of its own, and the run fails."""
    names = (
        "right",
        "wrong",
        "server_error",
        "skipped",
        "silent",
    )

    result = _run_tree(tmp_path, *(f"test_{name}" for name in names))

    assert result.returncode == pytest.ExitCode.TESTS_FAILED, result.stdout + result.stderr
    found: list[tuple[str, str, str]] = re.findall(
        r"^(PASSED|FAILED) \S+::test_(\w+)(?: - (?:Failed: )?([\w ]+))?",
        result.stdout,
        re.MULTILINE,
    )
    assert sorted(found) == [
        ("FAILED", "server_error", "the server answered 500"),
        ("FAILED", "silent", "it sent no request"),
        ("FAILED", "skipped", "it skipped "),
        ("FAILED", "wrong", "assert b"),
        ("PASSED", "right", ""),
    ]


def test_a_list_naming_a_test_the_batch_cannot_run_stops_it(tmp_path: Path) -> None:
    """A test that is gone or refused is an error, never one test fewer."""
    result = _run_tree(
        tmp_path,
        "test_right",
        "test_gone",
        "test_marked",
        "TestGroup::test_method",
    )

    assert result.returncode == pytest.ExitCode.USAGE_ERROR, result.stdout + result.stderr
    assert re.findall(r"::(\w+) (was not collected|is .+)", result.stderr) == [
        ("test_gone", "was not collected"),
        ("test_marked", "is marked urls"),
        ("test_method", "is not a plain function"),
    ]

"""Script tests for ``scripts/live_batch.py``, which sends live tests to one real server.

The batch itself runs on GitHub Actions only (``live-batch.yml``), so these cover what decides
whether its green means anything: the list names real tests, a wave leaves together, a request
and its answer cross the wire whole, and a test the server cannot serve is refused. The subject
is the runner, which no GraphQL request reaches, so no row can move to
``examples/fakeshop/test_query/``.
"""

from __future__ import annotations

import ast
import threading
from concurrent.futures import ThreadPoolExecutor
from contextlib import nullcontext
from pathlib import Path
from typing import TYPE_CHECKING
from wsgiref.simple_server import WSGIRequestHandler, make_server

import pytest
from django.test import Client
from typing_extensions import override

from scripts import live_batch

if TYPE_CHECKING:
    from collections.abc import Callable, Generator, Iterable

    from _typeshed.wsgi import StartResponse, WSGIEnvironment


@pytest.fixture(scope="module")
def tests_by_module() -> dict[str, set[str]]:
    """The test functions of every module the list names."""
    modules = {nodeid.partition("::")[0] for nodeid in live_batch.load_tests(live_batch.REPO_ROOT)}
    return {
        module: {
            node.name
            for node in ast.parse((live_batch.REPO_ROOT / module).read_text(encoding="utf-8")).body
            if isinstance(node, ast.FunctionDef)
        }
        for module in modules
    }


def test_the_list_names_tests_that_exist(tests_by_module: dict[str, set[str]]) -> None:
    """A renamed or deleted test leaves the list in the same change, not in a failed batch."""
    listed = live_batch.load_tests(live_batch.REPO_ROOT)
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
    """Answer with the request as it arrived, and set two cookies."""
    length = int(f"{environ['CONTENT_LENGTH'] or 0}")
    body = _call(_call(environ, "get", "wsgi.input"), "read", length)
    assert isinstance(body, bytes)
    answer = [f"{environ[key]}" for key in ("REQUEST_METHOD", "PATH_INFO", "QUERY_STRING")]
    answer += [body.decode(), f"{environ['HTTP_X_LIVE_DATABASE']}"]
    cookies = [("Set-Cookie", "a=1; Path=/"), ("Set-Cookie", "b=2; Path=/")]
    _ = start_response("201 Created", [("Content-Type", "text/plain"), *cookies])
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
    """Method, quoted path, query, body and database go out; status, body and cookies come back."""
    tally = live_batch.Tally()
    handler = live_batch.LiveHandler(echo_port, tally, enforce_csrf_checks=False)
    client = Client()
    monkeypatch.setattr(client, "handler", handler)
    monkeypatch.setattr(live_batch._SEAT, "database", "live_7")

    response = client.post("/a b/\u00e9/?x=1&y=%20", data="{}", content_type="application/json")

    assert response.status_code == 201
    assert response.content.decode().split("\n")[2:] == ["x=1&y=%20", "{}", "live_7"]
    assert response.content.decode().split("\n")[:2] == [
        "POST",
        "/a b/\u00e9/".encode().decode("latin-1"),
    ]
    assert {name: morsel.value for name, morsel in client.cookies.items()} == {"a": "1", "b": "2"}
    assert (len(tally.seconds), tally.peak, tally.server_errors) == (1, 1, 0)


def test_a_plain_test_is_accepted_and_a_fixture_or_a_mark_refuses_it(
    request: pytest.FixtureRequest,
) -> None:
    """What every live test takes is accepted; anything a test adds names itself."""
    item = _case(request, _send)
    item.fixturenames.append("request")
    shared = frozenset(item.fixturenames)

    assert live_batch.refusal(item, shared) == ""
    assert live_batch.refusal(item, shared - {"request"}) == "takes the fixtures request"
    item.add_marker(pytest.mark.urls("elsewhere"))
    assert live_batch.refusal(item, shared) == "is marked urls"


def _case(request: pytest.FixtureRequest, function: Callable[[], object]) -> pytest.Function:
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


def _no_database(_name: str, _template: str) -> nullcontext[None]:
    return nullcontext()


def _send() -> None:
    live_batch._SEAT.sent = True


def _send_nothing() -> None:
    """Pass without a request."""


@pytest.mark.parametrize(("function", "outcome"), [(_send, "passed"), (_send_nothing, "failed")])
def test_a_test_that_sends_no_request_fails(
    request: pytest.FixtureRequest,
    monkeypatch: pytest.MonkeyPatch,
    function: Callable[[], None],
    outcome: str,
) -> None:
    """A test that never reached the server proved nothing about it, whatever it asserted."""
    monkeypatch.setattr(live_batch, "_own_database", _no_database)
    gate = live_batch.Gate(1)
    item = _case(request, function)

    call = live_batch._run_test(item, "live_0", "empty", gate)

    assert pytest.TestReport.from_item_and_call(item, call).outcome == outcome
    gate.wait()

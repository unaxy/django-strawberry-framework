"""Script tests for ``scripts/load_test.py``, which loads fakeshop on a production server.

The test itself runs on GitHub Actions only (``load-test.yml``), so these cover what decides
whether its green means anything: each wrong answer and each row the answers do not account for is
caught, a lost request is told from a wrong one, and a struggling step is recognised. The subject
is the runner, which no GraphQL request reaches, so no row can move to
``examples/fakeshop/test_query/``.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import threading
import time
from collections import Counter
from contextlib import nullcontext
from io import BufferedIOBase
from typing import TYPE_CHECKING
from wsgiref.simple_server import WSGIRequestHandler, make_server

import pytest
from apps.products.models import Entry, Item
from apps.products.services import create_users, seed_data
from django.contrib.auth.models import User
from typing_extensions import final, override

from scripts import load_test
from scripts._fakeshop_server import YARDSTICK_PATH, beside_yardstick
from scripts._yardstick import SHELVES
from scripts.load_chart import Split

if TYPE_CHECKING:
    from collections.abc import Callable, Generator, Iterable, Mapping
    from contextlib import AbstractContextManager
    from pathlib import Path

    from _typeshed.wsgi import StartResponse, WSGIEnvironment
    from pytest_django import DjangoAssertNumQueries


def _shelf() -> dict[str, list[dict[str, dict[str, object]]]]:
    """A first read: two more items than the hot ones."""
    return {
        "edges": [
            {
                "node": {
                    "id": f"i{number}",
                    "name": f"n{number}",
                    "description": "old",
                    "category": {"id": "c", "name": "C"},
                },
            }
            for number in range(load_test.HOT_ITEMS + 2)
        ],
    }


def _rows() -> dict[int, load_test.Row]:
    """The rows behind ``_shelf``, and one no read shows."""
    return {number + 1: (f"n{number}", 9, "old") for number in range(load_test.HOT_ITEMS + 3)}


@pytest.fixture
def ledger() -> load_test.Ledger:
    """A ledger no client has written to yet."""
    return load_test.Ledger(_shelf(), _rows())


def _read(shelf: object = None, user: str = "staff_1") -> dict[str, object]:
    return {"me": {"username": user}, "allItems": shelf or _shelf()}


def _with(row: int, key: str, value: str) -> object:
    shelf = _shelf()
    shelf["edges"][row]["node"][key] = value
    return shelf


def test_a_read_passes_when_only_sent_texts_changed(ledger: load_test.Ledger) -> None:
    """A hot item may hold any text a client sent, from the moment it was sent."""
    data = _read(_with(0, "description", "new"))

    ledger.check_read("staff_1", _read(), ledger.settled())
    with pytest.raises(load_test.WrongAnswerError, match="'new', which nobody sent"):
        ledger.check_read("staff_1", data, ledger.settled())
    _ = ledger.start_write("i0", "new")
    ledger.check_read("staff_1", data, ledger.settled())


def test_a_read_fails_on_a_text_replaced_before_it_was_sent(ledger: load_test.Ledger) -> None:
    """A read that was under way when the update was answered may still show the old text."""
    before = ledger.settled()
    ledger.finish_write("i0", ledger.start_write("i0", "new"))

    ledger.check_read("staff_1", _read(), before)
    with pytest.raises(load_test.WrongAnswerError, match="'old', answered before a later update"):
        ledger.check_read("staff_1", _read(), ledger.settled())


def test_a_read_fails_on_another_user(ledger: load_test.Ledger) -> None:
    """An answer made for someone else's session is wrong."""
    with pytest.raises(load_test.WrongAnswerError, match="staff_1 was answered as staff_2"):
        ledger.check_read("staff_1", _read(user="staff_2"), ledger.settled())


@pytest.mark.parametrize(
    "shelf",
    [
        pytest.param(_with(0, "name", "other"), id="hot-name"),
        pytest.param(_with(-1, "description", "other"), id="cold-text"),
        pytest.param({"edges": _shelf()["edges"][:-1]}, id="missing-row"),
    ],
)
def test_a_read_fails_on_a_changed_row(ledger: load_test.Ledger, shelf: object) -> None:
    """Nobody renames an item, and nobody writes to one that is not hot."""
    with pytest.raises(load_test.WrongAnswerError, match="a read changed"):
        ledger.check_read("staff_1", _read(shelf), ledger.settled())


@pytest.mark.parametrize(
    ("left", "problem"),
    [
        pytest.param("first", "answered before a later update", id="lost-update"),
        pytest.param("second", "", id="last"),
        pytest.param("unsure", "", id="unanswered"),
        pytest.param("other", "nobody sent", id="nobodys"),
    ],
)
def test_the_last_text_must_fit_the_order_of_the_updates(
    ledger: load_test.Ledger,
    left: str,
    problem: str,
) -> None:
    """An update that was over before another was sent may not be the one that stays."""
    ledger.finish_write("i0", ledger.start_write("i0", "first"))
    _ = ledger.start_write("i0", "unsure")
    ledger.finish_write("i0", ledger.start_write("i0", "second"))

    found = ledger.faults(_rows() | {1: ("n0", 9, left)})

    assert len(found) == bool(problem)
    assert problem in "".join(found)


def test_updates_that_overlap_may_end_either_way(ledger: load_test.Ledger) -> None:
    """Neither was over when the other was sent."""
    first, second = (ledger.start_write("i0", text) for text in ("first", "second"))
    ledger.finish_write("i0", second)
    ledger.finish_write("i0", first)

    assert ledger.hot["i0"].settled == second.sent
    assert ledger.faults(_rows() | {1: ("n0", 9, "first")}) == []
    assert ledger.faults(_rows() | {1: ("n0", 9, "second")}) == []


@pytest.mark.parametrize(
    "change",
    [
        pytest.param({8: ("n7", 9, "new")}, id="cold-text"),
        pytest.param({8: ("other", 9, "old")}, id="cold-name"),
        pytest.param({1: ("n0", 8, "old")}, id="hot-category"),
        pytest.param({99: ("ghost", 9, "")}, id="nobodys-row"),
    ],
)
def test_rows_nobody_changed_must_stay(
    ledger: load_test.Ledger,
    change: dict[int, load_test.Row],
) -> None:
    """A row outside every answer may not change, and none may appear."""
    assert ledger.faults(_rows()) == []
    assert len(ledger.faults(_rows() | change)) == 1


def test_a_row_nobody_deleted_must_stay(ledger: load_test.Ledger) -> None:
    """A seeded row that went is reported."""
    rows = _rows()
    del rows[8]

    assert ledger.faults(rows) == ["item 8 was ('n7', 9, 'old'), and is None"]


@pytest.mark.parametrize(
    (
        "created",
        "deleted",
        "rows",
        "problems",
    ),
    [
        pytest.param((1, 3, 0), None, 1, 0, id="one-winner"),
        pytest.param((1, 3, 0), None, 0, 1, id="row-missing"),
        pytest.param((2, 2, 0), None, 1, 1, id="two-winners"),
        pytest.param((1, 3, 0), None, 2, 1, id="row-twice"),
        pytest.param((0, 4, 0), None, 0, 1, id="no-winner"),
        pytest.param((0, 3, 1), None, 1, 0, id="winner-lost-its-answer"),
        pytest.param((0, 3, 1), None, 0, 0, id="lost-request-never-arrived"),
        pytest.param((1, 3, 0), (1, 3, 0), 0, 0, id="deleted-once"),
        pytest.param((1, 3, 0), (0, 0, 0), 1, 0, id="nobody-tried-to-delete"),
        pytest.param((1, 3, 0), (1, 3, 0), 1, 1, id="deleted-row-stays"),
        pytest.param((1, 3, 0), (2, 2, 0), 0, 1, id="deleted-twice"),
        pytest.param((1, 3, 0), (0, 4, 0), 1, 1, id="nobody-deleted"),
        pytest.param((1, 3, 0), (0, 3, 1), 0, 0, id="deleter-lost-its-answer"),
    ],
)
def test_the_rows_must_fit_what_the_rivals_were_told(
    ledger: load_test.Ledger,
    created: tuple[int, int, int],
    deleted: tuple[int, int, int] | None,
    rows: int,
    problems: int,
) -> None:
    """One rival wins each creation and each deletion; a lost request may have gone either way."""
    for races, key, told in ((ledger.created, "race-0", created), (ledger.deleted, "x", deleted)):
        if told is not None:
            race = ledger.join(races, key)
            race.won, race.refused, race.lost = told
    ledger.created["race-0"].item = "x"
    left: dict[int, load_test.Row] = {100 + row: ("race-0", 9, "") for row in range(rows)}

    assert len(ledger.faults(_rows() | left)) == problems


def test_a_rival_is_refused_for_the_right_reason_only(ledger: load_test.Ledger) -> None:
    """Losing a race is fine; losing it to another error is not."""
    race = ledger.join(ledger.created, "race-0")

    assert ledger.settle(race, [], ["taken"])
    assert not ledger.settle(race, ["taken"], ["taken"])
    with pytest.raises(load_test.WrongAnswerError, match="not \\['taken'\\]"):
        _ = ledger.settle(race, ["denied"], ["taken"])
    assert (race.won, race.refused, race.lost) == (1, 2, 0)


@pytest.mark.parametrize(
    ("told", "offers"),
    [
        pytest.param((1, load_test.RIVALS - 1, 0), load_test.RIVALS, id="all-done"),
        pytest.param((1, load_test.RIVALS - 2, 0), 0, id="one-on-its-way"),
        pytest.param((1, load_test.RIVALS - 2, 1), 0, id="one-lost"),
    ],
)
def test_an_item_is_offered_once_all_its_rivals_are_done(
    ledger: load_test.Ledger,
    told: tuple[int, int, int],
    offers: int,
) -> None:
    """A creation that may still run would win again after the deletion."""
    race = ledger.join(ledger.created, "race-0")
    race.won, race.refused, race.lost = told
    race.item = "x"

    ledger.offer("race-0")
    ledger.offer("race-0")

    assert [ledger.take() for _ in range(offers + 1)] == ["x"] * offers + [None]


@final
class _Scripted(load_test.Browser):
    """A browser whose server gives one prepared answer, or none."""

    answer: object = None
    asked: Mapping[str, object] | None = None

    @override
    def ask(self, query: str, variables: Mapping[str, object] | None = None) -> object:
        """Return the prepared answer."""
        self.asked = variables
        if self.answer is None:
            raise load_test.LostRequestError("TimeoutError")
        return self.answer


@pytest.fixture
def browser() -> _Scripted:
    """A browser that loses every request until it is given an answer."""
    return _Scripted(1, "staff_1")


def test_an_update_is_answered_with_its_own_text(
    browser: _Scripted,
    ledger: load_test.Ledger,
) -> None:
    """The right answer settles the text; another client's text is wrong."""
    node = {"id": "i0", "description": "text-0"}
    browser.answer = {"updateItem": {"node": node, "errors": []}}

    load_test.update(browser, ledger)

    assert browser.asked == {"id": "i0", "text": "text-0"}
    assert ledger.hot["i0"].settled == ledger.hot["i0"].writes["text-0"].sent
    with pytest.raises(load_test.WrongAnswerError, match="text-1 to i1 was answered"):
        load_test.update(browser, ledger)


def _created(name: str = "race-0") -> object:
    return {"createItem": {"node": {"id": "x", "name": name}, "errors": []}}


_REFUSED = {"createItem": {"node": None, "errors": load_test._TAKEN}}


def _race(browser: _Scripted, ledger: load_test.Ledger) -> list[Mapping[str, object] | None]:
    """Run one whole creation race, won by its first client; return what each asked for."""
    asked: list[Mapping[str, object] | None] = []
    for answer in [_created(), *[_REFUSED] * (load_test.RIVALS - 1)]:
        browser.answer = answer
        load_test.create(browser, ledger)
        asked.append(browser.asked)
    return asked


def test_rivals_all_ask_for_one_name(browser: _Scripted, ledger: load_test.Ledger) -> None:
    """One wins and the rest are refused; updates in between use up no name."""
    with pytest.raises(load_test.LostRequestError):
        load_test.update(browser, ledger)
    asked = _race(browser, ledger)
    browser.answer = None
    with pytest.raises(load_test.LostRequestError):
        load_test.create(browser, ledger)

    assert asked == [{"name": "race-0", "category": "c"}] * load_test.RIVALS
    created, lost = ledger.created["race-0"], ledger.created["race-1"]
    assert (created.won, created.refused, created.lost) == (1, load_test.RIVALS - 1, 0)
    assert (lost.won, lost.refused, lost.lost) == (0, 0, 1)


def test_a_deletion_counts_who_won_and_whose_answer_was_lost(
    browser: _Scripted,
    ledger: load_test.Ledger,
) -> None:
    """Both go for the item the creation race left."""
    _ = _race(browser, ledger)
    browser.answer = {"deleteItem": {"node": {"id": "x"}, "errors": []}}
    load_test.delete(browser, ledger)
    browser.answer = None
    with pytest.raises(load_test.LostRequestError):
        load_test.delete(browser, ledger)

    assert browser.asked == {"id": "x"}
    assert (ledger.deleted["x"].won, ledger.deleted["x"].lost) == (1, 1)


def test_a_creation_answered_with_another_name_is_wrong(
    browser: _Scripted,
    ledger: load_test.Ledger,
) -> None:
    """The name is what tells one client's item from another's."""
    browser.answer = _created("race-9")

    with pytest.raises(load_test.WrongAnswerError, match="race-0 was answered"):
        load_test.create(browser, ledger)


def test_a_client_with_nothing_to_delete_reads(
    browser: _Scripted,
    ledger: load_test.Ledger,
) -> None:
    """Its read is checked like any other."""
    browser.answer = _read(user="staff_2")

    with pytest.raises(load_test.WrongAnswerError, match="answered as staff_2"):
        load_test.delete(browser, ledger)


def test_a_login_is_as_the_user_who_asked(browser: _Scripted) -> None:
    """Another user's name, or no session, is wrong."""
    browser.answer = {"login": {"node": {"username": "staff_1"}}}
    with pytest.raises(load_test.WrongAnswerError, match="logged in as"):
        browser.log_in("p")
    browser.session = "s"
    browser.log_in("p")
    browser.answer = {"login": {"node": {"username": "staff_2"}}}
    with pytest.raises(load_test.WrongAnswerError, match="staff_1 logged in as staff_2"):
        browser.log_in("p")


class _QuietHandler(WSGIRequestHandler):
    """A request handler that logs nothing."""

    @override
    def log_message(self, format: str, *args: object) -> None:
        """Drop the line."""


#: The answer to a request, by the query it carries.
_ANSWERS = {
    "ok": ("200 OK", '{"data": {"a": [1]}}'),
    "failed": ("500 No", "oops"),
    "page": ("200 OK", "<html>"),
    "errors": ("200 OK", '{"data": null, "errors": ["bad"]}'),
}


def _answer(environ: WSGIEnvironment, start_response: StartResponse) -> Iterable[bytes]:
    stream = dict[str, object](environ)["wsgi.input"]
    assert isinstance(stream, BufferedIOBase)
    body = stream.read(int(f"{environ['CONTENT_LENGTH']}")).decode()
    status, text = next(answer for query, answer in _ANSWERS.items() if f'"{query}"' in body)
    session = ("Set-Cookie", f"sessionid={environ['HTTP_COOKIE'][-1]}!; Path=/")
    _ = start_response(status, [session, ("Content-Length", f"{len(text)}")])
    return [text.encode()]


@pytest.fixture
def port() -> Generator[int]:
    """The port of a real server running ``_answer``."""
    with make_server("127.0.0.1", 0, _answer, handler_class=_QuietHandler) as server:
        thread = threading.Thread(target=server.serve_forever)
        thread.start()
        yield server.server_port
        server.shutdown()
        thread.join()


def test_a_browser_tells_a_wrong_answer_from_a_lost_one(port: int) -> None:
    """A status or a GraphQL error is wrong; no answer at all is lost."""
    browser = load_test.Browser(port, "staff_1", "s")

    assert browser.ask("ok") == {"a": [1]}
    assert browser.session == "s!"
    with pytest.raises(load_test.WrongAnswerError, match="status 500"):
        _ = browser.ask("failed")
    with pytest.raises(load_test.WrongAnswerError, match="GraphQL errors"):
        _ = browser.ask("errors")
    with pytest.raises(load_test.WrongAnswerError, match="not JSON"):
        _ = browser.ask("page")
    browser.close()
    with pytest.raises(load_test.LostRequestError, match="ConnectionRefusedError"):
        _ = load_test.Browser(1, "staff_1").ask("ok")


def test_a_step_counts_answers_losses_and_wrong_answers(
    monkeypatch: pytest.MonkeyPatch,
    ledger: load_test.Ledger,
) -> None:
    """Every client keeps going after a loss, and each outcome lands in its own column."""

    def fine(_browser: load_test.Browser, _ledger: load_test.Ledger) -> None:
        """Answer."""

    def lost(_browser: load_test.Browser, _ledger: load_test.Ledger) -> None:
        raise load_test.LostRequestError("TimeoutError")

    def wrong(_browser: load_test.Browser, _ledger: load_test.Ledger) -> None:
        raise load_test.WrongAnswerError("status 500")

    actions: dict[str, Callable[[load_test.Browser, load_test.Ledger], None]] = {
        "read": fine,
        "update": lost,
        "create": wrong,
        "delete": fine,
    }
    monkeypatch.setattr(load_test, "_ACTIONS", actions)

    act = load_test.act_on(ledger)
    step = load_test.run_step([load_test.Browser(1, "u") for _ in range(3)], act, 0.2)

    assert (step.clients, set(step.wrong), set(step.lost)) == (3, {"status 500"}, {"TimeoutError"})
    assert step.seconds
    assert step.struggled


def test_a_client_that_breaks_makes_its_step_wrong(
    monkeypatch: pytest.MonkeyPatch,
    ledger: load_test.Ledger,
) -> None:
    """An error no check raised is not lost with the thread it ended."""

    def broken(_browser: load_test.Browser, _ledger: load_test.Ledger) -> None:
        raise ValueError("oops")

    monkeypatch.setattr(load_test, "_ACTIONS", dict.fromkeys(load_test.ROUND, broken))

    act = load_test.act_on(ledger)
    step = load_test.run_step([load_test.Browser(1, "u")] * 2, act, 0.2)

    assert step.wrong == ["ValueError('oops')"] * 2


def test_a_step_struggles_when_it_is_slow() -> None:
    """One answer in twenty may be slow; one more may not."""
    slow = load_test.SLOW_SECONDS + 1
    step = load_test.Step(1, seconds=[0.1] * 96 + [slow] * 4)

    assert not step.struggled
    step.seconds += [slow] * 2
    assert step.struggled
    assert load_test.Step(1).struggled


def test_the_children_of_a_process_are_measured() -> None:
    """The memory listed is that of the process's own children."""
    with subprocess.Popen([sys.executable, "-c", "input()"], stdin=subprocess.PIPE) as child:
        memory = load_test.worker_memory(os.getpid())

        assert memory[child.pid] > 0
        assert os.getpid() not in memory
        _ = child.communicate(b"\n")


def _step(
    clients: int,
    slow: float = 0.1,
    lost: int = 0,
    wrong: int = 0,
) -> load_test.Step:
    losses = Counter({"TimeoutError": lost} if lost else {})
    return load_test.Step(
        clients,
        [slow] * 30,
        losses,
        ["bad"] * wrong,
        elapsed=10.0,
    )


_SLOW = load_test.SLOW_SECONDS + 1


@pytest.mark.parametrize(
    ("steps", "ended"),
    [
        pytest.param({}, max(load_test.STEPS), id="never-struggles"),
        pytest.param({25: _step(25, _SLOW)}, max(load_test.STEPS), id="slow-too-early-to-stop"),
        pytest.param({200: _step(200, _SLOW)}, 200, id="slow"),
        pytest.param({50: _step(50, lost=1)}, 50, id="lost"),
        pytest.param({50: _step(50, wrong=1)}, 50, id="wrong"),
    ],
)
def test_the_steps_end_where_the_server_struggles(
    steps: dict[int, load_test.Step],
    ended: int,
) -> None:
    """Each step has more clients, up to the one that ends the run."""

    def send(clients: int) -> load_test.Step:
        return steps.get(clients, _step(clients))

    found = load_test.climb(send, lambda: {1: 10, 2: 20})

    assert [step.clients for step in found] == [c for c in load_test.STEPS if c <= ended]
    assert {step.memory for step in found} == {30}


def test_a_worker_that_died_makes_its_step_wrong() -> None:
    """Another process in its place does not hide it."""
    workers = iter([{1: 10, 2: 20}, {1: 10, 3: 20}])

    (step,) = load_test.climb(_step, lambda: next(workers))

    assert step.wrong == ["a worker process died"]


@pytest.mark.parametrize(
    ("step", "problems"),
    [
        pytest.param(_step(load_test.MUST_HOLD), 0, id="fine"),
        pytest.param(_step(load_test.MUST_HOLD, _SLOW), 2, id="slow"),
        pytest.param(_step(load_test.MUST_HOLD // 2, _SLOW), 0, id="slow-below"),
        pytest.param(_step(load_test.MUST_HOLD * 2, _SLOW), 0, id="slow-above"),
        pytest.param(_step(load_test.MUST_HOLD, lost=3), 1, id="lost"),
        pytest.param(_step(load_test.MUST_HOLD + 1, lost=3), 0, id="lost-above"),
        pytest.param(_step(load_test.MUST_HOLD + 1, wrong=2), 2, id="wrong"),
    ],
)
def test_what_fails_a_run(ledger: load_test.Ledger, step: load_test.Step, problems: int) -> None:
    """Any wrong answer does, a loss up to ``MUST_HOLD``, slowness at it, and the rows."""
    race = ledger.join(ledger.deleted, "x")
    race.won = 1

    assert len(load_test.find_problems([step], [_step(200)], ledger, _rows())) == problems
    assert len(load_test.find_problems([step], [_step(200)], ledger, {})) == problems + len(
        _rows(),
    )


def test_a_run_that_deleted_nothing_fails(ledger: load_test.Ledger) -> None:
    """A deletion needs a whole creation race before it, so none means next to no work."""
    step = _step(load_test.MUST_HOLD)
    (problem,) = load_test.find_problems([step], [step], ledger, _rows())

    assert problem.startswith("nothing was deleted")


@pytest.mark.parametrize(
    ("yardstick", "allowed"),
    [
        pytest.param(1.2, [2.7, 4.2], id="as-the-machine"),
        pytest.param(0.1, [load_test.LEAST_LIMIT_SECONDS] * 2, id="fast-machine"),
        pytest.param(9.0, [load_test.SLOW_SECONDS, 10.0], id="slow-machine"),
    ],
)
def test_the_limits_follow_the_machine_between_two_ends(
    yardstick: float,
    allowed: list[float],
) -> None:
    """They are multiples of the yardstick, and no machine moves them past either end."""
    yardsticks = [_step(200, yardstick)] * 2

    assert [limit.allowed(yardsticks) for limit in load_test.LIMITS] == pytest.approx(allowed)


def test_the_limits_use_the_slowest_quarter_of_both_measurements() -> None:
    """Half the yardstick comes after the step, and its fast answers say little about waiting."""
    before = load_test.Step(200, seconds=[0.1] * 90 + [1.0] * 10)
    after = load_test.Step(200, seconds=[0.1] * 60 + [1.5] * 40)
    limit = load_test.LIMITS[1]

    assert limit.allowed([before, after]) == pytest.approx(3.5 * (10 * 1.0 + 40 * 1.5) / 50)
    assert limit.allowed([]) == limit.most


@pytest.mark.parametrize(
    ("slow", "seconds", "problem"),
    [
        pytest.param(1, 3.6, "the slowest answer took up to 3.60 s with 200", id="one-stuck"),
        pytest.param(3, 2.3, "95% of the answers took up to 2.30 s with 200", id="many-slow"),
    ],
)
def test_each_limit_fails_the_run_alone(
    ledger: load_test.Ledger,
    slow: int,
    seconds: float,
    problem: str,
) -> None:
    """One catches an answer that got stuck, the other a server that became slow."""
    ledger.join(ledger.deleted, "x").won = 1
    step = _step(load_test.MUST_HOLD)
    step.seconds[:slow] = [seconds] * slow

    (found,) = load_test.find_problems([step], [_step(200, 1.0)], ledger, _rows())

    assert found.startswith(problem)
    assert load_test.find_problems([step], [_step(200, 1.1)], ledger, _rows()) == []


def test_a_yardstick_that_fails_fails_the_run(ledger: load_test.Ledger) -> None:
    """A limit from a broken measurement would mean nothing."""
    ledger.join(ledger.deleted, "x").won = 1
    step = _step(load_test.MUST_HOLD)

    problems = load_test.find_problems([step], [_step(200, lost=1, wrong=1)], ledger, _rows())

    assert problems == ["the yardstick failed: bad", "the yardstick failed: TimeoutError"]


@pytest.mark.parametrize(
    ("later", "ending"),
    [
        ([_step(50)], "Held up with 50 clients at once; the limit is higher."),
        ([_step(50, _SLOW)], "Held up with 25 clients at once; struggled with 50."),
        ([_step(50, _SLOW), _step(100)], "Held up with 25 clients at once; struggled with 50."),
        ([_step(50, wrong=1)], "Held up with 25 clients at once; wrong answers with 50."),
    ],
)
def test_the_report_says_where_it_struggled(later: list[load_test.Step], ending: str) -> None:
    """The table has a row a step, and the sentence under it names the first bad one."""
    lines = load_test._report([_step(25), *later], [], 4, []).split("\n")

    assert ending in lines
    assert lines[4].startswith("| 25 | 3 | 0.10 | 0.10 | 0.10 | 0 | 0 |")


def test_the_report_gives_the_limits() -> None:
    """How long the answers took and what was allowed stand under the table, pass or fail."""
    report = load_test._report([_step(load_test.MUST_HOLD)], [_step(200, 0.5)], 4, [])

    assert "the slowest answer took up to 0.10 s; this machine allows 1.75 s." in report


def test_a_run_holds_the_answers_against_the_rows_left(monkeypatch: pytest.MonkeyPatch) -> None:
    """The rows are read before the load and again after it, and a difference is reported."""
    after = _rows()
    del after[8]
    tables = iter([_rows(), after])
    sent: list[tuple[int, bool]] = []

    def log_in(browser: load_test.Browser, _password: str) -> None:
        browser.session = f"s-{browser.user}"

    def ask(_browser: load_test.Browser, _query: str) -> object:
        return _read()

    def climb(send: Callable[[int], load_test.Step], _measure: object) -> list[load_test.Step]:
        return [send(load_test.MUST_HOLD // 2), send(load_test.MUST_HOLD)]

    def run_step(browsers: list[load_test.Browser], act: object, _s: float) -> load_test.Step:
        measures = act is load_test.Browser.measure
        sent.append((len(browsers), measures))
        return _step(len(browsers), lost=int(measures), wrong=int(not measures))

    monkeypatch.setattr(load_test.Browser, "log_in", log_in)
    monkeypatch.setattr(load_test.Browser, "ask", ask)
    monkeypatch.setattr(load_test, "climb", climb)
    monkeypatch.setattr(load_test, "run_step", run_step)
    monkeypatch.setattr(load_test, "_items", lambda: next(tables))

    steps, yardsticks, problems = load_test._run(1, 2, "p")

    assert sent == [
        (100, False),
        (200, True),
        (200, False),
        (200, True),
    ]
    assert ([step.clients for step in steps], len(yardsticks)) == ([100, 200], 2)
    assert problems[:2] == ["with 100 clients: bad", "with 200 clients: bad"]
    assert problems[2:4] == ["the yardstick failed: TimeoutError"] * 2
    assert problems[-1] == "item 8 was ('n7', 9, 'old'), and is None"


@pytest.mark.django_db
def test_the_time_of_every_answer_is_split(
    monkeypatch: pytest.MonkeyPatch,
    ledger: load_test.Ledger,
) -> None:
    """Each answer's header is read from the client that got it, next to the time it waited."""
    _ = seed_data(1)
    shelf = Item.objects.count()
    _ = Item.objects.create(name="race-0", category=Item.objects.earliest("pk").category)

    def act(browser: load_test.Browser, _ledger: load_test.Ledger) -> None:
        time.sleep(0.02)
        if browser.user == "lost":
            raise load_test.LostRequestError("TimeoutError")
        browser.split = json.dumps({"seconds": 0.01, "other": 2})

    def watch(work: Callable[[], None]) -> dict[str, float]:
        work()
        return {"database": 1.0}

    def start(_port: int, _password: str) -> tuple[list[tuple[str, str]], load_test.Ledger]:
        return [("lost", "s"), *[("u", "s")] * (load_test.USERS - 1)], ledger

    monkeypatch.setattr(load_test, "_open", start)
    monkeypatch.setattr(load_test, "_ACTIONS", dict.fromkeys(load_test.ROUND, act))
    monkeypatch.setattr(load_test, "watch_database", watch)
    monkeypatch.setattr(load_test, "CHART_SECONDS", 0.1)

    split = load_test.split_time(1, "p", 3)

    assert (split.clients, split.database) == (3, {"database": 1.0})
    assert set(split.served) == {0.01}
    assert min(split.waited) >= 0.02
    assert split.samples["other"] == 2 * len(split.served)
    assert split.elapsed >= 0.1
    assert split.missed > 0
    assert Item.objects.count() == shelf


@pytest.mark.parametrize(("problems", "code"), [([], 0), (["bad"], 1)])
def test_a_problem_fails_the_job(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    problems: list[str],
    code: int,
) -> None:
    """The exit code follows the problems, and the job's page gets the report."""
    page = tmp_path / "page.md"
    asked: list[tuple[int, str]] = []
    charted: list[int] = []

    def server(
        _dsn: str,
        workers: int,
        application: str = "",
    ) -> AbstractContextManager[tuple[int, int]]:
        asked.append((workers, application))
        return nullcontext((1, 2))

    def split_time(_port: int, _password: str, clients: int) -> Split:
        charted.append(clients)
        assert "| 25 |" in page.read_text(encoding="utf-8"), "a broken chart would cost the report"
        return Split(clients)

    def run(*_arguments: object) -> tuple[list[load_test.Step], list[load_test.Step], list[str]]:
        return [_step(25)], [], problems

    def nothing(*_arguments: object, **_options: object) -> str:
        return ""

    for name in ("setup_databases", "teardown_databases", "_seed"):
        monkeypatch.setattr(load_test, name, nothing)
    monkeypatch.setattr(load_test, "_server", server)
    monkeypatch.setattr(load_test, "_run", run)
    monkeypatch.setattr(load_test, "split_time", split_time)
    monkeypatch.setattr(os, "cpu_count", lambda: 3)
    monkeypatch.setattr(sys, "path", list(sys.path))
    monkeypatch.setenv("GITHUB_ACTIONS", "true")
    monkeypatch.setenv("FAKESHOP_PG_DSN", "postgres://u:p@127.0.0.1/x")
    monkeypatch.setenv("GITHUB_STEP_SUMMARY", str(page))
    stack = threading.stack_size()
    try:
        assert load_test.main() == code
    finally:
        _ = threading.stack_size(stack)

    fine = not problems
    assert asked == [(3, ""), (3, "timed_application")][: 1 + fine]
    assert charted == [3, load_test.MUST_HOLD] * fine
    assert ("bad" in page.read_text(encoding="utf-8")) == bool(problems)


def test_a_server_that_fails_while_charted_fails_no_run(monkeypatch: pytest.MonkeyPatch) -> None:
    """The load test has judged the run by then, and the page says why it has no charts."""

    def server(*_arguments: object) -> AbstractContextManager[tuple[int, int]]:
        return nullcontext((1, 2))

    def split_time(*_arguments: object) -> Split:
        raise load_test.LostRequestError("TimeoutError")

    monkeypatch.setattr(load_test, "_server", server)
    monkeypatch.setattr(load_test, "split_time", split_time)

    told = load_test._charts("dsn", 4, "p")

    assert told == "No charts of where the time goes: LostRequestError('TimeoutError')"


@pytest.mark.parametrize(
    ("environ", "reason"),
    [
        ({}, "runs on GitHub Actions only"),
        ({"GITHUB_ACTIONS": "true"}, "needs FAKESHOP_PG_DSN"),
        ({"GITHUB_ACTIONS": "true", "FAKESHOP_PG_DSN": "postgres://x"}, ""),
    ],
)
def test_the_run_is_refused_off_github_actions(environ: dict[str, str], reason: str) -> None:
    """It takes a machine whole, so it stays off the ones people work on."""
    found = load_test.refusal(environ)

    assert found.endswith(reason)
    assert bool(found) == bool(reason)


@pytest.mark.django_db
def test_the_yardstick_is_answered_without_fakeshop(
    django_assert_num_queries: DjangoAssertNumQueries,
) -> None:
    """It reads the items, writes on every fourth turn, and passes nothing of this package."""
    _ = seed_data(1)
    _ = create_users(1)
    told: list[str] = []

    def fakeshop(_environ: WSGIEnvironment, _start_response: StartResponse) -> list[bytes]:
        return [b"fakeshop"]

    def start_response(status: str, *_rest: object) -> Callable[[bytes], object]:
        told.append(status)
        return bytes

    def ask(path: str, turn: int) -> bytes:
        environ: WSGIEnvironment = {"PATH_INFO": path, "QUERY_STRING": f"{turn}"}
        return b"".join(server(environ, start_response))

    server = beside_yardstick(fakeshop)
    shelf = [
        [
            item.pk,
            item.name,
            item.description,
            item.category.name,
            [
                [entry.value, entry.property.name]
                for entry in Entry.objects.filter(item=item).order_by("pk")[:3]
            ],
        ]
        for item in Item.objects.select_related("category").order_by("pk")[:10]
    ]

    assert ask("/graphql/", 1) == b"fakeshop"
    with django_assert_num_queries(2 * SHELVES):
        assert json.loads(ask(YARDSTICK_PATH, 2)) == [shelf] * SHELVES
    assert not User.objects.filter(last_name="2").exists()
    with django_assert_num_queries(2 * SHELVES + 5) as writing:
        assert json.loads(ask(YARDSTICK_PATH, 4)) == [shelf] * SHELVES
    assert writing.captured_queries[-1]["sql"].startswith("RELEASE SAVEPOINT")
    assert told == ["200 OK"] * 2
    second = User.objects.order_by("pk")[1]
    assert list(User.objects.filter(last_name="4")) == [second]

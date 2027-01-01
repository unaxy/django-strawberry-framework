"""Find how many clients at once a production server holds fakeshop up under.

``live_batch.py`` asks whether answers stay right when many clients arrive together, each on its
own database. This asks the rest: fakeshop runs on gunicorn, several worker processes with a pool
of threads each, and every client uses the same rows of one PostgreSQL database. A step keeps a
number of clients busy for ``STEP_SECONDS``, each sending its next request as soon as the last is
answered, and each step has more clients than the one before. The steps end when the server
struggles: it loses a request, or more than one request in twenty takes over ``SLOW_SECONDS``.
Slowness does not end them before ``MUST_HOLD`` clients, so that many are always tried.

Where it struggles is the result, and does not fail the run. These do, at any number of clients:

- an answer that is not status 200 with JSON, or a GraphQL error;
- a read that differs from the same read before the load, names another client's user, or shows
  a text that an update finished before the read was sent had replaced;
- an update answered with another client's text, or lost under an earlier one;
- two clients that both create the same unique item, or both delete it, or none that does;
- rows, once the load is over, that the answers do not account for;
- a worker process that died, or a run that never deleted anything.

A write does not say which user it ran as, so only the reads catch a mixed-up session.
Losing a request with ``MUST_HOLD`` clients or fewer fails it too. A lost request is one the
server refused, dropped or left waiting ``PATIENCE_SECONDS``. What it wrote is unknown, so the
checks allow either outcome.

Answers that take too long with ``MUST_HOLD`` clients fail it too. How long is too long depends on
the machine: just before and just after that step, as many clients ask the same server for similar
work done by Django alone (``_yardstick.py``), and ``LIMITS`` are multiples of what the slowest
quarter of those answers took on average. A faster machine so gets lower limits, though none
under ``LEAST_LIMIT_SECONDS``, and however slow the machine, none passes its own ``most``.

The clients, the server and PostgreSQL share one machine, so the numbers compare one run with
another on the same kind of machine; they are not what a deployment reaches. The run needs
PostgreSQL (``FAKESHOP_PG_DSN``) and a runner to itself, so it is refused off GitHub Actions::

    python -m scripts.load_test

A run that nothing failed ends with the charts of ``load_chart.py``: where its requests' time went,
with one client for each process and with ``MUST_HOLD``.
"""

from __future__ import annotations

import json
import math
import os
import pathlib
import resource
import socket
import subprocess
import sys
import threading
import time
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from dataclasses import dataclass, field
from functools import reduce
from http.client import HTTPConnection, HTTPException
from itertools import count
from queue import Empty, SimpleQueue
from typing import TYPE_CHECKING
from urllib.parse import urlsplit, urlunsplit

import django
from django.contrib.auth.hashers import make_password
from django.core.management import call_command
from django.db import connection
from django.test.utils import setup_databases, teardown_databases
from django.utils.crypto import get_random_string
from typing_extensions import TypeIs, final

from scripts._fakeshop_server import REPO_ROOT, YARDSTICK_PATH
from scripts._time_split import HEADER as SPLIT_HEADER
from scripts.load_chart import Split, charts, watch_database

if TYPE_CHECKING:
    from collections.abc import Callable, Generator, Iterable, Mapping, Sequence

SERVER_LOG = "load-server.log"
#: The clients of each step.
STEPS = (
    25,
    50,
    100,
    200,
    400,
    800,
    1600,
    3200,
)
STEP_SECONDS = 15.0
#: The most clients that must lose no request, and the number whose answers ``LIMITS`` judge.
MUST_HOLD = 200
SLOW_SECONDS = 5.0
#: An answer faster than this is never too slow, however fast the machine.
LEAST_LIMIT_SECONDS = 1.0
#: The seconds of each measurement that ``load_chart.py`` draws.
CHART_SECONDS = 8.0
#: The seconds of each of the two yardstick measurements.
YARDSTICK_SECONDS = 5.0
#: Seconds a client waits for an answer before it counts the request as lost.
PATIENCE_SECONDS = 20.0
#: The threads of each worker process; each holds one database connection.
THREADS = 8
#: The users the clients share, a client's being its number modulo this.
USERS = 20
#: The clients that go for the same new item, and then for the same deletion.
RIVALS = 4
#: The items every update goes to.
HOT_ITEMS = 5
#: What one client asks for, over and over.
ROUND = (
    "read",
    "update",
    "read",
    "create",
    "read",
    "update",
    "read",
    "delete",
)
_CSRF_TOKEN = "c" * 32
_BOOT_SECONDS = 60.0

_LOGIN = """mutation($user: String!, $password: String!) {
  login(username: $user, password: $password) { node { username } errors { field codes } } }"""
_READ = """{ me { username } allItems(first: 10) { edges { node {
  id name description category { id name }
  entriesConnection(first: 3) { edges { node { value property { name } } } } } } } }"""
_UPDATE = """mutation($id: ID!, $text: String!) {
  updateItem(id: $id, data: {description: $text}) {
    node { id description } errors { field codes } } }"""
_CREATE = """mutation($name: String!, $category: ID!) {
  createItem(data: {name: $name, categoryId: $category}) {
    node { id name } errors { field codes } } }"""
_DELETE = "mutation($id: ID!) { deleteItem(id: $id) { node { id } errors { field codes } } }"

_GRANT = """INSERT INTO auth_user_user_permissions (user_id, permission_id)
  SELECT u.id, p.id FROM auth_user u CROSS JOIN auth_permission p
  WHERE u.is_staff AND p.codename IN ('add_item', 'change_item', 'delete_item')"""

#: An item's name, its category's key and its description.
Row = tuple[str, int, str]


class WrongAnswerError(Exception):
    """The server answered, and the answer is wrong."""


class LostRequestError(Exception):
    """The server refused, dropped or never answered a request."""


#: ``json.loads`` typed as the ``object`` a decode returns.
_loads: Callable[[str | bytes], object] = json.loads


def _is_mapping(value: object) -> TypeIs[dict[str, object]]:
    return isinstance(value, dict)


def _is_list(value: object) -> TypeIs[list[object]]:
    return isinstance(value, list)


def _member(value: object, step: str | int) -> object:
    if isinstance(step, str):
        if _is_mapping(value) and step in value:
            return value[step]
    elif _is_list(value) and step < len(value):
        return value[step]
    raise WrongAnswerError(f"no {step!r} in {value!r:.300}")


def pick(value: object, *path: str | int) -> object:
    """Return what ``path`` leads to in decoded JSON."""
    return reduce(_member, path, value)


class Browser:
    """One client: a kept-open connection, and the session of the user it logged in as."""

    def __init__(
        self,
        port: int,
        user: str,
        session: str = "",
        patience: float = PATIENCE_SECONDS,
    ) -> None:
        """Be ``user`` at the server on ``port``, waiting ``patience`` seconds for an answer."""
        self.user: str = user
        self.session: str = session
        #: What a server that times its answers said of the latest one.
        self.split: str = ""
        self._connection: HTTPConnection = HTTPConnection("127.0.0.1", port, timeout=patience)

    def ask(self, query: str, variables: Mapping[str, object] | None = None) -> object:
        """Send one GraphQL request; return its ``data``."""
        body = json.dumps({"query": query, "variables": variables or {}})
        document = self._send("POST", "/graphql/", body)
        if _is_mapping(document) and document.get("errors"):
            raise WrongAnswerError(f"GraphQL errors: {document['errors']!r:.300}")
        return pick(document, "data")

    def measure(self, turn: int) -> None:
        """Send one request that this package has no part in."""
        _ = self._send("GET", f"{YARDSTICK_PATH}?{turn}")

    def _send(
        self,
        method: str,
        path: str,
        body: str | None = None,
    ) -> object:
        """Send one request; return the JSON that answers it."""
        headers = {
            "Host": "testserver",
            "Content-Type": "application/json",
            "Cookie": f"csrftoken={_CSRF_TOKEN}; sessionid={self.session}",
            "X-CSRFToken": _CSRF_TOKEN,
        }
        try:
            self._connection.request(method, path, body, headers)
            answer = self._connection.getresponse()
            content = answer.read()
        except (OSError, HTTPException) as error:
            self.close()
            raise LostRequestError(type(error).__name__) from error
        self.split = answer.headers.get(SPLIT_HEADER, "")
        for cookie in answer.headers.get_all("Set-Cookie", []):
            name, _, value = cookie.partition(";")[0].partition("=")
            if name == "sessionid":
                self.session = value
        if answer.status != 200:
            raise WrongAnswerError(f"status {answer.status}: {content[:300]!r}")
        try:
            return _loads(content)
        except ValueError as error:
            raise WrongAnswerError(f"not JSON: {content[:300]!r}") from error

    def log_in(self, password: str) -> None:
        """Start this user's session."""
        data = self.ask(_LOGIN, {"user": self.user, "password": password})
        name = pick(data, "login", "node", "username")
        if name != self.user or not self.session:
            raise WrongAnswerError(f"{self.user} logged in as {name}")

    def close(self) -> None:
        """Drop the connection; the next request opens another."""
        self._connection.close()


@dataclass
class _Write:
    """One update of a hot item, and when it was answered, if it was."""

    sent: float
    answered: float = math.inf


@dataclass
class _Hot:
    """The texts sent to one hot item, and when the latest answered one was sent."""

    writes: dict[str, _Write]
    settled: float = 0.0

    def fault(self, text: object, settled: float) -> str:
        """Return why the item cannot hold ``text`` after an update sent at ``settled`` was answered."""
        write = self.writes.get(f"{text}")
        if write is None:
            return f"a hot item holds {text!r}, which nobody sent"
        if write.answered < settled:
            return f"a hot item holds {text!r}, answered before a later update was sent"
        return ""


@dataclass
class _Race:
    """What the rivals for one creation or one deletion were told."""

    won: int = 0
    refused: int = 0
    lost: int = 0
    #: The item the winning creation made.
    item: str = ""


@final
class Ledger:
    """Everything the clients sent and were told, which the answers and the rows must fit."""

    def __init__(self, shelf: object, rows: Mapping[int, Row]) -> None:
        """Start from ``shelf``, the answer to ``_READ``, and every item's row, before the load."""
        self._lock = threading.Lock()
        self._shelf = _without_hot_text(shelf)
        self._rows = dict(rows)
        self.category = str(pick(shelf, "edges", 0, "node", "category", "id"))
        self.hot = {
            str(pick(shelf, "edges", index, "node", "id")): _Hot(
                {str(pick(shelf, "edges", index, "node", "description")): _Write(0.0, 0.0)},
            )
            for index in range(HOT_ITEMS)
        }
        self.created: dict[str, _Race] = {}
        self.deleted: dict[str, _Race] = {}
        self._deletable: SimpleQueue[str] = SimpleQueue()
        self.updates = count()
        self.creations = count()

    def settled(self) -> list[float]:
        """Return, for each hot item, when the latest update answered so far was sent."""
        return [hot.settled for hot in self.hot.values()]

    def check_read(
        self,
        user: str,
        data: object,
        settled: Sequence[float],
    ) -> None:
        """Compare a read, sent when ``settled()`` was ``settled``, with the one before the load."""
        name = pick(data, "me", "username")
        if name != user:
            raise WrongAnswerError(f"{user} was answered as {name}")
        shelf = pick(data, "allItems")
        if _without_hot_text(shelf) != self._shelf:
            raise WrongAnswerError(f"a read changed: {shelf!r:.600}")
        for index, hot in enumerate(self.hot.values()):
            text = pick(shelf, "edges", index, "node", "description")
            if fault := hot.fault(text, settled[index]):
                raise WrongAnswerError(f"a read was wrong: {fault}")

    def start_write(self, item: str, text: str) -> _Write:
        """Record that ``text`` is on its way to ``item``."""
        write = _Write(time.perf_counter())
        with self._lock:
            self.hot[item].writes[text] = write
        return write

    def finish_write(self, item: str, write: _Write) -> None:
        """Record that ``write`` was answered: no older text may show from now on."""
        with self._lock:
            write.answered = time.perf_counter()
            self.hot[item].settled = max(self.hot[item].settled, write.sent)

    def join(self, races: dict[str, _Race], key: str) -> _Race:
        """Return the race for ``key``, started by its first rival."""
        with self._lock:
            return races.setdefault(key, _Race())

    def settle(
        self,
        race: _Race,
        errors: object,
        expected: object,
    ) -> bool:
        """Count one rival's answer; return whether it won."""
        with self._lock:
            if errors == []:
                race.won += 1
                return True
            race.refused += 1
        if errors != expected:
            raise WrongAnswerError(f"a rival was told {errors!r}, not {expected!r}")
        return False

    def lose(self, race: _Race) -> None:
        """Count one rival whose answer never came."""
        with self._lock:
            race.lost += 1

    def offer(self, name: str) -> None:
        """Let ``RIVALS`` clients delete the item ``name``, once every rival to create it is done.

        A creation still on its way would find the name free after the deletion, and rightly win.
        """
        with self._lock:
            race = self.created[name]
            if race.won != 1 or race.refused != RIVALS - 1 or race.item in self.deleted:
                return
            self.deleted[race.item] = _Race()
        for _ in range(RIVALS):
            self._deletable.put(race.item)

    def take(self) -> str | None:
        """Return an item to delete, or None while none waits."""
        try:
            return self._deletable.get_nowait()
        except Empty:
            return None

    def faults(self, rows: Mapping[int, Row]) -> list[str]:
        """Return how ``rows``, every item left behind, contradict the answers."""
        found: list[str] = []
        hot = dict(zip(sorted(self._rows), self.hot.values(), strict=False))
        for key, before in self._rows.items():
            after = rows.get(key)
            if after is None or after[:2] != before[:2]:
                found.append(f"item {key} was {before}, and is {after}")
            elif key in hot:
                found += filter(None, [hot[key].fault(after[2], hot[key].settled)])
            elif after != before:
                found.append(f"item {key} was {before}, and is {after}")
        for kind, races in (("created", self.created), ("deleted", self.deleted)):
            found += [
                f"{race.won} clients {kind} {key}, {race.refused} were refused"
                for key, race in races.items()
                if race.won > 1 or (race.won == 0 and race.lost == 0 and race.refused > 0)
            ]
        shelf = self._rows[min(self._rows)][1]
        left = Counter(row for key, row in rows.items() if key not in self._rows)

        for name, race in self.created.items():
            removal = self.deleted.get(race.item, _Race())
            least = int(race.won > 0 and removal.won == 0 and removal.lost == 0)
            most = int((race.won > 0 or race.lost > 0) and removal.won == 0)
            held = left.pop((name, shelf, ""), 0)
            if not least <= held <= most:
                found.append(f"{held} rows are named {name}, after {race}, {removal}")
        return found + [f"{number} rows nobody asked for: {row}" for row, number in left.items()]


def _without_hot_text(shelf: object) -> list[object]:
    """Return the rows of a read, the hot items' descriptions left out."""
    edges = pick(shelf, "edges")
    if not _is_list(edges) or len(edges) <= HOT_ITEMS:
        raise WrongAnswerError(f"too few items: {shelf!r:.300}")
    nodes = [pick(edge, "node") for edge in edges]
    return [
        {key: value for key, value in node.items() if key != "description" or index >= HOT_ITEMS}
        for index, node in enumerate(nodes)
        if _is_mapping(node)
    ]


#: What a client that lost a race is told.
_TAKEN: list[object] = [{"field": "__all__", "codes": ["unique_together"]}]
_GONE: list[object] = [{"field": "id", "codes": ["not_found"]}]


def read(browser: Browser, ledger: Ledger) -> None:
    """Read the items everyone else is writing."""
    settled = ledger.settled()
    ledger.check_read(browser.user, browser.ask(_READ), settled)


def update(browser: Browser, ledger: Ledger) -> None:
    """Write a text of its own to an item other clients are writing to."""
    number = next(ledger.updates)
    item = list(ledger.hot)[number % HOT_ITEMS]
    text = f"text-{number}"
    write = ledger.start_write(item, text)
    answer = pick(browser.ask(_UPDATE, {"id": item, "text": text}), "updateItem")
    if answer != {"node": {"id": item, "description": text}, "errors": []}:
        raise WrongAnswerError(f"{text} to {item} was answered {answer!r}")
    ledger.finish_write(item, write)


def create(browser: Browser, ledger: Ledger) -> None:
    """Create an item that ``RIVALS`` clients create, one of whom may."""
    name = f"race-{next(ledger.creations) // RIVALS}"
    race = ledger.join(ledger.created, name)
    try:
        data = browser.ask(_CREATE, {"name": name, "category": ledger.category})
    except LostRequestError:
        ledger.lose(race)
        raise
    if pick(data, "createItem", "errors") == []:
        if pick(data, "createItem", "node", "name") != name:
            raise WrongAnswerError(f"{name} was answered {data!r}")
        race.item = str(pick(data, "createItem", "node", "id"))
    _ = ledger.settle(race, pick(data, "createItem", "errors"), _TAKEN)
    ledger.offer(name)


def delete(browser: Browser, ledger: Ledger) -> None:
    """Delete an item that ``RIVALS`` clients delete, one of whom may."""
    item = ledger.take()
    if item is None:
        read(browser, ledger)
        return
    race = ledger.join(ledger.deleted, item)
    try:
        data = browser.ask(_DELETE, {"id": item})
    except LostRequestError:
        ledger.lose(race)
        raise
    _ = ledger.settle(race, pick(data, "deleteItem", "errors"), _GONE)


_ACTIONS: dict[str, Callable[[Browser, Ledger], None]] = {
    "read": read,
    "update": update,
    "create": create,
    "delete": delete,
}


def act_on(ledger: Ledger) -> Callable[[Browser, int], None]:
    """Return what a client of the load does in each of its turns."""
    return lambda browser, turn: _ACTIONS[ROUND[turn % len(ROUND)]](browser, ledger)


@dataclass
class Step:
    """What one number of clients saw."""

    clients: int
    seconds: list[float] = field(default_factory=list)
    lost: Counter[str] = field(default_factory=Counter)
    wrong: list[str] = field(default_factory=list)
    elapsed: float = 0.0
    client_cpu: float = 0.0
    memory: int = 0

    def within(self, share: float) -> float:
        """Return the seconds that ``share`` of the answers took at most."""
        ordered = sorted(self.seconds)
        return ordered[min(int(len(ordered) * share), len(ordered) - 1)] if ordered else math.inf

    @property
    def struggled(self) -> bool:
        """Whether the server lost a request or was slow."""
        return bool(self.lost) or self.within(0.95) > SLOW_SECONDS

    def row(self) -> str:
        """Return the step as a row of the table ``HEADER`` starts."""
        cells = (
            f"{self.clients}",
            f"{len(self.seconds) / self.elapsed:.0f}",
            f"{self.within(0.5):.2f}",
            f"{self.within(0.95):.2f}",
            f"{self.within(1):.2f}",
            f"{sum(self.lost.values())}",
            f"{len(self.wrong)}",
            f"{self.client_cpu / self.elapsed:.1f}",
            f"{self.memory / 1024:.0f}",
        )
        return f"| {' | '.join(cells)} |"


HEADER = (
    "| clients | answers/s | half within (s) | 95% within (s) | slowest (s) | lost | wrong "
    "| CPUs the clients used | server memory (MiB) |\n"
    "| ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |"
)


def run_step(
    browsers: Sequence[Browser],
    act: Callable[[Browser, int], None],
    seconds: float,
) -> Step:
    """Have every browser ``act``, turn after turn, for ``seconds``; return what they saw."""
    step = Step(len(browsers))
    gate = threading.Barrier(len(browsers) + 1)
    lock = threading.Lock()
    ends = [0.0]

    def work(number: int, browser: Browser) -> None:
        _ = gate.wait()
        turn = number
        while (sent := time.perf_counter()) < ends[0]:
            try:
                act(browser, turn)
            except LostRequestError as lost:
                with lock:
                    step.lost[str(lost)] += 1
            except WrongAnswerError as wrong:
                with lock:
                    step.wrong.append(str(wrong))
            else:
                with lock:
                    step.seconds.append(time.perf_counter() - sent)
            turn += 1
        browser.close()

    with ThreadPoolExecutor(len(browsers)) as pool:
        try:
            clients = [
                pool.submit(work, number, browser) for number, browser in enumerate(browsers)
            ]
        except RuntimeError:
            gate.abort()  # a thread did not start, and the others wait for it
            raise
        started, cpu = time.perf_counter(), time.process_time()
        ends[0] = started + seconds
        _ = gate.wait()
    step.wrong += [repr(error) for client in clients if (error := client.exception())]
    step.elapsed = time.perf_counter() - started
    step.client_cpu = time.process_time() - cpu
    return step


def worker_memory(master: int) -> dict[int, int]:
    """Return the resident KiB of each child process of ``master``."""
    listing = subprocess.run(
        [
            "ps",
            "-A",
            "-o",
            "pid=,ppid=,rss=",
        ],
        capture_output=True,
        text=True,
        check=True,
    )
    rows = [[int(cell) for cell in line.split()] for line in listing.stdout.splitlines()]
    return {pid: memory for pid, parent, memory in rows if parent == master}


@contextmanager
def _server(
    dsn: str,
    workers: int,
    application: str = "measured_application",
) -> Generator[tuple[int, int]]:
    """Serve fakeshop from the database ``dsn`` names; yield the port and gunicorn's process id."""
    listener = socket.create_server(("127.0.0.1", 0), backlog=4096)
    port = urlsplit(f"//{listener.getsockname()[0]}:{listener.getsockname()[1]}").port or 0
    options = {
        "bind": f"fd://{listener.fileno()}",
        "workers": workers,
        "worker-class": "gthread",
        "threads": THREADS,
        "worker-connections": 2 * max(STEPS),
        "backlog": 4096,
        "keep-alive": 75,
        "timeout": 60,
    }
    command = [
        sys.executable,
        "-W",
        "error",
        "-m",
        "gunicorn",
        *(f"--{name}={value}" for name, value in options.items()),
        "--no-control-socket",
        f"scripts._fakeshop_server:{application}()",
    ]
    with (
        (REPO_ROOT / SERVER_LOG).open("w", encoding="utf-8") as log,
        subprocess.Popen(
            command,
            cwd=REPO_ROOT,
            env={**os.environ, "FAKESHOP_PG_DSN": dsn},
            stdout=log,
            stderr=log,
            pass_fds=[listener.fileno()],
        ) as process,
    ):
        listener.close()
        try:
            yield port, process.pid
        finally:
            process.terminate()


def _seed() -> str:
    """Fill the tables, and let the users ``staff_1`` to ``staff_<USERS>`` write; return a password."""
    _ = call_command("seed_data", 1, verbosity=0)
    _ = call_command("create_users", USERS, verbosity=0)
    password = get_random_string(12)
    with connection.cursor() as cursor:
        cursor.execute(_GRANT)
        cursor.execute("UPDATE auth_user SET password = %s", [make_password(password)])
    return password


def _items() -> dict[int, Row]:
    """Return every item's row by its key."""
    with connection.cursor() as cursor:
        cursor.execute("SELECT id, name, category_id, description FROM products_item")
        rows = list[tuple[object, ...]](cursor)
    return {
        int(f"{key}"): (f"{name}", int(f"{category}"), f"{text}")
        for key, name, category, text in rows
    }


@dataclass(frozen=True)
class Limit:
    """The most seconds that a share of the answers may take with ``MUST_HOLD`` clients."""

    name: str
    share: float
    #: How many times what the slowest quarter of the yardstick's answers took on average.
    ratio: float
    #: The seconds no machine may pass.
    most: float

    def allowed(self, yardsticks: Iterable[Step]) -> float:
        """Return the seconds allowed on the machine that ``yardsticks`` measured."""
        seconds = sorted(seconds for step in yardsticks for seconds in step.seconds)
        slowest = seconds[len(seconds) * 3 // 4 :]
        wanted = self.ratio * sum(slowest) / len(slowest) if slowest else math.inf
        return min(max(wanted, LEAST_LIMIT_SECONDS), self.most)


#: Set by some 90 runs on 4 and on 12 CPUs, a third of them beside other busy processes: 95% of the
#: answers were within 0.8 to 2.0 times the yardstick, and within 1.7 to 3.5 times it once every
#: GraphQL request cost twice its CPU time. The slowest answer took 1.1 to 3.2 times the yardstick,
#: as how long it waits for a row is mostly chance. A server that is a little slower passes.
LIMITS = (
    Limit("95% of the answers", 0.95, ratio=2.25, most=SLOW_SECONDS),
    Limit("the slowest answer", 1, ratio=3.5, most=10.0),
)


def _report(
    steps: Iterable[Step],
    yardsticks: Sequence[Step],
    workers: int,
    problems: Sequence[str],
) -> str:
    """Return the run as Markdown."""
    steps = list(steps)
    first = next((step for step in steps if step.struggled or step.wrong), None)
    held = [step.clients for step in steps if first is None or step.clients < first.clients]
    if first is None:
        ending = "the limit is higher."
    elif first.wrong:
        ending = f"wrong answers with {first.clients}."
    else:
        ending = f"struggled with {first.clients}."
    lines = [
        f"fakeshop on gunicorn, {workers} processes of {THREADS} threads, {STEP_SECONDS:.0f} s a step",
        "",
        HEADER,
        *(step.row() for step in steps),
        "",
        f"Held up with {max(held, default=0)} clients at once; {ending}",
    ]
    lines += [
        f"With {MUST_HOLD} clients {limit.name} took up to {step.within(limit.share):.2f} s; this "
        f"machine allows {limit.allowed(yardsticks):.2f} s."
        for step in steps
        for limit in LIMITS
        if step.clients == MUST_HOLD
    ]
    lines += [f"Lost with {step.clients}: {dict(step.lost)}" for step in steps if step.lost]
    shown = [f"- {problem}" for problem in problems[:20]]
    if problems:
        lines += ["", f"{len(problems)} problems:", *shown]
    return "\n".join(lines)


def climb(send: Callable[[int], Step], measure: Callable[[], dict[int, int]]) -> list[Step]:
    """``send`` each number of clients until the server struggles or is wrong.

    ``measure`` returns the KiB each worker process holds; a worker missing after a step died.
    """
    workers = measure()
    steps: list[Step] = []
    for clients in STEPS:
        step = send(clients)
        memory = measure()
        step.memory = sum(memory.values())
        if memory.keys() != workers.keys():
            step.wrong.append("a worker process died")
        steps.append(step)
        print(step.row(), flush=True)
        if step.wrong or step.lost or (step.struggled and clients >= MUST_HOLD):
            break
    return steps


def find_problems(
    steps: Sequence[Step],
    yardsticks: Sequence[Step],
    ledger: Ledger,
    rows: Mapping[int, Row],
) -> list[str]:
    """Return everything that fails the run."""
    found = [f"with {step.clients} clients: {wrong}" for step in steps for wrong in step.wrong]
    found += [
        f"the yardstick failed: {fault}"
        for step in yardsticks
        for fault in (*step.wrong, *step.lost)
    ]
    found += [
        f"{limit.name} took up to {step.within(limit.share):.2f} s with {step.clients} clients, "
        f"over the {limit.allowed(yardsticks):.2f} s this machine allows"
        for step in steps
        for limit in LIMITS
        if step.clients == MUST_HOLD and step.within(limit.share) > limit.allowed(yardsticks)
    ]
    found += [
        f"{sum(step.lost.values())} requests were lost with {step.clients} clients, which must hold"
        for step in steps
        if step.lost and step.clients <= MUST_HOLD
    ]
    if not any(race.won for race in ledger.deleted.values()):
        found.append("nothing was deleted, so the clients hardly did anything")
    return found + ledger.faults(rows)


def _open(port: int, password: str) -> tuple[list[tuple[str, str]], Ledger]:
    """Log every user in; return their names and sessions, and a ledger that starts now."""
    sessions: list[tuple[str, str]] = []
    for number in range(1, USERS + 1):
        browser = Browser(port, f"staff_{number}", patience=_BOOT_SECONDS)
        browser.log_in(password)
        browser.close()
        sessions.append((browser.user, browser.session))
    first = Browser(port, *sessions[0])
    ledger = Ledger(pick(first.ask(_READ), "allItems"), _items())
    first.close()
    return sessions, ledger


def split_time(port: int, password: str, clients: int) -> Split:
    """Return where the time of the load's requests goes with ``clients`` clients.

    The items that an earlier ledger's clients made go first: while their names are taken, every
    creation is refused, and then nothing is deleted either.
    """
    with connection.cursor() as cursor:
        cursor.execute("DELETE FROM products_item WHERE name LIKE 'race-%'")
    sessions, ledger = _open(port, password)
    browsers = [Browser(port, *sessions[number % USERS]) for number in range(clients)]
    act = act_on(ledger)
    split = Split(clients)
    lock = threading.Lock()

    def timed(browser: Browser, turn: int) -> None:
        sent = time.perf_counter()
        act(browser, turn)
        waited = time.perf_counter() - sent
        with lock:
            split.add(waited, browser.split)

    def work() -> None:
        step = run_step(browsers, timed, CHART_SECONDS)
        split.elapsed = step.elapsed
        split.missed = sum(step.lost.values()) + len(step.wrong)

    split.database = watch_database(work)
    return split


def _run(port: int, master: int, password: str) -> tuple[list[Step], list[Step], list[str]]:
    """Send every step; return them, the yardstick's two and what went wrong."""
    sessions, ledger = _open(port, password)
    yardsticks: list[Step] = []

    def send(clients: int) -> Step:
        browsers = [Browser(port, *sessions[number % USERS]) for number in range(clients)]
        if clients != MUST_HOLD:
            return run_step(browsers, act_on(ledger), STEP_SECONDS)
        yardsticks.append(run_step(browsers, Browser.measure, YARDSTICK_SECONDS))
        step = run_step(browsers, act_on(ledger), STEP_SECONDS)
        yardsticks.append(run_step(browsers, Browser.measure, YARDSTICK_SECONDS))
        return step

    steps = climb(send, lambda: worker_memory(master))
    return steps, yardsticks, find_problems(steps, yardsticks, ledger, _items())


def refusal(environ: Mapping[str, str]) -> str:
    """Return why the test may not run here, or an empty string."""
    if environ.get("GITHUB_ACTIONS") != "true":
        return "the load test runs on GitHub Actions only"
    return "" if environ.get("FAKESHOP_PG_DSN") else "the load test needs FAKESHOP_PG_DSN"


def _publish(text: str) -> None:
    """Print ``text`` and add it to the job's page."""
    print(f"\n{text}", flush=True)
    page = os.environ.get("GITHUB_STEP_SUMMARY")
    if page:
        with pathlib.Path(page).open("a", encoding="utf-8") as handle:
            _ = handle.write(f"{text}\n\n")


def _charts(dsn: str, workers: int, password: str) -> str:
    """Return the charts, or why there are none: the run is judged already."""
    try:
        with _server(dsn, workers, "timed_application") as (port, _):
            splits = [split_time(port, password, clients) for clients in (workers, MUST_HOLD)]
    except (LostRequestError, WrongAnswerError) as error:
        return f"No charts of where the time goes: {error!r}"
    return charts(splits)


def main() -> int:
    """Run the load test; return 1 if anything failed it."""
    if reason := refusal(os.environ):
        print(reason, file=sys.stderr)
        return 2
    sys.path.insert(0, str(REPO_ROOT / "examples" / "fakeshop"))
    _ = os.environ.setdefault("DJANGO_SETTINGS_MODULE", "config.test_settings")
    _, most = resource.getrlimit(resource.RLIMIT_NOFILE)
    resource.setrlimit(resource.RLIMIT_NOFILE, (min(most, 65_536), most))
    _ = threading.stack_size(512 * 1024)
    django.setup()
    databases = setup_databases(verbosity=0, interactive=False)
    try:
        password = _seed()
        name = f"{connection.settings_dict['NAME']}"
        dsn = urlunsplit(urlsplit(os.environ["FAKESHOP_PG_DSN"])._replace(path=f"/{name}"))
        workers = os.cpu_count() or 1
        print(HEADER, flush=True)
        with _server(dsn, workers) as (port, master):
            steps, yardsticks, problems = _run(port, master, password)
        _publish(_report(steps, yardsticks, workers, problems))
        if not problems:
            _publish(_charts(dsn, workers, password))
    finally:
        teardown_databases(databases, verbosity=0)
    return int(bool(problems))


if __name__ == "__main__":
    raise SystemExit(main())

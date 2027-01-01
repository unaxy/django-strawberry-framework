"""Tell each answer of a fakeshop server how long it took and which code ran meanwhile.

``load_chart.py`` draws these. A thread looks every few milliseconds at what each request is
running and counts it for the innermost frame that belongs to a known part. For the database that
is all the time in its driver: a thread that waits for its turn to run Python looks as if it still
waited for its query, so ``load_chart.py`` asks PostgreSQL how much of it was spent on queries.
"""

from __future__ import annotations

import json
import sys
import threading
import time
from collections import Counter
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Callable, Iterable
    from types import FrameType

    from _typeshed import OptExcInfo
    from _typeshed.wsgi import StartResponse, WSGIApplication, WSGIEnvironment

HEADER = "X-Time-Split"
#: What the header calls the whole time, beside the parts.
SECONDS = "seconds"
SAMPLE_SECONDS = 0.002
#: How soon a thread that computes lets the sampler look. At Python's 5 ms the sampler mostly saw
#: the few calls that pause by themselves, and this package at 0%. Here the Python parts are within 4
#: points of an exact profile (``cProfile``). On Linux the database reads some 6 to 9 points higher
#: than by hand, and a server with 200 clients answers about a third fewer requests. A shorter
#: interval costs as much there, and a longer one overstates the database more.
SWITCH_SECONDS = 0.0001
PACKAGE = "/django_strawberry_framework/"
DATABASE = "database"
OURS = "our package"
#: The part of the system that code belongs to, by a folder on its path.
_PARTS = {
    "/psycopg": DATABASE,
    "/strawberry/": "Strawberry and graphql-core",
    "/graphql/": "Strawberry and graphql-core",
    "/django/db/": "Django's ORM",
    "/django/": "the rest of Django",
    "/examples/fakeshop/": "fakeshop's own code",
}


def part_of(path: str) -> str:
    """Return the part of the system that the file ``path`` belongs to, or an empty string."""
    _, package, module = path.rpartition(PACKAGE)
    if package:
        return f"{OURS}: {module.partition('/')[0].removesuffix('.py')}"
    return next((part for folder, part in _PARTS.items() if folder in path), "")


def running(frame: FrameType | None) -> str:
    """Return the part that the innermost frame with one belongs to."""
    while frame is not None:
        if part := part_of(frame.f_code.co_filename):
            return part
        frame = frame.f_back
    return "other"


class Sampler:
    """Count what the requests of one process run, from a thread that its first request starts."""

    def __init__(self) -> None:
        """Watch nothing yet."""
        self._lock: threading.Lock = threading.Lock()
        self._started: bool = False
        self._watched: dict[int, Counter[str]] = {}

    def watch(self) -> Counter[str]:
        """Count what the calling thread runs, until ``leave``."""
        with self._lock:
            if not self._started:
                sys.setswitchinterval(SWITCH_SECONDS)
                threading.Thread(target=self._sample, daemon=True).start()
                self._started = True
        counts = self._watched[threading.get_ident()] = Counter[str]()
        return counts

    def leave(self) -> None:
        """Stop counting for the calling thread."""
        _ = self._watched.pop(threading.get_ident(), None)

    def _sample(self) -> None:
        while True:
            time.sleep(SAMPLE_SECONDS)
            frames = sys._current_frames()
            for thread, counts in list(self._watched.items()):
                counts[running(frames.get(thread))] += 1


def with_time_split(server: WSGIApplication) -> WSGIApplication:
    """Return ``server`` with ``HEADER`` on every answer: its seconds, and its samples by part."""
    sampler = Sampler()

    def serve(environ: WSGIEnvironment, start_response: StartResponse) -> Iterable[bytes]:
        begun = time.perf_counter()
        counts = sampler.watch()

        def start(
            status: str,
            headers: list[tuple[str, str]],
            exc_info: OptExcInfo | None = None,
            /,
        ) -> Callable[[bytes], object]:
            split = {SECONDS: time.perf_counter() - begun, **counts}
            return start_response(status, [*headers, (HEADER, json.dumps(split))], exc_info)

        try:
            return server(environ, start)
        finally:
            sampler.leave()

    return serve

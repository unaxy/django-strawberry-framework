"""Chart where the time of fakeshop's requests goes, from the client to the disk.

``load_test.py`` adds these charts to its job's page on every run that it passes. They are measured
after its steps and on a server of their own, as measuring slows the server, and nothing in them
fails the run.
Each bar is one part's share of an average request: each part of the Python that ran (this
package's by module), what PostgreSQL says its connections were doing, and what the rest of the
time in the database driver was: sending, receiving, and waiting to run Python again after it. What
a request spends before and after fakeshop is in the table alone.
"""

from __future__ import annotations

import json
import threading
import time
from collections import Counter
from dataclasses import dataclass, field
from statistics import fmean
from typing import TYPE_CHECKING

from django.db import connection

from scripts._time_split import DATABASE, OURS, SECONDS

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping, Sequence

OUTSIDE = "outside fakeshop: the network and waiting for a thread"
QUERIES = f"{DATABASE}: running queries"
ROW_WAIT = f"{DATABASE}: waiting for a row"
COMMITS = f"{DATABASE}: saving to disk"
EXCHANGE = f"{DATABASE}: the way there and back"
#: The bars a chart has at most; the table under it has the rest.
BARS = 12
#: Whose bars get a colour of their own, and then everyone else's; a chart draws one series each.
OWNERS = (OURS, DATABASE, "")
_COLOURS = {"themeVariables": {"xyChart": {"plotColorPalette": "#e8590c, #1c7ed6, #868e96"}}}
#: A part with less is left out: it would read as 0.0 ms.
LEAST_SHOWN_SECONDS = 0.00005
_POLL_SECONDS = 0.01
#: ``json.loads`` typed as what the server's header holds.
_loads: Callable[[str], dict[str, float]] = json.loads
_ACTIVITY = """SELECT
    CASE WHEN wait_event_type = 'Lock' THEN %s WHEN query ILIKE 'commit%%' THEN %s ELSE %s END,
    count(*)
  FROM pg_stat_activity
  WHERE datname = current_database() AND state = 'active' AND pid <> pg_backend_pid()
  GROUP BY 1"""


@dataclass
class Split:
    """What a number of clients learned about the time their requests took."""

    clients: int
    #: Each answer's seconds, as its client and as the server saw them.
    waited: list[float] = field(default_factory=list)
    served: list[float] = field(default_factory=list)
    samples: Counter[str] = field(default_factory=Counter)
    #: The connections that did each thing in the database, on average.
    database: Mapping[str, float] = field(default_factory=dict[str, float])
    elapsed: float = 0.0
    #: The requests that were lost or answered wrongly, which no part counts.
    missed: int = 0

    def add(self, waited: float, header: str) -> None:
        """Count one answer."""
        split = _loads(header)
        self.waited.append(waited)
        self.served.append(split.pop(SECONDS))
        for part, samples in split.items():
            self.samples[part] += int(samples)

    def parts(self) -> list[tuple[str, float]]:
        """Return each part's seconds in an average request, the longest first."""
        served = fmean(self.served)
        found = {
            part: connections * self.elapsed / len(self.served)
            for part, connections in self.database.items()
        }
        inside = sum(found.values())
        driver = served * self.samples[DATABASE] / max(self.samples.total(), 1)
        found[EXCHANGE] = max(driver - inside, 0.0)
        python = max(served - max(driver, inside), 0.0)
        samples = {part: n for part, n in self.samples.items() if part != DATABASE}
        found |= {part: python * n / sum(samples.values()) for part, n in samples.items()}
        found[OUTSIDE] = max(fmean(self.waited) - served, 0.0)
        return sorted(found.items(), key=lambda item: -item[1])


def watch_database(work: Callable[[], None]) -> dict[str, float]:
    """Return how many connections did each thing in the database, on average, during ``work``."""
    worker = threading.Thread(target=work)
    seen: Counter[str] = Counter()
    polls = 0
    with connection.cursor() as cursor:
        worker.start()
        while worker.is_alive():
            cursor.execute(_ACTIVITY, [ROW_WAIT, COMMITS, QUERIES])
            rows = list[tuple[object, ...]](cursor)
            seen.update({f"{part}": int(f"{number}") for part, number in rows})
            polls += 1
            time.sleep(_POLL_SECONDS)
    worker.join()
    return {part: number / max(polls, 1) for part, number in seen.items()}


def _owner(part: str) -> str:
    """Return which of ``OWNERS`` a part belongs to."""
    return next((owner for owner in OWNERS if part.startswith(owner)), OWNERS[-1])


def chart(split: Split) -> str:
    """Return ``split`` as a Mermaid bar chart, which GitHub draws, and a table."""
    if not split.served:
        return f"No request was answered with {split.clients} clients."
    parts = [(part, seconds) for part, seconds in split.parts() if seconds >= LEAST_SHOWN_SECONDS]
    total = sum(seconds for _, seconds in parts)
    shown = [(part, seconds) for part, seconds in parts if part != OUTSIDE][:BARS]
    ours = sum(seconds for part, seconds in parts if part.startswith(OURS))
    database = sum(seconds for part, seconds in parts if part.startswith(DATABASE))
    lines = [
        f"### Where a request's {total * 1000:.0f} ms go with {split.clients} clients at once",
        "",
        f"The slowest part is {parts[0][0]}. The database takes {database / total:.0%} of the time",
        f"and our package {ours / total:.0%}. Python's parts include waiting for a CPU.",
        "Orange is our package, blue the database and grey everything else. The bars leave out",
        "the time outside fakeshop, which would dwarf them under load. Measuring slows the server, so",
        "the shares say more than the milliseconds.",
        *([f"{split.missed} requests were lost or answered wrongly."] if split.missed else []),
        "",
        "```mermaid",
        f"%%{{init: {json.dumps(_COLOURS)}}}%%",
        "xychart-beta horizontal",
        f"  x-axis {json.dumps([part for part, _ in shown])}",
        f'  y-axis "milliseconds of an average request" 0 --> {shown[0][1] * 1000:.1f}',
        *(
            f"  bar {[round(s * 1000, 1) if _owner(part) == owner else 0 for part, s in shown]}"
            for owner in OWNERS
        ),
        "```",
        "",
        "| part | ms | share |",
        "| :--- | ---: | ---: |",
        *(f"| {part} | {s * 1000:.1f} | {s / total:.0%} |" for part, s in parts),
    ]
    return "\n".join(lines)


def charts(splits: Sequence[Split]) -> str:
    """Return every split's chart."""
    return "\n\n".join(chart(split) for split in splits)

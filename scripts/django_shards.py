"""Give every test to exactly one shard of ``django.yml``'s ``test`` and ``shuffled`` jobs.

A pytest plugin. ``--shard 2-of-9`` keeps the second of nine shards, each run on a runner of
its own, and drops every other test. Where a test runs depends on the checked-in weights and on
its own module alone, so the shards need no shared inventory and a new test always has one:

- A module whose tests can run apart and that is heavy enough to matter (``is_spread``) is dealt
  out test by test, in node id order.
- A module the weights file names goes whole to one shard, longest processing time first.
- Any other module goes whole to the shard its path hashes to, and only the balance waits for a
  ``refresh``.

A shard never imports a module it holds no test of. ``--shard`` runs on GitHub Actions only: a
shard's workers fill the runner they have to themselves.

Inside a shard, xdist hands the workers one test at a time from the modules whose tests can run
apart and one module or class at a time from the rest: the package tests' registry fixtures need
their module on one worker. The heavy modules go first, then the live tests that replace the
project schema, then the live tests that read it, so a worker rebuilds that schema for its
readers about once (``examples/fakeshop/test_query/conftest.py``). A shuffled run keeps the
shuffler's order.

Commands::

    python -m pytest -p scripts.django_shards --shard 2-of-9   # run one shard
    python scripts/django_shards.py refresh <log>...           # rewrite the weights from job logs

``refresh`` reads the ``gh run view --job <id> --log`` output of every shard of one matrix node
and measures it as ``scripts/postgres_shards.py`` does.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
import zlib
from functools import cache
from pathlib import Path
from typing import TYPE_CHECKING

import pytest
from typing_extensions import override

try:
    import postgres_shards
except ModuleNotFoundError:  # imported as ``scripts.django_shards`` (repo root on path)
    from scripts import postgres_shards

if TYPE_CHECKING:
    from collections.abc import Iterable, Sequence

    class LoadScopeScheduling:
        """The part of xdist's class this module uses; xdist ships no types."""

        def __init__(self, config: pytest.Config) -> None:
            """Take the run's config."""

        def _split_scope(self, nodeid: str) -> str:
            return nodeid

else:
    from xdist.scheduler import LoadScopeScheduling

REPO_ROOT = postgres_shards.REPO_ROOT
WEIGHTS_FILE = "scripts/django_shard_weights.json"
#: Modules outside the live suites whose tests share no set-up, so any worker can run any of them.
SEPARABLE_MODULES = frozenset(
    {
        "examples/fakeshop/tests/test_inspect_django_type.py",
        "tests/test_check_type_suppressions.py",
        "tests/test_fleet_sync.py",
        "tests/test_work.py",
        "tests/test_workspace.py",
    },
)
#: Worker seconds from which a separable module is dealt out over every shard.
SPREAD_SECONDS = 30.0
#: The fixtures of the live tests that replace the project schema.
_SCHEMA_REPLACING_FIXTURES = frozenset({"private_registry", "project_schema_override"})
_SHARD = re.compile(r"([1-9]\d*)-of-([1-9]\d*)")


def parse_shard(text: str) -> tuple[int, int]:
    """Return the zero-based index and the count ``text`` (``2-of-9``) names."""
    match = _SHARD.fullmatch(text)
    if match is None or int(match[1]) > int(match[2]):
        message = f"{text!r} is no shard; write the second of nine as 2-of-9"
        raise pytest.UsageError(message)
    return int(match[1]) - 1, int(match[2])


def module_of(nodeid: str) -> str:
    """Return the repo-relative module path a node id starts with."""
    return nodeid.partition("::")[0]


def is_separable(module: str) -> bool:
    """Whether the tests of ``module`` may run on different workers."""
    return module.startswith(f"{postgres_shards.LIVE_ROOT}/") or module in SEPARABLE_MODULES


@cache
def _weights() -> dict[str, float]:
    return postgres_shards.load_weights(REPO_ROOT, WEIGHTS_FILE)


def is_spread(module: str, weights: dict[str, float]) -> bool:
    """Whether the tests of ``module`` are dealt out over every shard."""
    return is_separable(module) and weights.get(module, 0.0) >= SPREAD_SECONDS


def shard_of_module(module: str, weights: dict[str, float], count: int) -> int | None:
    """Return the shard that holds all of ``module``, or ``None`` when its tests are dealt out."""
    if is_spread(module, weights):
        return None
    if module not in weights:
        return zlib.crc32(module.encode()) % count
    whole = [name for name in weights if not is_spread(name, weights)]
    bins = postgres_shards.split(whole, weights, count)
    return next(index for index, modules in enumerate(bins) if module in modules)


@cache
def _shard_of_module(module: str, count: int) -> int | None:
    return shard_of_module(module, _weights(), count)


def deal(nodeids: Iterable[str], count: int) -> dict[str, int]:
    """Deal the tests of one spread module out over ``count`` shards, whatever order they come in.

    Neighbours in node id order, the cases of one test among them, go to different shards. Each
    module starts at a shard of its own, so the remainders do not pile up on the first.
    """
    ordered = sorted(set(nodeids))
    start = zlib.crc32(module_of(ordered[0]).encode()) if ordered else 0
    return {nodeid: (start + rank) % count for rank, nodeid in enumerate(ordered)}


def _chosen(config: pytest.Config) -> tuple[int, int] | None:
    text: object = config.getoption("--shard")
    return parse_shard(text) if isinstance(text, str) else None


def pytest_addoption(parser: pytest.Parser) -> None:
    """Add ``--shard``."""
    parser.addoption("--shard", metavar="I-of-N", help="run the I-th of N shards of the suite")


def pytest_configure(config: pytest.Config) -> None:
    """Refuse ``--shard`` off GitHub Actions, and a malformed one, before collection starts."""
    if _chosen(config) is not None and os.environ.get("GITHUB_ACTIONS") != "true":
        message = "--shard runs on GitHub Actions only; name the tests to run here instead"
        raise pytest.UsageError(message)


def pytest_ignore_collect(collection_path: Path, config: pytest.Config) -> bool | None:
    """Skip a module that another shard holds whole, without importing it."""
    chosen = _chosen(config)
    if chosen is None or collection_path.suffix != ".py" or collection_path.name == "__init__.py":
        return None
    index, count = chosen
    module = collection_path.relative_to(config.rootpath).as_posix()
    return True if _shard_of_module(module, count) not in {None, index} else None


def _running_order(item: pytest.Item) -> tuple[int, float]:
    """Sort key: whole modules, heaviest first, then schema-replacing tests, then the readers."""
    module = module_of(item.nodeid)
    if not is_separable(module):
        return 0, -_weights().get(module, 0.0)
    replaces = isinstance(item, pytest.Function) and not _SCHEMA_REPLACING_FIXTURES.isdisjoint(
        item.fixturenames,
    )
    return (1 if replaces else 2), 0.0


@pytest.hookimpl(trylast=True)
def pytest_collection_modifyitems(config: pytest.Config, items: list[pytest.Item]) -> None:
    """Drop the tests other shards hold and put the rest in running order."""
    chosen = _chosen(config)
    if chosen is None:
        return
    index, count = chosen
    spread: dict[str, list[str]] = {}
    for item in items:
        module = module_of(item.nodeid)
        if _shard_of_module(module, count) is None:
            spread.setdefault(module, []).append(item.nodeid)
    dealt = {
        nodeid: shard
        for nodeids in spread.values()
        for nodeid, shard in deal(nodeids, count).items()
    }
    mine = [item for item in items if dealt.get(item.nodeid, index) == index]
    dropped = [item for item in items if dealt.get(item.nodeid, index) != index]
    if not config.pluginmanager.hasplugin("randomly"):
        mine.sort(key=_running_order)
    config.hook.pytest_deselected(items=dropped)
    items[:] = mine


class ShardScheduling(LoadScopeScheduling):
    """``loadscope``, but a test that can run apart from its module is a unit of its own."""

    @override
    def _split_scope(self, nodeid: str) -> str:
        return nodeid if is_separable(module_of(nodeid)) else super()._split_scope(nodeid)


@pytest.hookimpl(optionalhook=True)
def pytest_xdist_make_scheduler(config: pytest.Config) -> ShardScheduling | None:
    """Schedule a shard with ``ShardScheduling``, in the order its workers collected it."""
    if _chosen(config) is None:
        return None
    config.option.loadscopereorder = False
    return ShardScheduling(config)


class _Args(argparse.Namespace):
    """The parsed command line."""

    logs: list[Path]


def refresh(root: Path, log_paths: Sequence[Path]) -> None:
    """Rewrite the weights file from ``log_paths``, the logs of every shard of one matrix node."""
    measured = postgres_shards.log_weights(
        path.read_text(encoding="utf-8", errors="replace") for path in log_paths
    )
    weights = {module: round(seconds) for module, seconds in measured.items() if seconds >= 1}
    text = json.dumps(dict(sorted(weights.items())), indent=2) + "\n"
    _ = (root / WEIGHTS_FILE).write_text(text, encoding="utf-8")


def main(argv: Sequence[str] | None = None) -> int:
    """Run the command line."""
    parser = argparse.ArgumentParser(description="Weigh the shards of django.yml's test job.")
    commands = parser.add_subparsers(required=True)
    refresh_parser = commands.add_parser("refresh", help="rewrite the weights from job logs")
    _ = refresh_parser.add_argument("logs", nargs="+", type=Path)
    try:
        refresh(REPO_ROOT, parser.parse_args(argv, namespace=_Args()).logs)
    except postgres_shards.ShardError as error:
        print(f"django_shards: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

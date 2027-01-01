"""Script tests for ``scripts/django_shards.py``, the shard assignment of ``django.yml``.

A test that no shard holds would stop running without a word, so these keep the assignment
exact: the shards of a real pytest run hold every test once, whatever order they collect in; the
workflow's jobs name every shard of one count; and only modules whose tests share no set-up are
dealt out. A live ``/graphql/`` request has no wire shape for a CI shard assignment, so no row
can move to ``examples/fakeshop/test_query/``.
"""

import ast
import os
import re
import subprocess
import sys
from collections import Counter
from pathlib import Path

import pytest

from scripts import django_shards, postgres_shards
from tests._idioms import json_at, json_list, json_loads
from tests._workflows import WORKFLOW_DIR, job_steps, load_workflow, step_script, workflow_jobs

LIVE = postgres_shards.LIVE_ROOT
#: One heavy live module, one light one, and package modules of which two are weighed.
_WEIGHTS = {f"{LIVE}/test_heavy.py": 900.0, "tests/test_a.py": 50.0, "tests/test_b.py": 20.0}


def test_a_module_is_dealt_out_only_when_it_is_separable_and_heavy() -> None:
    """The heavy live module spreads; a heavy package module stays whole, and so does a light one."""
    shards = {
        module: django_shards.shard_of_module(module, _WEIGHTS, 2)
        for module in (*_WEIGHTS, f"{LIVE}/test_new.py")
    }

    assert shards[f"{LIVE}/test_heavy.py"] is None
    assert [shards["tests/test_a.py"], shards["tests/test_b.py"]] == [0, 1]
    assert shards[f"{LIVE}/test_new.py"] in {0, 1}


@pytest.mark.parametrize("count", [1, 3, 9])
def test_dealing_a_module_out_is_even_and_ignores_the_order_it_was_collected_in(
    count: int,
) -> None:
    """A shuffled shard deals the same hand, and no shard holds two tests more than another."""
    nodeids = [f"{LIVE}/test_heavy.py::test_x[{case}]" for case in range(40)]

    dealt = django_shards.deal(nodeids, count)

    assert dealt == django_shards.deal(reversed(nodeids), count)
    sizes = Counter(dealt.values())
    assert set(sizes) == set(range(count))
    assert max(sizes.values()) - min(sizes.values()) <= 1


@pytest.mark.parametrize(
    "text",
    [
        "0-of-3",
        "4-of-3",
        "1/3",
        "1-of-0",
        "",
        "1-of-3 ",
    ],
)
def test_a_malformed_shard_is_refused(text: str) -> None:
    """A shard number past the count would run nothing and pass."""
    with pytest.raises(pytest.UsageError, match="is no shard"):
        _ = django_shards.parse_shard(text)


def _shard_lists(job: dict[object, object]) -> list[list[object]]:
    """The shard lists of a job's matrix: the YAML list itself, or each ``fromJSON`` one."""
    shard = json_at(job, "strategy", "matrix", "shard")
    if isinstance(shard, str):
        texts: list[str] = re.findall(r"fromJSON\('(\[.*?\])'\)", shard)
        return [json_list(json_loads(text)) for text in texts]
    return [json_list(shard)]


@pytest.mark.parametrize(("name", "lists"), [("test", 2), ("shuffled", 1)])
def test_the_workflow_runs_every_shard_of_one_count(name: str, lists: int) -> None:
    """A shard left out of the matrix would leave its tests unrun."""
    job = workflow_jobs(load_workflow(WORKFLOW_DIR / "django.yml"))[name]
    found = _shard_lists(job)

    assert len(found) == lists
    assert found == [
        [f"{index}-of-{len(shards)}" for index in range(1, len(shards) + 1)] for shards in found
    ]
    runs = [
        step
        for step in job_steps(job)
        if '-p scripts.django_shards --shard "$SHARD"' in step_script(step)
    ]
    assert [json_at(step, "env", "SHARD") for step in runs] == ["${{ matrix.shard }}"]


def _has_a_wide_scope(node: ast.FunctionDef | ast.AsyncFunctionDef) -> bool:
    """Whether ``node`` is a fixture that outlives one test."""
    return any(
        keyword.arg == "scope" and ast.literal_eval(keyword.value) != "function"
        for decorator in node.decorator_list
        if isinstance(decorator, ast.Call)
        for keyword in decorator.keywords
    )


def test_the_separable_modules_share_no_set_up_wider_than_one_test() -> None:
    """A fixture or ``setUpClass`` that several tests share would run once per worker.

    ``routed_refetch_model`` may: it declares a model and holds no state.
    """
    live = sorted((django_shards.REPO_ROOT / LIVE).glob("test_*.py"))
    named = [django_shards.REPO_ROOT / name for name in sorted(django_shards.SEPARABLE_MODULES)]
    shared = {
        "setUpClass",
        "setUpTestData",
        "setup_class",
        "setup_module",
    }
    found = [
        f"{path.name}::{node.name}"
        for path in (*live, *named)
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8")))
        if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef)
        and (node.name in shared or _has_a_wide_scope(node))
    ]

    assert live
    assert found == ["test_node_refetch_api.py::routed_refetch_model"]


def _run(root: Path, *arguments: str, on_github: str = "true") -> subprocess.CompletedProcess[str]:
    """Run pytest with the plugin over ``root``, as a GitHub Actions job unless told otherwise."""
    dropped = ("PYTEST", "COV", "DJANGO_SETTINGS")
    env = {key: value for key, value in os.environ.items() if not key.startswith(dropped)}
    env |= {"PYTHONPATH": str(django_shards.REPO_ROOT), "GITHUB_ACTIONS": on_github}
    plugins = (
        "-p",
        "scripts.django_shards",
        "-p",
        "no:cacheprovider",
        "-p",
        "no:django",
    )
    return subprocess.run(
        [
            sys.executable,
            "-m",
            "pytest",
            *plugins,
            "-v",
            *arguments,
        ],
        cwd=root,
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )


def _passed(root: Path, *arguments: str) -> list[str]:
    """The node ids a passing run of ``root`` prints."""
    result = _run(root, *arguments)
    assert result.returncode == 0, result.stdout + result.stderr
    passed: list[str] = re.findall(r"(?:PASSED (?=\S+::))?(\S+::\S+)(?: PASSED)?", result.stdout)
    return sorted(set(passed))


def test_a_shard_is_refused_off_github_actions(tmp_path: Path) -> None:
    """The refusal comes before any test is collected."""
    result = _run(tmp_path, "--shard", "1-of-3", on_github="")

    assert result.returncode == pytest.ExitCode.USAGE_ERROR
    assert "--shard runs on GitHub Actions only" in result.stderr


@pytest.mark.parametrize("workers", ["0", "2"])
def test_the_shards_of_a_real_run_hold_every_test_exactly_once(
    tmp_path: Path,
    workers: str,
) -> None:
    """Three shards of a small tree, on one process and under xdist, add up to the whole run.

    ``test_library_api.py`` carries its real weight, so its cases are dealt out; the others are
    in no weights file and go whole to the shard their path hashes to.
    """
    _ = (tmp_path / "pytest.ini").write_text("[pytest]\n", encoding="utf-8")
    cases = "import pytest\n@pytest.mark.parametrize('n', range(7))\ndef test_case(n): pass\n"
    for module in (f"{LIVE}/test_library_api.py", f"{LIVE}/test_new.py", "tests/test_other.py"):
        path = tmp_path / module
        path.parent.mkdir(parents=True, exist_ok=True)
        _ = path.write_text(cases, encoding="utf-8")

    whole = _passed(tmp_path, "-n0")
    shards = [_passed(tmp_path, "-n", workers, "--shard", f"{index}-of-3") for index in (1, 2, 3)]

    assert len(whole) == 21
    assert sorted(nodeid for shard in shards for nodeid in shard) == whole
    assert all(any("test_library_api" in nodeid for nodeid in shard) for shard in shards)


def test_a_shard_hands_out_whole_modules_whole_and_live_tests_one_by_one(tmp_path: Path) -> None:
    """Order and workers of one shard: the package module, then the live tests.

    The package module stays on one worker, whose registry its fixtures own. Of the live module's
    tests the one that replaces the project schema goes first, and each goes to any worker.
    """
    _ = (tmp_path / "pytest.ini").write_text("[pytest]\n", encoding="utf-8")
    cases = "@pytest.mark.parametrize('n', range(6))\ndef test_case(n): pass\n"
    package = tmp_path / "tests/test_other.py"
    live = tmp_path / LIVE / "test_new.py"
    replacing = (
        "@pytest.fixture\ndef private_registry(): pass\ndef test_private(private_registry): pass\n"
    )
    for path, rest in ((package, ""), (live, replacing)):
        path.parent.mkdir(parents=True)
        _ = path.write_text(f"import pytest\n{cases}{rest}", encoding="utf-8")

    shard = ("--shard", "1-of-1")
    alone = _run(tmp_path, *shard, "-n0").stdout
    order: list[tuple[str, str]] = re.findall(r"(\w+)\.py::(\w+)\S* PASSED", alone)
    workers = {
        path: len({*re.findall(r"\[(gw\d)\]", _run(tmp_path, *shard, "-n2", path).stdout)})
        for path in ("tests", LIVE)
    }

    assert order == [
        *[("test_other", "test_case")] * 6,
        ("test_new", "test_private"),
        *[("test_new", "test_case")] * 6,
    ]
    assert workers == {"tests": 1, LIVE: 2}


def test_refresh_adds_up_the_shards_and_refuses_an_unfinished_log(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A dealt-out module's weight is its time in every shard; a cut-off log changes nothing."""
    monkeypatch.setattr(django_shards, "REPO_ROOT", tmp_path)
    weights = tmp_path / django_shards.WEIGHTS_FILE
    weights.parent.mkdir()
    lines = (
        "job\tRun Tests\t2026-01-01T00:00:10.0000000Z 1 workers [2 items]\n"
        "job\tRun Tests\t2026-01-01T00:00:40.0000000Z [gw0] [ 50%] PASSED x/test_a.py\n"
        "job\tRun Tests\t2026-01-01T00:00:40.2000000Z [gw0] [100%] PASSED x/test_b.py\n"
    )
    log = tmp_path / "job.log"
    _ = log.write_text(
        f"{lines}job\tRun Tests\t2026-01-01T00:00:41.0000000Z === 2 passed in 41.00s ===\n",
        encoding="utf-8",
    )
    cut = tmp_path / "cut.log"
    _ = cut.write_text(lines, encoding="utf-8")

    assert django_shards.main(["refresh", str(log), str(log)]) == 0
    assert weights.read_text(encoding="utf-8") == '{\n  "x/test_a.py": 60\n}\n'
    assert django_shards.main(["refresh", str(log), str(cut)]) == 1
    assert "ends before pytest's summary line" in capsys.readouterr().err
    assert weights.read_text(encoding="utf-8") == '{\n  "x/test_a.py": 60\n}\n'

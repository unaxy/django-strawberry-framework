"""Governance tests for CI workflows, Dependabot, install floors and first-party source.

Repo tooling: these rows pin YAML under ``.github/workflows/``, Dependabot
ecosystems, the pre-commit hooks that audit workflows and re-run ruff over the
whole tree, install-floor constants against ``pyproject.toml``, ``[tool.ruff]``'s
exclusions binding a path named to ``ruff format``, and the rules of
``scripts/check_source_rules.py``. That script reads the live tree, as a
pre-commit hook and a CI lint step; the rows here are its controls: a planted
shape for every form a rule refuses, and the permitted forms it must leave alone,
since a sweep that stopped matching reads exactly like a clean tree. A live
``/graphql/`` request has no wire shape for any of them, so no row can move to
``examples/fakeshop/test_query/``.

Coverage note: the assertions target YAML under ``.github/`` and the text of
first-party ``.py`` files, not ``django_strawberry_framework``'s runtime
behavior, so this module adds no package coverage surface.
"""

import gc
import os
import re
import shlex
import shutil
import subprocess
import sys
import sysconfig
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest
import tomli
import yaml

import django_strawberry_framework
from django_strawberry_framework.utils import imports
from django_strawberry_framework.utils.typing import object_result
from scripts import check_source_rules as rules
from scripts.check_trailing_commas import ruff_excluded_names
from scripts.workspace import FLOOR_PACKAGES, LINT_COMMANDS, SOFT_FLOOR_PACKAGES
from tests._idioms import is_object_dict, json_at, json_list, module_binding
from tests._workflows import (
    UV_PROJECT_EDITS,
    UV_RELOCKING,
    UV_RUN_VALUED,
    UV_VALUED_GLOBALS,
    UV_VERSION,
    WORKFLOW_DIR,
    YAMLMapping,
    at_floor,
    job_segments,
    job_steps,
    load_workflow,
    matrix_node_lists,
    parse_workflow,
    shell_commands,
    shell_segments,
    skip_options,
    step_script,
    uv_command,
    workflow_jobs,
    yaml_mapping,
)

REPO_ROOT = Path(__file__).resolve().parent.parent

# A reviewed, immutable pin is a full 40-character commit SHA. A tag -- ``@v6``,
# ``@v6.1.0``, ``@main`` -- is mutable by definition, so the action's contents can
# change under a pin that still reads the same.
FULL_SHA = re.compile(r"^[0-9a-f]{40}$")
IMAGE_REFERENCE = re.compile(
    r"\b(?:postgres|ghcr\.io/[\w./-]+)(:[\w.-]+|@sha256:[0-9a-f]{64})"
    r"|\b(?:image|container):\s*[\"']?(?:(?:[\w.-]+/)*postgres|ghcr\.io/[\w./-]+)[\"']?\s*$",
    re.MULTILINE,
)

# Local composite actions (``./.github/actions/...``) are part of this repository
# and therefore already covered by the commit under review.
LOCAL_ACTION_PREFIX = "./"


def _workflow_paths() -> list[Path]:
    paths = sorted(WORKFLOW_DIR.glob("*.yml")) + sorted(WORKFLOW_DIR.glob("*.yaml"))
    assert paths, f"no workflow files found under {WORKFLOW_DIR}"
    return paths


WORKFLOW_PATHS = _workflow_paths()
WORKFLOW_IDS = [path.name for path in WORKFLOW_PATHS]


@pytest.mark.parametrize("path", WORKFLOW_PATHS, ids=WORKFLOW_IDS)
def test_workflow_parses(path: Path) -> None:
    """Every workflow is loadable YAML with at least one job."""
    workflow = load_workflow(path)
    assert workflow_jobs(workflow), f"{path.name}: declares no jobs"


@pytest.mark.parametrize("path", WORKFLOW_PATHS, ids=WORKFLOW_IDS)
def test_workflow_declares_top_level_read_only_permissions(path: Path) -> None:
    """Each workflow pins a read-only default GITHUB_TOKEN scope.

    Without an explicit block the token inherits the repository default, which
    may be write-all. Declaring ``contents: read`` at the top level makes any
    wider grant an explicit, reviewable job-level override.
    """
    workflow = load_workflow(path)
    permissions = workflow.get("permissions")
    assert permissions == {"contents": "read"}, (
        f"{path.name}: top-level permissions must be exactly "
        f"{{'contents': 'read'}}, got {permissions!r}"
    )


def _job_grants(path: Path) -> dict[tuple[str, object], object]:
    """Every job-level ``permissions`` value of a workflow, whatever its shape."""
    return {
        (path.name, name): job["permissions"]
        for name, job in workflow_jobs(load_workflow(path)).items()
        if "permissions" in job
    }


def test_the_job_level_grants_are_exactly_the_two_the_deployments_need() -> None:
    """No job is granted more than the workflow's read-only token except the two that publish.

    Nothing in this repository's CI pushes commits, tags or releases, so any other
    grant (``contents: write``, ``packages: write``, the string ``write-all``) is
    unused authority handed to every step in the job, third-party actions and the
    dependency tree they install included.
    """
    grants = {job: value for path in WORKFLOW_PATHS for job, value in _job_grants(path).items()}
    assert grants == {
        ("kanban-pages.yml", "deploy"): {
            "contents": "read",
            "id-token": "write",
            "pages": "write",
        },
        ("publish.yml", "publish"): {"id-token": "write"},
    }


@pytest.mark.parametrize("path", WORKFLOW_PATHS, ids=WORKFLOW_IDS)
def test_every_job_declares_a_timeout(path: Path) -> None:
    """Every job bounds its own wall-clock time.

    Each job here either installs dependencies from the network or runs the test
    suite. Without ``timeout-minutes`` a hung download or a deadlocked test holds
    a runner for GitHub's six-hour default.
    """
    workflow = load_workflow(path)
    # A reusable-workflow call (``uses``) cannot set timeout-minutes; the timeout
    # belongs to the jobs inside the called workflow.
    unbounded = {
        name: job.get("timeout-minutes")
        for name, job in workflow_jobs(workflow).items()
        if "uses" not in job
        and not (isinstance(timeout := job.get("timeout-minutes"), int) and timeout > 0)
    }
    assert unbounded == {}, f"{path.name}: jobs without a positive timeout-minutes: {unbounded!r}"


@pytest.mark.parametrize("path", WORKFLOW_PATHS, ids=WORKFLOW_IDS)
def test_every_job_declares_a_runner(path: Path) -> None:
    """Every job says what it runs on, so the whole file stays schedulable.

    ``runs-on`` is required. Omitting it does not fail the one job: GitHub
    refuses to parse the workflow, so a push that should have run reports an
    invalid-file error and nothing runs at all. The timeout pin on the same job
    cannot see this: a job that lost ``runs-on`` while keeping
    ``timeout-minutes`` still satisfies that row.
    """
    workflow = load_workflow(path)
    # A reusable-workflow call (``uses``) names no runner; the called workflow's
    # own jobs declare theirs, exactly as they declare their timeouts.
    unscheduled = {
        name: job.get("runs-on")
        for name, job in workflow_jobs(workflow).items()
        if "uses" not in job and not job.get("runs-on")
    }
    assert unscheduled == {}, f"{path.name}: jobs declaring no runs-on: {unscheduled!r}"


@pytest.mark.parametrize("path", WORKFLOW_PATHS, ids=WORKFLOW_IDS)
def test_every_external_action_is_pinned_to_a_full_commit_sha(path: Path) -> None:
    """Third-party and first-party actions alike are pinned by commit SHA.

    ``actions/checkout@v6`` re-resolves on every run, so the code executing in
    CI is whatever the tag points at today. A full-SHA pin is the only immutable
    reference GitHub offers.
    """
    workflow = load_workflow(path)
    unpinned = [
        (name, index, uses)
        for name, job in workflow_jobs(workflow).items()
        for index, step in enumerate(job_steps(job))
        if (uses := step.get("uses"))
        and not (
            isinstance(uses, str)
            and (
                uses.startswith(LOCAL_ACTION_PREFIX)
                or FULL_SHA.match(uses.partition("@")[2]) is not None
            )
        )
    ]
    assert unpinned == [], (
        f"{path.name}: (job, step, uses) {unpinned!r} pin no full commit SHA; use a full "
        "40-character commit SHA with a trailing '# vX.Y.Z' comment"
    )


@pytest.mark.parametrize("path", WORKFLOW_PATHS, ids=WORKFLOW_IDS)
def test_pinned_actions_keep_a_readable_version_comment(path: Path) -> None:
    """A SHA pin carries a ``# vX.Y.Z`` comment so a reader can tell what it is.

    Asserted against the raw text, because YAML parsing discards comments.
    """
    values = [
        line.strip().partition("uses:")[2].strip()
        for line in path.read_text(encoding="utf-8").splitlines()
        if line.strip().startswith(("- uses:", "uses:"))
    ]
    uncommented = [
        value
        for value in values
        if not value.startswith(LOCAL_ACTION_PREFIX)
        and (reference := value.partition("@")[2])
        and FULL_SHA.match(reference.split()[0].strip('"'))
        and "#" not in value
    ]
    assert uncommented == [], f"{path.name}: SHA-pinned {uncommented!r} carry no version comment"


@pytest.mark.parametrize("path", WORKFLOW_PATHS, ids=WORKFLOW_IDS)
def test_checkout_steps_do_not_persist_credentials(path: Path) -> None:
    """No checkout persists its credential into ``.git/config``.

    ``actions/checkout`` writes an extraheader credential by default, leaving a
    usable token in the workspace for every later step. No job here pushes, so
    the credential has no consumer and only widens the blast radius of a
    compromised dependency.
    """
    workflow = load_workflow(path)
    persisting = [
        (name, index)
        for name, job in workflow_jobs(workflow).items()
        for index, step in enumerate(job_steps(job))
        if not isinstance(uses := step.get("uses") or "", str)
        or (
            uses.startswith("actions/checkout@")
            and yaml_mapping(step.get("with")).get("persist-credentials") is not False
        )
    ]
    assert persisting == [], (
        f"{path.name}: (job, step) {persisting!r} name no string 'uses' or check out "
        "without 'persist-credentials: false'"
    )


def _image_references(workflow: str) -> list[re.Match[str]]:
    executable = "\n".join(line.split("#", 1)[0] for line in workflow.splitlines())
    return list(IMAGE_REFERENCE.finditer(executable))


def _unpinned_images(workflow: str) -> list[str]:
    return [
        match.group(0).strip()
        for match in _image_references(workflow)
        if not (match.group(1) or "").startswith("@sha256:")
    ]


def test_workflow_container_images_are_present() -> None:
    """At least one workflow file contains a container image reference."""
    texts = [path.read_text(encoding="utf-8") for path in WORKFLOW_PATHS]
    assert any(_image_references(text) for text in texts)


@pytest.mark.parametrize("path", WORKFLOW_PATHS, ids=WORKFLOW_IDS)
def test_container_images_are_pinned_by_digest(path: Path) -> None:
    """Every ``postgres`` or ``ghcr.io`` image started by a workflow is digest-pinned.

    A ``postgres:16`` tag is rebuilt upstream and silently becomes a different
    image; only a ``@sha256:`` digest names one reviewed image. Matched over the
    workflow text -- images appear in ``run:`` scripts and ``services:`` blocks
    alike -- with comments stripped first, so prose naming a tag is not mistaken
    for a reference that actually starts a container.
    """
    unpinned = _unpinned_images(path.read_text(encoding="utf-8"))
    assert unpinned == [], f"{path.name}: images {unpinned!r} are not pinned by @sha256:"


@pytest.mark.parametrize(
    "line",
    [
        "image: postgres",
        "image: 'docker.io/library/postgres'",
        "container: ghcr.io/a/b",
        "image: postgres:16",
        "run: docker run ghcr.io/a/b:latest",
    ],
)
def test_an_image_without_a_digest_is_unpinned(line: str) -> None:
    """A name with no tag is ``latest``, as mutable as a tag."""
    assert len(_unpinned_images(f"services:\n  db:\n    {line}  # the database\n")) == 1


def test_dependabot_covers_python_and_github_actions() -> None:
    """Dependabot keeps both the Python resolution and the action SHAs current.

    The ``github-actions`` entry is what stops full-SHA pins from going stale:
    an immutable pin never picks up an upstream fix on its own.
    """
    dependabot = REPO_ROOT / ".github" / "dependabot.yml"
    config = object_result(yaml.safe_load, dependabot.read_text(encoding="utf-8"))
    ecosystems = {json_at(entry, "package-ecosystem") for entry in json_list(config, "updates")}
    assert {"uv", "github-actions"} <= ecosystems, (
        f"dependabot.yml must cover the 'uv' and 'github-actions' ecosystems, got {ecosystems}"
    )


def test_dependency_audit_workflow_runs_on_every_resolution_change_and_a_schedule() -> None:
    """The audit is both diff-triggered and clock-triggered.

    A diff-only audit cannot see a vulnerability published against a dependency
    that is already locked; a schedule-only audit lets one merge first. A change
    reaches ``main`` by pull request or by a direct push, so both audit it.
    """
    workflow = load_workflow(WORKFLOW_DIR / "dependency-audit.yml")
    triggers = yaml_mapping(workflow[True] if True in workflow else workflow["on"])
    resolution_change = {
        "branches": ["main"],
        "paths": [
            ".github/workflows/dependency-audit.yml",
            "osv-scanner.toml",
            "pyproject.toml",
            "uv.lock",
        ],
    }
    assert triggers["pull_request"] == resolution_change
    assert triggers["push"] == resolution_change
    assert triggers.get("schedule"), "dependency audit must run on a schedule"


@pytest.mark.parametrize("name", ["django.yml", "postgres.yml"])
def test_vendor_and_full_matrix_tiers_run_on_a_schedule(name: str) -> None:
    """The full Django matrix and the Postgres tier also run weekly with no commit.

    Every run installs the newest Django patch release, so upstream drift can
    break either tier while the repository stays still.
    """
    workflow = load_workflow(WORKFLOW_DIR / name)
    triggers = yaml_mapping(workflow[True] if True in workflow else workflow["on"])
    assert triggers.get("schedule"), f"{name} must run on a schedule"


def test_the_scheduled_django_run_selects_the_full_matrix() -> None:
    """A scheduled Django CI run takes the dispatch matrix, not the two push cells."""
    jobs = workflow_jobs(load_workflow(WORKFLOW_DIR / "django.yml"))
    include = json_at(jobs, "test", "strategy", "matrix", "include")
    assert "github.event_name == 'schedule'" in str(include)


def _environment_name(job: YAMLMapping) -> object:
    """Return a job's environment name, from the bare or the mapping spelling."""
    environment = job.get("environment")
    return yaml_mapping(environment).get("name") if is_object_dict(environment) else environment


def test_publish_workflow_keeps_the_trusted_publisher_binding() -> None:
    """``publish.yml`` publishes on a version tag from the ``pypi`` environment.

    PyPI's trusted publisher names this file and this environment, so either
    rename silently breaks the next release. The upload stays the one job here
    holding ``id-token: write`` (the token PyPI exchanges for an upload
    credential), behind the build that checked the tag against ``__version__``.
    """
    workflow = load_workflow(WORKFLOW_DIR / "publish.yml")
    triggers = yaml_mapping(workflow[True] if True in workflow else workflow["on"])
    assert set(triggers) == {"push"}, f"publish.yml must run on tag pushes only, got {triggers}"
    assert yaml_mapping(triggers["push"]).get("tags") == ["v*"], "publish.yml must run on v* tags"
    minting = {
        name: job
        for name, job in workflow_jobs(workflow).items()
        if yaml_mapping(job.get("permissions")).get("id-token") == "write"
    }
    assert list(minting) == ["publish"], f"exactly one job mints the token, got {list(minting)}"
    publish = minting["publish"]
    assert _environment_name(publish) == "pypi"
    assert publish.get("needs") == "build"
    actions = [step.get("uses") or "" for step in job_steps(publish)]
    assert any(str(uses).startswith("pypa/gh-action-pypi-publish@") for uses in actions)


# ---------------------------------------------------------------------------
# Controls for ``scripts/check_source_rules.py``: a sweep that stopped matching
# reads exactly like a clean tree, so each form it refuses or leaves alone is planted.
# ---------------------------------------------------------------------------

#: The two spellings of a staged anchor's opening, assembled so this module holds no anchor.
_ANCHOR, _LOWER_ANCHOR = "TODO(" + "spec-", "todo(" + "spec-"
_OPTIMIZER = rules.OPTIMIZER
#: Each phrase the provenance rule refuses, separated by ``|``.
_PHRASES = (
    "pre-fix|post fix|before the fix|after the fix|formerly|PREVIOUSLY|historically|used to"
    "|exactly as before|the hardening pass|(hardened)|(hardening)|task report|finding-"
    "|the old implementation|the previous implementation|the original implementation"
    "|as of 0.0.|pre-0.0.|pre-033|pre-1.0|back-compat|backwards compatibility"
    "|independently grew|grew separately|byte-unchanged|moved verbatim|net-new|now-fixed"
)
#: Each way an ordinal of a Decision's inner list stands after or before its Decision.
_DECISION_ORDINALS = (
    *(
        f"Decision 8{between}step 3"
        for between in (
            ", ",
            ": ",
            "; ",
            " / ",
            " (",
            " - ",
            " -- ",
            " --- ",
            "\n# ",
            " --\n# ",
            "`` ",
            "** ",
            " ``",
            ", **",
            " / 10 ",
            " and 9 ",
        )
    ),
    *(
        f"step 3{between}Decision 8"
        for between in (
            " of spec-027 ",
            "`` of the ``",
            " in **",
            " under spec-027 ``",
            " from ",
            " per\n# spec-027 ",
        )
    ),
)


def _refused(where: str, matches: str) -> list[str]:
    """Return a finding ``where: match`` for each of the ``|``-separated ``matches``."""
    return sorted(f"{where}: {match!r}" for match in matches.split("|"))


def _planted(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    body: str,
    name: str = "planted.py",
) -> list[str]:
    """Return what every source rule reports for ``body``, as ``line: [rule] detail``."""
    cards = {"028": "DONE-028-0.0.8", "029": "TODO-ALPHA-029-0.0.9", "999": "TODO-ALPHA-999-9.0.0"}
    monkeypatch.setattr(rules, "REPO_ROOT", tmp_path)
    monkeypatch.setattr(rules, "LIVE_TIER", tmp_path)
    monkeypatch.setattr(rules, "PACKAGE", tmp_path / "package")
    monkeypatch.setattr(rules, "board_cards", lambda: cards)
    planted = tmp_path / name
    planted.parent.mkdir(exist_ok=True)
    planted.write_text(body, encoding="utf-8")
    return [line.removeprefix(f"{name}:") for _, line in rules.check_file(planted)]


@pytest.mark.parametrize(
    ("body", "expected"),
    [
        # optimizer-extensions
        pytest.param(
            f"extensions = [Debug, {_OPTIMIZER}]\n",
            [f"1: [optimizer-extensions] bare class in a sequence: {_OPTIMIZER}"],
            id="bare-class-in-a-list",
        ),
        pytest.param(
            f"def f() -> tuple[int, {_OPTIMIZER}]:\n    return (dsf.{_OPTIMIZER},)\n",
            [f"2: [optimizer-extensions] bare class in a sequence: dsf.{_OPTIMIZER}"],
            id="dotted-class-in-a-tuple-beside-a-type-argument",
        ),
        pytest.param(
            f"from dsf import {_OPTIMIZER} as Opt\nextensions = [Opt, lambda: Opt()]\n",
            [
                "2: [optimizer-extensions] bare class in a sequence: Opt",
                "2: [optimizer-extensions] constructing lambda: Opt()",
            ],
            id="import-alias-bare-and-in-a-lambda",
        ),
        pytest.param(
            f"extensions = [lambda: dsf.My{_OPTIMIZER}(strict=1)] if on else []\n",
            [
                f"1: [optimizer-extensions] constructing lambda: dsf.My{_OPTIMIZER}(strict=1)",
            ],
            id="dotted-lambda-in-a-conditional",
        ),
        # staged-anchor
        pytest.param(
            f"# {_ANCHOR}028): x\n# {_LOWER_ANCHOR}028 slice 1): x\n",
            [
                f"1: [staged-anchor] {_ANCHOR}028): card DONE-028-0.0.8 is done",
                f"2: [staged-anchor] {_LOWER_ANCHOR}028 slice 1): card DONE-028-0.0.8 is done",
            ],
            id="anchor-of-a-done-card",
        ),
        pytest.param(
            f"# {_ANCHOR}030 Slice 1): x\n",
            [f"1: [staged-anchor] {_ANCHOR}030 Slice 1): no card 030 is on the board"],
            id="anchor-with-no-card",
        ),
        pytest.param(
            f"# {_ANCHOR}999): x\n",
            [
                (
                    f"1: [staged-anchor] {_ANCHOR}999): no docs/spec-999-*.md or "
                    "docs/SPECS/spec-999-*.md exists"
                ),
            ],
            id="anchor-with-no-spec",
        ),
        # provenance, and what every text rule reads
        *(
            pytest.param(
                f"VALUE = 1\n# it {phrase} x\n",
                _refused("2: [provenance] comment", phrase),
                id=f"provenance-{phrase}",
            )
            for phrase in _PHRASES.split("|")
        ),
        pytest.param(
            "# exactly as\n# before\n",
            _refused("1: [provenance] comment", "exactly as\nbefore"),
            id="provenance-wrapped-comment",
        ),
        pytest.param(
            "def test_used_to_run(): ...\n",
            _refused("1: [provenance] name", "used to"),
            id="provenance-name",
        ),
        pytest.param(
            (
                'class A:\n    """A.\n\n    It is exactly as\n    before.\n    """\n    B = 1\n'
                '    """formerly"""\n    if B:\n        f"""{B} previously"""\n'
            ),
            [
                "4: [provenance] docstring: 'exactly as\\n    before'",
                "8: [provenance] docstring: 'formerly'",
                "10: [provenance] docstring: 'previously'",
            ],
            id="provenance-string-statements",
        ),
        # release
        pytest.param(
            "# since 0.0.9.\n# DONE-033-0.0.9 and TODO-BETA-059-9.0.1\n",
            [
                "1: [release] comment: '0.0.9'",
                "2: [release] comment: 'DONE-033-0.0.9'",
                "2: [release] comment: 'TODO-BETA-059-9.0.1'",
            ],
            id="release-and-card-ids",
        ),
        pytest.param(
            "def test_0_0_9_default(): ...\n",
            _refused("1: [release] name", "0 0 9"),
            id="release-name",
        ),
        # plan-label
        pytest.param(
            "# B1-B8 O6 G3 D17 P1 R12 A12 C3 D-N1 D-P2 AR-H3 AR-M12 `B2` ``AR-H4``\n",
            _refused(
                "1: [plan-label] comment",
                "B1|B8|O6|G3|D17|P1|R12|A12|C3|D-N1|D-P2|AR-H3|AR-M12|B2|AR-H4",
            ),
            id="plan-label-comment",
        ),
        pytest.param(
            "# D-\n# N1 and AR-\n# M6\n",
            ["1: [plan-label] comment: 'D-\\nN1'", "2: [plan-label] comment: 'AR-\\nM6'"],
            id="plan-label-wrapped-at-its-hyphen",
        ),
        pytest.param(
            "def test_o6_d_n1_ar_h3(): ...\n",
            _refused("1: [plan-label] name", "o6|d n1|ar h3"),
            id="plan-label-name",
        ),
        pytest.param(
            "class TestB8Diff: ...\nclass TestDN1Rule: ...\nclass TestARM4Undo: ...\n",
            [
                "1: [plan-label] name: 'B8'",
                "2: [plan-label] name: 'DN1'",
                "3: [plan-label] name: 'ARM4'",
            ],
            id="plan-label-camel-case-class",
        ),
        # spec-ordinal
        pytest.param(
            "# DoD-4, DoD (2), DoD #4, D.o.D. item 5, the `Definition of done` item 4\n",
            _refused(
                "1: [spec-ordinal] comment",
                "DoD-4|DoD (2|DoD #4|D.o.D. item 5|Definition of done` item 4",
            ),
            id="definition-of-done-item",
        ),
        pytest.param(
            "# Goal 4, Goal: 2, Goals item 3, Non-goal 3, slice-1, Slices 1-2, Slice C.3a\n",
            _refused(
                "1: [spec-ordinal] comment",
                "Goal 4|Goal: 2|Goals item 3|Non-goal 3|slice-1|Slices 1|Slice C.3",
            ),
            id="goal-and-slice",
        ),
        pytest.param(
            '"""Per spec-027 Decision 8,\nstep 3 + Definition-of-done\nitem 4."""\n',
            [
                "1: [spec-ordinal] docstring: 'Decision 8,\\nstep 3'",
                "2: [spec-ordinal] docstring: 'Definition-of-done\\nitem 4'",
            ],
            id="ordinals-in-a-wrapped-docstring",
        ),
        pytest.param(
            (
                'def run():\n    """Per spec-027 Decision 8\n    step 3 + Definition-of-done\n'
                '    item 4.\n    """\n'
            ),
            [
                "2: [spec-ordinal] docstring: 'Decision 8\\n    step 3'",
                "3: [spec-ordinal] docstring: 'Definition-of-done\\n    item 4'",
            ],
            id="ordinals-in-an-indented-docstring",
        ),
        pytest.param(
            "def test_dod_4_decision_8_step_3(): ...\n",
            _refused("1: [spec-ordinal] name", "dod 4|decision 8 step 3"),
            id="ordinal-name",
        ),
        pytest.param(
            (
                "# Decision 3 axis 2. Decision 3 Layer-5. Decision 8 rule 4. Decision 6 subpass 4.\n"
                "# Decision 10's reason (a). Decision 4 step f. Decision 6 R1. Decision 2 stages 1\n"
            ),
            [
                "2: [plan-label] comment: 'R1'",
                *_refused(
                    "1: [spec-ordinal] comment",
                    "Decision 3 axis 2|Decision 3 Layer-5|Decision 8 rule 4|Decision 6 subpass 4",
                ),
                '2: [spec-ordinal] comment: "Decision 10\'s reason (a)"',
                *_refused(
                    "2: [spec-ordinal] comment",
                    "Decision 2 stages 1|Decision 4 step f|Decision 6 R1",
                ),
            ],
            id="decision-list-words",
        ),
        pytest.param(
            "# per Decisions 3 and 4 step 2\n",
            _refused("1: [spec-ordinal] comment", "Decisions 3 and 4 step 2"),
            id="ordinal-after-a-list-of-decisions",
        ),
        *(
            pytest.param(
                f"# {ordinal}\n",
                _refused("1: [spec-ordinal] comment", ordinal.replace("\n# ", "\n")),
                id=f"ordinal-{ordinal}",
            )
            for ordinal in _DECISION_ORDINALS
        ),
        pytest.param(
            (
                "# Steps 5-6 of the Decision 7 pipeline. Layers 1 and 2 of the call pipe (Decision 3).\n"
                "# ``step 3`` (``spec-027 Decision 8``) and step 5 (Decision 8; the cap)\n"
            ),
            [
                *_refused(
                    "1: [spec-ordinal] comment",
                    "Steps 5-6 of the Decision 7|Layers 1 and 2 of the call pipe (Decision 3",
                ),
                *_refused(
                    "2: [spec-ordinal] comment",
                    "step 3`` (``spec-027 Decision 8|step 5 (Decision 8",
                ),
            ],
            id="ordinal-before-its-decision",
        ),
        # raw-post
        pytest.param(
            (
                "Client().post(x)\n# raw-envelope exemption:\nclient.generic(x)\n"
                "# raw-envelope exemption: a body\n\nclient.post(x)  # raw-envelope exemption: a body\n"
            ),
            [
                "1: [raw-post] Client().post(",
                "3: [raw-post] client.generic(",
                "6: [raw-post] client.post(",
            ],
            id="raw-post-undeclared",
        ),
        pytest.param(
            "# raw-envelope exemption: a body\nclient = Client()\nclient.post(x)\n",
            ["3: [raw-post] client.post("],
            id="raw-post-below-a-code-line",
        ),
        # branched-claim
        *(
            pytest.param(
                f"class TestA:\n    async def test_a(self):\n        {path}:\n            {claim}\n",
                [f"3: [branched-claim] {kind} in test_a"],
                id=f"{path}: {claim}",
            )
            for path, kind, claim in (
                ("if x", "If", "assert x"),
                ("if x", "If", "return"),
                ("for x in y", "For", "with pytest.raises(E): f()"),
                ("async for x in y", "AsyncFor", "with warns(E): f()"),
                ("while x", "While", "mock.assert_called_once()"),
                ("while x", "While", "_assert_rows(x)"),
            )
        ),
        pytest.param(
            (
                "def test_a():\n    with b:\n        for x in y:\n            if x: assert x\n"
                "    try: f()\n    except E as error: assert error\n"
                "    if x: pass\n    elif y: assert y\n"
                "    match x:\n        case 1: assert x\n"
            ),
            [
                "3: [branched-claim] For in test_a",
                "6: [branched-claim] ExceptHandler in test_a",
                "7: [branched-claim] If in test_a",
                "9: [branched-claim] Match in test_a",
            ],
            id="branched-claims-outermost-in-each-path",
        ),
    ],
)
def test_the_source_rules_report_each_refused_form(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    body: str,
    expected: list[str],
) -> None:
    """Each finding names its line, its rule and what sits there, and nothing else is found."""
    assert _planted(tmp_path, monkeypatch, body) == expected


@pytest.mark.parametrize(
    "body",
    [
        pytest.param(
            (
                f"ext = {_OPTIMIZER}()\nextensions = [ext, lambda: ext, Debug, lambda: Debug()]\n"
                f"class Sub({_OPTIMIZER}): ...\n{_OPTIMIZER}.check_schema(schema)\n"
                f"kinds: dict[str, tuple[dsf.{_OPTIMIZER}, int]] = {{}}\n"
            ),
            id="optimizer-instance-factory-subclass-and-annotation",
        ),
        pytest.param(f"# {_ANCHOR}029 Slice 1): x\n", id="anchor-of-an-open-card"),
        pytest.param(
            (
                "MESSAGE = 'it used to run'\n# reused token; unused token; pre-1.10; pre-2024\n"
                "# exactly as\n\n# before\nVALUE = 1  # exactly as\n# before\nf'it used {VALUE} to'\n"
            ),
            id="provenance-plain-string-other-words-and-split-phrases",
        ),
        pytest.param(
            (
                "# upstream 0.322.2; 127.0.0.1 and 10.0.0.1; spec-032-full_relay-0_0_9.md\n"
                "# a later 9.0.1; a four-part 0.0.8.4\nFIXTURE = '0.0.8'\n"
            ),
            id="release-upstream-address-path-and-later-series",
        ),
        pytest.param(
            (
                '# ``"A1"``, `"G1"`, ``B3 rows`` and the bytes ``C3 A9`` quote values\n'
                "# B9, O7, G4, AB1, B1a, U+D800, P100, R100, A100, AR-H100, D-4, WD3, TR002, S3\n"
                "# 1.4.15-R8339.1, Qm9va1R5cGU6MQ==, a seed b2, r1 or a -r2 copy, spec-035 Decision 3\n"
                "class O2OField: ...\nclass P2PLink: ...\nDESK = 'D1'\n"
            ),
            id="plan-label-quoted-values-and-other-tokens",
        ),
        pytest.param(
            (
                f"# spec-036 DoD: every row; {_ANCHOR}029 Slice 1): x; a queryset sliced 0:5; goals\n"
                "# spec-019 Decision 7a; Decisions 3 and 4 hold; the Decision 7 rule raises; step 3 runs.\n"
                "# per spec-032 Decision 7. Stage 1 runs (spec-010 #"
                '"Decision 2 step 7 defers it")\n'
                "# DoDs, Goalpost 4, preslice 2 and the goal: keep 3 rows; Decision 3 rules a lot\n"
                "# the step (Decision 8) runs; step 2 (spec-027 Decision 8`` orders it)\n"
                "goal_4 = 'DoD 4'\n"
            ),
            id="ordinal-free-pointers-and-own-steps",
        ),
        pytest.param(
            (
                "async def row():\n    # raw-envelope exemption: a hand-built body\n    # of two parts.\n"
                "    await client.post(\n        x,\n    )\n    client.query(x)\n"
            ),
            id="raw-post-declared",
        ),
        pytest.param(
            (
                "def test_a():\n    for x in y:\n        if x: made.append(x)\n"
                "        def answer(): return x\n"
                "    if x: pytest.skip('no')\n    else: raise AssertionError\n"
                "    try:\n        assert [x for x in y if x] == made\n    finally:\n        assert x\n"
                "def helper():\n    for x in y: assert x\n"
            ),
            id="branches-that-only-prepare",
        ),
    ],
)
def test_the_source_rules_report_nothing_for_a_permitted_form(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    body: str,
) -> None:
    """A form that only looks like a refused one is left alone by every rule."""
    assert _planted(tmp_path, monkeypatch, body) == []


def test_the_text_rules_read_a_package_files_strings_but_not_its_version(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    body = "__version__ = '0.0.9'\nMESSAGE = 'since 0.0.9'\nraise E(f'{x} formerly ran')\n"
    phrase = "3: [provenance] string: 'formerly'"
    message = "2: [release] string: '0.0.9'"
    assert _planted(tmp_path, monkeypatch, body, "package/__init__.py") == [phrase, message]
    assert _planted(tmp_path, monkeypatch, body, "package/a.py") == [
        phrase,
        "1: [release] string: '0.0.9'",
        message,
    ]


def test_a_file_that_does_not_parse_is_a_finding(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    [finding] = _planted(tmp_path, monkeypatch, "def (:\n")
    assert finding.startswith(" [unreadable] ")


def test_the_release_rule_reads_every_series_up_to_the_packages_own() -> None:
    assert django_strawberry_framework.__version__ == rules.PACKAGE_VERSION
    versions = "0.9.3 1.4.0 2.0.7 2.1.12 2.2.0 3.0.0 12.1.0"
    assert re.findall(rules.release_pattern("2.1.0", "."), versions) == versions.split()[:4]


def test_the_board_card_index_lists_every_card_heading() -> None:
    """The column bodies' headings are a second rendering of the cards the anchor rule looks up."""
    board = rules.KANBAN_PATH.read_text(encoding="utf-8")
    headings = set(re.findall(r"(?m)^### \[([A-Z]+(?:-[A-Z]+)?-\d{3}-[0-9.]+) - ", board))
    assert headings
    assert set(rules.board_cards().values()) == headings


#: A tree both tree rules accept.
_TREE = frozenset(
    {
        "conftest.py",
        "docs/SPECS/NEXT.md",
        "docs/SPECS/spec-001-x-0_0_1.md",
        "docs/SPECS/appx/spec-001-x-0_0_1-terms.csv",
        "docs/SPECS/appx/spec-001-x-0_0_1-rationale.md",
    },
)


@pytest.mark.parametrize(
    ("listed", "finding"),
    [
        (_TREE | {"new/tool.py"}, "new/tool.py: no rule reads it"),
        (_TREE - {"conftest.py"}, "conftest.py: read, but git ignores it"),
        (_TREE - {"docs/SPECS/NEXT.md"}, "docs/SPECS/NEXT.md: git did not list it"),
        (
            frozenset(path for path in _TREE if "/appx/" not in path),
            "docs/SPECS/appx/: git did not list it",
        ),
        *(
            (_TREE | {f"docs/SPECS/{path}"}, f"docs/SPECS/{path}: out of place")
            for path in (
                "spec-002-x-0_0_1-terms.csv",
                "spec-002-x-0_0_1-rationale.md",
                "notes.md",
                "appx/spec-002-x-0_0_1.md",
                "appx/spec-002-x-0_0_1-notes.md",
                "appx/old/spec-002-x-0_0_1-terms.csv",
            )
        ),
    ],
)
def test_the_tree_rules_refuse_a_narrowed_corpus_and_a_misplaced_archive_file(
    listed: frozenset[str],
    finding: str,
) -> None:
    found = [line for _, line in rules.tree_entries(set(listed), {"conftest.py"})]
    assert found == [finding]


def test_the_tree_rules_accept_a_whole_corpus_and_the_archive_layout() -> None:
    assert rules.tree_entries(set(_TREE), {"conftest.py"}) == []


def _run_over_planted(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> int:
    """Return the exit of a run whose one swept file is ``planted.py``, in a tree git lists."""
    scope = ((_TREE - {"conftest.py"}) | {"planted.py"}, frozenset[str]())
    monkeypatch.setattr(rules, "git_visible_scope", lambda: scope)
    monkeypatch.setattr(rules, "iter_python_sources", lambda: [tmp_path / "planted.py"])
    # Threads, since a worker process would not hold the patches above.
    monkeypatch.setattr(rules, "ProcessPoolExecutor", ThreadPoolExecutor)
    monkeypatch.setattr(gc, "disable", lambda: None)
    return rules.main()


def test_a_finding_in_a_file_fails_the_run(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """A form one file holds is printed under that file's name, and the exit is ``1``."""
    body = "def test_a():\n    if x: assert x\n"
    assert _planted(tmp_path, monkeypatch, body) == ["2: [branched-claim] If in test_a"]
    assert _run_over_planted(tmp_path, monkeypatch) == 1
    assert capsys.readouterr().err.splitlines() == [
        "planted.py:2: [branched-claim] If in test_a",
        f"branched-claim: {rules.REMEDIES['branched-claim']}",
    ]


def test_a_board_with_no_card_fails_the_run(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """With no staged anchor in the tree, only this finding says the card pattern read nothing."""
    assert _planted(tmp_path, monkeypatch, "VALUE = 1\n") == []
    monkeypatch.setattr(rules, "board_cards", dict[str, str])
    assert _run_over_planted(tmp_path, monkeypatch) == 1
    assert capsys.readouterr().err.splitlines() == [
        f"{rules.KANBAN_PATH}: no card was read",
        f"staged-anchor: {rules.REMEDIES['staged-anchor']}",
    ]


def test_a_run_with_no_answer_from_git_fails(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setattr(rules, "git_visible_scope", lambda: None)
    assert rules.main() == 1
    assert capsys.readouterr().err == f"source-rules: git listed no file under {REPO_ROOT}\n"


def test_a_git_answer_that_is_not_the_repository_fails_the_run(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """The run exits ``1``, printing each finding and the remedy of its rule."""
    scope = (frozenset({"README.md"}), frozenset[str]())
    monkeypatch.setattr(rules, "git_visible_scope", lambda: scope)
    monkeypatch.setattr(rules, "iter_python_sources", tuple)
    assert rules.main() == 1
    assert capsys.readouterr().err.splitlines() == [
        "docs/SPECS/NEXT.md: git did not list it",
        "docs/SPECS/appx/: git did not list it",
        f"{rules.LIVE_TIER}: holds no module",
        f"archive-layout: {rules.REMEDIES['archive-layout']}",
        f"raw-post: {rules.REMEDIES['raw-post']}",
    ]


#: The pyproject row each ``*_FLOOR`` constant of ``django_strawberry_framework.utils.imports``
#: names, by constant name: strawberry-graphql's, then one per soft dependency the package
#: guards, in ``SOFT_FLOOR_PACKAGES`` order.
_FLOOR_CONSTANTS = (
    pytest.param("strawberry-graphql", "STRAWBERRY_FLOOR", id="strawberry"),
    pytest.param("channels[daphne]", "CHANNELS_FLOOR", id="channels"),
    pytest.param("cryptography", "CRYPTOGRAPHY_FLOOR", id="cryptography"),
    pytest.param("django-debug-toolbar", "DEBUG_TOOLBAR_FLOOR", id="debug-toolbar"),
    pytest.param("djangorestframework", "DRF_FLOOR", id="drf"),
)


@pytest.mark.parametrize(("row", "constant"), _FLOOR_CONSTANTS)
def test_each_floor_constant_matches_its_pyproject_dependency_row(row: str, constant: str) -> None:
    """The floor an install hint names is the one ``pyproject.toml`` pins for that row.

    Each ``*_FLOOR`` constant is interpolated into its package's install hints (the
    Channels router's, the router's broken-``strawberry.channels`` one, the toolbar
    middleware's, the ``rest_framework`` subpackage's, the keyset cursor's), so the hints cannot
    drift from each other, and nothing else compares the constant to its
    ``[project].dependencies`` or ``[dependency-groups].dev`` row: a bump on either
    side would otherwise be silent, and a hint could advise a version the install
    itself rejects. The quote before the name keeps a longer row
    (``djangorestframework-stubs``) out of the match.
    """
    text = (REPO_ROOT / "pyproject.toml").read_text(encoding="utf-8")
    rows = re.findall(rf'"{re.escape(row)}>=([0-9][^"]*)"', text)
    floor = module_binding(imports, constant)
    assert rows == [floor], (rows, floor)


def test_the_soft_floor_packages_are_the_soft_dependencies_the_package_pins_a_floor_for() -> None:
    """``SOFT_FLOOR_PACKAGES`` names every soft dependency with a package ``*_FLOOR``.

    The floor cell rows and the workspace floor install read the soft set from that
    tuple, so a name dropped from it and from ``django.yml``'s soft install step
    passes both. The package's floor constants are the independent source: the
    ``*_FLOOR`` names ``django_strawberry_framework.utils.imports`` binds are the
    table's, and its rows past ``FLOOR_PACKAGES`` are the soft set.
    """
    floor_names = {name for name in vars(imports) if name.endswith("_FLOOR")}
    assert floor_names == {param.values[1] for param in _FLOOR_CONSTANTS}
    rows = [param.values[0] for param in _FLOOR_CONSTANTS]
    assert [row for row in rows if row not in FLOOR_PACKAGES] == list(SOFT_FLOOR_PACKAGES)


_REQUIREMENT = re.compile(r"\s*([A-Za-z0-9][\w.-]*(?:\[[^\]]*\])?)\s*(.*)")
_LOWER_BOUND = re.compile(r">=\s*([^,;\s]+)")


#: The pyproject rows the floor cell pins, so each must state exactly one floor.
_FLOOR_ROWS = (*FLOOR_PACKAGES, *SOFT_FLOOR_PACKAGES)


def _lower_bounds_of(pyproject_text: str) -> dict[str, str]:
    """Each ``>=`` bound ``pyproject_text`` states, keyed by requirement name with its extras.

    ``python`` is ``requires-python``'s; every other key is a ``[project].dependencies``
    or ``[dependency-groups].dev`` row's. A floor row (``_FLOOR_ROWS``) two bounded
    rows state (rows split by environment marker) fails, since the floor cell pins
    one version per package.
    """
    document = object_result(tomli.loads, pyproject_text)
    rows = [
        *json_list(document, "project", "dependencies"),
        *json_list(document, "dependency-groups", "dev"),
    ]
    requires_python = _LOWER_BOUND.search(str(json_at(document, "project", "requires-python")))
    assert requires_python is not None
    bounds = {"python": requires_python.group(1)}
    for row in map(str, rows):
        requirement = _REQUIREMENT.match(row)
        bound = _LOWER_BOUND.search(requirement.group(2)) if requirement else None
        if requirement and bound:
            name = requirement.group(1)
            assert name not in _FLOOR_ROWS or name not in bounds, (
                f"{name} states more than one floor: {bounds[name]} and {bound.group(1)}"
            )
            bounds[name] = bound.group(1)
    return bounds


def _pyproject_lower_bounds() -> dict[str, str]:
    """``_lower_bounds_of`` this repository's ``pyproject.toml``."""
    return _lower_bounds_of((REPO_ROOT / "pyproject.toml").read_text("utf-8"))


def test_the_floor_bounds_refuse_a_marker_split_floor_row() -> None:
    """A floor row split by environment marker fails; a repeated non-floor row does not."""
    text = (
        "[project]\n"
        'requires-python = ">=3.10"\n'
        'dependencies = ["Django>=5.2.16", "strawberry-graphql>=0.322.2"]\n'
        "[dependency-groups]\n"
        "dev = [\"pytest>=9.0.2; python_version<'3.12'\", \"pytest>=9.1.0; python_version>='3.12'\", "
        "\"cryptography>=44.0.0; python_version<'3.12'\", "
        "\"cryptography>=45.0.0; python_version>='3.12'\"]\n"
    )

    with pytest.raises(
        AssertionError,
        match=r"^cryptography states more than one floor: 44\.0\.0 and 45\.0\.0",
    ):
        _lower_bounds_of(text)
    assert _lower_bounds_of(text.replace("cryptography>=45.0.0", "cffi>=1.0"))["pytest"] == "9.1.0"


#: The ``if`` of the ``test`` job's strawberry-graphql floor step and of its soft-dependency one.
STRAWBERRY_FLOOR_IF = "matrix.strawberry"
SOFT_FLOOR_IF = "matrix.compatibility_only == '1'"
#: ``(later, earlier)``: each step that must run after the other in the ``test`` job.
_STEP_ORDER = (
    ("Django install", "uv sync"),
    ("strawberry floor", "uv sync"),
    ("strawberry floor", "Django install"),
    ("soft floor", "uv sync"),
    ("soft floor", "Django install"),
    ("pytest run", "strawberry floor"),
    ("pytest run", "soft floor"),
)


#: A word ahead of a command's own name: a ``VAR=val`` assignment, ``env`` or ``time``.
_COMMAND_PREFIX = re.compile(r"env|time|[A-Za-z_]\w*=\S*")
#: The ``shell:`` names GitHub runs with errexit (``bash --noprofile --norc -eo pipefail {0}``,
#: ``sh -e {0}``).
_ERREXIT_SHELL_NAMES = frozenset({"bash", "sh"})
#: A custom ``bash`` / ``sh`` option cluster turning errexit on (``-e``, ``-eo pipefail``).
_ERREXIT_SHELL_OPTION = re.compile(r"-[a-z]*e[a-z]*")
#: The ``bash`` / ``sh`` options whose value is the next word (``-o pipefail``).
_SHELL_VALUED_OPTIONS = frozenset({"-o", "+o"})
#: A superset of the options ``uv version`` takes the next word as the value of at runtime:
#: ``uv run``'s plus ``--bump`` and ``--output-format``.
_UV_VERSION_VALUED = UV_RUN_VALUED | frozenset({"--bump", "--output-format"})
#: A word deciding whether a uv command may move off ``uv.lock``; group 1 spells a one-package
#: upgrade (``--upgrade-package X``, ``--upgrade-package=X``, ``-P X``, ``-PX``), group 2 a
#: whole upgrade.
_UV_LOCK_FLAG = re.compile(
    r"--frozen|--locked|--no-sync|(--upgrade-package(?:=\S+)?|-P\S*)|(--upgrade|-U)",
)
#: ``UV_FROZEN`` / ``UV_NO_SYNC`` / ``UV_LOCKED``: the environment spellings of the flags above.
_UV_LOCK_ENV = re.compile(r"UV_(?:FROZEN|NO_SYNC|LOCKED)")
_UV_LOCK_ENV_SET = re.compile(rf"\b({_UV_LOCK_ENV.pattern})=")
#: A step ``if:`` that runs the step after an earlier step failed.
_RUNS_PAST_A_FAILURE = re.compile(r"\b(?:always|failure|cancelled)\s*\(")


def _command_word(command: str) -> str:
    """A simple command's own first word, past ``VAR=val`` assignments, ``env`` and ``time``."""
    return next((word for word in command.split() if not _COMMAND_PREFIX.fullmatch(word)), "")


def _default_shell(node: YAMLMapping, inherited: object) -> object:
    """The ``defaults.run.shell`` a workflow or job sets, else the one it inherits."""
    return yaml_mapping(yaml_mapping(node.get("defaults")).get("run")).get("shell", inherited)


def _runs_with_errexit(shell: object) -> bool:
    """Whether a step's ``shell:`` ends the step on its first failing command.

    True when no shell is set (on a Linux or macOS runner, where every job here runs, the
    default is ``bash -e``; a Windows runner's default is ``pwsh``), for ``bash`` and
    ``sh`` (GitHub adds ``-e``), and for a custom shell string whose program is ``bash``
    or ``sh`` with a lowercase option cluster carrying ``e`` (``-e``, ``-eo pipefail``)
    among its options. ``bash -l {0}``, ``bash -E {0}``, ``pwsh``, ``python -We {0}`` and
    ``xvfb-run -e /dev/stdout bash {0}`` run past a failing command.
    """
    if shell is None or str(shell) in _ERREXIT_SHELL_NAMES:
        return True
    words = str(shell).split()
    if not words or Path(words[0]).name not in _ERREXIT_SHELL_NAMES:
        return False
    options = words[1 : skip_options(words, 1, _SHELL_VALUED_OPTIONS)]
    return any(_ERREXIT_SHELL_OPTION.fullmatch(word) for word in options)


def _uv_version_writes(words: list[str]) -> bool:
    """Whether a ``uv version``'s uv words set the version: a positional value or ``--bump``."""
    args = words[skip_options(words, 0, UV_VALUED_GLOBALS) + 1 :]
    return skip_options(args, 0, _UV_VERSION_VALUED) < len(args) or any(
        word == "--bump" or word.startswith("--bump=") for word in args
    )


def _lock_flags(words: list[str]) -> list[str]:
    """The lock-deciding words of a uv command, each upgrade spelling read by its group."""
    return [
        "--upgrade-package" if match.group(1) else "--upgrade" if match.group(2) else word
        for word in words
        if (match := _UV_LOCK_FLAG.fullmatch(word))
    ]


def _floor_pins(step: YAMLMapping) -> list[tuple[str, str]]:
    """Each ``"name==version"`` a floor step's one ``uv pip install`` pins, in order; else none."""
    installs = [
        segment
        for segment in shell_segments(step_script(step))
        if uv_command(segment)[0] == "pip install"
    ]
    return [
        (match.group(1), match.group(2))
        for match in re.finditer(r'"([^"=]+)==([^"]+)"', installs[0] if len(installs) == 1 else "")
    ]


def _floor_cell_problems(workflow_text: str, bounds: dict[str, str]) -> list[str]:
    """Each way the ``test`` job of ``workflow_text`` fails to run exactly the floors ``bounds`` states.

    A floor node is identified by its content, a ``(python, django)`` pair equal to
    the floor's, never by the ``compatibility_only`` marker the floor steps key on;
    the floor steps are identified by their ``if``, the sync and the Django install by
    their shell segments, the test run by its ``run`` script.
    """
    job = workflow_jobs(parse_workflow(workflow_text))["test"]
    node_lists = matrix_node_lists(job)
    problems: list[str] = []
    if len(node_lists) != 2:
        problems.append(f"{len(node_lists)} matrix node lists, not the full and push/PR pair")
    python, django = bounds["python"], bounds["Django"]
    for list_index, nodes in enumerate(node_lists):
        if not any(at_floor(node, python, django) for node in nodes):
            problems.append(f"node list {list_index} has no node at the floor")
        for index, node in enumerate(nodes):
            marked = node.get("compatibility_only") == "1"
            if at_floor(node, python, django) and not marked:
                problems.append(
                    f"node list {list_index}, node {index}: at the floor without compatibility_only",
                )
            if marked and (
                not at_floor(node, python, django)
                or node.get("strawberry") != bounds["strawberry-graphql"]
            ):
                problems.append(f"node list {list_index}, node {index}: marked but off the floor")

    steps = job_steps(job)
    segments = [shell_segments(step_script(step)) for step in steps]
    located = {
        "uv sync": [
            index
            for index, found in enumerate(segments)
            if any(uv_command(segment)[0] == "sync" for segment in found)
        ],
        "Django install": [
            index
            for index, found in enumerate(segments)
            if any(
                subcommand == "pip install" and "--upgrade-package" in _lock_flags(words)
                for subcommand, words in map(uv_command, found)
            )
        ],
        "strawberry floor": [
            index for index, step in enumerate(steps) if step.get("if") == STRAWBERRY_FLOOR_IF
        ],
        "soft floor": [
            index for index, step in enumerate(steps) if step.get("if") == SOFT_FLOOR_IF
        ],
        "pytest run": [
            index
            for index, step in enumerate(steps)
            if re.search(r"\bpytest\b", step_script(step))
        ],
    }
    if any(len(found) != 1 for found in located.values()):
        return [*problems, f"steps located {located}, not one each"]
    at = {name: found[0] for name, found in located.items()}
    problems.extend(
        f"the {later} step runs before the {earlier} step"
        for later, earlier in _STEP_ORDER
        if at[later] < at[earlier]
    )
    pinned = _floor_pins(steps[at["soft floor"]])
    if [name for name, _version in pinned] != list(_FLOOR_ROWS[2:]):
        problems.append(f"the soft floor step pins {pinned}, not each of {_FLOOR_ROWS[2:]}")
    problems.extend(
        f"the soft floor step pins {name} off its floor"
        for name, version in pinned
        if bounds.get(name) != version
    )
    return problems


def test_every_floor_literal_in_the_django_workflow_is_its_pyproject_lower_bound() -> None:
    """The CI floor cell installs exactly the floors ``pyproject.toml`` states, and keeps them.

    ``django.yml`` cannot read ``pyproject.toml``, so the floor cell carries
    each floor as a literal: the ``python`` / ``django`` / ``strawberry`` keys
    of the floor matrix nodes (the push/PR list and the full matrix alike) and
    each ``name==version`` pin of the soft-dependency install step those nodes
    run. Each must equal the ``>=`` bound of its pyproject row, extras
    included, and every required and soft dependency must be pinned, so a floor
    raised on either side alone fails here instead of the cell silently running a
    point the project no longer declares. Every node at the floor Python and Django
    carries ``compatibility_only`` (the floor steps' condition) and every node
    carrying it is at the floor. The Django install runs after the job's one
    ``uv sync``, both floor steps after the two of them, and the test run after
    the floor steps; ``_uv_lock_problems`` refuses a ``uv run`` that would sync
    the pins away.
    """
    text = (WORKFLOW_DIR / "django.yml").read_text(encoding="utf-8")
    pyproject = object_result(tomli.loads, (REPO_ROOT / "pyproject.toml").read_text("utf-8"))
    required = json_list(pyproject, "project", "dependencies")

    assert [str(row).partition(">=")[0] for row in required] == list(FLOOR_PACKAGES)
    assert _floor_cell_problems(text, _pyproject_lower_bounds()) == []


def test_the_postgres_tier_runs_every_shard_at_the_floor_its_pyproject_rows_state() -> None:
    """The Postgres tier's floor end installs exactly the declared floors, before its tests.

    The matrix pairs every shard with both Django values, so the floor row's
    Python and Django are the declared bounds, it alone is marked, and the one
    step that marker runs pins every required and soft dependency.
    """
    bounds = _pyproject_lower_bounds()
    job = workflow_jobs(load_workflow(WORKFLOW_DIR / "postgres.yml"))["test-postgres"]
    matrix = yaml_mapping(json_at(job, "strategy", "matrix"))
    rows = [yaml_mapping(row) for row in json_list(matrix, "include")]
    ends = [row for row in rows if "django" in row]
    steps = job_steps(job)
    floor = [index for index, step in enumerate(steps) if step.get("if") == SOFT_FLOOR_IF]
    syncs = [index for index, step in enumerate(steps) if "uv sync" in step_script(step)]
    runs = [index for index, step in enumerate(steps) if "pytest" in step_script(step)]

    assert matrix["django"] == ["latest", bounds["Django"]]
    assert [row["django"] for row in ends] == matrix["django"]
    assert [row for row in ends if "compatibility_only" in row] == [
        {"django": bounds["Django"], "python": bounds["python"], "compatibility_only": "1"},
    ]
    assert [len(syncs), len(floor), len(runs)] == [1, 1, 1]
    assert syncs[0] < floor[0] < runs[0]
    assert _floor_pins(steps[floor[0]]) == [(name, bounds[name]) for name in _FLOOR_ROWS]


def test_the_shuffled_job_runs_the_test_jobs_shards_with_the_shuffler_only_it_installs() -> None:
    """Every module the ``test`` job runs also runs shuffled, and no other job shuffles.

    The ``shuffled`` job spells the shard targets a second time, so they are held to the
    ones the ``test`` job's script assigns. ``pytest-randomly`` shuffles any run it is
    installed for, so the ``shuffle`` group is synced by that job alone.
    """
    jobs = workflow_jobs(load_workflow(WORKFLOW_DIR / "django.yml"))
    script = "\n".join(step_script(step) for step in job_steps(jobs["test"]))
    lives: list[str] = re.findall(r"^ *live=(\S+)$", script, re.MULTILINE)
    targets: list[str] = re.findall(r'targets="([^"]+)"', script)
    rows = [
        yaml_mapping(row)
        for row in json_list(json_at(jobs["shuffled"], "strategy", "matrix", "include"))
    ]
    syncing = [
        (path.name, name)
        for path in sorted(WORKFLOW_DIR.glob("*.yml"))
        for name, job in workflow_jobs(load_workflow(path)).items()
        if any("--group shuffle" in step_script(step) for step in job_steps(job))
    ]

    assert len(lives) == 1
    assert [row["targets"] for row in rows] == [
        text.replace("$live", lives[0]) for text in targets
    ]
    assert syncing == [("django.yml", "shuffled")]


def _test_job_span(text: str) -> tuple[int, int]:
    """The character span of ``django.yml``'s ``test`` job."""
    start = text.index("\n  test:\n")
    following = re.compile(r"\n  \S").search(text, start + 1)
    return start, following.start() if following else len(text)


def _move_step(text: str, step: str, above: str) -> str:
    """Move the ``test`` job step named ``step...`` to just above the one named ``above...``."""
    start, end = _test_job_span(text)
    job = text[start:end]
    marker = "\n      - name: "
    assert job.count(marker + step) == job.count(marker + above) == 1, (step, above)
    begin = job.index(marker + step)
    finish = job.find(marker, begin + 1)
    block = job[begin : finish if finish != -1 else len(job)]
    rest = job.replace(block, "", 1)
    target = rest.index(marker + above)
    return text[:start] + rest[:target] + block + rest[target:] + text[end:]


def _replace_once(
    text: str,
    old: str,
    new: str,
    *,
    last: bool = False,
) -> str:
    """Replace the first (or ``last``) occurrence of ``old``, which must occur in ``text``."""
    assert old in text, old
    if last:
        head, _, tail = text.rpartition(old)
        return head + new + tail
    return text.replace(old, new, 1)


_MULTI_DB_FLOOR_NODE = '"database": "multi DB", "fakeshop_sharded": "1", "strawberry": "'
_FLOOR_MUTATIONS: dict[str, tuple[Callable[[str, dict[str, str]], str], list[str]]] = {
    "django-step-above-sync": (
        lambda text, _bounds: _move_step(text, "Install Django", "Install dependencies"),
        ["the Django install step runs before the uv sync step"],
    ),
    "strawberry-step-above-sync": (
        lambda text, _bounds: _move_step(text, "Install Strawberry", "Install dependencies"),
        [
            "the strawberry floor step runs before the uv sync step",
            "the strawberry floor step runs before the Django install step",
        ],
    ),
    "soft-step-above-sync": (
        lambda text, _bounds: _move_step(text, "Install the soft", "Install dependencies"),
        [
            "the soft floor step runs before the uv sync step",
            "the soft floor step runs before the Django install step",
        ],
    ),
    "soft-step-above-django": (
        lambda text, _bounds: _move_step(text, "Install the soft", "Install Django"),
        ["the soft floor step runs before the Django install step"],
    ),
    "test-run-above-strawberry-step": (
        lambda text, _bounds: _move_step(text, "Run Tests", "Install Strawberry"),
        [
            "the pytest run step runs before the strawberry floor step",
            "the pytest run step runs before the soft floor step",
        ],
    ),
    "test-run-above-soft-step": (
        lambda text, _bounds: _move_step(text, "Run Tests", "Install the soft"),
        ["the pytest run step runs before the soft floor step"],
    ),
    "full-list-node-unmarked": (
        lambda text, bounds: _replace_once(
            text,
            f'{_MULTI_DB_FLOOR_NODE}{bounds["strawberry-graphql"]}", "compatibility_only": "1"',
            f'{_MULTI_DB_FLOOR_NODE}{bounds["strawberry-graphql"]}"',
        ),
        ["node list 0, node 2: at the floor without compatibility_only"],
    ),
    "push-list-node-unmarked": (
        lambda text, _bounds: _replace_once(
            text,
            ', "compatibility_only": "1", "shard": "remainder"',
            ', "shard": "remainder"',
            last=True,
        ),
        ["node list 1, node 1: at the floor without compatibility_only"],
    ),
    "floor-node-strawberry-drifts": (
        lambda text, bounds: _replace_once(
            text,
            f'{_MULTI_DB_FLOOR_NODE}{bounds["strawberry-graphql"]}"',
            f'{_MULTI_DB_FLOOR_NODE}{bounds["strawberry-graphql"]}.1"',
        ),
        ["node list 0, node 2: marked but off the floor"],
    ),
    "soft-pin-drifts": (
        lambda text, bounds: _replace_once(
            text,
            f'"cryptography=={bounds["cryptography"]}"',
            f'"cryptography=={bounds["cryptography"]}.1"',
        ),
        ["the soft floor step pins cryptography off its floor"],
    ),
}


@pytest.mark.parametrize("mutation", list(_FLOOR_MUTATIONS))
def test_the_floor_cell_check_judges_a_mutated_django_workflow(mutation: str) -> None:
    """Each mutation of the floor cell yields exactly its own problems, a harmless one none."""
    mutate, expected = _FLOOR_MUTATIONS[mutation]
    bounds = _pyproject_lower_bounds()
    text = (WORKFLOW_DIR / "django.yml").read_text(encoding="utf-8")
    mutated = mutate(text, bounds)

    assert mutated != text
    assert _floor_cell_problems(mutated, bounds) == expected


#: The problem of a ``uv run`` that may re-lock with no sync before it.
_UNSYNCED_RUN = "may re-lock with no uv sync before it in its job"
#: The problem of a ``uv run`` that syncs away the pins of an earlier ``uv pip install``.
_PINS_REVERTED = "syncs away the job's uv pip install pins without --no-sync"
#: The problem of an upgrading ``uv sync`` no lock check it can rely on precedes.
_UNCHECKED_UPGRADE = "upgrades with no unconditional uv lock --check before it"
#: The workflow files that run a ``uv sync``; the check must read one in each.
_UV_SYNCING_WORKFLOWS = ("django.yml", "kanban-pages.yml", "postgres.yml")


def _local_actions_dir_problems(root: Path) -> list[str]:
    """The problem of a ``.github/actions`` directory under ``root``: no reader here reads it."""
    actions = root / ".github" / "actions"
    if not actions.exists():
        return []
    return [f"{actions} exists; the uv lock check does not read its actions"]


def _env_keys(env: object) -> list[str]:
    """The lock-deciding ``UV_*`` names a workflow, job or step ``env:`` block sets."""
    return [str(key) for key in yaml_mapping(env) if _UV_LOCK_ENV.fullmatch(str(key))]


def _uv_lock_problems(workflow_text: str) -> list[str]:
    """Each way ``workflow_text`` installs or runs anything but exactly ``uv.lock``.

    The reader guards against honest drift (a well-meaning workflow edit), not
    deliberate evasion: quote-split spellings, ``uv tool run uv``, a ``--project``
    pointing elsewhere and a quoted ``"--locked"`` are out of its reach.

    - A ``uv sync`` carries ``--locked``, unless it upgrades one package
      (``--upgrade-package X``, ``--upgrade-package=X``, ``-P X``, ``-PX``): an
      upgrading sync carries no ``--locked``, sits in a step whose ``if:`` never runs it
      past a failure (``always()``, ``failure()``, ``cancelled()``), and follows a
      ``uv lock --check`` of its job that runs unconditionally. Such a check is its
      step's first simple command, followed by nothing but ``;`` or its line end, with
      ``uv`` its first word past ``VAR=val`` / ``env`` / ``time``; the step has no
      ``if:``, no ``continue-on-error`` and a shell that stops at a failing command
      (``_runs_with_errexit``, the step's ``shell:`` else the job's, else the
      workflow's ``defaults.run.shell``).
    - No sync carries ``--frozen`` or ``--upgrade``; nothing runs ``uv pip sync`` or a
      uv sync this check cannot read; the only ``uv lock`` is ``uv lock --check``.
    - Nothing runs ``uv add`` or ``uv remove``; ``uv export``, ``uv tree`` and a
      ``uv version`` that writes a version (a positional value or ``--bump``) carry
      ``--locked`` or ``--frozen``; a bare ``uv version`` only reads it.
    - A ``uv run`` with neither ``--no-sync`` nor ``--locked`` of its own (a child
      command's flags are not uv's) may re-lock, so it follows a sync in its job; no
      ``uv run`` upgrades a package.
    - A ``uv run`` after a ``uv pip install`` in its job carries ``--no-sync``.
    - No ``env:`` block and no command sets ``UV_FROZEN``, ``UV_NO_SYNC`` or
      ``UV_LOCKED``.
    - No step runs a local ``uses: ./...`` action, which this check does not read.
    """
    workflow = parse_workflow(workflow_text)
    problems = [f"workflow env sets {key}" for key in _env_keys(workflow.get("env"))]
    workflow_shell = _default_shell(workflow, None)
    for job_name, job in workflow_jobs(workflow).items():
        job_shell = _default_shell(job, workflow_shell)
        problems.extend(f"job {job_name!r} env sets {key}" for key in _env_keys(job.get("env")))
        synced = lock_checked = pinned = False
        for step in job_steps(job):
            at = f"job {job_name!r}, step {str(step.get('name'))!r}"
            uses = str(step.get("uses", ""))
            if uses.startswith(LOCAL_ACTION_PREFIX):
                problems.append(f"{at} runs the local action {uses}")
            problems.extend(f"{at} env sets {key}" for key in _env_keys(step.get("env")))
            checkable = (
                "if" not in step
                and "continue-on-error" not in step
                and _runs_with_errexit(step.get("shell", job_shell))
            )
            forced = _RUNS_PAST_A_FAILURE.search(str(step.get("if", ""))) is not None
            for position, (segment, after) in enumerate(shell_commands(step_script(step))):
                subcommand, words = uv_command(segment)
                flags = set(_lock_flags(words))
                where = f"{at}: {segment}"
                problems.extend(
                    f"{where} sets {match.group(1)}"
                    for match in _UV_LOCK_ENV_SET.finditer(segment)
                )
                upgrades = "--upgrade-package" in flags
                if subcommand == "sync":
                    synced = True
                    if "--frozen" in flags:
                        problems.append(f"{where} carries --frozen")
                    if "--upgrade" in flags:
                        problems.append(f"{where} carries --upgrade")
                    if upgrades and "--locked" in flags:
                        problems.append(f"{where} carries --locked beside --upgrade-package")
                    if upgrades and forced:
                        problems.append(f"{where} upgrades in a step that runs past a failure")
                    if upgrades and not lock_checked:
                        problems.append(f"{where} {_UNCHECKED_UPGRADE}")
                    if not upgrades and "--locked" not in flags:
                        problems.append(f"{where} does not carry --locked")
                elif subcommand == "pip sync":
                    synced = True
                    problems.append(f"{where} installs a requirements file past uv.lock")
                elif subcommand == "?":
                    synced = True
                    problems.append(f"{where} names a uv sync this check cannot read")
                elif subcommand == "pip install":
                    pinned = True
                elif subcommand in UV_PROJECT_EDITS:
                    problems.append(f"{where} edits pyproject.toml and uv.lock")
                elif (
                    subcommand in UV_RELOCKING
                    or (subcommand == UV_VERSION and _uv_version_writes(words))
                ) and not {"--locked", "--frozen"} & flags:
                    problems.append(f"{where} may re-lock without --locked or --frozen")
                elif subcommand == "lock":
                    if "--check" not in words or {"--upgrade", "--upgrade-package"} & flags:
                        problems.append(f"{where} is not a plain uv lock --check")
                    elif (
                        checkable
                        and position == 0
                        and after in ("", ";")
                        and _command_word(segment) == "uv"
                    ):
                        lock_checked = True
                elif subcommand == "run":
                    if not synced and not {"--locked", "--no-sync"} & flags:
                        problems.append(f"{where} {_UNSYNCED_RUN}")
                    if pinned and "--no-sync" not in flags:
                        problems.append(f"{where} {_PINS_REVERTED}")
                    if upgrades or "--upgrade" in flags:
                        problems.append(f"{where} upgrades past uv.lock")
    return problems


@pytest.mark.parametrize("path", WORKFLOW_PATHS, ids=WORKFLOW_IDS)
def test_every_ci_uv_sync_asserts_the_lock_unless_it_upgrades_a_package(path: Path) -> None:
    """Every CI install is exactly ``uv.lock``, by the rules ``_uv_lock_problems`` lists.

    A workflow that syncs must show the check a sync it read, so the row cannot
    pass over a file whose syncs it no longer finds.
    """
    text = path.read_text(encoding="utf-8")
    read = [
        segment
        for job in workflow_jobs(load_workflow(path)).values()
        for segment in job_segments(job)
        if uv_command(segment)[0] == "sync"
    ]

    assert set(_UV_SYNCING_WORKFLOWS) <= set(WORKFLOW_IDS)
    assert bool(read) is (path.name in _UV_SYNCING_WORKFLOWS)
    assert _uv_lock_problems(text) == []


def test_no_local_action_directory_runs_uv_commands_the_lock_check_cannot_see() -> None:
    """``.github/actions`` does not exist, so no composite action escapes ``_uv_lock_problems``.

    The check reads workflow steps only; a step's local ``uses: ./...`` is refused
    per step, and this row refuses the directory such an action would live in.
    """
    assert _local_actions_dir_problems(REPO_ROOT) == []


def test_the_local_action_directory_check_reports_a_planted_directory(tmp_path: Path) -> None:
    """A ``.github/actions`` directory is one problem; its absence is none."""
    actions = tmp_path / ".github" / "actions"
    before = _local_actions_dir_problems(tmp_path)
    (actions / "setup").mkdir(parents=True)

    assert before == []
    assert _local_actions_dir_problems(tmp_path) == [
        f"{actions} exists; the uv lock check does not read its actions",
    ]


#: A ``run`` script, then each of its segments' uv subcommand and lock flags.
_UV_SEGMENT_READINGS: dict[str, list[tuple[str, list[str]]]] = {
    "cd docs && uv sync": [("", []), ("sync", [])],
    "UV_PYTHON=3.12 uv sync --locked": [("sync", ["--locked"])],
    "uv --directory sub sync --locked": [("sync", ["--locked"])],
    "uv -q --no-cache sync --locked": [("sync", ["--locked"])],
    "uv sync && uv run --locked ruff --version": [("sync", []), ("run", ["--locked"])],
    "uv sync --locked & uv sync": [("sync", ["--locked"]), ("sync", [])],
    "uv sync  # --locked": [("sync", [])],
    "uv sync --upgrade-package=Django": [("sync", ["--upgrade-package"])],
    "uv sync -P Django --group pg": [("sync", ["--upgrade-package"])],
    "uv${UV_FLAGS} sync --locked": [("?", [])],
    'uv run --no-sync python -c "a; b" | uv sync': [("run", ["--no-sync"]), ("sync", [])],
    "uv run pytest -k sync": [("run", [])],
    "uv pip install x && uv pip sync requirements.txt": [("pip install", []), ("pip sync", [])],
    "uv run pytest --locked": [("run", [])],
    "uv run --python 3.12 --locked pytest": [("run", ["--locked"])],
    "uv sync --locked && uv run --max-recursion-depth 3 -PDjango pytest": [
        ("sync", ["--locked"]),
        ("run", ["--upgrade-package"]),
    ],
    "uv run -q --with x --no-sync pytest": [("run", ["--no-sync"])],
    "uv --directory d run --no-sync pytest --locked": [("run", ["--no-sync"])],
    "uv --python-preference only-managed sync --locked": [("sync", ["--locked"])],
    'printf "%s\\n" "a # b"; uv sync --frozen': [("", []), ("sync", ["--frozen"])],
    'uv sync --locked # "--frozen"': [("sync", ["--locked"])],
    "echo '#' ; uv sync": [("", []), ("sync", [])],
    "uv pip -q sync req.txt": [("pip sync", [])],
    "uv pip --cache-dir d install x": [("pip install", [])],
    "uv -q pip -q install x": [("pip install", [])],
    "uv pip show x": [("pip", [])],
    "uv sync -P=Django": [("sync", ["--upgrade-package"])],
    "uv sync --locked 2>&1": [("sync", ["--locked"])],
    "uv lock --check >/dev/null 2>&1": [("lock", [])],
    "uv sync --locked &>log": [("sync", ["--locked"])],
    "if x; then uv sync --locked; fi": [("", []), ("sync", ["--locked"]), ("", [])],
    "uv run -- --no-sync": [("run", [])],
    "uv export --frozen": [("export", ["--frozen"])],
}


@pytest.mark.parametrize("script", list(_UV_SEGMENT_READINGS))
def test_the_uv_lock_check_reads_each_shell_segment_on_its_own(script: str) -> None:
    """Each segment of a ``run`` script reads as its own uv subcommand and lock flags."""
    readings = [uv_command(segment) for segment in shell_segments(script)]

    assert [
        (subcommand, _lock_flags(words)) for subcommand, words in readings
    ] == _UV_SEGMENT_READINGS[script]


#: A ``run`` script, then each of its simple commands with the operator after it.
_SHELL_COMMAND_READINGS: dict[str, list[tuple[str, str]]] = {
    "a; b": [("a", ";"), ("b", "")],
    "a && b": [("a", "&&"), ("b", "")],
    "a || b": [("a", "||"), ("b", "")],
    "a | b": [("a", "|"), ("b", "")],
    "a & b": [("a", "&"), ("b", "")],
    "a 2>&1": [("a 2>&1", "")],
    "a &>log": [("a &>log", "")],
    "# x\n\na &&\nb": [("a", "&&"), ("b", "")],
}


@pytest.mark.parametrize("script", list(_SHELL_COMMAND_READINGS))
def test_the_shell_reader_reads_each_command_and_the_operator_after_it(script: str) -> None:
    """Commands read in order, each with the operator after it, ``""`` at its line end."""
    assert shell_commands(script) == _SHELL_COMMAND_READINGS[script]


#: A ``shell:`` value, then whether a step under it ends on its first failing command.
_ERREXIT_READINGS: dict[str | None, bool] = {
    None: True,
    "bash": True,
    "sh": True,
    "bash --noprofile --norc -eo pipefail {0}": True,
    "sh -e {0}": True,
    "/bin/bash -o pipefail -e {0}": True,
    "bash {0}": False,
    "bash -l {0}": False,
    "bash --login -l {0}": False,
    "bash -x {0}": False,
    "bash -E {0}": False,
    "bash -c 'set +e; . {0}'": False,
    "pwsh -NoProfile -Command \". '{0}'\"": False,
    "pwsh -File {0}": False,
    "xvfb-run -e /dev/stdout bash {0}": False,
    "python -We {0}": False,
}


@pytest.mark.parametrize("shell", list(_ERREXIT_READINGS))
def test_the_errexit_reader_reads_only_a_bash_or_sh_e_option(shell: str | None) -> None:
    """Errexit is the unset default, ``bash`` / ``sh``, or their own ``-e`` option cluster."""
    assert _runs_with_errexit(shell) is _ERREXIT_READINGS[shell]


def _add_job(command: str) -> Callable[[str], str]:
    """A mutation adding to ``django.yml`` a job ``extra`` whose one step runs ``command``."""
    body = "\n".join(f"          {line}" for line in command.splitlines())
    return lambda text: _replace_once(
        text,
        "\n  test:\n",
        (
            "\n  extra:\n    runs-on: ubuntu-latest\n    steps:\n"
            f"      - name: Render\n        run: |\n{body}\n\n  test:\n"
        ),
    )


_LINT_SYNC = "        run: uv sync --locked\n"
_KANBAN_SYNC = "        run: uv sync --locked --python 3.12\n"
_POSTGRES_SYNC = 'uv sync --python "$PYTHON" --group pg --upgrade-package Django'
_POSTGRES_STEP = "job 'test-postgres', step 'Install dependencies with latest Django'"
_TEST_STEP = "job 'test', step 'Run Tests (${{ matrix.database }}, ${{ matrix.shard }})'"
_LINT_STEP = "job 'lint', step 'Install dependencies'"
_EXTRA_STEP = "job 'extra', step 'Render'"
_POSTGRES_CHECK = "          uv lock --check\n"
_POSTGRES_UNCHECKED = f"{_POSTGRES_STEP}: {_POSTGRES_SYNC} {_UNCHECKED_UPGRADE}"
_POSTGRES_GATED = f"{_POSTGRES_STEP}: {_POSTGRES_SYNC} upgrades in a step that runs past a failure"
_NO_ERREXIT_DEFAULT = "\ndefaults:\n  run:\n    shell: bash -l {0}\n\njobs:\n"
_PWSH_DEFAULT = "\ndefaults:\n  run:\n    shell: pwsh -NoProfile -Command \". '{0}'\"\n\njobs:\n"
_UV_LOCK_MUTATIONS: dict[str, tuple[str, Callable[[str], str], list[str]]] = {
    "lint-sync-drops-locked": (
        "django.yml",
        lambda text: _replace_once(text, _LINT_SYNC, "        run: uv sync\n"),
        ["job 'lint', step 'Install dependencies': uv sync does not carry --locked"],
    ),
    "lint-sync-frozen": (
        "django.yml",
        lambda text: _replace_once(text, _LINT_SYNC, "        run: uv sync --frozen\n"),
        [
            "job 'lint', step 'Install dependencies': uv sync --frozen carries --frozen",
            "job 'lint', step 'Install dependencies': uv sync --frozen does not carry --locked",
        ],
    ),
    "lint-sync-unreadable": (
        "django.yml",
        lambda text: _replace_once(text, _LINT_SYNC, "        run: uv${UV_FLAGS} sync --locked\n"),
        [
            (
                "job 'lint', step 'Install dependencies': uv${UV_FLAGS} sync --locked "
                "names a uv sync this check cannot read"
            ),
        ],
    ),
    "kanban-sync-becomes-pip-sync": (
        "kanban-pages.yml",
        lambda text: _replace_once(text, _KANBAN_SYNC, "        run: uv pip sync req.txt\n"),
        [
            (
                "job 'build', step 'Install dependencies': uv pip sync req.txt "
                "installs a requirements file past uv.lock"
            ),
        ],
    ),
    "job-runs-uv-run-frozen-without-a-sync": (
        "django.yml",
        _add_job("uv run --frozen python x.py"),
        [f"job 'extra', step 'Render': uv run --frozen python x.py {_UNSYNCED_RUN}"],
    ),
    "job-runs-uv-run-locked-without-a-sync": (
        "django.yml",
        _add_job("uv run --locked python x.py"),
        [],
    ),
    "test-run-locked-after-the-pins": (
        "django.yml",
        lambda text: _replace_once(text, "uv run --no-sync pytest", "uv run --locked pytest"),
        [f'{_TEST_STEP}: uv run --locked pytest -o addopts="$addopts" $targets {_PINS_REVERTED}'],
    ),
    "test-run-frozen-after-the-pins": (
        "django.yml",
        lambda text: _replace_once(text, "uv run --no-sync pytest", "uv run --frozen pytest"),
        [f'{_TEST_STEP}: uv run --frozen pytest -o addopts="$addopts" $targets {_PINS_REVERTED}'],
    ),
    "test-run-tolerates-flags-before-no-sync": (
        "django.yml",
        lambda text: _replace_once(
            text,
            "uv run --no-sync pytest",
            "uv run --frozen --no-sync pytest",
        ),
        [],
    ),
    "postgres-sync-locked": (
        "postgres.yml",
        lambda text: _replace_once(text, _POSTGRES_SYNC, f"{_POSTGRES_SYNC} --locked"),
        [f"{_POSTGRES_STEP}: {_POSTGRES_SYNC} --locked carries --locked beside --upgrade-package"],
    ),
    "postgres-drops-the-lock-check": (
        "postgres.yml",
        lambda text: _replace_once(text, _POSTGRES_CHECK, ""),
        [_POSTGRES_UNCHECKED],
    ),
    "postgres-run-after-the-upgrade-sync": (
        "postgres.yml",
        lambda text: _replace_once(
            text,
            "uv run --no-sync django-admin --version",
            "uv run django-admin --version",
        ),
        [],
    ),
    "uv-run-child-no-sync-flag": (
        "django.yml",
        _add_job("uv run python x.py --no-sync"),
        [f"{_EXTRA_STEP}: uv run python x.py --no-sync {_UNSYNCED_RUN}"],
    ),
    "test-run-child-no-sync-after-the-pins": (
        "django.yml",
        lambda text: _replace_once(text, "uv run --no-sync pytest", "uv run pytest --no-sync"),
        [f'{_TEST_STEP}: uv run pytest --no-sync -o addopts="$addopts" $targets {_PINS_REVERTED}'],
    ),
    "uv-run-valued-option-then-locked-without-a-sync": (
        "django.yml",
        _add_job("uv run --python 3.12 --locked python x.py"),
        [],
    ),
    "uv-run-upgrades-a-package": (
        "postgres.yml",
        lambda text: _replace_once(
            text,
            "uv run --no-sync django-admin",
            "uv run --no-sync --upgrade-package Django django-admin",
        ),
        [
            (
                f"{_POSTGRES_STEP}: uv run --no-sync --upgrade-package Django django-admin "
                "--version upgrades past uv.lock"
            ),
        ],
    ),
    "uv-run-upgrades-everything": (
        "django.yml",
        _add_job("uv run --locked -U python x.py"),
        [f"{_EXTRA_STEP}: uv run --locked -U python x.py upgrades past uv.lock"],
    ),
    "quoted-hash-hides-a-frozen-sync": (
        "django.yml",
        _add_job('printf "%s\\n" "a # b"; uv sync --frozen'),
        [
            f"{_EXTRA_STEP}: uv sync --frozen carries --frozen",
            f"{_EXTRA_STEP}: uv sync --frozen does not carry --locked",
        ],
    ),
    "uv-pip-sync-after-a-global-option": (
        "django.yml",
        _add_job("uv pip -q sync req.txt"),
        [f"{_EXTRA_STEP}: uv pip -q sync req.txt installs a requirements file past uv.lock"],
    ),
    "uv-run-after-a-pip-install-after-a-global-option": (
        "django.yml",
        _add_job("uv pip -q install x && uv run python x.py"),
        [
            f"{_EXTRA_STEP}: uv run python x.py {_UNSYNCED_RUN}",
            f"{_EXTRA_STEP}: uv run python x.py {_PINS_REVERTED}",
        ],
    ),
    "postgres-lock-check-or-true": (
        "postgres.yml",
        lambda text: _replace_once(text, _POSTGRES_CHECK, "          uv lock --check || true\n"),
        [_POSTGRES_UNCHECKED],
    ),
    "postgres-lock-check-after-and": (
        "postgres.yml",
        lambda text: _replace_once(text, _POSTGRES_CHECK, "          true && uv lock --check\n"),
        [_POSTGRES_UNCHECKED],
    ),
    "postgres-lock-check-before-and": (
        "postgres.yml",
        lambda text: _replace_once(
            text,
            _POSTGRES_CHECK,
            "          uv lock --check && echo ok\n",
        ),
        [_POSTGRES_UNCHECKED],
    ),
    "postgres-lock-check-after-or": (
        "postgres.yml",
        lambda text: _replace_once(text, _POSTGRES_CHECK, "          false || uv lock --check\n"),
        [_POSTGRES_UNCHECKED],
    ),
    "postgres-lock-check-in-the-background": (
        "postgres.yml",
        lambda text: _replace_once(text, _POSTGRES_CHECK, "          uv lock --check &\n"),
        [_POSTGRES_UNCHECKED],
    ),
    "postgres-lock-check-piped": (
        "postgres.yml",
        lambda text: _replace_once(text, _POSTGRES_CHECK, "          uv lock --check | cat\n"),
        [_POSTGRES_UNCHECKED],
    ),
    "postgres-lock-check-step-has-if": (
        "postgres.yml",
        lambda text: _replace_once(
            text,
            f"        run: |\n{_POSTGRES_CHECK}",
            f"        if: always()\n        run: |\n{_POSTGRES_CHECK}",
        ),
        [_POSTGRES_GATED, _POSTGRES_UNCHECKED],
    ),
    "postgres-lock-check-step-continues-on-error": (
        "postgres.yml",
        lambda text: _replace_once(
            text,
            f"        run: |\n{_POSTGRES_CHECK}",
            f"        continue-on-error: true\n        run: |\n{_POSTGRES_CHECK}",
        ),
        [_POSTGRES_UNCHECKED],
    ),
    "postgres-lock-check-in-its-own-step": (
        "postgres.yml",
        lambda text: _replace_once(
            text,
            f"        run: |\n{_POSTGRES_CHECK}",
            (
                "        run: uv lock --check\n"
                "      - name: Install dependencies with latest Django\n        run: |\n"
            ),
        ),
        [],
    ),
    "postgres-upgrade-step-has-if": (
        "postgres.yml",
        lambda text: _replace_once(
            text,
            f"        run: |\n{_POSTGRES_CHECK}",
            (
                "        run: uv lock --check\n"
                "      - name: Install dependencies with latest Django\n"
                "        if: always()\n        run: |\n"
            ),
        ),
        [_POSTGRES_GATED],
    ),
    "postgres-upgrade-step-has-a-matrix-if": (
        "postgres.yml",
        lambda text: _replace_once(
            text,
            f"        run: |\n{_POSTGRES_CHECK}",
            (
                "        run: uv lock --check\n"
                "      - name: Install dependencies with latest Django\n"
                "        if: matrix.x == 'y'\n        run: |\n"
            ),
        ),
        [],
    ),
    "postgres-lock-check-after-the-sync": (
        "postgres.yml",
        lambda text: _replace_once(
            text,
            f"{_POSTGRES_CHECK}          {_POSTGRES_SYNC}\n",
            f"          {_POSTGRES_SYNC}\n{_POSTGRES_CHECK}",
        ),
        [_POSTGRES_UNCHECKED],
    ),
    "postgres-lock-check-in-another-job": (
        "postgres.yml",
        lambda text: _replace_once(
            _replace_once(text, _POSTGRES_CHECK, ""),
            "\n  test-postgres:\n",
            (
                "\n  lockcheck:\n    runs-on: ubuntu-latest\n    steps:\n"
                "      - name: Check\n        run: uv lock --check\n\n  test-postgres:\n"
            ),
        ),
        [_POSTGRES_UNCHECKED],
    ),
    "postgres-lock-check-redirects-stderr": (
        "postgres.yml",
        lambda text: _replace_once(text, _POSTGRES_CHECK, "          uv lock --check 2>&1\n"),
        [],
    ),
    "postgres-lock-check-redirects-both-streams": (
        "postgres.yml",
        lambda text: _replace_once(
            text,
            _POSTGRES_CHECK,
            "          uv lock --check &>lock.log\n",
        ),
        [],
    ),
    "postgres-lock-check-in-a-one-line-if": (
        "postgres.yml",
        lambda text: _replace_once(
            text,
            _POSTGRES_CHECK,
            "          if true; then uv lock --check; fi\n",
        ),
        [_POSTGRES_UNCHECKED],
    ),
    "postgres-lock-check-in-an-if-block": (
        "postgres.yml",
        lambda text: _replace_once(
            text,
            _POSTGRES_CHECK,
            "          if true; then\n            uv lock --check\n          fi\n",
        ),
        [_POSTGRES_UNCHECKED],
    ),
    "postgres-lock-check-as-an-if-condition": (
        "postgres.yml",
        lambda text: _replace_once(
            text,
            _POSTGRES_CHECK,
            "          if uv lock --check; then echo ok; fi\n",
        ),
        [_POSTGRES_UNCHECKED],
    ),
    "postgres-lock-check-negated": (
        "postgres.yml",
        lambda text: _replace_once(text, _POSTGRES_CHECK, "          ! uv lock --check\n"),
        [_POSTGRES_UNCHECKED],
    ),
    "postgres-lock-check-after-a-trailing-or": (
        "postgres.yml",
        lambda text: _replace_once(
            text,
            _POSTGRES_CHECK,
            "          true ||\n          uv lock --check\n",
        ),
        [_POSTGRES_UNCHECKED],
    ),
    "postgres-lock-check-after-set-plus-e": (
        "postgres.yml",
        lambda text: _replace_once(
            text,
            _POSTGRES_CHECK,
            "          set +e\n          uv lock --check\n",
        ),
        [_POSTGRES_UNCHECKED],
    ),
    "postgres-lock-check-after-another-command": (
        "postgres.yml",
        lambda text: _replace_once(text, _POSTGRES_CHECK, "          echo x; uv lock --check\n"),
        [_POSTGRES_UNCHECKED],
    ),
    "postgres-lock-check-then-a-semicolon": (
        "postgres.yml",
        lambda text: _replace_once(text, _POSTGRES_CHECK, "          uv lock --check; echo ok\n"),
        [],
    ),
    "postgres-lock-check-under-a-shell-without-errexit": (
        "postgres.yml",
        lambda text: _replace_once(text, "\njobs:\n", _NO_ERREXIT_DEFAULT),
        [_POSTGRES_UNCHECKED],
    ),
    "postgres-lock-check-under-a-pwsh-default": (
        "postgres.yml",
        lambda text: _replace_once(text, "\njobs:\n", _PWSH_DEFAULT),
        [_POSTGRES_UNCHECKED],
    ),
    "postgres-job-shell-bash-overrides-the-default": (
        "postgres.yml",
        lambda text: _replace_once(
            _replace_once(text, "\njobs:\n", _NO_ERREXIT_DEFAULT),
            "\n  test-postgres:\n",
            "\n  test-postgres:\n    defaults:\n      run:\n        shell: bash\n",
        ),
        [],
    ),
    "postgres-step-shell-with-errexit-overrides-the-default": (
        "postgres.yml",
        lambda text: _replace_once(
            _replace_once(text, "\njobs:\n", _NO_ERREXIT_DEFAULT),
            f"        run: |\n{_POSTGRES_CHECK}",
            f"        shell: bash -eo pipefail {{0}}\n        run: |\n{_POSTGRES_CHECK}",
        ),
        [],
    ),
    "postgres-lock-check-as-an-echo-argument": (
        "postgres.yml",
        lambda text: _replace_once(text, _POSTGRES_CHECK, "          echo uv lock --check\n"),
        [_POSTGRES_UNCHECKED],
    ),
    "postgres-lock-check-after-prefixes": (
        "postgres.yml",
        lambda text: _replace_once(
            text,
            _POSTGRES_CHECK,
            "          X=1 env time uv lock --check\n",
        ),
        [],
    ),
    "job-runs-uv-add": (
        "django.yml",
        _add_job("uv add x"),
        [f"{_EXTRA_STEP}: uv add x edits pyproject.toml and uv.lock"],
    ),
    "job-runs-uv-remove": (
        "django.yml",
        _add_job("uv remove x"),
        [f"{_EXTRA_STEP}: uv remove x edits pyproject.toml and uv.lock"],
    ),
    "job-runs-uv-export": (
        "django.yml",
        _add_job("uv export -o r.txt"),
        [f"{_EXTRA_STEP}: uv export -o r.txt may re-lock without --locked or --frozen"],
    ),
    "job-runs-uv-tree": (
        "django.yml",
        _add_job("uv tree"),
        [f"{_EXTRA_STEP}: uv tree may re-lock without --locked or --frozen"],
    ),
    "job-runs-uv-version": ("django.yml", _add_job("uv version"), []),
    "job-runs-uv-version-bump": (
        "django.yml",
        _add_job("uv version --bump patch"),
        [f"{_EXTRA_STEP}: uv version --bump patch may re-lock without --locked or --frozen"],
    ),
    "job-runs-uv-version-value": (
        "django.yml",
        _add_job("uv version 0.2.0"),
        [f"{_EXTRA_STEP}: uv version 0.2.0 may re-lock without --locked or --frozen"],
    ),
    "job-runs-uv-export-frozen": ("django.yml", _add_job("uv export --frozen -o r.txt"), []),
    "job-runs-uv-tree-locked": ("django.yml", _add_job("uv tree --locked"), []),
    "workflow-env-sets-uv-frozen": (
        "django.yml",
        lambda text: _replace_once(
            text,
            "\npermissions:\n",
            "\nenv:\n  UV_FROZEN: 1\n\npermissions:\n",
        ),
        ["workflow env sets UV_FROZEN"],
    ),
    "job-env-sets-uv-no-sync": (
        "django.yml",
        lambda text: _replace_once(
            text,
            "\n  lint:\n",
            "\n  lint:\n    env:\n      UV_NO_SYNC: 1\n",
        ),
        ["job 'lint' env sets UV_NO_SYNC"],
    ),
    "step-env-sets-uv-locked": (
        "django.yml",
        lambda text: _replace_once(
            text,
            _LINT_SYNC,
            f"        env:\n          UV_LOCKED: 1\n{_LINT_SYNC}",
        ),
        [f"{_LINT_STEP} env sets UV_LOCKED"],
    ),
    "command-prefix-sets-uv-frozen": (
        "django.yml",
        lambda text: _replace_once(
            text,
            _LINT_SYNC,
            "        run: UV_FROZEN=1 uv sync --locked\n",
        ),
        [f"{_LINT_STEP}: UV_FROZEN=1 uv sync --locked sets UV_FROZEN"],
    ),
    "export-sets-uv-no-sync": (
        "django.yml",
        _add_job("export UV_NO_SYNC=1"),
        [f"{_EXTRA_STEP}: export UV_NO_SYNC=1 sets UV_NO_SYNC"],
    ),
    "job-runs-a-bare-uv-lock": (
        "django.yml",
        _add_job("uv lock"),
        [f"{_EXTRA_STEP}: uv lock is not a plain uv lock --check"],
    ),
    "job-runs-uv-lock-upgrade-package": (
        "django.yml",
        _add_job("uv lock --check -P Django"),
        [
            f"{_EXTRA_STEP}: uv lock --check -P Django is not a plain uv lock --check",
        ],
    ),
    "lint-sync-upgrades-everything": (
        "django.yml",
        lambda text: _replace_once(text, _LINT_SYNC, "        run: uv sync --locked -U\n"),
        [f"{_LINT_STEP}: uv sync --locked -U carries --upgrade"],
    ),
    "postgres-sync-upgrades-everything": (
        "postgres.yml",
        lambda text: _replace_once(text, _POSTGRES_SYNC, f"{_POSTGRES_SYNC} --upgrade"),
        [f"{_POSTGRES_STEP}: {_POSTGRES_SYNC} --upgrade carries --upgrade"],
    ),
    "step-runs-a-local-action": (
        "django.yml",
        lambda text: _replace_once(
            text,
            "      - name: Set up Python 3.12\n",
            (
                "      - name: Local\n        uses: ./.github/actions/setup\n"
                "      - name: Set up Python 3.12\n"
            ),
        ),
        ["job 'lint', step 'Local' runs the local action ./.github/actions/setup"],
    ),
    "postgres-sync-attached-short-upgrade": (
        "postgres.yml",
        lambda text: _replace_once(
            text,
            _POSTGRES_SYNC,
            "uv sync --python 3.14 --group pg -PDjango",
        ),
        [],
    ),
}


@pytest.mark.parametrize("mutation", list(_UV_LOCK_MUTATIONS))
def test_the_uv_lock_check_judges_a_mutated_workflow(mutation: str) -> None:
    """Each mutation of a workflow's uv commands yields exactly its own problems, a harmless one none."""
    name, mutate, expected = _UV_LOCK_MUTATIONS[mutation]
    text = (WORKFLOW_DIR / name).read_text(encoding="utf-8")
    mutated = mutate(text)

    assert mutated != text
    assert _uv_lock_problems(mutated) == expected


#: The pre-commit config, whose local hooks the rows below read.
HOOKS_CONFIG = REPO_ROOT / ".pre-commit-config.yaml"


def _hooks() -> list[YAMLMapping]:
    """Every local pre-commit hook, in run order."""
    config = parse_workflow(HOOKS_CONFIG.read_text(encoding="utf-8"), HOOKS_CONFIG.name)
    return [
        yaml_mapping(hook)
        for repo in json_list(config, "repos")
        for hook in json_list(repo, "hooks")
    ]


def _hook(name: str) -> YAMLMapping:
    """The hook whose id is ``name``."""
    [hook] = [hook for hook in _hooks() if hook.get("id") == name]
    return hook


def _workflow_audit(caller: str) -> list[str]:
    """The ``zizmor`` command the hook runs on two workflows, or the gate on all of them."""
    if caller == "hook":
        prefix, runner, *command = shlex.split(str(_hook("zizmor")["entry"]))
        assert (prefix, runner) == ("uv", "run")
        return [*command, ".github/workflows/django.yml", ".github/workflows/postgres.yml"]
    [line] = [line for line in LINT_COMMANDS if line.startswith("zizmor ")]
    return shlex.split(line)


@pytest.mark.skipif(
    sys.version_info < (3, 11),
    reason="pyproject.toml installs zizmor only for python_version >= '3.11'",
)
@pytest.mark.parametrize("caller", ["hook", "gate"])
def test_the_workflow_audit_refuses_a_workflow_that_does_not_parse(
    tmp_path: Path,
    caller: str,
) -> None:
    """A broken workflow fails the hook and the gate's lint list (CI's own), beside a valid one.

    zizmor's default skips a file it cannot parse with a warning and exit 0, and the one row
    that parses every workflow runs inside the workflow that would be broken.
    """
    workflows = tmp_path / ".github" / "workflows"
    workflows.mkdir(parents=True)
    _ = shutil.copy(WORKFLOW_DIR / "postgres.yml", workflows / "postgres.yml")
    broken = workflows / "django.yml"
    text = (WORKFLOW_DIR / "django.yml").read_text(encoding="utf-8")
    step = "      - name: Ruff Check\n"
    assert text.count(step) == 1
    command = _workflow_audit(caller)
    command[0] = str(Path(sysconfig.get_path("scripts")) / command[0])
    environment = {**os.environ, "ZIZMOR_OFFLINE": "true"}

    codes: list[int] = []
    for body in (text, text.replace(step, step[1:])):
        broken.write_text(body, encoding="utf-8")
        audit = subprocess.run(
            command,
            cwd=tmp_path,
            env=environment,
            capture_output=True,
            check=False,
        )
        codes.append(audit.returncode)
    assert codes == [0, 1]


@pytest.mark.parametrize(
    "path",
    [
        "pyproject.toml",
        "uv.lock",
        ".gitignore",
        "examples/fakeshop/ruff.toml",
        "docs/.ruff.toml",
    ],
)
def test_a_ruff_config_or_lock_change_alone_checks_every_file(path: str) -> None:
    """Whatever moves ruff's verdict on an unstaged file runs both ruff gates over the tree."""
    hook = _hook("ruff-whole-tree")
    assert re.search(str(hook["files"]), path)
    assert hook["pass_filenames"] is False
    whole_tree = [line for line in LINT_COMMANDS if line.startswith("ruff ")]
    assert shlex.split(str(hook["entry"])) == [
        "uv",
        "run",
        "sh",
        "-c",
        " && ".join(whole_tree),
    ]


@pytest.mark.parametrize(
    "path",
    [
        "tests/test_new.py",
        "KANBAN.md",
        "docs/spec-999-topic-9_9_9.md",
        "docs/SPECS/appx/spec-999-topic-9_9_9-terms.csv",
    ],
)
def test_the_source_rules_hook_runs_the_lint_step_on_every_input_the_rules_read(path: str) -> None:
    hook = _hook("source-rules")
    assert re.search(str(hook["files"]), path)
    assert hook["pass_filenames"] is False
    command = str(hook["entry"]).removeprefix("uv run ")
    assert command == "python scripts/check_source_rules.py"
    assert command in LINT_COMMANDS


@pytest.mark.parametrize(
    "path",
    [
        "examples/fakeshop/apps/library/models.py",
        "examples/fakeshop/apps/library/migrations/0002_new.py",
        "examples/fakeshop/config/settings.py",
        "uv.lock",
    ],
)
def test_the_missing_migrations_hook_runs_the_lint_step_on_every_input(path: str) -> None:
    hook = _hook("missing-migrations")
    assert re.search(str(hook["files"]), path)
    assert hook["pass_filenames"] is False
    command = str(hook["entry"]).removeprefix("uv run ")
    assert "makemigrations --check --dry-run" in command
    assert command in LINT_COMMANDS


#: Files the project's ruff config excludes, each holding source ``ruff format`` would change.
RUFF_EXCLUDED_FILES = (
    ("docs/example.md", "# Example\n\n```python\nx = [1,2 ,3]\n```\n"),
    ("hunt-ws/copy/example.py", "x = [1,2 ,3]\n"),
)


def _ruff_format(
    root: Path,
    *args: str,
    stdin: str | None = None,
) -> subprocess.CompletedProcess[str]:
    """Run ``ruff format`` with ``args`` in ``root``, which holds a copy of this pyproject."""
    shutil.copy(REPO_ROOT / "pyproject.toml", root / "pyproject.toml")
    return subprocess.run(
        [
            sys.executable,
            "-m",
            "ruff",
            "format",
            *args,
        ],
        cwd=root,
        input=stdin,
        capture_output=True,
        text=True,
        check=False,
    )


@pytest.mark.parametrize("mode_args", [["--check"], []], ids=["check", "write"])
@pytest.mark.parametrize(
    ("relative", "text"),
    RUFF_EXCLUDED_FILES,
    ids=[relative for relative, _ in RUFF_EXCLUDED_FILES],
)
def test_ruff_format_skips_an_excluded_file_named_explicitly(
    tmp_path: Path,
    relative: str,
    text: str,
    mode_args: list[str],
) -> None:
    """A path ruff's config excludes stays unformatted when it is named, not only when walked.

    Fenced Python in a ``.md`` is verbatim example content and a ``hunt-ws/`` tree is
    evidence kept as found. A directory run skips both through ``exclude`` /
    ``extend-exclude``; ``force-exclude`` makes a named path (a touched-paths format
    run) skip them too, checked or written.
    """
    path = tmp_path / relative
    path.parent.mkdir(parents=True)
    path.write_text(text, encoding="utf-8")

    result = _ruff_format(tmp_path, *mode_args, relative)

    assert result.returncode == 0, result.stdout + result.stderr
    assert path.read_text(encoding="utf-8") == text


@pytest.mark.parametrize(
    ("relative", "text"),
    RUFF_EXCLUDED_FILES,
    ids=[relative for relative, _ in RUFF_EXCLUDED_FILES],
)
def test_ruff_format_echoes_an_excluded_stdin_filename_unchanged(
    tmp_path: Path,
    relative: str,
    text: str,
) -> None:
    """``--stdin-filename`` naming an excluded path echoes the text back unformatted.

    ``force-exclude`` binds the stdin spelling as it binds a named path
    (``test_ruff_format_skips_an_excluded_file_named_explicitly``).
    """
    path = tmp_path / relative
    path.parent.mkdir(parents=True)
    path.write_text(text, encoding="utf-8")

    result = _ruff_format(tmp_path, "--stdin-filename", relative, "-", stdin=text)

    assert (result.returncode, result.stdout) == (0, text), result.stderr


def test_ruff_format_still_checks_a_named_python_file(tmp_path: Path) -> None:
    """Control: the same config and invocation report a named, non-excluded ``.py``."""
    (tmp_path / "example.py").write_text("x = [1,2 ,3]\n", encoding="utf-8")
    result = _ruff_format(tmp_path, "--check", "example.py")
    assert result.returncode == 1, result.stdout + result.stderr


def test_basedpyright_excludes_every_tree_ruff_excludes() -> None:
    """Each ``[tool.ruff] extend-exclude`` name is a ``**/<name>`` ``[tool.basedpyright]`` exclude.

    basedpyright does not read ``.gitignore``, so an untracked evidence tree ruff skips
    would be type-checked as a second repo unless its own ``exclude`` names it too.
    ruff matches an unanchored name at any depth; basedpyright anchors a bare entry at
    the root, so only the ``**/`` spelling excludes the same trees.
    """
    document = object_result(tomli.loads, (REPO_ROOT / "pyproject.toml").read_text("utf-8"))
    exclude = set(map(str, json_list(document, "tool", "basedpyright", "exclude")))
    names = ruff_excluded_names()

    assert names
    assert [name for name in names if f"**/{name}" not in exclude] == []


def test_typos_excludes_every_tree_ruff_excludes(tmp_path: Path) -> None:
    """A misspelling in an evidence tree ruff skips, at any depth, is not reported.

    The tree is an untracked copy kept as found, which git does not ignore, so typos walks
    it unless its own ``extend-exclude`` names it. The same file outside such a tree fails.
    """
    _ = shutil.copy(REPO_ROOT / "pyproject.toml", tmp_path / "pyproject.toml")
    misspelt = "catagory"
    names = ruff_excluded_names()
    for name in names:
        for folder in (tmp_path / name / "copy", tmp_path / "docs" / name):
            folder.mkdir(parents=True)
            _ = (folder / "a.md").write_text(misspelt, encoding="utf-8")

    def typos() -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [str(Path(sys.executable).parent / "typos"), "--format", "brief"],
            cwd=tmp_path,
            capture_output=True,
            text=True,
            check=False,
        )

    assert names
    excluded = typos()
    assert excluded.returncode == 0, excluded.stdout + excluded.stderr
    _ = (tmp_path / "docs" / "a.md").write_text(misspelt, encoding="utf-8")
    assert typos().returncode == 2

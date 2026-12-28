"""Run manifest-driven failability proofs: mutate a boundary, run, restore, prove.

Mechanizes ``docs/builder/BUILD.md`` "Failability proofs: prove the test can
fail". A passing suite is evidence only if it could have failed, so each new
boundary owes one loop: transiently remove the boundary, observe which test
rows fail, restore, and prove the restore by byte comparison.

A loop kept as prose and executed by hand is how a proof gets written from
memory and how a revert gets asserted rather than proved. Everything this
script emits is measured in the same process that made the mutation.

Deliberate properties, each one a hand-run failure mode this encodes away:

* **No ``git``.** Not for the mutation, not for the restore, not for the proof.
  The working tree is legitimately dirty during a build, so an empty
  ``git diff`` is unachievable and ``git checkout -- <path>`` would destroy the
  builder's own change. The restore target is a copy taken *before* mutating.
* **Anchors, not line numbers.** A proof entry locates its site by an exact
  substring that must match **exactly once**. Zero or several matches aborts
  that entry before anything is written, so a mutation can never stack or land
  somewhere unintended.
* **Node ids, not just a count.** "The number of failing rows" is
  scope-sensitive: a wider focused scope inflates it, which silently moves a
  boundary across the mandatory independent re-run floor. Recording the node ids
  and the scope as run makes two independent measurements comparable by set
  difference instead of by number.
* **One mutation live at a time**, restored in a ``finally``, with the restore
  proved by byte comparison before the next entry starts. A restore that cannot
  be proved stops the run loudly instead of continuing.
* **A stop signal restores before it stops.** ``SIGINT``, ``SIGTERM``,
  ``SIGHUP`` and ``SIGQUIT`` (Ctrl-C; ``kill``, ``timeout`` or a CI cancel; a
  closed terminal; Ctrl-backslash) never unwind from wherever they land. The
  handler records the signal and forwards it to the running scope, which runs in
  a session of its own, so signalling its process group reaches pytest, every
  xdist worker and whatever they started together, each exactly once. The
  scope is pytest itself, started in the environment ``uv run`` resolves but
  not under ``uv run`` (``scripts/_stop_signals.py::uv_run_launch``): uv
  would sit in that group and hand pytest each stop a second time, ``SIGINT``
  about 0.2 s later, and a second ``SIGINT`` aborts a teardown still running.
  ``SIGINT`` starts pytest's teardown, which is allowed to finish; ``SIGTERM``,
  ``SIGHUP`` and ``SIGQUIT`` end pytest without one, since pytest installs no
  handler for them. A stop signal that arrives at least
  ``STOP_REPEAT_GRACE`` (one second) after the first kills that group
  outright; one inside that window is the same stop delivered twice (``uv
  run`` forwards a Ctrl-C the terminal already sent to the whole foreground
  group when it runs this script) and sends nothing. The run waits for the
  whole group, so nothing is left reading the tree. The run stops where that
  scope returns: before anything is mutated when the baseline was cut short, after the
  ``finally`` has restored and proved every file when the mutant run was. It
  writes no record, since the cut-short run measured nothing, and ends by that
  signal, as an unhandled one would, when the interpreter runs this script
  directly (:func:`main` itself returns ``128 + N``, and so does ``uv run``). A
  signal that lands during a restore waits for the restore; one that lands after
  the last scope has nothing left to stop. A signal the run inherited as ignored
  (``nohup`` for ``SIGHUP``, a background job for ``SIGINT``) stays ignored and
  stops nothing. Only an end no process can intercept (``SIGKILL``, an
  interpreter crash) still leaves a mutation live.
* **A crash leaves evidence where every later run looks.** Each repository
  root has one state directory, ``<state home>/prove_failability/tree-<digest>``,
  the digest naming the root and the state home (:func:`state_home`) being
  ``.work/state`` of the shared checkout, or ``$DSF_STATE_HOME`` when that is an
  absolute path; the directories the run
  creates there are mode ``0700``. Nothing a run is given moves it: not
  ``--scratch-root``, not the manifest, not ``TMPDIR``. While a mutation is live
  it holds the pristine copies and an ``ACTIVE-MUTATION.json`` marker naming the
  mutated file and the pristine copy that restores it, so the restore source
  lives as long as the marker does, past a ``TMPDIR`` purge or a reboot that
  empties ``/tmp``. A marker found there refuses every later run against that
  tree, whatever scratch root it uses, until it is resolved; a crashed run's
  mutated bytes are never copied as the next run's pristine. Once every file's
  restore is proved the marker is deleted first, then the copies move to the
  scratch directory, then the tree's state directory is removed, so at rest it
  does not exist; a run that finds no marker there first deletes any copies a
  run killed outside that window left. A restore that could not be proved
  leaves the copies and the markers in it. ``prove_failability`` must be a real
  directory owned by this user, or the run is refused. The run header, the
  markdown record and ``--json`` all name the marker. ``scripts/workspace.py``
  removes a copy's state directory (:func:`tree_state_directory`) when ``gc``
  deletes the copy, and when it mirrors the copy back to the shared tree,
  after restoring from the marker's pristine copies, byte compared, every
  marked file under the ``.venv`` the mirror keeps. A marker it cannot read,
  or a restore it cannot prove, leaves the state directory in place (with a
  notice) while the resync completes, so this script's own refusal still
  guards later runs against that copy.
* **Scratch is per tree and holds what a run observed.** The probe plugin, the
  raw run logs and the pristine copies of proved restores go to
  ``<root>/tree-<digest>`` under ``--scratch-root`` (or the manifest's
  ``scratch_root``), and to ``failability-<uid>/tree-<digest>`` under the system
  temporary directory (``TMPDIR``) when no root is given, so workspace copies
  sharing one root stay disjoint and every run against one tree reuses its own
  directory, one run at a time under the lock; a later run against the same
  tree and scratch root overwrites the earlier run's logs and pristine copies.
  The scratch directory may not overlap the state directory. The default
  ``failability-<uid>`` directory is per user, named by the numeric uid, and
  created mode ``0700``; a symlink or another user's directory there refuses
  the run, since other users may write to the temporary directory.
* **One run per tree.** Every run, with or without ``--scratch-root``, holds an
  exclusive ``flock`` on the repository root directory it mutates from before
  it resolves its scratch directory until the run ends, so a second concurrent run
  against the same tree is refused before it copies, runs or writes anything.
  The lock is the kernel's: it is taken in one call, so no reader ever sees
  half of it, and it is released when the holding process exits however it
  exits, so no lock is ever stale and none is ever taken over. No file is
  created or deleted for it. Holding it also means a marker this run finds was
  left by a run that is no longer running. ``flock`` makes the tool POSIX only,
  as ``scripts/workspace.py`` is.
* **The pre-mutation baseline is not optional.** ``BUILD.md`` "What gets
  recorded" requires the pre-mutation state of the same scope, so every scope is
  run unmutated first and already-failing rows are differenced out. In a tree
  legitimately dirty with several cohorts' work, one pre-existing failing row
  inflates the count and can make a genuinely 0-row boundary read as pinned -
  the exact fail-open the acceptance rule exists to catch. ``--no-baseline``
  exists for a quick local probe and then refuses ``--output``: a report missing
  a mandatory field is not an ``ARTIFACT.md`` record.
* **Collection or setup errors invalidate the count.** Rows that never ran
  cannot fail, so an error-bearing run is not evidence of anything - it is
  reported as an invalid count and fails the exit code, never footnoted.
* **A pytest exit code outside ``{0, 1}`` is an invalid count too**, in the
  baseline run and the mutant run alike. Exit ``5`` (nothing collected - a
  mistyped scope path or a node id that no longer exists), ``4`` (usage error),
  ``2`` (interrupted) and ``3`` (internal error) each emit zero ``FAILED``
  lines, which is textually indistinguishable from "the boundary is unpinned".
  Recording that as a measured 0 and handing it the ``why 0`` slot is how a
  scope typo becomes an accepted harness limitation, so the exit code is read as
  a validity channel and routed through the same machinery as a collection
  error. A baseline that could not run is no reference to difference against.
* **A narrowed run says so in its own report.** ``--only`` selects a subset, and
  a block textually identical to a complete run's would make
  ``--only 3 --output`` a record covering one boundary of twenty that
  reads as an ``ARTIFACT.md`` ``### Failability proofs`` subsection, which
  requires one entry per new boundary. ``--only`` is not refused ``--output``
  the way ``--no-baseline`` is, because it has a legitimate use the other lacks
  (Worker-3's mandatory independent re-run covers a *subset*, and that re-run is
  recorded): a narrowed run is a truthful record of fewer boundaries, whereas a
  baseline-less one is a record missing a mandatory field. Instead the block is
  labelled **PARTIAL RECORD** immediately under its heading, again as its last
  line, and structurally in the ``#`` column - which carries manifest positions,
  not sequence numbers - and it names every manifest entry it did not prove.
* **The record names the file that was actually mutated**, and a ``label`` whose
  leading path segment disagrees with ``target`` is refused. ``label`` is free
  manifest text while ``target`` is separately resolved, so an entry labelled
  ``package/views.py::Mixin.method`` carrying ``"target": "tests/test_views.py"``
  emitted a record claiming a production boundary had been removed while the
  mutation landed in a test file. A label need not carry a path at all (a bare
  symbol is a legitimate shape), so absence is accepted and only disagreement is
  refused - and the resolved target is rendered in the block either way.
* **A scope may not stop the run early.** ``-x`` (bundled or alone),
  ``--exitfirst`` and ``--maxfail`` are refused alongside ``--cov``: the rows
  after the cut never run and cannot fail, so the recorded count belongs to a
  different row set than the scope it names, and the cut falls in a different
  place in the unmutated run than in the mutated one. Because the fragment
  travels in the recorded scope, an independent re-run reproduces the same wrong
  number - two measurements agreeing on it rather than differing.

Manifest format (JSON; every string field may also be given as a list of
lines, which is joined with newlines so multi-line blocks stay readable)::

    {
      "scratch_root": "<scratch>/failability-proofs",  // optional
      "proofs": [
        {
          "label": "package/views.py::Mixin.method",   // symbol-qualified path; a
                                                     // leading path must be the target
          "target": "package/views.py",                // repo-relative
          "anchor": ["        if not gate(request):", "            return"],
          "replacement": "        return",             // or "delete": true
          "mutation": "the gate body replaced by a no-op",   // optional prose;
                                                     // ACCOMPANIES the derived
                                                     // anchor -> replacement,
                                                     // never replaces it
          "scope": ["tests/test_views.py"]              // pytest arguments
        }
      ]
    }

Every field below is optional, and an entry that uses none of them is graded
exactly as above.

* ``"expect_failing": [<node id or glob>, ...]`` declares the failing set the
  mutation must produce. When present it replaces the row-count grading: the
  verdict is "observed attributable failures == declared set" (every pattern
  matches at least one attributable failing row, every attributable failing
  row matches some pattern; a pattern matches a node id when it is equal to it,
  when ``fnmatch`` matches it, or when ``fnmatch`` matches it with every ``[``
  read literally, so ``tests/test_x.py::test_x[*]`` names every parametrized
  row of ``test_x`` and ``test_x[a-*]`` the rows whose id starts ``a-``, while
  a character class such as ``test_[ab]`` still works). The weakly-pinned and
  re-run-floor arithmetic is not applied, so one query-count test failing
  ``assert 6 == 1`` is a complete proof when it is the row the proof names.
  ``[]`` is a behaviour-preservation proof: the mutation (usually a revert)
  must make no row fail.
* ``"isolates": "<node id>"`` declares a row-isolation proof: the mutation
  exists to make exactly one named row fail, and a second failing row would
  falsify it. The verdict is **row isolated** when the attributable failing
  set is exactly that node id (compared by equality, never as a glob), and
  **ROW ISOLATION NOT MET** naming the declared row when it did not fail and
  every extra row that did. Like ``expect_failing``, which it excludes, it
  replaces the row-count grading, so a successful one-row proof is never
  **WEAKLY PINNED**; an entry without either field is a boundary proof graded
  by the weakly-pinned arithmetic.
* ``"pre_image": "<file>"`` with ``target`` replaces the target's bytes
  wholesale with a saved pre-image (for example ``git show <base>:<path>``
  written to a file by the caller). Refused when the pre-image equals the
  current bytes.
* ``"reverse_patch": "<file>"`` reverts a unified diff (``git diff <base> --
  <paths>`` saved to a file) with a pure-Python hunk applier: each hunk's
  post-image must occur in the current file exactly once (several occurrences
  are resolved only by the hunk header's own position), and is replaced by its
  pre-image. With ``target`` only that file's section is applied; without it
  every file section in the diff becomes a site. A diff that creates or deletes
  a file is refused.
* ``"sites": [<site>, ...]`` mutates several places together: each site is an
  object with ``target`` plus exactly one of ``anchor`` (with ``replacement`` or
  ``delete``), ``pre_image`` or ``reverse_patch``. All sites are applied before
  the mutant run and every mutated file is restored and byte-compared in the
  ``finally``. An entry with ``sites`` carries no top-level ``target``,
  ``anchor``, ``replacement``, ``delete``, ``pre_image`` or ``reverse_patch``.
  Several anchor sites may share a target (applied in order); a pre-image or
  reverse-patch site may not share its target with another site.

``pre_image`` and ``reverse_patch`` paths are resolved against the manifest's
directory when relative.

Every run carries a small pytest plugin written into the scratch root (``-p``
plus ``PYTHONPATH``), so what the record says the run imported is observed by
the pytest process itself, never by a sibling interpreter: the package
``__file__``, every configured database ``NAME``, ``sys.executable`` and the
working directory, from the controller and every xdist worker, plus the crash
line (``path:line: message``) of every failing row. A run whose package
``__file__`` lies outside the repository root measured another tree and is an
invalid count. Pristine and mutated files are recorded by git blob id
(computed as ``git hash-object`` computes it, without invoking git).

Usage::

    uv run python scripts/prove_failability.py <manifest.json>
    uv run python scripts/prove_failability.py <manifest.json> --check-anchors-only
    uv run python scripts/prove_failability.py <manifest.json> --only B --only 4
    uv run python scripts/prove_failability.py <manifest.json> --no-baseline
    uv run python scripts/prove_failability.py <manifest.json> --output proofs.md
    uv run --directory "$WS" python "$WS/scripts/prove_failability.py" <manifest.json>
        --workspace "$WS" --scratch-root <scratch>/proofs --json <scratch>/proofs.json

``--workspace PATH`` refuses to run unless the repository root this script
resolves from its own location is PATH or lies under it, and holds no ``.git``
(a workspace copy is taken without one), so the shared checkout cannot be
mutated by a command meant for a copy; it also makes a run without observed
provenance an invalid count. ``--json PATH`` writes the machine-readable
record: every site's full mutation text and unified diff, blob ids before,
mutated and after, both runs' exit codes, failing and erroring ids, crash
lines, provenance and wall time, the declared and observed sets, and the
verdict.

Exit codes: ``0`` every entry proved, no boundary weakly pinned, every declared
``expect_failing`` and ``isolates`` met, and no collection or setup error; ``1``
at least one entry is weakly pinned, misses its declared ``expect_failing`` or
``isolates``, carries a collection/setup error or a pytest exit code outside
``{0, 1}`` (so its count is not a valid count), or its anchor did not match
exactly once, or the manifest is unusable, or ``--output`` was asked for without
a baseline, or ``--workspace`` refused the root, or the scope's executable
(``uv``) is not on ``PATH`` (refused before anything is mutated, run or written;
``--check-anchors-only`` runs no scope and needs none), or ``uv run`` cannot
resolve the environment the scopes run in, or pytest is not in it (refused
before anything is mutated or run), or another run holds this
tree's lock, or a crashed run's marker is unresolved; ``3`` a restore could not
be proved (the tree may still hold a mutation - read the marker files the run
leaves in the tree's state directory; the partial report is still written to
``--output`` and ``--json``); ``128 + N`` the stop signal ``N`` (``130`` SIGINT,
``143`` SIGTERM, ``129`` SIGHUP, ``131`` SIGQUIT) ended the run after every
mutation it made was restored and proved, and no record was written. When the interpreter runs this
script directly, such a run then ends by that signal (a shell reports the same
``128 + N``; a ``subprocess`` parent sees ``-N``), so a calling loop stops as it
would for any process the signal ended. Under ``uv run``, uv exits ``128 + N``.
"""

from __future__ import annotations

import argparse
import contextlib
import dataclasses
import difflib
import filecmp
import fnmatch
import hashlib
import io
import json
import operator
import os
import re
import shutil
import signal
import stat
import subprocess
import sys
import tempfile
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from itertools import takewhile
from pathlib import Path
from typing import TYPE_CHECKING, NoReturn

try:
    import _git
    import _locks
    import _stop_signals
except ModuleNotFoundError:  # imported as ``scripts.prove_failability`` (repo root on path)
    from scripts import _git, _locks, _stop_signals

if TYPE_CHECKING:
    from collections.abc import Callable, Generator, Sequence
    from types import FrameType

    from typing_extensions import TypeIs

REPO_ROOT = _git.CHECKOUT_ROOT
# ``json.loads`` returns ``Any``; this alias hands callers an ``object`` to narrow.
_loads: Callable[[str], object] = json.loads
# Replaces the state home (:func:`state_home`); an unset, empty or relative value does not.
# ``scripts/workspace.py`` hands it to every command it runs in a copy, whose own root is in
# the temporary directory.
STATE_HOME_ENV = "DSF_STATE_HOME"
# The state home, relative to the shared checkout: state that outlives a restart stays in the
# project folder, in its git-ignored ``.work``.
WORK_DIRECTORY_NAME = ".work"
STATE_HOME_NAME = "state"
STATE_DIRECTORY_NAME = "prove_failability"
# The mode of a directory created under the state home: this user's alone.
STATE_DIRECTORY_MODE = 0o700
# Without --scratch-root, scratch is
# ``<system temporary directory>/failability-<uid>/tree-<digest>``, one parent per user.
DEFAULT_SCRATCH_DIRECTORY_PREFIX = "failability"
TREE_NAMESPACE_PREFIX = "tree-"
TREE_NAMESPACE_DIGEST_LENGTH = 16
PRISTINE_DIRECTORY_NAME = "pristine"
ACTIVE_MARKER_NAME = "ACTIVE-MUTATION.json"
RESTORE_FAILED_MARKER_NAME = "RESTORE-FAILED.json"
# The signals that ask a run to stop (``scripts/_stop_signals.py``). Each ends the run where a
# scope run returns, never mid-restore.
STOP_SIGNALS = _stop_signals.STOP_SIGNALS
# A repeat stop signal inside this many seconds of the first is the same stop delivered
# twice, so only a later one escalates to ``SIGKILL``; inside the window a teardown the first
# ``SIGINT`` started is left to finish.
STOP_REPEAT_GRACE = _stop_signals.STOP_REPEAT_GRACE
# How each scope's environment is resolved: ``uv run`` syncs the project's environment and
# reports it once per run; the scopes then run ``PYTEST_COMMAND`` in it directly
# (``scripts/_stop_signals.py::uv_run_launch``), so no uv sits between this run and pytest.
UV_RUN = ("uv", "run")
# ``--no-cov`` is mandatory: pytest.ini's addopts turn coverage on, and coverage
# gating belongs to the full-suite run, not to this tool. ``--color=no`` and
# ``-p no:cacheprovider`` keep the captured output parseable and keep the run
# from writing cache state into the repo. ``--tb=line`` puts each failing row's
# crash line (``path:line: message``) in the raw log beside the probe's
# per-row record of the same line. Its first word is looked up as ``uv run`` looks it up.
PYTEST_COMMAND = (
    "pytest",
    "--no-cov",
    "--color=no",
    "-p",
    "no:cacheprovider",
    "--tb=line",
    "-q",
    "-rfE",
)
# ``-rfE`` prints its FAILED / ERROR rows under this header, after every captured
# output section.
SHORT_SUMMARY_HEADER = re.compile(r"=+ short test summary info =+")
PACKAGE_NAME = "django_strawberry_framework"
PROBE_DIRECTORY_NAME = "probe"
RUNS_DIRECTORY_NAME = "runs"
PROBE_MODULE_NAME = "prove_failability_probe"
PROBE_OUTPUT_ENV = "PROVE_FAILABILITY_PROBE_OUTPUT"
PROBE_PACKAGE_ENV = "PROVE_FAILABILITY_PROBE_PACKAGE"
JSON_SCHEMA_VERSION = 1
# The plugin every run loads with ``-p``. It runs inside the pytest process (and
# inside every xdist worker), which is the only place that can say which package
# the tests imported: a sibling ``python -c`` resolves ``sys.path`` differently
# and has printed the scratch copy while pytest imported the shared checkout.
# Row outcomes are recorded only by the process that reports them (the xdist
# controller, or the single process without xdist), so no row is counted twice.
PROBE_SOURCE = '''"""pytest plugin written by scripts/prove_failability.py; records what the run saw."""

import importlib
import json
import os
import sys

_CONFIGS = []


def _is_worker():
    return bool(_CONFIGS) and hasattr(_CONFIGS[0], "workerinput")


def _emit(record):
    path = os.environ.get("PROVE_FAILABILITY_PROBE_OUTPUT")
    if not path:
        return
    with open(path, "a", encoding="utf-8") as handle:
        handle.write(json.dumps(record, sort_keys=True) + "\\n")


def _crash(report):
    longrepr = report.longrepr
    crash = getattr(longrepr, "reprcrash", None)
    if crash is not None:
        return f"{crash.path}:{crash.lineno}: {crash.message}"
    if isinstance(longrepr, tuple) and len(longrepr) == 3:
        return f"{longrepr[0]}:{longrepr[1]}: {longrepr[2]}"
    lines = str(longrepr).strip().splitlines()
    return lines[-1] if lines else ""


def pytest_configure(config):
    _CONFIGS.append(config)


def pytest_runtest_logreport(report):
    if _is_worker() or not report.failed:
        return
    kind = "failed" if report.when == "call" else "error"
    _emit({"kind": kind, "nodeid": report.nodeid, "when": report.when, "crash": _crash(report)})


def pytest_collectreport(report):
    if _is_worker() or not report.failed:
        return
    _emit({"kind": "error", "nodeid": report.nodeid, "when": "collect", "crash": _crash(report)})


def pytest_sessionfinish(session):
    record = {
        "kind": "provenance",
        "role": "worker" if _is_worker() else "controller",
        "executable": sys.executable,
        "cwd": os.getcwd(),
        "rootpath": str(session.config.rootpath),
    }
    package = os.environ.get("PROVE_FAILABILITY_PROBE_PACKAGE", "")
    module = sys.modules.get(package)
    record["package_imported_by_run"] = module is not None
    if module is None and package:
        try:
            module = importlib.import_module(package)
        except Exception as error:
            record["error"] = f"import {package}: {error!r}"
    record["package_file"] = getattr(module, "__file__", None)
    try:
        from django.conf import settings

        record["databases"] = {
            alias: str(options.get("NAME")) for alias, options in settings.DATABASES.items()
        }
    except Exception as error:
        record["error"] = f"{record.get('error', '')} databases: {error!r}".strip()
    _emit(record)
'''

FORBIDDEN_SCOPE_FRAGMENT = "--cov"
# Fragments that stop the run early. A truncated run reports a count for a row set
# that is not the scope it names, with a countable exit code and every recorded field
# present. Measured against a real 9-row scope: ``-n0 -x`` grades a 4-row boundary as
# 1 row (**WEAKLY PINNED**) and ``-n0 --maxfail=3`` grades it 3 rows (inside Worker
# 3's re-run floor), both at exit 1, and both report "pre-existing failing rows
# excluded: 1 / 3" where 5 rows were already failing. Because the fragment travels in
# the recorded scope, Worker-3's independent re-run reproduces the same wrong number -
# two measurements agreeing is exactly what the set-difference design reads as
# corroboration, so this is the one corruption that machinery cannot catch. Under this
# repo's default ``-n auto`` addopts the same fragments interrupt the session (exit 2)
# and are already an invalid count; refusing them closes the sequential case, which
# ``pytest.ini`` documents as supported ("Pass ``-n0`` ... for a fast single-test run").
TRUNCATING_SCOPE_OPTIONS = ("--exitfirst", "--maxfail")
TRUNCATING_SHORT_FLAG = "x"
# Short flags that take no value, used only to find where a bundled single-dash
# argument stops being flags and starts being a value: ``-xvs`` is three flags, while
# ``-rfE`` and ``-ktest_expiry`` glue a value onto a value-taking flag. Scanning the
# whole argument for ``x`` would refuse the latter, so the walk stops at the first
# letter that is not listed here and can therefore only ever under-refuse.
VALUELESS_SHORT_FLAGS = "xvqsl"
WEAKLY_PINNED_MAXIMUM = 1
MANDATORY_RERUN_FLOOR = 3
# Which of the two readings of a zero-row result applies is a judgement about the
# harness, not a measurement, so the tool emits the slot and refuses to guess.
ZERO_ROW_PLACEHOLDER = (
    "why 0: <fill in - weakly pinned (nothing pins the boundary; the fix is more or "
    "better-targeted rows) or a harness-impossible interleaving (the harness cannot exhibit "
    "the failure at all; assert the invariant at the production call site and record the "
    "harness limitation)>"
)
# A zero produced by a run that could not measure is not a zero-row result, so it
# must NOT be handed the slot above: both of that slot's readings are readings of
# a measurement, and filling it in with "harness-impossible interleaving" is
# exactly how a mistyped scope becomes an accepted boundary.
NO_COUNT_TO_EXPLAIN = (
    "no `why 0` is asked for here: this run produced no valid count, so there is no zero-row "
    "result to explain. Weakly pinned and harness-impossible are both readings of a "
    "MEASUREMENT and neither applies to a measurement that was never obtained - fix the run "
    "named above and re-measure"
)
# pytest's exit codes. Only 0 (everything passed) and 1 (tests failed) mean "the
# scope ran and reported on itself"; 2, 3, 4 and 5 all emit zero ``FAILED`` lines
# for reasons that have nothing to do with the mutated boundary, which reads
# identically to "nothing pins it". The exit code is therefore a validity channel
# and not a diagnostic, and is routed through ``invalid_count_reason``.
COUNTABLE_RETURN_CODES = frozenset({0, 1})
NO_TESTS_COLLECTED_RETURN_CODE = 5
RETURN_CODE_READINGS = {
    2: "pytest was interrupted",
    3: "pytest hit an internal error",
    4: "pytest rejected the invocation as a usage error",
    NO_TESTS_COLLECTED_RETURN_CODE: "pytest collected no test at all",
}
ENTRY_KEYS = frozenset(
    {
        "label",
        "target",
        "anchor",
        "replacement",
        "delete",
        "mutation",
        "scope",
        "expect_failing",
        "isolates",
        "pre_image",
        "reverse_patch",
        "sites",
    },
)
SITE_KEYS = frozenset(
    {
        "target",
        "anchor",
        "replacement",
        "delete",
        "pre_image",
        "reverse_patch",
    },
)
MANIFEST_KEYS = frozenset({"proofs", "scratch_root"})
ANCHOR_KIND = "anchor"
PRE_IMAGE_KIND = "pre_image"
REVERSE_PATCH_KIND = "reverse_patch"
HUNK_HEADER = re.compile(r"^@@ -(\d+)(?:,(\d+))? \+(\d+)(?:,(\d+))? @@")
NO_NEWLINE_MARKER = "\\ No newline at end of file"


class ManifestError(Exception):
    """The manifest is not a usable set of proof entries."""


class ScratchRootError(ManifestError):
    """The run is refused: its scratch root is inside the repository, or its tree is busy.

    A tree is busy while another run holds its lock or while a crashed run's
    live-mutation marker is unresolved.
    """


class PrivateDirectoryError(ScratchRootError):
    """A directory one user's runs share is a symlink, not a directory, or another user's.

    :func:`claim_private_directory` and :func:`refuse_foreign_directory` raise
    it before anything is written there; ``scripts/workspace.py`` reports it as
    its own refusal.
    """


class RestoreProofError(Exception):
    """A mutated file could not be restored, or the restore could not be proved."""


class RunInterruptedError(Exception):
    """A stop signal ended the run; raised only where no mutation is half-written or half-restored.

    The signal handler never raises: it records the signal and forwards it to
    the running scope's process group, and :func:`_run_scope` raises this once
    its scope has ended. Raised from the mutant run it leaves through
    :func:`execute_entry`'s ``finally``, so the restore is proved before the
    run stops.
    """

    def __init__(self, signum: int) -> None:
        """Name the stop signal."""
        super().__init__(signal.Signals(signum).name)
        self.signum: int = signum


class SiteError(Exception):
    """A mutation site cannot be applied to the file as it stands; nothing was written."""


PatchLine = tuple[str, bool]


@dataclass(frozen=True)
class PatchHunk:
    """One unified-diff hunk: both sides as ``(content, ends_with_newline)`` lines."""

    new_start: int
    old_lines: tuple[PatchLine, ...]
    new_lines: tuple[PatchLine, ...]


@dataclass(frozen=True)
class MutationSite:
    """One place an entry mutates: an anchor replacement, a pre-image, or a reverse patch."""

    target: Path
    kind: str = ANCHOR_KIND
    anchor: str = ""
    replacement: str | None = None
    source: Path | None = None
    hunks: tuple[PatchHunk, ...] = ()

    @property
    def relative_target(self) -> str:
        """Return the target path relative to the repository root."""
        return self.target.relative_to(REPO_ROOT).as_posix()

    def describe(self) -> str:
        """Return a one-line rendering of what this site writes."""
        if self.kind == PRE_IMAGE_KIND:
            return f"`{self.relative_target}` replaced wholesale by the pre-image `{self.source}`"
        if self.kind == REVERSE_PATCH_KIND:
            return (
                f"`{self.relative_target}`: {len(self.hunks)} hunk(s) of `{self.source}` "
                "reverted (post-image -> pre-image)"
            )
        return _describe_mutation(self.anchor, self.replacement)

    def apply(self, text: str) -> str:
        """Return ``text`` with this site's mutation applied, or raise :class:`SiteError`."""
        if self.kind == PRE_IMAGE_KIND:
            source = self.source
            if source is None:
                raise SiteError(f"the pre-image site for {self.relative_target} names no source")
            image = source.read_bytes().decode("utf-8")
            if image == text:
                raise SiteError(
                    f"the pre-image {self.source} is identical to {self.relative_target} as it "
                    "stands, so it would mutate nothing",
                )
            return image
        if self.kind == REVERSE_PATCH_KIND:
            return _reverse_hunks(text, self.hunks, self.relative_target)
        occurrences = text.count(self.anchor)
        if occurrences != 1:
            raise SiteError(
                f"anchor matched {occurrences} times (must match exactly once); "
                "no mutation was applied",
            )
        return text.replace(self.anchor, "" if self.replacement is None else self.replacement, 1)


@dataclass(frozen=True)
class ProofEntry:
    """One boundary's proof: where to mutate, how, and what to run.

    ``manifest_position`` is the entry's 1-based position in the manifest it was
    parsed from, and is what the report's ``#`` column shows: under ``--only``
    the rows then carry their manifest positions instead of sequence numbers, so
    a one-row table drawn from a twenty-entry manifest cannot read as entry 1 of
    1. ``0`` means "not from a manifest" and falls back to the sequence number.

    ``mutation`` is always *derived* from ``anchor`` and ``replacement`` - the
    bytes this entry actually wrote. ``prose`` is the manifest's optional
    free-text description, which is the builder's claim about those bytes and is
    only ever rendered *beside* them (see :attr:`mutation_applied`).

    ``sites`` holds every place the entry mutates; empty means the single
    anchor site spelled by ``target``/``anchor``/``replacement``, which is how
    the original manifest shape and a hand-built entry are read.
    ``expect_failing`` is the declared failing set, or ``None`` for row-count
    grading. ``isolates`` is the one node id a row-isolation proof must fail and
    the only one it may fail, or ``None``; at most one of the two is set.
    """

    label: str
    target: Path
    anchor: str
    replacement: str | None
    mutation: str
    scope: tuple[str, ...]
    manifest_position: int = 0
    prose: str = ""
    sites: tuple[MutationSite, ...] = ()
    expect_failing: tuple[str, ...] | None = None
    isolates: str | None = None

    @property
    def declared_failing(self) -> tuple[str, ...] | None:
        """Return the failing set this entry declares, or ``None`` for row-count grading."""
        if self.isolates is not None:
            return (self.isolates,)
        return self.expect_failing

    @property
    def mutation_sites(self) -> tuple[MutationSite, ...]:
        """Return every site this entry mutates, in application order."""
        if self.sites:
            return self.sites
        return (MutationSite(self.target, ANCHOR_KIND, self.anchor, self.replacement),)

    @property
    def targets(self) -> tuple[Path, ...]:
        """Return each distinct mutated file once, in first-mutation order."""
        return tuple(dict.fromkeys(site.target for site in self.mutation_sites))

    @property
    def relative_target(self) -> str:
        """Return the target path relative to the repository root."""
        return self.target.relative_to(REPO_ROOT).as_posix()

    @property
    def relative_targets(self) -> tuple[str, ...]:
        """Return every mutated file relative to the repository root."""
        return tuple(target.relative_to(REPO_ROOT).as_posix() for target in self.targets)

    @property
    def scope_as_run(self) -> str:
        """Return the exact pytest invocation this entry runs."""
        return " ".join((*PYTEST_COMMAND, *self.scope))

    @property
    def mutation_applied(self) -> str:
        """Return the mutation as the record must show it: derived bytes, then any prose.

        ``BUILD.md`` "What gets recorded" requires the **exact mutation
        applied** and rules that "a mutation must remove the boundary, not
        merely perturb code near it". The manifest's free-text ``mutation`` was
        rendered *instead of* the derived anchor-to-replacement text, so an entry
        claiming "the Host-validation gate deleted" printed exactly that while
        its anchor may only have touched an adjacent line - and the report
        carried no rendering of the real bytes, leaving no reader able to audit
        the claim against what was written. The derived text is therefore never
        replaceable; prose may only accompany it.
        """
        if not self.prose:
            return self.mutation
        return f"{self.mutation} - builder's description (unverified prose): {self.prose}"


@dataclass(frozen=True)
class Provenance:
    """What one pytest process (controller, worker, or the only one) observed about itself."""

    role: str
    package_file: str | None
    package_imported_by_run: bool
    databases: tuple[tuple[str, str], ...]
    executable: str
    cwd: str
    rootpath: str
    error: str | None = None

    def describe(self) -> str:
        """Return the one-line provenance rendering the record carries."""
        databases = ", ".join(f"{alias}=`{name}`" for alias, name in self.databases) or "none"
        text = (
            f"{self.role}: package `__file__` `{self.package_file}` "
            f"({'imported by the run' if self.package_imported_by_run else 'imported by probe'}); "
            f"database NAME {databases}; python `{self.executable}`; cwd `{self.cwd}`"
        )
        if self.error:
            text += f"; probe error: {self.error}"
        return text


@dataclass(frozen=True)
class RunOutcome:
    """What one focused pytest run reported.

    ``crash_lines`` maps each failing or erroring node id to its crash line, and
    ``provenance`` is one record per pytest process, both observed by the probe
    plugin inside the run; ``log_path`` holds the raw stdout and stderr.
    """

    failed_node_ids: tuple[str, ...]
    error_node_ids: tuple[str, ...]
    summary: str
    return_code: int
    crash_lines: tuple[tuple[str, str], ...] = ()
    provenance: tuple[Provenance, ...] = ()
    wall_seconds: float | None = None
    log_path: str | None = None

    def crash_line(self, node_id: str) -> str | None:
        """Return the crash line the probe recorded for ``node_id``, if any."""
        return dict(self.crash_lines).get(node_id)

    @property
    def is_countable(self) -> bool:
        """Whether this run's ``FAILED`` lines are a row count at all.

        A run that collected nothing (exit 5), was interrupted (2), errored
        internally (3) or was refused as a usage error (4) emits zero ``FAILED``
        lines. That output is textually identical to a clean run of a boundary
        nothing pins, and the exit code is the only thing that tells the two
        apart - so it is read here rather than merely captured.
        """
        return self.return_code in COUNTABLE_RETURN_CODES


@dataclass(frozen=True)
class FileRecord:
    """One mutated file's identity before, during and after the mutation.

    Blob ids are ``git hash-object`` ids computed from the bytes, so a reader
    can compare them with ``git ls-tree``/``git hash-object`` output directly.
    """

    relative_target: str
    pristine: str
    blob_before: str
    blob_mutated: str
    blob_after: str
    sha256_before: str
    sha256_after: str
    diff: str
    restore_proof: str


@dataclass(frozen=True)
class Expectation:
    """How the attributable failing set compares with the entry's declared failing set."""

    declared: tuple[str, ...]
    missing: tuple[str, ...]
    unexpected: tuple[str, ...]
    missing_but_failing_at_baseline: tuple[str, ...]

    @property
    def is_met(self) -> bool:
        """Whether every declared pattern matched and no undeclared row failed."""
        return not self.missing and not self.unexpected


def _pattern_matches(pattern: str, node_id: str) -> bool:
    """Return whether an ``expect_failing`` pattern names ``node_id``.

    Three ways, in order: equality, since a parametrized id carries ``[...]``,
    which ``fnmatch`` reads as a character class and so fails to match
    literally; plain ``fnmatch``, so a character class in the pattern works;
    and ``fnmatch`` with every ``[`` read literally (``[[]``), so a glob over a
    parametrized id such as ``test_x[*]`` names every row of ``test_x``.
    """
    return (
        pattern == node_id
        or fnmatch.fnmatchcase(node_id, pattern)
        or fnmatch.fnmatchcase(node_id, pattern.replace("[", "[[]"))
    )


@dataclass(frozen=True)
class ProofResult:
    """One entry's full record: the run, the restore proof, or why neither happened.

    ``files`` records every mutated file's blob ids and diff. With
    ``provenance_required`` (``--workspace``) a run the probe observed nothing
    about is an invalid count.
    """

    entry: ProofEntry
    outcome: RunOutcome | None
    restore_proof: str
    failure: str | None
    baseline: RunOutcome | None = None
    pre_existing_node_ids: tuple[str, ...] = ()
    files: tuple[FileRecord, ...] = ()
    provenance_required: bool = False

    @property
    def expectation(self) -> Expectation | None:
        """Return the declared-set comparison, or ``None`` when nothing was declared or run."""
        declared = self.entry.declared_failing
        if declared is None or self.outcome is None:
            return None
        # A row-isolation proof names one node id, so it is compared by equality: a glob
        # reading could accept a second row the proof exists to exclude.
        matches = operator.eq if self.entry.isolates is not None else _pattern_matches
        observed = self.attributable_node_ids
        missing = tuple(
            pattern for pattern in declared if not any(matches(pattern, node) for node in observed)
        )
        return Expectation(
            declared=declared,
            missing=missing,
            unexpected=tuple(
                node
                for node in observed
                if not any(matches(pattern, node) for pattern in declared)
            ),
            missing_but_failing_at_baseline=tuple(
                pattern
                for pattern in missing
                if any(matches(pattern, node) for node in self.pre_existing_node_ids)
            ),
        )

    @property
    def is_expectation_unmet(self) -> bool:
        """Whether a VALID count contradicts the declared ``expect_failing`` set."""
        if self.failure is not None or self.invalid_count_reason is not None:
            return False
        expectation = self.expectation
        return expectation is not None and not expectation.is_met

    @property
    def failed_count(self) -> int:
        """Return the number of failing rows attributable to the mutation."""
        if self.outcome is None:
            return 0
        return len(self.attributable_node_ids)

    @property
    def attributable_node_ids(self) -> tuple[str, ...]:
        """Return failing node ids minus any that were already failing at baseline."""
        if self.outcome is None:
            return ()
        pre_existing = set(self.pre_existing_node_ids)
        return tuple(node for node in self.outcome.failed_node_ids if node not in pre_existing)

    @property
    def error_count(self) -> int:
        """Return the collection/setup error count across both runs of this scope."""
        total = 0
        if self.outcome is not None:
            total += len(self.outcome.error_node_ids)
        if self.baseline is not None:
            total += len(self.baseline.error_node_ids)
        return total

    @property
    def invalid_count_reasons(self) -> tuple[str, ...]:
        """Return every reason this entry's row count is not a count at all.

        Rows that never ran cannot fail, so a run carrying collection or setup
        errors - or one that never collected, was interrupted, blew up
        internally, or was refused as a usage error - reports few or **0**
        failures for a boundary that may have been removed catastrophically. The
        direction of the corruption is fail-open in every one of those cases.
        ``BUILD.md`` "What gets recorded" therefore rules such a proof out
        entirely ("not a valid count") rather than footnoting it, which is why
        this is a verdict and an exit status and not a note.

        Both runs are judged. The pre-mutation run is the reference the mutant's
        failure set is differenced against, so a baseline that could not run is
        no reference to difference against.
        """
        if self.outcome is None:
            return ()
        reasons: list[str] = []
        parts: list[str] = []
        if self.outcome.error_node_ids:
            parts.append(f"{len(self.outcome.error_node_ids)} in the mutant run")
        if self.baseline is not None and self.baseline.error_node_ids:
            parts.append(f"{len(self.baseline.error_node_ids)} in the baseline run")
        if parts:
            reasons.append(
                f"{self.error_count} collection/setup error(s) ({', '.join(parts)}); rows that "
                "never ran cannot fail, so this is not a valid count: resolve the errors and "
                "re-run, or the scope was wrong",
            )
        uncountable = [
            (position, run.return_code)
            for position, run in (
                ("the mutant run", self.outcome),
                ("the baseline run", self.baseline),
            )
            if run is not None and not run.is_countable
        ]
        codes = {code for _, code in uncountable}
        if len(uncountable) == 2 and len(codes) == 1:
            # Both runs failed the same way - a mistyped scope collects nothing in
            # either - so say it once instead of printing the same paragraph twice
            # under two headings, which is how a reader learns to skim a verdict.
            shared_code = uncountable[0][1]
            reasons.append(
                _uncountable_run_reason("both the mutant and the baseline run", shared_code),
            )
        else:
            reasons.extend(
                _uncountable_run_reason(position, code) for position, code in uncountable
            )
        for position, run in (
            ("the mutant run", self.outcome),
            ("the baseline run", self.baseline),
        ):
            if run is not None:
                reasons.extend(self._provenance_reasons(position, run))
        return tuple(reasons)

    def _provenance_reasons(self, position: str, run: RunOutcome) -> list[str]:
        """Return why ``run`` did not measure the tree this script mutated, if it did not."""
        reasons: list[str] = []
        foreign = sorted(
            {
                record.package_file
                for record in run.provenance
                if record.package_file is not None
                and not _is_within(Path(record.package_file).resolve(), REPO_ROOT)
            },
        )
        if foreign:
            reasons.append(
                f"{position} imported {PACKAGE_NAME} from {', '.join(foreign)}, outside the tree "
                f"under proof {REPO_ROOT}, so it measured another checkout and not the mutation",
            )
        if self.provenance_required and not any(record.package_file for record in run.provenance):
            reasons.append(
                f"{position} reported no package `__file__` from inside pytest, and --workspace "
                "requires the record to show which tree the run imported",
            )
        return reasons

    @property
    def invalid_count_reason(self) -> str | None:
        """Return every invalidating reason as one sentence, or ``None`` if the count holds."""
        return "; and ".join(self.invalid_count_reasons) or None

    @property
    def is_weakly_pinned(self) -> bool:
        """Whether a VALID count shows removing this boundary failed 0 or 1 rows.

        An invalid count is not a small count. "0 rows failed" and "no count was
        obtainable" prescribe opposite actions - more or better-targeted rows,
        versus fix the run - so an uncountable run must not additionally claim
        the boundary is weakly pinned. Nothing is softened by this: an invalid
        count fails the exit status on its own.
        """
        if self.failure is not None or self.outcome is None:
            return False
        if self.invalid_count_reason is not None or self.entry.declared_failing is not None:
            return False
        return self.failed_count <= WEAKLY_PINNED_MAXIMUM

    @property
    def is_inside_rerun_floor(self) -> bool:
        """Whether a VALID count puts this boundary inside Worker-3's mandatory re-run floor.

        A declared ``expect_failing`` or ``isolates`` replaces the row-count
        grading, so neither threshold applies to it.
        """
        if self.failure is not None or self.outcome is None:
            return False
        if self.invalid_count_reason is not None or self.entry.declared_failing is not None:
            return False
        return self.failed_count <= MANDATORY_RERUN_FLOOR


def _uncountable_run_reason(position: str, code: int) -> str:
    """Return why a run's pytest exit code means its ``FAILED`` lines are not a count.

    Exit 5 gets its own wording deliberately: "your scope matched no tests" is a
    different operator action - correct the scope - from "your run blew up", and
    the two must not collapse into one generic sentence that leaves the reader
    guessing which of them happened.
    """
    reading = RETURN_CODE_READINGS.get(code, "pytest exited outside its documented code set")
    if code == NO_TESTS_COLLECTED_RETURN_CODE:
        consequence = (
            "the scope matched no test at all, so what is reported below measures a mistyped "
            "path or a node id that no longer exists and NOT a boundary the suite fails to "
            "pin; correct the scope and re-run"
        )
    else:
        consequence = (
            "the run did not complete, so rows that never ran cannot fail and this is not a "
            "valid count; fix the run and re-run"
        )
    if "baseline" in position:
        consequence += (
            " (and the pre-mutation run is the reference the mutant's failure set is differenced "
            "against, so this invalidates the difference as well)"
        )
    return f"{position} exited {code} ({reading}); {consequence}"


def _is_json_object(value: object) -> TypeIs[dict[str, object]]:
    """Return whether a decoded JSON value is an object (JSON object keys are always strings)."""
    return isinstance(value, dict)


def _is_json_array(value: object) -> TypeIs[list[object]]:
    """Return whether a decoded JSON value is an array."""
    return isinstance(value, list)


def _is_str_list(value: object) -> TypeIs[list[str]]:
    """Return whether a decoded JSON value is an array of strings."""
    return _is_json_array(value) and all(isinstance(line, str) for line in value)


def _join_lines(value: object, field: str, label: str) -> str:
    """Return ``value`` as text, joining a list of lines with newlines."""
    if isinstance(value, str):
        return value
    if _is_str_list(value):
        return "\n".join(value)
    raise ManifestError(f"{label}: {field!r} must be a string or a list of strings")


def _resolve_target(raw_target: object, label: str) -> Path:
    """Return the mutation target, refusing anything outside the repository."""
    if not isinstance(raw_target, str) or not raw_target:
        raise ManifestError(f"{label}: 'target' must be a non-empty string")
    candidate = Path(raw_target)
    resolved = (candidate if candidate.is_absolute() else REPO_ROOT / candidate).resolve()
    if resolved != REPO_ROOT and REPO_ROOT not in resolved.parents:
        raise ManifestError(f"{label}: target {resolved} is outside the repository {REPO_ROOT}")
    if not resolved.is_file():
        raise ManifestError(f"{label}: target {resolved} is not a file")
    return resolved


def _claimed_label_path(label: str) -> str | None:
    """Return the path a label's leading segment claims, or ``None`` when it claims none.

    The AGENTS.md source-refs rule gives a label three shapes, two of which lead with a
    repo-relative path:

    * ``path::QualifiedName`` and ``path::QualifiedName #"unique substring"`` - the
      claim is everything before the first ``::``.
    * ``path #"unique substring"`` - the claim is everything before the first ``#``.
    * a bare symbol (``GraphQLView.dispatch``), a bare symbol with a substring
      pointer, or free prose - no path claim at all.

    A leading segment counts as a claim when it contains ``/`` (nothing but a path is
    spelled that way, so a typo'd path is still a claim and still checkable) or when it
    names an existing file - the same is-a-file test :func:`_resolve_target` applies, so
    a top-level ``conftest.py::fixture`` is checked while ``Mixin.method`` is not.
    Absence of a claim is never an error; only disagreement with the target is.
    """
    if "::" in label:
        head = label.split("::", 1)[0].strip()
    elif "#" in label:
        head = label.split("#", 1)[0].strip()
    else:
        return None
    if not head:
        return None
    if "/" in head:
        return head
    return head if _repo_relative(head).is_file() else None


def _repo_relative(raw_path: str) -> Path:
    """Return ``raw_path`` interpreted against the repository root unless it is absolute."""
    candidate = Path(raw_path)
    return candidate if candidate.is_absolute() else REPO_ROOT / candidate


def _is_within(path: Path, root: Path) -> bool:
    """Return whether ``path`` is ``root`` or lies under it (both already resolved)."""
    return path == root or root in path.parents


def _refuse_label_targets_disagreement(label: str, targets: Sequence[Path]) -> None:
    """Refuse a label whose leading path names none of an entry's mutated files."""
    if len(targets) == 1:
        _refuse_label_target_disagreement(label, targets[0])
        return
    claimed = _claimed_label_path(label)
    if claimed is None or _repo_relative(claimed).resolve() in targets:
        return
    named = ", ".join(repr(target.relative_to(REPO_ROOT).as_posix()) for target in targets)
    raise ManifestError(
        f"{label!r}: the label's leading path {claimed!r} is not the mutation target of any "
        f"site ({named}). Correct whichever is wrong, or drop the path prefix and label the "
        "entry by bare symbol.",
    )


def _refuse_label_target_disagreement(label: str, target: Path) -> None:
    """Refuse a label whose leading path names a file other than the mutated one.

    The label is free text and the target is separately resolved, so nothing tied the
    two together: an entry labelled ``package/views.py::Mixin.method`` with
    ``"target": "tests/test_views.py"`` produced a record claiming a production boundary
    had been removed while the mutation landed in a test file. Every other file identity
    in the record is derived from the target, and the label is the one the reader
    believes, so the disagreement is fail-open in the worst possible direction.
    """
    claimed = _claimed_label_path(label)
    if claimed is None or _repo_relative(claimed).resolve() == target:
        return
    raise ManifestError(
        f"{label!r}: the label's leading path {claimed!r} is not the mutation target "
        f"{target.relative_to(REPO_ROOT).as_posix()!r}. The label is what a reader of the "
        "record takes for the file whose boundary was removed, so a label naming one file "
        "while the bytes land in another is a false record. Correct whichever is wrong, or "
        "drop the path prefix and label the entry by bare symbol.",
    )


def _refuse_unusable_scope_argument(argument: str, label: str) -> None:
    """Refuse a scope argument that turns coverage on or truncates the row set mid-run."""
    if FORBIDDEN_SCOPE_FRAGMENT in argument:
        raise ManifestError(
            f"{label}: {argument!r} is forbidden - proofs run with --no-cov only",
        )
    bundled_flags = ""
    if argument.startswith("-") and not argument.startswith("--"):
        bundled_flags = "".join(
            takewhile(lambda letter: letter in VALUELESS_SHORT_FLAGS, argument[1:]),
        )
    if TRUNCATING_SHORT_FLAG in bundled_flags or argument.startswith(TRUNCATING_SCOPE_OPTIONS):
        raise ManifestError(
            f"{label}: {argument!r} is forbidden - it stops the run early, so the rows after "
            "the cut never run and cannot fail, and the count that is recorded is a count of a "
            "different row set than the scope it names. The cut also falls in a different place "
            "in the unmutated and the mutated run, which is the one difference the two-run set "
            "difference is there to measure. Give the whole scope and let it finish.",
        )


def _given_scratch_root(raw_root: str | None) -> Path | None:
    """Return the explicitly given scratch root, resolved, or ``None`` when none was given."""
    return Path(raw_root).expanduser().resolve() if raw_root else None


def tree_namespace(repo_root: Path) -> str:
    """Return the ``tree-<digest>`` directory name owned by ``repo_root``.

    ``repo_root`` is the root as this script resolves it from its own location
    (:data:`REPO_ROOT` of the copy of this script that runs there), so the name
    a run uses and the name another tool computes for the same tree agree.
    """
    digest = hashlib.sha256(str(repo_root).encode("utf-8")).hexdigest()
    return f"{TREE_NAMESPACE_PREFIX}{digest[:TREE_NAMESPACE_DIGEST_LENGTH]}"


def _tree_namespace() -> str:
    """Return the scratch subdirectory name owned by the repository root this run mutates."""
    return tree_namespace(REPO_ROOT)


def _refuse_inside_repository(directory: Path) -> None:
    """Raise when ``directory`` is the repository root or lies under it."""
    if _is_within(directory, REPO_ROOT):
        raise ScratchRootError(
            f"scratch root {directory} is inside the repository {REPO_ROOT}; "
            "pristine copies must live outside the tree under proof",
        )


def state_home() -> Path:
    """Return ``$DSF_STATE_HOME`` when absolute, else ``.work/state`` of the shared checkout.

    The shared checkout is this checkout's (``scripts/_locks.py::shared_checkout``), so a run
    in a copy under its ``.work`` and a command in the checkout itself name one folder, which
    lies outside every such copy.
    """
    configured = os.environ.get(STATE_HOME_ENV, "")
    if configured and Path(configured).is_absolute():
        return Path(configured)
    return _locks.shared_checkout(REPO_ROOT) / WORK_DIRECTORY_NAME / STATE_HOME_NAME


def tree_state_directory(repo_root: Path) -> Path:
    """Return the state directory a run against ``repo_root`` uses, creating nothing.

    It is ``<state home>/prove_failability/tree-<digest>``, the state home read
    from this process's environment (:func:`state_home`). ``scripts/workspace.py``
    calls this for a copy it resets or deletes, so the path it removes is the
    one a run in that copy wrote, never a re-derived one.
    """
    return state_home().resolve() / STATE_DIRECTORY_NAME / tree_namespace(repo_root)


def _tree_state_directory() -> Path:
    """Return the state directory of the repository root this run mutates, creating nothing.

    While a mutation is live it holds that mutation's pristine copies and the
    live-mutation marker, and a restore that could not be proved leaves them
    there with the restore-failed marker; at rest it does not exist. Its path
    is a function of the repository root and the state home alone, so every run
    against one tree finds the marker a crashed run left there, whatever scratch
    root either run was given. Inside the tree it may lie only in the
    git-ignored ``.work``, where a checkout that is no copy keeps it.
    """
    directory = tree_state_directory(REPO_ROOT)
    if not _is_within(directory, REPO_ROOT.resolve() / WORK_DIRECTORY_NAME):
        _refuse_inside_repository(directory)
    return directory


def is_private_directory(directory: Path) -> bool:
    """Return whether ``directory`` is a real directory, not a symlink, owned by this user.

    The answer is read from ``lstat``, so a symlink to a directory of this
    user's is not one.

    Raises:
        FileNotFoundError: nothing is at ``directory``.

    """
    status = directory.lstat()
    return stat.S_ISDIR(status.st_mode) and status.st_uid == os.getuid()


def _refuse_unless_private(directory: Path, remedy: str) -> None:
    """Raise :class:`PrivateDirectoryError` unless :func:`is_private_directory` holds."""
    if not is_private_directory(directory):
        raise PrivateDirectoryError(
            f"{directory} is not a directory owned by this user (uid {os.getuid()}): a symlink "
            "or another user's entry there could redirect or expose what is written into it, "
            f"so nothing was written; {remedy}",
        )


def refuse_foreign_directory(directory: Path, remedy: str) -> None:
    """Refuse an entry at ``directory`` that is not a real directory owned by this user.

    Nothing at ``directory`` passes, and nothing is created: a caller that only
    reads refuses what :func:`claim_private_directory` would refuse, and leaves
    the claim to whatever writes there. ``remedy`` ends the refusal's message.

    Raises:
        PrivateDirectoryError: the entry is a symlink, not a directory, or another user's.

    """
    try:
        _refuse_unless_private(directory, remedy)
    except FileNotFoundError:
        return


def claim_private_directory(directory: Path, remedy: str) -> None:
    """Create ``directory`` with ``STATE_DIRECTORY_MODE`` unless it exists; refuse a foreign one.

    The directory is shared by every run of one user (the per-user default
    scratch parent under the system temporary directory, the state home's
    ``prove_failability``, ``scripts/workspace.py``'s default root), so in a
    temporary directory other users can write to it may have been made by
    someone else first. Only a real directory, not a symlink, owned by this
    user is used; anything else, a dangling symlink included, is refused
    before anything is written into it. ``remedy`` ends the refusal's message.

    Raises:
        PrivateDirectoryError: the entry is a symlink, not a directory, or another user's.

    """
    with contextlib.suppress(FileExistsError):
        directory.mkdir(mode=STATE_DIRECTORY_MODE)
    _refuse_unless_private(directory, remedy)


def make_state_home() -> None:
    """Create the state home, and the ``.work`` holding it, with ``STATE_DIRECTORY_MODE``."""
    home = state_home().resolve()
    for directory in (home.parent, home):
        directory.mkdir(mode=STATE_DIRECTORY_MODE, parents=True, exist_ok=True)


def _claim_state_home() -> None:
    """Create the state home and its ``prove_failability`` directory, refusing a foreign one."""
    make_state_home()
    home = state_home().resolve()
    claim_private_directory(
        home / STATE_DIRECTORY_NAME,
        f"remove it or point {STATE_HOME_ENV} at a state home of your own",
    )


def _sweep_orphaned_copies(directory: Path) -> None:
    """Delete what a finished or resolved run left with no marker, then the state directory.

    Called only under the tree's lock once no ``ACTIVE-MUTATION.json`` marker is
    there, so no run that wrote these files is alive and none of them is a live
    mutation's restore source. Pristine copies come from a run killed before
    its mutation was applied or after its restore was proved; a
    ``RESTORE-FAILED.json`` describes a failed restore whose live-mutation
    marker was deleted once it was resolved.
    """
    pristine_directory = directory / PRISTINE_DIRECTORY_NAME
    if pristine_directory.is_dir():
        for path in pristine_directory.iterdir():
            if path.is_file():
                path.unlink()
    (directory / RESTORE_FAILED_MARKER_NAME).unlink(missing_ok=True)
    for path in (pristine_directory, directory):
        with contextlib.suppress(OSError):
            path.rmdir()


def _open_tree_state_directory() -> Path:
    """Create the tree's state directory and its ``pristine`` directory; return the latter.

    Both get ``STATE_DIRECTORY_MODE``, under the
    state home and ``prove_failability`` claimed (again) as the run claimed them.
    """
    directory = _tree_state_directory()
    _claim_state_home()
    pristine_directory = directory / PRISTINE_DIRECTORY_NAME
    for path in (directory, pristine_directory):
        path.mkdir(mode=STATE_DIRECTORY_MODE, exist_ok=True)
    return pristine_directory


def _resolve_scratch_root(raw_root: str | None) -> Path:
    """Return this run's scratch directory, refusing any location inside the repository.

    It is ``<raw_root>/tree-<digest>`` for the repository root this run mutates,
    or ``<system temporary directory>/failability-<uid>/tree-<digest>`` without
    ``raw_root``, so runs against different workspace copies get disjoint
    directories and every run against one tree reuses its own, the tree's lock
    keeping it to one run at a time. It holds the probe plugin, the run logs
    and the pristine copies of proved restores, never a live mutation's state.
    The default parent is per user, so users sharing one temporary directory
    get disjoint parents, and must be a real directory owned by this user, as
    :func:`claim_private_directory` checks; an explicit root is the caller's.
    """
    given = _given_scratch_root(raw_root)
    parent = (
        Path(tempfile.gettempdir()).resolve() / f"{DEFAULT_SCRATCH_DIRECTORY_PREFIX}-{os.getuid()}"
        if given is None
        else given
    )
    resolved = parent / _tree_namespace()
    _refuse_inside_repository(resolved)
    state_directory = _tree_state_directory()
    if _is_within(resolved, state_directory) or _is_within(state_directory, resolved):
        raise ScratchRootError(
            f"scratch directory {resolved} overlaps the tree's state directory "
            f"{state_directory}: the sweep that empties the state directory would delete "
            "proved runs' pristine copies, so nothing was written; pass another --scratch-root",
        )
    if given is None:
        claim_private_directory(parent, "remove it or pass --scratch-root")
    resolved.mkdir(parents=True, exist_ok=True)
    return resolved


def _read_json_marker(path: Path) -> dict[str, object]:
    """Return a marker's JSON object, or an empty one when it is unreadable."""
    try:
        document = _loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return document if _is_json_object(document) else {}


def _describe_live_marker(marker: Path) -> str:
    """Return why ``marker`` stops a run: the mutation it names and how to restore it.

    Only a run holding its tree's lock reads the marker, and the run that wrote
    it held the same lock while its mutation was live, so that run is no longer
    running; whatever process its ``pid`` names now is another one.
    """
    files = _read_json_marker(marker).get("files")
    restores = [
        str(item.get("restore_with"))
        for item in (files if _is_json_array(files) else ())
        if _is_json_object(item) and item.get("restore_with")
    ]
    restore_text = f" ({'; '.join(restores)})" if restores else ""
    return (
        f"live-mutation marker {marker} exists{restore_text}: the run that wrote it is no "
        "longer running, so it crashed with the mutation possibly still in the tree; restore "
        "each file with its `restore_with` command, then delete the marker"
    )


def _lock_repository_root() -> int:
    """Take this run's exclusive lock on the tree it mutates; return the descriptor holding it.

    The lock is an ``flock`` on the repository root directory itself, so it
    names the tree whatever scratch root the run uses, and nothing is created
    or deleted for it. A held lock (``scripts/_locks.py::try_lock``) is a
    refusal instead of a wait. Closing the descriptor releases the lock and the kernel closes it
    when the process exits however it exits, so a lock is never stale. The
    descriptor is not inheritable (PEP 446): the pytest processes the run
    spawns never hold it.
    """
    descriptor = os.open(REPO_ROOT, os.O_RDONLY | os.O_DIRECTORY)
    try:
        locked = _locks.try_lock(descriptor)
    except OSError:
        os.close(descriptor)
        raise
    if not locked:
        os.close(descriptor)
        raise ScratchRootError(
            f"another run holds the lock on the repository root {REPO_ROOT}: it is proving "
            "against this tree, so nothing was copied or run",
        )
    return descriptor


def _refuse_live_marker(directory: Path) -> None:
    """Refuse the run when the tree's state directory holds an ``ACTIVE-MUTATION.json`` marker."""
    marker = directory / ACTIVE_MARKER_NAME
    if marker.exists():
        raise ScratchRootError(
            f"{_describe_live_marker(marker)}. Nothing was run; the marker is left in place",
        )


def _claim_repository_root(raw_root: str | None) -> tuple[int, Path]:
    """Lock this run's tree, refuse a live marker in its state directory, resolve its scratch.

    Returns the lock's descriptor, which :func:`main` closes when the run ends,
    and the scratch directory. A refusal after the lock was taken releases it.
    An ``ACTIVE-MUTATION.json`` marker refuses the run whoever wrote it: under
    the lock it can only be a crashed run's, which may have left a mutation
    that the marker alone says how to restore. It is looked for in the tree's
    state directory, which no scratch root moves, so a run given any scratch
    root, or none, finds it. With no marker there, pristine copies and a
    resolved restore-failed marker are swept away first, so the state directory
    is empty at rest. A scratch directory that is the state directory, or lies
    inside it or around it, is refused before it is created.
    """
    lock = _lock_repository_root()
    try:
        state_directory = _tree_state_directory()
        _claim_state_home()
        _refuse_live_marker(state_directory)
        _sweep_orphaned_copies(state_directory)
        directory = _resolve_scratch_root(raw_root)
    except BaseException:
        os.close(lock)
        raise
    return lock, directory


def _resolve_input_file(
    raw_value: object,
    field: str,
    label: str,
    base: Path,
) -> Path:
    """Return a ``pre_image``/``reverse_patch`` input file, relative paths against ``base``."""
    if not isinstance(raw_value, str) or not raw_value:
        raise ManifestError(f"{label}: {field!r} must be a non-empty path string")
    candidate = Path(raw_value).expanduser()
    resolved = (candidate if candidate.is_absolute() else base / candidate).resolve()
    if not resolved.is_file():
        raise ManifestError(f"{label}: {field} {resolved} is not a file")
    return resolved


def _parse_site(
    raw: dict[str, object],
    label: str,
    base: Path,
    *,
    entry_label: str | None = None,
) -> tuple[MutationSite, ...]:
    """Return the site(s) one manifest mapping spells; a reverse patch may spell several.

    ``entry_label`` is checked against the resolved target as soon as it is
    known, so the original single-site shape refuses in its original order.
    """
    kinds = [key for key in (ANCHOR_KIND, PRE_IMAGE_KIND, REVERSE_PATCH_KIND) if key in raw]
    if len(kinds) > 1:
        raise ManifestError(
            f"{label}: give exactly one of 'anchor', 'pre_image' or 'reverse_patch', not {kinds}",
        )
    if kinds and kinds[0] != ANCHOR_KIND:
        stray = sorted({"replacement", "delete"} & set(raw))
        if stray:
            raise ManifestError(
                f"{label}: {stray} belong to an anchor site; a {kinds[0]!r} site takes only "
                f"'target' and {kinds[0]!r}",
            )
    if PRE_IMAGE_KIND in raw:
        target = _resolve_target(raw.get("target"), label)
        if entry_label is not None:
            _refuse_label_target_disagreement(entry_label, target)
        source = _resolve_input_file(raw[PRE_IMAGE_KIND], PRE_IMAGE_KIND, label, base)
        return (MutationSite(target, PRE_IMAGE_KIND, source=source),)
    if REVERSE_PATCH_KIND in raw:
        source = _resolve_input_file(raw[REVERSE_PATCH_KIND], REVERSE_PATCH_KIND, label, base)
        sections = _parse_unified_diff(source.read_bytes().decode("utf-8"), f"{label}: {source}")
        if "target" not in raw:
            return tuple(
                MutationSite(
                    _resolve_target(path, label),
                    REVERSE_PATCH_KIND,
                    source=source,
                    hunks=hunks,
                )
                for path, hunks in sections.items()
            )
        target = _resolve_target(raw.get("target"), label)
        if entry_label is not None:
            _refuse_label_target_disagreement(entry_label, target)
        relative = target.relative_to(REPO_ROOT).as_posix()
        if relative not in sections:
            raise ManifestError(
                f"{label}: {source} has no hunk for {relative!r}; it covers {sorted(sections)}",
            )
        return (MutationSite(target, REVERSE_PATCH_KIND, source=source, hunks=sections[relative]),)
    target = _resolve_target(raw.get("target"), label)
    if entry_label is not None:
        _refuse_label_target_disagreement(entry_label, target)
    if "anchor" not in raw:
        raise ManifestError(f"{label}: 'anchor' is required")
    anchor = _join_lines(raw["anchor"], "anchor", label)
    if not anchor:
        raise ManifestError(f"{label}: 'anchor' must not be empty")
    deletes = bool(raw.get("delete", False))
    if deletes and "replacement" in raw:
        raise ManifestError(f"{label}: give either 'replacement' or 'delete', not both")
    if not deletes and "replacement" not in raw:
        raise ManifestError(f"{label}: give either 'replacement' or 'delete': true")
    replacement = None if deletes else _join_lines(raw["replacement"], "replacement", label)
    return (MutationSite(target, ANCHOR_KIND, anchor, replacement),)


def _parse_sites(raw_entry: dict[str, object], label: str, base: Path) -> tuple[MutationSite, ...]:
    """Return every site an entry mutates, refusing a target two sites cannot share."""
    if "sites" not in raw_entry:
        sites = _parse_site(raw_entry, label, base, entry_label=label)
    else:
        clashing = sorted(set(raw_entry) & SITE_KEYS)
        if clashing:
            raise ManifestError(
                f"{label}: an entry with 'sites' carries no top-level {clashing}; move them "
                "into a site",
            )
        raw_sites = raw_entry["sites"]
        if not _is_json_array(raw_sites) or not raw_sites:
            raise ManifestError(f"{label}: 'sites' must be a non-empty list of site objects")
        collected: list[MutationSite] = []
        for index, raw_site in enumerate(raw_sites, 1):
            site_label = f"{label}: sites[{index}]"
            if not _is_json_object(raw_site):
                raise ManifestError(f"{site_label}: each site must be an object")
            unknown = sorted(set(raw_site) - SITE_KEYS)
            if unknown:
                raise ManifestError(
                    f"{site_label}: unknown key(s) {unknown}; expected {sorted(SITE_KEYS)}",
                )
            collected.extend(_parse_site(raw_site, site_label, base))
        sites = tuple(collected)
    for target in dict.fromkeys(site.target for site in sites):
        sharing = [site for site in sites if site.target == target]
        if len(sharing) > 1 and any(site.kind != ANCHOR_KIND for site in sharing):
            raise ManifestError(
                f"{label}: {target.relative_to(REPO_ROOT).as_posix()!r} is named by "
                f"{len(sharing)} sites and at least one is a pre-image or reverse patch; a "
                "wholesale or diff-located mutation cannot be ordered against another site on "
                "the same file, so give that file one site",
            )
    return sites


def _parse_entry(raw_entry: object, position: int, base: Path | None = None) -> ProofEntry:
    """Return one validated :class:`ProofEntry` from its manifest mapping.

    ``base`` resolves relative ``pre_image``/``reverse_patch`` paths; it is the
    manifest's directory when read through :func:`load_manifest`.
    """
    label = f"proofs[{position}]"
    if not _is_json_object(raw_entry):
        raise ManifestError(f"{label}: each proof entry must be an object")
    unknown = sorted(set(raw_entry) - ENTRY_KEYS)
    if unknown:
        raise ManifestError(f"{label}: unknown key(s) {unknown}; expected {sorted(ENTRY_KEYS)}")
    raw_label = raw_entry.get("label")
    if not isinstance(raw_label, str) or not raw_label:
        raise ManifestError(f"{label}: 'label' must be a non-empty string")
    label = raw_label
    sites = _parse_sites(raw_entry, label, base if base is not None else Path.cwd())
    targets = tuple(dict.fromkeys(site.target for site in sites))
    _refuse_label_targets_disagreement(label, targets)
    single_anchor = "sites" not in raw_entry and sites[0].kind == ANCHOR_KIND
    raw_scope = raw_entry.get("scope")
    if not _is_json_array(raw_scope) or not raw_scope:
        raise ManifestError(f"{label}: 'scope' must be a non-empty list of pytest arguments")
    scope: list[str] = []
    for argument in raw_scope:
        if not isinstance(argument, str) or not argument:
            raise ManifestError(f"{label}: every 'scope' argument must be a non-empty string")
        _refuse_unusable_scope_argument(argument, label)
        scope.append(argument)
    mutation = raw_entry.get("mutation")
    if mutation is not None and not isinstance(mutation, str):
        raise ManifestError(f"{label}: 'mutation' must be a string when given")
    expect_failing: tuple[str, ...] | None = None
    if "expect_failing" in raw_entry:
        raw_expected = raw_entry["expect_failing"]
        patterns: tuple[str, ...] = ()
        if _is_json_array(raw_expected):
            patterns = tuple(
                pattern for pattern in raw_expected if isinstance(pattern, str) and pattern
            )
        if not _is_json_array(raw_expected) or len(patterns) != len(raw_expected):
            raise ManifestError(
                f"{label}: 'expect_failing' must be a list of non-empty node ids or glob "
                "patterns ([] declares that nothing may fail)",
            )
        expect_failing = patterns
    isolates: str | None = None
    if "isolates" in raw_entry:
        raw_isolates = raw_entry["isolates"]
        if not isinstance(raw_isolates, str) or not raw_isolates:
            raise ManifestError(f"{label}: 'isolates' must be one non-empty node id")
        if expect_failing is not None:
            raise ManifestError(
                f"{label}: give either 'isolates' (exactly one row must fail) or "
                "'expect_failing' (a declared set), not both",
            )
        isolates = raw_isolates
    first = sites[0]
    if single_anchor:
        derived = _describe_mutation(first.anchor, first.replacement)
    elif len(sites) == 1:
        derived = first.describe()
    else:
        derived = "; ".join(
            f"site {index} `{site.relative_target}`: {site.describe()}"
            for index, site in enumerate(sites, 1)
        )
    return ProofEntry(
        label=label,
        target=first.target,
        anchor=first.anchor,
        replacement=first.replacement,
        # Derived, never taken from the manifest: 'mutation' is prose about the
        # bytes and cannot stand in for the bytes (see ProofEntry.mutation_applied).
        mutation=derived,
        scope=tuple(scope),
        manifest_position=position,
        prose=mutation or "",
        sites=() if single_anchor else sites,
        expect_failing=expect_failing,
        isolates=isolates,
    )


def _diff_side_path(raw: str) -> str:
    """Return the path of a ``---``/``+++`` header, without any timestamp suffix."""
    return raw.split("\t", 1)[0].strip()


def _parse_unified_diff(text: str, label: str) -> dict[str, tuple[PatchHunk, ...]]:
    """Return each file section of a unified diff as ``{post-image path: hunks}``.

    ``a/``/``b/`` prefixes are dropped when both sides carry them (``git diff``'s
    default). Lines outside a file header or hunk (``diff --git``, ``index``,
    mode lines) are ignored; a section that creates or deletes a file, or carries
    no hunk (a binary change), is refused.
    """
    lines = text.split("\n")
    if lines and lines[-1] == "":
        _ = lines.pop()
    sections: dict[str, list[PatchHunk]] = {}
    current: list[PatchHunk] | None = None
    index = 0
    while index < len(lines):
        line = lines[index]
        if (
            line.startswith("--- ")
            and index + 1 < len(lines)
            and lines[index + 1].startswith("+++ ")
        ):
            old_path = _diff_side_path(line[4:])
            new_path = _diff_side_path(lines[index + 1][4:])
            if "/dev/null" in (old_path, new_path):
                raise ManifestError(
                    f"{label}: the section {old_path} -> {new_path} creates or deletes a file, "
                    "which a reverse patch does not revert; mutate that file with a pre-image",
                )
            if old_path.startswith("a/") and new_path.startswith("b/"):
                new_path = new_path[2:]
            current = sections.setdefault(new_path, [])
            index += 2
            continue
        match = HUNK_HEADER.match(line)
        if match is None:
            index += 1
            continue
        if current is None:
            raise ManifestError(f"{label}: a hunk header precedes every ---/+++ file header")
        hunk, index = _read_hunk(lines, index, match, label)
        current.append(hunk)
    if not sections:
        raise ManifestError(f"{label}: no ---/+++ file section found; not a unified diff")
    empty = sorted(path for path, hunks in sections.items() if not hunks)
    if empty:
        raise ManifestError(f"{label}: no hunk for {empty} (a binary or mode-only change)")
    return {path: tuple(hunks) for path, hunks in sections.items()}


def _read_hunk(
    lines: Sequence[str],
    index: int,
    match: re.Match[str],
    label: str,
) -> tuple[PatchHunk, int]:
    """Return the hunk whose header ``match`` read at ``lines[index]``, and the next index."""
    old_count = int(match.group(2)) if match.group(2) is not None else 1
    new_count = int(match.group(4)) if match.group(4) is not None else 1
    old: list[PatchLine] = []
    new: list[PatchLine] = []
    previous: tuple[list[PatchLine], ...] = ()
    index += 1
    while index < len(lines):
        line = lines[index]
        if line.startswith("\\"):
            # "\ No newline at end of file" qualifies the line before it, on its sides.
            for side in previous:
                side[-1] = (side[-1][0], False)
            index += 1
            continue
        if len(old) >= old_count and len(new) >= new_count:
            break
        tag, content = (line[:1], line[1:]) if line else (" ", "")
        if tag == " ":
            old.append((content, True))
            new.append((content, True))
            previous = (old, new)
        elif tag == "-":
            old.append((content, True))
            previous = (old,)
        elif tag == "+":
            new.append((content, True))
            previous = (new,)
        else:
            raise ManifestError(f"{label}: malformed hunk line {line!r} under {match.group(0)!r}")
        index += 1
    if len(old) != old_count or len(new) != new_count:
        raise ManifestError(
            f"{label}: hunk {match.group(0)!r} is truncated ({len(old)}/{old_count} pre-image, "
            f"{len(new)}/{new_count} post-image lines)",
        )
    return (
        PatchHunk(
            new_start=int(match.group(3)),
            old_lines=tuple(old),
            new_lines=tuple(new),
        ),
        index,
    )


def _split_patch_lines(text: str) -> list[PatchLine]:
    """Return ``text`` as ``(content, ends_with_newline)`` lines, split on newlines only."""
    if not text:
        return []
    parts = text.split("\n")
    if parts[-1] == "":
        return [(part, True) for part in parts[:-1]]
    return [(part, True) for part in parts[:-1]] + [(parts[-1], False)]


def _reverse_hunks(text: str, hunks: Sequence[PatchHunk], relative_target: str) -> str:
    """Return ``text`` with every hunk's post-image replaced by its pre-image.

    A hunk is located by content: its post-image must occur exactly once, and
    several occurrences are resolved only by the header's own position (shifted
    by the hunks already reverted above it). Anything else raises
    :class:`SiteError` before a byte is written.
    """
    lines = _split_patch_lines(text)
    offset = 0
    for number, hunk in enumerate(hunks, 1):
        post = list(hunk.new_lines)
        expected = (hunk.new_start - 1 if post else hunk.new_start) + offset
        if post:
            starts = [
                start
                for start in range(len(lines) - len(post) + 1)
                if lines[start : start + len(post)] == post
            ]
        else:
            starts = [expected] if 0 <= expected <= len(lines) else []
        found = len(starts)
        if found > 1:
            starts = [start for start in starts if start == expected]
        if len(starts) != 1:
            raise SiteError(
                f"reverse-patch hunk {number} for {relative_target} does not apply: its "
                f"post-image occurs {found} time(s) in the file as it stands"
                + (" and none at the hunk header's position" if found > 1 else "")
                + "; no mutation was applied",
            )
        start = starts[0]
        lines[start : start + len(post)] = list(hunk.old_lines)
        offset += len(hunk.old_lines) - len(post)
    reverted = "".join(content + ("\n" if newline else "") for content, newline in lines)
    if reverted == text:
        raise SiteError(
            f"the reverse patch leaves {relative_target} unchanged, so it would mutate nothing",
        )
    return reverted


def _describe_mutation(anchor: str, replacement: str | None) -> str:
    """Return a one-line rendering of the bytes this mutation replaces, from the bytes."""
    if replacement is None:
        return f"deleted: `{_one_line(anchor)}`"
    return f"`{_one_line(anchor)}` -> `{_one_line(replacement)}`"


def _one_line(text: str, limit: int = 120) -> str:
    """Return ``text`` collapsed to one whitespace-normalized line, truncated."""
    collapsed = " ".join(text.split())
    if len(collapsed) <= limit:
        return collapsed
    return collapsed[: limit - 3] + "..."


def load_manifest(manifest_path: Path) -> tuple[tuple[ProofEntry, ...], str | None]:
    """Return the manifest's proof entries and its optional scratch-root override."""
    try:
        document = _loads(manifest_path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as error:
        raise ManifestError(f"{manifest_path}: invalid JSON: {error}") from error
    if not _is_json_object(document):
        raise ManifestError(f"{manifest_path}: the manifest must be a JSON object")
    unknown = sorted(set(document) - MANIFEST_KEYS)
    if unknown:
        raise ManifestError(f"{manifest_path}: unknown key(s) {unknown}")
    raw_proofs = document.get("proofs")
    if not _is_json_array(raw_proofs) or not raw_proofs:
        raise ManifestError(f"{manifest_path}: 'proofs' must be a non-empty list")
    scratch_root = document.get("scratch_root")
    if scratch_root is not None and not isinstance(scratch_root, str):
        raise ManifestError(f"{manifest_path}: 'scratch_root' must be a string when given")
    base = manifest_path.resolve().parent
    entries = tuple(
        _parse_entry(raw, position, base) for position, raw in enumerate(raw_proofs, 1)
    )
    labels = [entry.label for entry in entries]
    duplicates = sorted({label for label in labels if labels.count(label) > 1})
    if duplicates:
        raise ManifestError(f"{manifest_path}: duplicate label(s) {duplicates}")
    return entries, scratch_root


def select_entries(
    entries: Sequence[ProofEntry],
    selectors: Sequence[str],
) -> tuple[ProofEntry, ...]:
    """Return the entries matching ``selectors`` (1-based index or label substring)."""
    if not selectors:
        return tuple(entries)
    selected: list[ProofEntry] = []
    for selector in selectors:
        if selector.isdigit():
            index = int(selector)
            if not 1 <= index <= len(entries):
                raise ManifestError(f"--only {selector}: no such entry (1-{len(entries)})")
            matches = [entries[index - 1]]
        else:
            matches = [entry for entry in entries if selector in entry.label]
            if not matches:
                raise ManifestError(f"--only {selector!r}: matched no entry label")
        for match in matches:
            if match not in selected:
                selected.append(match)
    return tuple(selected)


@dataclass(frozen=True)
class ManifestSelection:
    """How much of the manifest a run covered, and by what selector it was narrowed.

    This exists because the fail-open is in the *record*, not in the run.
    ``--only`` is a legitimate flag - Worker-3's mandatory independent re-run
    covers a subset by design - but the block it emitted was indistinguishable
    from a complete run's, and Worker-3 audits the record rather than the command
    line. A subset run is honest evidence once it is labelled as a subset, so the
    report carries the selection rather than the tool refusing the flag.
    """

    manifest_total: int
    selectors: tuple[str, ...]
    omitted_labels: tuple[str, ...]

    @property
    def selected_total(self) -> int:
        """Return how many manifest entries this run selected."""
        return self.manifest_total - len(self.omitted_labels)

    @property
    def is_partial(self) -> bool:
        """Whether any manifest entry went unproved (selectors that cover all are not partial)."""
        return bool(self.omitted_labels)

    @property
    def selector_text(self) -> str:
        """Return the ``--only`` selectors as they were given on the command line."""
        if not self.selectors:
            return "no selector"
        return " ".join(f"--only {selector}" for selector in self.selectors)


def describe_selection(
    entries: Sequence[ProofEntry],
    selected: Sequence[ProofEntry],
    selectors: Sequence[str],
) -> ManifestSelection:
    """Return which of ``entries`` the run covers and which it leaves unproved."""
    chosen = {entry.label for entry in selected}
    return ManifestSelection(
        manifest_total=len(entries),
        selectors=tuple(selectors),
        omitted_labels=tuple(entry.label for entry in entries if entry.label not in chosen),
    )


def _sha256(path: Path) -> str:
    """Return the hex SHA-256 of ``path``'s bytes."""
    return hashlib.sha256(path.read_bytes()).hexdigest()


def git_blob_id(data: bytes) -> str:
    """Return the id ``git hash-object`` gives ``data``, computed without invoking git."""
    return hashlib.sha1(b"blob %d\0" % len(data) + data, usedforsecurity=False).hexdigest()


def _read_text_if_present(path: Path) -> str | None:
    """Return the text of ``path``, or ``None`` when no file is there as it is read.

    The read is the existence check: under a scratch root in the temporary
    directory, a file the OS purge removes after a separate check would raise.
    """
    try:
        return path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return None


@dataclass(frozen=True)
class RunCapture:
    """Where one run's probe plugin lives and writes, and where its raw output is kept."""

    probe_directory: Path
    probe_output: Path
    log_path: Path


def _new_capture(scratch_root: Path, entry: ProofEntry, run_name: str) -> RunCapture:
    """Return a fresh capture for one run, writing the probe plugin into the scratch root.

    The plugin is rewritten unless it already holds :data:`PROBE_SOURCE`. The
    read is the existence check (:func:`_read_text_if_present`): the scratch
    root may sit in a temporary directory the OS cleans, so a plugin removed
    after a separate check is written again instead of raising.
    """
    probe_directory = scratch_root / PROBE_DIRECTORY_NAME
    probe_directory.mkdir(parents=True, exist_ok=True)
    probe_file = probe_directory / f"{PROBE_MODULE_NAME}.py"
    if _read_text_if_present(probe_file) != PROBE_SOURCE:
        _ = probe_file.write_text(PROBE_SOURCE, encoding="utf-8")
    runs = scratch_root / RUNS_DIRECTORY_NAME
    runs.mkdir(parents=True, exist_ok=True)
    digest = hashlib.sha256(entry.label.encode("utf-8")).hexdigest()[:8]
    stem = f"{entry.manifest_position:03d}-{digest}-{run_name}"
    capture = RunCapture(
        probe_directory=probe_directory,
        probe_output=runs / f"{stem}.probe.jsonl",
        log_path=runs / f"{stem}.log",
    )
    capture.probe_output.unlink(missing_ok=True)
    return capture


def _read_probe(path: Path) -> tuple[tuple[tuple[str, str], ...], tuple[Provenance, ...]]:
    """Return the crash lines and provenance records the probe plugin wrote.

    A run whose probe wrote nothing, or whose output is gone when it is read,
    has none; the read is the existence check (:func:`_read_text_if_present`).
    """
    text = _read_text_if_present(path)
    if text is None:
        return (), ()
    crashes: dict[str, str] = {}
    provenance: list[Provenance] = []
    for raw_line in text.splitlines():
        if not raw_line.strip():
            continue
        record = _loads(raw_line)
        if not _is_json_object(record):
            raise RuntimeError(f"{path}: probe line is not a JSON object: {raw_line[:200]!r}")
        if record.get("kind") == "provenance":
            package_file = record.get("package_file")
            error = record.get("error")
            raw_databases = record.get("databases")
            databases: dict[str, object] = {}
            if raw_databases:
                if not _is_json_object(raw_databases):
                    raise RuntimeError(f"{path}: probe 'databases' is not a JSON object")
                databases = raw_databases
            observed = Provenance(
                role=str(record.get("role")),
                package_file=None if package_file is None else str(package_file),
                package_imported_by_run=bool(record.get("package_imported_by_run")),
                databases=tuple(sorted((alias, str(name)) for alias, name in databases.items())),
                executable=str(record.get("executable")),
                cwd=str(record.get("cwd")),
                rootpath=str(record.get("rootpath")),
                error=None if error is None else str(error),
            )
            if observed not in provenance:
                provenance.append(observed)
        else:
            _ = crashes.setdefault(str(record.get("nodeid")), str(record.get("crash")))
    return tuple(crashes.items()), tuple(provenance)


def _parse_run_output(stdout: str) -> tuple[tuple[str, ...], tuple[str, ...], str]:
    """Return failing node ids, erroring node ids, and the summary line.

    Node ids are read only below pytest's ``short test summary info`` header. A
    captured-log section above it prints records as ``ERROR    <logger>:...``, and
    reading those as rows would count a logged error as a setup error and void a
    valid count.
    """
    failed: list[str] = []
    errored: list[str] = []
    summary = ""
    in_short_summary = False
    for raw_line in stdout.splitlines():
        line = raw_line.rstrip()
        if SHORT_SUMMARY_HEADER.fullmatch(line):
            in_short_summary = True
        elif not in_short_summary:
            if line.strip():
                summary = line.strip()
        elif line.startswith("FAILED "):
            node_id = line[len("FAILED ") :].split(" - ", 1)[0].strip()
            if node_id and node_id not in failed:
                failed.append(node_id)
        elif line.startswith("ERROR "):
            node_id = line[len("ERROR ") :].split(" - ", 1)[0].strip()
            if node_id and node_id not in errored:
                errored.append(node_id)
        elif line.strip():
            summary = line.strip()
    return tuple(failed), tuple(errored), summary


@dataclass
class _StopRequest:
    """The first stop signal this run received, when, and the scope process group running now."""

    signum: int | None = None
    stopped_at: float = 0.0
    scope: subprocess.Popen[str] | None = None


_STOP = _StopRequest()


@dataclass
class _ScopeLaunch:
    """The program and environment every scope of the running :func:`main` starts with."""

    command: tuple[str, ...] = ()
    environment: dict[str, str] | None = None


_LAUNCH = _ScopeLaunch()


def _resolve_scope_launch() -> tuple[tuple[str, ...], dict[str, str]]:
    """Return ``PYTEST_COMMAND`` and its environment as ``uv run`` in the root would start them.

    Raises:
        _stop_signals.LaunchError: ``uv run`` could not resolve the environment, or pytest is
            not in it.

    """
    command, environment = _stop_signals.uv_run_launch(UV_RUN, PYTEST_COMMAND, cwd=REPO_ROOT)
    return tuple(command), environment


def _request_stop(signum: int, _frame: FrameType | None) -> None:
    """Signal handler: record the stop and signal the running scope's process group; never raise.

    Raising here would unwind from whatever bytecode the signal lands on,
    including the middle of a restore. The scope runs in its own session, so
    the first stop is forwarded to its whole group as received; no uv is in
    that group to deliver it a second time, so a ``SIGINT`` lets pytest tear
    down, while ``SIGTERM``, ``SIGHUP`` and ``SIGQUIT`` end it without a
    teardown. A repeat stop at least :data:`STOP_REPEAT_GRACE`
    seconds after the first sends ``SIGKILL`` for a scope that will not end;
    one inside that window is the first delivered twice and sends nothing.
    The run waits for the group either way, so nothing is left reading the
    tree once it is restored.
    """
    now = time.monotonic()
    if _STOP.signum is None:
        _STOP.signum = signum
        _STOP.stopped_at = now
        _signal_scope(signum)
    elif now - _STOP.stopped_at >= STOP_REPEAT_GRACE:
        _signal_scope(signal.SIGKILL)


def _signal_scope(signum: int) -> None:
    """Send ``signum`` to the running scope's process group, if one is running; never raise."""
    _stop_signals.signal_group(_STOP.scope, signum)


def _raise_if_stopped() -> None:
    """Raise :class:`RunInterruptedError` when a stop signal has arrived."""
    if _STOP.signum is not None:
        raise RunInterruptedError(_STOP.signum)


@contextlib.contextmanager
def _stop_on_signals() -> Generator[None, None, None]:
    """Route :data:`STOP_SIGNALS` to :func:`_request_stop` for one run, then put back what was there.

    Installed by :func:`main` (never at import, and only from the main thread,
    which is the only thread ``signal.signal`` accepts). A signal whose
    disposition is ``SIG_IGN`` is left alone: whoever started the run asked for
    it to survive that signal. The previous handlers are put back on the way
    out and the stop request ends with the run, so a later run in the same
    process starts unstopped.
    """
    try:
        with _stop_signals.routed_to(_request_stop):
            yield
    finally:
        _STOP.signum = None


def _say_waiting(line: str) -> None:
    """Print the pytest lock's waiting line (``scripts/_locks.py::ToolLock.hold``) on stderr."""
    print(f"prove_failability: {line}", file=sys.stderr)


def _run_scope(entry: ProofEntry, capture: RunCapture | None = None) -> RunOutcome:
    """Run one entry's focused pytest scope and return what it reported.

    With ``capture`` the run loads the probe plugin (``-p`` plus ``PYTHONPATH``)
    and its raw stdout and stderr are kept at ``capture.log_path``, headed by the
    exact argv and the environment additions.

    The scope is ``PYTEST_COMMAND`` in the environment :func:`main` resolved
    for its run (resolved here when called outside one). It runs in a session
    of its own, so a stop signal reaches it only through
    :func:`_request_stop`, which forwards it to the whole group; a scope
    started after a stop is sent that signal as soon as it is recorded.
    Either way this raises :class:`RunInterruptedError` instead of returning:
    a cut-short run measured nothing. The scope runs under the checkout's pytest
    lock (``scripts/_locks.py::ToolLock.hold``), waiting while another pytest holds
    it; a run started under a holder (``work.py run -- pytest`` whose tests run
    this) inherits the hold and never waits on it.
    """
    launch, resolved = (
        (_LAUNCH.command, _LAUNCH.environment)
        if _LAUNCH.environment is not None
        else _resolve_scope_launch()
    )
    command = [*launch, *entry.scope]
    additions: dict[str, str] = {}
    if capture is not None:
        command = [
            *launch,
            "-p",
            PROBE_MODULE_NAME,
            *entry.scope,
        ]
        inherited = resolved.get("PYTHONPATH")
        python_path = str(capture.probe_directory)
        if inherited:
            python_path += os.pathsep + inherited
        additions = {
            "PYTHONPATH": python_path,
            PROBE_OUTPUT_ENV: str(capture.probe_output),
            PROBE_PACKAGE_ENV: PACKAGE_NAME,
        }
    started = time.monotonic()
    with (
        _locks.PYTEST.hold(
            REPO_ROOT,
            f"prove_failability {REPO_ROOT.name} pid {os.getpid()}",
            say=_say_waiting,
            check=_raise_if_stopped,
            environ=resolved,
        ) as held,
        subprocess.Popen(
            command,
            cwd=REPO_ROOT,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            env={**resolved, **additions, **held},
            start_new_session=True,
        ) as process,
    ):
        _STOP.scope = process
        try:
            if _STOP.signum is not None:
                # The stop came before this scope was recorded, so it reached none.
                _signal_scope(_STOP.signum)
            stdout, stderr = process.communicate()
        finally:
            _STOP.scope = None
    _raise_if_stopped()
    wall_seconds = round(time.monotonic() - started, 2)
    failed, errored, summary = _parse_run_output(stdout)
    if not summary:
        summary = (stderr.strip().splitlines() or ["<no output>"])[-1]
    if capture is None:
        return RunOutcome(
            failed_node_ids=failed,
            error_node_ids=errored,
            summary=summary,
            return_code=process.returncode,
            wall_seconds=wall_seconds,
        )
    header = [f"argv: {json.dumps(command)}", f"cwd: {REPO_ROOT}"]
    header.extend(f"env: {name}={value}" for name, value in additions.items())
    _ = capture.log_path.write_text(
        "\n".join(header)
        + f"\nexit code: {process.returncode}\n\n--- stdout ---\n{stdout}"
        + f"\n--- stderr ---\n{stderr}",
        encoding="utf-8",
    )
    crash_lines, provenance = _read_probe(capture.probe_output)
    return RunOutcome(
        failed_node_ids=failed,
        error_node_ids=errored,
        summary=summary,
        return_code=process.returncode,
        crash_lines=crash_lines,
        provenance=provenance,
        wall_seconds=wall_seconds,
        log_path=str(capture.log_path),
    )


def _write_marker(path: Path, payload: dict[str, object]) -> None:
    """Write a scratch marker naming a live mutation or a failed restore."""
    payload = dict(payload, written_at=datetime.now(timezone.utc).isoformat())
    _ = path.write_text(json.dumps(payload, indent=2, sort_keys=True) + "\n", encoding="utf-8")


def _restore_and_prove(target: Path, pristine: Path) -> str:
    """Restore ``target`` from ``pristine`` and return the byte-comparison proof.

    Every failure mode of the restore itself - the copy raising, the read
    raising, the bytes differing - becomes a :class:`RestoreProofError`, so the
    caller has exactly one exception to treat as "the tree may still be
    mutated" and cannot mistake an ``OSError`` for an ordinary run failure.
    """
    try:
        _ = shutil.copyfile(pristine, target)
        target_digest = _sha256(target)
        pristine_digest = _sha256(pristine)
    except OSError as error:
        raise RestoreProofError(
            f"{target} could not be restored from the pristine copy {pristine}: {error}",
        ) from error
    identical = filecmp.cmp(str(pristine), str(target), shallow=False)
    if not identical or target_digest != pristine_digest:
        raise RestoreProofError(
            f"{target} does NOT match the pristine copy {pristine} after restore: "
            f"sha256 {target_digest} vs {pristine_digest}",
        )
    return (
        f"filecmp.cmp(shallow=False) True; sha256 {target_digest[:16]}... == "
        f"{pristine_digest[:16]}... (vs pre-mutation copy)"
    )


def execute_entry(
    entry: ProofEntry,
    scratch_root: Path,
    *,
    capture_baseline: bool = True,
    anchors_only: bool = False,
    provenance_required: bool = False,
) -> ProofResult:
    """Prove one boundary: plan every site, copy, baseline, mutate, run, restore, compare.

    ``capture_baseline`` defaults to ``True`` because the pre-mutation state of
    the same scope is a mandatory recorded field, not an option: without it the
    attributable count is the raw failure set, and one pre-existing failing row
    silently inflates it.

    Every site is applied in memory before anything is written, so an anchor
    that does not match exactly once, a reverse patch that does not apply, or a
    pre-image identical to the file aborts the entry with nothing mutated. The
    copies are taken before anything is written and every mutated file is
    restored in a ``finally``, so no return path and no exception leaves a
    mutation live. A stop signal never raises where it lands: it reaches this
    function only as :class:`RunInterruptedError` from a finished scope run,
    so the ``finally`` is never cut short. A restore that cannot be proved raises
    :class:`RestoreProofError` rather than being reported as one entry's failure.

    The copies go to the tree's state directory, beside the live-mutation
    marker that names them. However the entry ends with no mutation live, the
    marker is gone first and the copies then move to ``<scratch>/pristine``,
    where the returned records name them; a restore that could not be proved
    leaves both in the state directory.
    """
    try:
        plan = _plan_files(entry)
    except SiteError as error:
        return ProofResult(
            entry=entry,
            outcome=None,
            restore_proof="not applicable; nothing was mutated",
            failure=str(error),
        )
    if anchors_only:
        return ProofResult(
            entry=entry,
            outcome=None,
            restore_proof="not applicable; --check-anchors-only",
            failure=None,
        )
    state_directory = _tree_state_directory()
    marker = state_directory / ACTIVE_MARKER_NAME
    pristines: list[Path] = []
    destination = state_directory
    # No mutation is live until the marker is written, nor once every restore is proved
    # and the marker deleted; whenever the entry ends that way, its copies leave the state
    # directory. A restore that could not be proved leaves them there with the markers.
    no_mutation_live = True
    moved: dict[Path, Path] = {}
    try:
        try:
            pristine_directory = _open_tree_state_directory()
            for planned in plan:
                destination = pristine_directory / _pristine_name_for(entry, planned.target)
                _ = shutil.copy2(planned.target, destination)
                pristines.append(destination)
        except OSError as error:
            # Nothing has been mutated yet, so this is one entry's failure and not a
            # tree emergency - but it must never become "mutate first, copy later".
            return ProofResult(
                entry=entry,
                outcome=None,
                restore_proof="not applicable; nothing was mutated",
                failure=(
                    f"the pre-mutation copy to {destination} failed ({error}); nothing was mutated"
                ),
            )
        baseline = (
            _run_scope(entry, _new_capture(scratch_root, entry, "baseline"))
            if capture_baseline
            else None
        )
        pre_existing = baseline.failed_node_ids if baseline is not None else ()
        _write_marker(marker, _marker_payload(entry, plan, pristines))
        no_mutation_live = False
        mutated_blobs: dict[Path, str] = {}
        try:
            for planned in plan:
                _ = planned.target.write_bytes(planned.mutated)
                mutated_blobs[planned.target] = git_blob_id(planned.target.read_bytes())
            outcome = _run_scope(entry, _new_capture(scratch_root, entry, "mutant"))
        finally:
            files = _restore_every_file(entry, plan, pristines, mutated_blobs, state_directory)
            marker.unlink(missing_ok=True)
            no_mutation_live = True
    finally:
        if no_mutation_live:
            moved = _retire_pristine_copies(pristines, scratch_root, state_directory)
    files = tuple(
        dataclasses.replace(record, pristine=str(moved[Path(record.pristine)])) for record in files
    )
    return ProofResult(
        entry=entry,
        outcome=outcome,
        restore_proof="; ".join(
            record.restore_proof
            if len(files) == 1
            else f"`{record.relative_target}`: {record.restore_proof}"
            for record in files
        ),
        failure=None,
        baseline=baseline,
        pre_existing_node_ids=pre_existing,
        files=files,
        provenance_required=provenance_required,
    )


@dataclass(frozen=True)
class PlannedFile:
    """One file an entry will write: its bytes now and the bytes every site on it produces."""

    target: Path
    original: bytes
    mutated: bytes
    sites: tuple[MutationSite, ...]


def _plan_files(entry: ProofEntry) -> tuple[PlannedFile, ...]:
    """Return every file the entry mutates with its mutated bytes, writing nothing.

    Anchor sites read the file as text the way the original single-site loop
    did; a pre-image or reverse patch reads its bytes exactly, since each owns
    its file alone. A failing site is named by position when there are several.
    """
    sites = entry.mutation_sites
    planned: list[PlannedFile] = []
    for target in entry.targets:
        on_target = tuple(site for site in sites if site.target == target)
        original = target.read_bytes()
        if all(site.kind == ANCHOR_KIND for site in on_target):
            text = target.read_text(encoding="utf-8")
        else:
            text = original.decode("utf-8")
        for site in on_target:
            try:
                text = site.apply(text)
            except SiteError as error:
                if len(sites) == 1:
                    raise
                number = sites.index(site) + 1
                raise SiteError(f"site {number} (`{site.relative_target}`): {error}") from error
        planned.append(PlannedFile(target, original, text.encode("utf-8"), on_target))
    return tuple(planned)


def _marker_payload(
    entry: ProofEntry,
    plan: Sequence[PlannedFile],
    pristines: Sequence[Path],
) -> dict[str, object]:
    """Return the live-mutation marker: the first file at top level, every file under ``files``."""
    files = [
        {
            "mutated_file": str(planned.target),
            "restore_from": str(pristine),
            "restore_with": f"cp {pristine} {planned.target}",
        }
        for planned, pristine in zip(plan, pristines, strict=True)
    ]
    return {
        "label": entry.label,
        "pid": os.getpid(),
        **files[0],
        "files": files,
    }


def _retire_pristine_copies(
    pristines: Sequence[Path],
    scratch_root: Path,
    state_directory: Path,
) -> dict[Path, Path]:
    """Move an entry's pristine copies to ``<scratch>/pristine``; return where each now is.

    Called only once no mutation of the entry's is live, after its marker is
    deleted, so a marker never names a copy that has moved. Each copy keeps
    its name; one that cannot be moved stays in the state directory, and the
    returned mapping names it there. The tree's state directory is then removed
    if nothing is left in it, so at rest it does not exist; the shared
    ``prove_failability`` directory above it stays.
    """
    destination_directory = scratch_root / PRISTINE_DIRECTORY_NAME
    moved: dict[Path, Path] = {}
    for pristine in pristines:
        destination = destination_directory / pristine.name
        try:
            destination_directory.mkdir(parents=True, exist_ok=True)
            _ = shutil.move(pristine, destination)
        except OSError:
            moved[pristine] = pristine
        else:
            moved[pristine] = destination
    for directory in (state_directory / PRISTINE_DIRECTORY_NAME, state_directory):
        with contextlib.suppress(OSError):
            directory.rmdir()
    return moved


def _restore_every_file(
    entry: ProofEntry,
    plan: Sequence[PlannedFile],
    pristines: Sequence[Path],
    mutated_blobs: dict[Path, str],
    state_directory: Path,
) -> tuple[FileRecord, ...]:
    """Restore and byte-prove every planned file, attempting all before raising.

    A file whose restore cannot be proved does not stop the others from being
    restored; the first failure is raised once every file has been attempted,
    and the marker names every file that failed.
    """
    records: list[FileRecord] = []
    failures: list[tuple[PlannedFile, Path, RestoreProofError]] = []
    for planned, pristine in zip(plan, pristines, strict=True):
        try:
            proof = _restore_and_prove(planned.target, pristine)
        except RestoreProofError as error:
            failures.append((planned, pristine, error))
            continue
        restored = planned.target.read_bytes()
        records.append(
            FileRecord(
                relative_target=planned.target.relative_to(REPO_ROOT).as_posix(),
                pristine=str(pristine),
                blob_before=git_blob_id(planned.original),
                blob_mutated=mutated_blobs.get(planned.target, "not written"),
                blob_after=git_blob_id(restored),
                sha256_before=hashlib.sha256(planned.original).hexdigest(),
                sha256_after=hashlib.sha256(restored).hexdigest(),
                diff=_unified_diff(planned),
                restore_proof=proof,
            ),
        )
    if failures:
        first_planned, first_pristine, first_error = failures[0]
        _write_marker(
            state_directory / RESTORE_FAILED_MARKER_NAME,
            {
                "label": entry.label,
                "mutated_file": str(first_planned.target),
                "restore_from": str(first_pristine),
                "detail": str(first_error),
                "files": [
                    {
                        "mutated_file": str(planned.target),
                        "restore_from": str(pristine),
                        "detail": str(error),
                    }
                    for planned, pristine, error in failures
                ],
            },
        )
        raise first_error
    return tuple(records)


def _unified_diff(planned: PlannedFile) -> str:
    """Return the full unified diff from a file's pre-mutation bytes to its mutated bytes."""
    relative = planned.target.relative_to(REPO_ROOT).as_posix()
    return "".join(
        difflib.unified_diff(
            planned.original.decode("utf-8", errors="replace").splitlines(keepends=True),
            planned.mutated.decode("utf-8", errors="replace").splitlines(keepends=True),
            fromfile=f"a/{relative}",
            tofile=f"b/{relative}",
        ),
    )


def _pristine_name_for(entry: ProofEntry, target: Path) -> str:
    """Return a collision-free scratch filename for one of an entry's mutated files."""
    flattened = target.relative_to(REPO_ROOT).as_posix().replace("/", "__")
    digest = hashlib.sha256(entry.label.encode("utf-8")).hexdigest()[:8]
    return f"{digest}__{flattened}"


def _verdict(result: ProofResult) -> str:
    """Return the acceptance verdict for one proved boundary."""
    if result.failure is not None:
        return f"**ENTRY ERROR** - {result.failure}"
    if result.outcome is None:
        if result.entry.sites:
            return "every site applies to the file as it stands (no run; --check-anchors-only)"
        return "anchor matches exactly once (no run; --check-anchors-only)"
    notes: list[str] = []
    invalid = result.invalid_count_reason
    if invalid is not None:
        notes.append(f"**INVALID COUNT - {invalid}**")
    expectation = result.expectation
    if expectation is not None and invalid is None:
        if result.entry.isolates is not None:
            notes.append(_isolation_verdict(expectation))
        else:
            notes.append(_expectation_verdict(expectation, result.failed_count))
    if result.is_weakly_pinned:
        notes.append("**WEAKLY PINNED - revision-needed**")
    if result.is_inside_rerun_floor:
        notes.append("inside Worker-3's mandatory re-run floor (<= 3 rows)")
    if not notes:
        notes.append("pinned")
    return "; ".join(notes)


def _expectation_verdict(expectation: Expectation, failed_count: int) -> str:
    """Return the verdict for a declared ``expect_failing`` set against a valid count."""
    if expectation.is_met and not expectation.declared:
        return "behaviour preserved: no row failed, as `expect_failing: []` declares"
    if expectation.is_met:
        return (
            f"pinned: the {failed_count} failing row(s) are exactly the declared `expect_failing`"
        )
    parts: list[str] = []
    if expectation.missing:
        missing = ", ".join(f"`{pattern}`" for pattern in expectation.missing)
        parts.append(f"declared but not failing: {missing}")
    if expectation.missing_but_failing_at_baseline:
        already = ", ".join(f"`{p}`" for p in expectation.missing_but_failing_at_baseline)
        parts.append(f"of those, already failing before the mutation: {already}")
    if expectation.unexpected:
        unexpected = ", ".join(f"`{node}`" for node in expectation.unexpected)
        parts.append(f"failing but not declared: {unexpected}")
    return f"**EXPECTATION NOT MET - revision-needed** ({'; '.join(parts)})"


def _isolation_verdict(expectation: Expectation) -> str:
    """Return the verdict for a declared ``isolates`` row against a valid count."""
    (isolated,) = expectation.declared
    if expectation.is_met:
        return f"row isolated: exactly the declared row `{isolated}` failed, and no other"
    parts: list[str] = []
    if expectation.missing:
        parts.append(f"declared row not failing: `{isolated}`")
    if expectation.missing_but_failing_at_baseline:
        parts.append("it was already failing before the mutation")
    if expectation.unexpected:
        extra = ", ".join(f"`{node}`" for node in expectation.unexpected)
        parts.append(f"extra failing rows: {extra}")
    return f"**ROW ISOLATION NOT MET - revision-needed** ({'; '.join(parts)})"


@dataclass(frozen=True)
class ReportContext:
    """Where the run happened: the tree mutated, the declared workspace, the scratch directory.

    ``scratch_root`` is the directory this run wrote its probe plugin, run logs
    and the pristine copies of proved restores to; ``scratch_root_given`` is the
    explicit root it was namespaced under, or ``None`` when it is the tree's
    namespace under the system temporary directory. ``state_directory`` is where
    a live mutation's pristine copies and markers sit, whatever the scratch.
    """

    repo_root: Path
    workspace: Path | None
    scratch_root: Path
    state_directory: Path
    scratch_root_given: Path | None = None

    @property
    def active_marker(self) -> Path:
        """Return where a live mutation's marker sits while the mutation is live."""
        return self.state_directory / ACTIVE_MARKER_NAME

    @property
    def restore_failed_marker(self) -> Path:
        """Return where a restore that could not be proved is recorded."""
        return self.state_directory / RESTORE_FAILED_MARKER_NAME

    def describe_scratch(self) -> str:
        """Return where this run's scratch state lives and how it was chosen."""
        if self.scratch_root_given is None:
            origin = (
                "this repository root's namespace under the system temporary directory "
                "(no scratch root given)"
            )
        else:
            origin = (
                f"this repository root's namespace under the given scratch root "
                f"`{self.scratch_root_given}`"
            )
        return (
            f"scratch directory `{self.scratch_root}`, {origin}; while a mutation is live its "
            f"pristine copies and the live-mutation marker `{self.active_marker}` are in the "
            f"state directory `{self.state_directory}`, and the copies move to the scratch "
            "directory once the restore is proved"
        )

    def describe(self) -> str:
        """Return the record's workspace line."""
        workspace = f"`{self.workspace}`" if self.workspace is not None else "not given"
        return (
            f"Workspace: repository root mutated `{self.repo_root}`; `--workspace` {workspace}; "
            f"{self.describe_scratch()}."
        )


def render_report(
    results: Sequence[ProofResult],
    *,
    anchors_only: bool = False,
    abort: str | None = None,
    selection: ManifestSelection | None = None,
    context: ReportContext | None = None,
) -> str:
    """Return the markdown block for a build report's failability-proof subsection.

    ``abort`` names a restore that could not be proved. The partial record is
    still rendered (and still written to ``--output``): a run that stopped with a
    possibly-live mutation is exactly what the next reader must see first.

    ``selection`` says how much of the manifest ran. When ``--only`` narrowed it,
    the notice goes directly under the heading AND on the block's last line, and
    the ``#`` column switches to manifest positions - the two ends are where a
    pasted block loses text, and the column puts the fact in the data rather than
    only in prose. A run covering every manifest entry says nothing extra: the
    absence of the notice is only meaningful if it is never noise.
    """
    lines = ["### Failability proofs", ""]
    if selection is not None and selection.is_partial:
        lines.extend(_partial_record_notice(selection))
    lines.append(
        "Procedure, mechanized by `scripts/prove_failability.py`: the target is copied to the "
        "tree's state directory OUTSIDE the repo before any mutation, and the copy moves to the "
        "scratch directory once the restore is proved; the mutation site is located by an "
        "exact anchor asserted to match exactly once (any other count aborts the entry without "
        "writing); the same focused scope is run unmutated first, so rows already failing before "
        "the mutation are differenced out of the count; both runs' pytest exit codes are read, "
        "because a run that collected nothing or blew up emits no `FAILED` lines and would "
        "otherwise be recorded as a measured zero; both runs use `--no-cov`; the file is "
        "restored from the pre-mutation copy in a `finally` and the restore is proved by "
        "`filecmp.cmp(shallow=False)` plus a SHA-256 comparison. One boundary at a time, "
        "restored before the next. `git` is never invoked - the tree is legitimately dirty, so "
        "an empty `git diff` is unachievable and forcing one would destroy the build's own work.",
    )
    lines.append("")
    if context is not None:
        lines.append(context.describe())
        lines.append("")
    if abort is not None:
        lines.append(
            "**RUN ABORTED - A RESTORE COULD NOT BE PROVED; THE WORKING TREE MAY STILL HOLD A "
            f"MUTATION.** {abort} Entries after the aborted one were not attempted, so this is a "
            "PARTIAL record and not an acceptable proof of anything.",
        )
        lines.append("")
    if anchors_only:
        lines.append("Anchor validation only; no mutation was applied and no scope was run.")
        lines.append("")
    if selection is not None and selection.is_partial:
        lines.append(
            f"The `#` column below is the entry's position in the {selection.manifest_total}-entry "
            f"manifest, not a row number: {selection.selected_total} of those entries ran.",
        )
        lines.append("")
    # ``File mutated`` is the target as resolved and written to, and it is a column of
    # its own because the boundary label beside it is free manifest text: an entry
    # labelled `package/views.py::Mixin.method` with `"target": "tests/test_views.py"`
    # would otherwise render a record whose every file identity is the unchecked
    # label, so a mutation that landed in a test file would read as a removed
    # production boundary. The label is refused when it disagrees (see
    # _refuse_label_target_disagreement), and the value that falsifies it is rendered
    # rather than merely computed.
    lines.append(
        "| # | Boundary | File mutated | Mutation applied | Rows failed | Errors | "
        "Scope as run | Restore proof |",
    )
    lines.append("|---|---|---|---|---|---|---|---|")
    for position, result in enumerate(results, 1):
        count = "n/a" if result.outcome is None else f"**{result.failed_count}**"
        errors = "n/a" if result.outcome is None else str(result.error_count)
        if result.invalid_count_reason is not None:
            count += " (NOT A VALID COUNT)"
            errors = f"**{errors}**"
        mutated_files = ", ".join(f"`{path}`" for path in result.entry.relative_targets)
        lines.append(
            f"| {_row_number(result, position)} | `{result.entry.label}` | "
            f"{mutated_files} | {result.entry.mutation_applied} | {count} | "
            f"{errors} | `{result.entry.scope_as_run}` | {result.restore_proof} |",
        )
    if not results:
        lines.append("| - | _(no entry completed)_ | - | - | - | - | - | - |")
    lines.append("")
    lines.append("Verdicts:")
    lines.append("")
    for position, result in enumerate(results, 1):
        lines.append(
            f"{_row_number(result, position)}. `{result.entry.label}` - {_verdict(result)}",
        )
    if not results:
        lines.append("- (none)")
    lines.append("")
    lines.append("Failing node ids, per boundary (the count above is `len()` of this list):")
    lines.append("")
    for position, result in enumerate(results, 1):
        lines.append(f"{_row_number(result, position)}. `{result.entry.label}`")
        # Named again beside the count and the restore proof: the label heading this
        # list is manifest text, and this is the file the bytes were written to.
        for relative_target in result.entry.relative_targets:
            lines.append(f"   - file mutated: `{relative_target}`")
        if result.outcome is None:
            lines.append("   - no run")
            continue
        lines.append(f"   - pytest summary: `{result.outcome.summary}`")
        lines.append(f"   - pytest exit code: {result.outcome.return_code}")
        lines.append(f"   - {_baseline_line(result)}")
        lines.append(f"   - collection/setup errors: {result.error_count}")
        if result.invalid_count_reason is not None:
            lines.append(f"   - **NOT A VALID COUNT**: {result.invalid_count_reason}")
        if result.entry.isolates is not None:
            lines.append(f"   - declared `isolates`: `{result.entry.isolates}`")
        elif result.entry.expect_failing is not None:
            declared = ", ".join(f"`{p}`" for p in result.entry.expect_failing) or "none"
            lines.append(f"   - declared `expect_failing`: {declared}")
        for node_id in result.attributable_node_ids or ("(none)",):
            lines.append(f"   - `{node_id}`{_crash_suffix(result.outcome, node_id)}")
        for node_id in result.outcome.error_node_ids:
            lines.append(f"   - ERROR `{node_id}`{_crash_suffix(result.outcome, node_id)}")
        if result.failed_count == 0 and result.entry.declared_failing is None:
            invalid = result.invalid_count_reason is not None
            lines.append(f"   - {NO_COUNT_TO_EXPLAIN if invalid else ZERO_ROW_PLACEHOLDER}")
        for name, run in (("mutant", result.outcome), ("baseline", result.baseline)):
            if run is not None:
                lines.extend(_run_provenance_lines(name, run))
        for record in result.files:
            lines.extend(_file_record_lines(record))
    if not results:
        lines.append("- (none)")
    lines.append("")
    lines.append(
        "A boundary whose removal fails 0 or 1 rows is **weakly pinned** and is "
        "`revision-needed` per `docs/builder/BUILD.md` - the fix is more or better-targeted "
        "rows, never a weaker boundary. A boundary at 3 rows or fewer is inside Worker-3's "
        "mandatory independent re-run floor. Neither threshold grades an entry that declares "
        "`expect_failing` or `isolates`: its verdict is the declared set against the failing "
        "one. A proof carrying collection or setup errors, or "
        "whose pytest run exited anything but 0 or 1 (nothing collected, interrupted, internal "
        "error, usage error), is not a valid count at all - and a 0 from such a run is not a "
        "zero-row result: resolve it and re-run.",
    )
    lines.append("")
    lines.append(
        "Every `<fill in ...>` above is a judgement no tool can make and MUST be replaced by "
        "hand before this subsection is submitted: weakly pinned and harness-impossible are "
        "the two possible readings of a zero-row result and they prescribe opposite responses "
        "(more rows, versus a production-call-site invariant assertion plus a recorded harness "
        "limitation), so a record that does not name one reads as self-contradictory.",
    )
    if selection is not None and selection.is_partial:
        lines.append("")
        lines.append(
            f"**Reminder, PARTIAL RECORD: this block covers {selection.selected_total} of "
            f"{selection.manifest_total} manifest entries (`{selection.selector_text}`)** and is "
            "not a complete `### Failability proofs` subsection on its own. Repeated here because "
            "a notice only at the top is lost the moment the block is pasted from part-way down.",
        )
    return "\n".join(lines) + "\n"


def _row_number(result: ProofResult, position: int) -> int:
    """Return the entry's manifest position, or its position here when it has none."""
    return result.entry.manifest_position or position


def _crash_suffix(run: RunOutcome, node_id: str) -> str:
    """Return `` - crash: `<location>: <line>` `` for a row the probe saw fail, else nothing.

    The markdown carries one line: pytest's ``assert ...`` line when the message
    has one (an assertion with a custom message puts it on a later line), else
    the first line. ``--json`` carries the message whole.
    """
    crash = run.crash_line(node_id)
    if not crash:
        return ""
    first, *rest = crash.splitlines() or [""]
    assertion = next((line.strip() for line in rest if line.strip().startswith("assert ")), None)
    shown = first if assertion is None else f"{first.split(': ', 1)[0]}: {assertion}"
    more = f" (+{len(rest)} more line(s) in --json)" if rest else ""
    return f" - crash: `{shown}`{more}"


def _run_provenance_lines(name: str, run: RunOutcome) -> list[str]:
    """Return one run's provenance, wall time and raw-log lines."""
    wall = "not measured" if run.wall_seconds is None else f"{run.wall_seconds} s"
    lines = [f"   - {name} run: wall time {wall}; raw log `{run.log_path or 'not kept'}`"]
    if not run.provenance:
        lines.append(f"   - {name} run provenance: not observed inside pytest")
    lines.extend(f"   - {name} run provenance, {record.describe()}" for record in run.provenance)
    return lines


def _file_record_lines(record: FileRecord) -> list[str]:
    """Return one mutated file's blob ids, restore proof and full mutation diff."""
    lines = [
        (
            f"   - `{record.relative_target}` git blob before `{record.blob_before}`, mutated "
            f"`{record.blob_mutated}`, after restore `{record.blob_after}`"
        ),
        f"   - `{record.relative_target}` mutation as applied:",
        "",
        "     ```diff",
    ]
    lines.extend(f"     {line}".rstrip() for line in record.diff.splitlines())
    lines.extend(["     ```", ""])
    return lines


def _partial_record_notice(selection: ManifestSelection) -> list[str]:
    """Return the notice that a ``--only`` run's report is a subset of the manifest."""
    lines = [
        (
            f"**PARTIAL RECORD - `--only` NARROWED THIS RUN: {selection.selected_total} of "
            f"{selection.manifest_total} manifest entries were selected by "
            f"`{selection.selector_text}`, and the other {len(selection.omitted_labels)} were NOT "
            "proved.** `docs/builder/ARTIFACT.md` `### Failability proofs` requires one entry per new "
            "boundary the pass introduced, so this block does not satisfy that requirement on its own: "
            "it is evidence for the entries listed below and for nothing else. Re-run without `--only` "
            "for a complete record, or say beside this block where the remaining boundaries' proofs "
            "are - a Worker-3 independent re-run of a subset is exactly that case, and already owes "
            "the artifact a statement of which boundaries it re-ran and which it accepted on Worker "
            "2's record."
        ),
        "",
        "Manifest entries this run did NOT prove:",
        "",
    ]
    lines.extend(f"- `{label}`" for label in selection.omitted_labels)
    lines.append("")
    return lines


def _baseline_line(result: ProofResult) -> str:
    """Return the pre-mutation-state line, which is a mandatory recorded field."""
    if result.baseline is None:
        return (
            "pre-mutation state of this scope: **NOT CAPTURED** (`--no-baseline`); this record "
            "omits a field `docs/builder/ARTIFACT.md` requires and is not a compliant proof"
        )
    return (
        f"pre-mutation (unmutated) state of this scope: `{result.baseline.summary}` "
        f"(pytest exit code {result.baseline.return_code}); pre-existing failing rows excluded "
        f"from the count: {len(result.pre_existing_node_ids)}"
    )


def _run_record(run: RunOutcome | None) -> dict[str, object] | None:
    """Return one run as JSON data."""
    if run is None:
        return None
    return {
        "return_code": run.return_code,
        "countable": run.is_countable,
        "summary": run.summary,
        "failed": list(run.failed_node_ids),
        "errors": list(run.error_node_ids),
        "crash_lines": dict(run.crash_lines),
        "provenance": [
            {**dataclasses.asdict(record), "databases": dict(record.databases)}
            for record in run.provenance
        ],
        "wall_seconds": run.wall_seconds,
        "log_path": run.log_path,
    }


def _site_record(site: MutationSite) -> dict[str, object]:
    """Return one mutation site's full, untruncated input as JSON data."""
    return {
        "kind": site.kind,
        "target": site.relative_target,
        "anchor": site.anchor if site.kind == ANCHOR_KIND else None,
        "replacement": site.replacement,
        "delete": site.kind == ANCHOR_KIND and site.replacement is None,
        "source": None if site.source is None else str(site.source),
        "hunks": len(site.hunks),
    }


def _entry_record(result: ProofResult, position: int) -> dict[str, object]:
    """Return one entry's complete record as JSON data."""
    expectation = result.expectation
    return {
        "position": _row_number(result, position),
        "label": result.entry.label,
        "prose": result.entry.prose or None,
        "mutation": result.entry.mutation,
        "targets": list(result.entry.relative_targets),
        "sites": [_site_record(site) for site in result.entry.mutation_sites],
        "scope": list(result.entry.scope),
        "scope_as_run": result.entry.scope_as_run,
        "files": [dataclasses.asdict(record) for record in result.files],
        "restore_proof": result.restore_proof,
        "baseline": _run_record(result.baseline),
        "mutant": _run_record(result.outcome),
        "pre_existing_failed": list(result.pre_existing_node_ids),
        "attributable_failed": list(result.attributable_node_ids),
        "failed_count": result.failed_count,
        "error_count": result.error_count,
        "expect_failing": (
            None if result.entry.expect_failing is None else list(result.entry.expect_failing)
        ),
        "isolates": result.entry.isolates,
        "expectation": (
            None
            if expectation is None
            else {
                "met": expectation.is_met,
                "missing": list(expectation.missing),
                "unexpected": list(expectation.unexpected),
                "missing_but_failing_at_baseline": list(
                    expectation.missing_but_failing_at_baseline,
                ),
            }
        ),
        "invalid_count_reasons": list(result.invalid_count_reasons),
        "weakly_pinned": result.is_weakly_pinned,
        "inside_rerun_floor": result.is_inside_rerun_floor,
        "failure": result.failure,
        "verdict": _verdict(result),
    }


def build_json_report(
    results: Sequence[ProofResult],
    *,
    context: ReportContext,
    manifest_path: Path,
    exit_code: int,
    anchors_only: bool = False,
    abort: str | None = None,
    selection: ManifestSelection | None = None,
) -> dict[str, object]:
    """Return the machine-readable record of a run: the data the markdown renders, whole."""
    manifest_bytes = manifest_path.read_bytes() if manifest_path.is_file() else b""
    return {
        "schema_version": JSON_SCHEMA_VERSION,
        "tool": "scripts/prove_failability.py",
        "written_at": datetime.now(timezone.utc).isoformat(),
        "repo_root": str(context.repo_root),
        "workspace": None if context.workspace is None else str(context.workspace),
        "scratch_root": str(context.scratch_root),
        "scratch_root_given": (
            None if context.scratch_root_given is None else str(context.scratch_root_given)
        ),
        "state_directory": str(context.state_directory),
        "active_marker": str(context.active_marker),
        "manifest": str(manifest_path.resolve()),
        "manifest_sha256": hashlib.sha256(manifest_bytes).hexdigest(),
        "pytest_command": list(PYTEST_COMMAND),
        "anchors_only": anchors_only,
        "aborted": abort,
        "selection": (
            None
            if selection is None
            else {
                "manifest_total": selection.manifest_total,
                "selectors": list(selection.selectors),
                "omitted_labels": list(selection.omitted_labels),
                "partial": selection.is_partial,
            }
        ),
        "exit_code": exit_code,
        "entries": [_entry_record(result, position) for position, result in enumerate(results, 1)],
    }


def _exit_code(results: Sequence[ProofResult]) -> int:
    """Return ``1`` when any entry is unproved, weak, invalid or misses its expectation."""
    for result in results:
        if (
            result.failure is not None
            or result.is_weakly_pinned
            or result.invalid_count_reason is not None
            or result.is_expectation_unmet
        ):
            return 1
    return 0


def _refuse_outside_workspace(raw_workspace: Path) -> str | None:
    """Return why this script's repository root is not inside ``raw_workspace``, if it is not."""
    workspace = raw_workspace.expanduser().resolve()
    if not _is_within(REPO_ROOT, workspace):
        return (
            f"--workspace {workspace}: this script's repository root {REPO_ROOT} is not inside "
            "it, so the run would mutate a tree other than the workspace. Run the copy's own "
            "script: uv run --directory <ws> python <ws>/scripts/prove_failability.py ..."
        )
    if (REPO_ROOT / ".git").exists():
        return (
            f"--workspace {workspace}: the repository root {REPO_ROOT} holds a .git, so it is a "
            "checkout and not a workspace copy (the copy is taken with --exclude .git)"
        )
    return None


class _Args(argparse.Namespace):
    """The parsed command line, typed field by field after ``_build_parser``'s ``add_argument`` calls."""

    manifest: Path
    only: list[str]
    scratch_root: str | None
    force_baseline: bool
    baseline: bool
    check_anchors_only: bool
    output: Path | None
    json_output: Path | None
    workspace: Path | None


def _build_parser() -> argparse.ArgumentParser:
    """Return the command-line parser."""
    parser = argparse.ArgumentParser(
        description=(
            "Run manifest-driven failability proofs: mutate a boundary, run its focused "
            "scope, restore from a pre-mutation copy, and prove the restore by byte comparison."
        ),
    )
    _ = parser.add_argument("manifest", type=Path, help="path to the JSON proof manifest")
    _ = parser.add_argument(
        "--only",
        action="append",
        default=[],
        metavar="SELECTOR",
        help=(
            "run only entries matching this 1-based index or label substring (repeatable). The "
            "emitted report is then labelled PARTIAL RECORD and names every entry it did not "
            "prove: --output is still allowed (an independent re-run of a subset is what this "
            "flag is for), but a narrowed block is not a complete ARTIFACT.md subsection"
        ),
    )
    _ = parser.add_argument(
        "--scratch-root",
        default=None,
        help=(
            "directory for the probe plugin, run logs and the pristine copies of proved "
            "restores; must be OUTSIDE the repository. The run works in <root>/tree-<digest of "
            "the repository root>. While a mutation is live its pristine copies and the "
            "ACTIVE-MUTATION.json marker sit in the tree's state directory (the shared "
            "checkout's .work/state/prove_failability/tree-<digest>) whatever this is, and a "
            "marker there refuses the run. Default: the system temporary directory's "
            "failability-<uid>/tree-<digest>, one per user, where failability-<uid> must be a "
            "real directory owned by this user"
        ),
    )
    _ = parser.add_argument(
        "--baseline",
        action="store_true",
        dest="force_baseline",
        help=(
            "accepted for compatibility and now redundant: the unmutated baseline run is the "
            "default. Given together with --no-baseline it wins, because it asks for the field"
        ),
    )
    _ = parser.add_argument(
        "--no-baseline",
        action="store_false",
        dest="baseline",
        default=True,
        help=(
            "skip the unmutated run (quick local probe only): the count then includes rows that "
            "were already failing, so --output is refused - the record would omit a mandatory "
            "field required by docs/builder/ARTIFACT.md"
        ),
    )
    _ = parser.add_argument(
        "--check-anchors-only",
        action="store_true",
        help="verify every anchor matches exactly once; mutate nothing and run nothing",
    )
    _ = parser.add_argument(
        "--output",
        type=Path,
        default=None,
        help="also write the markdown report to this path",
    )
    _ = parser.add_argument(
        "--json",
        type=Path,
        default=None,
        dest="json_output",
        metavar="PATH",
        help=(
            "also write the machine-readable record to this path: full mutation text and diff, "
            "blob ids, both runs' ids, crash lines, provenance, expectation and verdict"
        ),
    )
    _ = parser.add_argument(
        "--workspace",
        type=Path,
        default=None,
        metavar="PATH",
        help=(
            "refuse to run unless this script's repository root is PATH or lies under it and "
            "holds no .git; a run then needs provenance observed inside pytest to count"
        ),
    )
    return parser


def workspace_options_in(arguments: Sequence[str]) -> tuple[str, ...]:
    """Return which of ``--workspace``, ``--scratch-root`` and ``--json`` ``arguments`` set.

    ``arguments`` are read as this script's own parser reads them after the
    manifest, so the exact spelling, ``--option=value`` and every abbreviation
    the parser accepts all count. ``scripts/workspace.py`` passes these three
    itself and refuses extra arguments that would replace them. Arguments the
    parser rejects set nothing: the run given them stops at that same parse
    error before it reads the manifest or writes anything.
    """
    sink = io.StringIO()
    try:
        with contextlib.redirect_stdout(sink), contextlib.redirect_stderr(sink):
            parsed, _ = _build_parser().parse_known_args(
                ["manifest", *arguments],
                namespace=_Args(),
            )
    except SystemExit:
        return ()
    values = {
        "--workspace": parsed.workspace,
        "--scratch-root": parsed.scratch_root,
        "--json": parsed.json_output,
    }
    return tuple(option for option, value in values.items() if value is not None)


def _missing_scope_executable() -> str | None:
    """Return why no scope can run when its executable is not on ``PATH``, else ``None``."""
    executable = UV_RUN[0]
    if shutil.which(executable) is not None:
        return None
    return (
        f"{executable} is not on PATH, so no entry's scope can run; nothing was mutated, run "
        "or written"
    )


def main(argv: Sequence[str] | None = None) -> int:
    """Run every selected proof entry and emit the markdown (and optional JSON) report."""
    arguments = _build_parser().parse_args(argv, namespace=_Args())
    capture_baseline = arguments.baseline or arguments.force_baseline
    if not capture_baseline and arguments.output is not None and not arguments.check_anchors_only:
        print(
            "--no-baseline cannot be combined with --output: the pre-mutation state of the "
            "scope is a mandatory field of the recorded proof (docs/builder/ARTIFACT.md "
            "'### Failability proofs'), and a report that omits it is not a compliant record. "
            "Drop --no-baseline, or drop --output and read the run on stderr.",
            file=sys.stderr,
        )
        return 1
    workspace = None
    if arguments.workspace is not None:
        refusal = _refuse_outside_workspace(arguments.workspace)
        if refusal is not None:
            print(f"workspace refused: {refusal}", file=sys.stderr)
            return 1
        workspace = arguments.workspace.expanduser().resolve()
    if not arguments.check_anchors_only:
        refusal = _missing_scope_executable()
        if refusal is not None:
            print(f"scope refused: {refusal}", file=sys.stderr)
            return 1
    try:
        entries, manifest_scratch_root = load_manifest(arguments.manifest)
        selected = select_entries(entries, arguments.only)
        raw_scratch_root = arguments.scratch_root or manifest_scratch_root
        lock, scratch_root = _claim_repository_root(raw_scratch_root)
    except ScratchRootError as error:
        print(f"scratch root refused: {error}", file=sys.stderr)
        return 1
    except ManifestError as error:
        print(f"manifest error: {error}", file=sys.stderr)
        return 1
    try:
        context = ReportContext(
            repo_root=REPO_ROOT,
            workspace=workspace,
            scratch_root=scratch_root,
            state_directory=_tree_state_directory(),
            scratch_root_given=_given_scratch_root(raw_scratch_root),
        )
        with _stop_on_signals():
            if not arguments.check_anchors_only:
                try:
                    _LAUNCH.command, _LAUNCH.environment = _resolve_scope_launch()
                except _stop_signals.LaunchError as error:
                    _raise_if_stopped()
                    print(f"scope refused: {error}; nothing was mutated or run", file=sys.stderr)
                    return 1
                _raise_if_stopped()
            return _run_selected(
                arguments,
                selected,
                describe_selection(entries, selected, arguments.only),
                context,
                capture_baseline=capture_baseline,
            )
    except RunInterruptedError as stop:
        print(
            f"stopped by {stop}: every mutation this run made was restored and proved first, "
            "so no mutation is live; no record was written",
            file=sys.stderr,
        )
        return 128 + stop.signum
    finally:
        _LAUNCH.environment = None
        os.close(lock)


def _run_selected(
    arguments: _Args,
    selected: Sequence[ProofEntry],
    selection: ManifestSelection,
    context: ReportContext,
    *,
    capture_baseline: bool,
) -> int:
    """Prove every selected entry in ``context``'s scratch directory and emit the records."""
    scratch_root = context.scratch_root
    workspace = context.workspace
    print(f"repository root: {REPO_ROOT}", file=sys.stderr)
    print(f"scratch root: {scratch_root}", file=sys.stderr)
    print(f"  {context.describe_scratch()}", file=sys.stderr)
    if selection.is_partial:
        print(
            f"PARTIAL RUN: --only selected {selection.selected_total} of "
            f"{selection.manifest_total} manifest entries; the report is labelled PARTIAL RECORD "
            "and names the entries it did not prove.",
            file=sys.stderr,
        )
    results: list[ProofResult] = []
    for position, entry in enumerate(selected, 1):
        targets = ", ".join(entry.relative_targets)
        print(
            f"[{position}/{len(selected)}] {entry.label}\n"
            f"    target: {targets}\n"
            f"    scope:  {entry.scope_as_run}",
            file=sys.stderr,
        )
        try:
            result = execute_entry(
                entry,
                scratch_root,
                capture_baseline=capture_baseline,
                anchors_only=arguments.check_anchors_only,
                provenance_required=workspace is not None,
            )
        except RestoreProofError as error:
            marker = context.restore_failed_marker
            print("\n" + "!" * 78, file=sys.stderr)
            print("RESTORE FAILED - THE WORKING TREE MAY STILL HOLD A MUTATION", file=sys.stderr)
            print(f"  {error}", file=sys.stderr)
            print(f"  marker: {marker}", file=sys.stderr)
            print(f"  live-mutation marker: {context.active_marker}", file=sys.stderr)
            print("Run aborted; remaining entries were not attempted.", file=sys.stderr)
            print("!" * 78 + "\n", file=sys.stderr)
            abort = f"Entry `{entry.label}`: {error} Marker: `{marker}`."
            report = render_report(
                results,
                anchors_only=arguments.check_anchors_only,
                abort=abort,
                selection=selection,
                context=context,
            )
            print(report)
            _write_report(report, arguments.output, label="partial report")
            _write_json(
                arguments.json_output,
                build_json_report(
                    results,
                    context=context,
                    manifest_path=arguments.manifest,
                    exit_code=3,
                    anchors_only=arguments.check_anchors_only,
                    abort=abort,
                    selection=selection,
                ),
                label="partial JSON record",
            )
            return 3
        results.append(result)
        for name, run in (("baseline", result.baseline), ("mutant", result.outcome)):
            for record in run.provenance if run is not None else ():
                print(f"    {name} provenance, {record.describe()}", file=sys.stderr)
        print(f"    -> {_verdict(result)}", file=sys.stderr)
    report = render_report(
        results,
        anchors_only=arguments.check_anchors_only,
        selection=selection,
        context=context,
    )
    print(report)
    _write_report(report, arguments.output, label="report")
    exit_code = _exit_code(results)
    _write_json(
        arguments.json_output,
        build_json_report(
            results,
            context=context,
            manifest_path=arguments.manifest,
            exit_code=exit_code,
            anchors_only=arguments.check_anchors_only,
            selection=selection,
        ),
        label="JSON record",
    )
    return exit_code


def _write_json(output: Path | None, document: dict[str, object], *, label: str) -> None:
    """Write the JSON record to ``output`` when one was asked for."""
    if output is None:
        return
    _ = output.write_text(json.dumps(document, indent=2) + "\n", encoding="utf-8")
    print(f"{label} written to {output}", file=sys.stderr)


def _write_report(report: str, output: Path | None, *, label: str) -> None:
    """Write the rendered report to ``output`` when one was asked for."""
    if output is None:
        return
    _ = output.write_text(report, encoding="utf-8")
    print(f"{label} written to {output}", file=sys.stderr)


def _cli() -> NoReturn:
    """Run :func:`main` as the script does, ending by the stop signal that stopped the run.

    :func:`main` returns ``128 + N`` for in-process callers; the process
    then dies by ``N`` (``scripts/_stop_signals.py::exit_with``).
    """
    _stop_signals.exit_with(main())


if __name__ == "__main__":
    _cli()

"""Script tests for ``scripts/_locks.py``: the shared lock rule and a checkout's one-at-a-time tool locks.

A copy takes its shared checkout's lock; only contention waits, any other lock
failure is raised; a holder's children inherit the hold; and two processes
holding the lock never overlap. Its callers (``work.py``'s ``run`` and ``gate``,
``workspace.py`` and ``prove_failability.py``'s scopes) keep their own rows in
``tests/test_work.py``, ``tests/test_workspace.py`` and
``tests/test_prove_failability.py``. A live ``/graphql/`` request has no
wire shape for a lock, so there is no live sibling in
``examples/fakeshop/test_query/``.
"""

from __future__ import annotations

import errno
import os
import shlex
import subprocess
import sys
import time
from pathlib import Path

import pytest

from scripts import _git as _git_runner
from scripts import _locks


def _git(root: Path, *args: str) -> None:
    _ = subprocess.run(
        [
            "git",
            "-C",
            str(root),
            "-c",
            "user.name=T",
            "-c",
            "user.email=t@example.com",
            *args,
        ],
        check=True,
        capture_output=True,
        env=_git_runner.repository_env(),
    )


def _repo(path: Path) -> Path:
    """Make a git repository with one commit at ``path``."""
    path.mkdir(parents=True)
    _git(path, "init", "-q", "-b", "main")
    _git(path, "commit", "-q", "--allow-empty", "-m", "initial")
    return path


def _lock_of(path: Path) -> Path:
    return path.resolve() / ".work" / _locks.PYTEST.file


def test_a_clone_and_real_linked_worktrees_take_their_shared_checkouts_lock(
    tmp_path: Path,
) -> None:
    shared = _repo(tmp_path / "shared")
    clone = shared / ".work" / "clones" / "fix-x"
    clone.parent.mkdir(parents=True)
    _git(shared, "clone", "-q", str(shared), str(clone))
    inside = shared / ".work" / "worktrees" / "fix-w"
    harness = tmp_path / "harness" / "wt"
    for worktree in (inside, harness):
        _git(shared, "worktree", "add", "-q", "--detach", str(worktree))
    checkouts = (
        shared,
        clone,
        inside,
        harness,
    )
    assert {checkout: _locks.PYTEST.path(checkout) for checkout in checkouts} == {
        checkout: _lock_of(shared) for checkout in checkouts
    }


def test_a_clone_under_a_linked_worktree_takes_the_worktrees_shared_lock(
    tmp_path: Path,
) -> None:
    """A copy made from a linked worktree's checkout serialises with the shared checkout."""
    shared = _repo(tmp_path / "shared")
    root = tmp_path / "harness" / "wt"
    _git(shared, "worktree", "add", "-q", "--detach", str(root))
    clone = root / ".work" / "clones" / "fix-x"
    clone.parent.mkdir(parents=True)
    _git(root, "clone", "-q", str(root), str(clone))
    assert _locks.PYTEST.path(clone) == _lock_of(shared)
    spoofed = tmp_path / "spoof"
    _ = _repo(spoofed / ".work" / "clones" / "fix-y")
    _ = (spoofed / ".git").write_text(f"gitdir: {shared / '.git' / 'worktrees' / 'wt'}\n")
    assert _locks.PYTEST.path(spoofed / ".work" / "clones" / "fix-y") == _lock_of(spoofed)


def test_a_checkout_under_an_unrelated_work_folder_takes_its_own_lock(tmp_path: Path) -> None:
    """A scratch repository in evidence, or a test's temp folder under ``.work``, is no copy."""
    shared = _repo(tmp_path / "shared")
    scratches = (
        shared / ".work" / "evidence" / "fix-x" / "repo",
        tmp_path / ".work" / "pytest-of-me" / "repo",
        shared / ".work" / "clones" / "fix-x" / "tests",
    )
    for scratch in scratches:
        scratch.mkdir(parents=True)
    assert {scratch: _locks.PYTEST.path(scratch) for scratch in scratches} == {
        scratch: _lock_of(scratch) for scratch in scratches
    }


def test_a_clone_folder_with_no_git_above_its_work_folder_is_its_own(tmp_path: Path) -> None:
    """``.work/clones/<n>`` whose ``.work`` sits in no checkout, or which has no ``.git``."""
    orphan = _repo(tmp_path / "plain" / ".work" / "clones" / "fix-x")
    assert _locks.PYTEST.path(orphan) == _lock_of(orphan)
    shared = _repo(tmp_path / "shared")
    bare = shared / ".work" / "clones" / "fix-y"
    bare.mkdir(parents=True)
    assert _locks.PYTEST.path(bare) == _lock_of(bare)


def test_a_foreign_worktree_in_work_worktrees_takes_its_own_repositories_lock(
    tmp_path: Path,
) -> None:
    """A worktree of another repository placed in ``.work/worktrees`` is not this checkout's."""
    shared = _repo(tmp_path / "shared")
    other = _repo(tmp_path / "other")
    foreign = shared / ".work" / "worktrees" / "w"
    foreign.parent.mkdir(parents=True)
    _git(other, "worktree", "add", "-q", "--detach", str(foreign))
    assert _locks.PYTEST.path(foreign) == _lock_of(other)


@pytest.mark.parametrize(
    "spoof",
    [
        "missing",
        "relative-escape",
        "symlink",
        "not-mine",
    ],
)
def test_an_unverified_git_pointer_proves_nothing(tmp_path: Path, spoof: str) -> None:
    """A ``.git`` file is followed only when its target exists and points back at it."""
    shared = _repo(tmp_path / "shared")
    real = tmp_path / "real-wt"
    _git(shared, "worktree", "add", "-q", "--detach", str(real))
    spoofed = shared / ".work" / "worktrees" / "spoof"
    spoofed.mkdir(parents=True)
    dot_git = spoofed / ".git"
    if spoof == "missing":
        _ = dot_git.write_text(f"gitdir: {shared / '.git' / 'worktrees' / 'gone'}\n")
    elif spoof == "relative-escape":
        _ = dot_git.write_text("gitdir: ../../../.git/worktrees/real-wt\n")
    elif spoof == "symlink":
        dot_git.symlink_to(real / ".git")
    else:
        _ = dot_git.write_text(f"gitdir: {shared / '.git' / 'worktrees' / 'real-wt'}\n")
    assert (shared / ".git" / "worktrees" / "real-wt").is_dir()
    assert _locks.PYTEST.path(spoofed) == _lock_of(spoofed)
    assert _locks.PYTEST.path(real) == _lock_of(shared)


@pytest.mark.parametrize(
    ("code", "contention"),
    [
        (errno.EAGAIN, True),
        (errno.EWOULDBLOCK, True),
        (errno.ENOLCK, False),
        (errno.EBADF, False),
    ],
)
def test_only_another_holder_is_contention(code: int, *, contention: bool) -> None:
    assert _locks.is_contention(OSError(code, os.strerror(code))) is contention


@pytest.mark.parametrize("stage", ["open", "lock"])
def test_a_failure_taking_the_lock_is_a_tool_lock_error_and_never_waits(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    stage: str,
) -> None:
    def broken(*_args: object) -> int:
        raise OSError(errno.ENOLCK, "no locks available")

    def no_wait(_seconds: float) -> None:
        pytest.fail("a lock failure that is not contention waited")

    monkeypatch.setattr(_locks, "try_lock", broken)
    monkeypatch.setattr(time, "sleep", no_wait)
    if stage == "open":
        monkeypatch.setattr(os, "open", broken)
    with (
        pytest.raises(_locks.ToolLockError, match="no locks available") as raised,
        _locks.PYTEST.hold(tmp_path, "me", say=print, environ={}),
    ):
        pass
    assert isinstance(raised.value.__cause__, OSError)


def test_an_error_the_block_raises_passes_through_unchanged(tmp_path: Path) -> None:
    """A command the holder runs failing (pytest missing) is never read as the lock failing."""
    missing = FileNotFoundError(errno.ENOENT, "no such program", "pytest")
    with (
        pytest.raises(FileNotFoundError) as raised,
        _locks.PYTEST.hold(tmp_path, "me", say=print, environ={}),
    ):
        raise missing
    assert raised.value is missing
    descriptor = os.open(_locks.PYTEST.path(tmp_path), os.O_RDWR)
    try:
        assert _locks.try_lock(descriptor)
    finally:
        os.close(descriptor)


def test_a_held_variable_naming_another_lock_is_no_hold(tmp_path: Path) -> None:
    """Only this checkout's lock is inherited; the lock is then taken and handed down."""
    other = tmp_path / "other" / ".work" / _locks.PYTEST.file
    lines: list[str] = []
    with _locks.PYTEST.hold(
        tmp_path,
        "me pid 1",
        say=lines.append,
        environ={_locks.PYTEST.held_env: str(other)},
    ) as held:
        lock = _locks.PYTEST.path(tmp_path)
        assert held == {_locks.PYTEST.held_env: str(lock)}
        assert lock.read_text(encoding="utf-8") == "me pid 1\n"
        descriptor = os.open(lock, os.O_RDWR)
        try:
            assert not _locks.try_lock(descriptor)
        finally:
            os.close(descriptor)
    assert lines == []


_HOLDER = """
import sys, time
from pathlib import Path
sys.path.insert(0, sys.argv[1])
import _locks
with _locks.PYTEST.hold(Path(sys.argv[2]), sys.argv[3], say=lambda line: None, environ={}):
    started = time.monotonic()
    time.sleep(0.5)
    ended = time.monotonic()
print(started, ended)
"""


def test_two_holders_never_overlap(tmp_path: Path) -> None:
    """Two proof runs (or runs) started at once: the second starts only after the first ends."""
    scripts = str(Path(_locks.__file__).parent)
    runs = [
        subprocess.Popen(
            [
                sys.executable,
                "-c",
                _HOLDER,
                scripts,
                str(tmp_path),
                f"run-{index}",
            ],
            stdout=subprocess.PIPE,
            text=True,
        )
        for index in range(2)
    ]
    spans = sorted(tuple(map(float, run.communicate(timeout=60)[0].split())) for run in runs)
    assert all(run.returncode == 0 for run in runs)
    (_first_start, first_end), (second_start, _second_end) = spans
    assert second_start >= first_end


def test_the_tools_locks_are_apart(tmp_path: Path) -> None:
    """A test run and a type check may overlap: each tool has its own file and held variable."""
    lines: list[str] = []
    with (
        _locks.PYTEST.hold(tmp_path, "tests", say=lines.append, environ={}) as tests,
        _locks.BASEDPYRIGHT.hold(tmp_path, "types", say=lines.append, environ=tests) as types,
    ):
        work = tmp_path.resolve() / ".work"
        assert tests == {"DSF_PYTEST_LOCK_HELD": str(work / "pytest.lock")}
        assert types == {"DSF_BASEDPYRIGHT_LOCK_HELD": str(work / "basedpyright.lock")}
    assert lines == []


@pytest.mark.parametrize(
    ("command", "named"),
    [
        ("basedpyright", True),
        ("uv run basedpyright -p pyrightconfig.floor.json", True),
        ("/copy/.venv/bin/basedpyright django_strawberry_framework", True),
        ("python -m basedpyright", True),
        ("python -mbasedpyright", True),
        ("python scripts/check_public_types.py", True),
        ("sh -c 'uv run ruff check .; uv run basedpyright 2>&1 | tail -4'", True),
        ("sh -exc 'ruff check .\nbasedpyright\ntypos'", True),
        ("sh -c '(time basedpyright)'", True),
        ("python scripts/check_type_suppressions.py", False),
        ("ruff check .", False),
        ("pytest tests/test_basedpyright_notes.py", False),
    ],
)
def test_names_basedpyright_reads_every_word_and_shell_string(
    command: str,
    *,
    named: bool,
) -> None:
    """Whatever starts basedpyright takes its lock, an ``sh -c`` string's words included."""
    assert _locks.names_basedpyright(shlex.split(command)) is named

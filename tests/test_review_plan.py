"""Repo-tooling tests for the REVIEW plan generator, scope lister and reconciler.

Keeps the plan-shape, append-only resume, scope-grouping and reconcile
contracts for ``scripts/review_plan.py`` against throwaway git repositories
under ``tmp_path``,
never against this checkout's state. A live ``/graphql/`` request has no wire
shape for generated plans or git listings, so none of these rows can move.
There is no live sibling in ``examples/fakeshop/test_query/``.
"""

from pathlib import Path

import pytest

from scripts import review_plan
from tests._idioms import json_at, json_list, json_loads
from tests._subprocess import git_fixture as _git
from tests._subprocess import write_file as _write

PACKAGE = review_plan.PACKAGE_DIR


def _commit_all(root: Path, message: str) -> None:
    _git(root, "add", "-A")
    _git(root, "commit", "-q", "-m", message)


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    root = tmp_path / "repo"
    package = root / PACKAGE
    _write(
        package / "__init__.py",
        '__version__ = "0.1.2"\n\n\ndef __getattr__(name):\n    raise AttributeError(name)\n',
    )
    _write(package / "alpha.py", "ALPHA = 1\n")
    _write(package / "sub" / "__init__.py", "")
    _write(package / "sub" / "beta.py", "".join(f"BETA_{n} = {n}\n" for n in range(20)))
    _write(package / "sub" / "deep" / "gamma.py", "GAMMA = 3\n")
    _write(root / "README.md", "readme\n")
    _git(root, "init", "-q")
    _commit_all(root, "initial")
    return root


def _plan(root: Path, output: Path, *extra: str) -> int:
    return review_plan.main(
        [
            "--root",
            str(root),
            "plan",
            "--output",
            str(output),
            "--generated-date",
            "2026-01-02",
            *extra,
        ],
    )


def _headings(text: str) -> list[str]:
    return [line for line in text.splitlines() if line.startswith("## ")]


def test_plan_renders_review_shape_in_order(repo: Path, tmp_path: Path) -> None:
    output = tmp_path / "out" / "review-0_1_2.md"

    assert _plan(repo, output) == 0
    text = output.read_text(encoding="utf-8")

    header = text.split("\n\n## Cycle baseline", 1)[0]
    assert header.splitlines()[:6] == [
        "# REVIEW plan: 0.1.2",
        "",
        "Status: planned",
        "Mode: autonomous",
        "Run: 0.1.2 2026-01-02-1",
        "Scope: package",
    ]
    assert _headings(text) == [
        "## Cycle baseline",
        "## Bench baseline",
        "## How to work one item",
        "## Package root",
        "## sub/",
        "## sub/deep/",
        "## sub/deep/ integration",
        "## sub/ integration",
        "## Project",
        "## Decisions",
        "## Owned changes",
        "## Outcomes",
    ]
    assert "Clean tree at generation." in text
    assert "CYCLE_BASELINE=<Worker-0 fills" in text
    bench = text.split("## Bench baseline", 1)[1].split("## How to work one item", 1)[0]
    rows = [line for line in bench.splitlines() if line.startswith("| `")]
    assert [row.split("`")[1] for row in rows] == [
        (
            "uv run python scripts/workspace.py run review/bench/<phase> -- "
            "python scripts/bench_plan_cache.py --json <scratch>/bench/<phase>/plan_cache.json"
        ),
        (
            "uv run python scripts/workspace.py run review/bench/<phase> -- "
            "python scripts/bench_optimizer_walk.py --json <scratch>/bench/<phase>/optimizer_walk.json"
        ),
        (
            "uv run python scripts/workspace.py run review/bench/<phase> --cell pg -- "
            "python scripts/bench_nested_fetch.py --json <scratch>/bench/<phase>/nested_fetch.json"
        ),
        (
            "uv run python scripts/workspace.py run review/bench/<phase> -- "
            "python scripts/importtime_report.py --rounds 5 "
            "--json <scratch>/bench/<phase>/importtime.json"
        ),
    ]
    assert "importtime -c" not in text
    assert "| Path | Item | Axis | Symbols changed |" in text

    checkboxes = [line for line in text.splitlines() if line.startswith("- [ ] ")]
    assert checkboxes == [
        "- [ ] alpha.py",
        "- [ ] sub/beta.py",
        "- [ ] sub/deep/gamma.py",
        "- [ ] sub/deep/ integration",
        "- [ ] sub/ integration",
        "- [ ] Project integration",
        "- [ ] Final gate",
    ]
    gamma_item = (
        "- [ ] sub/deep/gamma.py\n"
        "    - Status: pending\n"
        "    - Path class:\n"
        "    - Artifacts: rev-sub__deep__gamma.md, rev-sub__deep__gamma.performance.md, "
        "rev-sub__deep__gamma.mechanics.md, rev-sub__deep__gamma.comments.md\n"
    )
    assert gamma_item in text
    assert (
        "- [ ] sub/ integration\n"
        "    - Status: pending\n"
        "    - Init files: `sub/__init__.py`\n"
        "    - Artifacts: rev-sub.md, rev-sub.performance.md"
    ) in text
    assert "- [ ] sub/deep/ integration\n    - Status: pending\n    - Init files: none\n" in text
    assert "    - Init files: `__init__.py` (defines `__getattr__`)\n" in text
    assert "Artifacts: rev-project.md, rev-project.performance.md" in text
    assert "## Out of scope this run" not in text

    parsed = {item.label: item for item in review_plan.parse_plan(text)}
    assert len(parsed) == 7
    assert parsed["Project integration"].artifacts == (
        "rev-project.md",
        "rev-project.performance.md",
        "rev-project.mechanics.md",
        "rev-project.comments.md",
    )
    assert parsed["Final gate"].artifacts == ()
    assert {label: item.inits for label, item in parsed.items() if item.inits} == {
        "sub/ integration": ("sub/__init__.py",),
        "Project integration": ("__init__.py",),
    }


def test_plan_scope_lists_the_rest_as_out_of_scope(repo: Path, tmp_path: Path) -> None:
    output = tmp_path / "review.md"

    assert _plan(repo, output, "--scope", f"{PACKAGE}/sub/deep", "--scope", "alpha.py") == 0
    text = output.read_text(encoding="utf-8")

    assert "Scope: sub/deep/, alpha.py" in text
    in_run, out_of_run = text.split("## Out of scope this run", 1)
    assert "- [ ] alpha.py\n    - Status: pending" in in_run
    assert "- [ ] sub/deep/gamma.py\n    - Status: pending" in in_run
    assert "## sub/deep/ integration" in in_run
    assert "## Final gate" in in_run
    assert "## Project\n" not in in_run
    assert "- [ ] sub/beta.py\n    - Status: out-of-scope" in out_of_run
    assert "- [ ] sub/ integration\n    - Status: out-of-scope" in out_of_run
    assert "- [ ] Project integration\n    - Status: out-of-scope" in out_of_run
    assert _headings(out_of_run)[-3:] == ["## Decisions", "## Owned changes", "## Outcomes"]


@pytest.mark.parametrize(
    (
        "scope",
        "label",
        "in_run",
        "out_of_run",
    ),
    [
        (
            "sub",
            "sub/",
            [
                "sub/beta.py",
                "sub/deep/gamma.py",
                "sub/deep/ integration",
                "sub/ integration",
            ],
            ["alpha.py", "Project integration"],
        ),
        (
            f"{PACKAGE}/sub/__init__.py",
            "sub/__init__.py",
            ["sub/ integration"],
            [
                "alpha.py",
                "sub/beta.py",
                "sub/deep/ integration",
                "Project integration",
            ],
        ),
        (
            "__init__.py",
            "__init__.py",
            ["Project integration"],
            ["alpha.py", "sub/beta.py", "sub/ integration"],
        ),
    ],
)
def test_plan_scope_covers_each_init_with_its_owning_item(
    repo: Path,
    tmp_path: Path,
    scope: str,
    label: str,
    in_run: list[str],
    out_of_run: list[str],
) -> None:
    output = tmp_path / "review.md"

    assert _plan(repo, output, "--scope", scope) == 0
    text = output.read_text(encoding="utf-8")

    assert f"Scope: {label}\n" in text
    parsed = {item.label: item for item in review_plan.parse_plan(text)}
    assert [name for name in in_run if parsed[name].status == "pending"] == in_run
    assert [name for name in out_of_run if parsed[name].status == "out-of-scope"] == out_of_run
    assert parsed["Final gate"].status == "pending"
    assert parsed["sub/ integration"].inits == ("sub/__init__.py",)
    assert parsed["Project integration"].inits == ("__init__.py",)


@pytest.mark.parametrize(
    "scope",
    [
        f"{PACKAGE}/missing",
        "sub/deep/__init__.py",
        "alph",
        "README.md",
    ],
)
def test_plan_scope_fails_closed_on_unmatched_path(
    repo: Path,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    scope: str,
) -> None:
    output = tmp_path / "review.md"

    assert _plan(repo, output, "--scope", scope) == 2
    assert not output.exists()
    assert "matches no inventory file" in capsys.readouterr().err


def test_plan_changed_works_committed_changes_and_their_folder_items(
    repo: Path,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    _git(repo, "tag", "0.1.1")
    package = repo / PACKAGE
    _write(package / "sub" / "deep" / "gamma.py", "GAMMA = 4\n")
    _write(package / "sub" / "__init__.py", "SUB = 1\n")
    _commit_all(repo, "change")
    _write(package / "alpha.py", "ALPHA = 2\n")
    _write(package / "sub" / "untracked.py", "UNTRACKED = 1\n")
    output = tmp_path / "review.md"

    assert _plan(repo, output, "--changed") == 0
    assert "nothing in scope" not in capsys.readouterr().out
    text = output.read_text(encoding="utf-8")

    since = _git(repo, "rev-parse", "0.1.1").strip()
    assert (
        "Status: planned\nMode: autonomous\nRun: 0.1.2 2026-01-02-1\n"
        f"Scope: changed since 0.1.1 ({since[:12]})\n\n"
    ) in text
    assert "Nothing in scope:" not in text
    parsed = {item.label: item.status for item in review_plan.parse_plan(text)}
    assert parsed == {
        "sub/deep/gamma.py": "pending",
        "sub/deep/ integration": "pending",
        "sub/ integration": "pending",
        "Final gate": "pending",
        "alpha.py": "out-of-scope",
        "sub/beta.py": "out-of-scope",
        "Project integration": "out-of-scope",
    }
    assert f" M {PACKAGE}/alpha.py" in text
    assert f"?? {PACKAGE}/sub/untracked.py" in text


def test_plan_changed_takes_the_project_item_for_the_root_init_only(
    repo: Path,
    tmp_path: Path,
) -> None:
    _git(repo, "tag", "0.1.1")
    package = repo / PACKAGE
    _write(package / "alpha.py", "ALPHA = 2\n")
    _commit_all(repo, "root module")
    output = tmp_path / "review.md"

    assert _plan(repo, output, "--changed") == 0
    parsed = {
        item.label: item.status
        for item in review_plan.parse_plan(output.read_text(encoding="utf-8"))
    }
    assert [label for label, status in parsed.items() if status == "pending"] == [
        "alpha.py",
        "Final gate",
    ]

    _write(package / "__init__.py", '__version__ = "0.1.2"\n')
    _commit_all(repo, "root init")
    assert _plan(repo, output, "--changed", "--force") == 0
    parsed = {
        item.label: item.status
        for item in review_plan.parse_plan(output.read_text(encoding="utf-8"))
    }
    assert [label for label, status in parsed.items() if status == "pending"] == [
        "alpha.py",
        "Project integration",
        "Final gate",
    ]


@pytest.mark.parametrize(
    (
        "removed",
        "renamed",
        "modified",
        "expected",
    ),
    [
        pytest.param(("sub/beta.py",), None, (), {"sub/ integration"}, id="delete-in-folder"),
        pytest.param(
            ("sub/deep/gamma.py",),
            None,
            (),
            {"sub/ integration"},
            id="delete-subpackage-to-ancestor",
        ),
        pytest.param(
            ("sub/__init__.py", "sub/beta.py", "sub/deep/gamma.py"),
            None,
            (),
            {"Project integration"},
            id="delete-subpackage-to-project",
        ),
        pytest.param(("alpha.py",), None, (), {"Project integration"}, id="delete-root-module"),
        pytest.param(
            (),
            ("sub/beta.py", "sub/deep/beta.py"),
            (),
            {"sub/deep/beta.py", "sub/deep/ integration", "sub/ integration"},
            id="rename-across-folders",
        ),
        pytest.param(
            (),
            ("sub/deep/gamma.py", "gamma.py"),
            (),
            {"gamma.py", "sub/ integration"},
            id="rename-out-of-a-vanished-folder",
        ),
        pytest.param(
            (),
            None,
            ("sub/beta.py",),
            {"sub/beta.py", "sub/ integration"},
            id="modify-control",
        ),
    ],
)
def test_changed_scope_covers_deleted_and_renamed_away_paths(
    repo: Path,
    removed: tuple[str, ...],
    renamed: tuple[str, str] | None,
    modified: tuple[str, ...],
    expected: set[str],
) -> None:
    _git(repo, "tag", "0.1.1")
    package = repo / PACKAGE
    for relative in removed:
        (package / relative).unlink()
    if renamed is not None:
        old, new = renamed
        (package / new).parent.mkdir(parents=True, exist_ok=True)
        (package / old).rename(package / new)
    for relative in modified:
        _write(package / relative, "MODIFIED = 1\n")
    _commit_all(repo, "change")

    changed = review_plan._changed_scope(repo, "0.1.1", review_plan._tracked_python(repo))

    assert changed.labels == expected


_SCOPE_CHANGES = [
    pytest.param(
        ("sub/beta.py",),
        None,
        (),
        "committed",
        ["sub/"],
        {"sub/beta.py": "sub/ integration"},
        [],
        id="delete-module",
    ),
    pytest.param(
        ("sub/__init__.py",),
        None,
        (),
        "committed",
        ["sub/"],
        {"sub/__init__.py": "sub/ integration"},
        [],
        id="delete-sub-init-only",
    ),
    pytest.param(
        ("sub/deep/gamma.py",),
        None,
        (),
        "committed",
        ["sub/"],
        {"sub/deep/gamma.py": "sub/ integration"},
        [],
        id="delete-subpackage-to-ancestor",
    ),
    pytest.param(
        ("sub/__init__.py", "sub/beta.py", "sub/deep/gamma.py"),
        None,
        (),
        "committed",
        ["(package root)"],
        {
            "sub/__init__.py": "Project integration",
            "sub/beta.py": "Project integration",
            "sub/deep/gamma.py": "Project integration",
        },
        [],
        id="delete-subpackage-to-project",
    ),
    pytest.param(
        ("alpha.py",),
        None,
        (),
        "committed",
        ["(package root)"],
        {"alpha.py": "Project integration"},
        [],
        id="delete-root-module",
    ),
    pytest.param(
        (),
        ("sub/beta.py", "sub/deep/beta.py"),
        (),
        "committed",
        ["sub/", "sub/deep/"],
        {"sub/deep/beta.py": "sub/deep/beta.py"},
        [(f"{PACKAGE}/sub/beta.py", f"{PACKAGE}/sub/deep/beta.py", "committed")],
        id="rename-across-folders",
    ),
    pytest.param(
        (),
        ("sub/deep/gamma.py", "gamma.py"),
        (),
        "committed",
        ["(package root)", "sub/"],
        {"gamma.py": "gamma.py"},
        [(f"{PACKAGE}/sub/deep/gamma.py", f"{PACKAGE}/gamma.py", "committed")],
        id="rename-out-of-a-vanished-folder",
    ),
    pytest.param(
        (),
        None,
        ("sub/beta.py",),
        "committed",
        ["sub/"],
        {"sub/beta.py": "sub/beta.py"},
        [],
        id="modify-control",
    ),
    pytest.param(
        (),
        ("sub/beta.py", "sub/deep/beta.py"),
        (),
        "index",
        ["sub/", "sub/deep/"],
        {"sub/deep/beta.py": "sub/deep/beta.py"},
        [(f"{PACKAGE}/sub/beta.py", f"{PACKAGE}/sub/deep/beta.py", "index")],
        id="staged-rename-across-folders",
    ),
    pytest.param(
        (),
        ("sub/deep/gamma.py", "gamma.py"),
        (),
        "index",
        ["(package root)", "sub/"],
        {"gamma.py": "gamma.py"},
        [(f"{PACKAGE}/sub/deep/gamma.py", f"{PACKAGE}/gamma.py", "index")],
        id="staged-rename-out-of-a-vanished-folder",
    ),
]

# The committed rows, which ``_changed_scope`` reads, without ``where`` and ``renames``.
_COMMITTED_SCOPE_CHANGES = [
    pytest.param(*change.values[:3], *change.values[4:6], id=change.id)
    for change in _SCOPE_CHANGES
    if change.values[3] == "committed"
]


@pytest.mark.parametrize(
    (
        "removed",
        "renamed",
        "modified",
        "where",
        "folders",
        "items",
        "renames",
    ),
    _SCOPE_CHANGES,
)
def test_scope_resolves_deleted_and_renamed_paths_like_changed(
    repo: Path,
    removed: tuple[str, ...],
    renamed: tuple[str, str] | None,
    modified: tuple[str, ...],
    where: str,
    folders: list[str],
    items: dict[str, str],
    renames: list[tuple[str, str, str]],
) -> None:
    """A deleted or renamed path reaches the scope report as the item ``--changed`` plans."""
    _git(repo, "tag", "0.1.1")
    package = repo / PACKAGE
    for relative in removed:
        (package / relative).unlink()
    if renamed is not None:
        old, new = renamed
        (package / new).parent.mkdir(parents=True, exist_ok=True)
        _git(repo, "mv", f"{PACKAGE}/{old}", f"{PACKAGE}/{new}")
    for relative in modified:
        _write(package / relative, "MODIFIED = 1\n")
    if where == "committed":
        _commit_all(repo, "change")

    report = review_plan.build_scope(repo, "0.1.1")

    assert report.folders() == folders
    assert f"Folders touched: {', '.join(folders)}" in review_plan._render_scope(report)
    assert [(entry["old"], entry["new"], entry["where"]) for entry in report.renames] == renames
    resolved = {str(entry["path"]): entry["item"] for entry in report.committed}
    resolved.update((str(entry["new"]), entry["item"]) for entry in report.renames)
    assert resolved == {f"{PACKAGE}/{path}": item for path, item in items.items()}


@pytest.mark.parametrize(
    (
        "removed",
        "renamed",
        "modified",
        "folders",
        "items",
    ),
    _COMMITTED_SCOPE_CHANGES,
)
def test_changed_scope_labels_cover_each_deleted_or_renamed_item(
    repo: Path,
    removed: tuple[str, ...],
    renamed: tuple[str, str] | None,
    modified: tuple[str, ...],
    folders: list[str],
    items: dict[str, str],
) -> None:
    """A committed change's ``--changed`` plan holds every scope item and no stray integration."""
    _git(repo, "tag", "0.1.1")
    package = repo / PACKAGE
    for relative in removed:
        (package / relative).unlink()
    if renamed is not None:
        old, new = renamed
        (package / new).parent.mkdir(parents=True, exist_ok=True)
        _git(repo, "mv", f"{PACKAGE}/{old}", f"{PACKAGE}/{new}")
    for relative in modified:
        _write(package / relative, "MODIFIED = 1\n")
    _commit_all(repo, "change")

    changed = review_plan._changed_scope(repo, "0.1.1", review_plan._tracked_python(repo))
    assert set(items.values()) <= changed.labels
    touched = {
        "Project integration" if folder == "(package root)" else f"{folder} integration"
        for folder in folders
    }
    assert {label for label in changed.labels if label.endswith("integration")} <= touched


def test_plan_changed_works_a_deletion_only_change(repo: Path, tmp_path: Path) -> None:
    _git(repo, "tag", "0.1.1")
    (repo / PACKAGE / "sub" / "beta.py").unlink()
    _commit_all(repo, "delete")
    output = tmp_path / "review.md"

    assert _plan(repo, output, "--changed") == 0
    text = output.read_text(encoding="utf-8")

    assert "Nothing in scope:" not in text
    parsed = {item.label: item.status for item in review_plan.parse_plan(text)}
    assert [label for label, status in parsed.items() if status == "pending"] == [
        "sub/ integration",
        "Final gate",
    ]


def test_plan_changed_with_nothing_changed_writes_a_complete_plan_without_a_gate(
    repo: Path,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    _write(repo / PACKAGE / "alpha.py", "ALPHA = 2\n")
    output = tmp_path / "review.md"

    assert _plan(repo, output, "--changed", "--since", "HEAD") == 0
    assert capsys.readouterr().out.rstrip().endswith("; nothing in scope)")
    text = output.read_text(encoding="utf-8")

    head = _git(repo, "rev-parse", "HEAD").strip()
    assert text.startswith(
        "# REVIEW plan: 0.1.2\n\nStatus: complete\nMode: autonomous\nRun: 0.1.2 2026-01-02-1\n"
        f"Scope: changed since HEAD ({head[:12]})\n"
        "Nothing in scope: no committed package .py change since HEAD; the run stops.\n",
    )
    items = review_plan.parse_plan(text)
    assert {item.status for item in items} == {"out-of-scope"}
    assert "Final gate" not in {item.label for item in items}
    assert "## Final gate" not in text
    assert review_plan.build_reconcile(repo, output).clean


def test_resume_changed_recomputes_the_scope_and_carries_itemized_items(
    repo: Path,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    _git(repo, "tag", "0.1.1")
    package = repo / PACKAGE
    _write(package / "alpha.py", "ALPHA = 2\n")
    _commit_all(repo, "alpha")
    plan = tmp_path / "review.md"
    assert _plan(repo, plan, "--changed") == 0
    original = plan.read_bytes()

    _write(package / "sub" / "beta.py", "BETA = 0\n")
    _write(package / "sub" / "fresh.py", "FRESH = 1\n")
    _commit_all(repo, "beta and fresh")
    head = _git(repo, "rev-parse", "HEAD").strip()

    assert _resume(repo, plan, "2026-01-03", "--changed") == 0
    assert "1 new item(s), 4 already itemized" in capsys.readouterr().out
    resumed = plan.read_bytes()
    assert resumed.startswith(original)
    appended = resumed[len(original) :].decode("utf-8")
    since = _git(repo, "rev-parse", "0.1.1").strip()
    assert appended == (
        "\n"
        "## Run 0.1.2 2026-01-03-2\n"
        "\n"
        f"Scope: changed since 0.1.1 ({since[:12]})\n"
        f"Drift: 2026-01-03 HEAD unrecorded..{head[:12]}\n"
        "\n"
        "Already itemized above, worked this run:\n"
        "\n"
        "- `alpha.py`\n"
        "- `sub/beta.py`\n"
        "- `sub/ integration`\n"
        "- `Final gate`\n"
        "\n"
        "New items this run:\n"
        "\n"
        "- [ ] sub/fresh.py\n"
        "    - Status: pending\n"
        "    - Path class:\n"
        "    - Artifacts: rev-sub__fresh.md, rev-sub__fresh.performance.md, "
        "rev-sub__fresh.mechanics.md, rev-sub__fresh.comments.md\n"
    )

    assert _resume(repo, plan, "2026-01-04", "--changed", "--since", "HEAD") == 0
    assert capsys.readouterr().out.rstrip().endswith("; nothing in scope)")
    tail = plan.read_bytes()[len(resumed) :].decode("utf-8")
    assert tail == (
        "\n"
        "## Run 0.1.2 2026-01-04-3\n"
        "\n"
        f"Scope: changed since HEAD ({head[:12]})\n"
        "Nothing in scope: no committed package .py change since HEAD; the run stops.\n"
    )


def test_changed_refuses_scope_and_since_needs_changed(
    repo: Path,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    output = tmp_path / "review.md"

    with pytest.raises(SystemExit) as exit_info:
        _plan(repo, output, "--changed", "--scope", "sub")
    assert exit_info.value.code == 2
    assert "not allowed with argument --changed" in capsys.readouterr().err

    assert _plan(repo, output, "--since", "HEAD") == 2
    assert "--since applies only with --changed" in capsys.readouterr().err
    assert not output.exists()


def test_plan_ignores_untracked_sources(repo: Path, tmp_path: Path) -> None:
    _write(repo / PACKAGE / "scratch.py", "SCRATCH = 1\n")
    output = tmp_path / "review.md"

    assert _plan(repo, output) == 0
    text = output.read_text(encoding="utf-8")

    assert "- [ ] scratch.py" not in text
    assert f"?? {PACKAGE}/scratch.py" in text


def test_plan_on_an_existing_plan_points_at_resume_and_force_continues_run_numbering(
    repo: Path,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    output = tmp_path / "review.md"
    assert _plan(repo, output) == 0
    first = output.read_text(encoding="utf-8")

    assert _plan(repo, output) == 2
    err = capsys.readouterr().err
    assert "a plan is resumed, never replaced" in err
    assert "review_plan.py resume --plan" in err
    assert output.read_text(encoding="utf-8") == first

    assert _plan(repo, output, "--force") == 0
    assert "Run: 0.1.2 2026-01-02-2" in output.read_text(encoding="utf-8")


@pytest.mark.parametrize(
    ("anchor", "row", "heading"),
    [
        (
            "| Path | Item | Axis | Symbols changed |\n|---|---|---|---|\n",
            "| `django_strawberry_framework/alpha.py` | alpha.py | mechanics | `ALPHA` |\n",
            "## Owned changes",
        ),
        ('"Scope of this run".\n', "\nalpha.py: 1 finding implemented (0/1/0).\n", "## Outcomes"),
    ],
)
def test_plan_force_refuses_a_plan_whose_ledger_or_outcomes_hold_content(
    repo: Path,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    anchor: str,
    row: str,
    heading: str,
) -> None:
    output = tmp_path / "review.md"
    assert _plan(repo, output) == 0
    text = output.read_text(encoding="utf-8")
    assert text.count(anchor) == 1
    worked = text.replace(anchor, anchor + row)
    output.write_text(worked, encoding="utf-8")

    assert _plan(repo, output, "--force") == 2
    err = capsys.readouterr().err
    assert (
        f"refusing --force: {output.resolve().as_posix()} records content under {heading};" in err
    )
    assert "review_plan.py resume --plan" in err
    assert output.read_text(encoding="utf-8") == worked


def test_plan_defaults_output_to_the_release_path(repo: Path) -> None:
    assert (
        review_plan.main(
            [
                "--root",
                str(repo),
                "plan",
                "--generated-date",
                "2026-01-02",
            ],
        )
        == 0
    )
    assert (repo / "docs" / "review" / "review-0_1_2.md").is_file()

    target = [
        "--root",
        str(repo),
        "plan",
        "--target-release",
        "0.2.0",
    ]
    assert review_plan.main(target) == 0
    assert (repo / "docs" / "review" / "review-0_2_0.md").is_file()


def test_plan_refuses_colliding_artifact_names(repo: Path, tmp_path: Path) -> None:
    _write(repo / PACKAGE / "project.py", "PROJECT = 1\n")
    _commit_all(repo, "collide")

    assert _plan(repo, tmp_path / "review.md") == 2
    assert not (tmp_path / "review.md").exists()


def test_scope_groups_committed_dirty_and_renamed(
    repo: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    _git(repo, "tag", "0.1.1")
    package = repo / PACKAGE
    _write(package / "alpha.py", "ALPHA = 2\n")
    _write(package / "__init__.py", '__version__ = "0.1.2"\n')
    _write(package / "sub" / "__init__.py", "SUB = 1\n")
    _write(package / "sub" / "fresh.py", "FRESH = 1\n")
    _git(repo, "mv", f"{PACKAGE}/sub/beta.py", f"{PACKAGE}/sub/beta_renamed.py")
    _commit_all(repo, "change")
    _write(package / "sub" / "deep" / "gamma.py", "GAMMA = 4\n")
    _write(package / "sub" / "untracked.py", "UNTRACKED = 1\n")
    _write(repo / "README.md", "changed\n")

    report = review_plan.build_scope(repo, None)

    assert report.since == "0.1.1"
    committed = {entry["path"]: entry for entry in report.committed}
    assert {path: entry["status"] for path, entry in committed.items()} == {
        f"{PACKAGE}/__init__.py": "M",
        f"{PACKAGE}/alpha.py": "M",
        f"{PACKAGE}/sub/__init__.py": "M",
        f"{PACKAGE}/sub/fresh.py": "A",
    }
    alpha = f"{PACKAGE}/alpha.py"
    assert committed[alpha]["blob"] == _git(repo, "rev-parse", f"HEAD:{alpha}").strip()
    assert committed[f"{PACKAGE}/__init__.py"]["init"] is True
    assert {path: entry["item"] for path, entry in committed.items()} == {
        f"{PACKAGE}/__init__.py": "Project integration",
        f"{PACKAGE}/alpha.py": "alpha.py",
        f"{PACKAGE}/sub/__init__.py": "sub/ integration",
        f"{PACKAGE}/sub/fresh.py": "sub/fresh.py",
    }
    assert [(entry["old"], entry["new"], entry["where"]) for entry in report.renames] == [
        (f"{PACKAGE}/sub/beta.py", f"{PACKAGE}/sub/beta_renamed.py", "committed"),
    ]
    dirty = {entry["path"]: entry for entry in report.dirty}
    gamma = f"{PACKAGE}/sub/deep/gamma.py"
    assert {path: entry["status"] for path, entry in dirty.items()} == {
        gamma: " M",
        f"{PACKAGE}/sub/untracked.py": "??",
    }
    assert dirty[gamma]["worktree_blob"] == _git(repo, "hash-object", gamma).strip()

    assert (
        review_plan.main(
            [
                "--root",
                str(repo),
                "scope",
                "--json",
            ],
        )
        == 0
    )
    data = json_loads(capsys.readouterr().out)
    assert (
        len(json_list(data, "committed")),
        len(json_list(data, "dirty")),
        len(json_list(data, "renames")),
    ) == (4, 2, 1)
    assert json_at(data, "renames", 0, "item") == "sub/beta_renamed.py"
    assert {
        json_at(entry, "path"): json_at(entry, "item") for entry in json_list(data, "dirty")
    } == {
        f"{PACKAGE}/sub/deep/gamma.py": "sub/deep/gamma.py",
        f"{PACKAGE}/sub/untracked.py": "sub/untracked.py",
    }

    assert review_plan.main(["--root", str(repo), "scope"]) == 0
    text = capsys.readouterr().out
    assert f"  M  {PACKAGE}/sub/__init__.py  HEAD " in text
    sub_init_line = next(line for line in text.splitlines() if "sub/__init__.py" in line)
    assert sub_init_line.endswith("  (sub/ integration)")
    root_init_line = next(
        line for line in text.splitlines() if line.startswith(f"  M  {PACKAGE}/__init__.py")
    )
    assert root_init_line.endswith("  (Project integration)")
    assert "(project)" not in text
    assert json_at(data, "folders") == ["(package root)", "sub/", "sub/deep/"]

    assert (
        review_plan.main(
            [
                "--root",
                str(repo),
                "scope",
                "--since",
                "HEAD",
            ],
        )
        == 0
    )
    text = capsys.readouterr().out
    assert "Committed (HEAD..HEAD): 0" in text
    assert "Dirty or untracked (concurrent work, not committed): 2" in text


def test_scope_without_a_reachable_tag_fails(
    repo: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    assert review_plan.main(["--root", str(repo), "scope"]) == 2
    assert "pass --since" in capsys.readouterr().err


def test_reconcile_is_clean_on_a_fresh_plan(
    repo: Path,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    plan = tmp_path / "review.md"
    assert _plan(repo, plan, "--scope", "sub") == 0
    before = plan.read_text(encoding="utf-8")

    assert (
        review_plan.main(
            [
                "--root",
                str(repo),
                "reconcile",
                "--plan",
                str(plan),
            ],
        )
        == 0
    )
    assert "plan matches the inventory" in capsys.readouterr().out
    assert plan.read_text(encoding="utf-8") == before


def test_reconcile_reports_added_gone_renamed_and_missing_artifacts(
    repo: Path,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    plan = tmp_path / "review.md"
    assert _plan(repo, plan) == 0
    text = plan.read_text(encoding="utf-8")
    text = text.replace(
        "- [ ] alpha.py\n    - Status: pending",
        "- [ ] alpha.py\n    - Status: reviewing",
    )
    text = text.replace("- [ ] sub/ integration\n", "- [x] sub/ integration\n")
    text = text.replace(
        "- [ ] Project integration\n    - Status: pending",
        "- [ ] Project integration\n    - Status: reviewing",
    )
    plan.write_text(text, encoding="utf-8")
    _write(tmp_path / "rev-sub.md", "main\n")

    package = repo / PACKAGE
    _git(repo, "mv", f"{PACKAGE}/sub/beta.py", f"{PACKAGE}/sub/beta_moved.py")
    _git(repo, "rm", "-q", f"{PACKAGE}/sub/deep/gamma.py")
    _write(package / "added.py", "ADDED = 1\n")
    _write(package / "extra" / "loose.py", "LOOSE = 1\n")
    _commit_all(repo, "drift")
    _write(package / "sub" / "untracked.py", "UNTRACKED = 1\n")

    report = review_plan.build_reconcile(repo, plan)

    assert report.added == [
        "added.py (tracked)",
        "extra/loose.py (tracked)",
        "sub/untracked.py (untracked)",
    ]
    assert report.gone == ["sub/deep/gamma.py"]
    assert [(old, new) for old, new, _ in report.renamed] == [
        ("sub/beta.py", "sub/beta_moved.py"),
    ]
    assert report.folders_added == ["extra"]
    assert report.folders_gone == ["sub/deep"]
    assert report.missing_artifacts == [
        ("alpha.py", "rev-alpha.md"),
        ("sub/ integration", "rev-sub.performance.md"),
        ("sub/ integration", "rev-sub.mechanics.md"),
        ("sub/ integration", "rev-sub.comments.md"),
        ("Project integration", "rev-project.md"),
    ]

    assert (
        review_plan.main(
            [
                "--root",
                str(repo),
                "reconcile",
                "--plan",
                str(plan),
            ],
        )
        == 1
    )
    out = capsys.readouterr().out
    assert "Items whose file was renamed: 1" in out
    assert "sub/beta.py -> sub/beta_moved.py" in out


def test_reconcile_skips_closed_items(repo: Path, tmp_path: Path) -> None:
    plan = tmp_path / "review.md"
    assert _plan(repo, plan) == 0
    _git(repo, "rm", "-q", f"{PACKAGE}/alpha.py")
    _commit_all(repo, "remove")
    text = plan.read_text(encoding="utf-8").replace(
        "- [ ] alpha.py\n    - Status: pending",
        "- [ ] alpha.py\n    - Status: closed (removed from the package)",
    )
    plan.write_text(text, encoding="utf-8")

    assert review_plan.build_reconcile(repo, plan).clean


def test_reconcile_checks_each_init_against_its_owning_item(
    repo: Path,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    plan = tmp_path / "review.md"
    assert _plan(repo, plan) == 0
    text = plan.read_text(encoding="utf-8")
    project_line = "    - Init files: `__init__.py` (defines `__getattr__`)\n"
    assert text.count(project_line) == 1
    plan.write_text(
        text.replace(
            project_line,
            "    - Init files: `__init__.py` (defines `__getattr__`), `sub/deep/__init__.py`\n",
        ),
        encoding="utf-8",
    )
    package = repo / PACKAGE
    _write(package / "sub" / "deep" / "__init__.py", "")
    _git(repo, "rm", "-q", f"{PACKAGE}/sub/__init__.py")
    _write(package / "extra" / "__init__.py", "")
    _write(package / "extra" / "loose.py", "LOOSE = 1\n")
    _commit_all(repo, "move inits")

    report = review_plan.build_reconcile(repo, plan)

    assert report.folders_added == ["extra"]
    assert report.inits_unlisted == [("sub/deep/__init__.py", "sub/deep/ integration")]
    assert report.inits_misplaced == [
        ("sub/deep/__init__.py", "Project integration", "sub/deep/ integration"),
    ]
    assert report.inits_gone == [("sub/ integration", "sub/__init__.py")]
    assert (
        review_plan.main(
            [
                "--root",
                str(repo),
                "reconcile",
                "--plan",
                str(plan),
            ],
        )
        == 1
    )
    out = capsys.readouterr().out
    assert "  sub/deep/__init__.py: sub/deep/ integration" in out
    assert "  sub/ integration: sub/__init__.py" in out


def _fill_cycle_baseline(plan: Path, revision: str) -> str:
    text = plan.read_text(encoding="utf-8")
    placeholder = "CYCLE_BASELINE=<Worker-0 fills: `git stash create`, empty -> the `git rev-parse HEAD` sha>"
    assert text.count(placeholder) == 1
    text = text.replace(placeholder, f"CYCLE_BASELINE={revision}")
    plan.write_text(text, encoding="utf-8")
    return text


def _resume(
    root: Path,
    plan: Path,
    date: str,
    *extra: str,
) -> int:
    return review_plan.main(
        [
            "--root",
            str(root),
            "resume",
            "--plan",
            str(plan),
            "--generated-date",
            date,
            *extra,
        ],
    )


def test_resume_appends_a_run_and_never_rewrites_existing_bytes(
    repo: Path,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    _write(repo / "README.md", "concurrent edit\n")
    plan = tmp_path / "review.md"
    assert _plan(repo, plan, "--scope", "sub") == 0
    first_head = _git(repo, "rev-parse", "HEAD").strip()
    stash = _git(repo, "stash", "create").strip()
    assert stash
    _fill_cycle_baseline(plan, stash)
    ledger_anchor = "| Path | Item | Axis | Symbols changed |\n|---|---|---|---|\n"
    text = plan.read_text(encoding="utf-8").replace(
        ledger_anchor,
        ledger_anchor + f"| `{PACKAGE}/sub/beta.py` | sub/beta.py | comments | `BETA_0` |\n",
    )
    plan.write_text(text, encoding="utf-8")
    original = plan.read_bytes()

    _write(repo / PACKAGE / "sub" / "fresh.py", "FRESH = 1\n")
    _git(repo, "add", f"{PACKAGE}/sub/fresh.py")
    _git(repo, "commit", "-q", "-m", "fresh")
    second_head = _git(repo, "rev-parse", "HEAD").strip()
    _write(repo / "notes.txt", "concurrent\n")
    _write(repo / PACKAGE / "sub" / "beta.py", "BETA = 0\n")

    assert _resume(repo, plan, "2026-01-03", "--scope", "sub") == 0
    assert "1 new item(s)" in capsys.readouterr().out
    resumed = plan.read_bytes()
    assert resumed.startswith(original)
    appended = resumed[len(original) :].decode("utf-8")
    assert appended == (
        "\n"
        "## Run 0.1.2 2026-01-03-2\n"
        "\n"
        "Scope: sub/\n"
        f"Drift: 2026-01-03 HEAD {first_head[:12]}..{second_head[:12]}; dirty + notes.txt\n"
        "\n"
        "Already itemized above, worked this run:\n"
        "\n"
        "- `sub/beta.py`\n"
        "- `sub/deep/gamma.py`\n"
        "- `sub/deep/ integration`\n"
        "- `sub/ integration`\n"
        "- `Final gate`\n"
        "\n"
        "New items this run:\n"
        "\n"
        "- [ ] sub/fresh.py\n"
        "    - Status: pending\n"
        "    - Path class:\n"
        "    - Artifacts: rev-sub__fresh.md, rev-sub__fresh.performance.md, "
        "rev-sub__fresh.mechanics.md, rev-sub__fresh.comments.md\n"
    )

    assert _resume(repo, plan, "2026-01-04", "--scope", "sub") == 0
    assert "0 new item(s)" in capsys.readouterr().out
    again = plan.read_bytes()
    assert again.startswith(resumed)
    tail = again[len(resumed) :].decode("utf-8")
    assert tail.startswith("\n## Run 0.1.2 2026-01-04-3\n\nScope: sub/\n\nAlready itemized")
    assert "Drift:" not in tail
    assert "- `sub/fresh.py`\n" in tail
    assert "- [ ] " not in tail

    assert review_plan.build_reconcile(repo, plan).clean


def test_resume_records_an_unrecorded_head_and_names_plan_when_missing(
    repo: Path,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    plan = tmp_path / "review.md"
    assert _resume(repo, plan, "2026-01-03") == 2
    assert "run `review_plan.py plan` to write one" in capsys.readouterr().err
    assert not plan.exists()

    assert _plan(repo, plan, "--scope", "alpha.py") == 0
    original = plan.read_bytes()
    head = _git(repo, "rev-parse", "HEAD").strip()

    assert _resume(repo, plan, "2026-01-03") == 0
    resumed = plan.read_bytes()
    assert resumed.startswith(original)
    appended = resumed[len(original) :].decode("utf-8")
    assert appended.startswith(
        f"\n## Run 0.1.2 2026-01-03-2\n\nScope: package\nDrift: 2026-01-03 HEAD unrecorded..{head[:12]}\n",
    )
    assert "- [ ] " not in appended
    assert "- `Project integration`\n" in appended

    assert _resume(repo, plan, "2026-01-03", "--target-release", "0.9.0") == 2
    assert "plans release 0.1.2, not --target-release 0.9.0" in capsys.readouterr().err
    assert plan.read_bytes() == resumed

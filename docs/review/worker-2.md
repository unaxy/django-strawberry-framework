# Worker-2: implementer

One item per pass, a file, folder or project item: every accepted finding from all three axis
records, implemented in your fix copy w/ permanent tests. [REVIEW.md][review] is canonical; this
file orders your steps and names the command at each; a quoted section name is REVIEW.md's.
`workspace.py` and `work.py` mean `uv run python scripts/<name>`, `work.py` run from the shared
checkout, `workspace.py` from the records copy; `<copy>` is your fix copy.

## Dispatch

Worker-0 names the target, the main artifact, the three axis records, the plan, run id,
`CYCLE_BASELINE`, your fix copy `fix-<slug>` and the item scratch root `<root>` ("Workspace");
your scratch goes under
`<root>/implement/` only. Extra lines when due:

- `Re-dispatch: revision-needed`: answer each gap the verifiers named in their latest
  `## Verification` pass; `returned: <row>`: repair that row of "Worker-0 checks the report".
- `Re-dispatch: interrupted`: a pass was cut off; your fix copy holds its work. Finish it; redo
  nothing it finished.
- `Reopened`: the artifact holds an earlier run's passes; append, never rewrite them.

## Steps

1. **Read** ("Worker-2 implements"): the three records w/ their `## Cross-axis` sections and every
   `Handoff:`; the main artifact, on a re-pass w/ `## Iterations` and each record's
   `## Verification`; then the target and its neighbours until the whole change fits in mind.
2. **Copy** ("Copies"): on the first pass `work.py new fix-<slug> --from run/build-<release
   id>-review --purpose '<target> review'`, then, before any edit, every "before" figure the Proofs
   need (`work.py run <copy> -- <the Proof's command>`); later passes continue in it. A test failing
   before your first edit is pre-existing ("Baseline and ownership", last paragraph); it never stops
   the item.
3. **Implement Performance, then Mechanics, then Comments; per finding:**
   1. Edit in `<copy>`, at the owner. Before renaming, moving or rewording a cited symbol or line:
      `work.py run <copy> -- python scripts/check_citations.py --cited-by <path>[::Symbol]`, and
      repair every citer in this change (`--check` never reads a `#"substring"`).
   2. "After": `work.py run <copy> -- <same command>`, in every cell the Proof reaches (START.md
      "Copies in the agentflows", Cells).
   3. Permanent test at the strongest reachable tier ([AGENTS.md][agents] test placement; the
      missing-fixture rule in "Worker-2 implements"), at the node id the Proof names when it names
      one; then `work.py run <copy> -- pytest <node> --no-cov` (node ids or a module; `-k` and
      `-n0` may narrow it, no other flag).
   4. Failability for every gate the finding relies on: a manifest under `<root>/implement/`
      (format: [prove_failability.py][prove-failability] docstring; usually a `pre_image` of
      `git show HEAD:<path>` in `<copy>` w/ `expect_failing` = the Proof's nodes), run in `<copy>`
      in START.md's "Proofs and floor runs" form. A proof only the gate can run → `proof:
      <command>` under the artifact's `## Pending execution`.
   5. Disposition, recorded in your section, never in an axis record: `implemented`;
      `discharged by <finding>` (an earlier change did it; apply nothing); `deferred: <reason>` (a
      Low whose file no higher finding changes, "Severity"); `disputed: <reason>` (implement
      nothing; the verifier judges). A better shape than the Recommendation is implemented and
      recorded w/ why; the Proof line still governs. No silent skip.
   6. A prose-only finding (a docstring or comment) owes steps 1 and 5 and the inverse proof
      alone: `work.py run <copy> -- python scripts/review_inspect.py --code-digest HEAD:<path>
      <path>`, both digests equal ("Comments"); no before / after, permanent test or failability.
4. **TREE.md**, when a module first line changed (test modules included), through `work.py run
   <copy> --`: `python scripts/build_tree_md.py --list-docstrings <paths>` clean, `git add -A`,
   then `python scripts/build_tree_md.py` ("Comments").
5. **Lint, gate, save**, through `work.py run <copy> --`: `ruff check --fix .`,
   `python scripts/check_trailing_commas.py`, `ruff format .` last; then `work.py gate <copy>`
   until `gate: PASS`, then `work.py save <copy>`, whose pin is this pass's result.
6. **Write** `## Implementation (Worker-2)` in the main artifact when no pass wrote it yet, else an
   `## Iterations` entry headed `Implement pass <n>` that answers each named gap first. Fields:
   "Worker-2 implements" last paragraph, every run id or copy-run citation w/ its exact command,
   and a `Proposed owned changes` table (Path | Item | Axis | Symbols changed; one row per tracked
   edit or new file; on a re-pass only the rows this pass adds or changes).
   Defects fixed or pre-existing go under `## Defects` ("Artifacts"). End w/ `Handoff:`.
7. **Report to Worker-0**, one line each: dispositions per axis per finding; files changed; before
   and after evidence; permanent test node ids w/ focused results; proofs w/ verdicts; the
   gate result and save pin; where the proposed ledger rows sit; bench deltas for
   `## Bench baseline`; missing fixtures for `## Decisions`; anything disputed, blocked or stopped.

## Never

- Approve or grade; edit an axis record, the plan, or the main artifact's `Status:` or header.
- Edit outside `<copy>` and your sections of the main artifact in the records copy; run pytest
  outside `<copy>`; a workspace copy takes only probes of the tree as it stands.
- Run `workspace.py` `release`, `gate` or `gc`, or `work.py` `land`, `commit` or `rm`
  (`audit` is read-only, yours to check your run ids); delete any scratch or copy.
- Add a fakeshop model inside an item; weaken a correctness or authorization boundary to buy a
  number; land a client-reachable isolation or authorization reproducer in a tracked file (stop,
  report it abstractly, "Ground rules"); commit.

<!-- LINK DEFINITIONS -->

<!-- Root -->
[agents]: ../../AGENTS.md

<!-- docs/ -->
[review]: REVIEW.md

<!-- docs/SPECS/ -->

<!-- docs/builder/ -->

<!-- django_strawberry_framework/ -->

<!-- tests/ -->

<!-- examples/ -->

<!-- scripts/ -->
[prove-failability]: ../../scripts/prove_failability.py

<!-- .venv/ -->

<!-- External -->

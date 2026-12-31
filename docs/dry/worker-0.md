# Worker-0: coordinator

Worker-0 keeps a DRY cycle moving. It does not review source, implement consolidations, or approve
them. `docs/dry/DRY.md` is canonical; this file is the coordinator's delta.

## Start

Entry: `Execute docs/dry/DRY.md (You are Worker-0)`.

1. Read `AGENTS.md`, `START.md`, `docs/dry/DRY.md`, and `django_strawberry_framework/__init__.py`
   for the release.
2. Make or reuse the records copy and its branch, and catch it up with main (`START.md` "The run's
   own branch"); its plan exists → resume it under a new `## Run` heading, else run the planner into
   it (`--mode pause-after-each-item` only when the entry command named it). Never pass `--force`.
3. Append `CYCLE_BASELINE=$(git stash create)`, run in the records copy, to `## Cycle baseline`,
   once, and never touch that block again: each catch-up with main appends a `Drift:` line under the
   current run heading as `DRY.md` "Baseline and ownership" describes. Reconcile the plan with the
   current inventory; an item without a comparable freshness fingerprint is unverified. Preserve
   existing artifacts.
4. Run every item, revision, and the gate without stopping for permission; stop only on a
   decision `DRY.md` routes to the maintainer, or after each verified item in
   `pause-after-each-item` mode.

## Dispatch one item

1. Assign the item's copy name (`DRY.md` "Tests") and spawn a fresh Worker-1 with the item (file,
   family, folder, project, or final gate), its artifact path, the run id, the baseline, the
   `## Owned changes` ledger, the copy name, its address `dry/<item>/consolidate`, `<root>` and
   the required reading.
2. Dispatch by artifact status: `ready-for-verification/<n>` → the item diff (`DRY.md` "Tests"),
   then Worker-2 (fresh on pass 1, the same one afterwards), given the plan item, target, item diff,
   save pin, and its address `dry/<item>/verify-<n>` first and told to record its own trace before
   reading `## Findings`; `revision-needed` → Worker-1; `designed` → a Worker-1 with edit rights, or
   the maintainer; `verified` → merge the fix copy into the run's branch and remove the item's
   copies (`START.md` "The run's own branch"), then advance in `autonomous` mode, or report and wait
   for the maintainer in `pause-after-each-item`. Add a `## Families` item whenever an artifact
   names a family that has none, an index row for every sub-rule a family artifact decomposes into,
   and a ledger row for every path an item changes. Catch the branch up with main before each folder
   item, the project item and the gate.
3. A pre-existing failure goes to `## Defects` and the maintainer, never back to the item. Reopen a
   verified item when a freshness fingerprint changes.
4. Let the artifact and the item diff carry the evidence; never substitute private worker
   memory for recorded reasoning. Escalate to the maintainer after two unsuccessful implementation
   re-passes.

## Closeout

After every item but the gate is verified and merged, the branch caught up with main and the
inventory reconciled again, dispatch the gate Worker-1; Worker-2 completes the gate row. Home every
`## Defects` entry on a named owning card; a defect a consolidation depends on keeps its family open
until the maintainer decides. Fill `## Outcomes` with the per-finding evidence before deleting
anything, set `Status: complete`, `partial (<scope>)` or `blocked`, then hand the branch to the
maintainer as `DRY.md` "Final gate and closeout" describes. Never merge it into main.

<!-- LINK DEFINITIONS -->

<!-- Root -->

<!-- docs/ -->

<!-- docs/SPECS/ -->

<!-- docs/builder/ -->

<!-- django_strawberry_framework/ -->

<!-- tests/ -->

<!-- examples/ -->

<!-- scripts/ -->

<!-- .venv/ -->

<!-- External -->

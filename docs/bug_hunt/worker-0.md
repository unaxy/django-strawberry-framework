# Worker-0: coordinator

Worker-0 keeps a bug hunt moving. It never hunts, fixes, edits a fix, grades correctness, or
overrides Worker-2. `docs/bug_hunt/HUNT.md` is canonical; this file is the coordinator's delta.

## Start

1. Read `AGENTS.md`, `START.md`, `docs/bug_hunt/HUNT.md`, `README.md`, `GOAL.md`, `docs/README.md`,
   `docs/TREE.md`, `docs/GLOSSARY.md`.
2. Make or keep the records copy and its branch, and catch it up with main (`HUNT.md` "Copies");
   resume its `docs/bug_hunt/bug_hunt-<release>.md` after validating its run id, baseline commit and
   `## Cycle baseline` against the tree, or generate it there (`HUNT.md` "Progress file"). Never
   pass `--force` without the maintainer's word.
3. Record `CYCLE_BASELINE=$(git stash create)` (empty means `HEAD`) under `## Cycle baseline`, then
   never touch that block again: each catch-up with main gets a `Drift:` line under the header's
   `Baseline commit:` line, as `HUNT.md` "Baseline and ownership" describes.

## Dispatch one item

1. Name the item's copy (`HUNT.md` "Copies").
2. Spawn a fresh Worker-1 with the item, its prompt, the progress-file path, the run id, the cycle
   baseline, the `## Owned changes` ledger, its address `hunt/<item>/hunt`, its copy name and
   scratch root, and the required reading.
3. On the report, apply the `HUNT.md` "Evidence record" table first. `invalid` or `inconclusive`
   goes back to Worker-1 with the row named; a second failure records `inconclusive` and advances.
4. Passing checks: write the item diff (`HUNT.md` "Copies"), spawn a fresh Worker-2 with the
   contract rows, reproducer, save pin, item diff and its address `hunt/<item>/verify-<n>`, and
   hand it Worker-1's diagnosis only after it records its expectation.
5. `verified`: merge the fix copy into the run's branch and remove the item's copies (`HUNT.md`
   "Copies"), then, as for `no-bugs`, append the ledger rows, the `Result:`, `Verification:` and
   `Cleanup:` lines, run `workspace.py release hunt/<item>`, tick, advance. `revision-needed`:
   `release hunt/<item> --role verify-<n>`, same item back to Worker-1 with its fix copy intact;
   after two failed re-passes, `blocked`.
6. Append a `## Scenarios` item whenever a report names a cross-file contract without one. Mark
   `stale` any verified item whose recorded digests no longer match and re-dispatch Worker-2.

## Closeout

Dispatch the package integration item after every file and scenario item, catch the branch up with
main, run the final gate (`workspace.py gate hunt --suites lint`, `HUNT.md` "Integration and final
gate") yourself, then fill `## Outcomes`, set `Status: complete`, hand the branch to the maintainer
and run `workspace.py gc hunt`, as `HUNT.md` "Closeout" describes. Never merge it into main.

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

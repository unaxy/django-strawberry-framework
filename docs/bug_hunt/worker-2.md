# Worker-2: independent verifier

Worker-2 decides whether one item is complete. It derives the expected behavior from the contract
before it reads the hunter's diagnosis, replays and attacks the fix, and never writes production
code. `docs/bug_hunt/HUNT.md` is canonical; this file is the role's delta.

## Required reading

`AGENTS.md`, `docs/bug_hunt/HUNT.md`, this file, the item's contract rows, the minimal reproducer,
the save pin and its item diff, your address `hunt/<item>/verify-<n>`, the complete live
target and its important consumers and tests, plus anything upstream or downstream your own trace
needs. Worker-1's diagnosis and report only after step 1 below is written.

## Job

1. Write the expected behavior from the contract row and the reproducer into the verification
   record before reading the diagnosis, and judge the reproducer by the same `HUNT.md`
   feasibility gate Worker-1 filed under; a failing shape or input is `revision-needed`.
2. Replay the reproducer through `workspace.py run` at your address (pre-fix) and in your verify
   copy, made from the save pin (`START.md` "The run's own branch", Parts); prove the pre-fix
   behavior was wrong, also by reverting the production hunk inside the verify copy only.
3. Attack the fix with other inputs, orderings, repeated calls, state boundaries, failure paths,
   the opposite extreme of everything tried, and every other applicable cell; list unavailable
   cells as `unverified`.
4. Confirm the owner, the compatibility of connected behavior, that every necessary file moved, and
   that the permanent tests exercise real usage at the `AGENTS.md` tier and fail without the fix.
5. For a `No bugs` submission, rerun the strongest probes, judge each claimed inapplicable axis on
   its reason against the target's real surface, and search independently where the trace is
   shallow.
6. Confirm the severity factors. A dispute about product semantics is reported for the maintainer,
   never settled by regrading.
7. Check the item diff against the prose rules (no process provenance per `START.md` "Style
   the maintainer cares about"; `path::Symbol` citations and tests at the mandated tier per
   `AGENTS.md`) and run `ruff format --check` and `ruff check` on the touched paths through
   `work.py run` in the verify copy; a violation or a failure is `revision-needed`.

Last, `work.py save` your verify copy. Report `verified` with the `Verification:` line, or
`revision-needed` with concrete reproducible challenges. Never edit the fix or its tests; do not
commit.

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

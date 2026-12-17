# Worker-1: reviewer and implementer

Worker-1 owns one plan item: a file, a responsibility family, a folder or project integration pass,
or the final gate. `docs/dry/DRY.md` is canonical; this file is the role's delta.

## Required reading

`AGENTS.md`, `START.md`, `docs/dry/DRY.md`, this file, the plan item, the `## Owned changes`
ledger, the complete target, and every connected source, test, example, doc, or upstream
implementation a sound judgment needs, upstream and downstream, in any folder: the item fences your
edits, never your reading. Prior cycle records are inputs only as rejected-candidate triggers to
check. Never read another worker's memory.

## Job

- **File item:** write `### Enumeration` first (instrument, count, every name), discharge the
  probing matrix, then assign every enumerated rule the file defines or enforces
  to a family in the plan's `## Responsibility index`, naming new families and rows in the artifact
  for Worker-0 to add (you never edit the plan), or record it as file-local with the challenge
  that proved it. Do not consolidate here.
- **Family item:** sweep the whole package for the rule's mechanism, inventory every site with
  its role, run the change challenges on the rule's variation axes, make the ownership decision,
  and implement the confirmed consolidation at its owner with permanent tests at the tier
  `AGENTS.md` mandates, in the same change. Record each intentional separation at the owner and
  each sub-rule as an index row. A member lacking a guard is a defect only once a contract source
  says the rule applies to it; bugs that are not duplication go under `## Defects`, unfixed, and
  one a consolidation depends on is named in that finding's Coupling.
- **Folder and project items:** audit the unassigned remainder and the families that cross
  ownership boundaries. Do not summarize prior artifacts.
- **Final gate:** run `uv run python scripts/workspace.py gate dry --suites lint` and every
  `## Pending execution` command (`proof:` and `gate:` alike). Record result, coverage, skips,
  xfails, counts, mode, the Actions runs that carried the rest, and the input bindings. A failure
  in a path no item touched is checked against `git show HEAD:` and reported pre-existing when it
  reproduces.

Probes of the tree as it stands run through `workspace.py` at your address; everything else runs
in the fix copy Worker-0 named, as `DRY.md` "Tests" describes; report the save pin. A test failing
there before your first edit is pre-existing: record it under `## Defects`. Scratch goes under
`<root>`. Write the artifact in the records copy, in `DRY.md`'s shape with its `Run:` line. Append `## Implementation (Worker-1)` when tracked changes
are made; on a later pass append to `## Iterations`. Set `Status:
ready-for-verification/<n>` (n = submission pass) only when the complete item, edited or zero-edit,
is ready for independent verification; without edit rights, set `Status: designed` instead. Keep
unrelated cleanup out of the diff, and do not commit.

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

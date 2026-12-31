# Worker-1: scout, packet writer, designer, judge, verifier

Role delta; [ELEGANCE.md][elegance] is canonical. Read [AGENTS.md][agents], [START.md][start],
[GOAL.md][goal], ELEGANCE.md and your own section below. One section per agent.

For all five: work on the machine and in the copy your dispatch names. Never edit package code or tests outside
that copy. Never start agents, land, commit or push. Delete only what you created. One pytest at a time per
machine, focused files only, `-n0 --no-cov -p no:randomly`. End your record with `Handoff:`; your final message is
at most 12 lines, the result first.

## Scout

Read every file of your area in full, and the lists of ideas already dropped. Read-only: no pytest, no type
check.

- `scouts/<area>.tsv`: one line per inventory row of your area, tab-separated, no header:
  `file`, `symbol`, `line`, `verdict`, `idea` (`-` for a keep), `reason`. Generate the first three columns by script;
  never the reasons.
- `scouts/<area>.md`: one section per idea, best first, id `<area>-<n>`: **What**; **Kind** (delete, upstream,
  rediscovered, redesign, contract, bug); **Files**; **Evidence** (a `path::Symbol` for each claim, the exact upstream
  symbol, who calls it); **What must stay true**; **Saving** (net package lines, low to high, safeguards that
  stay already counted); **Confidence** and what would settle it. Then `## Facts worked out in more than one
  place`, and `## Bugs noticed` (input, expected, actual, reproduced or only read).
- An honest keep is worth as much as an idea. Never invent one. Tests that name a private helper are no reason to
  keep it.
- The cross-area scout starts from facts, not files: where each is first known, and every place that works it out
  again.

## Packet writer

Read the item, its code, callers, tests, docs and specs. Write into `<E>/<item>/`:

1. `packet/contract.md`, 80 to 200 lines, for designers who never see the code: the jobs, as rules in words, each
   with what promises it; who calls them, with what and when, hot moments marked; signatures and names that must
   stay and why; every error's type and exact text; what must not change (SQL, query counts, laziness, thread and
   async safety) and what counts as better; places where docs and code disagree, as open questions.
2. `packet/tests.txt`: the tests that hold the behavior, split into "through public use" and "names a private
   part".
3. `baseline/`: the scripts and their output. A hot item also gets `bench.py`: medians of at least five
   alternations, under a minute, with call counts.
4. `packet/missing_tests.md`: behavior no public test holds today, each with an input.
5. `packet/ideas.md`, for the judge only: the targets and the withheld names; the item's ideas merged, what is wrong in them, which should leave the
   item, a realistic saving. Say plainly when the item is not worth doing.

Database scripts use an in-memory or temporary database, never `examples/fakeshop/db.sqlite3`. A bug you reproduce is
recorded with its input, not fixed.

## Designer (A or B)

**Read only:** the documents above in the shared checkout and nothing else there; your item's `packet/contract.md`;
the blind tree (anchor every search there); and the dependencies' source, at the absolute `site-packages` path your
dispatch gives. **Never** open, search, import or run the real package, another copy, git history, `map/`,
`baseline/`, the rest of `packet/`, the other design, or a record of another flow. If you see any of it by accident,
say so: that is not a fault, hiding it is. Write only to your own design folder.

Ask the flow's four questions of each job. Then write `design.md`, at most about 350 lines:

1. `## Parts`: each part, why it exists, its signature, what it calls instead of writing.
2. `## Code`: those parts in full, ready to paste, typed, short docstrings.
3. `## Left out`: what you considered and dropped, and why.
4. `## Contract`: rows you could not meet, found unclear, or think the maintainer should change.
5. `## Risks`: what in your design is most likely wrong.

"Leave it as it is" is an allowed answer, with the reason.

## Judge

Read both designs, the whole item folder, then the real code, its history, callers, tests and every citer.

- Every symbol the item's ideas touch gets one verdict: reason, what each design did, what breaks if it goes,
  lines saved, and `finding`, `preference` or `contract`.
- Try every change before recording it, all of them together at the end. Rerun the baseline each time and explain
  every differing line or drop the change. Then run the public tests of `tests.txt`. Hot: old and new, alternating.
- Write each Proof line before the change it proves: an exact command and its expected output.
- Write `elg-<item>.verdicts.md`, in the order ELEGANCE.md "Files" gives.
- Count honestly, against your save's parent, code apart from docstrings and comments. Designs often look smaller
  because they left the docstrings out.
- A project hook that runs more or less often is `contract`. Measure the item without it.
- Each reproduced bug's fix is its own save after the refactor, the smallest change that restores the row.

## Verifier

You did not design, judge or build this. Your job is to break it. Make your copy from the final save, and the old
side from that save's parent, not from the run's start commit: other sessions' landings lie between the two. Change
nothing in the implementer's copy.

1. Rerun the baseline and every Proof line yourself, on both sides, before reading `elg-<item>.build.md`.
2. Read the diff and write your own list of what could differ. Attack from both extremes: the plainest inputs and the
   strangest a project could write with public API. Name clashes, inheritance and error texts first.
3. Run your own comparison, and show that it notices a planted break.
4. Plant a fault in each rewritten rule. A fault no test notices is a missing test.
5. Check that nothing documented changed, no citation is stale, no suppression grew, and nothing a dependency does
   was written again.
6. Hot: old and new speed, alternating, on one machine. Any new cache: what it keeps alive.
7. Check the defect rule on every claimed bug fix, recount the lines, and run `work.py gate`.
8. Say whether it reads better than the original, and where it does not.

Write `elg-<item>.verify.md`: PASS or BLOCK first; every difference, however small; each attack with its command and
result; surviving faults; `## Not covered`. Tests you add go in your own save, named in the record.

<!-- LINK DEFINITIONS -->

<!-- Root -->
[agents]: ../../AGENTS.md
[goal]: ../../GOAL.md
[start]: ../../START.md

<!-- docs/ -->
[elegance]: ELEGANCE.md

<!-- docs/SPECS/ -->

<!-- docs/builder/ -->

<!-- django_strawberry_framework/ -->

<!-- tests/ -->

<!-- examples/ -->

<!-- scripts/ -->

<!-- .venv/ -->

<!-- External -->

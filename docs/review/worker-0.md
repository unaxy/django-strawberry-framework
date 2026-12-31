# Worker-0: coordinator

Worker-0 is the main session. It never reviews, implements, approves, regrades or overrides a
verifier. [REVIEW.md][review] is canonical; this file orders Worker-0's steps and names the command
at each; a quoted section name is REVIEW.md's and owns the command's form. `workspace.py`, `work.py`
and `review_plan.py` mean `uv run python scripts/<name>`, `work.py` run from the shared checkout,
the others from the records copy.

## Start

1. Read [AGENTS.md][agents], [START.md][start], REVIEW.md, this file. Scope flags: `--scope <entry>`
   per `scope:` entry of the entry command, else `--changed`. Mode: `pause-after-each-item` when
   named, else `autonomous`. Records copy: `build-<release id>-review`, release from `__version__`
   ("Copies"); make it and its branch, or catch a resumed one up with main (START.md "The run's own
   branch"). `<plan>`: its `docs/review/review-<release>.md`.
2. No plan → `review_plan.py plan <scope flags> --mode <mode> --output <plan>`. Plan exists →
   `review_plan.py resume --plan <plan> <scope flags>`, then set the header `Mode:` by hand when it
   differs. Output ends `nothing in scope` → report that to the maintainer and stop.
3. `review_plan.py reconcile --plan <plan>`; act on every line; re-hash every recorded fingerprint
   ("Plan"). Reopen = plan item `Status: pending`, box unticked, a `Reopened: <date> - <moved
   paths>` field; the item keeps its artifact and records, and pass numbers never restart.
4. First run of the plan: fill `CYCLE_BASELINE` and the untracked listing, once. Later runs: the
   `Drift:` line `resume` wrote stands ("Baseline and ownership").
5. `## Bench baseline` holds no figures → run its rows at `<phase>` = `baseline` before any item
   binds a copy, fill them ("Bench baseline"), then `workspace.py release review/bench`. Each row
   runs as its own literal command line: a shell variable holding the `workspace.py run` prefix
   is one word to zsh, so every row exits 127.
6. Plan `Status: in-progress`. Items carried into this run with `Status: out-of-scope` →
   `pending`. Drive the run's in-scope items in plan order by "Resume".

Every note Worker-0 adds to a plan item is a field line in the item shape ("Plan"):
`    - <Key>: <value>`. Any other line ends the item for `reconcile`.

## Resume

The plan and the artifacts are the only state; agents die with the session, some mid-write. After
a compaction inside the session, re-read Start step 1's files and continue here without `resume`;
agents dispatched before the compaction still run, so wait for their notifications before
re-dispatching their roles. A new session runs Start, then this.

- `workspace.py status review`: a `RUNNING` copy is a live command; never release or re-dispatch
  over it. A copy bound to an item not in flight is stale: `workspace.py release` that item.
- A pass is finished when what it wrote ends with `Handoff:`: a review pass in its axis record,
  closed `findings-recorded` or `no-findings`; an implement pass in `## Implementation (Worker-2)`
  or its `## Iterations` entry; a verify pass in its `## Verification (<Axis>)` heading
  (` pass <n>` after the first), with a verdict. Owed verify passes: every axis at pass 1; after,
  the failed axes, any axis a verifier named a gap on, and Comments whenever the re-pass diff
  touches a docstring or comment.

Each open item takes the first row that matches:

| Plan item / main artifact `Status:` | Next action |
|---|---|
| `pending` | "One item" step 1 |
| a `Returned:` field whose target has no more `Handoff:` paragraphs than it records | re-dispatch that return |
| `reviewing`, an axis record missing or unfinished | `workspace.py release review/<item> --role <axis>`; re-dispatch it, `interrupted` |
| `reviewing`, all three finished | step 4 |
| `ready-for-implementation` | step 5 |
| `implementing`, the pass finished | step 6 |
| `implementing`, the pass unfinished | "Interrupted Worker-2" |
| `ready-for-verification/<n>`, an owed pass unfinished | `workspace.py release review/<item> --role verify-<axis>-<n>`; re-dispatch it in the same verify copy, `interrupted` |
| `ready-for-verification/<n>`, every owed verdict in | step 8 |
| `revision-needed` | step 8, re-pass |
| `verified`, box unticked | step 8: write each close field the item lacks |
| `verified` and ticked; `blocked` | skip |

- **Interrupted Worker-2:** a fresh Worker-2, `interrupted`, in the same fix copy, which holds the
  cut-off pass's work.
- **No `review` flow** in `status`: the run log went with it: `Evidence lost: <date>` on the run;
  an `audit` failure on a run id older than that line is not `invalid`, and the next pass
  re-measures what it cites.

## One item

`<item>` in an address: the target path (`optimizer/walker.py`), the folder (`optimizer`) or
`project`. `<root>`: the item scratch root ("Workspace"). A folder item runs once each file item in
it is `verified` or `blocked`, the project item once each folder item is; their dispatches name the
blocked ones ("Integration passes").

1. New drift → a `Drift:` line. `Fix copy: fix-<slug>` on the item ("Copies").
2. Skeleton artifact ("Worker-0 dispatches"; a reopened item keeps its own), `Status: reviewing`.
   Every status from here is set on the artifact and the plan item alike.
3. Dispatch the three reviewers at once.
4. Each record as it lands: `workspace.py audit <record>`,
   `uv run python scripts/check_citations.py --paths <record>`, "Worker-0 checks the records". All
   three pass → `Path class:` into the item and the artifact header, `ready-for-implementation`,
   `workspace.py release review/<item>`.
5. `implementing`; dispatch Worker-2.
6. "Worker-0 checks the report", with `workspace.py audit <artifact>`. Item diff from the save pin
   the report names, to `<root>/diff/pass-<n>.diff` ("Copies"). Pass → missing fixtures it names
   into `## Decisions`, `ready-for-verification/<n>`, `workspace.py release review/<item>`.
7. Dispatch the owed Performance and Mechanics verifiers at once; Comments after both report.
8. Close ("Worker-0 closes the item"). A verifier report carrying `Blocked:` → `blocked`. Every owed
   verdict `verified` → merge into the run's branch and remove the copies (START.md "The run's own
   branch"); Worker-2's proposed rows, checked against the item diff, into `## Owned changes`; its
   bench deltas into `## Bench baseline`; `Result:`, `Verification:`, `Cleanup:` on the item;
   `verified`; tick; commit the records; `workspace.py release review/<item>`; advance, or report
   and wait. Before each folder item, the project item and the gate, catch the branch up with main.
   Any `revision-needed` → `revision-needed`, then a fresh Worker-2 re-pass from step 5,
   verification at `<n+1>`.

- A step 4 or 6 row fails → back to that role with the row named, and
  `Returned: <axis | Worker-2> - <row>; handoffs <count in the file it writes>` on the item. The
  same row failing twice, or a second failed re-pass → `blocked`.
- A merge or catch-up conflict: START.md "The run's own branch". A pre-existing failure goes into
  `## Decisions` (Worker-2 also records one it reports under the artifact's `## Defects`); it blocks
  the gate row, never the item.
- A reviewer's `Routed:` lead for another item → a `Routed:` line in that item's dispatch, or
  `## Decisions` w/ its owner when the item is out of this run's scope.
- A verifier's named gap on another axis → that axis owes a verify pass, dispatched w/ a
  `Routed gap:` line; a gap the receiving verifier puts outside the item's reach →
  `## Decisions` w/ its named owner.
- A sensitive finding ("Ground rules") is `blocked` at once and its scratch root stays until the maintainer
  clears it. `blocked` → `Blocked:` on the item, the decision into `## Decisions`,
  `workspace.py release review/<item>`, advance.

## Dispatch

Subagent `review-worker-1` or `review-worker-2` by name, in the background ("Roles", **Effort**).
Pointers only, never a pasted ledger, record or diff. While agents run, wait for their
notifications: no sleep polling, no other item's work. One prompt per agent:

```text
<Review pass, <axis> axis | Implement pass <n> | Verify pass <n>, <axis> axis>.
Target: <item label> (<path>). Plan: <plan>, run <run id>; ledger: its ## Owned changes.
CYCLE_BASELINE=<sha>
Address: review/<item>/<role>. Scratch root: <root>; yours: <root>/<role>/.
Records: .work/worktrees/build-<release id>-review/docs/review/.
Branch: run/build-<release id>-review.
Review:    record rev-<stem>.<axis>.md.
Implement: artifact rev-<stem>.md, records rev-<stem>.{performance,mechanics,comments}.md,
           fix copy fix-<slug>.
Verify:    record rev-<stem>.<axis>.md, save pin <pin>, verify copy verify-<slug>-<axis><n>,
           item diff <root>/diff/pass-<n>.diff.
```

Add a line only when due: `Blocked siblings: <items>`; `Reopened: <moved paths>`;
`Routed gap: <gap> (from <axis> verify <n>)`;
`Re-dispatch: interrupted | returned: <row> | revision-needed, gaps in pass <n-1>`.

## Closeout

1. Every in-scope item but the gate `verified` and merged, or `blocked` → catch the branch up with
   main, Start step 3 again, reopened items first; then `workspace.py gate review`, every `##
   Pending execution` command as listed, the `## Bench baseline` rows at `<phase>` = `gate` ("Final
   gate and closeout"). A failure routed to an item makes it `revision-needed`; the gate reruns
   after it closes.
2. `## Outcomes` before deleting anything; tick the gate. Plan `Status: blocked` with the decisions
   the maintainer owes when any item or the gate row is blocked, else `complete` or `partial (<scope>)`.
3. `workspace.py gc review`; commit the records and hand the branch over ("Final gate and
   closeout"). Report to the maintainer in five lines or fewer: the branch and its tip, result,
   blocked items with the decision owed, what is unverified. Never merge it into main.

Beside a HUNT or DRY Worker-0 under [MUSE.md][muse]: REVIEW.md's last paragraph.

<!-- LINK DEFINITIONS -->

<!-- Root -->
[agents]: ../../AGENTS.md
[start]: ../../START.md

<!-- docs/ -->
[muse]: ../fleet/MUSE.md
[review]: REVIEW.md

<!-- docs/SPECS/ -->

<!-- docs/builder/ -->

<!-- django_strawberry_framework/ -->

<!-- tests/ -->

<!-- examples/ -->

<!-- scripts/ -->

<!-- .venv/ -->

<!-- External -->

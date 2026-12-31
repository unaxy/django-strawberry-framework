# ELEGANCE: every part earns its place

> What would this function look like if it were elegant? Is this function even needed? The best part is no
> part.

Entry: `Execute docs/elegance/ELEGANCE.md (You are Worker-0)`, optionally followed by
`scope: <folders or modules>` and the mode word `pause-after-each-item`. Worker-0 reads
[AGENTS.md][agents] + [START.md][start] + [GOAL.md][goal], generates or resumes the plan over the named scope
(none named: the whole package), then keeps every item moving until the plan is closed. With the mode word it
reports and waits after each item's landing. Nothing here self-starts. [AGENTS.md][agents] governs safety, tests, formatting, commits.

That line authorizes the copies, agents, gates and focused test runs named here. It authorizes no landing, no
push and no change to anything documented: those are asked, in batches ("The maintainer's part").

Population: every definition (function, method, class, module constant) under `django_strawberry_framework/`.
Tests, examples and docs are read wherever the trace leads and edited only as the media of a package change.

Under a named scope, fewer than 7,000 lines are one area, the cross-area scout still reads the whole package for
facts the scope uses, and an idea that must change a file outside the scope goes into the plan for the
maintainer instead of being built.

The flow asks four questions of each part, in this order, and stops at the first that settles it:

1. **Is it needed?** Does a [GOAL.md][goal] success criterion, the `astronomy` app or a documented contract
   ([docs/README.md][docs-readme], [docs/GLOSSARY.md][glossary], a spec) need it? Code staged for an open spec
   is unfinished, not unneeded.
2. **Does a dependency already do it?** Django, django-filter, DRF, Strawberry, graphql-core, the standard
   library: in their source, never from memory.
3. **Is it rediscovering something?** A fact known at type creation, finalize, bind or plan and worked out
   again later is worked out once, where it is first known.
4. **If it stays, what would it look like if it were elegant?**

ELEGANCE runs before the other flows, so nobody optimizes, documents or debugs code that is about to go.
[IOC.md][ioc] asks question 2 alone, [DI.md][di] whether code looks up what its caller could hand it, [DRY.md][dry] whether a rule of ours has one owner, [REVIEW.md][review]
whether the code is fast, well placed and truthfully described, [HUNT.md][hunt] whether a contract can be
broken. A file one of them has open is off limits until it closes it.

## What elegant means here

A judgment needs a yardstick. A part is elegant when it has one job a reader can say in a sentence, sits where
its rule lives, and leaves nothing to remove. Drawn from Two Scoops of Django, the Google, Django and Hynek
Schlawack guides, and what this package's own rewrites showed:

- **Fewer parts.** Counted package-wide in symbols and lines, remaining safeguards included. Moving code is
  not a reduction.
- **Readable before short.** Names written out, early returns, control flow that reads top to bottom. A
  shorter form that reads worse is rejected.
- **Logic lives with its owner,** never in the adapter that calls it. A utility does one thing.
- **Decide once, hand it on.** One record of what was decided beats several helpers that work it out again.
- **Say it in the dependency's terms.** Its hook, its field, its iterator; an idiom from the standard library
  before a helper of ours.
- **Composition before inheritance.** Sharing code, stating an interface and specialising never mix in one
  class hierarchy. A new metaclass needs a written reason.
- **No unexplained trick.** What must surprise says why, in a sentence, where it happens.
- **Text earns its place too.** A docstring says what the function promises and any trap a reader would miss.
  Design reasons live in the spec. `scripts/check_package_line_count.py` caps package lines and the text per
  100 lines of code; the text cap only falls.

These are leads. A finding still needs a reason of its own, and taste alone is a `preference`.

## Roles

Fresh context per dispatch, no agent approves its own work, workers start no agents. Role files
[worker-0.md][worker-0], [worker-1.md][worker-1], [worker-2.md][worker-2] = role delta only; this doc is
canonical.

| Role | Does | Agent type |
|---|---|---|
| Worker-0, coordinator | plan, split, dispatch, mechanical checks, batches, landings, closeout; never designs, judges, edits package code or overrules a verifier | the session |
| Worker-1, scout | a verdict on every definition of one area | `opus-high` |
| Worker-1, packet writer | the contract packet, the baseline, the list of missing tests | `opus-high` |
| Worker-1, designer A and designer B | an ideal each, from the packet, without seeing today's code or each other | `opus-high` and `fable-high`, so two models answer |
| Worker-1, judge | tries both designs against the real code; one verdict per symbol | `opus-high` |
| Worker-2, implementer | builds the approved verdicts and their tests | `opus-high` |
| Worker-1, verifier | tries to break the result | `opus-high` |

The types are the tracked definitions in `.claude/agents/`. Another harness or model uses its nearest
equivalent; two designers on different models matters more than which ones.

**Agents at once:** the maintainer's number; two when none was given. A free slot goes to the item nearest
landing, then to the largest expected saving.

**Every brief carries:** the item, its machine, its copy name, the absolute paths it reads and writes, what is
withheld from it, main's commit, the final message it owes (at most 12 lines), and the AGENTS.md line that
begins "NEVER edit tracked files or run pytest in the shared checkout", in full. Briefs live as files under the
run's `map/` and the dispatch points at them, so ten agents get the same words.

## Rules

1. **Every part gets a verdict and a reason of its own:** `keep`, `delete`, `inline`, `merge`, `upstream`,
   `redesign` or `contract`. A keep names the job it carries. "Keep" is a good answer, and most parts are one.
2. **Ideal first, body second.** The designers write from the contract. The gap between the ideal and today's
   code is the lead.
3. **Two designs that agree are a hint, never evidence.** Only a run of old against new is evidence.
4. **Behavior stays the same:** schemas, SQL, query counts, error types and texts, which project hooks run and
   how often, speed. Tests of the contract stay unchanged and pass. A test of a private helper goes with the
   helper once a test through public use holds the same behavior.
5. **`contract` is the maintainer's.** Anything that changes what is documented or what a client or project
   can see is asked, never built on the way. The item is measured without it.
6. **A bug found is fixed here,** in its own commit with its own test, when it meets the AGENTS.md defect rule: the
   contract row it breaks, a shape a project could write with public API, the input that reaches it. Without
   all three it is a contract question.
7. **Matching the baseline is not proof.** The verifier writes its own comparison, from inputs the baseline
   does not hold.
8. **Estimates are not savings.** A saving counts the safeguards that stay. A judge whose tried saving is
   under a third of the packet's low estimate drops the item, unless the result plainly reads better. A drop is
   a good result. An item that ends larger is dropped.
9. **Bounded rounds.** Two failed fix rounds and the item goes to the maintainer.
10. **Nothing dropped comes back without a new fact.** Read the "Already dropped" lists of [IOC.md][ioc] and of
    START.md "Verified and rejected", and earlier runs' `## Not taken` sections first.

## The run

| Step | Who | Leaves | Moves on when |
|---|---|---|---|
| 0. Preflight | Worker-0 | the plan, a records copy | main's CI is read, open files are listed |
| 1. Map | one scout per area, one across areas | a verdict per definition; ideas with evidence | the map check passes |
| 2. Split | Worker-0 | items that share no file | the split check passes |
| 3. Packet | packet writer | contract packet, baseline, missing tests | the packet check passes |
| 4. Design | designers A and B | two ideals | both blindness checks are read |
| 5. Judge | judge | a tried verdict per symbol, Proof lines, a save | every verdict was run |
| 6. Verdict batch | the maintainer | the answer, word for word | the contract rows are answered or left out |
| 7. Build | implementer | a gated save, one per commit to come | the diff holds only approved verdicts |
| 8. Verify | fresh verifier | PASS, or BLOCK with a failing input | PASS |
| 9. Landing batch | the maintainer, then Worker-0 | commits on main | gate and focused tests pass on current main |
| 10. Close | Worker-0 | outcomes, records landed, copies removed | "Closeout" is done |

**Items never wait for each other,** only for a file another item or session holds, or for an item they are
built on. **Batches collect, they do not block:** Worker-0 asks when several answers are ready and keeps every
unrelated item moving. Step 6 is skipped when the judge found nothing of the maintainer's.

### 0. Preflight

- Read main's CI as START.md "Session rules you will forget" says, and tell the maintainer when it is red. Told
  once, the run goes on: only landings wait for the maintainer's answer.
- Read `work.py list`, open sessions and the open plans of the other flows. Their files are `held`, with the
  name of who holds them.
- Make the records copy. It holds this run's plan and every record until closeout. Its evidence folder `<E>` =
  `<shared root>/.work/evidence/build-<release id>-elegance/` on the coordinator's machine.
- An existing plan for the release is resumed, never replaced: read its Status block and any `HANDOFF.md`
  beside it, then check every open item's files against main.

Names, for `__version__` 0.0.16: `<release id>` is `v0-0-16`, `<release>` in file names is `0_0_16`. `<item>` is a
plain slug of at most 14 characters (`write-declare`).

| Copy | Made by | Holds |
|---|---|---|
| `build-<release id>-elegance` | Worker-0 | the plan and the records |
| `head-<item>` | packet writer, from the start commit | unchanged code: the baseline, the judge's old side |
| `spike-<item>` | judge, from the commit `head-<item>` holds | every tried version, one save each |
| `fix-<item>` | implementer, from current main | the build |
| `verify-<item>` | verifier, `--from` the build's last pin | the attacks and added tests |
| `head-<item>-r2` | verifier, `--from` the sha that `git --git-dir=.work/pins.git rev-parse <pin1>^` prints | the verifier's old side |
| `fix-<item>-rN` | Worker-0, from current main | the landing |

A later round or a rebuild takes the next free `-rN` of the same name. When main changed an item's files since the
start commit, `head-<item>` is made again at current main and the baseline rerun there before the judge begins.

### 1. Map

Take the inventory at one commit: every definition with its size and who names it. Divide the files into areas
of 7,000 to 10,000 lines, each file in exactly one. One more scout follows facts across areas instead of files: a
field, a relation, a filter set, a write payload, an operation's state, an exception. The largest finds come from
that one, since a fact worked out in four modules looks reasonable in each.

A `keep` is final unless an item's files hold it. When all areas pass, one keep in twenty is drawn at random and
asked again by a fresh scout, who writes `scouts/redraw.tsv`; when one in ten of an area's draws changes, that
area is mapped again.

A definition added to main after the map's commit has no verdict. Closeout maps the difference.

### 2. Split

An item owns every package file it changes, and no two open items own the same file. Ideas in one file are one
item; an idea across modules is one item and goes before the items it would change. Tests and docs follow the
package file. Order: cross-module items, then the largest savings with high confidence, then the rest. Every
idea left out gets a line and a reason in the plan.

Each item records its class. **Hot** = runs per request, resolver, row, connection or outbound message. Cold =
per process start, schema build, command or declaration. Hot items owe speed figures.

### 3. Packet

The packet is what the designers get in place of the code, so it decides how good a design can be. It states
jobs, rules, callers, moments, error texts and what must not change, each with the document or test that
promises it. It never describes today's structure, names a private target or hints at a scout's idea.

**Targets** are the symbols the item's ideas touch. **Withheld names** are the private targets' names that nothing
outside the item also uses. The packet writer lists both in `packet/ideas.md`.

The baseline is a script that prints what public use does today over many inputs, and its stored output. It
imports only names that must survive, so the same script runs on old and new code. It always holds: name
clashes, inherited and abstract fields, sync and async, null and empty input, every reachable error text, and
the SQL with its count. Two runs agree byte for byte. It runs on the item's machine: copy `baseline/` to the
same path under that machine's checkout, then `work.py run head-<item> -- python <absolute path>`, and bring the
output back.

### 4. Design

The designers read the packet, the dependencies' source and a **blind tree**: the start commit with the target
bodies cut out, along with every test, comment and doc line that names them. A rule not to look is not enough;
one wide search finds the file. Worker-0 exports it to the session scratchpad, and each designer
writes to its own folder, `<E>/<item>/design-a/` or `design-b/`. Worker-0 then runs both blindness checks: a design
that saw the code is discarded and dispatched again, a withheld name in a design is told to the judge, and a
clean design is copied into the records.

"Leave it as it is" is an allowed design.

### 5. Judge

The judge has everything: both designs, the ideas, the code, its history (`git log -S<symbol>` shows which defect a
strange line fixed). It tries each change in its own copy, simplest first, then all together, and reruns the
whole baseline each time. A differing line is explained by a verdict or the change goes. Where the designs
disagree the runs decide; what only taste decides is marked `preference` and is not built unasked.

A design can be wrong, and today's code can be better than both. Say so.

### 7. Build

One implementer per item, in a fresh copy from current main. It writes the missing tests against the old code
first, then only the approved verdicts, simplest first. The refactor and each bug fix are separate saves, each
passing the gate alone, in the order they will land. A symbol that goes takes its tests, imports, docs, specs
and citations with it. A regression found in the judge's version is repaired and reported.

### 8. Verify

The verifier reruns every Proof line before reading how the change was built, then attacks:

- **Own comparison.** Random declarations and dense case scripts on both sides, thousands of cases, across
  several hash seeds. Compare everything visible: SDL, rows, SQL, query counts, error texts, logs, warnings, hook
  calls, class creation order.
- **Both directions.** For each finding, look in the exact opposite direction too. A fix that refuses too little
  is attacked for refusing too much.
- **Is the comparison able to see?** Break the new code on purpose and check the comparison notices.
- **Planted faults.** Break each rewritten rule once and see a test fail. A surviving fault is a missing test:
  write it, or record it with the reason.
- **Speed**, for a hot item: old and new alternating on one quiet machine, the load noted. Compare call
  counts as well as time; they do not drift.
- **Lifetime.** Whatever a new cache holds is released when its owner goes.
- **The oldest supported versions.** An `upstream` verdict is run there too, never reasoned (START.md "Support
  matrix").

It ends with a verdict, and says what it did not cover.

### 9. Landing

Main has moved since the build, so an approved item is applied to a new copy at current main, never landed from
the verified pin:

1. `fleet_sync.py sync --main-only`, then the landing copy.
2. Apply the first commit's diff with `git apply --3way`, with an `--exclude=<path>` for
   `examples/fakeshop/db.sqlite3` and each rendered file. A save is a snapshot, so the first diff is
   `git --git-dir=.work/pins.git diff --binary <pin1>^ <pin1>`, and each later one, `<pin1> <pin2>`, waits until the
   commit before it has landed. The verifier's added tests go into the commit they test.
3. Carry each database row the item changed into the copy by SQL, after checking main has not changed that row
   since the build. Stage new files, since the renderers list staged and tracked files only. Then run, in order:
   `build_kanban_tracked_path_constants.py`, `build_kanban_md.py`, `build_kanban_html.py`, `build_tree_md.py`,
   `build_glossary_md.py`.
4. `work.py save`. Then at the same time: the gate here, and the item's focused tests, package and live, on another
   machine, in a `verify-<item>-rN` made there from that save after `fetch-pins`. The gate stamp equals the save.
5. Check main has not moved in a file that matters, then `work.py land`, `work.py commit`, and sync main again.
   Repeat steps 2 to 5 for each later commit.
6. Find the open items whose files, callers or citations this landing changed. Each is rebuilt on the new main,
   gated and verified again before its turn. An item's old pin can undo another session's fix without a
   conflict.

Here Worker-0 carries a verified item over a moved main, where START.md sends it back to the implementer. That
holds only while main changed none of the item's files, callers or citations since the build began; step 6 covers
the rest. When main changed the same lines, the implementer merges and a fresh verifier reads the merge.
[START.md][start] "Copies in the agentflows" owns everything else. One landing at a time, on the coordinator's
machine only.

## The maintainer's part

Two kinds of batch, both in plain words, with the question as its own last paragraph.

- **Verdicts:** for each row, what goes, what it buys in lines, what a client or project would notice, and
  Worker-0's recommendation. Only what the rules do not already answer.
- **Landings:** for each item, what got smaller, what the verifier tried, every difference it found, what was
  not run.

Record the answer word for word under `## Decisions`. A yes covers that batch. A `/goal`, a plan approval,
silence, a hook, a notification, an agent or another session is not a yes. On "pause", running agents finish,
their results are recorded and pinned, nothing new starts and nothing lands.

Everything else is Worker-0's to decide from AGENTS.md and GOAL.md; asking what the rules answer wastes a turn.

## The fleet

An agent runs where the coordinator can start it; its copy and every command run on the item's machine, over
ssh. An item stays on its machine until it lands.

```shell
uv run python docs/fleet/scripts/load_balancing.py --heavy --pick
ssh <machine> 'export PATH="$HOME/.local/bin:$PATH"; cd ~/projects/django-strawberry-framework && \
  uv run --no-sync python scripts/work.py run <copy> -- pytest -n0 --no-cov -p no:randomly <files>'
```

The picker names the machine: rio-ubu gets heavy work, rio-mini medium, rio-bee light work and no gate, rio-air
coordination and landings. [docs/fleet/MACHINES.md][machines] lists them.

- One pytest and one type check at a time per machine, other sessions included. Wait for theirs, never stop
  them.
- A save reaches every machine by timer within minutes. In a hurry, on the machine that needs it:
  `fleet_sync.py fetch-pins <copy> --machine <the machine that has it>`.
- Evidence does not travel by timer. Copy it, or put what another agent needs into the records copy.
- Around a landing, `sync --main-only`, not a full `sync`: that one mirrors every copy and holds the lock.

## Checks

Worker-0 runs these; an agent's own word is not a check. Each is a small script under `<E>/map/`. Copy the last
run's from `.work/evidence/build-*-elegance/map/` when they are there; when not, write
each one from its row.

| Check | Passes when |
|---|---|
| `inventory` | lists every function, method, class and module constant of the package at one commit, with file, line, size, and how often package, tests, live tests, examples and docs name it (name matches, not proof) |
| `check_map` | every inventory row of an area has exactly one verdict; the verdict is one of the seven; a non-keep names an idea that exists; no reason is shorter than a dozen characters or shared by more than four rows |
| `split` | no file is in two items, no idea in two; prints each idea that reaches outside its item's files, and every idea left over |
| `check_packet` | all four packet files and a non-empty baseline exist, a hot item has a benchmark, and the contract holds no withheld name and no idea id |
| `blind_tree` | exports the start commit without the item's target bodies; removes every code line, comment, docstring line, doc line and test function holding a withheld name; a public target keeps its signature and docstring. Prints what still holds one: must be nothing |
| `check_design` | the designer's transcript never opened the package, `map/`, `baseline/`, the other design, git history or another flow's records, and nothing it was shown, its starting context included, held a withheld name. In Claude Code the transcript is the JSONL file the dispatch result names. Every hit is read by Worker-0, not counted |
| `check_names` | no design uses a withheld private name that neither packet nor blind tree shows |
| line count | code, docstrings, comments and blank lines apart: an item against its save's parent, the package against the start commit |

## Files

In the records copy's `docs/elegance/`, landed at closeout:

- `elegance-<release>.md`: the plan. `Status:` (what is running, what is next, what waits for the maintainer; the
  one block kept current), `Run:`, `Scope:`, the start commit, the map's totals, the item table (files, class,
  machine, copy, state, pin), contract proposals, bugs found, `## Decisions`, `## Owned changes`, `## Outcomes`.
- `elg-<item>.design-a.md`, `.design-b.md`, `.verdicts.md`, `.build.md`, `.verify.md`: one writer each, ending
  with a `Handoff:` paragraph: what was read beyond the record, conclusions it does not state, open threads. The next
  agent starts from it.
- `HANDOFF.md`, when a run changes hands: state, next steps in order, open questions, what not to try again.

In `<E>`: `map/` (inventory, areas, briefs, checks, `scouts/<area>.tsv` and `.md`), then one folder per item with
`packet/`, `baseline/`, `design-a/`, `design-b/`, `judge/`, `verify/` and `landing/`. Save the records copy after every change to it.

The verdicts record, in this order: a summary of lines and symbols before and after; one row per symbol
(verdict, `finding` | `preference` | `contract`, lines, reason); each change's Proof line (exact command,
expected output); `## Contract questions`; `## Not taken`; `## Tests to write first`; `## Item verdict` (build,
build in part or drop, with the pins).

## Closeout

1. Map what main gained since the map's commit.
2. Write `## Outcomes`: package lines and symbols before and after, code apart from text; every item's result;
   bugs fixed and left; proposals still with the maintainer; what no run covered (PostgreSQL, the oldest supported
   versions, timings), so nobody reads silence as proof.
3. Lower the text cap in `scripts/check_package_line_count.py` to what the package now holds.
4. Report the last Actions run by its id, coverage included. Without a push since the last landing the suite is
   recorded as unverified, never awaited.
5. Correct this folder with what the run got wrong, and have one agent with no earlier context use it cold.
6. Tell the other flows which files changed or went.
7. Ask for the last landing batch: the records, the lowered text cap, the corrections to this folder.
8. Remove every copy the run made. Keep `<E>` (`work.py rm --drop-saves`, without `--evidence`, on the records copy): the next
   run starts from its scripts.

## What the first run taught

- **The largest finds are facts worked out twice.** Field origins became one record per field, and 295 lines
  went (`09c2947a7`). A write declaration now describes its input once: 453 lines (`3e5a46d65`).
- **Asking whether a part is needed beats improving it.** A walker memo made a lookup faster for 106 net lines;
  later the lookup itself went, and 253 lines with it (`52e85f702`).
- **Moving is not removing.** One module once lost 322 lines while the package grew by 49 (`9562d4f22`).
- **A baseline is never complete.** The first rewrite matched all 300 baseline outputs, passed two reviews, and
  still printed the wrong field when a parent type published the same name. Random declarations found it.
- **A judge's version can be wrong.** One kept discarded filter sets alive in a module cache; one lost a
  serializer field's identity. Both were found by the implementer, who is told to look.
- **A smaller diff can hide a slower path.** One plan was 5% slower on a case the benchmark did not have.
- **Main moves under a verified item.** One verified pin would have undone a fix landed the night before, and
  only that fix's own test noticed.
- **About a third of the lines that go are code.** The first seven items removed 1,442 lines, 551 of them
  code. Report both.

### Traps

- A script that changes folder checks that it worked. A verifier's failed `cd` once patched a machine's shared
  checkout. Copy names are at most 24 characters, and a refused name is how that began.
- `[ a = b ]` under `set -e` did not stop a landing after main moved. Use an explicit `if`.
- `gate | tail` reports tail's success. Keep the gate's own exit code.
- A wait loop that searches processes for `pytest` finds its own command line and waits for ever.
- Never `export` `GIT_ALTERNATE_OBJECT_DIRECTORIES`: a later `work.py save` then writes a pin without its objects.
- `work.py land` refuses while an earlier landing of the same copy is uncommitted. Land once, complete.
- A brief that names a withheld symbol to forbid it has shown it.

<!-- LINK DEFINITIONS -->

<!-- Root -->
[agents]: ../../AGENTS.md
[goal]: ../../GOAL.md
[start]: ../../START.md

<!-- docs/ -->
[di]: ../di/DI.md
[docs-readme]: ../README.md
[dry]: ../dry/DRY.md
[glossary]: ../GLOSSARY.md
[hunt]: ../bug_hunt/HUNT.md
[ioc]: ../ioc/IOC.md
[machines]: ../fleet/MACHINES.md
[review]: ../review/REVIEW.md
[worker-0]: worker-0.md
[worker-1]: worker-1.md
[worker-2]: worker-2.md

<!-- docs/SPECS/ -->

<!-- docs/builder/ -->

<!-- django_strawberry_framework/ -->

<!-- tests/ -->

<!-- examples/ -->

<!-- scripts/ -->

<!-- .venv/ -->

<!-- External -->

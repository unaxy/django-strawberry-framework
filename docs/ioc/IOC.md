# IOC: the dependency owns its logic

Inversion of control: the dependency runs the process and calls us. Django, Strawberry,
graphql-core, django-filter, DRF and the standard library own their loops, lifecycles, parsing and
comparisons. The package supplies the hook, the record or the subclass, and nothing else. Every
line that re-derives what a dependency already decides is a second implementation we maintain and
they do not know about.

Failure prevented: divergence from upstream. Our copy matches on the day it is written; the
dependency's next release changes its half; ours still runs, answers something else, and no test of
ours notices. [AGENTS.md][agents] states the law ("Lean on dependencies before writing logic",
"Upstream behaviour is asked, never re-derived"); this flow finds and removes the places that
break it.

Entry: `Execute docs/ioc/IOC.md (You are Worker-0)`, optionally followed by `scope: <folders,
modules or dependencies>` and the mode word `pause-after-each-item`. Worker-0 reads
[AGENTS.md][agents] + [START.md][start] + [GOAL.md][goal], generates or resumes the plan, then runs
every stage, merge and the closeout until the plan says `Status: complete`; a candidate that needs
the maintainer is recorded `RULING` and passed, never a halt. Nothing here self-starts.
[AGENTS.md][agents] governs safety, tests, formatting, commits.

Population: package source under `django_strawberry_framework/`. Tests, examples, specs and docs
are read wherever the trace leads and edited only as the media of a package change.

IOC complements three flows. [DRY.md][dry] asks whether a rule of OURS has one owner;
[REVIEW.md][review] asks whether the code is fast, well placed and truthfully described;
[HUNT.md][hunt] asks whether a contract can be broken. IOC asks whether the rule should be ours at
all. DRY excludes rules a dependency owns; those are this flow's whole subject. Two of our own
functions doing one job is a `FOLD` here and DRY's method decides it.

## Vocabulary

- **Seam** — a point where the dependency hands control over: a public function, an overridable
  method, a `Meta` option, a constructor argument, a signal, a returned object that already holds
  the answer.
- **Re-derivation** — our code computing what a seam would tell us, copied or reinvented.
- **Safeguard** — the part of our code the dependency does NOT do and a contract still needs. It
  stays after the replacement; it is what estimates forget.
- **Difference** — an input for which old and new code answer differently: rows, order, error
  class or text, query count, timing of evaluation, which project code runs, what an override
  receives.
- **Fold** — merging our own duplicates; no dependency takes anything over.
- **Drop** — a candidate rejected with the difference that killed it. A drop rejects a design, not
  the idea: a later design that answers the recorded difference may be proposed.

## Breakthroughs

What produced the finds and fixes of the runs this flow is distilled from: sixteen commits,
1,792 net package lines (`6f52334b8` to `0e7810824`), and the existing defects they exposed.
Ranked by what they were worth. Each is a rule here; the instance is why.

1. **Open the upstream body, then read our file against it.** Most of the largest finds cannot be
   seen in our code, which looks reasonable alone. Reading Django's `RawModelIterable` showed that
   it already converts columns and calls `from_db`, so our lateral row builder went
   (`e20552e2b`). Reading Strawberry's socket handlers showed four overridable methods, so a
   substitute schema wrapping every result went (`3cb712f10`); an earlier reader who had not
   opened those files had reported "no upstream equivalent". Memory and grep find names, not
   behaviour.
2. **Ask why our code exists, then change upstream once at that point.** Several cleanup paths
   existed because Strawberry leaves entered hooks suspended when a later extension's setup
   fails. One subclass, [`extensions/operation_state.py::_OperationScope`][ext-operation-state],
   closes that gap and every path around it was deleted; the teardown defect went with them
   (`e2a649c39`).
3. **The runtime often already holds the answer.** Signals, ContextVars and metaclasses that only
   carry a fact forward are a tell. A `pre_save` / `post_save` recorder around every write named
   the row that failed; the caught exception's traceback already passed through
   `Model.save_base`, which holds it
   ([`utils/write_values.py::refused_save`][utils-write-values], `24cf2b61b`).
4. **Try to prove it wrong before building it.** An independent reader whose only job is to break
   the claim is the step that made estimates true and stopped the worst changes. It caught a list
   field that would have answered `[]` with every row, a decorated `__call__` that would have
   crashed at schema build, and a safeguard that traded leaked rows for lost ones. The agent that
   found something is the worst judge of it.
5. **Attack the word "harmless".** Defects sat behind what a claim called harmless, unreachable or
   none. "`has_changed` compares text" was the difference that skipped a filter and returned every
   row; the same fault was already live for GlobalID lists and was fixed in the landing
   (`62982b5b0`).
6. **Comparing with upstream exposes our own defects.** Replacing a copy forces the question "on
   which inputs do the two differ?", and sometimes the wrong side is ours. A hand-written
   window-filter walk held against Django's `contains_over_clause` uncovered nested connections
   serving rows their manager hides (`cda6a4e63`); disproving another replacement uncovered wrong
   rows from a nested `OuterRef` on the unchanged package (`6f15d41ea`).
7. **A fix is attacked from both sides before it lands.** Both fixes to which rows or requests are
   served were wrong the first time: refusing window-filtered lists broke a project's own
   prefetched rows (`3360aa5f2`), and narrowing the plan comparison cost a page its batch, 26
   statements for 15 (`40b58f032`). One checker asks "does it still refuse too little?", then "does
   it refuse too much?", old against new, on every revision.
8. **A find dies on behaviour, not on arithmetic.** Findings that landed landed near their
   estimate; the overstatement was findings that died whole. Measure the net on current code,
   safeguards included, before writing: `totalCount` in its own resolver went from 82 lines to 21
   once its deadline and lock stayed, and was dropped.
9. **Read why the code is there: `git log -S<symbol>`.** On our symbol and on the upstream name.
   Much that looks redundant fixes a defect, and some ideas have shipped and been reverted: an
   inherited `totalCount` connection landed in `697da0cdd` and came back out in `322bfc131`.
10. **What a reader did not read is where the next find is.** Every report ends with the files and
    symbols not opened; Worker-0 sends the reader back for them. One recipe withdrew itself on
    that second reading, after naming the wrong row in 12 of 45 cases.
11. **[GOAL.md][goal] "Trust boundary" decides guards.** Application Python is trusted, so a guard
    against a hostile `__iter__` or `__eq__` in project code defends nothing. Whole modules of
    container guards became plain iteration and `sorted(value, key=repr)` (`d75d3f61d`). Look for
    the precedent: an earlier commit that deleted a sibling guard on the same ground.
12. **The rules answer most questions.** "Which of these may I build?" is answered by
    [AGENTS.md][agents] and [GOAL.md][goal]. The maintainer is asked only for what "Grades"
    lists under `RULING`.

### Estimates against landings

| Run stage | Put forward | Landed | Share |
|---|---|---|---|
| By folder, no disproof, everything needing a ruling set aside | 1,094 | 956 | 87% |
| By dependency plus leftovers, no disproof | up to 1,211 | 447 | 37% |
| By folder, disproved before the build | 371 (348 after disproof) | 316 | 85% (91%) |

A further 73 lines landed from the third stage's rulings. The last stage was also mostly folds,
which are easier to size, so the table shows a direction and proves no cause. Its working rule: an
estimate nobody has tried to break is worth half until measured.

## Principles

Bind new code as well as this flow's changes.

1. **Seam order.** Call the public function; else set the option or pass the argument; else
   subclass and override one hook; else hand the dependency a record and take its finished object;
   else read an answer it already computed. Only when no seam exists: a refusal if the shape is
   outside the contract, then an adapted block under its license, then a hand model whose report
   says why nothing above fits ([AGENTS.md][agents] owns this ladder).
2. **Override one hook, never the loop.** A subclass that restates the body it inherits is the copy
   again, now harder to see. The override says what differs and calls `super()` for the rest.
3. **An inherited class brings all its methods.** Before taking a base, list the methods it adds
   and who in the package or the dependency calls each one. The defect is in the one nobody named
   (`has_changed`, above).
4. **Public names only.** A leading underscore, a frame local or an unpublished attribute is a
   private upstream body: `RULING` unless the code already relies on that same name. Landed ones
   carry the audited release range and a test that fails on a release outside it
   ([START.md][start] "Support matrix").
5. **Floor and newest both.** The seam must exist and behave the same at the declared floor of each
   dependency and at the locked version. Executed, never reasoned ([START.md][start]).
6. **Overrides receive what they received.** A documented project override
   (`filter_for_lookup`, `get_queryset`, a custom `NameConverter`, a form class) keeps getting the
   same object. Handing it upstream's version of that object is a behaviour change however equal
   the output looks.
7. **Errors are part of behaviour.** Class, text, `extensions` code, and the moment it is raised. A
   refusal that becomes a raw `TypeError` or arrives at request time instead of schema build is a
   lost error.
8. **A replacement that loses anything is dropped, not patched.** Rebuilding the lost part around
   the seam recreates the code being removed. The one exception is a small safeguard already
   counted in the net.
9. **Clarity can refuse a saving.** Fewer lines through a trick the next reader must decode, or one
   shared helper turned into two inline copies, is no reduction.
10. **Behaviour-preserving = observable behaviour**, as [DRY.md][dry]'s principle of that name
    defines it: short-circuit order, exceptions, query and transaction effects, cancellation, and
    when actor, time and state are read.

Measurement: first, rules the package no longer implements; second, net package `.py` lines from
`git show --numstat`, docstrings and safeguards included. Moving text and trimming comments are not
findings.

## Shapes of the move

The replacements that worked, by shape. A reader who knows the shapes recognises the next one.

| Shape | Ours | The seam that took it over | Why behaviour held |
|---|---|---|---|
| **Subclass, override one hook** | operation-scope wrapper and three close paths | Strawberry's `OperationContextManager`, `__enter__` / `__aenter__` (`e2a649c39`) | our bindings are the first hook, so they come off last; the setup error is still the one reported |
| | a schema wrapper around every socket result | Strawberry's `send_message`, `send_data_message`, `run_operation`, `handle_async_results` (`3cb712f10`) | a release lacking any of the four is refused when the class is built |
| | a list form field written by hand | Django's `MultipleChoiceField` with `to_python`, `validate`, `has_changed` ([`filters/base.py::_GlobalIDMultipleChoiceField`][filters-base], `62982b5b0`) | members stay as sent; a sent `[]` is a change |
| **Hand over input, take finished objects** | cursor loop, converters, `from_db` | `RawQuerySet(sql, model=..., translations=..., using=...)` ([`optimizer/lateral_fetch.py`][lateral-fetch], `e20552e2b`) | children whose fields share a column keep the other path; `translations` maps cut names |
| **Read the answer, stop recording it** | a signal recorder around each save | the `Model.save_base` frame on the caught exception ([`utils/write_values.py::refused_save`][utils-write-values], `24cf2b61b`) | compared on floor and newest Django; the docstring states what it cannot tell apart |
| | a walk over a `WHERE` tree | `WhereNode.contains_over_clause` ([`optimizer/nested_planner.py::_window_base_queryset`][nested-planner], `cda6a4e63`) | Django's own compiler decides by the same property |
| **Let upstream's equality compare** | a normalized signature of window predicates | Django expression equality (`e20552e2b`) | the guarantee the signature gave was read from its commit and probed |
| | a hand-written document-key LRU | `functools.lru_cache` on graphql-core nodes, which compare by value (`e2a649c39`) | the nodes are the key |
| **Delete what a lower layer refuses** | a `pre_save` receiver against cross-alias saves | our own statement guard already refuses the first statement (`6f52334b8`) | a live test pins the refusal and that nothing was written; the error text became the guard's, and the commit says so |
| **Trust project code** | container and iterator guards | Python's protocol, `sorted(key=repr)` (`d75d3f61d`) | the guarded shape is outside the contract |
| **Fold** (ours) | resolver-entry factory, its protocol and a dispatcher | one dotted path read with Django's `import_string` (`9e46bd067`) | each write flavor names its own entry |

## Finding a candidate

### Two directions

Same package, two readings; each finds what the other cannot.

- **By area** (default, first): one reader owns a set of files and reads all of them, then opens
  the dependency modules those files touch. Produces the volume. Every package file has exactly one
  reader; a file as large as `filters/sets.py` is an area alone.
- **By dependency**: one reader owns one dependency's module list and asks of each public seam
  "where do we do this ourselves?". Finds the seams no file of ours hints at: socket hooks,
  `PathInfo`, a form-class prefix defect. Run it when a dependency was upgraded, a floor was
  raised, or the by-area pass is done and `scope:` still holds.

### Tells of a real find

- Our loop has the same steps in the same order as an upstream loop.
- Several of our cleanup or fallback paths exist for one upstream gap.
- A signal, ContextVar, metaclass or registry only carries a fact the runtime already holds.
- We normalize, hash or fingerprint objects that upstream compares by value.
- We subclass an upstream class and replace most of its body.
- We walk an upstream tree looking for a property the node publishes.
- A table of ours restates an upstream mapping, and nothing of ours varies in it.
- A guard defends against application Python, and a sibling guard is already gone.

### Tells of one that dies

Check these first; each has killed a finding that looked proven.

- **Shipped and reverted.** `git log -S` on both names.
- **Upstream keeps per-request state on a shared instance.** Strawberry's `MaskErrors` agreed in
  every single-request comparison; with one shared instance, one operation made another send its
  raw error.
- **Upstream mutates what it is given.** Letting Django resolve a `FilteredRelation` condition
  matched on every refusal and then returned wrong rows in 72 of 200 random data sets: it rewrote
  the source queryset. Compare the input before and after.
- **Upstream's table varies.** `LOOKUP_NAME_MAP` read from `get_lookups()` changes with the
  database and with what a project registered.
- **Upstream matches by another rule**: by inheritance where ours is exact, by text where ours is by
  value, by first match where ours is by last.
- **The key gets coarser.** `make_hashable` makes `{"a": 1}` and `[["a", 1]]` equal inside a
  container, so two requests share one plan. A known collision is a refutation; a probe that found
  no harm does not clear it.
- **The proof covers only generated shapes.** A registry that "refused none" of the shapes probed
  returned other rows for a mixin placed behind `FilterSet`.
- **It wraps a wrapper.** Under the floor, and most of it docstring.

### Floor

A `SAFE` finding is worth at least 8 net package lines, counted on the written replacement. Below
that it is one `Drop` line, unless it removes a defect. An honest short or empty list is a good
result; a padded one costs the next reader.

## The finding record

Every candidate that reaches Worker-0, whatever its grade:

- **Ours** — `path::QualifiedName` for every site; what the code decides; who calls it.
- **Why it exists** — the commit that added it and what that commit says it fixes; the spec
  Decision, glossary line or test that pins it.
- **Theirs** — the dependency, `module.QualifiedName`, public or private, the body read at the
  floor and at the locked version.
- **Replacement** — the new code written out in full. This is how the net is measured; a
  description is not a replacement.
- **Safeguards kept** — each part upstream does not do, with the contract that needs it.
- **Net** — lines removed minus added in package `.py`: imports, safeguards, docstrings.
- **Differences** — every input for which old and new differ, or `none` with the probe that says
  so and what it covered.
- **Media** — tests that change and how; every spec, README, glossary and docstring sentence that
  becomes false.
- **Grade** — below. A `RULING` carries the one question the maintainer must answer.
- **Freshness** — `git hash-object` of each file read; a changed fingerprint reopens the record.

Each report closes with `Dropped` (one line each: the idea, the difference that killed it) and
`Not read` (assigned files, upstream modules or versions not opened).

### Grades

| Grade | Test | Next |
|---|---|---|
| `SAFE` | no difference on any documented spelling; no lost error class or text; no extra query; no measurable slowdown on a per-request, per-row or per-resolver path; no new suppression; public names; at or over the floor | disproof |
| `RULING` | any of: touches a written contract (spec Decision, glossary, README); undoes the deliberate behaviour of a named commit; takes away something that works today, documented or not; trades speed; needs a suppression, a private name or a new dependency | disproof, then the plan's `## Rulings`; built only on the maintainer's word |
| `FOLD` | our own duplicates; [DRY.md][dry]'s change challenge gives > 1 definition | disproof; built here only when it shares a file with a surviving finding, else routed to DRY |
| `DEFECT` | the package is wrong on unchanged code | "Defects" |
| `DROP` | anything else | `## Dropped` with its reason and trigger |

A difference reachable only through a private attribute, a hand-built internal or an undocumented
class shape may still be `SAFE`: it is disclosed in the record and in the commit message, never
left out.

## Disproof

Before any edit. The disprover gets the record, not the finder's conversation, and is told someone
else claims the change is harmless. `RULING` candidates are disproved too, before the maintainer
is asked: an approved ruling nobody had attacked failed at the build.

Questions, in this order:

1. Which input gives different rows, or skips a filter or a check? Compare with ground truth
   computed apart from both versions, not only old with new.
2. What does the claim call none, harmless or unreachable? Start there.
3. Which methods does the new base class add, and who calls them?
4. Does the replacement run project code the old code did not (a descriptor's `__get__`, an
   iterator, a manager, `model()`), run it earlier, or skip an override?
5. For anything that keys a cache or a comparison: build two requests the old key separates and
   the new one does not.
6. Does each safeguard fix its case? Run the case.
7. Error class, text, translation and moment; query count; time per request and per row; async,
   cancellation, thread.
8. The same at the floor versions, and on PostgreSQL where SQL, types or adaptation are touched.
9. Would typing, ruff, the suppression ledgers, vulture and the citation gate pass?
10. Recount on the real text. Is it code or prose that shrinks? Is the result as clear?

Verdict per record: `CONFIRMED`; `CONFIRMED WITH CHANGES` with the exact changed code; `REFUTED`
with the input or the rule. Then the corrected net, every test that must change, every sentence that
becomes false, and the test rows worth adding for a behaviour nothing pins.

### Probe matrix

Shapes that kept breaking candidates and exposing defects. Discharge every row on every record: a
probe, or one line saying why the code cannot meet the shape. A probe is old against new, in
memory, reuses its inputs, and checks they were not changed.

| Axis | Shapes |
|---|---|
| Values | omitted, `null`, sent `[]`, a non-list where a list is expected, a wrong scalar type, a translated string |
| Forms | custom `Meta.form`, `empty_permitted`, a prefix, an overridden `form` property, a custom widget |
| Managers | a default manager that filters, windows, unions or slices; a target `get_queryset`; ground truth beside it |
| Parents | one parent and several; many-to-many; empty; multi-table inheritance, a proxy, a target with no `DjangoType` |
| Modes | optimizer on and off; sync and async; strictness off, `"warn"`, `"raise"` |
| Caches | several operations in every order on one cache and on a cold one; one shared extension instance |
| Queries | nested subqueries and `OuterRef`; one alias used twice; the source queryset unchanged afterwards |
| Project overrides | a mixin before and behind our base class; a consumer field with arguments named `first` or `filter`; a consumer `Prefetch` with a nested selection; a class-based decorator |
| Failure | an exception in the middle of a hook chain, in teardown, on another thread; cancellation |
| Declarations | diamond inheritance, aliased or quoted annotations, unusual enum members and dictionary keys |
| Backends | SQLite, PostgreSQL, two aliases; floor and locked versions |

## Defects

Comparison finds them; see "Breakthroughs". A line reduction and a repair must not hide each other.

- Reproduce on unchanged code first, by someone other than the finder.
- The finder and the builder report what they meet outside their item and leave it alone.
- A replacement that would change behaviour is dropped. The defect becomes its own item with its
  files reserved, its own `fix(...)` commit and its own line count, which may be positive.
- A defect the replacement itself removes lands with it only when the two cannot be separated; the
  commit message then says `Fixes ...` in its own paragraph with what a client saw.
- [AGENTS.md][agents]' defect rule applies: the contract row broken, a feasible project shape, the
  input that reaches it. A contract nobody can cite is a `RULING`.
- The permanent test fails on the unchanged package. A regression test that passes there is
  reshaped until it fails; the first one written for `40b58f032` passed.
- Every defect fix takes the two-sided check of "Cycle" stage 5, repeated on each revision.
- A client-reachable isolation or authorization defect takes the [SECURITY.md][security] path
  before its reproducer lands in any tracked file.
- A diagnosis is a claim. A timeout blamed on a slow machine turned out to be a worker frozen for
  seconds at a time; only measuring the wait (1 to 5 ms) and simulating the freeze separated the
  two.

## Roles

Fresh context per dispatch. The finder never disproves, the disprover never builds, the builder
never checks. This doc is canonical for all of them.

- **Worker-0, coordinator.** Owns the plan, the areas, the briefs, dispatch, grading disputes by
  rule, every gate, the run's branch, every merge into it and catch-up with main, and the drop list.
  Reads each report against the code before acting on it. Never finds, disproves, builds or
  approves.
- **Worker-1, reader.** One per area or dependency. Read-only. Reads every assigned file whole and
  every upstream body it cites; writes finding records.
- **Worker-2, disprover and checker.** Read-only on production code. Stage 2 breaks records; stage
  5, always a fresh one, breaks what was built.
- **Worker-3, builder.** One per group of records that share files. Implements the disprover's
  version, not the finder's, with tests and spec text in the same change.

Read-only stages run side by side; builders run side by side only on disjoint files. The
maintainer's standing limit on agents at once overrides both. Effort comes from the agent type's
frontmatter ([AGENTS.md][agents]). Workers return reports as text; Worker-0 persists each on
arrival. A report is a lead until its claim is seen in the code: the ones Worker-0 caught by reading
the diff include an enum rule that would have renamed published values and two client-visible
effects a builder had mentioned only in passing.

### What a brief carries

One shared brief file per stage under `<root>`, plus a dispatch naming the item. A brief a worker
has to guess around produces findings that die at the build. Every one states:

- read [AGENTS.md][agents], [START.md][start], [GOAL.md][goal], this doc; they override the brief;
- the assigned files, and which are held by another session;
- the dependency modules to open and the floor versions, read from `pyproject.toml`;
- the plan's `## Dropped` and "Already dropped" below, as things not to propose again;
- the record's fields, the grades, the floor of lines, and that an empty list is a good result;
- `NEVER edit tracked files or run pytest in the shared checkout`; its own scratch folder; delete
  only files it created; start no agents;
- never a gate, basedpyright, a merge or a commit: those are Worker-0's;
- for a builder: its copy name, its file list, "a file outside the list needs a change: stop and
  say so", and "build it or drop it and say why" for each record;
- a "settle, do not assume" list: each open doubt from the disproof as a question to answer by
  running something. Both drops of one builder came from that list.

## Cycle

### Plan

One plan per release, `docs/ioc/ioc-<release>.md` (`0.0.16` → `ioc-0_0_16.md`, release from the
package `__version__`), written by Worker-0 in its records copy. Exists → resume under
`## Run <release> <date>-<n>`, never replace; nobody erases prior lines. Sections:

- `Status: in-progress | complete | partial (<scope>)`, `Mode:`, `Run:`, `Scope:`;
- `## Baseline`: the main commit the branch starts at, package lines from
  `scripts/check_package_line_count.py`, and one `Drift:` line per catch-up with main;
- `## Areas`: every package `.py` from `git ls-files`, each in exactly one area, with its reader's
  status and `Not read` list; a file held by another session is marked `HELD`;
- `## Findings`: one row per record: grade, claimed net, verdict, corrected net, merged net, commit;
- `## Rulings`: the question, the net, the difference, the maintainer's answer;
- `## Defects`, `## Dropped`, `## Merged` (path, record, save pin and commit), `## Outcomes`.

Before the first dispatch: main's CI is read ([START.md][start] "Session rules you will forget"),
and the open sessions, `work.py list` and any running DRY, REVIEW or HUNT plan are checked for the
files and questions they already hold. A ruling another flow is asking about is not asked twice.

### Copies and scratch

[START.md][start] "The run's own branch" and "Copies in the agentflows" are the procedure. The run
works on its own branch and never lands on main; the maintainer decides what happens to the finished
branch. This flow's names:

- **Records copy** `build-<release id>-ioc`, on the branch `run/build-<release id>-ioc`: the plan,
  the records and every merged group. `<root>` = `<shared root>/.work/evidence/build-<release
  id>-ioc/`, with one folder per worker for briefs, probes and reports. Briefs live there, never in
  a temporary folder a restart empties.
- **Probes** run in the records copy, whose package is main's as of the last catch-up plus the
  merged groups, never edited there: `uv run python scripts/work.py run build-<release id>-ioc --
  python <root>/<role>/probe.py`. They write no tracked file and never touch
  `examples/fakeshop/db.sqlite3`. This flow has no `workspace.py` pool.
- **Build copy** `fix-ioc-<slug>`, one per builder; **check copy** `fix-ioc-<slug>-verify`, then
  `-r2`, made from the builder's save pin. `work.py check-name` accepts a slug of at most 9
  characters here once `-verify` is added.

The entry command authorizes targeted pytest runs, in every database mode the change reaches,
through `work.py run` in those copies. The full suite, the coverage gate and the version matrix run
only in GitHub Actions on the maintainer's push. "Targeted" means the tests that exercise the
changed code, never a folder because it is near.

### Stages

1. **Read.** One Worker-1 per area. Worker-0 checks each report: every assigned file read or listed
   under `Not read` (sent back once for those), a replacement written out, a history check, a floor
   check. Findings that overlap are merged into the record with the wider reach.
2. **Disprove.** Fresh Worker-2s, grouped by subsystem, on every `SAFE`, `RULING` and `FOLD`
   record. `REFUTED` → `## Dropped`. `CONFIRMED WITH CHANGES` → the changed code replaces the
   finder's in the record.
3. **Group.** Survivors that share a file form one build group; groups are disjoint. A change that
   only PostgreSQL can prove gets a save of its own, so an unproven part never holds a proven one.
4. **Build.** One Worker-3 per group, in its copy: the test for any unpinned behaviour first, run
   green on the old code (red for a defect); the change; old against new on the probe matrix rows
   the disproof named; the spec, README and docstring sentences it falsifies; ruff, trailing
   commas, citations, source rules, dead code; `work.py save`. It reports the measured net per
   record. A record whose real net falls under the floor, or whose code reads worse, is reverted
   and dropped with its reason.
5. **Check.** A fresh Worker-2 on the item diff, from the save pin, in its check copy: the change
   reversed must fail the tests that claim to pin it (`scripts/prove_failability.py`); then it
   attacks from two sides, too narrow and too wide. A gap returns to the same builder; each
   revision is checked again. Two failed re-passes → dropped, or `RULING` when it repairs a defect.
   Mandatory for a defect, a change to which rows or requests are served, a cache key, a permission
   or a transaction. For the rest Worker-0 reads the whole diff against the record instead.
6. **Merge.** Worker-0, one group at a time, into the run's branch: `work.py gate`, its stamp equal
   to the save, then the merge as [START.md][start] gives it. Each command's own exit code is read
   before the next runs; a chain once hid a failed gate. The branch moved since the group's copy
   started → the combination is tested. The branch catches up with main before each stage 4 and
   before closeout. The commit message says what the dependency now does and every client-visible
   difference; no flow vocabulary.
7. **Record.** The measured net, the commit and the drops go to the plan at once, and the plan is
   committed to the branch. Copies are removed as [START.md][start] gives.

`pause-after-each-item` reports and waits after stage 7 of each group.

### When to stop

The easy lines go first, and the yield turns from dependency calls to folds: three passes over this
package landed 956, 447 and 389 lines, and in the third only about 100 of 354 claimed lines were a
dependency taking something over.

- A run is complete when every area in scope has been read and every surviving record is merged,
  dropped, or waiting under `## Rulings`.
- A further pass over the same code is started only when the last one's surviving dependency lines
  exceeded its folds. Otherwise the folds go to DRY and the run ends.
- Code already passed is reopened by a trigger: a dependency upgrade or a raised floor, a new
  dependency, a file whose fingerprint changed, a dropped idea whose recorded reason no longer
  holds.
- A completion condition is something the run can reach. "The full suite passes" needs a push only
  the maintainer makes, so it is reported as unverified, never awaited.

### Closeout

Worker-0 reconciles `## Areas` with the current inventory, reruns
`scripts/check_package_line_count.py`, and fills `## Outcomes`: net lines per commit from `git show
--numstat`, dependency lines and folds apart; claimed, corrected and merged totals; defects fixed,
each with its test; rulings owed; what no local run covered (floor versions, PostgreSQL, the full
suite). Every drop worth keeping past the release is added to "Already dropped" in the same change.
Then `Status:`, the plan committed, and the branch handed to the maintainer ([START.md][start] "The
run's own branch", Finish); the records themselves are not committed. The report is the branch, the
result, what is unverified and what waits on the maintainer.

## Already dropped

Built or probed, then rejected for the difference named. Not proposed again unless the trigger
"the recorded reason no longer holds" is met. Grouped by area; ours → theirs: what is lost.

### Optimizer and connections

- Plan-cache key → `django.utils.hashable.make_hashable`: unequal containers collide.
- `totalCount` counted by its own resolver: 21 lines, slow pages refused past the deadline, a count
  that can outlive the response.
- `FilteredRelation` conditions → resolved on a throwaway query: rewrites the source queryset.
- `_walk_cache_relevant_vars` → graphql-core `Visitor`: about 7 times slower.
- Reachable types → graphql-core's type set: false warnings.
- One window predicate shared by the lateral and single-parent paths; page rows → sliced
  `Prefetch`; `_document_fields` → graphql-core's subfield collection; `_stamp` →
  `TypeInfoVisitor`; `_read_tables` → `_gen_cols`; `deterministic_order` → `totally_ordered`;
  keyset cursors → `django.core.signing` (publishes the values).
- Relay id → Strawberry's `_id_attr`: loses the documented `finalize_django_types()` error.
- `_plan_cache` → `functools.lru_cache`: cannot skip a plan that must not be cached.
- `_IndexedList` → a plain `list` or `dict`: spec-055's Non-goals leave this hot path alone.

### Filters, orders and sets

- `GeneratedField` filters → django-filter's `filter_for_field` on the output column: lookups
  registered on the `output_field` instance are lost, refusals change, a `filter_for_lookup`
  override receives another field. Ten tests fail.
- `LOOKUP_NAME_MAP` → `get_lookups()`: varies with database and project.
- `RangeField` / `ListFilter` constructors, `_encode_global_id_input`: other rows, lost keywords.
- `_ElementField` → `SimpleArrayField`: needs the PostgreSQL driver.
- `_RangeWidget` → django-filter's: other key names. `_WidgetData` → `MultiValueDict`.
- `ArrayFilterMethod` → `FilterMethod`: skips `[]`. `RelatedFilter.filter` → `ChoiceFilter.filter`.
- `_UnreadChoices` → `CallableChoiceIterator`; `defers_choices` → `normalize_choices`: evaluates
  the choices.
- `resolve_lazy_class` → Strawberry's `LazyType`: other errors, no factory form.
- `expanded_once` → `functools.cache`; `_dispatch_filter_kind` → `singledispatch`: another match
  order; related declarations → Django's metaclasses: own class only.
- `FilterSet.form` → `super().form`; `_leaf_absent` → `value_omitted_from_data`; `add_refusals` →
  `add_error`; `_relation_key_value` → `get_normalized_value`; `_join_path` → `Join.identity`.
- `_replay_active_choice` → `always_filter = True`: a project's `is_noop` runs again on part of a
  selection.
- `_walk_lookup_expr` → `Query.build_lookup`: needs a value, and `IsNull` refuses any but a bool.
- `expand_relation_order` → `SQLCompiler.find_ordering_name`: columns bound to that compiler's
  joins, not order names.
- `widget_entries` → the subwidgets of `get_context`: values already formatted as text.

### Forms, writes and auth

- Form values → `BaseForm._widget_data_value`: a raw `ValidationError` leaves `is_valid()`, and a
  project's override is skipped.
- Model-mutation datetimes → `from_current_timezone`: refuses daylight-saving times stored today.
- `save_new_row` → `force_insert`; `_write_witness` → `force_update`; nested writes →
  `raise_errors_on_nested_writes`; `writable_serializer_fields` → DRF's private property.
- Login → `AuthenticationForm`: strips the username, other messages. `_set_request_actor` →
  `_set_auth_user`: private.
- `_fits_numeric` → `DecimalValidator`; read-only SQL → `sqlparse`: slow; `mro_entry` →
  `ClassLookupDict`; `_names_one_row` → `fields.E311`.
- `build_strawberry_input_class` → `strawberry.tools.create_type`: passes no name, so
  `Field_2Input` becomes `Field2input`. The namespace clear's walk of set subclasses → Django's
  `subclasses()`: calls the class's own `__subclasses__`, which a metaclass can shadow, and yields
  a diamond twice.

### Types and registry

- `SCALAR_MAP` rows answered by inheritance: a project's `CharField` entry would reach email, slug
  and URL columns.
- `_annotation_repr` → `typing`: renames every narrowed serializer input type.
- File subfields by factory: SDL order. `auto` → Strawberry's; choices → `fields.E005`;
  `_order_nodes` → `in_bulk`; `decode_global_id` → `resolve_type`; type names → `NameConverter`.
- `_abstract_members` → graphql-core's `get_possible_types`: no schema exists at finalization.
- `BigInt` → Strawberry's: it has no such scalar. `export_schema` → Strawberry's CLI command: needs
  `typer` and writes another file ending.

### Extensions, transport and utilities

- Error masking → Strawberry's `MaskErrors`: per-request state on a shared instance leaks a raw
  message.
- Socket message loop contained in `run`: a server fault closes 4400, blaming the client. Operation
  completion through `super()`: about 5% slower queries, another resolver order.
- Token limits → graphql-core's limiter; fragment variables → graphql-core's collector: aborts
  within our own limit.
- `_syntax_shape` → `ast.dump`: differs by Python version. `guard_query` → `execute_wrapper`;
  debug capture → `CaptureQueriesContext`; gathering → `TaskGroup`: above the Python floor; async
  CSRF → `csrf_protect`: runs on the event loop.
- Wrapper check → a decorated `__call__` lookup: crashes at schema build.
- `_callable_inspection_target` → `inspect.unwrap`: a sync wrapper around an async function reads
  as async. The private mutation thread → `ThreadSensitiveContext`: a blocked sync caller's thread
  takes precedence over it.
- `m2m_through_link_fields` and `relation_link` → `get_joining_fields()`: the pair flips with the
  direction, so nothing is saved.

<!-- LINK DEFINITIONS -->

<!-- Root -->
[agents]: ../../AGENTS.md
[goal]: ../../GOAL.md
[security]: ../../SECURITY.md
[start]: ../../START.md

<!-- docs/ -->
[dry]: ../dry/DRY.md
[hunt]: ../bug_hunt/HUNT.md
[review]: ../review/REVIEW.md

<!-- docs/SPECS/ -->

<!-- docs/builder/ -->

<!-- django_strawberry_framework/ -->
[ext-operation-state]: ../../django_strawberry_framework/extensions/operation_state.py
[filters-base]: ../../django_strawberry_framework/filters/base.py
[lateral-fetch]: ../../django_strawberry_framework/optimizer/lateral_fetch.py
[nested-planner]: ../../django_strawberry_framework/optimizer/nested_planner.py
[utils-write-values]: ../../django_strawberry_framework/utils/write_values.py

<!-- tests/ -->

<!-- examples/ -->

<!-- scripts/ -->

<!-- .venv/ -->

<!-- External -->

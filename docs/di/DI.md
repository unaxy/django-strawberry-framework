# DI: a collaborator is handed in, never looked up

Dependency injection: a function or class receives the objects it works with from the code that
composes it. It does not build them, look them up, or find them in state someone else left behind.
In this package that means arguments, constructors, class creation and closures. No container, no
framework.

Failure prevented: the reader that finds nothing. A value left in ambient state is there for the
path its author had in mind. Another path reaches the same reader, finds the state empty or holding
someone else's value, and carries on with a fallback. No exception, no failing test, a worse or
wrong answer.

Entry: `Execute docs/di/DI.md (You are Worker-0)`, optionally followed by
`scope: <folders, modules or carriers>` and the mode word `pause-after-each-item`. Worker-0 reads
[AGENTS.md][agents] + [START.md][start] + [GOAL.md][goal] + [IOC.md][ioc], then runs every stage
until the plan says `Status: complete`; a candidate that needs the maintainer is recorded `RULING`
and passed, never a halt. Nothing here self-starts. [AGENTS.md][agents] governs safety, tests,
formatting, commits.

Population: package source under `django_strawberry_framework/`. Tests, examples, specs and docs
are read wherever the trace leads and edited only as the media of a package change.

[IOC.md][ioc] asks whether a rule should be ours at all; [DRY.md][dry] whether a rule of ours has
one owner; this flow whether the code that needs an object is given it. The procedure is IOC's:
roles, briefs, stages, branch and closeout are defined there and only the differences are written
here. Where this doc is silent, IOC.md holds.

## Vocabulary

- **Client**: the code that needs an object. **Collaborator**: the object it needs. **Injector**:
  the code that already holds it and could hand it over. The injector is never the client.
- **Carrier**: what the collaborator travels in when it is not handed over: a ContextVar, a module
  global, a registry, a setting, a name, a class attribute read from far away.
- **Way in**: each path on which the client can be reached: query, mutation, subscription event,
  nested operation, retry, management command, a direct call from a project.
- **Foreign frame**: a frame between injector and client that is not ours (Django, Strawberry,
  graphql-core, django-filter, DRF, project code) and takes no argument of ours.
- **Composition root**: a place where objects are put together. "Composition roots" lists ours.

## Breakthroughs

From the survey this flow is distilled from: 128 files, four readers, two disprovers. Ranked by
what each was worth.

1. **Count the ways in, not only the writers and readers.** The survey's one defect that injection
   itself repairs was a second way in. The optimizer opens its execution frame in
   [`optimizer/extension.py::DjangoOptimizerExtension.on_execute`][opt-extension]; a subscription
   event resolves after that hook has closed it. Every reader below looked right, and the writer
   looked right.
2. **Ask what the reader does when the state is not there.** The event's readers fell back without
   a word: 6 statements where the query takes 2, the configured strategy never called, and
   `strictness="raise"` silent on the extra ones. A quiet fallback on absent ambient state is the
   first thing to look for.
3. **Name the frames between.** All ours: pass it. One foreign with no seam: the carrier is right
   and stays. This one question settled nearly every carrier; of the package's 17 ContextVars, 4
   could go.
4. **Ambient state can be the scar of an order.** Two ContextVars in
   [`filters/sets.py`][filters-sets] carry a table that is still being published to code that runs
   before it is stored. Threading the table through django-filter is impossible; running that code
   after the table is stored removes the need for both.
5. **When work moves, its errors move.** The first draft of that change computed the keys at first
   use. The code that builds them swallows an exception and answers a default, so one database
   error in one request would have dropped a filter for the life of the process. Computed at
   finalize, after publication, it is safe. Laziness is a behaviour change.
6. **Hand over the object, not its name or its key.** A bind that holds a class and stores its
   `__name__`, a caller that holds a definition and passes `definition.origin`: the client then
   looks up what the caller had. Two arguments of which one determines the other are the same
   fault, with a wrong pair made possible.
7. **A registry read is not a fault by itself.** At class creation, finalize or field build it is
   the injector doing its work. Per request, most reads are keyed by a model or an id met on the
   way, and nobody holds the answer. Only a lookup of what the caller already holds is a find.
8. **Patched tests point the wrong way.** Most patches of our module attributes inject a failure or
   count calls and need no way in. The test that showed a missing parameter patched nothing: it
   opened a fake execution frame to choose a strategy.
9. **Import the example project before believing a draft.** A private accessor "only tests use" was
   imported by `examples/fakeshop`, and the draft that deleted it broke the schema's import.
10. **The smallest repair often beats the pure one.** Passing definitions through a whole walk was
    13 lines shorter and broke citations in the specs and on the board; four added lines gave the
    same output on all 192 declarations probed.

### Claims against verdicts

| | Claims | Net lines |
|---|---|---|
| Put forward by the readers as injection | 14 | -284 |
| Confirmed as written | 4 | -80 |
| Confirmed with the code changed | 3 | -89 |
| Need a ruling | 2 | -25 |
| Dropped | 5 | 0 |

One more question, an id decoded by the running schema instead of the primary type, adds lines to a
documented refusal and stays with the maintainer. Two of the three changed drafts would have broken
a project. Three defects that are not injection turned up on the way; asking "which object answers
this, and who chose it?" finds those too.

## Principles

Bind new code as well as this flow's changes.

1. **Ladder.** Use the first that fits:
   1. an argument;
   2. a field on an object that already travels there: the plan, the definition, the operation
      state, the published snapshot;
   3. a value bound at a composition root: a class attribute set at bind, a closure, a `partial`,
      a constructor argument;
   4. a ContextVar or global, only across a foreign frame, with that frame named in the comment.
2. **One object, the richest.** Pass the definition, not the type and the definition, not a name.
3. **As early as the value is fixed, and no earlier.** A setting under the `override_settings`
   contract is read live. A value a failed finalize must keep for its retry outlives the pass.
4. **An ambient value is opened on every way in,** and its absence is an error or a documented
   answer, never a silent second path.
5. **Do not thread.** A parameter carried through layers that do not use it is worse than a named
   carrier. Look for the object already going there.
6. **No machinery.** No container, no new dependency, no public option nobody asked for
   ([GOAL.md][goal] "Non-goals"), no protocol with one implementation.
7. **An attribute is not a ContextVar.** The attribute is shared by every task and thread that holds
   the object; the ContextVar is not. Replacing one by the other needs the two-task probe.
8. **A memo is not a hidden input.** A cache that anyone could recompute from its key stays.

### Composition roots

| Root | Fixes | Example |
|---|---|---|
| Class creation (`DjangoType`, set and mutation metaclasses) | what one declaration says | the type's definition |
| `finalize_django_types()` | relations, set owners, generated inputs and payloads | [`types/finalizer.py::_SidecarBindingSpec`][finalizer], each family hands in its binder |
| Field factories | the target of one field | [`list_field.py::DjangoListField`][list-field], one captured definition |
| `DjangoSchema(...)` | policies, extensions | [`resource_policy.py::resolve_resource_policy`][resource-policy], resolved once, read off the schema |
| Extension and router construction | fetch strategy, consumer class | [`consumers.py::build_revalidating_consumer_class`][consumers], given its base |
| Start of an operation or an event | per-operation state | the runner's operation states |

Patterns to copy: [`filters/form_binding.py::FilterFormAsks`][form-binding] (a form receives its
callbacks and never imports the set), [`sets_mixins.py::expanded_once`][sets-mixins] (a cache guard
that knows neither family), [`mutations/resolvers.py::run_write_pipeline_sync`][mutation-resolvers]
(one order for every write flavor, the steps handed in).

## Shapes of the move

| Shape | Before | After | Watch for |
|---|---|---|---|
| **Field on a travelling object** | the strategy read from the execution frame | on the plan each planner function already takes | an object built by hand without it |
| **Bind the second way in** | an event sees a smaller, separate scope | the event binds the same frame type | overlap on one shared instance; a late task |
| **State on its owner** | a ContextVar with weak owners that readers compare to `self` | the stack on the state itself, restored on exit | two tasks resuming one state |
| **Object for a name** | a bind stores a class name, each request does `getattr` on a module | the bind stores the class | accessors the example project imports |
| **One for a pair** | `(type, definition)` | `definition` | a type variable that needed the type |
| **Set by the later module** | a function-local import breaks a cycle | the later module sets a slot on the earlier class | reloading one module alone; the suppression ledger row goes |
| **Reorder** | code runs before its input is stored | code runs after | when errors surface, how often project overrides run |

## Finding a candidate

Two passes over the same scope. By area alone misses carriers whose two ends lie in different
files; by carrier alone misses pairs and repeated lookups.

- **By area**: one reader per set of files, every package file in exactly one area. For each
  function: what does it reach for that it was not given?
- **By carrier**: one reader lists every ContextVar, module-level mutable, setting reader,
  `registry` read, function-local package import and `import_string` use in scope. For each:
  writers, readers, ways in, frames between, what the reader does when it is empty, who resets it.

Take the lists with an AST walk, not a text search: a search for `registry.` also counts prose, and
a function-local import of an optional dependency is not a cycle.

### Tells of a real find

- A reader has an `or default` / `is None` branch for ambient state that its writer always sets.
- Two carriers hold nearly the same thing for two ways in.
- A ContextVar holds an owner so that readers can check it is theirs.
- A caller passes `x.origin`, `x.name` or `type(x)` and the callee maps it back to `x`.
- A `noqa: PLC0415 - import cycle` between two modules of one family.
- A test opens a scope, stamps an attribute or builds a frame only to choose a value.

### Tells of one that dies

- **The value crosses project code**: `get_queryset`, `filter_for_lookup`, `get_filters`, a form's
  or serializer's `is_valid()`. Its signature is the contract.
- **The snapshot is the defence.** A primary key written before project hooks run, and read after
  them, is not duplication.
- **The object is documented or imported.** Search `examples/`, README and glossary for the name.
- **Self-registration in place of an ordered call.** Import order becomes the order, and the
  contractual one needs a rank, a store and an accessor.
- **The only saving is prose.** Count code apart from docstrings and comments.
- **One finalizer-owned object for several ledgers.** Some are written before finalize exists, some
  are read after it ends, some must survive a failed pass.
- **Splitting a module to lose a local import** that keeps an optional or heavy one unloaded.

## The finding record

IOC.md's record, with these fields in place of `Ours` and `Theirs`:

- **Client, collaborator, injector**: `path::QualifiedName` of each.
- **Carrier**: how it travels now; every writer, reader and reset.
- **Ways in**: each path that reaches the client, and what the carrier holds on it.
- **Frames between**: ours or foreign; for a foreign one, the seams tried (`info.context`,
  `info.schema`, the execution context, a field extension, a bound method, a closure).
- **When absent**: what the client does today.
- **Net**: code, and prose with blank lines, as two numbers.

Every report also lists **Ambient and right**: each carrier in the assigned files that stays, with
the frame it crosses or the contract that needs it. That list is half the value of a run.

### Grades

IOC.md's grades, with one change. `SAFE` needs at least one of: a carrier, its reset or a
function-local import gone; a wrong pair or a missed way in made impossible; 8 net lines of code. A
change that only moves text, or that replaces a plain lookup by something harder to read, is
`DROP`. `DEFECT` keeps IOC.md's rules, and a defect the injection itself repairs lands as `fix(...)`
with its test.

## Disproof

IOC.md's questions and probe matrix, then these, on the written draft loaded in place of the package
modules:

1. Which way in did the finder not list? Start with events, nested operations and retries.
2. Did any work move? For each piece: what can it raise, who catches that, is the answer cached,
   does it read the database, and can it now run on the event loop?
3. What does a hand-built object without the new field do?
4. Who outside the package names what is deleted? Import `config.schema` from `examples/fakeshop`
   and compare the printed schema.
5. Which spec sentence, board citation and suppression ledger row names it?
6. Is there a smaller change with the same effect? Write it and compare outputs.

| Axis | Shapes |
|---|---|
| Operations | query, mutation, subscription; several events; an event that fails, then another; a nested `execute` on the same and on another schema |
| Schemas | `DjangoSchema` and plain `strawberry.Schema`; two schemas over one type set; an old schema kept after `registry.clear()` |
| Sharing | one extension instance for two overlapping operations; two instances on one schema |
| Tasks | sibling awaitables; a task that outlives its operation; resume in a fresh context; close from another; cancellation while held |
| Lifecycle | failed finalize and retry; clear and rebuild under the same name; a set or type used with no schema |
| Threads | a first request from eight threads |
| Declarations | a class inheriting another's bound value; a project subclass of our base |
| Timing | a database error during the moved work, then a healthy request; a setting overridden after the bind |

Ground truth is computed apart from both versions. "Same rows, fewer statements" is two claims.

## Cycle

IOC.md "Cycle", its branch rule included: Worker-0 keeps the run on a branch of its own, merges each
checked group into it, catches it up with main, and hands the finished branch to the maintainer, who
decides. Names: plan `docs/di/di-<release>.md`; records copy `build-<release id>-di`, on the branch
`run/build-<release id>-di`; build copies `fix-di-<slug>` with at most 10 characters of slug, so
that `-verify` fits. `## Areas` gains a second table, `## Carriers`, with one row per carrier: ends,
ways in, verdict. Differences by stage:

1. **Read.** Both passes. The reader of an area gets the carriers that end in its files as questions
   to settle, by name; open questions produced most of the survey's finds.
2. **Disprove.** The disprover gets the reader's draft files and the reader's own list of what was
   not probed.
3. **Group.** Defects first, alone. Two changes to one carrier's module merge in the order that
   leaves the package working after each.
4. **Build.** From the disprover's version, never the reader's draft. The import of the example
   schema is in every builder's checks.
5. **Check.** Mandatory also for anything that moves work between build and request, or replaces a
   ContextVar.

Agents at once, effort, copies, gates, branch: [START.md][start] and the maintainer's standing
limits, as in IOC.md.

### When to stop

A run is complete when every carrier in scope has a verdict and every surviving record is merged,
dropped or waiting under `## Rulings`. The stock is small: a second pass over the same code is
started only by a trigger: a new carrier, a new way in (a transport, an operation kind, a public
entry point), or an upstream release that adds a seam to a foreign frame named below. New carriers
are reviewed when they are written, against "Principles".

### Closeout

As IOC.md, and: "Ambient and right" and "Already dropped" below are brought up to date in the same
change.

## Ambient and right

Settled carriers. Not proposed again unless the frame named here gains a seam.

| Carrier | Frame or contract |
|---|---|
| `_active_budget` | graphql-core and project resolvers; `info.context` is writable by the project |
| `_execution_frames` | graphql-core, between the operation hook and the resolvers |
| `_RUNNER_SCOPES`, `_OPERATION_MODES` | Strawberry's hooks and graphql-core |
| `_operation_carrier` (one per extension) | the same; an id-keyed map in its place was no clearer |
| `_owner`, `_settling` | background work of an earlier field must not count as owned, so per task |
| `_boundary_middleware_request` | Django's `CsrfViewMiddleware` passes no request |
| `_cascade_state` | a project's `get_queryset`, which may replace the queryset and may get `info=None` |
| `_MANAGED_WRITE_ALIAS` | graphql-core's `execute_field`, then Strawberry's resolver wrapper |
| `_WRITE_PIPELINE` | `get_queryset`, and Django's and DRF's `is_valid()` |
| `_reshape_var` | a project's `get_filters()` and its `super()` |
| `_generating_key_var` | django-filter's `filter_for_field`, then a project's `filter_for_lookup` |
| Generated classes as module globals | `strawberry.lazy` resolves by module and name |
| Declaration ledgers (node fields, mutations, auth, helper references) | written while a class body runs; no path to the finalizer |
| `_subsystem_clears` | keeps optional subsystems unloaded |
| `_globalid_setting_snapshot` | a retry after a failed finalize keeps the first value |
| `_published_type_names` | plain `strawberry.Schema` is supported, so it cannot live on `DjangoSchema` |
| Live setting reads | the `override_settings` contract |

One finalized type set per process is a written limit ([GLOSSARY.md][glossary]). A registry per
schema is a `RULING`, never a finding.

## Already dropped

- One ContextVar per extension instance -> a map on the runner's scope: 2 lines of code saved,
  harder to read.
- `_make_relation_resolver` taking the definition, alone: no net lines, 18 test calls. Fine as part
  of a change that touches it anyway.
- `WriteAliasContext.authorized_pk` -> read from the instance: a project that keeps the instance can
  move its key first, and the serializer hook then receives the wrong one.
- Serializer visibility scoping given its specs: the two lists cannot differ in what it reads; 12
  test calls for 6 lines of code.
- The finalizer's binds as one table of dotted names: only comments saved, and a rename is no longer
  caught by the type checker.
- Subsystems registering their own bind step: "Tells of one that dies".
- One object for all generated-input ledgers: the same.
- Database connections or clocks as parameters because a test patches them.
- The form's field basis stored at bind: lines added, no measurable time saved.
- Resolved `HIDE_FLAT_FILTERS` passed through generation: under a millisecond per schema build.

<!-- LINK DEFINITIONS -->

<!-- Root -->
[agents]: ../../AGENTS.md
[goal]: ../../GOAL.md
[start]: ../../START.md

<!-- docs/ -->
[dry]: ../dry/DRY.md
[glossary]: ../GLOSSARY.md
[ioc]: ../ioc/IOC.md

<!-- docs/SPECS/ -->

<!-- docs/builder/ -->

<!-- django_strawberry_framework/ -->
[consumers]: ../../django_strawberry_framework/consumers.py
[filters-sets]: ../../django_strawberry_framework/filters/sets.py
[finalizer]: ../../django_strawberry_framework/types/finalizer.py
[form-binding]: ../../django_strawberry_framework/filters/form_binding.py
[list-field]: ../../django_strawberry_framework/list_field.py
[mutation-resolvers]: ../../django_strawberry_framework/mutations/resolvers.py
[opt-extension]: ../../django_strawberry_framework/optimizer/extension.py
[resource-policy]: ../../django_strawberry_framework/resource_policy.py
[sets-mixins]: ../../django_strawberry_framework/sets_mixins.py

<!-- tests/ -->

<!-- examples/ -->

<!-- scripts/ -->

<!-- .venv/ -->

<!-- External -->

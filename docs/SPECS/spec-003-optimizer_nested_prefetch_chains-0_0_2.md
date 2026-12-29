# Spec: Optimizer O4 — Nested Prefetch Chains

Deliberation for this spec lives in its companion [rationale file][spec-003-rationale]: why each recursion branch is shaped as it is, why the `Prefetch` lookup uses the instance accessor, why visibility runs through a shared boundary, and why the resolver key is one shared implementation. Read the spec for what holds; read that file for why it holds.

## Problem statement
`docs/SPECS/spec-002-optimizer-0_0_2.md` rebuilds the optimizer around a root-gated selection-tree walk. O1, O2, O3, O5, and O6 make that walk effective for depth-1 relation selections; by itself it plans the relation it is looking at and stops there. O4 is the slice that plans nested relation paths, so a query like `{ allCategories { items { entries { value } } } }` is optimized at the root instead of falling back to per-row lazy loads at the second relation level.

The walk carries a Django lookup `prefix` so a nested plan entry can name its path from the root. O4's change is to recurse into a relation's own child selections instead of collecting only their scalar leaves, and to emit depth > 1 relation chains out of that recursion.

## End-goal context
`docs/SPECS/spec-004-optimizer_beyond-0_0_3.md` treats O4 as the last foundation slice. B1 plan caching, B7 field metadata, B3 strictness, B4 optimizer hints, B5 context stashing, B2 [FK-id elision][glossary-fk-id-elision], and B6 [schema audit][glossary-schema-audit] all build on the optimizer's planning surface — the `OptimizationPlan` the walk produces, the planning type's field metadata the walk plans against, or both — so O4 extends the planner without breaking these contracts:

- Cached plans must remain reusable; request-dependent nested `Prefetch` querysets must set `plan.cacheable = False`.
- The planning type's field map (B7) is re-resolved at every recursion level — the walk opens each entry by resolving the field map for the model it is descending into, so a nested branch plans against its own target's metadata. Recursion must preserve that property rather than carrying the root's map down.
- [`Meta.optimizer_hints`][glossary-metaoptimizer-hints] (B4) must apply at nested levels, not only root fields.
- `get_queryset` downgrades (O6) must compose with nested child plans.
- B2 FK-id elisions and B3 strictness sentinels must use walker-produced branch-sensitive resolver keys, because nested paths make a bare field name ambiguous; Django lookup paths are only for debugging/B8 (see "Lookup paths vs resolver sentinel keys" below).
- B8 [queryset diffing][glossary-queryset-diffing] normalizes `select_related` paths and `Prefetch.prefetch_to` paths, so O4 must preserve stable lookup identities.

## Plan shape
`OptimizationPlan` carries the directives one queryset needs. The bags O4 owns are:

- `select_related`: single-valued relation paths for `QuerySet.select_related`.
- `prefetch_related`: strings or `Prefetch` objects for `QuerySet.prefetch_related`.
- `only_fields`: scalar paths for `QuerySet.only`, relative to the queryset this plan applies to — not to the root — so a child plan's paths are queryset-local.
- `fk_id_elisions`: branch-sensitive resolver keys whose selected target primary key can be served from the source row. Bare relation paths are not sufficient (see "Resolver sentinel keys" below).
- `planned_resolver_keys`: the resolver keys B3 strictness may treat as covered by this plan.
- `cacheable`: whether the plan can be stored in the extension [plan cache][glossary-plan-cache].

The plan carries further fields that later slices added, among them per-path resolver-key ledgers for B8 reconciliation, which belong to `docs/SPECS/spec-033-connection_optimizer-0_0_9.md` and are not restated here, the paths of hinted lookups that continue below their relation (`optimizer/plans.py::OptimizationPlan.hinted_below`, `docs/SPECS/spec-004-optimizer_beyond-0_0_3.md` B4), and the frozen membership sets computed when the plan is finalized at handoff (`optimizer/plans.py::OptimizationPlan.finalize`). `docs/SPECS/spec-004-optimizer_beyond-0_0_3.md` (B8) owns that finalize discipline; the enforcement and the fields are named here by symbol only.

Planning starts from the root selection set with an empty Django lookup prefix and with the runtime response path of the root field being planned — `("allEntries",)` for a query rooted at `allEntries`, and empty only for a caller that supplies no `info` at all. Every nested walk extends both. A nested walk on the same query extends the Django prefix (`item__category`); a walk across a prefetch boundary resets it (see "Prefetch-boundary recursion" below). The root runtime path is the root field's own response key because the resolver side reconstructs the same path from `info.path`, which includes the field it is resolving: a walker that started from an empty path would key every elision one segment short of what the resolver asks for, and no elision would ever match.

`OptimizationPlan.prefetch_related` accepts `Prefetch` objects. O4 emits nested `Prefetch` objects whenever a child queryset needs its own optimization (custom `get_queryset`, child `only_fields`, child FK-id elisions, or further nested branches). Plain string lookups remain valid only when the child branch carries no per-queryset state.

## Desired behavior
Each query count and plan shape below assumes no type on the chain overrides `get_queryset`. A single-valued link to a type that does is downgraded by O6 and leaves the `select_related` chain for a `Prefetch` of its own, so both the shape and the count change for it. What the downgrade does not change is O4's dispatch: the relation is planned by the same recursion whichever of the two branches it takes.

Depth-2 many-side chain:

- GraphQL: `{ allCategories { items { entries { value } } } }`
- Root queryset: `Category.objects...`
- SQL target: 3 queries total with optimizer enabled — categories, prefetched items, prefetched entries.
- Plan shape: root prefetch covers the full `items__entries` path, expressed as `Prefetch("items", queryset=Item.objects.prefetch_related(Prefetch("entries", queryset=Entry.objects.only("value", "item_id"))))` for the query shown. If scalar fields on `items` are also selected, those fields and the outer connector (`category_id`) belong to the `Item` child queryset, not the root `Category` queryset.

Depth-2 single-valued chain:

- GraphQL: `{ allEntries { item { category { name } } } }`
- Root queryset: `Entry.objects...`
- SQL target: 1 query total with optimizer enabled via `select_related("item__category")`.
- Plan shape: root `select_related` includes the nested path and `only_fields` includes the FK columns and selected scalar columns needed to hydrate the joined rows: `["item_id", "item__category_id", "item__category__name"]`.

Mixed chain:

- GraphQL: `{ allCategories { items { category { id } entries { property { name } } } } }`
- The prefetch branch must optimize the `Item` queryset internally:
  - `items.category` is a forward FK on `Item` and the only target selection is `id`, so the **child** plan should record an FK-id elision on `category` (resolved against `Item.category_id` without a JOIN).
  - `items.entries` is a reverse FK; the child plan emits a nested `Prefetch("entries", queryset=...)` whose inner plan select-relates `property`.
- Net result: 1 query for `Category`, 1 prefetch for `items` (no `category` JOIN), 1 prefetch for `entries` with `property` joined in. Three queries.

This example exercises the contract that nested branches inherit the same dispatch logic the root walker uses, including B2.

## Implementation design
O4 splits recursion into two cases, reached from one selection-walk entry point: the dispatch decision lives in the relation branch, and both the cardinality verdict and the two hint overrides below route through it, so a relation is planned the same way however it was decided. A nested Relay connection selection is a third case and is not O4's: it is recognized before the relation branch and planned by `docs/SPECS/spec-033-connection_optimizer-0_0_9.md`.

### Same-query recursion for single-valued paths
Forward FK and forward OneToOne relations that remain `select_related` stay in the root query. Recursing through these paths keeps using the Django lookup `prefix`:

- Add the source FK column to `only_fields` using the current prefix.
- Apply the FK-id elision check at this level; B2 short-circuits before recursion. The FK-column append above must stay **ahead** of this short-circuit: an elided branch returns without planning a join, and the resolver that serves it reads the source row's FK column, so appending the column after the short-circuit would leave it unprojected and silently reintroduce the N+1 the elision exists to remove. The order is pinned by assertion, not by statement position alone: the same document run at two parent cardinalities issues an equal, absolute query count, and only that count distinguishes an elided read from a per-row lazy load — the wire result is identical either way.
- Add the selected relation path to `select_related`.
- Recurse into the related model with the prefix extended by that path. The recursive call handles scalars and nested relations together — a scalar-only collection step at this position drops every nested relation silently.

This is the path that makes `entry > item > category` collapse into one SQL query.

### Prefetch-boundary recursion for many-side and downgraded paths
Reverse FK, M2M, O6-downgraded single-valued relations and the reverse OneToOnes Django's JOIN misreads (`docs/SPECS/spec-002-optimizer-0_0_2.md`) cross a queryset boundary. Child scalar [`only()`][glossary-only-projection] paths must not be pushed into the root queryset. Instead:

- Add the source row's link columns to the **parent** plan's `only_fields` using the current prefix, exactly as the same-query branch does. They are the relation's `optimizer/field_meta.py::FieldMeta.source_link_attnames`, read from its link (`utils/relations.py::relation_link`), never from its `attname`: for a forward FK / OneToOne / `ForeignObject`, its own carrier columns on the source row (`link_carrier_attnames`: `category_id`, every `from_fields` column of a `ForeignObject`, whose `attname` is the relation name), and likewise the `object_id` carrier of the reverse `GenericRel` a `GenericRelation`'s `related_query_name` makes visible on the generic-key model, and a `GenericForeignKey`'s content-type key and object-id columns (which it carries as names, `ct_field` / `fk_field`, not as a link); for every other relation (a reverse FK / reverse OneToOne, an M2M in either direction through its through table's source-side FK, a `GenericRelation`), the source columns its link targets that are not part of the source's primary key (`source_target_attnames`: a `ForeignKey(to_field=...)` target, a `ForeignObject`'s `to_fields`, a through FK's `to_field`, the key of a parent a multi-table child reaches through a parent link that is no key of the model holding it, on that child and on its own children). A link onto the source pk appends nothing: every projection already loads the pk. The append is load-bearing whenever Django matches the prefetched rows by reading those columns off each parent, so omitting them from the parent projection costs a deferred load per parent row and reintroduces on this branch the N+1 the slice exists to remove: a forward relation that reaches this branch instead of the same-query one, whether downgraded to a `Prefetch` by O6 or forced across by a `force_prefetch` hint, and a relation Django attaches by reading source columns beyond the source row's own key.
- Build a child queryset for the related model the way Django reads the relation (`optimizer/walker.py::_build_child_queryset`): a many-side relation's from that model's own default manager, whose class its related manager subclasses, and a single-valued relation's from every row of the model in that class, as its descriptor loads it. For a target with a `DjangoType`, a default manager that filters by a window function's value plans no prefetch: the per-parent read refuses it (spec-045 Decision 5). When O6 requires the target type's `get_queryset(queryset, info)`, invoke it through the framework's shared visibility boundary rather than calling the hook directly, so sealing, degradation, and the sliced-queryset allowance are decided at one seam instead of per caller; that boundary's own rules are `docs/SPECS/spec-045-visibility_boundary-0_0_14.md`'s and are not restated here.
- The walk decides the traversal kind (`optimizer/walker.py::_walk_selections`) and constructs nothing. Queryset construction belongs to a single child-queryset seam, so a custom `get_queryset` runs exactly once per prefetched relation and the prefetch branch owns applying the child plan.
- Build a child `OptimizationPlan` from the relation's child selections using the related model as the child root and an empty prefix.
- Treat the relation's lookup path as relative to the plan/queryset currently being built. A root plan may legitimately hold a lookup such as `category__properties` after same-query recursion crosses into a later prefetch boundary, but once a child `Prefetch` queryset is created, that child plan resets its prefix to empty and inner `Prefetch` objects use queryset-local paths such as `entries`, not root-global paths such as `items__entries`.
- Add connector columns to the child plan **after** walking (the walker only knows about selected columns; the connector columns must be present even if the schema does not expose them). The connectors are recorded when the child plan appended `only_fields` (which project the child rows under a `QUERY`; any other operation introduces no projection), or when the child's base queryset (the target type's hook or default manager) already carries an `.only()` / `.defer()`; a connector such a projection leaves out is loaded once per row, even under a selection that reads no column. Inject nothing at all when neither holds: Django then fetches full rows and the connectors come for free, so an unconditional inject would turn that full-row fetch into a connector-only projection. Otherwise, per cardinality:
  - reverse FK or reverse OneToOne (`one_to_many` / `reverse_one_to_one`): every child column carrying the parent key — the forward link's carrier fields (`local_related_fields`), read through `utils/relations.py::relation_link` (e.g. `Item.category_id` when prefetching `Category.items`; one column per `from_fields` entry for a `ForeignObject`). The walker starts from the reverse `ManyToOneRel` / `OneToOneRel` / `ForeignObjectRel`, so `.field` is the access path to the forward link. Its `attname` names the carrier column only for a `ForeignKey` / `OneToOneField` (a plain `ForeignObject` has `attname == name` and no `column`), so the connector comes from the carrier fields, never from `attname`.
  - forward FK / OneToOne / `ForeignObject` demoted to Prefetch (by O6 or a `force_prefetch` hint): every target column Django will match against — the link's target fields (`foreign_related_fields`), read through `utils/relations.py::relation_link` off the raw relation field. This is usually the target PK but must preserve `to_field` correctness, and a multi-column `ForeignObject` matches on every `to_fields` column. Django's single-target `target_field` names nothing for a multi-column link, so it is never the source. A forward `ForeignObject` of any width reaches this branch, generated or consumer-authored.
  - M2M (`many_to_many`): the target PK — `parent_field.related_model._meta.pk.attname`. Django handles the through-table query.
  - `GenericRelation`: the child's object-id column and its content-type column, the pair Django matches each generic child on (`object_id` and `content_type_id` under Django's default names).
- Apply the child plan to the child queryset.
- Wrap the result in a `Prefetch` whose lookup segment is the relation's **instance accessor**, not its field name, prefixed by the current lookup prefix, which spells every `select_related` hop above it by its accessor too. Django's `prefetch_related` resolves a lookup by `getattr` on the instance, so a reverse relation declared without `related_name` — field name `book`, accessor `book_set` — or with a `related_query_name` that differs from it is reachable only under the accessor; planning the field name raises `AttributeError: ... invalid parameter to prefetch_related()` on every optimized query over such a relation. Only the lookup Django resolves on the instance, and the per-lookup ledgers keyed by it, use the accessor: resolver identities, `select_related` paths and `only()` entries stay in field-name (query-name) vocabulary.
- Append the `Prefetch` to the parent plan.
- If the child queryset came from a custom `get_queryset`, *or* from a default manager with its own `get_queryset` or `all`, *or* the child plan has any nested `Prefetch` whose inner queryset is request-dependent, propagate `cacheable=False` to the parent plan. Set the flag for the custom-`get_queryset` case **before** the child queryset is built, so it survives a child build that degrades instead of completing.

For a default branch with no child plan and no child `only()` projection, a plain string lookup is still acceptable — but the simplest implementation always emits a `Prefetch`, which is semantically equivalent. Prefer `Prefetch` for uniformity with B8 diffing (which inspects `prefetch_to`).

### One-to-ones taken back
Django points the row a one-to-one loads back at the row it was reached from, whether a JOIN or a `Prefetch` loads it. So `card { patron { ... } }` below a patron is that patron, and anything planned for a second copy of it is never read. Before a level is planned, `optimizer/walker.py::_joined_rows` collects the rows that one-to-ones join to the one it selects. Where a path comes back to one of them, the level is planned once for all paths to it:

- Each row is planned with what every path selects of it, so a column read behind the way back is projected on the row, and a relation selected on two paths is one lookup.
- The way back records its link columns and its resolver identities, and plans no JOIN, no elision and no `Prefetch`.
- A row that a path reaches without naming a column of it loads every column. A one-to-one the other table holds the key of names none. A column that only the consumer's own code reads is left out beside a named one, as it is on any planned row.

One plan cannot serve all paths in the cases below. Each path is then planned by itself, on that level and on those below it down to the first connection, and a relation selected behind the way back is resolved per row unless the row holds it. Strictness reports each such load, planned or not (`docs/SPECS/spec-004-optimizer_beyond-0_0_3.md` B3).

- The root queryset's type has a `get_queryset` the queryset did not run (`optimizer/extension.py::DjangoOptimizerExtension._build_cache_key`). A longer way back would lead to a row that hook never met.
- The queryset that loads one of the rows carries a `Prefetch` object, or a lookup string over a one-to-one (`optimizer/plans.py::lookups_fill_rows`). It decides which rows and columns a way back leads to.
- A relation of the rows has a `SKIP` or a `Prefetch` hint, or a hint beside a consumer resolver.
- A relation selected behind the way back, at any depth, has a `SKIP` hint. It loads per row.
- A relation selected further below has a `Prefetch` hint, and either it is selected behind the way back or a path follows a relation that is the primary key of one of the rows, or a member of it, to that hint. The row Django reads again for that key holds the rows that hint leaves out.
- The way back publishes the row as another type, whose hook and fields are its own.
- A multi-table link is among the rows. Django copies the parent's loaded columns to the child it joins, and reads the rest again.
- Two paths ask one connection, or one beneath it, for unlike pages or with unlike `filter` or `order_by` arguments, or the level below has to be planned apart. Sidecar arguments that read a variable are alike only when their text is, so what the paths ask is fixed by the document and the variables that key the plan (`docs/SPECS/spec-033-connection_optimizer-0_0_9.md` Decision 7). The arguments of a consumer's own field that is no connection part no paths.

Paths planned apart still share the columns of each row they read, so a column read behind the way back is no deferred load. That holds for the rows of a foreign key or a list that several paths select, and for a row published as another type. A row that a path reads without naming a column of it loads whole there too. Two rows are left as their own path selects them where a path over the relation named here meets a `get_queryset` or a `Prefetch` hint:

- One whose primary key is a relation, or has one for a member. Django forgets the row that key leads to as it loads a deferred column, and the one read in its place is picked anew.
- One a multi-table child is joined from in the same query, since the child takes its columns and is such a row, where the plan is apart from the start: by the first or the second case above, or below a level planned apart. The rows of any other plan met their type's hook as they were loaded.

The root's case is part of the plan-cache key. The base queryset of a one-to-one whose target has a `get_queryset` is built while the rows are collected, and the `Prefetch` planned for it uses that one, so the hook runs once. Every other relation is collected with the rows beneath it, and its level is planned from them. A connection is not looked into: its own resolver plans a page that no window holds, with the hints and hooks the window would have.

### Foreign keys taken back
Django also points each row of a reverse foreign key at the row holding it, unless the query that loaded it joined that key. So `loans { patron { name } }` below a patron is planned as any other relation where the optimizer's own `Prefetch` loads the loans: a JOIN brings each loan a patron with the columns read there. Where a consumer's lookup supplies the loans in its place, they come without that JOIN, and the loan's patron is the listed one. `optimizer/plans.py::diff_plan_for_queryset` then adds to the patrons' projection the columns the planned loans read of a patron, through every further list of loans behind it (`optimizer/plans.py::_columns_read_on_the_way_back`). Patrons that neither the plan nor the consumer projects have every column and get none added, nor do patrons joined without a column named. A lookup string that goes on over a relation the planned `Prefetch` joins (`loans__patron`) is such a consumer's lookup: B8 absorbs a string into prefetches alone, so its loans come whole, as they do without the optimizer.

A relation selected behind that key is one the consumer's rows take over: it loads per row, and strictness reports it. So does a column behind a `SKIP` hint on the key, which asks for a load per row.

### Hints are leaf operations
[`OptimizerHint`][glossary-optimizerhint]`.prefetch(obj)` lets the consumer hand in their own `Prefetch` instance. O4 must not recurse into that relation's child selections: the consumer's queryset supplies the starting rows of the lookup it is given for and any `only()` and nested prefetches it carries, and the selection widens none of them. When the target type overrides `get_queryset`, the hook still narrows the relation's own rows: the hinted queryset when the lookup names the relation, the generated base rows when the lookup continues below it (`docs/SPECS/spec-004-optimizer_beyond-0_0_3.md` B4). A hint-supplied `Prefetch` is a leaf.

`OptimizerHint.prefetch_related()` (no `obj`) and `OptimizerHint.select_related()` both route through the two recursive paths above, so nested selections under a hinted relation are optimized exactly as an unhinted relation's are. A hint decides which of the two paths a relation takes; it never changes what that path does.

## Lookup paths vs resolver sentinel keys
O4 makes bare field-name sentinels insufficient.

Keep two identities separate:

- **Django lookup paths**: strings such as `items__entries` or `item__category`. These are useful for debug output and B8 queryset diffing.
- **Resolver sentinel keys**: branch-sensitive identities used by B2 FK-id elision and B3 strictness when a resolver runs. These must distinguish aliases, sibling branches, parent types, and root fields.

Do not try to derive resolver sentinel keys from `Prefetch` objects after planning. A `Prefetch` only carries Django lookup strings and a queryset; it does not retain the parent [`DjangoType`][glossary-djangotype], GraphQL response aliases, or selection-branch identity. The walker has that information while it traverses the selection tree, so it should record resolver keys as part of planning.

### Lookup-path flattening
B8 needs a helper that flattens relation lookup paths, and it lives in `plans.py`. It recurses through the lookups attached to a nested `Prefetch`'s own queryset to arbitrary depth, not just one child level, and it returns every flattened prefetch path, each nested level joined onto its parent under Django's lookup separator (`optimizer/plans.py::_prefetch_lookup_paths`). `optimizer/plans.py::OptimizationPlan.finalize` stores the union of those paths and the plan's `select_related` strings as `finalized_lookup_paths`, for introspection and debugging; B8 calls the helper itself and compares `select_related` paths separately.

### Resolver sentinel keys
A bare field name is not a usable elision key. If two unrelated parent types both expose a `category` field and only one of them elides, both forward resolvers see `"category"` in the operation's `dst_optimizer_fk_id_elisions` set and the wrong one serves a stub. Nesting compounds it: `category` selections at different depths, under aliases, on sibling branches, and under different parent types all collide on one name.

Parent-type + field-name is necessary but not sufficient: it fixes unrelated parent-type collisions, but it still leaks when two sibling/root branches resolve the same `DjangoType.field` with different selection sets. The resolver key therefore needs both:

- the parent type and Django field name, which the resolver closure can know because relation resolvers are attached per type and each closure binds its own;
- the GraphQL response path branch, with list indexes stripped, so aliases and sibling root fields stay distinct.

Thread the runtime response path through the walk alongside the Django `prefix`, taking each segment from a selection's alias or, where it has none, its name. Duplicate selections of one field are merged by underlying field name before planning, so the merge must preserve every response key the merged node represents: a selection reachable under more than one response key carries one resolver identity per key, never a single identity for the merged node. (`docs/SPECS/spec-033-connection_optimizer-0_0_9.md` multiplies the same fan-out over nested-connection runtime prefixes.) Do not collapse two branches into one elision key unless their selection sets are equivalent for that optimization.

The key format is `<ParentType>.<field>@<a.b.c>`: the parent type's `__name__`, a `.`, the Django field name, an `@`, then the runtime-path segments joined on `.`. Where there is no parent type the key drops that prefix and reads `<field>@<a.b.c>`. It is one stable identity that survives nesting, aliases, sibling branches, and parent-type collisions. The resolver side reconstructs the same key when it runs and tests membership in the running operation's `dst_optimizer_fk_id_elisions` set (`django_strawberry_framework/optimizer/_context.py::fk_id_elision_keys`). `info.context.dst_optimizer_fk_id_elisions` mirrors the outermost operation's set for introspection, and the resolver reads it only outside a managed operation, such as in a direct call.

The resolver side derives its half of the key by walking `info.path` back to the root, dropping numeric list indexes and keeping response keys, aliases included. The walker side must use the same response-key convention.

B3 strictness reads a resolver-key collection of its own, `OptimizationPlan.planned_resolver_keys`, populated by the walker alongside the lookup-path collection. Never answer a resolver strictness check from flattened lookup paths; lookup paths and resolver keys answer different questions.

The two sides of this protocol are asymmetric in their inputs and identical in their output. The walker is the only code that can see merged GraphQL selections before planning; the resolver is the only code that can reconstruct the runtime response branch from `info.path`. That asymmetry is in what each side reads, not in how the key is spelled, so the key format and the runtime-path derivation are ONE shared implementation both sides import — never two mirrored private copies held in step by an instruction to keep them matching.

## Interactions with shipped beyond slices
### B1 plan cache
Nested `Prefetch` objects that embed request-dependent `get_queryset(queryset, info)` results are not cacheable. Any recursive list-prefetch branch that calls a custom `get_queryset` must set its parent plan's `cacheable` to `False`. So must a branch whose target model's default manager declares its own seed method, `get_queryset` or `all` (`utils/querysets.py::manager_answers_per_request`): Django calls those methods on every read, and either may answer each one differently. A child plan's own `cacheable` propagates upward with the rest of its resolver metadata when the parent absorbs it, and that propagation belongs to the single absorb step rather than to each call site, so a later third absorb site cannot forget it. A branch dropped with the child plan of a nested connection the planner leaves to the per-parent pipeline leaves nothing to carry upward; that pipeline plans the branch again.

### B3 strictness
Strictness must treat nested optimized relations as planned. Querying `items { entries { value } }` does not warn or raise for `entries`, because the resolver key for that `entries` branch is covered by the root plan. The extension stashes the walker-produced resolver-key set for B3, and separately stashes the flattened lookup paths for introspection/debugging.

### B4 optimizer hints
Hints are honored at every recursion level:

- `OptimizerHint.SKIP` suppresses planning for the nested relation branch (no recursion).
- `force_select` takes the same-query recursion for a single-valued relation, and is rejected outright for a many-side one, which Django cannot `select_related` at all. It still yields to O6: a target type that overrides `get_queryset` crosses the prefetch boundary despite the hint, because the hint chooses between the two paths and cannot suppress a visibility hook. A reverse OneToOne Django's JOIN misreads (`optimizer/field_meta.py::FieldMeta.joinable`) crosses it for the same reason: the hint cannot ask for another object's columns.
- `force_prefetch` creates a prefetch boundary even when the cardinality dispatch would select; it follows the same prefetch-boundary recursion path as a natural many-side prefetch, and it is the second route by which a forward relation reaches that branch. A relation Django's prefetch matches by the wrong key stays unplanned under it (`docs/SPECS/spec-002-optimizer-0_0_2.md`).
- `prefetch(obj)` is a leaf — do not walk the relation's child selections.

### B2 FK-id elision
FK-id elision can fire inside nested child querysets, but only with the branch-sensitive resolver-key identity above and the same safety guards the depth-1 elision holds: target primary key selection only, FK points at the target primary key and the database enforces it, no custom `get_queryset`, and no custom id/PK resolver.

The prefetch-boundary case is interesting: a forward FK *inside* a prefetched child queryset can still elide because the child queryset already loaded the source row's `<field>_id`. The recursive walk on the child plan handles this naturally — it dispatches through the same B2 branch.

### B8 queryset diffing
B8 diffs plan output against optimization already on the consumer's queryset. O4 keeps nested lookup normalization straightforward by giving B8 the flattening helper above to flatten:

- plain prefetch strings such as `items__entries`;
- nested `Prefetch` objects by combining the outer `prefetch_to` with inner queryset `_prefetch_related_lookups`.

The plan's `select_related` entries are already flat strings such as `item__category`; B8 compares them with the paths `optimizer/plans.py::_flatten_select_related` reads off the consumer's queryset.

## Test plan
Walker unit tests in `tests/optimizer/test_walker.py`:

- `test_plan_emits_nested_prefetch_chain_depth_2` for `Category > items > entries` — assert the outer entry is a `Prefetch("items", queryset=...)` whose inner queryset's `_prefetch_related_lookups` contains an `entries` `Prefetch`.
- `test_plan_emits_nested_select_related_chain_depth_2` for `Entry > item > category` — assert `select_related` covers exactly `item` and `item__category`, and `only_fields` covers `item_id`, `item__category_id`, `item__category__name`.
- `test_plan_combines_prefetch_boundary_with_inner_select_related` for `Category > items > category` — outer `Prefetch("items", ...)`, inner queryset's plan select-relates `category` (or, when `{ id }` only, records an FK-id elision instead).
- `test_plan_propagates_uncacheable_nested_custom_get_queryset` — nested target type overriding `get_queryset` flips root plan's `cacheable` to `False`.
- `test_plan_honors_optimizer_hints_at_nested_depth` — `OptimizerHint.SKIP` on a depth-2 relation suppresses its branch entirely.
- `test_plan_honors_prefetch_obj_hint_does_not_walk_inner_selections` — explicit `prefetch_obj` onto a target with no `get_queryset` hook is appended as given, regardless of selections under it.
- `test_plan_records_nested_fk_id_elision_with_resolver_key` — id-only nested forward FK lands in `fk_id_elisions` keyed by parent type, field name, and runtime branch.
- Fragment, alias, and directive variants for a nested relation branch, reusing the existing synthetic selection helpers (`_sel`, `_inline_fragment`, `_fragment_spread`).

Link-column execution tests in `examples/fakeshop/test_query/test_relation_link_api.py`, over an HTTP mount of the test-local models in `tests/optimizer/_link_models.py` (the fakeshop schema publishes only one `ForeignObject`, the forward two-column `ShelfLabel.shelf`):

- `examples/fakeshop/test_query/test_relation_link_api.py::test_second_parent_link_loads_its_key_with_the_child_row` (cases `reverse_fk_list`, `reverse_fk_connection`, `reverse_m2m_list`, `hook_prefetch`) — a reverse FK or reverse M2M onto a multi-table child's second parent runs in 2 queries as a list, a window, or a hook's own prefetch: the child row loads that parent's key, which it reaches only through a parent link that is not its own key.
- `examples/fakeshop/test_query/test_relation_link_api.py::test_a_grandchild_reads_the_key_behind_its_first_parent_link`, `examples/fakeshop/test_query/test_relation_link_api.py::test_async_grandchild_reads_the_key_behind_its_first_parent_link` and `tests/optimizer/test_field_meta.py::test_prefetchable_is_what_djangos_own_prefetch_answers` — off a child of that child, a reverse FK or one-to-one onto the second parent is read once per row, a joined one-to-one in the root statement and an M2M in one batch, the key loaded with the row in each case; a relation is left unplanned exactly where Django's own prefetch answers another row's relatives (`docs/SPECS/spec-002-optimizer-0_0_2.md`).
- `examples/fakeshop/test_query/test_relation_link_api.py::test_forward_link_prefetch_loads_the_child_carrier` — a one-column `ForeignObject` and a `to_field` FK downgraded to a `Prefetch` run in 2 queries: the source row carries the carrier, the prefetched rows their target.
- `examples/fakeshop/test_query/test_relation_link_api.py::test_consumer_authored_two_column_forward_link_prefetch_loads_every_target` (cases `visibility_hook`, `prefetch_hint`) — a consumer-authored field over a two-column forward `ForeignObject` under a `Prefetch` runs in 2 queries: the source `.only()` carries both carriers and the prefetched `.only()` both targets.
- `examples/fakeshop/test_query/test_relation_link_api.py::test_generated_two_column_forward_link_resolves_every_parent` (cases `select_related`, `prefetch`) — the generated field over a two-column forward `ForeignObject` is one `select_related` join, or, under a parent `get_queryset`, a `Prefetch` matched on both target columns in 2 queries, each child getting its own parent.

Extension integration tests in `tests/optimizer/test_extension.py`:

- `examples/fakeshop/test_query/test_library_api.py::test_library_nested_planned_relations_are_silent_under_raise`: strictness `"raise"` does not raise for a nested relation covered by O4; `tests/optimizer/test_extension.py::test_optimizer_strictness_stashes_the_nested_planned_relation_key` keeps the stashed resolver key.
- `test_optimizer_nested_prefetch_with_custom_get_queryset_marks_uncacheable`: the combined O6 + O4 path flips the cache flag.

The query-count rows belong to the live tier, because they are reachable through a real query against the example project (`AGENTS.md` "Test through real usage"); a package-level stand-in for a live-reachable row is retired by the live row that replaces it:

- a depth-2 reverse-FK chain, `{ allCategories { edges { node { items { entries { value } } } } } }`, executes in 3 queries over `/graphql/`;
- a depth-2 forward-FK chain, `{ allEntries { edges { node { item { category { name } } } } } }`, executes in 1 query where no type on the chain overrides `get_queryset`, and pays one round trip per O6-downgraded link where one does. Pin whichever count the example project's own types produce, and derive it from a real run.
- a nested id-only branch does not elide a same-name relation branch elsewhere. The sibling-root axis is pinned live by `examples/fakeshop/test_query/test_scalars_api.py::test_scalars_optimizer_fk_id_elision_does_not_leak_to_sibling_root_in_http_query`; the parent-type axis is pinned by the resolver test below.

Use the real fakeshop service seeders (`services.seed_data(n)`) for database tests. The four-model graph `Category → Item → Entry → Property` covers the forward and reverse foreign-key chains; the many-to-many and `ForeignObject` rows use the test-local link models named above.

Resolver-focused tests in `tests/types/test_resolvers.py`:

- The B2 stub/null tests key on branch-sensitive resolver keys, not bare field names.
- `test_forward_fk_id_elision_does_not_leak_across_parent_types` for the parent-type leak a bare field name allowed.
- The runtime-path helper is tested beside the plan helpers instead, in `tests/optimizer/test_plans.py::TestRuntimePathFromInfo.test_strips_list_indexes`: numeric list indexes are stripped and aliases/response keys are preserved.

## Definition of done
O4 is complete when:

- Depth > 1 many-side traversal is optimized from the root queryset.
- Nested single-valued traversal emits `select_related` chains, planned by the same recursive walk that plans the root rather than by a scalar-only collection step that drops nested relations.
- Prefetch boundaries carry child queryset optimization without pushing invalid child `only()` paths onto the root queryset, and the link's connector columns (child carriers, parent targets beyond the parent row's own key) are injected automatically.
- O6 custom `get_queryset` branches compose with nested child plans and correctly mark plans uncacheable.
- B2 and B3 context sentinels use branch-sensitive resolver identities (parent type + field + runtime response path, or an equivalent scheme) and do not leak across siblings, parent types, aliases, or root fields.
- The lookup-path flattening in `plans.py` recurses through nested `Prefetch` objects to arbitrary depth, serves B8 directly and debugging through `OptimizationPlan.finalized_lookup_paths` (its paths plus the plan's `select_related` strings), and is kept separate from resolver strictness keys.
- The walker, extension, live, and resolver tests above pass.

<!-- LINK DEFINITIONS -->

<!-- Root -->

<!-- docs/ -->
[glossary-djangotype]: ../GLOSSARY.md#djangotype
[glossary-fk-id-elision]: ../GLOSSARY.md#fk-id-elision
[glossary-metaoptimizer-hints]: ../GLOSSARY.md#metaoptimizer_hints
[glossary-only-projection]: ../GLOSSARY.md#only-projection
[glossary-optimizerhint]: ../GLOSSARY.md#optimizerhint
[glossary-plan-cache]: ../GLOSSARY.md#plan-cache
[glossary-queryset-diffing]: ../GLOSSARY.md#queryset-diffing
[glossary-schema-audit]: ../GLOSSARY.md#schema-audit

<!-- docs/SPECS/ -->
[spec-003-rationale]: appx/spec-003-optimizer_nested_prefetch_chains-0_0_2-rationale.md

<!-- docs/builder/ -->

<!-- django_strawberry_framework/ -->

<!-- tests/ -->

<!-- examples/ -->

<!-- scripts/ -->

<!-- .venv/ -->

<!-- External -->

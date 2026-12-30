# Rationale: spec-027 — Filtering subsystem (justifications and rejected alternatives)

Deliberative companion to [`spec-027-filters-0_0_8.md`][spec-027]. The spec is the contract; this file carries why each of its twelve Decisions is shaped the way it is and which alternatives it rejected. Every Decision heading below reproduces the spec's heading text, so the spec's `[rationale-dN]` links land here.

## Decision 1 — Spec filename and canonical naming

Spec text: [Decision 1][spec-027-d1].

### Justification

- The structured `spec-<NNN>-<topic>-<0_0_X>.md` convention pinned in [`docs/SPECS/NEXT.md`][next] and observed by the spec cohort around this one ([`docs/SPECS/spec-018-meta_primary-0_0_6.md`][spec-018], [`docs/SPECS/spec-019-consumer_overrides_scalar-0_0_6.md`][spec-019], [`docs/SPECS/spec-020-list_field-0_0_7.md`][spec-020], [`docs/SPECS/spec-021-apps-0_0_7.md`][spec-021], [`docs/SPECS/spec-022-export_schema-0_0_7.md`][spec-022], [`docs/SPECS/spec-023-multi_db-0_0_7.md`][spec-023], [`docs/SPECS/spec-025-scalar_map_helper-0_0_7.md`][spec-025]) bakes the card's NNN and target patch into the filename.
- References use whichever path the file actually has: the in-flight `docs/` path while the card was active, the archived `docs/SPECS/` path after [Step 8 of NEXT.md][next-step-8] moved it.

### Alternatives considered (and rejected)

- **An unnumbered `docs/spec-filters.md`.** Rejected: breaks the structured-filename convention and would land an unnumbered spec next to a numbered cohort.
- **Longer topic slug `filtering_subsystem`.** Rejected: `filters` already names the architectural intent and matches the [`django_strawberry_framework/filters/`][filters] subpackage name.

## Decision 2 — Subpackage layout and public export surface

Spec text: [Decision 2][spec-027-d2].

### Justification

- The surface (seventeen `__all__` names plus the input adapters, the namespace and the factory) is too large for a flat module; the upstream cookbook spreads it across a dozen files under `django_graphene_filters/`, and the package collapses that to seven by combining the filter-class primitives into `base.py`.
- The mirror partner is `tests/filters/`: the `__init__.py` shell, six source mirrors (`test_base.py`, `test_sets.py`, `test_factories.py`, `test_inputs.py`, `test_finalizer.py`, `test_form_binding.py`), `test_all_lookups.py`, `test_operator_bag_reads.py`, and a `fixtures/` sub-package.
- Subpackage-scoped re-export is the shape every set family uses — `OrderSet` at `django_strawberry_framework/orders/__init__.py`, and the planned `AggregateSet` the same way — so the Layer-3 subpackages line up without each one widening the top-level `__all__`.

### Alternatives considered (and rejected)

- **Flat `django_strawberry_framework/filters.py` single-file module.** Rejected: the surface is too large and review legibility suffers.
- **Top-level public re-export (`from django_strawberry_framework import FilterSet`).** Rejected: the surface is opt-in for consumers who filter; widening the top-level `__all__` for every consumer (including optimizer-only ones) creates churn and a longer Index in `docs/GLOSSARY.md`.
- **Splitting `base.py` into per-primitive files (`array_filter.py`, `range_filter.py`, etc.) mirroring `graphene-django`'s layout.** Rejected: the primitives are short; the per-file layout is a `graphene-django` artifact, not a design choice the package needs to mirror.

## Decision 3 — Six-layer lazy-resolution pipeline

Spec text: [Decision 3][spec-027-d3].

### Justification

- The cookbook's architecture is proven (the working reference per [`START.md`][start]); reinventing it would burn schedule for no architectural gain.
- Layers 1–4 are library-agnostic Python on top of the shared `django_filters.filterset.BaseFilterSet` (per [Decision 5](#decision-5--django-filter-as-the-foundation)), so the port is mechanical, not creative.
- Layer 5's adaptation follows the actual Strawberry API (`Annotated["Name", strawberry.lazy("module")]` over module globals). A lazy reference on an object path (`module.path.ClassName`) or on a dict registry (`module._registry.Name`) cannot work, because Strawberry neither traverses object paths nor looks into dicts.
- Narrowing the whole-set sweep (`Meta.fields = "__all__"`, or `Meta.exclude` with no `Meta.fields`) keeps the [Non-goals][spec-027-non-goals] "no implicit `FilterSet` generation from `Meta.fields`" rule self-consistent — `"__all__"` would otherwise need to invent target filtersets for every relation, which IS auto-generation.

### Alternatives considered (and rejected)

- **Design a new lazy-resolution mechanism from scratch.** Rejected: zero benefit over the cookbook's proven architecture; doubles the review surface.
- **Ship Layer 6 (dynamic-factory plumbing).** Rejected: no surface generates a `FilterSet`. [`DjangoConnectionField`][glossary-djangoconnectionfield] reads the target type's `Meta.filterset_class` like every other filtered surface, so a memoized dynamic-`FilterSet` cache would have no production reader.
- **Use `typing.ForwardRef` instead of `strawberry.lazy(...)`.** Rejected: Strawberry's documented forward-reference idiom IS `strawberry.lazy(...)`; reaching past it to `typing.ForwardRef` would build on private behavior.
- **Return the `Annotated["<FilterSet class>InputType", strawberry.lazy(...)]` alias from the consumer helper.** Rejected: it resolves eagerly but not under `from __future__ import annotations`, where the whole annotation string is evaluated in the consumer's globals and the evaluator then resolves the alias's inner `ForwardRef` there too, before Strawberry reads the `strawberry.lazy` marker. The helper returns the `strawberry.LazyType` that marker resolves to, an object Strawberry's annotation handling accepts directly.
- **Store input classes in a private dict registry and look them up at `LazyType.resolve_type` time via a Strawberry monkey-patch.** Rejected: monkey-patching Strawberry's internals is a maintenance hazard; the documented module-globals path is the cleaner shape.
- **`Meta.fields = "__all__"` auto-generates a default `<Target>Filter` for every relation it touches.** Rejected: this is the "implicit `FilterSet` generation" path the [Non-goals][spec-027-non-goals] section excludes; relations come through explicit `RelatedFilter` declarations.

## Decision 4 — Upstream-primitives parity floor

Spec text: [Decision 4][spec-027-d4].

### Justification

- Parity with `graphene-django` (the package's positioning claim) requires an equivalent for each parity-floor primitive; a missing one is the kind of gap that bites consumers immediately.
- Each primitive is short; porting all of them plus `FILTER_DEFAULTS` costs far less than explaining why the package is missing one.
- The FK/PK mapping is conditional on the target's Relay shape because the package's `DjangoType` is non-Relay by default: an unconditional GlobalID mapping would force GlobalID strings onto relations whose GraphQL type exposes an integer ID.
- `FILTER_DEFAULTS` lives on `FilterSet` rather than in the factory because `BaseFilterSet.filter_for_field()` / `filter_for_lookup()` consult `cls.FILTER_DEFAULTS` when they build the runtime filter instances; a factory-only conditional would let the GraphQL input and the runtime filter disagree.
- Multi-owner reuse is checked strictly because only the first binding is stored: GlobalID validation depends on the concrete GraphQL type name, and branch visibility depends on the bound owner's `get_queryset`, so a compatible-looking second owner could otherwise validate IDs or scope rows against the wrong type.

### Alternatives considered (and rejected)

- **Ship only `GlobalIDFilter`; defer the `TypedFilter` subclasses.** Rejected: half-shipping the parity floor invites the same churn as not shipping it; consumers hit the gap immediately.
- **Ship the parity floor under different symbol names (e.g., `DSTArrayFilter`).** Rejected: the upstream naming is the consumer's mental model; renaming for no architectural gain creates friction.

## Decision 5 — `django-filter` as the foundation

Spec text: [Decision 5][spec-027-d5].

### Justification

Three facts make the hard dependency the right shape:

1. [`pyproject.toml #"django-filter>=25.2"`][pyproject] already pins `django-filter` as a runtime dependency.
2. [`GOAL.md #"migrates with a one-line parent-class swap"`][goal-migration-shape] promises that an existing `django_filters.FilterSet` migrates with a one-line parent-class swap, which requires the package's `FilterSet` to be a `BaseFilterSet`.
3. The cookbook's `django_graphene_filters/filterset.py::AdvancedFilterSet` IS a `django_filters.filterset.BaseFilterSet` subclass; Layers 1–4 port verbatim only on top of that base.

- Removing the dependency would mean rewriting the [`GOAL.md`][goal] promise, the [`README.md`][readme] migration narrative, and every consumer-facing claim that a `django_filters.FilterSet` migrates by a parent swap — a fan-out nothing in [Goals][spec-027-goals] requires.
- Keeping it costs one line of inheritance plus the cookbook's import path.
- `django-filter>=25.2` installs cleanly on every supported Python / Django combination; because the dependency is hard, no `ImportWarning` branch exists.

### Alternatives considered (and rejected)

- **Drop `django-filter`; re-implement the `BaseFilterSet` machinery in the package.** Rejected: re-implementing `BaseFilterSet`, `Filter`, `MultipleChoiceFilter`, `FilterMethod`, form cleaning, lookup generation, and `.qs` is a large net-new code surface for zero functional gain.
- **Soft-dep on `django-filter` (`ImportError` branch on first `FilterSet` declaration).** Rejected: the dependency is already hard; a soft dependency adds a branch to test and a warning surface consumers who don't filter would still pay.
- **Accept either a package `FilterSet` or a `django_filters.FilterSet` at `Meta.filterset_class`.** Rejected: two consumer-facing surfaces for one wiring create ambiguity about which `check_*_permission` shape applies and which lazy-resolution mechanism runs. The single package `FilterSet` (a `BaseFilterSet` by inheritance) is the boundary class; consumers convert by parent-class swap.

## Decision 6 — Finalizer phase-2.5 binding seam + materialize-before-`Schema` ordering

Spec text: [Decision 6][spec-027-d6].

### Justification

- Phase 2.5 is already the synchronization seam for Relay-Node injection; running the filter binding there keeps the finalizer's phase ordering coherent.
- Materializing classes as module globals (not dict entries in a separate registry) matches Strawberry's `LazyType.resolve_type`, which cannot reach a dict-keyed registry through `strawberry.lazy(...)`.
- Lazy `RelatedFilter` targets follow the record-now-resolve-at-finalization pattern the package uses for model relations, and an unresolved one fails loud with the same `Cannot finalize Django types: ...` [`ConfigurationError`][glossary-configurationerror] prefix the model-relation finalizer produces.
- Re-running is safe: `finalize_django_types()` is a no-op once `registry.is_finalized()`, and materialization is idempotent for the same `(name, input_class)` pair while a different class claiming a name raises per [Decision 9](#decision-9--input-class-namespace-vs-typeregistry-and-lifecycle).
- Partial-finalize lifecycle: if phase 2.5 raises mid-pass (e.g., an unresolved `RelatedFilter`), the registry is never marked finalized, and the next `finalize_django_types()` clears the ledger, the factory caches and the filtersets' binding state before it binds, then rebuilds over the parked globals. `registry.clear()` resets the ledger and leaves the materialized globals parked for replacement on the next finalize, so the fakeshop reload fixture (used by [`examples/fakeshop/test_query/test_library_api.py`][fakeshop-test-library]) resets the filter subsystem in the same step.
- Binding is separated from expansion because expansion of one filterset can reach another's `filter_for_field`; binding every owner first makes the result independent of registry iteration order.

### Alternatives considered (and rejected)

- **Run filter binding in phase 2 alongside `_attach_generated_resolvers`.** Rejected: Relay-aware filters depend on the Relay-Node setup, which phase 2 runs before.
- **Run filter binding in a new phase 2.75.** Rejected: invents an extra phase number for one capability; the existing 2.5 is the right grain.
- **Run filter binding at `DjangoType.__init_subclass__` instead of at finalization.** Rejected: `RelatedFilter("CelestialBodyFilter")` cannot be resolved at class-creation time because the target filterset's module may not be imported yet — the same definition-order-independence constraint the package solves for model relations.
- **Inject a `filter:` argument into existing root resolvers' Strawberry field metadata after finalize.** Rejected: Strawberry collects a resolver's arguments when `@strawberry.field` wraps the resolver; injection-after-collection would require monkey-patching Strawberry internals or invalidating already-decorated `Query` types. The shipped shape annotates the resolver with the [Decision 11](#decision-11--filter_input_typefilterset-consumer-helper) helper at module-load time, so Strawberry collects the lazy reference naturally.

## Decision 7 — `Meta.filterset_class` promotion gate

Spec text: [Decision 7][spec-027-d7].

### Justification

- The cross-subsystem invariant in [`docs/GLOSSARY.md`][glossary] ("Deferred `Meta` keys are accepted only when their subsystem applies them end-to-end") applies to every Layer-3 sidecar.
- Half-promoting (accepting the key but no-oping on it) is the worst of both: consumers cannot tell whether their filter declaration does anything.
- The promotion is one entry moving between the two frozensets in [`django_strawberry_framework/types/base.py`][base]; `_validate_meta` rejects deferred keys and any key in neither set.

### Alternatives considered (and rejected)

- **Promote `Meta.filterset_class` before the binding is wired.** Rejected: silently accepting a key whose effect doesn't exist is a maintenance hazard.
- **Keep the key deferred until `DjangoConnectionField` ships.** Rejected: the connection field is a second consumer; root-list resolvers call `FilterSet.apply_sync(...)` / `apply_async(...)` themselves (per [Decision 8](#decision-8--relation-permission-cascade--get_queryset-cooperation)), and the live HTTP coverage exercises that path.

## Decision 8 — Relation-permission cascade + `get_queryset` cooperation

Spec text: [Decision 8][spec-027-d8].

### Justification

- Visibility-before-filter is the security-correct ordering: filtering inside a queryset not yet scoped to the request's user would let a filter "see through" the visibility gate (compute `WHERE name LIKE '%admin%'` against rows the user shouldn't see). Step 3's visibility scoping extends this property to the related-filter join, nested or spelled flat: a flat leaf walking a declared branch reads the same target visibility, so no hidden related row changes any answer, for either spelling.
- A flat leaf is a Django `field_name` path, and its consumers already know what Django's ORM answers for it: `isnull=True` across a relation also matches a parent with no related row (the `LEFT JOIN` null extension), and `exclude=True` negates at the parent. The package keeps that meaning and changes only the world it is answered in: every row a hop's target type hides, and every row a hop's explicit `queryset=` excludes, is treated as absent. A hidden row is then indistinguishable from an absent one, for anonymous and staff alike. The nested branch is the package's own grammar and stays existential ("has a visible related row matching all of this"), so the twins agree on every lookup except `isnull=True`, `exclude=True` and `conjoined=True`, where the flat spelling follows Django.
- Threading `info` through `apply_*` and into the nested `RelatedFilter` application is what lets the target's visibility hook scope the join's right-hand side. The optimizer's `Prefetch` downgrade covers OUTPUT visibility, but the parent-row restriction is already baked into the WHERE clause by then.
- The cookbook's `_apply_related_queryset_constraints` is the precedent for the related-filter `queryset=` constraint; the package ports its parent-scoping shape, narrowed to active branches.
- The explicit `form.is_valid()` call closes a real failure mode in `BaseFilterSet.qs` — without the explicit raise, a malformed filter input silently degrades instead of surfacing a `GraphQLError`.
- Optimizer cooperation is already documented in [Queryset diffing][glossary-queryset-diffing] — a `.filter(...)` call on the consumer queryset doesn't change the cooperation contract, because the optimizer reconciles against whatever queryset shape the resolver returns.

### Alternatives considered (and rejected)

- **Apply filters first, then `get_queryset`.** Rejected: security-incorrect ordering per the reasoning above.
- **Skip step 3 (nested visibility scoping)** and rely on the optimizer's `Prefetch` downgrade for related-row visibility. Rejected: the downgrade covers OUTPUT planning, not parent-row JOIN filtering — the queryset already exists in WHERE-clause form by the time the optimizer walks the selection tree.
- **Skip the active-branch refinement** (step 7) and apply every declared `RelatedFilter(queryset=...)` constraint unconditionally. Rejected: the unconditional behavior would exclude parent rows without a constrained child even for `filter: {}` or `filter: { name: { ... } }` — row loss the consumer never asked for.
- **Run a flat copy's absence on the parent's form** (django-filter's form over every filter, so an unnamed `required`, checkbox, `empty_value`, `null_value` or consumer-`filter` copy of a child leaf binds every parent request). Rejected for the same row loss: `filter: {}`, an own leaf or a nested branch would drop parent rows, or fail, on a leaf the request never named. A flat copy is a spelling of the request; a leaf's absence acts only on the form of the set that declares it, at its root or inside an active nested branch.
- **Skip step 6 (`form.is_valid()`)** and let `BaseFilterSet.qs` consult `self.errors` as the cookbook does. Rejected: the cookbook's behavior silently degrades to "filter what we can clean, drop what we can't" — the wrong shape for a GraphQL surface that must return a structured error.
- **Let a nested clause, or a flat leaf walking the branch, escape the `RelatedFilter(queryset=...)` constraint.** Rejected: the constraint is the declared scope boundary; a clause that could ignore it would make the declaration meaningless.
- **Apply a flat relation leaf in the parent's join context, leaving target visibility to the nested branch.** Rejected: `shelfTopic` and `shelf: { topic }` are one predicate, and a flat spelling that skipped the target type's `get_queryset` would be a membership oracle over the rows it hides.
- **Give a walked flat leaf the nested branch's existential reading for `isnull=True` and `exclude=True`** ("reaches a visible related row whose column is null", "has a visible related row the exclusion keeps"). Rejected: both readings contradict what the same `field_name` means to Django's ORM and to `django-filter`, so a consumer porting a filter set would get different rows for an unchanged declaration; and the existential `exclude` is not the complement of anything the consumer wrote.
- **Leave a relation-key leaf (`shelves__isnull`, a primary-key / `GlobalID` / model-choice value over a declared relation) unwalked.** Rejected: over the raw relation, `isNull: false` and key membership answer for rows the target type hides, a membership oracle the nested spelling never offered. A key leaf walks its last declared hop, and fires that hop's branch gate as its nested twin does.
- **Restrict through an `IN` subquery (`pk__in`), either from the parent side or from the child side.** Rejected on measurement. The parent-side shape (`pk IN (SELECT pk FROM <parent> ... <rel> IN (<visible rows>))`) re-scans the parent table at every hop and, built from the queryset handed in, embeds every earlier restriction of the same set, so leaf k carries 2^(k-1) copies. The child-side shape (`<fk> IN (<visible rows>)` for a to-one hop, `pk IN (<visible rows>.values(<reverse key>))` for a to-many hop) matches the correlated `EXISTS` while `get_queryset` is a plain filter, but a `get_queryset` ending in `.distinct()` (the usual idiom for a permission through a many-to-many) makes `IN` materialize the whole visible set where `EXISTS` stays a nested-loop semi-join; and it projects the reverse key through a `LEFT OUTER JOIN`, so under negation it is `NOT IN (..., NULL)`, which matches no row at all. `NOT EXISTS` has neither cost (`examples/fakeshop/test_query/test_relation_leaf_sql_api.py::test_excluding_a_book_title_uses_not_exists_despite_a_visible_orphans_null_genre_key`). Every declared branch therefore restricts through one correlated `EXISTS` built from the visible target rows (`optimizer/predicates.py::related_rows_exist`).
- **One composition for every logical arm.** An arm's projected primary key is never `NULL`, so `pk IN (<arm>)` and `EXISTS` answer alike and each operator takes the form PostgreSQL plans as a join. It joins a top-level `IN`, so `and` is one `pk__in` per arm. It reruns an `IN` that is negated or under `OR` once per outer row when its rows are too many to hash in `work_mem`: at the default 4 MB, over 300,000 books, a `not` or an `or` over an arm the planner expects to hold more than about 262,000 of them passes a 6 second timeout, where `NOT EXISTS` counts in 78 ms and one `pk__in` over the model's rows in the arms' `UNION ALL` in 551 ms. The read of the model around the union is for a row the statement waited for: PostgreSQL tests such a row again once the other transaction commits, and in a nested loop over the `UNION ALL` itself that second test keeps only the row the union yields first. Rejected for `or`: that `UNION ALL` read directly, which counts in 500 ms but left out a waited-for row in 98 of 843 combinations of a filter, a planner setting and a lock, an update or a delete, where the shipped form leaves out none; a plain `UNION`, which leaves out none and counts in 350 ms, but takes 11.8 s for a page of `every: {or}` over the 300,000 books against 788 ms, since the planner expects a few dozen books outside it and reads them again for every shelf; an `EXISTS` per arm, which multiplies the cost by the arms (eight arms over 10,000 rows, 11 to 217 ms) and counts two rare arms over 300,000 books in 153 ms against 20, though two common arms there count in 144 ms against 380 (100 ms as an `IN` per arm, while each arm is small enough to hash); a raw-SQL arm inside the union, since the table it names is the outer row there and the union is computed again for every one (10,000 rows, 252 ms to over 8 s; raw SQL inside a `Func` template, a `FilteredRelation` condition or a model's `Meta.ordering` is not seen, so such an arm that names the table keeps that cost); and a composite-key arm inside it, since Django 5.2 on SQLite tests such an `IN` inside its subquery, a test a union does not read, and every row passes. Rejected for `not`: `pk__in` over every row `EXCEPT` the arm (a page of `every: {not}` over 50,000 rows, 37 to 673 ms); a `NOT EXISTS` around `pk IN (<arm>)`, the form `every` uses, which times out on a ranking `method=` that `NOT IN` answers in 114 ms; and `NOT EXISTS` over an arm holding a slice, a window filter, a grouping or a `DISTINCT ON`, which the planner may compute again for every outer row. Rejected for all three: one inverted `Q` built from the leaves, the fastest form, since django-filter's `filter()` returns a queryset and never the predicate, and a `method=`, a `qs` override or a custom filter class has none to return.

### Restriction shape: measured

PostgreSQL 16.15, fakeshop library schema seeded with 200,000 books, 599,400 book-genre rows, 600,000 loans, 2,000 shelves, 1,000 genres and 50,000 patrons; `work_mem` 4MB; median planning + execution time of 7 `EXPLAIN (ANALYZE, BUFFERS)` runs after a warm-up run (the `.distinct()` row: 5 runs for the alternatives, 6 for production, each after a warm-up run), as an anonymous viewer (`BookType` hides `repair` books, `ShelfType` `secret` shelves, `BranchType` `restricted` branches). The parent-side `IN` column is SQL captured over GraphQL from a build of the package that restricted that way; the alternatives are hand-built from the same visible rows; production is the SQL captured over GraphQL from the shipped code. Every shape returned the same rows in every scenario.

| Scenario | parent-side `IN` | child-side `IN` | correlated `EXISTS` | production |
|---|---|---|---|---|
| `allLibraryBooks` by `shelfTopic` (one to-one hop) | 14.10 ms | 8.50 ms | 8.29 ms | 9.32 ms |
| `allLibraryBooks` by `shelfBranchName` (two to-one hops) | 16.15 ms | 3.42 ms | 3.69 ms | 3.47 ms |
| `allLibraryLoans` by `bookLoansPatronEmail` (three hops) | 22.72 ms | 16.50 ms | 16.27 ms | 15.95 ms |
| `allLibraryGenresConnection` count, three leaves on `books` | 970.64 ms | 170.83 ms | 171.04 ms | 155.53 ms |
| `allLibraryBooks`, three leaves on `shelf` | 40.12 ms | 0.40 ms | 0.40 ms | 0.41 ms |
| `allLibraryGenresConnection(first: 20)` by `booksCirculationStatus`, `BookType.get_queryset` ending in `.distinct()` | - | 48.76 ms | 0.15 ms | 0.18 ms |

Shared-buffer hits at the plan root agree with the timings: in the first five rows production reads 4,155 / 10,319 / 14,308 / 599,204 / 428 buffers, the hand-built `EXISTS` 4,155 / 10,319 / 14,308 / 597,274 / 428, and the parent-side `IN` 19,659 / 49,407 / 37,829 / 3,547,327 / 105,221. With a plain `get_queryset` the child-side `IN` and `EXISTS` get the same plan; the `.distinct()` row is where they part.

## Decision 9 — Input-class namespace vs `TypeRegistry` and lifecycle

Spec text: [Decision 9][spec-027-d9].

### Justification

- The `TypeRegistry` is the model-to-`DjangoType` mapping that powers [`Meta.primary`][glossary-metaprimary] / `registry.get(model)` / `registry.types_for(model)`; mixing string-keyed input-class entries into the same dict would weaken its type contract.
- The input-class names are stable and class-derived (`f"{FilterSet.__name__}InputType"`); two connection fields whose types declare the same `FilterSet` resolve to the same input type (Apollo cache friendly) without registry collision.
- Each set family owns its own namespace — [`OrderSet`][glossary-orderset] at `orders.inputs`, the planned [`AggregateSet`][glossary-aggregateset] likewise — so responsibilities stay scoped and each matches Strawberry's `LazyType.resolve_type` semantics; collapsing them into the `TypeRegistry` would put heterogeneous namespaces in one place.
- `Meta.primary`'s ambiguity rules (`primary_for(model)`, `types_for(model)`) are model-keyed; the input-class namespace is name-keyed; no read-time predicate from one needs to walk the other.
- The lifecycle clauses make a test that builds a `FilterSet`, finalizes, asserts, calls `registry.clear()`, and rebuilds with a different filterset shape behave correctly: the ledger reset forces re-materialization, and each parked global is replaced in place by the rebuilt class.

### Alternatives considered (and rejected)

- **A private sidecar `dict[str, type]` registry in `filters.inputs`.** Rejected: Strawberry's `LazyType.resolve_type` cannot reach into a dict; the registry must coincide with the module's global namespace.
- **Single shared `TypeRegistry` mapping both `model → DjangoType` and `name → input_class`.** Rejected: heterogeneous key types weaken the contract; sibling set families would make the same dict grow more axes; and Strawberry's lazy mechanism still requires module globals.
- **Per-`DjangoType` input-class namespace (attached to the definition).** Rejected: the per-module namespace is the natural shape and matches Strawberry's `strawberry.lazy("module-path")` lookup.
- **Per-app input-class namespace (Django-app-scoped).** Rejected: Strawberry schemas span Django apps; the namespace's scope is the Strawberry schema, not the Django app.
- **No clear contract — let test fixtures recover ad hoc.** Rejected: a partial-finalize failure plus a fakeshop schema reload would collide on an already-materialized name; the lifecycle clauses are what make rerun and reload deterministic.

## Decision 10 — Joint `0.0.8` cut

Spec text: [Decision 10][spec-027-d10].

### Justification

- Each feature card lands self-contained code, tests, and docs; the version string is a release action, not a feature-card change.
- Letting each card of a release cohort bump the version would make several bumps compete for one number.
- The release is single-sourced in `__version__`, so the maintainer's cut touches one literal.

### Alternatives considered (and rejected)

- **Each card bumps independently.** Rejected: the cards land in arbitrary order, so the version would point at whichever card happened to merge last — fragile and surprising.
- **Block all cohort cards on a single integration commit.** Rejected: cards lose independence; review surface balloons.

## Decision 11 — `filter_input_type(FilterSet)` consumer helper

Spec text: [Decision 11][spec-027-d11].

### Justification

- Without a helper, consumers would spell out `Annotated["GalaxyFilterInputType", strawberry.lazy("django_strawberry_framework.filters.inputs")]` on every resolver — a long incantation that ties consumer code to the package's internal module path and bypasses the validation gate.
- A helper-returned `strawberry.LazyType` is the only consumer-facing shape that satisfies all three requirements: (a) it's a real Python annotation Strawberry collects when `@strawberry.field` wraps the resolver; (b) it defers resolution to schema-build time; (c) it points at a module Strawberry can import to resolve via `module.__dict__[name]`.
- Eager validation (`TypeError` at evaluation time for a non-`FilterSet`) catches misuse at the resolver-declaration site instead of letting Strawberry surface a more cryptic schema-build-time error.
- The `FilterInput[...]` spelling exists because a call is not a valid type expression: a type checker rejects `filter_input_type(MyFilter)` in an annotation but accepts the generic and enforces its `FilterSet` bound.
- [`DjangoConnectionField`][glossary-djangoconnectionfield] reads `Meta.filterset_class` and builds its `filter:` argument with the same helper, so there is one annotation-building path.

### Alternatives considered (and rejected)

- **No helper; consumers spell out `Annotated[...]` themselves.** Rejected: ties consumer code to the package's internal module path; bypasses validation; not the package's `Meta`-driven shape.
- **Helper returns `<FilterSet class>InputType` directly (a class).** Rejected: the class doesn't exist at module-load time — `finalize_django_types()` materializes it later. Returning a class at module-load time would force the helper to run the finalizer eagerly, contradicting the definition-order-independence contract.
- **Helper is a method on `FilterSet`: `GalaxyFilter.input_type()`.** Rejected: viable, but adds class-method surface to every `FilterSet` for one call site per resolver. The module-level form is the smaller import and the more discoverable doc entry.
- **No helper; only `DjangoConnectionField` exposes `filter:`.** Rejected: plain `@strawberry.field` resolvers need a working `filter:` argument independent of the connection field, and [Goals][spec-027-goals] item 5's REPL introspection presumes a consumer-facing path.

## Decision 12 — Live HTTP coverage strategy

Spec text: [Decision 12][spec-027-d12].

### Justification

- The live HTTP path exercises ORM cooperation, optimizer cooperation, and Relay GlobalID round-trips — three properties an in-process `schema.execute_sync(...)` test would miss without significant setup.
- The package-internal `tests/filters/` tree catches the edge cases (re-entry guard, error shapes, cache behavior) that a real query cannot reach without authoring filter classes that explicitly fail.

### Alternatives considered (and rejected)

- **Skip live HTTP coverage; cover everything via `tests/filters/`.** Rejected per [`AGENTS.md`][agents]'s live-HTTP-priority rule — any line a real GraphQL query against fakeshop reaches is covered over HTTP.
- **Cover everything via live HTTP; skip package-internal tests.** Rejected: re-entry, cache-behavior and error-surface paths are not reachable through normal consumer queries.

<!-- LINK DEFINITIONS -->

<!-- Root -->
[agents]: ../../../AGENTS.md
[goal-migration-shape]: ../../../GOAL.md#migration-shape
[goal]: ../../../GOAL.md
[pyproject]: ../../../pyproject.toml
[readme]: ../../../README.md
[start]: ../../../START.md

<!-- docs/ -->
[glossary-aggregateset]: ../../GLOSSARY.md#aggregateset
[glossary-configurationerror]: ../../GLOSSARY.md#configurationerror
[glossary-djangoconnectionfield]: ../../GLOSSARY.md#djangoconnectionfield
[glossary-metaprimary]: ../../GLOSSARY.md#metaprimary
[glossary-orderset]: ../../GLOSSARY.md#orderset
[glossary-queryset-diffing]: ../../GLOSSARY.md#queryset-diffing
[glossary]: ../../GLOSSARY.md

<!-- docs/SPECS/ -->
[next-step-8]: ../NEXT.md#step-8--archive-prior-specs-and-update-cross-references
[next]: ../NEXT.md
[spec-018]: ../spec-018-meta_primary-0_0_6.md
[spec-019]: ../spec-019-consumer_overrides_scalar-0_0_6.md
[spec-020]: ../spec-020-list_field-0_0_7.md
[spec-021]: ../spec-021-apps-0_0_7.md
[spec-022]: ../spec-022-export_schema-0_0_7.md
[spec-023]: ../spec-023-multi_db-0_0_7.md
[spec-025]: ../spec-025-scalar_map_helper-0_0_7.md
[spec-027-d10]: ../spec-027-filters-0_0_8.md#decision-10--joint-008-cut
[spec-027-d11]: ../spec-027-filters-0_0_8.md#decision-11--filter_input_typefilterset-consumer-helper
[spec-027-d12]: ../spec-027-filters-0_0_8.md#decision-12--live-http-coverage-strategy
[spec-027-d1]: ../spec-027-filters-0_0_8.md#decision-1--spec-filename-and-canonical-naming
[spec-027-d2]: ../spec-027-filters-0_0_8.md#decision-2--subpackage-layout-and-public-export-surface
[spec-027-d3]: ../spec-027-filters-0_0_8.md#decision-3--six-layer-lazy-resolution-pipeline
[spec-027-d4]: ../spec-027-filters-0_0_8.md#decision-4--upstream-primitives-parity-floor
[spec-027-d5]: ../spec-027-filters-0_0_8.md#decision-5--django-filter-as-the-foundation
[spec-027-d6]: ../spec-027-filters-0_0_8.md#decision-6--finalizer-phase-25-binding-seam--materialize-before-schema-ordering
[spec-027-d7]: ../spec-027-filters-0_0_8.md#decision-7--metafilterset_class-promotion-gate
[spec-027-d8]: ../spec-027-filters-0_0_8.md#decision-8--relation-permission-cascade--get_queryset-cooperation
[spec-027-d9]: ../spec-027-filters-0_0_8.md#decision-9--input-class-namespace-vs-typeregistry-and-lifecycle
[spec-027-goals]: ../spec-027-filters-0_0_8.md#goals
[spec-027-non-goals]: ../spec-027-filters-0_0_8.md#non-goals
[spec-027]: ../spec-027-filters-0_0_8.md

<!-- docs/builder/ -->

<!-- django_strawberry_framework/ -->
[base]: ../../../django_strawberry_framework/types/base.py
[filters]: ../../../django_strawberry_framework/filters/

<!-- tests/ -->

<!-- examples/ -->
[fakeshop-test-library]: ../../../examples/fakeshop/test_query/test_library_api.py

<!-- scripts/ -->

<!-- .venv/ -->

<!-- External -->

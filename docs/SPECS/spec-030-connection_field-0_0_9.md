# Spec: `DjangoConnectionField` (Relay connection field) — `DjangoConnection[T]`, sidecar-derived `filter:` / `orderBy:` arguments, opt-in `totalCount`

Shipped in `0.0.9` (card [`DONE-030-0.0.9`][kanban]). The card is the **central read-side primitive** for the package's Relay surface: every Layer-3 argument (filter, order, and later search / aggregate / field-selection) composes through this one field, and the [Full Relay story][kanban] ([`DONE-032-0.0.9`][kanban]) builds directly on it. The [Slice checklist](#slice-checklist) stays unticked because the `Status:` line is the completion source of truth (the shipped-spec convention); the [Current state](#current-state) section maps where the surface lives in the package.

Status: **SHIPPED (`0.0.9`)** — card [`DONE-030-0.0.9`][kanban], released under the [`CHANGELOG.md`][changelog] `## [0.0.9]` heading. Five slices: Slice 1 (the [`DjangoConnection`][glossary-djangoconnection]`[T]` base + the per-target **concrete** connection classes that carry the opt-in `totalCount`, the `Meta.connection` key validated AND stored on [`DjangoTypeDefinition`][definition], and the `first` + `last` guard the package implements itself), Slice 2 (the [`DjangoConnectionField`][glossary-djangoconnectionfield] factory + the field argument table that publishes the sidecar-derived `filter:` / `orderBy:` arguments + the visibility→filter→order→default-order composition pipeline + the consumer-`resolver=` contract + the optimizer cooperation point + sync/async paths), Slice 3 (the optimizer cooperation the field owns and the nested-connection planning boundary the sibling [`DONE-033-0.0.9`][kanban] card owns), Slice 4 (live HTTP coverage on a Relay-Node-shaped fakeshop type **and** the public export), and Slice 5 (doc updates + the card-completion wrap).

Owner: package maintainer.

Predecessors: [`spec-029-consumer_dx_cleanup-0_0_9.md`][spec-029] (its [Decision 3][spec-029] singleton-factory `extensions=` form is the construction shape every example schema in this spec uses); [`spec-028-orders-0_0_8.md`][spec-028] (the [`OrderSet`][glossary-orderset] subsystem whose [`order_input_type`][glossary-order_input_type] helper, `apply_sync` / `apply_async` pair, and `_helper_referenced_ordersets` orphan-validation ledger this card's `orderBy:` argument reuses); [`spec-027-filters-0_0_8.md`][spec-027] (the [`FilterSet`][glossary-filterset] subsystem whose [`filter_input_type`][glossary-filter_input_type] helper and `apply_sync` / `apply_async` pair this card's `filter:` argument reuses, and whose [Decision 8][spec-027] `get_queryset` cooperation contract this card's composition order extends to the connection-pagination case); [`spec-020-list_field-0_0_7.md`][spec-020] (the [`DjangoListField`][glossary-djangolistfield] non-Relay sibling — the closest existing analogue: a PascalCase factory function returning a Strawberry field, with the same `get_queryset`-applying sync/async resolver wrappers and the same `Manager` / `QuerySet` / iterable consumer-resolver contract this card extends to the Relay shape, and whose [Decision 8][spec-020] explicitly scoped the connection field out to this card); [`spec-015-relay_interfaces-0_0_5.md`][spec-015] (the [Relay Node integration][glossary-relay-node-integration] foundation — `Meta.interfaces = (relay.Node,)`, the injected `resolve_*` defaults, `id: GlobalID!` suppression, and [`SyncMisuseError`][glossary-syncmisuseerror] — that the connection field's per-edge node resolution and visibility-hook cooperation build on). [`docs/GLOSSARY.md`][glossary] carries [`DjangoConnectionField`][glossary-djangoconnectionfield], [`DjangoConnection`][glossary-djangoconnection], [`Meta.connection`][glossary-metaconnection], and [Connection-aware optimizer planning][glossary-connection-aware-optimizer-planning] entries; this card ships the first three, and the fourth belongs to [`DONE-033-0.0.9`][kanban].

Each Decision's justification and the alternatives it rejected live in the rationale companion [`docs/SPECS/appx/spec-030-connection_field-0_0_9-rationale.md`][spec-030-rationale].

## Key glossary references

Skim these [`docs/GLOSSARY.md`][glossary] entries first — they anchor the vocabulary used throughout the spec:

- [`DjangoConnectionField`][glossary-djangoconnectionfield] — the Relay-style connection field this card ships: `edges` / `node` / `pageInfo` / `totalCount`, cursor pagination, and `filter:` / `orderBy:` arguments flowing into the wrapped type's [`Meta.filterset_class`][glossary-metafilterset_class] / [`Meta.orderset_class`][glossary-metaorderset_class]. Shipped (`0.0.9`).
- [`DjangoConnection`][glossary-djangoconnection] — the generic `DjangoConnection[T]` base the consumer annotates; the concrete per-target connection class the factory resolves it to carries the opt-in `totalCount` ([Decision 4](#decision-4--djangoconnectiont-base-plus-per-target-concrete-connection-classes)). Shipped (`0.0.9`).
- [Relay Node integration][glossary-relay-node-integration] — the shipped `0.0.5` foundation (`Meta.interfaces = (relay.Node,)`, injected `resolve_*` defaults, `id: GlobalID!`). A `DjangoConnectionField` is only meaningful over a Relay-Node-shaped [`DjangoType`][glossary-djangotype]; the connection's `edges { node }` are that type's nodes.
- [`Meta.interfaces`][glossary-metainterfaces] — the key that declares `relay.Node`; [Decision 8](#decision-8--metaconnection-opt-in-key-stored-on-the-definition) rejects `Meta.connection` on a non-Relay-Node type (the type must be Relay-Node-shaped — `relay.Node` in `Meta.interfaces`, or direct `relay.Node` inheritance).
- [`Meta.connection`][glossary-metaconnection] — the type-level Relay connection options key this card ships; it accepts `{"total_count": bool}`, requires a Relay-Node-shaped type (`relay.Node` in [`Meta.interfaces`][glossary-metainterfaces] or direct inheritance), and drives the per-target connection class's `totalCount` shape.
- [`Meta.cursor_field`][glossary-metacursor_field] — the keyset-cursor opt-in (`0.0.14`): declared on a Relay-Node-shaped type, it switches every connection over that type from Strawberry's offset cursors to the package's encrypted value cursors. Its contract is the [Keyset cursors](#keyset-cursors-metacursor_field) section.
- [`FilterSet`][glossary-filterset] / [`filter_input_type`][glossary-filter_input_type] / [`Meta.filterset_class`][glossary-metafilterset_class] — the shipped filter subsystem the connection field's `filter:` argument is auto-derived from; the field reuses the `apply_sync` / `apply_async` classmethod pair and the `filter_input_type` `LazyType` machinery, published through the field's argument table ([Decision 6](#decision-6--sidecar-derived-arguments-via-the-fields-argument-table)).
- [`OrderSet`][glossary-orderset] / [`order_input_type`][glossary-order_input_type] / [`Meta.orderset_class`][glossary-metaorderset_class] / [`Ordering`][glossary-ordering] — the shipped ordering subsystem the `orderBy:` argument is auto-derived from; the list-shaped `orderBy: [<T>OrderInputType!]` argument is the multi-field tie-breaker mechanism.
- [`RelatedFilter`][glossary-relatedfilter] / [`RelatedOrder`][glossary-relatedorder] — the cross-relation traversal primitives whose active-branch [`get_queryset`][glossary-get_queryset-visibility-hook] scoping the connection field inherits unchanged when it routes input through `apply_sync` / `apply_async`.
- [`get_queryset` visibility hook][glossary-get_queryset-visibility-hook] — runs FIRST in the connection field's composition pipeline ([Decision 7](#decision-7--composition-pipeline-visibilityfilterorderdefault-orderoptimizer)); the visibility scope is what filter, order, the default ordering, and the cursor slice all narrow, never widen.
- [`DjangoOptimizerExtension`][glossary-djangooptimizerextension] / [Plan cache][glossary-plan-cache] / [`only()` projection][glossary-only-projection] / [FK-id elision][glossary-fk-id-elision] / [Queryset diffing][glossary-queryset-diffing] / [Strictness mode][glossary-strictness-mode] — the optimizer surface the connection field cooperates with. Because the schema middleware cannot see the queryset behind Strawberry's connection slicing, the field **owns its own cooperation point** via an optimizer helper ([Decision 11](#decision-11--the-connection-field-owns-its-optimizer-cooperation-point)), and that point derives the node type's plan from the `edges { node { ... } }` selections. Windowed planning of a **nested** `<field>Connection` reached under `edges { node { … } }` is [Connection-aware optimizer planning][glossary-connection-aware-optimizer-planning], the sibling [`DONE-033-0.0.9`][kanban] card.
- [Connection-aware optimizer planning][glossary-connection-aware-optimizer-planning] — the sibling [`DONE-033-0.0.9`][kanban] card that teaches the walker to recognize and window-plan **nested** connection selections; it plugs into the cooperation point this card wires, so it is a walker change, not a connection-field retrofit.
- [`DjangoListField`][glossary-djangolistfield] — the shipped non-Relay `list[T]` sibling whose factory-function mechanism ([Decision 5](#decision-5--factory-function-mechanism-meta-only-derivation)), `get_queryset`-applying sync/async resolver wrappers, and `Manager` / `QuerySet` / iterable consumer-resolver contract ([Decision 7](#decision-7--composition-pipeline-visibilityfilterorderdefault-orderoptimizer)) this card extends to the Relay shape.
- [`DjangoNodeField`][glossary-djangonodefield] — the root single-node lookup field; **not** this card's surface — it belongs to the [Full Relay story][kanban] ([`DONE-032-0.0.9`][kanban]), which ships it in [`django_strawberry_framework/relay.py`][relay-root]. Cited because it shares the finalizer auto-trigger seam this card declines to build ([Decision 12](#decision-12--no-auto-trigger-of-finalize_django_types-for-009)).
- [`finalize_django_types`][glossary-finalize_django_types] — the single-threaded schema-setup synchronization point; the connection field is constructed at schema-build time and does NOT auto-trigger it ([Decision 12](#decision-12--no-auto-trigger-of-finalize_django_types-for-009)).
- [`ConfigurationError`][glossary-configurationerror] — raised at type-creation / field-construction time for the connection field's static validation failures (`Meta.connection` malformed or on a non-Relay type, a non-`DjangoType` target). The runtime `first` + `last` rejection is a `GraphQLError`, not a `ConfigurationError` (see [Decision 3](#decision-3--build-on-strawberrys-native-relay-machinery-but-own-the-first--last-guard)).
- [`DjangoType`][glossary-djangotype] / [`Meta.primary`][glossary-metaprimary] — the type the field wraps; the [`Meta.primary`][glossary-metaprimary] multi-type rule governs which type a relation-as-connection upgrade resolves to (the upgrade itself is [`DONE-032-0.0.9`][kanban]'s job, out of scope here).
- [`SyncMisuseError`][glossary-syncmisuseerror] — the typed marker the shared visibility helpers ([`utils/querysets.py`][querysets]) raise when a sync resolver context meets an async `get_queryset`; the connection field's sync path inherits this contract ([Decision 7](#decision-7--composition-pipeline-visibilityfilterorderdefault-orderoptimizer)).
- [`strawberry_config`][glossary-strawberry_config] — the scalar-map factory every example schema in this spec passes to `strawberry.Schema(...)` alongside the singleton-factory [`DjangoOptimizerExtension`][glossary-djangooptimizerextension].
- [Public exports][glossary-public-exports] / [Definition-order independence][glossary-definition-order-independence] — the package-surface and schema-finalization backdrop for Slice 4's `__init__.py` promotion and the [Decision 12](#decision-12--no-auto-trigger-of-finalize_django_types-for-009) no-auto-finalize posture.
- [`Meta.model`][glossary-metamodel] / [`Meta.fields`][glossary-metafields] / [`Meta.exclude`][glossary-metaexclude] / [`Meta.name`][glossary-metaname] / [`Meta.description`][glossary-metadescription] / [`Meta.nullable_overrides`][glossary-metanullable_overrides] / [`Meta.required_overrides`][glossary-metarequired_overrides] — the shipped baseline `DjangoType` `Meta` keys framing why the new `Meta.connection` key is added directly to `ALLOWED_META_KEYS` and stored on the definition.
- [Relation handling][glossary-relation-handling] — the relation-field behavior a connection field composes beside; the relation-as-Connection upgrade over it (and the `Meta.relation_shapes` opt-out that governs which relations take it) is the sibling Full Relay story's surface, not this card's.

Dependency and forward-composition surfaces a reader will hit:

- [`Meta.search_fields`][glossary-metasearch_fields] (planned for `0.1.2`) — the field generates no `search:` argument.
- [`FieldSet`][glossary-fieldset] / [`Meta.fields_class`][glossary-metafields_class] (planned for `0.1.1`) — field-selection composition; out of scope here.
- [`AggregateSet`][glossary-aggregateset] / [`Meta.aggregate_class`][glossary-metaaggregate_class] / [`RelatedAggregate`][glossary-relatedaggregate] (planned for `0.1.3`) — the `aggregates` connection argument; out of scope.
- [`apply_cascade_permissions`][glossary-apply_cascade_permissions] (`0.0.10`) — the connection field reaches permissions through [`get_queryset`][glossary-get_queryset-visibility-hook]: a hook that applies the cascade narrows both `edges` and `totalCount` (`examples/fakeshop/test_query/test_connection_fields_api.py::test_connection_over_cascading_type_narrows_edges_and_total_count`).
- [Multi-database cooperation][glossary-multi-database-cooperation] — the connection field's queryset flows through the same `.using(alias)` `_db`-preservation contract; no new multi-db surface here.
- [`OptimizerHint`][glossary-optimizerhint] / [`Meta.optimizer_hints`][glossary-metaoptimizer_hints] — per-relation overrides on the wrapped type; `apply_connection_optimization` honors them exactly as the middleware path does.
- [Cross-subsystem invariants][glossary-cross-subsystem-invariants] — the `1.0.0` rule that every Layer-3 argument composes with the optimizer; this card is the field through which that composition runs.

Project conventions to follow:

- [`AGENTS.md`][agents] — the test-placement rule (package tests under `tests/` mirroring source; example-project non-HTTP tests under `examples/fakeshop/tests/` and the per-app `examples/fakeshop/apps/<app>/tests/`; live HTTP tests under `examples/fakeshop/test_query/`); the live-HTTP-priority coverage rule; the settings-keys rule (add a settings key only when a feature needs it).
- [`CONTRIBUTING.md`][contributing] — 100% coverage target; coverage is earned through fakeshop live-HTTP flows where practical and package-internal `tests/test_connection.py` where the path is unreachable from a live query.
- [`docs/TREE.md`][tree] — the connection field is the flat module [`django_strawberry_framework/connection.py`][connection], with the flat test file [`tests/test_connection.py`][test-connection].
- [`START.md`][start] — markdown link convention (reference-style for cross-file links, all defs at the bottom under the 10 canonical group headers); the "Strawberry = engine; DRF = shape" rule ([Decision 3](#decision-3--build-on-strawberrys-native-relay-machinery-but-own-the-first--last-guard) builds on Strawberry's relay, not a hand-rolled one); the "fork a subsystem to its own spec when a slice passes ~one module" advice ([Decision 14](#decision-14--connectionpy-module-and-the-public-export-gate)).

## Slice checklist

**Five slices: four sequential functional slices (1→2→3→4, each builds on the prior) plus a doc + card-completion wrap (5).** Boxes stay unticked because the `Status:` line is the completion source of truth (the shipped-spec convention).

- [ ] Slice 1: `DjangoConnection[T]` base + per-target concrete connection classes + `Meta.connection` validated and stored on the definition + the `first` + `last` guard (per [Decision 3](#decision-3--build-on-strawberrys-native-relay-machinery-but-own-the-first--last-guard) / [Decision 4](#decision-4--djangoconnectiont-base-plus-per-target-concrete-connection-classes) / [Decision 8](#decision-8--metaconnection-opt-in-key-stored-on-the-definition))
  - [ ] Ship [`django_strawberry_framework/connection.py`][connection] with a generic `DjangoConnection[NodeType]` subclass of [`strawberry.relay.ListConnection`][strawberry-relay] that has **no** `totalCount` field and overrides `resolve_connection` to raise a `GraphQLError` when both `first` and `last` are supplied (the guard Strawberry's `SliceMetadata.from_arguments` does NOT provide), then dispatches the prepared source — an ordinary offset queryset delegates to `super().resolve_connection(...)`; a keyset-cursor source routes to the package's own slicer instead (per [Decision 9](#decision-9--cursor-encoding-delegated-to-strawberry-keyset-cursors-are-a-separate-opt-in)).
  - [ ] A cached factory `_connection_type_for(target_type, definition)` that returns the connection class for a node type: always a generated concrete subclass of `DjangoConnection[target_type]` named `<TypeName>Connection` (e.g. `GenreTypeConnection`) from the node type's canonical GraphQL type name ([`Meta.name`][glossary-metaname] when set, else the Python `__name__`), declaring `total_count: int` and selection-gating + capturing the count when the type opts in, and adding nothing over the base when it does not. The schema is never handed the generic `DjangoConnection[target_type]` alias itself — Strawberry specializes an alias into a `DjangoConnection` subclass under the same `<TypeName>Connection` name that keeps the `first` + `last` guard but mints offset cursors and declares no `totalCount`. Cache keyed on `target_type` (one connection shape per node type — no per-field override, per [Decision 5](#decision-5--factory-function-mechanism-meta-only-derivation), so no naming/caching ambiguity); a cold cache generates the class from the caller's definition and a warm hit returns the cached class. `registry.clear()` empties it.
  - [ ] The `total_count` resolver reads a private instance attribute set by `resolve_connection`; the value is the **post-filter pre-slice** cardinality of `nodes`, captured **only when `totalCount` is in the selection set** (per [Decision 4](#decision-4--djangoconnectiont-base-plus-per-target-concrete-connection-classes)) and attached to the connection instance. An ordinary offset queryset is counted with sync `.count()` / async `.acount()` around the delegation to super; a prepared source that already carries its own count reads it from there rather than issuing a second query.
  - [ ] [`django_strawberry_framework/types/base.py::ALLOWED_META_KEYS`][base] contains `"connection"` (a public key of its own — NOT a [`DEFERRED_META_KEYS`][base] promotion, the [`spec-029`][spec-029] [Decision 6][spec-029] rule). A `_validate_connection` helper (called from [`_validate_meta`][base], structurally modeled on the sidecar gate in `_validate_meta`) shape-checks the dict (`{"total_count": bool}` only; a non-dict value, an unknown sub-key, and a non-bool `total_count` each raise) and gates `Meta.connection` to a Relay-Node-shaped type via the `relay_shaped` bool ([`_is_relay_shaped`][base], computed once in [`_validate_meta`][base] from `cls` + the validated interfaces) — accepting both `relay.Node` in `Meta.interfaces` and direct `relay.Node` inheritance, the same single predicate the field guard uses. The normalized value is **stored on [`DjangoTypeDefinition`][definition]** (a `connection` slot) so the factory and the connection-class generator can read it (per [Decision 8](#decision-8--metaconnection-opt-in-key-stored-on-the-definition)).
  - [ ] Package coverage: [`tests/test_connection.py`][test-connection] (the `DjangoConnection[T]` shape; the `first` + `last` `GraphQLError` guard; `<TypeName>Connection` generation + caching; `totalCount` present-only-when-opted-in and counted-only-when-selected). [`tests/types/test_base.py`][test-types-base] gains the `"connection"`-in-`ALLOWED_META_KEYS` / not-in-`DEFERRED_META_KEYS` assertion, the `_validate_connection` failure modes, and the `definition.connection` storage assertion.
- [ ] Slice 2: `DjangoConnectionField` factory + sidecar argument table + composition pipeline + consumer-resolver contract + optimizer cooperation point + sync/async (per [Decision 5](#decision-5--factory-function-mechanism-meta-only-derivation) / [Decision 6](#decision-6--sidecar-derived-arguments-via-the-fields-argument-table) / [Decision 7](#decision-7--composition-pipeline-visibilityfilterorderdefault-orderoptimizer) / [Decision 11](#decision-11--the-connection-field-owns-its-optimizer-cooperation-point))
  - [ ] `DjangoConnectionField(target_type, *, resolver=None, description=None, deprecation_reason=None, directives=())` PascalCase factory (Meta-only derivation — no `filters=` / `order=` / `total_count=` kwargs, per [Decision 5](#decision-5--factory-function-mechanism-meta-only-derivation)) running the four [`DjangoListField`][glossary-djangolistfield]-style guards (`truth.is_type` → `issubclass(DjangoType)` → own-class `definition.origin is target_type` → callable resolver) plus a Relay-Node-shaped guard, all single-sited in [`list_field.py::_validate_relay_djangotype_target`][list-field] (shared with the node fields). The Relay guard reuses the canonical `_is_relay_shaped(target_type, definition.interfaces)` predicate — accepting both the declared `Meta.interfaces` tuple and direct `relay.Node` inheritance (`class Foo(DjangoType, relay.Node)`), the same single definition the `Meta.connection` gate uses (per [Decision 5](#decision-5--factory-function-mechanism-meta-only-derivation)). A non-Relay target raises [`ConfigurationError`][glossary-configurationerror]. `directives=` passes through [`utils/directives.py::validated_field_directives`][directives], the gate every field factory shares. Returns `relay.connection(_connection_type_for(target_type, definition), resolver=<synthesized>, description=…, …)`.
  - [ ] Set the field's `StrawberryField.arguments` to `filter: filter_input_type(FS) | None = None` when the type declares [`Meta.filterset_class`][glossary-metafilterset_class] and `order_by: list[order_input_type(OS)] | None = None` when it declares [`Meta.orderset_class`][glossary-metaorderset_class] (the same shapes the hand-written filter/order resolvers use), so `ConnectionExtension.apply` appends its pagination arguments after them; `ConnectionExtension` forwards these non-pagination kwargs to the resolver's `**kwargs`, and the resolver's `Iterable[T]` return annotation is the one `ConnectionExtension.apply` reads. Register the referenced FilterSet/OrderSet against the existing `_helper_referenced_filtersets` / `_helper_referenced_ordersets` ledgers so [`finalize_django_types`][glossary-finalize_django_types] orphan validation stays honest — calling `filter_input_type` / `order_input_type` to build the annotations IS the registration, so no separate `.add(...)` is wanted. Import both helpers **at call time** (inside the argument builder), never at module scope: [`connection.py`][connection] is reached by a bare `import django_strawberry_framework` through [`__init__.py`][package-init], so a module-level import would eagerly pull in the `filters` / `orders` subpackages and break the lazy-subpackage contract. The `search:` argument is NOT generated (search is `0.1.2`).
  - [ ] The resolver runs the composition pipeline: build the base queryset (default [`utils/querysets.py::base_queryset`][querysets] over the captured `definition.model`, or the consumer `resolver=` return with the [Decision 7](#decision-7--composition-pipeline-visibilityfilterorderdefault-orderoptimizer) `Manager` / `QuerySet` / unsliced / iterable contract) → `target_type.get_queryset(qs, info)` (visibility) → `FilterSet.apply_*` (if `filter` given, or the set has a `required` own filter) → `OrderSet.apply_*` (if `order_by` given) → **deterministic total ordering** (append the pk as a terminal tiebreaker — resolving the effective ordering from `qs.query.order_by` or `model._meta.ordering` — so the cursors index a unique total order in ALL cases, unless the ordering already ends in a unique non-nullable column; a supplied `orderBy` / model `Meta.ordering` is preserved with the pk appended) → **apply the optimizer plan helper** → return the queryset. `ConnectionExtension` then slices it. Sync and async paths mirror [`DjangoListField`][glossary-djangolistfield], reusing [`utils/querysets.py`][querysets]'s `apply_type_visibility_sync` / `apply_type_visibility_async` and `apply_sidecar_sync` / `apply_sidecar_async`; a sync context meeting an async `get_queryset` raises [`SyncMisuseError`][glossary-syncmisuseerror].
  - [ ] The plan-application logic lives in a reusable core on the optimizer extension, [`DjangoOptimizerExtension.apply_to`][optimizer-extension], which takes `target_type` / `target_model` directly rather than inferring them from `info.return_type`; the middleware's `_optimize` resolves the return type and delegates to it, so both paths share one plan-application implementation. The connection field calls it through [`optimizer/extension.py::apply_connection_optimization`][optimizer-extension] before slicing (per [Decision 11](#decision-11--the-connection-field-owns-its-optimizer-cooperation-point)). The middleware path stays behavior-identical for non-connection fields.
  - [ ] Package coverage: [`tests/test_connection.py`][test-connection] extends — constructor guards; argument presence/absence by sidecar declaration; the four consumer-resolver cases (`Manager` coercion, `QuerySet` pipeline, iterable-without-sidecar-input, iterable-with-sidecar-input error); deterministic total ordering (unordered → pk order; supplied non-unique `orderBy` → `orderBy, pk`; `Meta.ordering` over a non-unique column preserved + pk appended, NOT clobbered to pk-only; an already-unique terminal left alone — [`optimizer/plans.py::ends_in_unique_column`][optimizer-plans]); composition order (visibility before filter before order before total-order before plan before slice); sync + async dispatch; `SyncMisuseError` on async-`get_queryset`-in-sync.
- [ ] Slice 3: verify optimizer cooperation; bound the connection-aware-planning gap (per [Decision 11](#decision-11--the-connection-field-owns-its-optimizer-cooperation-point))
  - [ ] Tests that a root `DjangoConnectionField`'s pre-slice queryset is run through the extracted helper — the cooperation point the field owns, NOT the middleware: the field publishes an [`OptimizationPlan`][glossary-djangooptimizerextension] to `info.context` before the slice (which the schema middleware never does for a connection field, since it cannot reach the queryset behind `ConnectionExtension`). The plan is derived from the **node-level** selections, because [`apply_connection_optimization`][optimizer-extension] defaults its `selection_extractor` to the `edges { node { ... } }` navigator, so the walker receives the same child-selection list a [`DjangoListField`][glossary-djangolistfield] over that node type would: a root connection plans `select_related` for a selected to-one relation, `prefetch_related` for a selected many-side relation, and the [`only()`][glossary-only-projection] projection for the selected scalars. The plan is applied only when a [`DjangoOptimizerExtension`][glossary-djangooptimizerextension] is installed for the execution and `target_type` has a registered model (per [Decision 11](#decision-11--the-connection-field-owns-its-optimizer-cooperation-point)).
  - [ ] Name the planning boundary this card does NOT cross: a **nested** `<field>Connection` reached under `edges { node { relConnection { ... } } }` is window-planned by the sibling [`DONE-033-0.0.9`][kanban] card, which plugs into this card's cooperation point (a walker change, not a field retrofit) and owns its own fallback shapes. No silent cap — the ownership split is named in [`docs/GLOSSARY.md`][glossary] and [Edge cases and constraints](#edge-cases-and-constraints).
  - [ ] Package coverage: a [Strictness mode][glossary-strictness-mode] `"raise"` assertion that a genuinely unplanned relation access reached through a connection's `edges { node }` response path still surfaces as an N+1 (the connection response shape does not blind the strictness detector); a no-regression check that the middleware path still builds and applies its plan through the shared `apply_to` core (`tests/optimizer/test_extension.py::test_optimize_delegates_to_the_shared_apply_to_core`).
- [ ] Slice 4: live HTTP coverage on a Relay-Node-shaped fakeshop type + public-export promotion (per [Decision 7](#decision-7--composition-pipeline-visibilityfilterorderdefault-orderoptimizer) / [Decision 14](#decision-14--connectionpy-module-and-the-public-export-gate) / the card DoD)
  - [ ] Export `DjangoConnectionField` / `DjangoConnection` from the [`django_strawberry_framework/__init__.py`][package-init] public surface, in the same slice as the live usage that proves the public shape (per [Decision 14](#decision-14--connectionpy-module-and-the-public-export-gate)).
  - [ ] A root `DjangoConnectionField` over the [`library`][fakeshop-library-schema] `GenreType` (Relay-Node-shaped with both [`Meta.filterset_class`][glossary-metafilterset_class] and [`Meta.orderset_class`][glossary-metaorderset_class] declared, and `Meta.connection = {"total_count": True}`), exposed on the `library` `Query` as `all_library_genres_connection: DjangoConnection[GenreType] = DjangoConnectionField(GenreType)`, imported from the public surface.
  - [ ] Live HTTP tests in [`examples/fakeshop/test_query/test_library_api.py`][fakeshop-test-library]: (a) a full round-trip requesting `edges { node { id name } } pageInfo { hasNextPage endCursor } totalCount` with `filter:` + `orderBy:` + `first:` + `after:` asserting correct pagination, ordering, and `totalCount` on the unpaginated post-filter set; (b) the `first` + `last` `GraphQLError` path; (c) a `first: 0` empty-edges + `pageInfo` shape; (d) a query that omits `totalCount` and asserts the response is correct with no count query issued, plus the directive-excluded spelling of the same gate (`@skip` / `@include` on the field or its fragment wrapper) with a keep-resolving control (the selection-gating contract); (e) two aliases of the connection with different `filter:` values asserting independent `totalCount`s (the per-instance-count contract).
- [ ] Slice 5: doc updates + card-completion wrap
  - [ ] [`docs/GLOSSARY.md`][glossary]: [`DjangoConnectionField`][glossary-djangoconnectionfield], [`DjangoConnection`][glossary-djangoconnection], and [`Meta.connection`][glossary-metaconnection] read `shipped (0.0.9)` in the [Index][glossary-index] table and entry bodies; `Meta.connection` describes the `{"total_count": bool}` shape and the Relay-Node requirement and is listed in the Index plus the "Relay" / "Type generation" [Browse by category][glossary] rows. The [Connection-aware optimizer planning][glossary-connection-aware-optimizer-planning] entry is [`DONE-033-0.0.9`][kanban]'s.
  - [ ] [`docs/README.md`][docs-readme]: a `DjangoConnectionField` section covering the sidecar-derived `filter:` / `orderBy:` arguments and opt-in `totalCount`.
  - [ ] [`docs/TREE.md`][tree]: [`connection.py`][connection] in the on-disk package layout and the mirrored [`tests/test_connection.py`][test-connection].
  - [ ] [`TODAY.md`][today] and [`README.md`][readme]: the products examples declare their root fields with `DjangoConnectionField`.
  - [ ] [`CHANGELOG.md`][changelog]: `### Added` bullets for `DjangoConnectionField` / `DjangoConnection` / `Meta.connection` under `## [0.0.9]`.
  - [ ] [`KANBAN.md`][kanban]: the card is [`DONE-030-0.0.9`][kanban], its spec reference pointing at [`docs/SPECS/spec-030-connection_field-0_0_9.md`][spec-030] (this document).

## Problem statement

Without a Relay-shaped **connection field**, a consumer who wants paginated, cursor-based access to a model collection has two options: a non-Relay [`DjangoListField`][glossary-djangolistfield] (no `edges` / `pageInfo` / `totalCount`, no cursor pagination), or a hand-written `@strawberry.field` resolver that constructs a `relay.ListConnection` by hand AND re-wires the `filter:` / `orderBy:` arguments from the type's sidecars by hand. The second is exactly the boilerplate this package exists to eliminate.

Both upstreams ship this primitive. `graphene-django` (via `django-graphene-filters`) ships `AdvancedDjangoFilterConnectionField` — one declaration (`all_object_types = AdvancedDjangoFilterConnectionField(ObjectTypeNode)`) exposes the type's declared filter / order sidecars as connection arguments plus Relay pagination. `strawberry-graphql-django` ships `strawberry_django.connection()` over a `ListConnectionWithTotalCount` (a concrete `relay.ListConnection` subclass per node shape). This card is the package's Strawberry-native, `class Meta`-driven equivalent: `all_genres: DjangoConnection[GenreType] = DjangoConnectionField(GenreType)` reads the per-type [`Meta.filterset_class`][glossary-metafilterset_class] / [`Meta.orderset_class`][glossary-metaorderset_class] declarations and generates the `filter:` / `orderBy:` arguments identically, with cursor pagination and an opt-in `totalCount` on top — no hand-written list resolver, no parallel argument declarations.

It is the **central read-side primitive**: every Layer-3 argument composes through this field. Filtering and ordering are consumed today; field-selection ([`FieldSet`][glossary-fieldset], planned for `0.1.1`), search ([`Meta.search_fields`][glossary-metasearch_fields], planned for `0.1.2`), and aggregation ([`AggregateSet`][glossary-aggregateset], planned for `0.1.3`) layer on it. The [Full Relay story][kanban] ([`DONE-032-0.0.9`][kanban]) builds on it and [Connection-aware optimizer planning][glossary-connection-aware-optimizer-planning] ([`DONE-033-0.0.9`][kanban]) plugs into it, so the field's seams — the composition pipeline, the sidecar-argument injection, the **optimizer cooperation point** (which cannot ride the middleware because Strawberry's connection slicing hides the queryset), the per-shape connection type, and the finalizer-trigger posture — are load-bearing for the whole Relay surface and everything Layer-3 after it.

## Current state

Where the surface lives (Strawberry behavior checked against the `uv.lock`-resolved release):

- [`django_strawberry_framework/connection.py`][connection] — `DjangoConnection`, `DjangoConnectionField`, the cached `_connection_type_for(target_type, definition)` generator, the composition pipeline (`_pipeline_sync` / `_pipeline_async` sharing the `_finalize_queryset` tail, colored per call by `_pipeline_for_executor` for every sync-shaped field resolver and by `_relation_pipeline` for a synthesized `<field>Connection` sibling), and `_connection_arguments`. The same module carries the windowed nested-connection path ([`DONE-033-0.0.9`][kanban]) and dispatches keyset-mode sources to [`keyset.py`][keyset]. Both public names are exported from [`django_strawberry_framework/__init__.py`][package-init].
- [`list_field.py::_validate_relay_djangotype_target`][list-field] — the constructor guards the connection field shares with the node fields.
- [`types/base.py`][base] — `"connection"` in `ALLOWED_META_KEYS`, `_validate_connection`, and `_is_relay_shaped`; [`DjangoTypeDefinition`][definition] stores the validated value on its `connection` slot.
- [`utils/querysets.py`][querysets] — `base_queryset`, the sealed visibility helpers `apply_type_visibility_sync` / `apply_type_visibility_async`, the sidecar seal `apply_sidecar_sync` / `apply_sidecar_async`, and `prepared_resolver_source`, all shared with [`DjangoListField`][glossary-djangolistfield].
- [`optimizer/extension.py`][optimizer-extension] — `apply_connection_optimization` and the shared `DjangoOptimizerExtension.apply_to` core; [`optimizer/plans.py`][optimizer-plans] — `effective_connection_order`, `deterministic_order`, and `ends_in_unique_column`, the ordering rule plan time and resolve time share.
- Strawberry's [`relay.connection()`][strawberry-relay] installs `ConnectionExtension`, whose `resolve` calls the inner resolver and immediately `connection_type.resolve_connection(...)`, so the schema middleware sees a connection object, never the pre-slice queryset ([Decision 11](#decision-11--the-connection-field-owns-its-optimizer-cooperation-point)). `ConnectionExtension.resolve` takes the four pagination args keyword-only and forwards the remaining `**kwargs` (`filter` / `order_by`) to the inner resolver. `SliceMetadata.from_arguments` validates negative and over-`max_results` page sizes but does **not** reject `first` + `last` together, and it checks only an offset cursor's prefix, not the position it decodes to ([Decision 3](#decision-3--build-on-strawberrys-native-relay-machinery-but-own-the-first--last-guard)).

## Goals

1. Ship [`DjangoConnectionField`][glossary-djangoconnectionfield] — a Relay-style connection field over a Relay-Node-shaped [`DjangoType`][glossary-djangotype] with `edges` / `node` / `pageInfo` / `totalCount`, `first` / `after` / `last` / `before` cursor pagination (with a package-owned `first` + `last` guard), and `filter:` / `orderBy:` arguments injected from the wrapped type's [`Meta.filterset_class`][glossary-metafilterset_class] / [`Meta.orderset_class`][glossary-metaorderset_class] via the resolver signature — with no hand-written list resolver and no parallel argument declarations (Slices 1–2).
2. Ship the [`DjangoConnection`][glossary-djangoconnection]`[T]` base plus per-target concrete connection classes that carry the opt-in `totalCount` (counted only when selected, attached to the connection instance), gated by the `Meta.connection = {"total_count": True}` key stored on [`DjangoTypeDefinition`][definition] (Slice 1).
3. Pin the composition pipeline — [`get_queryset`][glossary-get_queryset-visibility-hook] (visibility) → `filter` → `orderBy` → deterministic total ordering (terminal pk tiebreaker) → optimizer plan → cursor slice — and the consumer-`resolver=` contract, so pagination is deterministic over a unique total order (the positional offset cursors are stable across requests even for a non-unique `orderBy` / `Meta.ordering`) and `totalCount` counts the unpaginated post-filter set (Slice 2, [Decision 7](#decision-7--composition-pipeline-visibilityfilterorderdefault-orderoptimizer)).
4. Make the connection field own an optimizer cooperation point: the plan-application logic is one reusable core, [`DjangoOptimizerExtension.apply_to`][optimizer-extension], taking `target_type` / `target_model` directly, shared by the middleware's `_optimize` and called from the connection resolver before slicing — because the schema middleware cannot see the queryset behind Strawberry's connection result. Name nested-`<field>Connection` window planning as the sibling [Connection-aware optimizer planning][glossary-connection-aware-optimizer-planning] card's job (Slices 2–3, [Decision 11](#decision-11--the-connection-field-owns-its-optimizer-cooperation-point)).
5. Earn package coverage through a live fakeshop HTTP round-trip on the Relay-Node-shaped `GenreType` (filter + orderBy + cursor + totalCount, selection-gating, two-alias counts), per [`AGENTS.md`][agents]'s live-HTTP-priority coverage rule (Slice 4).

## Non-goals

- **Root `node(id:)` / `nodes(ids:)` refetch fields, the relation-as-Connection implicit upgrade, and the `DjangoNodesField` export.** Those are the [Full Relay story][kanban] ([`DONE-032-0.0.9`][kanban]), which depends on this card. This card ships the connection **field** only; [`DjangoNodeField`][glossary-djangonodefield] and the Root-Node entry points land with `032` (see [Decision 2](#decision-2--card-scope-boundary-against-the-sibling-relay-cards)).
- **Connection-aware optimizer planning.** Teaching the walker to recognize a **nested** `<field>Connection` inside a parent's selection walk and plan windowed `Prefetch` chains across connection-paginated relations is the sibling [`DONE-033-0.0.9`][kanban] card. This card wires the cooperation point and derives the root connection's own plan through it; `033` makes the walker connection-aware ([Decision 11](#decision-11--the-connection-field-owns-its-optimizer-cooperation-point)).
- **Django-model-based GlobalID encoding.** The GlobalID payload format is the sibling [`DONE-031-0.0.9`][kanban] card; orthogonal to cursor pagination.
- **`search:` connection argument.** [`Meta.search_fields`][glossary-metasearch_fields] is planned for `0.1.2`; the connection field generates no `search:` argument.
- **`aggregates` connection argument and `Meta.aggregate_class` composition.** [`AggregateSet`][glossary-aggregateset] is planned for `0.1.3`; out of scope.
- **`Meta.fields_class` / `FieldSet` field-selection composition.** [`FieldSet`][glossary-fieldset] is planned for `0.1.1`; field-selection layers onto the connection field.
- **`filters=` / `order=` / `total_count=` per-field constructor overrides.** Not offered — the field derives everything from `Meta`, which keeps one connection shape per node type ([Decision 5](#decision-5--factory-function-mechanism-meta-only-derivation)).
- **Building `Meta.cursor_field` value-encoded (keyset) cursors.** This card's cursor shape is Strawberry's opaque offset cursor ([Decision 9](#decision-9--cursor-encoding-delegated-to-strawberry-keyset-cursors-are-a-separate-opt-in)); the keyset codec, its seek planning, and the [`Meta.cursor_field`][glossary-metacursor_field] key shipped later in [`django_strawberry_framework/keyset.py`][keyset], which the connection base dispatches to. The connection owns their contract, recorded in the [Keyset cursors](#keyset-cursors-metacursor_field) section.
- **`Meta.relation_shapes` (list-vs-connection opt-out on relations).** That governs the relation-as-Connection upgrade, which is [`DONE-032-0.0.9`][kanban].
- **Auto-triggering `finalize_django_types()` from the field constructor.** Not built ([Decision 12](#decision-12--no-auto-trigger-of-finalize_django_types-for-009)).

## Borrowing posture

This card ports a primitive both upstreams ship, so the borrowing posture is explicit per the [`START.md`][start] "do both libraries provide it? → foundational" test: yes, both do, so this is foundational, not optional.

### Reference-package parity checkpoint

The card advances the larger effort to rebuild the released [`django_graphene_filters`][upstream-cookbook] feature set on the Strawberry foundation. It ports the cookbook's central read-side surface:

| `django_graphene_filters` (Graphene) | `django-strawberry-framework` (Strawberry) | Status |
| --- | --- | --- |
| `AdvancedDjangoObjectType` | [`DjangoType`][glossary-djangotype] (`class Meta` sidecars) | shipped |
| `AdvancedFilterSet` / `RelatedFilter` | [`FilterSet`][glossary-filterset] / [`RelatedFilter`][glossary-relatedfilter] | shipped (`0.0.8`) |
| `AdvancedOrderSet` / `RelatedOrder` | [`OrderSet`][glossary-orderset] / [`RelatedOrder`][glossary-relatedorder] | shipped (`0.0.8`) |
| **`AdvancedDjangoFilterConnectionField`** | **[`DjangoConnectionField`][glossary-djangoconnectionfield] / [`DjangoConnection`][glossary-djangoconnection]** | **this card (`0.0.9`)** |
| (Relay Root `node` / `nodes`) | [`DjangoNodeField`][glossary-djangonodefield] / Full Relay | sibling card (`0.0.9` — [`DONE-032-0.0.9`][kanban]) |
| (connection-aware optimization) | [Connection-aware optimizer planning][glossary-connection-aware-optimizer-planning] | sibling card (`0.0.9` — [`DONE-033-0.0.9`][kanban]) |
| `AdvancedFieldSet` | [`FieldSet`][glossary-fieldset] | planned (`0.1.1`) |
| `AdvancedAggregateSet` / `RelatedAggregate` | [`AggregateSet`][glossary-aggregateset] / [`RelatedAggregate`][glossary-relatedaggregate] | planned (`0.1.3`) |
| `apply_cascade_permissions` | [`apply_cascade_permissions`][glossary-apply_cascade_permissions] | shipped (`0.0.10`) |

### From `django-graphene-filters` — borrow the user-facing shape

`AdvancedDjangoFilterConnectionField(ObjectTypeNode)` is the surface to recreate: one declaration over a node type, with the type's declared filter / order sidecars driving argument generation. The Strawberry side is `DjangoConnectionField(GenreType)` returning `DjangoConnection[GenreType]`; the per-type [`Meta.filterset_class`][glossary-metafilterset_class] / [`Meta.orderset_class`][glossary-metaorderset_class] declarations drive `filter:` / `orderBy:` argument generation identically. The Meta-driven argument derivation is the load-bearing borrow — it is what makes the connection field *consume* the sidecars rather than ask the consumer to re-declare them.

### From `strawberry-graphql-django` — borrow the runtime mechanism

`strawberry_django.connection()` builds on Strawberry's native `relay.connection()` over `ListConnectionWithTotalCount` (a concrete `relay.ListConnection` subclass per node shape that adds `total_count` and overrides `resolve_connection`). This card borrows that mechanism wholesale ([Decision 3](#decision-3--build-on-strawberrys-native-relay-machinery-but-own-the-first--last-guard) / [Decision 4](#decision-4--djangoconnectiont-base-plus-per-target-concrete-connection-classes)): Strawberry owns cursor encoding, `pageInfo`, and edge mechanics; the package supplies a Django-aware resolver pipeline (visibility→filter→order→default-order→optimizer) before handing the queryset to `ConnectionExtension`, plus the per-shape concrete connection class and the `first` + `last` guard Strawberry omits. We do NOT hand-roll cursor math.

### From `graphene-django` — borrow nothing new

`graphene-django`'s own `DjangoConnectionField` predates the filter-connection composition; the `django-graphene-filters` `AdvancedDjangoFilterConnectionField` is the richer surface and the one we mirror.

### Explicitly do not borrow

- **Graphene's connection internals.** Cursor math, `PageInfo` construction, and edge wrapping come from Strawberry.
- **A bespoke cursor scheme.** Cursor encoding is Strawberry's on the offset path and [`keyset.py`][keyset]'s on the `Meta.cursor_field` path; this card writes neither ([Decision 9](#decision-9--cursor-encoding-delegated-to-strawberry-keyset-cursors-are-a-separate-opt-in)).
- **strawberry-django's connection-aware optimizer extension here.** That behavior is the sibling [`DONE-033-0.0.9`][kanban] card; this card wires the cooperation point but does not pull the connection-aware walker forward.

## User-facing API

### Declaring a connection field

```python
import strawberry
from strawberry import relay

from django_strawberry_framework import (
    DjangoConnection,
    DjangoConnectionField,
    DjangoType,
    finalize_django_types,
)

from . import filters, models, orders


class GenreType(DjangoType):
    class Meta:
        model = models.Genre
        fields = ("id", "name", "books")
        # required — a connection is over a Node type
        interfaces = (relay.Node,)
        # drives the `filter:` argument
        filterset_class = filters.GenreFilter
        # drives the `orderBy:` argument
        orderset_class = orders.GenreOrder
        # opt-in `totalCount`
        connection = {"total_count": True}


@strawberry.type
class Query:
    # One declaration. `filter:` / `orderBy:` / `first` / `after` / `last` / `before` /
    # `totalCount` are generated from the type's sidecars and Relay machinery.
    all_genres: DjangoConnection[GenreType] = DjangoConnectionField(GenreType)


finalize_django_types()
```

The generated GraphQL field:

```graphql
allGenres(
  filter: GenreFilterInputType
  orderBy: [GenreOrderInputType!]
  first: Int
  after: String
  last: Int
  before: String
): GenreTypeConnection!
```

`GenreTypeConnection` carries `edges { node cursor }`, `pageInfo { hasNextPage hasPreviousPage startCursor endCursor }`, and (because `Meta.connection = {"total_count": True}`) `totalCount: Int!`. The annotation `DjangoConnection[GenreType]` documents the node type; the factory resolves the actual field type to the generated concrete `GenreTypeConnection`, whose shape — `totalCount` present or absent — comes from the type's stored `Meta.connection` ([Decision 4](#decision-4--djangoconnectiont-base-plus-per-target-concrete-connection-classes)).

### Wiring — sidecar-driven argument generation

The connection field reads the wrapped type's [`Meta.filterset_class`][glossary-metafilterset_class] / [`Meta.orderset_class`][glossary-metaorderset_class] at construction time and sets the field's argument table to the `filter` / `order_by` arguments it declares ([Decision 6](#decision-6--sidecar-derived-arguments-via-the-fields-argument-table)):

- type declares both → `filter:` AND `orderBy:` arguments present.
- type declares only `filterset_class` → only `filter:` present.
- type declares neither → only the Relay pagination arguments (`first` / `after` / `last` / `before`).

The `filter:` argument type is the same [`filter_input_type`][glossary-filter_input_type]-derived `strawberry.LazyType` a hand-written resolver would use; the `orderBy:` argument is `list[order_input_type(...)]`. Two connection fields on the same model resolve to the same `<Type>FilterInputType` / `<Type>OrderInputType` (stable class-derived names — Apollo-cache friendly).

### Opt-in `totalCount` (per type)

```python
class GenreType(DjangoType):
    class Meta:
        model = models.Genre
        interfaces = (relay.Node,)
        # adds `totalCount: Int!` to GenreTypeConnection
        connection = {"total_count": True}
```

`totalCount` is opt-in **per type** (not per field) so a node type has exactly one connection shape. When selected by a query, the value is the cardinality of the **unpaginated post-filter** queryset, attached to the connection instance: an ordinary offset queryset is counted with `qs.count()` (sync) / `qs.acount()` (async), and a prepared source that already carries its own count is read from there rather than re-counted. When the query omits `totalCount`, no count query runs ([Decision 4](#decision-4--djangoconnectiont-base-plus-per-target-concrete-connection-classes)).

### Composing with `get_queryset`, filter, and order

The field's resolver runs the pipeline so a consumer needs no manual chaining (contrast the hand-written `@strawberry.field` form documented for the filter / order subsystems):

```text
# 1. visibility (first, always)
qs = GenreType.get_queryset(Genre.objects.all(), info)
# 2. filter (active-input gates) — if filter given, or the set has a `required` own filter
qs = GenreFilter.apply_sync(filter, qs, info)
# 3. orderBy (per-field gates) — if orderBy given
qs = GenreOrder.apply_sync(order_by, qs, info)
# 4. deterministic TOTAL order (append pk tiebreaker unless terminal already unique)
qs = qs.order_by(*effective_ordering, pk)
# 5. optimizer plan (the field's own cooperation point)
qs = apply_connection_optimization(GenreType, qs, info)
# 6. ConnectionExtension slices `qs` by the cursor args; totalCount (if selected) = qs.count() pre-slice.
```

### Consumer `resolver=` contract

`DjangoConnectionField(GenreType, resolver=my_resolver)` is an escape hatch. Its return is contracted ([Decision 7](#decision-7--composition-pipeline-visibilityfilterorderdefault-orderoptimizer)):

- a `Manager` → coerced to `QuerySet`, then the full pipeline;
- an **unsliced** `QuerySet` → the full pipeline (visibility / filter / order / default-order / optimizer / pagination);
- an **already-sliced** `QuerySet` (`Genre.objects.all()[:5]`) → a clear `GraphQLError`. The field owns ordering and cursor pagination, and Django forbids reordering or re-slicing a sliced query, so a pre-sliced source cannot be paginated at all;
- a non-queryset iterable (list / generator) → paginated only when **no** `filter:` / `orderBy:` input is supplied; supplying sidecar input against a non-queryset raises a clear `GraphQLError`.

### Error shapes

- `DjangoConnectionField(NotADjangoType)` / `DjangoConnectionField(int)` → [`ConfigurationError`][glossary-configurationerror] at the construction site (mirrors [`DjangoListField`][glossary-djangolistfield]'s guard messages).
- `DjangoConnectionField(PlainType)` where `PlainType` is not Relay-Node-shaped (no `relay.Node` in `Meta.interfaces` and no direct `relay.Node` inheritance) → [`ConfigurationError`][glossary-configurationerror] ("a connection field requires a Relay-Node-shaped DjangoType; add `relay.Node` to `Meta.interfaces` (or inherit `relay.Node` directly)").
- `Meta.connection` declared on a non-Relay-Node type (no `relay.Node` in `Meta.interfaces` and no direct `relay.Node` inheritance), a non-dict value, an unknown sub-key, or a non-bool `total_count` → [`ConfigurationError`][glossary-configurationerror] at type creation (the four `_validate_connection` rejections, [Decision 8](#decision-8--metaconnection-opt-in-key-stored-on-the-definition)).
- A query passing both `first:` and `last:` → `GraphQLError` raised by the connection class's `resolve_connection` override (the package's own guard — Strawberry does not provide it), surfaced in the GraphQL `errors` array.
- Sidecar input supplied against a consumer resolver that returned a non-queryset iterable → `GraphQLError`.
- A consumer resolver that returned an already-sliced `QuerySet` → `GraphQLError`, raised whether or not `filter:` / `orderBy:` was supplied (the connection reorders and slices on every request). The guard converts what would otherwise leak as Django's raw `TypeError: Cannot reorder a query once a slice has been taken` into a package error naming the cause and the fix ([Decision 7](#decision-7--composition-pipeline-visibilityfilterorderdefault-orderoptimizer)).
- `totalCount` selected against a consumer resolver that returned a non-queryset iterable (on a `total_count`-opted-in type) → `GraphQLError` (a non-queryset cannot be `.count()`-ed into the non-null `totalCount: Int!` field; the count helper raises a clear package error rather than letting the field return `null` and triggering the engine's `Cannot return null for non-nullable field …totalCount` violation). Symmetric with the sidecar-input rule above ([Decision 7](#decision-7--composition-pipeline-visibilityfilterorderdefault-orderoptimizer)).

## Architectural decisions

### Decision 1 — Spec filename and canonical naming

The spec's canonical name is the structured filename **`spec-030-connection_field-0_0_9.md`** (`spec-<NNN>-<topic>-<0_0_X>`), NOT the unnumbered `docs/spec-connection.md` the [`DONE-030-0.0.9`][kanban] card's Definition-of-done item names. This document is that file: [`docs/SPECS/spec-030-connection_field-0_0_9.md`][spec-030], with its `-terms.csv` and `-rationale.md` companions under `docs/SPECS/appx/`, per [`AGENTS.md`][agents]'s spec-archival convention.

Rationale companion — this Decision's justification and its two rejected alternatives: [Decision 1][rationale-d1].

### Decision 2 — Card-scope boundary against the sibling Relay cards

`0.0.9` carries four Relay cards. This card ships **only the connection field**; the boundary is explicit:

- **`DONE-030-0.0.9` (this card)** — `DjangoConnectionField` + `DjangoConnection[T]` + the sidecar-derived arguments + opt-in `totalCount`, with the field owning its optimizer cooperation point.
- **`DONE-031-0.0.9`** — Django-model-based GlobalID encoding. Orthogonal.
- **`DONE-032-0.0.9`** — Full Relay story: Root `node(id:)` / `nodes(ids:)`, the relation-as-Connection upgrade, `DjangoNodeField` / `DjangoNodesField`, schema-validation diagnostics, fakeshop activation. **Depends on this card.**
- **`DONE-033-0.0.9`** — connection-aware optimizer planning: walker recognition and windowed planning of **nested** `<field>Connection` selections. Plugs into this card's cooperation point.

Rationale companion — this Decision's justification and its one rejected alternative: [Decision 2][rationale-d2].

### Decision 3 — Build on Strawberry's native Relay machinery, but own the `first` + `last` guard

The connection field is implemented on top of [`strawberry.relay`][strawberry-relay]'s `connection()` / `ListConnection` / `Edge` / `PageInfo` — Strawberry owns cursor encoding and parsing (`to_base64` / `from_base64`), `ListConnection.resolve_connection` (which `django_strawberry_framework/connection.py::_consume_fallback` reaches only for a page that selects `edges` or `pageInfo`, serving an unselected page empty itself), the `pageInfo` semantics, and the `first` / `last` slice-window math in `SliceMetadata.from_arguments`. The arguments that math reads are validated by the package before the engine runs, in `utils/connections.py::offset_engine_arguments` with the engine's own wording, each message naming its argument as the executing schema published it (`utils/connections.py::published_page_argument_name`; `first` / `last` / `after` / `before` under the default `NameConverter`): the position an offset cursor names in `utils/connections.py::decode_offset_cursor` ([Decision 9](#decision-9--cursor-encoding-delegated-to-strawberry-keyset-cursors-are-a-separate-opt-in)), and the negative or over-`max_results` page size in `utils/connections.py::assert_relay_pagination_bound`.

**But Strawberry does NOT reject `first` + `last` together.** `SliceMetadata.from_arguments` applies `first`, then `last`, producing a combined window; it validates negative and over-`max_results` page sizes but never mutual exclusivity (true of the `uv.lock`-resolved release). The card body wants `first` + `last` to be illegal ("rejected as a typed error"). Therefore **the package implements that guard itself**, in the [`DjangoConnection`][glossary-djangoconnection] base class's `resolve_connection` override (which receives `before` / `after` / `first` / `last`): when both `first` and `last` are **supplied** — non-`None` and not `strawberry.UNSET`, since an omitted Relay argument reaches the override as either — raise a [`PaginationArgumentError`][glossary-paginationargumenterror] (a `GraphQLError` carrying `extensions.code` `PAGINATION_INVALID`; a query-runtime error that lands in the response `errors` array — NOT a [`ConfigurationError`][glossary-configurationerror], which is construction-time). Only the request's `ResourcePolicy.max_page_size` clamp of `max_results` precedes the guard; the cooperative deadline check, the selected-fields prime, and the `totalCount` selection walk all follow it, so a malformed pagination request answers with this error rather than with whichever later bound fires; a well-formed request goes on to the override's source dispatch ([Decision 4](#decision-4--djangoconnectiont-base-plus-per-target-concrete-connection-classes) / [Decision 9](#decision-9--cursor-encoding-delegated-to-strawberry-keyset-cursors-are-a-separate-opt-in)), whose ordinary offset path is `super().resolve_connection(...)`.

Rationale companion — this Decision's justification and its three rejected alternatives: [Decision 3][rationale-d3].

### Decision 4 — `DjangoConnection[T]` base plus per-target concrete connection classes

A static Strawberry class cannot make one field appear or disappear per generic specialization, so a single generic `DjangoConnection[T]` with a conditional `totalCount` is impossible. The design is therefore two-tier:

- **`DjangoConnection[NodeType]`** — a generic [`strawberry.relay.ListConnection`][strawberry-relay]`[NodeType]` subclass with **no** `total_count` field. It owns the single `resolve_connection` override: the [Decision 3](#decision-3--build-on-strawberrys-native-relay-machinery-but-own-the-first--last-guard) `first` + `last` guard, then the dispatch of the prepared source, whose ordinary-offset path delegates to super. It is a base, never the field's own type — see below.
- **A per-target concrete class** `<TypeName>Connection` (e.g. `GenreTypeConnection`), generated and **cached** by a `_connection_type_for(target_type, definition)` factory. Every node type gets one; it subclasses `DjangoConnection[target_type]` and is named from the node type's canonical GraphQL type name ([`Meta.name`][glossary-metaname] when set, else the Python `__name__`, so two `DjangoType` classes sharing a Python `__name__` cannot generate two connections with one SDL name). The `totalCount` opt-in controls only the **shape**: an opted-in type's class declares `total_count: int` and flips a class flag the inherited `resolve_connection` reads, so it (a) keeps the `first` + `last` guard, (b) **counts only when `totalCount` is selected** in the query — selection is **directive-resolved**, so a `@skip(if: true)` / `@include(if: false)` on the field, or on the fragment wrapping it, suppresses the count exactly as omitting the field does, (c) takes the **post-filter pre-slice** cardinality of `nodes` (sync `.count()` / async `.acount()` for an ordinary offset queryset; a prepared source carrying its own count is read rather than re-counted), (d) attaches the count to the connection **instance** (a private attribute the `total_count` field resolver reads), (e) delegates the ordinary offset slice to super. A type that does not opt in gets the same generated class with none of those members added, inheriting the base's SDL description.

The flag is class **data**, not a second `resolve_connection` override: the upstream-pinned signature and the whole dispatch body are spelled exactly once, so the opted variant cannot drift from the base or from `ListConnection`.

**The field is never given the generic `DjangoConnection[target_type]` alias**, even for a type that skips `totalCount`. Strawberry's schema-build generic specialization makes an alias a subclass of `DjangoConnection` under the same `<TypeName>Connection` name that keeps the `resolve_connection` override (the `first` + `last` guard included) but mints offset cursors and declares no `totalCount`. The generated class mints keyset cursors from the node type's `cursor_field` (`_dst_keyset_state`, fixed from the captured definition) and declares `totalCount` under the opt-in; for a type with neither it answers as the alias does. An alias and the generated class for one node type in one schema collide (`DuplicatedTypeName`).

Because the `totalCount` option is strictly **per type** (no per-field override, [Decision 5](#decision-5--factory-function-mechanism-meta-only-derivation)), a node type has exactly one connection shape, so the generated `<TypeName>Connection` name is unique and the cache is keyed on `target_type` alone — no naming/caching ambiguity. A cold cache generates the class from the caller's definition; a warm hit returns the cached class.

The captured count lives on the connection instance, **not** an `info.context` path-string stash: a connection result is already a per-field, per-alias object, so two aliases of the same connection with different `filter:` values carry independent counts without any keying logic.

Rationale companion — this Decision's justification and its three rejected alternatives: [Decision 4][rationale-d4].

### Decision 5 — Factory-function mechanism, Meta-only derivation

`DjangoConnectionField` is a **factory function** (PascalCase for graphene-django parity), not a class, with Meta-only derivation:

```python
def DjangoConnectionField(  # noqa: N802
    target_type: type[NodeType],
    *,
    resolver: Callable[..., object] | None = None,
    description: str | None = None,
    deprecation_reason: str | None = None,
    directives: Sequence[object] = (),
) -> DjangoConnection[NodeType]: ...
```

The declared return is the value the field resolves to, as `strawberry.field`'s own overloads declare it, so a consumer's class-body `items: DjangoConnection[T] = DjangoConnectionField(T)` type-checks; the object returned at run time is the `StrawberryField` Strawberry's class-body walk picks up.

It runs the [`DjangoListField`][glossary-djangolistfield] guard sequence (`truth.is_type` → `issubclass(DjangoType)` → own-class `definition.origin is target_type` → callable `resolver`) plus a Relay-Node-shaped guard — single-sited in [`list_field.py::_validate_relay_djangotype_target`][list-field] — then returns `relay.connection(_connection_type_for(target_type, definition), resolver=<synthesized>, …)`. The `definition` the guard returns is the field's one construction-time read: the connection class, the published sidecar arguments, and the pipeline's model all come from it.

The Relay-Node-shaped guard at this **construction-time** call site reuses the canonical `_is_relay_shaped(target_type, definition.interfaces)` predicate — the single source of truth in [`types/base.py`][base] that also drives [Decision 8](#decision-8--metaconnection-opt-in-key-stored-on-the-definition)'s `Meta.connection` eligibility gate. It accepts a type that is Relay-Node-shaped by **either** spelling: `relay.Node` in the declared `Meta.interfaces` tuple, **or** direct inheritance (`class Foo(DjangoType, relay.Node)`). Both signals are available at class-body time — the interfaces tuple is validated at class creation, and a directly-inherited `relay.Node` is already in `target_type.__bases__`. A naive MRO-only check (`implements_relay_node(target_type)`) would NOT suffice for the `Meta.interfaces` spelling, because [`finalize_django_types()`][glossary-finalize_django_types] Phase 2.5 (`apply_interfaces`) injects `relay.Node` into `target_type.__bases__` only later, AFTER this factory runs — which is exactly why `_is_relay_shaped` ORs the interfaces-tuple disjunct with the `issubclass(target_type, relay.Node)` disjunct, catching both spellings here. A non-Relay target raises [`ConfigurationError`][glossary-configurationerror].

**No `filters=` / `order=` / `total_count=` keyword arguments.** The filter / order sidecars come from `Meta.filterset_class` / `Meta.orderset_class`; the `totalCount` opt-in comes from `Meta.connection`. Dropping the per-field overrides is what lets [Decision 4](#decision-4--djangoconnectiont-base-plus-per-target-concrete-connection-classes) key the connection class on the node type alone.

Rationale companion — this Decision's justification and its two rejected alternatives: [Decision 5][rationale-d5].

### Decision 6 — Sidecar-derived arguments via the field's argument table

[`filter_input_type`][glossary-filter_input_type] / [`order_input_type`][glossary-order_input_type] return annotations and write orphan-validation ledgers; **they do not add arguments to a field**. The field needs an explicit mechanism to receive `filter` / `order_by`.

**Mechanism: the field's argument table.** `django_strawberry_framework/connection.py::_connection_arguments` returns `filter: filter_input_type(FS) | None = None` (when the type declares [`Meta.filterset_class`][glossary-metafilterset_class]) and `order_by: list[order_input_type(OS)] | None = None` (when it declares [`Meta.orderset_class`][glossary-metaorderset_class]) as `StrawberryArgument`s, and `DjangoConnectionField` and the finalizer's relation connections assign them to Strawberry's public `StrawberryField.arguments`, which `ConnectionExtension.apply` extends with the pagination arguments; the GraphQL argument types are the *same* ones a hand-written filter/order resolver publishes. The resolver keeps its own `(root, info, **kwargs)` signature plus the `Iterable[T]` return annotation `ConnectionExtension.apply` reads. `ConnectionExtension.resolve` forwards these non-pagination `**kwargs` to the resolver, which pops them and applies them in the pipeline. The referenced FilterSet / OrderSet are recorded against the existing `_helper_referenced_filtersets` / `_helper_referenced_ordersets` ledgers so [`finalize_django_types`][glossary-finalize_django_types] orphan validation stays honest.

Rationale companion — this Decision's justification and its three rejected alternatives: [Decision 6][rationale-d6].

### Decision 7 — Composition pipeline: visibility→filter→order→default-order→optimizer

The connection resolver applies, in this exact order on the resolved queryset, before handing it to `ConnectionExtension` for slicing:

1. **base queryset** — the consumer `resolver=` return (with the contract below) or the default [`utils/querysets.py::base_queryset`][querysets]`(definition.model)`, which returns `model._default_manager.all()` — **unordered** for a model without `Meta.ordering`, which is why step 5 exists.
2. **`target_type.get_queryset(qs, info)`** — visibility (always; filter, order, default-order, and the slice all narrow, never widen).
3. **`FilterSet.apply_sync/async(filter, qs, info)`** — active-input filter gates, run when `filter:` is given, and when it is omitted, `null` or an unset variable on a set with a `required` own filter (`connection.py::_filter_step_runs`, `filters/sets.py::FilterSet._requires_bound_form`): that set has no unbound form, so the step binds it with no data and the request answers what `filter: {}` answers: the `FILTER_INVALID` envelope where a required field refuses an absent value, and every own filter that acts on an absent value acting (graphene-django publishes such a filter as a non-null argument; DRF's backend always binds). The `required` flag is read, never whether its form field refuses, so a `required` `BooleanFilter` (a `NullBooleanField`, which never refuses) binds the set all the same. Any other set left without `filter:` runs no step, django-filter's unbound reading of a set built with no data. Entered through [`utils/querysets.py`][querysets]`::apply_sidecar_sync` / `apply_sidecar_async`, the post-sidecar seal: the returned value must still be a lazy, unsliced queryset of the captured model on the captured connection.
4. **`OrderSet.apply_sync/async(order_by, qs, info)`** — per-field order gates (only when `orderBy:` given), entered through `apply_sidecar_sync` / `apply_sidecar_async` under the same seal. Django's `order_by()` replaces the terms but keeps a `.reverse()` step 2 applied, so a supplied `orderBy` composes with a reversing `get_queryset` and is served inverted, as Django itself, its admin, DRF's `OrderingFilter` and django-filter serve it.
5. **deterministic total ordering** — append the pk as a terminal tiebreaker so the `ORDER BY` is a unique TOTAL order in ALL cases, not just the fully-unordered one. Resolve the effective ordering (`qs.query.order_by`, or `model._meta.ordering` when that is empty-but-`ordered` — Django applies `Meta.ordering` implicitly, so reading `qs.query.order_by` alone would drop it) and `qs.order_by(*effective, pk)` UNLESS the effective ordering already ends in a unique column. A supplied `orderBy` (step 4) and a model `Meta.ordering` are preserved, with the pk appended for the tiebreaker — a NON-unique `orderBy` / `Meta.ordering` (e.g. `name` with duplicates) would otherwise make the positional offset cursors unstable across requests with zero concurrent writes. Both halves of the rule live in [`optimizer/plans.py`][optimizer-plans] — `deterministic_order` decides the tuple and `ends_in_unique_column` decides the skip, and `effective_connection_order` selects the effective order for both the plan-time window and this resolve-time step — so the two can never disagree. **Unique means unique AND non-nullable**: SQL `UNIQUE` permits multiple NULLs, so a nullable unique terminal is not a total order and still takes the pk. A relation path (`shelf__code`), an annotation alias, and any non-`F` expression are treated as non-unique. A node type in keyset mode ([Decision 9](#decision-9--cursor-encoding-delegated-to-strawberry-keyset-cursors-are-a-separate-opt-in)) orders by its declared `Meta.cursor_field` when nothing else orders the queryset — it is finalization-validated to be a total order, so it beats a model `Meta.ordering` whose columns the keyset cursors do not encode. An explicit `orderBy:` or a `get_queryset` / manager `order_by` beats the declared field, and whichever order wins is the cursor vocabulary: `optimizer/plans.py::effective_cursor_state` derives that order's columns and fingerprint for the root slicer and the nested window alike. Every read above reads the terms and ignores `query.standard_ordering`, while a queryset steps 2-4 left `.reverse()`'d compiles each term flipped; so `optimizer/plans.py::normalize_order_direction` runs first and materializes the reverse of the forward total order (the order this step selects for the terms, pk tiebreaker included, flipped as a whole) as explicit terms under the forward flag. The order applied, sought, minted and windowed is then the one Django compiles: `order_by("title").reverse()` serves `title DESC, id DESC`, page 1 compiling exactly what the reversed queryset plus the tiebreaker compiles. An `extra(order_by=...)` ordering, which Django compiles in place of `qs.query.order_by` and `Meta.ordering` and which `qs.order_by(...)` empties, is rewritten by the same function before the flag is read, as the `order_by` terms that compile the same SQL, so the tiebreaker extends it rather than replacing it and a `.reverse()` over it reverses those terms.
6. **optimizer plan** — [`optimizer/extension.py::apply_connection_optimization`][optimizer-extension] ([Decision 11](#decision-11--the-connection-field-owns-its-optimizer-cooperation-point)) applies `select_related` / `prefetch_related` / [`only()`][glossary-only-projection] for the node type / model explicitly, never inferred from `info.return_type`.
7. **cursor slice** — `ConnectionExtension` / `resolve_connection` slices the prepared queryset; `totalCount` (if selected) counts the queryset entering step 7 (post-filter, pre-slice).

**Consumer `resolver=` contract** (extends the [`DjangoListField`][glossary-djangolistfield] post-processing): a `Manager` is coerced to a `QuerySet`; an unsliced `QuerySet` receives steps 2–7; an **already-sliced** `QuerySet` raises a `GraphQLError` regardless of sidecar input, because the field reorders and re-slices on every request and Django permits neither on a sliced query; a non-queryset iterable (list / generator) may be paginated only when **no** `filter:` / `orderBy:` input is supplied (steps 2–6 apply only to querysets), and supplying sidecar input against a non-queryset raises a `GraphQLError` (the advertised Meta-driven behavior cannot apply to a non-queryset). The same non-queryset incompatibility extends to `totalCount`: on a `total_count`-opted-in type, **selecting `totalCount` against a consumer-resolver return that is not a `QuerySet` raises a clear package `GraphQLError`** (`.count()` / `.acount()` is a queryset operation; a plain iterable cannot be counted into the non-null `totalCount: Int!` field without falling through to a generic engine non-null violation). All three rejections share one shape — the Meta-driven connection behavior cannot apply to that source, so the field says so rather than leaking a Django internal, silently ignoring an argument, or returning `null` into `Int!`. A return that is none of these shapes (a scalar such as `None`) is outside the contract: the resolver is trusted application code, and the field does not re-check that its return is iterable.

Sync and async resolver paths mirror `DjangoListField`, reusing [`utils/querysets.py`][querysets]'s `apply_type_visibility_sync` / `apply_type_visibility_async`; a sync context meeting an async `get_queryset` raises [`SyncMisuseError`][glossary-syncmisuseerror]. Those helpers are a **sealed-execution boundary, not a passthrough**: the source and the hook's return are each rebuilt into a fresh framework-owned `QuerySet` from validated query state (shape, concrete and actual-base table, sealability, model-row, database alias), so a `get_queryset` that returns a widened queryset — or a type that shadows `all()` / the query chain to widen one — cannot broaden what the connection paginates or counts. Every non-sealable shape is rejected fail-closed. So the visibility step guarantees more than "the hook ran": step 2's scope is an upper bound the later steps can only narrow, and that guarantee holds for the `totalCount` count as well as for the edges.

Rationale companion — this Decision's justification and its three rejected alternatives: [Decision 7][rationale-d7].

### Decision 8 — `Meta.connection` opt-in key, stored on the definition

`Meta.connection` is in [`ALLOWED_META_KEYS`][base] directly (NOT a [`DEFERRED_META_KEYS`][base] promotion — [`spec-029`][spec-029]'s rule for a key of its own). It accepts a dict whose only recognized sub-key is `{"total_count": bool}`. A `_validate_connection` helper (called from [`_validate_meta`][base], modeled on the sidecar gate in `_validate_meta`):

- value must be a dict; non-dict raises [`ConfigurationError`][glossary-configurationerror];
- unknown sub-keys raise (typo guard — only `total_count` is recognized);
- `total_count` must be a bool;
- the key is rejected on a non-Relay-Node type — i.e. when the `relay_shaped` bool (`_is_relay_shaped(cls, interfaces)`, threaded in from `_validate_meta`) is False: neither `relay.Node` in `Meta.interfaces` nor direct `relay.Node` inheritance.

The normalized value is **stored on [`DjangoTypeDefinition`][definition]** (the `connection` slot, populated in [`__init_subclass__`][base] like the `filterset_class` / `orderset_class` slots), NOT merely validated and discarded. The `_connection_type_for(target_type, definition)` factory and the connection-class generator read `definition.connection` to decide whether to emit the `totalCount` variant — they must not re-parse `Meta` (which is normalized away after validation).

Rationale companion — this Decision's justification and its three rejected alternatives: [Decision 8][rationale-d8].

### Decision 9 — Cursor encoding delegated to Strawberry; keyset cursors are a separate opt-in

A connection over a node type that declares no `Meta.cursor_field` uses the opaque base64 **offset** cursors Strawberry's [`relay.ListConnection`][strawberry-relay] emits (`b64("arrayconnection:N")`). They are documented as opaque — clients must not parse them.

This card writes no cursor scheme of its own. Value-encoded **keyset** cursors are the separate `Meta.cursor_field` opt-in, implemented in [`django_strawberry_framework/keyset.py`][keyset]; declaring the key makes every connection over that node type keyset-mode, which [`DjangoConnection`][glossary-djangoconnection]`.resolve_connection` dispatches to the package's own slicer instead of to `ListConnection`. The two cursor vocabularies are mutually exclusive per node type and each rejects the other's payload, so they can never be silently confused. What [`connection.py`][connection] owns is the dispatch seam, not the codec; the keyset contract is the [Keyset cursors](#keyset-cursors-metacursor_field) section.

Strawberry's engine checks an offset cursor's prefix and runs its payload through `int()`, so it would hand a correctly prefixed negative index to Python, `islice` or `QuerySet` slicing as a position. The package therefore validates the position itself: `utils/connections.py::decode_offset_cursor` accepts only the connection's edge-class `CURSOR_PREFIX` followed by a colon and a canonical decimal index (ASCII digits matched in full by `0|[1-9][0-9]{0,18}`, the bound one fewer than the digits of `sys.maxsize` (18 on a 64-bit build), so `int()` is never handed a digit it rejects nor more digits than `sys.maxsize` has) in `0 <= index < sys.maxsize` (the only form `ListConnection` and the window fast path mint: both mint under that prefix and `ListConnection` decodes under it, `arrayconnection` for every generated connection and a consumer `DjangoConnection` subclass's own edge prefix otherwise; `sys.maxsize` is `SliceMetadata`'s unbounded-end sentinel, and `after: sys.maxsize - 1` is the last start a 64-bit SQL `OFFSET` holds, an ordinary past-the-end page) and rejects every other `after` / `before` with `Argument '<name>' contains a non-existing value.`, where `<name>` is the name the executing schema published for that argument (`after` / `before` under the default `NameConverter`), raised as the package's `PaginationArgumentError` (a `GraphQLError` and a `DjangoStrawberryFrameworkError`, exported from the package root). It runs inside `utils/connections.py::offset_engine_arguments`, which also checks `first` / `last` against the cap with the engine's own wording, under the published names, and in the engine's own order (`after`, `before`, `first`, `last`). Both offset entries call that helper before any slice is derived: `utils/connections.py::derive_connection_window_bounds` (plan time and resolve time) and `connection.py::_consume_fallback` (every non-window offset source, whatever its shape, sync or async). The same helper hands the engine every forward page (an integer `first`, after `page_arguments`, and no `before`) ending at most at `sys.maxsize - 1`: a page whose `start + first` passes it starts at most there and keeps only the rows below it, which no node source holds, so it serves the rows, cursors and `pageInfo` of the page asked for. Every accepted `after` under `first: N`, `last: 0` or no page argument is therefore an ordinary page, never `SliceMetadata`'s `end == sys.maxsize` last-only sentinel (whose `assert last is not None` would fail) nor an overfetch past the `sys.maxsize` stop `itertools.islice` accepts, and no `QuerySet` slice or window bound passes 64 bits. At resolve time both read the prefix from the connection class (`connection.py::_window_edge_class`); the nested planner, which plans generated connections only, passes `relay.Edge.CURSOR_PREFIX`. Neither wraps the engine or `ListConnection` in a `try`: only this validation constructs a client-facing pagination error, and an exception a consumer source or a hydrating row raises while the slicer iterates reaches the production error policy as itself and is masked. An empty-string cursor stays absent, as in the engine.

Rationale companion — this Decision's justification and its one rejected alternative: [Decision 9][rationale-d9].

### Decision 10 — Sync + async resolver paths reuse the shared visibility helpers

The connection resolver has sync and async variants mirroring [`DjangoListField`][glossary-djangolistfield]'s dispatch: visibility runs through `apply_type_visibility_sync` / `apply_type_visibility_async` ([`utils/querysets.py`][querysets] — the sealed-execution boundary every recomposing read surface shares, so the connection field inherits its guarantees rather than re-deriving them); filter / order run through `apply_sidecar_sync` / `apply_sidecar_async` (each wrapping the set's `apply_sync` / `apply_async` in the post-sidecar seal); the cursor slice runs through `ConnectionExtension` / `resolve_connection`. A sync resolver context that meets an async `get_queryset` raises [`SyncMisuseError`][glossary-syncmisuseerror] (the unawaited coroutine is closed before the raise).

**Dispatch shape — the resolver's shape is fixed at build time; the pipeline's coloring is chosen per call.** Strawberry fixes a field's resolver chain at schema-build time from whether its resolver is `async def`: `ConnectionExtension.resolve` (the sync chain) passes the inner-resolver return straight to `resolve_connection` without awaiting it and returns whatever that method returns, while `ConnectionExtension.resolve_async` awaits the return first. The asynchronous executor completes any awaitable a sync-chained field returns, so the package's own `resolve_connection` override is where a sync-shaped resolver's coroutine is completed: [`DjangoConnection`][glossary-djangoconnection]`.resolve_connection` awaits an awaitable source first (one await, through `connection.py::_resolve_awaited_source`, which refuses a source that is still awaitable after it), then runs its clamp, guards, deadline and slice on the result in the same order an `async def` resolver's result meets them. The implemented shape: the **default resolver** (`resolver is None`), the **sync consumer-`resolver=`** branch and a declared async-generator resolver are sync `def` resolvers whose pipeline is colored per call by `connection.py::_pipeline_for_executor`: a `QuerySet` / `Manager` source under the asynchronous executor ([`utils/execution_mode.py::async_execution`][execution-mode]) is handed back as `_pipeline_async`'s coroutine, which coerces a `Manager` in a `sync_to_async` worker, so the sidecar sets run `apply_async` (permission checks, form validation and the lazy `.qs` read in one sync boundary off the event loop) and an async `get_queryset` is awaited; under `execute_sync` the same source runs `_pipeline_sync` and returns a lazy queryset. Every synthesized `<field>Connection` sibling and its windowed fallback are sync `def` resolvers colored per call by `connection.py::_relation_pipeline`, which builds the parent's related manager and its `all()` itself because building it can query (a deferred `to_field` key reloads, a `GenericRelation` manager looks up its content type): under the asynchronous executor it hands back a coroutine that builds them in one `sync_to_async` hop and then awaits `_pipeline_async`, and under `execute_sync` it builds them in place and runs `_pipeline_sync`. Any other source takes `_pipeline_sync` under either executor without asking it: a plain or async iterable is only guarded and passed through, and an awaitable is refused there. The **async consumer-`resolver=`** branch is an `async def` resolver running the async pipeline on every execution. So under `await schema.execute` every shape awaits an async `get_queryset`, and under `execute_sync` every shape refuses one with [`SyncMisuseError`][glossary-syncmisuseerror], whose recourse names the asynchronous executor. The sync-shaped branch carries the two runtime guards a sync chain needs: a plain `def` resolver returning an awaitable is rejected before normalization, and one returning an async-only iterable in a sync execution context raises [`SyncMisuseError`][glossary-syncmisuseerror] rather than reaching Strawberry's sync slicer as a bare assertion. A declared async-generator resolver deliberately takes the sync-shaped branch (`is_async_callable` is False for it) because Strawberry's async executor consumes its `AsyncIterable` natively.

Rationale companion — this Decision's justification and its one rejected alternative: [Decision 10][rationale-d10].

### Decision 11 — The connection field owns its optimizer cooperation point

[`DjangoOptimizerExtension.resolve`][optimizer-extension] optimizes only when the resolved value is a Django `QuerySet`. Strawberry's `ConnectionExtension.resolve` calls the inner resolver and then `connection_type.resolve_connection(...)`, returning a **connection object** — so the schema middleware sees the post-connection result and cannot optimize the pre-slice queryset (verified against the locked source).

**Fix:** the plan-application logic is a reusable core on the extension, [`DjangoOptimizerExtension.apply_to`][optimizer-extension]`(target_type, target_model, queryset, info)`, taking the node type and model **directly**. It must NOT infer the model from `info.return_type`, because the connection field's root return type is the connection type, not the node type. Two callers share that one core: the middleware's `_optimize`, which resolves the registered `DjangoTypeDefinition` (its `origin` and `model`) from the return type and then delegates — the only step the connection field does not need — and [`optimizer/extension.py::apply_connection_optimization`][optimizer-extension]`(target_type, queryset, info)`, the connection field's entry point, which resolves the model from `target_type`'s registered definition and calls `apply_to`. The connection resolver calls it as step 6 of the pipeline ([Decision 7](#decision-7--composition-pipeline-visibilityfilterorderdefault-orderoptimizer)), before `ConnectionExtension` slices, so the field self-optimizes. The middleware path is unchanged for non-connection fields.

The helper is **opt-in on the extension, not self-installing**: it reads the active extension from the execution frame `on_execute` opens ([`optimizer/_context.py::active_optimizer`][optimizer-context]), so it shares the instance-bound plan cache and returns the queryset unchanged when the current execution has no active optimizer. A connection field therefore follows the same install-to-get-optimization contract as every middleware-optimized field. It also returns the queryset unchanged when `target_type` has no registered model. The node-selection navigator is a parameter rather than a hardcoded connection shape, so a caller whose response nests the node type under a different slot passes its own and the walker still sees the child-selection list a list field over that node type would.

**Planning scope — what the cooperation point derives, and the boundary it does not cross.** The helper plans the **node type**, not the connection type: `apply_connection_optimization` defaults its `selection_extractor` to the `edges { node { ... } }` navigator, so the O2 walker receives the same child-selection list a [`DjangoListField`][glossary-djangolistfield] over that node type would, and a root connection derives the same plan — `select_related` for a selected to-one relation, a `Prefetch` for a selected many-side relation, and the [`only()`][glossary-only-projection] projection for the selected scalars. The one difference from the list-field shape is deliberate and load-bearing: the node children keep the connection's own response path as a runtime prefix, so the planned resolver keys read `<Type>.<rel>@<field>.edges.node.<rel>` and [Strictness mode][glossary-strictness-mode] accounting matches the path a resolver actually runs at. Two conditions still return the queryset unplanned, both stated above — no active [`DjangoOptimizerExtension`][glossary-djangooptimizerextension] in the current execution, and a `target_type` with no registered model.

The boundary is the **nested** one. A `<field>Connection` reached under `edges { node { relConnection { ... } } }` needs the walker to recognize a connection *inside* a parent's selection walk and plan a windowed `Prefetch` for it; that is the sibling [`DONE-033-0.0.9`][kanban] card, together with the fallback shapes it names. It arrives as a **walker change plugged into this cooperation point** rather than a connection-field retrofit, which is the durable payoff of putting the seam here: richer planning is bought in the optimizer, and the field's pipeline keeps calling one helper at step 6. The ownership split is named in [`docs/GLOSSARY.md`][glossary], and a genuinely unplanned relation reached through a connection's `edges { node }` response path still trips [Strictness mode][glossary-strictness-mode] `"raise"` — the connection response shape does not hide an N+1 from the detector (no silent cap).

**Aggregate-ordering coexistence.** The plan's `select_related` / [`only()`][glossary-only-projection] columns land on a queryset the [`OrderSet`][glossary-orderset] step may already have grouped: a to-many `orderBy` path is ordered through a `Min` / `Max` aggregate annotation over the related column, which forces a `GROUP BY` on the parent ([`orders/sets.py::OrderSet._resolve_order_expressions`][orders-sets]). The pipeline order is what keeps the two compatible. The aggregate keeps exactly one row per parent, so the cursors index distinct nodes and `totalCount` counts distinct parents; a `select_related` of a to-one relation adds no row multiplication and its columns stay functionally dependent on the grouped parent pk on strict backends (Postgres `ONLY_FULL_GROUP_BY`, MySQL `5.7+`); and the projection narrows the select list the `GROUP BY` follows rather than widening it. So a root connection applies the grouped queryset and then its cursor slice, and a to-many aggregate order never sits beneath the optimizer's window annotations — on the sibling card's nested path a relation connection carrying `orderBy:` is deliberately left unplanned for that same reason ([`DONE-033-0.0.9`][kanban]). Pinned live by [`test_genre_connection_order_by_to_many_no_node_multiplication`][fakeshop-test-library], which runs the whole pipeline over `/graphql/` with the optimizer installed.

Rationale companion — this Decision's justification and its three rejected alternatives: [Decision 11][rationale-d11].

### Decision 12 — No auto-trigger of `finalize_django_types()` for `0.0.9`

The connection field does NOT auto-trigger [`finalize_django_types`][glossary-finalize_django_types] from its constructor. The explicit-finalize contract is unchanged: the consumer calls `finalize_django_types()` once during single-threaded schema setup, as for [`DjangoListField`][glossary-djangolistfield] and every Relay-Node type.

Rationale companion — this Decision's justification and its one rejected alternative: [Decision 12][rationale-d12].

### Decision 13 — Version bumps are owned by the joint `0.0.9` cut

The connection surface ships in the `0.0.9` release ([`CHANGELOG.md`][changelog] `## [0.0.9]`) together with [`DONE-029-0.0.9`][kanban] and the other three Relay cards. The package version is single-sourced in [`__version__`][package-init]; no card slice owns the bump.

Rationale companion — this Decision's justification and its one rejected alternative: [Decision 13][rationale-d13].

### Decision 14 — `connection.py` module and the public-export gate

The connection field ships as the flat module [`django_strawberry_framework/connection.py`][connection], listed under the on-disk package layout in [`docs/TREE.md`][tree], with the flat test file [`tests/test_connection.py`][test-connection], mirroring the [`DjangoListField`][glossary-djangolistfield] / [`tests/test_list_field.py`][test-list-field] pairing.

**`DjangoConnectionField` and `DjangoConnection` are exported from the [`django_strawberry_framework`][package-init] public surface, in Slice 4 with the live fakeshop usage that proves the public shape.** The example imports from the public surface, not a submodule path, and the tested-usage export discipline holds: a symbol reaches `__init__.py` together with a live test proving the end-to-end shape (the same gate `DjangoListField` follows).

**A flat pair, not a `relay/` subpackage — `connection.py` carries the connection surface, and the Root-Node surface (`DjangoNodeField` / `DjangoNodesField` / GlobalID decode dispatch) is the separate flat module [`django_strawberry_framework/relay.py`][relay-root] owned by [`DONE-032-0.0.9`][kanban].** Flat placement follows the rule `list_field.py` follows while `filters/` and `orders/` are subpackages (the [`START.md`][start] fork-when-it-grows advice); [`docs/TREE.md`][tree] records the layout that is on disk.

Rationale companion — this Decision's justification and its two rejected alternatives: [Decision 14][rationale-d14].

## Keyset cursors (`Meta.cursor_field`)

[`Meta.cursor_field`][glossary-metacursor_field] shipped after this card (`0.0.14`); this spec owns its contract because the connection is the only surface it changes. [Decision 9](#decision-9--cursor-encoding-delegated-to-strawberry-keyset-cursors-are-a-separate-opt-in) fixes the split: Strawberry's offset cursors when the key is unset, the package's value cursors when it is declared. Every rule below is enforced in [`keyset.py`][keyset] or at the named site.

**Declaration.** `"cursor_field"` is in `django_strawberry_framework/types/base.py::ALLOWED_META_KEYS`.
Type creation and finalization share the syntax and repeated-name checks in
`django_strawberry_framework/keyset.py::validate_cursor_field_references`.

- Type creation, `django_strawberry_framework/types/base.py::_validate_cursor_field`: a non-empty non-string sequence of strings; each entry one optional leading `-` plus a field name with no `__` traversal; no repeated field name; and the `Meta.connection` Relay-Node gate (`relay.Node` in [`Meta.interfaces`][glossary-metainterfaces] or inherited directly). The tuple is stored on `DjangoTypeDefinition.cursor_field`. [`Meta.connection`][glossary-metaconnection] is not required.
- Finalization, `django_strawberry_framework/keyset.py::validate_cursor_field_columns` (called from `django_strawberry_framework/types/finalizer.py::finalize_django_types`): every entry resolves to a distinct local concrete non-nullable column that is not a `JSONField`, and the last entry is the pk or a `unique=True` column. Aliases for the same Django field count as the same column. The tiebreak is declared, never appended, so the declared order is the connection order with no hidden tail. NULLs are excluded because their placement differs across backends and poisons tuple comparison; `JSONField` because its ordering differs between SQLite and PostgreSQL.

Every failure at either stage is a [`ConfigurationError`][glossary-configurationerror] naming `<Type>.Meta.cursor_field`.

**Mode.** `django_strawberry_framework/connection.py::_generate_connection_class` fixes the vocabulary when it builds the concrete `<TypeName>Connection`: it stores `django_strawberry_framework/keyset.py::declared_cursor_state_for_definition` of the field's captured definition in the class namespace, over the `None` default the `django_strawberry_framework/connection.py::DjangoConnection` class variable `_dst_keyset_state` declares. `django_strawberry_framework/connection.py::DjangoConnection.resolve_connection` sends a keyset-mode class to `django_strawberry_framework/connection.py::_resolve_keyset_connection` instead of `ListConnection`. Root fields and synthesized relation connections both take this path. A class this module did not generate carries no state and stays offset-mode.

**Cursor format.** `django_strawberry_framework/keyset.py::encode_keyset_cursor` mints `to_base64("dstcursor", <token>)` (`django_strawberry_framework/keyset.py::KEYSET_CURSOR_PREFIX`), where the token is the URL-safe base64 of the AES-SIV encryption of `{"o": <fingerprint>, "v": [<values>]}`:

- the fingerprint is `django_strawberry_framework/keyset.py::order_fingerprint` of the effective order's `order_by` strings, so a cursor is bound to the order it was minted under;
- each value is `Field.value_to_string` of the column (`django_strawberry_framework/keyset.py::serialize_cursor_value`); decode inverts it with `Field.to_python` and rejects a value that does not serialize back to the same string;
- the key is a SHA-512 `salted_hmac` of `SECRET_KEY` under a package salt; decode tries `SECRET_KEY` and then each `SECRET_KEY_FALLBACKS` key, so a rotation that keeps the old key keeps live cursors valid and one that drops it invalidates them;
- AES-SIV mints identical opaque bytes for the same ordering values under the same order and active key on every fetch path (root slicer, per-parent pipeline, windowed and lateral nested fetch). The ciphertext keeps the column values confidential;
- `cryptography` is a soft dependency, imported through `django_strawberry_framework/utils/imports.py::require_optional_module` the first time a cursor is minted or decoded; absent, that call raises an install hint naming the `cryptography>=44.0.0` floor, interpolated from `django_strawberry_framework/utils/imports.py::CRYPTOGRAPHY_FLOOR` (gated against the `pyproject.toml` dev row by `tests/test_ci_governance.py::test_each_floor_constant_matches_its_pyproject_dependency_row`).

`django_strawberry_framework/keyset.py::decode_keyset_cursor` rejects non-base64 input, a foreign prefix (an `arrayconnection` offset cursor), ciphertext no configured key opens, a fingerprint mismatch, and a wrong value count or shape with one [`PaginationArgumentError`][glossary-paginationargumenterror] (`extensions.code` `PAGINATION_INVALID`): `Argument '<name>' contains an invalid cursor for this connection.`, `<name>` being the published name of `after` / `before`. The message does not say which check failed. A `dstcursor` value sent to an offset connection fails `django_strawberry_framework/utils/connections.py::decode_offset_cursor` as a [`PaginationArgumentError`][glossary-paginationargumenterror], so neither vocabulary is accepted by the other.

**Effective order.** With no `orderBy:` and no order from the target's `get_queryset` or manager, `django_strawberry_framework/optimizer/plans.py::effective_connection_order` returns the declared columns, whatever the model's `Meta.ordering`. Any other effective order (a root `orderBy:`, a hook or manager `order_by`, a `.reverse()` or `extra(order_by=...)` order once `django_strawberry_framework/optimizer/plans.py::normalize_order_direction` has written it as explicit forward terms) gets its own columns and fingerprint from `django_strawberry_framework/optimizer/plans.py::effective_cursor_state`. That one derivation serves the root slicer (`django_strawberry_framework/connection.py::_keyset_order_state`), the per-parent pipeline and the plan-time nested window (`django_strawberry_framework/optimizer/nested_planner.py::plan_connection_relation`), so cursors over the same rows match byte for byte across them. A related `__` entry is allowed when every relation it crosses is a non-null forward single relation and its terminal is a concrete non-null column; the mint reads it from an annotation. An entry no cursor can anchor raises `django_strawberry_framework/keyset.py::keyset_contract_error`, a `GraphQLError` that opens `This connection uses keyset cursors (Meta.cursor_field), which` and names the requirement: an expression, aggregate or random term, explicit NULLS positioning, a nullable or `JSONField` column, or a related value read through a type whose `get_queryset` can hide the related row (it reads as NULL).

**Seek.** `django_strawberry_framework/keyset.py::KeysetSeek.plan` owns the predicate structure (per-column direction from `django_strawberry_framework/keyset.py::keyset_seek_greater`, `after:` forward, `before:` flipped); `django_strawberry_framework/keyset.py::KeysetSeek.q` renders it as ORM `Q` and `django_strawberry_framework/keyset.py::keyset_seek_sql` as parameterized SQL for the lateral branch. The ORM uses the OR-expansion `a > x OR (a = x AND b > y) ...` with a redundant leading bound `a >= x` that a matching index can use. The SQL renderer emits a scalar comparison for one column, uses the row-value comparison `(a, b) > (%s, %s)` for uniform multi-column directions, and uses the ORM's leading-bound OR expansion for mixed directions. The terminal column is unique, so the cursor row itself is excluded in both directions.

**Page.** `django_strawberry_framework/connection.py::_resolve_keyset_connection` serves every root and per-parent keyset page:

- the source must be a `QuerySet` (a `Manager` is coerced earlier in the pipeline); a plain iterable raises the keyset `GraphQLError`, and an already-sliced `QuerySet` the connection's usual sliced-source error;
- `totalCount` counts the queryset before any seek; when nothing under `edges` or `pageInfo` is selected no row is fetched, and a selected `totalCount` still counts;
- `after:` and `before:` compose; `first` and `last` are checked against the `relay_max_results` cap with the offset path's messages; `last:` without `first:` fetches through the reversed order and restores forward order in memory; with neither, the page stops at the cap;
- one extra row is fetched; it answers `hasNextPage` on a forward page and `hasPreviousPage` on a backward one, and a supplied `before:` / `after:` answers the opposite flag (`django_strawberry_framework/connection.py::_resolve_keyset_connection`);
- under async execution the page iterates asynchronously and counts with `acount()`.

The queryset reaching the seek has already run `get_queryset`, cascade permissions, `filter:` and `orderBy:`, so a cursor minted under one viewer's visibility replays under another's over only the rows that viewer can see; positions are recomputed per viewer.

**Nested windows.** A selected nested `<field>Connection` over a keyset target is planned as a forward window: `django_strawberry_framework/utils/connections.py::derive_keyset_window_bounds` gives offset 0 and limit `first` (else the cap), and the decoded `after:` seek rides to the fetch strategy. Without `totalCount` the seek lands in the base `WHERE` and the row number counts post-seek rows; with `totalCount` the seek stays out of the `WHERE` so the partition count is pre-seek (`django_strawberry_framework/optimizer/plans.py::apply_window_pagination`), and the lateral strategy downgrades that counted shape to the windowed one. `before:` and `last:`-only shapes raise `UnwindowableConnection` there and are served by the per-parent pipeline with the same cursors.

## Implementation plan

The card ships as **four sequential functional slices plus a doc + card-completion wrap**; later slices build on earlier ones.

| Slice | Files touched | Tests |
| --- | --- | --- |
| 1 — `DjangoConnection[T]` + per-target classes + `Meta.connection` validate+store + `first`/`last` guard | [`django_strawberry_framework/connection.py`][connection] (new — `DjangoConnection`, `_connection_type_for`, `resolve_connection` guard + count), [`django_strawberry_framework/types/base.py`][base] (`"connection"` in `ALLOWED_META_KEYS` + `_validate_connection` + `__init_subclass__` store), [`django_strawberry_framework/types/definition.py`][definition] (`connection` slot), [`tests/test_connection.py`][test-connection] (new), [`tests/types/test_base.py`][test-types-base] (extend) | (`DjangoConnection[T]` shape; `first`+`last` `GraphQLError`; `<TypeName>Connection` generation + caching; `totalCount` present-only-opted-in + counted-only-selected; `Meta.connection` validation + `definition.connection` storage; `ALLOWED_META_KEYS` membership) |
| 2 — `DjangoConnectionField` factory + sidecar argument table + pipeline + resolver contract + optimizer helper + sync/async | [`django_strawberry_framework/connection.py`][connection] (factory + resolver + argument table + pipeline), [`django_strawberry_framework/optimizer/extension.py`][optimizer-extension] (`apply_connection_optimization` + the `apply_to` core `_optimize` shares), [`tests/test_connection.py`][test-connection] (extend), [`tests/optimizer/`][test-extension] (middleware no-regression) | (constructor guards; arg presence/absence; resolver-contract cases; default-ordering; composition order; optimizer helper applies plan; sync + async; `SyncMisuseError`) |
| 3 — verify optimizer cooperation + name the nested-connection planning boundary | [`tests/test_connection.py`][test-connection] / [`tests/optimizer/`][test-extension] (cooperation + strictness seam) — **no new source** (helper landed in Slice 2) | (root connection's to-one plan; its many-side prefetch; strictness `"raise"` surfaces an unplanned relation reached through `edges { node }`) |
| 4 — live HTTP coverage + public-export promotion | [`django_strawberry_framework/__init__.py`][package-init] (export `DjangoConnectionField` / `DjangoConnection`), [`examples/fakeshop/apps/library/schema.py`][fakeshop-library-schema] (root `all_library_genres_connection = DjangoConnectionField(GenreType)` + `GenreType.Meta.connection`), [`examples/fakeshop/test_query/test_library_api.py`][fakeshop-test-library] (extend) | (round-trip incl. `totalCount`; `first`+`last` error; `first: 0`; `totalCount`-omitted no-count; two-alias independent counts) |
| 5 — doc updates + card-completion wrap | [`docs/GLOSSARY.md`][glossary], [`docs/README.md`][docs-readme], [`docs/TREE.md`][tree], [`TODAY.md`][today], [`README.md`][readme], [`CHANGELOG.md`][changelog], [`KANBAN.md`][kanban] | 0 (doc-only) |

## Edge cases and constraints

- **`first: 0`** — returns empty `edges` plus a valid `pageInfo`. Delegated to Strawberry's `ListConnection`; pinned by a Slice 4 live test.
- **`first: N` with N greater than the remaining rows** — returns the actual remainder. Delegated to `ListConnection`.
- **Both `first:` and `last:` in one query** — the package's own `resolve_connection` override raises a `GraphQLError` (Strawberry's `SliceMetadata.from_arguments` does NOT guard it, [Decision 3](#decision-3--build-on-strawberrys-native-relay-machinery-but-own-the-first--last-guard)); surfaced in the GraphQL `errors` array. Pinned by a Slice 4 live test.
- **`after:` cursor under concurrent inserts/deletes** — the query does **not** error, but offset cursors encode a position, not row identity, so inserts/deletes before that position can skip or duplicate rows; offset-cursor stability under *concurrent mutation* is **not guaranteed** on the offset path. A node type that needs it declares `Meta.cursor_field`, whose value-encoded cursors make `after:` a tuple-comparison seek rather than a position ([Decision 9](#decision-9--cursor-encoding-delegated-to-strawberry-keyset-cursors-are-a-separate-opt-in)). This is distinct from cursor stability over a NON-UNIQUE ordering (which needs no concurrency at all): the pipeline's terminal pk tiebreaker (step 5) guarantees a unique total order so a non-unique `orderBy` / `Meta.ordering` does not skip/duplicate rows across pages.
- **Non-unique / unordered base queryset** — the pipeline's deterministic-total-ordering step ([Decision 7](#decision-7--composition-pipeline-visibilityfilterorderdefault-orderoptimizer)) appends the pk as a terminal tiebreaker so the cursors index a unique total order: a fully-unordered [`base_queryset`][querysets] (a model without `Meta.ordering`) becomes `order_by(pk)`; a supplied `orderBy` or model `Meta.ordering` over a non-unique column becomes `order_by(<that>, pk)` (preserved, with the tiebreaker appended); an ordering already ending in a unique non-nullable column is left alone. Pinned by Slice 2 tests.
- **`totalCount` requested but `Meta.connection` omits `total_count`** — the field is absent from the connection type, so the query fails GraphQL validation (unknown field), not at runtime ([Decision 4](#decision-4--djangoconnectiont-base-plus-per-target-concrete-connection-classes)).
- **`totalCount` enabled but not selected by a query** — no count query runs (selection-gated). A `@skip` / `@include` directive that excludes `totalCount` — on the field itself or on the fragment wrapping it — is the same case, because selection is directive-resolved: Strawberry's converted selections carry the field with its already-resolved directive arguments rather than dropping the node, so the predicate applies the include gate itself ([Decision 4](#decision-4--djangoconnectiont-base-plus-per-target-concrete-connection-classes)). Pinned by Slice 4 live tests.
- **Two aliases of the same connection with different `filter:` values** — each carries its own `totalCount` (count on the connection instance, not an `info.context` stash). Pinned by a Slice 4 live test.
- **Consumer `resolver=` returns a `Manager`** — coerced to `QuerySet`, full pipeline ([Decision 7](#decision-7--composition-pipeline-visibilityfilterorderdefault-orderoptimizer)).
- **Consumer `resolver=` returns a non-queryset iterable with `filter:` / `orderBy:` input** — `GraphQLError` (the Meta-driven behavior cannot apply to a non-queryset); without sidecar input, the iterable is paginated. Pinned by Slice 2 tests.
- **A set with a `required` own filter and no `filter:` input** (omitted, `null`, unset variable) — the filter step still runs: the form binds with no data and the request answers what `filter: {}` answers, so a required field that refuses an absent value refuses with `FILTER_INVALID` keyed `required` before any row is read, at a root connection and in a nested `<relation>Connection` alike ([Decision 7](#decision-7--composition-pipeline-visibilityfilterorderdefault-orderoptimizer) step 3). A set with no required own filter answers every row with no filter step, and a consumer `resolver=` returning a non-queryset iterable is paginated as above (no `filter:` input was supplied). An enabled flat copy that takes the own required key is the copy, not the required filter. Pinned by [`test_required_filter_omission_api.py`][fakeshop-test-required-filter-omission].
- **Consumer `resolver=` returns a non-queryset iterable while `totalCount` is selected** (on a `total_count`-opted-in type) — `GraphQLError` (a non-queryset cannot be `.count()`-ed into the non-null `totalCount: Int!` field; the count helper raises a clear package error rather than skipping the count and letting the field return `null`, which would otherwise surface as the engine's `Cannot return null for non-nullable field …totalCount` violation). Symmetric with the sidecar-input case above ([Decision 7](#decision-7--composition-pipeline-visibilityfilterorderdefault-orderoptimizer)). Pinned by a Slice 2 test. Without `totalCount` selected, a non-queryset iterable without sidecar input still paginates normally.
- **Consumer `resolver=` returns an already-sliced `QuerySet`** — `GraphQLError` naming the cause and the fix, raised whether or not sidecar input was supplied ([Decision 7](#decision-7--composition-pipeline-visibilityfilterorderdefault-orderoptimizer)). Pinned by a Slice 2 test.
- **An async `get_queryset` invoked from a sync GraphQL execution** — raises [`SyncMisuseError`][glossary-syncmisuseerror], reusing the shared visibility helpers' contract ([Decision 10](#decision-10--sync--async-resolver-paths-reuse-the-shared-visibility-helpers)); its recourse names `await schema.execute()` / the async view. Under `await schema.execute` every field shape awaits the hook, the default field included, because its pipeline is colored per call. The refusal is pinned in [`tests/test_connection.py`][test-connection]; the awaited default is pinned live over `AsyncDjangoGraphQLView`.
- **Root connection selection (`edges { node { rel } }`)** — planned through this card's cooperation point: the node-level selections drive the plan, so a to-one relation is `select_related`-ed, a many-side relation is prefetched, and the selected scalars become an [`only()`][glossary-only-projection] projection ([Decision 11](#decision-11--the-connection-field-owns-its-optimizer-cooperation-point)). Nothing is planned when no [`DjangoOptimizerExtension`][glossary-djangooptimizerextension] is installed for the execution — the field does not fabricate one. Pinned by Slice 3 tests.
- **Nested connection selection (`edges { node { relConnection { edges { node } } } }`)** — windowed planning of the inner connection is the sibling [`DONE-033-0.0.9`][kanban] card's surface, which plugs into this card's cooperation point and owns its own fallback shapes; this card's contract ends at the root connection's own plan. A [Strictness mode][glossary-strictness-mode] `"raise"` run still surfaces a genuinely unplanned relation reached through a connection's `edges { node }` response path as an N+1 (Slice 3). No silent cap — the ownership split is named in [`docs/GLOSSARY.md`][glossary].
- **Two `DjangoConnectionField`s on the same model** — both resolve to the same `<Type>FilterInputType` / `<Type>OrderInputType` (stable class-derived names via the shared helper machinery), so the schema carries one input type per model ([Decision 6](#decision-6--sidecar-derived-arguments-via-the-fields-argument-table)). Because `totalCount` is per type, both also share the one connection shape for that node type ([Decision 4](#decision-4--djangoconnectiont-base-plus-per-target-concrete-connection-classes)).
- **A connection field over a [`Meta.primary`][glossary-metaprimary]`= False` secondary type** — supported; the field wraps the type it is given. The relation-as-Connection *implicit upgrade* (which must choose a type) is [`DONE-032-0.0.9`][kanban]'s problem.
- **`Meta.connection` on a non-Relay type** — rejected at type creation with [`ConfigurationError`][glossary-configurationerror] ([Decision 8](#decision-8--metaconnection-opt-in-key-stored-on-the-definition)).

## Test plan

Tests live across the package-internal `tests/` tree and the `examples/fakeshop/test_query/` tree, per [`docs/TREE.md`][tree] and [`AGENTS.md`][agents]. Coverage that can be earned by a real GraphQL query is earned there first; the rest lands in [`tests/test_connection.py`][test-connection].

### Slice 1 — `tests/test_connection.py` (new) + `tests/types/test_base.py` (extend)

- `test_django_connection_is_listconnection_subclass` — `DjangoConnection[T]` is a [`strawberry.relay.ListConnection`][strawberry-relay]`[T]` subclass, no `total_count` field.
- `examples/fakeshop/test_query/test_connection_pagination_api.py::test_live_first_and_last_together_is_graphql_error` — both generated connection shapes reject `first` with `last` over HTTP (the package's own guard; Strawberry's `SliceMetadata` does not). `tests/test_connection.py::test_first_and_last_guard_on_generated_subclass` keeps the private ordering (the guard answers before the deadline check or the `info.selected_fields` prime runs) and `::test_first_and_last_guard_with_unset` the Python-only `strawberry.UNSET` input: an omitted argument does not trip the guard.
- `test_connection_type_for_caches_per_target` / `test_connection_type_for_generates_named_subclass_when_opted_in` / `test_connection_type_for_returns_concrete_subclass_without_opt_in` / `test_connection_type_for_returns_concrete_subclass_when_total_count_false` / `test_generated_connection_name_uses_graphql_type_name_not_python_name` — `_connection_type_for` returns one cached class per node type; every node type yields a generated concrete `<TypeName>Connection` named from the type's canonical GraphQL name, carrying `total_count` only when the type opts in, never the generic alias.
- `test_connection_pagination_api.py::test_total_count_is_a_field_only_on_the_connection_that_opted_in` (live) / `test_total_count_requested_true_when_selected` / `test_total_count_requested_false_when_absent` / `test_total_count_requested_scoped_to_direct_children` / `test_total_count_requested_recurses_through_fragments` — `totalCount` exists only for an opted-in type, and the count runs only when `totalCount` is one of the connection's OWN selected fields (fragment wrappers at that level included; a `totalCount` deeper inside `edges { node { ... } }` excluded).
- the `connection` row of `test_shipped_meta_key_is_allowed_not_deferred` (in `tests/types/test_base.py`) — `"connection"` in [`ALLOWED_META_KEYS`][base], not in [`DEFERRED_META_KEYS`][base].
- `test_meta_connection_non_dict_raises` / `test_meta_connection_unknown_subkey_raises` / `test_meta_connection_non_bool_total_count_raises` / `test_meta_connection_non_relay_type_raises` — the four `_validate_connection` failures raise [`ConfigurationError`][glossary-configurationerror].
- `test_meta_connection_stored_on_definition` — the normalized value lands on `definition.connection` ([Decision 8](#decision-8--metaconnection-opt-in-key-stored-on-the-definition)).

### Slice 2 — `tests/test_connection.py` (extend) + `tests/optimizer/` (no-regression)

- `test_connection_field_requires_djangotype` / `test_connection_field_requires_djangotype_subclass` / `test_connection_field_rejects_non_callable_resolver` / `test_connection_field_requires_relay_node` — the three `DjangoListField`-style guards plus the Relay-Node guard each raise [`ConfigurationError`][glossary-configurationerror]. `test_connection_field_accepts_direct_relay_node_inheritance` pins the other accepted spelling of the fifth.
- `test_connection_pagination_api.py::test_root_connection_arguments_follow_declared_sidecars` (live presence over the shipped connections) / `examples/fakeshop/test_query/test_connection_fields_api.py::test_connection_field_omits_args_without_sidecars` (the neither-sidecar shape no shipped connection has) — argument presence/absence tracks the sidecars (the field's argument table).
- `test_connection_field_registers_sidecars_against_orphan_ledgers` — the referenced FilterSet/OrderSet are recorded against `_helper_referenced_filtersets` / `_helper_referenced_ordersets`.
- `examples/fakeshop/test_query/test_connection_fields_api.py::test_consumer_resolver_manager_coerced` / `..._queryset_full_pipeline` / `..._iterable_without_sidecar_input_paginates` / `..._iterable_with_sidecar_input_raises` — the four consumer-`resolver=` cases ([Decision 7](#decision-7--composition-pipeline-visibilityfilterorderdefault-orderoptimizer)).
- `examples/fakeshop/test_query/test_connection_fields_api.py::test_consumer_resolver_iterable_with_total_count_selected_raises` — on a `total_count`-opted-in type, a consumer `resolver=` returning a non-queryset iterable while the query selects `totalCount` raises a clear package `GraphQLError` (NOT the engine's `Cannot return null for non-nullable field …totalCount` violation) — the `totalCount`-over-non-queryset half of the [Decision 7](#decision-7--composition-pipeline-visibilityfilterorderdefault-orderoptimizer) consumer-resolver contract; the count helper raises rather than skipping the count.
- `examples/fakeshop/test_query/test_connection_fields_api.py::test_consumer_resolver_pre_sliced_queryset_raises_clear_error` — an already-sliced `QuerySet` return raises the package `GraphQLError` rather than leaking Django's `Cannot reorder a query once a slice has been taken`.
- `test_default_ordering_applied_when_unordered` / `test_default_ordering_preserves_existing_ordering` — the default-ordering step through the field. `test_finalize_queryset_appends_pk_tiebreaker_to_non_unique_ordering` / `test_finalize_queryset_preserves_meta_ordering_and_appends_pk` / `test_finalize_queryset_skips_pk_when_terminal_already_unique` pin the same three cases plus the already-unique-terminal skip directly on the pipeline tail, and `tests/optimizer/test_plans.py::TestDeterministicOrder.test_ends_in_unique_column_string_refs` / `tests/optimizer/test_plans.py::TestDeterministicOrder.test_ends_in_unique_column_expression_refs` / `tests/optimizer/test_plans.py::TestDeterministicOrder.test_ends_in_unique_column_unnameable_terminal` pin the predicate itself.
- `examples/fakeshop/test_query/test_connection_fields_api.py::test_connection_resolver_composition_order` — visibility before filter before order, with `totalCount` captured pre-slice on the post-filter set. The last two steps are pinned where they are decided rather than by call-order instrumentation: the `test_finalize_queryset_*` rows above for the default order, and `examples/fakeshop/test_query/test_library_shapes_api.py::test_printing_edition_non_key_selection_reads_the_edition_table` / `tests/test_connection.py::test_apply_connection_optimization_short_circuits_without_optimizer` / `::test_apply_connection_optimization_short_circuits_when_target_has_no_model` for the plan step before the slice.
- [`examples/fakeshop/test_query/test_required_filter_omission_api.py`][fakeshop-test-required-filter-omission] — a set with a `required` own filter refuses `filter:` omitted / `null` / unset (sync and async, no row read) as it refuses `filter: {}`, answers once given the key, and its nested `<relation>Connection` is refused, not window-planned; a set with no required filter keeps its one-query root and two-query nested reads; an iterable `resolver=` passes through; an enabled flat copy taking the own required key answers every row, `flat=False` refuses; a `required` `BooleanFilter` beside a checkbox answers an omitted `filter:` with the `filter: {}` rows, and its nested page is read per parent in exactly 4 queries; a child's required leaf copied flat onto a nested target set keeps that set unbound and its two-query window.
- `examples/fakeshop/test_query/test_connection_fields_api.py::test_connection_resolver_async_dispatch` (the async `execute` path, `.acount()` included) / `examples/fakeshop/test_query/test_connection_fields_api.py::test_sync_http_refuses_an_async_get_queryset_on_the_connection` (the refusal and its recourse text; `tests/test_connection.py::test_sync_context_async_get_queryset_refusal_is_a_sync_misuse_error` keeps its exception class) / `test_list_field_async_api.py::test_async_default_connection_awaits_an_async_get_queryset` (live: a default field awaits an async `get_queryset` under the async view) — the per-call pipeline coloring of [Decision 10](#decision-10--sync--async-resolver-paths-reuse-the-shared-visibility-helpers). `test_list_field_async_api.py::test_async_a_database_reading_sidecar_gate_answers_its_own_verdict` (live: a `has_perm` filter / order gate on a default connection, a plain-`def` connection and a plain-`def` list field answers its own denial, then the page), `test_library_api.py::test_library_declared_model_choice_filter_validates_on_the_root_connection_async` / `::test_library_declared_model_choice_filter_validates_on_a_nested_connection_async` (live: the shipped declared `ModelChoiceFilter` / `ModelMultipleChoiceFilter` answers its own served page and `invalid_choice` on the root and the synthesized nested connection) and `test_keyset_api.py::test_async_keyset_sync_resolver_selecting_no_page_builds_its_connection_in_place` pin the sync-shaped fields taking the async pipeline; `test_an_awaited_connection_source_resolving_to_another_awaitable_fails_closed` pins the one-await refusal and `tests/test_relay_connection.py::test_consume_window_recovery_runs_the_async_pipeline_under_async_execution` the windowed fallback's per-call coloring; the `connection` rows of `examples/fakeshop/test_query/test_relations_async_api.py::test_reverse_fk_over_a_deferred_to_field_key_reads_over_http` / `::test_hooked_generic_relation_on_a_cold_content_type_cache_reads_over_http` pin a synthesized sibling building its related manager off the event loop (a deferred `to_field` key, a cold `ContentType` cache) on both executors. The sync path has no dedicated dispatch row because every `execute_sync` row above drives it; its misuse boundaries are pinned live by `examples/fakeshop/test_query/test_connection_fields_api.py::test_async_http_refuses_a_sync_connection_resolver_returning_a_coroutine` / `::test_sync_http_refuses_an_async_only_connection_source` (an async generator, a `partial` around one, a plain `def` returning one), their exception classes by the `tests/test_connection.py` `*_refusal_is_a_sync_misuse_error` rows, and its async counterpart by `examples/fakeshop/test_query/test_connection_fields_api.py::test_connection_async_generator_resolver_executes_on_async_path`.
- `tests/test_connection.py::test_pipeline_async_coerces_manager_source_and_finalizes` / `examples/fakeshop/test_query/test_connection_fields_api.py::test_async_http_refuses_a_connection_resolver_resolving_to_another_awaitable` / `::test_connection_async_pipeline_applies_filter_and_order` / `::test_async_consumer_resolver_iterable_with_total_count_selected_raises` — the async pipeline mirrors the sync one step for step and guard for guard.
- `test_optimize_delegates_to_the_shared_apply_to_core` (in `tests/optimizer/test_extension.py`) — a non-connection root field still has its plan built and applied, and `_optimize` delegates to the shared `apply_to` core.

### Slice 3 — optimizer cooperation

- `examples/fakeshop/test_query/test_library_shapes_api.py::test_printing_edition_non_key_selection_reads_the_edition_table` — a root `DjangoConnectionField`'s pre-slice queryset is run through `apply_connection_optimization` (the field's cooperation point, [Decision 11](#decision-11--the-connection-field-owns-its-optimizer-cooperation-point)); the middleware never reaches the queryset behind a connection result, so a planned JOIN in the page statement proves the field's own helper ran: `allLibraryPrintingsConnection { edges { node { edition { imprint } } } }` is one `library_printing` statement JOINing `library_edition`, with no separate edition read. Under `strictness="raise"`, `examples/fakeshop/test_query/test_connection_fields_api.py::test_root_connection_plans_a_forward_fk_join_that_raise_accepts` and `::test_root_connection_plans_a_many_side_prefetch_that_raise_accepts` pin the JOIN and the batched prefetch with their root projections, and `::test_root_connection_elides_an_id_only_forward_fk_that_raise_accepts` pins the planned keys' `items.edges.node` response path.
- `examples/fakeshop/test_query/test_products_visibility_api.py::test_anonymous_planned_list_relation_omits_the_targets_private_rows` (and its staff / connection siblings) — the many-side half of the same contract: `allCategories(first: 3) { edges { node { name items { name } } } }` loads `items` in ONE batched `products_item` query rather than a JOIN, while the one category statement keeps the parent projection (the read `name`, never the unselected `description`).
- `examples/fakeshop/test_query/test_connection_fields_api.py::test_nested_connection_unplanned_raises_under_strictness` — with no optimizer extension installed and an empty strictness context, a relation access reached through `edges { node { items } }` trips [`types/resolvers.py::_check_n1`][resolvers] and surfaces as `OptimizerError("Unplanned N+1: items")`. It pins that the connection response shape does not blind the strictness detector (no silent cap); the fallback shapes of a *planned* nested connection belong to [`DONE-033-0.0.9`][kanban].

### Slice 4 — `examples/fakeshop/test_query/test_library_api.py` (extend)

Against a root `DjangoConnectionField(GenreType)` (Relay-Node-shaped, `GenreFilter` / `GenreOrder` sidecars, `Meta.connection = {"total_count": True}`), imported from the public surface and reached through the live `/graphql/` HTTP stack (per the fakeshop reload pattern):

- `test_genre_connection_full_round_trip` — `edges { node { id name } } pageInfo { hasNextPage endCursor } totalCount` with `filter:` + `orderBy:` + `first:` + `after:`; assert ordering, page boundaries, `endCursor`, `totalCount` == unpaginated post-filter count; no `errors`.
- `test_genre_connection_first_and_last_rejected` — both `first:` and `last:` returns a GraphQL `errors` entry (the package's own guard).
- `test_genre_connection_first_zero_empty_edges` — `first: 0` returns empty `edges` + valid `pageInfo`.
- `test_genre_connection_total_count_omitted_no_count` — a query without `totalCount` returns correct edges and issues no `COUNT(` SQL at all, asserted over the captured queries rather than inferred from the wire shape — the selection-gating contract.
- `test_genre_connection_total_count_skip_include_no_count` — the directive half of the same contract: a direct `@skip(if: true)`, a variable-driven `@include(if: $show)` with `$show = false`, and a named-fragment-wrapped `@skip(if: true)` each omit the field and issue zero `COUNT(` SQL, with a `@skip(if: false)` control proving the count still fires when the directive resolves to keep.
- `test_genre_connection_two_aliases_independent_total_counts` — two aliases with different `filter:` values return independent `totalCount`s — the per-instance-count contract.

### Keyset cursors — [`examples/fakeshop/test_query/test_keyset_api.py`][fakeshop-test-keyset] (live) + [`tests/test_keyset.py`][test-keyset] / [`tests/test_keyset_connection.py`][test-keyset-connection]

The live rows run against the library app's `IssueType` (`cursor_field = ("-number", "id")`, a descending column with an ascending pk tiebreak, and a `get_queryset` that hides embargoed issues from non-staff viewers) through the root `allLibraryIssuesConnection` and the nested `PeriodicalType.issuesConnection`. The [Keyset cursors](#keyset-cursors-metacursor_field) section's rules map to:

- Declaration and column rules: `tests/test_keyset.py::test_validate_cursor_field_references_match_declaration_rules`, `tests/test_keyset.py::test_validate_cursor_field_rejects_nullable_column`, `tests/test_keyset.py::test_validate_cursor_field_rejects_json_column`; `tests/test_keyset_connection.py::test_keyset_connection_context_resolves_without_connection_opt_in` (no `Meta.connection` needed).
- Value cursors and drift: `examples/fakeshop/test_query/test_keyset_api.py::test_root_keyset_first_page_orders_by_cursor_field`, `examples/fakeshop/test_query/test_keyset_api.py::test_root_keyset_round_trip_and_pre_seek_total_count`, `examples/fakeshop/test_query/test_keyset_api.py::test_root_keyset_page_survives_inserts_and_deletes_before_cursor`, `examples/fakeshop/test_query/test_keyset_api.py::test_root_keyset_backward_pagination`.
- Format and rejection: `examples/fakeshop/test_query/test_keyset_api.py::test_root_keyset_cursors_are_deterministic`, `examples/fakeshop/test_query/test_keyset_api.py::test_root_keyset_cursors_do_not_disclose_ordering_values`, `examples/fakeshop/test_query/test_keyset_api.py::test_root_keyset_rejects_tampered_and_offset_cursors`, `examples/fakeshop/test_query/test_keyset_api.py::test_root_keyset_cursor_survives_a_secret_key_rotation_that_keeps_the_fallback`; `tests/test_keyset.py::test_cursor_crypto_is_a_soft_dependency`.
- Effective order: `examples/fakeshop/test_query/test_keyset_api.py::test_root_keyset_order_by_mints_order_fingerprinted_cursors`, `examples/fakeshop/test_query/test_keyset_api.py::test_root_keyset_order_by_related_path_seeks_via_annotation`, `examples/fakeshop/test_query/test_keyset_api.py::test_hook_ordered_cursor_bytes_match_across_root_window_and_per_parent_paths`, `examples/fakeshop/test_query/test_keyset_api.py::test_unanchorable_hook_order_raises_the_root_keyset_error_nested`, `examples/fakeshop/test_query/test_keyset_api.py::test_nullable_hook_order_column_raises_the_root_keyset_error_nested`.
- Seek rendering: `tests/test_keyset.py::test_keyset_seek_q_mixed_directions_both_ways`, `tests/test_keyset.py::test_keyset_seek_sql_uniform_row_value_and_mixed_or_expansion`.
- Page and visibility: `examples/fakeshop/test_query/test_keyset_api.py::test_root_keyset_total_count_only_does_not_fetch_edges`, `examples/fakeshop/test_query/test_keyset_api.py::test_root_keyset_unbounded_after_caps_at_relay_max_results`, `examples/fakeshop/test_query/test_keyset_api.py::test_keyset_cursor_decode_is_permission_aware`, `examples/fakeshop/test_query/test_keyset_api.py::test_keyset_list_source_is_rejected_over_http`, `examples/fakeshop/test_query/test_keyset_api.py::test_async_keyset_after_cursor_continues_the_page`.
- Nested windows: `examples/fakeshop/test_query/test_keyset_api.py::test_nested_keyset_window_is_one_batched_query`, `examples/fakeshop/test_query/test_keyset_api.py::test_nested_keyset_after_uniform_value_position_and_pre_seek_totals`, `examples/fakeshop/test_query/test_keyset_api.py::test_nested_keyset_backward_falls_back_per_parent_with_same_cursors`; `tests/test_keyset.py::test_derive_keyset_window_bounds_backward_shapes_are_unwindowable`, `tests/test_keyset.py::test_lateral_counted_keyset_downgrades_to_windowed`.

## Doc updates

The Slice 5 doc homes, as the [Slice checklist](#slice-checklist) states them:

- [`docs/GLOSSARY.md`][glossary]: [`DjangoConnectionField`][glossary-djangoconnectionfield], [`DjangoConnection`][glossary-djangoconnection], and [`Meta.connection`][glossary-metaconnection] are `shipped (0.0.9)` in the [Index][glossary-index] and entry bodies; the `DjangoConnectionField` body carries the sidecar-derived arguments, the composition order, the opt-in `totalCount`, the per-shape connection class, and the cooperation-point note (the field owns its optimizer seam; nested-connection window planning is [Connection-aware optimizer planning][glossary-connection-aware-optimizer-planning]'s).
- [`docs/README.md`][docs-readme]: the `DjangoConnectionField` section.
- [`docs/TREE.md`][tree]: [`connection.py`][connection] and [`tests/test_connection.py`][test-connection].
- [`TODAY.md`][today] / [`README.md`][readme]: the products root fields are `DjangoConnectionField`s.
- [`CHANGELOG.md`][changelog]: the `### Added` bullets under `## [0.0.9]`.
- [`KANBAN.md`][kanban]: [`DONE-030-0.0.9`][kanban], with its spec reference at [`docs/SPECS/spec-030-connection_field-0_0_9.md`][spec-030].

## Risks and open questions

Every question this card opened is answered by a Decision above. One rule stands:

- **Every Strawberry-mechanism claim is pinned to a derivation baseline, and the declared floor is a range, not a point.** The upstream behaviors this spec relies on — `SliceMetadata.from_arguments` does not reject `first` + `last` ([Decision 3](#decision-3--build-on-strawberrys-native-relay-machinery-but-own-the-first--last-guard)), `ConnectionExtension.resolve` forwards the non-pagination `**kwargs` to the inner resolver and does not await its return ([Decision 6](#decision-6--sidecar-derived-arguments-via-the-fields-argument-table) / [Decision 10](#decision-10--sync--async-resolver-paths-reuse-the-shared-visibility-helpers)), and `ListConnection.resolve_connection` receives the pagination arguments ([Decision 4](#decision-4--djangoconnectiont-base-plus-per-target-concrete-connection-classes)) — hold for the `uv.lock`-resolved release, while `pyproject.toml` declares an open `strawberry-graphql>=0.322.2` floor, so the *mechanism* can drift across the supported range even where the conclusion holds. [Decision 10](#decision-10--sync--async-resolver-paths-reuse-the-shared-visibility-helpers)'s per-call dispatch was executed at `0.322.2` (the floor) and `0.327.7`, and `ConnectionExtension.resolve` / `resolve_async`, `ListConnection.resolve_connection` and `build_field_extension_resolvers` hash identically (docstring-stripped AST) across the 21 releases from `0.322.2` to `0.327.7` inclusive. A supported version that changes any of them requires the affected Decision to be re-derived by executing against that version — never read forward from this document, and never inferred from a changelog.

## Out of scope (explicitly tracked elsewhere)

- **Root `node(id:)` / `nodes(ids:)`, the relation-as-Connection upgrade, `DjangoNodeField` / `DjangoNodesField`** ([`DjangoNodeField`][glossary-djangonodefield]) — the [Full Relay story][kanban] ([`DONE-032-0.0.9`][kanban]), which depends on this card.
- **Connection-aware optimizer planning** ([Connection-aware optimizer planning][glossary-connection-aware-optimizer-planning]) — the sibling [`DONE-033-0.0.9`][kanban] card; plugs into this card's cooperation point.
- **Django-model-based GlobalID encoding** — the sibling [`DONE-031-0.0.9`][kanban] card.
- **`search:` argument** ([`Meta.search_fields`][glossary-metasearch_fields]) — planned for `0.1.2`.
- **`Meta.fields_class` field-selection composition** ([`FieldSet`][glossary-fieldset], [`Meta.fields_class`][glossary-metafields_class]) — planned for `0.1.1`.
- **`aggregates` argument** ([`AggregateSet`][glossary-aggregateset], [`Meta.aggregate_class`][glossary-metaaggregate_class], [`RelatedAggregate`][glossary-relatedaggregate]) — planned for `0.1.3`.
- **Permissions cascade** ([`apply_cascade_permissions`][glossary-apply_cascade_permissions]) — `0.0.10`'s surface; the connection field reaches it through [`get_queryset`][glossary-get_queryset-visibility-hook].
- **`filters=` / `order=` / `total_count=` per-field overrides** — not offered ([Decision 5](#decision-5--factory-function-mechanism-meta-only-derivation)).
- **`Meta.cursor_field` / keyset cursors** — built in [`django_strawberry_framework/keyset.py`][keyset] after this card ([Decision 9](#decision-9--cursor-encoding-delegated-to-strawberry-keyset-cursors-are-a-separate-opt-in)); the contract is the [Keyset cursors](#keyset-cursors-metacursor_field) section.
- **`Meta.relation_shapes` (list-vs-connection relation opt-out)** — [`DONE-032-0.0.9`][kanban].
- **Auto-trigger of `finalize_django_types()`** — not built ([Decision 12](#decision-12--no-auto-trigger-of-finalize_django_types-for-009)): no shipped helper auto-triggers finalization, so the explicit consumer call is the only trigger and the direction is recorded as not adopted ([`spec-010-foundation-0_0_4.md`][spec-010] #"Layer 3: Finalization trigger"). Any future helper that takes it up owes the single-threaded-setup-window guarantee the card body named — constrained to schema-construction time, or a real lock around the finalizer.

## Definition of done

The completion contract, grouped by slice.

**Spec + companion CSV**

1. [`docs/SPECS/spec-030-connection_field-0_0_9.md`][spec-030] (this document) is at the canonical structured filename per [Decision 1](#decision-1--spec-filename-and-canonical-naming), with companion [`docs/SPECS/appx/spec-030-connection_field-0_0_9-terms.csv`][spec-030-terms] anchoring every project-specific term that **has** a [`docs/GLOSSARY.md`][glossary] heading; [`uv run python scripts/check_spec_glossary.py --spec docs/SPECS/spec-030-connection_field-0_0_9.md`][check-spec-glossary] reports `OK: <N> terms`. The [`Meta.connection`][glossary-metaconnection] symbol has a [`docs/GLOSSARY.md`][glossary] heading and a row in the CSV anchoring it there.

**Slice 1 — `DjangoConnection[T]` + per-target classes + `Meta.connection`**

2. [`django_strawberry_framework/connection.py`][connection] ships `DjangoConnection[NodeType]` (a [`strawberry.relay.ListConnection`][strawberry-relay] subclass, no `total_count`, `resolve_connection` raises a `GraphQLError` on `first` + `last`) and a cached `_connection_type_for(target_type, definition)` that returns a generated concrete `<TypeName>Connection` for every node type — never the generic alias — carrying `total_count` (selection-gated, counted on the post-filter pre-slice source, attached to the connection instance) only when the type opts in, per [Decision 3](#decision-3--build-on-strawberrys-native-relay-machinery-but-own-the-first--last-guard) / [Decision 4](#decision-4--djangoconnectiont-base-plus-per-target-concrete-connection-classes).
3. [`django_strawberry_framework/types/base.py::ALLOWED_META_KEYS`][base] contains `"connection"` (not in [`DEFERRED_META_KEYS`][base]); `_validate_connection` rejects a non-dict, an unknown sub-key, a non-bool `total_count`, and a non-Relay type with [`ConfigurationError`][glossary-configurationerror]; the normalized value is stored on [`DjangoTypeDefinition.connection`][definition] ([Decision 8](#decision-8--metaconnection-opt-in-key-stored-on-the-definition)). [`tests/test_connection.py`][test-connection] + [`tests/types/test_base.py`][test-types-base] cover the slice.

**Slice 2 — `DjangoConnectionField` factory**

4. [`django_strawberry_framework/connection.py`][connection] ships `DjangoConnectionField(target_type, *, resolver=None, …)` (Meta-only — no `filters=` / `order=` / `total_count=`) running the four [`DjangoListField`][glossary-djangolistfield]-style guards plus the Relay-Node guard, publishing `filter:` / `orderBy:` through the field's argument table (the FilterSet/OrderSet registered against the orphan ledgers), and returning `relay.connection(_connection_type_for(target_type, definition), …)` ([Decision 5](#decision-5--factory-function-mechanism-meta-only-derivation) / [Decision 6](#decision-6--sidecar-derived-arguments-via-the-fields-argument-table)).
5. The resolver applies the composition pipeline `get_queryset` → `filter` (when given, or on a set with a `required` own filter) → `orderBy` → default-order → optimizer-plan → slice with the consumer-`resolver=` contract (`Manager` coerced, unsliced `QuerySet` piped, already-sliced `QuerySet` rejected, non-queryset iterable paginated only without sidecar input else `GraphQLError`); sync/async reuse [`utils/querysets.py`][querysets]'s `apply_type_visibility_sync` / `apply_type_visibility_async` + `apply_sidecar_sync` / `apply_sidecar_async`, and a sync-context async-`get_queryset` raises [`SyncMisuseError`][glossary-syncmisuseerror] ([Decision 7](#decision-7--composition-pipeline-visibilityfilterorderdefault-orderoptimizer) / [Decision 10](#decision-10--sync--async-resolver-paths-reuse-the-shared-visibility-helpers)). The plan-application core [`DjangoOptimizerExtension.apply_to`][optimizer-extension] takes `target_type` / `target_model` and is reached before the slice through [`apply_connection_optimization`][optimizer-extension] ([Decision 11](#decision-11--the-connection-field-owns-its-optimizer-cooperation-point)); the middleware's `_optimize` delegates to the same core, so that path is behavior-identical for non-connection fields. [`tests/test_connection.py`][test-connection] covers guards, arg derivation, the resolver-contract cases, default-ordering, composition order, and sync/async.

**Slice 3 — optimizer cooperation**

6. A root `DjangoConnectionField`'s pre-slice queryset is run through `apply_connection_optimization` (the field's own cooperation point, [Decision 11](#decision-11--the-connection-field-owns-its-optimizer-cooperation-point)) — the field publishes an [`OptimizationPlan`][glossary-djangooptimizerextension] to `info.context` before the slice, which the middleware never does for a connection field, and the plan is derived from the `edges { node { ... } }` selections so a root connection plans `select_related` / `prefetch_related` / [`only()`][glossary-only-projection] exactly as a [`DjangoListField`][glossary-djangolistfield] over the node type does, with the connection response path carried into the planned resolver keys. Nested `<field>Connection` window planning belongs to [`DONE-033-0.0.9`][kanban], which plugs into this seam. A [Strictness mode][glossary-strictness-mode] `"raise"` test pins that a genuinely unplanned relation reached through a connection's `edges { node }` response path still surfaces as an N+1; the middleware path is unchanged for non-connection fields. The ownership split is named in [`docs/GLOSSARY.md`][glossary] (no silent cap).

**Slice 4 — live HTTP coverage + public export**

7. `DjangoConnectionField` / `DjangoConnection` are exported from [`django_strawberry_framework/__init__.py`][package-init] ([Decision 14](#decision-14--connectionpy-module-and-the-public-export-gate)). A root `all_library_genres_connection = DjangoConnectionField(GenreType)` (Relay-Node, `GenreFilter` / `GenreOrder`, `Meta.connection = {"total_count": True}`) lives in [`examples/fakeshop/apps/library/schema.py`][fakeshop-library-schema], importing from the public surface. Live HTTP tests in [`examples/fakeshop/test_query/test_library_api.py`][fakeshop-test-library] cover the filter+orderBy+first+after round-trip (incl. `totalCount`, no `errors`), the `first`+`last` `GraphQLError`, `first: 0` empty edges, the `totalCount`-omitted no-count path, and two-alias independent counts (per the [Test plan](#test-plan)).

**Slice 5 — doc + card-completion wrap**

8. [`docs/GLOSSARY.md`][glossary] lists [`DjangoConnectionField`][glossary-djangoconnectionfield] / [`DjangoConnection`][glossary-djangoconnection] / [`Meta.connection`][glossary-metaconnection] as `shipped (0.0.9)`; [`docs/README.md`][docs-readme] / [`docs/TREE.md`][tree] / [`TODAY.md`][today] / [`README.md`][readme] reflect the shipped field; [`CHANGELOG.md`][changelog] carries the `### Added` bullets under `## [0.0.9]`.
9. [`KANBAN.md`][kanban] records the card as [`DONE-030-0.0.9`][kanban] with the card body's spec reference pointing at [`docs/SPECS/spec-030-connection_field-0_0_9.md`][spec-030].
10. The surface ships in the `0.0.9` release; the package version is single-sourced in [`__version__`][package-init] ([Decision 13](#decision-13--version-bumps-are-owned-by-the-joint-009-cut)).
11. Package coverage stays at 100% (`fail_under = 100`), gated by CI.

**Keyset cursors (`0.0.14`)**

12. A type declaring [`Meta.cursor_field`][glossary-metacursor_field] makes every connection over it keyset-mode under the [Keyset cursors](#keyset-cursors-metacursor_field) rules, pinned by the rows in the matching [Test plan](#test-plan) subsection; [`docs/GLOSSARY.md`][glossary] lists the key as `shipped (0.0.14)`.

<!-- LINK DEFINITIONS -->

<!-- Root -->
[agents]: ../../AGENTS.md
[changelog]: ../../CHANGELOG.md
[contributing]: ../../CONTRIBUTING.md
[kanban]: ../../KANBAN.md
[readme]: ../../README.md
[start]: ../../START.md
[today]: ../../TODAY.md

<!-- docs/ -->
[docs-readme]: ../README.md
[glossary]: ../GLOSSARY.md
[glossary-aggregateset]: ../GLOSSARY.md#aggregateset
[glossary-apply_cascade_permissions]: ../GLOSSARY.md#apply_cascade_permissions
[glossary-configurationerror]: ../GLOSSARY.md#configurationerror
[glossary-connection-aware-optimizer-planning]: ../GLOSSARY.md#connection-aware-optimizer-planning
[glossary-cross-subsystem-invariants]: ../GLOSSARY.md#cross-subsystem-invariants
[glossary-definition-order-independence]: ../GLOSSARY.md#definition-order-independence
[glossary-djangoconnection]: ../GLOSSARY.md#djangoconnection
[glossary-djangoconnectionfield]: ../GLOSSARY.md#djangoconnectionfield
[glossary-djangolistfield]: ../GLOSSARY.md#djangolistfield
[glossary-djangonodefield]: ../GLOSSARY.md#djangonodefield
[glossary-djangooptimizerextension]: ../GLOSSARY.md#djangooptimizerextension
[glossary-djangotype]: ../GLOSSARY.md#djangotype
[glossary-fieldset]: ../GLOSSARY.md#fieldset
[glossary-filter_input_type]: ../GLOSSARY.md#filter_input_type
[glossary-filterset]: ../GLOSSARY.md#filterset
[glossary-finalize_django_types]: ../GLOSSARY.md#finalize_django_types
[glossary-fk-id-elision]: ../GLOSSARY.md#fk-id-elision
[glossary-get_queryset-visibility-hook]: ../GLOSSARY.md#get_queryset-visibility-hook
[glossary-index]: ../GLOSSARY.md#index
[glossary-metaaggregate_class]: ../GLOSSARY.md#metaaggregate_class
[glossary-metaconnection]: ../GLOSSARY.md#metaconnection
[glossary-metacursor_field]: ../GLOSSARY.md#metacursor_field
[glossary-metadescription]: ../GLOSSARY.md#metadescription
[glossary-metaexclude]: ../GLOSSARY.md#metaexclude
[glossary-metafields]: ../GLOSSARY.md#metafields
[glossary-metafields_class]: ../GLOSSARY.md#metafields_class
[glossary-metafilterset_class]: ../GLOSSARY.md#metafilterset_class
[glossary-metainterfaces]: ../GLOSSARY.md#metainterfaces
[glossary-metamodel]: ../GLOSSARY.md#metamodel
[glossary-metaname]: ../GLOSSARY.md#metaname
[glossary-metanullable_overrides]: ../GLOSSARY.md#metanullable_overrides
[glossary-metaoptimizer_hints]: ../GLOSSARY.md#metaoptimizer_hints
[glossary-metaorderset_class]: ../GLOSSARY.md#metaorderset_class
[glossary-metaprimary]: ../GLOSSARY.md#metaprimary
[glossary-metarequired_overrides]: ../GLOSSARY.md#metarequired_overrides
[glossary-metasearch_fields]: ../GLOSSARY.md#metasearch_fields
[glossary-multi-database-cooperation]: ../GLOSSARY.md#multi-database-cooperation
[glossary-only-projection]: ../GLOSSARY.md#only-projection
[glossary-optimizerhint]: ../GLOSSARY.md#optimizerhint
[glossary-order_input_type]: ../GLOSSARY.md#order_input_type
[glossary-ordering]: ../GLOSSARY.md#ordering
[glossary-orderset]: ../GLOSSARY.md#orderset
[glossary-paginationargumenterror]: ../GLOSSARY.md#paginationargumenterror
[glossary-plan-cache]: ../GLOSSARY.md#plan-cache
[glossary-public-exports]: ../GLOSSARY.md#public-exports
[glossary-queryset-diffing]: ../GLOSSARY.md#queryset-diffing
[glossary-relatedaggregate]: ../GLOSSARY.md#relatedaggregate
[glossary-relatedfilter]: ../GLOSSARY.md#relatedfilter
[glossary-relatedorder]: ../GLOSSARY.md#relatedorder
[glossary-relation-handling]: ../GLOSSARY.md#relation-handling
[glossary-relay-node-integration]: ../GLOSSARY.md#relay-node-integration
[glossary-strawberry_config]: ../GLOSSARY.md#strawberry_config
[glossary-strictness-mode]: ../GLOSSARY.md#strictness-mode
[glossary-syncmisuseerror]: ../GLOSSARY.md#syncmisuseerror
[tree]: ../TREE.md

<!-- docs/SPECS/ -->
[rationale-d10]: appx/spec-030-connection_field-0_0_9-rationale.md#decision-10--sync--async-resolver-paths-reuse-the-shared-visibility-helpers
[rationale-d11]: appx/spec-030-connection_field-0_0_9-rationale.md#decision-11--the-connection-field-owns-its-optimizer-cooperation-point
[rationale-d12]: appx/spec-030-connection_field-0_0_9-rationale.md#decision-12--no-auto-trigger-of-finalize_django_types-for-009
[rationale-d13]: appx/spec-030-connection_field-0_0_9-rationale.md#decision-13--version-bumps-are-owned-by-the-joint-009-cut
[rationale-d14]: appx/spec-030-connection_field-0_0_9-rationale.md#decision-14--connectionpy-module-and-the-public-export-gate
[rationale-d1]: appx/spec-030-connection_field-0_0_9-rationale.md#decision-1--spec-filename-and-canonical-naming
[rationale-d2]: appx/spec-030-connection_field-0_0_9-rationale.md#decision-2--card-scope-boundary-against-the-sibling-relay-cards
[rationale-d3]: appx/spec-030-connection_field-0_0_9-rationale.md#decision-3--build-on-strawberrys-native-relay-machinery-but-own-the-first--last-guard
[rationale-d4]: appx/spec-030-connection_field-0_0_9-rationale.md#decision-4--djangoconnectiont-base-plus-per-target-concrete-connection-classes
[rationale-d5]: appx/spec-030-connection_field-0_0_9-rationale.md#decision-5--factory-function-mechanism-meta-only-derivation
[rationale-d6]: appx/spec-030-connection_field-0_0_9-rationale.md#decision-6--sidecar-derived-arguments-via-the-fields-argument-table
[rationale-d7]: appx/spec-030-connection_field-0_0_9-rationale.md#decision-7--composition-pipeline-visibilityfilterorderdefault-orderoptimizer
[rationale-d8]: appx/spec-030-connection_field-0_0_9-rationale.md#decision-8--metaconnection-opt-in-key-stored-on-the-definition
[rationale-d9]: appx/spec-030-connection_field-0_0_9-rationale.md#decision-9--cursor-encoding-delegated-to-strawberry-keyset-cursors-are-a-separate-opt-in
[spec-030-rationale]: appx/spec-030-connection_field-0_0_9-rationale.md
[spec-010]: spec-010-foundation-0_0_4.md
[spec-015]: spec-015-relay_interfaces-0_0_5.md
[spec-020]: spec-020-list_field-0_0_7.md
[spec-027]: spec-027-filters-0_0_8.md
[spec-028]: spec-028-orders-0_0_8.md
[spec-029]: spec-029-consumer_dx_cleanup-0_0_9.md
[spec-030]: spec-030-connection_field-0_0_9.md
[spec-030-terms]: appx/spec-030-connection_field-0_0_9-terms.csv

<!-- docs/builder/ -->

<!-- django_strawberry_framework/ -->
[base]: ../../django_strawberry_framework/types/base.py
[connection]: ../../django_strawberry_framework/connection.py
[definition]: ../../django_strawberry_framework/types/definition.py
[directives]: ../../django_strawberry_framework/utils/directives.py
[execution-mode]: ../../django_strawberry_framework/utils/execution_mode.py
[keyset]: ../../django_strawberry_framework/keyset.py
[list-field]: ../../django_strawberry_framework/list_field.py
[optimizer-context]: ../../django_strawberry_framework/optimizer/_context.py
[optimizer-extension]: ../../django_strawberry_framework/optimizer/extension.py
[optimizer-plans]: ../../django_strawberry_framework/optimizer/plans.py
[orders-sets]: ../../django_strawberry_framework/orders/sets.py
[package-init]: ../../django_strawberry_framework/__init__.py
[querysets]: ../../django_strawberry_framework/utils/querysets.py
[relay-root]: ../../django_strawberry_framework/relay.py
[resolvers]: ../../django_strawberry_framework/types/resolvers.py

<!-- tests/ -->
[test-connection]: ../../tests/test_connection.py
[test-extension]: ../../tests/optimizer/test_extension.py
[test-keyset]: ../../tests/test_keyset.py
[test-keyset-connection]: ../../tests/test_keyset_connection.py
[test-list-field]: ../../tests/test_list_field.py
[test-types-base]: ../../tests/types/test_base.py

<!-- examples/ -->
[fakeshop-library-schema]: ../../examples/fakeshop/apps/library/schema.py
[fakeshop-test-keyset]: ../../examples/fakeshop/test_query/test_keyset_api.py
[fakeshop-test-library]: ../../examples/fakeshop/test_query/test_library_api.py
[fakeshop-test-required-filter-omission]: ../../examples/fakeshop/test_query/test_required_filter_omission_api.py

<!-- scripts/ -->
[check-spec-glossary]: ../../scripts/check_spec_glossary.py

<!-- .venv/ -->

<!-- External -->
[strawberry-relay]: https://strawberry.rocks/docs/guides/relay
[upstream-cookbook]: https://pypi.org/project/django-graphene-filters/

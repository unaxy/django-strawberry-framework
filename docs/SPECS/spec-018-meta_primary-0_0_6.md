# Spec: Multiple `DjangoType`s per model with `Meta.primary`

Target release: `0.0.6`.
Status: shipped in `0.0.6` (2026-05-19).
Owner: package maintainer.
Predecessors: [`docs/GLOSSARY.md`][glossary] (entries [`DjangoType`][glossary-djangotype], [`Meta.primary`][glossary-metaprimary], [`Relation handling`][glossary-relation-handling], [`finalize_django_types`][glossary-finalize-django-types]), [`KANBAN.md`][kanban] card `DONE-018-0.0.6`.
Card line: ["Multiple DjangoTypes per model with `Meta.primary`"][kanban]

The reasons behind each Decision and the alternatives it rejected live in the companion
[`spec-018-meta_primary-0_0_6-rationale.md`][spec-018-rationale]. This file states the contract.

## Key glossary references

Skim these [`docs/GLOSSARY.md`][glossary] entries first — they anchor the vocabulary used throughout the spec:

- [`DjangoType`][glossary-djangotype] — the base class; several subclasses may share one `Meta.model`.
- [`Meta.primary`][glossary-metaprimary] — the `Meta` key this spec defines; `shipped (0.0.6)`.
- [`finalize_django_types`][glossary-finalize-django-types] — runs the cross-type ambiguity audit after every subclass has registered.
- [`Relation handling`][glossary-relation-handling] — the resolution path that binds a relation target to the **primary** `DjangoType` for the related model (or to the lone registered type when no primary is declared).
- [`DjangoOptimizerExtension`][glossary-djangooptimizerextension] — its return-type lookup (`registry.get_definition`) and schema-audit pass must keep working when a model has multiple registered types.
- [`ConfigurationError`][glossary-configurationerror] — raised at registration time for duplicate-primary collisions and at finalization for unresolved-primary models.
- [Choice enum generation][glossary-choice-enum-generation] — enums are cached by `(model, field_name)`; multiple types reading the same choice column **share one enum**.

Project conventions to follow:

- [`AGENTS.md`][agents] — test placement and the schema-execution test style.
- [`CONTRIBUTING.md`][contributing] — 100% coverage gate; the single-sourced version.
- [`KANBAN.md`][kanban] — the `DONE-018-0.0.6` card.
- [`docs/TREE.md`][tree] — package and test layout.

## Slice checklist

Each top-level item maps to one commit in the [Implementation plan](#implementation-plan).

- [ ] Slice 1: Registry multi-type storage + primary tracking
  - [ ] `django_strawberry_framework/registry.py::TypeRegistry` stores `_types: dict[type[models.Model], list[type[DjangoType]]]` per [Decision 2](#decision-2--registry-data-model). Append-on-register; insertion order preserved; identity-based duplicate no-op.
  - [ ] `_primaries: dict[type[models.Model], type[DjangoType]]` tracks the explicit primary. Single source of truth for which type is primary for each model.
  - [ ] `_definitions` maps each registered type to its `DjangoTypeDefinition`, whose `model` is the type's one model (the reverse lookup).
  - [ ] `register(definition, *, primary: bool = False)` per [Decision 3](#decision-3--register-signature-and-collision-rules); the type is `definition.origin` and the model `definition.model`.
    - First registration of a type: store the definition, append the type to `_types[model]`; if `primary=True`, set `_primaries[model] = type_cls`.
    - Re-registration of the *same* definition **with the same effective `primary` state** (both `False`, or both `True` against the already-stored primary): no-op.
    - Re-registration of the *same* definition with a `primary` flag that disagrees with the stored value — in **either direction** (`False`→`True` *or* `True`→`False`): raise `ConfigurationError("<type> is already registered for <model>; primary flag cannot be flipped on re-register")`.
    - A *different* definition for an already-registered type: raise `ConfigurationError("<type> already has a registered DjangoTypeDefinition")`.
    - Registration of a *different* type for `model`: append. If new `primary=True` and `_primaries[model]` already set to a different class: raise `ConfigurationError` (duplicate primary).
    - **Refusal before mutation:** every refusal runs before anything is stored, so a refused call leaves `_definitions`, `_types` and `_primaries` as it found them and nothing is restored.
  - [ ] `get(model) -> type[DjangoType] | None` per [Decision 4](#decision-4--registryget-semantics):
    - If `_primaries[model]` set: return it.
    - Else if exactly one type registered for `model`: return that single type.
    - Else (multiple types, no primary): return `None`. This is the "ambiguous; awaiting finalization audit" state.
  - [ ] `primary_for(model) -> type[DjangoType] | None` — returns `_primaries.get(model)` directly. Distinct from `get()` so callers can tell the difference between "single registered type with no primary flag" and "explicitly declared primary".
  - [ ] `types_for(model) -> tuple[type[DjangoType], ...]` — returns the immutable tuple of every type registered against `model` in registration order. Used by [`_audit_primary_ambiguity`](#decision-5--ambiguity-rules) and the finalizer's GlobalID routing checks, by the mutation and auth binds, by the `is_type_of` check at an interface or union position, and by tests.
  - [ ] `models_with_multiple_types() -> Iterator[type[models.Model]]` — yields each model with `>=2` registered types. A one-shot generator: the finalizer materializes it into a tuple once a call and feeds that tuple to every check that needs it, so the walk is never re-run per consumer. Enumerates the ambiguity-candidate set without exposing `_types` to the finalizer.
  - [ ] `iter_definitions()` yields `(type_cls, definition)` pairs **once per registered type**, so the same `definition.model` can appear multiple times. [Schema audit][glossary-schema-audit] (`django_strawberry_framework/optimizer/extension.py::DjangoOptimizerExtension.check_schema`) uses this iterator with warning-collection dedupe (see the Slice 4 `check_schema` item).
  - [ ] `clear()` also clears `_primaries`.
  - [ ] Tests in `tests/test_registry.py`:
    - [ ] `test_register_two_types_same_model_without_primary_allows_both_in_types_for` — verifies multi-storage works; `types_for(Model)` returns both in registration order.
    - [ ] `test_register_second_type_for_same_model_does_not_raise` — verifies a second type for an already-mapped model does not raise in the no-primary case (see [Decision 3](#decision-3--register-signature-and-collision-rules)).
    - [ ] `test_register_same_type_twice_is_idempotent` — registering the same definition twice does not duplicate the entry in `_types[Model]`.
    - [ ] `test_register_primary_flag_sets_primary_for` — single type with `primary=True` populates `_primaries`.
    - [ ] `test_register_two_primaries_for_same_model_raises_configuration_error` — registering T2's definition with `primary=True` after T1's with `primary=True` raises with message containing the attempted class name, the model name, and `"is already the primary type"`.
    - [ ] `test_register_same_type_re_register_with_flipped_primary_false_raises` (regression) — register T's definition with `primary=True`, then call `register(definition, primary=False)`. Assert the second call raises `ConfigurationError` containing `"primary flag cannot be flipped"`. Pins the `True → False` direction of the symmetric flip guard.
    - [ ] `test_register_same_type_re_register_with_flipped_primary_true_raises` — register T's definition (or `primary=False`), then call `register(definition, primary=True)`. Assert `ConfigurationError`. Pins the `False → True` direction.
    - [ ] `test_register_rejects_different_definition_for_same_type` — a second, different definition for a registered type (another model included) raises the definition collision; the original definition, `model_for_type` and `types_for` are intact.
    - [ ] `test_register_refused_definition_preserves_primary` — the pre-existing primary survives that refusal.
    - [ ] `test_get_returns_primary_when_multiple_and_primary_declared`.
    - [ ] `test_get_returns_none_when_multiple_and_no_primary` — distinguishes the ambiguous-pending state.
    - [ ] `test_primary_for_returns_none_when_only_implicit_single_type` — `primary_for(Model)` is strictly the `_primaries` lookup; the "single type implicitly the primary" convenience lives only on `get()`, which returns the lone type even without `primary=True` (backward-compat).
    - [ ] `test_types_for_preserves_registration_order`.
    - [ ] `test_iter_definitions_yields_each_type_once_when_multiple_registered_for_same_model`.
    - [ ] `test_clear_resets_primaries`.
- [ ] Slice 2: `Meta.primary` recognition in `DjangoType.__init_subclass__`
  - [ ] `"primary"` is in `django_strawberry_framework/types/base.py` `ALLOWED_META_KEYS`.
  - [ ] `_validate_meta` per [Decision 1](#decision-1--metaprimary-shape-and-validation): a declared `Meta.primary` must be a `bool`, else `ConfigurationError("Meta.primary must be a bool")`. Default is `False` when absent.
  - [ ] `_validate_meta` returns the value on `_ValidatedMeta.primary`, and `DjangoType.__init_subclass__` passes it through `registry.register(definition, primary=validated.primary)`.
  - [ ] `django_strawberry_framework/types/definition.py::DjangoTypeDefinition` carries no primary flag: the single source of truth for "which type is primary for which model" is `registry._primaries`, accessed via the `primary_for(model)` helper (the ambiguity audit calls `registry.primary_for(model)`, the schema audit iterates `registry.iter_definitions()`, and the optimizer walker takes the threaded origin type).
  - [ ] Tests in `tests/types/test_base.py`:
    - [ ] `tests/types/test_base.py::test_registry_collision_raises_configuration_error` — two `DjangoType` subclasses on `Category`, both `Meta.primary = True`; the second declaration raises the duplicate-primary error at class creation.
    - [ ] `test_meta_primary_false_does_not_register_primary` — declares with `Meta.primary = False` explicitly; asserts `registry.primary_for(Model) is None`.
    - [ ] `test_meta_primary_non_bool_raises_configuration_error` — `Meta.primary = "yes"` raises with message containing `"must be a bool"`.
    - [ ] `test_meta_primary_registers_the_type_as_primary` — `registry.primary_for(Model) is TheType`.
    - [ ] `test_two_types_same_model_one_primary_both_register_successfully` — declares `ItemType` and `AdminItemType(Meta.primary=True)` on `Item`; asserts no error, `types_for(Item) == (ItemType, AdminItemType)`, `primary_for(Item) is AdminItemType`.
    - [ ] `test_two_primary_types_same_model_raises` — declares two `DjangoType` subclasses on `Item`, both with `Meta.primary = True`; the second declaration raises `ConfigurationError` with message containing `"Cannot register"` and `"is already the primary type"`.
- [ ] Slice 3: Cross-type ambiguity audit at finalization
  - [ ] `_audit_primary_ambiguity(multi_type_models)` in `django_strawberry_framework/types/finalizer.py` per [Decision 5](#decision-5--ambiguity-rules). Module-private: the audit is a finalizer-internal step, not a public surface.
    - Walk the `multi_type_models` tuple the caller materialized from `registry.models_with_multiple_types()`. For each model, if `registry.primary_for(model) is None`: collect into the offenders list along with `registry.types_for(model)`.
    - If the offenders list is non-empty, sort it by model name and raise `ConfigurationError` listing every offending model name and every registered class name, with the fix sentence: `"Declare Meta.primary = True on exactly one of the registered DjangoType subclasses."`.
    - **Placement.** Run inside `finalize_django_types()` **after the `if registry.is_finalized(): return` short-circuit** and **before** pending-relation resolution. Only work that mutates no class may precede it inside the guard — the `multi_type_models` materialization the audit consumes, and the `RELAY_GLOBALID_STRATEGY` validation, whose first valid value the registry records — because the failure-atomic contract is about class objects. Placing the audit above the `is_finalized()` guard would make it re-run on every `finalize_django_types()` call, contradicting the [`finalize_django_types` idempotency](#edge-cases-and-constraints) contract. The post-guard, pre-resolution placement gives: (a) the ambiguity error fires before the existing unresolved-target error so consumers see the root cause; (b) the pending-relation resolution path can rely on `registry.get(model)` returning the primary (or the single registered type) without re-checking for ambiguity; (c) the audit runs at most once a finalize call, and never after the first that succeeds.
  - [ ] Tests split between `tests/test_registry.py` (idempotency / finalization cluster) and `tests/types/test_definition_order.py` (post-finalize relation resolution), one per test by thematic fit:
    - [ ] `test_finalize_raises_when_model_has_multiple_types_no_primary` — declares two `DjangoType` subclasses on `Item`, neither primary; `finalize_django_types()` raises `ConfigurationError` with message containing the model name and both class names.
    - [ ] `test_finalize_succeeds_when_model_has_multiple_types_one_primary` — declares two `DjangoType` subclasses, one primary; finalize succeeds.
    - [ ] `test_finalize_succeeds_when_model_has_single_type_no_primary` — backward-compat path: no `Meta.primary` key; asserts `registry.primary_for(Model) is None`.
    - [ ] `test_finalize_ambiguity_error_message_contains_actionable_fix` — assertion on the `"Declare Meta.primary = True"` substring.
    - [ ] `test_finalize_ambiguity_error_fires_before_unresolved_target_error` — set up both conditions; assert the ambiguity error is the one raised.
    - [ ] `test_audit_runs_once_per_build` (regression) — monkey-patch `registry.models_with_multiple_types` to a spy (counting wrapper). Call `finalize_django_types()` once (success path; no offenders). Call `finalize_django_types()` a second time. Assert the spy was invoked exactly once. Pins that the audit sits *below* the `is_finalized()` guard. Without the post-guard placement, the spy would be invoked twice and the test would catch the regression even though no `ConfigurationError` is raised.
- [ ] Slice 4: Consumer-site updates (relation conversion + optimizer)
  - [ ] **`django_strawberry_framework/types/base.py::_build_annotations`** relation resolution: **always-defer for auto-synthesized relations**. Every relation field whose annotation the package generates is annotated `PendingRelationAnnotation` during `__init_subclass__` and keeps that sentinel until `finalize_django_types()` rewrites it. The `if field.name in definition.consumer_authored_fields: continue` short-circuit at the head of the per-field loop body of `_build_annotations`, ahead of the relation and scalar branches, holds — consumer-authored relation fields (annotation overrides like `category: CategoryType` and assigned `strawberry.field` resolvers) continue to skip synthesis entirely, so a consumer-owned `StrawberryField` is never overwritten with a `PendingRelationAnnotation`. An eager bind at `__init_subclass__` would be unsafe under multi-type semantics — a secondary registered before the relation source would freeze the relation against the secondary even when the primary registered later. Always-defer removes that import-order trap and centralizes auto-synthesized relation resolution in `finalize_django_types()`; until finalize, an auto-synthesized relation annotation is `PendingRelationAnnotation`.
  - [ ] **`django_strawberry_framework/types/finalizer.py::finalize_django_types` #"target_type = registry.get(related_model)"** pending-relation resolution. Per Slice 3, the ambiguity audit runs first; by the time this line executes, `get()` returns the primary (or the single registered type) or `None` for "no type registered at all" (the "unresolved target" case). The behavior follows from Slice 1's `get()` and Slice 3's audit.
  - [ ] **`django_strawberry_framework/types/converters.py::resolved_relation_annotation`** (the relation-annotation builder). It takes the already-resolved `target_type` as a parameter and performs no registry lookup of its own, so multi-type semantics reach it only through whatever its caller resolved — which, post-audit, is the primary (or the lone registered type). Primary selection is the caller's job, not this helper's.
  - [ ] **`django_strawberry_framework/optimizer/walker.py::_resolve_field_map`** takes a keyword-only `source_type: type[DjangoType] | None = None`. When `source_type` is provided (the root call from `plan_optimizations`), it is the `type_cls` directly — `registry.get(model)` is **not** called. Recursive nested calls pass the relation target the parent level resolved (`django_strawberry_framework/optimizer/nested_planner.py::_resolve_relation_target`): the primary for an auto-synthesized relation, the secondary an annotation override publishes the relation as. When `source_type` is `None` (no registered target), the lookup is `registry.get(model)`.
  - [ ] **`django_strawberry_framework/optimizer/walker.py::_resolve_field_map` call-site split.** Every caller in `optimizer/walker.py` names the type to ask. The two this split is about are `django_strawberry_framework/optimizer/walker.py::_walk_selections` (the root path from `plan_optimizations`) and `django_strawberry_framework/optimizer/walker.py::_selected_scalar_names` (nested [FK-id elision][glossary-fk-id-elision] alone, through `django_strawberry_framework/optimizer/walker.py::_selects_only_target_key`, for the plan and for the forward resolver's `django_strawberry_framework/optimizer/walker.py::field_node_is_key_only`; its model argument is `django_field.related_model`, never the resolver's root return type). `_walk_selections` is threaded with `source_type`. `_selected_scalar_names` passes the type the parent publishes the relation as (`DjangoTypeDefinition.published_relation_target`), whose field map and id say whether the selection reads the target key alone; a target whose own `get_queryset` would make the elision unsafe is refused before it by `_target_has_custom_get_queryset`.
  - [ ] **`django_strawberry_framework/optimizer/nested_planner.py::_resolve_relation_target`** — the nested relation-target lookup reached from `django_strawberry_framework/optimizer/walker.py::_walk_selections`. It prefers `django_strawberry_framework/types/definition.py::DjangoTypeDefinition.published_relation_target`, the type the owner publishes the relation as, and falls back to `registry.get(related_model)`. An auto-synthesized relation resolves to the primary; an annotation override naming a secondary `DjangoType` of the related model resolves to that secondary, so its `get_queryset`, `field_map` and `optimizer_hints` plan the relation and the generated resolver applies the same hook.
  - [ ] **The extension's root planning path**, entered at `django_strawberry_framework/optimizer/extension.py::DjangoOptimizerExtension._optimize`, threads the resolved origin Strawberry type through to the walker's root `_resolve_field_map(model, source_type=origin)`. `django_strawberry_framework/optimizer/walker.py::plan_optimizations` takes a keyword-only `source_type` and passes it straight into its single root `_walk_selections(...)` call; the extension's cache-miss branch inside `django_strawberry_framework/optimizer/extension.py::DjangoOptimizerExtension._get_or_build_plan` — the extension's sole `plan_optimizations` invocation, reached from `DjangoOptimizerExtension._optimize` via `DjangoOptimizerExtension.apply_to` — invokes it as `plan_optimizations(resolved_selections, target_model, info=info, source_type=origin)`.
  - [ ] **`django_strawberry_framework/optimizer/extension.py::_resolve_model_from_return_type`.** The helper resolves a resolver's Strawberry return type to the underlying model. The root-planning contract needs the origin alongside the model at the extension call site (to feed `plan_optimizations` and the plan-cache key), so the helper returns the registered `django_strawberry_framework/types/definition.py::DjangoTypeDefinition`, which carries both as `origin` and `model` fields, so call sites read `resolved.origin` / `resolved.model` instead of positional unpacking. **Failure contract:** the helper returns `None` whenever **either** `origin` OR `model` is unresolvable (non-object leaf type, missing Strawberry schema, missing schema type, unregistered origin), and the definition **only** when both resolve. The guard inside `django_strawberry_framework/optimizer/extension.py::DjangoOptimizerExtension._optimize` is therefore `if resolved is None: return`, preserving the existing skip-when-unresolvable pass-through — a result with a `None` model would send the walker a `None` model to dereference.
  - [ ] **The five `_resolve_model_from_return_type` tests**, split by case.
    - `tests/optimizer/test_extension.py::test_resolve_model_from_return_type_unwraps_nested_wrappers` is the **success case**: the underlying model on `.model`, and the resolved Strawberry origin type on `.origin`.
    - `tests/optimizer/test_extension.py::test_resolve_model_returns_none_for_non_object_leaf`, `tests/optimizer/test_extension.py::test_resolve_model_returns_none_when_no_strawberry_schema`, `tests/optimizer/test_extension.py::test_resolve_model_returns_none_when_type_not_in_schema`, `tests/optimizer/test_extension.py::test_resolve_model_returns_none_when_the_origin_is_not_a_django_type` are **failure cases** (non-object leaf, missing schema, missing schema type, unregistered origin) asserting `None` — the failure contract above returns `None` outright, never a definition with a `None` leg.
  - [ ] **Plan cache key.** `django_strawberry_framework/optimizer/extension.py::DjangoOptimizerExtension._build_cache_key` returns the eight-element `PlanCacheKey` `(doc_key, relevant_vars, target_model, response_path, origin, connection_cap, schema_token, rows_apart)`; the fifth slot is the origin Strawberry type (see [Decision 9](#decision-9--optimizer-origin-type-propagation)). **Scope:** `django_strawberry_framework/optimizer/extension.py::DjangoOptimizerExtension._get_or_build_plan` is the sole insertion site of `DjangoOptimizerExtension._plan_cache`. Nested plans built inside walker recursion / `_plan_prefetch_relation` are NOT inserted through `_build_cache_key`, and the slot always receives a concrete origin: the type a root resolver returns, a connection's node type, or a mutation payload's object type. The slot's `None` value is reserved for direct or test-only callers of `_build_cache_key` that deliberately build a plan without an origin. Walker recursion itself caches nothing. A nested connection resolved through its per-parent pipeline runs its own walk through the same `_get_or_build_plan`, with its node type as the origin, and a cacheable plan it builds enters `_plan_cache` under that key. A primary-type root resolver and a secondary-type root resolver for the same model produce distinct cache entries.
  - [ ] **`django_strawberry_framework/optimizer/extension.py::DjangoOptimizerExtension.check_schema`** schema audit. It iterates every reachable registered type via `registry.iter_definitions()` (a "primary only" iteration would silently skip relation fields exposed only on a reachable secondary type), and dedupes warning collection in a `dict[tuple[type[models.Model], str], str]` keyed `(source_model, field_name)`, so the same relation visited via multiple registered types warns once, with the first visited type's warning text.
  - [ ] **`django_strawberry_framework/optimizer/extension.py::_collect_schema_reachable_types` #"registered = registry.get_definition("** `registry.get_definition(...)` — works for any registered type (primary or secondary).
  - [ ] **`django_strawberry_framework/optimizer/extension.py::_resolve_model_from_return_type` #"return registry.get_definition("** — `get_definition` returns the registered definition for any registered type, primary or secondary; the wrapper `_resolve_model_from_return_type` returns it, carrying both `origin` and `model` (see the dedicated checklist item above).
  - [ ] **Relation-annotation assertions read after finalize.** Under always-defer an auto-synthesized relation annotation is `PendingRelationAnnotation` until finalize, so `tests/types/test_definition_order.py::test_reverse_fk_resolves_when_parent_declared_before_child`, `tests/types/test_definition_order.py::test_reverse_fk_resolves_when_child_declared_before_parent` and the `tests/types/test_base.py` relation assertions read `cls.__annotations__[field_name]` only after `finalize_django_types()`, or assert the pending state where pinning it is the test's intent.
  - [ ] Tests in `tests/types/test_converters.py`, the relation-conversion host:
    - [ ] `test_consumer_authored_relation_annotation_override_survives_always_defer` (always-defer regression) — declare `CategoryType` with `items: list["AdminItemType"]` annotation (consumer-authored), plus `AdminItemType` on `Item` *without* `primary=True`, plus `ItemType(primary=True)` on `Item`. Finalize. Assert `CategoryType.items` resolves to `AdminItemType` (the consumer's explicit annotation), not `ItemType` (the primary). Pins that the `consumer_authored_fields` short-circuit still wins over the primary-resolution path. Mirrors `tests/types/test_definition_order.py::test_annotation_only_relation_override_keeps_generated_resolver` and `tests/types/test_definition_order.py::test_assigned_relation_field_override_keeps_consumer_resolver`.
    - [ ] `test_consumer_assigned_strawberry_field_relation_survives_always_defer` (always-defer regression) — declare `CategoryType` with `items = strawberry.field(...)` (assigned, not annotated), targeting `AdminItemType`. Multi-type `Item` setup as above. Assert the assigned `StrawberryField` is preserved through `__init_subclass__` and `finalize_django_types()` — no `PendingRelationAnnotation` replaces it.
    - [ ] `examples/fakeshop/test_query/test_library_api.py::test_shelf_books_relation_resolves_to_primary_book_type_over_http` (live, not in this file) — `ShelfType.books` resolves to the primary `BookType`, not the secondary `NullabilityOverrideBookType` also registered on `library.Book`.
    - [ ] `test_relation_resolves_to_primary_when_secondary_registered_before_source_before_primary` (always-defer regression) — declares `AdminItemType` on `Item` *without* `Meta.primary`; declares `CategoryType` referencing the `items` reverse relation; declares `ItemType(Meta.primary=True)` on `Item` *after* the source; finalizes; introspects the schema and asserts `CategoryType.items` resolves to `ItemType`. Pins the always-defer contract; an eager bind would freeze `items` to `AdminItemType`.
    - [ ] `test_relation_resolves_when_target_model_has_one_type_no_primary` — backward compat: a relation still binds to the lone type when no `primary` flag is set (resolved at finalize via `registry.get()` returning the single type).
    - [ ] `test_relation_target_with_multiple_no_primary_surfaces_audit_error_at_finalize` — declares `CategoryType` with `items` relation to `Item`, plus two `Item` types neither primary. Asserts `finalize_django_types()` raises the audit error (not the unresolved-target error).
  - [ ] Tests in `tests/optimizer/test_walker.py` and `tests/optimizer/test_extension.py`:
    - [ ] `test_optimizer_walker_plans_root_from_resolver_return_type_when_secondary` (root-origin regression) — multi-type `Item` with `ItemType(primary=True)` and `AdminItemType`. Both types select `category`; `ItemType` hints it `OptimizerHint.SKIP` and `AdminItemType` hints it `OptimizerHint.prefetch_related()`. Call `plan_optimizations` on `Item` with a `category` selection and `source_type=AdminItemType`, and assert the plan reflects `AdminItemType`'s hint (one prefetch, no `select_related`). Pins the "use the resolver's actual return type for the root field-map" contract.
    - [ ] `test_scalar_only_secondary_resolver_uses_secondary_field_map` (root-origin scalar-projection regression) — multi-type `Item`; `ItemType` omits `name` and `AdminItemType` selects it. Call `plan_optimizations` with a selection of `name` alone and `source_type=AdminItemType`, and assert the planner used `AdminItemType.field_map` for the scalar projection (`plan.only_fields` contains `name`). Pins that the **root** `_walk_selections` / `_resolve_field_map(..., source_type=origin)` path resolves to the secondary's field map — without the root-origin threading, the root `_resolve_field_map(model)` would call `registry.get(model)` and plan against the primary's scalar set, dropping the secondary-only column. Note: this regression does NOT exercise `_selected_scalar_names`; that helper is nested-only and asks the type the relation is published as.
    - [ ] `test_plan_cache_keys_distinguish_primary_and_secondary_returns_for_same_model` (root-origin regression) — multi-type `Item`; build two schemas (or two root fields on one schema) — one returning `list[ItemType]` and one returning `list[AdminItemType]`. Trigger planning for both. Assert the plan cache holds two distinct entries keyed by origin type (not one shared entry keyed by model alone).
    - [ ] `test_optimizer_walker_uses_primary_for_nested_relation_target` — multi-type `Item` reached via a nested relation field on `CategoryType.items`. Assert the walker plans the nested step against `ItemType.field_map` (the primary): an auto-synthesized nested relation keeps the primary.
    - [ ] `test_schema_audit_warns_on_relation_field_exposed_only_on_secondary_type` (reachable-secondary regression) — declare `ItemType(primary=True)` exposing only scalar fields, and `AdminItemType` exposing a `category` relation whose target model has no registered `DjangoType`. Assert the audit produces the `"AdminItemType (Item.category) has no registered target DjangoType"` warning (matched on `Item.category` and `no registered target`). Switching the audit to a "primary only" iteration would silently skip the secondary type's `category` field; this test is what forbids it.
    - [ ] `test_schema_audit_warning_names_the_source_type_for_multi_type_models` (reachable-secondary regression) — declare `ItemType(primary=True)` and `AdminItemType` on `Item`, both selecting `category` (a relation whose target has no registered `DjangoType`). Assert exactly one warning is produced for `Item.category` (not two — one per reachable type), and that it names `ItemType`, the first type visited. Pins the dedupe contract.
    - [ ] `test_model_for_type_reverse_lookup_works_for_secondary_type` — `registry.model_for_type(AdminItemType) is Item`. The optimizer's return-type lookup (`django_strawberry_framework/optimizer/extension.py::_resolve_model_from_return_type`) finds the `AdminItemType` definition for a resolver returning one directly.
- [ ] Slice 5: Version at `0.0.6`
  - [ ] `django_strawberry_framework/__init__.py` `__version__` (the single version source) carries the bump to `0.0.6`; `tests/base/test_init.py::test_version` compares the installed distribution metadata with it and holds no version literal. `0.0.6` carries `DONE-016-0.0.6`, `DONE-017-0.0.6`, this card and `DONE-019-0.0.6`; the bump is one change for the release, not one per card.
- [ ] Slice 6: Docs and board
  - [ ] `docs/GLOSSARY.md` (rendered from the fakeshop glossary database; edit the database, then re-render):
    - [`Meta.primary`][glossary-metaprimary] → `shipped (0.0.6)`: the ambiguity rules, the `primary_for` / `types_for` registry surface, and relation-target resolution.
    - [`DjangoType`][glossary-djangotype] → multiple `DjangoType`s per model are supported via `Meta.primary`; no one-type-per-model constraint.
    - [Index][glossary-index] → the `Meta.primary` status badge.
  - [ ] `KANBAN.md` carries the shipped `DONE-018-0.0.6` card, linked to this spec. `KANBAN.md` renders from the fakeshop kanban database ([`START.md`][start] "Rendered docs"), so the card body is authored in the DB and regenerated - never hand-edited, and never reproduced verbatim in this spec, where a copy would drift against the live card.
  - [ ] `CHANGELOG.md` `[0.0.6]`:
    - `Added`: `Meta.primary` boolean flag. Multiple `DjangoType` subclasses per Django model. Registry surface: `primary_for`, `types_for`, `models_with_multiple_types`.
    - `Changed`: `registry.register` takes a keyword-only `primary: bool = False`. `registry.get(model)` returns the primary if declared; the single type if only one is registered; `None` if multiple types are registered with no primary.
    - `Changed`: `_build_annotations` (`types/base.py`) always defers **auto-synthesized** relation annotations to the `PendingRelationAnnotation` sentinel, which finalization rewrites. Consumer-authored relation fields (annotation overrides and assigned `strawberry.field`) skip synthesis entirely.
    - `Changed`: the optimizer plan cache key includes the resolver's origin Strawberry type alongside the model. Primary-return and secondary-return resolvers on the same model produce distinct cache entries.

## Problem statement

DRF-style usage (the package's stated target audience) commonly defines public, admin, list, and detail variants of the same model. A registry that maps each model to one [`DjangoType`][glossary-djangotype] would reject `class AdminItemType(DjangoType): class Meta: model = Item` once `ItemType` exists for `Item`, leaving consumers to fork the model into a proxy or restructure the schema.

Multiple types per model are allowed when ambiguity is resolved by `Meta.primary = True` on exactly one of them. Relation conversion, schema audit, and the optimizer's reverse-lookup all need a deterministic answer to "which type backs this model" — without `Meta.primary` that answer would be import-order-dependent.

## Goals

- Allow registering multiple `DjangoType` subclasses for the same Django model.
- Introduce `Meta.primary: bool` (default `False`) — declares the type that drives nested-relation resolution and optimizer reverse lookup.
- Ambiguity rules, enforced precisely as specified in the card body:
  - One type only, no `primary`: allowed (backward compat).
  - One type only, `primary = True`: allowed.
  - Multiple types, exactly one `primary`: allowed.
  - Multiple types, multiple primaries: error at registration time.
  - Multiple types, no primary: error at finalization (`finalize_django_types`).
- **Auto-synthesized relation binding centralized at finalization.** `_build_annotations` always defers every **auto-synthesized** relation field to the `PendingRelationAnnotation` sentinel; `finalize_django_types()` resolves to the primary (or the single registered type). Consumer-authored relation fields (annotation overrides, assigned `strawberry.field`) are unaffected — the `if field.name in definition.consumer_authored_fields: continue` short-circuit skips them. Eliminates the import-order trap where a secondary type registered before the relation source would freeze the auto-synthesized relation against the wrong type, which is what extends the package's [definition-order independence][glossary-definition-order-independence] guarantee to multi-type models.
- **Optimizer root planning uses the resolver's actual return type.** A root resolver returning `AdminItemType` plans against `AdminItemType.field_map` / `optimizer_hints`, not the primary's. Nested relation steps plan against the type the parent publishes the relation as: the primary for an auto-synthesized relation, the secondary an annotation override names.
- Schema audit iterates every reachable registered type and dedupes warning collection — secondary types whose relation fields the primary does not expose are still audited.
- Registry surface: `primary_for(model)`, `types_for(model)`, and `models_with_multiple_types()`. The internal `_types: dict[Model, list[Type]]` shape is private; consumers go through the helpers.
- 100% coverage on the registration paths, the audit, and the consumer-site routing.

## Non-goals

- **No `set_primary(model, type)` mutator on the registry.** `Meta.primary` is a per-class declaration; promoting / demoting a primary at runtime is out of scope (would invalidate every cached relation annotation built so far).
- **No declarative override key.** The consumer-side relation override surface is exercised by the Slice 4 always-defer regression tests: a direct annotation like `category: AdminCategoryType` (annotation-only) and an assigned `category = strawberry.field(...)` resolver (assigned) win over the primary-resolution path via the `consumer_authored_fields` short-circuit, and may legitimately target a secondary `DjangoType`. A declarative key (e.g., `Meta.field_types = {"category": AdminCategoryType}`) is out of scope; no such key exists on the package's `Meta` surface, and the sibling `0.0.6` card `DONE-019-0.0.6` widened the annotation-and-assignment override path to scalar columns rather than adding one.
- **No GraphQL-type-name auto-deduplication.** If two `DjangoType` subclasses on the same model both set `Meta.name = "Item"`, Strawberry catches the collision; this spec does not add a pre-check. Practical guidance: rely on distinct Python class names (Strawberry's default behavior derives the GraphQL type name from the class name).
- **No change to choice enum sharing.** Two types on the same model that both select the same choice column continue to share one cached `(model, field_name)` enum. That is desirable: it means the GraphQL schema has one enum per choice column, not one per type.
- **No removal of the single-type path.** Single-type declarations without `primary` need no flag.
- **No `Meta.primary` propagation through proxy / abstract model chains.** A subclass `DjangoType` with `Meta.model = ProxyOfItem` is independent of a `DjangoType` with `Meta.model = Item` — they are different `Model` keys in the registry.

## Architectural decisions

### Decision 1 — `Meta.primary` shape and validation

`Meta.primary` is a plain `bool` (default `False` when absent). Validation lives in `_validate_meta` (`django_strawberry_framework/types/base.py::_validate_meta`):

```python
# inside _validate_meta, after the fields/exclude exclusivity check and
# before the DEFERRED_META_KEYS check. ``read_attr`` is getattr
# (MRO-walking), so an inherited Meta.primary is validated too.
primary = read_attr(meta, "primary", False)
if type(primary) is not bool:
    raise ConfigurationError("Meta.primary must be a bool")
```

`"primary"` is in `ALLOWED_META_KEYS` so the unknown-key guard does not reject it. The validated value travels on `_ValidatedMeta.primary` to the `__init_subclass__` call site, which plumbs it through `register`.

The shape is a plain `bool` rather than a tri-state or an enum; the alternatives and why each lost are in [the rationale companion][spec-018-rationale].

### Decision 2 — Registry data model

`_types` is `dict[type[models.Model], list[type[DjangoType]]]`. Append-on-register; insertion order preserved; re-registration of the *same* definition is a no-op. A re-imported module declares a new class with a definition of its own, so to the registry it is another type.

The parallel map `_primaries: dict[type[models.Model], type[DjangoType]]` tracks the declared primary per model. A model is in `_primaries` iff exactly one of its registered types has `Meta.primary = True`. Two-primary collisions raise before `_primaries` is mutated, so the dict's invariant ("one primary per model") is always intact.

`_definitions` maps a `DjangoType` subclass to its definition, and through `definition.model` to exactly one model (a class can't have two `Meta.model =` values); a second definition for the same type is refused, so a type is never registered against two models.

The primary lives in its own map rather than being marked inside `_types[model]`; the rejected alternative and the reasons it lost are in [the rationale companion][spec-018-rationale].

### Decision 3 — `register` signature and collision rules

`register()` takes the type's definition, so the type, its model and its metadata are stored in one call; a refused call has changed nothing, and there is no rollback.

```python
def register(self, definition: DjangoTypeDefinition, *, primary: bool = False) -> None:
    self._check_mutable()
    type_cls, model = definition.origin, definition.model
    stored = self._definitions.get(type_cls)
    if stored is not None:
        # A different definition for a registered type is refused.
        if stored is not definition:
            raise ConfigurationError(
                f"{type_cls.__name__} already has a registered DjangoTypeDefinition",
            )
        # Re-register with a flag flip in EITHER direction is rejected —
        # primary status is set at class-declaration time and is immutable.
        if primary != (self._primaries.get(model) is type_cls):
            raise ConfigurationError(
                f"{type_cls.__name__} is already registered for {model.__name__}; "
                "primary flag cannot be flipped on re-register",
            )
        # Idempotent re-register of the same definition: no-op.
        return
    if primary:
        existing_primary = self._primaries.get(model)
        if existing_primary is not None:
            raise ConfigurationError(
                f"Cannot register {type_cls.__name__} as primary for {model.__name__}; "
                f"{existing_primary.__name__} is already the primary type",
            )
        self._primaries[model] = type_cls
    self._definitions[type_cls] = definition
    self._types.setdefault(model, []).append(type_cls)
```

**Collision messages, grep-stable:**

- Different definition for a registered type: `"<type_cls> already has a registered DjangoTypeDefinition"`.
- Duplicate-primary: `"Cannot register <new_type_cls> as primary for <model>; <existing_primary_type> is already the primary type"`. The model name is load-bearing: one model can carry several `DjangoType`s, so a stack-trace grep that names only the two classes cannot say which model the collision is about.
- Primary-flag-flip on idempotent re-register: `"<type_cls> is already registered for <model>; primary flag cannot be flipped on re-register"`.

`register` raises no "<model> is already registered as <type>" collision at all: a second type registration for a model is the normal multi-type case. The one remaining cross-key collision is `register_enum`'s `(model, field_name)` collision: `"<model>.<field_name> is already registered as <enum>"`.

### Decision 4 — `registry.get` semantics

```python
def get(self, model: type[models.Model]) -> type[DjangoType] | None:
    primary = self._primaries.get(model)
    if primary is not None:
        return primary
    candidates = self._types.get(model)
    if candidates is not None and len(candidates) == 1:
        return candidates[0]
    return None
```

Three call states:

1. **Primary declared** → return primary.
2. **Single registered type, no primary flag** → return that type. `Meta.primary` is optional for single-type declarations. Where this spec says a relation target or a `get` lookup is "the primary", a model with one type and no flag answers with that type.
3. **Multiple registered types, no primary declared** → return `None`. The answer is the one an unregistered model gets; a caller that must tell them apart asks `types_for(model)`, and the finalizer audits and raises.

**Why `None` instead of "raise here":** `registry.get` is called from multiple contexts (finalize-time relation resolution, the optimizer, GlobalID decode and the mutation bind among them), and each handles a missing answer itself: `finalize_django_types()` runs the audit first and then raises its unresolved-target error, and a mutation bind raises an error that tells several types with no primary from no registered type. `DjangoType.__init_subclass__` never calls it: an auto-synthesized relation takes the `PendingRelationAnnotation` sentinel whatever is registered ([Decision 6](#decision-6--consumer-site-routing-semantics)). The audit-first ordering (Decision 5) ensures the ambiguity error fires before the unresolved-target error.

Helpers (public on `TypeRegistry`):

- `primary_for(model: type[models.Model]) -> type[DjangoType] | None` — strict primary lookup. Returns `None` for single-type-no-primary (where `get()` would return the type). Useful when a caller wants to *distinguish* "explicit primary" from "implicit single". Used by the finalizer's multi-type checks (the ambiguity audit, the GlobalID routing audit and the GlobalID collapse warning) and by tests.
- `types_for(model: type[models.Model]) -> tuple[type[DjangoType], ...]` — immutable tuple of every registered type for `model`, in registration order. Used by the finalizer's multi-type checks (the ambiguity audit, the GlobalID routing audit and the GlobalID collapse warning), by the mutation and auth binds to tell "none registered" from "several, no primary", by the `is_type_of` check at an interface or union position to find the types nearer a row's class (`django_strawberry_framework/types/relay.py::_nearer_type_accepts`, spec-015 Decision 6), and by tests.
- `models_with_multiple_types() -> Iterator[type[models.Model]]` — yields each model that has `>=2` registered types, walking the ambiguity-candidate set in O(unique models) instead of O(total types). It is a **one-shot generator**, so its single consumer is `finalize_django_types`, which materializes it into a tuple once a call and passes that tuple to every audit that needs it.

**Note on `iter_definitions()`.** The [schema audit][glossary-schema-audit] iterates every reachable type via `iter_definitions()` and dedupes the warning collection; it does NOT filter to one type per model, because skipping secondary types would silently miss relation fields exposed only on a secondary. There is deliberately no "primary or single per model" helper on the registry — the rejected alternative is in [the rationale companion][spec-018-rationale].

### Decision 5 — Ambiguity rules

Catalog, by detection point:

| Configuration | Detection point | Outcome |
|---|---|---|
| One type, `Meta.primary` absent or `False` | n/a | Allowed (backward compat). `registry.get(model)` returns that type. |
| One type, `Meta.primary = True` | n/a | Allowed. `registry.get(model)` returns that type; `primary_for(model)` returns it. |
| Multiple types, exactly one with `Meta.primary = True` | n/a | Allowed. `registry.get(model)` returns the primary. |
| Multiple types, two or more with `Meta.primary = True` | `registry.register` (second primary tries to register) | `ConfigurationError("Cannot register <new> as primary for <model>; <existing> is already the primary type")` |
| Multiple types, no `Meta.primary = True` | `finalize_django_types` (`_audit_primary_ambiguity`) | `ConfigurationError` listing the model and every registered class, with fix sentence: `"Declare Meta.primary = True on exactly one of the registered DjangoType subclasses."` |

`_audit_primary_ambiguity` runs inside `finalize_django_types`, **after the `if registry.is_finalized(): return` short-circuit** and **before** pending-relation resolution. Nothing before it mutates a class: inside the guard only the `multi_type_models` materialization it consumes and the `RELAY_GLOBALID_STRATEGY` validation, whose first valid value the registry records, precede it. `finalize_django_types()` calls after the first that succeeds hit the `is_finalized()` guard and return without re-auditing.

It takes the multi-type-model walk as a parameter rather than calling `registry.models_with_multiple_types()` itself. That generator is one-shot, and the finalizer runs three checks over the same candidate set (`_audit_model_label_routing` and `_warn_model_label_secondary_collapse` are the others), so the caller materializes it once a call and hands the same tuple to each:

```python
def _audit_primary_ambiguity(multi_type_models: tuple[type[models.Model], ...]) -> None:
    offenders: list[tuple[type[models.Model], tuple[type[DjangoType], ...]]] = [
        (model, registry.types_for(model))
        for model in multi_type_models
        if registry.primary_for(model) is None
    ]
    if not offenders:
        return
    offenders.sort(key=lambda entry: entry[0].__name__)
    body = "\n".join(
        f"  {model.__name__}: {', '.join(t.__name__ for t in types)}" for model, types in offenders
    )
    raise ConfigurationError(
        "Models with multiple registered DjangoType subclasses and no primary:\n"
        f"{body}\n\n"
        "Declare Meta.primary = True on exactly one of the registered "
        "DjangoType subclasses.",
    )
```

The offenders are sorted by model name before rendering; each model's types are listed in registration order. The message renders one `  <Model>: <TypeA>, <TypeB>` line per offender under `Models with multiple registered DjangoType subclasses and no primary:`, followed by the fix sentence.

`models_with_multiple_types()` is a one-liner on `TypeRegistry`, and its one-shot generator shape is why the finalizer materializes it:

```python
def models_with_multiple_types(self) -> Iterator[type[models.Model]]:
    return (model for model, types in list(self._types.items()) if len(types) > 1)
```

### Decision 6 — Consumer-site routing semantics

| Call site | Behavior | Net effect |
|---|---|---|
| `django_strawberry_framework/types/base.py::_build_annotations` (`__init_subclass__`-time, **auto-synthesized branch only**) | **Always defer** — every auto-synthesized relation field keeps the `PendingRelationAnnotation` sentinel until finalization rewrites it; nothing binds eagerly. The `if field.name in definition.consumer_authored_fields: continue` short-circuit at the head of the per-field loop body skips consumer-authored fields entirely. | Auto-synthesized relation binding is centralized at `finalize_django_types()`, so a secondary type registered first cannot freeze the relation against the wrong type. Consumer annotation overrides and assigned `strawberry.field` resolvers stay untouched. |
| `django_strawberry_framework/types/finalizer.py::finalize_django_types` #"target_type = registry.get(related_model)" (post-audit) | the audit (Slice 3) runs first, so `get(...)` returns the primary or the single registered type, or `None` for "no type registered" | Relation binds to the primary at finalize; "no type at all" raises the unresolved-target error. |
| `django_strawberry_framework/types/converters.py::resolved_relation_annotation` | takes the already-resolved `target_type` as a parameter; performs no registry lookup | The helper only shapes the annotation (`list[T]` / `T | None` / `T`). Which type it shapes is the caller's resolution, which post-audit is the primary. |
| `django_strawberry_framework/optimizer/walker.py::_resolve_field_map` (root, query-time) | **uses the resolver's actual return type** (threaded as `source_type=` from `plan_optimizations`) instead of `registry.get(model)`; nested recursive calls pass the relation target the parent level resolved. See [Decision 9](#decision-9--optimizer-origin-type-propagation). | Root planning uses the resolver's actual return type's `field_map` / `optimizer_hints` (matters when a secondary type exposes fields/hints absent from the primary). Nested relation steps use the type the parent publishes the relation as. |
| `django_strawberry_framework/optimizer/nested_planner.py::_resolve_relation_target` (the nested relation-target lookup reached from `_walk_selections`) | `DjangoTypeDefinition.published_relation_target` where the owner has a definition that resolves the relation, else the `registry.get(related_model)` fallback | An auto-synthesized relation resolves to the primary; an annotation override naming a secondary resolves to that secondary, whose hook, `field_map` and hints plan the relation. |
| `django_strawberry_framework/optimizer/extension.py::DjangoOptimizerExtension._get_or_build_plan` — the extension's sole `plan_optimizations` invocation, reached from `DjangoOptimizerExtension._optimize` via `DjangoOptimizerExtension.apply_to` | threads the resolved origin Strawberry type through `plan_optimizations(..., source_type=origin)` to the root `_resolve_field_map(model, source_type=origin)`. `_optimize` resolves the origin (`_resolve_model_from_return_type`) and hands it down the chain as `apply_to`'s `target_type`. | Root planning sees the resolver's actual return type. |
| Plan cache key (`django_strawberry_framework/optimizer/extension.py::DjangoOptimizerExtension._build_cache_key`) | eight-element tuple `(doc_key, relevant_vars, target_model, response_path, origin, connection_cap, schema_token, rows_apart)`, the origin per [Decision 9](#decision-9--optimizer-origin-type-propagation) | Primary-type and secondary-type resolvers on the same model do not share a cached plan. |
| `django_strawberry_framework/optimizer/extension.py::_collect_schema_reachable_types` #"registered = registry.get_definition(" and `django_strawberry_framework/optimizer/extension.py::_resolve_model_from_return_type` #"return registry.get_definition(" (`registry.get_definition(...)` of the schema type's `origin`) | registry lookups that work for primary AND secondary types | Secondary-type resolvers stay planable. The wrapper `_resolve_model_from_return_type` returns the registered `DjangoTypeDefinition`, which carries the origin and its model — see the dedicated checklist item. |
| `django_strawberry_framework/optimizer/extension.py::DjangoOptimizerExtension.check_schema` (schema audit) | iterates every reachable registered type via `registry.iter_definitions()`; dedupes warning collection in a `(source_model, field_name)`-keyed `dict` | Reachable secondary types whose relation fields the primary does not expose are still audited. Duplicate warnings from overlapping field maps are collapsed. |

Secondary types are still **discoverable** for any `(type → model)` reverse-lookup path — `get_definition(AdminItemType).model is Item` regardless of primary status. That keeps the optimizer's return-type lookup (`registry.get_definition` in `django_strawberry_framework/optimizer/extension.py::_resolve_model_from_return_type`) working when a consumer's resolver returns an `AdminItemType` directly.

### Decision 7 — Test strategy

**Test file layout.** Per [`docs/TREE.md`][tree], tests live alongside the source they cover:

- `tests/test_registry.py` — registration behavior, primary tracking, helpers, idempotence, refusal before mutation.
- `tests/types/test_base.py` — the `Meta.primary` validation and declaration tests, grouped with the Meta-validation cluster.
- `tests/test_registry.py` (the idempotency / finalization cluster) and `tests/types/test_definition_order.py` (the post-finalize relation-resolution cluster) — the audit-error tests sit in whichever of the two is the closer thematic fit per test.
- `tests/types/test_converters.py` (the relation-conversion host) — the relation-resolution multi-type tests.
- `tests/optimizer/test_walker.py` and `tests/optimizer/test_extension.py` — the walker / schema-audit multi-type tests.

**Fixtures.** No fake field classes are needed (unlike [`spec-017-deferred_scalars-0_0_6.md`][spec-017] Slice 3/4). The fakeshop `products` models (`Category`, `Item`) are sufficient; a multi-type test declares two `DjangoType` subclasses pointing at the same real model.

**Registry-isolation fixture.** Every test module that touches the registry clears it on entry and exit, through `tests/conftest.py::isolate_global_registry` (applied by a module-level `usefixtures` mark) or an autouse fixture of its own; `tests/test_registry.py::_isolate_global_registry` is that module's.

**Schema-execution coverage.** Per [`AGENTS.md`][agents], public-facing behavior has at least one `schema.execute_sync` test:

- Relation resolution picks the primary type → introspect the schema and assert the relation field's type name.
- A multi-type model with both types reachable from `Query` produces a schema with both Strawberry types defined → introspect for both type names.
- An `AdminItemType` resolver returning real model rows → executes through `schema.execute_sync` without the optimizer falling over.

**Coverage target: 100%.**

### Decision 8 — The registry is the one primary authority

`DjangoTypeDefinition` (`types/definition.py`) carries no primary flag. The single source of truth for "which type is primary for which model" is `registry._primaries`, accessed via the `primary_for(model)` helper. The Slice 3 ambiguity audit calls `registry.primary_for(model)`. The Slice 4 optimizer root-planning path receives the resolver's origin Strawberry type via `source_type=` threading. The schema audit iterates `registry.iter_definitions()` for warning collection. Ambiguity-routing decisions belong on the registry side so the helper-trio (`get`, `primary_for`, `types_for`) stays the unambiguous lookup surface.

### Decision 9 — Optimizer origin-type propagation

**Problem.** With multi-type semantics, a root resolver returning `AdminItemType` plans against the wrong `field_map` / `optimizer_hints` if the walker calls `registry.get(model)` to recover the type — that lookup returns the *primary* (`ItemType`), not the resolver's actual return type. A plan cache keyed on the model alone would also let a primary-return and a secondary-return resolver on the same model share a cached plan.

**Contract.** The optimizer's *root* field-map / hints lookup uses the resolver's actual Strawberry return type. The *nested* relation-target lookup uses the type the parent publishes the relation as (`DjangoTypeDefinition.published_relation_target`): the primary for an auto-synthesized relation, the secondary an annotation override names. The rows a relation serves are its published type's rows, so that type's `get_queryset` scopes the planned `Prefetch`, the generated resolver and a cascade over the relation alike (spec-034 Decision 5).

A secondary may be declared over another model of the related model's table: a proxy of it, a sibling proxy, or its concrete model. The related model needs no registered type of its own. A type over a multi-table parent or child is over another table: the relation stays scoped by the related model's registered type, and finalization refuses the annotation where a hook of the type it names would be skipped (`spec-010-foundation-0_0_4.md`). The rows are the relation's (Django's descriptor, related manager or JOIN decides which), and only their class is the type's:

- The hook is handed the relation's queryset as its own type's model, in that model's default manager's class (`django_strawberry_framework/utils/querysets.py::queryset_as`), by the planner (`django_strawberry_framework/optimizer/walker.py::_build_child_queryset`), by the generated resolver's per-row read and for a consumer's or a hint's `Prefetch` queryset alike, so Django builds the rows it returns as that model's. Rows in the related model's default order, or in none, stay so: the type's model lends no `Meta.ordering`, as it lends an unhooked relation none.
- A row Django built as the related model's (a JOIN, a descriptor's read, an id-only stub, a consumer's own prefetch without a hook) is served as a second instance when the type is over a proxy (`django_strawberry_framework/utils/querysets.py::row_as`). So is a row a single relation leads back to, where the type asked has a hook and a consumer's queryset loaded the row as a proxy's or a multi-table child's: as the asked type's model, it is no row of another type a union or an annotation names. The model's `from_db` builds it from the loaded columns, as it builds a row the hook's queryset loads; the loaded row's other attributes are carried over, and its `_state` is shared, so a relation either loads is loaded once. Django's `select_related` always builds the relation's declared model, and a prefetch in its place would cost a statement. The loaded row is not changed: it can be the parent another field is completing.

A row of the related model is served as it is where that model derives from the type's (a proxy's row under a type over its concrete model). `is_type_of`, interface and union positions and GlobalIDs read the row and the type as they do anywhere else (spec-015 Decision 6, spec-031).

**Mechanism.** The resolved origin Strawberry type is threaded from `optimizer/extension.py` through `plan_optimizations` to the walker's root `_resolve_field_map(model, source_type=origin)` call. `_resolve_field_map` takes a keyword-only `source_type: type[DjangoType] | None = None`:

- When `source_type` is provided (root call): it is the `type_cls`; `registry.get(model)` is not called.
- Recursive nested calls pass the relation target the parent level resolved.
- When `source_type` is `None` (no registered target): `registry.get(model)`, which returns the primary.

Every `_resolve_field_map` call in `django_strawberry_framework/optimizer/walker.py` names the type to ask. The two this decision is about are `django_strawberry_framework/optimizer/walker.py::_walk_selections` (root path from `plan_optimizations`) and `django_strawberry_framework/optimizer/walker.py::_selected_scalar_names` (nested FK-id elision alone; model argument is `django_field.related_model`). **`_walk_selections` is threaded with `source_type`**; `_selected_scalar_names` passes the type the parent publishes the relation as, never the root's. See the Slice 4 call-site bullet for the full rationale.

**Plan cache key — concrete shape.** `django_strawberry_framework/optimizer/extension.py::DjangoOptimizerExtension._build_cache_key` returns the `PlanCacheKey` alias declared in `django_strawberry_framework/optimizer/_context.py`; the fifth slot distinguishes primary-return and secondary-return resolvers on the same model:

```python
(
    doc_key: str,
    relevant_vars: frozenset[tuple[str, FrozenVariableValue]],
    target_model: type[models.Model],
    response_path: tuple[tuple[str, str | None], ...],
    origin: type[DjangoType] | None,
    connection_cap: int,
    schema_token: object,
    rows_apart: bool,
)
```

The sixth slot is the operation's effective connection cap (`django_strawberry_framework/utils/connections.py::resolve_relay_max_results`) and the seventh the executing schema's token (`django_strawberry_framework/optimizer/extension.py::_schema_cache_record`, spec-033 Decision 7), so one optimizer instance installed on several schemas keeps each schema's plans apart. The eighth is whether each path to a row is planned by itself (`django_strawberry_framework/optimizer/extension.py::DjangoOptimizerExtension._build_cache_key`, spec-003).

**Cache scope.** `_get_or_build_plan` is the sole insertion site of `DjangoOptimizerExtension._plan_cache`. Nested plans built inside walker recursion or `_plan_prefetch_relation` are NOT inserted through `_build_cache_key`, and in production paths the `origin` slot always receives a concrete type: the type a root resolver returns, a connection's node type, or a mutation payload's object type. The `None` value of the slot is reserved for direct or test-only callers of `_build_cache_key` that deliberately build a plan without an origin. Nested walker recursion stays uncached by `DjangoOptimizerExtension` and passes the relation target the parent level resolved as `source_type` (`None` only when no target is registered). A nested connection resolved through its per-parent pipeline enters `_get_or_build_plan` with its node type as the origin, so a cacheable plan it builds is cached under that key. The contract is "two resolvers for the same model with different root Strawberry return types must not share a cached plan."

**Lookups that need no origin.** `get_definition` works for any registered type (primary or secondary), so the extension's `origin → model` resolution path stays one line. Nested relation targets resolve through `DjangoTypeDefinition.published_relation_target`, which returns the *primary* unless an annotation override publishes the relation as a secondary.

The origin is threaded through the walker rather than passed to `registry.get(model)` as a hint; the rejected alternative and its two reasons are in [the rationale companion][spec-018-rationale].

## User-facing API

```python
class ItemType(DjangoType):
    class Meta:
        model = Item
        primary = True  # explicit; drives relation resolution.

class AdminItemType(DjangoType):
    class Meta:
        model = Item
        # primary defaults to False; secondary type.
        fields = ("id", "name", "internal_notes")
```

Both types are registered. `Category.items` relation resolves to `ItemType` (the primary). A resolver returning `AdminItemType` instances stays planable through the optimizer (reverse lookup via `get_definition(AdminItemType).model is Item`).

A single `DjangoType` declared without `Meta.primary` needs no flag:

```python
class CategoryType(DjangoType):
    class Meta:
        model = Category
        # primary not declared; single type for Category.
```

Error cases:

- Two `DjangoType` subclasses on `Item`, both with `Meta.primary = True` → `ConfigurationError("Cannot register AdminItemType as primary for Item; ItemType is already the primary type")` at the second declaration.
- Two `DjangoType` subclasses on `Item`, neither with `Meta.primary` → `ConfigurationError` at `finalize_django_types()` listing both class names and the fix sentence.
- `Meta.primary = "yes"` (any non-bool) → `ConfigurationError("Meta.primary must be a bool")` at `__init_subclass__` time.

## Implementation plan

Six slices.

### Slice 1 — Registry multi-type storage + primary tracking

Files: `django_strawberry_framework/registry.py`, `tests/test_registry.py`.

Registry-internal surface. The registry tests call `registry.register(...)` directly with stand-in definitions, so they pin the registry contract independently of `Meta.primary` plumbing.

### Slice 2 — `Meta.primary` recognition

Files: `django_strawberry_framework/types/base.py`, `django_strawberry_framework/types/definition.py`, `tests/types/test_base.py`.

`"primary"` in `ALLOWED_META_KEYS`; type validated in `_validate_meta`; threaded from `__init_subclass__` to `register`.

### Slice 3 — Cross-type ambiguity audit at finalization

Files: `django_strawberry_framework/types/finalizer.py`, `django_strawberry_framework/registry.py` (adds `models_with_multiple_types`), `tests/test_registry.py` and `tests/types/test_definition_order.py` (the two finalize-test hosts, one per test by thematic fit — see [Decision 7](#decision-7--test-strategy)).

The audit runs inside `finalize_django_types` **after the `is_finalized()` short-circuit** and **before** pending-relation resolution, so the "multiple types, no primary" case produces the actionable error; finalize calls after the first that succeeds are no-ops via the `is_finalized()` guard without re-auditing.

### Slice 4 — Consumer-site updates (relation conversion + optimizer)

Files: `django_strawberry_framework/types/base.py` (always-defer relation binding), `django_strawberry_framework/optimizer/walker.py` (`source_type` parameter on `_resolve_field_map`), `django_strawberry_framework/optimizer/extension.py` (thread the origin through `plan_optimizations`, expand the plan-cache key, dedupe schema-audit warnings), `tests/types/test_converters.py`, `tests/optimizer/test_walker.py`, `tests/optimizer/test_extension.py`.

`django_strawberry_framework/types/finalizer.py::finalize_django_types` #"target_type = registry.get(related_model)" routes through `registry.get(...)`, which after the audit returns the primary or the lone registered type for auto-synthesized relation targets, `django_strawberry_framework/optimizer/nested_planner.py::_resolve_relation_target` returns the type the owner publishes the relation as, and `django_strawberry_framework/types/converters.py::resolved_relation_annotation` consults no registry at all. The slice holds three behaviors: (1) `_build_annotations` always-defer, (2) optimizer root planning uses the resolver's actual return type via `source_type` threading plus the origin slot in the plan-cache key, (3) the schema audit dedupes warning collection while keeping full reachable-type iteration.

### Slice 5 — Version at `0.0.6`

Files: `django_strawberry_framework/__init__.py` (`__version__`); one bump for the whole `0.0.6` release.

### Slice 6 — Docs and board

Files: `docs/GLOSSARY.md` and `KANBAN.md` (each re-rendered from the fakeshop database), `CHANGELOG.md`.

## Edge cases and constraints

- **Idempotent re-registration.** `register(definition)` called twice with the same definition is a no-op for the first call's primary state. If the second call sets `primary=True` while the first set `primary=False` (or omitted it), raise — primary status is a declaration, not a mutable property.
- **Same class, different model.** A second definition for an already-registered class is refused, so the class keeps its first model.
- **`Meta.primary` with no [`Meta.model`][glossary-metamodel].** The `Meta.model is required` check fires before `primary` is inspected.
- **`Meta.primary` on an abstract / intermediate `DjangoType` base** (one that declares no `Meta` of its own; a `Meta` without `model` raises). `__init_subclass__` returns early when `meta is None` (`django_strawberry_framework/types/base.py::DjangoType.__init_subclass__` #"if meta is None"), so `primary` is never read. Intermediate bases that *do* declare a `Meta.model` are registered like any other — if a consumer declares an intermediate base with `Meta.primary = True` and then a concrete subclass with `Meta.primary = True` on the same model, the duplicate-primary error fires.
- **Two types on the same model with the same [`Meta.name`][glossary-metaname].** Out of scope (not a registry concern — Strawberry catches type-name collisions at schema construction). Mentioned for completeness.
- **Choice enum sharing.** Two types on the same model both selecting `Item.status` (a choice field) continue to share one cached enum keyed by `(Item, "status")`. The `register_enum` collision guard enforces "same enum or raise".
- **Optimizer [plan cache][glossary-plan-cache].** Per [Decision 9](#decision-9--optimizer-origin-type-propagation), the plan cache key includes the resolver's origin Strawberry type **alongside** the model (and the selection-set fingerprint). Multiple types on the same model produce distinct plan-cache entries — that's intentional. The origin is an addition to the key, never a replacement for the model.
- **[Relay Node integration][glossary-relay-node-integration].** A `DjangoType` with `relay.Node` in [`Meta.interfaces`][glossary-metainterfaces] declares an `id` resolver. Two types on the same model can both be Relay nodes. Under the default `model` strategy their global IDs carry the same model label, which decodes to the primary: finalization logs a warning naming the secondaries that emit model-label IDs, and raises `ConfigurationError` when a registered type emits model-label IDs the primary cannot decode. `Meta.globalid_strategy = "type"` gives a secondary its own identity (`spec-031-globalid_encoding-0_0_9.md`).
- **`finalize_django_types` idempotency.** The `if registry.is_finalized(): return` short-circuit sits at the top of `finalize_django_types()`. The audit runs at most **once** a call and never after the first that succeeds, before pending-relation resolution and after only the multi-type-model walk and the `RELAY_GLOBALID_STRATEGY` validation, neither of which mutates a class. A second `finalize_django_types()` call after a successful finalize is a no-op (returns immediately via the `is_finalized()` guard) — the audit does **not** re-run. Safe because the registry rejects every post-finalize mutator, so the state the successful call audited is the state any later audit would see.
- **`registry.clear()` between tests.** Runs the type teardowns, last registered first; empties `_definitions`, `_types`, `_primaries` and `_enums`; resets `_finalized` and the `RELAY_GLOBALID_STRATEGY` snapshot; then runs the reset each loaded subsystem registered.

## Test plan

Per [`AGENTS.md`][agents], public behavior has at least one `schema.execute_sync` test. Per [`CONTRIBUTING.md`][contributing], coverage must remain at 100%.

Test categories (numbered for traceability against the slice checklist):

1. Registry multi-type storage: append-on-register, idempotent same-definition re-register, registration order preserved, a different definition for a registered type raises.
2. Registry primary tracking: `primary=True` populates `_primaries`; `primary=False` does not; duplicate primary raises; primary-flag-flip on re-register raises.
3. Registry helper surface: `primary_for`, `types_for`, `models_with_multiple_types` — every branch (single, multiple-with-primary, multiple-without-primary).
4. `register()` idempotency: re-registering the same definition adds nothing.
5. `register()` atomicity: a refused call leaves `_definitions`, `_types` and `_primaries` as they were, for a pre-existing registration re-registered with a different definition (regression).
6. `Meta.primary` validation: bool-only; default `False`; `ALLOWED_META_KEYS` membership.
7. `Meta.primary` reaches the registry: `primary_for` returns the declaring type.
8. Two-type declaration without primary: both register; `types_for` returns both; finalize raises the audit error.
9. Two-type declaration with one primary: both register; `primary_for` returns the declared primary; finalize succeeds; relation resolution picks the primary.
10. Two-type declaration with two primaries: second declaration raises at registration time.
11. Single-type backward compat: `Meta.primary` absent and `False` both work; `registry.get(model)` returns the lone type.
12. Audit error message shape: contains the model name, every registered class name, and the actionable fix sentence.
13. Audit-before-unresolved-target ordering: when both errors apply, audit fires first.
14. Relation resolution: `Category.items` binds to primary `ItemType` when `Item` has multiple types; verified via schema introspection.
15. **Always-defer regression**: secondary-before-source-before-primary import order still finalizes the relation to the primary (pins the always-defer contract).
16. **Root-origin regression**: optimizer root planning uses the resolver's actual return type for `field_map` / `optimizer_hints` (pins the `source_type` threading).
17. **Root-origin regression**: plan cache holds distinct entries keyed by origin Strawberry type, not by model alone.
18. Optimizer nested-relation planning: an auto-synthesized nested relation keeps the primary; a relation an annotation override publishes as a secondary plans against that secondary (`DjangoTypeDefinition.published_relation_target`).
19. **Reachable-secondary regression**: schema audit warns on a relation field exposed only on a reachable secondary type whose target is unregistered.
20. **Reachable-secondary regression**: schema audit dedupes when the same `(source_model, field_name)` is visited via multiple reachable types — exactly one warning per `(model, field)` pair.
21. Optimizer return-type lookup: secondary types remain reachable via `registry.get_definition` for resolvers returning them.
22. `registry.clear()` resets `_primaries`.

## Doc updates

Per [Slice 6](#slice-6--docs-and-board): the `Meta.primary` and `DjangoType` entries in `docs/GLOSSARY.md`.

## Out of scope (explicitly tracked elsewhere)

- A new declarative override API such as `Meta.field_types = {"category": AdminCategoryType}`. No such key is on the `Meta` surface; the consumer override path is the annotation-and-assignment one, widened to scalar columns by the sibling `0.0.6` card `DONE-019-0.0.6`. The relation overrides (direct annotation and assigned `strawberry.field`) are in scope here and win over primary resolution.
- Runtime `set_primary(model, type)` mutator on the registry — no card; design rationale captured in [Non-goals](#non-goals).
- Per-mutation / per-query primary disambiguation (e.g., "primary for queries, secondary for mutations") — no card; if it surfaces, design a separate `Meta` key.
- Auto-deduplication of `Meta.name` across multi-type declarations — relies on Strawberry's existing type-name collision detection.

## Definition of done

- All six slices land per the [Slice checklist](#slice-checklist).
- Test suite green, coverage at 100%.
- `Meta.primary` validated in `_validate_meta`; rejected with `"Meta.primary must be a bool"` for non-bool values.
- `registry.register(definition)` stores the type, its model and its definition in one call and refuses a conflicting definition before it stores anything, so a refused call changes no registry state.
- `registry.register` accepts a keyword-only `primary: bool = False`.
- `registry.get(model)` returns the primary if declared, the single registered type otherwise, or `None` for multi-type-pending-primary.
- `registry.primary_for(model)`, `registry.types_for(model)`, `registry.models_with_multiple_types()` exist and are tested.
- `registry.primary_for(model)` returns the type declaring `Meta.primary = True`.
- `_audit_primary_ambiguity` runs inside `finalize_django_types` after the `is_finalized()` short-circuit and before pending-relation resolution, over a multi-type-model tuple the caller materialized once for the call; it raises a `ConfigurationError` listing the model and every registered class plus the actionable fix sentence. The audit runs at most once a call and never after the first that succeeds (later calls hit the `is_finalized()` guard).
- Duplicate-primary collisions raise at registration time with message `"Cannot register <new> as primary for <model>; <existing> is already the primary type"`.
- `types/base.py` `_build_annotations` always defers **auto-synthesized** relation fields to the `PendingRelationAnnotation` sentinel, which finalization rewrites; no eager-bind branch. The `if field.name in definition.consumer_authored_fields: continue` short-circuit leaves annotation overrides and assigned `strawberry.field` resolvers unaffected.
- `optimizer/walker.py` `_resolve_field_map` accepts a keyword-only `source_type`; the root call from `plan_optimizations` passes the resolver's origin Strawberry type; nested calls pass the target `django_strawberry_framework/optimizer/nested_planner.py::_resolve_relation_target` resolved: the primary, or the secondary an annotation override publishes the relation as.
- Plan cache key includes the resolver's origin Strawberry type.
- `optimizer/extension.py` schema audit iterates every reachable registered type via `registry.iter_definitions()` and dedupes warning collection; secondary types whose relation fields the primary does not expose are still audited.
- The surface ships in the `0.0.6` release, single-sourced in `__version__`.
- `docs/GLOSSARY.md`, `CHANGELOG.md`, and `KANBAN.md`'s `DONE-018-0.0.6` card reflect shipped state: [`Meta.primary`][glossary-metaprimary] → `shipped (0.0.6)`; [`DjangoType`][glossary-djangotype] lists multiple types per model via `Meta.primary`.

<!-- LINK DEFINITIONS -->

<!-- Root -->
[agents]: ../../AGENTS.md
[contributing]: ../../CONTRIBUTING.md
[kanban]: ../../KANBAN.md
[start]: ../../START.md

<!-- docs/ -->
[glossary-choice-enum-generation]: ../GLOSSARY.md#choice-enum-generation
[glossary-configurationerror]: ../GLOSSARY.md#configurationerror
[glossary-definition-order-independence]: ../GLOSSARY.md#definition-order-independence
[glossary-djangooptimizerextension]: ../GLOSSARY.md#djangooptimizerextension
[glossary-djangotype]: ../GLOSSARY.md#djangotype
[glossary-finalize-django-types]: ../GLOSSARY.md#finalize_django_types
[glossary-fk-id-elision]: ../GLOSSARY.md#fk-id-elision
[glossary-index]: ../GLOSSARY.md#index
[glossary-metainterfaces]: ../GLOSSARY.md#metainterfaces
[glossary-metamodel]: ../GLOSSARY.md#metamodel
[glossary-metaname]: ../GLOSSARY.md#metaname
[glossary-metaprimary]: ../GLOSSARY.md#metaprimary
[glossary-plan-cache]: ../GLOSSARY.md#plan-cache
[glossary-relation-handling]: ../GLOSSARY.md#relation-handling
[glossary-relay-node-integration]: ../GLOSSARY.md#relay-node-integration
[glossary-schema-audit]: ../GLOSSARY.md#schema-audit
[glossary]: ../GLOSSARY.md
[tree]: ../TREE.md

<!-- docs/SPECS/ -->
[spec-017]: spec-017-deferred_scalars-0_0_6.md
[spec-018-rationale]: appx/spec-018-meta_primary-0_0_6-rationale.md

<!-- docs/builder/ -->

<!-- django_strawberry_framework/ -->

<!-- tests/ -->

<!-- examples/ -->

<!-- scripts/ -->

<!-- .venv/ -->

<!-- External -->

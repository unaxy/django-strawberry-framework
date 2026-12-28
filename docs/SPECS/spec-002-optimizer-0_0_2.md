# Spec: Optimizer & Reverse-Relation Resolution

## Purpose
This parent spec records the optimizer architecture and the shipped foundation slices for relation resolution, root-gated query planning, nested prefetch chains, [`only()`][glossary-only-projection] projection, and `get_queryset`-aware `Prefetch` downgrade.

It records that behavior at a high level only: the detailed O4 design and implementation record belongs to `docs/SPECS/spec-003-optimizer_nested_prefetch_chains-0_0_2.md`; keep detailed O4 rationale there rather than duplicating it here. The same rule governs the rest of the optimizer family — `docs/SPECS/spec-004-optimizer_beyond-0_0_3.md`, `docs/SPECS/spec-033-connection_optimizer-0_0_9.md`, and `docs/SPECS/spec-035-optimizer_hardening-0_0_10.md` each own the surface they added. Where one of them governs how a slice below behaves, this spec states the behavior that holds and names the spec that owns it; it does not restate that spec's rules.

Deliberation for this spec lives in its companion [rationale file][spec-002-rationale]: why the optimizer is its own document, why O4 has its own spec, and why generated relation resolvers are not subsumed by the optimizer. Read the spec for what holds; read that file for why it holds.

## Problem statement
Two concrete problems in relation resolution define this subsystem:

- Reverse relations exposed by [`DjangoType`][glossary-djangotype] need generated resolvers because Strawberry's default resolver returns a Django `RelatedManager`, which is not directly iterable.
- Query planning needs to run from the operation root so the optimizer can inspect the GraphQL selection tree before relation resolvers evaluate model attributes.

These problems share one seam: how the framework gets from Strawberry field resolution to the underlying Django model relation.

## Architecture decision
The chosen architecture is a root-gated selection-tree walk plus generated relation resolvers.

The optimizer's schema-middleware entry point is Strawberry's `SchemaExtension.resolve` hook, gated by `info.path.prev is None`. A root resolver's return value is normalized first (`django_strawberry_framework/utils/querysets.py::normalize_query_source`): a Django `Manager` is coerced to a `QuerySet` (under the asynchronous executor in a `sync_to_async` worker first, `django_strawberry_framework/utils/querysets.py::manager_queryset_async`), and every other non-`QuerySet` value passes through unchanged, as do all non-root resolvers. A queryset the consumer has already evaluated also passes through unchanged, because the plan is applied to a clone and cloning an evaluated queryset would silently re-run the consumer's SQL (`docs/SPECS/spec-035-optimizer_hardening-0_0_10.md`). A combined queryset (`union` / `intersection` / `difference`) and a queryset whose field return type has no registered `DjangoType` pass through unplanned too. What survives those gates is planned once, then the resulting `OptimizationPlan` is applied to a clone of that queryset holding no related manager's parent instances (`django_strawberry_framework/utils/_queryset_private.py::clone_without_known_related_objects`, the clone the visibility seal takes): Django would cache the parent on each row before a planned `Prefetch` of that relation ran, and skip the `Prefetch`, and below Django 6.1 read each row's foreign key to do so, a column the plan's `.only()` can defer. So a root returning a reverse foreign key's related manager, or its `.all()`, runs one statement on every Django version, and a selected relation back to the parent is read through its type's `get_queryset`. Under the asynchronous executor a plan the walker must build runs consumer hooks, so it is built, applied and published in one `sync_to_async` worker, for an `async def` root and a plain `def` root alike, by one predicate (`django_strawberry_framework/optimizer/extension.py::DjangoOptimizerExtension._needs_sync_boundary`); a reused plan is applied on the event loop unless reconciling it seals a consumer prefetch through a target hook, and the synchronous executor never hops. The hook returns the planned queryset unevaluated either way; its rows are fetched by list completion.

`resolve` is not the only caller of that plan-and-apply tail. `DjangoConnectionField` invokes it directly through `django_strawberry_framework/optimizer/extension.py::apply_connection_optimization`, which calls `django_strawberry_framework/optimizer/extension.py::DjangoOptimizerExtension.apply_to`, because Strawberry's connection slicing hides the pre-slice queryset from schema middleware. One plan-application implementation, two entry points; the connection path is `docs/SPECS/spec-033-connection_optimizer-0_0_9.md`'s.

Generated relation resolvers are required independently of the optimizer: they must return correct results when the optimizer is disabled and when a relation is not already loaded. They also host the B2/B3 runtime sentinels used by later optimizer behavior. Why the optimizer does not subsume them is in the [rationale file][spec-002-rationale].

## Shipped slices
### O1 — Custom relation resolvers
One generated resolver is attached per relation field during type finalization: `django_strawberry_framework/types/finalizer.py::finalize_django_types` calls `django_strawberry_framework/types/resolvers.py::_attach_generated_resolvers` in its Phase 2 window, before Strawberry freezes the class. A relation the consumer assigned its own resolver to is skipped, so a consumer-declared resolver always wins over the generated one; the skip set is `DjangoTypeDefinition.consumer_assigned_relation_fields`.

Forward FK / OneToOne resolvers return the related attribute, or `None` when the key names no row, except where B2 FK-id elision substitutes a stub carrying only the target's identifier. When the target type has a custom `get_queryset` and the optimizer did not plan the relation, every generated relation resolver reads the relation through that hook (`django_strawberry_framework/types/resolvers.py::_visible_related_object`, `django_strawberry_framework/types/resolvers.py::_visible_many_rows`): a hidden single target resolves to `None`, and hidden rows are left out of a list. Reverse FK / M2M resolvers return a materialized list so Strawberry receives an iterable, row-bounded by the request resource policy (`docs/SPECS/spec-047-resource_policy-0_0_14.md`). Reverse OneToOne resolvers collapse missing related rows to `None`.

### O2 — Selection-tree walker
`plan_optimizations(selected_fields, model, info=None, *, source_type=None)` in `django_strawberry_framework/optimizer/walker.py` walks Strawberry selections, maps Django relation fields through the registered type's `DjangoTypeDefinition.field_map` (resolved by `django_strawberry_framework/optimizer/walker.py::_resolve_field_map`), handles fragments/directives/aliases, and produces an `OptimizationPlan`.

### O3 — Root-gated optimizer hook
`DjangoOptimizerExtension.resolve` gates optimization to root resolvers, traces graphql-core return types back to registered `DjangoType` models, calls the walker, publishes the plan and its companion sentinels into the running operation's own stash (which the generated relation resolvers read) and mirrors them onto the request context for introspection under the optimizer's key vocabulary (`django_strawberry_framework/optimizer/_context.py`), and applies the plan to a clone of the root queryset holding no related manager's parent instances; [`DjangoOptimizerExtension`][glossary-djangooptimizerextension] owns both lifetimes.

### O4 — Nested prefetch chains
The walker descends across queryset boundaries and emits nested `Prefetch` objects with optimized child querysets. Same-query recursion handles nested `select_related` paths. Resolver sentinels use branch-sensitive resolver keys derived from GraphQL runtime response paths so aliases and sibling branches do not leak B2/B3 state across each other. A nested Relay connection selection is not a plain `Prefetch`: it is planned and fetched through the connection optimizer's own seam (`docs/SPECS/spec-033-connection_optimizer-0_0_9.md`).

### O5 — `only()` projection
The walker records selected scalar columns and required relation connector columns in `OptimizationPlan.only_fields`. `OptimizationPlan.apply()` writes those fields through `plans.py::apply_projection` when the plan carries any. The walker records them under every operation, but only a `QUERY` plan introduces a projection: under a mutation or subscription a returned queryset that carries no `.only()` / `.defer()` keeps `select_related` / `prefetch_related` and loads every column, and one that carries a projection is widened to the selected columns (`docs/SPECS/spec-035-optimizer_hardening-0_0_10.md`).

The selected columns are not only those `Meta.fields` names. A field an interface or the type's own annotation declares, with no resolver, is read off the row by its name, so the walker records the model column of that name, a key's `attname` included (`django_strawberry_framework/optimizer/walker.py::_selected_columns`). A relation published that way is refused, unless it is inherited with permission classes or extensions and no resolver (`spec-010-foundation-0_0_4.md`); that one is not planned and loads once per row, which strictness does not report, since no generated resolver reads it.

### O6 — `get_queryset` + `Prefetch` downgrade
When a target `DjangoType` has a custom `get_queryset`, the planner avoids `select_related` for that relation and emits a `Prefetch` with the target queryset instead. The planner does not invoke that `get_queryset` itself: the call runs through the package's shared visibility boundary (`django_strawberry_framework/utils/querysets.py::apply_type_visibility_sync`), which is what hands the planner a framework-owned queryset to compose over (`docs/SPECS/spec-045-visibility_boundary-0_0_14.md`). These plans are marked uncacheable because they may depend on request context.

### Reverse one-to-ones Django's JOIN misreads
A joined reverse OneToOne never selects a column the related model inherits from a model the source row's model also is or inherits from (Django's `SQLCompiler.get_default_columns`). When the related model is a subclass of the source row's model, Django copies those columns off the source row (`SQLCompiler.get_related_selections`), without asking whether the relation is the parent link. Along the parent link the two rows are one object and the copy is right. Along any other OneToOne (a second one onto the child's own parent model, one onto a grandparent, one inherited from an abstract base, one flagged `parent_link=True` that is not the link Django uses) it is another object's `id` and `name`. When the related model is no subclass of the source row's model (a sibling, the model itself where it is a multi-table child, any child read off a proxy of its parent), the columns stay deferred and load once per row.

`django_strawberry_framework/optimizer/field_meta.py::_joins_own_columns` holds that one condition, and `FieldMeta.joinable` stores its answer per relation. The walker plans a relation that is not joinable through the `Prefetch` branch O6 uses, whatever the columns selected: one batched query more than the JOIN, a cacheable plan, and the child level planned as beneath any other prefetch. `OptimizerHint.select_related()` on it is served by the same `Prefetch`, and a consumer `select_related` on a path the plan prefetches is released (`docs/SPECS/spec-004-optimizer_beyond-0_0_3.md`). A forward relation, the reverse of the parent link read off the parent's own model and a OneToOne between unrelated models keep their JOIN. A reverse `ForeignKey(unique=True)` is many-side and always prefetched.

### Along a multi-table parent link
Down the link (`Place.restaurant`) the child is joined, and Django copies every column the two rows share from the `Place` row, never from the joined table. A shared column the child selects, or one its relations need, is therefore loaded with the `Place` row too (`django_strawberry_framework/optimizer/walker.py::_plan_select_relation`). Deferred there, it would load once per row, and a second parent's key would be answered with the first parent's.

Up the link (`Restaurant.place_ptr`) Django's `select_related` joins nothing (`select_related_descend`), so `FieldMeta.joinable` is `False` for it and the parent row is prefetched, one batched query. No query is needed where the selection reads its key alone and nothing but the generated resolvers answers it (`django_strawberry_framework/optimizer/walker.py::_elides_key`), since the child row holds it, or where it leads back to the row the child was joined from. The link meant is the one Django reads the parent by (`Options.parents`); another field flagged `parent_link=True` is planned as a plain OneToOne, whose JOIN Django leaves out because of the flag, so its row loads once per row and strictness reports it.

### Relations Django's prefetch matches by another key
Django matches the prefetched rows of a foreign key or one-to-one, in either direction, by `ForeignObject.get_instance_value_for_fields`. For a primary-key column it answers the row's own key when the first parent link from the row's model towards the column's model is a primary key, and does not ask the links behind it. With `Multi(Place, Other)` and `Grand(Multi)`, a relation onto `Other` read off a `Grand` row is matched by `Place`'s key; the same holds below a multi-table child that has a key of its own beside its parent link. The prefetch then raises `KeyError`, finds nothing, or hands the row the relatives of the row whose key it is. Where the parent links of both keys end at one column (two parents that share a parent of their own), the two are one value and the prefetch is right. A many-to-many is matched by the column itself and a generic relation by the row's own key, which is its link, so both are right.

`django_strawberry_framework/optimizer/field_meta.py::_loads_as_key` asks Django that question once per relation, when a type is built, and `FieldMeta.prefetchable` stores the answer. Where it is `False` the walker plans no `Prefetch` (`django_strawberry_framework/optimizer/walker.py::_plan_prefetch_relation`) and the nested-connection planner no window: the row loads the link's columns, the generated resolver reads the relation once per row through the target type's hook, on both transports, and strictness reports it as unplanned. A single-valued relation the walker can join keeps its JOIN, whose condition compares the columns. The parent link that leads to the model holding the key right (`Grand.multi_ptr`) keeps the relation batched beneath it. A one-to-one taken back to a `Grand` row selects it as an `Other`, but Django hands back the `Grand` instance and reads its links as a `Grand`'s, so that level is planned by the metadata of `Grand` (`django_strawberry_framework/optimizer/walker.py::_resolve_field_map`). A consumer's own `prefetch_related` or `OptimizerHint.prefetch(...)` on such a relation is Django's, wrong key included.

## Coordination with `spec-001-django_types-0_0_1.md`
Optimizer behavior lives in this spec family. The type-system pieces belong to `spec-001-django_types-0_0_1.md`; the optimizer consumes them here.

The `_is_default_get_queryset` sentinel and `has_custom_get_queryset` introspection helper are part of the type-system surface, stamped on the class at `django_strawberry_framework/types/base.py::DjangoType.__init_subclass__`. O6 consumes that surface when choosing between `select_related` and `Prefetch`.

The `TypeRegistry` model/type reverse lookup is shared by both halves.

## References
graphene-django relation resolver wrap: the three relation converters registered on `graphene_django/converter.py::convert_django_field` - `graphene_django/converter.py::convert_onetoone_field_to_djangomodel`, `graphene_django/converter.py::convert_field_to_list_or_connection`, and `graphene_django/converter.py::convert_field_to_djangomodel`.

graphene-django-optimizer top-level walk: `https://github.com/tfoxy/graphene-django-optimizer`.

strawberry-graphql-django field result resolver: `https://github.com/strawberry-graphql/strawberry-django/blob/main/strawberry_django/fields/field.py`.

strawberry-graphql-django optimizer extension: `https://strawberry.rocks/docs/django/guide/optimizer` and the source under `strawberry_django/optimizer.py`.

The visibility-leak / `Prefetch` downgrade discussion: issue #572 and PR #583 on `strawberry-graphql/strawberry-django`.

## Implementation checklist
- [x] O1 — Custom resolvers for relation fields
- [x] O2 — Selection-tree walker
- [x] O3 — Root-gated resolve hook
- [x] O4 — Nested prefetch chains
- [x] O5 — `only()` projection
- [x] O6 — `get_queryset` + `Prefetch` downgrade

<!-- LINK DEFINITIONS -->

<!-- Root -->

<!-- docs/ -->
[glossary-djangooptimizerextension]: ../GLOSSARY.md#djangooptimizerextension
[glossary-djangotype]: ../GLOSSARY.md#djangotype
[glossary-only-projection]: ../GLOSSARY.md#only-projection

<!-- docs/SPECS/ -->
[spec-002-rationale]: appx/spec-002-optimizer-0_0_2-rationale.md

<!-- docs/builder/ -->

<!-- django_strawberry_framework/ -->

<!-- tests/ -->

<!-- examples/ -->

<!-- scripts/ -->

<!-- .venv/ -->

<!-- External -->

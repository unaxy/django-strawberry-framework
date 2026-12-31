# Spec: Relay Interfaces and Node Foundation
Target release: `0.0.5`.
Status: shipped. Primary spec for the `0.0.5` Relay foundation and the single source of truth for card `DONE-015-0.0.5`.
Owner: package maintainer.
Predecessors: `docs/GLOSSARY.md`, `GOAL.md`, `KANBAN.md` card `DONE-015-0.0.5`.
Influences: the local checkouts referenced from `docs/TREE.md` — `~/projects/strawberry-django-main/strawberry_django` and `~/projects/django-graphene-filters/django_graphene_filters`.
Rationale companion: [`docs/SPECS/appx/spec-015-relay_interfaces-0_0_5-rationale.md`][spec-015-rationale] carries the borrowing posture and its per-borrow justifications, the evidence for mutating `__bases__`, and every rejected alternative.
## Slice checklist
Each top-level item maps to one of the five steps in the "Implementation plan" section. Indented items are the discrete sub-parts to complete inside that slice.
- [ ] Slice 1: Validation + storage
  - [ ] Extend `_validate_meta` (`django_strawberry_framework/types/base.py::_validate_meta`) with the interface validator (Decision 4)
    - [ ] Normalize tuple/list input and a single real Strawberry interface class; reject strings, sets, generators, and other invalid non-sequence values
    - [ ] Each entry satisfies `hasattr(entry, "__strawberry_definition__") and entry.__strawberry_definition__.is_interface`
    - [ ] Reject string entries
    - [ ] Reject [`DjangoType`][glossary-djangotype] self-reference and other `DjangoType` subclasses
    - [ ] Reject duplicates
  - [ ] Pass the normalized interfaces tuple to `DjangoTypeDefinition` at `django_strawberry_framework/types/base.py::DjangoType.__init_subclass__ #"definition = DjangoTypeDefinition("`
  - [ ] Validation and lifecycle tests in `tests/types/test_relay_interfaces.py`
    - [ ] `test_meta_interfaces_accepts_single_interface_class`
    - [ ] `test_meta_interfaces_rejects_non_sequence`
    - [ ] `test_meta_interfaces_rejects_string_entries`
    - [ ] `test_meta_interfaces_rejects_non_interface_classes`
    - [ ] `test_meta_interfaces_rejects_djangotype_self_reference`
    - [ ] `test_meta_interfaces_rejects_duplicates`
    - [ ] `test_meta_interfaces_empty_tuple_treated_as_unset`
    - [ ] `test_meta_interfaces_stored_on_definition`
    - [ ] `test_class_already_inherits_relay_node_directly`
    - [ ] `test_relay_node_with_composite_pk_raises`
- [ ] Slice 2: `is_type_of` injection
  - [ ] `install_is_type_of` helper in `django_strawberry_framework/types/relay.py`
  - [ ] Invoke from `DjangoType.__init_subclass__` (`django_strawberry_framework/types/base.py::DjangoType.__init_subclass__`) for every `DjangoType` subclass
  - [ ] Preserve consumer-declared `is_type_of` (do not overwrite when present)
  - [ ] At an interface or union position, leave a subclass row to the possible type over the model nearest its class
  - [ ] Test: `test_is_type_of_injected_for_all_djangotypes`
- [ ] Slice 3: primary-key annotation suppression
  - [ ] In `_build_annotations` (`django_strawberry_framework/types/base.py::_build_annotations`), drop the synthesized annotation of the non-relation column holding the row's primary key for a Relay-shaped type — [`Meta.interfaces`][glossary-metainterfaces] carrying `relay.Node` (or any interface subclassing it), or direct `relay.Node` inheritance (Decision 2)
  - [ ] Keep the primary-key field in `DjangoTypeDefinition.field_map` (Decision 7) so the optimizer still sees the pk as a connector column
  - [ ] Tests
    - [ ] `test_relay_node_strips_django_id_annotation`
    - [ ] `test_non_relay_type_keeps_id_int`
  - [ ] In `django_strawberry_framework/types/base.py::DjangoType.__init_subclass__`, refuse a selected `id` the suppression keeps (Decision 2)
    - [ ] `tests/types/test_definition_order.py::test_relay_type_refuses_an_inherited_id_that_is_not_the_row_key`
- [ ] Slice 4: Interface base-class injection + Relay resolver defaults
  - [ ] Populate `django_strawberry_framework/types/relay.py` with the two `_resolve_*_default` implementations
    - [ ] `_resolve_id_attr_default(cls)` (sync; reads the Phase-2.5 id-attribute stamp)
    - [ ] `_resolve_nodes_default(cls, *, info, node_ids=None, required=False)` (sync + async paths per Decision 9; the async path seeds the default manager on the event loop)
  - [ ] Add the helper surface in `types/relay.py`
    - [ ] `apply_interfaces(type_cls, definition)`
    - [ ] `implements_relay_node(type_cls)`
    - [ ] `install_relay_node_resolvers(type_cls)` (uses the stored-function identity test from Decision 3)
    - [ ] `_check_composite_pk_for_relay_node(type_cls)` and `_stamp_relay_id_attr(type_cls)` (Decisions 2 and 3)
  - [ ] Insert Phase 2.5 in `finalize_django_types()` (`django_strawberry_framework/types/finalizer.py::finalize_django_types`) between Phase 2 and Phase 3
    - [ ] Inject each entry of `definition.interfaces` into `cls.__bases__` (skip those already in `cls.__mro__`)
    - [ ] Surface `TypeError` from base assignment as [`ConfigurationError`][glossary-configurationerror] naming the offending interface
    - [ ] Run the composite-pk check when `relay.Node` is among the resolved bases
    - [ ] Install the three `resolve_*` defaults via the stored-function identity test
  - [ ] Relay Node behavior tests (`tests/types/test_relay_interfaces.py`)
    - [ ] `test_relay_node_injects_default_resolvers`
    - [ ] `test_resolve_id_attr_falls_back_to_pk`
    - [ ] `test_resolve_id_reads_the_loaded_pk_without_a_query`
    - [ ] `test_resolve_node_applies_get_queryset`
    - [ ] `test_resolve_nodes_accepts_generator_node_ids`
    - [ ] `test_resolve_nodes_required_raises_for_missing`
    - [ ] `test_resolve_node_async_context`
    - [ ] `test_resolve_nodes_async_context`
    - [ ] `test_consumer_async_resolve_node_wins`
    - [ ] `test_consumer_resolve_id_attr_wins`
    - [ ] `test_consumer_resolve_id_wins`
    - [ ] `test_consumer_resolve_node_wins`
    - [ ] `test_consumer_resolve_nodes_wins`
    - [ ] `test_node_id_annotation_overrides_default_id_attr`
    - [ ] `test_non_relay_interface_works`
  - [ ] Optimizer / projection tests (Decision 7)
    - [ ] Relation-keyed custom-pk id page, live in `examples/fakeshop/test_query/test_library_shapes_api.py::test_patron_profile_relay_id_is_built_from_the_relation_primary_key_column`
    - [ ] `NodeID`-column id pages at every position, live in `examples/fakeshop/test_query/test_library_shapes_api.py::test_publisher_relay_id_reads_its_node_id_column_in_the_statement_that_loads_the_row`, with the annotated-id control `examples/fakeshop/test_query/test_library_shapes_api.py::test_series_relay_id_read_from_its_annotation_loads_no_further_column` and the async twin `examples/fakeshop/test_query/test_library_api.py::test_async_publisher_relay_id_is_read_from_the_loaded_house_code`; the same positions under a `NameConverter` publishing the GlobalID as `identity`, live in `examples/fakeshop/test_query/test_library_shapes_api.py::test_publisher_relay_id_renamed_by_the_name_converter_reads_its_node_id_column` with the async twin `examples/fakeshop/test_query/test_library_api.py::test_async_publisher_relay_id_renamed_by_a_name_converter_reads_the_loaded_house_code`
    - [ ] Id-column `only()` projection in `tests/optimizer/test_walker.py` (`tests/optimizer/test_walker.py::test_plan_relay_id_projects_attname_when_pk_is_relation`, `tests/optimizer/test_walker.py::test_plan_relay_id_projects_the_id_column_meta_fields_does_not_name`, `tests/optimizer/test_walker.py::test_plan_relay_id_of_a_reverse_key_child_projects_its_node_id_column`, `tests/optimizer/test_walker.py::test_plan_relay_id_no_column_holds_resolves_through_the_field_map`)
    - [ ] Lazy-load-free `{ id name }` under `strictness="raise"` and `resolve_id` reading the loaded pk, both live in `examples/fakeshop/test_query/test_products_visibility_api.py` (`examples/fakeshop/test_query/test_products_visibility_api.py::test_relay_id_and_name_selection_is_clean_under_strictness_raise_over_http`, `examples/fakeshop/test_query/test_products_visibility_api.py::test_relay_id_only_connection_page_costs_one_query_and_emits_decodable_ids`)
    - [ ] Relation traversal across Relay-declared targets, pinned live in `examples/fakeshop/test_query/test_products_api.py`
  - [ ] Schema-construction coverage, live in `examples/fakeshop/test_query/test_library_api.py`
    - [ ] Schema includes the `Node` interface and the GlobalID-scalar `id` on Relay-declared types
    - [ ] Mixed Relay / non-Relay types introspect cleanly (no interface bleed)
  - [ ] Registry idempotency extension (`tests/test_registry.py::test_registry_clear_allows_fresh_relay_declared_type_to_finalize`): redefining a Relay-declared `DjangoType` after `registry.clear()` works
  - [ ] HTTP test `examples/fakeshop/test_query/test_library_api.py::test_library_relay_node_global_id_round_trips` (a Relay-declared `library` type; `/graphql/` query selects `id` and a scalar; GlobalID round-trip)
- [ ] Slice 5: Promotion + docs
  - [ ] `"interfaces"` sits in `ALLOWED_META_KEYS` (`django_strawberry_framework/types/base.py #"ALLOWED_META_KEYS: frozenset[str]"`), not `DEFERRED_META_KEYS` (`django_strawberry_framework/types/base.py #"DEFERRED_META_KEYS: frozenset[str]"`)
  - [ ] Doc homes (see "Doc updates")
    - [ ] `docs/GLOSSARY.md` — the `Meta.interfaces` and "[Relay Node integration][glossary-relay-node-integration]" entries
    - [ ] `docs/README.md` — the "Relay Node" subsection next to the quick start
    - [ ] `KANBAN.md` — the Done card `DONE-015-0.0.5`
    - [ ] `CHANGELOG.md` — the `[0.0.5]` Added/Changed entries
  - [ ] Final gates
    - [ ] `uv run ruff format .` passes
    - [ ] `uv run ruff check --fix .` passes
    - [ ] `uv run pytest` passes with 100% package coverage (`fail_under = 100`)
    - [ ] No new [public exports][glossary-public-exports] (Definition of done, the no-new-public-exports item)
## Problem statement
A `DjangoType` user declares GraphQL interfaces (Relay `Node` or otherwise) through `class Meta`, and the package must apply them end to end: `GOAL.md`'s target API is `interfaces = (relay.Node,)`, and [`DjangoConnectionField`][glossary-djangoconnectionfield], node lookup and the permissions subsystem all build on a model-backed Relay node type existing.

The foundation layer supplies the seam: `DjangoTypeDefinition.interfaces`, the phased `finalize_django_types()` finalizer, and the consumer-override contract for relation fields. This slice populates and applies that seam.

The target is not a full connection/query-field release. The target is model-backed Relay node types in the package's `class Meta` style, preserving the manual list-query surface and optimizer behavior.
## Current state
- `"interfaces"` is an accepted `Meta` key: it sits in `django_strawberry_framework/types/base.py #"ALLOWED_META_KEYS: frozenset[str]"`, validated by `django_strawberry_framework/types/base.py::_validate_interfaces` and stored on the definition. `DEFERRED_META_KEYS` holds only `aggregate_class`, `fields_class`, and `search_fields`.
- `django_strawberry_framework/types/definition.py::DjangoTypeDefinition #"interfaces: tuple[type[object], ...] = ()"` declares the `interfaces` slot on `DjangoTypeDefinition`. This slice fills it and adds no other.
- `django_strawberry_framework/types/finalizer.py::finalize_django_types` runs Phase 1 (resolve pending relations), Phase 2 (`_attach_generated_resolvers`), the Phase 2.5 interface pass this spec owns, and Phase 3 (`strawberry.type(cls, name=..., description=...)`, then mark the definition finalized).
- `django_strawberry_framework/types/converters.py::convert_scalar` synthesizes `id` from `AutoField` / `BigAutoField` / `SmallAutoField` (`django_strawberry_framework/types/converters.py #"SCALAR_MAP: "`, applied via `django_strawberry_framework/types/converters.py::convert_scalar`), so a non-Relay `DjangoType` produces a GraphQL `id: Int!`. On a Relay-shaped type that annotation would collide with Strawberry's `Node._id -> id: ID!`, which is what Decision 2 suppresses.
- `DjangoType.get_queryset(cls, queryset, info)` (`django_strawberry_framework/types/base.py::DjangoType.get_queryset`) is the shipped visibility hook, documented in `docs/README.md` `## Visibility and permissions`. Every framework-owned invocation of it — the Relay node resolvers included — runs through the shared hardened boundary at `django_strawberry_framework/utils/querysets.py::apply_type_visibility_sync` / `django_strawberry_framework/utils/querysets.py::apply_type_visibility_async`, so the Relay resolvers call into it through that seam rather than directly.
- The running [`DjangoOptimizerExtension`][glossary-djangooptimizerextension] is read through `django_strawberry_framework/optimizer/_context.py::active_optimizer`, and root-level list resolvers receive full optimizer treatment. Per-node optimizer cooperation inside `resolve_nodes` (which `resolve_node` reaches) is deliberately not wired (Decision 3).
- The finalization lifecycle contract is pinned in `docs/GLOSSARY.md #"Declaring a new concrete"`: declaring a new concrete `DjangoType` after finalization raises `ConfigurationError`, and tests that need a new registry lifecycle use `registry.clear()` and fresh type classes. The Relay slice preserves this contract unchanged.
## Goals
1. Accept `Meta.interfaces` end-to-end so a `DjangoType` can declare any Strawberry-compatible interface (Relay `Node` or otherwise).
2. Make `interfaces = (relay.Node,)` produce a working Relay-node-shaped GraphQL type with `id: ID!`, `resolve_id`, `resolve_id_attr`, `resolve_node`, and `resolve_nodes` wired to Django's ORM and our existing `get_queryset` / optimizer surfaces.
3. Preserve the foundation layer's relation-finalization, optimizer, and override contracts. Nothing about the Phase 1/2/3 lifecycle changes for non-Relay types.
4. Stay tight: no `DjangoConnectionField`, no cascade permissions, no FK redaction sentinels, no node-aware filters, and no broad node-aware optimizer feature work beyond preserving primary-key projection for Relay `id`.
5. `Meta.interfaces` is an allowed key only because each behavior listed here is applied end to end and tested; a deferred key is never promoted earlier.
## Non-goals
- `DjangoConnectionField` and [`DjangoNodeField`][glossary-djangonodefield]; this spec only lays the groundwork they build on.
- `Prefetch`-aware Relay edge planning.
- Cascade permissions ([`apply_cascade_permissions`][glossary-apply-cascade-permissions]), redacted-FK sentinels, or `is_redacted`; that surface belongs to the permissions slice.
- Connection-field-driven auto-upgrade of reverse FK / M2M fields.
- Stable `GlobalID`-typed filter inputs; that surface belongs to the filters slice.
- Multiple `DjangoType`s per Django model / [`Meta.primary`][glossary-metaprimary], a separate slice.
- Composite-primary-key support for Relay node mapping (Django 5.2+); rejected with `ConfigurationError` and parked as `BACKLOG.md` `composite_pk_globalid`.
## User-facing API
The consumer surface is `class DjangoType` + `class Meta`. The slice adds no public export.
### Basic Relay node type

```python path=null start=null
import strawberry
from strawberry import relay
from django_strawberry_framework import DjangoType, finalize_django_types
from myapp.models import Book


class BookType(DjangoType):
    class Meta:
        model = Book
        fields = ("id", "title")
        interfaces = (relay.Node,)


finalize_django_types()
```
`interfaces = (relay.Node,)` is the canonical spelling. For user ergonomics, `interfaces = relay.Node` and the common missing-comma spelling `interfaces = (relay.Node)` are also accepted and normalized to `(relay.Node,)` when the value is a real Strawberry interface class.

Expected GraphQL behavior:
- `BookType` implements the Relay `Node` interface.
- GraphQL publishes `id` as `ID!` (`GlobalID!` under Strawberry's `relay_use_legacy_global_id`), supplied by the Relay `Node` interface — not the Django `AutoField`.
- The model primary key remains the backing node ID by default (via `resolve_id_attr() -> "pk"`).
- `BookType.resolve_id_attr()` returns the literal `"pk"` by default (a consumer `relay.NodeID[...]` annotation returns that attribute's name instead; more than one `relay.NodeID[...]` annotation is a `ConfigurationError` at finalize, never a `"pk"` fallback).
- `BookType.resolve_id(root, info=info)` returns `root`'s own value of the column the id slot names (`django_strawberry_framework/types/relay.py::_node_id_slot`), the value a decode looks the id up by: the raw value, which Strawberry's `Node._id` resolver turns into the GlobalID's `str` `node_id`.
- `BookType.resolve_nodes(info=info, node_ids=...)` returns the matching rows, with the type's `get_queryset` visibility applied through the shared boundary.
- `BookType.resolve_node(node_id, info=info)` is Strawberry's own `Node.resolve_node`, which answers `resolve_nodes(info=info, node_ids=[node_id])`'s one row, so a single id and a batch read the same answer.
- `title` remains a normal generated field.
### Custom Relay resolver override
Consumers may override Relay methods explicitly, and the framework defaults must not clobber them:

```python path=null start=null
from strawberry import relay
from django_strawberry_framework import DjangoType
from myapp.models import Book


class BookType(DjangoType):
    class Meta:
        model = Book
        fields = ("id", "title", "slug")
        interfaces = (relay.Node,)

    @classmethod
    def resolve_id_attr(cls) -> str:
        return "slug"
```

The override discriminator is the stored-function identity check from Decision 3, not a simple `cls.__dict__` check. The same rule applies to `resolve_id` and `resolve_nodes`. `resolve_node` gets no framework default: Strawberry's own delegates to `resolve_nodes`, so a consumer overriding only `resolve_nodes` changes the single-id refetch too, and one overriding `resolve_node` keeps it. A consumer can also use Strawberry's native annotation mechanism to point Relay at a non-pk column without overriding any classmethod: annotate the target attribute as `slug: relay.NodeID[str]`, subscripted (the bare `Annotated[str, relay.NodeID]` form does not register). On a Relay-shaped type the `id` name itself is the interface's: an `id` annotation must be `relay.NodeID[...]`, and an assigned `id = strawberry.field(...)` is refused with `ConfigurationError` pointing at `resolve_id`, a `relay.NodeID[...]` annotation, or a resolver-backed sibling field.
### `get_queryset` cooperation
The default `resolve_nodes`, which `resolve_node` reaches, applies `BookType.get_queryset(...)`, so a consumer that scopes visibility there sees those filters apply during node fetches:

```python path=null start=null
class BookType(DjangoType):
    class Meta:
        model = Book
        fields = ("id", "title")
        interfaces = (relay.Node,)

    @classmethod
    def get_queryset(cls, queryset, info):
        user = getattr(getattr(info.context, "request", None), "user", None)
        if user and user.is_staff:
            return queryset
        return queryset.filter(is_private=False)
```

Node lookups that filter the row out via `get_queryset` return `None` (or raise when `required=True`), matching strawberry-django's documented behavior. The hook is not invoked directly: the default `resolve_nodes` routes it through the shared visibility boundary (`django_strawberry_framework/utils/querysets.py::apply_type_visibility_sync` and `django_strawberry_framework/utils/querysets.py::apply_type_visibility_async`), which is what makes an `async def get_queryset` work on the async path and raise `SyncMisuseError` on the sync one (Decision 9).
### Non-Relay interface classes
`Meta.interfaces` may contain any real Strawberry interface class. The finalizer applies those interfaces as Python bases before Strawberry decoration; it does not generate extra fields or resolvers for non-Relay interfaces.

```python path=null start=null
from datetime import datetime
import strawberry
from django_strawberry_framework import DjangoType
from myapp.models import Item


@strawberry.interface
class Auditable:
    created_date: datetime
    updated_date: datetime


class ItemType(DjangoType):
    class Meta:
        model = Item
        fields = ("id", "name", "created_date", "updated_date")
        interfaces = (Auditable,)
```

Same shape, no Relay-specific wiring runs. A model field `Meta.fields` selects under a name an interface declares with permission classes or extensions raises `ConfigurationError` at finalization (`django_strawberry_framework/types/finalizer.py::_audit_interface_guards`): the generated field would publish the value without them. A relation an interface declares with neither those nor a resolver is refused when `Meta.fields` leaves it out (`django_strawberry_framework/types/finalizer.py::_audit_unselected_relations`). Non-Relay interface entries are still validated as Strawberry interfaces so the package can fail with `ConfigurationError` before Strawberry decoration when the `Meta` value is malformed.
## Architectural decisions
### Decision 1: where interfaces are applied
Interfaces are applied in `finalize_django_types()` in a new step that runs after Phase 2 (`_attach_generated_resolvers`) and before Phase 3 (`strawberry.type(cls, ...)`). Reference: `django_strawberry_framework/types/finalizer.py::finalize_django_types`.

Mechanics: Strawberry treats interfaces through normal class inheritance (`strawberry.relay.Node` is decorated with `@interface(...)` upstream; `hasattr(cls, "__strawberry_definition__")` and `__strawberry_definition__.is_interface` is `True` for any declared interface). We mutate `cls.__bases__` to include each declared interface that is not already in the MRO. After mutation, `strawberry.type(cls, ...)` picks the interfaces up at decoration time without us touching Strawberry internals.

A `TypeError` from the base assignment — Python rejecting the resulting MRO or instance layout — is surfaced as a [`ConfigurationError`][glossary-configurationerror] naming the offending interface, never as a raw layout error.

`Meta.interfaces` is the declared path, not the only one. A consumer who writes `class ItemType(DjangoType, relay.Node):` directly reaches the same Relay wiring, because the Phase 2.5 Relay steps gate on the resolved MRO (`implements_relay_node`) rather than on the `Meta` tuple.

The evidence that `cls.__bases__` mutation is safe here, and the alternative designs this Decision rejected, are in the [rationale companion][spec-015-rationale].
### Decision 2: id field handling
Suppression is keyed to a single predicate, `django_strawberry_framework/types/base.py::_is_relay_shaped`, which is true when any entry of the validated `Meta.interfaces` tuple is a `relay.Node` subclass **or** the class itself already subclasses `relay.Node`. So it fires for `interfaces = (relay.Node,)`, for a consumer `@strawberry.interface` that extends `relay.Node`, and for direct `class Foo(DjangoType, relay.Node)` inheritance alike. For such a type:

- The **non-relation column holding the row's primary key** (`django_strawberry_framework/utils/relations.py::holds_row_primary_key`, not the literal `"id"`) is removed from synthesized scalar annotations during `_build_annotations`, so the Relay-supplied `id: ID!` is not shadowed by a Django scalar field. That column is the model's own primary key, so a renamed pk is suppressed, or an ancestor's key when every parent link on the way is the key of the model holding it (a multi-table child keyed by its parent link selects its root's `id` that way). A relation primary key (`OneToOneField(primary_key=True)`, a parent link) is a relation and keeps its relation annotation.
- A selected field named `id` that the suppression keeps (a relation or a column that does not hold the row's primary key) on a single-key model cannot publish beside the interface's `id`: `django_strawberry_framework/types/base.py::DjangoType.__init_subclass__` raises [`ConfigurationError`][glossary-configurationerror] naming it, and the remedy is to leave `id` unselected (or add it to `Meta.exclude`) and publish its value under another name with a resolver-backed field.
- The primary-key column itself is still selected for ORM/optimizer purposes (it is the connector column the optimizer relies on); only the Strawberry annotation is suppressed.
- If the consumer includes the suppressed column in [`Meta.fields`][glossary-metafields] while declaring `relay.Node`, the slice does not raise — the field is simply not generated on the GraphQL side; a relation primary key keeps its relation field (first bullet). `docs/GLOSSARY.md` `## Relay Node integration` states it.
- A type that is not Relay-shaped keeps its synthesized `id: Int!`.

This mirrors strawberry-django's `MAP_AUTO_ID_AS_GLOBAL_ID` behavior but is opt-in per type rather than a global setting.

Composite primary keys (Django 5.2+) are explicitly out of scope for Relay node mapping. When a Relay-shaped type's model has a composite primary key, finalization raises `ConfigurationError` naming the model and recommending either an explicit `id: relay.NodeID[...]` annotation or removing `relay.Node` from `Meta.interfaces` — and it **honors the first of those remediations**: a type declaring an explicit `relay.NodeID[...]` attribute other than `pk` passes the gate, since it has named a single-column node id. The no-annotation case raises, and so does a `pk` annotation: on a composite-pk model the pk names no single column. Detection is Django's `Options.is_composite_pk`, the same read the FK-id-elision eligibility test uses.

The gate's verdict is the type's own `_stamp_relay_id_attr` scan (Decision 3), never `type_cls.resolve_id_attr()`. That is load-bearing: a consumer `resolve_id_attr` override, on the type or a Relay-shaped parent, answers without reading annotations, and a `"pk"` stamp is exactly the case the gate rejects.

Rejected alternatives — the global-setting form, and an unconditional composite-pk rejection — are in the [rationale companion][spec-015-rationale].
### Decision 3: Relay resolver injection
After interface injection, and before `strawberry.type(cls, ...)`, the finalizer runs:

```python path=null start=null
for attr, default_impl in (
    ("resolve_id", _resolve_id_default),
    ("resolve_id_attr", _resolve_id_attr_default),
    ("resolve_nodes", _resolve_nodes_default),
):
    existing = introspection.mro_attr(cls, attr)
    if existing is None or not introspection.overrides(cls, relay.Node, attr):
        setattr(cls, attr, classmethod(default_impl))
```

The identity test ports strawberry-django's check at `strawberry_django/type.py::_process_type #"existing_resolver.__func__ is getattr(relay.Node, attr).__func__"`, reading the stored attribute instead of binding it: `django_strawberry_framework/utils/introspection.py::mro_attr` reads it through `inspect.getattr_static`, and `django_strawberry_framework/utils/introspection.py::overrides` compares, on both sides, the value's `__func__` attribute where it has one (a `classmethod`, `staticmethod` or bound method holds the wrapped function there) and the value itself where it has none, so a re-export of a `relay.Node` default (`resolve_id = relay.Node.resolve_id`, stored as a bound method) is that default, and a plain function or `staticmethod` a consumer assigned is an override. The identity test is required rather than a `cls.__dict__[attr]` membership test: when the consumer does **not** override, the MRO read resolves to `relay.Node`'s default, which is exactly the case we want to overwrite. A `cls.__dict__` check would never see that and would skip injection forever.

Injection is preceded by one Phase-2.5 step, `_stamp_relay_id_attr`, which resolves the type's Relay id attribute **once** and pins it on the class's own `__dict__`. It seeds `_id_attr = None` on the class first so Strawberry's inherited-cache read cannot answer with a parent's value, then calls Strawberry's scan and records either the declared `relay.NodeID[...]` attribute name or `"pk"`. Only the scan's zero-candidate `NodeIDAnnotationError` is the `"pk"` fallback: upstream raises the same class for more than one candidate, which the stamp refuses with a [`ConfigurationError`][glossary-configurationerror] naming the type, at finalize. The two cases differ only in the error's message (`strawberry/relay/types.py::Node.resolve_id_attr` exposes no count or candidate list), so the stamp matches the zero case's message fail-closed: any other message is refused, never read as `"pk"`. Without the stamp the `"pk"` fallback re-runs a full MRO annotation scan on every `resolve_id` call — once per row of every result set — because upstream caches only on success.

The three default implementations live in `django_strawberry_framework/types/relay.py`. Strawberry's own `Node.resolve_id` is `getattr(root, cls.resolve_id_attr())`, which names another row where Django hands back a multi-table child's row for its parent (`pk` is the child's own key) or where the id attribute is a relation's name (the related row's `str()`), so the default reads the column instead. A stale `resolve_id = relay.Node.resolve_id` re-export (a method bound to `relay.Node`, on the type or a mixin) is no override and yields to the default. The defaults' shapes port strawberry-django's `relay/utils.py`; we do not import strawberry-django at runtime, we copy the patterns and cite the source at the implementation site.

- `_resolve_id_attr_default(cls) -> str` — read the `_stamp_relay_id_attr` slot from `cls.__dict__`. `install_relay_node_resolvers` stamps every class before installing the default on it, and package readers run after the finalize loop; a direct call on a class registered after a finalize that failed part-way (it inherits a stamped parent's installed default) finds no stamp and raises `ConfigurationError` naming `finalize_django_types()`, which the rerun clears. Behavioral port of `strawberry_django/relay/utils.py::resolve_model_id_attr`. **Not** `super(cls, cls).resolve_id_attr()`: with `cls` bound at runtime, a Relay-shaped `DjangoType` subclassing another Relay-shaped `DjangoType` inherits the parent's installed copy of this default and the MRO walk lands back on it re-bound to the child — infinite recursion. No `DjangoTypeDefinition.id_attr` slot is added; Strawberry owns the detection and the stamp owns the caching.
- `_resolve_nodes_default(cls, *, info, node_ids=None, required=False)` — seed the queryset with `initial_queryset(cls)` (the model's `_default_manager.all()`, resolved through the definition), apply the type's visibility through `apply_type_visibility_sync`, coerce each of `node_ids` (a raw id string or a `relay.GlobalID`) to the id column's type on that queryset's database alias, where an id the column rejects identifies no row, and filter on the resolved id attribute via `id_attr__in`. `node_ids=None` returns the visibility-filtered queryset; a supplied sequence returns a list whose indexes correspond 1:1 with the input, materialized once so a one-shot iterable survives both the `IN` filter and the ordering pass. `required=False` yields `None` for a missing id; `required=True` raises the model's `DoesNotExist` for a missing or uncoercible id alike, so consumers write a single `except Model.DoesNotExist:` clause. Port of `strawberry_django/relay/utils.py::resolve_model_nodes`, its `map_results` ordering pass included, so rows sharing one id (a `relay.NodeID` over a non-unique column) answer with the last row the queryset yields. The optimizer-extension consultation step upstream performs (`ext = optimizer.optimizer.get()`, a context variable, then `qs = ext.optimize(qs, info=info)` when it is set) is **not wired**: Decision 7's list-path invariants are exercised through the root-gated `DjangoOptimizerExtension`, and `DjangoNodeField` / `DjangoNodesField` dispatch into this default without an optimizer pass. The seam stays open at the same site.

There is no `resolve_node` default. Strawberry's own `strawberry/relay/types.py::Node.resolve_node` answers one id as `cls.resolve_nodes(info=info, node_ids=[node_id], required=required)`'s single row (awaiting it when the batch is awaitable), so Strawberry's `relay.node()` and `GlobalID.resolve_node` read a single id through `resolve_nodes`, and the package's `node(id:)` (`DjangoNodeField`) makes that one-id `resolve_nodes` call itself for a type that does not override `resolve_node`, so it reads one id through `resolve_nodes` too, the framework default or a consumer override, with the same answer a batch gives it, in one query.

`info` is keyword-only on both resolvers that take it, mirroring Strawberry's own `relay.Node` signatures: every Relay caller passes it by keyword (`cls.resolve_nodes(info=info, node_ids=..., required=...)`, `cls.resolve_id(root, info=info)`).

The node default never calls `cls.get_queryset` directly. Its sync and async branches both route it through the shared visibility boundary in `django_strawberry_framework/utils/querysets.py`, which checks the hook's return and clones it, awaits an async hook on the async path, and rejects one on the sync path (Decision 9).

The rejected alternatives, the upstream borrow justifications, and the recursion the `super()` spelling would have shipped are in the [rationale companion][spec-015-rationale].
### Decision 4: validation
`_validate_meta` (in `django_strawberry_framework/types/base.py::_validate_meta`) gains an interface validator that runs when `interfaces` is declared. Reference: the `_refuse_unknown_fields` helper at `django_strawberry_framework/types/base.py::_refuse_unknown_fields` is the canonical error-shape pattern; new errors here reuse the same `model.Meta.<key> ...` shape so consumer-visible failures stay consistent.

Validation rules:

- `interfaces` may be a tuple/list of interface classes or a single real Strawberry interface class. Tuple/list values are normalized to a tuple as-is; a single interface class such as `interfaces = relay.Node` (or the common missing-comma spelling `interfaces = (relay.Node)`) is normalized to `(relay.Node,)`. Strings, sets, generators, and other invalid non-sequence values raise `ConfigurationError`.
- An empty tuple is the same as not declaring the key at all (a true no-op).
- Each entry must satisfy `hasattr(entry, "__strawberry_definition__") and entry.__strawberry_definition__.is_interface`. `relay.Node` already satisfies this — it is decorated with `@interface(...)` upstream — so no special-casing is required.
- String entries (e.g. `interfaces = ("Node",)`) raise `ConfigurationError`. Lazy/forward-reference interface lookup is out of scope.
- The six `strawberry.relay` non-interface helpers — `GlobalID`, `NodeID`, `Connection`, `ListConnection`, `Edge`, `PageInfo` — raise `ConfigurationError` through the generic branches: `relay.NodeID`, a `typing.Annotated` alias rather than a class, through the non-class branch, whose message carries the entry's repr, and the other five through the "is not a Strawberry interface" branch, whose message names the class.
- Passing `DjangoType` itself (or another consumer `DjangoType` subclass) as an interface entry raises `ConfigurationError`. `DjangoType` is not a Strawberry interface.
- Duplicates raise `ConfigurationError`. The `__bases__` injection step can no-op idempotently, but tolerating duplicates here would let typos hide.
- A class that already inherits from one of the listed interfaces directly (e.g. consumer wrote `class Foo(DjangoType, relay.Node): class Meta: interfaces = (relay.Node,)`) is accepted — the base-injection step is then a structural no-op (`relay.Node in cls.__bases__` is already true).
- The composite-pk constraint from Decision 2 is **not** enforced inside `_validate_meta`. It is enforced once during Phase 2.5 (Decision 5), which runs after `cls.__bases__` is resolved and therefore catches both `Meta.interfaces = (relay.Node,)` consumers and consumers who write `class Foo(DjangoType, relay.Node)` directly. Centralizing the check there avoids duplicating the `model._meta.pk` inspection.

Composition with [`Meta.optimizer_hints`][glossary-metaoptimizer-hints]: the two keys are independent. `optimizer_hints` continues to apply unchanged. Suppressing the synthesized primary-key annotation on a Relay-shaped type has no effect on the optimizer field map (`FieldMeta` is keyed off Django's field selection, not Strawberry's annotations) — the pk is still selected as the connector column.
### Decision 5: lifecycle and idempotency
- Calling `finalize_django_types()` again after a call that succeeded is still a no-op via the existing short-circuit at `django_strawberry_framework/types/finalizer.py::finalize_django_types #"if registry.is_finalized():"`.
- `registry.clear()` (`django_strawberry_framework/registry.py::TypeRegistry.clear`) empties every registry map, `_definitions` included, and resets `_finalized`. Test isolation continues to require **fresh class objects** after `clear()`, exactly as documented in `docs/GLOSSARY.md #"Declaring a new concrete"`. No new tracking state is added on `DjangoTypeDefinition` for the Relay slice — the source of truth is `cls.__mro__` itself for interface injection and the `relay.Node` MRO check for resolver injection.
- Finalizer step ordering at `django_strawberry_framework/types/finalizer.py::finalize_django_types`:
  - Phase 1 (`django_strawberry_framework/types/finalizer.py::finalize_django_types #"is not PendingRelationAnnotation"`): resolve pending relations.
  - Phase 2 (`django_strawberry_framework/types/finalizer.py::finalize_django_types #"_attach_generated_resolvers"`): `_attach_generated_resolvers` for every non-finalized definition.
  - Phase 2.5: for each non-finalized definition, if `definition.interfaces` is non-empty, inject those interfaces into `cls.__bases__` (only those not already present in `cls.__mro__`, found by identity so a consumer metaclass `__eq__` is never consulted); if the resolved class is Relay-Node-shaped, run the composite-pk check (Decision 2) and install the three `resolve_*` defaults using the stored-function identity test from Decision 3. Gating the Relay half on the resolved MRO rather than on the `Meta` tuple is what makes a directly-inheriting `class Foo(DjangoType, relay.Node)` reach the same wiring. Later specs own further steps in this same window (the GlobalID type-name resolver, `Meta.cursor_field` validation, relation-as-Connection synthesis, sidecar and mutation binding); they run after this slice's and change nothing here.
  - Phase 3 (`django_strawberry_framework/types/finalizer.py::finalize_django_types #"strawberry.type(type_cls, name=definition.name"`): `strawberry.type(cls, name=definition.name, description=description)`, where `description` is `definition.description` rendered to plain text (`None` stays `None`); mark `definition.finalized = True`.

The primary-key annotation suppression in Decision 2 happens earlier — during `__init_subclass__` collection (`django_strawberry_framework/types/base.py::DjangoType.__init_subclass__`, inside `_build_annotations`) — because that is where the synthesized annotation map is assembled. The split between suppression (collection-time) and base injection (finalization-time) is deliberate and constrains the implementation: collection is where `cls.__annotations__` is written, so keeping suppression beside annotation synthesis keeps that data flow local; base injection has to wait for finalization because Phase 1 relation resolution still mutates `cls.__annotations__`, and a partially-finalized class must not also be a partially-interface-injected one.
### Decision 6: compatibility with the override contract
The foundation layer's relation-field consumer-override contract (`DjangoTypeDefinition.consumer_annotated_relation_fields` and `consumer_assigned_relation_fields`, see `django_strawberry_framework/types/base.py::DjangoType.__init_subclass__` and `django_strawberry_framework/types/finalizer.py::finalize_django_types`) is preserved unchanged.

The new `Meta.interfaces` consumer-override contract is:

- Annotations and fields the interface itself declares (e.g. `Node._id`, which renders as the `id: ID!` field) are owned by the interface. On a Relay-shaped type `django_strawberry_framework/types/base.py::DjangoType.__init_subclass__` enforces that for `id`: an assigned `strawberry.field`, or an `id` annotation other than `relay.NodeID[...]`, raises `ConfigurationError` at type creation. A field the consumer authors on the type over any other interface field is left to Strawberry's own override rules. An `id` a Python base class declares with permission classes or extensions raises `ConfigurationError` at type creation: the type publishes `Node`'s, which would not run them.
- `resolve_id_attr` / `resolve_id` / `resolve_nodes` declared anywhere in the consumer's MRO above `relay.Node` take precedence over framework defaults via the stored-function identity test, matching strawberry-django's semantics so migration from that package does not surprise consumers.
- Setting `interfaces = ()` or omitting the key changes nothing: Decision 4's validation makes the empty/absent case a true no-op, the primary-key suppression step included.
- `is_type_of` injection (Decision-1 borrow) is added unconditionally for every `DjangoType`, not only Relay-declared ones. If the consumer declares their own `is_type_of` we do not overwrite it, matching `strawberry_django/type.py::_process_type #"is_type_of"`; the discriminator here is `cls.__dict__` membership, not the stored-function test, so an `is_type_of` inherited from a base (one installed on a parent `DjangoType` included) does not count as declared on the class, and the class gets its own.
- The injected `is_type_of` accepts a row of the type's model or of any subclass of it: a multi-table child or a proxy completes at a field typed as its parent's `DjangoType`. At an interface or union position several possible types can accept one row, and the one whose model is nearest the row's own class answers, whatever order the types are declared or listed in: a type declines the row when another type possible at that position, over a model earlier in the row class's MRO, accepts it (`django_strawberry_framework/types/relay.py::_nearer_type_accepts`). A child with no type at the position answers as its nearest parent's. The completing field's return type tells the two positions apart. A nearer type is asked its own `is_type_of`, a consumer-declared one included, so a type that declines a row hides no other. A consumer-declared `is_type_of` answers for its own type as written. It returns a `bool`, as Strawberry declares it: an `async` one is not supported, since a parent type's check and Strawberry's union resolver read its answer without awaiting it. An interface that declares Strawberry's own `resolve_type` names the type itself, and the named type accepts the row whatever nearer types the interface has.
- The answering type's columns are read off the row the resolver returned. A column the resolver deferred (`.only()`, `.defer()`) loads per row, as any deferred column does, and raises Django's `SynchronousOnlyOperation` under async execution.
- `strawberry.cast(SomeType, row)` decides ahead of the nearest rule, and is how a resolver picks between two types on one model, which are equally near: uncast, the first one asked answers (union member order, or the schema's order of an interface's types).

Why unconditional injection was chosen over Relay-only injection is in the [rationale companion][spec-015-rationale].
### Decision 7: optimizer and projection invariants
Relay node support must not regress shipped optimizer behavior. Required invariants:

- **Id-column projection.** On a Relay-declared `DjangoType` the GlobalID selection is the field `relay.Node` declares, recognized by the Python name it was declared under, which `django_strawberry_framework/optimizer/selections.py::ast_to_converted_selections` stamps on each selection from the executing schema's published field (`django_strawberry_framework/optimizer/selections.py::selection_python_name`, so a converter renaming `id` is followed and no fixed spelling is read), never a model field named `id`: `django_strawberry_framework/optimizer/walker.py::_walk_selections` routes it before field resolution, and, through `django_strawberry_framework/optimizer/walker.py::_relay_id_field`, puts into the [`only()`][glossary-only-projection] projection the column `resolve_id_attr()` names, through `django_strawberry_framework/types/relay.py::_node_id_slot` over the model's own fields (so a `relay.NodeID` column `Meta.fields` leaves out is still found): a concrete field by its `attname` (the primary key's for the `"pk"` default, `patron_id` for a one-to-one key). An id read from no column (a consumer `resolve_id` anywhere in the type's MRO, or an id attribute no concrete model field holds: a property, an attribute the type's `get_queryset` annotates) names nothing to project, so the selection resolves through the field map like any other: a field-map entry under the name `relay.Node` declares the field as (`id`) projects that column, and a name no entry holds plans nothing for the id, so under a query the row loads whole only when nothing else selected on it is projected. A row's projection is planned from the selection, never from consumer id code (a consumer `resolve_id`, a `relay.NodeID` naming a property, a `callable` strategy, a `resolve_typename` override), which must be a deterministic pure function of the row's identity: a column it reads beyond the projection is outside the contract and loads once per row on first read on a forward join, a root list, a root connection, a prefetched list child and a nested connection, unreported by `strictness="raise"` (it watches relation access) and refused by the asynchronous executor inside the event loop; `node` / `nodes` refetch loads the row whole, a mutation payload loads every column and a GlobalID filter only decodes (refetch and filters refuse a `callable` or `custom` id: those strategies are encode-only). A consumer spelling naming the column carries it (`docs/README.md`): `.only("<column>")` in the target type's `get_queryset` (on a joined relation a `Prefetch` in place of the JOIN and an uncacheable plan; a hand-written root resolver never runs its own type's hook), `.only("<relation>__<column>")` in the source type's `get_queryset` or the resolver's queryset (the JOIN kept, one statement), or, for an id that is exactly one column, `relay.NodeID` on it; a row loaded whole holds every column it reads. The same append serves a root page, a joined row (`django_strawberry_framework/optimizer/walker.py::_plan_select_relation` walks the child under its prefix) and a prefetched child. Strawberry resolves Relay `id` via its own `Node.resolve_id`, `getattr(root, id_attr)`, so the only way that path produces no extra query is if the optimizer kept that column in `only()`.
- **Connector-column preservation.** Existing connector-column behavior (`docs/GLOSSARY.md #"Connector columns required for"`) for `select_related`, reverse FK, FK/OneToOne, and M2M attachment paths is unchanged: the id-column append adds a column and removes none.
- **[FK-id elision][glossary-fk-id-elision] scoping.** FK-id elision (`django_strawberry_framework/types/resolvers.py::_build_fk_id_stub`, `django_strawberry_framework/optimizer/field_meta.py::FieldMeta` #"fk_id_elision_eligible: bool = False") is scoped to forward relation selections. On a Relay-declared target the GlobalID selection counts as the target's primary key exactly when the GlobalID reads it: `django_strawberry_framework/optimizer/walker.py::_selected_scalar_names` counts every selection as the column it reads, the GlobalID as the column of the model field `django_strawberry_framework/optimizer/walker.py::_relay_id_field` names (the one the id-column projection above loads), so a one-to-one key compares as `patron_id`, also where an annotation publishes that column. A field with permission classes or extensions keeps the join: they are handed the row, and the stub carries only the key. So does a relation whose row goes to code whatever is selected of it (`django_strawberry_framework/types/definition.py::DjangoTypeDefinition.relation_hands_out_row`): an extension on its own field, the declared `is_type_of` of a `DjangoType` that can take the row, or the `resolve_type` of an interface it is published as. The target is the type the relation is published as, whatever the related model's primary type reads its ids from (`spec-018-meta_primary-0_0_6.md` Decision 9). Whether `Meta.fields` lists the key and what the key is named do not matter: a `{ edition { id } }` child of a press run, keyed by `isbn_13`, is answered from the source row's stored key column. A one-to-one primary key the type lists is answered the same way: the relation resolver `django_strawberry_framework/types/resolvers.py::_attach_generated_resolvers` installs under the key's name builds the relation field, never the GlobalID, so for a key that is a relation `django_strawberry_framework/types/definition.py::DjangoTypeDefinition.has_custom_id_resolver_for` counts a consumer `resolve_id`, never an attribute named after the key or `resolve_<key>`; for a scalar key it counts all three. A GlobalID read from anything else (a consumer `resolve_id`, a `relay.NodeID` on a non-pk column, an id no column holds) keeps the join, and so does one whose type-name slot is consumer code handed the row (a `callable` or `custom` effective GlobalID strategy), since the stub carries only the key. The types an annotation publishes the relation as are asked too (`django_strawberry_framework/types/definition.py::DjangoTypeDefinition.publishes_off_key`): the join is kept where the row can be sent as a type over a multi-table parent of the target or a proxy of that parent, whose key is a column of its own, or as a member of a union or an interface whose id consumer code computes or whose key has permission classes or extensions, and the joined or prefetched row then loads whole, since its projection is planned from the target's type. So does a row that a one-to-one leads back to. A union listing the target's own type beside a parent's keeps the join too, and so does an interface both implement: which of them takes a row is decided per row, by a declared `is_type_of` and by the types the schema holds. Otherwise the elided stub carries the key, and the Relay resolvers (`django_strawberry_framework/types/relay.py`) encode it as they would on a loaded row.
- **No avoidable lazy loads on `resolve_id`.** The default `resolve_id` reads the id column's attribute off the row; because the optimizer kept the id column in `only()`, Django's field descriptor answers from the loaded row and no lazy load runs (on the async executor that lazy load is a synchronous query Django refuses inside the event loop). Dropping the id column from the projection silently costs a query per row.
- **Relation traversal across Relay node targets.** Declaring a relation's target `DjangoType` Relay-shaped does not change how that relation is planned. The optimizer reads target metadata from `DjangoTypeDefinition`, not from the Strawberry `__strawberry_definition__`, so suppressing the synthesized scalar primary-key annotation is invisible to it; planning for a Relay-declared target is decided by exactly the rules that decide it for any other target, the `get_queryset` → `Prefetch` downgrade included; the target's GlobalID selection follows the id-column projection and FK-id elision rules above.

Implementation note: `DjangoTypeDefinition.field_map` (`django_strawberry_framework/types/definition.py::DjangoTypeDefinition #"field_map: dict[str, FieldMeta]"`) keeps every selected Django field including the primary key, regardless of whether the Strawberry annotation was suppressed — the field map is the optimizer's source of truth for every selection but a Relay `id` read from a column, which the model names, and suppression happens later in the data flow, in `_build_annotations`.
### Decision 8: registry implications and one-type-per-model
This slice resolves a node lookup's model through the type's own `DjangoTypeDefinition`, so `_resolve_nodes_default` never consults the model-to-type map and is unambiguous whatever else is registered against the model.

Which of several types per model a GlobalID decodes to is not this slice's contract: [`Meta.primary`][glossary-metaprimary] (`spec-018-meta_primary-0_0_6.md`) selects the primary type `registry.get(model)` returns, and `spec-031-globalid_encoding-0_0_9.md` owns the payload strategies that decide whether a GlobalID names the model (decoding to the primary) or the GraphQL type. The [rationale companion][spec-015-rationale] records why this slice left the question to them.

`registry.clear()` empties the registry, runs the reset each loaded subsystem registered, and undoes the class artifacts that registered a teardown, never the rest of a finalized class; tests that need a clean lifecycle still create fresh class objects after clearing.
### Decision 9: async resolver support
The installed `resolve_*` resolvers must work in both sync and async resolver contexts because Strawberry permits either at every field, and a consumer's `DjangoType.get_queryset` may itself be sync or async. Without explicit async coverage, the Relay borrow ports only half of strawberry-django's resolver shape and forces every async consumer to re-implement the defaults.

- `_resolve_id_attr_default(cls)` and `_resolve_id_default(cls, root, *, info)` are sync. They touch no database; they read class state and `getattr`. Promoting them to async would force `await` plumbing through every Relay node serialization for no benefit.
- `_resolve_nodes_default` executes querysets and ships both paths. The executor driving the operation is read from `django_strawberry_framework/utils/execution_mode.py::async_execution`; on the async branch it returns a coroutine that awaits the visibility hook, applies the id filter, and materializes through Django's native async ORM (`async for`). Strawberry's `Node.resolve_node` awaits that coroutine for a single id. The row fetch is never wrapped in `sync_to_async`; inside the visibility boundary a custom synchronous `get_queryset` runs in such a worker, and so does the coercion of a `Manager` a hook returns.
- The seam between the two colors is the shared visibility boundary, not the resolvers: the async branch awaits `apply_type_visibility_async`, so a consumer's `async def get_queryset` is honored, and the sync branch calls `apply_type_visibility_sync`, which **rejects** a coroutine return with `SyncMisuseError` rather than letting it surface as `AttributeError: 'coroutine' object has no attribute 'filter'`. `SyncMisuseError` multiple-inherits `ConfigurationError` and `RuntimeError` so a consumer catching either base class still matches, and the unawaited coroutine is closed before the raise.
- The async branch seeds `initial_queryset(cls)` (the default manager's `all()`) on the event loop, as Django's own async ORM calls `get_queryset()` (`await Model.objects.acount()`), so a default manager whose `get_queryset` reads the database raises `SynchronousOnlyOperation` at a `node` / `nodes` refetch where the sync branch answers; that read belongs in the type's synchronous `get_queryset`, which `apply_type_visibility_async` runs in a `sync_to_async` worker.
- Optimizer cooperation is not part of this contract on either color: per Decision 3 the node defaults consult no optimizer extension. The root-gated optimizer's own async support is unaffected because these resolvers do not call into it.
- A consumer-authored `async def resolve_nodes(...)` overrides the framework default per Decision 3's stored-function identity test, exactly the same way a sync override does, and a consumer `async def resolve_node(...)` replaces Strawberry's delegating one. The override discriminator does not care about the function's awaitability.
## Internal helper surface
The Relay machinery lives in `django_strawberry_framework/types/relay.py`. Its surface is internal — none of these helpers is re-exported from the top-level package (Definition of done, the no-new-public-exports item).

```python path=null start=null
def apply_interfaces(type_cls: type, definition: DjangoTypeDefinition) -> None:
    """Inject ``definition.interfaces`` into ``type_cls.__bases__`` (Phase 2.5)."""


def implements_relay_node(type_cls: type) -> bool:
    """Return whether ``type_cls`` is a subclass of ``strawberry.relay.Node``."""


def install_relay_node_resolvers(type_cls: type) -> None:
    """Stamp the id attribute, then install the ``resolve_*`` resolvers."""


def install_is_type_of(type_cls: type) -> None:
    """Borrow strawberry-django's ``is_type_of`` virtual subclass behavior."""


def _nearer_type_accepts(row: models.Model, model: type[models.Model], info: object) -> bool:
    """Return whether a possible type over a model nearer ``row``'s class than ``model`` accepts it."""


def _check_composite_pk_for_relay_node(type_cls: type) -> None:
    """Raise ``ConfigurationError`` for a composite pk with no non-``pk`` ``NodeID`` escape."""


def _stamp_relay_id_attr(type_cls: type) -> str:
    """Resolve the Relay id attribute once, pin it on the class and return it (Phase 2.5)."""


def _resolve_id_attr_default(cls: type) -> str:
    """Default ``Node.resolve_id_attr``; reads the finalize-time stamp."""


def _resolve_nodes_default(
    cls: type,
    *,
    info: Any,
    node_ids: Any = None,
    required: bool = False,
) -> Any:
    """Default ``Node.resolve_nodes``; order-preserving and missing-aware."""
```

`info` is keyword-only on every resolver that takes it, because that is the shape Strawberry's Relay machinery calls (Decision 3). The signatures attached to the class must match Strawberry's `relay.Node` expectations as they exist at the Strawberry lower bound declared in `pyproject.toml #"strawberry-graphql>=0.328.0"`; the Django floor is `pyproject.toml #"Django>=5.2.20"`.
## Implementation plan
The slice is five steps, each naming the symbols it owns.
1. **Validation + storage**
   - `django_strawberry_framework/types/base.py::_validate_meta` calls `_validate_interfaces` for the normalization / duplicate / Strawberry-interface checks of Decision 4, including a single real interface class (`interfaces = relay.Node` or `interfaces = (relay.Node)`), string-entry rejection, and `DjangoType` self-reference rejection. The composite-pk check is **not** done here — it lives in Phase 2.5 (step 4) so a single check site catches both `Meta.interfaces = (relay.Node,)` consumers and consumers who write `class Foo(DjangoType, relay.Node)` directly.
   - `django_strawberry_framework/types/base.py::DjangoType.__init_subclass__ #"definition = DjangoTypeDefinition("` passes the normalized interfaces tuple to the `interfaces` slot at `django_strawberry_framework/types/definition.py::DjangoTypeDefinition #"interfaces: tuple[type[object], ...] = ()"`.
   No other slot on `DjangoTypeDefinition`: Decision 3 relies on Strawberry's `NodeID` annotation rather than a per-type `id_attr` Meta key, so the slot would be dead state.

2. **`is_type_of` injection**
   - `install_is_type_of` in `django_strawberry_framework/types/relay.py`, invoked from `django_strawberry_framework/types/base.py::DjangoType.__init_subclass__` for every `DjangoType` subclass (Relay or not, per Decision 6) that does not declare its own `is_type_of`. Port of `strawberry_django/type.py::_process_type #"is_type_of"`, with the nearest-model rule of Decision 6 at interface and union positions (`_nearer_type_accepts`).

3. **Primary-key annotation suppression**
   - `django_strawberry_framework/types/base.py::_build_annotations`: when the class is Relay-shaped per Decision 2's predicate, the synthesized annotation of the non-relation column holding the row's primary key is dropped from the synthesized annotations dict. The selected-field list itself is unchanged so `FieldMeta` and the optimizer still see the pk as a connector column (Decision 7).

4. **Interface base-class injection + Relay resolver defaults**
   - `django_strawberry_framework/types/relay.py` holds `_resolve_id_attr_default`, `_resolve_nodes_default`, `apply_interfaces`, `implements_relay_node`, `install_relay_node_resolvers`, `install_is_type_of`, `_check_composite_pk_for_relay_node`, and `_stamp_relay_id_attr` per Decision 3 and the helper surface above.
   - `_resolve_nodes_default` ships sync and async paths per Decision 9; `_resolve_id_attr_default` and `_resolve_id_default` are sync.
   - `django_strawberry_framework/types/finalizer.py::finalize_django_types` runs the Phase 2.5 step from Decision 5 between the `_attach_generated_resolvers` loop and the `strawberry.type(...)` loop, iterating `registry.iter_definitions()` the same way those loops do (`django_strawberry_framework/types/finalizer.py::finalize_django_types #"_attach_generated_resolvers"` and `django_strawberry_framework/types/finalizer.py::finalize_django_types #"strawberry.type(type_cls, name=definition.name"`). The composite-pk check fires here when `relay.Node` is in the resolved bases; it surfaces a `ConfigurationError` that names the model.
   - Optimizer/projection tests for Relay `id` verify Decision 7.

5. **Promotion + docs**
   - `"interfaces"` sits in `django_strawberry_framework/types/base.py #"ALLOWED_META_KEYS: frozenset[str]"`, not `django_strawberry_framework/types/base.py #"DEFERRED_META_KEYS: frozenset[str]"`. Promotion is the last step because a deferred key is promoted only once every behavior it enables is applied end to end (Goal 5).
   - The doc homes listed in "Doc updates".
## Edge cases and constraints
- **Composite primary keys (Django 5.2+).** A Relay-shaped type over a composite-pk model raises `ConfigurationError` at finalization unless it declares an explicit `relay.NodeID[...]` annotation on an attribute other than `pk` (`id: relay.NodeID[...]` is the spelling the error proposes), which the gate accepts (Decision 2). The error names the model and points to that annotation or to removing `relay.Node` from `Meta.interfaces`. Deterministic composite-key encoding is parked as `BACKLOG.md` `composite_pk_globalid`.
- **Models without an `AutoField`/`BigAutoField`/`SmallAutoField` primary key.** With no `relay.NodeID` annotation the stamp `_resolve_id_attr_default` reads is `"pk"`; Django resolves that to the actual primary-key attname (`UUIDField`, custom-typed pk, etc.). No special-casing is required as long as the column has a single-column pk.
- **Nullable primary keys.** Not supported by Django for normal models; out of scope.
- **Multi-table children.** A child keyed by its parent link keeps that link's relation annotation; the inherited ancestor key the links store (the `id` a child selects under `"__all__"`) carries the same value and is the suppressed column (Decision 2); a filter on it takes the child's GlobalID by the same rule (spec-027 Decision 4). An inherited key behind a parent link that is not its model's key, or a second concrete parent's, holds another value and stays a column; one named `id` is refused at class creation (Decision 2).
- **A default manager whose `get_queryset` reads the database, under the asynchronous executor.** The refetch seeds that manager on the event loop (Decision 9), so `node` / `nodes` raise `SynchronousOnlyOperation` where the sync executor answers; the read moves into the type's synchronous `get_queryset`.
- **Inherited interfaces via parent `DjangoType`.** A subclass of a Relay-declared `DjangoType` inherits `relay.Node` through `__bases__`. The validation rule in Decision 4 accepts this case as a no-op when the subclass also declares `Meta.interfaces = (relay.Node,)`.
- **Schema reload during tests.** `registry.clear()` plus fresh class definitions is the only supported reset path. An HTTP-level test that rebuilds the project's schema goes through the shared complete-reload helper `examples/fakeshop/schema_reload.py`; one that declares its own types clears the registry first (`registry.clear()`, or the `examples/fakeshop/test_query/conftest.py::private_registry` fixture) and mounts its own schema.
## Test plan
Tests are placed by the tree rules in `docs/TREE.md` and `AGENTS.md`: package-internal behavior in `tests/`, and anything reachable from a real GraphQL query in the live `examples/fakeshop/test_query/` tier. Test-tree placement is mandatory; the spec's pinning is a deliberate copy of that rule. Coverage: the slice must keep the package coverage gate at 100% (`fail_under = 100`). The refetch seed's event-loop limit (Edge cases, a default manager that reads the database) is pinned by `tests/utils/test_querysets.py::test_a_relay_refetch_or_hooked_relation_check_reads_the_default_manager_on_the_event_loop`. The multi-table child edge case is pinned by `tests/types/test_definition_order.py::test_relay_multi_table_child_drops_the_inherited_parent_key` (child and grandchild build with the interface's `id` alone, carrying the row's key) and `tests/types/test_definition_order.py::test_relay_multi_table_child_keeps_a_second_parent_key`; the refusal of a selected `id` the suppression keeps by `tests/types/test_definition_order.py::test_relay_type_refuses_an_inherited_id_that_is_not_the_row_key` (own-key child, a child behind it, a second parent's `id`, a relation primary key named `id`), and its remedies by `tests/types/test_definition_order.py::test_relay_type_excluding_a_non_key_id_builds` and `tests/types/test_definition_order.py::test_relay_type_publishes_a_non_key_id_through_a_resolver_backed_field`.
### `tests/types/test_relay_interfaces.py`
Package-internal tests, system-under-test is `django_strawberry_framework`.

Validation and lifecycle:

- `test_meta_interfaces_accepts_single_interface_class` — `interfaces = (relay.Node,)` and `interfaces = relay.Node` (the value the missing-comma spelling `(relay.Node)` evaluates to) normalize to `(relay.Node,)`, so the missing-comma case is forgiving.
- `test_meta_interfaces_rejects_non_sequence` — invalid non-sequence values, sets, and generators raise `ConfigurationError`.
- `test_meta_interfaces_rejects_string_entries` — string entries raise `ConfigurationError`.
- `test_meta_interfaces_rejects_non_interface_classes` — passing a plain class raises `ConfigurationError`.
- `test_meta_interfaces_rejects_djangotype_self_reference` — passing `DjangoType` (or another `DjangoType` subclass) raises `ConfigurationError`.
- `test_meta_interfaces_rejects_duplicates` — `(Node, Node)` raises `ConfigurationError`.
- `test_meta_interfaces_empty_tuple_treated_as_unset` — `interfaces = ()` behaves exactly as an undeclared key.
- `test_meta_interfaces_stored_on_definition` — accepted interfaces tuple is stored on `DjangoTypeDefinition.interfaces`.
- `test_class_already_inherits_relay_node_directly` — `_validate_interfaces` accepts `(relay.Node,)`, the tuple a class that already inherits `relay.Node` may still declare; `test_apply_interfaces_skips_already_present_bases` pins that base injection leaves such a class's bases unchanged.
- `test_relay_node_with_composite_pk_raises` — composite primary key combined with `relay.Node` raises `ConfigurationError` at finalization.

Relay Node behavior:

- `test_relay_node_strips_django_id_annotation` — on a Relay-shaped type the synthesized primary-key annotation is absent from the built annotation map (the Relay-supplied `id: ID!` field is owned by the interface).
- `test_non_relay_type_keeps_id_int` — control test: a `DjangoType` without `relay.Node` still produces `id: Int!`.
- `test_relay_node_injects_default_resolvers` — after finalization the type has classmethods `resolve_id_attr`, `resolve_id`, `resolve_nodes`, and its `resolve_node` is Strawberry's own.
- `test_resolve_id_attr_falls_back_to_pk` — with no `relay.NodeID[...]` annotation the default returns the literal `"pk"`, which `resolve_id` reads as the key column of the type's model.
- `test_resolve_id_reads_the_loaded_pk_without_a_query` — on a projected row the installed `resolve_id` returns the loaded pk without a query.
- `test_resolve_node_applies_get_queryset` — a custom `get_queryset` filtering `is_private=False` is applied during node lookup; a row the filter excludes returns `None`; `test_resolve_node_required_raises_for_missing` pins the `required=True` raise for an id no row matches.
- `test_resolve_nodes_accepts_generator_node_ids` — passing a one-shot generator of `[a, missing, b]` returns `[obj_a, None, obj_b]` when `required=False`.
- `test_resolve_nodes_required_raises_for_missing` — `required=True` raises the model's `DoesNotExist` for a missing id, the same exception the singular path raises through it.
- `test_resolve_node_async_context` — when invoked from an async resolver, `resolve_node` awaits `_resolve_nodes_default`'s async batch of one and returns the matching row.
- `test_resolve_nodes_async_context` — same for `_resolve_nodes_default`, including the order-preserving / missing-id behavior.
- `test_consumer_async_resolve_node_wins` — a consumer-authored `async def resolve_node(...)` survives finalization, exactly like a sync override, because the package installs no `resolve_node`.
- `test_consumer_resolve_id_attr_wins` — declaring `resolve_id_attr` on the subclass keeps the consumer version.
- `test_consumer_resolve_id_wins` — same for `resolve_id`.
- `test_relay_node_default_re_export_is_not_an_override` — a body re-exporting `relay.Node`'s defaults (`resolve_id = relay.Node.resolve_id`, stored as a bound method) declares no override: the id-resolver check reads it as Strawberry's own and the installer puts the package default on the type; `test_relay_node_resolve_id_re_export_on_a_mixin_yields_to_the_default` pins the same on a mixin.
- `test_consumer_resolve_node_wins` — same for a consumer `resolve_node` over Strawberry's delegating one.
- `test_consumer_resolve_nodes_wins` — same for `resolve_nodes`.
- `test_node_id_annotation_overrides_default_id_attr` — annotating a non-pk column as `<column>: relay.NodeID[str]` wires Relay to it without overriding any classmethod.
- `test_non_relay_interface_works` — declaring a plain `@strawberry.interface` works and skips the Relay-only injection.
- `test_is_type_of_injected_for_all_djangotypes` — a `DjangoType` that declares no Relay interface still gets its own `is_type_of`, true for its model's rows and false for another model's; `test_consumer_declared_is_type_of_is_preserved` pins that a consumer-declared one is preserved.
- `examples/fakeshop/test_query/test_library_inheritance_api.py::test_an_abstract_position_answers_the_type_nearest_the_rows_own_class` — a venue, its proxy, a desk and a kiosk (three levels of multi-table inheritance) answer as the nearest possible type at an interface, `relay.Node`, union and connection position, in both type orders, sync and async; `test_a_relation_published_as_an_interface_answers_the_nearest_type` pins a relation typed as an interface beside an object-typed field still taking the child row; `test_a_cast_picks_between_two_types_on_one_model_and_over_the_nearest` pins the cast; `test_a_nearer_type_that_declines_a_row_leaves_it_to_its_parents_type` pins a consumer-declared predicate on the nearer type; `test_a_nearer_type_the_position_cannot_return_leaves_a_row_to_its_parents_type` pins a nearer type outside the interface and one the schema does not publish; `test_an_interfaces_own_resolve_type_names_the_type_of_a_child_row` pins an interface that declares `resolve_type`.
### Schema-construction coverage (live)
Two assertions, both earned over live `/graphql/` HTTP against the `library` app per the repository's live-first placement rule:

- `examples/fakeshop/test_query/test_library_api.py::test_relay_genre_type_emits_node_interface_and_global_id_live` — introspection shows the `Node` interface on the Relay-declared `GenreType`, and its `id` renders as `ID!`.
- `examples/fakeshop/test_query/test_library_api.py::test_mixed_relay_and_non_relay_no_interface_bleed_live` — a schema mixing Relay `GenreType` and non-Relay `ShelfType` introspects cleanly: `Node` lands on the Relay type only, and the plain type's `id` is not an `ID`.
### Decision 7 projection coverage
These pin Decision 7's projection invariants:

- `examples/fakeshop/test_query/test_library_shapes_api.py::test_patron_profile_relay_id_is_built_from_the_relation_primary_key_column` — a Relay type whose pk attname is not `id` (`apps/library/models.py::PatronProfile`, keyed by its one-to-one `patron_id`) answers an id-only page in one `library_patronprofile` statement carrying `patron_id`, never reads `library_patron`, and each emitted id equals `global_id_for` over the shipped `PatronProfileType` and the patron's key.
- `examples/fakeshop/test_query/test_library_shapes_api.py::test_publisher_relay_id_reads_its_node_id_column_in_the_statement_that_loads_the_row` — `PublisherType`'s id is its `house_code` `relay.NodeID` beside a surrogate `id` that `Meta.fields` lists; the root page (alone and beside `name`), a forward key and a `<word>_<digit>` forward key under the editions list, a printing's forward key, and a forward key under a prefetched reverse key each read `house_code` in the statement that loads the publisher row, at a fixed statement count, and load `name` only where the document selects it, and every id decodes to the house code.
- `examples/fakeshop/test_query/test_library_api.py::test_async_publisher_relay_id_is_read_from_the_loaded_house_code` — the same id over `/graphql-async/`, at the root page and through a forward key, answered from one publisher statement.
- `examples/fakeshop/test_query/test_library_shapes_api.py::test_publisher_relay_id_renamed_by_the_name_converter_reads_its_node_id_column` — the project's composed `Query` under a `NameConverter` that publishes every field Strawberry declares as `id` (the `relay.Node` GlobalID among them) as `identity`, mounted with the optimizer: every position above, selecting `identity` beside `name`, reads `house_code` in each publisher statement at the same statement count, and every `identity` decodes to the house code.
- `examples/fakeshop/test_query/test_library_api.py::test_async_publisher_relay_id_renamed_by_a_name_converter_reads_the_loaded_house_code` — the same renamed schema on the async view at the root page and through a forward key: the payload carries every id and `name`, and the publisher table is read once with `house_code`, so no lazy read runs inside the event loop.
- `examples/fakeshop/test_query/test_library_shapes_api.py::test_series_relay_id_read_from_its_annotation_loads_no_further_column` — `SeriesType`'s id is an annotation its `get_queryset` adds, so the `id` selection resolves through the field map: the id-only page loads the primary key `Meta.fields` lists and the annotation, and `title` only inside it.
- `examples/fakeshop/test_query/test_globalid_filter_strategies_api.py::test_an_id_only_relation_answers_the_id_the_joined_row_answers` — an id-only forward relation into a Relay type whose type-name slot is a `callable` strategy or a `resolve_typename` override keeps its join and answers the id the joined row and the unoptimized schema answer; `examples/fakeshop/test_query/test_globalid_filter_strategies_api.py::test_the_model_strategy_elides_an_id_only_relation_in_one_statement` — a `model` target still elides in one statement that names no branch table.
- `examples/fakeshop/test_query/test_globalid_filter_strategies_api.py::test_a_column_id_code_reads_loads_per_row_unless_a_hook_projection_names_it` — a `callable` strategy, a `resolve_typename` override and a consumer `resolve_id`, each reading the branch `name` under `branch { id }`: the kept join is projected to the key, so `name` loads once per shelf and the async view answers an error; with the branch type's `get_queryset` projecting `name`, the branches load it in one statement and both views answer the unoptimized schema's ids.
- `examples/fakeshop/test_query/test_globalid_filter_strategies_api.py::test_a_source_projection_naming_the_id_column_keeps_the_join_in_one_statement` — the same three id spellings under `.only("branch__name")` in the resolver's queryset (`shelves`, a hand-written list root) or the shelf type's `get_queryset` (`shelfConnection`): one `library_shelf` statement whose join carries `name`, no `library_branch` statement, on both views, each answering the unoptimized schema's ids.
- `examples/fakeshop/test_query/test_globalid_filter_strategies_api.py::test_a_node_id_on_the_one_column_the_id_reads_is_projected_on_every_path` — a `relay.NodeID` on the branch `name` through a forward join, a hand-written list root and a connection root: one statement carrying `name` on both views.
- `examples/fakeshop/test_query/test_globalid_filter_strategies_api.py::test_a_target_hook_projection_reaches_the_connection_root_but_not_a_hand_written_root` — the branch type's `get_queryset` projecting `name` serves `branchConnection` in one statement on both views, while the hand-written `branches` root never runs it: the page and one branch statement per row on the sync view, the request failing on the async view.
- `tests/optimizer/test_walker.py::test_plan_relay_id_projects_attname_when_pk_is_relation` — a one-to-one primary key projects its `attname`, so the plan's `only_fields` carries `patron_id`.
- `tests/optimizer/test_walker.py::test_plan_relay_id_projects_the_id_column_meta_fields_does_not_name` — a `NodeID` column `Meta.fields` leaves out (beside a listed surrogate `id`, or with none) and a primary key no listed field names are each projected.
- `tests/optimizer/test_walker.py::test_plan_relay_id_of_a_reverse_key_child_projects_its_node_id_column` — a reverse-key child page of a `NodeID` type projects that column in the prefetch queryset beside the attaching key.
- `tests/optimizer/test_walker.py::test_plan_relay_id_no_column_holds_resolves_through_the_field_map` — a consumer `resolve_id` and a `NodeID` naming a model property, each with `id` outside `Meta.fields`, plan no projection.
- `examples/fakeshop/test_query/test_products_visibility_api.py::test_relay_id_and_name_selection_is_clean_under_strictness_raise_over_http` — selecting `{ categories { id name } }` on the shipped `CategoryType` completes without error under `strictness="raise"`, so Relay `id` never lazy-loads the pk.
- `examples/fakeshop/test_query/test_products_visibility_api.py::test_relay_id_only_connection_page_costs_one_query_and_emits_decodable_ids` — an id-only page costs one query and every emitted GlobalID decodes, so `resolve_id` read the loaded primary-key value.

Decision 7's relation-traversal invariant is pinned by `tests/optimizer/test_walker.py::test_plan_relay_target_relation_planning_matches_non_relay_target` (equal plans for a Relay and a non-Relay target) and live across the Relay-declared `CategoryType`, `ItemType` and `EntryType`: `examples/fakeshop/test_query/test_products_api.py::test_products_optimizer_selects_nested_forward_fk_depth_2_over_http` (depth-2 forward FK) and `examples/fakeshop/test_query/test_products_api.py::test_products_optimizer_prefetches_nested_reverse_fk_depth_2_over_http` (depth-2 reverse FK) each pin a deterministic query count for a nested traversal whose targets are Relay-declared.
### `tests/test_registry.py`
- `test_registry_clear_allows_fresh_relay_declared_type_to_finalize` — after `registry.clear()`, redefining a Relay-declared `DjangoType` and finalizing again works, and the redefined class carries `relay.Node` in its MRO.
### `examples/fakeshop/test_query/test_library_api.py`
- `test_library_relay_node_global_id_round_trips` — a Relay-declared `library` type answers a `/graphql/` query selecting `id` (`GlobalID`) and a scalar field, and the GlobalID decodes back to the expected database id.
- `test_node_refetch_reads_a_resolve_nodes_only_override_live` — `ReadingListType` overrides only `resolve_nodes` (withholding a draft list); `node(id:)` answers through that override, `null` for the draft exactly as `nodes(ids:)` does.
## Doc updates
- `docs/GLOSSARY.md` — `Meta.interfaces` and "Relay Node integration" entries: the three injected `resolve_*` methods, the id suppression behavior, and the composite-pk constraint.
- `docs/README.md` — a short Node example in the "Relay Node" subsection next to the quick start, so the simple example stays simple.
- `KANBAN.md` — the Done card `DONE-015-0.0.5`, describing the shipped scope, the borrowed patterns, and the test files.
- `CHANGELOG.md` — `[0.0.5]` `### Added`: Relay Node interface support, `Meta.interfaces` accepted for any Strawberry interface, default `resolve_id_attr` / `resolve_id` / `resolve_node` / `resolve_nodes` for Relay-declared types, automatic id suppression when `relay.Node` is declared, `is_type_of` injection for all `DjangoType`s; `### Changed`: `Meta.interfaces` promoted from `DEFERRED_META_KEYS` to `ALLOWED_META_KEYS`.
## Out of scope (owned elsewhere)
Each item below is outside this slice and owned by its own card. `docs/GLOSSARY.md` is the durable catalog for whether one has since shipped; `KANBAN.md` carries the sequencing.

- `DjangoConnectionField` and `DjangoNodeField`.
- Cascade permissions and field-level permissions ([`FieldSet`][glossary-fieldset]).
- [Connection-aware optimizer planning][glossary-connection-aware-optimizer-planning].
- `Meta.primary` / multiple types per model.
- Stable consumer override semantics for scalar fields.
- Deferred scalar conversions (`BigIntegerField`, `JSONField`, etc.).
- Stable [choice enum][glossary-choice-enum-generation] naming.
- Layered manual override-test policy.
- Migration and adoption guides.
- Composite-primary-key Relay node encoding (`BACKLOG.md` `composite_pk_globalid`).
## Definition of done
The slice is complete when all of the following are true:

1. `"interfaces"` is in `ALLOWED_META_KEYS` (`django_strawberry_framework/types/base.py #"ALLOWED_META_KEYS: frozenset[str]"`), validated by `_validate_meta` per Decision 4, and stored on the `DjangoTypeDefinition.interfaces` slot at `django_strawberry_framework/types/definition.py::DjangoTypeDefinition #"interfaces: tuple[type[object], ...] = ()"`. The slice adds no other field to `DjangoTypeDefinition`.
2. `finalize_django_types()` (`django_strawberry_framework/types/finalizer.py::finalize_django_types`) injects declared interfaces into `cls.__bases__` and runs the `relay.Node` resolver injection (Decision 3) before the `strawberry.type(cls, ...)` Phase 3 loop. A type that omits `Meta.interfaces` takes no base-injection step, and takes the Relay steps only when `relay.Node` is already in its MRO (Decision 5).
3. Declaring `interfaces = (relay.Node,)` produces a working Relay-Node GraphQL type with `id: ID!`, the three injected `resolve_*` methods (Strawberry's own `resolve_node` delegating to the injected `resolve_nodes`), the `is_type_of` virtual subclass behavior (the type nearest the row's class at an interface or union position), and consumer override support per Decision 6. The single-interface forms `interfaces = relay.Node` and `interfaces = (relay.Node)` normalize to the same stored tuple.
4. A Relay-shaped type over a composite-pk model raises `ConfigurationError` at finalization with a message that names the model and proposes a remediation path, unless the type declares an explicit `relay.NodeID[...]` annotation on an attribute other than `pk` (the message proposes the `id: relay.NodeID[...]` spelling), which the gate honors (Decision 2).
5. Optimizer invariants in Decision 7 hold: `only()` includes the id column when the Relay GlobalID is selected, under whatever name the schema's `NameConverter` publishes for it, `resolve_id` does not trigger an avoidable lazy load, and a target type's Relay declaration does not change how relations to it are planned.
6. Tests in `tests/types/test_relay_interfaces.py`, plus the rows in `tests/types/test_definition_order.py`, `tests/optimizer/test_walker.py`, `tests/test_registry.py`, `tests/utils/test_querysets.py`, `examples/fakeshop/test_query/test_library_api.py`, `examples/fakeshop/test_query/test_library_shapes_api.py`, `examples/fakeshop/test_query/test_globalid_filter_strategies_api.py`, `examples/fakeshop/test_query/test_products_visibility_api.py`, and `examples/fakeshop/test_query/test_products_api.py` listed in the Test plan all pass.
7. Package coverage stays at 100% (`pyproject.toml [tool.coverage.report] fail_under = 100`).
8. `docs/GLOSSARY.md`, `docs/README.md`, `KANBAN.md`, and `CHANGELOG.md` carry the shipped state per the "Doc updates" section.
9. `KANBAN.md` carries this work as the Done card `DONE-015-0.0.5` describing the shipped scope.
10. No new public exports. Every Relay helper stays internal to `django_strawberry_framework/types/relay.py`; nothing it defines appears in `django_strawberry_framework/__init__.py #"__all__ = ("`, beside [`OptimizerHint`][glossary-optimizerhint], [`finalize_django_types`][glossary-finalize-django-types] and the rest of the root surface. The slice changes what `Meta.interfaces` enables, not the import surface.
11. `_resolve_nodes_default`, and `resolve_node` through it, work in both sync and async resolver contexts per Decision 9, the async path seeding the default manager on the event loop. A consumer-authored `async def resolve_node(...)` is preserved by the override contract.

<!-- LINK DEFINITIONS -->

<!-- Root -->

<!-- docs/ -->
[glossary-apply-cascade-permissions]: ../GLOSSARY.md#apply_cascade_permissions
[glossary-choice-enum-generation]: ../GLOSSARY.md#choice-enum-generation
[glossary-configurationerror]: ../GLOSSARY.md#configurationerror
[glossary-connection-aware-optimizer-planning]: ../GLOSSARY.md#connection-aware-optimizer-planning
[glossary-djangoconnectionfield]: ../GLOSSARY.md#djangoconnectionfield
[glossary-djangonodefield]: ../GLOSSARY.md#djangonodefield
[glossary-djangooptimizerextension]: ../GLOSSARY.md#djangooptimizerextension
[glossary-djangotype]: ../GLOSSARY.md#djangotype
[glossary-fieldset]: ../GLOSSARY.md#fieldset
[glossary-finalize-django-types]: ../GLOSSARY.md#finalize_django_types
[glossary-fk-id-elision]: ../GLOSSARY.md#fk-id-elision
[glossary-metafields]: ../GLOSSARY.md#metafields
[glossary-metainterfaces]: ../GLOSSARY.md#metainterfaces
[glossary-metaoptimizer-hints]: ../GLOSSARY.md#metaoptimizer_hints
[glossary-metaprimary]: ../GLOSSARY.md#metaprimary
[glossary-only-projection]: ../GLOSSARY.md#only-projection
[glossary-optimizerhint]: ../GLOSSARY.md#optimizerhint
[glossary-public-exports]: ../GLOSSARY.md#public-exports
[glossary-relay-node-integration]: ../GLOSSARY.md#relay-node-integration

<!-- docs/SPECS/ -->
[spec-015-rationale]: appx/spec-015-relay_interfaces-0_0_5-rationale.md

<!-- docs/builder/ -->

<!-- django_strawberry_framework/ -->

<!-- tests/ -->

<!-- examples/ -->

<!-- scripts/ -->

<!-- .venv/ -->

<!-- External -->

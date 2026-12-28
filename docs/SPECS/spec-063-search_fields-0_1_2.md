# Spec: `Meta.search_fields` — declarative OR'd search on connection fields

Planned for `0.1.2` (card `TODO-BETA-063-0.1.2`); **`TODO-BETA-064-0.1.2`
(Postgres full-text search filter primitives) lands last on this patch line and
depends on this card, so the `0.1.2` version bump belongs to the joint cut
and this spec defers every release-state artifact to it**
([Decision 10](#decision-10--joint-cut-at-012--release-state-defers-to-card-064)).
The Strawberry analogue of `django-graphene-filters`' `Meta.search_fields`:
a `DjangoType` declares a tuple of model-field paths
(`search_fields = ("name", "description", "galaxy__name")`), and every
connection field serving that type gains a single nullable `search: String`
argument. A non-empty input fans out across every declared path as one OR'd
`icontains` predicate joined into the queryset by intersection — after
visibility, alongside `filter:`, before `orderBy:`
([Decision 6](#decision-6--pipeline-position-visibility--filter--search--orderby)).
A relation path never runs in the root's join context: it runs as the
related-branch chain it spells, on the restriction every declared
[`RelatedFilter`][glossary-relatedfilter] branch and the model-relation hops of every walked flat
filter leaf already use — the terminal `icontains` matched against the
deepest hop's visible rows, then each hop folded outward as one
correlated `EXISTS` over the rows that hop's target type lets the request
see (`optimizer/predicates.py::related_rows_exist`) — so it is
row-preserving with no search-driven `.distinct()`
([Decision 7](#decision-7--row-preserving-to-many-compilation-no-search-driven-distinct)),
and a related row the hop target type's `get_queryset` hides, or a
declared `RelatedFilter(queryset=...)` excludes, behaves exactly like no
related row: it never makes a root match
([Decision 12](#decision-12--visibility-aware-relational-search)) — and
search honors the declaring type's existing FilterSet permission gates
([Decision 13](#decision-13--search-honors-filterset-permission-gates)).
`DONE-027-0.0.8` Filtering and `DONE-030-0.0.9` `DjangoConnectionField`
have shipped; `TODO-BETA-060-0.1.1` (graph substrate, [`spec-060`][spec-060])
has not, and it lands first: this card's path planning is built on its
`GraphPathPlan` / `GraphPathPlanSet`. The other landing seams
already exist in the tree: `filters/inputs.py::LOOKUP_PREFIXES`
(the upstream prefix map of spec-027 Decision 2, which no consumer
surface reads) and the
`connection.py::_connection_arguments` docstring's "The ``search:`` argument
is NOT generated" reservation.

Status: **PLANNED — no slice built yet.**
Five slices: Slice 1 (**`filters/search.py` core** — the runtime search
compiler, the strict path-plan builder, the shared active-search predicate,
unit tests), Slice 2 (**Meta surface** — declaration-time shape validation,
the `DjangoTypeDefinition.search_fields` slot, phase-2.5 frozen search path
plan, `DEFERRED_META_KEYS` promotion), Slice 3 (**connection wiring** — the
synthesized `search:` argument, the sync/async pipeline steps,
row-preserving to-many compilation, visibility/permission composition,
guards), Slice 4 (**live fakeshop activation + composability tests** —
products forward paths, the library to-many surface, the Category
permission-gate proof), Slice 5 (**card-local docs + card wrap — version
and release marketing deferred, GLOSSARY moves to a precise intermediate
status**).

This card consumes machinery already on `main`: the structured
path-classification walker plus lookup validator in `utils/relations.py`
(`classify_path`, `_walk_lookup_expr`), and the visible-row
restriction every declared branch and every walked flat filter leaf's
model-relation hops run through — `utils/permissions.py::walk_declared_relation_path` (the
declared hops a path walks), `filters/sets.py::FilterSet._branch_visibility_seed`
(each declared hop's target type and base rows), and
`optimizer/predicates.py::related_rows_exist` (the correlated `EXISTS`
over a hop's visible rows, reached through `filters/sets.py::_reaches_related`
and `filters/sets.py::_admitted_rows`). Search wires the `search:`
surface onto that restriction; it designs neither a compilation strategy
nor a visibility mechanism of its own.

That groundwork is **this spec's pre-card slice ("Slice 0")**, shipped;
its standing contract is the paragraph "Row-preserving to-many predicates (Part 1)" of the
glossary's [`FilterSet`][glossary-filterset] entry, and spec-027 Decision 8 for walked
declared hops. That paragraph, the `docs/TREE.md` rows and the
`examples/fakeshop/test_query/README.md` Part 1 coverage descriptions are in place; **this
card owns the remaining `KANBAN.md` fold-in** for the `FilterSet` multiset-contract change and
the `optimizer/predicates.py` module. The groundwork ships no release-state artifacts of its
own.

Permission caveat: [`AGENTS.md`][agents] prohibits `CHANGELOG.md` edits
without explicit permission. This card does not touch `CHANGELOG.md`; card
064's joint-cut slice must carry the maintainer's explicit grant.

---

## Key glossary references

Every project-specific symbol below is anchored in
[`docs/GLOSSARY.md`][glossary]; the companion
[`spec-063-search_fields-0_1_2-terms.csv`][search-terms]
is the audit ledger. Load-bearing entries:

- [`Meta.search_fields`][glossary-metasearch_fields] — the surface this card
  implements (card 064's joint cut owns the final shipped-release status;
  this card moves the entry to a precise intermediate status,
  [Decision 10](#decision-10--joint-cut-at-012--release-state-defers-to-card-064)).
- [`DjangoConnectionField`][glossary-djangoconnectionfield] — where the
  `search:` argument surfaces.
- [`FilterSet`][glossary-filterset] /
  [`Meta.filterset_class`][glossary-metafilterset_class] — the sibling
  sidecar `search` composes with by intersection, and the owner of the
  `check_<field>_permission` gates search honors
  ([Decision 13](#decision-13--search-honors-filterset-permission-gates)).
- [`OrderSet`][glossary-orderset] /
  [`Meta.orderset_class`][glossary-metaorderset_class] — the downstream
  pipeline neighbor.
- [`get_queryset` visibility hook][glossary-get_queryset-visibility-hook] /
  [`apply_cascade_permissions`][glossary-apply_cascade_permissions] — search
  runs strictly after root visibility narrowing
  ([Decision 6](#decision-6--pipeline-position-visibility--filter--search--orderby))
  AND composes related-type visibility into every to-many hop
  ([Decision 12](#decision-12--visibility-aware-relational-search)).
- [`ConfigurationError`][glossary-configurationerror] — the raise type for
  every new declaration-time and finalize-time validation.
- [`finalize_django_types`][glossary-finalize_django_types] — phase 2.5
  hosts the frozen search path plan build.
- [Joint version cut][glossary-joint-version-cut] — why Slice 5 does NOT
  bump the version.

## Slice checklist

- [ ] **Slice 1 — `filters/search.py` core.** `apply_search_sync` /
  `apply_search_async` (the runtime queryset compilers), the internal
  `build_direct_search_q` helper, `build_search_path_plan` (the single
  strict finalize-time plan builder over the substrate's `GraphPathPlan` /
  `GraphPathPlanSet`; takes the exact owning definition), the
  named path-driven permission-plan helper in `utils/permissions.py`
  (Decision 13), the lift of the hop visible-row
  derivation off the filter-set instance (`FilterSet._hop_visible_rows` /
  `FilterSet._scoped_rows` and their async pre-pass) so search and the
  filter side share it (Decision 12), the shared `active_search` predicate (canonical home
  `utils/connections.py`, re-exported — Decision 3), the
  `SEARCH_MAX_LENGTH` cap, explicit rejection of the `LOOKUP_PREFIXES`
  vocabulary reserved to card 064, and unit tests under
  `tests/filters/test_search_fields.py`.
- [ ] **Slice 2 — Meta surface.** Declaration-time shape validation
  (including duplicate-path and padded-path rejection) in `types/base.py`,
  the `DjangoTypeDefinition.search_fields` + frozen-plan slots, phase-2.5
  `build_search_path_plan` in `types/finalizer.py` (exact-owner
  definition passed in; assigned only after path classification and the
  post-`filterset_binder` permission-dispatch plan and declared-prefix hop
  resolution all succeed — retry-safe), promote `search_fields` from
  `DEFERRED_META_KEYS` to `ALLOWED_META_KEYS`
  ([Decision 8](#decision-8--metasearch_fields-promotes-in-this-card)).
- [ ] **Slice 3 — connection wiring.** `CONNECTION_SEARCH_KWARG` in
  `utils/connections.py`, the nullable `search: String` argument in
  `connection.py::_connection_arguments`, the sync/async
  search steps in `_pipeline_sync` / `_pipeline_async` (visibility-aware
  and permission-gated), row-preserving relational compilation through
  `optimizer/predicates.py::related_rows_exist`
  ([Decision 7](#decision-7--row-preserving-to-many-compilation-no-search-driven-distinct)),
  the active-search non-queryset guard extension, and the plan cache key: a
  nested `search:` variable joins the variables that
  `optimizer/extension.py::_build_cache_key` and the repeated-key stamp in
  `optimizer/selections.py` read, by `active_search(value)` and not by whether
  it was supplied, since `""` and `"  "` plan as no search does.
- [ ] **Slice 4 — live activation + composability.** Uncomment all four
  `search_fields` declarations in `examples/fakeshop/apps/products/schema.py`,
  add the library to-many
  surface (`GenreType` `search_fields = ("name", "books__title")` over
  `allLibraryGenresConnection`) plus the reverse-FK acceptance surface
  (`LoanType.Meta.search_fields = ("note", "book__loans__patron__email")`
  over an acceptance-only `DjangoConnectionField(LoanType)` — the shared
  production reproduction fixture, Decision 7), live HTTP tests under
  `examples/fakeshop/test_query/` covering the required-live-case list in
  the Test plan (to-many row preservation, the Category permission gate,
  related-row visibility, the walked `queryset=` scope, undeclared hops,
  filter-twin parity, phrase semantics, literals, cache isolation,
  nested-connection fallback), composability tests (`search` + `filter:`,
  `search` + visibility, `search` + `totalCount`, `search` + keyset
  cursors, `search` + selected relations, `search` + a consumer
  `.only()` / `.defer()` queryset), and the non-gating PostgreSQL
  plan-evidence artifact.
- [ ] **Slice 5 — card-local docs + card wrap.** Regenerate `docs/TREE.md`
  for the new module, update
  `examples/fakeshop/test_query/README.md`'s suite descriptions for the
  new live search coverage, update the glossary DB so
  [`Meta.search_fields`][glossary-metasearch_fields] reads "implemented on
  `main`; release pending the joint `0.1.2` cut" and regenerate
  `docs/GLOSSARY.md`, **audit the three Slice-0 fold-in obligations named
  in the opener** (below), flip card 063 + regenerate the board. Leave
  README/docs README shipped-surface wording, GOAL/TODAY release status,
  `CHANGELOG.md`, and the version triplet untouched — all are owned by the
  `TODO-BETA-064-0.1.2` joint cut
  ([Decision 10](#decision-10--joint-cut-at-012--release-state-defers-to-card-064)).

## Problem statement

`Meta.search_fields` is one of the five `django-graphene-filters` Layer-3
Meta keys [`GOAL.md`][goal] names alongside `filterset_class` /
`orderset_class` / `aggregate_class` / `fields_class`; without it the
package cannot claim full DGF parity at `1.0.0`. Today the key sits in
`types/base.py::DEFERRED_META_KEYS` and is rejected at declaration time
with a typed [`ConfigurationError`][glossary-configurationerror], so the
[`GOAL.md`][goal] astronomy cookbook's
`search_fields = ("name", "description", "galaxy__name", "galaxy__description")`
declaration — flat names AND relation-traversal paths in one tuple —
cannot be written. The fakeshop products schema stages four commented
`search_fields` tuples that this card's Slice 4 activates (card
`TODO-BETA-069-0.1.5`, the `node` / `nodes` entry points plus
`totalCount`, does not gate them). The consumer-facing promise is small and sharp: one
declarative tuple, one generated `search: String` argument, OR'd
case-insensitive containment across every declared path, composed with
every other read-side layer without leaking rows — root or related — the
viewer cannot see.

## Current state

- `types/base.py::DEFERRED_META_KEYS` contains
  `{"aggregate_class", "fields_class", "search_fields"}`; declaring
  `Meta.search_fields` today raises the reserved-key
  [`ConfigurationError`][glossary-configurationerror]
  (`exceptions.py` names `search_fields` in its reserved-key docstring).
- `filters/inputs.py::LOOKUP_PREFIXES` (`^` → `istartswith`, `=` → `iexact`,
  `@` → `search`, `$` → `iregex`)
  is the upstream prefix map (spec-027 Decision 2). No consumer surface
  reads it, and its comment says the planned `Meta.search_fields` rejects
  these prefixes. Card 063 is basic OR'd `icontains`; card 064 owns the
  shortcut parity decision and its Postgres guard.
- `filters/sets.py::FilterSet.get_filters` carries a
  `TODO(spec-063 Slice 1)` removal reminder. Slice 1 deletes the reminder
  when the dedicated compiler lands
  ([Decision 1](#decision-1--search-support-lives-in-filterssearchpy-not-inside-filterset)).
- `connection.py::_connection_arguments` generates the `filter:` / `orderBy:`
  field arguments from the type's declared sidecars and explicitly
  documents "The ``search:`` argument is NOT generated".
  `_pipeline_sync` / `_pipeline_async` run visibility → filter → orderBy →
  deterministic total order + optimizer plan (`_finalize_queryset` on the
  sync path; `_ordered_for_window` plus
  `apply_connection_optimization_async` on the async one).
- `utils/connections.py` pins `CONNECTION_FILTER_KWARG = "filter"` /
  `CONNECTION_ORDER_KWARG = "order_by"`, the Python names both the resolver's
  kwargs and the planner's `python_arguments` key by. The guard chain names
  each sidecar explicitly: `connection_sidecar_inputs_from_kwargs` reads
  exactly those two kwargs, and `has_connection_sidecar_input` takes two
  params (`filter_input`, `order_by_input`) tested with
  `is_supplied` (not `None`, not `UNSET`). A naive third `is_supplied`
  slot would classify whitespace-only search as an active sidecar — the
  presence predicate for search must be the shared `active_search` gate
  ([Decision 11](#decision-11--input-hygiene-strip-check-no-op-a-documented-length-cap-literals-stay-literal)).
- `utils/relations.py::path_traverses_to_many` answers "does this
  `__`-separated path cross a to-many hop" from model metadata with a
  cache; filter generation and order resolution share it. Beside it,
  `utils/relations.py::classify_path` is the structured
  path-classification walker (hops + terminal + first-many index), with
  the separate `utils/relations.py::_walk_lookup_expr` lookup
  validator. Card 060's `GraphPathPlan` wraps both, and this card's frozen
  search path plan is built from it — the walker is the ONLY path-acceptance oracle
  ([Decision 2](#decision-2--declaration-time-shape-validation-finalize-time-path-validation)).
- `optimizer/predicates.py` owns the row-preserving predicate compiler:
  correlated `EXISTS` branches rooted at the outer model's `_base_manager`
  on the queryset's own database alias, by whose `Exists`
  `filters/sets.py::FilterSet._apply_flat_leaves` filters the outer queryset
  directly, with no annotation and no `.distinct()`. Beside it,
  `optimizer/predicates.py::related_rows_exist` is the target-side
  sibling: a correlated `EXISTS` built from a given related queryset and
  correlated on each link's own columns (one nested `EXISTS` per
  link; an ancestor's key is read as `pk` only where it is the outer
  row's own key, `utils/relations.py::holds_row_primary_key`),
  through which every declared `RelatedFilter` branch restricts its
  parent. Search's relational arms compile through it, not through the
  outer-rooted primitive
  ([Decision 7](#decision-7--row-preserving-to-many-compilation-no-search-driven-distinct)).
- `filters/sets.py` already owns the related-visibility restriction and
  permission machinery this card composes with. A nested branch runs its
  target type's `get_queryset` through
  `FilterSet._derive_related_visibility_querysets_sync` / `_async` and
  restricts its parent through `related_rows_exist`. A flat leaf whose
  path walks a declared `RelatedFilter` or crosses a relation whose model a
  type scopes (`filters/sets.py::FilterSet._flat_leaf_walk`, over
  `utils/permissions.py::walk_declared_relation_path` with
  `undeclared=True`: one `utils/permissions.py::DeclaredHop` per declared
  branch, then one `utils/permissions.py::UndeclaredHop` per relation segment
  `utils/relations.py::leading_relation_hops` reads past them, typed by
  `utils/querysets.py::relation_target_type`) answers as Django's ORM
  would if the rows each hop's target type hides did not exist
  (`filters/sets.py::FilterSet._apply_relation_leaf`): each hop's visible
  rows (`filters/sets.py::FilterSet._hop_visible_rows`: a declared hop's
  type resolved by `filters/sets.py::FilterSet._branch_visibility_seed`
  and keyed `(id(declaration), alias)`, an undeclared hop's scope type
  keyed `(type, alias)` by `filters/sets.py::FilterSet._scoped_rows`, an
  unscoped one every row; pre-awaited under `apply_async`), the terminal
  over the last hop's rows, and each hop folded outward with
  `filters/sets.py::FilterSet._reaches_hop` (a declared hop's explicit
  `queryset=` admitted and its intermediate models' visible rows passed
  as `via=`, then the correlated `EXISTS`). The
  `_run_permission_checks` `FilterSet` inherits from
  `sets_mixins.py::ActiveInputPermissionMixin` fires
  `check_<field>_permission` gates for active input fields through the
  shared `utils/permissions.py` helpers (single-sited with the order
  side).
- `types/definition.py::DjangoTypeDefinition` carries `filterset_class` /
  `orderset_class` / `fields_class` slots; there is **no** `search_fields`
  slot yet.
- `examples/fakeshop/apps/products/schema.py` carries four commented-out
  `search_fields` declarations (Category, Item, Property, Entry) gated on
  this card. **All four are local or forward-FK paths — none crosses a
  to-many relation**, so they cannot by themselves earn live coverage of
  the card's defining row-preserving behavior; Slice 4 adds the library
  to-many surface for that.
- `examples/fakeshop/apps/products/filters.py::CategoryFilter.check_name_permission`
  restricts filtering by `Category.name` to staff. Search over a declared
  `name` path must honor that gate, or an anonymous caller could probe
  category names through `search:` that `filter: {name: ...}` denies
  ([Decision 13](#decision-13--search-honors-filterset-permission-gates)).
- Upstream (`~/projects/django-graphene-filters`):
  `object_type.py` accepts `search_fields` in Meta;
  `django_graphene_filters/connection_field.py::search_args` adds the `search` argument when the
  node type declares the tuple and threads it to the filterset;
  `django_graphene_filters/filterset.py::build_search_conditions` whitespace-splits the input,
  ORs each term across `construct_search(field)` lookups, ANDs the terms,
  and `django_graphene_filters/filterset.py::get_filter_fields` ALSO injects a `search` key into
  the advanced filter input type.

## Goals

1. `Meta.search_fields = (<path>, ...)` on a
   [`DjangoType`][glossary-djangotype] — tuple or list of `str`, flat field
   names and `__`-relation paths accepted identically, validated at
   declaration (shape, duplicates, padding) and finalize (strict path
   classification + `icontains` terminal validation).
2. A single nullable `search: String` argument on every
   [`DjangoConnectionField`][glossary-djangoconnectionfield] serving a
   declaring type. Absent from SDL when the type does not declare the key.
3. Active input (non-`None`, non-whitespace, within the documented length
   cap) → one search expression OR-ing `<path>__icontains=<input>` across
   every declared path, `.filter()`-joined into the queryset. Inactive
   input → the same queryset object back (no-op).
4. Composition by intersection with `filter:`; strictly post-visibility at
   the root AND visibility-aware at every relation hop, to-one and
   to-many alike, so hidden rows — root or related — cannot be discovered
   by probing field values: a related row the hop target type's
   `get_queryset` hides, or a walked `RelatedFilter(queryset=...)`
   excludes, behaves exactly like no related row
   ([Decision 12](#decision-12--visibility-aware-relational-search)).
5. Search honors the declaring type's FilterSet `check_<field>_permission`
   gates: active search fires every applicable gate, and `Meta.search_fields`
   is the grant for paths with no corresponding gate
   ([Decision 13](#decision-13--search-honors-filterset-permission-gates)).
6. Correct row cardinality, row-preserving: every declared relation path
   compiles as its branch chain's correlated `EXISTS` OR'd with the
   direct-path predicates — one root model row stays one SQL row, and
   search adds no `.distinct()` and no outer fan-out (on a plain root
   queryset, `totalCount` stays a flat `COUNT(*)`).
7. Promotion of `search_fields` out of `DEFERRED_META_KEYS` — the pipeline
   applies the key end-to-end in this card.

## Non-goals

- **Ranked / weighted / similarity full-text search and search-field shortcut
  prefixes.** Those are
  `TODO-BETA-064-0.1.2` (Postgres `SearchQueryFilter` / `SearchRankFilter`
  / `TrigramFilter` primitives plus the `^` / `=` / `@` / `$` parity
  watch-item), explicitly distinct from this card's basic OR'd `icontains`
  surface and gated on it.
- **A `search` key inside the `filter:` input type.** Upstream injects one
  (`django_graphene_filters/filterset.py::get_filter_fields`); rejected here
  ([Decision 9](#decision-9--no-search-key-inside-the-filter-input-type)).
- **`search:` on [`DjangoListField`][glossary-djangolistfield] or the Relay
  node fields.** The card scopes the argument to connection fields; the
  list-field question is tracked in Risks.
- **Whitespace term-splitting (multi-term AND semantics).** Upstream ANDs
  whitespace-split terms; the card pins whole-input phrase semantics
  ([Decision 4](#decision-4--whole-input-phrase-semantics-one-q-object-no-term-splitting)).
- **Schema-shape changes.** [`Meta.fields`][glossary-metafields] /
  [`Meta.exclude`][glossary-metaexclude] stay the only source of the
  surfaced field set; `search_fields` never adds output fields.
- **A search-specific permission hook** (`check_search_permission` or
  per-path variants). Search reuses the existing FilterSet gate family
  ([Decision 13](#decision-13--search-honors-filterset-permission-gates));
  a dedicated hook would be a second permission truth for the same fields
  and no card owns one.
- **Per-connection or request-time search-scope variation.** DRF's
  `SearchFilter.get_search_fields(view, request)` lets each view action
  expose a different field list; this card deliberately does not
  translate that dynamism —
  [Decision 14](#decision-14--search-scope-is-type-definition-wide-and-immutable)
  pins the declared tuple as immutable, type-definition-wide metadata.

## Borrowing posture

[Single-upstream parity][glossary-single-upstream-parity] surface: the only
upstream shipping this shape is `django-graphene-filters` (verified in
`object_type.py`, `connection_field.py`, `filterset.py`, and the cookbook's
`recipes/schema.py`), and the consumer-facing contract —
[Cookbook parity][glossary-cookbook-parity] — is that an unprefixed
graphene-era `search_fields` tuple carries over verbatim when the import line
changes. Prefix-bearing declarations belong to card 064.
Element classification:

- **Borrowed verbatim**: the Meta key name and tuple-of-paths shape; the
  single nullable `search: String` argument name and type; `icontains` as
  the sole lookup; the Django `__` spelling of relation paths (their
  compilation is diverged, below).
- **Engine-adapted**: argument generation moves from graphene's
  `Field.args` property merge to this package's field argument table
  (`connection.py::_connection_arguments`, spec-030 Decision 6: the
  argument table IS the SDL contract); application moves from the
  filterset's `qs` property to dedicated sync/async pipeline steps
  ([Decision 1](#decision-1--search-support-lives-in-filterssearchpy-not-inside-filterset)),
  because this package's `FilterSet.apply_sync` / `apply_async` entry
  points are transactional form surfaces, not a form `qs` property —
  search shares their visibility and permission machinery through the
  single-sited helpers, not by riding their form pipeline.
- **Deliberately diverged**: no whitespace term-splitting
  ([Decision 4](#decision-4--whole-input-phrase-semantics-one-q-object-no-term-splitting));
  no request/action-dependent search scope — the declared tuple is
  immutable type-definition metadata, where DRF's `SearchFilter` offers
  `get_search_fields(view, request)` dynamism
  ([Decision 14](#decision-14--search-scope-is-type-definition-wide-and-immutable));
  no `search` key duplicated into the filter input type
  ([Decision 9](#decision-9--no-search-key-inside-the-filter-input-type));
  no `.distinct()` at all — upstream applies a blanket one after filtering
  and ordering unless the ordering used `DISTINCT ON`, this package compiles every relation path as its branch
  chain's correlated `EXISTS` so the fan-out never exists
  ([Decision 7](#decision-7--row-preserving-to-many-compilation-no-search-driven-distinct));
  relational search is visibility-aware and permission-gated — upstream
  traverses raw relations in the root's join
  ([Decision 12](#decision-12--visibility-aware-relational-search),
  [Decision 13](#decision-13--search-honors-filterset-permission-gates));
  a documented input length cap with a typed error
  ([Decision 11](#decision-11--input-hygiene-strip-check-no-op-a-documented-length-cap-literals-stay-literal));
  typo'd paths fail loudly at finalize with
  [`ConfigurationError`][glossary-configurationerror] instead of upstream's
  silent runtime `FieldError`; shortcut-prefixed declarations fail loudly
  until card 064 resolves their parity and backend-safety contract.

## User-facing API

The [`GOAL.md`][goal] astronomy cookbook shape, without its
`aggregate_class` and `fields_class` lines:

```python
class CelestialBodyNode(DjangoType):
    class Meta:
        model = models.CelestialBody
        fields = "__all__"
        interfaces = (relay.Node,)
        filterset_class = filters.CelestialBodyFilter
        orderset_class = orders.CelestialBodyOrder
        search_fields = ("name", "description", "galaxy__name", "galaxy__description")
```

Generated SDL delta on every connection field serving the type:

```graphql
celestialBodies(
  filter: CelestialBodyFilterInputType
  orderBy: [CelestialBodyOrderInputType!]
  # new — present only when Meta.search_fields is declared
  search: String
  before: String
  after: String
  first: Int
  last: Int
): CelestialBodyNodeConnection!
```

Semantics:

- `search: null` or omitted → no effect.
- `search: "   "` (whitespace-only) → no effect (stripped check).
- `search: "red dwarf"` → `Q(name__icontains="red dwarf") |
  Q(description__icontains="red dwarf") | Q(<galaxy arm>)` applied in one
  `.filter(...)` — the whole input as one phrase. The galaxy arm is the
  branch chain `galaxy__name` / `galaxy__description` spell: `EXISTS` a
  galaxy row the galaxy type's `get_queryset` shows (within a walked
  `RelatedFilter(queryset=...)`) whose `name` or `description` contains
  the phrase and which the body's `galaxy` link reaches. A relation path
  is never a raw `Q(galaxy__name__icontains=...)` traversal of the root's
  join.
- A body whose only matching related row is hidden from the viewer (or
  outside the walked branch's `queryset=`) does not match: the hidden row
  behaves exactly like no row
  ([Decision 12](#decision-12--visibility-aware-relational-search)).
- Input longer than `SEARCH_MAX_LENGTH` (256 characters) → typed GraphQL
  error naming the cap ([Decision 11](#decision-11--input-hygiene-strip-check-no-op-a-documented-length-cap-literals-stay-literal)).
- A declared path gated by a FilterSet `check_<field>_permission` method →
  the gate fires for every active search; a denied viewer gets the gate's
  own loud error, exactly as the equivalent `filter:` input would produce
  ([Decision 13](#decision-13--search-honors-filterset-permission-gates)).
- `search_fields = ("=code",)` (or any leading `^` / `@` / `$`) raises
  [`ConfigurationError`][glossary-configurationerror] at declaration time;
  card 064 owns those shortcuts and the non-Postgres behavior of `@`.
- `search_fields = ("name", "name")` (duplicates) or `(" name",)`
  (padding) raise at declaration time
  ([Decision 2](#decision-2--declaration-time-shape-validation-finalize-time-path-validation)).
- `filter:` and `search:` in the same query intersect — the result matches
  every filter predicate AND the search OR-clause.

## Architectural decisions

### Decision 1 — Search support lives in `filters/search.py`, not inside `FilterSet`

A new sibling module `django_strawberry_framework/filters/search.py` owns
the runtime and validation surface: `apply_search_sync(queryset,
path_plan, value, info)` / `apply_search_async(...)` (the runtime queryset
compilers, [Decision 6](#decision-6--pipeline-position-visibility--filter--search--orderby)
explains the color split), the internal `build_direct_search_q(paths,
value)` helper, and `build_search_path_plan(definition, paths)`
(finalize-time strict plan construction). The plan builder takes the
exact owning `DjangoTypeDefinition`, never a bare `(type_name, model)`
pair — a type name is diagnostic text, not an identity-safe visibility
target, and the plan must record the exact owner for root-model re-entry
hops ([Decision 12](#decision-12--visibility-aware-relational-search)). The `search:` argument itself is
synthesized in `connection.py::_connection_arguments`
([Decision 3](#decision-3--the-argument-is-synthesized-nullable-and-gated-on-the-declaration)),
and search does not run through [`FilterSet`][glossary-filterset]: it needs no input
type and no form validation, and a type with no `filterset_class` at all
must still get a working `search:` argument. Search DOES need related
visibility and permission composition
([Decision 12](#decision-12--visibility-aware-relational-search),
[Decision 13](#decision-13--search-honors-filterset-permission-gates)) —
it takes both from the same single-sited helpers the FilterSet consumes
(the visible-row restriction behind
`filters/sets.py::FilterSet._apply_relation_leaf`,
`utils/querysets.py::apply_type_visibility_sync` / `_async`,
`utils/permissions.py`), not by routing through `FilterSet.apply_sync`'s
transactional form machinery, which would couple search to the presence
and shape of a filterset.

**`apply_search_*` is the complete runtime contract** — it receives the
current queryset, the frozen path plan, and the raw input, and returns a
queryset. It returns the original queryset **by identity** for inactive
input, builds direct `Q` branches via `build_direct_search_q`, builds each
relational arm's correlated `EXISTS` through the visible-row restriction
([Decision 12](#decision-12--visibility-aware-relational-search)),
applies the final OR once, and contains no Strawberry or connection logic.
A `Q`-only signature (`build_search_q(search_fields, value)`) is rejected
as the public contract: it cannot carry the queryset, database alias, and
`info` the per-hop visible-row derivation needs, and if it emitted raw
`Q(genres__name__icontains=v)` traversals it would reintroduce both the
outer fan-out the card removes and the hidden-row match Decision 12
forbids.
`build_direct_search_q` survives only as the internal direct-branch
helper and must never be presented as the search compiler.

Alternatives rejected:

- **Translate `LOOKUP_PREFIXES` prefixes inside `FilterSet.get_filters`**
  would read prefixed *filter names*. A type with `Meta.search_fields`
  needs a working `search:` argument even when it has no `filterset_class`.
  Slice 1 deletes the `filters/sets.py` TODO reminder.
- **A `SearchSet` sidecar class** mirroring `FilterSet` / `OrderSet`:
  over-engineering for a tuple of strings. There is no per-field
  declaration body, no input type, no inheritance story worth a class.
  Upstream agrees — `search_fields` is a bare Meta tuple there too.

### Decision 2 — Declaration-time shape validation, finalize-time path validation

`types/base.py` validates shape when the class body executes: the value
must be a tuple or list of non-empty `str`, an **empty tuple raises**
— declaring the key with zero paths is a misconfiguration, not a no-op
(the silent-degradation posture this package consistently rejects) — an
**exact duplicate path raises** (redundant predicates/aliases/parameters
are a declaration bug, not something to silently deduplicate), and a path
with **leading or trailing whitespace raises** with an immediate
corrective message (a padded model path must never be silently stripped
or allowed to fail later with a less useful resolution error). A
declaration beginning with any key in
`filters/inputs.py::LOOKUP_PREFIXES` raises at declaration time with a
message that assigns shortcut support to card 064; it must never be
treated as a literal model-field name or escape to a backend error. The
validated tuple lands on a new `search_fields` slot of
`types/definition.py::DjangoTypeDefinition`
(`tuple[str, ...] | None = None`, normalized from list input).

Path resolution — does `galaxy__name` actually reach a searchable field —
waits for [`finalize_django_types`][glossary-finalize_django_types] phase
2.5, after `apps.populate()` has resolved lazy FK strings
([Definition-order independence][glossary-definition-order-independence]).
**There is exactly one acceptance oracle**:
`build_search_path_plan(definition, paths)` builds one
`graph/paths.py::GraphPathPlan` per unique path, which asks the strict
structured classifier in `utils/relations.py` once — classifying the model path, rejecting a relation-terminal path
(search needs a concrete field to apply `icontains` to), and validating
`icontains` against the classified terminal via
`utils/relations.py::_walk_lookup_expr`, and refusing a terminal outside the
text-backed families pinned in Edge cases (the lookup walk does not refuse
one: Django registers `icontains` on the base `Field` class, so it also
resolves on integer, UUID and JSON columns). Any failure raises
[`ConfigurationError`][glossary-configurationerror] naming the type, the
offending path, the failing segment, and the model — the typo-guard
message discipline every Meta-key gate in `types/base.py` follows. The
completed immutable plan is assigned to the definition **only after every
path succeeds AND the Decision 13 permission-dispatch plan builds** (that
subplan requires the `filterset_binder` subpass to have completed —
Decision 13 pins the ordering), keeping partial-finalization retry safe.
`django_filters.utils.get_model_field` is deliberately NOT used — a
second resolution oracle would disagree with the classifier on `pk`,
relation terminals, generic relations, transforms, and error shape, and
every declaration would be walked twice under two contracts.

Alternative rejected: **validate paths at declaration time** — breaks
string-lazy FK targets and duplicates the finalize-time app-registry
guarantee the filter converter already relies on.

### Decision 3 — The argument is synthesized, nullable, and gated on the declaration

`utils/connections.py` gains `CONNECTION_SEARCH_KWARG = "search"`.
`connection.py::_connection_arguments`
appends an optional `search: str | None = None` argument exactly when
`definition.search_fields` is non-`None` — the same
declared-sidecar-only discipline `filter:` / `orderBy:` follow (spec-030
Decision 6: the field's argument table is the SDL contract). No
declaration → no argument in SDL, matching upstream's `search_args`
property gate. The "``search:`` argument is NOT generated" docstring
sentence is replaced by the real wiring.

The non-queryset-source guard does NOT extend automatically — the guard
chain names `filter` / `order_by` explicitly (see Current state).
Covering `search:` requires real code changes in `utils/connections.py`:
thread the search input through `connection_sidecar_inputs_from_kwargs` (a
third extracted value) and `has_connection_sidecar_input` (a third
param), and add the published `search` name
(`utils/connections.py::published_page_argument_name`) to the published
filter and order names that
`connection.py::_guard_sidecar_input_against_non_queryset`'s error
message lists. **The search presence test is the shared
`active_search` predicate, NOT `is not None`** — the guard must reject a
non-queryset consumer resolver only for an ACTIVE search
(`search_input is not None and bool(search_input.strip())`), because
[Decision 11](#decision-11--input-hygiene-strip-check-no-op-a-documented-length-cap-literals-stay-literal)
pins empty/whitespace input as an unconditional no-op; a naive
`is_supplied` slot would turn `search: "  "` into an observable error.
The predicate's canonical definition CANNOT live in `filters/search.py`:
`utils/connections.py` is imported at package-root load through
`connection.py`, and importing any `filters.*` submodule first executes
`filters/__init__.py`'s full filter-subsystem imports — violating the
documented lazy-subpackage invariant (bare
`import django_strawberry_framework` must leave `filters` / `orders`
absent from `sys.modules`; `connection.py::_connection_arguments`'s
function-local sidecar imports exist to preserve exactly this, and
`tests/filters/test_finalizer.py::test_registry_clear_works_without_filters_imported`
and
`tests/orders/test_inputs.py::test_registry_clear_works_without_orders_imported`
pin it in subprocesses). The canonical `active_search` therefore lives
in the cycle-safe `utils/connections.py` (already root-imported, no
filters dependency) and `filters/search.py` re-exports it — one predicate
object shared by planner and resolver so whitespace-only search is
inactive on both sides, and classifying `None` never imports the filter
subsystem. The outcome is
the same fail-loud posture `filter:` / `orderBy:` get — a consumer
resolver returning a plain iterable rejects an active `search:` loudly
rather than silently ignoring it.

### Decision 4 — Whole-input phrase semantics: one `Q` object, no term splitting

The card pins the contract twice ("a single Q-object that OR's
`<path>__icontains=<input>` across every declared path"): the entire input
string is one phrase. `search: "red dwarf"` matches rows containing the
contiguous substring `red dwarf` in at least one declared path. Upstream's
`build_search_conditions` instead whitespace-splits and ANDs terms
(DRF `SearchFilter` semantics): every term must match *some* field. The
two diverge exactly on multi-word input, and the divergence is
user-visible, so it must be pinned now: **this package ships phrase
semantics.** Rationale beyond card fidelity: phrase semantics are the
conservative subset (every phrase match is also a term-AND match), so a
later opt-in to term splitting (e.g. a `Meta.search_mode` key, or riding
`TODO-BETA-064-0.1.2`'s full-text surface where ranked term handling
belongs) widens results without breaking existing queries, whereas
launching with term-AND and narrowing later silently drops rows.
Term-splitting as the default is therefore rejected for `0.1.2`; the
open question is recorded in Risks with the fallback named.

Phrase semantics also enable a row-boundary oracle that makes aggregate
implementations observably wrong: one parent with two
related rows valued `"red"` and `"dwarf"`, another parent with a single
related row valued `"red dwarf"` — `search: "red dwarf"` must match only
the second parent. A `StringAgg(..., delimiter=" ")` implementation can
manufacture the phrase across the first parent's two children regardless
of child order; a correctly correlated terminal predicate evaluated per
related row cannot. The Test plan runs this through the live GraphQL
surface (ordered edges + `totalCount`) and keeps the SQL-shape assertion
in package tests proving the terminal predicate filters individual
related rows inside the arm's `EXISTS`, not a scalar aggregate that
merely avoids outer fan-out. Because the existing
multi-word test data can pass under both phrase and term-AND contracts
when one value contains both words, the test plan retains a distinct
multi-field phrase case where separate words match different fields — so
the deliberate upstream divergence stays unmistakable.

### Decision 5 — Card 063 is `icontains`-only; shortcut prefixes fail loudly

Every entry is a model-field path and always becomes `<path>__icontains`.
The `^` / `=` / `@` / `$` vocabulary is not silently accepted: those leading
characters raise [`ConfigurationError`][glossary-configurationerror] during
declaration validation. Card 063 pins the basic OR-of-`icontains`
contract, while card 064 explicitly owns the shortcut parity watch-item and
already requires a clear non-Postgres posture for its full-text surface.

This also keeps SQLite safe: `@` cannot become a late `__search` lookup and
fail at query execution before card 064 has specified and tested the backend
gate. This card keeps the shared `LOOKUP_PREFIXES`
constant, which declaration validation reads to refuse the prefixes. Automatically adopting the vocabulary here is
rejected because it expands the KANBAN contract and splits ownership of the
same public syntax across two cards.

### Decision 6 — Pipeline position: visibility → filter → search → orderBy

The search step slots into `_pipeline_sync` / `_pipeline_async` immediately
after the filterset step and before the orderset step:

1. `apply_type_visibility_*` — the
   [`get_queryset` visibility hook][glossary-get_queryset-visibility-hook]
   composed with [`apply_cascade_permissions`][glossary-apply_cascade_permissions]
   narrows the ROOT rows first; related-row visibility is composed inside
   the search predicates themselves
   ([Decision 12](#decision-12--visibility-aware-relational-search)).
2. `FilterSet.apply_*` — unchanged.
3. **search** — the ordered runtime sequence inside `apply_search_*`:
   1. the `active_search` no-op gate — inactive input returns the same
      queryset object, before every other check;
   2. the `SEARCH_MAX_LENGTH` cap, then the shared
      `utils/errors.py::unstorable_text` check
      ([Decision 11](#decision-11--input-hygiene-strip-check-no-op-a-documented-length-cap-literals-stay-literal));
   3. the permission-gate pass
      ([Decision 13](#decision-13--search-honors-filterset-permission-gates));
   4. visibility derivation — every relational arm's hop visible rows,
      once per connection field call per hop and alias
      ([Decision 12](#decision-12--visibility-aware-relational-search));
   5. compilation — direct paths as plain `Q` predicates, every relation
      path (to-one or to-many) as its branch chain's correlated `EXISTS`,
      OR'd and `.filter()`-joined
      ([Decision 7](#decision-7--row-preserving-to-many-compilation-no-search-driven-distinct)).
4. `OrderSet.apply_*` — unchanged.
5. the pipeline tail (`_finalize_queryset` on the sync path, its async twin
   in `_pipeline_async`) — deterministic total order + optimizer plan,
   unchanged; keyset-cursor connections compose because search mutates the
   queryset before any slicing or cursor fingerprinting.

Filter-then-search vs search-then-filter is commutative (both are
`.filter()` intersections on a lazy queryset); search goes after filter so
the step order reads as "declared sidecars in declaration-surface order".

**The step is NOT colorless.** Related-type visibility hooks may be
async-only, so the search step ships as sync/async twins —
`apply_search_sync` awaiting nothing (and surfacing the existing
`SyncMisuseError` when a hop's visibility hook is async-only, via
`apply_type_visibility_sync`), `apply_search_async` awaiting
`apply_type_visibility_async` for every hop before the sync compile —
the split the filter side already has
(`filters/sets.py::FilterSet._hop_visible_rows` derives on first use;
`filters/sets.py::FilterSet._derive_flat_hop_visibility_async` and
`filters/sets.py::FilterSet._await_scoped_rows` pre-await every hop into
the one map that instance holds).
Plan reading, `Q` construction, and the `EXISTS` fold remain shared,
un-awaited helper code so the twins stay thin. **The permission-gate
pass is NOT colorless-by-sharing**: it ships as one synchronous,
path-driven gate runner that `apply_search_sync` calls directly, while
`apply_search_async` awaits `sync_to_async(<gate runner>)(...)`
— exactly the boundary (asgiref's `sync_to_async` on its `thread_sensitive=True` default)
`FilterSet.apply_async` and `OrderSet.apply_async` put around their
permission checks. That
lets a synchronous consumer gate perform a blocking ORM read without
raising Django's async-safety error and without blocking the event loop,
while `invoke_permission_method` keeps rejecting an
`async def check_<field>_permission` gate loudly on BOTH surfaces.
Calling the synchronous runner bare from the async twin is rejected: it
would either raise the async-safety error on the first gate ORM read or
block the loop on any synchronous I/O. Both colors preserve the ordered
runtime sequence above verbatim: inactive gate, length cap, text check, permission
pass, visibility derivation, compilation. One colorless helper would be
possible only under visibility-blind relational traversal, which
[Decision 12](#decision-12--visibility-aware-relational-search) rejects.

Alternative rejected: **apply search inside `FilterSet.apply_*`**
(upstream's shape, where the filterset `qs` property reads
`data["search"]`) — couples search to the presence of a
`filterset_class` (a type may declare `search_fields` alone) and to the
form machinery search does not need.

### Decision 7 — Row-preserving to-many compilation; no search-driven `.distinct()`

An OR'd predicate across a row-multiplying join (reverse FK, M2M, generic)
duplicates parent rows, which corrupts `totalCount`, page sizes, and
cursor math. Upstream fixes this with a blanket `.distinct()`; a
*conditional* `.distinct()` is the other obvious fix. Both are rejected:
correct rows do not imply an acceptable query. JOIN plus
DISTINCT keeps the membership fan-out in the root query, forces `LEFT
OUTER JOIN` promotion (the to-many arm is one arm of an OR), and turns
`totalCount` into `COUNT(*)` over a `SELECT DISTINCT` subquery wrapper.

This card instead compiles every relation path row-preserving through the
restriction every declared `RelatedFilter` branch and every walked flat
filter leaf's hops, one over a `FilteredRelation` alias aside, already use,
`optimizer/predicates.py::related_rows_exist`
([Decision 12](#decision-12--visibility-aware-relational-search) owns the
hop resolution and visibility):

- At finalize time, the structured path walker classifies every declared
  path; the frozen search path plan on `DjangoTypeDefinition` records the
  direct (relation-free) paths and the relational arms. An arm is one
  resolved hop chain plus the terminal field(s) searched at its end;
  declared paths whose resolved hop chains are identical share one arm,
  their terminals OR'd on the deepest hop's rows (for a same-value OR this
  grouping is a cost choice, never a correctness one: an existence test
  distributes over OR, so one arm per path is always correct). The grouping
  is the substrate's `GraphPathPlanSet`, keyed on the complete relation
  chain. The plan
  carries **no request data, no queryset, no database alias, and no
  router answer** — those bind at resolve time from the live queryset
  ([Decision 12](#decision-12--visibility-aware-relational-search) pins
  the same rule for visibility querysets).
- At resolve time, direct paths become ordinary `Q(<path>__icontains=v)`
  predicates. Each arm filters its deepest hop's visible rows by the OR
  of its terminals' `icontains`, then folds the match outward hop by hop
  exactly as `filters/sets.py::FilterSet._apply_relation_leaf` folds a
  positive walked leaf: a hop keeps the visible rows of the hop before it
  that reach a matched row (the walked `RelatedFilter(queryset=...)`
  admitted first, `filters/sets.py::_admitted_rows`), through
  `filters/sets.py::_reaches_related` — one correlated `EXISTS` built from
  the matched rows (the target side) and correlated on each link's own
  columns. The outermost hop's test over the live root queryset is the
  arm's term, an `Exists` OR'd with the direct predicates into the one
  search expression and applied in one `.filter()`; `.distinct()` is
  never applied.

Consequences: the root query keeps no membership join (each `EXISTS`
owns its own alias map), one root row stays one SQL row through counting
and pagination, and **search adds no distinct wrapper and no outer
fan-out**. On a plain root queryset that means `totalCount` is a flat
`COUNT(*)`; a consumer queryset that is already distinct, grouped,
annotated, or projected may legitimately require a count subquery for
ITS OWN shape — the invariant this card owns is only that search never
introduces one. An arm term is a `WHERE` condition, never an
`annotate()` / `alias()` entry, so search adds no selected column and no
`query.annotations` entry. The `EXISTS` is built from the target rows,
never from the outer model's manager: the outer queryset's own
restrictions are not repeated inside it, intermediate link rows are read
through `_base_manager` on the query's alias (as a join applies no
manager either), and a `get_queryset` ending in `.distinct()` keeps its
`DISTINCT` inside the subquery, where it changes no answer.
`optimizer/predicates.py::correlated_inner_root` (the outer-rooted correlated
`EXISTS` root) is not on search's path: hop
visibility and the declared `queryset=` scope already live in the
target-side restriction, and an outer-rooted `EXISTS` carrying them
would be a second visibility mechanism
([Decision 12](#decision-12--visibility-aware-relational-search)).

Two to-many search-path categories are proven independently (neither test
subsumes the other):

- **a reverse FK after a to-one prefix**, matching the
  production topology — earned through the shared reproduction fixture
  (`examples/fakeshop/test_query/test_library_api.py::_seed_reproduction_loan_graph`:
  `Loan.book -> Book.loans -> Loan.patron -> Patron.email` with its four
  named loans and ordered-sequence oracle). This card's integration use: declare
  `LoanType.Meta.search_fields = ("note", "book__loans__patron__email")`
  on the **existing** `LoanType`
  (`examples/fakeshop/apps/library/schema.py` — declared before `Book` /
  `Patron` to exercise finalization order, with real `LoanFilter` /
  `LoanOrder` sidecars). Every hop of that path walks a declared
  `RelatedFilter` (`LoanFilter.book`, `BookFilter.loans`,
  `LoanFilter.patron`), so the search arm and the `LoanFilter` flat leaf
  over the same path answer the same rows. Per
  [Decision 14](#decision-14--search-scope-is-type-definition-wide-and-immutable)
  that declaration is permanent, type-definition-wide public surface —
  NOT test-scoped — and attaches to every current and future connection
  serving `LoanType`. What is acceptance-only is the **connection
  exposure**: the shipped loan surface is the list field `allLibraryLoans`
  (which correctly gains nothing — `search:` is connection-only), and the
  only root loan connection is `allLibraryLoansConnection`, a
  `DjangoConnectionField(LoanType)` defined only under the default-off
  `FAKESHOP_TEST_LOAN_CONNECTION` acceptance flag (the same flag turns
  `BookType.loans` into a `loansConnection`, which gains `search:` too); Slice 4 searches through
  it. Issue the real `/graphql/` search request and
  assert the exact ordered IDs
  (`[relation_and_direct, relation_only, direct_only]`), `totalCount`
  of three, both two-edge page boundaries, and the mixed
  direct/relational OR behavior — a root matching the scalar branch
  with several matching related rows, a root matching only the related
  branch, and an unrelated root, pinning both boolean semantics and
  cardinality under the precise mixed-branch shape that caused the
  production issue; and
- **a direct or nested M2M path**, matching the library
  `GenreType.books__title` fixture.

Why the reverse-FK fixture exists: NOT because Django cannot detect
reverse-FK fan-out — at the compatibility
floor Django's own `PathInfo.m2m` flags an ordinary non-unique reverse FK
as multiplying, and admin's `lookup_spawns_duplicates()` returns `True`
for the complete production path. Detecting possible fan-out is
insufficient: the package must compile the correct row-preserving query
and prove its observable GraphQL cardinality (exact ordered IDs,
`totalCount`, page boundaries). Accordingly, search consumes the frozen
structured Part 1 path plan created at type finalization — it never calls
`lookup_spawns_duplicates()` during request execution and never collapses
the plan to a `search_requires_distinct`-style boolean, because search
must separate direct from relational arms, group arms with identical
resolved hop chains without reconstructing paths, apply each hop's
visibility and terminal matching to the same related rows (Decision 12),
fold each arm outward as correlated `EXISTS` tests, and preserve the
incoming queryset rather than normalizing it with `.distinct()`.

Alternatives rejected: **blanket `.distinct()`** (upstream) and
**conditional `.distinct()`** — both
retain the fan-out and the distinct-wrapper count; **post-processing
`queryset.query`** to strip joins — a late private-API rewrite with
insufficient semantic information; **`StringAgg`-style aggregation** —
Postgres-specific and processes all child strings where `EXISTS` stops at
the first match; **`.distinct("pk")`** — Postgres-specific, collides with
ordering constraints, and still retains the fan-out; **an outer-rooted
correlated `EXISTS` (`optimizer/predicates.py::correlated_inner_root`) carrying
per-hop visibility membership predicates** — a second visibility
mechanism beside the filter side's restriction, correct only while every
hop's membership and the terminal predicate share one inner relation
alias (Django allocates a fresh alias per `.filter()` call on a
multi-valued relation), so a visible non-matching child and a hidden
matching sibling could qualify the root; the target-side fold has no
such alias dependency
([Decision 12](#decision-12--visibility-aware-relational-search)).

### Decision 8 — `Meta.search_fields` promotes in this card

`search_fields` moves from `DEFERRED_META_KEYS` to `ALLOWED_META_KEYS` in
Slice 2, because this card ships the key applied end-to-end (declaration →
definition slot → SDL argument → queryset mutation → live fakeshop
coverage) — the exact promotion criterion the DoD states ("only when the
pipeline applies it end-to-end"). This card owns the promotion outright,
and the aggregation card (`TODO-BETA-065-0.1.3`) owns only the later
table-driven binder generalization for the remaining deferred key
(`aggregate_class`) — the same resolution spec-061 Decision 8 records for
`fields_class`. `aggregate_class`
remains the sole `DEFERRED_META_KEYS` member after this card and
`TODO-BETA-061-0.1.1` land.

### Decision 9 — No `search` key inside the `filter:` input type

Upstream's `AdvancedFilterSet.get_filter_fields` injects `search: String`
into the advanced filter input, so graphene consumers can write
`filter: { search: "..." }` *and* top-level `search: "..."`. Rejected:
one input, one spelling. A duplicated key inside
[`filter_input_type`][glossary-filter_input_type]-generated inputs would
create two divergence-prone code paths for the same semantics, bloat every
generated filter input with a field unrelated to its FilterSet's
declarations, and collide with a legitimate consumer filter on a model
field named `search`. The top-level argument is the entire wire surface.
This is a deliberate, documented upstream divergence (Borrowing posture);
migrating consumers who used the nested spelling rewrite it to the
top-level argument.

### Decision 10 — Joint cut at `0.1.2` — release state defers to card 064

Three non-Done cards share the `0.1.2` patch version: `TODO-BETA-062-0.1.2`
(declared row visibility), this card and `TODO-BETA-064-0.1.2` (Postgres
full-text primitives). 062 lands ahead of this card, and 064 explicitly
depends on 063 ("basic search lands first"). The
[Joint version cut][glossary-joint-version-cut] rule therefore assigns card
064 the release-cut artifacts: the version triplet, README/docs README
shipped-surface moves, GOAL/TODAY release wording, and the cumulative
`0.1.2` CHANGELOG entry covering all three cards. Card 063 ships its
implementation, card-local spec/TREE updates, and card flip.

The generated GLOSSARY is NOT deferred wholesale: [`AGENTS.md`][agents]
requires shipped behavior to fold into `docs/GLOSSARY.md` in the
completing spec's Slice 5, so leaving
[`Meta.search_fields`][glossary-metasearch_fields] falsely at "planned"
after the implementation lands would make the source-of-truth lie. Slice
5 updates the glossary database and regenerates `docs/GLOSSARY.md` to the
precise intermediate status **"implemented on `main`; release pending the
joint `0.1.2` cut"**; card 064's cut rewords it to shipped. Writing
release notes or marking the surface *released* while the package still
reports `0.1.1` remains rejected. If the maintainer re-sequences and 063
is descoped or retargeted, the cut ownership returns here — recorded in
Risks.

### Decision 11 — Input hygiene: strip-check no-op, a documented length cap, literals stay literal

**Active-search predicate, defined once.** The single definition
`active_search = search_input is not None and bool(search_input.strip())`
lives canonically in `utils/connections.py` and is re-exported by
`filters/search.py`
([Decision 3](#decision-3--the-argument-is-synthesized-nullable-and-gated-on-the-declaration)
pins the import-cycle constraint forcing that home); the pipeline no-op
gate, the non-queryset sidecar guard, and every other presence test
import the one object. Inactive input (`None`, `""`,
whitespace-only) is an unconditional no-op that returns the same queryset
object — it runs before the length cap, the permission pass, and the
guard, so whitespace input can never become
an observable error. When the gate passes, the *applied* value is the raw
input, not the stripped one — an intentional phrase keeps its interior
spacing untouched.

**Length cap.** `filters/search.py` pins `SEARCH_MAX_LENGTH = 256`
(a module constant, not a setting — no consumer knob ships in `0.1.2`,
per the add-settings-only-when-needed rule). An active input longer than
the cap raises a typed GraphQL error naming the cap and the received
length. Rationale: a client-controlled string is duplicated across every
direct predicate and relational arm as a leading-wildcard `LIKE`; transport body
limits bound the request envelope, not a reasonable database pattern
size, and an unbounded public contract is far harder to narrow after
release than a generous cap is to widen. An abuse-case live test pins the
error shape.

**Unstorable text.** Search has no form, and the form is where `filter:` text
meets `utils/errors.py::unstorable_text`. So search asks that helper itself,
after the cap: a lone surrogate or a NUL gets the typed error `filter:` text
gets, on every backend, where a raw `icontains` would raise
`UnicodeEncodeError` for the first and a PostgreSQL error for the second.

**Literals.** Django's parameterized `contains`/`icontains` lookups escape
`%` and `_` themselves, so SQL-wildcard injection through the search
argument is structurally impossible — no additional sanitization layer is
added, and none must ever be (a hand-rolled escape pass would
double-escape). Quotes are literal characters (no phrase-quoting
mini-language), matching upstream's documented "quoted-phrase handling is
not implemented" posture.

### Decision 12 — Visibility-aware relational search

Root visibility does not imply related-row visibility: the pipeline's
step-1 narrowing covers rows of the connection's root model, and
[`apply_cascade_permissions`][glossary-apply_cascade_permissions]
intentionally covers forward single-valued edges only when a consumer
calls it — but a relation path compiled in the root's join
(`genres__name__icontains=v`) traverses the related tables as raw ORM
relations. Visibility-blind, a visible parent could qualify **only
because a related row hidden on its own GraphQL surface matched the
search** — a related-data existence oracle. This package's posture
rejects that, as spec-027 Decision 8's visibility scoping does for every
related filter constraint: the contract is **search never qualifies a
row, root or related, through data the viewer's GraphQL surface hides —
a related row the hop target type's `get_queryset` hides, or a walked
`RelatedFilter(queryset=...)` excludes, behaves exactly like no related
row**.

Mechanism — the visible-row restriction the filter side already runs
every declared branch and every walked flat leaf's model-relation hops
through (spec-027 Decision 8's visibility scoping), never a parallel implementation. A
relational search arm is the nested branch chain its path spells,
answered over the rows each hop's target type lets the request see:

- **Hop resolution (finalize time, frozen in the plan).**
  `build_search_path_plan(definition, paths)` reads each relation path as
  the filter side reads a flat leaf's path, one hop
  (`utils/permissions.py::RelationHop`: a `DeclaredHop` or an
  `UndeclaredHop`) per relation it crosses:
  1. *Declared prefix.* When the declaring type has a `filterset_class`,
     the plan walks the path with
     `utils/permissions.py::walk_declared_relation_path` over that
     FilterSet with `undeclared=True` — the visibility reading
     `filters/sets.py::FilterSet._flat_leaf_walk` uses; the flat-path gates
     read the same walk without it — after `filterset_binder` has bound
     every child filter set's owner (the ordering Decision 13 pins). Each
     declared hop is one hop exactly as the filter reads it: its relation
     is the declaration's ORM `field_name`, its target type is the one
     `filters/sets.py::FilterSet._branch_visibility_seed` resolves (the
     child filter set's bound owner, else the registry's primary-first
     answer), its scope is the declaration's explicit
     `RelatedFilter(queryset=...)`, and a `field_name` spanning several
     relations (`target_version__milestone`) is one hop whose intermediate
     models pass through the rows their own types show
     (`filters/sets.py::FilterSet._branch_via_types` over
     `utils/querysets.py::relation_path_visibility_types`). The
     finalize-time registered-target audit already guarantees every
     declared target resolves.
  2. *Undeclared hops.* Past the last declared hop — or from the root when
     the type declares no `filterset_class`, or its FilterSet declares no
     `RelatedFilter` for the path's first relation — every relation
     segment is one undeclared hop. The segments come from
     `utils/relations.py::leading_relation_hops` (the only path walker:
     `classify_path`'s hops, so a `pk` segment on a model keyed by a
     relation is that relation), and each hop's type is
     `utils/querysets.py::relation_target_type` of the model the hop's
     join reaches. With a FilterSet the walk records them itself
     (`UndeclaredHop.target_type`); without one, the plan calls
     `relation_target_type` per `leading_relation_hops` hop with
     `root=` the declaring type, so a hop re-entering the root's table
     (the same `_meta.concrete_model`) answers for the exact owner. A hop scopes only when that type
     can hide rows, through a `get_queryset` of its own
     (`utils/permissions.py::UndeclaredHop.scope`) or a rule card `062`
     declares: a model with no registered type, or a type that hides
     nothing, reads
     the raw relation, since scoping would change no row. Search consumes
     that one resolution rather than carrying its own.

  The terminal is the one concrete field left (Decision 2 validates
  `icontains` on it). **A hop whose target is the plan's root table (path
  re-entry: the same `_meta.concrete_model`, so a proxy root re-entering its
  concrete model counts), declared or not, also records the exact owning
  `DjangoTypeDefinition` passed into `build_search_path_plan`** when it
  differs from the hop's resolved type, and its visible rows are the rows
  BOTH hooks show. The two differ when the re-entry is a declared hop
  whose child filter set is bound to another type, or an undeclared hop
  past a declared one (the filter walk resolves re-entry against the set
  the undeclared hops start from, whose bound type is not the search's
  root). Why the exact owner: for a connection serving a secondary
  `DjangoType` (explicitly supported — Decision 14 and the exact-owner
  tests), the hop's resolved type alone could swap the secondary's
  visibility hook for another type's: an inner row hidden under the
  secondary hook but visible under the primary could then qualify the
  secondary connection. Applying both keeps the filter side's answer and
  the secondary's hook. This is also why the plan builder takes the
  owning definition rather than `(type_name, model)` — a type name is
  diagnostic text, not an identity-safe visibility target. The plan
  stores resolved type references and scopes, never querysets, and never
  rediscovers a type from the model at request time.
- **Visible rows (resolve time).** A declared hop's visible rows are its
  target type's `get_queryset` over the base rows
  `_branch_visibility_seed` seeds on `queryset.db`; a scoped undeclared
  hop's (and a scoped intermediate model's) are its scope type's
  `get_queryset` over `utils/querysets.py::related_queryset(<model>,
  using=queryset.db)`; both run through
  `utils/querysets.py::apply_type_visibility_sync` / `_async`. An unscoped
  undeclared hop reads every row of its model, as Django's join reads
  them. Rows are derived once per connection field call under the
  filter side's keys — `(id(declaration), alias)` for a declared hop,
  `(scope type, alias)` for an undeclared hop or intermediate model
  (`filters/sets.py::FilterSet._hop_visible_rows`,
  `filters/sets.py::FilterSet._scoped_rows`). That map lives on the
  filter-set instance today, pre-awaited by
  `filters/sets.py::FilterSet._derive_flat_hop_visibility_async` and
  `filters/sets.py::FilterSet._await_scoped_rows`; Slice 1 lifts it into
  one helper the filter side and search of that call share, each with
  already-resolved hops, so search never runs a `get_queryset` any other
  way. The map is never wider than the call: a hook reads `info`, which
  describes one field, so two searched fields of one request each run it.
- **The fold.** An arm filters its deepest hop's visible rows by its
  terminals' OR'd `icontains`, then walks outward: for each hop from the
  innermost to the second, the match becomes the visible rows of the hop
  before it that reach a matched row the hop admits — the
  `filters/sets.py::FilterSet._reaches_hop` step: a declared hop admits
  the rows within its explicit `queryset=` (`filters/sets.py::_admitted_rows`)
  and passes its intermediate models' visible rows as `via=`; an
  undeclared hop admits the rows as they are — through
  `filters/sets.py::_reaches_related`, the correlated `EXISTS` of
  `optimizer/predicates.py::related_rows_exist(..., via=...)`. The
  outermost hop's test over the live root queryset is the arm's term
  inside the search OR. This is `FilterSet._apply_relation_leaf`'s fold for
  a positive lookup.
- **Visible-world semantics.** The filter side answers a walked leaf as
  Django's ORM would if the rows each hop's target type hides (and each
  walked `queryset=` excludes) did not exist. A search arm is a positive
  `icontains` existence test, so that answer is "some visible chain ends
  in a row whose terminal contains the phrase": a hidden related row
  behaves exactly like no related row. Search has no `isNull` or
  `exclude` arm, so the filter fold's null extension and parent-level
  negation never arise here.
- **Same related row, structurally.** The terminal predicate filters the
  deepest hop's visible rows themselves, and every hop keeps only rows
  that reach a row already in the matched set, so visibility and the
  match apply to the same related row at every level. No hop constraint
  is a separate `.filter()` on a join the terminal predicate also uses,
  and nothing depends on Django reusing a relation alias
  ([documented][django-spanning-multivalued]: conditions in successive
  `.filter()` calls on a multi-valued relation may match different
  related rows). A root with a visible non-matching child and a hidden
  matching sibling therefore cannot match: the hidden sibling is not in
  the visible rows the terminal filters, and the visible child does not
  pass the terminal.
- **Every relational arm carries its own visibility — never delegated to
  cascade.** `apply_cascade_permissions` is an explicit helper a consumer
  may or may not call, search paths need not be exposed output fields,
  and a type's custom `get_queryset` may narrow only its own model, so
  "cascade covers the forward hops" is not a framework invariant. For
  `search_fields = ("title", "category__name")`, the `category__name` arm
  is its own `EXISTS` term **inside the search OR** (applying Category
  visibility to the whole query would wrongly suppress an Item matching
  `title`). To-one and to-many hops restrict alike, every hop of a chain
  included; cascade narrowing reaches only the root rows. A live
  forward-FK search test on a type that does **not** call cascade proves
  the claim holds beyond the staged fakeshop types.
- The per-hop rule **recurses onto the root table itself**: when a
  declared path re-enters the root table (the Decision 7 reverse-FK
  fixture does — `book__loans` from a `Loan` root makes the second hop's
  target `Loan` again), the inner `Loan` rows are scoped like any other
  hop's (above: the hop's resolved type, plus the exact owner when it
  differs), and the test plan pins the recursion case.
- **Filter parity.** Search and an `icontains` flat `filter:` leaf over
  the same path read the same hops, target types, scopes and
  intermediate rows. A walked leaf (one with a declared or scoped hop on
  its path) restricts through the same `EXISTS`; a leaf with neither runs
  django-filter's own filter over the raw relation, where no hop hides a
  row. Either way the leaf and the search match the same root rows for text
  without outer spaces (django-filter's form strips its value, and search
  applies the raw one, Decision 11): `LoanFilter`'s `book__loans__patron__email` walks `book`,
  `loans` and `patron`, so `LoanType` visibility scopes the inner loans
  under both, and a relation no `RelatedFilter` declares reads its
  registered type's visibility under both
  (`utils/querysets.py::relation_target_type`; spec-027 Decision 8's
  visibility scoping). The one place search is stricter is a root
  re-entry whose exact owner differs from the hop's resolved type, where
  it applies both hooks.
- A related model with **no registered type** has no GraphQL surface and
  therefore no visibility contract to honor; neither does a type keeping
  the identity default `get_queryset`, which hides nothing. Such an
  undeclared hop reads the raw relation, every row of its model, as the
  filter side does; search still tests it inside a correlated `EXISTS`,
  never a join into the root. Declaring a search path across an unregistered model
  is the author's explicit grant over that table's data — documented as
  such. A declared `RelatedFilter` over an unregistered target is already
  a `ConfigurationError` on the filter side, at finalize where the schema
  serves the branch and at request time where only a supplied leaf crosses
  it, so this case arises only on undeclared hops.

Color: related `get_queryset` hooks may be async-only, which is exactly
why the search step ships as sync/async twins
([Decision 6](#decision-6--pipeline-position-visibility--filter--search--orderby)).

Alternative rejected: **declaration-as-authorization** (declaring a path
grants search access to those database paths regardless of related-type
visibility, with a security warning). Cheaper — no visibility derivation,
a colorless step — but it ships a documented related-data existence
oracle and narrows every "hidden rows" claim to "hidden ROOT rows".
[`AGENTS.md`][agents] rules the choice: the highest-quality fix wins even
when it costs more engineering time, and a documented weaker security
contract is a pragmatic shortcut, not an answer.

### Decision 13 — Search honors FilterSet permission gates

Search has a permission contract, and it reuses the EXISTING gates
without inventing new ones: **active search fires every applicable gate
exposed by the declaring type's FilterSet; `Meta.search_fields` is the
authorization grant for paths with no corresponding filter gate.**
("Exactly when they could filter by it" would overstate this — a type may
declare a search path absent from its FilterSet, or declare no FilterSet
at all, both explicitly supported; there the viewer cannot issue the
equivalent `filter:` input, and the declaration itself is the grant.)
The information disclosed by searching a path is a strict subset of what
`icontains`-filtering that path discloses, so a `check_<field>_permission`
gate that denies the filter must deny the search — anything else is a
permission bypass, and the fakeshop fixture proves it is a live one:
`CategoryFilter.check_name_permission` restricts `filter: {name: ...}` to
staff, and Slice 4 activates `search_fields = ("name", "description")` on
the same type, so a gate-blind search would let an anonymous caller probe
category names.

A `FieldSet` override is not such a gate: search can still match the
stored value of a column `resolve_<field>` redacts
([spec-061 Decision 9][fieldset-redaction]).

Mechanism:

- When the declaring type has a `filterset_class`, every **active** search
  (post the `active_search` gate, pre-compilation) fires the filterset's
  `check_<field>_permission` gates that cover the declared paths. The
  existing permission core is input-driven —
  `sets_mixins.py::ActiveInputPermissionMixin._run_permission_checks` requires a
  concrete filter/order input to traverse — and search has no input, so
  this card adds **one named, path-driven helper in
  `utils/permissions.py`** rather than synthesizing a fake filter input
  (which would couple search authorization to input normalization and
  lookup coercion, and would still miss search-only paths). Timing is
  pinned: `RelatedFilter` targets, expanded flat leaves, bound owners,
  and hidden-flat policy are not settled until the finalizer's
  `filterset_binder` subpass completes, so the **immutable
  permission-dispatch plan** builds from the fully bound and expanded
  FilterSet strictly after that subpass, and the completed search plan is
  assigned to the definition only after BOTH path classification and
  permission planning succeed (finalize retry safety, Decision 2). For
  each search path the plan records the owning flat/source-path gates,
  every renamed `RelatedFilter` parent-branch gate (matched on ORM
  `field_name`, not the public attribute), and each resolved child
  terminal gate — applicability matches the final declared filter
  metadata (filters whose `field_name` is a segment-prefix of the search
  path), never GraphQL exposure. At request time the runner dispatches
  through the existing `invoke_permission_method` primitive with its
  per-class fired sets, so aliases and repeated paths deduplicate exactly
  as the filter surface does — single-sited with the filter and order
  sides, never a reimplementation. The gates come from the same
  `utils/permissions.py::walk_declared_relation_path` reading the
  Decision 12 declared hops use: `utils/permissions.py::relation_path_gates`
  returns exactly the gates the path's nested filter twin fires (each
  walked branch gate, then the last target set's gate for the path left
  there), so search fires the gates its filter twin fires and the
  branches whose visibility and `queryset=` scope the arm are the same
  hops.
- A firing gate raises its own error (the same loud `GraphQLError` the
  equivalent `filter:` input produces); the whole search request fails.
  Per-viewer silent path narrowing (dropping gated paths and searching
  the rest) is rejected — different viewers silently receiving different
  result semantics for the same input is the silent-degradation posture
  this package refuses, and the filter side's precedent is a loud raise.
  An author who wants anonymous search on a type with a gated field
  declares only ungated paths.
- Edge semantics are pinned, not implied: when **several filter aliases
  map to one `field_name`**, they share one gate method and it fires at
  most once per connection field call (the existing shared-helper rule); when **only a
  prefix relation is gated** (e.g. a gate on the `category` relation but
  none on `category__name`), the prefix gate is applicable to every
  declared path it prefixes and fires; when `HIDE_FLAT_FILTERS` hides an
  expanded child's public flat filter, the gate still applies — gate
  applicability follows the filterset's declared filters and their
  `field_name`s, never the public exposure of a flat alias.
- A declared search path with **no applicable gate** on a type that HAS a
  `filterset_class` is searchable: the declaration is the grant for that
  path (tested — not only the all-gated Category example and the
  no-FilterSet case).
- A type with **no** `filterset_class` has no gates; its search is gated
  by visibility alone. That is not a bypass — no permission surface
  exists to bypass — and is documented plainly.
- A `FieldSet` that redacts a column (card 061 Decision 9) does not take it out
  of search: a declared path matches the stored value. Leave a redacted column
  out of `search_fields`, or gate its path. An edge scope (card 060 Decision 7)
  is not read either: search reads each hop's `get_queryset`.
- Gates are request-scoped predicates, not queryset transforms; the gate
  pass itself does no queryset work. If a consumer gate touches the
  database, it does so under the same contract the filter side already
  gives it — on the async pipeline, inside the
  `sync_to_async` worker
  ([Decision 6](#decision-6--pipeline-position-visibility--filter--search--orderby)).

Alternatives rejected: **a dedicated `check_search_permission` /
per-path search hook** — a second permission truth for the same fields
that can drift from the filter gates (and no card owns such a surface);
**declaration-as-public-grant** (search ignores filter gates, documented)
— a documented bypass of an existing gate, the exact
ship-it-today-defer-the-real-fix shape [`AGENTS.md`][agents] forbids.

### Decision 14 — Search scope is type-definition-wide and immutable

The production reproduction surfaces a second application concern beyond
cardinality: the same DRF viewset intentionally exposes group-name search
on one action and withholds it from three others, via
`SearchFilter.get_search_fields(view, request)` action/request dynamism.
That view/action distinction must **not** be translated into request-time
mutation of `DjangoType.Meta.search_fields` or a resolver-specific escape
hatch. The goal's public shape is one declarative `DjangoType.Meta`
sidecar, and this spec already assigns the frozen plan to the exact type
definition. The explicit contract:

- every connection serving the same `DjangoType` definition exposes the
  same static search capability;
- runtime request, resolver, and connection context never mutate or
  narrow the declared path tuple;
- viewer-dependent denial belongs to the existing visibility and
  FilterSet gates
  ([Decision 12](#decision-12--visibility-aware-relational-search),
  [Decision 13](#decision-13--search-honors-filterset-permission-gates));
- a report/custom GraphQL field that is not the model connection need
  not expose the generated search sidecar; and
- a genuinely different model-backed GraphQL surface uses a distinct
  `DjangoType` definition, whose exact-owner plan is already covered by
  the multi-type tests.

This is documented as intentional scope, not left as an accidental
limitation. A field-level override mechanism is rejected absent a
separately demonstrated GraphQL use case — adding one now would work
against the Meta-first, nothing-hand-rolled north star
([`GOAL.md`][goal]).

Representing a DRF action-dependent policy (one viewset's
list-vs-detail split) therefore takes distinct type
definitions — one per scope — and the migration documentation states the
mechanics plainly rather than implying a transparent port: both types
register over one model, so one must set `Meta.primary = True`; Relay
types with distinct GraphQL names generally need separate FilterSet
subclasses (the own-PK Relay-identity axis of the existing
`_check_set_owner_axes` finalize check); and whether the secondary's GlobalIDs decode to the primary or
carry distinct node identity is an explicit, pre-existing multi-type
choice, not something the search surface decides. Each connection must
serve its exact type — reusing one type across both connections does not
implement the original per-action policy.

## Implementation plan

| Slice | Files touched | Delta |
| --- | --- | --- |
| 1 | `django_strawberry_framework/filters/search.py` (new), `django_strawberry_framework/filters/inputs.py`, `django_strawberry_framework/filters/sets.py`, `django_strawberry_framework/utils/permissions.py`, `django_strawberry_framework/utils/connections.py`, `tests/filters/test_search_fields.py` (new) | `apply_search_sync` / `apply_search_async` / `build_direct_search_q` / `build_search_path_plan(definition, paths)` / `SEARCH_MAX_LENGTH`; `active_search` re-export (canonical definition lands in `utils/connections.py`, Decision 3); the named path-driven permission-plan helper + runner (Decision 13); the lift of the hop visible-row derivation off the filter-set instance (`FilterSet._hop_visible_rows` / `FilterSet._scoped_rows` and their async pre-pass), still called by the filter side (Decision 12); delete the `get_filters` TODO reminder (Decision 1); unit tests for plan shape (declared-prefix, undeclared-remainder and re-entry hop resolution), prefix/duplicate/padding rejection, inactive-input identity, cap error, path-validation raises, permission-plan matrix |
| 2 | `django_strawberry_framework/types/base.py`, `django_strawberry_framework/types/definition.py`, `django_strawberry_framework/types/finalizer.py`, `tests/types/` | shape validation + `DEFERRED_META_KEYS` → `ALLOWED_META_KEYS` promotion; `search_fields` + frozen search-path-plan definition slots; phase-2.5 `build_search_path_plan` call with the exact owning definition, permission-dispatch plan and declared-prefix hop resolution (Decision 12) built after `filterset_binder` (assign only after all succeed, retry-safe) |
| 3 | `django_strawberry_framework/utils/connections.py`, `django_strawberry_framework/connection.py`, `django_strawberry_framework/optimizer/extension.py`, `django_strawberry_framework/optimizer/selections.py`, `tests/filters/test_search_fields.py`, `tests/test_connection.py` | `CONNECTION_SEARCH_KWARG` + sidecar-guard extension with the `active_search` presence predicate (defined in `utils/connections.py` by Slice 1 — Decision 3); synthesized `search:` param; sync/async pipeline steps (visibility-aware, permission-gated) running every relational arm through `related_rows_exist` over each hop's visible rows; guard coverage |
| 4 | `examples/fakeshop/apps/products/schema.py`, the library schema module declaring `GenreType`, `examples/fakeshop/test_query/` | uncomment all four products `search_fields` tuples; add `GenreType.Meta.search_fields = ("name", "books__title")` and the acceptance-only `LoanType` reverse-FK search surface (Decision 7); live HTTP tests per the required-live-case list (products cases in `test_products_api.py` seeded via `seed_data(N)` / `create_users(N)`, library cases in `test_library_api.py` with inline creates); the non-gating PostgreSQL plan-evidence artifact |
| 5 | `docs/TREE.md`, `examples/fakeshop/test_query/README.md`, `docs/GLOSSARY.md` (DB + regen), `KANBAN.md`/`KANBAN.html` (DB + regen) | card-local tree regeneration; live-suite descriptions for the search coverage; glossary intermediate status ("implemented on `main`; release pending the joint `0.1.2` cut"); card wrap; version triplet / README marketing / CHANGELOG defer to card 064 (Decision 10) |

## Helper-reuse obligations (DRY)

- `filters/inputs.py::LOOKUP_PREFIXES` is the single prefix vocabulary;
  declaration validation reads it to reject reserved shortcut syntax,
  never redeclares it.
- Path classification and arm grouping come from `graph/paths.py`'s
  `GraphPathPlan` / `GraphPathPlanSet` (card 060), never a search-private
  twin. This card adds only the search policy over them: prefix rejection,
  the text-family check, hop visibility (Decision 12) and the permission
  plan (Decision 13).
- The structured path-classification walker (`classify_path`) +
  `_walk_lookup_expr` in `utils/relations.py`, which `GraphPathPlan` wraps,
  are the ONLY path/lookup
  acceptance oracle, beside the text-family check on the terminal they
  classify (Edge cases) — no
  `django_filters.utils.get_model_field` second oracle, no hand-rolled
  `_meta.get_field` walk, no third reimplementation of to-many detection.
- The filter side's visible-row restriction for every relational arm
  (Decision 12): `utils/permissions.py::walk_declared_relation_path` for
  the declared prefix and its undeclared hops (`undeclared=True`, over
  `utils/relations.py::leading_relation_hops`, the only path walker),
  `filters/sets.py::FilterSet._branch_visibility_seed` for each declared
  hop's target type, `utils/querysets.py::relation_target_type` /
  `utils/permissions.py::UndeclaredHop.scope` for each undeclared hop
  (`utils/querysets.py::relation_path_visibility_types` for a declared
  hop's intermediate models), `filters/sets.py::_admitted_rows` for a
  walked `queryset=`, and `filters/sets.py::_reaches_related` over
  `optimizer/predicates.py::related_rows_exist` (with `via=`) for every
  hop's `EXISTS`
  — search never joins a relation into the root, never builds its own
  correlated subquery or link correlation, and never routes a relational
  arm through `optimizer/predicates.py::correlated_inner_root`.
- `utils/querysets.py::apply_type_visibility_sync` / `_async` over
  `utils/querysets.py::related_queryset` for every hop's visible rows
  (Decision 12), through the derivation
  `filters/sets.py::FilterSet._hop_visible_rows` /
  `filters/sets.py::FilterSet._scoped_rows` perform (lifted in Slice 1) —
  one `get_queryset` call per hop key and alias per connection field call.
- `utils/permissions.py` for the gate pass (Decision 13) — one new named
  path-driven helper beside the input-driven core, dispatching through
  the same `invoke_permission_method` primitive and per-class fired sets
  as the FilterSet's `_run_permission_checks`; never a synthesized filter
  input, never a reimplementation.
- asgiref's `sync_to_async` for the async twin's
  permission pass (Decision 6) — the same sync-worker boundary
  `FilterSet.apply_async` / `OrderSet.apply_async` already use; never a
  bare call to the synchronous gate runner from async code.
- `utils/connections.py::connection_sidecar_inputs_from_kwargs` /
  `has_connection_sidecar_input` for the non-queryset guard — extend the
  existing extraction/guard pair with a third search slot using the
  shared `active_search` predicate, do not add a parallel guard
  (Decision 3 details the required threading).
- The `active_search` predicate is defined once — canonically in
  `utils/connections.py` (Decision 3's import-cycle constraint),
  re-exported by `filters/search.py` — and imported everywhere a
  search-presence test is needed.
- The sync/async search steps share every un-awaited helper (plan
  reading, `Q` construction, the `EXISTS` fold); visibility derivation
  forks by color, and the synchronous gate runner crosses to the async
  side only through `sync_to_async`, per the FilterSet
  precedent (Decision 6).
- Typo-guard `ConfigurationError` messages follow the existing
  `types/base.py` Meta-gate message shape (type name + offending value +
  corrective hint).

## Edge cases and constraints

- **Whitespace-only input** — no-op; the same queryset object is returned
  (no gratuitous `.filter(Q())`), and the sidecar guard never fires
  (Decision 11 / Decision 3).
- **Over-cap input** — typed GraphQL error naming `SEARCH_MAX_LENGTH`
  and the received length (Decision 11).
- **Empty declaration** (`search_fields = ()`), **duplicate paths**, and
  **whitespace-padded paths** — declaration-time `ConfigurationError`
  (Decision 2).
- **Typo'd / unreachable path, relation-terminal path, or a terminal that
  cannot take `icontains`** — finalize-time `ConfigurationError` naming
  type/path/segment/model; never a runtime 500 on first search. The
  accepted terminal families are the text-backed fields
  (`CharField` / `TextField` and their subclasses); integers, UUIDs,
  JSON/HStore, arrays, files, binary fields, and relation descriptors are
  rejected at finalize — backend-dependent `icontains` casting is not a
  contract this card ships. Every accepted family gets execution tests on
  SQLite and PostgreSQL.
- **To-many path** (`search_fields = ("tags__name",)`) — compiled as the
  branch chain's correlated `EXISTS`; a parent with two matching children
  yields one edge, `totalCount` and page cardinality stay correct with no
  `.distinct()` (Decision 7).
- **Hidden related row** — a root row whose only matching related row is
  hidden by the hop target type's `get_queryset` does NOT match, at any
  hop depth, to-one or to-many; a root with a visible non-matching child
  and a hidden matching sibling does NOT match (Decision 12).
- **Declared `RelatedFilter(queryset=...)` on a walked hop** — a related
  row outside the scope never makes a root match, for every viewer
  including staff (fakeshop: `EntryFilter.property` excludes properties
  named `"Secret"`, so `search_fields = (..., "property__name", ...)` on
  `EntryType` never matches an entry through a `"Secret"` property, as
  neither the nested `property` branch nor the flat `property__name`
  filter leaf does) (Decision 12).
- **Undeclared hop** — a relation segment the declaring type's FilterSet
  declares no `RelatedFilter` for, or any hop on a type with no
  `filterset_class`, reads the rows of its model's type
  (`utils/querysets.py::relation_target_type`: the registry's
  primary-first type, the exact owner on re-entry into the root's table
  from a filterset-less type), the same resolution the filter side
  applies to an undeclared hop (Decision 12).
- **Unscoped hop** — an undeclared hop to a model with no registered
  `DjangoType`, or whose type keeps the identity default `get_queryset`,
  reads the raw relation, every row of its model, as the filter side
  does (`utils/permissions.py::UndeclaredHop.scope` answers `None`);
  for an unregistered model the declaration is the grant. A declared
  `RelatedFilter` to an unregistered target is already a
  `ConfigurationError` on the filter side (Decision 12).
- **`pk` segment on a relation-keyed model** — a `pk` that names a
  one-to-one primary key or a multi-table-inheritance parent link is
  that relation, and reads its target's visibility like any other hop
  (`utils/relations.py::leading_relation_hops`) (Decision 12).
- **Multi-relation declared `field_name`** (`RelatedFilter(...,
  field_name="target_version__milestone")`) — one hop, as the filter side
  reads it: the target type's visibility and the `queryset=` scope apply
  to the deepest model, and each intermediate model passes through the
  rows its own type shows (`via=` rows from
  `utils/querysets.py::relation_path_visibility_types`), matching the
  nested and flat filter spellings (Decision 12).
- **Gated path** — a declared path covered by a
  `check_<field>_permission` gate raises loudly for denied viewers on any
  active search (Decision 13).
- **Combined queryset** (`union()` / `intersection()` / `difference()`) —
  the visibility seal hands a combined `get_queryset` or sidecar result to
  search as the set of primary keys it selects, so search composes over it
  like any queryset and needs no preflight.
- **Multiple `DjangoType`s over one model** — each type's frozen plan is
  keyed to the exact type definition; a connection serving the secondary
  type uses the secondary's plan, visibility hook, and SDL argument, and
  plan caching never collapses them by model identity. A search path that
  re-enters the root's table composes the exact owning type's visibility —
  primary or secondary — and, when the hop's resolved type (the declared
  branch's bound owner, or the type `relation_target_type` answers for an
  undeclared hop past a declared one) differs from it, the inner rows
  must be visible under both hooks
  (Decision 12).
- **Nested connection fields** — `search` joins the sidecar family, so a
  search-bearing nested connection is unwindowable under the current
  optimizer and falls back per parent exactly as `filter:` / `orderBy:`
  sidecars do; the walker recognizes `search` as a sidecar, creates
  no dead cached window, and strictness can report the per-parent access.
  This is a documented performance consequence, not a correctness one.
- **Shortcut prefix** — declaration-time `ConfigurationError` assigning the
  syntax to card 064; no backend-specific lookup reaches execution.
- **`%` / `_` / quotes in input** — literal characters (Decision 11).
- **Non-queryset consumer resolver + active `search:` input** — the
  extended sidecar guard raises, matching `filter:` / `orderBy:` behavior;
  inactive search values pass through (Decision 3).
- **Type declares `search_fields` but no `filterset_class`** — fully
  supported; no gates exist, search is gated by visibility alone
  (Decision 1, Decision 13).
- **Multi-database routing** — the runtime compiler binds `queryset.db`
  from the live routed queryset, every hop's base rows to that alias
  (`related_queryset(<target model>, using=queryset.db)`, the alias
  `_branch_visibility_seed` pins for the filter side), and every
  intermediate link read to it (`related_rows_exist`'s `using`); no
  database alias, queryset, or router answer enters the frozen plan
  (Decision 7, Decision 12).
- **Keyset-cursor connections** (`Meta.cursor_field`-declared) — search
  applies before slicing/fingerprinting; cursors remain stable within a
  fixed search value; changing the search string between pages is the same
  consumer contract as changing `filter:` between pages.
- **Case sensitivity** — on SQLite `icontains` ignores case for ASCII
  letters only (Django-documented SQLite limitation); tests assert portable
  ASCII behavior only.
- **Thread/async safety** — the definition slots are finalize-frozen
  metadata; the resolve-time step builds fresh predicates per call and
  mutates nothing shared.

## Test plan

Placement follows the
[Live-first coverage mandate][glossary-live-first-coverage-mandate]: every
behavior reachable through a real `/graphql/` request is earned in
`examples/fakeshop/test_query/`; package tests keep only what inspects
internal query objects or genuinely unreachable state. Live suites route
requests through the shared `examples/fakeshop/graphql_client.py`
helpers (the spec-043 `TestClient` path), never a bare
`django.test.Client`. Any schema rebuild — settings-dependent OR
registry/type-state-mutating (the Decision 12 visibility-hook fixture is
the latter) — uses the live tier's `project_schema_override` / shared
`schema_reload.py` machinery, never ad hoc module reloads.

Unit (`tests/filters/test_search_fields.py`):

- `build_search_path_plan`: flat path, relation path, arm grouping through
  `GraphPathPlanSet` by identical resolved hop chain (same-chain terminals share an arm;
  divergent later chains split, including paths sharing only their first
  hop); hop resolution (Decision 12), each its own case: a declared
  prefix read through `walk_declared_relation_path(undeclared=True)` (a
  renamed `RelatedFilter` matched on its ORM `field_name`, a
  multi-relation `field_name` as one hop with its intermediate scope
  types recorded, the child filter set's bound owner as the target type,
  the explicit `queryset=` recorded as the hop's scope), undeclared hops
  after a declared prefix, a type with no `filterset_class` (every hop
  from `leading_relation_hops`, typed by `relation_target_type` with the
  declaring type as `root=`), an undeclared hop to an unregistered model
  and one to a type keeping the default `get_queryset` (both unscoped), a
  `pk` segment on a relation-keyed model read as that relation, and a
  root-model re-entry hop recording the exact owning definition passed
  in beside a differing resolved type, declared and undeclared; typo /
  relation-terminal / non-text-terminal → raises with
  type/path/segment/model in the message; assign-after-success
  (a failing later path OR a failing permission plan leaves no partial
  plan).
- Permission-plan matrix (the path-driven `utils/permissions.py` helper,
  built post-`filterset_binder` — Decision 13): several filter aliases
  sharing one `field_name` fire their shared gate at most once; a renamed
  `RelatedFilter` branch whose public attribute differs from its ORM
  `field_name` still matches; a prefix-only relation gate fires for every
  declared path it prefixes; an expanded generated flat leaf hidden by
  `HIDE_FLAT_FILTERS` keeps its gate; a search-only path on a type that
  HAS a FilterSet stays authorized by the declaration; repeated
  paths/aliases prove each `(FilterSet class, gate method)` fires at most
  once per connection field call, and once in each of two aliased fields.
- Declaration validation: all four reserved prefixes, empty tuple,
  duplicates, padded paths → raise.
- `active_search` truth table; inactive input returns the queryset by
  identity through `apply_search_*`; over-cap input raises the typed
  error.
- `build_direct_search_q` output shape: OR across paths, whole input,
  `icontains`.

Integration (`tests/filters/`, `tests/test_connection.py` — internal
query-object inspection only):

- SQL-shape invariants (the load-bearing regression checks — a
  result-count test alone cannot distinguish `EXISTS` from
  JOIN-plus-DISTINCT), asserted on a PLAIN root queryset: the root
  query's `alias_map` excludes the membership and child tables (assert on
  the outer level only, parenthesized subquery bodies stripped),
  `queryset.query.distinct is False`, the compiled SQL carries an
  `EXISTS` per relational arm (to-one and to-many alike) and none for a
  direct-only declaration, and the count SQL is a flat `COUNT(*)` with no
  distinct-wrapper subquery.
  A separate compatibility test proves search composes onto an
  already-distinct / annotated consumer queryset without corrupting its
  count (no flat-`COUNT(*)` assertion there — the invariant is only that
  search adds no wrapper).
- **Deferred-loading compatibility.** Search composes onto a consumer
  queryset carrying `.only()` and onto one carrying `.defer()` without
  widening or discarding the deferred field set, and a relational arm
  adds no selected column — its `EXISTS` is a `WHERE` condition, never an
  `annotate()` / `alias()` entry, so `query.annotations` gains no search
  entry (Decision 7). Asserted for a direct-only and a to-many plan.
- **Selection-optimizer boundary (the two subsystems stay
  independent).** With an active to-many search, the built
  `OptimizationPlan` for the same selection compares equal to the
  no-search plan — the predicate compiler contributes no
  `only_fields` / `select_related` / `prefetch_related` entry, and no
  request value (search string, database alias, queryset) enters the
  cached plan. Conversely the plan's `apply()` adds no `.filter()`,
  `.alias()`, or `.distinct()` to the searched queryset. This is the
  package-side half of the live "search + selected relations" case
  below.
- Multi-database routing: an explicit non-default alias survives through
  direct-only and to-many compilation.
- Exact-owner (multi-type) coverage: primary/secondary types over one
  model where only the secondary declares a to-many path — each plan
  distinct, no registry fallback by model identity, plan caching keeps
  them apart.
- Visibility composition mechanics (Decision 12): each hop's visible
  rows are derived once per connection field call per hop and alias (a hop shared by
  two arms, or by search and a supplied filter leaf, runs its
  `get_queryset` once); the terminal predicate filters the deepest hop's
  visible rows, so it and that hop's visibility constrain one related row
  by construction; the walked `queryset=` scope is admitted at its hop;
  an unscoped hop reads every row of its model; a multi-relation declared
  hop passes its intermediate models' visible rows as `via=`; for one
  path the search arm's `EXISTS` and the walked flat leaf's
  (`FilterSet._apply_relation_leaf`) compile to the same SQL; a root
  re-entry with a differing resolved type intersects both hooks' rows.
- Import hygiene (Decision 3): bare `import django_strawberry_framework`
  leaves `filters` / `orders` absent from `sys.modules` with the search
  wiring in place (the existing subprocess pin extends to cover it);
  planner and resolver agree through the one `active_search` object for
  omitted, empty, whitespace-only, literal-active, and variable-provided
  search values.
- Sidecar guard threading (`connection_sidecar_inputs_from_kwargs` /
  `has_connection_sidecar_input` third slot with `active_search`).

Live HTTP (`examples/fakeshop/test_query/` — products cases in
`test_products_api.py`, first lines `seed_data(N)` / `create_users(N)`;
library cases in `test_library_api.py`, inline creates):

- SDL introspection: `search: String` present exactly on declaring types,
  absent on a non-declaring control, no nested `filter.search` key.
- **The to-many proof** (library): one genre linked to two books whose
  titles both match, `allLibraryGenresConnection(search: ...)` → one edge
  and `totalCount == 1`; emitted count and page SQL contain the arm's
  `EXISTS` and no search-driven `SELECT DISTINCT`; a second page and
  `hasNextPage`
  operate on root rows.
- Direct-only, forward-relation (`category__name`-shaped), and to-many
  search; `filter:` + `search:` intersection; `search` + `orderBy` +
  `totalCount`, first and second page, and keyset mode.
- **`search` + selected relations** — an active to-many search on an
  operation that also selects a forward relation and a list relation
  emits the same query count and the same `select_related` /
  `prefetch_related` work as the identical operation with search omitted
  (only the root predicate differs): selection-driven N+1 optimization is
  unchanged by the predicate compiler and remains independently
  observable. The paired no-search execution is the control, so a
  regression in either subsystem fails the case.
- Null / empty / whitespace-only / raw leading-and-trailing-space input;
  multi-word phrase semantics (the deliberate upstream divergence,
  including the distinct multi-field case where separate words match
  different fields — a case term-AND would pass but phrase semantics
  reject); `%`, `_`, and quotes as literals; the over-cap abuse case and
  its typed error shape.
- **The reverse-FK production reproduction** (library, the shared
  Part 1 fixture — Decision 7):
  `LoanType.Meta.search_fields = ("note", "book__loans__patron__email")`
  over the acceptance-only `allLibraryLoansConnection` — exact
  ordered edge IDs `[relation_and_direct, relation_only, direct_only]`,
  `totalCount == 3`, both two-edge page boundaries, mixed
  direct/relational OR behavior (a row matching both branches appears
  once), with the SQL-shape proof (the branch chain's nested correlated
  `EXISTS` with the same-table `Loan` re-entry inside it, no membership
  or patron join in the root, no search-driven `DISTINCT`) kept in
  package tests. Ordered assertions compare against pks captured at fixture
  creation, never insertion-order faith about pk allocation.
- **The row-boundary phrase oracle** (Decision 4): one parent with two
  related rows `"red"` and `"dwarf"`, another with a single related row
  `"red dwarf"` — `search: "red dwarf"` matches only the second parent
  (ordered edges + `totalCount`), proving no phrase is manufactured
  across separate related rows.
- Permission: anonymous vs staff on the Category `name` gate — anonymous
  active search on categories fails loudly with the gate's error while
  staff search succeeds; the equivalent `filter: {name: ...}` control;
  an **ungated search-only path on a type that HAS a FilterSet** is
  searchable (the declaration is the grant — Decision 13); the
  no-FilterSet visibility-only case.
- Visibility: hidden ROOT rows never appear and never perturb
  `totalCount`; the Decision 12 related-row proof — a genre whose only
  matching book is hidden by the book surface's visibility hook does not
  match (fixture may add a visibility hook to an existing library type;
  no model/migration changes); a **forward-FK branch on a type that does
  not call `apply_cascade_permissions`** still carries the hop target's
  visibility, AND'd only into its own OR arm (Decision 12); the
  **root-model recursion case** — a hidden inner `Loan` row (hidden by
  `LoanType`'s own visibility) cannot qualify a visible root loan
  through the `book__loans` hop (Decision 12); the **same-related-row
  leak counterexample** (Decision 12) — a root with a visible
  non-matching child and a hidden matching child on the same to-many hop
  does NOT match, while the visible-matching-child control does, run on
  a direct M2M path AND at the `book__loans` root-model re-entry; the
  **walked `queryset=` scope** — staff `search` on `EntryType` never
  matches an entry through a `"Secret"` property, while a non-secret
  property control matches; an **undeclared hop** (a path whose relation
  the declaring type's FilterSet declares no `RelatedFilter` for, and the
  no-`filterset_class` type) whose target hides the only matching row —
  no match anonymous, match staff; a **hidden == absent oracle** — the
  anonymous result equals the result with the hidden rows deleted inside
  a rolled-back `atomic()` block; **filter-twin parity** — for `GenreType`
  `books__title` and the `LoanType` reverse-FK path, the `search:` result
  equals the nested branch's and (where the FilterSet exposes one) the
  flat `iContains` filter leaf's over the same path and value, anonymous
  and staff, each pair its own node id; and the
  **exact-owner re-entry proof** (Decision 12) — primary and secondary
  types registered over `Loan` with deliberately divergent `get_queryset`
  hooks, searching through the SECONDARY connection: an inner loan
  visible to the primary but hidden to the secondary cannot qualify a
  visible secondary root through `book__loans__patron__email`.
- Async permission boundary (Decision 6): the real async connection
  pipeline with an active search and a synchronous
  `check_<field>_permission` gate that performs an ORM read — the gate
  fires exactly once, the request succeeds or denies with the gate's own
  error, and no async-safety error escapes; the loud
  `async def check_<field>_permission` rejection is retained on both the
  sync and async search surfaces.
- Combined source: an active search over a combined `get_queryset` result
  (direct-only and to-many plans) returns the rows the uncombined
  equivalent returns.
- Cache isolation: the same operation document executed twice with
  different `$search` variables, and two aliases with different search
  values in one operation — results and `totalCount` independent while
  the selection plan cache is reused. A nested `search: $s` runs under
  `strictness="raise"` in the orders inactive then active and active then
  inactive, with `null`, `""` and `" "` as the inactive value: no run reads
  the plan of the other state.
- A non-queryset consumer resolver with inactive (passes) and active
  (guard raises) search values; an actual async consumer resolver earning
  `_pipeline_async`'s search step through HTTP if the line is reachable
  in the example schema.
- Nested-connection search: correct results under the per-parent
  fallback, no dead cached window, strictness reporting behavior.
- Compatibility floor: the live production-shaped search reproduction runs
  under **Python 3.10 with an exact `Django==5.2.20` pin** (isolated venv
  per the matrix-testing rule — `Django>=5.2.20` resolves to the newest
  compatible release and proves nothing about the floor), through the real
  `/graphql/` path rather than import-only coverage, with the
  latest-Django CI job retained as the other end of the supported range.
  New code relies on no API added after Django 5.2.20 or in Python 3.11+
  (including convenience typing APIs without an existing project
  compatibility import).

Performance evidence (non-gating artifact, Slice 4): a PostgreSQL
before/after comparison of the arms' correlated `EXISTS` shape vs JOIN-plus-DISTINCT on
identical data and indexes — root cardinality and fan-out recorded, page
and count `EXPLAIN (ANALYZE, BUFFERS, FORMAT JSON)`, high- and
low-selectivity terms, direct-only / one to-many group / several
independent groups, warm/cold context and versions noted. No wall-clock
test gates — the artifact retains the evidence behind the permanent
compiler shape.

## Doc updates

- Update the glossary DB so
  [`Meta.search_fields`][glossary-metasearch_fields] reads "implemented on
  `main`; release pending the joint `0.1.2` cut" and regenerate
  `docs/GLOSSARY.md` (Decision 10); README/docs README, GOAL/TODAY, and
  `CHANGELOG.md` release status stay untouched for card 064's joint cut.
- The spec/public docs state the contracts explicitly: a relation path
  runs as the branch chain it spells, and a related row the hop target
  type's `get_queryset` hides or a walked `RelatedFilter(queryset=...)`
  excludes behaves exactly like no related row (Decision 12); search honors FilterSet
  field-permission gates and a filterset-less type's search is
  visibility-gated only (Decision 13); declared paths need not be exposed
  output fields — a declaration over an unregistered related model is an
  explicit data-discovery grant; whole-phrase semantics and raw
  surrounding-whitespace behavior; the `SEARCH_MAX_LENGTH` cap; top-level
  `search:` only (no nested filter spelling) with migration guidance from
  django-graphene-filters; the borrowing/migration documentation states
  **both intentional DRF `SearchFilter` divergences together** —
  whole-input phrase semantics instead of whitespace-split term-AND
  (Decision 4), and static type-definition scope instead of
  `get_search_fields(view, request)` action/request dynamism
  (Decision 14), including Decision 14's multi-type mechanics for
  porting an action-dependent policy (`Meta.primary`, separate FilterSet
  subclasses, explicit GlobalID strategy) — so future maintainers cannot
  accidentally import DRF
  term splitting or dynamic scoping while pursuing "DRF first"
  ([`GOAL.md`][goal] promises a DRF-shaped, Meta-driven developer
  experience, not byte-for-byte `SearchFilter` parity); the
  nested-connection per-parent fallback and
  strictness behavior; leading-wildcard `icontains` generally needs a
  PostgreSQL trigram index for selective text lookup (row preservation
  and text-indexability are separate concerns).
- `docs/TREE.md`: regen after `filters/search.py` lands (module docstring
  required by the renderer).
- `examples/fakeshop/test_query/README.md`: update the suite
  descriptions for the new live search coverage (the products
  activations, the library to-many and loan reverse-FK surfaces) so the
  tier guide stays accurate.
- `KANBAN.md` / `KANBAN.html`: card flip via DB + regen only.
- **Slice-0 fold-in audit (the opener's card-owned bookkeeping,
  enumerated so no item can be silently dropped OR silently redone).**
  All three are already in the tree; Slice 5 re-verifies each is
  present and still accurate, and does not rewrite what is already
  correct:
  1. `docs/TREE.md` carries `optimizer/predicates.py` and
     `tests/optimizer/test_predicates.py`; the Slice 5 regen for
     `filters/search.py` re-renders them from the tree, so the check is
     that their one-line descriptions still read true.
  2. `examples/fakeshop/test_query/README.md` describes the Part 1 live
     coverage (the loan reverse-FK surface, the flat-leaf regressions);
     Slice 5 appends the search coverage rather than replacing those
     paragraphs.
  3. `docs/GLOSSARY.md#filterset` carries the row-preserving
     multiset-contract paragraph; Slice 5's only glossary write is the
     [`Meta.search_fields`][glossary-metasearch_fields] status move
     above.
  What Slice 5 still owes on top of the three: the `KANBAN.md` fold-in for
  the shipped multiset-contract change (card flip + regen, above).

## Risks and open questions

- **Term-splitting divergence (Decision 4).** The card pins whole-input
  phrase semantics; upstream ships DRF-style term-AND. Preferred answer
  for `0.1.2`: phrase semantics (card-pinned, conservatively widenable).
  Fallback if the maintainer wants upstream fidelity: adopt term-AND
  before first release of the surface — it must be decided before `0.1.2`
  ships because the two differ user-visibly on multi-word input and
  switching later is a semantic break.
- **Prefix ownership (Decision 5).** Card 063 rejects shortcut-prefixed
  declarations. Card 064 must decide which shortcuts ship, pin the migration
  contract, and define the `@` backend guard before accepting any of them.
- **Joint-cut re-sequencing (Decision 10).** If `TODO-BETA-064-0.1.2` is
  descoped/retargeted after this card ships, the `0.1.2` cut ownership
  returns to this card as a post-ship follow-up; the maintainer owns that
  call.
- **`EXISTS` vs JOIN-plus-DISTINCT performance regime (Decision 7).** N
  independent arms' nested correlated `EXISTS` OR'd over a large,
  low-selectivity root set can lose to one N-way JOIN + DISTINCT on some
  planners (the filter side's PostgreSQL 16 measurements in the
  spec-027 rationale's "Restriction shape: measured" cover single
  restrictions, not an N-arm OR). No
  escape hatch ships in `0.1.2` (a `Meta.search_strategy` key stays in
  reserve); the call is deferred until a real workload demonstrates the
  regime — but the Slice 4 PostgreSQL plan artifact retains the evidence
  either way. Tests gate SQL structure, never wall-clock.
- **Visibility-derivation cost (Decision 12).** Each hop target with a
  registered type derives its visible rows once per hop and alias per
  active search request.
  The derivation is lazy queryset construction (no extra round trip when
  composed as a subquery constraint), but a consumer hook that does its
  own I/O pays that cost per request — the same contract the FilterSet's
  related-visibility derivation already carries. Documented, not gated.
- **Nested-connection fallback (Decision 6 / Edge cases).** Search-bearing
  nested connections fall back per parent under the current optimizer,
  inheriting the documented sidecar N+1. If strictness=`raise` makes
  nested search effectively unusable for a consumer, that is by design
  until nested sidecar batching (`TODO-BETA-071-0.1.6`) lands; documented
  explicitly.
- **List-field / node-field search.** The card scopes `search:` to
  connection fields. Whether [`DjangoListField`][glossary-djangolistfield]
  should grow the same argument is left open; nothing in this design
  precludes it (the step is field-agnostic), but it is not
  `0.1.2` work and no card currently owns it.

## Out of scope (explicitly tracked elsewhere)

- Ranked / weighted / trigram full-text search and the `^` / `=` / `@` / `$`
  shortcut parity decision — `TODO-BETA-064-0.1.2` (depends on this card;
  owns the `0.1.2` cut).
- The generalized deferred-key promotion sweep and
  [`Meta.aggregate_class`][glossary-metaaggregate_class] /
  [`AggregateSet`][glossary-aggregateset] — the aggregation card
  `TODO-BETA-065-0.1.3`.
- [`FieldSet`][glossary-fieldset] /
  [`Meta.fields_class`][glossary-metafields_class] composition — spec-061
  (`TODO-BETA-061-0.1.1`; ships before this card).
- The Relay `node` / `nodes` root entry points and the connection
  `totalCount` opt-in — `TODO-BETA-069-0.1.5` (the product-catalog root
  schema is already live; this card's Slice 4 owns only the
  `search_fields` activations).
- Nested-connection search batching — `TODO-BETA-071-0.1.6` (nested
  sidecar batching, [`spec-071`][spec-071]).
- A dedicated search permission hook — no owning card; Decision 13 pins
  the contract.
- [`Meta.choice_enum_names`][glossary-metachoice_enum_names] and the
  `0.1.4` line — untouched.

## Definition of done

- [ ] `docs/SPECS/spec-063-search_fields-0_1_2.md` (this file) is the card's
  spec of record.
- [ ] `filters/search.py` ships `apply_search_sync` / `apply_search_async`
  / `build_search_path_plan` / `active_search` / `SEARCH_MAX_LENGTH`;
  prefix/duplicate/padded declarations fail loudly and the
  `filters/sets.py` TODO reminder is deleted.
- [ ] `Meta.search_fields` validates at declaration (shape) and finalize
  (one strict plan builder, assign-after-success), lands on
  `DjangoTypeDefinition`, and is promoted to `ALLOWED_META_KEYS`.
- [ ] Every connection field serving a declaring type carries a nullable
  `search: String` argument that produces the OR'd predicate
  row-preserving — direct paths as plain `Q`s, every relation path as its
  branch chain's correlated `EXISTS` through
  `optimizer/predicates.py::related_rows_exist` over each hop's visible
  rows, no search-driven `.distinct()` or outer fan-out, root `alias_map`
  free of membership joins — post-visibility, intersecting with `filter:`.
- [ ] Relational search is visibility-aware through the filter side's
  visible-row restriction — declared hops read by
  `walk_declared_relation_path` with their bound-owner type and
  `queryset=` scope, undeclared hops typed by `relation_target_type` and
  scoped only by a type with its own `get_queryset`, as the filter side
  reads them, a root re-entry scoped by both the resolved
  type and the exact owner, the hop derivation lifted off the filter set and
  shared, no second visibility mechanism (Decision 12) — and honors
  FilterSet permission gates through `relation_path_gates` (Decision 13),
  with live anonymous/staff, hidden-related-row, hidden == absent, walked
  `queryset=`, undeclared-hop, and filter-twin parity proofs.
- [ ] Five load-bearing mechanisms are in code and tests:
  same-related-row compilation by the target-side fold (the terminal
  filters the deepest hop's visible rows; leak counterexample live), exact-owner visibility for
  root-model re-entry (secondary-type regression), the
  `sync_to_async` gate boundary on the async pipeline, the
  named path-driven permission-plan helper built after
  `filterset_binder`, and the cycle-safe `utils/connections.py` home for
  `active_search` (lazy-subpackage import pin extended).
- [ ] Search scope is immutable and type-definition-wide (Decision 14);
  the reverse-FK production reproduction (shared Part 1 fixture) and
  the row-boundary phrase oracle pass live with exact ordered IDs,
  `totalCount`, and page boundaries; the borrowing docs state both DRF
  `SearchFilter` divergences together.
- [ ] The `SEARCH_MAX_LENGTH` cap, search over a combined source, and
  active-search guard threading are live-tested.
- [ ] `tests/filters/test_search_fields.py` + `tests/test_connection.py`
  cover the package-internal matrix (plan builder, SQL shape on a plain
  root, multi-DB, multi-type exact owner, guard threading); the live tier
  covers every reachable behavior per the Test plan, including the
  library to-many proof over `allLibraryGenresConnection`.
- [ ] The two subsystems are proven independent: with an active to-many
  search the `OptimizationPlan` is identical to the no-search plan and
  carries no request value, the live `search` + selected-relations case
  matches its no-search control on query count and
  `select_related` / `prefetch_related` work, and search composes onto
  consumer `.only()` / `.defer()` querysets without widening the deferred
  set or adding a selected column (every arm's `EXISTS` is a `WHERE`
  condition).
- [ ] The non-gating PostgreSQL plan-evidence artifact is retained.
- [ ] The exact compatibility floor is proven: the live production-shaped
  search reproduction passes under Python 3.10 + `Django==5.2.20`, and
  the latest-Django job stays green.
- [ ] Slice 5 card-local docs updated; GLOSSARY moves to the precise
  intermediate status; the three Slice-0 fold-in obligations are audited
  present and accurate (`docs/TREE.md`
  predicate modules, `test_query/README.md` Part 1 paragraphs,
  `GLOSSARY.md#filterset` multiset contract) rather than dropped or
  rewritten; no release-cut artifact is changed.
- [ ] **No release-cut edit** — the `0.1.2` triplet, README shipped-surface
  moves, and CHANGELOG entry belong to the
  `TODO-BETA-064-0.1.2` joint cut (Decision 10).

<!-- LINK DEFINITIONS -->

<!-- Root -->
[agents]: ../../AGENTS.md
[goal]: ../../GOAL.md

<!-- docs/ -->
[glossary]: ../GLOSSARY.md
[glossary-aggregateset]: ../GLOSSARY.md#aggregateset
[glossary-apply_cascade_permissions]: ../GLOSSARY.md#apply_cascade_permissions
[glossary-configurationerror]: ../GLOSSARY.md#configurationerror
[glossary-cookbook-parity]: ../GLOSSARY.md#cookbook-parity
[glossary-definition-order-independence]: ../GLOSSARY.md#definition-order-independence
[glossary-djangoconnectionfield]: ../GLOSSARY.md#djangoconnectionfield
[glossary-djangolistfield]: ../GLOSSARY.md#djangolistfield
[glossary-djangotype]: ../GLOSSARY.md#djangotype
[glossary-fieldset]: ../GLOSSARY.md#fieldset
[glossary-filter_input_type]: ../GLOSSARY.md#filter_input_type
[glossary-filterset]: ../GLOSSARY.md#filterset
[glossary-finalize_django_types]: ../GLOSSARY.md#finalize_django_types
[glossary-get_queryset-visibility-hook]: ../GLOSSARY.md#get_queryset-visibility-hook
[glossary-joint-version-cut]: ../GLOSSARY.md#joint-version-cut
[glossary-live-first-coverage-mandate]: ../GLOSSARY.md#live-first-coverage-mandate
[glossary-metaaggregate_class]: ../GLOSSARY.md#metaaggregate_class
[glossary-metachoice_enum_names]: ../GLOSSARY.md#metachoice_enum_names
[glossary-metaexclude]: ../GLOSSARY.md#metaexclude
[glossary-metafields]: ../GLOSSARY.md#metafields
[glossary-metafields_class]: ../GLOSSARY.md#metafields_class
[glossary-metafilterset_class]: ../GLOSSARY.md#metafilterset_class
[glossary-metaorderset_class]: ../GLOSSARY.md#metaorderset_class
[glossary-metasearch_fields]: ../GLOSSARY.md#metasearch_fields
[glossary-orderset]: ../GLOSSARY.md#orderset
[glossary-relatedfilter]: ../GLOSSARY.md#relatedfilter
[glossary-single-upstream-parity]: ../GLOSSARY.md#single-upstream-parity

<!-- docs/SPECS/ -->
[fieldset-redaction]: spec-061-fieldset-0_1_1.md#decision-9--cascade-first-composition--field-gates-never-see-hidden-rows
[search-terms]: appx/spec-063-search_fields-0_1_2-terms.csv
[spec-060]: spec-060-graph_substrate-0_1_1.md
[spec-071]: spec-071-structural_templates-0_1_6.md

<!-- docs/builder/ -->

<!-- django_strawberry_framework/ -->

<!-- tests/ -->

<!-- examples/ -->

<!-- scripts/ -->

<!-- .venv/ -->

<!-- External -->
[django-spanning-multivalued]: https://docs.djangoproject.com/en/6.0/topics/db/queries/#spanning-multi-valued-relationships

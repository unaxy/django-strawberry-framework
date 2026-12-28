# Spec: Boundary hardening + system-wide DRY squeeze — enforce the optimizer/core seams inside one distribution, then compress ~1,100–1,300 duplicated lines across four verified axes

Planned for `0.0.15` (card `TODO-ALPHA-055-0.0.15`); **this card shares the
`0.0.15` line with five others (`050` list-field arguments, `051` input
field naming, `052` parity-gap closure, `053` debug extraction, `054` the `get_queryset`
relation info) and, landing last, owns
the joint version bump for the line**
([Decision 11](#decision-11--joint-0015-cut--slice-5-owns-the-version-bump)).
This card is a **maintainability card**: it ships no new consumer feature
(the one consumer-visible artifact is the packaging-extras advertisement,
[Decision 5](#decision-5--packaging-extras-advertise-the-existing-soft-dependency-seams)).
Its purpose is to make the package materially easier to hold in one head, by
doing two things in sequence:

1. **Boundary hardening ("the not-splitting alternative").** The maintainer
   considered splitting the package (standalone optimizer distribution).
   Investigation rejected the split
   ([Decision 1](#decision-1--no-package-split--the-boundary-becomes-formal-not-physical)):
   the optimizer is bidirectionally fused to the type system, and ecosystem
   precedent (strawberry-django-plus absorbed INTO strawberry-django;
   graphene-django-optimizer stagnant at ~120k downloads/month with no
   maintenance) shows framework-coupled optimizers fail as standalone
   packages. Instead, the architectural instinct is honored **inside one
   distribution**: the optimizer's inward-facing API is promoted to a
   deliberate surface ([Decision 4](#decision-4--promote-the-optimizers-inward-facing-api)),
   the dependency architecture is enforced mechanically by `import-linter`
   contracts in CI ([Decision 3](#decision-3--import-linter-owns-boundary-enforcement)),
   and the existing [soft dependency][glossary-soft-dependency] seams are
   advertised as pip extras.
2. **A system-wide DRY squeeze.** Four parallel audits (the sets family, the
   inputs/converters family, the resolvers family, root+optimizer+utils)
   produced **32 verified consolidation candidates totaling ~1,100–1,300
   source lines**, phased mechanical → structural → contract-level, plus a
   recorded do-not-touch ledger of deliberate duplication so future passes
   do not re-litigate
   ([Decision 8](#decision-8--the-deliberate-duplication-ledger-is-part-of-the-deliverable)).
   The maintainer's standing directive for this card: maximal DRY even at
   small performance cost — and the audits confirmed the whole plan avoids
   the documented hot loops, so the measured cost is expected to be ~zero
   ([Decision 9](#decision-9--phase-sequencing-and-hot-path-exclusions)).

Two deliberate behavior changes ride the squeeze, both maintainer-approved in
advance: the plain-form mutation pipeline runs inside the transactional
auth-alias isolation every other flavor has — **this one is built**
([Decision 6](#decision-6--close-the-plain-form-alias-guard-gap)) — and
`editable_input_fields` inherits the shared field-name normalization
strictness, also built ([Decision 10](#decision-10--editable_input_fields-rides-the-shared-spine-strictness-tightening-accepted)).
Every other consolidation is behavior-preserving by construction, with
test-pinned error strings preserved **byte-identical**
([Decision 7](#decision-7--error-string-byte-preservation-policy)).

Status: **PARTIALLY BUILT** (the checklist boxes stay unticked; this line is
the truth). Built: C1 (`_run_delete` via the `tail_step` seam), C2 (the
plain-form flavor rides the skeleton through
`forms/resolvers.py::_run_form_pipeline_sync`, so Decision 6's alias guard
applies; its live-coverage obligation remains to verify), C3 (the filter
convert/normalize pair walks one kind table through
`filters/inputs.py::_dispatch_filter_kind`), C5 (`bind_write_declarations`), C6
(`_consume_fallback`), C10 (`mutations/inputs.py::model_column_write_annotation` and
`model_column_write_kind`, read by the model and form generators and, for relation and file
columns, by the serializer converter), C11 (the orphan formatter's family words passed per
`types/finalizer.py::_SidecarBindingSpec`), C13 (`editable_input_fields` on
`resolve_effective_fields`), C12 (no underscore alias re-exports in
`optimizer/`), B1 (as `ActiveInputPermissionMixin` +
`SetInputTraversal`), B3 (`relation_id_scalar`, `name_set_input_type_name`),
B2's metaclass merge (`write_mixins.py::DjangoMutationMetaclass`) and
logic-operator flatten (`filters/inputs.py::LogicOperatorDescriptor`),
B4's `open_write_pipeline`, substituted-row helper
(`utils/write_transaction.py::reject_substituted_row`), pre_save guard
(`utils/write_transaction.py::make_cross_alias_save_guard`) and resolver
entries (`mutations/resolvers.py::make_resolver_entry`), B5's `require_subclass` /
the `(name, depth)`-keyed fragment visit in
`optimizer/extension.py::_walk_cache_relevant_vars` / the sidecar gate in
`_validate_meta` / the schema-config accessor
(`utils/typing.py::schema_config_from_info`) / the Relay-Node gate
(`types/base.py::_require_relay_shape`) /
`types/resolvers.py::_attach_generated_resolvers`, and D1–D3.
B5's Relay page bound (`utils/connections.py::assert_relay_pagination_bound`) and keyset
context (`keyset.py::declared_cursor_state_for_definition`), and C4
(`utils/inputs.py::make_input_namespace` and `make_set_input_namespace`), are built too.
Outstanding (absent from the tree): all of Slice 1 (no `import-linter`, no
extras block), `slot_child_selections`, `_graphql_surface_names`, and C9's budgeted-walk primitive.
Slice 1 A0's re-baseline covers the checklist itself, not only the line totals.
Five slices: Slice 1 (**boundary hardening**: optimizer surface promotion,
`import-linter` contracts wired into CI/pre-commit, packaging extras),
Slice 2 (**mechanical DRY batch** — ~450–550 lines, all
provably-coinciding behavior), Slice 3 (**structural DRY batch** —
~500–600 lines, including the two write-skeleton folds and the filter
dispatch-table unification), Slice 4 (**contract-level DRY** — the
single-window planner unification, the walker dual-contract retirement, the
model relation-decoder re-expression), Slice 5 (**docs fold-in + the joint
`0.0.15` version cut + card wrap**).

Permission caveat: `AGENTS.md` prohibits `CHANGELOG.md` edits without
explicit permission; this spec's Slice 5 grants that permission for the
`0.0.15` release entry — which covers every card on the line as well as
this card's work — and no earlier slice touches it.

---

## Key glossary references

Terms this spec relies on (statuses per [`docs/GLOSSARY.md`][glossary]):

- [`FilterSet`][glossary-filterset], [`OrderSet`][glossary-orderset] — the
  query-side set family whose thin-delegate layer Slice 2 absorbs.
- [`DjangoMutation`][glossary-djangomutation],
  [`DjangoFormMutation`][glossary-djangoformmutation],
  [`DjangoModelFormMutation`][glossary-djangomodelformmutation],
  [`SerializerMutation`][glossary-serializermutation] — the write-side set
  family riding the shared skeleton.
- [`DjangoType`][glossary-djangotype],
  [`finalize_django_types`][glossary-finalize_django_types] — the type
  system whose `DjangoTypeDefinition` is the optimizer's input contract.
- [`DjangoOptimizerExtension`][glossary-djangooptimizerextension],
  [`OptimizerHint`][glossary-optimizerhint],
  [Connection-aware optimizer planning][glossary-connection-aware-optimizer-planning],
  [Plan cache][glossary-plan-cache], [Strictness mode][glossary-strictness-mode],
  [FK-id elision][glossary-fk-id-elision] — the optimizer surfaces the
  boundary work formalizes and the contract-level slice touches.
- [`DjangoConnection`][glossary-djangoconnection] — owner of the connection
  dispatch tails Slice 3 unifies.
- [Soft dependency][glossary-soft-dependency],
  [Hard dependency][glossary-hard-dependency],
  [`require_optional_module`][glossary-require_optional_module] — the
  existing seams the extras advertise.
- [Input type generation][glossary-input-type-generation],
  [Scalar field conversion][glossary-scalar-field-conversion],
  [Choice enum generation][glossary-choice-enum-generation],
  [`filter_input_type`][glossary-filter_input_type],
  [`order_input_type`][glossary-order_input_type],
  [`Upload` scalar][glossary-upload-scalar] — the conversion pipelines the
  inputs axis consolidates around.
- [Per-field permission hooks][glossary-per-field-permission-hooks],
  [`request_from_info`][glossary-request_from_info] — the permission plumbing
  behind the query-side delegate absorption.
- [`FieldError` envelope][glossary-fielderror-envelope] — the error contract
  every resolver consolidation must preserve byte-identically.
- [Multi-database cooperation][glossary-multi-database-cooperation] — the
  alias-guard machinery the plain-form flavor joins.
- [Relation handling][glossary-relation-handling],
  [Relay Node integration][glossary-relay-node-integration],
  [`Ordering`][glossary-ordering] — surfaces cited by individual candidates.
- [`ConfigurationError`][glossary-configurationerror] — the raise type shared
  by the validator/walker helpers being hoisted.
- [Joint version cut][glossary-joint-version-cut],
  [Live-first coverage mandate][glossary-live-first-coverage-mandate] — the
  release and test disciplines Slice 5 and the test plan follow.
- [Cookbook parity][glossary-cookbook-parity] — the constraint that decides
  whether a query-side delegate with no package-internal caller may be
  deleted or must be kept as documented surface; none exists
  ([Risks](#risks-and-open-questions)).

## Slice checklist

Each top-level item maps to one commit / PR. **Five slices.** The card is an
XL: four work packages spanning ~30 files, but each candidate is small and
independently verifiable; the weight is breadth, not depth.

- [ ] **Slice 1 — Boundary hardening (WP-A)**
  - [ ] **A0 re-baseline** (before any DRY slice acts): several candidates
        are built (see Status) and the audit figures predate the tree.
        Re-derive the outstanding candidate set from the tree, and
        re-measure the audit totals (the ~1,100–1,300 / 32-candidate
        estimate, the package size, and Decision 1's import closure)
        against the current tree, refreshing any candidate touching
        `utils/querysets.py` before Slices 2–4 act on it.
  - [ ] **A2 first** (it makes A1's contracts satisfiable): promote the
        optimizer's inward-facing API. `optimizer/__init__.py` exports, through
        one lazy table (Decision 4), the
        deliberate cross-boundary surface (the `_context` names consumed by
        `types/resolvers.py` and `connection.py`; the `extension` symbols
        consumed by `mutations/resolvers.py` and `connection.py`;
        `plans.resolver_key` / `plans.runtime_path_from_info`; the `plans` /
        `selections` symbols `connection.py` consumes;
        `plans.has_random_term`, which `list_field.py` consumes; the
        `predicates` symbols `filters/sets.py`, `filters/base.py` and
        `orders/sets.py` consume; `FieldMeta`; `OptimizerHint`)
        with a docstring naming it the package-internal contract. Retarget
        the consumer files; no behavior change.
  - [ ] **A1**: add `import-linter` to `[dependency-groups].dev`; configure
        `[tool.importlinter]` contracts (optimizer inward surface; no
        `optimizer._*` imports from outside; soft-dep subpackages are leaves;
        `utils/` independence). Wire into CI and `.pre-commit-config.yaml`.
  - [ ] **A3**: declare `[project.optional-dependencies]` extras — `drf`,
        `channels`, `keyset-encryption`, `debug-toolbar` — mirroring the dev
        group's floors. Runtime guards unchanged. README install section
        updated in the same commit (implemented-contract doc, not a
        release-status doc).
- [ ] **Slice 2 — Mechanical DRY batch (WP-B, ~450–550 lines)**
  - [ ] B1 query-side delegate absorption (built as
        `ActiveInputPermissionMixin` in `sets_mixins.py` + the
        `SetInputTraversal` descriptor in `utils/input_values.py`; no
        dead delegate is left to delete, see
        [Risks](#risks-and-open-questions)).
  - [ ] B2 write-side sets (metaclass merge, and/or/not flatten). The
        permission mixin it also named is closed: one `check_permission` body
        exists, and the form and auth classes bind it.
  - [ ] B3 inputs micro-hoists (`relation_id_scalar`,
        `name_set_input_type_name`, `optional_field_kwargs` fusion).
  - [ ] B4 resolvers micro batch (id coercion is closed, since every id path
        shares `coerce_field_value_or_none`; substituted-row helper,
        `open_write_pipeline`, shared pre_save cross-alias guard, kwargs
        resolver entries).
  - [ ] B5 root/optimizer/types small batch (`schema_config_from_info`,
        `assert_relay_pagination_bound`, `declared_cursor_state_for_definition`, the
        `(name, depth)`-keyed fragment visit in
        `optimizer/extension.py::_walk_cache_relevant_vars`,
        `_graphql_surface_names`, `_require_relay_shape`, the sidecar gate in `_validate_meta`,
        `_attach_generated_resolvers`, relay node-default routing,
        `require_subclass`).
- [ ] **Slice 3 — Structural DRY batch (WP-C, ~500–600 lines)**
  - [ ] C1 `_run_delete` folded onto the write skeleton (`tail_step` seam).
  - [ ] C2 the plain-form pipeline folded onto the skeleton
        (`forms/resolvers.py::_run_form_pipeline_sync`) —
        **the alias guard applies** ([Decision 6](#decision-6--close-the-plain-form-alias-guard-gap));
        remaining: verify/add live-tier coverage for the guarded path.
  - [ ] C3 filter converter/normalizer dispatch table (kills the two-ladder
        drift hazard).
  - [ ] C4 parked-globals unification (`make_input_namespace` /
        `make_set_input_namespace`).
  - [ ] C5 bind-drain merge (`bind_write_declarations`).
  - [ ] C6 connection dispatch tails → `_consume_fallback`.
  - [ ] C7 `slot_child_selections()` in `optimizer/selections.py`.
  - C8, a shared `__`-path walker, is rejected
        ([Decision 8](#decision-8--the-deliberate-duplication-ledger-is-part-of-the-deliverable)).
  - [ ] C9 iterative budgeted-walk primitive.
  - [ ] C10 column-backed conversion sharing (mutations+forms only).
  - [ ] C11 finalizer family-noun error formatters via `_SidecarBindingSpec`.
  - [ ] C12 underscore alias re-export blocks deleted (test retarget sweep).
  - [ ] C13 `editable_input_fields` onto `resolve_effective_fields`
        ([Decision 10](#decision-10--editable_input_fields-rides-the-shared-spine-strictness-tightening-accepted)).
- [ ] **Slice 4 — Contract-level DRY (WP-D, ~150 lines + doc debt)**
  - [x] D1 single-window planner scheme through `_divergent_key_windows`
        (payload map parameter; `{None: arguments}` on the shared-window
        path).
  - [x] D2 walker `_resolve_field_map` dual contract retired (FieldMeta
        fallback map).
  - [x] D3 model relation decoder re-expressed over the shared spine
        (`decode_provided_fields` rider; bind-stashed specs; handler map
        composed directly from the `*_into` primitives).
- [ ] **Slice 5 — Docs fold-in + the joint `0.0.15` cut + card wrap**
  - [ ] GLOSSARY/TREE/KANBAN fold-in per the completing-spec rules;
        `docs/GLOSSARY.md` status flips for anything this card shipped **and
        for every other card on the line** whose rows do not already read
        `shipped (0.0.15)` (card 050's do)
        ([Decision 11](#decision-11--joint-0015-cut--slice-5-owns-the-version-bump)).
  - [ ] The version triplet:
        `django_strawberry_framework/__init__.py::__version__` (the single
        version literal — `pyproject.toml` is `dynamic = ["version", "readme"]` and
        `uv.lock` records no version for the editable root package),
        `tests/base/test_init.py::test_version`, which compares the installed
        metadata with that literal, and the GLOSSARY package-version row.
        The literal and the row already read `0.0.15` for the open development
        line; Slice 5 verifies all three and moves none.
  - [ ] `CHANGELOG.md` `0.0.15` release notes under the existing
        `## [0.0.15] - Unreleased` heading, covering every card on the line,
        with every entry `CHANGELOGTODO.md` holds folded in and ticked there
        (permission granted by this slice).
  - [ ] Card flip to Done + `KANBAN.md`/`KANBAN.html` regeneration from the
        DB; `import_spec_terms` run.

## Problem statement

The package works under a `fail_under = 100` gate, but the maintainer
reports alignment fatigue: 13 subpackages plus the root modules, with
several families (sets, inputs, resolvers) that grew in parallel and
re-spell shared shapes. A package split was considered and rejected on
evidence. What remains is the real work the
split instinct was pointing at: the optimizer/core boundary exists only by
convention (private `optimizer._context` is imported from two subsystems;
nothing enforces the seam), and four subsystem axes carry verified
duplication that makes every cross-cutting change cost more than it should.

## Current state

- The optimizer imports `registry`, `keyset`, `exceptions`,
  `extensions/operation_state.py` (the per-operation binding base its
  extension derives from), ten `utils` modules, `conf` (in
  `nested_fetch.py`, `single_parent_fetch.py` and `nested_planner.py`) and
  `types/` (`walker.py` imports
  `types/definition.py::_class_has_custom_id_resolver` and
  `types/relay.py::implements_relay_node` / `_node_id_slot`; `extension.py` imports
  `types/definition.py::DjangoTypeDefinition`), all at module level; in the other direction `types/resolvers.py` and `connection.py`
  import the private `_context` module, `mutations/resolvers.py` and
  `connection.py` import optimizer internals through `extension`,
  `connection.py`, `types/resolvers.py` and `list_field.py` import `plans`,
  `connection.py` imports `selections`, `types/base.py` imports `field_meta`
  and `hints`, and `filters/sets.py`, `filters/base.py` and `orders/sets.py`
  import `predicates`. No mechanical check guards any of this.
- Soft dependencies (DRF, channels, cryptography, debug-toolbar) are guarded
  at runtime by `require_optional_module` but not advertised as pip extras.
- Prior DRY work already landed the big shared spines: the write pipeline
  skeleton (`mutations/resolvers.py::run_write_pipeline_sync`), the input-assembly substrate (`utils/inputs.py`), the query-side
  permission core (`utils/permissions.py` + `sets_mixins.py`), and the
  selection-walking home (`optimizer/selections.py`). The 32 candidates in
  this spec are what four fresh audits found still duplicated **after** those
  passes — plus the audits' verified-and-rejected ledger.
- The recurring DRY review cycle (workflow `docs/dry/DRY.md`, records under
  `docs/dry/`) is independent: it reviews one responsibility family at a
  time across the whole package; this card is the strategic pass over the
  four audited axes. Neither blocks
  the other.
- Card `DONE-044-0.0.14`
  ([`DjangoDebugExtension`][glossary-djangodebugextension]) shipped in the
  `0.0.14` joint cut; card `TODO-ALPHA-053-0.0.15`
  ([`docs/SPECS/spec-053-debug_extraction-0_0_15.md`][spec-053]) then **extracts
  that extension into the standalone `django-strawberry-debug` package**.
  This card is sequenced behind BOTH: by the time its slices run,
  `extensions/debug.py` is gone, `DjangoDebugExtension` is the directory's
  soft-dependency member
  (guarded re-export + `[debug]` extra; the two security extensions and
  `extensions/operation_state.py` remain hard dependencies), and
  the extras pattern of Decision 5 already has its first member
  ([Risks](#risks-and-open-questions)).

## Goals

- The optimizer/core dependency architecture is written down and enforced in
  CI — the split question becomes moot because the boundary is real.
- Consumers can `pip install django-strawberry-framework[drf]` (etc.) and get
  the soft-dependency floor pinned for them.
- ~1,100–1,300 duplicated source lines removed across the four audited axes,
  with every consolidation either provably behavior-preserving or explicitly
  decision-pinned as a behavior change.
- Two invariants strengthened as side effects (both built with the
  skeleton folds): the delete and plain-form
  mutation paths inherit all write-skeleton hardening automatically,
  and the auth-alias guard is uniform across all mutation flavors — the
  remaining obligation is coverage verification, not code.
- One live drift hazard eliminated (the filter dispatch ladder pair).
- The deliberate-duplication ledger recorded so future DRY passes don't
  re-litigate settled non-candidates.

## Non-goals

- **No package split.** Rejected on evidence; see Decision 1.
- **No new consumer-facing feature.** The extras are packaging metadata over
  existing behavior; no runtime surface changes except the two pinned
  behavior changes (Decisions 6 and 10).
- **No hot-path refactoring.** `_IndexedList.append_unique`,
  `included_field_selections`, `_merge_aliased_selections`, and the
  resolver bodies (`forward_resolver` / `many_resolver`) are out of bounds.
- **No docstring-thinning campaign.** The audits observed that ~51% of the
  package is prose; reducing prose is not this card (consolidations that
  delete duplicated docstrings alongside duplicated code are fine).
- **No test-suite DRY pass.** Intentional repetition in tests stays
  (docs/dry/DRY.md ground rule).

## Borrowing posture

- **`import-linter`** (external tool) supplies the boundary contracts —
  `layers`, `forbidden`, and `independence` contract types cover all four
  seams; no hand-rolled AST walker.
- **DRF / django-filter idioms**: the audits checked whether upstream
  machinery could replace hand-rolled code. Verdicts to carry into
  implementation: `sets_mixins.py::collect_related_declarations` is
  deliberately **stronger** than Django's `DeclarativeFieldsMetaclass`
  (diamond-tombstone reconciliation) — replacing it would regress; the
  permission-classes machinery already matches DRF's
  `APIView.check_permissions` shape; the one genuinely DRF-shaped remaining
  move is the dispatch-table style (`@convert.register`, already in-house as
  `utils/converters.py::convert_with_mro` for the write converters and as
  `filters/inputs.py::_dispatch_filter_kind` for the filter ladders, C3).

## User-facing API

The only consumer-visible additions are the extras:

```
pip install django-strawberry-framework[drf]
pip install django-strawberry-framework[channels]
pip install django-strawberry-framework[keyset-encryption]
pip install django-strawberry-framework[debug-toolbar]
```

Each extra pins the same floor the dev group already tests against. Absence
behavior is unchanged: the [`require_optional_module`][glossary-require_optional_module]
guards still raise the same install-hint errors when the module is missing.
Everything else in this card is package-internal.

## Architectural decisions

### Decision 1 — No package split — the boundary becomes formal, not physical

**Decision**: the package stays one distribution. The considered split
(standalone optimizer package, core depending on it) is rejected.

**Evidence**: (a) the optimizer's minimal import closure (re-measured at
Slice 1 A0) includes `registry`, `keyset`, `extensions/operation_state.py`,
and — via
`utils/querysets.py` — the mutation write pipeline
(`utils/write_transaction.py`); (b) the optimizer's input contract IS the
type system (`optimizer/walker.py` plans via `registry.get_definition`,
which returns the `types/definition.py::DjangoTypeDefinition` objects
collected when a [`DjangoType`][glossary-djangotype] class is
created), so no external consumer could feed it; (c) reverse coupling is
wide and partly private (`types/resolvers.py` and `connection.py` import
`optimizer._context`; `mutations/resolvers.py` and `connection.py` import
`optimizer.extension`, and `connection.py` also `plans` and `selections`
internals);
(d) ecosystem precedent
is uniformly against it — strawberry-django's optimizer was absorbed FROM a
separate package (strawberry-django-plus, 2023, ~8x perf gain credited to
unification), graphene-django-optimizer is heavily used but unmaintained,
join-monster is dead, and the one standalone strawberry optimizer attempt
died at 8 stars.

**Alternatives rejected**: 2-way split as proposed (no standalone audience;
private modules become public API; doubled release machinery); split at the
soft-dep seams (`rest_framework` → sibling package — architecturally clean
but buys nothing the extras don't); 3+ way core/types/optimizer split (the
LangChain coordination tale); monorepo-multi-wheel (least-bad mechanics,
still no audience, pip in-place upgrade hazard).

### Decision 2 — Card scope: maintainability only; consumer surface frozen

This card deliberately ships no new feature. Scope is (a) boundary
enforcement, (b) packaging metadata, (c) code compression with two pinned
behavior changes. Anything discovered mid-slice that would grow consumer
surface gets carded separately, not absorbed.

### Decision 3 — `import-linter` owns boundary enforcement

**Decision**: add `import-linter` as a dev-group dependency; declare
contracts in `pyproject.toml` `[tool.importlinter]`; run `lint-imports` in CI
and pre-commit. Maintainer-selected over a repo-local script.

Each contract sets `allow_indirect_imports`, so it checks direct imports only.
A `forbidden` contract follows import chains by default, and three of these
could then never pass: `registry`, which contract 1 allows, imports
`types.relay` inside a function; `utils.querysets` reaches `types` the same
way (contract 4); and once `optimizer/__init__.py` exports the `_context`
names, every module that imports `optimizer` reaches `optimizer._context`
through it (contract 2). What the contracts then prove is that no module names
a forbidden one, not that importing it loads none.

Contracts (initial set):

1. **Optimizer inward surface** (`forbidden`):
   `django_strawberry_framework.optimizer` may not import
   `types`, `mutations`, `forms`, `filters`, `orders`, `rest_framework`,
   `connection`, `auth`, `extensions`, `middleware`, `testing`. (Allowed by
   omission: `registry`, `keyset`, `exceptions`, `conf`, `utils`, the root
   logger.) Five existing module-level edges collide with this list and must be
   sanctioned or removed before the contract is green: the imports of
   `extensions/operation_state.py` in `optimizer/extension.py` and
   `optimizer/_context.py`, `optimizer/extension.py`'s import of
   `types/definition.py::DjangoTypeDefinition`, and `optimizer/walker.py`'s
   imports of `types/definition.py::_class_has_custom_id_resolver` and
   `types/relay.py::implements_relay_node` / `_node_id_slot`. The root `relay`
   module is on neither list, and the optimizer does not import it.
2. **Private-module protection** (`forbidden`): no module outside
   `django_strawberry_framework.optimizer` imports
   `django_strawberry_framework.optimizer._context` (generalize to
   `optimizer._*` as further private modules appear). Satisfiable only after
   Decision 4 lands — sequence A2 before A1 inside Slice 1.
3. **Soft-dep leaves** (`forbidden`): core subpackages may not import
   `rest_framework`, `middleware`, `extensions`, or `testing` (matching the
   existing `require_optional_module` discipline; `testing` is a leaf by
   design). For `extensions` the contract names the external
   `django_strawberry_debug` package, not the subpackage: card `053`'s
   extraction, which lands first, deletes `extensions/debug.py` and leaves the
   guarded re-export in `extensions/__init__.py`, the one module that may
   import that package, while `extensions.error_policy` /
   `extensions.resource_policy` stay hard imports of the package root and
   `schema.py`.
4. **`utils` independence** (`forbidden`): `django_strawberry_framework.utils`
   imports no feature subpackage (`exceptions`, the root `resource_policy`
   module — `utils/connections.py` imports `effective_bound` /
   `policy_from_info` at module level — the root `conf` and `registry` modules, also imported at module level,
   and stdlib/Django only), with
   exactly one sanctioned import whitelisted via the contract's
   `ignore_imports`: `utils/write_values.py` imports the write side's GlobalID
   decode from `types/relay.py` at module level, for
   `utils/write_values.py::type_check_relation_id` and
   `utils/write_values.py::decode_visible_relation_ids`. It closes no load
   cycle, since only the write flavors import `utils/write_values.py`.
   One existing module-level edge collides with the contract and must be
   sanctioned or removed before it is green: `utils/permissions.py`'s import
   of `types/definition.py::DjangoTypeDefinition`.
   `FieldError` / `NON_FIELD_ERROR_KEY` are defined in `utils/errors.py`
   itself (`FieldError` re-exported by the `mutations` package and the package
   root), so the shared error
   constructors import nothing from `mutations`.
   TYPE_CHECKING-only upward imports (`utils/write_transaction.py` ->
   `write_mixins`; `utils/querysets.py` -> `filters` / `orders`;
   `utils/querysets.py`, `utils/inputs.py`, `utils/permissions.py`,
   `utils/write_values.py` -> `types`; `utils/inputs.py`,
   `utils/permissions.py` -> `sets_mixins`) are covered by the
   type-checking-import exclusion (see Risks).

**Alternative rejected**: `scripts/check_import_boundaries.py` in the
existing repo-tooling style — zero new dependencies but we'd own the import
graph edge cases (TYPE_CHECKING blocks, in-function imports, string
references) that import-linter already handles.

### Decision 4 — Promote the optimizer's inward-facing API

**Decision**: the symbols other subsystems legitimately consume become the
optimizer's declared package-internal contract, exported from
`optimizer/__init__.py` with a docstring naming them as such. The exports are
one lazy [PEP 562][glossary-pep-562-lazy-export] `__getattr__` table that holds
every name, `DjangoOptimizerExtension` included. An eager re-export makes the
package unimportable: `optimizer/__init__.py` would load `extension`, which
loads `types/`, whose modules then read `FieldMeta` and `OptimizerHint` off the
half-built `optimizer`. Import order does not save it, and neither does keeping
those two names, or the extension alone, eager. Verified
consumer inventory to cover: the `_context` names
(`active_strictness`, `fk_id_elision_keys`, `planned_resolver_keys`,
`relation_is_optimizer_scoped`, `stashed_strictness`) used by
`types/resolvers.py`, and `_context.planned_window` used by `connection.py`;
`plans.resolver_key` / `plans.runtime_path_from_info`;
`plans.has_random_term` (used by `list_field.py`);
`extension.apply_connection_optimization` (used by `mutations/resolvers.py`
and `connection.py`), `extension.apply_connection_optimization_async` and
`extension._raw_resolve_info` (used by `connection.py`) and
`extension.mutation_payload_child_selections`
(used by `mutations/resolvers.py`); the `plans` / `selections` symbols
`connection.py` uses; `predicates.correlated_inner_root`,
`predicates.related_rows_exist`, `predicates.correlates_related_rows`,
`predicates.refuse_rebound_annotations`,
`predicates.resolving_filtered_relations` and
`predicates._enforces_reference` (used by `filters/sets.py`),
`predicates.carries_field` (used by `filters/base.py`) and
`predicates.visible_row_exists` / `predicates.visible_value` /
`predicates.correlates_joined_rows` (used by `orders/sets.py`), with
`tests/filters/test_sets.py` and `tests/optimizer/test_predicates.py`
importing the module directly (the latter including the private `_condition_names`, which stays outside the contract);
`field_meta.FieldMeta`; `hints.OptimizerHint`; the optimizer `logger`. Lazy export + retarget; no
symbol moves, no behavior change. A test imports each public entry point of the
package in a fresh interpreter. After this, contract 2 of Decision 3 is
enforceable.

**Alternative rejected**: moving the shared symbols out of the optimizer
into a neutral module — churns every `path::QualifiedName` doc reference
for no gain; the export achieves the same seam without relocation.

### Decision 5 — Packaging extras advertise the existing soft-dependency seams

**Decision**: `[project.optional-dependencies]` gains `drf`, `channels`,
`keyset-encryption`, `debug-toolbar`, each pinning the floor the dev group
already installs. Card `053`'s extraction, which lands first, creates the block
with the `debug` extra (`django-strawberry-debug`); this card adds the
remaining four members to the same pattern. `[project].dependencies` is
untouched; the runtime guards are untouched; absence tests (the
`sys.modules[name] = None` sentinel shape in `tests/_soft_dependency.py`) are
untouched. This is metadata, not behavior.

### Decision 6 — Close the plain-form alias-guard gap

**Decision** (maintainer-approved, built): the plain-form pipeline rides the
shared skeleton (C2) and runs inside `pipeline_alias_guard` +
`authorization_phase` like every other flavor, rather than parameterizing
the guard off. `forms/resolvers.py::_run_form_pipeline_sync` serves both
form bases and routes every flavor through `run_write_pipeline_sync`, which
opens the guard and the authorization phase unconditionally.
Plain-form mutations' permission classes run inside the same
transactional auth-alias isolation
([Multi-database cooperation][glossary-multi-database-cooperation]) as
model / ModelForm / serializer mutations. What remains of C2 is the
coverage obligation: verify (or add) live-tier coverage for the
guarded path.

**Rationale**: an exemption would be a non-uniform security posture with
nothing to defend it. A uniform invariant is worth the small behavior
change (auth-alias statements in plain-form permission checks are
force-rolled-back, exactly as elsewhere).

**Alternative rejected**: preserving the exemption via a guard flag —
perpetuates a non-uniform security posture and adds a mode flag, the
anti-pattern docs/dry/DRY.md warns about.

### Decision 7 — Error-string byte-preservation policy

Every consolidation that touches a raise site must render the existing
message **byte-identically** — wording differences between families become
parameters (family noun, spec citation tail, accessor name), never averaged
prose. The existing pinned tests are the enforcement mechanism; a
consolidation that requires editing an error-string assertion is wrong until
a Decision here says otherwise (Decisions 6 and 10 are the only two).
This policy is what makes C11 (finalizer formatters), B1/B2, and the C10
error factories safe.

### Decision 8 — The deliberate-duplication ledger is part of the deliverable

The audits verified the following as **intentional, load-bearing
duplication**; they are recorded here as rejected candidates so future
sweeps (and future maintainer-agents) do not re-flag them:

- The ORM-vs-lateral row-number range pair
  (`optimizer/plans.py::apply_window_pagination` ↔ the outer range
  `optimizer/lateral_fetch.py::build_lateral_sql` writes around Django's
  compiled branch) — a byte-mirror contract, two renderings of one
  `WindowRangePlan`; the shared `utils/connections.py` layer already IS the
  consolidation.
- Sync/async color twins (`connection.py::_pipeline_sync` /
  `_pipeline_async` and kin) — the repo convention pins colored steps
  explicit, never maybe-await.
- `derive_connection_window_bounds` vs `derive_keyset_window_bounds` — a
  deliberate vocabulary fork (offset vs cursor).
- The three per-flavor scalar tables (`models.Field` / `forms.Field` /
  `serializers.Field` key spaces) — three key spaces is the architecture.
- Per-flavor required/optional predicates — DRF's orthogonal `allow_null`
  semantics are load-bearing; do not unify predicates.
- The four per-flavor `_ALLOWED_*_META_KEYS` frozensets — each is a union
  over the shared
  `COMMON_WRITE_META_KEYS` / `MODEL_BACKED_WRITE_META_KEYS` bases; the
  per-flavor tails stay separate.
- The partial reuse of the build/stash seam by
  `rest_framework/sets.py::SerializerMutation.build_input` #"before the lookup"
  (the descriptor key exists only after the build).
- `keyset.py::split_order_ref` vs `plans.py::order_entry_name_and_direction`
  (loud config error vs soft fallback — documented).
- The separate `compose` callables of the three
  `filters/inputs.py::LogicOperatorDescriptor` constants, applied in one loop
  by `filters/sets.py::FilterSet.filter_queryset` (the combinators genuinely
  differ: `&`, grouped `|`, `~`).
- The `initial_queryset(target_type)` visibility-seed non-candidate
  (defined in `utils/querysets.py`, consumed by `mutations/resolvers.py` /
  `types/relay.py` / `utils/querysets.py::related_visibility_queryset`; `FilterSet`'s own seed runs through
  `apply_type_visibility_sync/_async` — the owner model may be a
  subclass).
- The own-namespace `vars(meta)` typo guard vs the MRO-walking `read_attr`
  reads in `types/base.py::_validate_meta` (its comment calls the pair
  intentional).
- `sets_mixins.py::collect_related_declarations`'s bespoke diamond-tombstone
  logic (stronger than upstream; replacement would regress).
- The three `__`-path walkers of `utils/relations.py`
  (`utils/relations.py::classify_path`'s docstring names the other two): on one
  path the first raises where the second answers the related model and the
  third answers `None`, so a shared one would change two of them.
- The two choice-enum caches (registry `(model, field)`-keyed vs
  `_SERIALIZER_CHOICE_ENUMS` name-keyed) — documented separate key spaces.
- `types/base.py`'s per-field loops (`_build_annotations` /
  `_select_fields` / `_consumer_assigned_fields`) — distinct concerns,
  import-time only; merging trades clarity for nothing.
- `schema.py::_refuse_field_name_collisions`'s per-schema walk of every
  published type's fields, merged mutation inputs included — a different
  lifecycle point than `build_strawberry_input_class`'s own walk, not a
  duplicate.

### Decision 9 — Phase sequencing and hot-path exclusions

**Decision**: mechanical (Slice 2) → structural (Slice 3) → contract-level
(Slice 4), because Slice 2's per-family traversal descriptor is the
substrate for Slice 3's mixin work, and the skeleton folds (C1/C2) should
land before anyone touches the delete path again. Within Slice 3, C1+C2
land first (C2 carries the behavior change and its new coverage); C4 lands
after B3; C6 is verified against the spec-032 generic-specialization pins
before landing.

**Hot-path audit result**: no candidate touches the documented row-scaled
loops. The only per-request code touched is `_consume_fallback` delegation
(per-connection, non-window path) and plan-time-only code behind the
[Plan cache][glossary-plan-cache]. The maintainer accepted a small
performance cost; the plan's expected measured cost is ~zero, verified by
the Slice 4 bench runs ([Test plan](#test-plan)).

### Decision 10 — `editable_input_fields` rides the shared spine; strictness tightening accepted

**Decision** (maintainer-approved, built): C13 rebases
`mutations/inputs.py::editable_input_fields` on
`utils/inputs.py::resolve_effective_fields`, which brings
`normalize_field_name_sequence`'s bare-string/duplicate rejection to the
mutation flavor — such declarations raise
[`ConfigurationError`][glossary-configurationerror]. A lazy translation string (`gettext_lazy("name")`) and a bytes-like value are bare strings here, refused with the same message ([`utils/_narrowing.py::is_text_atom`][utils-narrowing]); every lazy `Promise` counts whatever result class it wraps, so a lazy list is refused too, while a `SimpleLazyObject` is judged as the object it stands for. This is a fail-loud
improvement, pinned here as an accepted behavior change. The spine's
`empty_message` knob is required, and the mutation flavor passes its
"has no fields" message there, so `editable_input_fields` is the one place
it refuses an empty selection: a consumer `input_class` may name only
members of that selection, so no override can fill an empty one.

### Decision 11 — Joint `0.0.15` cut — Slice 5 owns the version bump

This card shares `0.0.15` with cards `050` (list-field arguments), `051`
(input field naming), `052` (parity-gap closure), the debug-extraction card
`TODO-ALPHA-053-0.0.15` ([`spec-053`][spec-053]) and the `get_queryset`
relation-info card `TODO-ALPHA-054-0.0.15`, so the line is a
[joint version cut][glossary-joint-version-cut] and the **last** card to land
owns the bump. That is this card, and not by accident: it declares
dependencies on `050`, `052`, `053` and `054` (the `053` edge because it writes its
`django_strawberry_debug` contract against the post-extraction tree; the `052`
edge because the joint cut ships `052`'s work; the `054` edge because `054`
rewrites `optimizer/walker.py` and `optimizer/nested_planner.py`, which this
card's `optimizer/*` axis covers), so its Slice 5 cannot precede them
([Risks](#risks-and-open-questions)). The version triplet
(`django_strawberry_framework/__init__.py::__version__`,
the GLOSSARY package-version row, and `tests/base/test_init.py::test_version`,
which compares the installed metadata with `__version__`) already stands at
`0.0.15` for the open development line; Slice 5 carries the release-status
doc moves, the glossary status flips for every card on the line whose rows do
not already read `shipped (0.0.15)` (card 050's do), and the `CHANGELOG.md`
release notes (`spec-053` Decision 7).

### Decision 12 — TODO anchors stage the unbuilt slices

Per the repo's staging discipline, staged-but-unbuilt slices carry
`TODO(spec-055 Slice N)` source anchors at the sites they will change,
removed in the change that ships the slice. None are placed; the
version-triplet sites need none: the literal and the GLOSSARY row already read `0.0.15`.

## Implementation plan

Per-slice delta table (estimates from the four audits; net = lines removed
minus helper lines added):

| Slice | Work package | Candidates | Est. net lines removed | Risk profile |
|---|---|---|---|---|
| 1 | WP-A boundary | A2 → A1 → A3 | ~0 (adds config) | LOW — lazy exports + metadata |
| 2 | WP-B mechanical | B1–B5 | ~450–550 | LOW — provably-coinciding behavior |
| 3 | WP-C structural | C1–C13 | ~500–600 | MEDIUM — pinned strings, ledger ordering, one behavior change (C2) |
| 4 | WP-D contract | D1–D3 | ~150 + doc debt | MED-HIGH — strictness accounting, test-double pins |
| 5 | Docs + cut | — | — | mechanical breadth |

Slice-2/3/4 candidate details — duplicated blocks, target helpers, per-item
risk, and the divergences that must be threaded as parameters (never
averaged) — are pinned in the audit findings summarized throughout this
spec; the executing agent works from this spec's checklist plus the
referenced symbols. Key parameterize-don't-average obligations, restated:

- C5: the bind-drain docstrings encode load-bearing ledger-reset ordering
  (retry idempotence); cache clears must not move.
- C3/C10: the filter side's `str` fallback vs the form side's no-catch-all
  raise is a GOAL-level contract — both read the one
  `forms/converter.py::FORM_FIELD_SCALARS` table, and each keeps its own
  answer for a form field no row covers.
- C10: the serializer's scalar conversion stays separate (spec-039
  Decision 7); its relation and file columns read the shared column
  annotation. The model-less relation core parameterizes the raw-pk-fallback vs
  require-primary divergence.
- D1: Decision-4/5/8 strictness accounting (malformed keys record
  identities; fallbacks must not), per-shape log *reasons*, and the
  `last: 0` quirk survive. Log *keys* thread
  `[resp_key] if resp_key is not None else response_keys(sel)` — a naive
  `[None]` logs the literal. The helper takes the payload map as a
  parameter; the shared-window caller passes `{None: arguments}` because
  unmerged selections never carry `_optimizer_response_key_arguments`. One
  accepted debug-log behavior: on the shared-window path the sidecar gate
  runs after `hint_is_skip`, so sidecar + SKIP returns silently at SKIP
  rather than logging "sidecar arguments" (plan output identical, matching
  the divergent order).
- D3: model decode rides `decode_provided_fields`. Bind stashes total-coverage
  `InputFieldSpec`s (merged dataclass included) plus a Django-field index for
  `extra(spec)` (`relation_field.null`) and `_model_decode_step`'s FK reversal.
  Exclusion is a bind-time `EXCLUDED` kind + capture handler, not a request-time
  `excluded_input_fields` flag. Scalar handler is `decoded_into` composed as
  null-reject → `decode_scalar_leaf` → `_duration_overflow_error` →
  `_make_aware_if_naive` → `unstorable_value`. The handler map is composed directly
  from the `*_into` primitives (`decode_field_handlers` stays form + serializer: the
  model replaces every default but `RELATION_SINGLE`, so the factory adds nothing).
  `mutation_input_field_specs` maps each input attr back to the shape's selected
  columns through `model_column_input_attr`, the generator's own naming. An attr no
  selected column generates fails loud at spec synthesis.

## Helper-reuse obligations (DRY)

New helpers this card introduces become the canonical owners; the executing
slices must retarget ALL call sites, not just the audited ones (sweep by
symbol before closing each item): `ActiveInputPermissionMixin`
(`sets_mixins.py`) + the `SetInputTraversal` descriptor
(`utils/input_values.py`), `relation_id_scalar` (`mutations/inputs.py`),
`name_set_input_type_name` (`utils/inputs.py`),
`open_write_pipeline` + the substituted-row helper
(`utils/write_transaction.py` / `mutations/resolvers.py`),
`schema_config_from_info` (`utils/typing.py`), `assert_relay_pagination_bound`
(`utils/connections.py`), `declared_cursor_state_for_definition` (`keyset.py`),
`slot_child_selections` (`optimizer/selections.py`), `iter_relation_path`
(`utils/relations.py`), the budgeted-walk primitive (`utils/`),
`make_input_namespace` + `make_set_input_namespace` (`utils/inputs.py`), `bind_write_declarations`
(`write_mixins.py`), `require_subclass` (`write_mixins.py`).

## Edge cases and constraints

- **Concurrent sessions**: this repo is worked on in parallel; every slice
  must re-verify its target files against HEAD at execution time rather than
  trusting this spec's snapshot (the audits ran against a tree with active
  concurrent edits to `optimizer/walker.py` and others).
- **C6 `super()` binding**: `_consume_fallback` delegation must verify
  `super(DjangoConnection, cls)` reaches `ListConnection` for generated
  subclasses (spec-032 pins; through-schema tests exist).
- **C12 churn**: deleting the walker/extension underscore aliases retargets
  imports across the package tests (`tests/`) — mechanical but wide; do it as its
  own commit.
- **D2 test doubles**: tests pin the raw-field fallback shape
  (`SimpleNamespace` fields) — the FieldMeta-ized fallback map needs those
  doubles updated in the same change, and
  `nested_planner.plan_connection_relation`'s raw-field re-fetch re-verified.
- **D1 sidecar + SKIP log behavior**: the single-window arm runs through
  `_divergent_key_windows`, so the sidecar gate runs after `hint_is_skip` /
  `_resolver_identities_for` / `related_model is None`. Sidecar + SKIP on
  the shared-window path returns silently at SKIP rather than logging
  "sidecar arguments". Plan output is identical (fully unplanned); the
  order matches the divergent scheme.
- **D3 merged-input coverage**: bind must produce a spec for every field on
  the merged dataclass (`decode_provided_fields` KeyErrors on a miss). A
  non-column override attr is a bind-time `ConfigurationError`.
  `_model_decode_step` reverses FK attrs via the bind-time Django-field
  index.
- **B1 dead delegates**: none exist; every method on
  `sets_mixins.py::ActiveInputPermissionMixin` has a package-internal
  caller (see Risks).
- **ASCII-only in `.py`**; trailing-comma layout; ruff format+check after
  every edit; symbol-qualified doc references re-swept for every renamed
  symbol.

## Test plan

- **Gate**: the full suite green under `fail_under = 100` at every slice
  boundary (run only in GitHub Actions per `AGENTS.md`); reconcile
  the working-tree state with the maintainer before using the suite as this
  card's gate (concurrent sessions).
- **Behavior changes get NEW coverage first** (the
  [live-first coverage mandate][glossary-live-first-coverage-mandate]):
  C2's guarded plain-form path and C13's strictness rejections each
  get live-tier tests in `examples/fakeshop/test_query/` where reachable,
  package-tier otherwise.
- **Deleted delegates** ⇒ their package tests retarget to
  `utils/permissions.py` or are deleted; verify the coverage gate still
  holds (retire package-only stand-ins rule).
- **Error-string preservation**: the existing pinned tests are the proof;
  zero assertion edits outside Decisions 6/10.
- **Boundary**: `lint-imports` green in CI; a grep proves no `optimizer._`
  import survives outside `optimizer/`.
- **Perf sanity** (Slice 4 only): `scripts/bench_optimizer_walk.py` and
  `scripts/bench_nested_fetch.py` before/after; expect noise-level deltas
  (plan-time-only changes).
- **Extras**: an isolated-venv install of each extra (never the shared
  `.venv`) resolves and imports its guarded module.

## Doc updates

- Slice 1: `README.md` install section (extras); `docs/TREE.md` regen if
  module docstrings change.
- Slice 5 (the release-status set): `docs/GLOSSARY.md` (status flips via
  the glossary DB + re-render), `docs/README.md`,
  `docs/TREE.md`, `README.md`, `TODAY.md`, `KANBAN.md`/`KANBAN.html` (DB +
  regen), `CHANGELOG.md` (permission granted by this slice), `GOAL.md` only
  if its maintainability framing warrants it.

## Risks and open questions

- **Sequencing behind the rest of the `0.0.15` line**: cards 052, 053 and
  054 land first on this card's `0.0.15` line (the board records dependency
  edges on each, and on the Done card 050; card 053's debug extraction is
  the one this card's Slice 1 contract wording and Slice 5 cut both
  assume). This card must not start Slice 5 until all three have wrapped.
  Slices 1–2 begin only after card 053 wraps
  (they are cheap to hold and the contract wording depends on it); an item in
  any slice that edits `optimizer/walker.py` or `optimizer/nested_planner.py`
  waits for card 054, which rewrites both; Slice 5
  is then the joint `0.0.15` cut for the line
  ([Decision 11](#decision-11--joint-0015-cut--slice-5-owns-the-version-bump)).
  Fallback: if the queue stalls and the maintainer re-orders the cards,
  the joint-cut ownership follows whichever lands last, and contract 3's
  `extensions` wording reverts to the pre-extraction (hard-import) shape.
- **Cookbook-parity status of the query-side permission delegates**: every
  method on `sets_mixins.py::ActiveInputPermissionMixin` has a
  package-internal caller, so B1 has no dead delegate to delete or to keep
  as documented surface ([Cookbook parity][glossary-cookbook-parity]).
- **C2 coverage**: the plain-form path runs inside the alias guard
  (Decision 6); the open item is coverage: verify the guarded path has
  live-tier coverage, adding it per Decision 6 if not.
- **Estimate confidence**: line-savings totals are audit estimates;
  individual items may shrink on contact with pinned tests. The card's
  success metric is the seam quality and the candidate disposition (done /
  rejected-with-reason), not hitting a lines number.
- **import-linter vs TYPE_CHECKING imports**: `registry.py` imports
  `DjangoTypeDefinition` under `TYPE_CHECKING` from `types/`, and `utils/`
  carries the TYPE_CHECKING-only upward imports listed under Decision 3
  contract 4 — contracts
  must be configured to ignore type-checking-only imports (import-linter
  supports this) or the `utils`/optimizer contracts will false-positive.

## Out of scope (explicitly tracked elsewhere)

- The recurring DRY review cycle (`docs/dry/DRY.md`) — continues
  independently.
- Any package split or new distribution — rejected, Decision 1.
- Test-tree DRY, docstring-volume reduction, and process/ceremony changes —
  raised in the maintainer conversation, not carded here.
- The beta-release cleanup card (`TODO-ALPHA-059-0.1.0` — it ushers in the
  beta and closes the Alpha column) — this
  card's squeeze does not absorb its verification scope.
- The `DjangoDebugExtension` extraction — card `053`
  ([`docs/SPECS/spec-053-debug_extraction-0_0_15.md`][spec-053]), which this card
  depends on and shares the `0.0.15` line with.
- The `get_queryset` relation-info fix — card `TODO-ALPHA-054-0.0.15`, which this
  card depends on and shares the `0.0.15` line with.

## Definition of done

- [ ] `lint-imports` runs green in CI and pre-commit with the four contracts
      of Decision 3; no `optimizer._*` import exists outside `optimizer/`.
- [ ] `optimizer/__init__.py` declares the package-internal contract;
      every package module
      [Decision 4](#decision-4--promote-the-optimizers-inward-facing-api)
      names as a consumer imports only through it.
- [ ] The four extras install and resolve in isolated venvs.
- [ ] Every Slice 2–4 candidate is either landed or recorded
      rejected-with-reason in this spec; the Decision 8 ledger is preserved.
- [ ] Plain-form mutations run inside `pipeline_alias_guard` +
      `authorization_phase` (true in the tree) with live coverage
      verified or added (Decision 6).
- [ ] Full suite green under `fail_under = 100`; zero error-string assertion
      edits outside Decisions 6/10; bench deltas at noise level.
- [ ] Slice 5 shipped: version triplet at `0.0.15`, GLOSSARY rows for
      every card on the line read `shipped (0.0.15)`, `CHANGELOG.md` release notes with no entry of
      `CHANGELOGTODO.md` left open, card flipped Done,
      `KANBAN.md`/`KANBAN.html` regenerated from the DB, `import_spec_terms`
      green.

<!-- LINK DEFINITIONS -->

<!-- Root -->

<!-- docs/ -->
[glossary]: ../GLOSSARY.md
[glossary-choice-enum-generation]: ../GLOSSARY.md#choice-enum-generation
[glossary-configurationerror]: ../GLOSSARY.md#configurationerror
[glossary-connection-aware-optimizer-planning]: ../GLOSSARY.md#connection-aware-optimizer-planning
[glossary-cookbook-parity]: ../GLOSSARY.md#cookbook-parity
[glossary-djangoconnection]: ../GLOSSARY.md#djangoconnection
[glossary-djangodebugextension]: ../GLOSSARY.md#djangodebugextension
[glossary-djangoformmutation]: ../GLOSSARY.md#djangoformmutation
[glossary-djangomodelformmutation]: ../GLOSSARY.md#djangomodelformmutation
[glossary-djangomutation]: ../GLOSSARY.md#djangomutation
[glossary-djangooptimizerextension]: ../GLOSSARY.md#djangooptimizerextension
[glossary-djangotype]: ../GLOSSARY.md#djangotype
[glossary-fielderror-envelope]: ../GLOSSARY.md#fielderror-envelope
[glossary-filter_input_type]: ../GLOSSARY.md#filter_input_type
[glossary-filterset]: ../GLOSSARY.md#filterset
[glossary-finalize_django_types]: ../GLOSSARY.md#finalize_django_types
[glossary-fk-id-elision]: ../GLOSSARY.md#fk-id-elision
[glossary-hard-dependency]: ../GLOSSARY.md#hard-dependency
[glossary-input-type-generation]: ../GLOSSARY.md#input-type-generation
[glossary-joint-version-cut]: ../GLOSSARY.md#joint-version-cut
[glossary-live-first-coverage-mandate]: ../GLOSSARY.md#live-first-coverage-mandate
[glossary-multi-database-cooperation]: ../GLOSSARY.md#multi-database-cooperation
[glossary-optimizerhint]: ../GLOSSARY.md#optimizerhint
[glossary-order_input_type]: ../GLOSSARY.md#order_input_type
[glossary-ordering]: ../GLOSSARY.md#ordering
[glossary-orderset]: ../GLOSSARY.md#orderset
[glossary-per-field-permission-hooks]: ../GLOSSARY.md#per-field-permission-hooks
[glossary-plan-cache]: ../GLOSSARY.md#plan-cache
[glossary-relation-handling]: ../GLOSSARY.md#relation-handling
[glossary-relay-node-integration]: ../GLOSSARY.md#relay-node-integration
[glossary-request_from_info]: ../GLOSSARY.md#request_from_info
[glossary-require_optional_module]: ../GLOSSARY.md#require_optional_module
[glossary-scalar-field-conversion]: ../GLOSSARY.md#scalar-field-conversion
[glossary-serializermutation]: ../GLOSSARY.md#serializermutation
[glossary-soft-dependency]: ../GLOSSARY.md#soft-dependency
[glossary-strictness-mode]: ../GLOSSARY.md#strictness-mode
[glossary-upload-scalar]: ../GLOSSARY.md#upload-scalar

<!-- docs/SPECS/ -->
[spec-053]: spec-053-debug_extraction-0_0_15.md

<!-- docs/builder/ -->

<!-- django_strawberry_framework/ -->
[utils-narrowing]: ../../django_strawberry_framework/utils/_narrowing.py

<!-- tests/ -->

<!-- examples/ -->

<!-- scripts/ -->

<!-- .venv/ -->

<!-- External -->

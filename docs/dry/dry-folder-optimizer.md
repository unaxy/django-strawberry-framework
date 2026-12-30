# DRY review: `django_strawberry_framework/optimizer/` (folder integration)

Status: ready-for-verification/1
Run: 0.0.15 2026-12-28-1

## System trace

Folder scope per [`docs/dry/DRY.md`][dry]: the unassigned remainder inside
`optimizer/` plus every cross-boundary family touching it. At fix-copy HEAD
`f8844f167` the fourteen file items are verified and every rule they define is
assigned in the plan index (file-local, rejected, or one of the two families
this folder landed: `recognized-fetch-plain-queryset-gate`,
`row-among-alias-pinning`). This pass re-derives that assignment at HEAD:
17 commits landed on the folder after the records tree `41baf11f` the file
items traced (drift table below). AST `Module.body` counts at HEAD (probe
`probe_census.py`/`census_head.txt`, `probe_drift.py`/`drift_names.txt` in
evidence `folder-optimizer/`): `__init__` 4, `_context` 43, `extension` 63,
`field_meta` 14, `hints` 15, `join_taxonomy` 12, `lateral_fetch` 33,
`nested_fetch` 37, `nested_planner` 57, `plans` 93, `predicates` 51,
`selections` 56, `single_parent_fetch` 16, `walker` 73 — 567 statements.
Population at HEAD: 128 package `.py`, 524 `tests/`+`examples/` `.py`.
Contract: the folder docstrings and owner prose the file items traced
(spec-006 surface, spec-030/033/035/036 optimizer decisions), as updated by
the drift commits (HEAD blobs below supersede the file items').

Cross-boundary owners re-censused by definition count at HEAD (each exactly
1 unless noted): plain-`QuerySet` gate
[`optimizer/nested_fetch.py::is_plain_queryset`][nested-fetch] (1 def,
2 spec-builder consumers); pin test
[`optimizer/predicates.py::_pinned_elsewhere`][predicates] (1 def,
2 builders); classifier
[`optimizer/nested_fetch.py::unwindowable_child_queryset_reason`][nested-fetch]
(1 def, 3 fetch consumers); real-type asks in [`utils/_narrowing.py`][utils-narrowing]
(0 `issubclass(type(` sites in this folder); recourse tails in
[`utils/querysets.py`][utils-querysets] (walker literal 1, rejected fold F7/R1);
pin read [`utils/_queryset_private.py::queryset_db`][queryset-private]
(only explicit-pin reader); generic-key database read now owned by
[`utils/_queryset_private.py`][queryset-private] (`87063caa0`, folder composes);
hop/visibility mechanisms in [`optimizer/predicates.py`][predicates] composed
by orders/filters (their file-local rows). Folder files compose all of these
by name except the three restatements consolidated below (F1–F3).

Freshness at `f8844f167` (`git hash-object`, prefix-12; walker/nested_planner
are post-edit pin blobs): `optimizer/__init__.py 65461056197b`,
`optimizer/_context.py 19b007b7c9ad`, `optimizer/extension.py 297132daacc4`,
`optimizer/field_meta.py 489e1646bdf7`, `optimizer/hints.py c3ad4f04fd1d`,
`optimizer/join_taxonomy.py d4c8eff17355`, `optimizer/lateral_fetch.py 74f41e239ba5`,
`optimizer/nested_fetch.py 7d9a40f1f8cf`, `optimizer/nested_planner.py b428364e5147`
(pre-edit `c47dfd8cf9f0`), `optimizer/plans.py 4fe3cbd81dbd`,
`optimizer/predicates.py 4d23a6c4f94e`, `optimizer/selections.py 0ecb37818783`,
`optimizer/single_parent_fetch.py 47d9423ffcc1`, `optimizer/walker.py 62c750e09521`
(pre-edit `776ee0335481`), [`utils/_narrowing.py`][utils-narrowing],
[`utils/querysets.py`][utils-querysets], [`utils/_queryset_private.py`][queryset-private]
composed by name. Any change to these blobs reopens the finding touching it.
Cells: the three edited hunks decide no alias or dialect (pure composition
and one internal token), so sharded/pg are inapplicable to the diff by
construction; the folder remainder inherits the file items' dispositions
(lateral pg parity and sharded rows ride Actions, unverified locally).
Worker-2 judges.

## Verification

### Matrix

| Axis | Discharge |
|---|---|
| 1 Cross-flavor mirroring | Exactly one optimizer implementation exists (14 files, this folder). Sibling flavors reach it only as consumers: filters/orders compose [`optimizer/predicates.py`][predicates] correlation and hop mechanisms by name (their file-local rows), mutations compose the refetch/apply seam from [`optimizer/extension.py`][optimizer-extension], types compose hints/frame readers. No flavor redefines a stash key, strategy name, join kind, or plan record (censuses in Findings F4). |
| 2 Sync/async twins | One async arm pair: [`optimizer/extension.py::apply_connection_optimization_async`][optimizer-extension] delegates to the sync helper by name; root dispatch shares `_optimize`/`apply_to` behind `sync_to_async`. Planning is synchronous on both surfaces (walker recourse, R1). All other folder files define 0 `async def` (census: extension 3 incl. closures, rest 0). |
| 3 Derived rather than repeated knowledge | Strategy derived once by [`optimizer/nested_fetch.py::resolve_strategy`][nested-fetch]; windowability once by [`optimizer/join_taxonomy.py::classify_relation_join`][join-taxonomy]; field snapshot once by [`optimizer/field_meta.py::FieldMeta.from_django_field`][field-meta]; frame publish formula once by [`optimizer/_context.py::new_execution_frame`][optimizer-context]. Three folder-internal re-derivations violated this axis and are consolidated (F1–F3); the hints strategy-name message still re-spells the registry (D2). |
| 4 Inverse / round-trip pairs | `stash_for_optimizer`/`optimizer_value` (one dispatch pair, `_context`), `begin/end_execution_frame` vs `bound_frame` (execution vs per-resolver lifetimes, C12), `rebind`/`_fetch_all` recognizer pair (skeleton, one grammar), `classify_relation_join` projections (`partition_expr`/`prefetch_attach_columns`, one descriptor). No encode/decode pair splits a grammar across modules without its owner executing the join (F4). |
| 5 Restated contracts | Oracles spell expectations independently (DST literals, strategy names, sidecar reason literal at `tests/optimizer/test_walker.py::test_divergent_key_windows_shared_payload_uses_none_key`, `__all__` exact set for `_context`). Projections re-read at HEAD: folder docstrings accurate except D4/D6; b4a8cae37 hint-refusal prose current. Standing oracle gaps recount in D1. |
| 6 Enforcement by omission | Member×guard enumeration in F5: 4 fetch strategies × (planner classifier gate, plain-`QuerySet` spec gate, hint gates), 6 join kinds × classifier branches, 5 hint directives × 10 conflict pairs, 3 strictness modes × construction validation, 4 frame entry kinds × runner-tied accessors. No contract-backed gap found; carried absences are robustness rows RB1–RB4, not defects. |

### Enumeration

Instrument: `ast.parse` of each folder file at HEAD; every
`ast.Module.body` statement (probe `probe_census.py`), reconciled
member-by-member against the file-item enumerations (records counts in
parentheses) and the plan index rows. Counts records → HEAD (pin):
`__init__` 4→4, `_context` 47→43, `extension` 64→63, `field_meta` 15→14,
`hints` 16→15, `join_taxonomy` 12→12, `lateral_fetch` 34→33,
`nested_fetch` 41→37, `nested_planner` 58→57 (58 at pin, F3 constant),
`plans` 94→93, `predicates` 49→51, `selections` 56→56,
`single_parent_fetch` 17→16, `walker` 69→73. Imports/`TYPE_CHECKING`
substrate grouped as composition per file (no rule defined); every defined
member below lands in its index row (holding item `File optimizer/<file>`
unless a family is named).

- `__init__.py` (4): docstring; `logger` import (logger-first row);
  `DjangoOptimizerExtension` import + `__all__` (surface row). Identical.
- `_context.py` (43): docstring; 5 `DST_OPTIMIZER_*` literals + `DST_OPTIMIZER_KEYS`
  + `clear_optimizer_context` (stash vocabulary row); `__all__` 29 names
  (surface row, exact oracle exists); `_ExecutionFrame`/`_FrameScope`/
  `_execution_frames`/`_active_frame`/`new_execution_frame`/
  `begin_execution_frame`/`end_execution_frame`/`bound_frame` (frame rows,
  F4/C12); 11 accessors (`active_optimizer`, `active_strictness`, 4 memos,
  scoped/planned pair, `planned_window`) composed on `_active_frame`;
  `operation_publishes_to_context` (publish row); `optimizer_value`/
  `stash_for_optimizer` (dispatch row); 3 typed readers + `_NO_KEYS` (readers
  row); `TYPE_CHECKING` aliases (vocabulary row). Removed since records:
  `_ResolverReadScope`, `_resolver_reads`, `_active_read_scope`,
  `_active_resolver_reads`, `resolver_read_scope`, `active_nested_strategy`
  (`584118b82`, `b766cb000` — drift table).
- `extension.py` (63): strictness tuple + validation (row); schema record/
  token/wire names (rows; `_PAGINATION_PARAMETERS` deleted, derivation reads
  published maps + composed `PAGINATION_KWARGS`); variable collection,
  freezing, document memo + clear registration, plan-key assembly, cache
  storage/counters, publish union, 3 extractors, `check_schema` audit,
  `_typed_response_path`, connection pair (rows as indexed);
  `_OptimizerOperationState`, `_new_frame`/`_event_frame` (lifecycle row,
  drift). 3 `async def` (delegate pair, axis 2).
- `field_meta.py` (14): `FieldMeta` record incl. `source_link_attnames` slot
  (now stamped in `from_django_field`; `__post_init__` + property deleted
  `cda6a4e63`, one builder remains), kind properties, helpers
  `_generic_key_attnames`/`_joins_own_columns`/`_parent_links`/`_loads_as_key`
  (rows as indexed).
- `hints.py` (15): `OptimizerHint` record + `SKIP`, `__post_init__` conflict
  matrix, `_require_prefetch`, factories, `hint_is_skip`, `_PrefetchAny`
  shim (rows as indexed). `_require_strategy` deleted (folded into
  `__post_init__`/`strategy()` over composed `resolve_strategy`; D2 literal
  persists at the factory).
- `join_taxonomy.py` (12): `LateralJoinShape`, `RelationJoinDescriptor`,
  `_generic_child_attname`, `classify_relation_join` (rows as indexed).
  Identical to records.
- `lateral_fetch.py` (33): SQL stem/aliases, `LateralWindowSpec`,
  `build_lateral_sql`, `LateralQuerySet`, `_fetch_lateral_rows`,
  `_recognize_lateral_fetch`, `LateralPrefetchStrategy` + singleton,
  `_plain_single_table_where`, `_build_lateral_spec` (plain gate now
  composes family owner), `_order_columns`, `_reads_own_columns` (rows).
  One import statement fewer (`QuerySet` typing-only, `_is_window_qual` gone).
- `nested_fetch.py` (37): classifier, recognizer grammar
  (`_split_parent_in`/`_window_state`/`_parent_in_values`; `_is_window_qual`
  folded into `_window_state`), `is_plain_queryset` (family),
  `RecognizedFetchQuerySet` (+`rebind`), `NestedConnectionRequest`,
  `NestedConnectionStrategy`/`StrategySelection`, `attach_windowed_prefetch`,
  windowed/auto strategies + singletons, lazy lateral registry,
  `resolve_strategy` (rows; `active_strategy` deleted `b766cb000`, strategy
  now carried on the plan).
- `nested_planner.py` (57→58 pin): index-coverage cluster, advisory,
  target resolution (`_resolve_relation_target`,
  `_target_has_custom_get_queryset` — F1 owner), response keys, window
  adapters, `_window_base_queryset` (classifier consumer), scalar
  projection, `plan_connection_relation` (rows as indexed);
  `_SIDECAR_ARGUMENTS_REASON` added at pin (F3).
- `plans.py` (93): `OptimizationPlan`/`PrefetchSeal`, window records +
  `row_loads`, resolver-key identity, dedup family, path/projection/reconcile,
  `JoinPrefix`, `WINDOW_*`, order/keyset/random/extra rules, ORM window
  rendering, `lookups_fill_rows` seam (rows as indexed).
  `WindowFetch.__reduce__` deleted (`0e7810824`).
- `predicates.py` (51): hand-over/refusal cluster, `_held_nodes`/
  `_stands_apart`, `_pinned_elsewhere` (family) + both builders + `link_among`,
  `_MAX_UNION_ARMS`, correlation steps, compatibility checkers, visible-row
  builders (rows as indexed). `_outer_references` split into
  `_condition_nodes`/`_subquery_nodes` (`6f15d41ea`).
- `selections.py` (56): stamp/marker vocabularies + readers, converted
  traversal, AST adapter + document walk, connection questions (rows).
  Identical counts to records.
- `single_parent_fetch.py` (16): `SingleParentWindowSpec`, `single_parent_spec`
  (plain gate composes family owner), recognition battery, plain-page
  derivation, offset-zero synthesis, `SingleParentWindowQuerySet` (rows).
- `walker.py` (73): `plan_optimizations`, field-map/MTI, hook-info, child
  seal construction (F1 site), relay-id projection (@cache + clear
  registration, 1 owner), `_Row` graph, level dispatch, select/prefetch
  planning, key-only questions, hint application (F2 site), child-plan
  assembly, aliased merge, connection delegation (rows as indexed);
  `_elides_key` extracted + `_columns_off_plan` added (`0e7810824` lineage),
  `_WALKER_ASYNC_RECOURSE` literal (R1).

Nested members (not `Module.body`) each home under their enclosing row;
no nested member defines a rule its enclosing row does not own (census
class/method lists in evidence).

Drift disposition (`41baf11f` records → HEAD `f8844f167`; every
added/removed/renamed member above maps here):

| Commit | Effect at HEAD → row |
|---|---|
| `1fa44ff8d` ten faults | Baseline for several file items; predicates condition-node split precursor, walker `_elides_key` extraction begins (walker/predicates rows) |
| `6f15d41ea` alias outer ref | `_outer_references` → `_condition_nodes`/`_subquery_nodes` in predicates (1 grammar, split by node kind) |
| `4a0625e12` prefetch hint refused at finalize | Connection-prefetch refusal moves planner → `types/finalizer.py` (cross-boundary consumer; planner row recounts 0 here) |
| `cda6a4e63` Django window filters + FieldMeta trim | `_is_window_qual` folded into `_window_state`; `FieldMeta.__post_init__`/property deleted, slot stamped in `from_django_field`; `_parent_in_values` grammar unchanged (nested_fetch/field_meta rows) |
| `0e7810824` connection told by class | `WindowFetch.__reduce__` deleted (plans row, fewer definitions) |
| `3360aa5f2` window-filtering manager refused | Classifier consumer added in planner window base (classifier row; enforcement site) |
| `40b58f032` argument decides no plan | Walker consumer-arg reads removed (walker row; no definition moved) |
| `1dc3190bd` plain-QuerySet gate (family) | `is_plain_queryset` added; both spec builders compose it (family verified) |
| `5ab0e08df` lookups once | Extension doc-memo/key derivations folded; walker relay-id `@cache` + registration (extension/walker rows) |
| `584118b82` subscription event frame | Resolver scope deleted; per-event frames via `bound_frame`/`_event_frame` (context/extension rows; RB2) |
| `8a048b475` row-among helper (family) | `_pinned_elsewhere` added, both builders compose (family verified) |
| `09c2947a7` definition reads | Hints `_require_strategy` folded; field definition read seams (hints row, D2 persists) |
| `b766cb000` strategy on plan | `active_strategy`/`active_nested_strategy` deleted; `OptimizationPlan.strategy` + one `resolve_strategy` derivation (nested_fetch/planner/extension rows) |
| `87063caa0` generic key db | `drop_misplaced_generic_keys` deleted from plans; db-of-rows read owned by `utils/_queryset_private.py` (plans row; cross-boundary owner recounts 1) |
| `dddc992ec` annotation refused | Walker/planner consumer-assigned gates (consumers; no definition) |
| `6f256f911` Relay id column | Walker relay-id field projection + `_columns_off_plan` extraction (walker row; cached derivation recounts 1) |
| `b4a8cae37` hint refusal docs | Prose only (hints/walker docstrings; axis 5) |

### Challenges

Definition counts only (consumers/oracles/projections uncounted). F1–F3 are
this pass's consolidations; every other row recounts its index row at HEAD.

| # | Rule | Change posited | Definitions forced | Verdict |
|---|---|---|---|---|
| C1 | Custom-hook child seal (F1) | Helper verdict gains a conjunct (async-aware hook, registry fallback) | Before 2 (helper body + walker inline in [`optimizer/walker.py::_build_child_queryset`][walker]); after 1 ([`optimizer/nested_planner.py::_target_has_custom_get_queryset`][nested-planner]) | Consolidated F1 |
| C2 | Skip accounting (F2) | `skip` becomes derived (sentinel identity) instead of a stored bool | Before 2 spellings (predicate + walker field reads in [`optimizer/walker.py::_read_row`][walker]); after 1 ([`optimizer/hints.py::hint_is_skip`][hints]) | Consolidated F2 |
| C3 | Sidecar fallback reason (F3) | Reason token renamed; sidecar keys stop being strictness-visible | Before 2 literals (producer + keyset consumer in [`optimizer/nested_planner.py`][nested-planner], silent mismatch); after 1 token | Consolidated F3 |
| C4 | New fetch strategy | Register a fourth backend name | Registry + dispatch in [`optimizer/nested_fetch.py::resolve_strategy`][nested-fetch] (1 function, declaration); hints guidance literal is a projection (D2); plain gate composes by name for a new recognizer subclass (RB1) | Index rows stand |
| C5 | One more join kind | Seventh `RelationKind` | 2 owners by design: kind detection in `utils/relations.py` routes it; one new dispatch branch in [`optimizer/join_taxonomy.py::classify_relation_join`][join-taxonomy] (F1 of that file item) | File-local stands |
| C6 | New planner arm | New window shape (e.g. second cursor vocabulary) | 1 orchestration in [`optimizer/nested_planner.py::plan_connection_relation`][nested-planner] + records in `plans.py` (declaration, not a second planner) | File-local stands |
| C7 | New strictness mode | Fourth mode | 1 file: tuple + message literal in [`optimizer/extension.py`][optimizer-extension]; interpreters are consumers | File-local stands |
| C8 | New stash key / frame slot | Sixth key; new memo slot | Key: literal + tuple + `__all__` in [`optimizer/_context.py`][optimizer-context] (1 file). Slot: field + accessor + `clear()` entry (1 file, guard single-owned) | File-local stands |
| C9 | New hint flag | Sixth directive field conflicting with existing flags | 1 record in [`optimizer/hints.py`][hints] (field + guard tuple + arms); walker/planner dispatch arms are per-consumer decisions (rejected accessor row) | File-local stands |
| C10 | Marker value rename | Rename one `_optimizer_response_key_*` value | 1 definition in [`optimizer/selections.py`][selections]; walker identifier sites fail loudly (AttributeError), forcing the move — no silent drift | Defect D3, no consolidation |
| C11 | Register strategy name (hints text) | Fourth name in registry | Vocabulary definition stays 1; factory message in [`optimizer/hints.py::OptimizerHint.strategy`][hints] goes stale (prose, no behavior) | Defect D2 |
| C12 | Scope-kind change | Teardown/scope semantics for executions vs event resolvers | 2 bindings by design ([`optimizer/_context.py::begin_execution_frame`][optimizer-context] clears on end; `bound_frame` retains per-event frames) — different lifetimes, one construction/publish formula | File-local stands |
| C13 | Generic-key shape change | Attname/database answer changes for GFK/generic relations | 4 mechanisms, 4 contracts (field_meta source keys, join_taxonomy child attnames, predicates restrictions, utils db read) | Rejections stand |
| C14 | Cache cap resize | Plan/doc memo bounds change | 2 literals in [`optimizer/extension.py`][optimizer-extension], separate payloads/tests | Rejected sharing stands |
| C15 | Recourse rewording | Executor guidance sentence changes | Walker sentence 1 literal ([`optimizer/walker.py::_WALKER_ASYNC_RECOURSE`][walker]); templates owned in `utils/querysets.py` (sync-execute family) | Rejection stands (R1) |
| C16 | New payload slot | Third selection extractor shape | 1 new closure in [`optimizer/extension.py`][optimizer-extension] over shared selections primitives | File-local stands |

## Findings

**F1. Custom-hook verdict in child construction — consolidated.**
*Contract:* a child queryset is sealed under the custom-hook policy
(slice licence spent by the nested-connection path) exactly when the target
definition carries a custom `get_queryset`; the None-safe read of that slot
is one decision. *Sites:* definition
[`optimizer/nested_planner.py::_target_has_custom_get_queryset`][nested-planner];
before this pass a second spelling of the same read sat inline in
[`optimizer/walker.py::_build_child_queryset`][walker] beside six by-name
compositions of the helper in the same file. *Owner:* the planner helper
(owns target resolution; walker already imports it). *Migration:* the inline
read becomes the by-name call; the seal-policy comment block is untouched.
*Distinct behavior:* none — identical operands (`is not None` + slot read),
same branch, same policies. *Proof:* execution-verified (targeted run +
M1 mutation in Implementation). *Negative control:* forcing the helper
`False` fails the sliced-hook admission and fails-loudly child tests through
the walker seam. *Shrinkage:* walker −0/+1 line (composition replaces
inline); machinery added none (existing helper composed). Proposed index:
child-seal row stands, restatement closed.

**F2. Skip accounting in row reads — consolidated.** *Contract:* a present
hint skips the relation exactly when [`optimizer/hints.py::hint_is_skip`][hints]
answers true; row accounting (`skips`/`apart` flags) reads that predicate,
never the storage field. *Sites:* definition in hints; before this pass
[`optimizer/walker.py::_read_row`][walker] read `hint.skip` directly twice
in the non-`None` arm while composing the predicate at its other dispatch
site. *Owner:* hints predicate (validates nothing new; reads field of a
validated record). *Migration:* both reads become `hint_is_skip(hint)`;
in the non-`None` arm the answer is identical (`skip` is exact-`bool` by
construction validation). *Proof:* execution-verified (M2). *Negative
control:* forcing the predicate `False` fails walker SKIP planning tests.
*Shrinkage:* 2 lines respelled, net 0; machinery none.

**F3. Sidecar fallback reason token — consolidated.** *Contract:* a payload
carrying sidecar arguments falls back per-parent and stays
strictness-visible; the keyset-order refusal in
[`optimizer/nested_planner.py::plan_connection_relation`][nested-planner]
identifies those keys by the producer's reason token. *Sites:* producer
[`optimizer/nested_planner.py::_divergent_key_windows`][nested-planner] and
consumer in `plan_connection_relation` spelled `"sidecar arguments"`
independently (silent mismatch on rename: sidecar keys silently accounted
as planned). *Owner:* one module constant
`_SIDECAR_ARGUMENTS_REASON` beside the producer, naming the consumer pairing.
*Migration:* both literals compose the constant; log text and fallback
tuples byte-identical. *Proof:* execution-verified (M3 against the
literal-spelling oracle). *Negative control:* mutating the constant value
fails the divergent-key and sidecar-log oracles, which spell the literal
independently. *Shrinkage:* +6/−2 (constant + comment + rewrap); machinery:
one token, the obligation removed is remembering the pairing.

**F4. Assigned remainder recount — stands.** Every index row held by the
fourteen file items recounts at HEAD with the drift table above as the only
movement: deletions fold definitions (resolver scope, strategy accessors,
`_is_window_qual`, `_PAGINATION_PARAMETERS`, `FieldMeta.__post_init__`,
`_require_strategy`, `_outer_references`, `__reduce__`,
`drop_misplaced_generic_keys`), extractions keep one owner
(`_pinned_elsewhere`, `is_plain_queryset`, `_elides_key`,
`_columns_off_plan`, `_condition_nodes`/`_subquery_nodes` split by node
kind, plan-carried strategy). No drift commit created a second definition:
each added symbol has exactly one definition site in the census (evidence
`census_head.txt`, `drift_names.txt`), and each removed symbol's consumers
compose its successor by name. Family rows recount: `is_plain_queryset`
1 def / 2 consumers, `_pinned_elsewhere` 1 def / 2 builders, recourse
templates 1 def (walker literal rejected, R1), real-type 0 restatements in
folder. Proposed index: no row changes status; stale symbol names in D5.

**F5. Enforcement by omission — enumerated, no contract-backed gap.**
Fetch strategies: windowed/lateral/auto/consumer each pass the planner
classifier gate in [`optimizer/nested_planner.py::_window_base_queryset`][nested-planner]
before dispatch; built-in recognizer specs compose the plain gate
(windowed via [`optimizer/single_parent_fetch.py::single_parent_spec`][single-parent],
lateral via [`optimizer/lateral_fetch.py::_build_lateral_spec`][lateral]);
auto delegates to lateral; consumer strategies receive planner-gated
requests and decline by `False` (documented). Join kinds: all 6
`RelationKind` values route in `classify_relation_join` (5 on real fields,
`reverse_generic` on the file item's stand-in; join tests green, C5).
Hints: all 10 directive pairs decided in `__post_init__` (9 refused,
force_prefetch+strategy allowed and oracle-pinned — recount at HEAD body).
Strictness: construction validation covers every mode spelling (real-`str`
canonicalization); post-construction mutation is trusted configuration.
Frames: query/mutation/subscription-event entry kinds each bind a
runner-tied frame (`on_execute`, `bound_frame` via `_event_frame`); plain
schema overlapping events fall back to an empty frame by the owner's
documented limitation (RB2). Adding any further guard would change accepted
shapes (never behavior-preserving), so none is added.

**F6. Cross-boundary consumers recount.** Folder sites compose by name:
`queryset_db` (pin read/readers), `resolve_strategy` (extension ctor,
hints guard, planner dispatch — 1 derivation), `classify_relation_join`
(planner + walker, 2 callers), hints record (walker/planner/extension/types),
seal helpers in `utils/querysets.py` (walker child construction), generic-key
database read in `utils/_queryset_private.py` (plans deletion at
`87063caa0` leaves 0 folder definitions). Held-elsewhere rows listing folder
files recount without a second folder definition (hop visibility in
predicates as mechanism owner; `_edges_requested` composing
`connection_page_requested`; canonical/`name_window` separations stand).

## Rejected candidates (folder recount; trigger each)

- **R1 Walker recourse into sync-execute templates.** Walker plans
  synchronously on both surfaces (`sync_to_async` boundary in extension),
  so the template's executor clause would be false; no async recourse
  exists. C15. Trigger: walker gaining an awaited planning arm.
- **R2 Generic mechanisms unification** (field_meta keys / join_taxonomy
  attnames / predicates restrictions / utils db read). Different Django
  shapes, outputs, orders, failure postures. C13. Trigger: a third
  derivation needing the same answer.
- **R3 `__all__` derivation in `_context`/`__init__`.** Hand spellings are
  1-file pairings with exact oracles (`_context`) or carried gaps (D1);
  runtime derivation hides star visibility. Trigger: a package-wide static
  derivation form.
- **R4 Bare own-table `Col` tests / order-column helpers.** Three sites
  answer different questions (lateral where, planner terms, folder Col
  tests) with separately pinned semantics (file-item rejections recount).
  Trigger: one site demonstrably answering another's question.

## Defects

- **D1 MINOR (oracle gaps, tests via Worker-0) — omitted surfaces unpinned.**
  Recount at HEAD over `tests/`+`examples/`: no oracle pins
  `optimizer.__all__` exactly (identity oracles only), `extension.__all__`
  (0 spelling sites), or the omitted `__all__` of `field_meta`, `hints`,
  `join_taxonomy`, `lateral_fetch`, `nested_fetch`, `nested_planner`,
  `plans`, `predicates`, `selections`, `single_parent_fetch`, `walker`
  (tests import privates freely). `_context.__all__` IS pinned exactly
  ([`tests/optimizer/test_extension.py::test_optimizer_context_all_exports`][tests-extension],
  green in targeted run). Owner: tests via Worker-0; carried from the file
  items, recount only.
- **D2 LOW (owner: [`optimizer/hints.py`][hints]) — strategy-name literals
  re-spelled.** `OptimizerHint.strategy()`'s `None` message spells
  `('windowed' | 'lateral' | 'auto')` while the vocabulary is owned by
  [`optimizer/nested_fetch.py::_builtin_strategies`][nested-fetch] plus its
  `auto` arm. Registering a fourth name leaves consumer guidance stale;
  no behavior changes. Carried from the hints file item (recount at HEAD:
  `_require_strategy` folded, literal persists at the factory). Trigger to
  fix: derive the names from the registry owner.
- **D3 LOW (owner: [`optimizer/walker.py`][walker]) — marker identifiers
  spelled instead of composed.** `_MergedSelection` annotations (4) and
  `_record_response_key_arguments` dotted reads/writes (4) spell the four
  `_optimizer_response_key_*` names as identifiers while construction stamps
  via the composed `RESPONSE_KEY_*_ATTR` constants from
  [`optimizer/selections.py`][selections]. Renaming a constant value breaks
  the dotted sites loudly (AttributeError at merge time, caught by aliased
  selection tests) — no silent drift, and dict-ifying the record to compose
  by name costs more machinery than the spelling earns. Carried from walker
  D2 / selections D3, recount at HEAD. Trigger: a rename landing, or a third
  marker consumer spelling identifiers.
- **D4 LOW (owner: [`optimizer/predicates.py`][predicates]) — hand-over
  docstring omits its wrap.** [`optimizer/predicates.py::correlated_inner_root`][predicates]
  docstring formula still omits the `resolving_filtered_relations` wrap its
  body performs. Carried from predicates D3, recount at HEAD (body read).
  Owner prose only; no behavior.
- **D5 LOW (plan staleness, Worker-0) — index rows name deleted symbols.**
  Rows naming `_ResolverReadScope`/`resolver_read_scope` (subscription scope
  row), `active_nested_strategy` (frame-accessor row), `active_strategy`
  (fallback row), `_is_window_qual` (recognizer row),
  `_PAGINATION_PARAMETERS` (schema-record row), `FieldMeta.__post_init__` /
  property `source_link_attnames` (field_meta rows),
  `_require_strategy` (hint guard row), `_outer_references` (predicates
  cluster), `drop_misplaced_generic_keys` (plans consumers) predate the
  drift table; homes unchanged, names stale. Worker-0 corrects rows at
  homing. No code defect. (The `link_among` precondition defect D4 of the
  predicates file item is CLOSED by the row-among family — docstring states
  the seal precondition at HEAD, verified by read.)
- **D6 LOW (owner: [`optimizer/lateral_fetch.py`][lateral]) — counted-keyset
  refusal unlisted.** The counted-keyset downgrade in
  [`optimizer/lateral_fetch.py::_build_lateral_spec`][lateral] is carried
  only by its inline comment ("Counted keyset seek"); neither downgrade
  list names it. Carried from lateral D1, recount at HEAD.
- Checked and cleared at folder scope: plain-gate census (1 def, family
  stands); pin-test census (1 def, refusals keep distinct dispositions per
  family rejections); real-type restatements (0 in folder); subscription
  frame unification (intentional `584118b82` behavior, tests updated in
  step — not an omission gap, see RB2); strategy-on-plan derivation (1);
  generic-key move to utils (0 folder definitions remain in plans.py);
  hint conflict matrix (10/10 decided at HEAD body); `_context.__all__`
  oracle (exists, green). The cycle's standing defects belong to their
  owning items; none is re-homed here beyond the recounts above.

Robustness rows (not defects; behavior-preserving consolidation must not
change them):

- **RB1 Skeleton premise unenforced for direct `rebind` callers** (owner:
  [`optimizer/nested_fetch.py::RecognizedFetchQuerySet`][nested-fetch];
  carried from the recognized-fetch family). A future third subclass must
  still compose `is_plain_queryset` in its spec builder. Trigger: a third
  subclass appears.
- **RB2 Plain-schema overlapping subscription events share one operation
  state** (owner: [`optimizer/extension.py::DjangoOptimizerExtension._event_frame`][optimizer-extension];
  documented in its docstring at HEAD). A later event's resolver finding
  another event's frame gets an empty one (per-row loads, or strictness
  refusal). `DjangoSchema` keeps overlapping subscriptions apart. Trigger:
  a spec requiring overlap-safe plain-schema events.
- **RB3 Rebound-annotation refusal pairing is consumer-side** (owner:
  `filters/sets.py` via Worker-0; carried from predicates D5). Four
  consumer sites pair `refuse_rebound_annotations` explicitly; two
  filtered-root paths show no refuse call and no universal pairing prose
  exists. Ruling owed. Trigger: a reachable filtered-alias path shown to
  join a rebound annotation.
- **RB4 Lateral truncated-name collision** (owner:
  [`optimizer/lateral_fetch.py`][lateral]; carried from lateral D3,
  Postgres-only). Two selected names sharing the `max_name_length` prefix
  collapse in `_fetch_lateral_rows` translations. Trigger: a pg oracle
  reproducing the collision.

## Pending execution

gate: `heavy uv run python scripts/work.py gate fix-folder-optimizer`
(runs lint + basedpyright ×2 + package checks in the fix copy; targeted
pytest and failability evidence in Implementation. Sharded/pg cells ride
Actions per System trace.)

## Judgment

Three silent restatements consolidated (F1–F3, each 2→1 definitions);
the assigned remainder recounts at HEAD with drift mapped
statement-by-statement and no new second definition; axis 6 finds no
contract-backed gap. Open rows are carried recounts D1–D6 and robustness
RB1–RB4. Worker-2 must re-check: enumeration member-by-member (esp.
`_context` 43 vs 47, `walker` 73 vs 69, `nested_planner` 58 at pin), the
17-commit drift map, F1–F3 equivalence + failability, D3's loud-failure
reasoning, RB2's documented limitation, and sharded/pg inapplicability
for the diff on its stated reason.

## Implementation (Worker-1)

Tracked production changes in fix copy `fix-folder-optimizer` at
`f8844f167` (2 production files, +13/−5, plus the spec-033 citation sweep
below): [`optimizer/walker.py`][walker]
(`_build_child_queryset` composes
[`optimizer/nested_planner.py::_target_has_custom_get_queryset`][nested-planner];
`_read_row` composes [`optimizer/hints.py::hint_is_skip`][hints] twice);
[`optimizer/nested_planner.py`][nested-planner] (`_SIDECAR_ARGUMENTS_REASON`
beside [`optimizer/nested_planner.py::_divergent_key_windows`][nested-planner],
producer + `plan_connection_relation` consumer compose it). No new test
files: existing oracles pin the behavior at the `tests/optimizer/` tier
(the seams are plan-time shapes with no new `/graphql` envelope; live
coverage for the same paths already exists per the file items).
Evidence (evidence root `folder-optimizer/`: `probe_census.py`,
`probe_drift.py`, `probe_failability.sh`, `probe_m3.sh`):
targeted run through `heavy` + `work.py run fix-folder-optimizer`
(`-n0 --no-cov -p no:randomly`): 12 named walker nodes (child-seal ×5,
hint-skip ×3, sidecar ×4 incl. parametrized) +
[`tests/optimizer/test_extension.py::test_optimizer_context_all_exports`][tests-extension]
+ whole [`tests/optimizer/test_hints.py`][tests-hints] +
[`tests/optimizer/test_join_taxonomy.py`][tests-join] — **68 passed in
25.02s**. Failability: M1 helper forced `False` → child-seal nodes
`3 failed`; M2 `hint_is_skip` forced `False` → skip nodes `2 failed`;
M3 constant value mutated → divergent/sidecar-log nodes `3 failed`
(first M3 attempt against the wrong node passed, corrected node set
above); restores byte-identical (sha256 matched backups in-probe).
Ruff check/format clean on both touched files (format rewrapped the
sidecar consumer line). First gate run caught two defects in this diff,
both fixed before the recorded gate: the F1 composition dropped the
checker's `None` narrowing (condition now
`target_definition is not None and _target_has_custom_get_queryset(target_definition)`,
verdict still the helper's; targeted basedpyright `0 errors`), and
spec-033's substring citation pointed at the moved literal (repointed to
the producer append composing the constant; `check_citations` 8702
resolve). Gate: `heavy uv run python scripts/work.py gate
fix-folder-optimizer` → PASS (27/27 incl. both basedpyright configs,
after the two fixes above). Land dry-run against shared HEAD
`560e33aaf` (moved from `f8844f167` during this item; diff over the
four touch paths empty): clean — `would land:` exactly
[`optimizer/nested_planner.py`][nested-planner], [`optimizer/walker.py`][walker],
spec-033 and this artifact.

<!-- LINK DEFINITIONS -->

<!-- Root -->

<!-- docs/ -->
[dry]: DRY.md

<!-- docs/SPECS/ -->

<!-- docs/builder/ -->

<!-- django_strawberry_framework/ -->
[field-meta]: ../../django_strawberry_framework/optimizer/field_meta.py
[hints]: ../../django_strawberry_framework/optimizer/hints.py
[join-taxonomy]: ../../django_strawberry_framework/optimizer/join_taxonomy.py
[lateral]: ../../django_strawberry_framework/optimizer/lateral_fetch.py
[nested-fetch]: ../../django_strawberry_framework/optimizer/nested_fetch.py
[nested-planner]: ../../django_strawberry_framework/optimizer/nested_planner.py
[optimizer-context]: ../../django_strawberry_framework/optimizer/_context.py
[optimizer-extension]: ../../django_strawberry_framework/optimizer/extension.py
[predicates]: ../../django_strawberry_framework/optimizer/predicates.py
[selections]: ../../django_strawberry_framework/optimizer/selections.py
[single-parent]: ../../django_strawberry_framework/optimizer/single_parent_fetch.py
[walker]: ../../django_strawberry_framework/optimizer/walker.py
[queryset-private]: ../../django_strawberry_framework/utils/_queryset_private.py
[utils-narrowing]: ../../django_strawberry_framework/utils/_narrowing.py
[utils-querysets]: ../../django_strawberry_framework/utils/querysets.py

<!-- tests/ -->
[tests-extension]: ../../tests/optimizer/test_extension.py
[tests-hints]: ../../tests/optimizer/test_hints.py
[tests-join]: ../../tests/optimizer/test_join_taxonomy.py

<!-- examples/ -->

<!-- scripts/ -->

<!-- .venv/ -->

<!-- External -->




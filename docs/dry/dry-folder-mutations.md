# DRY review: `django_strawberry_framework/mutations/` (folder integration)

Status: ready-for-verification/1
Run: 0.0.15 2026-12-28-1

## System trace

Folder scope per [DRY][dry]: the unassigned remainder within `mutations/` plus every cross-boundary family touching it. All seven file items are verified and every rule they define is assigned in the plan index (file-local / family / rejection); this pass re-derives each at HEAD `20356d061c3cadaf8396e02aa5a6787ab386ba65` (copy pin = shared HEAD, all seven blobs identical in both trees) and audits only what the file passes could not see: post-file-item drift, cross-file and cross-flavor mirrors inside the folder, and landed families whose sites land here.
Population at HEAD: 128 package `.py`, 218 `tests/` + 306 `examples/` `.py` (524, one file past the file-item censuses).
Drift since the file items traced (records HEAD `41baf11f`): six commits touch `mutations/` — `24cf2b61b` (refused-save witness rework), `9f1fdbc48` (docstring squeeze), `9e46bd067` (write flavors name resolvers by dotted path), `5ab0e08df` (one-walk input shape), `670cf77e7` (bind keeps the payload class itself), `1faa9277e` (auth alias prose). Statement map under `### Enumeration`: `operations.py` byte-identical; `__init__`/`fields`/`permissions` docstring-only (docstring-stripped ASTs equal, probe `probe_census.py`); `inputs` +1 helper; `resolvers` −5 statements; `sets` +1 statement. No drift commit adds a second definition of any indexed rule (census under `### Challenges`); three index rows now name deleted symbols (D1).
Cross-boundary owners re-censused at HEAD, one top-level definition each package-wide (AST census, probe `probe_census.py`): every table in [`mutations/operations.py`][operations], [`mutations/inputs.py::payload_type_name`][mutations-inputs] / `::build_payload_type` / `::payload_object_slot`, [`mutations/fields.py::_lazy_ref`][mutations-fields] / `::build_lazy_field_signature` / `::MUTATION_CLASS_MARKER` / `::DjangoMutationField`, [`mutations/permissions.py::run_permission_classes`][mutations-permissions] / `::DjangoModelPermission` / `::DenyAll` / `::_require_sync_bool_auth_result`, [`mutations/resolvers.py::run_write_pipeline_sync`][mutations-resolvers] / `::authorize_or_raise` / `::resolve_mutation_sync` / `::payload_cls_for`. Landed families touching the folder recount unchanged: `auth-surface-vocabulary` (its constants in `auth/`; this folder composes the payload/lazy/gate owners above), `real-type-membership` (0 `Promise` spellings and 0 inline type-restatements under `mutations/`), `sync-execute-recourse-template` (`mutations/resolvers.py::_MUTATION_ASYNC_RECOURSE` computed from the family template), `lazy-module-exports` (the `__init__` rejection), `shipped-code-ownership` (`mro_attr` composed in permissions/sets).
Freshness at `20356d061` (`git hash-object`): `mutations/__init__ ec40f59f`, `fields 8aa77083`, `inputs 4a93fe18`, `operations 3e381ba1`, `permissions b5eccbbe`, `resolvers 7567baa0`, `sets 8bd141ae`; cross-boundary `write_mixins e4265848`, `auth/mutations 1303154c`, `auth/queries b9ca2188`, `forms/sets faa4b667`, `forms/resolvers e41bbd5f`, `rest_framework/sets 410ca8de`, `rest_framework/resolvers 6b9b56bf`, `utils/write_values 6258a5a0`, `utils/querysets c2f7f2eb`, `sets_mixins 4127ef4e`, `schema fbde6072`, `extensions/resource_policy 2341b089`, `tests/base/test_init d60c4f65`, spec-036 `0e6f1594`. Any change there reopens the touching finding. Contract: spec-036 Decisions 5–8/12/14/15, spec-038, spec-039, spec-040 (auth reuse). Sharded/pg stay unverified: `mutations/resolvers.py` pins the write alias downstream, so inapplicable-by-construction is not claimed for the folder; default cell only.

## Verification

### Matrix

| Axis | Discharge |
|---|---|
| 1 Cross-flavor mirroring | Searched sibling flavors whole: operation tables, payload wrapper, relation spine and the skeleton are composed by name from this folder by forms/serializer/auth (census above); per-flavor remainders are declaration data (entry strings, registries, caches, namespaces) or genuine decode/write adapters over the one skeleton — challenged as F6/F7 in `## Findings`, including the one true mirror (two `resolve_sync` dispatch spellings). |
| 2 Sync/async twins | Searched: 0 `async def` in the folder at HEAD (probe `probe_enum.py`); every flavor's async surface is one `sync_to_async(resolve_sync)` wrapper (model pair in [`mutations/sets.py::DjangoMutation.resolve_async`][mutations-sets], plain-form twin in `forms/sets.py`), both colors riding the one sync skeleton by design. |
| 3 Derived rather than repeated knowledge | Searched: valid-operation sets derive from the kind map (operations), codenames derive via Django's `get_permission_codename` (permissions), payload/input names derive via the inputs owners, the editable basis derives in one walk (now one helper, F3). No `_meta` re-walk, settings re-read or name concatenation defines a second copy. |
| 4 Inverse / round-trip pairs | Searched: spec build (`mutations/inputs.py::mutation_input_field_specs`) pairs decode coloring (`mutations/resolvers.py::_decode_relations`) under one `EXCLUDED`/kind vocabulary imported by name; declaration validation (`write_mixins.py`) pairs the runtime permission walk; factory lazy refs (`mutations/fields.py`) pair bind publication. Each half single-owned at its owner; the payload round-trip shortened by drift (bind keeps the class, F6). |
| 5 Restated contracts | Contract: spec-036/038/039/040 decisions. Oracles spell expectations literally (`tests/mutations/` pins operations, permissions, fields, sets, resolvers, inputs; live `examples/fakeshop/test_query/` mutation suites pin HTTP verdicts) and read no owner constant as its expectation — except the two standing gaps recount in D2. Projections: module docstrings (drift-checked: 0 package `.py` cites a deleted symbol), glossary, TREE. |
| 6 Enforcement by omission | Member×guard enumeration in F8: write surfaces (model create/update/delete, ModelForm, plain form, serializer, register rider, fixed login/logout/current_user) × guards (operation gate at class creation, `DjangoMutationField` target guard, permission gate, deadline station, write-alias pinning). Every pipeline member rides the one skeleton (deadline first, authorize before decode, delete included); fixed auth surfaces call the same gate directly and bypass the target guard under spec-040. No contract-backed gap; no guard added. |

### Enumeration

Instrument: `ast.parse`, every `ast.Module.body` statement per file at HEAD vs records HEAD `41baf11f` (probe `probe_enum.py` → `enum.txt` in evidence `folder-mutations/`), reconciled member-by-member to the plan index rows held by the seven `File mutations/…` items. Counts are statements / runtime-defined names; homes are the file items' rows unless marked drift.

| File | HEAD | Records | Drift (statement map) | Remaining assignment |
|---|---|---|---|---|
| `mutations/__init__.py` | 7 / 6 | 7 / 6 | 9f1fdbc48 docstring only; names identical | Surface pairing F1 (file-local stands) |
| `mutations/fields.py` | 23 / 6 | 23 / 6 | 9f1fdbc48 + 670cf77e7 one prose line; stripped ASTs equal | F2 cluster (file-local stands) |
| `mutations/inputs.py` | 46 / 29 | 45 / 27 | +`cast` import; +`::_editable_fields_and_full_names` (5ab0e08df); `::editable_input_fields` delegates to it, `::mutation_input_shape` consumes its second return | F3 cluster; basis rule now 1 helper + 1 wrapper (F3) |
| `mutations/operations.py` | 9 / 6 | 9 / 6 | Byte-identical blob `3e381ba1` | F4 tables (file-local stands) |
| `mutations/permissions.py` | 18 / 9 | 18 / 9 | 9f1fdbc48 docstring only; stripped ASTs equal | F5 cluster (file-local stands) |
| `mutations/resolvers.py` | 74 / 41 | 79 / 47 | −`UNSET` + `attempted_saves` imports (24cf2b61b), −`inputs` module import, −`::_run_pipeline_sync`, −`::_bound_model_fields`, −`::make_resolver_entry` (9e46bd067); `::resolve_mutation_sync` AnnAssign→plain def carrying the entry body; `::_full_clean_or_field_errors` absorbs the provided-fields derivation; TYPE_CHECKING drops `_MutationClassT` ×2 | F6 cluster; entry factory deleted (D1), skeleton stands |
| `mutations/sets.py` | 36 / 13 | 35 / 12 | +`import_string` import statement, `object_result` added to typing import, −`dispatch_resolver_entry` import (9e46bd067); class body −`_resolver_module`, `_resolver_entry` ClassVar kept, `_payload_type_name` slot→`_payload_cls` (670cf77e7) | F7 cluster; dispatch data stands, mechanism owned elsewhere |

Unassigned remainder at folder scope: empty. Every HEAD statement lands in a file-item row above; the only new names (`cast`, `_editable_fields_and_full_names`, `import_string`, `object_result`) are imports composed by name or the one basis helper folded into F3. Deleted names have 0 citations anywhere in package `.py` at HEAD (grep recount) — the drift left no dangling second spelling inside the folder.

### Challenges

Definition counts only (consumers, oracles, projections uncounted); population 128 package `.py` (AST census probe). Targeted-batch execution in `## Implementation (Worker-1)` discharges the drifted seams behaviorally.

| # | Rule | Change posited | Definitions forced | Verdict |
|---|---|---|---|---|
| C1 | Operation vocabulary | A fourth operation joins | 3–4 entries in [`mutations/operations.py`][operations] (kind/override/permission/id; derived sets 0) | Unified-record rejection stands (operations R3); trigger unchanged |
| C2 | Operation values | `"delete"` renamed | Tables here + dispatch literals in sets/resolvers/`write_mixins.py` (post-gate branches) | Dispatch-literals rejection stands (operations R1) |
| C3 | Pipeline order | Authorize/decode order swapped | 1 ([`mutations/resolvers.py::run_write_pipeline_sync`][mutations-resolvers]; all flavors compose it) | File-local owner stands |
| C4 | Permission contract | Truthy non-bool becomes allow | 1 ([`mutations/permissions.py::_require_sync_bool_auth_result`][mutations-permissions]; skeleton + auth fixed fields compose) | File-local stands |
| C5 | New write flavor | Fifth flavor declares | Declaration + entry string + entry fn + decode/write adapters; skeleton/gate/tables 0 new | By-design extension (principle 1), not duplication |
| C6 | Entry mechanism | Entry-import call convention changes | 2 spellings: model pair (inherited by ModelForm/serializer/register) + plain-form pair, signatures differ (`id` kwarg) | Below-bar rejection stands (F7); trigger = third non-subclass flavor or one shared call convention |
| C7 | Entry rename | `resolve_mutation_sync` renamed | Def 1 here + its dotted string 1 in [`mutations/sets.py::DjangoMutation._resolver_entry`][mutations-sets] (declaration data, fails loud) | File-local stands (D3) |
| C8 | Editable basis | Read-only column becomes writable | 1 ([`mutations/inputs.py::_editable_fields_and_full_names`][mutations-inputs]; wrapper + shape consume the same walk) | File-local stands, strengthened by drift |
| C9 | Payload lookup | Payload source changes (build→derive) | Bind writes 2 by design (write_mixins declarations + auth holders, separate binds); slot read 1 rule (`_payload_cls`) at every pipeline tail | Stands; no lookup-by-name remainder (670cf77e7 recount) |
| C10 | Decode kinds | New spec kind added | Kind constant 1 in `utils/inputs.py`; handler arm per flavor adapter (genuine coloring differs) | Stands (inputs F7 challenge) |
| C11 | Auth surface keys | A surface key renamed | 0 in this folder (auth constants own it; payload/gate owners compose by name) | Family `auth-surface-vocabulary` stands |
| C12 | Real-type reads | Membership judged for lazy proxies | 0 in this folder (narrowing owners compose; 0 `Promise` spellings) | Family `real-type-membership` stands |
| C13 | Sync recourse tail | Advice reworded | 1 template in `utils/querysets.py`; [`mutations/resolvers.py::_MUTATION_ASYNC_RECOURSE`][mutations-resolvers] computes from it | Family consumer stands |
| C14 | Submodule shape | `mutations` made lazy | 0 here today; lazy form would trade eager pairing for table+mirror (add-name still 2) | Eager rejection stands (`__init__` body-identical) |

## Findings

Zero-edit folder item: no production or test edits; shrinkage 0, machinery added none. Freshness is the System-trace HEAD blob block; any change there reopens the touching finding. Index rows cited are the plan rows held by the seven file items.

**F1. Submodule surface + helper omission — stands.** The 7-statement file is byte-drifted docstring-only (stripped AST equal); the four-symbol surface and exactly-four omission recount unchanged, root composition pinned by [`tests/base/test_init.py::test_public_api_surface_is_pinned`][tests-init] (blob `d60c4f65` unchanged in the freshness block; the pin's own exactness gap for this file is D2). *Proof:* `static-reviewed` (census + stripped-AST equality); surface behavior execution-verified by file item, seam byte-unchanged.

**F2. Fields cluster (marker, target guard, `_lazy_ref`, signature builder, per-operation signature, factory) — stands.** Statement/name sets identical to the file item; the only body drift is docstrings plus one prose line naming `_payload_cls` (670cf77e7). Cross-boundary consumers recount 1 definition each: marker read by `schema.py` + `extensions/resource_policy.py` by name, lazy/signature builders consumed by `auth/` by name, dispatch composed from `factory_field`/`async_execution`. *Proof:* `execution-verified` (`tests/mutations/test_fields.py` in batch 1, 143 passed).

**F3. Inputs cluster + one-walk basis helper — stands, drift strengthens it.** New `::_editable_fields_and_full_names` is the single walk behind both `::editable_input_fields` (public rule, delegates) and `::mutation_input_shape`'s full-name projection: the basis change (C8) forces 1 definition where the file item counted 1 walk called twice. All other inputs rules recount 1 definition (census); token values still composed, never re-spelled (`"partial"` generator-kind literal still only at its definition). *Proof:* `execution-verified` (`tests/mutations/test_inputs.py` in batch 2, 174 passed).

**F4. Operations tables — stands byte-identical.** Blob `3e381ba1` at records, file-item trees and HEAD; five tables, derived sets derive, three flavors compose by name, auth register declares `operation = "create"` as a consumer. *Proof:* `execution-verified` (`tests/mutations/test_operations.py` batch 1).

**F5. Permissions cluster — stands.** Docstring-only drift (stripped AST equal); bool contract, shape predicate, walk, `DjangoModelPermission`, `DenyAll` each still 1 definition, plain-form binding identity and serializer inheritance unchanged (no drift commit touches forms/serializer sets' permission wiring beyond docstrings/dispatch strings). *Proof:* `execution-verified` (`tests/mutations/test_permissions.py` batch 1, incl. bypass refusals).

**F6. Resolvers pipeline — stands after entry-factory deletion.** The skeleton (`::run_write_pipeline_sync`: deadline → locate → authorize-before-decode → decode → write → tail) is still the one order; delete rides it as a tail-step rider; `::run_model_write` is the one model wiring; form/serializer/register entries wire their own decode/write adapters into the same skeleton (4 entry functions, 1 skeleton). Drift deleted the entry *factory* (`make_resolver_entry` + `_run_pipeline_sync` + `dispatch_resolver_entry`, 0 survivors package-wide): each pipeline body now carries its public entry's name directly — a deletion of shared machinery, not a second definition. Payload lookup recount: bind stashes `_payload_cls` (write site in `write_mixins.py` bind; auth holders stash their own under the auth bind), pipeline tails and `::payload_cls_for` read that slot — lookup-by-name in the generated-inputs module has 0 survivors in package code. *Proof:* `execution-verified` (`tests/mutations/test_resolvers.py` + `test_step_failure.py` batch 2). *Negative control:* skeleton authorize-before-decode + bool-contract refusals green in batches 1–2; live HTTP legs deferred (`## Pending execution`).

**F7. Sets cluster + dispatch data — stands; one mirror re-challenged and rejected below bar.** Meta matrix, shape cache, registry instance, override validation, build/merge+lock+Maybe refusal, naming seam and primary refusal recount 1 each (file-item homes). Drift replaced the module-and-name dispatcher with per-flavor dotted-path strings (`_resolver_entry` declaration data ×3 + auth register) imported at resolve time; the import mechanism is spelled twice — model pair inherited by three flavors, plain-form pair with a genuinely different `(info, *, data)` seam (no row to locate, not a subclass). C6 counts 2 definitions but each body is two lines composing Django's `import_string` with shared `require`/`object_result`, and the call conventions differ by contract; consolidating buys no change obligation. *Trigger:* a third non-subclass flavor, or entry functions converging on one call convention — then one dispatch helper in `write_mixins.py` owns both spellings. *Proof:* `execution-verified` (`tests/mutations/test_sets.py` batch 1).

**F8. Axis-6 member×guard audit — no contract-backed gap.** Members: model create/update/delete, ModelForm create/update, plain form, serializer create/update, register rider, fixed login/logout/current_user. Guards: operation gate at class creation per flavor base (composed tables; plain form refuses any operation); target guard at every `DjangoMutationField` (register rider included, fixed auth fields bypass under spec-040's own ledger); permission gate inside the skeleton for every pipeline member incl. delete, and direct `::authorize_or_raise` calls for the three fixed surfaces (same 1 definition); deadline + alias pinning inside the skeleton for pipeline members. Each absence (fixed-field target guard/deadline routing) carries its spec-040 contract sentence from the auth items; none is established as a gap, and no guard is added (adding one changes accepted surface, never behavior-preserving).

## Defects

- **D1 LOW (plan staleness, Worker-0) — index rows name symbols deleted by drift.** The resolvers entry-factory row names `make_resolver_entry`, the model-write-step row names `_run_pipeline_sync`, and the sets dispatch row names `_resolver_module` — all 0 survivors in package `.py` (9e46bd067). No code defect: bodies and tests agree at HEAD (batches below); Worker-0 re-homes the three rows to `::resolve_mutation_sync` / `::run_model_write` / `_resolver_entry` at landing, as with the management folder's D2.
- **D2 MINOR (oracle gaps, standing — recount, not re-homed) — no independent oracle pins `mutations.__all__` exactly or the `INPUTS_MODULE_PATH` literal.** Recount at HEAD over 524 `tests/`+`examples/` `.py`: 0 spell `mutations.__all__`, 0 star-import `mutations`, 0 assert the mutations inputs path string (sibling flavors pin theirs). Same severity and owners (tests via Worker-0) as the file items recorded; zero-edit folder item fixes neither.
- **D3 ROBUSTNESS (not a defect) — dotted-path entry strings fail at first request, not at schema build.** Renaming an entry function without its flavor's `_resolver_entry` string raises through `import_string` at resolve time. Inherent to the cycle-breaking import-at-resolve design (commented at [`mutations/sets.py::DjangoMutation._resolver_entry`][mutations-sets]); recorded so Worker-2 does not re-raise it as a missing guard.
- Candidates checked and cleared: sets `_validate_meta` docstring omitting the delete rejection (the file item's LOW — drift fixed it: the bullet now reads 'either on a delete, which takes no input', re-read at HEAD); resolvers records-vs-shared drift entry (superseded — shared HEAD now carries the refactored resolvers blob `7567baa0` this item traces); dead-symbol citations in package prose (0 hits for all five deleted names); auth surface literals under `mutations/` (0); `Promise`/inline type-restatements under `mutations/` (0); ruff clean on the folder (Implementation).

## Pending execution

proof: uv run pytest -n0 --no-cov -p no:randomly examples/fakeshop/test_query/test_mutation_permissions_api.py -q -- discharges the live-HTTP legs of F5/F6 (permission verdicts + skeleton authorize ordering through `/graphql`); package-tier legs are execution-verified by the targeted batches in `## Implementation (Worker-1)`.
gate: heavy uv run python scripts/work.py gate fix-folder-mutations -- lint + basedpyright over the (zero-edit) fix copy; witness only, discharges no finding.

## Judgment

Proved zero-edit: 7/7 files reconciled statement-by-statement to index rows at HEAD, every challenged rule counts 1 definition in the folder (C6's two-line dispatch mirror rejected below bar with trigger), axis 6 finds no contract-backed gap. Open rows are D1 plan staleness and the standing D2 oracle gaps, both Worker-0's. Worker-2 must re-check the drift map, the 41-definition census, C6/C9 counts, and discharge the one `proof:` live-tier entry.

## Implementation (Worker-1)

No production or test edits (only this artifact). Evidence in the item scratch root (`.work/evidence/build-v0-0-15-4-dry/folder-mutations/`): `probe_enum.py`/`enum.txt` (per-file statement enumeration HEAD vs records + drift name-sets), `probe_census.py`/`census.txt` (128-file definition census + docstring-stripped body equality).

Targeted behavioral runs through `heavy` + `work.py run fix-folder-mutations` (default cell only; sharded/pg unverified per System trace): batch 1 — `tests/mutations/test_operations.py tests/mutations/test_permissions.py tests/mutations/test_fields.py tests/mutations/test_sets.py`: **143 passed in 31.80s**; batch 2 — `tests/mutations/test_resolvers.py tests/mutations/test_step_failure.py tests/mutations/test_inputs.py`: **174 passed, 3 skipped in 34.11s** (skips are the sharded-gated rows; `-n0 --no-cov -p no:randomly`, queued behind the concurrent middleware verifier's heavy job, then ran clean). Ruff through `work.py run`: `ruff check` on `django_strawberry_framework/mutations/` — All checks passed; `ruff format --check` — 7 files already formatted; copy status clean before the artifact.

Gate: PASS (27/27 checks incl. basedpyright x2, `heavy uv run python scripts/work.py gate fix-folder-mutations` from the shared checkout; queued behind the middleware verifier's heavy job, then ran clean). Save pin: `refs/work/fix-folder-mutations/save-1` (`19f3f8754c6b290bd974ee04b78e782ae0892410`). Land dry-run vs shared HEAD `20356d061c3cadaf8396e02aa5a6787ab386ba65`: `work.py land fix-folder-mutations --dry-run` from the shared checkout prints exactly `would land: docs/dry/dry-folder-mutations.md`; all seven mutations blobs identical at copy HEAD and shared HEAD (verified by `rev-parse`).

<!-- LINK DEFINITIONS -->

<!-- Root -->
[dry]: DRY.md

<!-- docs/ -->

<!-- docs/SPECS/ -->

<!-- docs/builder/ -->

<!-- django_strawberry_framework/ -->
[mutations-fields]: ../../django_strawberry_framework/mutations/fields.py
[mutations-inputs]: ../../django_strawberry_framework/mutations/inputs.py
[mutations-permissions]: ../../django_strawberry_framework/mutations/permissions.py
[mutations-resolvers]: ../../django_strawberry_framework/mutations/resolvers.py
[mutations-sets]: ../../django_strawberry_framework/mutations/sets.py
[operations]: ../../django_strawberry_framework/mutations/operations.py

<!-- tests/ -->
[tests-init]: ../../tests/base/test_init.py

<!-- examples/ -->

<!-- scripts/ -->

<!-- .venv/ -->

<!-- External -->


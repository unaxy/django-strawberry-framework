# DRY review: `django_strawberry_framework/extensions/` (folder integration)

Status: ready-for-verification/1
Run: 0.0.15 2026-12-28-1

## System trace

Folder `extensions/` at HEAD `dc1b818935b7436f05e9484c07c762c6ddf73844` (3034 lines: `__init__.py` 26, `debug.py` 691, `error_policy.py` 429, `operation_state.py` 547, `resource_policy.py` 1341); owns three consumer extensions (debug opt-in; error+resource installed by `DjangoSchema`) and the operation-state machinery (record, carrier/base, `_bind`, settlement, marker, resume registration, bindings hook, unwound scopes, `_ResumedStream`, runner).
Cross-boundary consumers by name (never second definitions): `schema.py` (runner factory, `_stream`/`_masked_escape`, `_masked_return`, chain order/drops), `optimizer/extension.py` fourth subclass + `optimizer/_context.py` reader, root `resource_policy.py` (budget/record/`policy_from_info`), root policy files (classes/singletons), `utils/policies.py::carried_policy`, `utils/_narrowing.py::is_real_instance`, `utils/execution_mode.py` pair.
File items verified at `d75d3f61d585` blobs; HEAD drift is ten extension-touching commits (`42261ff7d`, `6ecac11da`, `0e7810824`, `7ddba4b2d`, `cb1e619ef`, `5ca25d4f0` merge, `f168f1b5e`, `6089a09a4`, `61bd8e623`, `dad04ec72`), each mapping to the same index rows in `### Enumeration` drift disposition; behavior-changing ones updated specs/tests in-commit.
Probes (evidence `folder-extensions/`): `enumerate.py` (ast enumeration below), `census.py` (package censuses quoted in findings); targeted tier `heavy uv run python scripts/work.py run fix-folder-extensions -- pytest -n0 --no-cov -p no:randomly tests/extensions/test_operation_state.py tests/extensions/test_debug.py tests/test_error_policy.py tests/test_resource_policy.py tests/base/test_init.py` queued behind the concurrent verifier gate then ran: **428 passed in 76.58s**.
Freshness HEAD blobs folder: `extensions/__init__.py d50198ed28447d1c6b02a72225d0a76f068581c2`; `extensions/debug.py e4276c346d55ad4eec5d35fdeb080638f4f5cd6b`; `extensions/error_policy.py 69305296e93aad8f1844e6489737a9091402bd0a`; `extensions/operation_state.py 91b1153a932a5d0ab870ba78c386df41d93b34c3`; `extensions/resource_policy.py b65f86c499f7e55d1cfab660b7d3b99151ccb1ae`.
Touch paths: `schema.py fbde60729d4c4a3ba5df89a805464331f5b0929c`; `optimizer/extension.py 21bb38169dc3b661dfd240686f77b800c381760c`; `utils/policies.py 50c0d9456f1c9c48c372c32747dc39daed14ab1a`; `utils/_narrowing.py 648f8ed7c3536921465be3e1f42308e502fde460`; `resource_policy.py 144d12dba72a2d1663f3219b1a289db66e85ec7a`; `error_policy.py 6f8dead90b95e2f2c1d06f10fa6e661bf2140bfc`.
Proving tests: `tests/extensions/test_debug.py 2950d322e2997679edf0014bdf39a361f71c7e9e`; `tests/extensions/test_operation_state.py 249397a1c9a5630b92bbca818e2d9eddc7cba2ed`; `tests/test_error_policy.py 5b4d15660abe066b9d5ea678fc59a852fbc5ad96`; `tests/test_resource_policy.py 45fa75e64f73826fe7ebda96b65c49a6e25733b8`; `tests/base/test_init.py d60c4f653f0240331125bfd59b6c447e1eba0ac3`. Population: 128 package `.py`; 523 `.py` under `tests/`+`examples/`.
Sharded/pg inapplicable by construction on the narrowed ground: debug brackets `connections.all()` and reads wrapper `vendor`/`alias`, so cells widen row sources behind the same fail-closed gate; no alias/dialect branch exists in the folder (coordinator keys wrapper identity; binding/masking/charging read no database). Worker-2 to judge.

## Verification

### Matrix

| Axis | Discharge |
|---|---|
| 1 Cross-flavor mirroring | Searched 128 package files: bound subclasses exactly 4 (optimizer in `optimizer/extension.py`, debug/error/resource here), all composing `_OperationBoundExtension` by inheritance; policy reads exactly the 3 `carried_policy` calls (2 here + root mirror); `django_setting("DEBUG")` exactly 3 sites (2 here opposite polarity + planner truthiness outside folder). No flavor re-defines a folder rule. |
| 2 Sync/async twins | Searched `async def`: 0 in debug/error/resource (sync-generator hooks serve both colors); `operation_state.py` 6, all protocol-mandated (`__aenter__`, stream drives, async results shell) over the one `_bind`/`_UnwoundScope` spine; `_ResumedStream` async-only because its protocol is. |
| 3 Derived rather than repeated | Searched: `DEBUG` via `conf.py::django_setting`, defaults are root singletons composed by name, published names/scalar backrefs via `utils/typing.py`, real-class asks via `is_real_instance` (0 inline `issubclass(type(` in folder; package-wide only owner bodies in `utils/_narrowing.py`); resource bound literals only at its 20 `policy.check(` calls. |
| 4 Inverse / round-trip pairs | Searched: set/reset single-owned (`_bind_resumed`/`_bind`, mode pair composed by name), register/adopt inverse single file (`rebind_on_resume` + `_bind` handover), masking one-way (sole `GraphQLError(` construction in folder is `_masked`), resource passes one-way refusal, debug serialization one-way. No encode/decode pair. |
| 5 Contracts restated | Searched all media: oracles spell verdicts/bounds/messages independently (428-run rows; live `test_query/` rows named under Pending), projections are specs 044/047/048/050 + glossary + docstrings (drift commits updated them in-commit). Literal censuses: policy message 1 package-code site (root `error_policy.py`), truncation marker/budget 1 each (`debug.py`), `GraphQLError(` 1 in folder. Leaf `__all__` pins: 0 of 523 files (Defects D1). |
| 6 Enforcement by omission | Enumerated member×guard: subclasses×carrier (3 `super().__init__()` + error-policy inherited, census below), hooks×outside-operation answer (refuse via `_hook_context`: error×2, resource×5 sites; inert/tolerant documented: debug×3 entries, optimizer `on_execute`), masking seams×both gates (3 seams), debug writers×1 stash gate (2 writers, 1 gate spelling), runner entries×bound scope (`operation`/`executing`/`resumed`/results×2), resource hooks×armed/recorded (4), carried reads×recognition (3 calls, 1 owner). Only gap with a contract source is the `__all__` oracle pins (D1). |

### Enumeration

Instrument: `ast.parse`, every `ast.Module.body` statement at HEAD (probe `enumerate.py`).
Counts: `__init__.py` **5** (26 lines), `debug.py` **48** (691), `error_policy.py` **33** (429),
`operation_state.py` **41** (547), `resource_policy.py` **49** (1341); total **176** statements.
Every member lands below; class bodies are named with their methods.

| File stmts | Members | Home (plan index row) |
|---|---|---|
| `__init__` 01 | Module docstring (optimizer-not-here + debug/root split) | Projection of F1/F3-omission |
| `__init__` 02-04 | `DjangoDebugExtension`, `DjangoErrorPolicyExtension`, `DjangoResourcePolicyExtension` absolute imports | F1 surface file-local; F2 eager rejected; omission F1 |
| `__init__` 05 | `__all__` 3-list | F1 surface pairing file-local |
| debug 01 | Module docstring | Projection F1-F8 |
| debug 02-18 | `sys`, `threading`, `traceback`, `ExitStack`, `dataclass`, `accumulate`, `TYPE_CHECKING`/`TypedDict`, `connections`, `GraphQLExecutionResult`, `GraphQLError`, `override`, `logger`, `django_setting`, `ConfigurationError`, `introspection`, `list_of`/`read_attr`, `OperationState`/`_OperationBoundExtension` | Consumers by name (owners indexed in their files); `sys` serves F4 limit |
| debug 19-28 | `TYPE_CHECKING` guard, `__all__`, `_SLOW_QUERY_SECONDS`, `_MAX_SQL_ROWS`, `_MAX_EXCEPTION_ROWS`, `_MAX_SQL_TEXT_CHARS`, `_MAX_EXCEPTION_MESSAGE_CHARS`, `_MAX_EXCEPTION_STACK_CHARS`, `_MAX_PAYLOAD_TEXT_CHARS`, `_TRUNCATION_MARKER` | `__all__` F1 surface; slow F3; caps/marker F5 |
| debug 29-33 | `_DebugSQLRow`, `_DebugExceptionRow`, `_DebugPayload`, `_CaptureToken`, `_ConnectionSnapshot` | F3/F4/F5 shapes; F2 token; F6 snapshot |
| debug 34-35 | `_CursorCaptureCoordinator` (`__init__`/`acquire`/`release`), `_coordinator` | F2 coordinator file-local |
| debug 36-39 | `_serialize_sql_row`, `_serialize_exception`, `_terminal_original_error`, `_collect_exceptions` | F3 serializer; F4 walk/collect (HEAD: dedup-once + traceback limit) |
| debug 40 | `_query_log_entries_since` | F6 slice |
| debug 41-44 | `_truncate`, `_row_cost`, `_affordable`, `_apply_payload_caps` | F5 caps/truncation/budget |
| debug 45 | `_build_payload` | F7 assembly (HEAD: whole-loop SQL degrade, rows-so-far kept) |
| debug 46-48 | `_DebugOperationState` (`payload`/`snapshots`), `_required_acknowledgement`, `DjangoDebugExtension` (`__init__`/`_new_operation_state`/`on_operation`/`on_execute`/`_stash_payload_if_executed`/`get_results`) | F8 state/stash/teardowns; F1 gate+ack |
| error 01 | Module docstring | Projection F7 three-seam rule |
| error 02-16 | `annotations`, `copy`, `walk_tb`, typing, graphql-core names, `executor`/`values`, `definition`/`scalars`, Strawberry result, `override`, `logger`, `django_setting`, root policy names, `carried_policy`, `OperationState`/`_OperationBoundExtension` | Upstream tokens; consumers by name (`carried_policy` family F6) |
| error 17-20 | `TYPE_CHECKING` guard, `_MaskableResultT`, `_REFUSING_MODULES`, `__all__` (4 names) | Typing machinery; refusing table F1-classifier; `__all__` F2-surface (leaf, D1) |
| error 21-27 | `_holds`, `_is_variable_refusal`, `_raised_error`, `_is_argument_refusal`, `_is_reworded`, `_is_engine_refusal`, `_is_unexpected` | F1 classifier expanded (`cb1e619ef` routes), one verdict owner |
| error 28-30 | `_masked`, `masking_is_active`, `is_maskable_result` | F2 replacement+log; F3 gate; F4 shape gate |
| error 31 | `schema_error_policy` | Family R2 verified (`carried_policy` call, `7ddba4b2d`) |
| error 32 | `mask_execution_result` (no `snapshot` param at HEAD; verdict memo) | F5 copy contract (HEAD adoption shape) |
| error 33 | `DjangoErrorPolicyExtension` (`on_operation`, `on_stream_result`; no `__init__`/`_new_operation_state`) | F7 seams over base by inheritance |
| opstate 01 | Module docstring | Projection F5/F10 |
| opstate 02-18 | `annotations`, `contextlib`, `functools`, `ContextVar`/`Token`, `dataclass`, typing, `ref`, Strawberry bases incl. `ExecutingContextManager`/`ExtensionContextManagerBase`, `SchemaExtensionsRunner`, `override`, `logger`, `ConfigurationError`, `introspection`, `is_real_instance`, `OperationMode`/`bind_operation_mode`, `call_forwarded` | Machinery/tokens; consumers by name (16 family ask) |
| opstate 19-22 | `TYPE_CHECKING` guard, `_ValueT`, `__all__` (`DjangoExtensionsRunner`, `OperationState`), `_TEARDOWN_FAILED` | Typing; F11 surface (D1); F8 log literal |
| opstate 23 | `OperationState` (`__init__`, `rebind_on_resume`, `resumed_bindings`; slots incl. `_resume_stack`) | F1 record + F2 registration (HEAD stack-on-state shape) |
| opstate 24-26 | `_StateT_co`, `_FrameT`, `TYPE_CHECKING` guard | Typing machinery |
| opstate 27-28 | `_RunnerScope` (`nested`, `mode`), `_RUNNER_SCOPES` | F3 settlement record + single variable |
| opstate 29-31 | `_OperationModeMarker` (`__init__`), `operation_scope`, `operation_is_nested` | F4 carriage/scan; F3 readers |
| opstate 32-33 | `_is_operation_bound`, `_OperationBoundExtension` (`__init__`, `execution_context` get/set, `_hook_context`, `_new_operation_state`, `_operation_state`) | F5 base; dispatch composes family predicate (`dad04ec72`) |
| opstate 34-35 | `_bind_resumed`, `_bind` (incl. `resuming` handover loop `:347-350`) | F6 stack mechanics; F2 adoption inverse |
| opstate 36 | `_OperationBindings` (`__init__`, `on_operation`) | F7 bindings-first hook |
| opstate 37-39 | `_UnwoundScope` (`__enter__`/`__aenter__`), `_OperationScope`, `_ExecutingScope` | F8 unwind (HEAD: one spine, two scope kinds by inheritance) |
| opstate 40 | `_ResumedStream` (dataclass fields + `__aiter__`/`__anext__`/`asend`/`athrow`/`aclose`) | F9 streamed-resume wrapper |
| opstate 41 | `DjangoExtensionsRunner` (`__init__`, `_scope`, `operation`, `executing`, `resumed`, `get_extensions_results_sync`, `get_extensions_results`) | F10 seams (+F3 `_scope`, F4 scan) |
| resource 01 | Module docstring | Projection F2/F8 |
| resource 02-28 | `annotations`, `ChainMap`, `TYPE_CHECKING`, `graphql`, `File`, 21 graphql-core names, `GraphQLSyntaxError`, `Lexer`, `Source`, `TokenKind`, `value_from_ast_untyped`, `TypeInfo`/`TypeInfoVisitor`, `Upload`, `Connection`/`GlobalID`, `ID`, `Schema`, `ScalarWrapper`, `override`, `ConfigurationError`, `MUTATION_CLASS_MARKER`, 8 root policy names, `introspection`, 7 `_narrowing` names, `RELATION_MULTI`, `carried_policy`, 8 `utils.typing` names, `OperationState`/`_OperationBoundExtension` | Upstream tokens; consumers by name (24/26 family); `ChainMap` F2 scopes; `Schema`/`ScalarWrapper` F5 binding |
| resource 29-36 | `_value_from_ast` (annotated alias), `TYPE_CHECKING` guard, `__all__`, `_OPEN_TOKEN_KINDS`, `_CLOSE_TOKEN_KINDS`, `_NODE_IDS_ARGUMENT`, `_CONNECTION_LIST_FIELD`, `_PAGE_SIZE_ARGUMENTS` | F3 alias; F9 surface; F1 brackets; F4 `ids` token; F6 HEAD tokens |
| resource 37-39 | `scan_document_text`, `_mutation_input_specs`, `_nested_specs_map` | F1 scan; F4 bridge |
| resource 40 | `_ValueBudget` (8 methods incl. `_charge_file`) | F3 classification/counters (two file routes converge on `_charge_file`) |
| resource 41-43 | `_bound_scalar`, `_declares_node_ids`, `_NodeIdArguments` (4 methods) | F5 scalar binding (HEAD `ScalarWrapper` unwrap); F4 `ids` test; F2 node-id collection |
| resource 44-46 | `_collection_rows`, `_is_connection_type`, `_type_system_directives` | F6 rows/shape (HEAD class-based); F2 directives |
| resource 47-48 | `_DocumentWalk` (8 methods), `charge_document` | F2 walk+entry |
| resource 49 | `DjangoResourcePolicyExtension` (`__init__`, `_resolved_policy`, `on_operation`, `on_parse`, `on_validate`, `on_execute`) | F8 hooks; `_resolved_policy` family R2; `__init__` declaration composes `is_real_instance` |

Drift disposition (`d75d3f61d585` file-item blobs → HEAD `dc1b81893`; every new/renamed/deleted
statement above maps to its row; no statement lands unassigned):

| Commit | Effect at HEAD → row |
|---|---|
| `42261ff7d` perf(debug) | Deleted `math` import (→`sys` traceback-limit in `_serialize_exception`), `_MAX_ORIGINAL_ERROR_HOPS`, `_serialized_sql_row_or_dropped`; `_collect_exceptions` formats each terminal once; SQL degrade now catches around the whole collection loop keeping rows serialized so far → F3/F4/F7 debug rows (deliberate; body states only app code reached guards; specs/tests updated in-commit) |
| `6ecac11da` nested-refusal unwind | `_OperationScope` bodies lifted to `_UnwoundScope`; new `_ExecutingScope` + `DjangoExtensionsRunner.executing()`; `_reset_adopted_binding` deleted (spec-050 D15 stale-token wrapper gone) → F8/F6/F10 rows |
| `0e7810824` connection-by-class | `_CONNECTION_MARKER_FIELD`+`_EDGE_MARKER_FIELDS` replaced by `_CONNECTION_LIST_FIELD`; `_is_connection_type(candidate: GraphQLNamedType)` rework (class backref) → F6 row |
| `7ddba4b2d` carried policy (family, verified) | `carried_policy` import+call in `schema_error_policy` and `_resolved_policy` tier-as-default; resource `__init__` MRO spelling → `is_real_instance` bool-held → family F6 row |
| `cb1e619ef` scalar-route masking | New classifier helpers `_holds`/`_is_variable_refusal`/`_is_argument_refusal`/`_is_reworded`; `mask_execution_result` `snapshot` param deleted (seams adopt `.errors`/return value); per-original verdict memo (pathless errors bypass) → F1/F5 error rows |
| `5ca25d4f0` merge | No own extension statements (merge of `7ddba4b2d` lineage) → none |
| `f168f1b5e` charges once | `ChainMap` variable scopes, `_charge_file` extraction (callers `:401` File-typed + `:580` upload-scalar), `_bound_scalar` `ScalarWrapper` unwrap + `Schema` require, `_value_from_ast` annotated, page-literal caching → F2/F3/F5 rows |
| `6089a09a4` docs order reasons | `__init__.py` docstring rewrite + formatting (5 statements, same 3 names); error/resource docstring lines only → F1 rows, no member change |
| `61bd8e623` resume stack on state | `_ResumeRegistrar`/`_RESUME_REGISTRARS` deleted; `_resume_stack` slot + `_bind(resuming=...)` handover loop; `rebind_on_resume` acceptance = stack presence → F2 row |
| `dad04ec72` real-type (family, verified) | `_is_operation_bound` + base setter `DjangoSchema` ask + resource File ask → `is_real_instance` calls (4 folder sites) → family F6 row |

### Challenges

Definition counts only (consumers/oracles/projections listed in Findings, never counted).
Behavioral evidence: 428-run above (`execution-verified`) unless marked static-reviewed.

| # | Rule | Change posited | Definitions forced | Verdict |
|---|---|---|---|---|
| C1 | Bound-extension membership (F4/F6) | Fifth bound extension kind with own state | 1 (base dispatch/carrier here; subclass + state subclass are declarations in their own file, 0 edits here) | File-local |
| C2 | Submodule surface (F1) | Add a fourth extension class here | 2 spellings in 1 owner file (import + `__all__` entry; leaf declaration is the new module's own surface, root membership is root file's decision) | File-local pairing |
| C3 | Carried policy recognition (F6) | Recognition predicate/fallback rule changes (lazy refused, lying `__class__` refused) | 1 (`utils/policies.py::carried_policy`; 3 calls are declarations) | Family verified |
| C4 | Policy surfaces (F6/F5) | Third schema policy + enforcement extension ships | 1 ladder owner (new wrapper declaration, `resolve_policy` unchanged) + 1 recognition call declaration; default singleton 1 per policy in root file | Family verified |
| C5 | Base state arm (F4) | New base field on `OperationState` / rename `execution_context` | 1 (slots+init here; subclass slot tuples declare extensions) | File-local |
| C6 | Resume registration (F4) | Accept by equality not stack presence; stop handing armed token to resume stack | Acceptance 1 (`rebind_on_resume`); handover mechanic 2 edits 1 protocol (`rebind_on_resume` callback + `_bind` loop, same owner file) | File-local |
| C7 | Marker carriage (F4) | Accept marker subclasses / count consumer `.mode` | 1 (exact-type scan in runner `__init__`; producer `schema.py` is consumer) | File-local |
| C8 | Scope settlement (F4) | Settle `nested` at construction; identity→equality in `_bind` | 1 (`_scope`/`_bind` here; both readers compose settled record) | File-local |
| C9 | Unwind policy (F4) | Teardown-failure log/propagation changes; add a scope kind | Log/propagation 2 color bodies 1 file (upstream stacks); new scope kind 0 bodies (subclass declaration on `_UnwoundScope`) | Rejected extraction R6 |
| C10 | Results collection (F4) | Collection also re-binds resumed registrations / binding change | 1 body (`_bind`); sync/async shells are upstream-signature adapters (2 call sites, same file) | File-local |
| C11 | Classifier routes (F2) | New scalar-refusal route / move refusing module / double-wrap shape | 1 owner file (verdict `_is_unexpected`; helper sub-decisions compose there) | File-local |
| C12 | Masking adoption (F2) | Flip identity/copy contract; fourth seam appears | Contract 1 (`mask_execution_result`); seam = composition declaration at consumer (predicates unchanged) | File-local; R4 trigger watched |
| C13 | `DEBUG` predicate (F2/F3) | One shared exact-True predicate for disclosure+masking | 2 sites opposite polarity (spec-048 Decisions 5 vs 9) | Rejected R1 |
| C14 | Result shape gates (F2/F3) | Admit new result/frame shape to both consumers | Masking 1 (`is_maskable_result`); debug publish 1 (`isinstance` gate `:674`); sets differ by spec | Rejected R2 |
| C15 | Error unwrapping (F2/F3) | Share unwrap/walk grammar with debug disclosure | 2 decisions in folder (fail-closed verdict vs best-effort disclosure walk) | Rejected R3 |
| C16 | Walk bounds (F3) | Bound terminal walk at N again / share ceiling with typing peel | 1 (`_terminal_original_error` here); peel raises by its own contract outside folder | Rejected R3 (deliberate unbounded HEAD, D2) |
| C17 | Hook skeleton (F2-F5) | Shared arm/mask/disclose bracket for bound hooks | 0 shared bodies (upstream generator shape only; remainders+outside-op answers differ per hook) | Rejected R5 below |
| C18 | Resource passes (F5) | Bracket families / fragment expansion / list-family order / scalar binding / page clamp each change | 1 each in `resource_policy.py` (scan tables, walk flag, `_charge_list_family` order, `_bound_scalar` read, `_collection_rows`) | File-local |
| C19 | Connection shape (F5) | Connection recognized by renamed `edges` field / new required edge member | 1 (`_is_connection_type` class read + `_CONNECTION_LIST_FIELD` token, same file) | File-local |
| C20 | Declaration recognition (F5/F6) | Real-class predicate semantics change | 1 owner (`is_real_instance`); folder calls: resource `__init__` + construction slots compose by name | Family verified |
| C21 | Stream resume (F4) | Escape offered to late errors; bind only some drive methods | 1 (`_delivered` gate + drive methods here; `schema.py` callables are consumers) | File-local |
| C22 | Exact-bool / exact-int (F3/F5) | One predicate helper for all folder switches | Bool: 1 site in folder (debug ack); int: 2 sites different answers (upload refuse vs page clamp-fallback) + root `_is_builtin_number` admits float | Rejected R9 below |

## Findings

Zero-edit folder item: no production or test edits; shrinkage 0 everywhere, machinery added none.
Freshness for every finding is the System-trace HEAD blob block; any change there reopens it.
Plan index rows cited are the records-copy rows for `extensions/` (file-local unless named family).

**F1. Submodule surface + omissions (`extensions/__init__.py`, 3 file-local rows).**
Contract: exactly the three extension classes importable from the submodule (spec-044 debug,
specs 047/048 policies root-exported because `DjangoSchema` installs both); debug absent from
root namespace/`__all__`; `operation_state.py` machinery never re-exported here (consumers
import by submodule path: `schema.py`, `optimizer/`). Sites: definition here only (3 imports +
`__all__`); root membership defined at root file over the same class objects (identity pinned
by `tests/base/test_init.py`, green in 428-run); oracles: 7 named-import consumers, no exact
leaf pin (D1). Challenges C2 (add-name 2 spellings, 1 owner file; derivation rejected in file
item: no static form exists, runtime `dir()` hides surface from checkers). Owner/lifetime:
this file, import-time bindings. Proof: `execution-verified` (428-run surface/identity rows;
HEAD enumeration 5 statements, names unchanged by `6089a09a4`). Negative control: star
import binds exactly the 3-list (file-item probe at identical name set; no exact oracle, D1). Distinct: optimizer
extension deliberately not here (HEAD docstring `:3`, `optimizer/extension.py` owns it).
Freshness: HEAD blobs above; index rows `extensions submodule public surface`,
`extensions omission enforcement`, eager-vs-lazy rejected (R13).

**F2. Error masking (`extensions/error_policy.py`, 6 file-local rows).**
Contract (spec-048 Decisions 7-11, HEAD shape): structural classifier verdict
(`_is_unexpected` over `_raised_error` unwrap + engine-refusal/frame tests, incl. HEAD
variable/argument/reworded routes) → `_masked` replacement (policy message, retained
nodes/source/positions/path, `original_error=None`, correlation extension, one log call) →
application `mask_execution_result` (identity when nothing masked, else shallow copy;
pathful verdicts memoized by `id(original_error)`, pathless read by themselves) gated by
`masking_is_active` (`enabled ∧ DEBUG is not True`) + `is_maskable_result` at three seams
(teardown adopt `.errors`, stream-frame adopt `.errors`, `schema.py::_masked_return` return).
Sites: definitions here (sole `GraphQLError(` in folder = `_masked` `:279`); consumers are the
3 seams + `_masked_escape` delegation in `schema.py`; oracles `tests/test_error_policy.py` +
live rows spell messages/identity independently. Challenges C11/C12: classifier route 1 owner
file; adoption contract 1; gate conjunction is composition (R4). Owner/lifetime: this file;
pure per-error/per-operation reads, memo per call, nothing cached across calls.
Migration none (HEAD snapshot deletion mapped in drift table). Proof: `execution-verified`
(428-run error rows incl. one-stored-error-classified-once, cause/verdict separation, scalar
routes, stream/return seams). Negative controls: consumer `GraphQLError` over refusing-module
frame stays unmasked; `DEBUG="true"` string keeps masking on (both in 428-run). Distinct:
plain-schema limits documented (no post-teardown/escape masking); stream hook in-place per
Decision 11. Freshness: HEAD blobs above.

**F3. Debug disclosure (`extensions/debug.py`, 8 file-local rows).**
Contract (spec-048 Decisions 5-6, HEAD shape): fail-closed gate (`allow_unsafe_production`
exact-bool ack via `_required_acknowledgement` + per-operation `DEBUG is True`, inert = no
bracket/snapshot/payload) → reference-counted cursor coordinator (wrapper-keyed, saved-value
restore) → six-key SQL rows (`isSlow`/`isSelect` derived only in `_serialize_sql_row`) +
exception rows (filter `original_error is not None`, terminal walk, each terminal formatted
once, traceback newest-frames limit) → caps (truncate-then-budget, exceptions first,
stop-at-first) → degraded assembly (SQL keeps rows so far on failure; exceptions degrade to
`[]`) → one stash writer (`isinstance(result, GraphQLExecutionResult)` sole gate spelling)
called by two teardowns (`on_operation` rebuild + `on_execute` streaming seam).
Sites: definitions here; consumers Strawberry hook entry + runner binding by name; oracles
`tests/extensions/test_debug.py` + live rows spell marker/caps/wire independently (428-run
green incl. ack refusals, degrade rows, dual-teardown rows). Challenges: gate/coordinator/
threshold/caps/slice/stash each 1 (file challenges recount at HEAD lines; walk bound posit
C16 → R3/D2). Owner/lifetime: this file; coordinator module-singleton, state per operation.
Proof: `execution-verified` (428-run debug rows). Negative controls: truthy-string ack refused;
parse-failure/non-graphql-core result stashes nothing; oversized row stops admission.
Distinct: opposite `DEBUG` polarity to F2 (R1); narrower stash shape than masking (R2);
coordinator kept over `CaptureQueriesContext` (R14). Freshness: HEAD blobs above.

**F4. Operation state (`extensions/operation_state.py`, 11 file-local rows).**
Contract: one runner-bound state per (bound extension, runner) via weak-ref carriers;
`OperationState` slots (`execution_context`, `_resumed_bindings`, HEAD `_resume_stack`) +
subclass slots (debug `payload`/`snapshots`, optimizer `stashes`/`event`); scope settled once
(`mode` construction scan exact-type, `nested` first bind); `_bind` LIFO stack (scope, mode
pair by name, carrier+resumed per state, registrar-equivalent handover last); bindings-first
operation scope; setup-failure unwind shared by operation+executing scopes; streamed resume
binds every drive method, first-frame escape only; results collection bound on both colors.
Sites: definitions here (sole `OperationState`, sole carrier/dispatch definitions);
consumers: 4 subclasses composing by inheritance (census: 3 `super().__init__()` +
error-policy inherited; `_new_operation_state` overrides debug+optimizer only), `schema.py`
(runner/stream), `optimizer/_context.py` + `optimizer/extension.py` (readers: 4
`operation_scope()` calls + 1 `operation_is_nested()` call at HEAD census), `utils/execution_mode.py` pair by name. Oracles
`tests/extensions/test_operation_state.py` (fresh resumed/interleaved/cross-task rows green).
Challenges C1/C5-C10/C21: fifth subclass = declaration (0 edits here); arm/settlement/marker/
bind/stream each 1 owner; color-pair remains 2 bodies (R6). Owner/lifetime: this file;
state strong-owned by runner, weak through carriers, settled record immutable.
Proof: `execution-verified` (428-run operation-state rows incl. setup-failure sync/async,
nested restore, paused/interleaved streams). Negative controls: `.mode`-forgery ignored
(exact-type scan), foreign-state resume registration refused / adopted token reset (HEAD
stack-presence acceptance). Distinct: plain-schema compat state outside isolation guarantee
(documented at setter); marker/bindings hook deliberately unbound `SchemaExtension`s.
Freshness: HEAD blobs above.

**F5. Resource policy enforcement (`extensions/resource_policy.py`, 8 file-local rows).**
Contract (spec-047): pre-parse whole-document text scan (tokens/names/depth, syntax swallowed)
→ one iterative shape+value walk (expanded shape only for selected operation; values charged
per reference, defaults once at definition, directives per node) → `_ValueBudget`
classification (containers/depth/width/nodes, list families incl. both relation signals
converging on `_charge_relation_ids`, two file routes converging on HEAD `_charge_file`,
exact-int upload size or refusal) → bind-spec bridge keyed by `input_attr` (never wire name)
→ definition-bound scalars (`Upload`/`ID`/`GlobalID` by registry/backref, `ScalarWrapper`
unwrapped, never by name) → connection rows (HEAD class-based shape, `edges` list exempt,
page clamped) → hooks (arm+scan, charge+record+publish+empty rules, restate, raise recorded).
Sites: definitions here (20 `policy.check(` calls, 18 bound literals, all here; thresholds
single-owned in root `ResourcePolicy`); consumers `schema.py` install/drop + root budget/record
by name; oracles `tests/test_resource_policy.py` + live `/rp-*` rows spell bounds independently.
Challenges C18/C19: each pass 1 definition; `policy_from_info` armed read is root consumer.
Owner/lifetime: this file; per-operation walk state only. Proof: `execution-verified`
(428-run resource rows incl. scan-before-garbage, cyclic-fragment refusal, edges-borrower
refusal, upload refusals). Negative controls: bound-before-garbage refuses on bound not
syntax; forged `edges` borrower still charged; int-subclass/negative upload sizes refused;
published-field overwrite bypass refused via recorded verdict at `on_execute`.
Distinct: numeric leaves unmeasured (stated at `_charge_leaf`); `max_page_size`/
`max_list_rows` clamped here + enforced at resolve seams (file axis-6 census stands at HEAD
read: `_collection_rows` clamp bodies `:708/:726`). Freshness: HEAD blobs above.

**F6. Cross-boundary family consumers (verified, recount 1).**
(a) `schema-construction-policy-resolution` R2: `schema_error_policy` + `_resolved_policy`
(+ root `policy_from_info` mirror tier outside folder) now compose
`utils/policies.py::carried_policy` by name (census: 1 definition, 3 calls package-wide;
`isinstance(...Polic...)` remaining hit is `schema.py` entry classification, not a policy
value). Recognition/fallback change = 1 (C3); tier assembly stays per site (error: schema
else singleton; resource: schema else explicit else singleton); declaration recognition
(lazy refused) stays `is_real_instance` (C20), split spec-pinned (Decision 7). Proof:
`execution-verified` (428-run wrong-type/lazy carried rows + family probes at landing).
Negative control: non-policy schema attribute falls back to masking-on default / explicit
tier (428-run rows). (b) `real-type-membership` R1: folder asks compose
`is_real_instance` by name exactly 4 times (`operation_state.py:227/:287`,
`resource_policy.py:398/:1227`); 0 inline `issubclass(type(` in folder (package census:
owner bodies only). Proof: `execution-verified` (428-run consumer rows). (c) R1 construction
ladder (`resolve_policy`) has no folder member (plan row files exclude `extensions/`):
folder recount confirms no third ladder spelling inside folder. Coupling: none between
(a)/(b) recounts and file-local findings (calls are declarations over family owners).

## Rejected candidates (folder recount; each carries its trigger)

- **R1 Share one `DEBUG` exact-True predicate (debug disclose vs masking).** Opposite
  fail-closed polarities are spec-pinned separately (Decision 5 discloses only if `True`;
  Decision 9 masks unless `True`); planner truthiness read (outside folder) proves no single
  package rule. Challenges C13 = 2. Trigger: a spec Decision naming one shared predicate.
  Proof: `static-reviewed` (3-site census, bodies read).
- **R2 Share `is_maskable_result` with debug stash gate.** Different admissible sets:
  masking admits graphql-core + Strawberry (incl. `PreExecutionError`) so hook failures mask;
  debug publishes only on graphql-core execution (parse failure must carry no `debug` key).
  C14 = 1+1 different contracts. Trigger: a Decision stating one executed-result predicate.
  Proof: `static-reviewed` (bodies `:298-315`/`:674` read; sole gate spellings censused).
- **R3 Share `original_error` unwrapping / walk+ceiling.** Masking verdict (fail-closed,
  wrapper-shaped, frame-tested), disclosure walk (best-effort terminal serialization), and
  typing peel outside folder (raises on corrupt chains) change for different reasons; HEAD
  resource file has 0 `original_error` hits (file-item fourth use gone in drift). C15/C16.
  Trigger: a Decision stating one unwrap grammar + failure policy (peel side), or re-bounding
  the walk by spec (debug side, see D2). Proof: `static-reviewed` (bodies read).
- **R4 One `active ∧ maskable` conjunction helper for the seams.** Each predicate is
  single-owned (F2); conjunction sites are enforcement composition with differing remainders
  (adopt `.errors` ×2 hooks, return value in `schema.py`). Helper owns one line, relieves no
  obligation. Trigger: a third gate condition joins, or a fourth seam whose remainder matches
  an existing seam's (C12 watches the 3-seam count). Proof: `static-reviewed` (seam census).
- **R5 Shared hook-lifecycle skeleton for bound extensions.** Only upstream sync-generator
  shape is common; remainders differ entirely (arm+scan+charge, mask, disclose, bind-first,
  optimizer frame) including outside-operation answers (refuse vs inert vs tolerant, F4).
  Shared per-operation state is already single-owned by the base. Trigger: a fifth bound
  extension whose bracket is identical to an existing one's. Proof: `static-reviewed`
  (hook census: 12 definitions package-wide, bodies read in folder + optimizer excerpt).
- **R6 Further extraction of `_UnwoundScope` color spine.** HEAD already extracted kind-sharing
  (`6ecac11da`: operation+executing scopes inherit one spine); the remaining duplication is
  sync `__enter__` vs async `__aenter__` over upstream's split stacks — a shared helper still
  needs both colored adapters, owning only log-and-reraise (~6 lines ×2). C9. Trigger: a spec
  Decision stating one setup-unwind policy naming both colors (a third color is upstream's to
  invent). Proof: `execution-verified` behavior (428-run setup-failure rows); rejection static.
- **R7 One membership test for both chain scans.** `_is_operation_bound` (real-class dispatch,
  lazy-proof via family predicate) vs runner marker scan (exact-type carriage refusing
  consumer `.mode` forgery): opposite forgery shapes stated at both owners. Trigger: a
  Decision naming one chain-membership test. Proof: `execution-verified` (428-run mode/
  binding rows; file probes at landing).
- **R8 Share bind/reset helper with `execution_mode.bind_operation_mode`.** Stack composition
  here needs reset callbacks pushed in order plus registrar handover tokens; the mode pair
  exists so its owner hands its own token to that stack. Each already composes the other by
  name at the one joint (sole caller census stands). Trigger: a second token-shaped caller
  of `_bind_resumed`, or mode variable moves under runner. Proof: `static-reviewed`.
- **R9 One exact-bool / exact-int predicate helper.** Folder exact-bool sites: 1 (debug ack;
  root `ErrorPolicy` guard is its sibling per-switch refusal, wording/consequence per site,
  no plausible predicate change — exact `bool` admits no subclass). Exact-int: upload size
  (refuse) vs page value (clamp-fallback) vs root `_is_builtin_number` (admits float):
  different correct answers. C22. Trigger: a Decision stating one exact-type configuration
  rule for all switches, or a third budget exact-int site (helper then belongs beside root
  `_is_builtin_number`). Proof: `execution-verified` refusals (428-run), sharing static.
- **R10 One Relay python-name vocabulary table.** HEAD folder spellings: `ids` (charge test),
  `edges` list-field token, `first`/`last` page args — subsets answering different decisions
  at different stages; names are Strawberry-declared (upstream-owned, not our rule); optimizer
  selection unwrap + connections message spellings outside folder are their own decisions
  (resource file R2 stands). Trigger: a Decision naming one vocabulary owner with per-consumer
  subset declarations. Proof: `static-reviewed` (bodies + token census at HEAD read).
- **R11 Extract `field_def → mutation class` bridge shared with `schema.py`.** One-line
  composition of two existing owners (`wrapped_resolver`, `MUTATION_CLASS_MARKER`) with
  disjoint remainders (spec map here, transaction window there); marker rename = 1 edit at
  the constant, 0 consumer edits. Trigger: a third bridge site or logic (flavor dispatch,
  marker chains) joins the line. Proof: `static-reviewed` (both bodies read in file trace;
  HEAD bridge body unchanged in shape).
- **R12 Route unmeasurable-upload rejection through `policy.check`.** Wire shape single-owned
  by root `ResourceLimitExceeded.__init__`; HEAD `_charge_file` hand-rolled `limit+1` charge
  and root `check_deadline` are the deliberate unmeasurable pair (cross-referenced in root
  docstring); deadline site cannot use `check()` (ceil-derived limit). Trigger: a third
  unmeasurable spelling or `check()` grows an unmeasurable form. Proof: `static-reviewed`
  (ctor census stands; HEAD body `:603-609` read).
- **R13 Lazy (PEP 562) exports for `extensions/` vs eager imports.** Lazy family guards
  optional dependencies with install-hint refusals; folder has none (HEAD import census:
  stdlib/Django/Strawberry/graphql-core/package only; sole soft-dep hit is a debug docstring
  mention). Lazy mirror keeps add-name at 2 (table + `TYPE_CHECKING` mirror) — machinery
  with no obligation relieved. Trigger: an extension gains an optional/heavy dependency
  needing a guard, or a spec requires side-effect-free extensions import. Proof:
  `static-reviewed` (import census; `6089a09a4` removed the old hard-dep docstring sentence
  but the claim still verifies by census).
- **R14 Replace coordinator with per-alias `CaptureQueriesContext`.** Upstream context opens
  only its supplied connection (per-alias entry would initialize unused connections) and has
  no overlap refcount/saved-value restore — both are F3 contract properties. Trigger: Django
  ships a multi-connection context with saved restore + overlap-safe nesting. Proof:
  `static-reviewed` (coordinator body; behavior `execution-verified` in 428-run).
- **R15 Fold enforcement reads into construction ladder.** Different inputs (schema attribute
  vs caller/setting/mapping) and spec-pinned tests (real-class refusal at declaration vs
  `isinstance` fallback at reading, Decision 7); recognition half is now single-owned (F6),
  ladder assembly correctly stays per site. Trigger: a Decision stating one resolution
  helper for both times. Proof: `static-reviewed` (family artifact F3 stands; folder recount
  C3/C20 agrees).

## Defects

- **D1 MINOR (oracle gap, tests via Worker-0) — no independent oracle pins any leaf `__all__`
  exactly.** Census over 523 `.py` in `tests/`+`examples/`: 0 files spell a leaf `__all__`
  (`extensions/__init__` 3-list, `debug` 1-name, `error_policy` 4-name, `operation_state`
  2-name, `resource_policy` 1-name) and 0 star-import a leaf; named-import consumers cannot
  catch widening/narrowing (e.g. adding `OperationState` to `extensions.__all__`). Root
  surface carries the exact-tuple pin (`tests/base/test_init.py`, green in 428-run) these
  leaves lack. Three leaves were already routed by their file items; folder scope adds the
  `debug` and `error_policy` leaves, whose file items recorded no oracle defect. Owner:
  tests via Worker-0 on a named card; zero-edit folder item records, does not fix.
- **D2 LOW robustness (debug via Worker-0) — terminal walk unbounded; non-finite durations
  serialize.** Deliberate in `42261ff7d` ("only application code could reach them"; specs/
  tests updated in-commit): `_terminal_original_error` is now a bare `while` with no identity
  set or hop ceiling (a cyclic `original_error` chain constructed by application code would
  spin inside teardown, where the surrounding `try` cannot catch a non-raising loop), and
  `_serialize_sql_row` no longer refuses non-finite `time` values (Django-written entries are
  finite; a forged log entry is application code). Trusted-code reachability only
  ([GOAL.md][goal] trust boundary), so robustness routing, not a contract defect; no
  consolidation in this item depends on the removed bounds. Fix shape if homed: restore
  identity-set + ceiling in `_terminal_original_error` (1 site, C16) under a spec note.
- Checked and cleared at folder scope: verdict memo keying (pathful verdict depends only on
  the shared original + path premise; pathless errors bypass memo — `_is_unexpected` bodies +
  428-run cause/classified-once rows); `_masked` second `_raised_error` call (log-only, same
  verdict object); stream-hook adoption without copy (Decision 11 in-place frame rule);
  `on_parse` document-`None` early return (nothing parsed to charge); `_build_payload`
  per-snapshot `remaining` never negative (slice-clamped); `_bind` handover restore captures
  prior `_resume_stack` by value at callback registration; `_serialize_exception` limit logic
  (`sys.tracebacklimit` presence) matches its docstring; drift behavior changes all carry
  in-commit spec/test updates (drift table); outside-operation guard shapes (refuse/inert/
  tolerant) each documented at their hooks; `schema.py::_masked_escape` direct policy read
  (schema always carries validated policy; family F4 rejection stands).

## Pending execution

proof: uv run pytest -n0 --no-cov -p no:randomly examples/fakeshop/test_query/test_extension_isolation_api.py examples/fakeshop/test_query/test_debug_extension_api.py examples/fakeshop/test_query/test_error_policy_api.py examples/fakeshop/test_query/test_resource_policy_api.py — discharges live-tier async/streamed equivalence for F2-F5 seams at the gate (package-tier halves execution-verified by the 428-run above; live rows are the independent HTTP oracles, not rerun in this item).

## Judgment

Proved zero-edit: 176/176 HEAD statements assigned (file-local rows recount 1 per challenged
rule; family landings recount 1 owner each); remaining >1 counts are measured rejections with
triggers (R1-R15). No second definition, cross-flavor mirror, or unassigned remainder found in
the folder or its cross-boundary consumers. Two routed defects: D1 oracle pins (tests),
D2 deliberate-bound robustness (debug). Worker-2 must re-check enumeration member-by-member,
the ten-commit drift map, census recounts (subclasses, DEBUG sites, carried/real calls,
stash gate), D1/D2 severity, and discharge the one `proof:` live-tier entry.

<!-- LINK DEFINITIONS -->

<!-- Root -->
[goal]: ../../GOAL.md

<!-- docs/ -->

<!-- docs/SPECS/ -->

<!-- docs/builder/ -->

<!-- django_strawberry_framework/ -->

<!-- tests/ -->

<!-- examples/ -->

<!-- scripts/ -->

<!-- .venv/ -->

<!-- External -->


# DRY review: `real-type-membership`

Status: ready-for-verification/1
Run: 0.0.15 2026-12-28-1

## System trace

Rule: ask a consumer value's real class (`issubclass(type(value), C)`), never a `__class__`
claim, so a lazy proxy is judged as itself (factory unrun), a claiming `__class__` cannot
pass, and a raising `__class__` answers `False` instead of raising. Owner before: the five
bodies in [`utils/_narrowing.py`][narrowing] (`is_str`, `is_class`, `is_real_mapping`,
`is_real_instance`, `is_text_atom`). Census at fix-copy HEAD `e71083c6f` (128 package `.py`,
AST walk for `issubclass(type(...), ...)`, scratch `census.py` in the item evidence root):
20 sites - the 5 owner bodies plus 15 inline restatements in 10 files (R1 single-class 9,
R2 tuple-arg 6). Records counted 14 in 9 files; the extra site is
[`extensions/resource_policy.py::_ValueBudget.charge`][resource-policy] (`File` ask, landed
in `f168f1b5e` after the records snapshot) - same mechanism, taken into R1 (drift note D2).
R3: the model-class ask had 2 spellings - [`utils/relations.py::is_model_class`][relations]
and one inline body in [`types/base.py::_validate_meta`][types-base].
Roles: owner bodies are the only definitions after this change; the 15 inline sites were
definitions by the change challenge (F1/F2); composing consumers of `is_real_instance` /
`is_real_mapping` (48 hits in 16 files at records) are enforcement sites, not counted;
oracles in [`tests/utils/test_narrowing.py`][test-narrowing] and the consumer suites spell
verdicts and refusals literally and never read the owner body. Wire-visible behaviour is
unchanged everywhere (F1-F3 distinct-behaviour notes); configuration is untouched.
Drift: fix copy at shared `e71083c6f`; shared main moved to `670cf77e7` during the run
(land dry-run at save time below applies cleanly over every touched path; no item path
needed a merge).
Probes: census before (20 sites) and after (5, owner file only); targeted runs and
failability mutations under `## Implementation (Worker-1)`.
Freshness (post-change blobs, `git hash-object`): [`utils/_narrowing.py`][narrowing]
`648f8ed7c353`, [`extensions/operation_state.py`][operation-state] `cc6fa14cfc63`,
[`extensions/resource_policy.py`][resource-policy] `b65f86c499f7`, [`routers.py`][routers]
`eb344d785c1e`, [`sets_mixins.py`][sets-mixins] `bbd29aa1129a`,
[`types/base.py`][types-base] `04534eeeacf5`, [`utils/inputs.py`][utils-inputs]
`92e0bded55f0`, [`tests/types/test_base.py`][test-base] `500b300c813b`,
[`auth/mutations.py`][auth-mutations] `157216e29a84`,
[`filters/base.py`][filters-base] `0866c2f0317e`, [`utils/introspection.py`][introspection]
`ea3d98aada74`, [`utils/typing.py`][utils-typing] `5f25484f38d3`,
[`tests/utils/test_narrowing.py`][test-narrowing] `fa78f5464bd4`;
[`utils/relations.py`][relations] unchanged at `d4842a547145` (definition byte-identical).
Searched population: all 128 package `.py` (AST), plus exact-type and non-type `issubclass`
sweeps for out-of-scope classification (F4).

## Verification

### Matrix

| Axis | Discharge |
|---|---|
| 1 Cross-flavor mirroring | Whole-package AST census: every inline `issubclass(type(...))` restatement found in routers, extensions, types, filters, auth, sets_mixins, utils (Enumeration); no flavor redefines a narrowing name, and domain predicates (`is_model_class`, `is_permission_class`) compose `is_class` by name. |
| 2 Sync/async twins | Searched: the owner predicates are sync pure reads answering for both colours; no async twin exists. Consumers on async paths (resource charge, operation binding) call the same sync predicate. |
| 3 Derived rather than repeated | The real class is derived once per ask through `type(value)`; restating `issubclass(type(...))` at 15 sites was the repeated derivation. Exact-type (`type(x) is C`, 64 AST compares) derives a different fact (identity, subclasses fail) - F4. |
| 4 Inverse / round-trip pairs | None: the ask is one-way with no encode/decode pair. `is_model_class` (R3) is the class-valued inverse ask over the same `is_class` owner and stays homed in relations. |
| 5 Restated contracts | Contract: owner docstrings in [`utils/_narrowing.py`][narrowing] (real-type grammar, lazy-proxy rule). Oracles: narrowing suite claims/raising/lazy rows spell verdicts independently; consumer suites spell refusals. Projections: consumer docstrings naming the real-class ask - wording unchanged, still true through composition. |
| 6 Enforcement by omission | All 15 inline sites enumerated and converted (post-change census: owner file only). Remaining spellings that look alike but answer different questions are classified in F4 with reasons, not silently left. |

### Enumeration

Instrument: AST walk for `issubclass(type(...), ...)` over the 128 package `.py` at
`e71083c6f` (scratch `census.py`); `type(x) is/in` Compare walk and non-type `issubclass`
walk for F4 classification. Every hit lands in exactly one home:

| Site (`path::symbol`) | Ask | Home |
|---|---|---|
| `utils/_narrowing.py` owner bodies (`is_str`, `is_class`, `is_real_mapping`, `is_real_instance`, `is_text_atom`) | fixed classes + caller `cls` | F1/F2 owner (definitions; `is_real_instance` body unchanged, tuple/coroutine/File overloads + `is_real_collection`/`is_real_sequence` predicates added) |
| `extensions/operation_state.py::_is_operation_bound` | `_OperationBoundExtension` | F1 -> `is_real_instance` |
| `extensions/operation_state.py::_OperationBoundExtension.execution_context` | `DjangoSchema` | F1 -> `is_real_instance` |
| `extensions/resource_policy.py::_ValueBudget.charge` | `File` | F1 -> `is_real_instance` |
| `routers.py::_factory_application` | `types.CoroutineType` | F1 -> `is_real_instance` |
| `sets_mixins.py::require_lookup_names` | `Promise` (second disjunct) | F1 -> `is_real_instance`; exact-`str` first disjunct stays (F4) |
| `types/base.py::_validate_cursor_field` | `Sequence` | F1 -> `is_real_instance` |
| `types/base.py::_normalize_fields_spec` | `Sequence` | F1 -> `is_real_instance` |
| `types/base.py::_meta_optimizer_hints` | `Mapping` | F1 -> `is_real_mapping` |
| `utils/inputs.py::is_re_readable_field_declaration` | `Collection` | F1 -> `is_real_instance` |
| `auth/mutations.py::derive_register_fields` | `(list, tuple)` | F2 -> `is_real_instance` tuple overload |
| `filters/base.py::defers_choices` | `(BaseChoiceIterator, Promise, LazyObject, models.QuerySet)` | F2 -> `is_real_instance` tuple overload |
| `filters/base.py::copied_filter` | `(LazyObject, models.QuerySet)` | F2 -> `is_real_instance` tuple overload |
| `types/base.py::_normalize_sequence_spec` | `(Sequence, AbstractSet)` | F2 -> `is_real_instance` tuple overload |
| `utils/introspection.py::name` | `_NON_CALLABLE_C_TYPES` (tuple variable) | F2 -> `is_real_instance` tuple overload |
| `utils/typing.py::is_async_callable` | `(staticmethod, classmethod)` | F2 -> `is_real_instance` tuple overload |
| `types/base.py::_validate_meta` | `is_class(model) and issubclass(model, models.Model)` inline | F3 -> `is_model_class` |
| `utils/relations.py::is_model_class` | model-class ask (definition) | F3 owner (unchanged) |
| `utils/querysets.py` exact reads (4 sites incl. `_order_term_name`, `_snapshot_routing_intent`) | `type(x) is/in C` exactness | F4 rejected fold (plan row stands; census confirms 0 `issubclass(type(` there) |
| Exact-type compares package-wide (64 AST sites, 33 files, incl. owner `is_exact_*` bodies) | identity only | F4 out of scope (exact family already owned/file-local + rejected rows) |
| `isinstance` twins + non-type `issubclass(value, Base)` asks (89 sites) | `__class__`-falling-back answer, or the value already is the class | F4 out of scope (different mechanism; guarded class asks compose `is_class` by name) |

### Challenges

Definition counts exclude consumers, oracles and projections.

| Sub-rule | Change posited | Definitions forced | Proof |
|---|---|---|---|
| Real-type ask (R1) | Semantics change: judge lazy proxies by wrapped class | Before 5 owner bodies + 9 inline = 14; after 5 owner bodies in 1 file (9 sites compose by name) | execution-verified (F1) |
| Tuple ask (R2) | Tuple form must compose/check under the checker | Before tuple sites could not compose `is_real_instance` (`cls: type[T]` refuses a tuple) - 6 uncomposable copies; after 1 tuple overload in the owner | execution-verified (F2) |
| Real-type ask (R1+R2) | Add a tenth single-class ask site | Before: new inline spelling (20th definition); after: one by-name call | static-reviewed |
| Model-class ask (R3) | `is_model_class` also refuses abstract models | Before 2 (relations body + types/base inline); after 1 (`is_model_class` in relations) | execution-verified (F3) |
| Exact-type reads | Subclass acceptance wanted for order-term reading | Exact sites stay exact by contract (F4) - requiring subclass acceptance is a contract change at the querysets owner, not a fold | static-reviewed |

## Findings

**F1. Single-class inline sites - consolidated (R1).** *Contract:* ask the real class of a
consumer value, subclasses included, never a `__class__` claim
([`utils/_narrowing.py::is_real_instance`][narrowing], `::is_real_mapping` for `Mapping`).
*Sites:* Enumeration R1 rows (9 sites, 7 files before). *Owner/lifetime:* the narrowing
owner - leaf module every consumer already imports or can import without reversing a
dependency (operation_state and utils/inputs import it by name now; `_narrowing` runtime
imports only stdlib + Django `Promise`). Pure per-call reads; nothing stored. *Distinct
behavior:* none at runtime - the composed body is the same `issubclass(type(value), cls)`
expression, same operands, same short-circuit order (`and`/`or` neighbours unchanged at
cursor, re-readable-declaration and lookup-names sites). Checker-side:
`_is_operation_bound` keeps its `TypeIs` claim through the generic overload; the
[`types/base.py::_meta_optimizer_hints`][types-base] site gains `is_real_mapping`'s
`TypeIs[Mapping[object, object]]` claim where the inline spelling claimed nothing the
following `dict_of(object)` read uses - no accepted shape changes. Two bare-ABC sites
needed fixed-class owner predicates (`is_real_collection`, `is_real_sequence`, mirroring
`is_real_mapping`) because the generic overload solves a bare ABC class to
`Unknown`-parameterized claims the strict checker refuses downstream; coroutine and
`File` asks gained object-typed overloads (subscripts homed in `TYPE_CHECKING` aliases)
for the same reason. Runtime expressions are unchanged at every site. *Proof:*
execution-verified (targeted consumer suites + narrowing oracle; Implementation below).
*Negative control:* a `__class__`-claiming or lazy-proxy value must never pass - the
narrowing oracle rows (claims, raising, lazy-unevaluated) plus consumer rows (lazy factory
refused unevaluated, lazy `Meta.model` refused) pin it. *Coupling:* R1 sites in
`types/base.py` share the file's import edit with F2/F3. *Freshness:* trace block above.
Proposed index status: R1 consolidated, owner `utils/_narrowing.py::is_real_instance`
(+ `::is_real_mapping`).

**F2. Tuple-arg inline sites - consolidated (R2).** *Contract:* the same real-class ask
with a class tuple (the `issubclass` tuple form). *Sites:* Enumeration R2 rows (6 sites,
5 files; `filters/base.py::defers_choices` is the multi-line spelling a same-line grep
misses). *Owner/lifetime:* same owner; the family owns the typing decision the records
left open - one overload `is_real_instance(value, cls: tuple[type[object], ...]) -> bool`
beside the single-class overloads, runtime body unchanged (`issubclass` already accepts
the tuple). The tuple overload deliberately claims no `TypeIs` union: every one of the 6
sites is a pure boolean ask (checked per site - neighbours consume `object`:
`iter_of`, `dict_of(...).get`, `getattr`, `_field_name_entries(object)`, `read_attr`
rebind), so a union claim would be machinery no consumer uses. *Distinct behavior:* none
at runtime; checker-side the tuple sites answer `bool` exactly as the inline spelling
did. *Proof:* execution-verified (new tuple oracle rows incl. tuple-variable, claims,
raising and lazy-unevaluated shapes + consumer suites; Implementation below).
*Negative control:* same as F1, plus the tuple rows - a claiming `__class__` must fail
the tuple ask too. *Coupling:* the overload lands with F1 (one owner edit). Proposed
index status: R2 consolidated, owner `utils/_narrowing.py::is_real_instance` tuple
overload.

**F3. Model-class inline site - consolidated (R3).** *Contract:*
`is_model_class(value)` is `is_class(value) and issubclass(value, models.Model)` asked of
the real type ([`utils/relations.py::is_model_class`][relations]). *Sites:* definition in
relations (95 package hits compose by name at records) + one inline body in
[`types/base.py::_validate_meta`][types-base], converted to `is_model_class(model)`.
`types/base.py` already imports the relations owner by name, so no new edge kind.
*Owner/lifetime:* relations (model specialization over the narrowing-owned `is_class`
mechanism); pure per-call read. *Distinct behavior:* none - identical operands and
short-circuit (`is_class` first, model subclass second inside the owner body); the
refusal message is the consumer's own and unchanged. *Proof:* execution-verified
(`test_meta_model_must_be_django_model_class` +
`test_meta_model_that_is_a_lazy_proxy_of_a_model_is_the_typed_rejection` +
new `test_meta_model_must_be_a_model_subclass_not_any_class` through the converted site;
failability mutation in Implementation). *Negative control:* a lazy
proxy of a model class must refuse - the lazy-proxy row is exactly that bypass attempt.
*Coupling:* none. Proposed index status: R3 consolidated, owner
`utils/relations.py::is_model_class`.

**F4. Exact-type reads, isinstance twins, exact-str disjunct - rejected / out of scope.**
*Shared forms considered:* (a) fold exact `type(x) is/in C` reads into the subclass
helpers; (b) route subclass-admitting `isinstance` asks and guarded
`issubclass(value, Base)` class asks through `is_real_instance`; (c) fold the exact-`str`
disjunct in [`sets_mixins.py::require_lookup_names`][sets-mixins] into a real-type ask.
*Contract differences:* (a) Exact reads assert identity against subclass dispatch -
subclasses must fail (order-term reading in
[`utils/querysets.py::_order_term_name`][querysets]: "a subclass can resolve into
anything"; `type(hints) is dict` routing snapshot). Folding into subclass membership
inverts the guard. Census at `e71083c6f`: 0 `issubclass(type(` sites in querysets, 4 exact
sites there; 64 exact compares package-wide, the owned ones already single-sited as
`is_exact_dict`/`is_exact_tuple`/`is_exact_pair` (file-local rows). The plan's rejected
row (`querysets exact-type reads fold`) stands - my census proves the same split, so the
rejection was right and querysets sites are left untouched, noted here and under Defects 1.
(b) `isinstance` answers through a `__class__` fallback by design (the `is_dict` family;
89 non-type `issubclass` sites ask of a value that already is the class under an
`is_class` guard) - converting either changes which values pass (lazy proxies evaluated,
claims admitted), so they are a different rule with their own owners. (c) The exact-`str`
test is the rejected exact-str token row; only its `Promise` disjunct was this family's
(F1), and the pairing/order is unchanged. *Reconsideration triggers:* (a) an exact-class
`TypeGuard` lands in the narrowing owner (then exact sites compose it - already that
family's file-local question, not this one's) or a site is shown to need subclass
acceptance; (b) a site where a `__class__` claim reaching a real-type-gated operation is
contract-required (the records R1 trigger for raw `isinstance`); (c) an owned exact-`str`
predicate. *Proof:* static-reviewed (censuses + sampled bodies read; querysets count
re-derived). Proposed index status: rejected rows stand unchanged.

## Defects

New defects found while tracing: none. Numbered rows (owner in parentheses; routed through
Worker-0, not fixed inside this item):

1. **Known carried restatement, not owned here** (`utils/querysets.py`, its file item):
   `_snapshot_routing_intent` spells `type(hints) is dict` where the same file composes
   `is_exact_dict` elsewhere (records D1, LOW, re-verified present at `e71083c6f`).
   Exact-family business, explicitly outside this consolidation (F4a); behaviour-identical
   today.
2. **Robustness cleared - raising `__class__`** (owner:
   [`utils/_narrowing.py::is_real_instance`][narrowing]): tuple and single asks answer
   `False` without raising; pinned by the new `_RaisingClass` oracle row. Conversion
   preserves the mechanism byte-for-byte.
3. **Robustness cleared - lazy proxies at converted sites** (owners: `auth/mutations.py`,
   `filters/base.py`, `sets_mixins.py`): auth `REQUIRED_FIELDS`, filters choices and sets `Promise` sites still judge
   the proxy as itself with its factory unrun; consumer oracle rows pin each arm.
4. **Robustness cleared - exact guards intact** (owner: `utils/querysets.py` order/seal
   code): no exact read was converted, so subclass-dispatch refusals stand byte-identical.
5. **Robustness cleared - disjunct order** (owner:
   [`sets_mixins.py::require_lookup_names`][sets-mixins]): exact-`str` still tests first,
   `Promise` second; only the second spelling's owner changed.
6. **Oracle gap closed at the converted site, noted for Worker-2** (owner:
   `tests/types/test_base.py` refusal rows): before this change both `Meta.model`
   refusal oracles fed non-classes (`"Category"`, lazy proxy), so the model-subclass
   arm of `is_model_class` had no refusal oracle (a drop-the-arm mutation passed both -
   see Implementation). The new non-model-class row pins that arm at this site; a direct
   `is_model_class` surface oracle remains the relations file item's recorded MINOR.

Sharded/pg cells: inapplicable by construction - every changed line is a pure in-memory
class ask; no database, alias or dialect decision is reached (Worker-2 to judge).

## Implementation (Worker-1)

Tracked changes in fix copy `fix-real-type` at `e71083c6f` (13 files modified, package
net +51 lines: 80 added / 29 deleted across 11 package files; tests +61/-1): tuple,
coroutine and `File`-union overloads + impl-signature widening and the
`is_real_collection`/`is_real_sequence` predicates in [`utils/_narrowing.py`][narrowing]
(runtime bodies are the same `issubclass(type(value), ...)` expressions), the 15 Enumeration conversions with by-name imports added in
`extensions/operation_state.py`, `routers.py`, `types/base.py`, `utils/inputs.py`,
`auth/mutations.py`, `filters/base.py`, `utils/typing.py` (already-imported files compose
directly), the `is_model_class` conversion in [`types/base.py::_validate_meta`][types-base],
new tuple oracle rows in [`tests/utils/test_narrowing.py`][test-narrowing] and the
non-model-class refusal row in `tests/types/test_base.py`. No live-tier
(`examples/fakeshop/test_query/`) row added: every converted line is reachable through
the package suites below and the Meta/class-definition sites have no live GraphQL shape
(their existing oracles sit at the same package tier).
Proofs (all through `heavy` + `work.py run fix-real-type`, `-n0 --no-cov -p no:randomly`,
verbatim tails): Run A (narrowing/typing/introspection/inputs/operation_state/sets_mixins
files) `574 passed in 27.72s`; Run B1 (`tests/types/test_base.py` +
`tests/test_resource_policy.py` files, 5 derive-register nodes, 2 factory nodes) `492
passed in 62.13s`; Run B2 (`tests/filters/test_inputs.py -k "defers_choices or
copied_filter"`) `17 passed, 776 deselected in 21.05s`; new model row with its 2 siblings
`3 passed in 1.20s`; final-tree retest after the gate-driven checker-shape corrections
below (narrowing/inputs/types files) `491 passed in 21.88s`.
Failability (manual mutations in the fix copy, restores byte-proved by `git hash-object`
+ `cmp`): (1) narrowing body `issubclass(type(value), cls)` -> `isinstance(value, cls)`
failed exactly `test_is_real_instance_asks_the_real_class_and_never_evaluates_a_lazy_proxy`
+ `test_is_real_instance_accepts_a_class_tuple_asked_of_the_real_class` (`2 failed, 30
passed in 1.02s`; claims row `assert True is False`, lazy row evaluated the factory);
restored byte-identical to its pre-mutation blob at mutation time. (2) relations body dropping the model arm
(`return is_class(value)`) first passed both pre-existing refusal rows unchanged (`2
passed in 0.76s` - both feed non-classes), which is why the non-model-class row was added;
with it, the same mutation failed exactly
`test_meta_model_must_be_a_model_subclass_not_any_class` (`1 failed, 2 passed in 1.24s`;
downstream `AttributeError: type object 'int' has no attribute '_meta'` instead of the
typed refusal); relations restored to blob `d4842a547145`, identical.
Lint: `ruff check --fix` + `ruff format` clean on all 13 touched `.py` paths (format
last); `check_trailing_commas.py` violations 0 (it collapsed the widened impl signature
to one line; artifact `.md` is excluded from that script).
Gate (`heavy uv run python scripts/work.py gate fix-real-type` from shared): PASS on the
third run (`gate: PASS`, all 27 checks incl. both basedpyright configs,
`check_public_types.py`, line-count). The first run failed basedpyright on
`Unknown`-parameterized narrowings from bare generic classes (`File`, `CoroutineType`,
`Sequence`, `Collection`); the corrections above (object-typed overloads, two
fixed-class predicates, no casts - the second run refused the interim cast shape as
suppression growth and unhomed annotation subscripts) are the recorded fix.
Land dry-run: `work.py land fix-real-type --dry-run` against shared HEAD `670cf77e7`
listed all 14 paths as `would land` (clean apply over the drift since `e71083c6f`; no
merge was needed and the census above still holds at the pin). Post-change AST census: 7
`issubclass(type(...))` sites, all owner bodies in [`utils/_narrowing.py`][narrowing]
(the 5 originals plus `is_real_collection`/`is_real_sequence`).

## What shrinks

Definitions a real-type semantics change must touch: 20 (5 owner bodies + 15 inline
restatements) -> 7 owner bodies in one file; model-class ask 2 spellings -> 1. Net
package lines +51 (80 added / 29 deleted: owner overloads/predicates/docstrings, consumer
import lines, site lines otherwise 1-for-1; `filters/base.py::defers_choices` keeps its
exploded tuple). Machinery attestation: three overloads (tuple, coroutine, `File` union)
and two fixed-class predicates on the existing owner, mirroring the `is_real_mapping`
precedent - no new module, wrapper or stored state; every runtime body is the
already-present `issubclass` call.

## Judgment

Consolidated: every inline `issubclass(type(...))` restatement (9 single-class, 6
tuple-arg) composes [`utils/_narrowing.py::is_real_instance`][narrowing] (Mapping site:
`::is_real_mapping`) by name, and the one inline model-class body composes
[`utils/relations.py::is_model_class`][relations]; runtime expressions are byte-identical,
exact-type and isinstance spellings stay separate by contract (F4). Sharded/pg
inapplicable by construction.

<!-- LINK DEFINITIONS -->

<!-- Root -->

<!-- docs/ -->

<!-- docs/SPECS/ -->

<!-- docs/builder/ -->

<!-- django_strawberry_framework/ -->
[auth-mutations]: ../../django_strawberry_framework/auth/mutations.py
[filters-base]: ../../django_strawberry_framework/filters/base.py
[introspection]: ../../django_strawberry_framework/utils/introspection.py
[narrowing]: ../../django_strawberry_framework/utils/_narrowing.py
[operation-state]: ../../django_strawberry_framework/extensions/operation_state.py
[querysets]: ../../django_strawberry_framework/utils/querysets.py
[relations]: ../../django_strawberry_framework/utils/relations.py
[resource-policy]: ../../django_strawberry_framework/extensions/resource_policy.py
[routers]: ../../django_strawberry_framework/routers.py
[sets-mixins]: ../../django_strawberry_framework/sets_mixins.py
[types-base]: ../../django_strawberry_framework/types/base.py
[utils-inputs]: ../../django_strawberry_framework/utils/inputs.py
[utils-typing]: ../../django_strawberry_framework/utils/typing.py

<!-- tests/ -->
[test-base]: ../../tests/types/test_base.py
[test-narrowing]: ../../tests/utils/test_narrowing.py

<!-- examples/ -->

<!-- scripts/ -->

<!-- .venv/ -->

<!-- External -->


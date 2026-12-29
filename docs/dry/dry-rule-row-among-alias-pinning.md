# DRY review: `row-among-alias-pinning`

Status: ready-for-verification/1
Run: 0.0.15 2026-12-28-1

## System trace

The rule: rows explicitly pinned to an alias other than the outer
statement's alias cannot be tested inside that statement (Django refuses
another database's subquery), so the row-among builders fall back to
their `pk__in` forms; unpinned rows follow the outer statement wherever
it runs. Before this item the test `queryset_db(rows) not in (None, using)`
was independently spelled by [`optimizer/predicates.py::row_among`][predicates]
and [`optimizer/predicates.py::row_among_any`][predicates] (the `not` and
`or` arms composed by [`filters/inputs.py::LOGIC_OP_NOT`][filters-inputs] /
[`filters/inputs.py::LOGIC_OP_OR`][filters-inputs]). One authority now:
[`optimizer/predicates.py::_pinned_elsewhere`][predicates], composed by
both builders. The pin read itself stays single-owned by
[`utils/_queryset_private.py::queryset_db`][queryset-private]; no direct
`_db` read bypasses it in package code (one comment in
[`optimizer/nested_planner.py::_window_base_queryset`][nested-planner]
quotes Django's own spelling). [`optimizer/predicates.py::link_among`][predicates]
spells no alias test: its sole consumer
[`permissions.py::_walk`][permissions] seals routing first (its docstring
now states that precondition, D4 below).

## Verification

### Matrix

1. Cross-flavor mirroring — swept: filters (`inputs` compose lambdas,
   `sets` declaration check, hop repin), orders (no pin test; `.db`
   seeding only), permissions (cascade seal + [`permissions.py::_walk`][permissions]
   refusal), optimizer (`plans` source pick, `nested_planner` seed gate,
   `single_parent_fetch` repin), utils (`querysets` seal, write pin).
   Pinned-elsewhere spellings outside `predicates.py` are refusal sites
   (Findings, rejected folds), not fallback twins.
2. Sync/async twins — none: both builders are sync ORM-expression
   constructors; async filter/order paths call the same sync builders.
3. Derived rather than repeated knowledge — the explicit pin is read
   only through [`utils/_queryset_private.py::queryset_db`][queryset-private]
   (70-consumers population per the predicates file item; re-counted here
   by symbol in Enumeration). Resolved-alias (`.db`) derivations are a
   distinct population (router-resolved fact for compiling/seeding),
   censused separately below.
4. Inverse/round-trip pairs — none: the test is one-way (pin vs alias);
   no parse side reads it back.
5. Contracts in other media — builder docstrings are the contract
   (fallback stated at both siblings); oracles:
   `tests/filters/test_inputs.py::test_logic_operator_composition_semantics`
   (same-alias SQL shapes through the real compose lambdas, pre-existing),
   new builder-tier rows below. No GLOSSARY/TREE restatement of the test
   was found.
6. Enforcement by omission — enumerated every explicit-pin comparison
   (Enumeration): `link_among` is the one omission neighbour, sealed by
   its sole consumer; no other builder composes a subquery from
   caller rows without either the seal or this test
   ([`optimizer/predicates.py::correlated_inner_root`][predicates] pins
   its inner root onto the outer alias by construction).

### Enumeration

Instrument: package-wide grep over `django_strawberry_framework/**/*.py`
in this copy at `54e401c38` for `queryset_db(`, `not in (None`,
`is not None and … !=`, `.using(`, `._db`, `queryset.db` and the
`row_among` call graph; every hit read in context. Roles: D = definition
of the pinned-elsewhere test, C = consumer/composition, X = distinct
decision (see Findings).

| Site | Role |
|---|---|
| [`optimizer/predicates.py::row_among`][predicates] | D (fallback) → C of `_pinned_elsewhere` |
| [`optimizer/predicates.py::row_among_any`][predicates] | D (fallback wrap) → C of `_pinned_elsewhere` |
| [`optimizer/predicates.py::_pinned_elsewhere`][predicates] | D (new, sole fallback-test definition) |
| [`utils/querysets.py::_seal_or_defect`][querysets] (`db not in (None, required_alias)` + policy gate) | X refusal (seal) |
| [`utils/querysets.py::_with_prefetch_children_served`][querysets] (`child_db is not None and child_db != alias`) | X refusal (prefetch defect) |
| [`utils/write_transaction.py::pin_write_queryset`][write-transaction] (`hook_alias is not None and hook_alias != alias`) | X refusal (plan-rejected fold, respected) |
| [`filters/sets.py::_check_related_queryset_alias`][filters-sets] (`pinned is not None and pinned != using`) | X refusal (declaration boundary) |
| [`permissions.py::_walk`][permissions] (`state.alias is None and routed is not None`) | C enforcement for `link_among` (routed-at-all predicate, no comparison alias) |
| [`optimizer/predicates.py::link_among`][predicates] | omission neighbour; precondition now in docstring |
| [`optimizer/nested_planner.py::_window_base_queryset`][nested-planner] (`queryset_db(seed)` truthy) | X pinned-at-all seed refusal (no comparison alias) |
| [`utils/_queryset_private.py::unshared_lookups`][queryset-private] (`queryset_db(...) is None` conjunct) | X repin-if-unpinned construction |
| [`utils/querysets.py::related_queryset`][querysets], [`utils/querysets.py::_snapshot_routing_intent`][querysets], [`utils/querysets.py::related_manager_rows`][querysets], [`utils/querysets.py::_prepared_visibility_source`][querysets] | C derivations/constructions (fallback value, explicit-or-resolved snapshot, alias propagation, required-alias source) |
| [`filters/inputs.py::LOGIC_OP_NOT`][filters-inputs] (`using=queryset_db(outer)`) | C alias sourcing for `row_among` |
| [`filters/sets.py`][filters-sets] hop choices repin (`queryset_db(choices) is None` → `.using(using)`) | C repin construction, paired with the `_check_related_queryset_alias` call above it |
| [`optimizer/plans.py`][plans] (`source if queryset_db(rows) is None else rows`) | X generic-key source pick |
| [`optimizer/predicates.py::correlated_inner_root`][predicates], [`optimizer/single_parent_fetch.py`][single-parent] (`.using(queryset.db)`) | C pin constructions (single-parent fold already plan-rejected) |

### Challenges

Definition counts exclude consumers/oracles/projections.

- *Unpinned rows stop being compatible* (`None` counts as elsewhere):
  before, 2 fallback definitions ([`optimizer/predicates.py::row_among`][predicates],
  [`optimizer/predicates.py::row_among_any`][predicates]); after, 1
  ([`optimizer/predicates.py::_pinned_elsewhere`][predicates]). The four
  refusal spellings above keep their own `None` handling by contract
  (rejected folds; a package-wide portability redefinition is their
  shared trigger, below).
- *Fallback becomes refusal* (cross-pinned rows rejected instead of
  read via `pk__in`): before and after, the disposition lives at the
  two builders (2 sites — `EXISTS`→`pk__in` vs union-arm wrap are
  different fallback forms, file-local R3 of the predicates file item);
  what this consolidation owns is the test both dispositions share.
- *Router-resolved alias counts as pinned* (explicit → resolved):
  before, 2 here reading [`utils/_queryset_private.py::queryset_db`][queryset-private];
  after, 1, still explicit-only. Resolved-alias sites (`.db` compiler
  probes in lateral/plans, relay, order seeds, filter `using=queryset.db`
  threading) already spell the resolved fact on purpose and do not move.
- *`row_among_any` outer sourcing*: before, `using` derived inside
  [`optimizer/predicates.py::row_among_any`][predicates] and by the
  caller for [`optimizer/predicates.py::row_among`][predicates]
  ([`filters/inputs.py::LOGIC_OP_NOT`][filters-inputs]); unchanged —
  signatures are the builders' existing boundary (see Distinct behavior).

## Findings

**R1. Fallback pinning test in the row-among builders — consolidated.**
*Contract + variation:* rows pinned to an alias other than the outer
statement's fall back from `EXISTS`/union-arm to `pk__in` forms;
unpinned rows never fall back. Varies only on (rows pin, outer alias).
*Sites + roles:* Enumeration rows 1–3. *Challenges:* above (2 → 1).
*Owner + lifetime:* [`optimizer/predicates.py::_pinned_elsewhere`][predicates]
beside its two consumers — the fallback decision's home; the pin read
stays with [`utils/_queryset_private.py::queryset_db`][queryset-private]
(no reversed dependency: `utils/querysets.py` cannot import this module
back, and the seal is a different decision). Pure, not cached; reads no
state beyond the pin. *Migration:* each former spelling becomes the
helper call, first operand of the same `or` chain (short-circuit order,
read count and exception surface unchanged).
*Shrinkage:* production `optimizer/predicates.py` +15/−3 (net +12;
886 → 898 lines; package stays far under the 95,000 limit); tests
+82/−1. Machinery added: none beyond the one predicate both sites
already spelled — no new shared state, no wrapper at any other boundary.
*Distinct behavior:* the fallback forms stay per-builder (R3);
[`optimizer/predicates.py::row_among`][predicates] keeps its
caller-supplied `using` and [`optimizer/predicates.py::row_among_any`][predicates]
its internal derivation from `outer` (it needs `outer` regardless for
its model rows); refusal sites keep their spellings (rejected folds
below). *Behavioral proof:* `execution-verified` (this copy, through
`heavy` + `work.py run fix-row-among`, `-n0 --no-cov -p no:randomly`) —
new `test_row_among_pinned_elsewhere_falls_back_to_pk_in` and
`test_row_among_any_pinned_elsewhere_reads_one_subquery_down` in
`tests/optimizer/test_predicates.py` (cross-pinned → `pk__in` tuple /
`in`-wrapped union arm; same-alias and unpinned controls → `EXISTS` /
raw arms, structural on the `Q` because compiling against `shard_b`
needs the sharded layout and no live query produces cross-pinned arms —
the seal refuses them first); pre-existing
`test_logic_operator_composition_semantics` (real compose lambdas,
same-alias shapes) still green. Exact lines in Implementation.
*Negative control:* cross-alias rows under both builders must take the
fallback, never a silent in-statement `EXISTS`/raw union arm on the
wrong alias — the two new tests are that bypass attempt; failability
(mutating the helper) recorded in Implementation.
*Coupling:* none; no consumer signature changes.
*Freshness:* `optimizer/predicates.py` `606360ccefae6d51f64bf19874803f13f1c19f6a`
(at base `54e401c38`) → `4d23a6c4f94e02a40d014bcad915bd71019b78fd`;
`tests/optimizer/test_predicates.py` `04c8a66440d7344bceb44c77e45c8842eb580dd7`
→ `6b949eec8d408ac8882e10bcd71a4d86fa716a1a`. Searched population: every
`.py` under `django_strawberry_framework/` plus `row_among` in
`tests/`/`examples/`. Contract sources: predicates file item F1
(records copy `docs/dry/dry-file-optimizer__predicates.md`), builder
docstrings, spec-023 multi-db (test file header).

Rejected folds (fresh challenges; each refusal spelling is behaviourally
the same boolean today — `None` compatible, concrete alias compared —
but a different package decision):

| Candidate | Contract difference | Reconsideration trigger |
|---|---|---|
| Seal refusal ([`utils/querysets.py::_seal_or_defect`][querysets]) | Refuses the hook result (`alias` defect) under `_SealPolicy.require_shared_alias` / a required alias; predicates fall back to reading the rows. Policy-varying conjunct has no fallback counterpart. | The seal adopts fallback disposition, or package portability semantics redefine "pinned" beyond Django's `_db` (then one predicate in [`utils/_queryset_private.py`][queryset-private] owns all six spellings). |
| Prefetch-child refusal ([`utils/querysets.py::_with_prefetch_children_served`][querysets]) | Refuses one `Prefetch` child as a `prefetch` defect inside the seal's serve pass; same disposition gap as the seal row. | Same trigger as the seal row. |
| Write pin ([`utils/write_transaction.py::pin_write_queryset`][write-transaction]) | Plan-rejected (write-transaction file item R2, plan row `write-transaction row-among vs pin_write_queryset alias-mismatch fold`): fail-closed on pretended atomicity vs read-planning fallback. Respected unchanged. | R2's trigger: a third boundary adopts the same mismatch decision, or the maintainer rules the dispositions one rule. |
| Declaration refusal ([`filters/sets.py::_check_related_queryset_alias`][filters-sets]) | Refuses a declared `RelatedFilter(queryset=)` at the request boundary (`using` is the request's concrete alias); subject is consumer declaration text, disposition is `ConfigurationError`, not a planning fallback. | Same trigger as the seal row. |
| `.using(queryset.db)` constructions ([`optimizer/single_parent_fetch.py`][single-parent] et al.) | Build/pin a statement's alias; test nothing. Already plan-rejected against this family for `single_parent_fetch`. | A construction site needing refuse/fallback-on-mismatch semantics. |
| Resolved-alias (`.db`) reads | Router-resolved fact (compiling, seeding, threading), not the explicit pin; Django's own seam, spelled per purpose. | A site needing the explicit-pin answer — it composes [`utils/_queryset_private.py::queryset_db`][queryset-private] today. |

## Defects

- D1. LOW (owner: [`optimizer/predicates.py`][predicates], predicates
  file item D4): [`optimizer/predicates.py::link_among`][predicates]
  docstring omitted the same-alias precondition its siblings state.
  Disposition in this item: the precondition sentence now stands at the
  owner (sole consumer seals routing via
  [`permissions.py::_walk`][permissions]); no body or wire change.
  Worker-2 to judge whether owner prose here is consolidation scope or
  a defect fix riding along.
- D2. MINOR, pre-existing oracle gap (owner: tests via Worker-0): no
  committed test pinned the cross-alias fallback before this item (the
  predicates file item's Worker-2 probe was evidence-root only). Closed
  for both builders by the new tests in this change; recorded so the
  close is auditable, not silently assumed.

No other defect found while tracing; in particular no reachable wrong
path: every refusal spelling's `None` handling matches its stated
contract, and `link_among` has no caller outside the sealed walk.

## Robustness rows

- R-1. Sharded/postgres cells unverified locally: the fallback decides
  alias routing and planner shapes by design, so neither cell is
  inapplicable by construction. The default-cell tests exercise alias
  strings/`Q` structure without executing cross-database queries; live
  `FAKESHOP_SHARDED=1` / postgres runs ride Actions and the
  maintainer's cell word (see Pending execution).
- R-2. `using` sourcing asymmetry kept ([`optimizer/predicates.py::row_among`][predicates]
  caller-supplied vs [`optimizer/predicates.py::row_among_any`][predicates]
  derived from `outer`): unifying signatures would churn both builders'
  boundary for no decision change — the test, not the sourcing, is the
  duplicated rule. Reconsider if a third builder appears.

## Implementation (Worker-1)

In [`optimizer/predicates.py`][predicates]: `_pinned_elsewhere` added
beside its consumers; [`optimizer/predicates.py::row_among`][predicates]
and [`optimizer/predicates.py::row_among_any`][predicates] compose it as
the first operand of their existing fallback chains;
[`optimizer/predicates.py::link_among`][predicates] gains the
sealed-precondition sentence only. In `tests/optimizer/test_predicates.py`:
`test_row_among_pinned_elsewhere_falls_back_to_pk_in` (7 pin/alias
combinations) and `test_row_among_any_pinned_elsewhere_reads_one_subquery_down`
(raw vs `in`-wrapped union arms, both orders + pinned outer), with the
`_union_arm_lookup_names` structural reader. Pre-edit probes of the `Q`
shapes ran in the item evidence root (`probe_q.py`, `probe_any.py`).
Evidence (all through `heavy` + `work.py run fix-row-among`,
`-n0 --no-cov -p no:randomly`): after edits, `tests/optimizer/test_predicates.py`
plus the two logic-composition nodes — `15 passed in 23.38s`, including
both new tests. Failability: helper forced `return False` → both new
tests `FAILED` (`2 failed in 17.35s`); forced `return True` → both new
tests `FAILED` (`2 failed in 19.16s`); restored byte-identical
(`git hash-object` `4d23a6c4f94e02a40d014bcad915bd71019b78fd` before and
after). `uv run ruff check --fix` → `All checks passed!`;
`uv run ruff format` → `2 files left unchanged` (both touched `.py`).
Gate (first run): `gate: FAIL (2 of 27: basedpyright, basedpyright
-p pyrightconfig.floor.json)` — 7/5 diagnostics, all in the new test
helper's `Any`-typed reads; fixed by routing those reads through
`read_attr`/`list_of`/`is_tuple` (no suppressions added). Targeted
re-check through `heavy` + `work.py run fix-row-among`: `0 errors, 0
warnings, 0 notes` under both configs on the test file, both new tests
`2 passed`. Full gate re-run: `heavy uv run python scripts/work.py gate
fix-row-among` → `gate: PASS` (all 27 checks, basedpyright both configs
included).

Drift: base `54e401c38` (= shared HEAD at dispatch and at first edit).
Shared HEAD at save time is `e71083c6f` (nine commits landed during this
item, incl. the recognized-fetch optimizer refactor); `git diff
54e401c38..e71083c6f` over this item's three paths is empty, and the
pinned-elsewhere census re-derived on shared HEAD still counts the two
former spellings in `optimizer/predicates.py` — no census site moved.
`work.py land --dry-run fix-row-among` against `e71083c6f`: clean —
`would land:` exactly [`optimizer/predicates.py`][predicates],
`docs/dry/dry-rule-row-among-alias-pinning.md`,
`tests/optimizer/test_predicates.py`. No merge needed; fingerprints
above are this copy's blobs at its base.

## Pending execution

- proof: `FAKESHOP_SHARDED=1` live cross-alias `not`/`or` filtering over
  real shard databases — owed by the maintainer's cell word, not run
  here (R-1); the fallback grammar is discharged on the default cell by
  the new structural tests above.
- gate: `heavy uv run python scripts/work.py gate fix-row-among` (run
  in this copy; result in Implementation).

## Judgment

One fallback test, one owner: two spellings → `_pinned_elsewhere`,
byte-identical predicate and short-circuit position, both builders
reading the same answer. Refusal neighbours keep their contracts under
recorded rejections with triggers. No wire or config behavior change.
Ready for verification.

<!-- LINK DEFINITIONS -->

<!-- Root -->

<!-- docs/ -->

<!-- docs/SPECS/ -->

<!-- docs/builder/ -->

<!-- django_strawberry_framework/ -->
[predicates]: ../../django_strawberry_framework/optimizer/predicates.py
[querysets]: ../../django_strawberry_framework/utils/querysets.py
[queryset-private]: ../../django_strawberry_framework/utils/_queryset_private.py
[write-transaction]: ../../django_strawberry_framework/utils/write_transaction.py
[permissions]: ../../django_strawberry_framework/permissions.py
[nested-planner]: ../../django_strawberry_framework/optimizer/nested_planner.py
[single-parent]: ../../django_strawberry_framework/optimizer/single_parent_fetch.py
[plans]: ../../django_strawberry_framework/optimizer/plans.py
[filters-sets]: ../../django_strawberry_framework/filters/sets.py
[filters-inputs]: ../../django_strawberry_framework/filters/inputs.py

<!-- tests/ -->

<!-- examples/ -->

<!-- scripts/ -->

<!-- .venv/ -->

<!-- External -->

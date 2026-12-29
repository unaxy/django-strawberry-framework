# DRY review: `hop-visibility-key`

Status: ready-for-verification/1
Run: 0.0.15 2026-12-28-1

## System trace

One request-wide hop map (`dict[_HopKey, QuerySet]`, alias
[`filters/sets.py::_HopKey`][filters-sets]) holds each hop's visible rows,
derived once per request per database alias. Before this item the key grammar
— `(id(declaration), alias)` for a declared hop, `(scope, alias)` for a scoped
one — was independently spelled by seven functions: [`_hop_key`][filters-sets]
(declared arm via the validated declaration, undeclared arm via `hop.scope`),
[`FilterSet._declared_hop_rows`][filters-sets] /
[`FilterSet._await_declared_hop_rows`][filters-sets] (`id(related_filter)`),
[`FilterSet._scoped_rows`][filters-sets] /
[`FilterSet._await_scoped_rows`][filters-sets] (`(scope, parent_db)` spelled
twice in the async twin), and inline `(id(hop.related_obj), alias)` map gets
in [`FilterSet._projection_child`][filters-sets] and the projected arm of
[`FilterSet._leaf_chain`][filters-sets]. Package sweep (`_HopKey`, `_hop_key`,
`hop_visibility`, `id(hop…)`): every hit is in `filters/sets.py` — orders has
no hop map, aggregates/fieldset/mutations spell no hop key. Readers already
composing `_hop_key`:
[`_bind_ask_terminal_source`][filters-sets],
[`FilterSet._annotation_hops_uncached`][filters-sets]. Delegating consumers
with no key spelling: `FilterSet._hop_visible_rows`, `FilterSet._via_rows`,
the `_derive_*` / `_await_hop_visibility_async` pre-passes. One authority now:
`_declared_hop_key` / `_scoped_hop_key` beside `_hop_key`, which delegates its
two arms to them; all seven former spellings call a constructor.

## Verification

### Matrix

1. Cross-flavor mirroring — searched: orders/aggregates/fieldset/mutations
   spell no hop-visibility key (package grep, zero hits outside
   `filters/sets.py`); only filters walk relation hops into a shared map.
2. Sync/async twins — `_declared_hop_rows`/`_await_declared_hop_rows` and
   `_scoped_rows`/`_await_scoped_rows` spelled the same keys independently;
   now both colors call the one constructor pair.
3. Derived knowledge — the alias component arrived as `queryset.db`,
   `parent_qs.db`, `using`, `parent_db` at each spelling; values unchanged,
   spelling now single.
4. Inverse/round-trip — none: keys are write-once/read-many map keys, never
   decoded; no parse side exists.
5. Contracts in other media — oracles in `tests/filters/test_sets.py` never
   read `_HopKey` spellings (they assert rows, hook counts, `queryset.db`);
   new tests below keep that independence.
6. Enforcement by omission — enumerated every map writer/reader: no site
   read or wrote the map around the grammar after this change (grep census
   in System trace); the `_projection_children` cache keeps its own key by
   design (Distinct behavior).

### Enumeration

Instrument: package-wide `grep` for `_HopKey|_hop_key|hop_visibility|_flat_hop`
(23 hits, all `filters/sets.py`, 21 `_HopKey` annotations + alias +
constructor) plus `id(hop…)` / `(scope, …)` tuple spellings. Every key
construction site, with role:

| Site | Role before | After |
|---|---|---|
| `filters/sets.py::_hop_key` | definition (both arms) | delegates to constructors |
| `filters/sets.py::_declared_hop_key` | — | definition (declared arm) |
| `filters/sets.py::_scoped_hop_key` | — | definition (scoped arm) |
| `filters/sets.py::FilterSet._declared_hop_rows` | definition | consumer |
| `filters/sets.py::FilterSet._await_declared_hop_rows` | definition | consumer |
| `filters/sets.py::FilterSet._scoped_rows` | definition | consumer |
| `filters/sets.py::FilterSet._await_scoped_rows` | definition ×2 spellings | consumer (one `key`) |
| `filters/sets.py::FilterSet._projection_child` | inline reader | consumer via `_hop_key` |
| `filters/sets.py::FilterSet._leaf_chain` | inline reader (projected arm) | consumer via `_hop_key` |
| `filters/sets.py::_bind_ask_terminal_source` | consumer via `_hop_key` | unchanged |
| `filters/sets.py::FilterSet._annotation_hops_uncached` | consumer via `_hop_key` | unchanged |

### Challenges

- *Rebase the declared component* (e.g. key by declaring set + attribute
  instead of declaration identity): before, 5 definitions moved (`_hop_key`
  declared arm, both `_declared_*_hop_rows`, both inline gets); after, 1
  (`_declared_hop_key`) — `_hop_key`'s validated arm included.
- *Rebase the scoped component or add a third (alias-class) component*:
  before, 4 definitions (`_hop_key` undeclared arm, `_scoped_rows`,
  `_await_scoped_rows` ×2 spellings); after, 1 (`_scoped_hop_key`).
- *Drop or rename the alias component* (db-routing): before, every spelling
  had to move or one silently collided across aliases; after, 1 definition,
  guarded by the two alias-threading tests (below).
- *Scope-less undeclared hop*: `_hop_key` returns `None`, `_await_scoped_rows`
  no-ops, `_hop_visible_rows` falls back to base rows — unchanged, no key
  exists to consolidate.

## Findings

**R1. Hop-visibility key construction — consolidated.**
*Contract + variation:* one request-wide map keyed by (declaration identity
or scoping type, database alias); varies only on those two components.
*Sites + roles:* Enumeration table. *Challenges:* above (5 and 4 definitions
→ 1 each). *Owner + lifetime:* `filters/sets.py` module level beside
`_hop_key` — the map, its derivations and every consumer already live there;
no stored derivation is added (pure constructors, not cached). *Migration:*
each former definition becomes a constructor call; `_await_scoped_rows`
binds its key once instead of spelling the tuple for membership and store.
*Shrinkage:* production `filters/sets.py` +33/−14 (net +19; package total
84,831 → 84,850 `.py` lines, under the 95,000 limit); tests +154/−0. No new
shared state; two pure constructors are the authority the seven spellings
composed. *Distinct
behavior:* the `_projection_children` instance cache keeps
`(filterset_cls, id(hop.related_obj))` — a different map (per-instance child
reuse, no alias component; the child's queryset already pins the alias), so
folding it into `_HopKey` would change its identity, not consolidate a copy.
Recorded here as the intentional separation; reconsider if that cache ever
becomes request-wide. *Behavioral proof:* `execution-verified` —
`test_one_declared_hop_hides_secret_rows_on_every_leaf_shape` (nested /
walked / projected × sync / async: secret rows hidden on every shape, hook
runs once), `test_scoped_hop_rows_thread_the_parent_db_alias` (one map, two
aliases, no cross-answer), plus pre-existing
`test_declared_hop_rows_threads_parent_db_alias`,
`test_related_visibility_hook_receives_parent_db_alias`,
`test_flat_hop_hook_counts_and_info_identity_match_the_named_leaves`,
`test_four_hop_projected_range_callback_runs_once`,
`test_async_relation_key_and_exclusion_hops_derive_the_target_once`.
Failability (`scripts/prove_failability.py`, manifest + report in the item
evidence root): dropping the alias from `_declared_hop_key` fails exactly
`test_declared_hop_rows_threads_parent_db_alias` (`1 failed`); dropping it
from `_scoped_hop_key` fails exactly
`test_scoped_hop_rows_thread_the_parent_db_alias` (`1 failed`) — both
**pinned**. Forcing either inline reader, then both, to miss the map fails
nothing (`8 passed`): the projected leaf's rows are re-derived downstream
through the writer path, so reader divergence alone is not row-observable
in any shape tried (harness-impossible reading for the readers; they are
guarded by construction — the same constructor call as the writers — and
by the census). *Negative control:* same declaration derived on
alias A must not answer alias B's read — the two alias-threading tests assert
exactly that (`seen == ["shard_b", "default"]`; `default.db` after a
`shard_b` derivation). *Coupling:* none inside the item; landing order vs
`filter-origin-vocabulary` (same file, disjoint symbols) in Drift.
*Freshness:* `filters/sets.py` blob `92309e1696b6e5d571cb92aacfa39c36ea2930e4`
at base `10b716aa6` → `92bfda9630c239fc48eca29d4c09d68bc6b28eff`;
`tests/filters/test_sets.py` → `f6bef9ae2df422328e2623ee1aa4650f548a1444`.
Searched population: every `.py` under `django_strawberry_framework/`.
Contract sources: FH finding in the records copy's
`docs/dry/dry-file-filters__sets.md`, the `_HopKey` grammar comment and
`FilterSet._declared_hop_rows` docstring in `filters/sets.py`.

## Defects

None found while tracing. (Cleared: `_await_scoped_rows`' double spelling
agreed behaviorally — routed to R1, not a defect; the inline readers'
unvalidated `id(hop.related_obj)` agreed with `_hop_key`'s validated
declaration by construction — see Robustness R-1.)

## Robustness rows

- R-1. The two former inline readers now call `_hop_key`, which validates a
  declared hop's owner/declaration (`_filter_declaration` raises
  `TypeError`) where the raw `id()` spelling missed silently. No feasible
  public path reaches either reader with an unvalidated hop: every
  `DeclaredHop` construction validates its declaration
  (`utils/permissions.py::walk_declared_relation_path` reads the set's
  related collection; `filters/sets.py::FilterSet._projection_hop` reads
  `cls.related_filters[branch]`), and `_leaf_chain`'s contract already states
  every declared hop's target resolves. Reachable behavior byte-identical;
  the unreachable difference is a refusal replacing a silent miss.
- R-2. Sharded/postgres cells unverified: the key's alias component is
  db-routing relevant, but these tests exercise alias *strings* in one map
  without executing cross-database queries; a live `FAKESHOP_SHARDED=1` run
  needs the maintainer's separate cell word (DRY.md Tests).

## Implementation (Worker-1)

In `django_strawberry_framework/filters/sets.py`: `_declared_hop_key` and
`_scoped_hop_key` added beside `_hop_key` (its two arms delegate);
`FilterSet._declared_hop_rows`, `FilterSet._await_declared_hop_rows`,
`FilterSet._scoped_rows`, `FilterSet._await_scoped_rows` (key bound once),
`FilterSet._projection_child` and the projected arm of
`FilterSet._leaf_chain` now compose those constructors. In
`tests/filters/test_sets.py`: `test_scoped_hop_rows_thread_the_parent_db_alias`,
`test_one_declared_hop_hides_secret_rows_on_every_leaf_shape` (nested /
walked / projected × sync / async),
`test_projected_leaf_reads_cached_hop_rows_over_a_widening_child`, and a
same-shared-map pair added to
`test_declared_hop_rows_threads_parent_db_alias`. Evidence (all through
`heavy` + `work.py run fix-hop-visibility`, `-n0 --no-cov -p no:randomly`):
baseline before edits `32 passed, 1517 deselected`; after edits `39 passed`
(same `-k` scope + new tests); strengthened + widening scope `10 passed`;
`uv run ruff check --fix` + `ruff format` clean on both files. Gate
(first run FAIL on five basedpyright invariance errors in the new tests'
`visibility` annotations, fixed by annotating `QuerySet[Model, Model]`;
10-test scope re-run green): `heavy uv run python scripts/work.py gate
fix-hop-visibility` → `gate: PASS` (27 checks).

Drift: base `10b716aa6`. During this item the sibling
`filter-origin-vocabulary` landed on the same file (`8820fb715 refactor(filters):
origin literals read the provenance constants by name`, then `b52ad9275`);
shared HEAD at save time is `b52ad9275`. `work.py land --dry-run
fix-hop-visibility` re-run against `b52ad9275`: still clean — `would land:
django_strawberry_framework/filters/sets.py`,
`docs/dry/dry-rule-hop-visibility-key.md`, `tests/filters/test_sets.py`
(symbol sets are disjoint: origin literals vs hop-key constructors). No
census site sits in the sibling's hunks; freshness fingerprints above are
this copy's blobs at its base.

## Pending execution

- proof: `FAKESHOP_SHARDED=1` cross-alias hop derivation over live shard
  databases — owed by the maintainer's cell word, not run here (R-2); the
  alias-collision grammar is discharged on the default cell by the two
  alias-threading tests above.

## Judgment

One grammar, one owner: seven spellings → two constructors behind `_hop_key`,
same tuple values, same derivation counts, secret rows hidden on every leaf
shape in both colors. No wire or config behavior change; the only semantic
delta is R-1's unreachable-validation refusal. Ready for verification.

<!-- LINK DEFINITIONS -->

<!-- Root -->

<!-- docs/ -->

<!-- docs/SPECS/ -->

<!-- docs/builder/ -->

<!-- django_strawberry_framework/ -->
[filters-sets]: ../../django_strawberry_framework/filters/sets.py

<!-- tests/ -->

<!-- examples/ -->

<!-- scripts/ -->

<!-- .venv/ -->

<!-- External -->

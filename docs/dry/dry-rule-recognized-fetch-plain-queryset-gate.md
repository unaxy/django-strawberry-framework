# DRY review: `recognized-fetch-plain-queryset-gate`

Status: ready-for-verification/1
Run: 0.0.15 2026-12-28-1

## System trace

Family R1: whether a child queryset may be rebound as a
`RecognizedFetchQuerySet` subclass - the exact-plain-`QuerySet` gate in front
of the class swap in `optimizer/nested_fetch.py::RecognizedFetchQuerySet.rebind`.
Census at fix-copy HEAD `b52ad9275` (128 package `.py` files; regexes over
every `.py` under `django_strawberry_framework/`, plus `tests/` and
`examples/` for oracle/caller sites): `type(...) is not QuerySet` occ=2 -
[`optimizer/lateral_fetch.py::_build_lateral_spec`][lateral-fetch] and
[`optimizer/single_parent_fetch.py::single_parent_spec`][single-parent-fetch] -
and nothing else in any spelling (`type(...) is QuerySet` occ=0,
`__class__ is QuerySet` occ=0, before the change). The skeleton
[`optimizer/nested_fetch.py::RecognizedFetchQuerySet`][nested-fetch]
(`rebind`, `_clone`, `_planned_parent_in`, `_fetch_all`) is defined once;
its two subclasses are `lateral_fetch.py::LateralQuerySet` and
`single_parent_fetch.py::SingleParentWindowQuerySet` (the only
`_dst_spec_attr` declarations beside the skeleton's). `rebind` callers,
exactly two: the lateral wrap closure in
`lateral_fetch.py::LateralPrefetchStrategy.plan` and the
`partial(SingleParentWindowQuerySet.rebind, ...)` in
`nested_fetch.py::WindowedPrefetchStrategy.plan`; both are built only after
the corresponding spec gate passes, and both receive the windowed body
`attach_windowed_prefetch` derives from the gated `request.child_queryset`.
Before the change, allowing a clone-preserving subclass meant editing both
gate spellings in lockstep, and a third `RecognizedFetchQuerySet` subclass
would have needed a third remembered copy (the file items' F1).
Roles: the two inline exact-type tests were the definitions; `rebind` was
the consumer-facing seam stating the premise and enforcing nothing;
`WindowedPrefetchStrategy.plan` and `LateralPrefetchStrategy.plan` are
consumers; the custom-subclass refusal oracles in
`tests/optimizer/test_lateral_fetch.py::test_spec_downgrades_for_custom_queryset_subclasses`
and
`tests/optimizer/test_single_parent_fetch.py::test_spec_rejects_a_custom_queryset_subclass`
spell their expectations independently. Drift: fix copy `fix-recognized-fetch`
started at `b52ad9275`, identical to shared HEAD at dispatch and at the
pre-artifact `work.py land --dry-run` (clean; see `## Drift`); no concurrent
landing touched the three row files in between.

## Verification

### Matrix

| Axis | Discharge |
|---|---|
| 1 Cross-flavor mirroring | Whole-package census: the exact-type test exists only at the two named sites. Sibling backends read: windowed (via `single_parent_spec`), lateral (`_build_lateral_spec`), auto (delegates to lateral in `nested_fetch.py`), consumer strategies (robustness row 1). |
| 2 Sync/async twins | 0 `async def` in `nested_fetch.py`, `lateral_fetch.py`, `single_parent_fetch.py` (grep at `b52ad9275`); the fetch seam is Django's sync `_fetch_all`. Inapplicable beyond that search. |
| 3 Derived rather than repeated knowledge | The gate fact ("exact `QuerySet`, else the `__class__` swap erases subclass state") was derived twice from Django's type identity; it is now derived once, at the skeleton owner, from `type(queryset) is QuerySet` - Django's own identity seam, no `_meta` restatement. |
| 4 Inverse / round-trip pairs | `rebind` (wrap) and the subclass erasure it risks are one-way; there is no inverse spelling. The gate is the admission half of that pair and now lives beside `rebind`. |
| 5 Contracts in other media | Contract sources: `rebind` docstring premise ("an exact `QuerySet`, the windowed body"), both spec-builder docstrings ("anything but a plain `QuerySet`", "requires a plain Django `QuerySet`"), spec-033 Decisions 4/6. Oracles spell subclass refusal literally and never read the gate (F4). |
| 6 Enforcement by omission | Strategy members enumerated: windowed, lateral, auto, consumer-authored. Both built-in spec builders now compose the one predicate; the skeleton itself still enforces nothing for a direct `rebind` caller - robustness rows 1-2, not a defect (no third subclass, no public-API shape reaches it; `optimizer/__init__.py` exports none of this machinery). |

### Enumeration

Instrument: regex census over all 128 package `.py` files at `b52ad9275`
(patterns in System trace), plus `_dst_spec_attr` / `rebind` caller census
in `optimizer/` and `tests/`/`examples/` greps. Every hit lands in one home:

| Site (`path::symbol`) | Role |
|---|---|
| `optimizer/nested_fetch.py::is_plain_queryset` | F1 definition (new, beside `rebind`) |
| `optimizer/nested_fetch.py::RecognizedFetchQuerySet.rebind` | skeleton seam; premise stated, gate composed by name in its docstring |
| `optimizer/lateral_fetch.py::_build_lateral_spec` | F1 consumer (was definition 1) |
| `optimizer/single_parent_fetch.py::single_parent_spec` | F1 consumer (was definition 2) |
| `optimizer/lateral_fetch.py::LateralPrefetchStrategy.plan` (wrap closure calling `rebind`) | consumer, built only on a non-`None` spec |
| `optimizer/nested_fetch.py::WindowedPrefetchStrategy.plan` (`partial` wrap) | consumer, built only on a non-`None` spec |
| `optimizer/lateral_fetch.py::LateralQuerySet`, `optimizer/single_parent_fetch.py::SingleParentWindowQuerySet` | subclass declarations (`_dst_spec_attr` slots); no gate spelling |
| `isinstance(..., QuerySet)` sites package-wide (13 hits incl. one docstring) | F2 rejected - admit-subclass rule, different contract |
| `tests/optimizer/test_lateral_fetch.py::test_spec_downgrades_for_custom_queryset_subclasses`, `tests/optimizer/test_single_parent_fetch.py::test_spec_rejects_a_custom_queryset_subclass` | independent oracles (F4) |
| `tests/optimizer/test_nested_fetch.py::test_is_plain_queryset_admits_only_the_exact_type` | new owner oracle (F1 proof) |

### Challenges

Definition counts exclude consumers, oracles and projections. "Before" is
the `b52ad9275` census; "after" is this change (post-change census:
`type(queryset) is QuerySet` occ=1, at the owner).

| Sub-rule | Change posited | Definitions forced | Proof |
|---|---|---|---|
| Plain-`QuerySet` gate | Admit a subclass whose `_clone` state survives rebind | Before 2 (both spec builders); after 1 (`is_plain_queryset` body) | execution-verified (F1) |
| Plain-`QuerySet` gate | Add a third `RecognizedFetchQuerySet` subclass | Before: gate remembered a third time (axis 6); after: 0 new definitions - compose `is_plain_queryset` beside `rebind`, whose docstring now names it (enforcement itself: robustness row 1) | static-reviewed |
| Distinct downgrades | Change lateral's downgrade target or single-parent's `None` | 1 each, at their existing sites - unchanged by this consolidation | execution-verified (targeted files, F1) |

## Findings

**F1. Plain-`QuerySet` rebind gate - consolidated (R1).** *Contract:* a
`RecognizedFetchQuerySet.rebind` class swap is safe only on an exact plain
Django `QuerySet`; both built-in recognizer strategies must downgrade
(never rebind) a custom subclass, because the swap would erase that
subclass's `_clone`-carried state and iterator behavior. Variation axes:
the exact-type test itself (this family); what a refusal becomes
(lateral: downgrade inside the strategy to the windowed plan;
single-parent: a `None` spec leaving the ORM window) stays per-strategy.
*Sites:* Enumeration above; before this change the two definitions were the
identical `type(...) is not QuerySet` test in
`optimizer/lateral_fetch.py::_build_lateral_spec` and
`optimizer/single_parent_fetch.py::single_parent_spec`.
*Owner + lifetime:* `optimizer/nested_fetch.py::is_plain_queryset`, a
module-level predicate immediately before `RecognizedFetchQuerySet`,
beside `rebind` whose premise it states. Both consumers already import
`nested_fetch` by name (lateral: skeleton, classifier, attach floor;
single-parent: skeleton, classifier), so no dependency reverses and no new
edge kind appears; an owner in either consumer module would force the
other to import a sibling backend for one predicate. Pure derivation,
not cached (stated in its docstring); no stored state, no validity key.
*Migration:* both former definitions became `not is_plain_queryset(...)`
calls at the same sites, in the same positions among their neighbouring
refusals (lateral: after the composite-pk check; single-parent: second
conjunct of the opening `if`, `counted_or_seeking` still first - the
predicate is pure, so short-circuit order is unobservable either way).
The two runtime `QuerySet` imports those tests were the last runtime use
of became typing-only or dead and were retired in the same change:
`single_parent_fetch.py` drops its `django.db.models.QuerySet` import;
`lateral_fetch.py` moves its into its `TYPE_CHECKING` block (remaining
uses are annotations under `from __future__ import annotations`).
`rebind`'s docstring now names the predicate as the gate its callers
compose. *Distinct behavior:* all preserved - lateral still downgrades to
`WINDOWED_STRATEGY.plan` inside its strategy, single-parent still returns
`None`, windowed bodies, specs and wire SQL are untouched. *Behavioral
proof:* execution-verified - baseline pre-edit `2 passed` (the two refusal
oracles); after the change `167 passed in 22.24s` over
`tests/optimizer/test_nested_fetch.py`,
`tests/optimizer/test_single_parent_fetch.py` (whole file) and
`tests/optimizer/test_lateral_fetch.py` (whole file), `-n0 --no-cov -p
no:randomly` through `heavy` + `work.py run`; failability proved by
inverting the predicate body (`is` -> `is not`): all three named tests
failed - `test_is_plain_queryset_admits_only_the_exact_type`,
`test_spec_downgrades_for_custom_queryset_subclasses`,
`test_spec_rejects_a_custom_queryset_subclass` (`3 failed`) - and the
restore is byte-proved (sha256
`177ee2c657951abd4225bbac76022575c783f8e476ed91ddacc865a0ef3b77f1`
before and after). The wrong result rejected: a subclass admitted to
`rebind`, silently losing its clone state (lateral oracle) or gaining a
spec it must not have (single-parent oracle). *Negative control:* the two
custom-subclass oracles are the negative controls (a missed gate lets
`rebind` erase subclass state silently), each reached through its real
strategy/spec seam, plus the new owner test spelling admission of the
exact type. *Coupling:* `lateral_fetch.py` and `single_parent_fetch.py`
land together (both import the owner); no other path.
*Shrinkage:* package net +17 lines (`nested_fetch.py` +17/−1,
`lateral_fetch.py` +3/−2, `single_parent_fetch.py` +2/−2; test net +11):
the obligation removed is remembering the exact-type rule at every spec
builder (the owner block carries the grammar prose); no new helper beyond
the one predicate, no wrapper, no new state - the predicate is the owner.
Proposed index status: R1 consolidated, owner
`optimizer/nested_fetch.py::is_plain_queryset`.

**F2. `isinstance(..., QuerySet)` sites - rejected (intentional separation).**
*Shared form considered:* route the 13 package `isinstance` hits through
the exact-type predicate. *Contract difference:* those sites admit
subclasses on purpose (connection source handling, filter querysets,
optimizer entry in `optimizer/extension.py`, `utils/querysets.py`); the
exact-plain rule exists only where a `__class__` swap would destroy
subclass state. Folding them would invert their accepted shapes.
*Reconsideration trigger:* a site that needs exact-plain semantics (a
class-swap or clone-state consumer) beyond the recognizer skeleton.

**F3. Oracles and prose spellings - not definitions (no edit).** The two
refusal oracles spell subclass + expected downgrade/`None` themselves and
never read `is_plain_queryset`; the new owner test likewise spells
`True`/`False` over a hand-built exact type and subclass. Docstring
mentions of "plain `QuerySet`" in both spec builders are projections of
the unchanged contract. None counted in any challenge above.

## Defects

No new defect in this trace. Numbered robustness rows (behavior-preserving
consolidation must not change them; owners recorded for Worker-0 homing):

1. **Skeleton premise unenforced for direct `rebind` callers** (owner:
   `optimizer/nested_fetch.py::RecognizedFetchQuerySet`). `rebind` states
   the exact-`QuerySet` premise and enforces nothing; the two built-in
   wraps are unreachable with a subclass because their spec gates precede
   them, but a future third subclass (or a consumer subclassing the
   skeleton, which `optimizer/__init__.py` does not export) that called
   `rebind` ungated would silently erase subclass state. Making `rebind`
   raise would add behavior no spec Decision names, so it is not this
   item. Trigger to revisit: a third subclass appears - enforce in
   `rebind` by composing `is_plain_queryset`, with its own oracle.
2. **Third-subclass memory burden, reduced not removed** (owner:
   `optimizer/nested_fetch.py`, beside `rebind`). A new recognizer
   subclass must still compose `is_plain_queryset` in its spec builder;
   the obligation is now one named spelling at the skeleton (named in
   `rebind`'s docstring) instead of an inline exact-type idiom to
   reinvent. Same trigger as row 1.
3. **Pre-existing per-file surface oracle gaps** (owner: tests via
   Worker-0; already homed as D1/D2 of the three file items): no oracle
   pins the omitted `__all__` surface of `nested_fetch.py`,
   `lateral_fetch.py` or `single_parent_fetch.py`. Unchanged by this item;
   the new predicate is pinned behaviorally (F1 owner test), not by a
   surface assertion.

Sharded/pg cells: the lateral fetch path is vendor-sensitive and its pg
half rides Actions `postgres.yml` (`tests/test_lateral_pg_parity.py`),
unverified locally and not claimed inapplicable for the strategies as
wholes; the changed lines themselves are pure type identity deciding no
alias or dialect. Worker-2 to judge.

## Implementation (Worker-1)

Tracked changes in fix copy `fix-recognized-fetch` at `b52ad9275`
(shared HEAD at dispatch; see `## Drift`): `is_plain_queryset` added
beside `rebind` in `optimizer/nested_fetch.py` (+17/−1, docstring of
`rebind` naming the gate); both spec builders converted to by-name calls
(`optimizer/lateral_fetch.py` +3/−2 including moving the now typing-only
`QuerySet` import into its `TYPE_CHECKING` block;
`optimizer/single_parent_fetch.py` +2/−2 including dropping its dead
runtime `QuerySet` import); new owner test
`test_is_plain_queryset_admits_only_the_exact_type` in
`tests/optimizer/test_nested_fetch.py` (+12/−1). No new module, record,
wrapper or state. Tier: the behavior is plan-time eligibility on an
internal queryset shape with no `/graphql` envelope (a custom-subclass
child queryset is not reachable through the fakeshop schema), following
the existing placement of both refusal oracles in `tests/optimizer/`;
the wire-visible halves (window kept / spec engaged) stay pinned by the
live tests the file items already named. Proofs (all through
`TMPDIR=.work/evidence/build-v0-0-15-4-dry/family-recognized-fetch`,
`heavy` + `work.py run fix-recognized-fetch`, `-n0 --no-cov -p
no:randomly`): pre-edit baseline on the two refusal oracles `2 passed`;
post-edit whole files `tests/optimizer/test_nested_fetch.py
tests/optimizer/test_single_parent_fetch.py
tests/optimizer/test_lateral_fetch.py` - `167 passed in 22.24s`;
failability by inverting the predicate body - the owner test and both
refusal oracles `3 failed`, restore byte-proved by sha256 (above).
`uv run ruff check --fix .` then `uv run ruff format .` clean;
`check_trailing_commas.py --check` violations 0 (833 files). Ruff's
typing-only-import finding on `lateral_fetch.py` was fixed by hand
(import moved to the `TYPE_CHECKING` block), not by the unsafe fix.

Freshness (fix copy at `b52ad9275` + this change, `git hash-object`):
`optimizer/nested_fetch.py f70ab6e5ef04de780f87537e3e36bb40e507ba0d`
(pre-change `276665f133fe9f9c07c50ab3a041ea1899a21556`),
`optimizer/lateral_fetch.py 74f41e239ba5c9117ff2eaabd7821e42702e1c5f`
(pre-change `28642fea5ddfefce27f1e7a44f7e1ee5a88c9038`),
`optimizer/single_parent_fetch.py 47d9423ffcc19f1931bd3b296966d4bb47be4398`
(pre-change `57886f993e37961841bbb62c79a261d6019ca6c9`),
`tests/optimizer/test_nested_fetch.py 9cd3116053811370c993b9ad003358b3a484d363`;
untouched neighbours verified read-only: `tests/optimizer/test_lateral_fetch.py
829780f62582e2270ec91c2a7764fee2e7de2eeb`,
`tests/optimizer/test_single_parent_fetch.py 431ad98d4d222e7cf8a646d975f060fff585480b`.
Searched population: all 128 `.py` under `django_strawberry_framework/`,
`tests/optimizer/`, `examples/` (`rebind`/`QuerySet` greps); contract
sources: `rebind` + both spec-builder docstrings, spec-033 Decisions 4/6,
the three file artifacts' F1 records.

## Drift

Fix copy and shared HEAD both `b52ad9275eaff432faec92681e4c077460b057b7`
at dispatch; shared HEAD re-read before the pre-artifact dry-run was still
`b52ad9275`, shared tree clean. `work.py land fix-recognized-fetch
--dry-run` (through `heavy`, from shared) before this artifact was
written: clean - all four then-changed paths apply ("would land" ×4, no
conflict output). Gate then passed (`gate: PASS`, all 26 checks).
Drift during the gate: shared HEAD moved `b52ad9275..8c5f287bf` (concurrent
landings; 29 committed paths, none of them this item's five, and no
`optimizer/*.py` file - the census above therefore stands unre-derived;
`tests/optimizer/test_extension.py` moved but is not a touch path here),
and the shared working tree carried concurrent uncommitted work
(`filters/sets.py`, `tests/filters/test_sets.py`, the hop-visibility
artifact) that this item neither made nor touched. Final dry-run
immediately before `work.py save` (through `heavy`, from shared, against
`8c5f287bf`): clean - all five paths apply ("would land" ×5, no conflict
output), so no fetch/merge into the copy was needed.

## Pending execution

gate: `heavy uv run python scripts/work.py gate fix-recognized-fetch`
(runs ruff, source-layout, basedpyright + public-types, and the package
checks in the fix copy; targeted pytest evidence is in F1 above.
pg/sharded cells ride Actions `postgres.yml`/`django.yml`, unverified
locally - see `## Defects`.)

## Judgment

Consolidated: the plain-`QuerySet` rebind gate has exactly one definition,
`optimizer/nested_fetch.py::is_plain_queryset` beside the `rebind` whose
premise it states; both built-in spec builders compose it by name and each
keeps its distinct downgrade (`None` spec vs in-strategy windowed
fallback). Wire/config-visible behavior is unchanged (same refusal sites,
same order, pure predicate); skeleton self-enforcement and the per-file
`__all__` oracle gaps are robustness rows 1-3 under their owners, not
scope this item may silently grow into. Cells: default verified by
execution; pg/sharded deferred as listed, not claimed.

<!-- LINK DEFINITIONS -->

<!-- Root -->

<!-- docs/ -->

<!-- docs/SPECS/ -->
[spec-033]: ../../docs/SPECS/spec-033-connection_optimizer-0_0_9.md

<!-- docs/builder/ -->

<!-- django_strawberry_framework/ -->
[lateral-fetch]: ../../django_strawberry_framework/optimizer/lateral_fetch.py
[nested-fetch]: ../../django_strawberry_framework/optimizer/nested_fetch.py
[single-parent-fetch]: ../../django_strawberry_framework/optimizer/single_parent_fetch.py

<!-- tests/ -->
[test-nested-fetch]: ../../tests/optimizer/test_nested_fetch.py

<!-- examples/ -->

<!-- scripts/ -->

<!-- .venv/ -->

<!-- External -->


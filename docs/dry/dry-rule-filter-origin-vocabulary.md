# DRY review: `filter-origin-vocabulary`

Status: ready-for-verification/1
Run: 0.0.15 2026-12-28-1

## System trace

Family R1: the spelling of the four `FilterOrigin` values a generated filter leaf is stamped with and compared by while generating, routing and typing it. Census at fix-copy HEAD `5a8f69be1` (128 package `.py` files, AST `Constant` walk for the four values, docstrings excluded, evidence scratch `census.py`): 22 in-scope literal sites - `filters/provenance.py` module level ×6 (the `FilterOrigin` alias ×4 and the `_FRAMEWORK_GENERATED_ORIGINS` subset ×2), [`filters/sets.py::FilterSetMetaclass.__new__`][filters-sets] ×1 (`declared` stamp), [`filters/sets.py::FilterSet.get_fields`][filters-sets] ×1, [`filters/sets.py::FilterSet.filter_for_field`][filters-sets] ×4 (three `framework_default` comparisons, one `package_replacement` stamp), [`filters/sets.py::FilterSet._generation_policy_for_field`][filters-sets] ×2, [`filters/sets.py::FilterSet._generation_origin_for_field`][filters-sets] ×1, [`filters/sets.py::FilterSet._origin_for_selection_class`][filters-sets] ×2, [`filters/sets.py::FilterSet.filter_for_lookup`][filters-sets] ×3, [`filters/inputs.py::_unscalared_field_refusal`][filters-inputs] ×1, [`filters/base.py::_generated_null_test`][filters-base] ×1. Per value before: `framework_default` 12, `override_generated` 5, `package_replacement` 3, `declared` 2 in this vocabulary; the 23rd AST hit, `utils/inputs.py::DECLARED_MEMBER`, is a MemberLever kind, not this vocabulary (F3).
Before the change, renaming `framework_default` forced 12 spelling edits across 4 files and renaming any origin silently broke the stamp/read joins it missed (a respelled stamp simply falls out of the subset membership every consumer gates on). No runtime constant for any value existed; the alias [`filters/provenance.py::FilterOrigin`][filters-provenance] was type-only.
Roles: the alias and subset in [`filters/provenance.py`][filters-provenance] were the only definitions; stamp writers, decision returns and comparisons elsewhere were hand-rolled literal copies (definitions by the change challenge, F1). Consumers already composing by name - the subset membership tests in [`filters/sets.py::_leaf_eligibility`][filters-sets], [`filters/inputs.py::_refuse_form_serving_no_value`][filters-inputs] and [`filters/base.py::_generated_null_test`][filters-base], and every [`filters/provenance.py::filter_generation_provenance`][filters-provenance] read - are not counted. Oracles (`tests/filters/test_sets.py`, `tests/filters/test_inputs.py`, `tests/filters/test_all_lookups.py`) spell every stamp and verdict literally and never read an owner constant (F4); comment/docstring mentions in the four files are projections.
Drift: the fix copy started at `ee034ffda`; shared main at dispatch was `5a8f69be1` (shipped-code-ownership landing). The copy fetched `parent/main` and fast-forwarded to `5a8f69be1` before its first edit. Blob comparison at fetch: `filters/provenance.py` identical (`a634fa8c0a68` both sides); `filters/sets.py`, `filters/inputs.py` and `filters/base.py` differed by that landing, whose diff contains no origin-literal line, and the census above (taken at `5a8f69be1`) reproduces the file-item counts exactly (14 in `filters/sets.py`, same per-symbol split). The landing base for this item is therefore current shared HEAD `5a8f69be1`; no plan-owned path conflict arises.
Probes (fix copy `fix-filter-origin` at `5a8f69be1`): census script before and after the change (after: each value spelled only in the provenance owner block - its alias entry plus its annotated constant - with no consumer spelling left, plus the unrelated `DECLARED_MEMBER`); `ruff check --fix` + `ruff format` clean and `check_trailing_commas.py` violations 0 on the five touched paths; targeted provenance nodes and failability proofs as recorded under **F1** and `## Implementation (Worker-1)`.
Freshness (after this change, fix copy, `git hash-object`): `filters/provenance.py fe8eec9d2c29`, `filters/sets.py 39ed94db943b`, `filters/inputs.py 1beacf5365dd`, `filters/base.py 39fc749ea9d9`, `tests/filters/test_sets.py 3930f6b25cbf`; contract [`spec-027`][spec-027] Layer 4. Searched population: all 128 package `.py` files, plus `tests/filters/` and `examples/` for oracle sites, plus standing docs (`README.md`, `docs/GLOSSARY.md`, `docs/TREE.md`, `docs/README.md`: no origin literal). Excluded modules named in F3/F4.

## Verification

### Matrix

| Axis | Discharge |
|---|---|
| 1 Cross-flavor mirroring | Whole-package census: no `FilterOrigin` spelling outside `filters/provenance.py`, `filters/sets.py`, `filters/inputs.py`, `filters/base.py` (the one further `"declared"` constant, `utils/inputs.py::DECLARED_MEMBER`, is the MemberLever kind - F3). Orders, aggregates and forms carry no generation-provenance stamp and spell no origin. |
| 2 Sync/async twins | Stamps are written once at class/generation time (metaclass, `filter_for_field` classmethods) and reads go through the one colour-blind reader [`filters/provenance.py::filter_generation_provenance`][filters-provenance]; sync/async apply bodies spell no origin per colour. |
| 3 Derived rather than repeated | Which origin a leaf gets stays single-owned by the sets decision cluster ([`filters/sets.py::FilterSet._generation_origin_for_field`][filters-sets] and kin, excluded from R1 - F2); this family owned only the repeated leg: the value spellings those decisions return, stamp and compare. |
| 4 Inverse / round-trip pairs | Stamp→read is the one pair: writers in `filters/sets.py` encode through `_GENERATION_PROVENANCE_ATTR` (token single-owned in provenance, file-local F2 there), the reader decodes it; both legs now spell the value through the same constants, so a rename cannot split the pair. |
| 5 Restated contracts | Contract: spec-027 Layer 4 (generation provenance stamps and fail-closed reads). Oracles in `tests/filters/` spell terminal stamps/verdicts literally and never read the constants; standing docs spell no origin at all; module prose in the four files is projection (F4). |
| 6 Enforcement by omission | Every family member enumerated and converted: 3 stamp writers (metaclass `declared`, `filter_for_field` effective, `package_replacement`), 3 decision sites (`_generation_origin_for_field`, `_origin_for_selection_class`, `_generation_policy_for_field` reassignment), 9 comparison sites in sets, 1 in inputs, 1 in base, plus the subset definition - the post-change census shows no remaining consumer spelling for any member. |

### Enumeration

Instrument: AST `Constant` walk (string value in the four-value set, docstring constants excluded) over the 128 package `.py` files at `5a8f69be1`, script in the item scratch root (`census.py`). Every hit lands in exactly one home:

| Site (`path::symbol`) | Value(s) | Home |
|---|---|---|
| `filters/provenance.py` module level (`FilterOrigin` alias) | all four ×1 | F1 type-level definition (constants below carry its annotation) |
| `filters/provenance.py` module level (`_FRAMEWORK_GENERATED_ORIGINS`) | `framework_default`, `package_replacement` | F1 (now composes the constants; partition is F2/file-local) |
| `filters/sets.py::FilterSetMetaclass.__new__` | `declared` stamp | F1 |
| `filters/sets.py::FilterSet.get_fields` | `framework_default` comparison | F1 |
| `filters/sets.py::FilterSet.filter_for_field` | `framework_default` ×3 comparisons, `package_replacement` stamp | F1 |
| `filters/sets.py::FilterSet._generation_policy_for_field` | `framework_default` comparison, `override_generated` assignment | F1 |
| `filters/sets.py::FilterSet._generation_origin_for_field` | `override_generated` return | F1 |
| `filters/sets.py::FilterSet._origin_for_selection_class` | both-value return | F1 |
| `filters/sets.py::FilterSet.filter_for_lookup` | `framework_default` ×3 comparisons | F1 |
| `filters/inputs.py::_unscalared_field_refusal` | `framework_default` comparison | F1 |
| `filters/base.py::_generated_null_test` | `override_generated` comparison | F1 |
| `utils/inputs.py` module level (`DECLARED_MEMBER`) | `"declared"` | F3 rejected (MemberLever kind) |

Consumer, oracle and projection hits (subset membership tests, `filter_generation_provenance` reads, test literals, comment/docstring mentions) are classified in F4 and never counted as definitions.

### Challenges

Definition counts exclude consumers, oracles and projections. "Before" counts are the `5a8f69be1` census; "after" counts are this change.

| Sub-rule | Change posited | Definitions forced | Proof |
|---|---|---|---|
| Origin spelling | Rename `framework_default` (likewise `package_replacement`: 3, `declared`: 2, `override_generated`: 5) | Before 12 (alias + subset + sets ×9 + inputs ×1); after 1 owner block (alias entry + `_FRAMEWORK_DEFAULT_ORIGIN` constant, tied by annotation so moving only one fails type checking; the subset composes the constant) | execution-verified (targeted nodes + failability entries, F1) |
| Origin spelling | Add a fifth origin | Before: alias entry + subset entry if framework-generated + every stamp/decision/comparison site that must carry it (22-site family); after: one constant + its alias entry + subset membership if framework-generated (composes the constant), decision sites naming an existing constant until the new decision branch spells it once | static-reviewed |
| Subset partition | Reclassify which origins are framework-generated | Before 1 (subset frozenset in provenance); after 1 (same frozenset, composing constants) - locality only, no count claim (file-local F3 of the provenance file item) | static-reviewed |
| Stamp slot | Rename `_GENERATION_PROVENANCE_ATTR` | 1 (provenance token; writers/readers compose by name) - excluded from R1, file-local | static-reviewed |
| MemberLever kind | Rename the `"declared"` member kind | 1 (`utils/inputs.py::DECLARED_MEMBER`) - rejected from this family, F3 | static-reviewed |

## Findings

**F1. Origin-literal spelling - consolidated (R1).** *Contract:* the four `FilterOrigin` values are the package's generation vocabulary - stamped by `filters/sets.py` at generation and compared by routing, distinct, conversion and null-test consumers while a leaf is generated, routed and typed (spec-027 Layer 4). Axes: the value spellings themselves; which origin a given leaf receives is a separate sets-owned decision (F2), and which origins count as framework-generated is the provenance-owned subset partition (unchanged here). *Sites:* 22 literal sites before in the four row files (Enumeration); definitions now the four `_FRAMEWORK_DEFAULT_ORIGIN` / `_PACKAGE_REPLACEMENT_ORIGIN` / `_DECLARED_ORIGIN` / `_OVERRIDE_GENERATED_ORIGIN` constants in [`filters/provenance.py`][filters-provenance], each annotated with the [`filters/provenance.py::FilterOrigin`][filters-provenance] alias above it (the alias cannot be derived from the constants - basedpyright rejects variables in a `Literal` type expression, as the first gate run recorded - so the annotation is the tie: a value moved in only one of the two spellings fails type checking), and `_FRAMEWORK_GENERATED_ORIGINS` composing the first two constants by name. Every former copy became a by-name read: the three stamp writes and three decision returns, the nine `framework_default` comparisons in `filters/sets.py`, the one comparison in [`filters/inputs.py::_unscalared_field_refusal`][filters-inputs] and the one in [`filters/base.py::_generated_null_test`][filters-base]. *Owner/lifetime:* the provenance constants block - import-time plain `str` constants beside the alias that already owned the type; `filters/sets.py`, `filters/inputs.py` and `filters/base.py` already import this module's private provenance names by name, so no dependency reverses and no new edge kind is introduced. Nothing is stored beyond the existing per-instance stamp (written once at generation, riding deepcopy/pickle as the same immutable string - the file-local stamp lifetime is unchanged). *Distinct behavior:* none moves. The constants are plain strings with the exact former values, so the stamped value keeps its type, `repr`, equality, hash, deepcopy and pickle behaviour byte-for-byte; the subset partition, the decision returns (still `FilterOrigin`-typed), short-circuit order and every comparison operand are value-identical. No site formats or identity-compares an origin (searched: no `is`-comparison against an origin literal and no interpolation of an origin variable in the four files), so there is no rendering surface for the change to reach. *Proof:* execution-verified - targeted provenance nodes through real generation (each stamp, distinct-on-to-many, eligibility, text-pattern conversion, hook-policy and null-test arms) plus the new combined stamp test, and failability entries mutating `_FRAMEWORK_DEFAULT_ORIGIN` and `_DECLARED_ORIGIN` against that test with byte-proved restores (counts and commands in `## Implementation (Worker-1)`). *Negative control:* none available to a spelling family beyond the subset gate itself - a wrongly spelled stamp falls out of `_FRAMEWORK_GENERATED_ORIGINS` membership and stays ineligible, which the eligibility oracles pin. *Coupling:* none outside the four row files and the one test file; the alias derivation is confined to the owner block. *Shrinkage:* see `## What shrinks`. Proposed index status: R1 consolidated, owner `filters/provenance.py` constants block (alias `filters/provenance.py::FilterOrigin` tied to them by annotation).

**F2. Which-origin decision - intentionally excluded from R1 (already single-owned).** *Shared form considered:* none - recorded so the family boundary is explicit. *Contract difference:* the decision cluster ([`filters/sets.py::FilterSet._generation_origin_for_field`][filters-sets], [`filters/sets.py::FilterSet._origin_for_selection_class`][filters-sets], [`filters/sets.py::FilterSet._generation_policy_for_field`][filters-sets]) is one owned policy with one reason to change (how django-filter's merged defaults table maps a leaf to an origin); the spelling family only names the values that policy returns. Folding the decision into the spelling owner would move sets-owned generation policy into provenance for no change-obligation gain. *Reconsideration trigger:* a second decision site outside `filters/sets.py` returning origins by its own policy.

**F3. `DECLARED_MEMBER` token - rejected (intentional separation).** *Shared form considered:* spell `utils/inputs.py::DECLARED_MEMBER` (value `"declared"`) from `_DECLARED_ORIGIN`. *Contract difference:* `DECLARED_MEMBER` names a `MemberLever` kind - how a set-family member declaration is bound (consumed by `filters/inputs.py` and `orders/factories.py` through the member-lever machinery) - while `_DECLARED_ORIGIN` names a filter leaf's generation provenance. The strings coincide; the decisions do not: renaming the member kind must not rename a generation stamp, and the lever already has exactly one definition site, so no change forces 2+ definitions. *Reconsideration trigger:* a join that makes member-kind and filter-origin the same decision (e.g. a lever keyed by generation provenance). Proposed index status: `rejected` (sub-rule of this family).

**F4. Oracles and prose spellings - not definitions (no edit).** Test expectations in `tests/filters/test_sets.py`, `tests/filters/test_inputs.py` and `tests/filters/test_all_lookups.py` spell stamps and verdicts literally (`== "framework_default"` and kin, including test-side stamp writes through `_GENERATION_PROVENANCE_ATTR`); they are independent oracles and must keep spelling the values themselves, or a wrong constant would pass its own check. Comment and docstring mentions of the values in the four row files (the origin catalogue above the constants, stamp narratives in `filters/sets.py`) are projections describing the same values; they move only if a value itself is renamed, and then as prose. Neither population is counted in any challenge above.

## Defects

None new in this trace. Numbered robustness rows checked and cleared (not defects; behavior-preserving consolidation must not change them):

1. **Unvalidated stamp read** (owner: `filters/provenance.py::filter_generation_provenance`, file-local family row for the provenance slot): the reader returns whatever `_GENERATION_PROVENANCE_ATTR` holds, including a consumer-stamped bogus string, typed as `FilterOrigin`. Every consumer gates by subset membership or equality against the constants, so a bogus or unstamped value fails closed exactly as before; adding validation would change accepted shapes and is not this item.
2. **Prose value mentions** (owner: the four row files' comments/docstrings): mentions such as the ``"declared"`` stamp narratives stay accurate because the values are unchanged; they are F4 projections, not a second spelling authority.

Sharded/pg cells: inapplicable by construction for the changed lines - the constants are plain strings and every changed site stamps, returns or compares an in-memory instance attribute; no database, alias or dialect decision is reached by the spelling change itself (Worker-2 to judge).

## Implementation (Worker-1)

Tracked changes in fix copy `fix-filter-origin` at shared HEAD `5a8f69be1` (package net +18 lines: `filters/provenance.py` +13/−1, `filters/sets.py` +17/−13, `filters/inputs.py` +2/−1, `filters/base.py` +2/−1; test net +46): the four origin constants in the [`filters/provenance.py`][filters-provenance] block, each annotated `FilterOrigin`, `_FRAMEWORK_GENERATED_ORIGINS` composing the constants, every literal site in `filters/sets.py` / `filters/inputs.py` / `filters/base.py` converted to by-name reads (imports added to each module's existing provenance import block), and the new combined stamp test `test_generation_provenance_stamps_each_literal_origin` in `tests/filters/test_sets.py` asserting all four literal stamps through real generation paths (declared attribute, generated leaf, `Meta.filter_overrides` leaf, own-PK GlobalID replacement). No helper, wrapper, record type or new module: the constants are the owner, following this cycle's auth-surface constants precedent and the module's existing private-name import pattern. Proofs: 41 targeted nodes passed (21 named nodes including the new stamp test, parametrized expansions included; `41 passed`, through `heavy` + `work.py run` in the fix copy, `-n0 --no-cov -p no:randomly`, re-run on the final tree after the gate-driven alias correction below); failability proved both constant mutations against the new stamp test with byte-proved restores (`scripts/prove_failability.py` in the fix copy through `heavy` + `work.py run`; each wrong value failed exactly `test_generation_provenance_stamps_each_literal_origin`, baseline 1 passed, evidence `proofs/report.md` under the item scratch root). The first gate run failed basedpyright on deriving the alias from the constants (variables are not allowed in a `Literal` type expression, so `FilterOrigin` went unknown package-wide); the alias therefore keeps its entries and each constant carries its annotation as the tie. Ruff check, ruff format and `check_trailing_commas.py` agree on the touched paths.

## What shrinks

Per value, the definitions a rename must touch: `framework_default` 12 sites → 1 block, `override_generated` 5 → 1, `package_replacement` 3 → 1, `declared` 2 → 1 (22 sites in 4 files → 1 owner block holding each value's alias entry and constant; the subset composes the constants instead of respelling them). Net package lines +18 (the owner block: four constants and their prose) - growth bought deliberately because the obligation removed is silent stamp/read spelling drift between generation and every consumer, which the literal count alone did not show. Machinery attestation: no new helper/wrapper/`Enum` - four plain-string constants with many by-name readers, no new shared state (import-time constants), the stamp's storage lifetime unchanged.

## Judgment

Consolidated: each `FilterOrigin` value is spelled only in the provenance owner block (alias entry tied to its constant by annotation), and every stamp, decision return and comparison in the four row files reads the constant by name; stamped values are byte-identical plain strings, with literal-spelling oracles and failability proofs pinning them. The origin decision (F2), the MemberLever token (F3) and oracle/prose spellings (F4) stay separate by contract. Sharded/pg inapplicable by construction (changed lines reach no database decision).

<!-- LINK DEFINITIONS -->

<!-- Root -->

<!-- docs/ -->

<!-- docs/SPECS/ -->
[spec-027]: ../../docs/SPECS/spec-027-filters-0_0_8.md

<!-- docs/builder/ -->

<!-- django_strawberry_framework/ -->
[filters-base]: ../../django_strawberry_framework/filters/base.py
[filters-inputs]: ../../django_strawberry_framework/filters/inputs.py
[filters-provenance]: ../../django_strawberry_framework/filters/provenance.py
[filters-sets]: ../../django_strawberry_framework/filters/sets.py

<!-- tests/ -->

<!-- examples/ -->

<!-- scripts/ -->

<!-- .venv/ -->

<!-- External -->



# DRY review: `nearest-mro-registration`

Status: ready-for-verification/1
Run: 0.0.15 2026-12-28-1

## System trace

Two walks, two owners, both in [`utils/introspection.py`][introspection]: nearest-keyed
(`utils/introspection.py::mro_entry`: first class in the real MRO that keys a mapping wins,
`None` values kept, mapping copied per call) and nearest-stored
(`utils/introspection.py::class_mro_attr`: first own-namespace hit in the class's own MRO,
metaclass names absent, non-class answers the default). Extension points and lifetime: no
stored derivation in either owner (`mro_entry` copies per call; `class_mro_attr` reads live
namespaces), so a change to either walk is one edit and every consumer follows by name.
Fix copy `fix-nearest-mro` cloned at shared HEAD `dad04ec72` is the trace/implementation
tree. At that head the records leads had already moved: the nearest-stored loop in
`utils/typing.py::is_async_callable` composes `class_mro_attr` (landed `f05f23a30`), and
`filters/sets.py::_sentinel_comparison` no longer exists (table deleted by `62982b5b0`,
replaced by class recognition). The one remaining inline nearest walk was the temporal
reader generator in `django_strawberry_framework/forms/inputs.py::_require_temporal_reader`;
this item folds it onto `mro_entry`. Sharded/pg: inapplicable by construction — pure reads
of class objects at schema build, no query, alias, dialect, router or queryset decision
(Worker-2 judges). Freshness (blob prefixes, `HEAD:` = `dad04ec72`):
`utils/introspection.py ea3d98aada74`, `utils/typing.py 5f25484f38d3`,
`filters/sets.py 01776fee5709`, `forms/inputs.py 1329a562ec7b` (worktree `31292f488454`,
this item), `write_mixins.py e42658488834`, `sets_mixins.py bbd29aa1129a`,
`types/base.py 04534eeeacf5`, `tests/forms/test_inputs.py ef31485a71eb` (worktree
`d89517260414`, this item), `tests/utils/test_typing.py b0482a4a4003`,
`tests/utils/test_introspection.py d1dcd2cc17dd`. Any change to these blobs reopens the
finding touching it.

## Verification

### Matrix

| Axis | Discharge |
|---|---|
| 1 Cross-flavor mirroring | Searched every flavor: scalar/converter registries compose `mro_entry` by name in `utils/converters.py`, `forms/converter.py`, `types/converters.py`, `filters/inputs.py`; set declaration collection (`sets_mixins.py::collect_related_declarations`) is the one other nearest-shaped walk and is rejected below on its two-store population. |
| 2 Sync/async twins | Searched: both owners are sync pure reads with no async twin; their consumers run at schema build or call classification in both mounts unchanged. |
| 3 Derived rather than repeated knowledge | Searched `__mro__` (24 text lines), `class_namespace` loops, `__bases__`, `getmro`, `issubclass(type(` and `type.__subclasses__` walks package-wide: nearest registration derives once per owner after this item; remaining derivations answer membership, collect-all, position or shipped-ownership questions (Enumeration). |
| 4 Inverse / round-trip pairs | Searched: no encode/decode pair — both walks are one-way reads (registered class → entry, name → stored value); nothing parses an answer back into a class. |
| 5 Restated contracts | Oracles spell expectations independently: `tests/utils/test_introspection.py` (owner rows), `tests/utils/test_typing.py` (async shapes), `tests/forms/test_inputs.py` temporal rows (literal refusal prose). Projections: owner docstrings; `docs/GLOSSARY.md` `is_async_callable` row (checked shape-for-shape by the typing file item). No oracle reads `mro_entry`/`class_mro_attr` as its expectation. |
| 6 Enforcement by omission | Enumerated every `__mro__` code site and every `mro_entry`/`class_mro_attr` load: each nearest-shaped site either composes an owner by name or carries a distinct contract below. The already-landed stored fold in `utils/typing.py::is_async_callable` and the deleted sentinel table are recorded as drift, not omissions. |

### Enumeration

Instrument: `grep -rn "__mro__"` plus `mro_entry`/`class_mro_attr` load census over
`django_strawberry_framework/` (128 `.py`) at `dad04ec72`, every body read. Text lines 24;
code sites 21 before this item, 20 after (the folded generator was the only external
nearest-keyed code site). Loads before: `mro_entry` 7 in 5 files, `class_mro_attr` 2 in 2
files plus the typing fold (3 loads / 3 files counting `utils/typing.py::is_async_callable`).
After: `mro_entry` 8 loads / 5 files, `class_mro_attr` 3 loads / 3 files.

| Site | Row | Disposition |
|---|---|---|
| `utils/introspection.py::mro_entry` | nearest-keyed owner | Kept, sole definition |
| `utils/introspection.py::class_mro_attr` | nearest-stored owner | Kept, sole definition |
| `forms/inputs.py::_require_temporal_reader` generator over `_TEMPORAL_FORM_CLASSES` | nearest-keyed | Folded onto `mro_entry` (this item) |
| `utils/converters.py::convert_with_mro` | nearest-keyed consumer | Already composes by name |
| `forms/converter.py::form_field_scalar` | nearest-keyed consumer | Already composes by name |
| `forms/inputs.py::_require_temporal_reader` paired-column read | nearest-keyed consumer | Already composes by name |
| `types/converters.py::_registered_scalar_entry` (+2 sibling loads) | nearest-keyed consumer | Already composes by name |
| `filters/inputs.py::_cleaned_kind` registry arm | nearest-keyed consumer | Already composes by name |
| `utils/typing.py::is_async_callable` `__call__` read | nearest-stored consumer | Already composes by name (fold `f05f23a30`, at head) |
| `forms/inputs.py::_model_column_for` `_meta` read | nearest-stored consumer | Already composes by name |
| `write_mixins.py::_validate_permission_classes` `__iter__` presence read | nearest-stored consumer | Already composes by name |
| `filters/sets.py::_null_sentinel_members` isinstance dispatch | nearest-keyed candidate | Examined, rejected (R1 below) |
| `filters/inputs.py::_cleaned_kind` coercing tuple scan | nearest-keyed candidate | Examined, rejected (R2 below) |
| `types/base.py::inherited_field` | nearest-stored candidate | Rejected, distinct contract (R3 below) |
| `sets_mixins.py::collect_related_declarations` `nearest` closure | nearest-stored candidate | Rejected, two-store population (R4 below) |
| `filters/sets.py::_shipped_filter_class` | nearest-stored candidate | Rejected, composite shipped predicate; shipped-code-ownership home (R5 below) |
| `types/finalizer.py` relation-collision `stored` any-read | nearest-stored candidate | Rejected, skip-own existence (R6 below) |
| `utils/introspection.py::overrides` membership guard | neither | Distinct: F2 identity question, file-local |
| `utils/introspection.py::mro_stores` shipped any-scan | neither | Distinct: shipped-code-ownership landed rule |
| `optimizer/walker.py` custom-id any-scan; `types/definition.py` twin | neither | Distinct: any-custom-resolver (R7 below) |
| `types/finalizer.py` field-surface collect + interface-guard audit loops | neither | Distinct: collect-all / audit-every-base |
| `types/finalizer.py` parents prefix to `base` index | neither | Distinct: position bound |
| `types/relay.py` lineage prefix; interface membership any | neither | Distinct: position bound / membership |
| `filters/sets.py` postgres-module any over MRO | neither | Distinct: any-module provenance |
| `filters/inputs.py::_keeps_cleaning_of` prefix any; `filters/base.py` prefix all | neither | Distinct: position-bounded shipped audits |
| `filters/inputs.py::_runs_shipped_cleaning` all-scan over `mro_stores` | neither | Distinct: collect-all shipped audit |
| `write_mixins.py` mutation-metaclass hook-family collect | neither | Distinct: collect-all conflict check |
| `utils/inputs.py` `type.__subclasses__` clear walk | neither | Distinct: subclass-DFS collection, not an MRO walk |

### Challenges

| Rule | Change posited | Definitions forced | Verdict |
|---|---|---|---|
| nearest-keyed | Nearest wins becomes registration-order wins | 2 before (`mro_entry` + temporal generator), 1 after (this item) | Consolidated |
| nearest-keyed | Temporal tuple gains a sixth built-in class | 1 declaration (`_TEMPORAL_FORM_CLASSES`); reader follows by name after this item | Consolidated |
| nearest-stored | Stored walk skips a namespace kind | 1 (`class_mro_attr`; typing loop already folded at head) | Already single-owned |
| nearest-stored (candidate) | Walk must stop at a wrong-kind stored value / skip own class | 2 (`class_mro_attr` + `types/base.py::inherited_field` stated contract) | Rejected (R3) |
| shipped nearest | Nearest *qualifying* stored `filter` must skip consumer overrides | 2 mechanisms (owner walk + shipped predicate per step) | Rejected (R5) |

## Findings

**F1. Nearest-keyed registration walk — consolidated (nearest-keyed row).**
*Contract:* the most specific class in a value's real MRO that keys a registration answers,
in registration order never; `None` is a registered value like any other; a non-class or
unregistered class answers `None`. Variation axes: the mapping's key space (scalar tables,
temporal pairings, cleaned kinds) and the value type. *Sites:* owner
`utils/introspection.py::mro_entry`; consumers by name in `utils/converters.py::convert_with_mro`,
`forms/converter.py::form_field_scalar`, `types/converters.py::scalar_route`,
`::_registered_scalar_entry`, `::_field_output_type_for`, `filters/inputs.py::_cleaned_kind`,
and the paired-column arm of `forms/inputs.py::_require_temporal_reader`; the temporal
reader generator was the second definition (records challenge count 3 including the deleted
sentinel table, 2 at this head, 1 after this item). *Owner/lifetime:*
`utils/introspection.py` (already owned there; mapping copied per call, no stored
derivation). *Migration:* the generator becomes
`introspection.mro_entry(dict.fromkeys(_TEMPORAL_FORM_CLASSES), type(field))`, unwrapped to
its key — the tuple is the key set, values are the classes themselves, so no new stored
mapping is declared. *Distinct behavior:* dict membership hashes the class where tuple
membership scanned with `==`; for classes under the standard metaclasses every Django form
field carries the answers are identical (probe below), and a metaclass overriding
`__hash__`/`__eq__` on form-field classes is trusted application Python outside the
contract (robustness row RB1). *Proof:* `execution-verified` — targeted oracles
`tests/forms/test_inputs.py -k temporal` 49 passed (47 baseline + 2 new
`datetime-subclass-over-datetime` params), equivalence probe over 7 synthetic shapes
(`ALL_PASS`), and the failability run under Implementation. *Negative control:* a reversed
owner walk makes 13 named temporal tests fail (split-datetime params name the wrong reader;
datetime-over-datetime builds refuse) — nearest-wins is load-bearing in both arms.
*Shrinkage:* package +4/−3 here (net +1; the fold buys one definition, not lines); test
file +11/−0. *Machinery:* none added — the tuple declaration
stays, converted at the call site. *Freshness:* fingerprint block in System trace.

**F2. Nearest-stored value walk — already single-owned (nearest-stored row, no edit).**
*Contract:* the first own-namespace hit in the class's own MRO answers (no descriptor runs,
no metaclass attribute); a non-class answers the default. *Sites:* owner
`utils/introspection.py::class_mro_attr`; consumers by name in
`utils/typing.py::is_async_callable` (`__call__` on `type(target)`, so a class target reads
its metaclass `__call__` through the metaclass's own MRO — the typing file item probed
loop ≡ owner on 6/6 shapes before the fold landed), `forms/inputs.py::_model_column_for`
(`_meta`), `write_mixins.py::_validate_permission_classes` (`__iter__` presence). The
records challenge counted 2 definitions (owner + typing loop); at `dad04ec72` the loop is
gone (fold `f05f23a30`, "one helper walks the MRO"), so the count is 1 with no edit owed.
*Proof:* `execution-verified` by the landed fold's oracles — `tests/utils/test_typing.py`
+ `tests/utils/test_introspection.py` 106 passed on this tree, before and after F1.
*Distinct behavior:* `utils/introspection.py::mro_attr` (metaclass-included static read) is
the stated inclusion split, not a second stored walk (introspection file item F1).

## Rejected spellings

- **R1. `filters/sets.py::_null_sentinel_members` isinstance dispatch** (records lead
  `_sentinel_comparison` + `_NULL_SENTINEL_COMPARISONS`). The table/loop was deleted by
  `62982b5b0` ("the null sentinel is recognised by its class"); what remains is a two-arm
  `isinstance` read (`MultipleChoiceFilter` before `ChoiceFilter`) in one function — one
  definition site, no walk logic, and resurrecting a registry dict to fold it would add
  machinery the maintainer removed. *Trigger:* a third shipped comparison kind joins the
  sentinel reading, making a registry the honest shape.
- **R2. `filters/inputs.py::_cleaned_kind` coercing tuple scan.**
  `next((base for base in _COERCING_FORM_FIELDS if issubclass(form_class, base)), None)`
  answers by *declaration order over a candidate tuple*, not MRO nearness; a class
  multiply inheriting both coercing fields would answer differently under `mro_entry`.
  The registry arm of the same function already composes `mro_entry` by name. *Trigger:*
  the tuple's order stops being the contract (candidates become a registration table).
- **R3. `types/base.py::inherited_field`.** Nearest-stored with three twists the owner
  cannot express: it skips the own class (`__mro__[1:]`), it returns the *storing base*
  beside the value, and a nearest stored non-`StrawberryField` value stops the walk with
  `None` instead of continuing. Composing `class_mro_attr` would change all three answers;
  the introspection file item's X4 already recorded this separation. *Trigger:* an owner
  variant returning `(storing class, value)` with a skip-own population, or the
  stop-on-wrong-kind rule leaving the finalizer audits.
- **R4. `sets_mixins.py::collect_related_declarations` `nearest` closure.** Nearest across
  *two* stores per base (the family's complete declarations mapping, read via `mro_attr`,
  or the class body) with the own body first; `class_mro_attr` reads one store (own
  namespaces) and cannot express "a non-related declaration in the map shadows a related
  body attribute". The walk is also an adapted Django block (BSD, named at the site).
  *Trigger:* declarations fold into the class namespace, leaving one store.
- **R5. `filters/sets.py::_shipped_filter_class`.** Nearest *qualifying* stored `filter`:
  each step requires the stored function to be shipped-owned
  (`utils/introspection.py::mro_stores`, the landed shipped-code-ownership rule), and a
  consumer override storing a shipped function must be passed over, not answered. A plain
  nearest-stored read cannot resume past a disqualified hit. Home stays with
  shipped-code-ownership; the file is also REVIEW-held. *Trigger:* a resumable
  nearest-stored owner, or qualification hoisted out of the walk.
- **R6. `types/finalizer.py` relation-collision `stored` any-read.**
  `any(name in class_namespace(base) for base in __mro__[1:])` is a skip-own *existence*
  bit feeding `pending_bases`; `class_mro_attr` includes the own class and answers a
  stored `None` value, so neither population nor sentinel matches. *Trigger:* a skip-own
  owner variant (same trigger as R3).
- **R7. Any-custom-resolver scans** (`optimizer/walker.py`, `types/definition.py`).
  `any(...)` over every MRO class's own namespace: a framework `resolve_id` stored on a
  nearer class must not stop the search for a consumer resolver stored farther out, where
  nearest-stored would stop at the first hit. *Trigger:* the question becomes "the
  effective resolver Python selects" instead of "any consumer resolver exists".
- Prior rejections respected, not relitigated: `filters/form_binding.py` form-class
  `__module__` spoof reading (shipped-code-ownership R3 writer, not a reader) and the
  introspection file item's X4 collect/position/membership remainder.

## Defects

None. No contract row is broken at these sites: every divergence between a candidate walk
and an owner walk above is a stated contract difference (populations, stop rules,
qualification), not a wrong answer under a documented contract. Candidates checked and
cleared: the temporal reader's `reader in paired[1]` tuple membership (paired values are
classes, same identity semantics either side); `mro_entry`'s per-call copy interacting with
`dict.fromkeys` (fresh mapping per call, copy is of that snapshot).

## Robustness rows

- **RB1 (outside contract):** tuple membership (`==` scan, identity shortcut) vs dict
  membership (hash-then-`==`) can diverge for a form-field class whose metaclass overrides
  `__hash__`/`__eq__` incompatibly. No Django built-in or documented consumer shape does;
  application Python is trusted (GOAL.md trust boundary). Owner if ever ruled in-contract:
  `utils/introspection.py::mro_entry`, routed through Worker-0.
- **RB2 (prose):** `forms/inputs.py::_require_temporal_reader`'s docstring already states
  the nearest rule; no prose change was needed for the fold. The stale records line
  references in the file items (`dry-file-utils__introspection.md` F4, `dry-file-filters__sets.md`)
  describe the pre-drift tree; plan homing owns their correction.

## Implementation (Worker-1)

- `django_strawberry_framework/forms/inputs.py`: `_require_temporal_reader` reader
  derivation folded onto `introspection.mro_entry` (+4/−3 lines, net package +1; budget
  84,049 / 95,000 after).
- `tests/forms/test_inputs.py`: `_WidgetOnlyDateTimeField` + `datetime-subclass-over-datetime`
  params (pass arm through a subclass, the shape the refuse arm already pinned) (+11).
- No edit to `utils/typing.py` (fold landed), `filters/sets.py` (R1/R5; REVIEW-held), or
  `utils/introspection.py` (owners unchanged). Ruff check/format clean tree-wide;
  `check_trailing_commas.py --check` on both touched files: 0 violations.
- Evidence (through `work.py run fix-nearest-mro`, TMPDIR in evidence scratch):
  baseline temporal 47 passed; post-edit temporal 49 passed; typing+introspection 106
  passed before and after. Failability: reversing `mro_entry`'s MRO scan in the fix copy
  failed 13 named tests (`..._cannot_read_is_refused[create/partial-time-over-datetime]`,
  `[*-duration-over-datetime]`, `[*-date-over-datetime]`,
  `test_temporal_refusal_names_the_form_the_column_and_the_remedy`,
  `..._reading_its_column_builds[create/partial-datetime-over-datetime]`,
  `[create/partial-datetime-subclass-over-datetime]`,
  `[create/partial-split-datetime-over-datetime]`; 13 failed, 36 passed); restore proved
  byte-identical (`git hash-object` = `HEAD:` blob `ea3d98aada74…` for
  `utils/introspection.py`, worktree otherwise only the two files above modified).
  Equivalence probe (evidence scratch `probe_equivalence.py`): old generator ≡ fold on
  7/7 shapes incl. multiple-inheritance nearest (`E -> C`), `ALL_PASS`.
- Drift: shared HEAD moved `dad04ec72..1b8e4d96` during the gate (one orders-refactor
  commit; touches none of this item's paths — its `sets_mixins.py` hunk is a docstring
  rename in `require_field_names`, outside the census walk); `work.py land
  fix-nearest-mro --dry-run` against `1b8e4d96` printed `would land:
  django_strawberry_framework/forms/inputs.py`, `would land:
  docs/dry/dry-rule-nearest-mro-registration.md`, and `would land:
  tests/forms/test_inputs.py`. Gate: PASS on the fix copy at `dad04ec72` (see report).

## Pending execution

- gate: `heavy uv run python scripts/work.py gate fix-nearest-mro` (lint + basedpyright
  over the fix copy; discharges no finding, witness only — proofs above are
  execution-verified by the named targeted runs).

## Judgment

Both rows close with one definition each: nearest-keyed by folding the last inline
generator onto `mro_entry`, nearest-stored as already single-owned at this head. Every
other nearest-shaped spelling carries a stated distinct contract with a reconsideration
trigger, and no held path (`filters/sets.py`) is touched.

<!-- LINK DEFINITIONS -->

<!-- Root -->

<!-- docs/ -->

<!-- docs/SPECS/ -->

<!-- docs/builder/ -->

<!-- django_strawberry_framework/ -->
[introspection]: ../../django_strawberry_framework/utils/introspection.py

<!-- tests/ -->

<!-- examples/ -->

<!-- scripts/ -->

<!-- .venv/ -->

<!-- External -->


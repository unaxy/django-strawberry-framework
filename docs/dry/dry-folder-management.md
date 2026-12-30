# DRY review: `django_strawberry_framework/management/` (folder integration)

Status: ready-for-verification/1
Run: 0.0.15 2026-12-28-1

## System trace

Folder scope per [DRY][dry]: the unassigned remainder at the `management/` package level plus every cross-boundary family touching it. The plan splits this tree: `management/commands/` has its own folder item (`dry-folder-management__commands.md`, running concurrently in `fix-folder-mgmt-commands`), so this item owns [`management/__init__.py`][mgmt-init] and censuses whole only the rules whose sites straddle both levels; commands-internal members are that item's enumeration, not re-enumerated here.
At fix-copy HEAD `9520e12a7b9e844bded02b5838e06d9f21e78fb3` the parent file item is verified and its three index rows stand (`management namespace marker` file-local, `management omission enforcement` file-local, `management lazy namespace vs lazy exports` rejected). This pass re-derives them at HEAD: `ast.Module.body` on [`management/__init__.py`][mgmt-init] is 1 statement binding 0 names (the one-line docstring), blob `beb4e0ee66a278d49589ded4c21cde0ddff7d694`, identical at baseline `1fa44ff8`, file-item tree `cc8cc6207`, records HEAD `41baf11f` and this HEAD (probes `probe_enum.py`/`enum.txt`, `probe_behavior.py`/`behavior.txt` in evidence `folder-management/`).
Population at HEAD: 128 package `.py` (file items counted 129 in the records tree; the extra records-only file is immaterial here), 15 package `__init__.py` of which exactly 3 are docstring-only (`management`, `management/commands`, `middleware`) and exactly 4 assign no `__all__` (those three plus `rest_framework`), sole top-level `__getattr__` among inits is the root's; the word `management` occurs in exactly 4 of 128 package files, all inside `management/`; `tests/`+`examples/` hold 524 `.py` (218+306; +1 since the file items: `examples/fakeshop/apps/kanban/tests/test_admin.py`).
Drift since the file items traced (`cc8cc6207` to HEAD, five commits touching `management/`): the parent marker drifts by zero statements and zero bytes. The commands leaves drift inside their own item's rows (statement-set map under `### Enumeration`): `_imports.py` gains `_import_or_read` and loses the nested `_resolve`; `export_schema.py` keeps all 9 members and moves its file write from `write_text(..., encoding="utf-8", newline="")` to `write_bytes(schema_output.encode())` (`70ca06eb4`); `inspect_django_type.py` goes 41 to 31 statements (12 defined names removed, 5 added, 6 common). No drift commit touches the parent marker, the root surface text naming it, or any straddle-rule definition count (census under `### Challenges`).
Contract: [spec-022 Decision 1][spec-022] (two regular-package markers, one-line docstrings, no `Command` in the root surface) and spec-022 Goal 2 (no additional content in either marker). The spec blob drifted to `f3992e247389e0edfed149d526e3e85378d21994` through the export-bytes test-plan wording (`70ca06eb4`); Decision 1 and Goal 2 are unchanged in substance (re-read at HEAD).
Cross-boundary owners re-censused by definition count at HEAD: root omission in [`__init__.py`][root-init] (blob `94aad5528831eb1effde18ddcbb949ddabd45304`; text contains neither `management` nor `Command`; `__all__` names neither); empty-tuple spelling in [`utils/__init__.py`][utils-init] (assigns `__all__`, pinned by [`tests/utils/test_init.py`][tests-utils-init]); lazy mechanism verified as family `lazy-module-exports` (root table plus `routers.py` twin, plan index R1-R4 verified); Django upstream scan-then-load discovery (behavior probe below). Straddle sibling censused whole: [`management/commands/__init__.py`][commands-init] blob `31cb58b858170a8b7f11a806d2993d8c40ef92c8`, also identical at baseline, `cc8cc6207`, records and HEAD.
Freshness at `9520e12a7` (`git hash-object`): `management/__init__.py beb4e0ee66a278d49589ded4c21cde0ddff7d694`, `management/commands/__init__.py 31cb58b858170a8b7f11a806d2993d8c40ef92c8`, `management/commands/_imports.py ee3de87f229c4fbb4015914a69fc740ae2b65b5b`, `management/commands/export_schema.py 61b4d81784d718a9d2261c85204fad127e966fb2`, `management/commands/inspect_django_type.py 14f77e54b22c5c2fc110ce3f6e885a17d8f98d3c`, root `__init__.py 94aad5528831eb1effde18ddcbb949ddabd45304`, `middleware/__init__.py ee3a5eddf8244160368b2e82455161d9e1b1c5e6`, `utils/__init__.py 3a6d505123b5616883a546dd85aebca2d173f90d`, `routers.py eb344d785c1ed95a19b1eb9cefa65e2be0ee3f1c`, `tests/base/test_init.py d60c4f653f0240331125bfd59b6c447e1eba0ac3`, `tests/utils/test_init.py 9d9f1e753c5f1f8c3a74de2ee967fdb90fb9eed5`, `tests/management/test_imports.py 69f71f8d03d5c20f4b1d0e50d7290fb17d4b672e`, spec-022 `f3992e247389e0edfed149d526e3e85378d21994`. Any change to these blobs reopens the finding touching it. Sharded/pg inapplicable by construction (import binding plus a filesystem scan reach no database, alias or dialect decision); default cell only.

## Verification

### Matrix

| Axis | Discharge |
|---|---|
| 1 Cross-flavor mirroring | Searched all 15 package `__init__.py` files plus the whole 128-file package for the word `management` (4 files, all inside `management/`): exactly 3 docstring-only markers exist (this file, the commands sibling, `middleware/__init__.py`), each under its own decision (spec-022 Decision 1 for both management markers; spec-042 in the middleware docstring). No second copy of the management marker or omission rule; the commands sibling straddles this scope and is censused whole in F4, its internal audit owned by the commands folder item. |
| 2 Sync/async twins | Inapplicable in one line: the target defines no function, and all 5 `management/` files carry 0 `async def` at HEAD (142 package-wide, none under `management/`); the leaves' sync `handle` belongs to the commands item. |
| 3 Derived rather than repeated knowledge | Searched: the file derives nothing (1 `Expr`, 0 imports, 0 assignments, no `__all__` by Assign/AnnAssign). The discovered command set is derived upstream by Django's filename scan, never restated here; the only restatement is the commands sibling's docstring inventory (straddle, F4), whose authoritative set is the leaf modules themselves. Root omission is stated once in the root file and pinned by oracle, not re-derived here. |
| 4 Inverse / round-trip pairs | Inapplicable in one line: a marker `__init__.py` carries no encode/decode, pack/unpack or build/parse pair; Django scan-then-load is one-way upstream behavior, execution-verified by probe (discovery loads neither marker nor leaf; loading loads only the requested leaf). |
| 5 Restated contracts | Contract: spec-022 Decision 1 + Goal 2. Projections: this docstring, the [TREE][tree] `management/` rows rendering it mechanically (2 sections), glossary/README command entries naming both commands but never this marker, and the generated tracked-paths list in the kanban example app spelling both markers and all leaves as path strings (projection, uncounted). Oracles: root exact-tuple pin ([`tests/base/test_init.py::test_public_api_surface_is_pinned`][tests-init]) plus the utils empty-tuple contrast pin; this namespace's own emptiness/existence carries none, carried as D1. Docs-tree spellings of the marker path in this copy: spec-022, its rationale, the build-022 record, review-0_0_15 (4; records artifacts excluded). |
| 6 Enforcement by omission | Member-by-guard enumeration in F3: members are the parent marker, the commands marker (straddle), both public leaves, and private `_imports`; guards are marker-only content, no re-export in either marker, root omission, upstream `_`-exclusion from discovery, and (whole-tree census) selector/dotted validation plus the `Schema` guards on both schema routes. Every absence carries its Decision 1 / Goal 2 contract sentence; no contract-backed gap found, and no guard is added (adding one would change accepted surface, never behavior-preserving). |

### Enumeration

Instrument: `ast.parse` of the complete target at HEAD; every `ast.Module.body` statement (probe `probe_enum.py`). Count for this item's file: **1 statement binding 0 names**, reconciled member-by-member to the plan index rows held by `File management/__init__.py`. Straddle census below is definition counts over the whole `management/` tree for rules shared with the commands item; it is not a re-enumeration of commands-internal members, which the commands folder item owns.

| Statement | Member | Home |
|---|---|---|
| 1 (line 1) | Module docstring naming the Django management namespace | F1 marker (file-local); F2 omission by absence over the same statement; F3 lazy shape rejected by absence |

Drift for this file, statement by statement (`cc8cc6207` to HEAD): statement 1 is byte-identical (blob `beb4e0ee` at baseline, `cc8cc6207`, records and HEAD); 0 added, 0 removed, 0 renamed. No other file sits at the `management/` package level, so the unassigned remainder at this level is empty: the sole statement is assigned above and both absence-rules (F2/F3) are assigned to the same file.

| Straddle rule (whole-tree census at HEAD) | Definition count | Site(s) at HEAD |
|---|---|---|
| Marker pair (parent + commands) | 1 each, different sentences | [`management/__init__.py`][mgmt-init] 1 Expr; [`management/commands/__init__.py`][commands-init] 1 Expr with inventory |
| Omission (no re-export, no root promotion) | 1 absence-pattern per marker + 1 root definition | Both markers export 0 (star binds `[]`, probe); root `__all__` in [`__init__.py`][root-init] names neither `management` nor `Command` |
| Lazy shape vs `lazy-module-exports` | Family stays 2 (root table, `routers.py`); markers add 0 | Sole init `__getattr__` is the root's; neither marker defines one (probe) |
| Discovery / inventory | Upstream scan 1; inventory projection 1 | `get_commands()` maps exactly `export_schema`+`inspect_django_type` here, loading nothing (probe); commands docstring names both, omits `_imports` |
| Schema-selector resolution | 1 definition (`_imports`), 2 consumers | [`_imports.py::import_module_symbol_or_command_error`][imports] def 1; calls in export `handle` and inspect `_scalar_converter` |
| Dotted-path resolution | 1 definition (`_imports`, recursive `_import_or_read` since `e71083c6f`), 1 consumer | [`_imports.py::import_string_or_command_error`][imports] def 1; call in inspect `_find_definition` |
| `Schema` guard | 2 refusing spellings + 1 unrelated unwrap | Export `handle`, inspect `_scalar_converter`; third package site is `utils/typing.py` info unwrap returning `None` (different contract, commands item R1) |
| Default symbol literal `"schema"` | 2 argument literals, 0 definitions | Export `handle`, inspect `_scalar_converter` (commands item F2 rejection stands) |

Commands-leaf drift map (`cc8cc6207` to HEAD, defined-name sets from probe; homes are the commands item's rows, recorded here only so Worker-0 can see the straddle counts above did not move):

| File | Drift | Straddle effect |
|---|---|---|
| `_imports.py` 12 to 13 statements | Added `_import_or_read`; nested `_resolve` deleted, dotted walk recurses instead (`e71083c6f`); docstrings trimmed | F3/F4 definition counts stay 1; labels unchanged (`schema selector`, `dotted object path`) |
| `export_schema.py` 9 statements | Members identical; body only: `write_text(utf-8, newline="")` to `write_bytes(encode())` (`70ca06eb4`), comments trimmed | Byte-identity home (commands F3) keeps 1 definition; no parent/root site |
| `inspect_django_type.py` 41 to 31 statements | Removed `_RELAY_PK_CONVERTER`, `_NOT_A_FIELD_ROW`, `_NO_CONSUMER_FIELDS`, `_NotPublished`, `_NOT_PUBLISHED`, `_TypeRenderer`, `_UNFINALIZED_HINT`, `_consumer_converter_label`, `_converter_type_name`, `_field_nullable`, `_is_published`, `_strawberry_field_type` (and the `TYPE_CHECKING` shim); added `_ROW`, `_converter_label`, `_find_definition`, `_published_cells`, `_relation_label`; common `Command`, `_RELATION_KIND_LABELS`, `_graphql_type`, `_scalar_converter`, `_scalar_route_label`, `_sdl_type_name` | Guard/default/selector/dotted counts unchanged (sites moved inside the file); `_RELATION_KIND_LABELS` loses the `reverse_generic` entry (commands item F6 recount) |

### Challenges

Definition counts only (consumers, oracles and projections uncounted). Behavioral evidence: discovery/import probe `execution-verified` (below) plus the targeted run in `## Implementation (Worker-1)`; all other rows `static-reviewed` against bodies read at HEAD, with file-item execution proofs standing where the seam is byte-unchanged.

| # | Rule | Change posited | Definitions forced | Verdict |
|---|---|---|---|---|
| C1 | F1 marker | Add a third public command leaf | 0 here (upstream filename scan; marker text unchanged); leaf definition 1 in commands item, inventory projection moves uncounted | File-local stands |
| C2 | F1/F2 pair | One shared wording constant for both marker docstrings | No common sentence exists (different package labels; inventory only in commands sentence), so 0 shared definitions to own | Rejected stands (straddle with commands F1/F2) |
| C3 | F1 marker | Reword the parent docstring | 1 (this literal; TREE renderings are projections of it, uncounted) | File-local stands |
| C4 | F2 omission | Promote `management` or `Command` into root `__all__` | 0 here; root file sole definition site, Decision 1 forbids, exact-tuple oracle refuses | File-local omission stands |
| C5 | F2 omission | Eagerly import/register leaves in the parent marker | 1 site would move, breaking on-demand load (probe: scan loads neither marker nor leaf) and Goal 2 no-content | File-local omission stands; eager form refused by contract |
| C6 | F2 spelling | Spell emptiness as `__all__ = ()` (utils shape) | 1 new definition here, 0 obligations relieved; Goal 2 forbids added content; utils tuple is pinned by its own test under a different contract | Rejected stands |
| C7 | F3 lazy shape | Make this namespace lazy (table + `__getattr__` + mirror) | Keeps verified `lazy-module-exports` at 2 definitions and adds a third mechanism where Django already defers every leaf load; no soft dependency exists to guard | Rejected stands; trigger = Decision 1 amendment requiring a PEP 562 surface, or a leaf gaining a heavy/optional import Django's load cannot defer |
| C8 | F1 existence | Delete the parent marker file | 0 definitions move (namespace-package fallback keeps leaf imports and the filesystem scan working, per file-item Worker-2); only lint docstring/TREE gates notice | Oracle gap D1, not a second definition |
| C9 | Discovery (straddle) | Promote `_imports` to a public command name | 0 definitions here; upstream would list it and fail to find `Command` (commands item surface), inventory projection moves | File-local stands (straddle) |

## Findings

Zero-edit folder item: no production or test edits; shrinkage 0 everywhere, machinery added none. Freshness for every finding is the System-trace HEAD blob block; any change there reopens it. Plan index rows cited are the records-copy rows held by `File management/__init__.py` unless marked straddle.

**F1. Management namespace marker — file-local stands.** Recount at HEAD agrees with the file item: 1 statement, 0 bound names, blob `beb4e0ee` unchanged at every pinned revision. The word `management` occurs in exactly 4 of 128 package files (this marker plus the three commands leaves it namespaces; the commands marker itself spells `manage.py`, not `management`), so no second marker definition exists package-wide. Consumers are Django's upstream scan/load (probe: `get_commands()` maps both leaves here with zero `management*` modules loaded, and `load_command_class(..., 'export_schema')` loads marker + commands package + `_imports` + that leaf only, sibling leaf unloaded) plus 3 test files spelling the dotted path over the 524-file `tests/`+`examples/` population (all import leaves directly; the file-item census's two extra spellers in `tests/test_schema.py` and the fakeshop scalars live test no longer spell it at HEAD, population recount in D3). *Proof:* `execution-verified` (probe behaviors above). *Negative control:* the same fresh import must load neither leaf even after importing `.commands` — probe shows `leaf` modules absent after both imports; an eager-import bypass would fail it.

**F2. Empty surface / omission enforcement — file-local stands.** Both markers export 0 of their members and the root exports neither `management` nor `Command` (Decision 1): probe shows public dir `[]` and no `__all__`/`__getattr__` on either marker, star import binds `[]` on both, and `load_command_class` isolation above. Precision carried from the file items: after `import ...management.commands` the submodule is an ordinary attribute of the parent, which is submodule semantics, not a re-export, and never star-binds. The root exclusion's sole definition site is the root file (blob `94aad552`, text contains neither word), pinned independently by [`tests/base/test_init.py::test_public_api_surface_is_pinned`][tests-init] (targeted run in Implementation). *Spelling considered and rejected:* `__all__ = ()` (C6). *Proof:* `execution-verified` (probe + root oracle run). *Negative control:* star-binding `[]` itself — a widened namespace exposing a leaf name would bind it and fail.

**F3. Lazy namespace shape — rejected against `lazy-module-exports` stands.** The family is now verified in the plan index (R1 table+resolution, R2 mirror, R3 miss spelling, R4 lifetime; root and `routers.py` owners). This namespace has no soft dependency and nothing to guard: Django is the lazy loader, deferring each leaf until requested (C7). Census at HEAD: sole init-level `__getattr__` remains the root's. *Trigger:* spec-022 Decision 1 amended to require a PEP 562 surface here, or a leaf gaining an optional/heavy import that must be deferred past Django's on-demand load. No new index row is proposed by this folder item (the file item's rejected row stands); Worker-0 records the straddle with the commands sibling's twin rejection row.

**F4. Straddle census (whole `management/` tree) — no parent-level second definition; commands-internal recount owned by the commands item.** Every rule shared across the split counts exactly as the file items left it at HEAD (table under `### Enumeration`): selector resolution 1 def + 2 consumers, dotted resolution 1 def + 1 consumer, `Schema` guards 2 refusals (+1 unrelated unwrap), default literal 2 sites / 0 definitions, `CommandError` confined to the 3 commands files (20 occurrences), `class Command` exactly the 2 leaves, 0 `async def` in the tree. The post-file-item drift inside the leaves (`_import_or_read` recursion, export bytes write, inspect 41-to-31 refactor) moves sites within commands-item homes and changes none of these counts; whether each commands finding's body still matches its file-item contract is the commands folder item's challenge table to prove, and any re-homing of deleted inspect names (`_NOT_PUBLISHED`, `_UNFINALIZED_HINT`, the shim, `_field_nullable`) belongs there and to Worker-0's index, not here. *Proof:* `static-reviewed` (census probe counts above) for the leaf-internal legs, `execution-verified` for the `_imports` leg via the targeted package-tier run in Implementation and for the discovery legs via probe. *Negative control:* none at package level beyond F1/F2; leaf bypass controls are the commands item's.

## Defects

- **D1 MINOR (oracle gap, tests via Worker-0) — no independent oracle pins this namespace's emptiness or existence.** Recount at HEAD over 524 `tests/`+`examples/` `.py`: 0 files spell `management.__all__` or `management.commands.__all__`, 0 star-import either namespace, 0 bare-import either (exact-line census); the 3 dotted-path spellers import leaves directly, and discovery never imports either marker (probe), so an eager leaf import added to either marker — or deletion of the parent marker, which a namespace-package fallback masks for imports and the filesystem scan (C8) — breaks none of them, against spec-022 Decision 1 and Goal 2. The [TREE][tree] freshness gate pins docstring-present/single-sentence shape and renders this docstring as the `management/` row comment, but derives from the docstring itself, so it pins neither emptiness nor content (same qualification the commands item's Worker-2 recorded for its sibling). The root surface carries the exact-tuple pin this namespace lacks, and [`utils/__init__.py`][utils-init] carries its own empty-tuple pin ([`tests/utils/test_init.py::test_utils_package_reexport_surface_is_pinned`][tests-utils-init]) under its different contract. Owner: tests, routed through Worker-0 with the standing marker oracle gaps from both management file items. Zero-edit folder item: recorded, not fixed here.
- **D2 LOW (plan staleness, Worker-0) — commands-leaf index rows describe pre-drift bodies.** The five drift commits (Enumeration map) deleted or renamed inspect/_imports machinery the file-item rows name (`_NOT_PUBLISHED` sentinel family, `_UNFINALIZED_HINT`, `_from_maybe_optional` shim, `_field_nullable`, nested `_resolve`, export `newline=""` kwarg pin). No parent-level row is affected (F1-F3 recounts above are byte-stable), and no code defect is asserted here; Worker-0 and the commands folder item re-home those rows at landing. Recorded here only because this item's whole-tree census reads the same files.
- Robustness rows (not defects): **RB1** — the generated kanban tracked-paths list spells both marker paths and all three leaf paths; adding/renaming a leaf forces regenerating that projection, which is its generator's job, not a second definition. **RB2** — `dir(root)` gains a `management` attribute after the submodule is imported anywhere in the process (ordinary submodule semantics, F2); `__all__` and star-import behavior are unaffected.
- Candidates checked and cleared at folder scope: shared wording constant across the marker pair (C2, no common sentence); `__all__ = ()` spelling (C6, Goal 2 forbids, utils contract differs and is pinned); PEP 562 lazy namespace (C7/F3, family verified at 2 definitions, Django already defers); commands-sibling omission/inventory (straddle F4, counts unchanged, internal verdicts owned by the commands item); spec-022 blob drift (export-bytes wording only, Decision 1 re-read unchanged); population drift 523 to 524 and dotted-spellers 5 to 3 (kanban test added; two former leaf-importer spellings gone with the inspect refactor — consumer recount, no definition moved); ruff check/format clean (Implementation). The cycle's standing defects belong to their owning items; none is re-homed here beyond the D1 recount both sibling file items already routed.

## Pending execution

proof: uv run pytest -n0 --no-cov -p no:randomly examples/fakeshop/tests/test_export_schema.py examples/fakeshop/tests/test_inspect_django_type.py -- discharges the live-tier (`call_command` against the fakeshop project schema) legs of the F4 straddle census for the drifted export/inspect bodies; package-tier `_imports` leg is execution-verified by the targeted run in `## Implementation (Worker-1)`, and the commands folder item runs the same live tier for its own challenges.
gate: heavy uv run python scripts/work.py gate fix-folder-management -- lint + basedpyright over the (zero-edit) fix copy; witness only, discharges no finding.

## Judgment

Proved zero-edit at the package level: 1/1 statements assigned, every challenged rule counts 1 definition in this folder (straddle rules recount unchanged whole-tree), axis 6 finds no contract-backed enforcement gap, and the parent marker is byte-identical since the file item. Open rows: the standing marker oracle gap (D1) and commands-leaf plan staleness for Worker-0/commands item (D2). Worker-2 must re-check the 1-statement enumeration against the index rows, the discovery/import-isolation probe, the 15-init and 4-file censuses, D1 severity, and discharge the one `proof:` live-tier entry.

## Implementation (Worker-1)

No production or test edits (only this artifact). Evidence in the item scratch root (`.work/evidence/build-v0-0-15-4-dry/folder-management/`): `probe_enum.py`/`enum.txt` (AST enumeration, drift name-sets, init/word/cross-boundary censuses), `probe_behavior.py`/`behavior.txt` (Django discovery + import-isolation probe through `work.py run`).

Targeted behavioral run through `heavy` + `work.py run fix-folder-management` (default cell only; sharded/pg inapplicable by construction): 31 collected, **31 passed in 1.73s** (`tests/base/test_init.py::test_public_api_surface_is_pinned` + `tests/utils/test_init.py` + `tests/management/test_imports.py`, `-n0 --no-cov -p no:randomly` through `heavy`; queued behind the concurrently running commands-folder gate, then ran clean). The fakeshop live twins stay `proof:`-deferred in `## Pending execution`.

Ruff through `work.py run`: `ruff check --fix .` All checks passed; `ruff format .` 709 files left unchanged (format last). Gate: PASS (27/27 checks incl. basedpyright x2, `heavy uv run python scripts/work.py gate fix-folder-management` from the shared checkout; queued behind the commands verifier's targeted tests, then ran clean). Land dry-run vs shared HEAD `9520e12a7b9e844bded02b5838e06d9f21e78fb3` at save-1 and rechecked vs `751733af9946aa97d404c8e17be4d30603d164f0` at save-2: `work.py land fix-folder-management --dry-run` from the shared checkout prints exactly `would land: docs/dry/dry-folder-management.md` both times; all five management blobs identical at copy HEAD `9520e12a7` and shared `751733af9` (verified by `rev-parse`).

<!-- LINK DEFINITIONS -->

<!-- Root -->

<!-- docs/ -->
[dry]: DRY.md
[tree]: ../../docs/TREE.md

<!-- docs/SPECS/ -->
[spec-022]: ../../docs/SPECS/spec-022-export_schema-0_0_7.md

<!-- docs/builder/ -->

<!-- django_strawberry_framework/ -->
[root-init]: ../../django_strawberry_framework/__init__.py
[mgmt-init]: ../../django_strawberry_framework/management/__init__.py
[commands-init]: ../../django_strawberry_framework/management/commands/__init__.py
[imports]: ../../django_strawberry_framework/management/commands/_imports.py
[utils-init]: ../../django_strawberry_framework/utils/__init__.py

<!-- tests/ -->
[tests-init]: ../../tests/base/test_init.py
[tests-utils-init]: ../../tests/utils/test_init.py

<!-- examples/ -->

<!-- scripts/ -->

<!-- .venv/ -->

<!-- External -->

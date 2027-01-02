# Bug hunt: 0.0.14

Status: complete
Mode: autonomous
Baseline commit: `b310fe721bf1e8c4f69858c10cde927a75be43c4`

## Concurrent dirty inventory (Worker 0 note)

Pre-existing concurrent work NOT owned by this hunt — never attribute to an item, never revert,
never absorb into a fix: modified `pyproject.toml` (dynamic-version edit landed mid-setup by another
session; also broke `scripts/bug_hunt.py::_pyproject_version`, worked around with
`--target-release 0.0.14`), `django_strawberry_framework/exceptions.py`,
`django_strawberry_framework/scalars.py`, `tests/filters/test_base.py`,
`tests/filters/test_factories.py`, `tests/filters/test_inputs.py`, `tests/test_exceptions.py`,
`tests/test_resource_policy.py`, `tests/test_scalars.py`, `tests/test_schema.py`,
`tests/test_sets_mixins.py`; untracked `docs/review/rev-*.md`, `docs/review/review-0_0_14.md`,
`tests/mutations/test_operations.py`. Item-scoped diffs are measured against each item's recorded
cycle baseline (working tree at dispatch), not against HEAD alone.

Worker 0 housekeeping (2026-08-25): removed ten stale untracked scratch dirs under
`docs/bug_hunt/temp-tests/` left by the PRIOR, closed 0.0.14 hunt run (dated Aug 22; its progress
file was since deleted): keyset_window_math, package_integration, permissions_sessions, querysets,
resolvers_async_parity, resource_policy_budget, stress, views, write_transaction,
write_values_inputs — so live dispatches cannot collect dead probes.

## Package questions

No maintainer-authored probing questions were supplied. Explore the live source freely; shadow inputs are orientation only.

## How to hunt one file
Each item uses one source file as its entry point into the live system. The
target is narrow; the investigation and root-cause fix may cross files.

- Read the shadow overview and stripped source for baseline orientation, then
  read the complete live target. Shadow markers and stripped line numbers are
  never authoritative.
- Trace callers, dependencies, state, framework hooks, tests, examples, and
  public contracts far enough to understand the target's real behavior. Clean
  layers often fail only when several reasonable assumptions stack together;
  hunt those interactions, not only suspicious local lines.
- Break things, break things, break things. Write messy scratch test files and
  be maximally destructive inside disposable scratch scope: mutate throwaway
  state, force hostile sequences, interrupt lifecycles, and try to make every
  connected layer fail.
- For every extreme, test the opposite extreme and then combine them across
  layers. Try to disprove every candidate and record only confirmed defects.
- Do not clean up scratch probes or disposable state. Report every path and
  leave it intact so Worker 0 can independently verify it and clean it up only
  after the item passes.
- Implement the root-cause fix at the layer that owns the broken invariant,
  including connected files when required. Add a permanent behavioral test for
  every production fix at the strongest tier required by `AGENTS.md`.
- After edits run `uv run ruff format .` and `uv run ruff check --fix .`.
- Report evidence, changed files, tests, and validation to Worker 0. Do not edit
  this progress file; Worker 0 independently verifies fixes and advances it.

## Hunt items

- [x] django_strawberry_framework/_boundary_ordering.py
    - Status: no-bugs
    - Cycle baseline: HEAD `b99484b3` + concurrent dirty inventory above (dispatch 2026-08-25).
    - Result: No bugs. Evidence: live target + both writers/readers traced (`views.py::_RequestBodyBoundaryMixin.as_view`, `middleware/request_body.py::GraphQLRequestBodyBoundaryMiddleware.process_view`); Django 6.1 `CsrfViewMiddleware.process_view` truthiness contract executed; matrix discharged (5/5 probed or reasoned inapplicable); candidates disproved (head/get aliasing parity, sandwiched-middleware over-strictness, async override sabotage — all coherent with stated contracts). Scratch: 25 probes green; permanent tiers re-run by W0: tests/test_views.py 222 passed, fakeshop test_transport_api.py 77 passed. Concurrent session expanded its footprint mid-item (AGENTS.md, __init__.py, scripts/bug_hunt.py, test_bug_hunt.py, test_init.py, uv.lock now also dirty) — unrelated, preserved.
    - Verification: Passed. W0 independently re-ran scratch suite (25 passed) and full tests/test_views.py (222 passed) on the live tree; confirmed zero production changes by this item (diff vs cycle baseline shows only pre-existing concurrent dirt).
    - Cleanup: Removed docs/bug_hunt/temp-tests/boundary_ordering/ (5 probe files + __pycache__); unrelated/concurrent work preserved.
    - docs/shadow/current/django_strawberry_framework___boundary_ordering.stripped.py
    - docs/shadow/current/django_strawberry_framework___boundary_ordering.overview.md
    - Prompt:
        - Use django_strawberry_framework/_boundary_ordering.py as the entry point. Read docs/shadow/current/django_strawberry_framework___boundary_ordering.stripped.py and docs/shadow/current/django_strawberry_framework___boundary_ordering.overview.md for baseline orientation, then hunt the connected live system and implement every confirmed root-cause fix.

- [x] django_strawberry_framework/_cross_web_patches.py
    - Status: no-bugs
    - Cycle baseline: HEAD `b99484b3` + concurrent dirty inventory above; items 1 closed no-bugs with zero production changes (dispatch 2026-08-25).
    - Result: No bugs. Evidence: upstream cross-web 0.7.0 read from .venv matches the docstring-pinned shape (patch aimed correctly, not stale); sole consumer path traced (strawberry sync_base_view.parse_http_body -> HTTPException translation); full encoding matrix executed over the wire on 4 mounts x 2 patch states reproducing every docstring claim; four-state joint-pair square pinned; reload/idempotence self-heal verified; package-mount constancy held. Matrix discharged 5/5.
    - Since: `73fd2001c` deleted this module.
    - Verification: Passed. W0 independently re-ran scratch suite + permanent tiers: tests/test_cross_web_patches.py 14 passed; wire matrix passes solo. W0 additionally diagnosed a combined-run ordering failure between scratch files: adapter_matrix axis-5 leaves the patch uninstalled after a disabling-config apply() (pytest-django restores settings, not class attributes), so wire_parity's restore-bookkeeping assert sees False -- scratch-owned destructive state per HUNT.md, NOT a package defect (the assert's False answer was factually correct; apply()'s one-shot load-time contract holds; no auto-reheal promised or needed).
    - Cleanup: Removed docs/bug_hunt/temp-tests/cross_web_patches/ (3 probe files); unrelated/concurrent work preserved.
    - docs/shadow/current/django_strawberry_framework___cross_web_patches.stripped.py
    - docs/shadow/current/django_strawberry_framework___cross_web_patches.overview.md
    - Prompt:
        - Use django_strawberry_framework/_cross_web_patches.py as the entry point. Read docs/shadow/current/django_strawberry_framework___cross_web_patches.stripped.py and docs/shadow/current/django_strawberry_framework___cross_web_patches.overview.md for baseline orientation, then hunt the connected live system and implement every confirmed root-cause fix.

- [x] django_strawberry_framework/_django_patches.py
    - Status: no-bugs
    - Cycle baseline: HEAD `b99484b3` + concurrent dirty inventory above; items 1-2 closed no-bugs with zero production changes (dispatch 2026-08-25). Concurrent session additionally dirtied docs/SPECS/spec-030-connection_field-0_0_9.md and tests/forms/test_sets.py mid-item — unrelated, preserved.
    - Result: No bugs. Evidence: installed Django 6.1 `_remove_databases_failures` body matches the audited connection-feature pin via the module's own dedent+compare path; pins also verified against real 5.2.x/6.0.x sources (no spurious drift raise on any supported version); three-tier validation ordering proven to never half-install; reimplemented teardown behaviorally identical to upstream except the two documented strictly-defensive divergences. Matrix discharged 5/5 (descriptor shapes/signatures, delattr-vs-None vs absent symbols, drift lexical boundaries, hostile method-list surfaces with upstream-parity exception types, delattr'd settings). Multi-alias matrices in both DB modes; 8-thread concurrent apply(); reload-window fail-loud + heal.
    - Since: `73fd2001c` deleted this module.
    - Verification: Passed. W0 re-ran scratch+permanent (72 passed, 1 skipped default mode; 37 passed FAKESHOP_SHARDED=1) and independently reproduced pin fidelity through `_validate_upstream_shape`'s exact comparison (initial raw-substring check was methodologically wrong — dedent semantics — corrected before concluding).
    - Cleanup: Removed docs/bug_hunt/temp-tests/django_patches/ (3 probe files + __pycache__); unrelated/concurrent work preserved.
    - docs/shadow/current/django_strawberry_framework___django_patches.stripped.py
    - docs/shadow/current/django_strawberry_framework___django_patches.overview.md
    - Prompt:
        - Use django_strawberry_framework/_django_patches.py as the entry point. Read docs/shadow/current/django_strawberry_framework___django_patches.stripped.py and docs/shadow/current/django_strawberry_framework___django_patches.overview.md for baseline orientation, then hunt the connected live system and implement every confirmed root-cause fix.

- [x] django_strawberry_framework/_request_body.py
    - Status: verified
    - Cycle baseline: HEAD `b99484b3` + concurrent dirty inventory above; items 1-3 closed no-bugs (dispatch 2026-08-25).
    - Result: Fixed Medium. `_measured_remaining` classified a stream reporting positions but having NO `seek` method as CORRUPTED instead of UNMEASURABLE: the doomed end-seek raised AttributeError, the request was refused 413 despite nothing having moved, and the log falsely claimed the probe moved the stream. Reachable when consumer middleware installs a forward-only position-reporting body stream (both production Django streams unaffected). Fix: guarded `_lacks_seek` helper consulted after the position gates -> UNMEASURABLE -> bounded read; seek-present-but-failing stays conservative CORRUPTED. Files: `django_strawberry_framework/_request_body.py` (+42, incl. docstring bullet), `tests/test_views.py` (purely additive hunks: 3 tests x sync/async views + 2 hostile fixture streams).
    - Since: Partly removed by `a2d82abf9`. A stream declaring `seekable()` false still gets the bounded read; one with `tell()` but neither `seek` nor `seekable()` raises `AttributeError`.
    - Verification: Passed. W0 temp-reverted production file -> 4/6 new permanent rows fail pre-fix (2 unreadable-attribute rows correctly pass both ways); restored -> tests/test_views.py 229 passed with _request_body.py at 100% module coverage; fakeshop test_transport_api.py 77 passed. W0's own attacks: absent seek / explicit seek=None -> UNMEASURABLE with provably unmoved stream; hostile raising capability read -> conservative CORRUPTED; non-callable seek -> contained fail-closed rung-4 path. Concurrent-session marker-stamping hunks in tests/test_views.py identified and excluded from item scope.
    - Cleanup: Removed docs/bug_hunt/temp-tests/request_body/ (Worker-1 probes + Worker-0 verify probe); unrelated/concurrent work preserved.
    - docs/shadow/current/django_strawberry_framework___request_body.stripped.py
    - docs/shadow/current/django_strawberry_framework___request_body.overview.md
    - Prompt:
        - Use django_strawberry_framework/_request_body.py as the entry point. Read docs/shadow/current/django_strawberry_framework___request_body.stripped.py and docs/shadow/current/django_strawberry_framework___request_body.overview.md for baseline orientation, then hunt the connected live system and implement every confirmed root-cause fix.

- [x] django_strawberry_framework/_strawberry_patches.py
    - Status: verified
    - Cycle baseline: HEAD `b99484b3` + concurrent dirty inventory + item-4 fix (dispatch 2026-08-25). Iteration note: first Worker-1 dispatch was cancelled mid-flight by an environment interruption after implementing fixes + partial probes; re-dispatch re-derived, verified the inherited footprint, and completed the hunt. Concurrent maintainer advanced HEAD to `5564f92b` (docs commits) during the item — snapshot baseline stays `b99484b3`, live tree authoritative.
    - Result: Fixed Medium x2 (inherited from cancelled sibling, independently re-proved). (1) RecursionError escaped upstream `parse_json` as unhandled 500 on pathologically nested bodies (~150 KB here) at all eight call sites; now translated to the same controlled HTTPException 400 via new shared `_translated_parse_json`, also wired into GET variables/extensions parses. (2) RecursionError escaped the upload utility's unconditional copy.deepcopy on valid-JSON operations nested past the recursion limit (~KB); multipart delegates' translation tuple gained RecursionError with provenance scoping keeping it client-input-only. Files: `_strawberry_patches.py`, `tests/test_strawberry_patches.py` (+6), `examples/fakeshop/test_query/test_transport_api.py` (+3 wire rows), `test_products_api.py` (+2).
    - Since: `f4b14fc48` moved these guards onto the package's own views (`views.py`) and removed the patches; Strawberry's own `GraphQLView` gets upstream's behaviour.
    - Verification: Passed. W0 temp-reverted production -> 5 deep/nested permanent tests fail pre-fix; restored -> tests/test_strawberry_patches.py + test_views.py 290 passed, module 100% across suite (line 416 covered via tests/test_apps.py reload tier); live tiers 202 passed. W0's own attacks: depth sweep 800/1500/20000 over live /graphql wire -> controlled 400s; __cause__ provenance preserved; deep GET variables -> 400; deep multipart map -> controlled.
    - Cleanup: Removed docs/bug_hunt/temp-tests/strawberry_patches/ (10 sibling/re-dispatch probe files + W0 verify probe; one sibling instrument noted broken-at-120k-depth was scratch-only, superseded by permanent proofs).
    - docs/shadow/current/django_strawberry_framework___strawberry_patches.stripped.py
    - docs/shadow/current/django_strawberry_framework___strawberry_patches.overview.md
    - docs/shadow/current/django_strawberry_framework___strawberry_patches.stripped.py
    - docs/shadow/current/django_strawberry_framework___strawberry_patches.overview.md
    - Prompt:
        - Use django_strawberry_framework/_strawberry_patches.py as the entry point. Read docs/shadow/current/django_strawberry_framework___strawberry_patches.stripped.py and docs/shadow/current/django_strawberry_framework___strawberry_patches.overview.md for baseline orientation, then hunt the connected live system and implement every confirmed root-cause fix.

- [x] django_strawberry_framework/apps.py
    - Status: no-bugs
    - Cycle baseline: HEAD `b99484b3` + working tree at dispatch 2026-08-25 (concurrent maintainer advancing HEAD with docs commits). Iteration note: first dispatch cancelled mid-flight by environment interruption after partial probes; re-dispatch finished the interrupted probe, completed the matrix.
    - Result: No bugs. Evidence: 6-statement dispatcher fully executable-pinned — dispatch order django->strawberry->cross_web; per-applier self-gating (global/per-dep matrix incl. delattr'd settings); idempotence/self-heal (ready x2/x3, revert-under-disable heals); import isolation; populate end-to-end (default/disabled/duplicate/no-apps/instance-entry/config-class-path); midway-raising applier leaves exact applied prefix then heals; 8-thread race converges; missing-dep fail-loud contract holds. Matrix discharged (axis 3 reasoned inapplicable: no text scanning).
    - Since: `73fd2001c` deleted the cross_web and Django patches; `ready()` applies only the Strawberry patches, and `APPLY_UPSTREAM_PATCHES` refuses the other two names with a `ConfigurationError`.
    - Verification: Passed. W0 reran scratch+permanent (45 passed; 104 passed across the four patch/app tiers); confirmed zero production footprint (git diff empty on target + test_apps.py). Two leads recorded for the pending conf.py item: __class__-spoofing liar bool passes isinstance and silently disables; hostile-Mapping iteration escapes as raw RuntimeError instead of typed ConfigurationError — both conf.py-owned boundaries, deferred to that item's dispatch.
    - Cleanup: Removed docs/bug_hunt/temp-tests/apps/ (9 files + __pycache__); unrelated/concurrent work preserved.
    - docs/shadow/current/django_strawberry_framework__apps.stripped.py
    - docs/shadow/current/django_strawberry_framework__apps.overview.md
    - docs/shadow/current/django_strawberry_framework__apps.stripped.py
    - docs/shadow/current/django_strawberry_framework__apps.overview.md
    - Prompt:
        - Use django_strawberry_framework/apps.py as the entry point. Read docs/shadow/current/django_strawberry_framework__apps.stripped.py and docs/shadow/current/django_strawberry_framework__apps.overview.md for baseline orientation, then hunt the connected live system and implement every confirmed root-cause fix.

- [x] django_strawberry_framework/auth/mutations.py
    - Status: no-bugs
    - Cycle baseline: HEAD `b99484b3` + working tree at dispatch (concurrent maintainer advancing HEAD to a12c6422; re-checked live). Items 1-6 closed: four no-bugs, two verified Medium fixes. Iteration note: two successive Worker-1 dispatches cancelled mid-flight by environment interruptions, each leaving an unreported production diff (seam-factory refactor of the register rider). Worker-0 audited the inherited diff directly against live source.
    - Result: No bugs. Evidence: hand-spelled Register rider pair already carries the family's correct four-parameter seam signature (cls, info, *, data, id) and the one-boundary async contract (run_in_one_sync_boundary, thread_sensitive=True), identical to the factory's make_resolver_entries output via run_pipeline_async; the only behavioral delta (UNSET-default tolerance on a direct call without id) is unreachable through the field dispatcher which always passes data= and id=. Differential wire matrices (p6) printed byte-identical across both trees: sync+async success, duplicate-username, weak-password, null-email, surrogate-password, over-column and long-password cases all identical; seam-provenance observations confirm the async boundary and transaction semantics are the same. 43 scratch probes (p1-p6) all green — config/transport, hostile backends/gates, register shape matrix, login concurrency, live wire — plus permanent tiers. The inherited seam-factory diff is a DRY/style improvement with no confirmed defect, so per HUNT.md not applied.
    - Verification: Passed. W0 reran every leftover scratch probe individually (11+10+11+2+6+3 = 43 passed) and independently executed the differential report (p6) confirming has_module_entries=False and direct_call_without_id TypeError are the only head-vs-fixed deltas — both unreachable. W0 also reran permanent auth tiers: tests/auth 142 passed; examples/fakeshop/test_query/test_auth_api.py 20 passed. Confirmed zero production changes retained for this item (working tree matches HEAD; inherited diff deliberately not kept). Matrix discharged (all 5 axes probed via p1-p6).
    - Cleanup: Removed docs/bug_hunt/temp-tests/auth_mutations/ (6 probe files + __pycache__); unrelated/concurrent work preserved.
    - docs/shadow/current/django_strawberry_framework__auth__mutations.stripped.py
    - docs/shadow/current/django_strawberry_framework__auth__mutations.overview.md
    - docs/shadow/current/django_strawberry_framework__auth__mutations.stripped.py
    - docs/shadow/current/django_strawberry_framework__auth__mutations.overview.md
    - Prompt:
        - Use django_strawberry_framework/auth/mutations.py as the entry point. Read docs/shadow/current/django_strawberry_framework__auth__mutations.stripped.py and docs/shadow/current/django_strawberry_framework__auth__mutations.overview.md for baseline orientation, then hunt the connected live system and implement every confirmed root-cause fix.

- [x] django_strawberry_framework/auth/queries.py
    - Status: verified
    - Cycle baseline: HEAD `b99484b3` + working tree at dispatch (concurrent maintainer at a12c6422; re-checked live). Items 1-7 closed: five no-bugs, two verified Medium fixes. Previous item 7 (auth/mutations) had been closed no-bugs after Worker-0 audit of its seam refactor; this item found two real defects whose root cause lives in auth/mutations.py — allowed cross-file fix per HUNT.md.
    - Result: Fixed Medium + Low (both rooted in `auth/mutations.py::_authenticated_actor_or_none` / `_make_auth_field`, discovered through `auth/queries.py` entry point). (1) Medium: hostile `request.user` descriptor or `user.is_authenticated` raising TypeError/ValueError/AttributeError/KeyError/IndexError escaped as unhandled top-level GraphQLError with raw hostile message instead of stable anonymous `null` (fail-closed nullable contract). Affects `current_user` and `logout.ok` via shared helper. (2) Low: `_make_auth_field` forwarded `directives` without validating shape — bare string iterated char-wise then crashed late as AttributeError on SDL print, and hostile `__iter__` raising mid-iteration escaped as raw ValueError/TypeError instead of typed ConfigurationError. Files: `django_strawberry_framework/auth/mutations.py` (root-cause owner: +54 lines — import inspect, safe repr, directives validation + wrap, authenticated-actor containment with callable/awaitable handling), `tests/auth/test_queries.py` (+52 lines: 2 permanent tests).
    - Since: Partly removed by `d6984681a` and `551409b41`. A string `directives` is still refused; an exception from a `directives` iterator propagates, and so does any but `AttributeError` (read as anonymous) from `request.user` or `user.is_authenticated`.
    - Verification: Passed. W0 temp-reverted production (kept new tests) → both hostile tests fail pre-fix (hostile user → GraphQLError, hostile directives → ValueError not ConfigurationError); restored → 118 auth tests passed (15 queries incl. 2 new + 103 mutations), 39 scratch probes passed, 20 live auth_api passed. W0 additionally verified that OperationalError and other non-contained exceptions still propagate (not swallowed) and that normal authenticated me still returns. Coverage: auth/queries.py 100%, auth/mutations.py fix lines covered (overall 53% with only this tier, remaining uncovered lines belong to other auth surfaces not exercised by this item). Concurrent-dirty files (filters/sets, orders/inputs, schema, etc.) identified and excluded from item scope.
    - Cleanup: Removed docs/bug_hunt/temp-tests/auth_queries/ (6 probe files + __pycache__ + W0 verify probe); unrelated/concurrent work preserved.
    - docs/shadow/current/django_strawberry_framework__auth__queries.stripped.py
    - docs/shadow/current/django_strawberry_framework__auth__queries.overview.md
    - docs/shadow/current/django_strawberry_framework__auth__queries.stripped.py
    - docs/shadow/current/django_strawberry_framework__auth__queries.overview.md
    - Prompt:
        - Use django_strawberry_framework/auth/queries.py as the entry point. Read docs/shadow/current/django_strawberry_framework__auth__queries.stripped.py and docs/shadow/current/django_strawberry_framework__auth__queries.overview.md for baseline orientation, then hunt the connected live system and implement every confirmed root-cause fix.

- [x] django_strawberry_framework/auth/sessions.py
    - Status: verified
    - Cycle baseline: HEAD `b99484b3` + working tree at dispatch (concurrent at a12c6422). Items 1-8 closed: six no-bugs, three verified fixes (items 4: Medium, 5: Medium x2, 8: Medium+Low with cross-file root cause).
    - Result: Fixed High. 12 exception-containment escapes in `auth/sessions.py` now fail closed as `ConfigurationError` (10 initial + 2 revision). Files: `django_strawberry_framework/auth/sessions.py` (+182, `_safe_transport_label` helper, guarded `isinstance`/`scope`/`scope_type`/`transport.value`/`isinstance`/`lock`/`issubclass`), `tests/auth/test_sessions.py` (+366, 27 new permanent tests across two iterations, 53 total, module 136 stmts 100%).
    - Since: Partly removed by `d6984681a`. An unknown request, an unsupported scope type and a missing session still raise `ConfigurationError`; an exception other than `AttributeError` (read as a missing session) raised while reading `request.session` propagates.
    - Verification: Passed. W0 independently re-ran `probe_hostile_scope.py` 15/15 PASS; hostile `__class__` → `ConfigurationError` (was `TypeError`), hostile `transport.value` → `ConfigurationError` (was `ValueError`), body `ValueError`/`CancelledError` still propagate correctly through `scope_session_lock`, lock release verified; `tests/auth/test_sessions.py` 53 passed 100% on `auth/sessions.py` (136 stmts), `tests/auth` 171 passed; `ruff format` 432 unchanged, `ruff check` pass. Pre-fix probe showed 10 DEFECT, post-fix 0. New guards are at the correct owning layer (`auth/sessions.py`).
    - Cleanup: Removed docs/bug_hunt/temp-tests/auth_sessions/ (probe_hostile_scope.py, test_worker0_verify.py, __pycache__); unrelated/concurrent work preserved (mutations/schema/utils_sessions/etc. remain dirty per cycle baseline).
    - docs/shadow/current/django_strawberry_framework__auth__sessions.stripped.py
    - docs/shadow/current/django_strawberry_framework__auth__sessions.overview.md
    - Prompt:
        - Use django_strawberry_framework/auth/sessions.py as the entry point. Read docs/shadow/current/django_strawberry_framework__auth__sessions.stripped.py and docs/shadow/current/django_strawberry_framework__auth__sessions.overview.md for baseline orientation, then hunt the connected live system and implement every confirmed root-cause fix.
    - Iteration: 2 — W0 revision 2026-08-26 added `isinstance`/`transport.value` guards + 8 tests; verified 2026-08-26.

- [x] django_strawberry_framework/conf.py
    - Status: verified
    - Cycle baseline: HEAD `b99484b3` + working tree at dispatch (concurrent at a12c6422). Items 1-9 closed: seven no-bugs, four verified fixes (items 4,5,8,9).
    - Result: Fixed Medium+Medium. (1) `type(configured) is bool` defeats `__class__`-spoofing liar bool that bypassed `isinstance` and silently disabled patches; (2) guarded `isinstance`/`dict()`/`__iter__`/`__getitem__`/`isinstance(name,str)` with defensive `dict` copy in `_normalize_user_settings` + `Settings.__getattr__` + `upstream_patches_enabled` so hostile `Mapping` iteration never escapes as `RuntimeError`/`ValueError`. Files: `django_strawberry_framework/conf.py` (+~60, `type is bool/dict` checks, `dict` copy sanitization, `try/except → ConfigurationError`), `tests/base/test_conf.py` (+240, 10 new tests, 58 total, 143 stmts 100%).
    - Since: Partly removed by `d6984681a`. A spoofed bool and a non-mapping value are still refused; an exception raised by a settings mapping's own iteration propagates.
    - Verification: Passed. W0 re-ran `tests/base/test_conf.py` 58 passed 100% on conf.py (143 stmts), `probe_axes.py` 9/9 PASS, `probe_matrix.py` 16/16 PASS; `tests/test_apps.py` 8 passed; W0 additional probes: `EvilMapping` hostile `__getitem__` after copy → `ConfigurationError`, generator not mapping → `ConfigurationError`, `HostileIterOnly` dict-subclass hostile `__iter__` correctly sanitized via `dict()` copy (exact `dict` return is safe), one-shot generator neutralized via defensive copy. `ruff format` 1 file reformatted, `ruff check` 4 fixed.
    - Cleanup: Removed docs/bug_hunt/temp-tests/conf/ (probe_axes.py, probe_matrix.py, __pycache__); unrelated/concurrent work preserved.
    - docs/shadow/current/django_strawberry_framework__conf.stripped.py
    - docs/shadow/current/django_strawberry_framework__conf.overview.md
    - Prompt:
        - Use django_strawberry_framework/conf.py as the entry point. Read docs/shadow/current/django_strawberry_framework__conf.stripped.py and docs/shadow/current/django_strawberry_framework__conf.overview.md for baseline orientation, then hunt the connected live system and implement every confirmed root-cause fix.

- [x] django_strawberry_framework/connection.py
    - Status: verified
    - Cycle baseline: HEAD `b99484b3` + working tree at dispatch (concurrent at a12c6422). Items 1-10 closed: seven no-bugs, five verified fixes (items 4,5,8,9,11).
    - Result: Fixed Medium (5 gaps: directives string/hostile → `ConfigurationError`; `query.is_sliced`/`order_by` hostile → `GraphQLError`; `effective_connection_order`/`qs.order_by(*ordered)` hostile → `GraphQLError`; `_keyset_order_ref` hostile → `None`; pagination `ValueError`/`TypeError` → `GraphQLError`). Files: `django_strawberry_framework/connection.py` (+~112, `ConfigurationError`/`GraphQLError` containment at 7 sites), `tests/test_connection.py` (+363, 11 new tests, 89 total), `examples/fakeshop/test_query/test_connection_pagination_api.py` (new, 6 live `/graphql` pagination containment tests).
    - Since: Partly removed by `7e7717951`, `d6984681a` and `551409b41`. A string `directives` and invalid page arguments are still refused with typed errors; a source queryset that raises reaches the error policy as itself, and an exception from a `directives` iterator propagates.
    - Verification: Passed. W0 re-ran `tests/test_connection.py` 89 passed, `connection.py` new branches covered, `examples/fakeshop/test_query/test_connection_pagination_api.py` 6 passed; `ruff format/check` 2 fixed; scratch `test_probe_directives.py`/`test_probe_live_pagination.py` 17/19 passed — 2 failures are scratch-construction defects (bare `OverCapNode` type `TypeError` and `test_pagination_first_last_both_hostile` probe defect) NOT package escapes, confirmed by live tier passing; `tests/test_relay_connection.py` 116 passed, `tests/test_keyset_connection.py` 20 passed.
    - Cleanup: Removed docs/bug_hunt/temp-tests/connection/ (2 probe files + __pycache__); unrelated/concurrent work preserved.
    - docs/shadow/current/django_strawberry_framework__connection.stripped.py
    - docs/shadow/current/django_strawberry_framework__connection.overview.md
    - Prompt:
        - Use django_strawberry_framework/connection.py as the entry point. Read docs/shadow/current/django_strawberry_framework__connection.stripped.py and docs/shadow/current/django_strawberry_framework__connection.overview.md for baseline orientation, then hunt the connected live system and implement every confirmed root-cause fix.

## Follow-up leads

Seventeen places suspected of a remaining bug: 1-9 from an audit of this hunt's 27 verified fixes, 11-20 from running the
full CI matrix, which reaches what a hunt on one cell cannot. Leads, never findings. All settled 2026-12-28 against that
day's code, with no live bug found. Numbers 2, 3 and 10 are not used. The full text, with what each lead asked to be
read and tested: `git show 09ca61e13:docs/bug_hunt/pbugs.md`.

- [x] 1. `utils/write_transaction.py`
    - Lead: The row locks, the single-alias guard and the `conflict` answer had changed with other fixes and never had a hunt of their own. Suspected: the read-only mode not restored, a write slipping past the statement check, and a missed conflict where the database has no row locks.
    - Settled: Tests cover the read-only restore, the comment and `EXPLAIN` spellings, the lock re-read, the combined queryset and the `conflict` paths (`tests/mutations/test_write_transaction.py`, `tests/mutations/test_resolvers.py`). A write inside a function a `SELECT` calls is documented as out of scope in the module's security model.
- [x] 4. Async parity: relation resolvers and the connection pipelines
    - Lead: Three resolvers had just been fixed for touching the ORM on the event loop. Suspected: the same `SynchronousOnlyOperation` in the sibling resolvers, file fields, the connection sidecars and the re-read after a write.
    - Settled: Unplanned relations of every cardinality, the connection pipelines and mutation re-reads have async live tests (`test_relations_async_api.py`, `test_connection_fields_api.py`, `test_mutation_atomicity.py`).
- [x] 5. `utils/permissions.py`
    - Lead: Every caller of the shared permission walk had needed hardening. Suspected: the walk itself mishandling a minimal Channels scope, an odd actor, a denial mid-path, or a truthy or coroutine return.
    - Settled: A gate allows only by returning `None` or `True`; a coroutine is refused. Missing scope keys, odd actors, mid-path denials and inactive inputs are tested (`tests/utils/test_permissions.py`, `test_mutation_permissions_api.py`).
- [x] 6. `utils/sessions.py`
    - Lead: Both WebSocket revalidation checkpoints rest on it and it had been probed only indirectly. Suspected: the exact edge of the revalidation window, a store that raises mid-stream, and engines outside the signed-cookie class.
    - Settled: The exact window edge, the zero window, a failing store or auth backend, and a client-side store outside the signed-cookie class are tested (`tests/test_routers.py`, `tests/auth/test_sessions.py`). Both checkpoints share one decision, which fails closed.
- [x] 7. `utils/write_values.py` and `utils/inputs.py`
    - Lead: The three write flavors had been fixed around this shared decode layer, never in it. Suspected: omitted, null and supplied values confused, a scalar sent for a list, and input classes leaking between schema builds.
    - Settled: Omitted, null and supplied values, a null many-to-many over HTTP, and inputs rebuilt after a clear or a failed bind are tested (`tests/utils/test_write_values.py`, `tests/utils/test_inputs.py`, `test_library_api.py`).
- [x] 8. Window math across `keyset.py`, `utils/connections.py` and `optimizer/single_parent_fetch.py`
    - Lead: Many separate `UNSET` and generator guards had landed there without being proven together. Suspected: wrong pages or `pageInfo` where the probe row, a keyset seek, `last:` and the single-parent path meet.
    - Settled: The sweep is `examples/fakeshop/test_query/test_paging_sweep_api.py`: `first` / `last` at every kind of size under every cursor pair, offset and keyset, root and nested, one parent and several, held to a plain slice. A generator source, a bound left `UNSET` beside a null one and an unset cap are tested in `tests/utils/test_connections.py`.
- [x] 9. `extensions/resource_policy.py` budgets
    - Lead: Family charging had been narrowed to typed lists. Suspected: a payload costing less as a variable than as a literal, and large arrays inside a custom scalar.
    - Settled: Literals, variables and variable defaults go through one charging walk and are refused before a scalar parses them (`test_resource_policy_api.py`). A wire value is never a `memoryview` or `bytearray`.
- [x] 11. Django metadata that differs between 5.2 and 6.1
    - Lead: Shown by a failure, not inferred: 5.2 reports a forward `ManyToManyField` as concrete and 6.0 does not, so one relation predicate answered two ways. Suspected: other field flags read the same way.
    - Settled: `is_forward_concrete_relation` is gone: `utils/relations.py::is_stored_column` asks Django's `Options.concrete_fields`, which every supported Django answers alike. Nothing hashes or compares a `FieldMeta`. CI's weekly matrix runs 5.2, 6.0 and 6.1.
- [x] 12. Branches the single-cell coverage gate cannot see
    - Lead: The 100% gate is measured on one interpreter, one vendor and one database. Suspected: code written for another environment, row locks above all, covered only by stand-ins.
    - Settled: By design: `postgres.yml` states why it measures no coverage. It runs the database tests on Postgres weekly, row locks included.
    - Not built: measuring coverage on any other cell.
- [x] 13. `optimizer/lateral_fetch.py`
    - Lead: Its SQL runs only on Postgres while its line coverage comes from SQLite. Suspected: a shape that should downgrade but emits invalid SQL, and alias pinning on Postgres with several databases.
    - Settled: The Postgres tier runs weekly at the latest and the lowest supported versions. Postgres with sharding is excluded by `AGENTS.md`; that the lateral fetch follows the queryset's alias is tested (`tests/optimizer/test_lateral_fetch.py`).
    - Not built: a cell that runs Postgres with sharding.
- [x] 14. The monkeypatch modules against the version matrix
    - Lead: They patch private upstream names. Suspected: a renamed target turning a patch, and the security behaviour it carries, into a silent no-op on a version pair CI does not build.
    - Settled: One patch module is left, `_strawberry_patches.py`, and it raises at startup when its target moves; the WebSocket consumer refuses a base without the hooks it overrides. No CI cell pairs the lowest Strawberry with Django 6.
    - Not built: a cell pairing the lowest Strawberry with Django 6.
- [x] 15. Annotation synthesis across PEP 649
    - Lead: Python 3.14 evaluates annotations lazily and the 3.10 floor does not. Suspected: generated classes resolving differently at the two ends, or a stale `__annotate__` after a rebuild.
    - Settled: Annotations are read through `typing_extensions.get_annotations`, and every push runs the suite on Python 3.10 and 3.14.
- [x] 16. Model shapes fakeshop did not have
    - Lead: Composite keys, `to_field=`, `ForeignObject`, `db_column=` and multi-table inheritance were reached only by hand-built doubles. Suspected: branches pinned to an author's belief about Django's metadata.
    - Settled: Real models now cover each shape, in fakeshop (`to_field=`, `ForeignObject`, multi-table inheritance) or declared by a test (composite keys, `db_column=`, `parent_link=`), live queries included. `has_composite_pk` and `FieldMeta.target_field_attname` are gone.
- [x] 17. Model and migration drift
    - Lead: The schema is built from the models and the test database from the migrations, with no check that they agree. Suspected: a published field whose column does not exist.
    - Settled: `makemigrations --check --dry-run` runs in CI and in pre-commit.
- [x] 18. Local and CI runs on different settings modules
    - Lead: `.envrc` pointed local runs at `config.settings` while CI used `config.test_settings`. Suspected: results that differ between the two, and a live suite that only ever runs with `DEBUG` on.
    - Settled: `work.py run` drops the `.envrc` variable, so a copy's tests read `config.test_settings` as CI does; pytest does not run in the shared checkout. pytest-django sets `DEBUG = False` for every test.
- [x] 19. Global state isolated by the scheduler
    - Lead: `--dist loadscope` hides a module that leaks registry, cache or generated-input state. Suspected: tests that pass only in one order, and relation caches stale after a registry clear.
    - Settled: CI runs the suite in a shuffled order weekly. The relation caches hold Django metadata, which a registry clear does not change, and a rebuild after a failed bind is tested for every write flavor.
- [x] 20. SQL that means different things per database
    - Lead: Code meant for any database had been checked on SQLite alone. Suspected: case-insensitive lookups, where nulls sort, `DISTINCT` with `ORDER BY`, and decimal or datetime cursor bounds.
    - Settled: The lookups are Django's own, `Ordering` documents where each database puts nulls and offers explicit placement, a keyset cursor refuses a nullable column, and the filter, order and keyset tests run on Postgres weekly.

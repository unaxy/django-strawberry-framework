# Bug hunt: 0.0.15

Status: complete
Mode: autonomous
Run id: `0.0.15-3543648c65ab73099987c52cc4f68899eeaf44eb`
Baseline commit: `3543648c65ab73099987c52cc4f68899eeaf44eb`
Drift: 2026-12-24 HEAD 3543648c..6c6825be (concurrent 6c6825be docs(specs)); dirty + none in shared tree
Drift: 2026-12-24 HEAD 6c6825be..93033691 (concurrent 93033691 fix(fakeshop)); dirty + none in shared tree; h05-h16 targets byte-identical per records
Drift: 2026-12-24 HEAD 93033691..94211861 (concurrent 27692920 test, 94211861 test(source-rules)); dirty + none in shared tree
Drift: 2026-12-24 HEAD 94211861..be84955d (concurrent eb192745 docs(specs), 5af6001b test(forms), 65b4a125 fix(errors), 1d73fc51 docs(dry), be84955d test(tooling)); dirty + none in shared tree; package files changed: extensions/error_policy.py, scalars.py (h17 target stale, see its block when dispatched); ticked h01-h16 targets unchanged
Drift: 2026-12-25 HEAD be84955d..83a798b34 (resumed Worker-0; maintainer ruling commits e0ee3b5ee h12, 26627ff96 h21, b3c8dc624 h23, 1cdf3ab5d h25, 26d256d11 h27+h29, ff951a588 h38, 42d19fe94 h41; later commits 48a588ddc h44 second finding, be420a01f h46 test, 0de4ee7f9+6b2178e02 h82 repair of 5aa92539b, 77ab7796d merges h89 1032521c7; newest commits change filters/sets.py, forms/{converter,inputs,resolvers,sets}.py, mutations/resolvers.py, optimizer/{join_taxonomy,predicates}.py, utils/{_queryset_private,relations,write_transaction}.py); dirty + none in shared tree
  Digest compare with current main: ticked targets in the newest-commit list moved after verification where not accounted by a ruling/later commit above — h26, h28, h47, h52, h88 stale (re-verification queued); h90 target moved by 9c55e388b after its Worker-1 record (fresh Worker-2 on current source).

## Cycle baseline

`git status --short` at generation. Every path below is concurrent work: never edited, reverted, tidied, or attributed to an item. Worker-0 appends the `CYCLE_BASELINE` stash object once at start and nothing afterwards.

Clean tree at generation.

CYCLE_BASELINE: `HEAD` (`git stash create` empty at start: shared tree clean).

## Package questions

<!-- LINK DEFINITIONS -->

<!-- Root -->

<!-- docs/ -->

<!-- docs/SPECS/ -->

<!-- docs/builder/ -->

<!-- django_strawberry_framework/ -->

<!-- tests/ -->

<!-- examples/ -->

<!-- scripts/ -->

<!-- .venv/ -->

<!-- External -->

## How to hunt one item
Each file item uses one source file as its entry point into the live system;
scenario items own one cross-file contract. The target is narrow; the
investigation and root-cause fix cross files. `docs/bug_hunt/HUNT.md` is the
method; this brief is a reminder, not a substitute.

- Read the shadow overview and stripped source for baseline orientation, then
  read the complete live target. Shadow markers and stripped line numbers are
  never authoritative.
- Record the contract row for every boundary before probing it: boundary,
  failure class, promised wire shape, masking, rollback, absent unauthorized
  effects. A contract nobody can cite is reported blocked, never fixed.
- Trace callers, dependencies, state, framework hooks, tests, examples, and
  public contracts far enough to understand the target's real behavior. Clean
  layers often fail only when several reasonable assumptions stack together;
  hunt those interactions, not only suspicious local lines.
- Break things, break things, break things, inside the disposable workspace
  copy only: mutate throwaway state, force hostile sequences, interrupt
  lifecycles, and try to make every connected layer fail. A probe that imports
  the shared checkout or opens its database is invalid whatever it found.
- For every extreme, test the opposite extreme and then combine them across
  layers. Discharge every axis of the mandatory matrix. Try to disprove every
  candidate and record only confirmed defects.
- Every claim links to an evidence record: workspace path, imported package
  path, database target, exact command, source digests, collected and executed
  counts, the assertion proving the boundary was reached, a positive control.
- Do not clean up scratch probes, workspaces, or disposable state. Report every
  path and leave it intact so Worker-2 can replay it and Worker-0 can remove it
  only after the item is verified.
- Implement the root-cause fix at the layer that owns the broken invariant in
  the shared tree, attributing every hunk of a dirty path first, including
  connected files when required. Add a permanent behavioral test for every
  production fix at the strongest tier required by `AGENTS.md`.
- After edits run `uv run ruff check --fix .` then `uv run ruff format .`.
- Report evidence, changed files, tests, and validation to Worker-0. Do not edit
  this progress file; Worker-0 runs the mechanical checks, a fresh Worker-2
  verifies, and Worker-0 advances it.

## Hunt items

- [x] django_strawberry_framework/_boundary_ordering.py
    - Status: no-bugs
    - docs/shadow/current/django_strawberry_framework___boundary_ordering.stripped.py
    - docs/shadow/current/django_strawberry_framework___boundary_ordering.overview.md
    - Prompt:
        - Use django_strawberry_framework/_boundary_ordering.py as the entry point. Read docs/shadow/current/django_strawberry_framework___boundary_ordering.stripped.py and docs/shadow/current/django_strawberry_framework___boundary_ordering.overview.md for baseline orientation, then hunt the connected live system and implement every confirmed root-cause fix.
    - Item: h01; baseline HEAD `3543648c65ab73099987c52cc4f68899eeaf44eb`, CYCLE_BASELINE `HEAD` (clean tree)
    - Worker-1 pass 1: No bugs (record `.work/evidence/build-v0-0-15-4-hunt/h01/record-1.md`, audit ok; strongest: probe1 33/33 (stamp/clear/exemption, prepared-view shapes, context/thread/async isolation, exception+cancellation reset) + boundary suites 20 + live transport chain 56 in workspace copy; runs hunt-20261224T010624-c0aceb, hunt-20261224T010637-f8af7e, hunt-20261224T010653-80c98a)
    - Result: No bugs. Evidence: workspace `hunt/h01/hunt` + `hunt/h01/verify-1`; floor/PG/sharded cells unverified or inapplicable per record axis 8.
    - Verification: Passed. Expected-before-diagnosis: recorded in `.work/evidence/build-v0-0-15-4-hunt/h01/verify-1/record-verify-1.md` before the diagnosis was read. Evidence: probe1 rerun 33/33 + independent probe2 15/15 + suites 20/20, 56/56 at hunt/h01/verify-1 (hunt-20261224T012734-dea7d9, hunt-20261224T012748-85d99a, hunt-20261224T012800-35cf97, hunt-20261224T012818-b67f62); audit ok both records.
    - Cleanup: Released workspace `hunt/h01`; record + probes kept under `.work/evidence/build-v0-0-15-4-hunt/h01/` for closeout gc; no files changed.

- [x] django_strawberry_framework/_completion.py
    - Status: no-bugs
    - docs/shadow/current/django_strawberry_framework___completion.stripped.py
    - docs/shadow/current/django_strawberry_framework___completion.overview.md
    - Prompt:
        - Use django_strawberry_framework/_completion.py as the entry point. Read docs/shadow/current/django_strawberry_framework___completion.stripped.py and docs/shadow/current/django_strawberry_framework___completion.overview.md for baseline orientation, then hunt the connected live system and implement every confirmed root-cause fix.
    - Item: h02; baseline HEAD `3543648c65ab73099987c52cc4f68899eeaf44eb`, CYCLE_BASELINE `HEAD` (clean tree)
    - Worker-1 pass 1: No bugs (record `.work/evidence/build-v0-0-15-4-hunt/h02/record-1.md`, audit ok; strongest: probe_unit 25/25 + positive controls 2/2 + completion suites 122 passed in workspace copy; prior drain_settling fix revalidated, gather-site census clean; runs hunt-20261224T012250-8fa049, hunt-20261224T012304-d24750, hunt-20261224T012310-b7974f)
    - Result: No bugs. Evidence: workspace `hunt/h02/hunt` + `hunt/h02/verify-1`; floor/PG/sharded cells unverified or inapplicable per record axis 8.
    - Verification: Passed. Expected-before-diagnosis: recorded in `.work/evidence/build-v0-0-15-4-hunt/h02/verify-1/record-verify-1.md` before the diagnosis was read. Evidence: controls 2/2, probe_unit 25/25, suites 122/122 + independent probe 9/9 at hunt/h02/verify-1 (hunt-20261224T012735-2e2a5a, hunt-20261224T012745-85911f, hunt-20261224T012813-94cbfd, hunt-20261224T012825-1893bd); audit ok.
    - Cleanup: Released workspace `hunt/h02`; record + probes kept under `.work/evidence/build-v0-0-15-4-hunt/h02/` for closeout gc; no files changed.

- [x] django_strawberry_framework/_json_decode.py
    - Status: no-bugs
    - docs/shadow/current/django_strawberry_framework___json_decode.stripped.py
    - docs/shadow/current/django_strawberry_framework___json_decode.overview.md
    - Prompt:
        - Use django_strawberry_framework/_json_decode.py as the entry point. Read docs/shadow/current/django_strawberry_framework___json_decode.stripped.py and docs/shadow/current/django_strawberry_framework___json_decode.overview.md for baseline orientation, then hunt the connected live system and implement every confirmed root-cause fix.
    - Item: h03; baseline HEAD `3543648c65ab73099987c52cc4f68899eeaf44eb`, CYCLE_BASELINE `HEAD` (clean tree)
    - Worker-1 pass 1: No bugs (record `.work/evidence/build-v0-0-15-4-hunt/h03/record-1.md`, audit ok; strongest: 48-row probe (exact-ValueError translation, subclass passthrough, ungated refusal/no-execution on HTTP+WS sync/async, upstream-only 500 control) + 29 existing nodes in workspace copy; runs hunt-20261224T011204-027a0e, hunt-20261224T011214-7db8c6)
    - Result: No bugs. Evidence: workspace `hunt/h03/hunt` + `hunt/h03/verify-1`; floor/PG/sharded cells unverified or inapplicable per record axis 8.
    - Verification: Passed. Expected-before-diagnosis: recorded in `.work/evidence/build-v0-0-15-4-hunt/h03/verify-1/record-verify-1.md` before the diagnosis was read. Evidence: probe replay 48/48 + oracle 29 passed + independent 1M-depth RecursionError probe 12/12 at hunt/h03/verify-1 (hunt-20261224T013034-b1a6bb, hunt-20261224T013050-0d559b, hunt-20261224T013341-8690b2); audit ok.
    - Cleanup: Released workspace `hunt/h03`; record + probes kept under `.work/evidence/build-v0-0-15-4-hunt/h03/` for closeout gc; no files changed.

- [x] django_strawberry_framework/_logger.py
    - Status: no-bugs
    - docs/shadow/current/django_strawberry_framework___logger.stripped.py
    - docs/shadow/current/django_strawberry_framework___logger.overview.md
    - Prompt:
        - Use django_strawberry_framework/_logger.py as the entry point. Read docs/shadow/current/django_strawberry_framework___logger.stripped.py and docs/shadow/current/django_strawberry_framework___logger.overview.md for baseline orientation, then hunt the connected live system and implement every confirmed root-cause fix.
    - Item: h04; baseline HEAD `3543648c65ab73099987c52cc4f68899eeaf44eb`, CYCLE_BASELINE `HEAD` (clean tree)
    - Worker-1 pass 1: No bugs (record `.work/evidence/build-v0-0-15-4-hunt/h04/record-1.md`, audit ok; strongest: probe_logger 25/25 + probe_r4 18/18 (import orders, dictConfig routing, reload/disable, R4 masked path) + permanent logger tests 2 passed in workspace copy; runs hunt-20261224T011745-cdf121, hunt-20261224T011823-7399ba, hunt-20261224T011850-a7b4b7)
    - Result: No bugs. Evidence: workspace `hunt/h04/hunt` + `hunt/h04/verify-1`; floor/PG/sharded cells unverified or inapplicable per record axis 8.
    - Verification: Passed. Expected-before-diagnosis: recorded in `.work/evidence/build-v0-0-15-4-hunt/h04/verify-1/record-verify-1.md` before the diagnosis was read. Evidence: probes rerun 25/25, 18/18 + independent probe 17/17 at hunt/h04/verify-1 (hunt-20261224T013149-271403, hunt-20261224T013235-2a6e1a, hunt-20261224T013258-8ef997); audit ok.
    - Cleanup: Released workspace `hunt/h04`; record + probes kept under `.work/evidence/build-v0-0-15-4-hunt/h04/` for closeout gc; no files changed.

- [x] django_strawberry_framework/_request_body.py
    - Status: no-bugs
    - docs/shadow/current/django_strawberry_framework___request_body.stripped.py
    - docs/shadow/current/django_strawberry_framework___request_body.overview.md
    - Prompt:
        - Use django_strawberry_framework/_request_body.py as the entry point. Read docs/shadow/current/django_strawberry_framework___request_body.stripped.py and docs/shadow/current/django_strawberry_framework___request_body.overview.md for baseline orientation, then hunt the connected live system and implement every confirmed root-cause fix.
    - Item: h05; baseline HEAD `3543648c65ab73099987c52cc4f68899eeaf44eb`, CYCLE_BASELINE `HEAD` (clean tree)
    - Worker-1 pass 1: No bugs (record `.work/evidence/build-v0-0-15-4-hunt/h05/record-1.md`, audit ok; strongest: three measurement rungs at/under/over limit on real WSGI/ASGI objects + live sync/async views; refused requests never execute resolver; test_views body-cap subset 39 passed; runs hunt-20261224T012842-d4b950, hunt-20261224T012858-61ec90)
    - Result: No bugs. Evidence: workspace `hunt/h05/hunt` + `hunt/h05/verify-1`; floor/PG/sharded cells unverified or inapplicable per record axis 8.
    - Verification: Passed. Expected-before-diagnosis: recorded in `.work/evidence/build-v0-0-15-4-hunt/h05/verify-1/record-verify-1.md` before the diagnosis was read. Evidence: all probes rerun identical + fresh 64KiB chunk-cap probe + body-cap tests 39/39 at hunt/h05/verify-1 (hunt-20261224T014800-67e462, hunt-20261224T014907-53dba3); audit ok.
    - Cleanup: Released workspace `hunt/h05`; record + probes kept under `.work/evidence/build-v0-0-15-4-hunt/h05/` for closeout gc; no files changed.

- [x] django_strawberry_framework/_strawberry_patches.py
    - Status: no-bugs
    - docs/shadow/current/django_strawberry_framework___strawberry_patches.stripped.py
    - docs/shadow/current/django_strawberry_framework___strawberry_patches.overview.md
    - Prompt:
        - Use django_strawberry_framework/_strawberry_patches.py as the entry point. Read docs/shadow/current/django_strawberry_framework___strawberry_patches.stripped.py and docs/shadow/current/django_strawberry_framework___strawberry_patches.overview.md for baseline orientation, then hunt the connected live system and implement every confirmed root-cause fix.
    - Item: h06; baseline HEAD `3543648c65ab73099987c52cc4f68899eeaf44eb`, CYCLE_BASELINE `HEAD` (clean tree)
    - Worker-1 pass 1: No bugs (record `.work/evidence/build-v0-0-15-4-hunt/h06/record-1.md`, audit ok; strongest: lifecycle/gate/guard probes 38/38 + parity 23 rows patch on/off sync/async + test_strawberry_patches 10 passed; runs hunt-20261224T012829-3a55b4, hunt-20261224T012940-067d3b)
    - Result: No bugs. Evidence: workspace `hunt/h06/hunt` + `hunt/h06/verify-1`; floor/PG/sharded cells unverified or inapplicable per record axis 8.
    - Verification: Passed. Expected-before-diagnosis: recorded in `.work/evidence/build-v0-0-15-4-hunt/h06/verify-1/record-verify-1.md` before the diagnosis was read. Evidence: probes 1-3 rerun green + independent probe4 9/9 + suite 10/10 + live snake-page 3/3 at hunt/h06/verify-1 (hunt-20261224T022228-34c05c, hunt-20261224T022336-0ee17e); audit ok.
    - Cleanup: Released workspace `hunt/h06`; record + probes kept under `.work/evidence/build-v0-0-15-4-hunt/h06/` for closeout gc; no files changed.

- [x] django_strawberry_framework/apps.py
    - Status: no-bugs
    - docs/shadow/current/django_strawberry_framework__apps.stripped.py
    - docs/shadow/current/django_strawberry_framework__apps.overview.md
    - Prompt:
        - Use django_strawberry_framework/apps.py as the entry point. Read docs/shadow/current/django_strawberry_framework__apps.stripped.py and docs/shadow/current/django_strawberry_framework__apps.overview.md for baseline orientation, then hunt the connected live system and implement every confirmed root-cause fix.
    - Item: h07; baseline HEAD `3543648c65ab73099987c52cc4f68899eeaf44eb`, CYCLE_BASELINE `HEAD` (clean tree)
    - Worker-1 pass 1: No bugs (record `.work/evidence/build-v0-0-15-4-hunt/h07/record-1.md`, audit ok; strongest: ready matrix/drift/fingerprints probes 17+47 PASS + permanent tests 21 passed in workspace copy; runs hunt-20261224T013113-c4cc21, hunt-20261224T013236-fd0ae6)
    - Result: No bugs. Evidence: workspace `hunt/h07/hunt` + `hunt/h07/verify-1`; floor/PG/sharded cells unverified or inapplicable per record axis 8.
    - Verification: Passed. Expected-before-diagnosis: recorded in `.work/evidence/build-v0-0-15-4-hunt/h07/verify-1/record-verify-1.md` before the diagnosis was read. Evidence: all four probes rerun green + independent probe 12 PASS + test_apps 8/8 at hunt/h07/verify-1 (hunt-20261224T015106-98bdf0, hunt-20261224T015250-944fd3); audit ok.
    - Cleanup: Released workspace `hunt/h07`; record + probes kept under `.work/evidence/build-v0-0-15-4-hunt/h07/` for closeout gc; no files changed.

- [x] django_strawberry_framework/auth/mutations.py
    - Status: no-bugs
    - docs/shadow/current/django_strawberry_framework__auth__mutations.stripped.py
    - docs/shadow/current/django_strawberry_framework__auth__mutations.overview.md
    - Prompt:
        - Use django_strawberry_framework/auth/mutations.py as the entry point. Read docs/shadow/current/django_strawberry_framework__auth__mutations.stripped.py and docs/shadow/current/django_strawberry_framework__auth__mutations.overview.md for baseline orientation, then hunt the connected live system and implement every confirmed root-cause fix.
    - Item: h08; baseline HEAD `3543648c65ab73099987c52cc4f68899eeaf44eb`, CYCLE_BASELINE `HEAD` (clean tree)
    - Worker-1 pass 1: No bugs (record `.work/evidence/build-v0-0-15-4-hunt/h08/record-1.md`, audit ok; strongest: probe1 80/80 + probe2 63/63 + probe3 13/13 + auth suites 226 + deadline 35 passed in workspace copy; runs hunt-20261224T013633-c5c490, hunt-20261224T013907-d84eba)
    - Result: No bugs. Evidence: workspace `hunt/h08/hunt` + `hunt/h08/verify-1`; floor/PG/sharded cells unverified or inapplicable per record axis 8.
    - Verification: Passed. Expected-before-diagnosis: recorded in `.work/evidence/build-v0-0-15-4-hunt/h08/verify-1/record-verify-1.md` before the diagnosis was read. Evidence: probes 1-3 rerun byte-identical (80+63+13) + fresh async/PermissionDenied probe4 23/23 at hunt/h08/verify-1 (hunt-20261224T015427-cf64a8, hunt-20261224T015633-12669d); audit ok.
    - Cleanup: Released workspace `hunt/h08`; record + probes kept under `.work/evidence/build-v0-0-15-4-hunt/h08/` for closeout gc; no files changed.

- [x] django_strawberry_framework/auth/queries.py
    - Status: no-bugs
    - docs/shadow/current/django_strawberry_framework__auth__queries.stripped.py
    - docs/shadow/current/django_strawberry_framework__auth__queries.overview.md
    - Prompt:
        - Use django_strawberry_framework/auth/queries.py as the entry point. Read docs/shadow/current/django_strawberry_framework__auth__queries.stripped.py and docs/shadow/current/django_strawberry_framework__auth__queries.overview.md for baseline orientation, then hunt the connected live system and implement every confirmed root-cause fix.
    - Item: h09; baseline HEAD `3543648c65ab73099987c52cc4f68899eeaf44eb`, CYCLE_BASELINE `HEAD` (clean tree)
    - Worker-1 pass 1: No bugs (record `.work/evidence/build-v0-0-15-4-hunt/h09/record-1.md`, audit ok; strongest: probe 46/46 honest rows + CONTROL fails by design + 31 existing nodes passed in workspace copy; runs hunt-20261224T014244-31e750, hunt-20261224T013908-38104f)
    - Result: No bugs. Evidence: workspace `hunt/h09/hunt` + `hunt/h09/verify-1`; PG/sharded unverified (inapplicable by construction per record axis 8), floors unverified.
    - Verification: Passed. Expected-before-diagnosis: recorded in `.work/evidence/build-v0-0-15-4-hunt/h09/verify-1/record-verify-1.md` before the diagnosis was read. Evidence: probe rerun 46/46 + independent probe 6/6 + test_queries 11/11 at hunt/h09/verify-1 (hunt-20261224T021621-53458c, hunt-20261224T021742-4c503b, hunt-20261224T021829-b6f878); audit ok.
    - Cleanup: Released workspace `hunt/h09`; record + probes kept under `.work/evidence/build-v0-0-15-4-hunt/h09/` for closeout gc; no files changed.

- [x] django_strawberry_framework/auth/sessions.py
    - Status: no-bugs
    - docs/shadow/current/django_strawberry_framework__auth__sessions.stripped.py
    - docs/shadow/current/django_strawberry_framework__auth__sessions.overview.md
    - Prompt:
        - Use django_strawberry_framework/auth/sessions.py as the entry point. Read docs/shadow/current/django_strawberry_framework__auth__sessions.stripped.py and docs/shadow/current/django_strawberry_framework__auth__sessions.overview.md for baseline orientation, then hunt the connected live system and implement every confirmed root-cause fix.
    - Item: h10; baseline HEAD `3543648c65ab73099987c52cc4f68899eeaf44eb`, CYCLE_BASELINE `HEAD` (clean tree)
    - Worker-1 pass 1: No bugs (record `.work/evidence/build-v0-0-15-4-hunt/h10/record-1.md`, audit ok; strongest: probe1 86 rows 19 PASS/0 FAIL with controls + test_sessions 29 + live auth 76 passed in workspace copy; runs hunt-20261224T020534-b150e5, hunt-20261224T020624-216c65)
    - Result: No bugs. Evidence: workspace `hunt/h10/hunt` + `hunt/h10/verify-1`; engine-escape robustness family stands as builder TODO-14 documentation work (outside documented engine contract); other-version/PG/sharded cells unverified or inapplicable per record.
    - Verification: Passed. Expected-before-diagnosis: recorded in `.work/evidence/build-v0-0-15-4-hunt/h10/verify-1/record-verify-1.md` before the diagnosis was read. Evidence: probe1/probe2 reruns identical + suite 29 passed + fresh _transport_prologue probe 14/14 at hunt/h10/verify-1 (hunt-20261224T021542-949b47, hunt-20261224T021740-be35e9); audit ok.
    - Cleanup: Released workspace `hunt/h10`; record + probes kept under `.work/evidence/build-v0-0-15-4-hunt/h10/` for closeout gc; no files changed.
    - Iteration: 2026-12-27 the engine-escape row is closed as not a defect: Django imports `SESSION_ENGINE` and builds its store when the handler starts, so an engine outside Django's contract fails there, and one that gets past it fails in the capability check, before any teardown.

- [x] django_strawberry_framework/conf.py
    - Status: no-bugs
    - docs/shadow/current/django_strawberry_framework__conf.stripped.py
    - docs/shadow/current/django_strawberry_framework__conf.overview.md
    - Prompt:
        - Use django_strawberry_framework/conf.py as the entry point. Read docs/shadow/current/django_strawberry_framework__conf.stripped.py and docs/shadow/current/django_strawberry_framework__conf.overview.md for baseline orientation, then hunt the connected live system and implement every confirmed root-cause fix.
    - Item: h11; baseline HEAD `3543648c65ab73099987c52cc4f68899eeaf44eb`, CYCLE_BASELINE `HEAD` (clean tree)
    - Worker-1 pass 1: No bugs (record `.work/evidence/build-v0-0-15-4-hunt/h11/record-1.md`, audit ok; strongest: 132-row probe 121 PASS/0 FAIL + test_conf 39/39 in workspace copy; runs hunt-20261224T014549-598c9f, hunt-20261224T014559-6dd5b4)
    - Result: No bugs. Evidence: workspace `hunt/h11/hunt` + `hunt/h11/verify-1`; floor cell unverified, PG/sharded inapplicable by construction.
    - Verification: Passed. Expected-before-diagnosis: recorded in `.work/evidence/build-v0-0-15-4-hunt/h11/verify-1/record-verify-1.md` before the diagnosis was read. Evidence: 132-row battery rerun 121 PASS + independent probe 19/20 + test_conf 39 passed at hunt/h11/verify-1 (hunt-20261224T021924-b363ed, hunt-20261224T022021-8af59a, hunt-20261224T022035-fb362b); audit ok.
    - Cleanup: Released workspace `hunt/h11`; record + probes kept under `.work/evidence/build-v0-0-15-4-hunt/h11/` for closeout gc; no files changed.

- [x] django_strawberry_framework/connection.py
    - Status: verified
    - docs/shadow/current/django_strawberry_framework__connection.stripped.py
    - docs/shadow/current/django_strawberry_framework__connection.overview.md
    - Prompt:
        - Use django_strawberry_framework/connection.py as the entry point. Read docs/shadow/current/django_strawberry_framework__connection.stripped.py and docs/shadow/current/django_strawberry_framework__connection.overview.md for baseline orientation, then hunt the connected live system and implement every confirmed root-cause fix.
    - Item: h12; baseline HEAD `3543648c65ab73099987c52cc4f68899eeaf44eb`, CYCLE_BASELINE `HEAD` (clean tree)
    - Worker-1 pass 1: no behavioral defect under a citable contract (record `.work/evidence/build-v0-0-15-4-hunt/h12/record-1.md`, audit ok; strongest: root oracle differential 192/192 + nested window==per-parent 108/108 + 83 unit and 456 live tests passed in workspace copy; runs hunt-20261224T015514-9de42b, hunt-20261224T020003-20dc54)
    - Verification: Passed (behavioral record). Expected-before-diagnosis: recorded in `.work/evidence/build-v0-0-15-4-hunt/h12/verify-1/record-verify-1.md` before the diagnosis was read. Evidence: probes rerun exactly (192/192, 108/108, 83 passed) + independent fetched-row probe at hunt/h12/verify-1 (hunt-20261224T022452-08b99f, hunt-20261224T022937-a4d756, hunt-20261224T023056-a4ea26); audit ok 9/9. Independent probe confirms non-window offset last-only/after+last fetch every row (30/30 sync and async) while returning <=last.
    - Blocked: maintainer must rule whether a physical fetch bound is owed for offset last-only pages (`connection.py::_consume_fallback`: bound the fetch, Medium if ruled a defect, or document the limit). No contract row promises/disclaims a fetch bound (GLOSSARY disclaims rows scanned; spec-047 D7/D8 bound returned rows; spec-030 D3 delegates slicing); no fix attempted, no fix copy.
    - Cleanup: Workspace `hunt/h12` retained (blocked keeps copies/evidence under `.work/evidence/build-v0-0-15-4-hunt/h12/`); no files changed.
    - Iteration: 2026-12-25 maintainer ruling received — commit `e0ee3b5ee` on main carries the fix (code, tests, spec text). Item no longer blocked. Sent to one fresh Worker-2 (`hunt/h12/verify-2`) for independent verification as h14 was handled. Item closes on that verdict.
    - Iteration: 2026-12-25 Worker-2 pass 2 ended incomplete before any probe or pytest completed (expectation only, no verdict); workspace `hunt/h12/verify-2` released. Fresh Worker-2 pass 3 (`hunt/h12/verify-3`) dispatched on current source.
    - Result: Fixed Medium (maintainer-ruled fetch-bound defect: non-window offset last-only/after+last fetched every row while returning <=last). Files changed: `django_strawberry_framework/connection.py` in `e0ee3b5ee`; validation: Worker-2 probe 43/43 post-fix bounded, permanent tests 39 passed fixed / 13 failed reverted.
    - Verification: Passed. Expected-before-diagnosis: recorded in `.work/evidence/build-v0-0-15-4-hunt/h12/verify-3/expectation.md` before the `e0ee3b5ee` diff was read (E1–E9). Evidence: post-fix probe 43/43 at `hunt/h12/verify-3` (hunt-20261226T045927-b75778); reverted-copy probe wire-identical pages with unbounded reads (36/36); permanent tests 13F/26P reverted → 39P fixed in the h12 verify copy; neighbours 261 passed; ruff clean; audit ok 4/4; digests at `83a798b34` (`connection.py` `236df1f7c...`). Verdict binds the dispatched 83a tree; shared HEAD moved to `6c14f334f` during verification (optimizer commit touching `connection.py`) — further movement is drift for the final inventory, not a re-verdict on `e0ee3b5ee`.
    - Cleanup: Released workspace `hunt/h12` (verify-3 slot; pass-2 slot released earlier); verify copy removed with its saves; record/probes kept under `.work/evidence/build-v0-0-15-4-hunt/h12/` for closeout gc.

- [x] django_strawberry_framework/consumers.py
    - Status: no-bugs
    - docs/shadow/current/django_strawberry_framework__consumers.stripped.py
    - docs/shadow/current/django_strawberry_framework__consumers.overview.md
    - Prompt:
        - Use django_strawberry_framework/consumers.py as the entry point. Read docs/shadow/current/django_strawberry_framework__consumers.stripped.py and docs/shadow/current/django_strawberry_framework__consumers.overview.md for baseline orientation, then hunt the connected live system and implement every confirmed root-cause fix.
    - Item: h13; baseline HEAD `3543648c65ab73099987c52cc4f68899eeaf44eb`, CYCLE_BASELINE `HEAD` (clean tree)
    - Worker-1 pass 1: No bugs for this target (record `.work/evidence/build-v0-0-15-4-hunt/h13/record-1.md`, audit ok; strongest: probe matrices A/B/C + routers suites 253 + consumers unit 23 in workspace copy (spec-046 D11/16/19); runs hunt-20261224T015120-342fa3, hunt-20261224T015103-fa0f8a). The h14-owned sensitive masking lead is routed abstractly in the record (owner h14, already blocked).
    - Result: No bugs. Evidence: workspace `hunt/h13/hunt` + `hunt/h13/verify-1`; floor/PG/sharded cells unverified or inapplicable per record axis 8.
    - Verification: Passed. Expected-before-diagnosis: recorded in `.work/evidence/build-v0-0-15-4-hunt/h13/verify-1/record-verify-1.md` before the diagnosis was read. Evidence: probes A/B/C rerun bit-identical + fresh lease-race probe + suites 23/23, 253/253 at hunt/h13/verify-1 (hunt-20261224T020320-0b4397, hunt-20261224T020442-c210be); audit ok.
    - Cleanup: Released workspace `hunt/h13`; record + probes kept under `.work/evidence/build-v0-0-15-4-hunt/h13/` for closeout gc; no files changed.

- [x] django_strawberry_framework/error_policy.py
    - Status: verified
    - docs/shadow/current/django_strawberry_framework__error_policy.stripped.py
    - docs/shadow/current/django_strawberry_framework__error_policy.overview.md
    - Prompt:
        - Use django_strawberry_framework/error_policy.py as the entry point. Read docs/shadow/current/django_strawberry_framework__error_policy.stripped.py and docs/shadow/current/django_strawberry_framework__error_policy.overview.md for baseline orientation, then hunt the connected live system and implement every confirmed root-cause fix.
    - Item: h14; baseline HEAD `3543648c65ab73099987c52cc4f68899eeaf44eb`, CYCLE_BASELINE `HEAD` (clean tree)
    - Worker-1 pass 1: Blocked, sensitive (record `.work/evidence/build-v0-0-15-4-hunt/h14/record-1.md`, audit ok 6/6; target proper clean: probe_unit 46/46 + policy suites 132/132 in workspace copy)
    - Blocked: HUNT "Sensitive findings" — a client-reachable masking defect is revalidated on current source (abstractly: variable-supplied scalar refusals reach the client unmasked under DEBUG=False while literal/resolver paths mask; evidence scratch-only in the h14 evidence dir, no tracked reproducer, no fix). The maintainer decides the SECURITY.md path, disclosure, and the contract ruling (conflicting rows named in the record). No Worker-2 pass this hunt, per the prior hunt precedent for this item.
    - Cleanup: Workspace `hunt/h14` retained (blocked keeps copies/evidence); scratch in `.work/evidence/build-v0-0-15-4-hunt/h14/`; no files changed.
    - Iteration: 2026-12-24 maintainer ruling received — a scalar's plain exception is masked whether its value arrives by variable or by literal, and a scalar that raises `GraphQLError` keeps its message on both routes. The item is no longer sensitive. Commit `65b4a125` on main carries the code, tests and spec text (`extensions/error_policy.py`, `scalars.py`); sent to one fresh Worker-2 as `hunt/h14/verify-1` for independent verification. Item closes on that verdict.
    - Owned changes: `django_strawberry_framework/extensions/error_policy.py`, `django_strawberry_framework/scalars.py` (+ tests/spec/docs in `65b4a125`); item h14 (landing commit `65b4a125`, landed by maintainer before this resumption; Worker-2 verdict pending).
    - Result: Fixed (maintainer-ruled scalar-masking defect; severity not graded under the sensitive path). Files changed: `extensions/error_policy.py`, `scalars.py` in `65b4a125`; validation: Worker-2 targeted nodes 57 passed with fix, 50 failed / 7 passed with production hunks reverted in the verify copy.
    - Verification: Passed. Expected-before-diagnosis: recorded in `.work/evidence/build-v0-0-15-4-hunt/h14/verify-1/expectation.md` before the commit diff was read. Evidence: independent probe 25 PASS / 0 FAIL + targeted 57/57 at `hunt/h14/verify-1` (hunt-20261224T034108-be055f, hunt-20261224T040857-d3eac6); revert/restore in `fix-h14-error-verify` 50F/7P → 57P; audit ok 3/3; ruff clean.
    - Cleanup: Released workspace `hunt/h14` (both DSF_WS_ROOT keys); verify copy `fix-h14-error-verify` removed; record/probes kept under `.work/evidence/build-v0-0-15-4-hunt/h14/` for closeout gc.

- [x] django_strawberry_framework/exceptions.py
    - Status: no-bugs
    - docs/shadow/current/django_strawberry_framework__exceptions.stripped.py
    - docs/shadow/current/django_strawberry_framework__exceptions.overview.md
    - Prompt:
        - Use django_strawberry_framework/exceptions.py as the entry point. Read docs/shadow/current/django_strawberry_framework__exceptions.stripped.py and docs/shadow/current/django_strawberry_framework__exceptions.overview.md for baseline orientation, then hunt the connected live system and implement every confirmed root-cause fix.
    - Item: h15; baseline HEAD `3543648c65ab73099987c52cc4f68899eeaf44eb`, CYCLE_BASELINE `HEAD` (clean tree)
    - Worker-1 pass 1: No bugs for this target (record `.work/evidence/build-v0-0-15-4-hunt/h15/record-1.md`, audit ok; strongest: probe1 182 rows + probe2 UNSET 7 + test_exceptions 11 passed in workspace copy; runs hunt-20261224T015915-9fb39a, hunt-20261224T020053-b42e7a). The h14-owned sensitive masking lead is routed abstractly in the record (owner h14, already blocked).
    - Result: No bugs. Evidence: workspace `hunt/h15/hunt` + `hunt/h15/verify-1`; floor/PG/sharded cells unverified or inapplicable per record axis 8.
    - Verification: Passed. Expected-before-diagnosis: recorded in `.work/evidence/build-v0-0-15-4-hunt/h15/verify-1/record-verify-1.md` before the diagnosis was read. Evidence: probe1 182/0/21, probe2 7/0, fresh probe3 11/0/8, tests 11/11 at hunt/h15/verify-1 (hunt-20261224T020335-bbede2, hunt-20261224T020448-79d8f4); audit ok; h14 lead not judged.
    - Cleanup: Released workspace `hunt/h15`; record + probes kept under `.work/evidence/build-v0-0-15-4-hunt/h15/` for closeout gc; no files changed.

- [x] django_strawberry_framework/extensions/debug.py
    - Status: no-bugs
    - docs/shadow/current/django_strawberry_framework__extensions__debug.stripped.py
    - docs/shadow/current/django_strawberry_framework__extensions__debug.overview.md
    - Prompt:
        - Use django_strawberry_framework/extensions/debug.py as the entry point. Read docs/shadow/current/django_strawberry_framework__extensions__debug.stripped.py and docs/shadow/current/django_strawberry_framework__extensions__debug.overview.md for baseline orientation, then hunt the connected live system and implement every confirmed root-cause fix.
    - Item: h16; baseline HEAD `3543648c65ab73099987c52cc4f68899eeaf44eb`, CYCLE_BASELINE `HEAD` (clean tree)
    - Worker-1 pass 1: No bugs for this target (record `.work/evidence/build-v0-0-15-4-hunt/h16/record-1.md`, audit ok; strongest: probe1 18/18 + probe2 30/30 + suites 101 passed in workspace copy; fail-closed gate + prior cursor fix revalidated; runs hunt-20261224T015740-378449, hunt-20261224T015840-4d4e11). The h14-owned sensitive masking lead is routed abstractly in the record (owner h14, already blocked).
    - Result: No bugs. Evidence: workspace `hunt/h16/hunt` + `hunt/h16/verify-1`; floor/PG/sharded cells unverified or inapplicable per record axis 8.
    - Verification: Passed. Expected-before-diagnosis: recorded in `.work/evidence/build-v0-0-15-4-hunt/h16/verify-1/record-verify-1.md` before the diagnosis was read. Evidence: probes rerun 18/18, 30/30 + independent 16/16 + suites 101/101 at hunt/h16/verify-1 (hunt-20261224T020703-4d5c1c, hunt-20261224T020910-2a9bc8); audit ok; h14 lead not judged.
    - Cleanup: Released workspace `hunt/h16`; record + probes kept under `.work/evidence/build-v0-0-15-4-hunt/h16/` for closeout gc; no files changed.

- [x] django_strawberry_framework/extensions/error_policy.py
    - Status: no-bugs
    - docs/shadow/current/django_strawberry_framework__extensions__error_policy.stripped.py
    - docs/shadow/current/django_strawberry_framework__extensions__error_policy.overview.md
    - Prompt:
        - Use django_strawberry_framework/extensions/error_policy.py as the entry point. Read docs/shadow/current/django_strawberry_framework__extensions__error_policy.stripped.py and docs/shadow/current/django_strawberry_framework__extensions__error_policy.overview.md for baseline orientation, then hunt the connected live system and implement every confirmed root-cause fix.
    - Item: h17; target digest moved by `65b4a125` after pass 1 (stale)
    - Worker-1 pass 1 (unchecked): No bugs, h14 masking lead routed abstractly (record `.work/evidence/build-v0-0-15-4-hunt/h17/record-1.md`, audit ok from records root). Superseded as evidence by `65b4a125`; h14 lead settled by the maintainer ruling + verified fix.
    - Iteration: 2026-12-24 fresh Worker-1 revalidation dispatched on current source (`be84955d`) — full hunt, `record-2.md`; fix copy `fix-h17-error` only if a defect confirms.
    - Worker-1 pass 2: No bugs on current source (record `.work/evidence/build-v0-0-15-4-hunt/h17/record-2.md`, audit ok 5/5 by Worker-0; scalar routes + seams + helpers + matrix probes, oracle 60 passed; `65b4a125` ruling holds on every route). Fresh Worker-2 pass 1 (`hunt/h17/verify-1`) dispatched.
    - Result: No bugs. Evidence: workspace `hunt/h17/hunt` (pass 2, current source) + `hunt/h17/verify-1`; PG/sharded inapplicable by construction, floors unverified per records.
    - Verification: Passed. Expected-before-diagnosis: recorded in `.work/evidence/build-v0-0-15-4-hunt/h17/verify-1/expectation.md` before `record-2.md` was read. Evidence: pass-2 probes replayed identical + independent probe incl. proper cancellation repair + targeted tests 60/60 at `hunt/h17/verify-1` (hunt-20261224T045829-b93e01, hunt-20261224T045940-2d42f3, hunt-20261224T050001-8e1ba2); audit ok 7/7; target digest unchanged through closeout.
    - Cleanup: Released workspace `hunt/h17` (both DSF_WS_ROOT keys); records/probes kept under `.work/evidence/build-v0-0-15-4-hunt/h17/` for closeout gc; no files changed.

- [x] django_strawberry_framework/extensions/operation_state.py
    - Status: verified
    - docs/shadow/current/django_strawberry_framework__extensions__operation_state.stripped.py
    - docs/shadow/current/django_strawberry_framework__extensions__operation_state.overview.md
    - Prompt:
        - Use django_strawberry_framework/extensions/operation_state.py as the entry point. Read docs/shadow/current/django_strawberry_framework__extensions__operation_state.stripped.py and docs/shadow/current/django_strawberry_framework__extensions__operation_state.overview.md for baseline orientation, then hunt the connected live system and implement every confirmed root-cause fix.
    - Item: h18; leftover unsaved diff in `fix-h18-operation` treated as unverified lead
    - Iteration: 2026-12-24 fresh Worker-1 dispatched (record-less item): confirm defect itself on current source, own before-evidence, keep/change/remove the leftover diff on that evidence; record as `record-1.md` in the h18 evidence dir.
    - Worker-1 pass 1: Fixed Low — copied context answered with a later plain-schema operation's state after the runner ended (record `.work/evidence/build-v0-0-15-4-hunt/h18/record-1.md`, audit ok 3/3; leftover diff kept byte-identical after independent confirmation; gate PASS, pin `refs/work/fix-h18-operation/save-1`). Fresh Worker-2 pass 1 (`hunt/h18/verify-1`, verify copy `fix-h18-operation-verify`) dispatched on the pin.
    - Result: Fixed Low. A copied binding outliving its runner read another operation's state (wrong-operation state/policy reads in the child; narrow dual-schema+copy sequence, server-side actor). Files changed: `django_strawberry_framework/extensions/operation_state.py`, `tests/extensions/test_operation_state.py`; landing commit `ce7e36f3`; validation: gate PASS, new tests 2 passed (1 failed with production reverted).
    - Verification: Passed. Expected-before-diagnosis: recorded in `.work/evidence/build-v0-0-15-4-hunt/h18/verify-1/expectation.md` (C1–C8) before the diagnosis was read. Evidence: pre-fix replay BUG with controls, fixed replay OK, production-revert 1F/1P → restore 2P, neighbors 16 passed, attacks A1–A7 hold at `hunt/h18/verify-1` (hunt-20261224T062748-74c3eb); audit ok; ruff clean; target digest unchanged baseline→current.
    - Cleanup: Released workspace `hunt/h18` (both DSF_WS_ROOT keys); copies `fix-h18-operation` + `fix-h18-operation-verify` removed after landing `ce7e36f3`; record/probes kept under `.work/evidence/build-v0-0-15-4-hunt/h18/` for closeout gc.

- [x] django_strawberry_framework/extensions/resource_policy.py
    - Status: verified
    - docs/shadow/current/django_strawberry_framework__extensions__resource_policy.stripped.py
    - docs/shadow/current/django_strawberry_framework__extensions__resource_policy.overview.md
    - Prompt:
        - Use django_strawberry_framework/extensions/resource_policy.py as the entry point. Read docs/shadow/current/django_strawberry_framework__extensions__resource_policy.stripped.py and docs/shadow/current/django_strawberry_framework__extensions__resource_policy.overview.md for baseline orientation, then hunt the connected live system and implement every confirmed root-cause fix.
    - Item: h19; fix copy `fix-h19-resource` (pass 1, ungated/unsaved at stop)
    - Worker-1 pass 1 (resumed run, unchecked): Fixed Low — armed budget survives later-hook setup failure (record `.work/evidence/build-v0-0-15-4-hunt/h19/record-1.md`, audit ok in records root 4/4+; gate+save PENDING). Mechanical check by resumed Worker-0: audit passes from records-copy cwd; digests unaffected by drift to `be84955d`.
    - Iteration: 2026-12-24 fresh Worker-1 pass 2 dispatched to revalidate + gate + save `fix-h19-resource`; Worker-2 follows on the pin.
    - Worker-1 pass 2: gate PASS 26/26 after one test-file-only fix (`@override` + raising helper in the new live tests; no production change); save pin `refs/work/fix-h19-resource/save-1`; new live nodes 3 passed, neighbourhood 299 passed (record Gate completion section). Fresh Worker-2 pass 1 (`hunt/h19/verify-1`, verify copy `fix-h19-resource-verify`) dispatched on the pin.
    - Result: Fixed Low. An armed resource budget survived a later hook's setup failure (availability/bound-integrity on reused threads/tasks; no disclosure). Files changed: `django_strawberry_framework/resource_policy.py`, `django_strawberry_framework/extensions/resource_policy.py`, `docs/SPECS/spec-047-resource_policy-0_0_14.md`, `examples/fakeshop/test_query/test_resource_policy_api.py`; landing commit `651cfbc6`; validation: gate 26/26, live nodes 3 passed, neighbourhood 299 passed.
    - Verification: Passed. Expected-before-diagnosis: recorded in `.work/evidence/build-v0-0-15-4-hunt/h19/verify-1/expectation.md` from spec-047 Decision 2 before the diagnosis was read. Evidence: pre-fix leak replayed (A2 `777`, A3 `888`, B1 `999`→gc `111`); fixed copy 304 passed targeted, production-revert 3 failed → restored 3 passed, at `hunt/h19/verify-1` (hunt-20261224T044404-38903c); audit ok; ruff clean. Plain-schema suspended-entry leak persists as documented limit (spec-047 Decision 2), not re-graded.
    - Cleanup: Released workspace `hunt/h19` (both DSF_WS_ROOT keys); copies `fix-h19-resource` + `fix-h19-resource-verify` removed after landing `651cfbc6`; record/probes kept under `.work/evidence/build-v0-0-15-4-hunt/h19/` for closeout gc.

- [x] django_strawberry_framework/filters/base.py
    - Status: verified
    - docs/shadow/current/django_strawberry_framework__filters__base.stripped.py
    - docs/shadow/current/django_strawberry_framework__filters__base.overview.md
    - Prompt:
        - Use django_strawberry_framework/filters/base.py as the entry point. Read docs/shadow/current/django_strawberry_framework__filters__base.stripped.py and docs/shadow/current/django_strawberry_framework__filters__base.overview.md for baseline orientation, then hunt the connected live system and implement every confirmed root-cause fix.
    - Item: h20 (record-less; no leftover copy)
    - Iteration: 2026-12-24 fresh Worker-1 dispatched; fix copy `fix-h20-base` only if a defect confirms.
    - Worker-1 pass 1: Fixed Low — bare `RelatedFilter(None)` placeholder without `queryset=` crashed form builds with a raw upstream `TypeError` (record `.work/evidence/build-v0-0-15-4-hunt/h20/record-1.md`, audit ok 6/6; fix + 2 package nodes + new live file; pin `refs/work/fix-h20-base/save-1`; gate terminated unverified under pressure).
    - Iteration: 2026-12-24 fresh Worker-1 pass 2 dispatched for gate completion only; Worker-2 follows on the gated pin.
    - Worker-1 pass 2: gate PASS 26/26 after regenerating the two generated listings for the new live test file (no code change); pin `refs/work/fix-h20-base/save-2` (5 files); focused proof 5 passed. Fresh Worker-2 pass 1 (`hunt/h20/verify-1`, verify copy `fix-h20-base-verify`) dispatched on the pin.
    - Result: Fixed Low. A bare `RelatedFilter(None)` placeholder without `queryset=` crashed every form build with a raw upstream `TypeError` (client-reachable 500 on filtered queries; fail-closed, availability only). Files changed: `django_strawberry_framework/filters/base.py`, `tests/filters/test_base.py`, `examples/fakeshop/test_query/test_placeholder_related_filter_api.py` (new), `examples/fakeshop/apps/kanban/constants.py`, `docs/TREE.md` (generated listings); landing commit `4360d8c6`; validation: gate 26/26, permanent 5 passed (3 failed raw-TypeError with production reverted).
    - Verification: Passed. Expected-before-diagnosis: recorded in `.work/evidence/build-v0-0-15-4-hunt/h20/verify-1/expectation.md` before the diagnosis was read. Evidence: pre-fix workspace replay raw `TypeError` raw-form + pipeline with controls clean (hunt-20261224T083234-2c5153); verify copy exact `ConfigurationError` + identical publish keys, attacks B1–B6 hold, revert 3F/2P → restore 5P, neighbourhood 10 passed; audit ok; ruff clean.
    - Cleanup: Released workspace `hunt/h20` (both DSF_WS_ROOT keys); copies `fix-h20-base` + `fix-h20-base-verify` removed after landing `4360d8c6`; record/probes kept under `.work/evidence/build-v0-0-15-4-hunt/h20/` for closeout gc.

- [x] django_strawberry_framework/filters/factories.py
    - Status: verified
    - docs/shadow/current/django_strawberry_framework__filters__factories.stripped.py
    - docs/shadow/current/django_strawberry_framework__filters__factories.overview.md
    - Prompt:
        - Use django_strawberry_framework/filters/factories.py as the entry point. Read docs/shadow/current/django_strawberry_framework__filters__factories.stripped.py and docs/shadow/current/django_strawberry_framework__filters__factories.overview.md for baseline orientation, then hunt the connected live system and implement every confirmed root-cause fix.
    - Item: h21
    - Worker-1 pass 1 (unchecked): Blocked (sensitive, abstract); `filters/factories.py` proper clean, no defect confirmed in the factory itself (record `.work/evidence/build-v0-0-15-4-hunt/h21/record-1.md`, audit ok from records root). Mechanical check by resumed Worker-0: passes; target digest unaffected by drift.
    - Iteration: 2026-12-24 fresh Worker-2 pass 1 (`hunt/h21/verify-1`) dispatched to verify the blocked disposition independently (scratch-only evidence).
    - Verification: Passed (blocked disposition). Expected-before-diagnosis: recorded in `.work/evidence/build-v0-0-15-4-hunt/h21/verify-1/expectation.md` before the diagnosis was read. Evidence: independent replay reproduced the outcome on both set families, boundary attacks pinned it to the documented path, targeted tests 18/18 at `hunt/h21/verify-1` (hunt-20261224T045420-609d5b, hunt-20261224T045521-3c47ad); audit ok; digests unchanged.
    - Blocked: HUNT "Sensitive findings" — a confirmed defect on the documented rerun path is revalidated on current source (evidence scratch-only in the h21 evidence dir, no tracked reproducer, no fix). The maintainer must choose the rerun semantics for the affected state (preserve, rebuild, or require clear-and-rebuild) and rule on the SECURITY.md disclosure path.
    - Cleanup: Workspaces `hunt/h21` retained (blocked keeps copies/evidence under `.work/evidence/build-v0-0-15-4-hunt/h21/`); no files changed.
    - Iteration: 2026-12-25 maintainer ruling received — commit `26627ff96` on main carries the fix (code, tests, spec text). Item no longer blocked or sensitive. Sent to one fresh Worker-2 (`hunt/h21/verify-2`) for independent verification as h14 was handled. Item closes on that verdict.
    - Result: Fixed (maintainer-ruled rerun defect; severity not graded under the sensitive path). Files changed: `django_strawberry_framework/types/finalizer.py` in `26627ff96` (factory proper unchanged, correctly); validation: Worker-2 post-fix probe 57/57, permanent tests 43/43, live nodes 9/9.
    - Verification: Passed. Expected-before-diagnosis: recorded in `.work/evidence/build-v0-0-15-4-hunt/h21/verify-2/expectation.md` (2026-12-26T04:48:26Z, from C1–C6 + ruling subject, before the diff/diagnosis) before the diagnosis was read. Evidence: post-fix probe 57/57 at `hunt/h21/verify-2` (hunt-20261226T045022-820b46); production hunk reverted in verify copy `fix-h21-factories-verify` → probe 40 pass/17 fail (S2R+S5R bound/mat/specs/cache, both families) and permanent tests 42 passed/1 failed (oracle at new `set_bound_definition` asserts), restored byte-identical; post-fix finalizer tests 43/43, factories 17/17, live `test_query` nodes 9/9; ruff format+check clean; audit ok 2/2; digests at `83a798b34`.
    - Cleanup: Released workspace `hunt/h21` (both DSF_WS_ROOT keys); verify copy `fix-h21-factories-verify` removed with its saves; record/probes kept under `.work/evidence/build-v0-0-15-4-hunt/h21/` for closeout gc.

- [x] django_strawberry_framework/filters/finalizer.py
    - Status: verified
    - docs/shadow/current/django_strawberry_framework__filters__finalizer.stripped.py
    - docs/shadow/current/django_strawberry_framework__filters__finalizer.overview.md
    - Prompt:
        - Use django_strawberry_framework/filters/finalizer.py as the entry point. Read docs/shadow/current/django_strawberry_framework__filters__finalizer.stripped.py and docs/shadow/current/django_strawberry_framework__filters__finalizer.overview.md for baseline orientation, then hunt the connected live system and implement every confirmed root-cause fix.
    - Item: h22; leftover unsaved diff in `fix-h22-finalizer` treated as unverified lead (h21 owns the rerun-semantics blocked defect in the connected path)
    - Iteration: 2026-12-24 fresh Worker-1 dispatched (record-less item): confirm defect itself on current source, own before-evidence, keep/change/remove the leftover diff on that evidence; record as `record-1.md` in the h22 evidence dir.
    - Worker-1 pass 1: Fixed Low — subpass-2.5 registered-target audit asked declared reach instead of served reach (over- and under-refusal); leftover diff kept and extended (walked-leaf hop check), h21 ruled non-overlapping (record `.work/evidence/build-v0-0-15-4-hunt/h22/record-1.md`, audit ok 7/7; gate PASS 26/26, pin `refs/work/fix-h22-finalizer/save-1`). Fresh Worker-2 pass 1 (`hunt/h22/verify-1`, verify copy `fix-h22-finalizer-verify`) dispatched on the pin.
    - Result: Fixed Low. The registration audit refused unserved branches and admitted served unregistered heads (finalize-time over/under-refusal; no wrong rows served). Files changed: `django_strawberry_framework/filters/finalizer.py`, `django_strawberry_framework/filters/inputs.py`, `docs/SPECS/spec-027-filters-0_0_8.md`, `tests/filters/test_finalizer.py`; landing commit `1261d18e`; validation: gate 26/26, targeted 15 passed (8F/3P with production reverted).
    - Verification: Passed. Expected-before-diagnosis: recorded in `.work/evidence/build-v0-0-15-4-hunt/h22/verify-1/expectation.md` (served-reach rows) before the diagnosis was read. Evidence: pre-fix replay HIDE over-refusal (hunt-20261224T084100-659f2b); verify copy fixed 15 passed, revert 8F/3P, neighbors 21 passed, attack probe all rows as expected incl. fail→repair→retry (h21 behavior unchanged); audit ok 1/1; ruff clean; digests identical baseline→current.
    - Cleanup: Released workspace `hunt/h22` (both DSF_WS_ROOT keys); copies `fix-h22-finalizer` + `fix-h22-finalizer-verify` removed after landing `1261d18e`; record/probes kept under `.work/evidence/build-v0-0-15-4-hunt/h22/` for closeout gc.

- [x] django_strawberry_framework/filters/form_binding.py
    - Status: verified
    - docs/shadow/current/django_strawberry_framework__filters__form_binding.stripped.py
    - docs/shadow/current/django_strawberry_framework__filters__form_binding.overview.md
    - Prompt:
        - Use django_strawberry_framework/filters/form_binding.py as the entry point. Read docs/shadow/current/django_strawberry_framework__filters__form_binding.stripped.py and docs/shadow/current/django_strawberry_framework__filters__form_binding.overview.md for baseline orientation, then hunt the connected live system and implement every confirmed root-cause fix.
    - Item: h23
    - Worker-1 pass 1 (unchecked): Blocked (sensitive, abstract); landed reuse fix holds, two raw-construction defects remain per record (`.work/evidence/build-v0-0-15-4-hunt/h23/record-1.md`, audit ok from records root). Mechanical check by resumed Worker-0: passes.
    - Iteration: 2026-12-24 fresh Worker-2 pass 1 (`hunt/h23/verify-1`) dispatched to verify the blocked disposition independently (scratch-only evidence).
    - Verification: Passed (blocked disposition). Expected-before-diagnosis: recorded in `.work/evidence/build-v0-0-15-4-hunt/h23/verify-1/expectation.md` before the diagnosis was read. Evidence: verbatim replays identical to Worker-1 + independent variants scoping the two defects, controls 8 passed, at `hunt/h23/verify-1` (hunt-20261224T045927-703a07, hunt-20261224T050318-a3f569, hunt-20261224T050329-29a3fc); audit binds 7/7; source digests identical baseline→current.
    - Blocked: HUNT "Sensitive findings" — two raw-path defects are revalidated on current source under citable rows (evidence scratch-only in the h23 evidence dir, no tracked reproducer, no fix). The maintainer must decide the joined remedy and the SECURITY.md grading/disclosure path.
    - Cleanup: Workspaces `hunt/h23` retained (blocked keeps copies/evidence under `.work/evidence/build-v0-0-15-4-hunt/h23/`); no files changed.
    - Iteration: 2026-12-25 maintainer ruling received — commit `b3c8dc624` on main carries the fix (code, tests). Item no longer blocked or sensitive. Sent to one fresh Worker-2 (`hunt/h23/verify-2`) for independent verification as h14 was handled. Item closes on that verdict.
    - Result: Fixed (maintainer-ruled raw-construction defects; severity not graded under the sensitive path). Files changed: `django_strawberry_framework/filters/form_binding.py`, `django_strawberry_framework/filters/sets.py` in `b3c8dc624`; validation: Worker-2 fixed 81 passed / reverted 8 failed (`RecursionError`).
    - Verification: Passed. Expected-before-diagnosis: recorded in `.work/evidence/build-v0-0-15-4-hunt/h23/verify-2/expectation.md` before the ruling diff was read. Evidence: workspace post-fix probe `hunt-20261226T045935-0fad76` (27 rows) identical in verify copy `fix-h23-form-verify` at current main `ef18e0909`; construction-clean rows scoped (hidden=missing refused, open/staff matched, repeated identical) and `RecursionError` when the reset-binding hunks are reverted in the copy only (12 probe rows + permanent test 8 failed reverted / 81 passed fixed incl. neighbours and reuse oracles, heavy `-n0 --no-cov -p no:randomly`); keys added after the first clean starts remain the documented GLOSSARY limit (valid-no-rows, no hidden row); ruff format/check clean on touched paths; digests identical records tree -> current main; save pin `ef18e0909ba64ceec0db1360c389403b3ca1fa1e` (nothing to save, restored clean). Audit ok 3/3.
    - Cleanup: Released workspace `hunt/h23`; verify copy `fix-h23-form-verify` removed with its saves; record/probes kept under `.work/evidence/build-v0-0-15-4-hunt/h23/` for closeout gc.

- [x] django_strawberry_framework/filters/inputs.py
    - Status: no-bugs
    - docs/shadow/current/django_strawberry_framework__filters__inputs.stripped.py
    - docs/shadow/current/django_strawberry_framework__filters__inputs.overview.md
    - Prompt:
        - Use django_strawberry_framework/filters/inputs.py as the entry point. Read docs/shadow/current/django_strawberry_framework__filters__inputs.stripped.py and docs/shadow/current/django_strawberry_framework__filters__inputs.overview.md for baseline orientation, then hunt the connected live system and implement every confirmed root-cause fix.
    - Item: h24
    - Worker-1 pass 1 (unchecked): No defect confirmed, no fix copy (record `.work/evidence/build-v0-0-15-4-hunt/h24/record-1.md`, audit ok from records root). Mechanical check by resumed Worker-0: passes.
    - Iteration: 2026-12-24 fresh Worker-2 pass 1 (`hunt/h24/verify-1`) dispatched.
    - Result: No bugs. Evidence: workspace `hunt/h24/hunt` + `hunt/h24/verify-1`; floor/PG/sharded cells unverified or inapplicable per records.
    - Verification: Passed. Expected-before-diagnosis: recorded in `.work/evidence/build-v0-0-15-4-hunt/h24/verify-1/expectation.md` (rows R1–R8) before the diagnosis was read. Evidence: five probes replayed verbatim with identical counts + independent probe 37/37 + targeted tests 105 passed at `hunt/h24/verify-1`; audit ok 7/7; digests byte-identical baseline→current.
    - Cleanup: Released workspace `hunt/h24` (both DSF_WS_ROOT keys); record/probes kept under `.work/evidence/build-v0-0-15-4-hunt/h24/` for closeout gc; no files changed.

- [x] django_strawberry_framework/filters/sets.py
    - Status: verified
    - docs/shadow/current/django_strawberry_framework__filters__sets.stripped.py
    - docs/shadow/current/django_strawberry_framework__filters__sets.overview.md
    - Prompt:
        - Use django_strawberry_framework/filters/sets.py as the entry point. Read docs/shadow/current/django_strawberry_framework__filters__sets.stripped.py and docs/shadow/current/django_strawberry_framework__filters__sets.overview.md for baseline orientation, then hunt the connected live system and implement every confirmed root-cause fix.
    - Item: h25
    - Worker-1 pass 1 (unchecked): Blocked (sensitive) — gate/derivation-order contract conflict; target proper otherwise clean (record `.work/evidence/build-v0-0-15-4-hunt/h25/record-1.md`, audit ok from shared root). Mechanical check by resumed Worker-0: passes.
    - Iteration: 2026-12-24 fresh Worker-2 pass 1 (`hunt/h25/verify-1`) dispatched to verify the blocked disposition independently (scratch-only evidence).
    - Verification: Passed (blocked disposition). Expected-before-diagnosis: recorded in `.work/evidence/build-v0-0-15-4-hunt/h25/verify-1/expectation.md` before the diagnosis was read. Evidence: replays matched Worker-1 exactly + feasible-shape attack on real fakeshop sets reproduced the oracle + pinned ordering tests 60/60 at `hunt/h25/verify-1` (hunt-20261224T050915-d7ad64, hunt-20261224T051028-c43780); audit ok 5/5; production digest unchanged baseline→current.
    - Blocked: HUNT "Sensitive findings" — the gate/derivation ordering conflict is confirmed on current source (evidence scratch-only in the h25 evidence dir, no tracked reproducer, no fix). The maintainer must rule whether per-field gates run before nested-branch derivation/validation and decide disclosure; a fix rewrites spec-027 Decision 8 and its pinned ordering tests.
    - Cleanup: Workspaces `hunt/h25` retained (blocked keeps copies/evidence under `.work/evidence/build-v0-0-15-4-hunt/h25/`); no files changed.
    - Iteration: 2026-12-25 maintainer ruling received — commit `1cdf3ab5d` on main carries the fix (code, tests, spec text); `filters/sets.py` also moved by `7a423e0cb` after it, so verification is on current main. Item no longer blocked or sensitive. Sent to one fresh Worker-2 (`hunt/h25/verify-2`) for independent verification as h14 was handled. Item closes on that verdict.
    - Result: Fixed (maintainer-ruled gate/derivation ordering defect; severity not graded under the sensitive path). Files changed: `django_strawberry_framework/filters/sets.py` in `1cdf3ab5d`; validation: Worker-2 probe 36/36 post-fix, permanent tests 65 passed / 14 failed reverted.
    - Verification: Passed. Expected-before-diagnosis: recorded in `.work/evidence/build-v0-0-15-4-hunt/h25/verify-2/expectation.md` before the diff/diagnosis was read (uniform denial for gate-denied callers whatever a nested branch holds; permitted callers keep branch validation; revert restores the oracle). Evidence: workspace probe 36/36 (`hunt-20261226T052128-443a82`) + misdeclared-refusal probe (`hunt-20261226T052601-9aa74d`) at `hunt/h25/verify-2` on main `6c14f334f`; permanent tests 65 passed post-fix / 14 failed+48 passed reverted / 65 passed post-restore in verify copy `fix-h25-sets-verify` (save: clean at start commit `6c14f334f`); ruff format/check clean on touched paths. Audit ok 6/6.
    - Cleanup: Released workspace `hunt/h25`; verify copy `fix-h25-sets-verify` removed with its saves; record/probes kept under `.work/evidence/build-v0-0-15-4-hunt/h25/` for closeout gc.

- [x] django_strawberry_framework/forms/converter.py
    - Status: no-bugs
    - docs/shadow/current/django_strawberry_framework__forms__converter.stripped.py
    - docs/shadow/current/django_strawberry_framework__forms__converter.overview.md
    - Prompt:
        - Use django_strawberry_framework/forms/converter.py as the entry point. Read docs/shadow/current/django_strawberry_framework__forms__converter.stripped.py and docs/shadow/current/django_strawberry_framework__forms__converter.overview.md for baseline orientation, then hunt the connected live system and implement every confirmed root-cause fix.
    - Item: h26
    - Worker-1 pass 1 (unchecked): No bugs, no fix copy (`fix-h26-converter` unused) (record `.work/evidence/build-v0-0-15-4-hunt/h26/record-1.md`, audit ok from records root). Mechanical check by resumed Worker-0: passes.
    - Iteration: 2026-12-24 fresh Worker-2 pass 1 (`hunt/h26/verify-1`) dispatched.
    - Result: No bugs. Evidence: workspace `hunt/h26/hunt` + `hunt/h26/verify-1`; PG/floor cells unverified per records.
    - Verification: Passed. Expected-before-diagnosis: recorded in `.work/evidence/build-v0-0-15-4-hunt/h26/verify-1/expectation.md` (Rows 1-5) before the diagnosis was read. Evidence: probe1 replay 108 rows + probe2 replay + positive control fails as designed + independent probe3 31 rows + converter suites 102 passed + 2 live nodes 4 passed at `hunt/h26/verify-1` (hunt-20261224T051144-554a5c, hunt-20261224T051222-7fcc94); audit ok 6/6; depended-on code digests byte-identical baseline→current.
    - Cleanup: Released workspace `hunt/h26` (both DSF_WS_ROOT keys); record/probes kept under `.work/evidence/build-v0-0-15-4-hunt/h26/` for closeout gc; no files changed.
    - Iteration: 2026-12-25 stale — target `forms/converter.py` digest moved after verification by `9646aceb0`; fresh Worker-2 re-verification queued (`hunt/h26/verify-2`) before the final gate.
    - Iteration: 2026-12-25 stale re-verification passed on current source (fresh Worker-2, `hunt/h26/verify-2`); no-bugs verdict stands, no defect confirmed in the `9646aceb0` delta.
    - Verification: Passed. Expected-before-diagnosis: `verify-2/expectation.md` Rows 1-5 + Row 6 (NullBoolean converter removal / published-schema invariance) + Row 7 (update-path quoting, both directions) recorded before any probe ran on current source. Evidence: rebuilt probe1 hunt-20261226T063704-ac752a (106 rows, exit 0), delta probe2 hunt-20261226T063732-946210 (33 rows, per-leg controls, exit 0), positive control hunt-20261226T063744-229b88 (exit 1 as designed), converter suites hunt-20261226T063753-7f9fdd (102 passed, 1 skipped), inputs NullBoolean nodes hunt-20261226T063808-e37b06 (4 passed), live quoting nodes hunt-20261226T063821-aac624 (43 passed, omitted-never-quoted + sent-quoted), live NullBoolean HTTP nodes hunt-20261226T063952-75f73f (4 passed); bound HEAD records sync 83a798b34 == shared 14016b0ed for every depended file (package digest sha256:f39d2909...); PG-DB and dependency-floor cells unverified as listed. Audit ok 7/7.
    - Cleanup: Released workspace `hunt/h26` (verify-2 slot); no files changed; record/probes kept under `.work/evidence/build-v0-0-15-4-hunt/h26/` for closeout gc.

- [x] django_strawberry_framework/forms/inputs.py
    - Status: verified
    - docs/shadow/current/django_strawberry_framework__forms__inputs.stripped.py
    - docs/shadow/current/django_strawberry_framework__forms__inputs.overview.md
    - Prompt:
        - Use django_strawberry_framework/forms/inputs.py as the entry point. Read docs/shadow/current/django_strawberry_framework__forms__inputs.stripped.py and docs/shadow/current/django_strawberry_framework__forms__inputs.overview.md for baseline orientation, then hunt the connected live system and implement every confirmed root-cause fix.
    - Item: h27; leftover unsaved diff in `fix-h27-inputs` treated as unverified lead
    - Iteration: 2026-12-24 fresh Worker-1 dispatched (record-less item): confirm defect itself on current source, own before-evidence, keep/change/remove the leftover diff on that evidence; record as `record-1.md` in the h27 evidence dir.
    - Worker-1 pass 1: Blocked (sensitive, routed to h29) — from this entry point the same per-declaration refusal skip confirmed on current source, plus plain-form and multiple-choice extensions; leftover diff removed from its copy (preserved scratch-only as `leftover-ungated.diff`, never applied) so it cannot pre-empt the h29 SECURITY.md decision (record `.work/evidence/build-v0-0-15-4-hunt/h27/record-1.md`, audit ok 6/6). Fresh Worker-2 pass 1 (`hunt/h27/verify-1`) dispatched on routing + extensions.
    - Verification: Passed (blocked routing). Expected-before-diagnosis: recorded in `.work/evidence/build-v0-0-15-4-hunt/h27/verify-1/expectation.md` before the diagnosis was read. Evidence: both build orders replayed CREATE+PARTIAL + plain-form/multiple-choice extensions escape at public finalize with bad-alone controls refusing + targeted tests 29 passed at `hunt/h27/verify-1` (hunt-20261224T084658-2ecf53, hunt-20261224T084734-337c32); audit ok 5/5; digests byte-identical baseline→current.
    - Blocked: Same defect/owner as verified h29 including plain-form and multiple-choice shapes (evidence scratch-only in the h27 evidence dir, leftover diff preserved unapplied, no tracked reproducer/fix). The maintainer SECURITY.md decision owed on h29 covers this item.
    - Cleanup: Workspaces `hunt/h27` retained (blocked keeps copies/evidence under `.work/evidence/build-v0-0-15-4-hunt/h27/`); leftover copy `fix-h27-inputs` removed clean (patch scratch-only); no files changed.
    - Iteration: 2026-12-25 maintainer ruling received — commit `26d256d11` on main carries the fix shared with h29 (code, tests, spec text). Item no longer blocked or sensitive. Sent to one fresh Worker-2 with h29 (`hunt/h27/verify-2`, owner h29) for independent verification as h14 was handled. Item closes on that verdict.
    - Result: Fixed (maintainer-ruled, same defect/owner as h29 including plain-form and multiple-choice shapes). Files changed: `django_strawberry_framework/forms/sets.py`, `django_strawberry_framework/forms/inputs.py` in `26d256d11`; validation: Worker-2 H27-FORM/H27-MULTI rows refuse post-fix at public finalize in both orders, escape reverted.
    - Verification: Passed. Expected-before-diagnosis: the same per-declaration refusal covers the plain-form FORM shape and the multiple-choice variant through the shared cached-build owner, bad-alone refusing in both orders' controls (expectation.md in h29/verify-2, written before the ruling diff was read). Evidence: h29/verify-2/record-verify-2.md — H27-FORM and H27-MULTI rows: bad-alone refuses, good-first/bad-second refuses post-fix at public finalize and escapes reverted (16/22 revert run), ruling test's plain-single/plain-multiple params fail reverted / pass fixed within the 133; no distinct owner or defect under h27. Audit ok 2/2.
    - Cleanup: Released workspaces `hunt/h27` and `hunt/h29`; verify copy `fix-h29-sets-verify` removed with its saves; records/probes kept under `.work/evidence/build-v0-0-15-4-hunt/h29/` and `h27/verify-2/` for closeout gc.

- [x] django_strawberry_framework/forms/resolvers.py
    - Status: verified
    - docs/shadow/current/django_strawberry_framework__forms__resolvers.stripped.py
    - docs/shadow/current/django_strawberry_framework__forms__resolvers.overview.md
    - Prompt:
        - Use django_strawberry_framework/forms/resolvers.py as the entry point. Read docs/shadow/current/django_strawberry_framework__forms__resolvers.stripped.py and docs/shadow/current/django_strawberry_framework__forms__resolvers.overview.md for baseline orientation, then hunt the connected live system and implement every confirmed root-cause fix.
    - Item: h28; leftover unsaved diff in `fix-h28-resolvers` treated as unverified lead
    - Iteration: 2026-12-24 fresh Worker-1 dispatched (record-less item): confirm defect itself on current source, own before-evidence, keep/change/remove the leftover diff on that evidence; record as `record-1.md` in the h28 evidence dir.
    - Worker-1 pass 1: No bugs — leftover QueryDict-upload lead reclassified robustness row (gate fails: `request.FILES` is always plain `MultiValueDict` with shallow copy; no honest permanent test without suppression growth); leftover diff removed, copy clean (record `.work/evidence/build-v0-0-15-4-hunt/h28/record-1.md`, audit ok 2/2 from records root; target digest identical base/baseline/current). Fresh Worker-2 pass 1 (`hunt/h28/verify-1`) dispatched on the gate call.
    - Worker-2 pass 1: revision-needed — gate call overturned: documented `get_form_kwargs` QueryDict idiom + prefix + `TemporaryUploadedFile` escapes raw `TypeError` at the files branch (spec-038 D8 copy-of-own-type promise; `_merged_bindings` shallow-copy precedent); honest suppression-free candidate test verified failing pre-fix + type-clean both configs (record `.work/evidence/build-v0-0-15-4-hunt/h28/verify-1/record-verify-1.md`, audit ok 10/10). Verify role released.
    - Iteration: 2026-12-24 fresh Worker-1 pass 2 dispatched to implement the ruled fix in `fix-h28-resolvers` (files-branch shallow copy + live-tier prefixed test, no suppression growth), gate + save.
    - Worker-1 pass 2: Fixed Low — files branch now shallow-copies (`copy.copy`) mirroring `_merged_bindings`; live prefixed test fails pre-fix / passes post-fix, no suppressions (record pass-2 section, audit ok 5/5; gate PASS 26/26 after trailing-comma fix, pin `refs/work/fix-h28-resolvers/save-1`). Fresh Worker-2 pass 2 (`hunt/h28/verify-2`, verify copy `fix-h28-resolvers-r2`) dispatched on the pin.
    - Worker-2 pass 2: verified (record `.work/evidence/build-v0-0-15-4-hunt/h28/verify-2/record-verify-2.md`; pre-fix TypeError replay, revert 1F intended → restore 2P, attacks hold, zero suppression growth).
    - Iteration: 2026-12-24 landing refused — test-file patch (old-EOF append at base `94211861`) no longer applies after concurrent `79009b1a8` grew `test_uploads_api.py`. Fresh Worker-1 pass 3 dispatched: move copy HEAD to current main, re-apply production hunk + test verbatim after anchor, re-prove, re-gate, re-save.
    - Worker-1 pass 3: transplant complete — production blob byte-identical to verified save-1, test function byte-identical (zero whitespace delta) re-anchored after the anchor test on current layout; revert 1F intended → restore 2P; gate PASS 26/26; pin `refs/work/fix-h28-resolvers/save-2`; land dry-run OK.
    - Result: Fixed Low. A prefixed hook-bound `QueryDict` of on-disk uploads died with a raw `TypeError` (cannot pickle) at prefix re-keying (documented idiom + documented prefix; fails closed, availability only). Files changed: `django_strawberry_framework/forms/resolvers.py`, `examples/fakeshop/test_query/test_uploads_api.py`; landing commit `dc9fa573`; validation: gate 26/26, live test fails pre-fix (intended TypeError) / passes post-fix.
    - Verification: Passed (pass 2, on byte-identical production/test content; transplant re-proven by pass 3). Expected-before-diagnosis: recorded in `.work/evidence/build-v0-0-15-4-hunt/h28/verify-2/expectation.md`. Evidence: pre-fix TypeError replay with controls clean (hunt-20261224T121046-7e214d); verify copy revert 1F → restore 2P, attacks hold, zero suppression growth; transplant revert/restore re-proven on final bytes.
    - Cleanup: Released workspace `hunt/h28` (both DSF_WS_ROOT keys); copies `fix-h28-resolvers` + `fix-h28-resolvers-r2` removed after landing `dc9fa573`; record/probes kept under `.work/evidence/build-v0-0-15-4-hunt/h28/` for closeout gc.
    - Iteration: 2026-12-25 stale — target `forms/resolvers.py` digest moved after verification by `9646aceb0`; fresh Worker-2 re-verification queued (`hunt/h28/verify-3`) before the final gate.
    - Iteration: 2026-12-25 stale re-verification passed on current source (fresh Worker-2, `hunt/h28/verify-3`); `dc9fa573` fix still holds and discriminates, neither delta surface (`16a15eb2e`, `9646aceb0`) shows a defect.
    - Verification: Passed. Expected-before-diagnosis: expectation.md (files-branch shallow own-type copy + m2m-untouched-on-omitted + never-quote-unsent, both directions). Evidence: workspace runs hunt-20261226T064437-88191b, hunt-20261226T064449-e9adf3, hunt-20261226T064509-e540bb (probes pass; attempt hunt-20261226T064456-74924f corrected a probe assumption); verify copy fix-h28-resolvers-verify@a04846c0a: original 2 passed, quoting 43 passed, m2m 45+5 passed, neighbours 7 passed/2 skipped; reverted hunk 1 failed intended TypeError, restored byte-identical (resolvers.py 561465e2…); ruff check+format clean; zero suppression growth; audit ok 4/4.
    - Cleanup: Released workspace `hunt/h28`; verify copy `fix-h28-resolvers-verify` removed with its saves; record/probes kept under `.work/evidence/build-v0-0-15-4-hunt/h28/` for closeout gc.

- [x] django_strawberry_framework/forms/sets.py
    - Status: verified
    - docs/shadow/current/django_strawberry_framework__forms__sets.stripped.py
    - docs/shadow/current/django_strawberry_framework__forms__sets.overview.md
    - Prompt:
        - Use django_strawberry_framework/forms/sets.py as the entry point. Read docs/shadow/current/django_strawberry_framework__forms__sets.stripped.py and docs/shadow/current/django_strawberry_framework__forms__sets.overview.md for baseline orientation, then hunt the connected live system and implement every confirmed root-cause fix.
    - Item: h29
    - Worker-1 pass 1 (unchecked): Blocked (sensitive) — per-declaration schema-build refusal skipped after a valid sibling builds first (abstract; record `.work/evidence/build-v0-0-15-4-hunt/h29/record-1.md`, audit ok from records root). Mechanical check by resumed Worker-0: passes.
    - Iteration: 2026-12-24 fresh Worker-2 pass 1 (`hunt/h29/verify-1`) dispatched to verify the blocked disposition independently (scratch-only evidence).
    - Verification: Passed (blocked disposition). Expected-before-diagnosis: recorded in `.work/evidence/build-v0-0-15-4-hunt/h29/verify-1/expectation.md` (per-declaration refusals before cache lookup, order-independence) before the diagnosis was read. Evidence: both build orders replayed (refusal escapes on CREATE/PARTIAL after a valid sibling, at finalize, and a served mutation linked a visibility-hidden row); other refusal kinds still refuse; existing tests 125 passed at `hunt/h29/verify-1` (hunt-20261224T051748-640bdf, hunt-20261224T051849-c3ebe4); audit ok 3/3; digests unchanged.
    - Blocked: HUNT "Sensitive findings" — a per-declaration schema-build refusal is skipped when a valid sibling over the same form builds first, leaving a client-reachable mutation that can link visibility-hidden rows (evidence scratch-only in the h29 evidence dir, no tracked reproducer, no fix). The maintainer owes the SECURITY.md decision (disclosure, fix rule, permanent-test tier).
    - Cleanup: Workspaces `hunt/h29` retained (blocked keeps copies/evidence under `.work/evidence/build-v0-0-15-4-hunt/h29/`); no files changed.
    - Iteration: 2026-12-25 maintainer ruling received — commit `26d256d11` on main carries the fix (code, tests, spec text), covering h27's routed extensions. Item no longer blocked or sensitive. Sent to one fresh Worker-2 (`hunt/h29/verify-2`, covering h27) for independent verification as h14 was handled. Item closes on that verdict.
    - Result: Fixed (maintainer-ruled per-declaration refusal skip; severity not graded under the sensitive path). Files changed: `django_strawberry_framework/forms/sets.py`, `django_strawberry_framework/forms/inputs.py` in `26d256d11`; validation: Worker-2 probe 22/22 post-fix, 16/22 reverted (exactly the 6 good-first rows), ruling tests 4 failed reverted / pass fixed, served mutation linked a visibility-hidden row pre-fix and refuses at finalize post-fix.
    - Verification: Passed. Expected-before-diagnosis: per-declaration relation-key refusals run before cache lookup, order-independently, for CREATE and PARTIAL (expectation.md in h29/verify-2, written before the ruling diff was read). Evidence: h29/verify-2/record-verify-2.md — post-fix probe 22/22 at hunt/h29/verify-2 (hunt-20261226T052201-bf4e25) and in verify copy fix-h29-sets-verify@6c14f334f; reverted hunks escape exactly the 6 good-first rows (16/22) and ruling tests fail 4 pk-then-title DID NOT RAISE, pass 133 restored + 10 live neighbours; served bad mutation linked the visibility-hidden edition pre-fix, finalize refuses post-fix; ruff clean, zero suppression growth. Audit ok 2/2.
    - Cleanup: Released workspaces `hunt/h29` and `hunt/h27`; verify copy `fix-h29-sets-verify` removed with its saves; records/probes kept under `.work/evidence/build-v0-0-15-4-hunt/h29/` (h27 rows therein, record copy under `h27/verify-2/`) for closeout gc.

- [x] django_strawberry_framework/keyset.py
    - Status: no-bugs
    - docs/shadow/current/django_strawberry_framework__keyset.stripped.py
    - docs/shadow/current/django_strawberry_framework__keyset.overview.md
    - Prompt:
        - Use django_strawberry_framework/keyset.py as the entry point. Read docs/shadow/current/django_strawberry_framework__keyset.stripped.py and docs/shadow/current/django_strawberry_framework__keyset.overview.md for baseline orientation, then hunt the connected live system and implement every confirmed root-cause fix.
    - Item: h30
    - Worker-1 pass 1 (unchecked): No bugs, no fix copy (record `.work/evidence/build-v0-0-15-4-hunt/h30/record-1.md`, audit ok from records root). Mechanical check by resumed Worker-0: passes.
    - Iteration: 2026-12-24 fresh Worker-2 pass 1 (`hunt/h30/verify-1`) dispatched.
    - Result: No bugs. Evidence: workspace `hunt/h30/hunt` + `hunt/h30/verify-1`; PG/sharded/floor cells unverified or inapplicable per records.
    - Verification: Passed. Expected-before-diagnosis: recorded in `.work/evidence/build-v0-0-15-4-hunt/h30/verify-1/expectation.md` (CR-1..CR-6) before the diagnosis was read. Evidence: probes 1-3 replayed identical (258 rows, byte-identical minted cursor, live summaries identical incl. minted bytes) + independent unit 21/21 + live cross-viewer 6/6 + targeted 4 passed at `hunt/h30/verify-1` (hunt-20261224T051549-4a8185, hunt-20261224T051717-1f4be7); audit ok 7/7; `keyset.py` digest unchanged baseline→current.
    - Cleanup: Released workspace `hunt/h30` (both DSF_WS_ROOT keys); record/probes kept under `.work/evidence/build-v0-0-15-4-hunt/h30/` for closeout gc; no files changed.

- [x] django_strawberry_framework/list_field.py
    - Status: no-bugs
    - docs/shadow/current/django_strawberry_framework__list_field.stripped.py
    - docs/shadow/current/django_strawberry_framework__list_field.overview.md
    - Prompt:
        - Use django_strawberry_framework/list_field.py as the entry point. Read docs/shadow/current/django_strawberry_framework__list_field.stripped.py and docs/shadow/current/django_strawberry_framework__list_field.overview.md for baseline orientation, then hunt the connected live system and implement every confirmed root-cause fix.
    - Item: h31
    - Worker-1 pass 1 (unchecked): No bugs, no fix copy (record `.work/evidence/build-v0-0-15-4-hunt/h31/record-1.md`, audit ok from shared root). Mechanical check by resumed Worker-0: passes.
    - Iteration: 2026-12-24 fresh Worker-2 pass 1 (`hunt/h31/verify-1`) dispatched.
    - Result: No bugs. Evidence: workspace `hunt/h31/hunt` + `hunt/h31/verify-1`; PG/sharded/floor cells unverified per records.
    - Verification: Passed. Expected-before-diagnosis: recorded in `.work/evidence/build-v0-0-15-4-hunt/h31/verify-1/expectation.md` (spec-050 rows) before the diagnosis was read. Evidence: four probes replayed identical (27/36/21/10) + independent probe5 25/25 + targeted nodes 10 passed at `hunt/h31/verify-1` (hunt-20261224T052128-5963b4, hunt-20261224T052252-983646, hunt-20261224T052536-1e2f65); audit ok 7/7; `list_field.py` digest unchanged baseline→current.
    - Cleanup: Released workspace `hunt/h31` (both DSF_WS_ROOT keys); record/probes kept under `.work/evidence/build-v0-0-15-4-hunt/h31/` for closeout gc; no files changed.

- [x] django_strawberry_framework/management/commands/_imports.py
    - Status: no-bugs
    - docs/shadow/current/django_strawberry_framework__management__commands___imports.stripped.py
    - docs/shadow/current/django_strawberry_framework__management__commands___imports.overview.md
    - Prompt:
        - Use django_strawberry_framework/management/commands/_imports.py as the entry point. Read docs/shadow/current/django_strawberry_framework__management__commands___imports.stripped.py and docs/shadow/current/django_strawberry_framework__management__commands___imports.overview.md for baseline orientation, then hunt the connected live system and implement every confirmed root-cause fix.
    - Item: h32 (record-less; scratch leads only, no leftover copy)
    - Iteration: 2026-12-24 fresh Worker-1 dispatched; fix copy `fix-h32-imports` only if a defect confirms.
    - Worker-1 pass 1: No bugs, no fix copy (record `.work/evidence/build-v0-0-15-4-hunt/h32/record-1.md`, audit ok 4/4; 136-shape battery clean + positive control + `test_imports.py` 19 passed). Fresh Worker-2 pass 1 (`hunt/h32/verify-1`) dispatched.
    - Result: No bugs. Evidence: workspace `hunt/h32/hunt` + `hunt/h32/verify-1`; floors unverified, PG/sharded inapplicable by construction per records.
    - Verification: Passed. Expected-before-diagnosis: recorded in `.work/evidence/build-v0-0-15-4-hunt/h32/verify-1/expectation.md` (C1–C6) before the diagnosis was read. Evidence: replay 136 shapes 0 failed + control 3/3 raw escapes + independent probe 41 shapes 0 failed + targeted tests 19 passed at `hunt/h32/verify-1` (hunt-20261224T095214-ad438b, hunt-20261224T095532-8e992e); audit ok 5/5; target digest unchanged.
    - Cleanup: Released workspace `hunt/h32` (both DSF_WS_ROOT keys); record/probes kept under `.work/evidence/build-v0-0-15-4-hunt/h32/` for closeout gc; no files changed.

- [x] django_strawberry_framework/management/commands/export_schema.py
    - Status: no-bugs
    - docs/shadow/current/django_strawberry_framework__management__commands__export_schema.stripped.py
    - docs/shadow/current/django_strawberry_framework__management__commands__export_schema.overview.md
    - Prompt:
        - Use django_strawberry_framework/management/commands/export_schema.py as the entry point. Read docs/shadow/current/django_strawberry_framework__management__commands__export_schema.stripped.py and docs/shadow/current/django_strawberry_framework__management__commands__export_schema.overview.md for baseline orientation, then hunt the connected live system and implement every confirmed root-cause fix.
    - Item: h33
    - Worker-1 pass 1 (unchecked): No bugs, no fix copy (record `.work/evidence/build-v0-0-15-4-hunt/h33/record-1.md`, audit ok from records root). Mechanical check by resumed Worker-0: passes.
    - Iteration: 2026-12-24 fresh Worker-2 pass 1 (`hunt/h33/verify-1`) dispatched.
    - Result: No bugs. Evidence: workspace `hunt/h33/hunt` + `hunt/h33/verify-1`; floor/Windows/cross-process cells unverified per record.
    - Verification: Passed. Expected-before-diagnosis: recorded in `.work/evidence/build-v0-0-15-4-hunt/h33/verify-1/expectation.md` (CR-1..CR-8) before the diagnosis was read. Evidence: independent probe 29/29 + probe1/probe2 replays (8 Django-layer rows reclassified, handle never entered) + suites 43/43 + probe4 4/4 at `hunt/h33/verify-1` (hunt-20261224T052912-ac941d, hunt-20261224T053211-2391df); audit ok 5/5; digests unchanged baseline→current.
    - Cleanup: Released workspace `hunt/h33` (both DSF_WS_ROOT keys); record/probes kept under `.work/evidence/build-v0-0-15-4-hunt/h33/` for closeout gc; no files changed.

- [x] django_strawberry_framework/management/commands/inspect_django_type.py
    - Status: verified
    - docs/shadow/current/django_strawberry_framework__management__commands__inspect_django_type.stripped.py
    - docs/shadow/current/django_strawberry_framework__management__commands__inspect_django_type.overview.md
    - Prompt:
        - Use django_strawberry_framework/management/commands/inspect_django_type.py as the entry point. Read docs/shadow/current/django_strawberry_framework__management__commands__inspect_django_type.stripped.py and docs/shadow/current/django_strawberry_framework__management__commands__inspect_django_type.overview.md for baseline orientation, then hunt the connected live system and implement every confirmed root-cause fix.
    - Item: h34; leftover unsaved diff in `fix-h34-inspect` treated as unverified lead (`_imports.py` surface already verified no-bugs under h32)
    - Iteration: 2026-12-24 fresh Worker-1 dispatched (record-less item): confirm defect itself on current source, own before-evidence, keep/change/remove the leftover diff on that evidence; record as `record-1.md` in the h34 evidence dir.
    - Worker-1 pass 1: Fixed Low — nested-qualname dotted paths failed to resolve while the ambiguity error prints exactly those paths as the remedy (record `.work/evidence/build-v0-0-15-4-hunt/h34/record-1.md`, audit ok 4/4; leftover kept/restructured per-file with h32-overlap ruling; gate PASS 26/26, pin `refs/work/fix-h34-inspect/save-1`, 8 files incl. GLOSSARY-generated DB row). Fresh Worker-2 pass 1 (`hunt/h34/verify-1`, verify copy `fix-h34-inspect-verify`) dispatched on the pin.
    - Worker-2 pass 1: revision-needed — depth-2 fix holds but depth-3 remedy paths still fail: shortening guard `e.name == candidate` never fires when the MNFE names a proper dot-prefix (`mod.Outer` for candidate `mod.Outer.Mid`); all other attacks/guards/DB-diff judgments held (record `.work/evidence/build-v0-0-15-4-hunt/h34/verify-1/record-verify-1.md`, audit ok 4/4). Verify role released.
    - Iteration: 2026-12-24 fresh Worker-1 pass 2 dispatched: shorten while MNFE name equals candidate or is its dot-prefix + depth-3 permanent tests, gate + save.
    - Worker-1 pass 2: depth-3 revision complete (3 files vs save-1; GLOSSARY/specs/DB byte-identical to save-1; neighbourhood+export 72 passed, revert 9F/4P; gate PASS 26/26, pin `refs/work/fix-h34-inspect/save-2`). Fresh Worker-2 pass 2 (`hunt/h34/verify-2`, verify copy `fix-h34-inspect-r2`) dispatched on the pin.
    - Worker-2 pass 2: verified (record `.work/evidence/build-v0-0-15-4-hunt/h34/verify-2/record-verify-2.md`; depth-2/3/4 identity + inspect, spoof/foreign/body guards hold, export byte-identical len 482703 in all three states, revert base 9F/4P + save-1-shape 3F/2P isolating the dot-prefix change).
    - Result: Fixed Low. Nested-qualname dotted paths (depth 2+) failed to resolve while the ambiguity error prints exactly those paths as the remedy (developer CLI only; ambiguous nested types had no workaround). Files changed: `django_strawberry_framework/management/commands/_imports.py`, `django_strawberry_framework/management/commands/inspect_django_type.py`, `docs/GLOSSARY.md`, `docs/SPECS/spec-022-export_schema-0_0_7.md`, `docs/SPECS/spec-029-consumer_dx_cleanup-0_0_9.md`, `examples/fakeshop/db.sqlite3` (GlossaryTerm row 516 only), `tests/management/test_imports.py`, `tests/management/test_inspect_django_type.py`; landing commit `d5c28c25`; validation: gate 26/26, targeted 72 passed.
    - Verification: Passed (pass 2). Expected-before-diagnosis: recorded in `.work/evidence/build-v0-0-15-4-hunt/h34/verify-2/expectation.md` before the pass-2 diagnosis was read. Evidence: pre-fix workspace replay remedies dead (hunt-20261224T132409-4345cc); verify copy fixed 72 passed, base-revert 9F/4P, save-1-shape 3F/2P, own probe incl. depth-4 + spoofed-prefix finder refused; audit ok; ruff clean.
    - Cleanup: Released workspace `hunt/h34` (both DSF_WS_ROOT keys); copies `fix-h34-inspect` + `fix-h34-inspect-r2` removed after landing `d5c28c25`; record/probes kept under `.work/evidence/build-v0-0-15-4-hunt/h34/` for closeout gc.

- [x] django_strawberry_framework/middleware/debug_toolbar.py
    - Status: verified
    - docs/shadow/current/django_strawberry_framework__middleware__debug_toolbar.stripped.py
    - docs/shadow/current/django_strawberry_framework__middleware__debug_toolbar.overview.md
    - Prompt:
        - Use django_strawberry_framework/middleware/debug_toolbar.py as the entry point. Read docs/shadow/current/django_strawberry_framework__middleware__debug_toolbar.stripped.py and docs/shadow/current/django_strawberry_framework__middleware__debug_toolbar.overview.md for baseline orientation, then hunt the connected live system and implement every confirmed root-cause fix.
    - Item: h35; leftover unsaved docs/tests-only diff in `fix-h35-debug` treated as unverified lead
    - Iteration: 2026-12-24 fresh Worker-1 dispatched (record-less item): confirm defect itself on current source, own before-evidence, keep/change/remove the leftover diff on that evidence; record as `record-1.md` in the h35 evidence dir.
    - Worker-1 pass 1: Fixed Low (documentation-only) — GLOSSARY/README overpromised `IntrospectionQuery` skipping; live proof shows URL-param-only naming still injects, envelope-only per spec-042 Dec6/8 + upstream sniff, so owner is consumer docs (record `.work/evidence/build-v0-0-15-4-hunt/h35/record-1.md`, audit ok 5/5; leftover kept with ORM-regenerated GLOSSARY + DB row; gate PASS 26/26, pin `refs/work/fix-h35-debug/save-1`). Fresh Worker-2 pass 1 (`hunt/h35/verify-1`, verify copy `fix-h35-debug-verify`) dispatched on the pin.
    - Result: Fixed Low (documentation-only). Consumer docs overpromised introspection skipping (dev-gated surface; no code defect). Files changed: `docs/GLOSSARY.md`, `docs/README.md`, `examples/fakeshop/db.sqlite3` (GlossaryTerm row 446 only), `examples/fakeshop/test_query/test_debug_toolbar_api.py`; landing commit `c994210a`; validation: gate 26/26, targeted 75 passed/1 skipped; no production `.py` changed.
    - Verification: Passed. Expected-before-diagnosis: recorded in `.work/evidence/build-v0-0-15-4-hunt/h35/verify-1/expectation.md` (envelope-only rows) before the diagnosis was read. Evidence: pre-fix old text + GET-param injection vs pin new text with identical 34-row behavior; DB diff exactly one body cell; glossary --check clean; targeted 75 passed; gate PASS 26/26 in verify copy; target digest identical all bases.
    - Cleanup: Released workspace `hunt/h35` (both DSF_WS_ROOT keys); copies `fix-h35-debug` + `fix-h35-debug-verify` removed after landing `c994210a`; record/probes kept under `.work/evidence/build-v0-0-15-4-hunt/h35/` for closeout gc.

- [x] django_strawberry_framework/middleware/request_body.py
    - Status: no-bugs
    - docs/shadow/current/django_strawberry_framework__middleware__request_body.stripped.py
    - docs/shadow/current/django_strawberry_framework__middleware__request_body.overview.md
    - Prompt:
        - Use django_strawberry_framework/middleware/request_body.py as the entry point. Read docs/shadow/current/django_strawberry_framework__middleware__request_body.stripped.py and docs/shadow/current/django_strawberry_framework__middleware__request_body.overview.md for baseline orientation, then hunt the connected live system and implement every confirmed root-cause fix.
    - Item: h36 (record-less; no leftover copy or scratch)
    - Iteration: 2026-12-24 fresh Worker-1 dispatched; fix copy `fix-h36-request` only if a defect confirms.
    - Worker-1 pass 1: No bugs, no fix copy (record `.work/evidence/build-v0-0-15-4-hunt/h36/record-1.md`, audit ok 4/4; 61/61 probe incl. resolver-never-ran witnesses + live chain 76 passed + package nodes 20 passed). Fresh Worker-2 pass 1 (`hunt/h36/verify-1`) dispatched.
    - Result: No bugs. Evidence: workspace `hunt/h36/hunt` + `hunt/h36/verify-1`; floor cells unverified (owned by `_request_body` item), PG/sharded/WS inapplicable per records.
    - Verification: Passed. Expected-before-diagnosis: recorded in `.work/evidence/build-v0-0-15-4-hunt/h36/verify-1/expectation.md` (R1–R11) before the diagnosis was read. Evidence: replay 61/61 + independent 24/24 (incl. concurrent-async isolation, was construction-backed in pass 1) + package 17 passed + live subset 29 passed at `hunt/h36/verify-1` (hunt-20261224T143406-c96f18, hunt-20261224T143500-db2b08); audit ok 6/6; target digest unchanged.
    - Cleanup: Released workspace `hunt/h36` (both DSF_WS_ROOT keys); record/probes kept under `.work/evidence/build-v0-0-15-4-hunt/h36/` for closeout gc; no files changed.

- [x] django_strawberry_framework/mutations/fields.py
    - Status: no-bugs
    - docs/shadow/current/django_strawberry_framework__mutations__fields.stripped.py
    - docs/shadow/current/django_strawberry_framework__mutations__fields.overview.md
    - Prompt:
        - Use django_strawberry_framework/mutations/fields.py as the entry point. Read docs/shadow/current/django_strawberry_framework__mutations__fields.stripped.py and docs/shadow/current/django_strawberry_framework__mutations__fields.overview.md for baseline orientation, then hunt the connected live system and implement every confirmed root-cause fix.
    - Item: h37
    - Worker-1 pass 1 (unchecked): No bugs, no fix copy (record `.work/evidence/build-v0-0-15-4-hunt/h37/record-1.md`, audit ok from records root). Mechanical check by resumed Worker-0: passes.
    - Iteration: 2026-12-24 fresh Worker-2 pass 1 (`hunt/h37/verify-1`) dispatched.
    - Result: No bugs. Evidence: workspace `hunt/h37/hunt` + `hunt/h37/verify-1`; PG/sharded unverified/inapplicable per records.
    - Verification: Passed. Expected-before-diagnosis: recorded in `.work/evidence/build-v0-0-15-4-hunt/h37/verify-1/expectation.md` (rows R1–R5) before the diagnosis was read. Evidence: probes 1–5 replayed byte-identical + independent probe6 19/19 + targeted tests 50 passed at `hunt/h37/verify-1`; audit ok 11/11; depended-on digests unchanged baseline→current.
    - Cleanup: Released workspace `hunt/h37` (both DSF_WS_ROOT keys); record/probes kept under `.work/evidence/build-v0-0-15-4-hunt/h37/` for closeout gc; no files changed.

- [x] django_strawberry_framework/mutations/inputs.py
    - Status: verified
    - docs/shadow/current/django_strawberry_framework__mutations__inputs.stripped.py
    - docs/shadow/current/django_strawberry_framework__mutations__inputs.overview.md
    - Prompt:
        - Use django_strawberry_framework/mutations/inputs.py as the entry point. Read docs/shadow/current/django_strawberry_framework__mutations__inputs.stripped.py and docs/shadow/current/django_strawberry_framework__mutations__inputs.overview.md for baseline orientation, then hunt the connected live system and implement every confirmed root-cause fix.
    - Item: h38
    - Worker-1 pass 1 (unchecked): Blocked (SECURITY-path, abstract) — create input on a documented multi-table shape admits modifying an existing related row beyond the mutation model's `add` authorization (record `.work/evidence/build-v0-0-15-4-hunt/h38/record-1.md`, audit ok from shared root). Mechanical check by resumed Worker-0: passes.
    - Iteration: 2026-12-24 fresh Worker-2 pass 1 (`hunt/h38/verify-1`) dispatched to verify the blocked disposition independently (scratch-only evidence).
    - Verification: Passed (blocked disposition). Expected-before-diagnosis: recorded in `.work/evidence/build-v0-0-15-4-hunt/h38/verify-1/expectation.md` (rows 1+5) before the diagnosis was read. Evidence: sensitive-probe replay FAILCOUNT=0 + extended probe (controls discriminate; atomic/nested rollback keep the related row unchanged; update silent no-op) + targeted tests 107/107 at `hunt/h38/verify-1`; audit ok; target digest identical baseline→current.
    - Blocked: HUNT "Sensitive findings" — the multi-table create-input defect is revalidated on current source (evidence scratch-only in the h38 evidence dir, no tracked reproducer, no fix). The maintainer owes the SECURITY.md disclosure route, the fix rule for the admitted non-key parent-link input, whether the serializer flavor follows (form flavor's basis does not admit it), and the missing live-tier fixture.
    - Cleanup: Workspaces `hunt/h38` retained (blocked keeps copies/evidence under `.work/evidence/build-v0-0-15-4-hunt/h38/`); no files changed.
    - Iteration: 2026-12-25 maintainer ruling received — commit `ff951a588` on main carries the fix (code, tests, spec text). Item no longer blocked or sensitive. Sent to one fresh Worker-2 (`hunt/h38/verify-2`) for independent verification as h14 was handled. Item closes on that verdict.
    - Result: Fixed (maintainer-ruled multi-table parent-link defect; severity not graded under the sensitive path). Files changed: `django_strawberry_framework/mutations/inputs.py` in `ff951a588`; validation: Worker-2 post-fix probe FAILCOUNT=0 (victim row queried-for and unchanged), ruling nodes 9 passed / 5 failed reverted, neighbours 111 passed.
    - Verification: Passed. Expected-before-diagnosis: expectation.md (rows 1+5, every parent link out both operations, serializer carve-out criterion; predictions P1–P6). Evidence: workspace hunt-20261226T053716-d5a7f7 post-fix probe FAILCOUNT=0 (attack refused, victim queried-for and unchanged `victim-orig`, fresh/repeated creates insert own parent rows, atomic rollback, update ptr absent) + hunt-20261226T054312-9b20f4 flavor probe (ModelForm `['name']`, ModelSerializer keeps declared link per GLOSSARY carve-out) at hunt/h38/verify-2; ruling nodes 9 passed post-fix, 5 failed reverted, 5 passed after byte-identical restore, neighbour tests/mutations/test_inputs.py 111 passed, in verify copy fix-h38-inputs-verify at HEAD 3144cf5da04f2d06d8ab9c392e3defacc100f904; audit ok 2/2.
    - Cleanup: Released workspace `hunt/h38`; verify copy `fix-h38-inputs-verify` removed with its saves; record/probes kept under `.work/evidence/build-v0-0-15-4-hunt/h38/` for closeout gc.

- [x] django_strawberry_framework/mutations/operations.py
    - Status: no-bugs
    - docs/shadow/current/django_strawberry_framework__mutations__operations.stripped.py
    - docs/shadow/current/django_strawberry_framework__mutations__operations.overview.md
    - Prompt:
        - Use django_strawberry_framework/mutations/operations.py as the entry point. Read docs/shadow/current/django_strawberry_framework__mutations__operations.stripped.py and docs/shadow/current/django_strawberry_framework__mutations__operations.overview.md for baseline orientation, then hunt the connected live system and implement every confirmed root-cause fix.
    - Item: h39
    - Worker-1 pass 1 (unchecked): No bugs, no fix copy (record `.work/evidence/build-v0-0-15-4-hunt/h39/record-1.md`, audit ok from shared root). Mechanical check by resumed Worker-0: passes.
    - Iteration: 2026-12-24 fresh Worker-2 pass 1 (`hunt/h39/verify-1`) dispatched.
    - Result: No bugs. Evidence: workspace `hunt/h39/hunt` + `hunt/h39/verify-1`; floor/async/PG/sharded cells unverified or inapplicable per records.
    - Verification: Passed. Expected-before-diagnosis: recorded in `.work/evidence/build-v0-0-15-4-hunt/h39/verify-1/expectation.md` (rows A–D) before the diagnosis was read. Evidence: probe1 replay 46/46 + probe2 replay 25/25 + positive control failed as designed + independent inherited/None probe 22/22 + targeted oracle 7/7 at `hunt/h39/verify-1` (hunt-20261224T053549-a4cf99, hunt-20261224T053712-c58d5e); audit ok 7/7; target digest unchanged (sole move: `resolvers.py` docstring lines, re-proven on current source).
    - Cleanup: Released workspace `hunt/h39` (both DSF_WS_ROOT keys); record/probes kept under `.work/evidence/build-v0-0-15-4-hunt/h39/` for closeout gc; no files changed.

- [x] django_strawberry_framework/mutations/permissions.py
    - Status: no-bugs
    - docs/shadow/current/django_strawberry_framework__mutations__permissions.stripped.py
    - docs/shadow/current/django_strawberry_framework__mutations__permissions.overview.md
    - Prompt:
        - Use django_strawberry_framework/mutations/permissions.py as the entry point. Read docs/shadow/current/django_strawberry_framework__mutations__permissions.stripped.py and docs/shadow/current/django_strawberry_framework__mutations__permissions.overview.md for baseline orientation, then hunt the connected live system and implement every confirmed root-cause fix.
    - Item: h40; leftover unsaved diff in `fix-h40-permissio` (write_mixins.py owner) treated as unverified lead
    - Iteration: 2026-12-24 fresh Worker-1 dispatched (record-less item): confirm defect itself on current source, own before-evidence, keep/change/remove the leftover diff on that evidence; record as `record-1.md` in the h40 evidence dir. Sensitive fail-open findings stop at Blocked.
    - Worker-1 pass 1: No bugs — no fail-open confirmed; leftover signature-check diff removed wholesale as scope growth (argless construction documented-not-enforced, Decision 15), copy clean at base (record `.work/evidence/build-v0-0-15-4-hunt/h40/record-1.md`; probe 13 rows + targeted 23/23; digests agree all trees). Fresh Worker-2 pass 1 (`hunt/h40/verify-1`) dispatched on the gate/scope call.
    - Result: No bugs. Evidence: workspace `hunt/h40/hunt` + `hunt/h40/verify-1`; sharded/PG inapplicable by construction per records.
    - Verification: Passed. Expected-before-diagnosis: recorded in `.work/evidence/build-v0-0-15-4-hunt/h40/verify-1/expectation.md` (C1–C6) before the diagnosis was read. Evidence: replay 13/13 + independent probe 12/12 (anon-granting backend denied with no calls; allow→revoke→allow→deny→deauth exact; frozen snapshot denies after mid-request clear; async/non-bool refused at all three seams) + targeted 23/23 at `hunt/h40/verify-1` (hunt-20261224T144150-c12045, hunt-20261224T151830-57429f); audit ok 4/4; removal judgment upheld (Decision 15: documented-not-enforced).
    - Cleanup: Released workspace `hunt/h40` (both DSF_WS_ROOT keys); leftover copy `fix-h40-permissio` removed clean at base; record/probes kept under `.work/evidence/build-v0-0-15-4-hunt/h40/` for closeout gc; no files changed.

- [x] django_strawberry_framework/mutations/resolvers.py
    - Status: verified
    - docs/shadow/current/django_strawberry_framework__mutations__resolvers.stripped.py
    - docs/shadow/current/django_strawberry_framework__mutations__resolvers.overview.md
    - Prompt:
        - Use django_strawberry_framework/mutations/resolvers.py as the entry point. Read docs/shadow/current/django_strawberry_framework__mutations__resolvers.stripped.py and docs/shadow/current/django_strawberry_framework__mutations__resolvers.overview.md for baseline orientation, then hunt the connected live system and implement every confirmed root-cause fix.
    - Item: h41
    - Worker-1 pass 1 (unchecked): Blocked — one revalidated defect whose remedy is the maintainer's; no other defect found (record `.work/evidence/build-v0-0-15-4-hunt/h41/record-1.md`, audit ok from shared root). Mechanical check by resumed Worker-0: passes.
    - Iteration: 2026-12-24 fresh Worker-2 pass 1 (`hunt/h41/verify-1`) dispatched to verify the blocked disposition independently.
    - Verification: Passed (blocked disposition). Expected-before-diagnosis: recorded in `.work/evidence/build-v0-0-15-4-hunt/h41/verify-1/expectation.md` (C1–C7) before the diagnosis was read. Evidence: pass-1 probes replayed + own probe (retry identical, filtered-out delete, manager mechanics) + targeted tests 131 passed at `hunt/h41/verify-1`; audit ok 7/7; `resolvers.py` move since pass 1 is docstring-only.
    - Blocked: A filtering default manager hides the just-written row, so an authorized create/update rolls back behind a spurious `conflict` on `id` (evidence scratch-only in the h41 evidence dir, no tracked reproducer, no fix). The maintainer must decide the re-fetch mechanism (`_base_manager`, fallback on miss, or document the limit) against Decision 9/GLOSSARY, which promise both the by-pk round-trip and the default-manager mechanism.
    - Cleanup: Workspaces `hunt/h41` retained (blocked keeps copies/evidence under `.work/evidence/build-v0-0-15-4-hunt/h41/`); no files changed.
    - Iteration: 2026-12-25 maintainer ruling received — commit `42d19fe94` on main carries the fix (code, tests, spec text); `mutations/resolvers.py` also moved by `30a3095e0` after it, so verification is on current main. Item no longer blocked. Sent to one fresh Worker-2 (`hunt/h41/verify-2`) for independent verification as h14 was handled. Item closes on that verdict.
    - Result: Fixed (maintainer-ruled filtering-default-manager defect). Files changed: `django_strawberry_framework/mutations/resolvers.py` in `42d19fe94`; validation: Worker-2 probe W0–W8 PASS post-fix, ruling live node 2 passed / 2 failed reverted, neighbours+routing 162 passed / 1 pg-skipped.
    - Verification: Passed. Expected-before-diagnosis: verify-2/expectation.md (C1 pipeline/envelope, C2 relation decode, C3 locate, C4 re-fetch/snapshot, C5 validation, C6 vanished row, C7 authorization snapshot; written 2026-12-26T05:35:28Z before reading the 42d19fe94/30a3095e0 diffs). Evidence: own probe W0–W8 post-fix PASS in workspace hunt-20261226T053803-1180ef and verify copy at 3144cf5da, pre-fix conflict arms reproduced by surgical 42d-hunk revert (30a body untouched, restore byte-identical blob 22386dff5), ruling live node 2 passed post-fix / 2 failed reverted, neighbours+routing 162 passed/1 pg-skipped, ruff format+check clean; audit ok 3/3.
    - Cleanup: Released workspace `hunt/h41`; verify copy `fix-h41-resolvers-verify` removed with its saves; record/probes kept under `.work/evidence/build-v0-0-15-4-hunt/h41/` for closeout gc.

- [x] django_strawberry_framework/mutations/sets.py
    - Status: no-bugs
    - docs/shadow/current/django_strawberry_framework__mutations__sets.stripped.py
    - docs/shadow/current/django_strawberry_framework__mutations__sets.overview.md
    - Prompt:
        - Use django_strawberry_framework/mutations/sets.py as the entry point. Read docs/shadow/current/django_strawberry_framework__mutations__sets.stripped.py and docs/shadow/current/django_strawberry_framework__mutations__sets.overview.md for baseline orientation, then hunt the connected live system and implement every confirmed root-cause fix.
    - Item: h42
    - Worker-1 pass 1 (unchecked): No bugs, no fix copy; prior Maybe-override fix revalidated holding (record `.work/evidence/build-v0-0-15-4-hunt/h42/record-1.md`, audit ok from shared root). Mechanical check by resumed Worker-0: passes.
    - Iteration: 2026-12-24 fresh Worker-2 pass 1 (`hunt/h42/verify-1`) dispatched.
    - Result: No bugs. Evidence: workspace `hunt/h42/hunt` + `hunt/h42/verify-1`.
    - Verification: Passed. Expected-before-diagnosis: recorded in `.work/evidence/build-v0-0-15-4-hunt/h42/verify-1/expectation.md` (rows C1–C5) before the diagnosis was read. Evidence: independent probe 62/62 + Worker-1 probe replays identical + targeted nodes 19 passed at `hunt/h42/verify-1` (hunt-20261224T054157-7fa534, hunt-20261224T054658-6e8136); audit ok 5/5; digests byte-identical baseline→current.
    - Cleanup: Released workspace `hunt/h42` (both DSF_WS_ROOT keys); record/probes kept under `.work/evidence/build-v0-0-15-4-hunt/h42/` for closeout gc; no files changed.

- [x] django_strawberry_framework/optimizer/_context.py
    - Status: no-bugs
    - docs/shadow/current/django_strawberry_framework__optimizer___context.stripped.py
    - docs/shadow/current/django_strawberry_framework__optimizer___context.overview.md
    - Prompt:
        - Use django_strawberry_framework/optimizer/_context.py as the entry point. Read docs/shadow/current/django_strawberry_framework__optimizer___context.stripped.py and docs/shadow/current/django_strawberry_framework__optimizer___context.overview.md for baseline orientation, then hunt the connected live system and implement every confirmed root-cause fix.
    - Item: h43
    - Worker-1 pass 1 (unchecked): No bugs, no fix copy; prior nested-operation trust lead revalidated closed (record `.work/evidence/build-v0-0-15-4-hunt/h43/record-1.md`, audit ok from records root). Mechanical check by resumed Worker-0: passes.
    - Iteration: 2026-12-24 fresh Worker-2 pass 1 (`hunt/h43/verify-1`) dispatched.
    - Result: No bugs. Evidence: workspace `hunt/h43/hunt` + `hunt/h43/verify-1`; PG/sharded/floor cells unverified or inapplicable per records.
    - Verification: Passed. Expected-before-diagnosis: recorded in `.work/evidence/build-v0-0-15-4-hunt/h43/verify-1/expectation.md` (C1–C6) before the diagnosis was read. Evidence: probe1 replay 79/79 + exit-1 sole-CONTROL positive control + probe2 live replay 11/11 + independent nested attack 42/42 + targeted tests 48 passed at `hunt/h43/verify-1`; audit ok 7/7; target digest unchanged baseline→current (`walker.py` moved, verification ran against current blob).
    - Cleanup: Released workspace `hunt/h43` (both DSF_WS_ROOT keys); record/probes kept under `.work/evidence/build-v0-0-15-4-hunt/h43/` for closeout gc; no files changed.

- [x] django_strawberry_framework/optimizer/extension.py
    - Status: verified
    - docs/shadow/current/django_strawberry_framework__optimizer__extension.stripped.py
    - docs/shadow/current/django_strawberry_framework__optimizer__extension.overview.md
    - Prompt:
        - Use django_strawberry_framework/optimizer/extension.py as the entry point. Read docs/shadow/current/django_strawberry_framework__optimizer__extension.stripped.py and docs/shadow/current/django_strawberry_framework__optimizer__extension.overview.md for baseline orientation, then hunt the connected live system and implement every confirmed root-cause fix.
    - Item: h44 (record-less; scratch leads only)
    - Iteration: 2026-12-24 fresh Worker-1 dispatched; fix copy `fix-h44-extension` only if a defect confirms.
    - Worker-1 pass 1: Fixed Low — FK-id elision stub from an id-only union branch served to a fuller sibling branch (`name` returned `''` instead of the row's value; record `.work/evidence/build-v0-0-15-4-hunt/h44/record-1.md`, audit ok 7/7; fix in `selections.py::field_node_is_id_only` + `forward_resolver` gate, live union tests; gate PASS, pin `refs/work/fix-h44-extension/save-1`). Plus one abstract sensitive-candidate Blocked line (request-scoped default-manager filter freezing into cached plan; scratch-only). Fresh Worker-2 pass 1 (`hunt/h44/verify-1`, verify copy `fix-h44-extension-verify`) dispatched on both tracks.
    - Result: Fixed Low (elision stub served across union branches; silent wrong scalar `''`, narrow shape). Files changed: `django_strawberry_framework/optimizer/selections.py`, `django_strawberry_framework/types/resolvers.py`, `examples/fakeshop/test_query/test_optimizer_union_elision_api.py` (new), `docs/TREE.md`, `examples/fakeshop/apps/kanban/constants.py` (generated); landing commit `9347a59d`; validation: gate PASS, live union tests 3 passed (2 failed `'' != 'Ada'` with production reverted).
    - Verification: Passed (Track A). Expected-before-diagnosis: recorded in `.work/evidence/build-v0-0-15-4-hunt/h44/verify-1/expectation.md` before the diagnosis was read. Evidence: live union tests 3 passed fixed / 2F-1P reverted in verify copy; 74 resolver/selection + 13 elision nodes pass; 6 independent attacks pass fixed (4 fail reverted); audit ok; ruff clean; extension digest unchanged == baseline.
    - Blocked: Track B confirmed (scratch-only, no tracked reproducer): a request-scoped filter seeded through a default-manager `get_queryset` froze into the cross-request cached plan (second scope served first scope's rows; controls correct). Citable rows exist (GLOSSARY Plan cache request-scope safety; spec-033 Decision 7) but whether the manager spelling is inside the promised contract is the maintainer's SECURITY decision (disclose/fix scope owed). Evidence in `.work/evidence/build-v0-0-15-4-hunt/h44/verify-1/`.
    - Cleanup: Fix copies `fix-h44-extension` + `fix-h44-extension-verify` removed after landing `9347a59d`; workspaces `hunt/h44` RETAINED (Track B blocked keeps copies/evidence); record/probes kept under `.work/evidence/build-v0-0-15-4-hunt/h44/`.
    - Iteration: 2026-12-25 later commit `48a588ddc` fixes the Track B second finding (a plan seeded by a default manager's own `get_queryset` is not cached); recorded here on this resumption.

- [x] django_strawberry_framework/optimizer/field_meta.py
    - Status: no-bugs
    - docs/shadow/current/django_strawberry_framework__optimizer__field_meta.stripped.py
    - docs/shadow/current/django_strawberry_framework__optimizer__field_meta.overview.md
    - Prompt:
        - Use django_strawberry_framework/optimizer/field_meta.py as the entry point. Read docs/shadow/current/django_strawberry_framework__optimizer__field_meta.stripped.py and docs/shadow/current/django_strawberry_framework__optimizer__field_meta.overview.md for baseline orientation, then hunt the connected live system and implement every confirmed root-cause fix.
    - Item: h45 (first never-dispatched item)
    - Iteration: 2026-12-24 fresh Worker-1 dispatched; fix copy `fix-h45-field` only if a defect confirms.
    - Worker-1 pass 1: No bugs, no fix copy (record `.work/evidence/build-v0-0-15-4-hunt/h45/record-1.md`, audit ok; 818-field parity sweep 0 violations + positive control + chain oracle; targeted 44+7 passed). Fresh Worker-2 pass 1 (`hunt/h45/verify-1`) dispatched.
    - Result: No bugs. Evidence: workspace `hunt/h45/hunt` + `hunt/h45/verify-1`; PG/sharded inapplicable by construction, floor unverified per records.
    - Verification: Passed. Expected-before-diagnosis: recorded in `.work/evidence/build-v0-0-15-4-hunt/h45/verify-1/expectation.md` (C1–C11) before the diagnosis was read. Evidence: parity sweep 822 fields 0 violations + chain oracle 180/0 + positive controls + proxy/abstract/lazy shapes + targeted 51 passed at `hunt/h45/verify-1` (hunt-20261224T171004-3bbcc6, hunt-20261224T171230-bd89ad); audit ok 5/5; target digest clone==main==baseline. Three below-gate notes judged correctly unrouted.
    - Cleanup: Released workspace `hunt/h45` (both DSF_WS_ROOT keys); record/probes kept under `.work/evidence/build-v0-0-15-4-hunt/h45/` for closeout gc; no files changed.

- [x] django_strawberry_framework/optimizer/hints.py
    - Status: verified
    - docs/shadow/current/django_strawberry_framework__optimizer__hints.stripped.py
    - docs/shadow/current/django_strawberry_framework__optimizer__hints.overview.md
    - Prompt:
        - Use django_strawberry_framework/optimizer/hints.py as the entry point. Read docs/shadow/current/django_strawberry_framework__optimizer__hints.stripped.py and docs/shadow/current/django_strawberry_framework__optimizer__hints.overview.md for baseline orientation, then hunt the connected live system and implement every confirmed root-cause fix.
    - Item: h46
    - Iteration: 2026-12-24 fresh Worker-1 dispatched; fix copy `fix-h46-hints` only if a defect confirms.
    - Worker-1 pass 1: Fixed Medium — `prefetch` hint on a Relay connection silently ignored (unfiltered rows/totalCount while list shape filtered; record `.work/evidence/build-v0-0-15-4-hunt/h46/record-1.md`, audit ok 12/12; plan-time refusal in `nested_planner.py` + docstring + plan/live tests; gate PASS 26/26, pin `refs/work/fix-h46-hints/save-1`). Fresh Worker-2 pass 1 (`hunt/h46/verify-1`, verify copy `fix-h46-hints-verify`) dispatched on the pin.
    - Result: Fixed Medium. Silent wrong admittance on connections (developer-config prerequisite, visibility hook intact, no attacker actor). Files changed: `django_strawberry_framework/optimizer/nested_planner.py`, `django_strawberry_framework/optimizer/hints.py`, `tests/optimizer/test_walker.py`, `examples/fakeshop/test_query/test_optimizer_auto_api.py`; landing commit `f018668e`; validation: gate 26/26, new tests fail reverted (DID NOT RAISE) / pass fixed.
    - Verification: Passed. Expected-before-diagnosis: recorded in `.work/evidence/build-v0-0-15-4-hunt/h46/verify-1/expectation.md` before the diagnosis was read. Evidence: workspace replay divergence (hunt-20261224T183230-f84028) + control sole-FAIL; verify probe 12/12 (refusal naming Type.field incl. bare/deeper/generic/conn-only, list-only still filters, SKIP unchanged); targeted 64 passed, revert 2F → restore 2P; audit ok 5/5; ruff clean. Remedy judgment: refusal correct (applying consumer queryset would seed window semantics with no spec Decision).
    - Cleanup: Released workspace `hunt/h46` (both DSF_WS_ROOT keys); copies `fix-h46-hints` + `fix-h46-hints-verify` removed after landing `f018668e`; record/probes kept under `.work/evidence/build-v0-0-15-4-hunt/h46/` for closeout gc.
    - Iteration: 2026-12-25 later commit `be420a01f` corrects this item's test (a connection over a prefetch-hinted relation is refused, its list served); recorded here on this resumption.

- [x] django_strawberry_framework/optimizer/join_taxonomy.py
    - Status: no-bugs
    - docs/shadow/current/django_strawberry_framework__optimizer__join_taxonomy.stripped.py
    - docs/shadow/current/django_strawberry_framework__optimizer__join_taxonomy.overview.md
    - Prompt:
        - Use django_strawberry_framework/optimizer/join_taxonomy.py as the entry point. Read docs/shadow/current/django_strawberry_framework__optimizer__join_taxonomy.stripped.py and docs/shadow/current/django_strawberry_framework__optimizer__join_taxonomy.overview.md for baseline orientation, then hunt the connected live system and implement every confirmed root-cause fix.
    - Item: h47
    - Iteration: 2026-12-24 fresh Worker-1 dispatched; fix copy `fix-h47-join` only if a defect confirms.
    - Worker-1 pass 1: No bugs, no fix landed (record `.work/evidence/build-v0-0-15-4-hunt/h47/record-1.md`, audit ok 11/11 from records root; 356-field sweep 0 violations vs Django oracles; ForeignObject-through M2M candidate gated out — declaration refuses first by pinned design, no wire reach; draft copy discarded whole by Worker-0). Fresh Worker-2 pass 1 (`hunt/h47/verify-1`) dispatched to close the exempt-serve probe empirically.
    - Result: No bugs. Evidence: workspace `hunt/h47/hunt` + `hunt/h47/verify-1`; PG/sharded inapplicable by construction, floor unverified per records.
    - Verification: Passed. Expected-before-diagnosis: recorded in `.work/evidence/build-v0-0-15-4-hunt/h47/verify-1/expectation.md` (C1–C8) before the diagnosis was read. Evidence: sweep 357 fields 0 failures (hunt-20261224T182955-2c8f2c) + exempt probe6 8/8 with spy 0 classify calls on exempt serve (hunt-20261224T183021-402b15) + targeted 37 passed; audit ok 3/3; target digest identical all trees.
    - Cleanup: Released workspace `hunt/h47` (both DSF_WS_ROOT keys); record/probes kept under `.work/evidence/build-v0-0-15-4-hunt/h47/` for closeout gc; no files changed.
    - Iteration: 2026-12-25 stale — target `optimizer/join_taxonomy.py` digest moved after verification by `a6a95346c`; fresh Worker-2 re-verification queued (`hunt/h47/verify-2`) before the final gate.
    - Iteration: 2026-12-25 stale re-verification passed on current source (fresh Worker-2, `hunt/h47/verify-2`); no-bugs stands including the `a6a95346c` delta (verbatim `_partition_expr` inline, no behavioural drift).
    - Verification: Passed. Expected-before-diagnosis: expectation.md C1–C8 + D1–D6 (taxonomy kinds/windowable/resolve_ref/attach/lateral/refusal/zero-query/MTI-proxy-abstract; delta link-key naming both directions, abstract-base + shared-parent keys, correlation OuterRef naming, behavior-preserving taxonomy inline, live second-parent filter). Evidence: sweep hunt-20261226T064837-d666a6 (384 fields/121 models, 0 failures, bogus-ref control refused), delta probe hunt-20261226T064908-dd3521 (54 checks, second-parent NOT-hold controls, repeated/interleaved classify equal, 0 queries), probe6 hunt-20261226T065639-76ab2c (9/9, spy 0 classify calls on exempt serve, selected/__all__/consumer-selected declaration refusals), targeted tests hunt-20261226T065652-a90486 (61 passed); digests 8797c730 (taxonomy)/23b05c7b (predicates)/e70d75c8 (relations) identical records==slot-2 at bound HEAD 83a798b3. Audit ok 7/7.
    - Cleanup: Released workspace `hunt/h47`; no files changed; record/probes kept under `.work/evidence/build-v0-0-15-4-hunt/h47/` for closeout gc.

- [x] django_strawberry_framework/optimizer/lateral_fetch.py
    - Status: no-bugs
    - docs/shadow/current/django_strawberry_framework__optimizer__lateral_fetch.stripped.py
    - docs/shadow/current/django_strawberry_framework__optimizer__lateral_fetch.overview.md
    - Prompt:
        - Use django_strawberry_framework/optimizer/lateral_fetch.py as the entry point. Read docs/shadow/current/django_strawberry_framework__optimizer__lateral_fetch.stripped.py and docs/shadow/current/django_strawberry_framework__optimizer__lateral_fetch.overview.md for baseline orientation, then hunt the connected live system and implement every confirmed root-cause fix.
    - Item: h48
    - Iteration: 2026-12-24 fresh Worker-1 dispatched; fix copy `fix-h48-lateral` only if a defect confirms.
    - Worker-1 pass 1: No bugs, no fix copy (record `.work/evidence/build-v0-0-15-4-hunt/h48/record-1.md`, audit ok 10/10; 191-relation sweep + executed seek/per-parent parity probes + targeted 99 passed/4 PG-skipped; PG cell unverified, judged via facade parity). Fresh Worker-2 pass 1 (`hunt/h48/verify-1`) dispatched.
    - Result: No bugs. Evidence: workspace `hunt/h48/hunt` + `hunt/h48/verify-1`; PG execution unverified (docker absent), sharded inapplicable by construction per records.
    - Verification: Passed. Expected-before-diagnosis: recorded in `.work/evidence/build-v0-0-15-4-hunt/h48/verify-1/expectation.md` (C1–C10) before the diagnosis was read. Evidence: probes replayed matching (sweep/shapes/seek/real-path/recognizer) + independent per-parent vehicle 26/26 + targeted 99 passed/4 skipped at `hunt/h48/verify-1` (hunt-20261224T184703-135f72, hunt-20261224T185007-b226f8, hunt-20261224T185038-ea5c86); audit ok 8/8; digests identical clone==main. N1 upheld below gate adversarially (mechanism real, no public wrap→fetch mutation path).
    - Cleanup: Released workspace `hunt/h48` (both DSF_WS_ROOT keys); record/probes kept under `.work/evidence/build-v0-0-15-4-hunt/h48/` for closeout gc; no files changed.

- [x] django_strawberry_framework/optimizer/nested_fetch.py
    - Status: no-bugs
    - docs/shadow/current/django_strawberry_framework__optimizer__nested_fetch.stripped.py
    - docs/shadow/current/django_strawberry_framework__optimizer__nested_fetch.overview.md
    - Prompt:
        - Use django_strawberry_framework/optimizer/nested_fetch.py as the entry point. Read docs/shadow/current/django_strawberry_framework__optimizer__nested_fetch.stripped.py and docs/shadow/current/django_strawberry_framework__optimizer__nested_fetch.overview.md for baseline orientation, then hunt the connected live system and implement every confirmed root-cause fix.
    - Item: h49
    - Iteration: 2026-12-24 fresh Worker-1 dispatched; fix copy `fix-h49-nested` only if a defect confirms.
    - Worker-1 pass 1: No bugs, no fix copy (record `.work/evidence/build-v0-0-15-4-hunt/h49/record-1.md`, audit ok 7/7; probes 40/38/17 incl. warm-as-B sequence + targeted 65+110 passed; h46 walker lead replayed live and routed to the pending walker item). Fresh Worker-2 pass 1 (`hunt/h49/verify-1`) dispatched.
    - Result: No bugs. Evidence: workspace `hunt/h49/hunt` + `hunt/h49/verify-1`; PG/sharded/floor cells unverified per records.
    - Verification: Passed. Expected-before-diagnosis: recorded in `.work/evidence/build-v0-0-15-4-hunt/h49/verify-1/expectation.md` (C1–C10) before the diagnosis was read. Evidence: probe replays 40/40 + 38/38 + 17/17 with controls + independent warm-as-B attack 24/24 + targeted 65+99 passed at `hunt/h49/verify-1`; audit ok 8/8; target digest unchanged clone==main. Walker-lead routing agreed with destination corrected to h55 (`walker.py`; h53 is `selections.py`).
    - Cleanup: Released workspace `hunt/h49` (both DSF_WS_ROOT keys); record/probes kept under `.work/evidence/build-v0-0-15-4-hunt/h49/` for closeout gc; no files changed.

- [x] django_strawberry_framework/optimizer/nested_planner.py
    - Status: no-bugs
    - docs/shadow/current/django_strawberry_framework__optimizer__nested_planner.stripped.py
    - docs/shadow/current/django_strawberry_framework__optimizer__nested_planner.overview.md
    - Prompt:
        - Use django_strawberry_framework/optimizer/nested_planner.py as the entry point. Read docs/shadow/current/django_strawberry_framework__optimizer__nested_planner.stripped.py and docs/shadow/current/django_strawberry_framework__optimizer__nested_planner.overview.md for baseline orientation, then hunt the connected live system and implement every confirmed root-cause fix.
    - Item: h50
    - Iteration: 2026-12-24 fresh Worker-1 dispatched; fix copy `fix-h50-nested` only if a defect confirms.
    - Worker-1 pass 1: No bugs, no fix copy (record `.work/evidence/build-v0-0-15-4-hunt/h50/record-1.md`, audit ok 14/14; probes 46+18+9+13+2+4 incl. warm-as-A/B actor sequence + cross-branch oracle, targeted walker+advisory 372 + live relation-connections 287 passed; `WindowFetch.covers` child-filter lead routed to h51). Fresh Worker-2 pass 1 (`hunt/h50/verify-1`) dispatched.
    - Result: No bugs. Evidence: workspace `hunt/h50/hunt` + `hunt/h50/verify-1`; PG/sharded cells unverified per records.
    - Verification: Passed. Expected-before-diagnosis: recorded in `.work/evidence/build-v0-0-15-4-hunt/h50/verify-1/expectation.md` before reading the diagnosis. Evidence: replays 46/18/9/13/2/4 + targeted 372+287 with sole-FAIL controls, independent attack 27/27 (reverse-order cross-branch opt==plain==oracle, warm-as-B 5-step zero cross-tier leak, keyset forgery rejected, `last`-page byte-equal, h46 refusal spot-checked) at `hunt/h50/verify-1`; audit ok; depended digests unchanged through main drift 55c88454→ef619468. `covers` lead confirmed live-unreachable; routing to h51 stands.
    - Cleanup: Released workspace `hunt/h50` (both DSF_WS_ROOT keys); record/probes kept under `.work/evidence/build-v0-0-15-4-hunt/h50/` for closeout gc; no files changed.

- [x] django_strawberry_framework/optimizer/plans.py
    - Status: no-bugs
    - docs/shadow/current/django_strawberry_framework__optimizer__plans.stripped.py
    - docs/shadow/current/django_strawberry_framework__optimizer__plans.overview.md
    - Prompt:
        - Use django_strawberry_framework/optimizer/plans.py as the entry point. Read docs/shadow/current/django_strawberry_framework__optimizer__plans.stripped.py and docs/shadow/current/django_strawberry_framework__optimizer__plans.overview.md for baseline orientation, then hunt the connected live system and implement every confirmed root-cause fix.
    - Item: h51
    - Iteration: 2026-12-24 fresh Worker-1 dispatched; fix copy `fix-h51-plans` only if a defect confirms.
    - Worker-1 pass 1: No bugs, no fix copy (record `.work/evidence/build-v0-0-15-4-hunt/h51/record-1.md`, audit ok 8/8; probe1 unit 24/24 + control, probe2 live 11/11 incl. hook/consumer-Prefetch warm-as-B + raising-hook retry + targeted 144 passed; N3 routed to h50). Fresh Worker-2 pass 1 (`hunt/h51/verify-1`) dispatched.
    - Result: No bugs. Evidence: workspace `hunt/h51/hunt` + `hunt/h51/verify-1`; PG/sharded/floor cells unverified per records.
    - Verification: Passed. Expected-before-diagnosis: recorded in `.work/evidence/build-v0-0-15-4-hunt/h51/verify-1/expectation.md` before any replay. Evidence: replays 24/24 + 11/11 + 144 passed with sole-FAIL controls, independent attacks 14/14 unit (refusal-leak zero, accept-once, metadata-merge into finalized raises) + 16/16 live (divergent `to_attr` warm-as-other-actor, snapshots byte-identical) at `hunt/h51/verify-1`; audit ok 8/8; `plans.py` doc-only clone-vs-main diff (AST-identical). Below-gate N2 (merge into finalized) confirmed unreachable; N3 routing to h50 agreed.
    - Cleanup: Released workspace `hunt/h51` (both DSF_WS_ROOT keys); record/probes kept under `.work/evidence/build-v0-0-15-4-hunt/h51/` for closeout gc; no files changed.

- [x] django_strawberry_framework/optimizer/predicates.py
    - Status: no-bugs
    - docs/shadow/current/django_strawberry_framework__optimizer__predicates.stripped.py
    - docs/shadow/current/django_strawberry_framework__optimizer__predicates.overview.md
    - Prompt:
        - Use django_strawberry_framework/optimizer/predicates.py as the entry point. Read docs/shadow/current/django_strawberry_framework__optimizer__predicates.stripped.py and docs/shadow/current/django_strawberry_framework__optimizer__predicates.overview.md for baseline orientation, then hunt the connected live system and implement every confirmed root-cause fix.
    - Item: h52
    - Iteration: 2026-12-24 fresh Worker-1 dispatched; fix copy `fix-h52-predicate` only if a defect confirms.
    - Worker-1 pass 1: No bugs, no fix copy (record `.work/evidence/build-v0-0-15-4-hunt/h52/record-1.md`, audit ok 15/15; probe1 100/101 F9 below-gate, probe2 live 4/4, probe3 axes 7/7 + controls, targeted 26+16+24 passed; F9 `visible_value_path` compound note fail-closed/unreachable). Fresh Worker-2 pass 1 (`hunt/h52/verify-1`) dispatched.
    - Result: No bugs. Evidence: workspace `hunt/h52/hunt` + `hunt/h52/verify-1`; PG/sharded/floors unverified per records.
    - Verification: Passed. Expected-before-diagnosis: recorded in `.work/evidence/build-v0-0-15-4-hunt/h52/verify-1/expectation.md` (P1–P8) before reading the diagnosis. Evidence: replays matched exactly (100/101 sole F9, 4/4, 7/7, targeted 26+16+24), independent attack 15/15 (F9 only hand-built around exact-type marker; mis-sized `via` direct-call only; warm-as-B held; split-through at oracle parity) at `hunt/h52/verify-1`; audit ok 23/23; target digest clone==main throughout.
    - Cleanup: Released workspace `hunt/h52` (both DSF_WS_ROOT keys); record/probes kept under `.work/evidence/build-v0-0-15-4-hunt/h52/` for closeout gc; no files changed.
    - Iteration: 2026-12-25 stale — target `optimizer/predicates.py` digest moved after verification by `a6a95346c`; fresh Worker-2 re-verification queued (`hunt/h52/verify-2`) before the final gate.
    - Iteration: 2026-12-25 stale re-verification passed on current source (fresh Worker-2, `hunt/h52/verify-2`); no-bugs stands including the `a6a95346c` delta, F9 remains exact-type-hand-built only.
    - Verification: Passed. Expected-before-diagnosis: recorded in `.work/evidence/build-v0-0-15-4-hunt/h52/verify-2/expectation.md` (P1–P8 carried rows + delta rows D1–D6 link-named key, both directions) before any new probe run. Evidence: rebuilt probe1 32/33 sole-F9 (`got=title`, exact-type hand-built only; subclass/wire shapes None) at `hunt/h52/verify-2` (`hunt-20261226T070144-4c8c35`, control `hunt-20261226T070155-7cc862`); delta probe 24/24 (`hunt-20261226T070357-2d8241`, control `hunt-20261226T070411-5c8401`); targeted via heavy 25+16+24+21 passed; audit ok 15/15; digests `predicates.py` `23b05c7b...` clone==workspace==shared.
    - Cleanup: Released workspace `hunt/h52`; no files changed; record/probes kept under `.work/evidence/build-v0-0-15-4-hunt/h52/` for closeout gc.

- [x] django_strawberry_framework/optimizer/selections.py
    - Status: no-bugs
    - docs/shadow/current/django_strawberry_framework__optimizer__selections.stripped.py
    - docs/shadow/current/django_strawberry_framework__optimizer__selections.overview.md
    - Prompt:
        - Use django_strawberry_framework/optimizer/selections.py as the entry point. Read docs/shadow/current/django_strawberry_framework__optimizer__selections.stripped.py and docs/shadow/current/django_strawberry_framework__optimizer__selections.overview.md for baseline orientation, then hunt the connected live system and implement every confirmed root-cause fix.
    - Item: h53
    - Iteration: 2026-12-24 fresh Worker-1 dispatched; fix copy `fix-h53-selection` only if a defect confirms.
    - Worker-1 pass 1: No bugs, no fix copy (record `.work/evidence/build-v0-0-15-4-hunt/h53/record-1.md`, audit ok 5/5; probe1 69/69 + control, probe2 live 17/17 + control, targeted 21 passed; memo-scope/warm-as-B exact). Fresh Worker-2 pass 1 (`hunt/h53/verify-1`) dispatched.
    - Result: No bugs. Evidence: workspace `hunt/h53/hunt` + `hunt/h53/verify-1`; PG/sharded/floors inapplicable, live async unverified per records.
    - Verification: Passed. Expected-before-diagnosis: recorded in `.work/evidence/build-v0-0-15-4-hunt/h53/verify-1/expectation.md` (C1–C8, A1–A8) before opening the diagnosis. Evidence: replays 69/69 + 17/17 + 21 passed with sole-FAIL controls, independent probe 11/11 (five alternating live executions exact, frameless stamp freshness, failed-convert unmemoized, clones leave originals unmutated, interleaved asyncio frame isolation) at `hunt/h53/verify-1`; audit ok 8/8; target blob identical clone==main==baseline.
    - Cleanup: Released workspace `hunt/h53` (both DSF_WS_ROOT keys); record/probes kept under `.work/evidence/build-v0-0-15-4-hunt/h53/` for closeout gc; no files changed.

- [x] django_strawberry_framework/optimizer/single_parent_fetch.py
    - Status: no-bugs
    - docs/shadow/current/django_strawberry_framework__optimizer__single_parent_fetch.stripped.py
    - docs/shadow/current/django_strawberry_framework__optimizer__single_parent_fetch.overview.md
    - Prompt:
        - Use django_strawberry_framework/optimizer/single_parent_fetch.py as the entry point. Read docs/shadow/current/django_strawberry_framework__optimizer__single_parent_fetch.stripped.py and docs/shadow/current/django_strawberry_framework__optimizer__single_parent_fetch.overview.md for baseline orientation, then hunt the connected live system and implement every confirmed root-cause fix.
    - Item: h54
    - Iteration: 2026-12-24 fresh Worker-1 dispatched; fix copy `fix-h54-single` only if a defect confirms.
    - Worker-1 pass 1: No bugs, no fix copy (record `.work/evidence/build-v0-0-15-4-hunt/h54/record-1.md`, audit ok 6/6; probe1 55/55 + control, probe2 live 10/10 incl. warm-as-B staff/anon toggle + control, targeted 47 passed; PG/sharded/async unverified). Fresh Worker-2 pass 1 (`hunt/h54/verify-1`) dispatched.
    - Result: No bugs. Evidence: workspace `hunt/h54/hunt` + `hunt/h54/verify-1`; PG/sharded/async unverified per records.
    - Verification: Passed. Expected-before-diagnosis: recorded in `.work/evidence/build-v0-0-15-4-hunt/h54/verify-1/expectation.md` before reading the diagnosis. Evidence: replays 55/55 + 10/10 + 47 passed with sole-FAIL controls, independent attacks clean (reverse warm-as-B anon-first 5/5, eligibility flip on reused entry, own-shape nullable `to_field` parity, interruption at three seams leaves cache unset + retry) at `hunt/h54/verify-1`; audit ok 14/14; target digest clone==main==baseline.
    - Cleanup: Released workspace `hunt/h54` (both DSF_WS_ROOT keys); record/probes kept under `.work/evidence/build-v0-0-15-4-hunt/h54/` for closeout gc; no files changed.

- [x] django_strawberry_framework/optimizer/walker.py
    - Status: no-bugs
    - docs/shadow/current/django_strawberry_framework__optimizer__walker.stripped.py
    - docs/shadow/current/django_strawberry_framework__optimizer__walker.overview.md
    - Prompt:
        - Use django_strawberry_framework/optimizer/walker.py as the entry point. Read docs/shadow/current/django_strawberry_framework__optimizer__walker.stripped.py and docs/shadow/current/django_strawberry_framework__optimizer__walker.overview.md for baseline orientation, then hunt the connected live system and implement every confirmed root-cause fix.
    - Item: h55
    - Iteration: 2026-12-24 fresh Worker-1 dispatched (owns the h46/h49 routed walker lead); fix copy `fix-h55-walker` only if a defect confirms.
    - Worker-1 pass 1: No bugs, no fix copy (record `.work/evidence/build-v0-0-15-4-hunt/h55/record-1.md`, audit ok 6/6; routed lead refuted — hinted outcome byte-identical to manual `prefetch_related` with the same `Prefetch`, README supplies-rows row governs; probes 8/8 + 6/6 + 5/5 with controls, targeted 277+1 passed). Fresh Worker-2 pass 1 (`hunt/h55/verify-1`) dispatched.
    - Result: No bugs. Routed h46/h49 lead adjudicated not-a-defect (hinted outcome == manual Django `prefetch_related` with the same `Prefetch`; README supplies-rows row governs). Evidence: workspace `hunt/h55/hunt` + `hunt/h55/verify-1`; PG/sharded/async/floors unverified per records.
    - Verification: Passed. Expected-before-diagnosis: recorded in `.work/evidence/build-v0-0-15-4-hunt/h55/verify-1/expectation.md` before reading the diagnosis. Evidence: replays 8/8 + 6/6 + 5/5 + 277+1 with sole-FAIL control, independent attack 7/7 (non-null/nullable twins hinted==manual, hint∩hook both directions, warm mutation 3 flips size 0, mid-walk raise retry clean) at `hunt/h55/verify-1`; audit binds 13/13; walker diff baseline..main is docstring/elision-helper only.
    - Cleanup: Released workspace `hunt/h55` (both DSF_WS_ROOT keys); record/probes kept under `.work/evidence/build-v0-0-15-4-hunt/h55/` for closeout gc; no files changed.

- [x] django_strawberry_framework/orders/base.py
    - Status: no-bugs
    - docs/shadow/current/django_strawberry_framework__orders__base.stripped.py
    - docs/shadow/current/django_strawberry_framework__orders__base.overview.md
    - Prompt:
        - Use django_strawberry_framework/orders/base.py as the entry point. Read docs/shadow/current/django_strawberry_framework__orders__base.stripped.py and docs/shadow/current/django_strawberry_framework__orders__base.overview.md for baseline orientation, then hunt the connected live system and implement every confirmed root-cause fix.
    - Item: h56
    - Iteration: 2026-12-24 fresh Worker-1 dispatched; fix copy `fix-h56-base` only if a defect confirms.
    - Worker-1 pass 1: No bugs, no fix copy (record `.work/evidence/build-v0-0-15-4-hunt/h56/record-1.md`, audit ok 7/7; probes 29+29+29+13 with sole-FAIL control, targeted 344+70 passed; factory→path h73-N1 regression refuted). Fresh Worker-2 pass 1 (`hunt/h56/verify-1`) dispatched.
    - Result: No bugs. Evidence: workspace `hunt/h56/hunt` + `hunt/h56/verify-1`; PG/sharded unverified/inapplicable per records.
    - Verification: Passed. Expected-before-diagnosis: recorded in `.work/evidence/build-v0-0-15-4-hunt/h56/verify-1/expectation.md` before reading the diagnosis. Evidence: replays 29+29+29+13 + targeted 344+70 with sole-FAIL control, independent attack 27/27 (post-freeze swap refused, factory refusal every-read, raising factory stores nothing, novel wire fields rejected, reverse HTTP flips exact) at `hunt/h56/verify-1`; audit ok; target digest clone==main.
    - Cleanup: Released workspace `hunt/h56` (both DSF_WS_ROOT keys); record/probes kept under `.work/evidence/build-v0-0-15-4-hunt/h56/` for closeout gc; no files changed.

- [x] django_strawberry_framework/orders/factories.py
    - Status: fixed-low
    - docs/shadow/current/django_strawberry_framework__orders__factories.stripped.py
    - docs/shadow/current/django_strawberry_framework__orders__factories.overview.md
    - Prompt:
        - Use django_strawberry_framework/orders/factories.py as the entry point. Read docs/shadow/current/django_strawberry_framework__orders__factories.stripped.py and docs/shadow/current/django_strawberry_framework__orders__factories.overview.md for baseline orientation, then hunt the connected live system and implement every confirmed root-cause fix.
    - Item: h57
    - Iteration: 2026-12-24 fresh Worker-1 dispatched; fix copy `fix-h57-factories` only if a defect confirms.
    - Worker-1 pass 1: Fixed Low, fix copy `fix-h57-factories` gated PASS (26/26), pin `refs/work/fix-h57-factories/save-1` (record `.work/evidence/build-v0-0-15-4-hunt/h57/record-1.md`, audit ok from shared cwd; probes before/after lever reads + controls, focused 36+5 passed). Defect: `_member_lever` named a bare listed/declared lever for `get_fields()`-override-published members, so the collision refusal's remedy was unfollowable (spec-051 Decision 4). Shared checkout verified clean at acceptance (empty `git status --porcelain`; main `d90cbdbf5`). Fresh Worker-2 pass 1 (`hunt/h57/verify-1`) dispatched.
    - Result: Fixed Low `78b958d40`. `OrderArgumentsFactory._member_lever` named a bare listed/declared lever for members a consumer `OrderSet.get_fields()` override adds/replaces, so the `DjangoSchema` collision refusal's remedy was unfollowable; it now names `CONSTRUCTED_MEMBER` first via `<Qualname>.get_fields()` with base sources in `also` (shared clause in `utils/inputs.py` made family-neutral; filter `via` carries `.get_filters()`), spec-051 + GLOSSARY updated; permanent tests 4 schema-tier + 1 lever-tier. Connected dangling-lazy lead recorded for h98 (`utils/inputs.py`), not fixed here.
    - Verification: Passed. Expected-before-diagnosis: recorded in `.work/evidence/build-v0-0-15-4-hunt/h57/verify-1/expectation.md` before reading the diagnosis. Evidence: before-state defect reproduced exactly (12/17 attack failing A1a-c/A3), after-state 17/17 incl. remedy-followability to a built schema + filter-twin byte-identical + revert proof (baseline prod → 4 failed/1 passed; pin → 5 passed), focused 38 passed at `hunt/h57/verify-1`; audit ok 16/16.
    - Cleanup: Landed and committed `78b958d40` (8 paths); released workspace `hunt/h57` (both DSF_WS_ROOT keys), removed fix copy `fix-h57-factories`; record/probes kept under `.work/evidence/build-v0-0-15-4-hunt/h57/` for closeout gc.
    - Iteration: 2026-12-27 the dangling-lazy lead was fixed under h98 (`46addd036`).

- [x] django_strawberry_framework/orders/finalizer.py
    - Status: no-bugs
    - docs/shadow/current/django_strawberry_framework__orders__finalizer.stripped.py
    - docs/shadow/current/django_strawberry_framework__orders__finalizer.overview.md
    - Prompt:
        - Use django_strawberry_framework/orders/finalizer.py as the entry point. Read docs/shadow/current/django_strawberry_framework__orders__finalizer.stripped.py and docs/shadow/current/django_strawberry_framework__orders__finalizer.overview.md for baseline orientation, then hunt the connected live system and implement every confirmed root-cause fix.
    - Item: h58
    - Iteration: 2026-12-24 fresh Worker-1 dispatched; fix copy `fix-h58-finalizer` only if a defect confirms.
    - Worker-1 pass 1: No bugs, no fix copy (record `.work/evidence/build-v0-0-15-4-hunt/h58/record-1.md`, audit ok 3/3; probes CTL/S/P-A..G with pinned refusals as reach controls + oracle 70 passed; unwired-target ImportError escape is a robustness row, fails loud/publishes nothing). Fresh Worker-2 pass 1 (`hunt/h58/verify-1`) dispatched.
    - Result: No bugs. Evidence: workspace `hunt/h58/hunt` + `hunt/h58/verify-1`; PG/sharded inapplicable by construction per records.
    - Verification: Passed. Expected-before-diagnosis: recorded in `.work/evidence/build-v0-0-15-4-hunt/h58/verify-1/expectation.md` (C1–C10, A1–A8) from `finalizer.py:44` alone before opening the diagnosis. Evidence: replays byte-identical + oracle 70 passed, independent attacks clean (unwired ImportError escapes raw nothing published — robustness adjudication agreed; retry-after-repair; post-finalize swap refused at apply; cycles terminate) at `hunt/h58/verify-1`; audit ok (3 + 8 run ids); main drifted mid-verify (finalizer now `cbf55704…`), slot stayed pinned to recorded code.
    - Cleanup: Released workspace `hunt/h58` (both DSF_WS_ROOT keys); record/probes kept under `.work/evidence/build-v0-0-15-4-hunt/h58/` for closeout gc; no files changed.

- [x] django_strawberry_framework/orders/inputs.py
    - Status: fixed-low
    - docs/shadow/current/django_strawberry_framework__orders__inputs.stripped.py
    - docs/shadow/current/django_strawberry_framework__orders__inputs.overview.md
    - Prompt:
        - Use django_strawberry_framework/orders/inputs.py as the entry point. Read docs/shadow/current/django_strawberry_framework__orders__inputs.stripped.py and docs/shadow/current/django_strawberry_framework__orders__inputs.overview.md for baseline orientation, then hunt the connected live system and implement every confirmed root-cause fix.
    - Item: h59
    - Iteration: 2026-12-24 fresh Worker-1 dispatched; fix copy `fix-h59-inputs` only if a defect confirms.
    - Worker-1 pass 1: Fixed Low, fix copy `fix-h59-inputs` gated PASS, pin `refs/work/fix-h59-inputs/save-1` (record `.work/evidence/build-v0-0-15-4-hunt/h59/record-1.md`, audit ok 3/3; probes + before/after tests 6/6, owner file 71/71, basedpyright clean). Defect: `_get_concrete_field_names_for_order` guard admitted bare `models.Model` (no `_meta`), detonation raw `AttributeError` instead of promised `ConfigurationError`; guard now also requires `_meta` via `mro_attr`. Fresh Worker-2 pass 1 (`hunt/h59/verify-1`) dispatched.
    - Result: Fixed Low `0e978eb01`. The sweep guard also requires the `_meta` metadata via `introspection.mro_attr` (message unchanged, abstract subclasses still admitted via pinned control); adjacent root-`Model` leaks in `utils/relations.py`/`sets_mixins.py`/`filters/sets.py` recorded for their owning items, not fixed here.
    - Verification: Passed. Expected-before-diagnosis: recorded in `.work/evidence/build-v0-0-15-4-hunt/h59/verify-1/expectation.md` before reading the diagnosis. Evidence: before-state raw `AttributeError` reproduced, after-state typed `ConfigurationError` with abstract/concrete lists byte-identical, independent attacks clean (proxy/shapes, adjacent leaks confirmed untouched), 6/6 + 71/71 + basedpyright 0 at `hunt/h59/verify-1`; audit ok 8/8.
    - Cleanup: Landed and committed `0e978eb01` (2 paths); released workspace `hunt/h59` (both DSF_WS_ROOT keys), removed fix copy `fix-h59-inputs`; record/probes kept under `.work/evidence/build-v0-0-15-4-hunt/h59/` for closeout gc.

- [x] django_strawberry_framework/orders/sets.py
    - Status: fixed-low
    - docs/shadow/current/django_strawberry_framework__orders__sets.stripped.py
    - docs/shadow/current/django_strawberry_framework__orders__sets.overview.md
    - Prompt:
        - Use django_strawberry_framework/orders/sets.py as the entry point. Read docs/shadow/current/django_strawberry_framework__orders__sets.stripped.py and docs/shadow/current/django_strawberry_framework__orders__sets.overview.md for baseline orientation, then hunt the connected live system and implement every confirmed root-cause fix.
    - Item: h60
    - Iteration: 2026-12-24 fresh Worker-1 dispatched; fix copy `fix-h60-sets` only if a defect confirms.
    - Worker-1 pass 1: Fixed Low, fix copy `fix-h60-sets` gated PASS (26 checks), pin `refs/work/fix-h60-sets/save-1` (record `.work/evidence/build-v0-0-15-4-hunt/h60/record-1.md`, audit ok 5 cited runs; reverted-hunk proof: new test fails at async assert pre-fix, 19 passed post-fix). Defect D2: `apply_async` silently drops ordering when a `get_flat_orders` override returns a one-shot iterable (`_prepared_orderings` unmaterialized, async enumerates twice) — spec-028 Decision 8 parity; fix materializes once. D1 (cached-dict identity) judged not-a-defect per pinned test. Fresh Worker-2 pass 1 (`hunt/h60/verify-1`) dispatched.
    - Result: Fixed Low `3bfd74e16`. `_prepared_orderings` materializes the seam result once (`list(cls.get_flat_orders(...))`), restoring sync/async parity for one-shot overrides; permanent test `test_orderset_apply_both_colorings_order_with_a_one_shot_flat_orders_override`.
    - Verification: Passed. Expected-before-diagnosis: recorded in `.work/evidence/build-v0-0-15-4-hunt/h60/verify-1/expectation.md` before reading the diagnosis. Evidence: pre-fix parity break reproduced on genexp/iterator shapes, post-fix parity on five shapes incl. empty one-shot, reverted-hunk → new test fails at async assert only, restored → 19 passed at `hunt/h60/verify-1`; audit ok both records; D1 not-a-defect concurred. (Save-1 pin is `37b74a8d…`; `b3ac58cc…` was the parent pin.)
    - Cleanup: Landed and committed `3bfd74e16` (2 paths); released workspace `hunt/h60` (both DSF_WS_ROOT keys), removed fix copies `fix-h60-sets` + `fix-h60-sets-verify`; record/probes kept under `.work/evidence/build-v0-0-15-4-hunt/h60/` for closeout gc.

- [x] django_strawberry_framework/permissions.py
    - Status: fixed-low
    - docs/shadow/current/django_strawberry_framework__permissions.stripped.py
    - docs/shadow/current/django_strawberry_framework__permissions.overview.md
    - Prompt:
        - Use django_strawberry_framework/permissions.py as the entry point. Read docs/shadow/current/django_strawberry_framework__permissions.stripped.py and docs/shadow/current/django_strawberry_framework__permissions.overview.md for baseline orientation, then hunt the connected live system and implement every confirmed root-cause fix.
    - Item: h61
    - Iteration: 2026-12-24 fresh Worker-1 dispatched; fix copy `fix-h61-permissio` only if a defect confirms.
    - Worker-1 pass 1: Fixed Low, fix copy `fix-h61-permissio` gated PASS (26/26), pin `refs/work/fix-h61-permissio/save-1` (record `.work/evidence/build-v0-0-15-4-hunt/h61/record-1.md`; probes 1–4/3b with positive controls, permanent test pre-fix fail/post-fix pass with 8 neighbor nodes). Defect: `aapply_cascade_permissions` left `_cascade_state` installed in the awaiting task on mid-walk cancellation (asgiref `_restore_context` copies in-flight frames), false cycle errors on later same-root cascades; fix snapshots/restores on `BaseException`. No fail-open shape found; sharded/PG unverified. Fresh Worker-2 pass 1 (`hunt/h61/verify-1`) dispatched.
    - Result: Fixed Low `54f5510ed`. `aapply_cascade_permissions` snapshots `_cascade_state.get()` before the `sync_to_async` await and restores it on `BaseException` (incl. `CancelledError`) before re-raising; docstrings state the cancellation restore; permanent test `test_aapply_cancelled_mid_walk_restores_task_traversal_state`.
    - Verification: Passed. Expected-before-diagnosis: recorded in `.work/evidence/build-v0-0-15-4-hunt/h61/verify-1/expectation.md` (C1–C14/A1–A10) before reading the diagnosis. Evidence: before-state false-cycle reproduced on verifier's own probe, after-state clean, revert/restore proof (1 failed → 1 passed), independent attacks 10/10 (second-edge cancel, cancel-loops, warm staff/anon no fail-open, genuine cycle still path-rich) at `hunt/h61/verify-1`; audit ok 10/10.
    - Cleanup: Landed and committed `54f5510ed` (2 paths); released workspace `hunt/h61` (both DSF_WS_ROOT keys), removed fix copies `fix-h61-permissio` + `fix-h61-permissio-verify`; record/probes kept under `.work/evidence/build-v0-0-15-4-hunt/h61/` for closeout gc.

- [x] django_strawberry_framework/registry.py
    - Status: no-bugs
    - docs/shadow/current/django_strawberry_framework__registry.stripped.py
    - docs/shadow/current/django_strawberry_framework__registry.overview.md
    - Prompt:
        - Use django_strawberry_framework/registry.py as the entry point. Read docs/shadow/current/django_strawberry_framework__registry.stripped.py and docs/shadow/current/django_strawberry_framework__registry.overview.md for baseline orientation, then hunt the connected live system and implement every confirmed root-cause fix.
    - Item: h62
    - Iteration: 2026-12-25 fresh Worker-1 dispatched; fix copy `fix-h62-registry` only if a defect confirms.
    - Worker-1 pass 1: No bugs, no fix copy (record `.work/evidence/build-v0-0-15-4-hunt/h62/record-1.md`, audit ok 6/6; pytest control 64 passed + probes 1–5 with positive controls; teardown-starvation mechanisms gate-failed as robustness notes). Fresh Worker-2 pass 1 (`hunt/h62/verify-1`) dispatched.
    - Result: No bugs. Evidence: workspace `hunt/h62/hunt` + `hunt/h62/verify-1`; PG/sharded inapplicable by construction per records.
    - Verification: Passed. Expected-before-diagnosis: recorded in `.work/evidence/build-v0-0-15-4-hunt/h62/verify-1/expectation.md` before reading the diagnosis. Evidence: replays matched line-for-line + 64 passed, independent attacks clean (full lifecycle cycle, teardown-failure retention/retry, GlobalID sentinel identity) at `hunt/h62/verify-1`; audit ok 7/7 (verify) and 6/6 (Worker-1, its own base); target blob identical clone==main.
    - Cleanup: Released workspace `hunt/h62` (both DSF_WS_ROOT keys); record/probes kept under `.work/evidence/build-v0-0-15-4-hunt/h62/` for closeout gc; no files changed.

- [x] django_strawberry_framework/relay.py
    - Status: fixed-low
    - docs/shadow/current/django_strawberry_framework__relay.stripped.py
    - docs/shadow/current/django_strawberry_framework__relay.overview.md
    - Prompt:
        - Use django_strawberry_framework/relay.py as the entry point. Read docs/shadow/current/django_strawberry_framework__relay.stripped.py and docs/shadow/current/django_strawberry_framework__relay.overview.md for baseline orientation, then hunt the connected live system and implement every confirmed root-cause fix.
    - Item: h63
    - Iteration: 2026-12-25 fresh Worker-1 dispatched; fix copy `fix-h63-relay` only if a defect confirms.
    - Worker-1 pass 1: Fixed Low, fix copy `fix-h63-relay` gated PASS (26/26), pin `refs/work/fix-h63-relay/save-1` (record `.work/evidence/build-v0-0-15-4-hunt/h63/record-1.md`, audit ok 6/6; probes 1–4b on current main, whole node-field file 50 passed, revert-proof 4 failed pre-fix). Defect: `_check_and_stamp_nodes` materialized `resolve_nodes` result unguarded — non-iterable return died bare `TypeError` instead of named `ConfigurationError`; fix guards `iter(result)`. Sharded/PG unverified. Fresh Worker-2 pass 1 (`hunt/h63/verify-1`) dispatched.
    - Result: Fixed Low `ff0cc837e`. `_check_and_stamp_nodes` guards `iter(result)` and raises a chained `ConfigurationError` naming type + 1:1 contract; generator-internal `TypeError`s still propagate as the consumer's own; permanent test `test_non_iterable_resolve_nodes_return_is_a_configuration_error` (both factories).
    - Verification: Passed. Expected-before-diagnosis: recorded in `.work/evidence/build-v0-0-15-4-hunt/h63/verify-1/expectation.md` before reading the diagnosis. Evidence: pre-fix bare `TypeError` reproduced (None/int/object(), single+batch) with wrong-length control, post-fix named refusal, generator `TypeError` preserved raw pre/post, warm admin→guest→admin holds, new nodes 2 passed / reverted 2 failed, whole file 48 passed at `hunt/h63/verify-1`; audit ok both records.
    - Cleanup: Landed and committed `ff0cc837e` (2 paths); released workspace `hunt/h63` (both DSF_WS_ROOT keys), removed fix copy `fix-h63-relay`; record/probes kept under `.work/evidence/build-v0-0-15-4-hunt/h63/` for closeout gc.

- [x] django_strawberry_framework/resource_policy.py
    - Status: fixed-low
    - docs/shadow/current/django_strawberry_framework__resource_policy.stripped.py
    - docs/shadow/current/django_strawberry_framework__resource_policy.overview.md
    - Prompt:
        - Use django_strawberry_framework/resource_policy.py as the entry point. Read docs/shadow/current/django_strawberry_framework__resource_policy.stripped.py and docs/shadow/current/django_strawberry_framework__resource_policy.overview.md for baseline orientation, then hunt the connected live system and implement every confirmed root-cause fix.
    - Item: h64
    - Iteration: 2026-12-25 fresh Worker-1 dispatched; fix copy `fix-h64-resource` only if a defect confirms.
    - Worker-1 pass 1: Fixed Low, fix copy `fix-h64-resource` gated PASS (26/26), pin `refs/work/fix-h64-resource/save-1` (record `.work/evidence/build-v0-0-15-4-hunt/h64/record-1.md`, audit ok; probes with positive controls 6/6, new tests 5 failed pre-fix / 4 retained pass, neighbourhood 42 passed). Defect: `bounded_rows`/`bounded_rows_async` detonated raw `TypeError` on a manager a collection resolver produced (C8/spec-047 contract); fix coerces via `normalize_query_source` / `manager_queryset_async`. Fresh Worker-2 pass 1 (`hunt/h64/verify-1`) dispatched.
    - Result: Fixed Low `2c05084dd`. `_windowed_rows` coerces via `normalize_query_source`; `_windowed_rows_async` via `manager_queryset_async` in a worker before the sync fall-back; Manager overloads added, spec-047 clause updated; unit + live HTTP tests (`managerRows` exactly 1 of 3 under `max_list_rows=1`).
    - Verification: Passed. Expected-before-diagnosis: recorded in `.work/evidence/build-v0-0-15-4-hunt/h64/verify-1/expectation.md` before reading the diagnosis. Evidence: before-state raw `TypeError` reproduced sync/async plain+related, after-state 4 retained tests + neighbourhood 52 passed, independent attacks clean (custom manager filter/order kept, bound sweep never exceeded, SQL `LIMIT` on manager path, degraded manager typed refusal) at `hunt/h64/verify-1`; audit ok 6/6.
    - Cleanup: Landed and committed `2c05084dd` (4 paths); released workspace `hunt/h64` (both DSF_WS_ROOT keys), removed fix copy `fix-h64-resource`; record/probes kept under `.work/evidence/build-v0-0-15-4-hunt/h64/` for closeout gc.

- [x] django_strawberry_framework/rest_framework/accessors.py
    - Status: no-bugs
    - docs/shadow/current/django_strawberry_framework__rest_framework__accessors.stripped.py
    - docs/shadow/current/django_strawberry_framework__rest_framework__accessors.overview.md
    - Prompt:
        - Use django_strawberry_framework/rest_framework/accessors.py as the entry point. Read docs/shadow/current/django_strawberry_framework__rest_framework__accessors.stripped.py and docs/shadow/current/django_strawberry_framework__rest_framework__accessors.overview.md for baseline orientation, then hunt the connected live system and implement every confirmed root-cause fix.
    - Item: h65
    - Iteration: 2026-12-25 fresh Worker-1 dispatched; fix copy `fix-h65-accessors` only if a defect confirms.
    - Worker-1 pass 1: No bugs, no fix copy (record `.work/evidence/build-v0-0-15-4-hunt/h65/record-1.md`, audit ok 7/7; probes 1–3 with controls + targeted 6 passed incl. live HTTP; K1 shared-dict detonation disproved as pure-DRF, K2 lazy-parent routed to h66 seam). Fresh Worker-2 pass 1 (`hunt/h65/verify-1`) dispatched.
    - Result: No bugs. Evidence: workspace `hunt/h65/hunt` + `hunt/h65/verify-1`; PG/sharded inapplicable by construction per records.
    - Verification: Passed. Expected-before-diagnosis: recorded in `.work/evidence/build-v0-0-15-4-hunt/h65/verify-1/expectation.md` (C1–C11 + 8 axes) before reading the diagnosis. Evidence: replays 26+7+4 probes + targeted 6 passed, independent probe 9/9 (K1 detonates in pure DRF with accessors unimported; K2 crashes only at converter seam; `choices_of` copy isolation both directions) at `hunt/h65/verify-1`; audit ok both records; target digest clone==main==copy.
    - Cleanup: Released workspace `hunt/h65` (both DSF_WS_ROOT keys); record/probes kept under `.work/evidence/build-v0-0-15-4-hunt/h65/` for closeout gc; no files changed.

- [x] django_strawberry_framework/rest_framework/hook_context.py
    - Status: no-bugs
    - docs/shadow/current/django_strawberry_framework__rest_framework__hook_context.stripped.py
    - docs/shadow/current/django_strawberry_framework__rest_framework__hook_context.overview.md
    - Prompt:
        - Use django_strawberry_framework/rest_framework/hook_context.py as the entry point. Read docs/shadow/current/django_strawberry_framework__rest_framework__hook_context.stripped.py and docs/shadow/current/django_strawberry_framework__rest_framework__hook_context.overview.md for baseline orientation, then hunt the connected live system and implement every confirmed root-cause fix.
    - Item: h66
    - Iteration: 2026-12-25 fresh Worker-1 dispatched; fix copy `fix-h66-hook` only if a defect confirms.
    - Worker-1 pass 1: No bugs, no fix copy (record `.work/evidence/build-v0-0-15-4-hunt/h66/record-1.md`, audit ok 2/2; probe1 unit adversaries + probe2 live HTTP incl. warm A/B/create sequence, denial/hidden zero-hook, cancel rollback; async/sharded/PG unverified). Fresh Worker-2 pass 1 (`hunt/h66/verify-1`) dispatched.
    - Result: No bugs. Evidence: workspace `hunt/h66/hunt` + `hunt/h66/verify-1`; async/sharded/PG unverified per records.
    - Verification: Passed. Expected-before-diagnosis: recorded in `.work/evidence/build-v0-0-15-4-hunt/h66/verify-1/expectation.md` before reading the diagnosis. Evidence: replays identical (23 + 15 CASE lines) + oracle node passed, independent attacks clean (reverse warm create→B→A distinct objects, `pks_match` canonical 8/8, frozen mutation raises with rollback, cancel-between-hooks fresh next context) at `hunt/h66/verify-1`; audit ok 9/9; target digest clone==main.
    - Cleanup: Released workspace `hunt/h66` (both DSF_WS_ROOT keys); record/probes kept under `.work/evidence/build-v0-0-15-4-hunt/h66/` for closeout gc; no files changed.

- [x] django_strawberry_framework/rest_framework/inputs.py
    - Status: no-bugs
    - docs/shadow/current/django_strawberry_framework__rest_framework__inputs.stripped.py
    - docs/shadow/current/django_strawberry_framework__rest_framework__inputs.overview.md
    - Prompt:
        - Use django_strawberry_framework/rest_framework/inputs.py as the entry point. Read docs/shadow/current/django_strawberry_framework__rest_framework__inputs.stripped.py and docs/shadow/current/django_strawberry_framework__rest_framework__inputs.overview.md for baseline orientation, then hunt the connected live system and implement every confirmed root-cause fix.
    - Item: h67
    - Iteration: 2026-12-25 fresh Worker-1 dispatched; fix copy `fix-h67-inputs` only if a defect confirms.
    - Worker-1 pass 1: No bugs, no fix copy (record `.work/evidence/build-v0-0-15-4-hunt/h67/record-1.md`, audit ok 6/6; probes 1–3 + targeted 31 + live HTTP 4 passed; DRF-absent/floor cells unverified with reasons). Fresh Worker-2 pass 1 (`hunt/h67/verify-1`) dispatched.
    - Result: No bugs. Evidence: workspace `hunt/h67/hunt` + `hunt/h67/verify-1`; DRF-absent/floor cells unverified per records.
    - Verification: Passed. Expected-before-diagnosis: recorded in `.work/evidence/build-v0-0-15-4-hunt/h67/verify-1/expectation.md` (C1–C14) before opening the diagnosis. Evidence: replays reproduced (48/26/8 cases + 31 + 4 passed), independent attacks clean (5-chain builds/6 raises, own A→B→C→A cycle refuses, renamed-source PK exclusion, clear→rebuild stable names, mid-walk failure clean retry) at `hunt/h67/verify-1`; audit ok both records; digests check out (baseline delta only `fields_ordered=True`).
    - Cleanup: Released workspace `hunt/h67` (both DSF_WS_ROOT keys); record/probes kept under `.work/evidence/build-v0-0-15-4-hunt/h67/` for closeout gc; no files changed.

- [x] django_strawberry_framework/rest_framework/resolvers.py
    - Status: fixed-low
    - docs/shadow/current/django_strawberry_framework__rest_framework__resolvers.stripped.py
    - docs/shadow/current/django_strawberry_framework__rest_framework__resolvers.overview.md
    - Prompt:
        - Use django_strawberry_framework/rest_framework/resolvers.py as the entry point. Read docs/shadow/current/django_strawberry_framework__rest_framework__resolvers.stripped.py and docs/shadow/current/django_strawberry_framework__rest_framework__resolvers.overview.md for baseline orientation, then hunt the connected live system and implement every confirmed root-cause fix.
    - Item: h68
    - Iteration: 2026-12-25 fresh Worker-1 dispatched; fix copy `fix-h68-resolvers` only if a defect confirms.
    - Worker-1 pass 1: Fixed Low, fix copy `fix-h68-resolvers` gated PASS (26/26), pin `refs/work/fix-h68-resolvers/save-1` (record `.work/evidence/build-v0-0-15-4-hunt/h68/record-1.md`, audit ok 10/10; probes + controls 15 passed, after-fix 10 passed, revert-proof 4/4 new failed). Defect: `_scope_specs_over_serializer` raw `KeyError`/`AttributeError` when runtime `get_fields()` drops a recorded relation field instead of promised `ConfigurationError`; fix routes lookups through `_runtime_field` helper. Fresh Worker-2 pass 1 (`hunt/h68/verify-1`) dispatched.
    - Result: Fixed Low `343e81a85`. New `_runtime_field` refusal helper; both scope lookups routed through it (missing + nested wrong-type refused by name with the `get_serializer_for_schema()` remedy); permanent tests 3 direct-call + 1 live HTTP.
    - Verification: Passed. Expected-before-diagnosis: recorded in `.work/evidence/build-v0-0-15-4-hunt/h68/verify-1/expectation.md` before opening the diagnosis. Evidence: before-state raw errors reproduced (direct + live, rollback 0→0), after-state named refusals with nothing written, 4 new nodes pass-after/fail-before, 9 neighbourhood nodes pass, independent attacks clean (depth-2 shapes, sibling messages byte-identical, dropped-scalar no over-refusal) at `hunt/h68/verify-1`; audit ok 10/10 + 11/11.
    - Cleanup: Landed and committed `343e81a85` (3 paths); released workspace `hunt/h68` (both DSF_WS_ROOT keys), removed fix copy `fix-h68-resolvers`; record/probes kept under `.work/evidence/build-v0-0-15-4-hunt/h68/` for closeout gc.

- [x] django_strawberry_framework/rest_framework/serializer_converter.py
    - Status: fixed-low
    - docs/shadow/current/django_strawberry_framework__rest_framework__serializer_converter.stripped.py
    - docs/shadow/current/django_strawberry_framework__rest_framework__serializer_converter.overview.md
    - Prompt:
        - Use django_strawberry_framework/rest_framework/serializer_converter.py as the entry point. Read docs/shadow/current/django_strawberry_framework__rest_framework__serializer_converter.stripped.py and docs/shadow/current/django_strawberry_framework__rest_framework__serializer_converter.overview.md for baseline orientation, then hunt the connected live system and implement every confirmed root-cause fix.
    - Item: h69
    - Iteration: 2026-12-25 fresh Worker-1 dispatched (owns h65 K2 lazy-parent adjudication); fix copy `fix-h69-serialize` only if a defect confirms.
    - Worker-1 pass 1: Fixed Low (2 defects), fix copy `fix-h69-serialize` gated PASS (26/26), pin `refs/work/fix-h69-serialize/save-1` (record `.work/evidence/build-v0-0-15-4-hunt/h69/record-1.md`, audit ok 3/3; probes 99+33+8 CASEs, targeted 29 passed, before-proof 3/3 new failed). D1: `FileField(source="pk")` built schema instead of promised refusal. K2 (h65): lazy `field.parent` crashed `_is_consumer_declared` raw — confirmed via supported `bind()`-override flow; fix unwraps lazy before reads. Fresh Worker-2 pass 1 (`hunt/h69/verify-1`) dispatched.
    - Result: Fixed Low `6e5da07b2` (2 defects). D1: column-less FILE arm resolves `written_model_field` and refuses kind mismatch (scalar-pk and relation-pk; spec carve-out scalar-over-`pk` preserved). K2: `unwrap_lazy_object` before serializer/type reads in `_is_consumer_declared`. Permanent tests at unit tier.
    - Verification: Passed. Expected-before-diagnosis: recorded in `.work/evidence/build-v0-0-15-4-hunt/h69/verify-1/expectation.md` before reading the diagnosis. Evidence: before-state both defects reproduced, after-state twins refuse identically + carve-out builds + Upload path builds, 3 new nodes fail-before/pass-after, targeted exactly 29 passed, independent attacks clean (proxy-field disproof agreed, relation-pk, ImageField twins) at `hunt/h69/verify-1`; audit ok both records.
    - Cleanup: Landed and committed `6e5da07b2` (2 paths); released workspace `hunt/h69` (both DSF_WS_ROOT keys), removed fix copy `fix-h69-serialize`; record/probes kept under `.work/evidence/build-v0-0-15-4-hunt/h69/` for closeout gc.

- [x] django_strawberry_framework/rest_framework/sets.py
    - Status: fixed-low
    - docs/shadow/current/django_strawberry_framework__rest_framework__sets.stripped.py
    - docs/shadow/current/django_strawberry_framework__rest_framework__sets.overview.md
    - Prompt:
        - Use django_strawberry_framework/rest_framework/sets.py as the entry point. Read docs/shadow/current/django_strawberry_framework__rest_framework__sets.stripped.py and docs/shadow/current/django_strawberry_framework__rest_framework__sets.overview.md for baseline orientation, then hunt the connected live system and implement every confirmed root-cause fix.
    - Item: h70
    - Iteration: 2026-12-25 fresh Worker-1 dispatched; fix copy `fix-h70-sets` only if a defect confirms.
    - Worker-1 pass 1: Fixed Low (2 defects), fix copy `fix-h70-sets` gated PASS, pin `refs/work/fix-h70-sets/save-1` (`7c1138bf…`) (records `.work/evidence/build-v0-0-15-4-hunt/h70/record-1.md` + `record-2.md`/`record-3.md`; before/after probes, 5 new nodes pass, sets+soft-dependency 184 passed). Defects: abstract `Meta.model` leaked raw `ValueError` at class creation; nested field in `Meta.injected_fields` accepted then trap-looped at finalize. Fresh Worker-2 pass 1 (`hunt/h70/verify-1`) dispatched after h69's verifier.
    - Result: Fixed Low `ce3db939b` (2 defects). `_require_concrete_serializer_model` runs before root discovery and each nested level's `.fields` read; injected-fields gate refuses nested serializer fields at class creation naming the injected slot.
    - Verification: Passed. Expected-before-diagnosis: recorded in `.work/evidence/build-v0-0-15-4-hunt/h70/verify-1/expectation.md` before reading record-2/3 diagnosis. Evidence: before-state both defects reproduced (root/nested L1/L2, trap loop both opt-in states), after-state typed refusals, valid nested opt-in still finalizes + retry identical, 5/5 new + 184 passed + basedpyright 0 at `hunt/h70/verify-1`; joint audit PASS.
    - Cleanup: Landed and committed `ce3db939b` (2 paths); released workspace `hunt/h70` (both DSF_WS_ROOT keys), removed fix copy `fix-h70-sets`; records/probes kept under `.work/evidence/build-v0-0-15-4-hunt/h70/` for closeout gc.

- [x] django_strawberry_framework/rest_framework/validator_guard.py
    - Status: no-bugs
    - docs/shadow/current/django_strawberry_framework__rest_framework__validator_guard.stripped.py
    - docs/shadow/current/django_strawberry_framework__rest_framework__validator_guard.overview.md
    - Prompt:
        - Use django_strawberry_framework/rest_framework/validator_guard.py as the entry point. Read docs/shadow/current/django_strawberry_framework__rest_framework__validator_guard.stripped.py and docs/shadow/current/django_strawberry_framework__rest_framework__validator_guard.overview.md for baseline orientation, then hunt the connected live system and implement every confirmed root-cause fix.
    - Item: h71
    - Iteration: 2026-12-25 fresh Worker-1 dispatched; fix copy `fix-h71-validator` only if a defect confirms.
    - Worker-1 pass 1: No bugs, no fix copy (records `.work/evidence/build-v0-0-15-4-hunt/h71/record-1.md` + `record-2.md`, audit PASS 8/8; probes + live suite 48 passed/15 PG-skipped + query_bind 23 passed). Fresh Worker-2 pass 1 (`hunt/h71/verify-1`) dispatched.
    - Result: No bugs. Evidence: workspace `hunt/h71/hunt` + `hunt/h71/verify-1`; PG/Django 5.2/6.0/sharded cells unverified per records.
    - Verification: Passed. Expected-before-diagnosis: recorded in `.work/evidence/build-v0-0-15-4-hunt/h71/verify-1/expectation.md` (CR-1–CR-8) before reading the diagnosis. Evidence: replays reproduced verbatim + live 48 passed/15 skipped + query_bind 23 passed, independent attacks clean (shared declared validator pristine across classes, installer suffix at `_3` with sources preserved, ListField-child exclusion agreed) at `hunt/h71/verify-1`; audit ok 7/7; target digest clone==main.
    - Cleanup: Released workspace `hunt/h71` (both DSF_WS_ROOT keys); records/probes kept under `.work/evidence/build-v0-0-15-4-hunt/h71/` for closeout gc; no files changed.

- [x] django_strawberry_framework/routers.py
    - Status: fixed-low
    - docs/shadow/current/django_strawberry_framework__routers.stripped.py
    - docs/shadow/current/django_strawberry_framework__routers.overview.md
    - Prompt:
        - Use django_strawberry_framework/routers.py as the entry point. Read docs/shadow/current/django_strawberry_framework__routers.stripped.py and docs/shadow/current/django_strawberry_framework__routers.overview.md for baseline orientation, then hunt the connected live system and implement every confirmed root-cause fix.
    - Item: h72
    - Iteration: 2026-12-25 fresh Worker-1 dispatched; fix copy `fix-h72-routers` only if a defect confirms.
    - Worker-1 pass 1: Fixed Low (2 defects), fix copy `fix-h72-routers` gated PASS (26/26), pin `refs/work/fix-h72-routers/save-1` (records `.work/evidence/build-v0-0-15-4-hunt/h72/record-1.md` + `record-2.md`/`record-3.md`, audit ok 6/6; probes + targeted 19 passed, before-proof 4 new failed). D1: subclass-branch `as_asgi` result unvalidated (raw `TypeError`, coroutine leak). D2: degraded consumer missing handler attrs escaped bare `AttributeError` past the typed refusal. Fresh Worker-2 pass 1 (`hunt/h72/verify-1`) dispatched.
    - Result: Fixed Low `a1e5aefa0` (2 defects). D1: subclass result validated like the factory branch, refused awaitables released via shared `_release_refused_application`. D2: handler/adapter reads gain `None` defaults folding "absent" into the existing typed proof. Permanent tests in `test_routers.py` + `test_consumer_base_check.py`.
    - Verification: Passed. Expected-before-diagnosis: recorded in `.work/evidence/build-v0-0-15-4-hunt/h72/verify-1/expectation.md` (C1–C10; defect titles seen in opening batch, disclosed). Evidence: before-state both defects reproduced with controls, after-state named refusals + disposal parity, 4 new nodes fail-before/pass-after, targeted 19 passed, independent attacks clean (future parity, adapter-only degradation, two-router isolation) at `hunt/h72/verify-1`; audit ok 4/4.
    - Cleanup: Landed and committed `a1e5aefa0` (4 paths); released workspace `hunt/h72` (both DSF_WS_ROOT keys), removed fix copies `fix-h72-routers` + `fix-h72-routers-verify`; records/probes kept under `.work/evidence/build-v0-0-15-4-hunt/h72/` for closeout gc.

- [x] django_strawberry_framework/scalars.py
    - Status: no-bugs
    - docs/shadow/current/django_strawberry_framework__scalars.stripped.py
    - docs/shadow/current/django_strawberry_framework__scalars.overview.md
    - Prompt:
        - Use django_strawberry_framework/scalars.py as the entry point. Read docs/shadow/current/django_strawberry_framework__scalars.stripped.py and docs/shadow/current/django_strawberry_framework__scalars.overview.md for baseline orientation, then hunt the connected live system and implement every confirmed root-cause fix.
    - Item: h73
    - Iteration: 2026-12-25 fresh Worker-1 dispatched (h14 ruling surface settled in `65b4a125`, not re-filed); fix copy `fix-h73-scalars` only if a defect confirms.
    - Worker-1 pass 1: No bugs, no fix copy (record `.work/evidence/build-v0-0-15-4-hunt/h73/record-1.md`, audit ok 8/8; unit 90/0 + live 72/0 + extra/list probes with C1 controls reaching coercion, existing suites 44 passed; floors unverified). Fresh Worker-2 pass 1 (`hunt/h73/verify-1`) dispatched.
    - Result: No bugs. Evidence: workspace `hunt/h73/hunt` + `hunt/h73/verify-1`; PG/sharded inapplicable, floors unverified per records. h14 surface treated as settled baseline controls only.
    - Verification: Passed. Expected-before-diagnosis: recorded in `.work/evidence/build-v0-0-15-4-hunt/h73/verify-1/expectation.md` before Worker-1's diagnosis was read. Evidence: replays identical (90/0, 72/0, extra/list exit 0, 44 passed), independent attack 122/0 (own non-canonical battery at the wire, hostile enum serialize via base slot, config collision refusals, interleaved DEBUG rounds, live HTTP) at `hunt/h73/verify-1`; audit ok both records.
    - Cleanup: Released workspace `hunt/h73` (both DSF_WS_ROOT keys); record/probes kept under `.work/evidence/build-v0-0-15-4-hunt/h73/` for closeout gc; no files changed.

- [x] django_strawberry_framework/schema.py
    - Status: fixed-low
    - docs/shadow/current/django_strawberry_framework__schema.stripped.py
    - docs/shadow/current/django_strawberry_framework__schema.overview.md
    - Prompt:
        - Use django_strawberry_framework/schema.py as the entry point. Read docs/shadow/current/django_strawberry_framework__schema.stripped.py and docs/shadow/current/django_strawberry_framework__schema.overview.md for baseline orientation, then hunt the connected live system and implement every confirmed root-cause fix.
    - Item: h74
    - Iteration: 2026-12-25 fresh Worker-1 dispatched; fix copy `fix-h74-schema` only if a defect confirms.
    - Worker-1 pass 1: Fixed Low, fix copy `fix-h74-schema` gated PASS (26/26 pass 2), pin `refs/work/fix-h74-schema/save-1` (`620b7c0d…`) (record `.work/evidence/build-v0-0-15-4-hunt/h74/record-1.md`, audit ok; probes 1–5 + controls 62 passed, fix-copy unit 10 + live 5 + suites 72/44/35/100, revert-proof 6 failed/4 passed). Defect: extension-resolution failures (factory/`__init__` plain `Exception`) escaped `execute_sync`/`execute`/`stream`/`subscribe` raw — unmasked, no correlation id — breaking C14/C15 masking; fix marks resolution failures `_ResolutionError` and answers only marked failures via `_masked_escape`/`_single_frame`. Fresh Worker-2 pass 1 (`hunt/h74/verify-1`) dispatched.
    - Result: Fixed Low `b4ccfa986`. `get_extensions` marks resolution failures `_ResolutionError` (`CancelledError` never wrapped); `execute_sync`/`execute` answer only marked failures via generalized `_masked_escape`; new `stream` override answers setup escapes with one `_single_frame` masked frame (`subscribe` rides it). Runner-construction/setter failures still propagate (narrowing after first iteration failed five `test_operation_state` pins).
    - Verification: Passed. Expected-before-diagnosis: recorded in `.work/evidence/build-v0-0-15-4-hunt/h74/verify-1/expectation.md` before reading the diagnosis. Evidence: before-state raw escapes reproduced on all four entry points, after-state masked shaped errors with correlation ids (`GraphQLError`/pass-through/`CancelledError` untouched), own attacks 18/18, revert-proof 6 failed/4 passed → restored 10 passed, targeted 151 unit + 5 live passed at `hunt/h74/verify-1`; audit ok 17 + 7.
    - Cleanup: Landed and committed `b4ccfa986` (5 paths); released workspace `hunt/h74` (both DSF_WS_ROOT keys), removed fix copy `fix-h74-schema`; record/probes kept under `.work/evidence/build-v0-0-15-4-hunt/h74/` for closeout gc.

- [x] django_strawberry_framework/sets_mixins.py
    - Status: fixed-low
    - docs/shadow/current/django_strawberry_framework__sets_mixins.stripped.py
    - docs/shadow/current/django_strawberry_framework__sets_mixins.overview.md
    - Prompt:
        - Use django_strawberry_framework/sets_mixins.py as the entry point. Read docs/shadow/current/django_strawberry_framework__sets_mixins.stripped.py and docs/shadow/current/django_strawberry_framework__sets_mixins.overview.md for baseline orientation, then hunt the connected live system and implement every confirmed root-cause fix.
    - Item: h75
    - Iteration: 2026-12-25 fresh Worker-1 dispatched (owns h59's adjacent root-Model leak adjudication); fix copy `fix-h75-sets` only if a defect confirms.
    - Worker-1 pass 1: Fixed Low, fix copy `fix-h75-sets` gated PASS, pin `refs/work/fix-h75-sets/save-1` (`0a7f97d0…`) (record `.work/evidence/build-v0-0-15-4-hunt/h75/record-1.md`, audit ok 4/4; probes incl. live control, 3 new nodes failed pre-fix/raw `AttributeError` at `sets_mixins.py:723`, after 17+58 passed). Defect (h59-adjacent confirmed): root `Model` passed `is_model_class` guard, `_meta.get_fields()` detonated raw instead of typed `ConfigurationError`; fix treats root-model legal names as `listed` alone. Fresh Worker-2 pass 1 (`hunt/h75/verify-1`) dispatched.
    - Result: Fixed Low `a307ad5f5`. Root-model legal names are the `listed` entries alone (`introspection.mro_attr ... is None` branch); declared-check/guard/message unchanged — real/abstract/model-less messages byte-identical. Sibling root leaks in `filters/sets.py` (h25-blocked) and `utils/relations.py` (pending item) recorded for their owners, not fixed here.
    - Verification: Passed. Expected-before-diagnosis: recorded in `.work/evidence/build-v0-0-15-4-hunt/h75/verify-1/expectation.md` before reading the diagnosis. Evidence: before-state every root shape raw `AttributeError`, after-state typed/clean with messages byte-identical, own attacks clean (sweep+exclude-empty typed downstream, listed-all-excluded `OK []`), 3 new nodes fail-before/pass-after + owner file 58/58 at `hunt/h75/verify-1`; audit PASS joint.
    - Cleanup: Landed and committed `a307ad5f5` (3 paths); released workspace `hunt/h75` (both DSF_WS_ROOT keys), removed fix copy `fix-h75-sets`; record/probes kept under `.work/evidence/build-v0-0-15-4-hunt/h75/` for closeout gc.

- [x] django_strawberry_framework/testing/_wrap.py
    - Status: no-bugs
    - Baseline shadow: none (path excluded from the snapshot by its 'test' path filter, not new)
    - Prompt:
        - Use django_strawberry_framework/testing/_wrap.py as the entry point. No baseline shadow exists; hunt the connected live system and implement every confirmed root-cause fix.
    - Item: h76
    - Iteration: 2026-12-25 fresh Worker-1 dispatched; fix copy `fix-h76-wrap` only if a defect confirms.
    - Worker-1 pass 1: No bugs, no fix copy (record `.work/evidence/build-v0-0-15-4-hunt/h76/record-1.md`, audit PASS 3/3; probes 1/2/2b with corrected control; existing `tests/testing/test_wrap.py` unverified — queued >20 min behind h74's gate, terminated before starting; probes re-exercised its scenarios). Fresh Worker-2 pass 1 (`hunt/h76/verify-1`) dispatched incl. running that file.
    - Result: No bugs. Evidence: workspace `hunt/h76/hunt` + `hunt/h76/verify-1`; sharded/PG inapplicable, Django 5.2/6.0 seam unverified per records.
    - Verification: Passed. Expected-before-diagnosis: recorded in `.work/evidence/build-v0-0-15-4-hunt/h76/verify-1/expectation.md` (C1–C8 + 7 attacks) before reading the diagnosis. Evidence: replays body-identical, existing suite now run clean (8 passed), independent probe clean (triple delegate-stack LIFO, replace-without-delegate no chaining, `TypeError`-first precedence agreed robustness R1, wrap-before-add caller-duty C4 agreed) at `hunt/h76/verify-1`; audit ok both records (3 + 9).
    - Cleanup: Released workspace `hunt/h76` (both DSF_WS_ROOT keys); record/probes kept under `.work/evidence/build-v0-0-15-4-hunt/h76/` for closeout gc; no files changed.

- [x] django_strawberry_framework/testing/client.py
    - Status: no-bugs
    - Baseline shadow: none (path excluded from the snapshot by its 'test' path filter, not new)
    - Prompt:
        - Use django_strawberry_framework/testing/client.py as the entry point. No baseline shadow exists; hunt the connected live system and implement every confirmed root-cause fix.
    - Item: h77
    - Iteration: 2026-12-25 fresh Worker-1 dispatched; fix copy `fix-h77-client` only if a defect confirms.
    - Worker-1 pass 1: No bugs, no fix copy (record `.work/evidence/build-v0-0-15-4-hunt/h77/record-1.md`, audit PASS 6/6; probes 1/1b/2/3/4 with corrected instruments + existing suites 50 passed; floors unverified). Fresh Worker-2 pass 1 (`hunt/h77/verify-1`) dispatched.
    - Result: No bugs. Evidence: workspace `hunt/h77/hunt` + `hunt/h77/verify-1`; floors unverified, PG/sharded inapplicable per records.
    - Verification: Passed. Expected-before-diagnosis: recorded in `.work/evidence/build-v0-0-15-4-hunt/h77/verify-1/expectation.md` before reading the diagnosis. Evidence: replays reproduced (51 scenarios, probe3 7 passed/2 same server-refusals, suites 50 passed), independent attacks agree robustness rows (nested `login()` no re-entrancy promised, multipart collision infeasible, `errors=[]` literal spec-043 wording) at `hunt/h77/verify-1`; audit ok 6/6 + 8/8; target digest clone==shared.
    - Cleanup: Released workspace `hunt/h77` (both DSF_WS_ROOT keys); record/probes kept under `.work/evidence/build-v0-0-15-4-hunt/h77/` for closeout gc; no files changed.

- [x] django_strawberry_framework/testing/relay.py
    - Status: fixed-low
    - Baseline shadow: none (path excluded from the snapshot by its 'test' path filter, not new)
    - Prompt:
        - Use django_strawberry_framework/testing/relay.py as the entry point. No baseline shadow exists; hunt the connected live system and implement every confirmed root-cause fix.
    - Item: h78
    - Iteration: 2026-12-25 fresh Worker-1 dispatched; fix copy `fix-h78-relay` only if a defect confirms.
    - Worker-1 pass 1: Fixed Low (2 defects), fix copy `fix-h78-relay` gated PASS, pin `refs/work/fix-h78-relay/save-1` (record `.work/evidence/build-v0-0-15-4-hunt/h78/record-1.md`, audit ok; probes with positive control, 7 new failed raw pre-fix / passed post-fix, full file 22 passed). D1: `global_id_for(bare_instance)` refusal message detonated raw `AttributeError` via `{type_cls!r}`. D2: garbage `schema=` escaped raw at mint and decode. Fresh Worker-2 pass 1 (`hunt/h78/verify-1`) dispatched.
    - Result: Fixed Low `982bb1b67` (2 defects). D1: `_describe_probe` names non-class probes by kind. D2: `_published_node_name_table` answers `{}` for non-`Schema`, `node_definition_for_published_name` refuses typed (shared naming authority in `types/relay.py`).
    - Verification: Passed. Expected-before-diagnosis: recorded in `h78/verify-1/expectation.md` before reading the diagnosis. Evidence: before-state both raw escapes reproduced, after-state typed refusals, independent attacks held (own bare dataclass, garbage `type_cls` set, decode re-export identity, C6 mint values byte-identical), 7 new fail-before/pass-after + full file 22 + neighbourhood 13 passed at `hunt/h78/verify-1`; audit PASS. (Verifier's re-gate did not complete under RED load — Worker-1's gate PASS on identical pin bytes stands.)
    - Cleanup: Landed and committed `982bb1b67` (3 paths); released workspace `hunt/h78` (both DSF_WS_ROOT keys), removed fix copies `fix-h78-relay` + `fix-h78-relay-verify`; record/probes kept under `.work/evidence/build-v0-0-15-4-hunt/h78/` for closeout gc.

- [x] django_strawberry_framework/types/base.py
    - Status: fixed-low
    - docs/shadow/current/django_strawberry_framework__types__base.stripped.py
    - docs/shadow/current/django_strawberry_framework__types__base.overview.md
    - Prompt:
        - Use django_strawberry_framework/types/base.py as the entry point. Read docs/shadow/current/django_strawberry_framework__types__base.stripped.py and docs/shadow/current/django_strawberry_framework__types__base.overview.md for baseline orientation, then hunt the connected live system and implement every confirmed root-cause fix.
    - Item: h79
    - Iteration: 2026-12-25 fresh Worker-1 dispatched; fix copy `fix-h79-base` only if a defect confirms.
    - Worker-1 pass 1: Fixed Low (2 defects), fix copy `fix-h79-base` gated PASS (26/26), pin `refs/work/fix-h79-base/save-1` (record `.work/evidence/build-v0-0-15-4-hunt/h79/record-1.md`, audit ok 5/5; probes 117-row battery + deferred probes, targeted 25 passed, production-reverted 3 failed). C1: PEP 649 `__annotations__` value evaluation — bare forward annotation raised raw `NameError` at class creation. C6: `OptimizerHint.prefetch` non-QuerySet seed escaped raw `AttributeError`. Fresh Worker-2 pass 1 (`hunt/h79/verify-1`) dispatched.
    - Result: Fixed Low `59efccb9a` (2 defects). C1: `_own_annotations` helper with `NameError`→`Format.FORWARDREF` fallback + `_annotation_string` for str/ForwardRef forms. C6: `is_queryset` refusal naming kind + remedy before `.query` access.
    - Verification: Passed. Expected-before-diagnosis: recorded in `.work/evidence/build-v0-0-15-4-hunt/h79/verify-1/expectation.md` before reading the diagnosis. Evidence: before-state both raw escapes reproduced, after-state created/typed, revert-proof 3 failed → restored pass, targeted 20 passed (verifier's set), independent attacks clean (relay `NodeID[int]` + later sibling, selected bare auto) at `hunt/h79/verify-1`; audit ok 5/5 + 11/11. Residual flagged (not counted): dotted `mod.LaterDefined` still raw `AttributeError` (helper catches `NameError` only) — fail-closed, identical before/after, beyond filed C1 shape.
    - Cleanup: Landed and committed `59efccb9a` (2 paths); released workspace `hunt/h79` (both DSF_WS_ROOT keys), removed fix copy `fix-h79-base`; record/probes kept under `.work/evidence/build-v0-0-15-4-hunt/h79/` for closeout gc.
    - Iteration: 2026-12-27 the residual is closed as not a defect: GLOSSARY "Definition-order independence" lists the forward-reference spellings, and an unquoted `module.Name` read before the module defines it is not one (quote it, or use `strawberry.lazy`).

- [x] django_strawberry_framework/types/converters.py
    - Status: fixed-low
    - docs/shadow/current/django_strawberry_framework__types__converters.stripped.py
    - docs/shadow/current/django_strawberry_framework__types__converters.overview.md
    - Prompt:
        - Use django_strawberry_framework/types/converters.py as the entry point. Read docs/shadow/current/django_strawberry_framework__types__converters.stripped.py and docs/shadow/current/django_strawberry_framework__types__converters.overview.md for baseline orientation, then hunt the connected live system and implement every confirmed root-cause fix.
    - Item: h80
    - Iteration: 2026-12-25 fresh Worker-1 dispatched; fix copy `fix-h80-converter` only if a defect confirms.
    - Worker-1 pass 1: Fixed Low, fix copy `fix-h80-converter` pin `refs/work/fix-h80-converter/save-1`; gate 25/26 — fails only `check_package_line_count` (copy base already 93,042/93,000 from concurrent landings; this change net-zero). Main itself now measures 93,018/93,000 (18 over, Coordinator-checked) from this run's landed package additions (h74 schema/error_policy et al.); cap cure (dead-line removal ≥18+growth, never raising the constant without maintainer consent) owed before further gates can pass 26/26. Defect: `reject_empty_choices` honored only in `SCALAR_MAP` arm — array/HStore `choices=[]` silently published. Record `.work/evidence/build-v0-0-15-4-hunt/h80/record-1.md`, audit passes; 13/13 targeted, revert-proof 3 fail/flag-off pass. Fresh Worker-2 pass 1 (`hunt/h80/verify-1`) dispatched.
    - Verification: Passed. Expected-before-diagnosis: recorded in `.work/evidence/build-v0-0-15-4-hunt/h80/verify-1/expectation.md` before reading the diagnosis. Evidence: before-state all five shapes publish silently (plain refuses), after-state typed refusals, revert-proof 3 failed/1 passed → restored 4/4, targeted 13/13, independent attacks clean (nested array, non-empty element builds, write-side parity) at `hunt/h80/verify-1`; audit ok 5/5. Land attempted: content landed into shared tree (uncommitted modifications), `work.py commit` refused — landed content not gated 26/26 (line-count check). Cap cure dispatched inside `fix-h80-converter` (behavior-preserving dead-line removal ≥30 lines, re-gate, re-save) before re-land/commit.
    - Result: Fixed Low `b4d76a703` (20 paths: h80 fix + tests + cap trim). Array/HStore guards extended, flag forwarded to element recursion (net-zero). Trim removed 54 duplicated-docstring lines across 18 files (AST-identical stripped; scans ruled out unreachable/foldable code); copy gate PASS 26/26 at 92,988, main now 92,964/93,000 (36 left — Coordinator-checked after commit). Pin `save-2` `26463755…`; trim record `.work/evidence/build-v0-0-15-4-hunt/h80/trim-record.md`.
    - Cleanup: Landed and committed `b4d76a703`; released workspace `hunt/h80` (both DSF_WS_ROOT keys), removed fix copy `fix-h80-converter`; records/probes kept under `.work/evidence/build-v0-0-15-4-hunt/h80/` for closeout gc.

- [x] django_strawberry_framework/types/definition.py
    - Status: fixed-medium
    - docs/shadow/current/django_strawberry_framework__types__definition.stripped.py
    - docs/shadow/current/django_strawberry_framework__types__definition.overview.md
    - Prompt:
        - Use django_strawberry_framework/types/definition.py as the entry point. Read docs/shadow/current/django_strawberry_framework__types__definition.stripped.py and docs/shadow/current/django_strawberry_framework__types__definition.overview.md for baseline orientation, then hunt the connected live system and implement every confirmed root-cause fix.
    - Item: h81
    - Iteration: 2026-12-25 fresh Worker-1 dispatched; fix copy for h81 (24-char truncated name) only if a defect confirms.
    - Worker-1 pass 1: Fixed Medium, the h81 fix copy gated PASS, pin its save-1 (`56cf381b…`) (record `.work/evidence/build-v0-0-15-4-hunt/h81/record-1.md`, audit ok 10/10; probes incl. live proof, 4 fail/3 pass reverted → 7 pass, neighbours 48 passed). Defect: `published_relation_target` identity-compared models — proxy/concrete annotated secondary silently served through registered target (fail-open visibility, anonymous saw restricted branch; optimizer hard-error). Fix compares `_meta.concrete_model`; duplicative comments compressed for the cap (copy at 92,998). Fresh Worker-2 pass 1 (`hunt/h81/verify-1`) dispatched.
    - Result: Fixed Medium `cf11b6390`. `published_relation_target` compares `_meta.concrete_model` (same table; MTI parent/child still differ and stay rejected); duplicative comments compressed for the cap (AST proof: only the comparison changed). Live proxy-FK tests + unit both-directions/MTI tests.
    - Verification: Passed. Expected-before-diagnosis: recorded in `.work/evidence/build-v0-0-15-4-hunt/h81/verify-1/expectation.md` before reading the diagnosis. Evidence: after 7 new + 48 neighbours passed, before (reverted) 4 failed/3 passed with anonymous leak reproduced, independent attacks clean (double-proxy, MTI shapes, own live wire shapes; direction-A optimizer loud-not-silent residual flagged, never a leak) at `hunt/h81/verify-1`; audit PASS both records.
    - Cleanup: Landed and committed `cf11b6390` (3 paths); released workspace `hunt/h81` (both DSF_WS_ROOT keys), removed the h81 fix copy and its verify copy; record/probes kept under `.work/evidence/build-v0-0-15-4-hunt/h81/` for closeout gc.
    - Iteration: 2026-12-27 the optimizer residual is fixed: `1da02d9bc` serves a relation annotated with a type over a proxy of the related model, or over its concrete model, on the planned path as on the resolver path (README and GLOSSARY state it).

- [x] django_strawberry_framework/types/finalizer.py
    - Status: complete
    - docs/shadow/current/django_strawberry_framework__types__finalizer.stripped.py
    - docs/shadow/current/django_strawberry_framework__types__finalizer.overview.md
    - Prompt:
        - Use django_strawberry_framework/types/finalizer.py as the entry point. Read docs/shadow/current/django_strawberry_framework__types__finalizer.stripped.py and docs/shadow/current/django_strawberry_framework__types__finalizer.overview.md for baseline orientation, then hunt the connected live system and implement every confirmed root-cause fix.
    - Item: h82
    - Iteration: 2026-12-25 fresh Worker-1 dispatched; fix copy `fix-h82-finalizer` only if a defect confirms.
    - Worker-1 pass 1: Fixed Low, three construction-time defects (`_field_surface_names` missed undecorated registered bases; `ClassVar` annotations counted as fields; connection-collision guard missed plain consumer attributes) in `fix-h82-finalizer`, gate 26/26, pin `refs/work/fix-h82-finalizer/save-1`, audit ok 8/8 (record `.work/evidence/build-v0-0-15-4-hunt/h82/record-1.md`). Fresh Worker-2 pass 1 (`hunt/h82/verify-1`) dispatched.
    - Result: Fixed Low, committed `5aa9253`. `_field_surface_names` now uses an own-namespace decorated check and recurses into registered undecorated bases; `ClassVar` annotations (evaluated, string, `Annotated` forms) no longer count as fields; the connection-collision guard refuses any MRO-namespace attribute named `<field>_connection` instead of silently overwriting it. Docstring trims in the same file are behavior-preserving (AST-confirmed by both workers).
    - Verification: Worker-2 pass 1 `verified` (`.work/evidence/build-v0-0-15-4-hunt/h82/verify-1/record-verify-1.md`, expectation-first E1–E7; all three defects reproduced pre-fix on fresh shapes and refused/accepted correctly post-fix; 105 targeted tests pass, 6 new cases fail with the hunk reverted; verifier's own gate rerun timed out at ~15 min and was terminated — gate claim rests on Worker-1's 26/26 with identical digests, landing re-gated). ≤3.13/PG/sharded cells unverified (construction-time code, CI matrix carries).
    - Cleanup: landed 3 paths and committed `5aa9253`; `hunt/h82/hunt` and `hunt/h82/verify-1` released both roots; `fix-h82-finalizer` and `fix-h82-finalizer-verify` copies removed; scratch evidence remains under `.work/evidence/build-v0-0-15-4-hunt/h82/`.
    - Iteration: 2026-12-25 later commits `0de4ee7f9` and `6b2178e02` repair `5aa92539b`, which had broken two live tests in `examples/fakeshop/test_query/test_library_shapes_api.py`; recorded here on this resumption.

- [x] django_strawberry_framework/types/relations.py
    - Status: complete
    - docs/shadow/current/django_strawberry_framework__types__relations.stripped.py
    - docs/shadow/current/django_strawberry_framework__types__relations.overview.md
    - Prompt:
        - Use django_strawberry_framework/types/relations.py as the entry point. Read docs/shadow/current/django_strawberry_framework__types__relations.stripped.py and docs/shadow/current/django_strawberry_framework__types__relations.overview.md for baseline orientation, then hunt the connected live system and implement every confirmed root-cause fix.
    - Item: h83
    - Iteration: 2026-12-25 fresh Worker-1 dispatched; fix copy `fix-h83-relations` only if a defect confirms.
    - Worker-1 pass 1: No bugs, no fix copy (record `.work/evidence/build-v0-0-15-4-hunt/h83/record-1.md`, audit ok 4/4; probes 1–4 incl. PEP 563/649, fail-atomic finalize, early-decorate repair; existing suites unverified — queued behind h82 gate, assertions replicated in probes; ≤3.13 unverified). Fresh Worker-2 pass 1 (`hunt/h83/verify-1`) dispatched incl. running those suites.
    - Result: No bugs. The 36-line sentinel publishes only its contracted diagnostic repr, resolves identity-safely in every declaration order, fails atomically, and never reaches a schema unfinalized; routed observation (concrete child inheriting a parent field) belongs to finalizer/base audit, not this file.
    - Verification: Worker-2 pass 1 `verified` (`.work/evidence/build-v0-0-15-4-hunt/h83/verify-1/record-verify-1.md`, expectation-first E1–E7, independent probes; suites Worker-1 left queued ran 14 passed via `heavy` run `hunt-20261225T200006-e4e4d8`). ≤3.13 annotation-storage cell unverified here, CI matrix carries it.
    - Cleanup: `hunt/h83/hunt` and `hunt/h83/verify-1` released both roots; no fix copy existed; scratch evidence remains under `.work/evidence/build-v0-0-15-4-hunt/h83/`.
    - Iteration: 2026-12-27 the routed observation is fixed: `9a207212d` refuses a type that would publish fields only its concrete parent's `Meta` generates.

- [x] django_strawberry_framework/types/relay.py
    - Status: complete
    - Item: h84
    - Iteration: 2026-12-25 fresh Worker-1 dispatched; fix copy `fix-h84-relay` only if a defect confirms.
    - Worker-1 pass 1: Fixed Low, one defect (consumer-declared `is_type_of = None` crashed row completion; `route_is_type_of` called the `None` predicate and `_nearer_type_accepts` called a nearer candidate's `None` unguarded) in `fix-h84-relay`, gate 26/26, pin `refs/work/fix-h84-relay/save-1`, audit ok 3/3 (record `.work/evidence/build-v0-0-15-4-hunt/h84/record-1.md`). Fresh Worker-2 pass 1 (`hunt/h84/verify-1`) dispatched.
    - Result: Fixed Low, committed `4df60db`. `route_is_type_of` leaves the definition untouched when the class predicate is `None` and `_nearer_type_accepts` skips a nearer candidate holding no predicate, preserving Strawberry's unset semantics (GLOSSARY) instead of `NoneType is not callable` on every row completion.
    - Verification: Worker-2 pass 1 `verified` (`.work/evidence/build-v0-0-15-4-hunt/h84/verify-1/record-verify-1.md`, expectation-first; pre-fix live `/graphql` failures reproduced with hunk stashed, 31 focused tests pass post-fix, fresh-shape attacks incl. grandchild-row skip and `strawberry.cast` precedence). Residual named: a None-type with interfaces declines at object/interface positions with payloads byte-identical to a `False` predicate (preserved semantics, not a crash). Sharded/PG inapplicable; async/strawberry-floor unverified.
    - Cleanup: landed 3 paths and committed `4df60db`; `hunt/h84/hunt` and `hunt/h84/verify-1` released both roots; `fix-h84-relay` and `fix-h84-relay-verify` copies removed; scratch evidence remains under `.work/evidence/build-v0-0-15-4-hunt/h84/`.
    - docs/shadow/current/django_strawberry_framework__types__relay.stripped.py
    - docs/shadow/current/django_strawberry_framework__types__relay.overview.md
    - Prompt:
        - Use django_strawberry_framework/types/relay.py as the entry point. Read docs/shadow/current/django_strawberry_framework__types__relay.stripped.py and docs/shadow/current/django_strawberry_framework__types__relay.overview.md for baseline orientation, then hunt the connected live system and implement every confirmed root-cause fix.

- [x] django_strawberry_framework/types/resolvers.py
    - Status: complete
    - Item: h85
    - Iteration: 2026-12-25 fresh Worker-1 dispatched; fix copy `fix-h85-resolvers` only if a defect confirms.
    - Worker-1 pass 1: Fixed Low, one defect (forward resolver's no-plan fast path ignored the stashed strictness channel, so `DST_OPTIMIZER_STRICTNESS="raise"/"warn"` outside a managed operation silently lazy-loaded forward FK/OneToOne) in `fix-h85-resolvers`, pin `refs/work/fix-h85-resolvers/save-1`, audit ok 2/2; gate never completed in one run (two runs terminated at time budget; 16 checks + remaining lint passed individually) — verifier to complete the gate stamp. Fresh Worker-2 pass 1 (`hunt/h85/verify-1`) dispatched.
    - Result: Fixed Low, committed `50e4ae6`. `forward_resolver` resolves the strictness mode exactly as `_check_n1` does (live scope first, `stashed_strictness(context)` only when none is live), fast-paths only on resolved `"off"`, and threads the resolved mode into `_check_n1`.
    - Verification: Worker-2 pass 1 `verified` (`.work/evidence/build-v0-0-15-4-hunt/h85/verify-1/record-verify-1.md`, expectation-first; pre-fix fail-open reproduced on fresh FK/O2O/GFK shapes, new permanent test fails reverted/passes restored, and a full single-run gate on the verify copy passed 26/26 in ~29 min through `heavy` — landed from that stamped copy). Sharded/Postgres cells unverified.
    - Cleanup: landed 2 paths and committed `50e4ae6`; `hunt/h85/hunt` and `hunt/h85/verify-1` released both roots; `fix-h85-resolvers` and `fix-h85-resolvers-verify` copies removed; scratch evidence remains under `.work/evidence/build-v0-0-15-4-hunt/h85/`.
    - docs/shadow/current/django_strawberry_framework__types__resolvers.stripped.py
    - docs/shadow/current/django_strawberry_framework__types__resolvers.overview.md
    - Prompt:
        - Use django_strawberry_framework/types/resolvers.py as the entry point. Read docs/shadow/current/django_strawberry_framework__types__resolvers.stripped.py and docs/shadow/current/django_strawberry_framework__types__resolvers.overview.md for baseline orientation, then hunt the connected live system and implement every confirmed root-cause fix.

- [x] django_strawberry_framework/utils/_array_field.py
    - Status: complete
    - Item: h86
    - Iteration: 2026-12-25 fresh Worker-1 dispatched; fix copy `fix-h86-array` only if a defect confirms.
    - Worker-1 pass 1: No bugs, no fix copy (record `.work/evidence/build-v0-0-15-4-hunt/h86/record-1.md` in records clone, audit ok 9/9 from records cwd; probes 1–5 incl. real ArrayField depths 1–3, generated wrappings, sentinel-None, driver-blocked import, thread-stability; 20 targeted converter/input tests pass). Fresh Worker-2 pass 1 (`hunt/h86/verify-1`) dispatched.
    - Result: No bugs. Soft-import sentinels, element/leaf depth semantics, generated wrappings, and sentinel-`None`/nested-array refusals all behave as contracted through real GraphQL execution; four robustness rows fail the feasibility gate (undocumented nesting / trusted post-construction mutation).
    - Verification: Worker-2 pass 1 `verified` (records-clone `.work/evidence/build-v0-0-15-4-hunt/h86/verify-1/record-verify-1.md`, expectation-first rows 1–8, own probes, audit ok 13/13, 20 targeted tests pass). One robustness row recorded for the maintainer as a candidate new card (`ArrayField(GeneratedField(...))` leaf misses the SQLite `unstorable_decimal` read-back refusal; no public doc presents it). Other Django versions unverified; PG/sharded inapplicable by construction.
    - Cleanup: `hunt/h86/hunt` and `hunt/h86/verify-1` released both roots; no fix copy existed; scratch evidence remains under records-clone `.work/evidence/build-v0-0-15-4-hunt/h86/`.
    - Iteration: 2026-12-25 verifier's proposed card (`ArrayField(GeneratedField(...))` misses the SQLite `unstorable_decimal` read-back refusal) is open for the maintainer; recorded as not a defect of this item.
    - docs/shadow/current/django_strawberry_framework__utils___array_field.stripped.py
    - docs/shadow/current/django_strawberry_framework__utils___array_field.overview.md
    - Prompt:
        - Use django_strawberry_framework/utils/_array_field.py as the entry point. Read docs/shadow/current/django_strawberry_framework__utils___array_field.stripped.py and docs/shadow/current/django_strawberry_framework__utils___array_field.overview.md for baseline orientation, then hunt the connected live system and implement every confirmed root-cause fix.
    - Iteration: 2026-12-27 no card: no document presents a `GeneratedField` as an `ArrayField`'s `base_field`, so the shape is outside the contract.

- [x] django_strawberry_framework/utils/_narrowing.py
    - Status: complete
    - Item: h87
    - Iteration: 2026-12-25 fresh Worker-1 dispatched; fix copy `fix-h87-narrowing` only if a defect confirms.
    - Worker-1 pass 1: Fixed Low, one defect in the connected `types/converters.py::_unpack_choice_entry` (2-key mapping / 2-member set choice entry unpacked into a `(value, label)` pair read off keys/hash order instead of refusal) in `fix-h87-narrowing`, gate PASS, pin `refs/work/fix-h87-narrowing/save-1`, audit ok 7/7 (record records-clone `.work/evidence/build-v0-0-15-4-hunt/h87/record-1.md`). Fresh Worker-2 pass 1 (`hunt/h87/verify-1`) dispatched.
    - Result: Fixed Low, committed `8606ae7`. `_unpack_choice_entry` now refuses mapping/set entries (the text-atom precedent extended) before any unpacking; ordered entries keep deterministic acceptance. No defect in `_narrowing.py` itself.
    - Verification: Worker-2 pass 1 `verified` (records-clone `.work/evidence/build-v0-0-15-4-hunt/h87/verify-1/record-verify-1.md`, expectation-first; pre-fix dict `value` member and hash-seed-flipping set member reproduced, 13 fresh mapping/set shapes refused post-fix, 49 targeted tests pass). Reach correction recorded: model-field dict/set reach is upstream-masked (`Field.choices` normalization pre-forms pairs), so effective reach is the `build_enum_from_choices` seam; severity Low stands. PG/sharded inapplicable; other Django versions unverified.
    - Cleanup: landed 2 paths and committed `8606ae7`; `hunt/h87/hunt` and `hunt/h87/verify-1` released both roots; `fix-h87-narrowing` and `fix-h87-narrowing-verify` copies removed; scratch evidence remains under records-clone `.work/evidence/build-v0-0-15-4-hunt/h87/`.
    - docs/shadow/current/django_strawberry_framework__utils___narrowing.stripped.py
    - docs/shadow/current/django_strawberry_framework__utils___narrowing.overview.md
    - Prompt:
        - Use django_strawberry_framework/utils/_narrowing.py as the entry point. Read docs/shadow/current/django_strawberry_framework__utils___narrowing.stripped.py and docs/shadow/current/django_strawberry_framework__utils___narrowing.overview.md for baseline orientation, then hunt the connected live system and implement every confirmed root-cause fix.

- [x] django_strawberry_framework/utils/_queryset_private.py
    - Status: complete
    - Item: h88
    - Iteration: 2026-12-25 fresh Worker-1 dispatched; fix copy `fix-h88-queryset` only if a defect confirms.
    - Worker-1 pass 1: No bugs, no changes (record records-clone `.work/evidence/build-v0-0-15-4-hunt/h88/record-1.md`, audit ok 1/1 binding the superseded stale-sync run — substantive probes ran in clean `fix-h88-queryset` at `8606ae7be` with digests recorded for replay: nested-prefetch isolation, leak-instrument control, pickle arms, live `/graphql` prefetch routes; 23 scoped/unshared + 17 live prefetch tests pass). Fresh Worker-2 pass 1 (`hunt/h88/verify-1`) dispatched.
    - Result: No bugs on current main (`8606ae7be`, target digest `0a4450c0…` — the records-clone baseline was stale). Private-read isolation, scoped-mark arms, fetch-mode admission, and prefetch hint cleanliness all behave as contracted; robustness rows fail the feasibility gate.
    - Verification: Worker-2 pass 1 `verified` (records-clone `.work/evidence/build-v0-0-15-4-hunt/h88/verify-1/record-verify-1.md`, expectation-first, 13/13 contract checks + 4/4 live GraphQL incl. HTTP, oracles replayed 23 + 17 passed). Postgres/sharded/pre-6.1 unverified.
    - Cleanup: `hunt/h88/hunt` and `hunt/h88/verify-1` released both roots; clean `fix-h88-queryset` and `fix-h88-queryset-verify` copies removed; scratch evidence remains under records-clone `.work/evidence/build-v0-0-15-4-hunt/h88/`.
    - Iteration: 2026-12-25 stale — target `utils/_queryset_private.py` digest moved after verification by `30a3095e0`; fresh Worker-2 re-verification queued (`hunt/h88/verify-2`) before the final gate.
    - Iteration: 2026-12-25 stale re-verification passed on current source (fresh Worker-2, `hunt/h88/verify-2`); no-bugs stands including the `30a3095e0` written-database delta.
    - Verification: Passed. Expected-before-diagnosis: `verify-2/expectation.md` E1-E9 + D1-D8, written before own probes. Evidence: `probe_v2_unit.log` 23/23 (`hunt-20261226T070237-95a0d6`), `probe_v2_live.log` 6/6 (`hunt-20261226T071131-11eb10`), `targetedA.log` 24 passed (`hunt-20261226T071145-ec094f`), `targetedB.log` 17 passed (`hunt-20261226T071218-971c10`), `targetedC.log` 31 passed / 1 skipped lateral-PG (`hunt-20261226T071346-acc658`); all at `hunt/h88/verify-2`, HEAD `83a798b34`, target digest `845f646b…` (was `0a4450c0…` at verify-1); audit ok 9/9. PG/sharded/pre-6.1 unverified.
    - Cleanup: Released workspace `hunt/h88`; no files changed; record/probes kept under `.work/evidence/build-v0-0-15-4-hunt/h88/` for closeout gc.
    - docs/shadow/current/django_strawberry_framework__utils___queryset_private.stripped.py
    - docs/shadow/current/django_strawberry_framework__utils___queryset_private.overview.md
    - Prompt:
        - Use django_strawberry_framework/utils/_queryset_private.py as the entry point. Read docs/shadow/current/django_strawberry_framework__utils___queryset_private.stripped.py and docs/shadow/current/django_strawberry_framework__utils___queryset_private.overview.md for baseline orientation, then hunt the connected live system and implement every confirmed root-cause fix.

- [x] django_strawberry_framework/utils/canonical.py
    - Status: complete
    - Item: h89
    - Iteration: 2026-12-25 fresh Worker-1 dispatched; fix copy `fix-h89-canonical` only if a defect confirms.
    - Worker-1 pass 1: Fixed Low, one defect family at its owners (`canonical_sort_key` spelled values with bare `repr` and declaration-refusal messages used bare `{value!r}` — a >4300-digit int escaped as raw `ValueError` instead of `ConfigurationError`, and a constant-repr `str` subclass set stored in process-nondeterministic identity order) in `fix-h89-canonical`, gate PASS 26/26, pin `refs/work/fix-h89-canonical/save-1`, audit ok 4/4 (record records-clone `.work/evidence/build-v0-0-15-4-hunt/h89/record-1.md`). Fresh Worker-2 pass 1 (`hunt/h89/verify-1`) dispatched.
    - Result: Fixed Low, committed `1032521`. New `introspection.safe_repr` (bare `repr` with `describe` fallback on `ValueError`); `canonical_sort_key` keys on `describe(value)`; seven refusal-message sites route through `safe_repr`. `base_container_values` itself was sound.
    - Verification: Worker-2 pass 1 `verified` (records-clone `.work/evidence/build-v0-0-15-4-hunt/h89/verify-1/record-verify-1.md`, expectation-first five predictions; 17/17 fresh-shape probe post-fix, pre-fix raw `ValueError` + cross-seed flips reproduced with hunk reverted; 16 targeted cases pass. Verifier's own gate run was terminated at ~16 min — gate rests on Worker-1's 26/26 at identical digests, landing re-gated). PG/sharded/async inapplicable; other versions unverified.
    - Cleanup: landed 8 paths and committed `1032521`; `hunt/h89/hunt` and `hunt/h89/verify-1` released both roots; `fix-h89-canonical` and `fix-h89-canonical-verify` copies removed; scratch evidence remains under records-clone `.work/evidence/build-v0-0-15-4-hunt/h89/`.
    - docs/shadow/current/django_strawberry_framework__utils__canonical.stripped.py
    - docs/shadow/current/django_strawberry_framework__utils__canonical.overview.md
    - Prompt:
        - Use django_strawberry_framework/utils/canonical.py as the entry point. Read docs/shadow/current/django_strawberry_framework__utils__canonical.stripped.py and docs/shadow/current/django_strawberry_framework__utils__canonical.overview.md for baseline orientation, then hunt the connected live system and implement every confirmed root-cause fix.

- [x] django_strawberry_framework/utils/connections.py
    - Status: no-bugs
    - Item: h90
    - Iteration: 2026-12-25 fresh Worker-1 dispatched; fix copy for h90 (24-char truncated name) only if a defect confirms.
    - Worker-1 pass 1: No bugs, no fix copy (record records-clone `.work/evidence/build-v0-0-15-4-hunt/h90/record-1.md`, audit ok 6/6; 1,225 derive-bounds + 896 window simulations vs manual Relay oracle, 56/56 live `/graphql` shapes, alias/lazy probes; 129 targeted tests pass — three renamed-converter live nodes not re-executed, queued behind h91 gate, left for verifier). Fresh Worker-2 pass 1 (`hunt/h90/verify-1`) dispatched.
    - Iteration: 2026-12-25 resumed Worker-0: pass-1 Worker-2 stopped before a verdict; fresh Worker-2 dispatched on current source (target moved by `9c55e388b` after the record — `split_window_rows` row-number sort, Worker-1's shallow direction).
    - Result: No bugs. Evidence: workspace `hunt/h90/verify-1` on current source (target blob `1469c69b3a...` at records HEAD `83a798b34`); PG/floor unverified, sharded inapplicable by construction, per verify record.
    - Verification: Passed. Expected-before-diagnosis: derive-bounds/window semantics vs manual Relay oracle + alias/lazy shapes (verify-1/expectation.md). Evidence: probe1 rerun 1225 bounds + 896 windows 0 fails; independent probeV shuffled/reverse/keyset-counted feasible sets 2592+105 cases 0 fails with discriminating positive controls; live probe2 56/56, probe3 11/11, probe4 3/3; renamed-converter nodes Worker-1 left over now executed — 270 passed incl. parity + repeated-rows live tests; Worker-1 tests1 set rerun 130 passed; audit 7/7 ok.
    - Cleanup: Released workspace `hunt/h90`; no fix copy existed; record/probes kept under `.work/evidence/build-v0-0-15-4-hunt/h90/` for closeout gc.
    - docs/shadow/current/django_strawberry_framework__utils__connections.stripped.py
    - docs/shadow/current/django_strawberry_framework__utils__connections.overview.md
    - Prompt:
        - Use django_strawberry_framework/utils/connections.py as the entry point. Read docs/shadow/current/django_strawberry_framework__utils__connections.stripped.py and docs/shadow/current/django_strawberry_framework__utils__connections.overview.md for baseline orientation, then hunt the connected live system and implement every confirmed root-cause fix.

- [x] django_strawberry_framework/utils/context.py
    - Status: fixed-low
    - Item: h91
    - Iteration: 2026-12-25 fresh Worker-1 dispatched; fix copy `fix-h91-context` only if a defect confirms.
    - Worker-1 pass 1: Fixed Low, one defect (`get_context_value` read outside its guarded region and `clear_context_key`'s delattr omitted `KeyError` — a dict-backed delegating `info.context` broke every operation under the resource-policy snapshot) in `fix-h91-context`, gate PASS 26/26, pin `refs/work/fix-h91-context/save-1`, audit ok 1/1 (record records-clone `.work/evidence/build-v0-0-15-4-hunt/h91/record-1.md`). Fresh Worker-2 pass 1 (`hunt/h91/verify-1`) dispatched.
    - Iteration: 2026-12-25 resumed Worker-0: pass-1 Worker-2 stopped before a verdict and its fix copy/pin are gone; whole change preserved as `h91/fix.patch`. Fresh `fix-h91-context` made at current main `3144cf5da`, patch applied cleanly, `heavy` gate PASS, saved as `refs/work/fix-h91-context/save-1`. Fresh Worker-2 pass 1 (`hunt/h91/verify-1`, verify copy `fix-h91-context-verify` from the pin) dispatched. Nothing landed yet.
    - Result: Fixed Low, committed `a04846c`. `get_context_value` attribute-stage `KeyError` now falls through to the item read (missing = default) and `clear_context_key` delattr absorbs `KeyError` into the mapping-delete tail; dict-backed delegating contexts serve under the resource-policy snapshot.
    - Verification: Passed. Expected-before-diagnosis: expectation.md (E1–E8 from CR1–CR8, feasibility gate passed for hand-rolled delegating context) recorded in `.work/evidence/build-v0-0-15-4-hunt/h91/verify-1/` before the diagnosis was read. Evidence: independent probe pre-fix KeyError escapes (workspace hunt/h91/verify-1 runs hunt-20261226T063255-5b04fc, audit ok 2/2) → post-fix 9/9 in fix-h91-context-verify → production hunk reverted in verify copy reproduces failures on current-main bytes (context.py 59d95eda…→455de2cf…, restored byte-identical); targeted tests via heavy 4 failed/13 passed reverted → 17 passed fixed (tests/utils/test_context.py + live test_a_delegating_context_still_serves_under_its_armed_budget + declared-context neighbour); ruff format --check + ruff check clean on 3 touched files; PG/sharded inapplicable by construction (pure in-process dispatch).
    - Cleanup: landed 3 paths and committed `a04846c`; `hunt/h91/verify-1` released; `fix-h91-context` and `fix-h91-context-verify` copies removed with their saves; scratch evidence remains under `.work/evidence/build-v0-0-15-4-hunt/h91/`.
    - docs/shadow/current/django_strawberry_framework__utils__context.stripped.py
    - docs/shadow/current/django_strawberry_framework__utils__context.overview.md
    - Prompt:
        - Use django_strawberry_framework/utils/context.py as the entry point. Read docs/shadow/current/django_strawberry_framework__utils__context.stripped.py and docs/shadow/current/django_strawberry_framework__utils__context.overview.md for baseline orientation, then hunt the connected live system and implement every confirmed root-cause fix.

- [x] django_strawberry_framework/utils/converters.py
    - Status: fixed-low
    - Item: h92
    - Iteration: 2026-12-25 fresh Worker-1 dispatched; fix copy `fix-h92-converter` only if a defect confirms.
    - Worker-1 pass 1: Fixed Low — serializer-only field whose converter returns annotation-less SCALAR conversion published as `Void` instead of `ConfigurationError` (`rest_framework/serializer_converter.py` column-less branch) in `fix-h92-converter`, pin `refs/work/fix-h92-converter/save-1`, audit ok 5/5 (record `.work/evidence/build-v0-0-15-4-hunt/h92/record-1.md`); gate terminated unverified while queued in `heavy`.
    - Iteration: 2026-12-25 fresh Worker-1 pass 2 dispatched for gate completion only; Worker-2 follows on the gated pin.
    - Worker-1 pass 2: gate PASS 26/26 (attempt 2; test-only `Serializer[object]` typing fix, production unchanged); save pin `refs/work/fix-h92-converter/save-2` (record `.work/evidence/build-v0-0-15-4-hunt/h92/record-2.md`). Fresh Worker-2 pass 1 (`hunt/h92/verify-1`, verify copy `fix-h92-converter-verify`) dispatched on the pin.
    - Result: Fixed Low, committed `636bf42`. Serializer-only annotation-less SCALAR conversion now refuses with `ConfigurationError` naming the field instead of publishing `Void` (`rest_framework/serializer_converter.py` column-less branch); model-backed deferral unchanged. Target unit itself sound.
    - Verification: Passed. Expected-before-diagnosis: recorded in `.work/evidence/build-v0-0-15-4-hunt/h92/verify-1/expectation.md` (E1–E7 from C1–C6) before the fix diff was read; feasibility PASS, tier `tests/` strongest confirmed (build-time refusal unreachable over HTTP), severity Low confirmed. Evidence: independent probe pre-fix at `hunt/h92/verify-1` (run `hunt-20261226T113420-d26133`, audit ok 1/1) publishes `code: Void` with `code: String!` control; post-fix raises `ConfigurationError` naming `'code'`; production hunk reverted reproduces `Void` and fails new test 1 failed (`DID NOT RAISE`), restored byte-identical (`9fc165cc…`); pass-fixed via `heavy` 214 passed; ruff clean.
    - Cleanup: landed 2 paths and committed `636bf42`; `hunt/h92` workspaces released; copies `fix-h92-converter` + `fix-h92-converter-verify` removed with their saves; scratch evidence remains under `.work/evidence/build-v0-0-15-4-hunt/h92/`.
    - docs/shadow/current/django_strawberry_framework__utils__converters.stripped.py
    - docs/shadow/current/django_strawberry_framework__utils__converters.overview.md
    - Prompt:
        - Use django_strawberry_framework/utils/converters.py as the entry point. Read docs/shadow/current/django_strawberry_framework__utils__converters.stripped.py and docs/shadow/current/django_strawberry_framework__utils__converters.overview.md for baseline orientation, then hunt the connected live system and implement every confirmed root-cause fix.

- [x] django_strawberry_framework/utils/directives.py
    - Status: fixed-low
    - Item: h93
    - Iteration: 2026-12-25 fresh Worker-1 dispatched; fix copy `fix-h93-directive` only if a defect confirms.
    - Worker-1 pass 1: Fixed Low — `login_mutation`/`logout_mutation`/`current_user` ledger-recorded before `directives=` validation (rejected call left declared surface; retry with different `permission_classes` raised misleading conflict) in `fix-h93-directive`, pin `refs/work/fix-h93-directive/save-1`, audit ok 7/7 (record `.work/evidence/build-v0-0-15-4-hunt/h93/record-1.md`); gate terminated unverified while queued in `heavy`.
    - Iteration: 2026-12-25 fresh Worker-1 pass 2 dispatched for gate completion only; Worker-2 follows on the gated pin.
    - Worker-1 pass 2: gate PASS 26/26 (attempt 4; test-only typing fix in the generator-once test, no casts/suppressions; production byte-identical to save-1); save pin `refs/work/fix-h93-directive/save-2` (record `.work/evidence/build-v0-0-15-4-hunt/h93/record-2.md`). Fresh Worker-2 pass 1 (`hunt/h93/verify-1`, verify copy `fix-h93-directive-verify`) dispatched on the pin.
    - Result: Fixed Low, committed `f9d08d1` (via transplant copy `fix-h93-directive-2` after main moved under save-2; h93 lines byte-identical to the verified pin, import adapted to concurrent refactor `cd0a3b390`, re-gated PASS). Validate-before-declare in `login_mutation`/`logout_mutation`/`register_mutation`/`current_user` — a rejected `directives=` leaves no phantom ledger surface. Files changed: `auth/mutations.py`, `auth/queries.py`, `tests/auth/test_mutations.py`, `tests/auth/test_queries.py`.
    - Verification: Passed. Expected-before-diagnosis: each auth factory raises the validator's `ConfigurationError` on bad `directives=` and records nothing, so a different-permissions retry is a first declaration (C5+C6), with genuine duplicates still conflicting and generators consumed once. Evidence: pre-fix workspace probe `hunt-20261226T100920-4605fe` (5 failed / 12 passed; phantom ledgers + misleading already-declared conflict on all four surfaces) and `hunt-20261226T101508-8ba430`; post-fix verify-copy probe 18 passed, permanent 31 passed, whole auth files 125 passed, reverted-production 5 failed / 1 passed then byte-identical restore; severity Low confirmed. Audit ok 2/2. One non-blocking ordering observation in verify record (both-bad call precedence) noted for maintainer.
    - Cleanup: landed 4 paths via transplant copy and committed `f9d08d1`; `hunt/h93` workspaces released; copies `fix-h93-directive`, `fix-h93-directive-verify`, `fix-h93-directive-2` removed with their saves; scratch evidence remains under `.work/evidence/build-v0-0-15-4-hunt/h93/`.
    - docs/shadow/current/django_strawberry_framework__utils__directives.stripped.py
    - docs/shadow/current/django_strawberry_framework__utils__directives.overview.md
    - Prompt:
        - Use django_strawberry_framework/utils/directives.py as the entry point. Read docs/shadow/current/django_strawberry_framework__utils__directives.stripped.py and docs/shadow/current/django_strawberry_framework__utils__directives.overview.md for baseline orientation, then hunt the connected live system and implement every confirmed root-cause fix.
    - Iteration: 2026-12-27 the ordering observation is closed: no contract says which of two bad arguments is named first.

- [x] django_strawberry_framework/utils/errors.py
    - Status: no-bugs
    - Item: h94
    - Iteration: 2026-12-25 fresh Worker-1 dispatched; fix copy `fix-h94-errors` only if a defect confirms.
    - Worker-1 pass 1: No bugs, no fix copy (record `.work/evidence/build-v0-0-15-4-hunt/h94/record-1.md`, audit ok 14/14; probes 1–6 85 unit rows + live sequences, `test_errors.py` 563 + neighbours 85 + live scalars 284 passed via `heavy`; candidates refuted at feasibility gate). Fresh Worker-2 pass 1 (`hunt/h94/verify-1`) dispatched.
    - Result: No bugs. Evidence: workspace `hunt/h94/hunt` + `hunt/h94/verify-1`; PG/floors unverified, sharded inapplicable by construction, per records.
    - Verification: Passed. Expected-before-diagnosis: per-row expectations from C1–C14 recorded in `expectation.md` before reading Worker-1 dispositions (envelope/key-map/numeric/integer/temporal spellings; RecursionError/cycle/lazy/partial feasibility predictions R1–R4; DST-gap escape and huge-exponent cost as strongest attacks). Evidence: reruns of probes 1/2/3/4/6 at `hunt/h94/verify-1` reproducing Worker-1 profiles exactly; independent probes (DST 370-midnight scan zero escapes; depth-3000 RecursionError mechanism with reach in helpers vs `unstorable_text` depth-5000 clean; live HTTP depth-200/900/2000 refused by `max_value_depth` policy bound 20 before helpers; huge-exponent <1ms; non-finite spelling table; cyclic hang bounded; lazy-messages split table; partial-factory miss on fake PG conn); oracles via `heavy` — `tests/utils/test_errors.py` 563 passed/78 skipped, `test_write_values.py`+`test_query_bind.py` 85 passed, live `test_scalars_mutation_api.py` 284 passed/66 skipped, all exit 0. Audit 11/11 ok.
    - Iteration: 2026-12-25 verifier flag for maintainer (not a defect here): `partial(ClientCursor)` reads as server-side binding (fractional-offset refusal missed); psycopg annotates `type[Cursor[Row]]` so callables are undocumented shape — ruling callables supported would make it a Low.
    - Cleanup: Released workspace `hunt/h94`; no files changed; record/probes kept under `.work/evidence/build-v0-0-15-4-hunt/h94/` for closeout gc.
    - docs/shadow/current/django_strawberry_framework__utils__errors.stripped.py
    - docs/shadow/current/django_strawberry_framework__utils__errors.overview.md
    - Prompt:
        - Use django_strawberry_framework/utils/errors.py as the entry point. Read docs/shadow/current/django_strawberry_framework__utils__errors.stripped.py and docs/shadow/current/django_strawberry_framework__utils__errors.overview.md for baseline orientation, then hunt the connected live system and implement every confirmed root-cause fix.
    - Iteration: 2026-12-27 the `partial(ClientCursor)` flag is closed as not a defect: psycopg types `cursor_factory` as a class, so a callable is outside the contract.

- [x] django_strawberry_framework/utils/execution_mode.py
    - Status: no-bugs
    - Item: h95
    - Iteration: 2026-12-25 fresh Worker-1 dispatched; fix copy `fix-h95-execution` only if a defect confirms.
    - Worker-1 pass 1: No bugs, no fix copy (record `.work/evidence/build-v0-0-15-4-hunt/h95/record-1.md`, audit ok 3/3; probe1 46/47 with deliberate-fail control, census dispatch sites clean, targeted suites 45 passed via `heavy`). Fresh Worker-2 pass 1 (`hunt/h95/verify-1`) dispatched.
    - Result: No bugs. Evidence: workspace `hunt/h95/hunt` + `hunt/h95/verify-1`; PG/sharded inapplicable by construction, floors unverified per records.
    - Verification: Passed. Expected-before-diagnosis: expectation.md (written from CR1–CR6 before reading the diagnosis): bound SYNC + loop thread must refuse typed `SyncMisuseError` at every dispatch site, nested exit must restore the enclosing mode, no binding must fall back to ambient loop, copied-context/token behaviour per CR6. Evidence: probe1 rerun 46/47 (PC0 deliberate-fail control) hunt-20261226T114806-df7404, probe2 6/7 by construction hunt-20261226T114824-0cebe5, independent probe3 5/5 hunt-20261226T114947-a77df5 (mutation-in-nested with row-absent + outer restore, copied-context rebind/restore on loop thread, subscription cancelled mid-stream), targeted suites 45 passed hunt-20261226T114958-02760e; audit 3/3 ok. All four disproven candidates confirmed upstream/feasibility/documented on independent trace.
    - Cleanup: Released workspace `hunt/h95`; no files changed; record/probes kept under `.work/evidence/build-v0-0-15-4-hunt/h95/` for closeout gc.
    - docs/shadow/current/django_strawberry_framework__utils__execution_mode.stripped.py
    - docs/shadow/current/django_strawberry_framework__utils__execution_mode.overview.md
    - Prompt:
        - Use django_strawberry_framework/utils/execution_mode.py as the entry point. Read docs/shadow/current/django_strawberry_framework__utils__execution_mode.stripped.py and docs/shadow/current/django_strawberry_framework__utils__execution_mode.overview.md for baseline orientation, then hunt the connected live system and implement every confirmed root-cause fix.

- [x] django_strawberry_framework/utils/imports.py
    - Status: no-bugs
    - Item: h96
    - Iteration: 2026-12-25 fresh Worker-1 dispatched; fix copy `fix-h96-imports` only if a defect confirms.
    - Worker-1 pass 1: No bugs, no fix copy (record `.work/evidence/build-v0-0-15-4-hunt/h96/record-1.md`, audit ok 5/5; 45+-shape hostile battery clean, 20 targeted tests pass). Fresh Worker-2 pass 1 (`hunt/h96/verify-1`) dispatched.
    - Result: No bugs. Evidence: workspace `hunt/h96/hunt` + `hunt/h96/verify-1`; construction-time seams only (no wire reach), PG/sharded inapplicable by construction, per records.
    - Verification: Passed. Expected-before-diagnosis: recorded in `.work/evidence/build-v0-0-15-4-hunt/h96/verify-1/expectation.md` (rows E1-E5, priors R1-R3, attacks A1-A3) before any probe ran. Evidence: probe1 rerun 45+-shape battery row-identical + probe2 rerun + independent probe3 (eviction/new-module re-hit, None-sentinel guard cause, partial-init completion, all 8 real targets plain on Django 6.1.4, all 8 floor-hint renderings, 5/5 pyproject matches) + targeted tests 20/20 (12 imports + 8 floor-governance) at hunt/h96/verify-1 (hunt-20261226T115651-607f30, hunt-20261226T115701-3b271a, hunt-20261226T115711-5b943d, hunt-20261226T115725-8dc7dd); audit ok 4/4; digests at 83a798b34 (imports.py 5468abd3e... unchanged).
    - Cleanup: Released workspace `hunt/h96`; no files changed; record/probes kept under `.work/evidence/build-v0-0-15-4-hunt/h96/` for closeout gc.
    - docs/shadow/current/django_strawberry_framework__utils__imports.stripped.py
    - docs/shadow/current/django_strawberry_framework__utils__imports.overview.md
    - Prompt:
        - Use django_strawberry_framework/utils/imports.py as the entry point. Read docs/shadow/current/django_strawberry_framework__utils__imports.stripped.py and docs/shadow/current/django_strawberry_framework__utils__imports.overview.md for baseline orientation, then hunt the connected live system and implement every confirmed root-cause fix.

- [x] django_strawberry_framework/utils/input_values.py
    - Status: no-bugs
    - Item: h97
    - Iteration: 2026-12-25 fresh Worker-1 dispatched; fix copy `fix-h97-input` only if a defect confirms.
    - Worker-1 pass 1: No bugs, no fix copy (record `.work/evidence/build-v0-0-15-4-hunt/h97/record-1.md`, audit ok 6/6; live depth refusals verbatim, 118 targeted nodes pass, 57-row hostile battery). Fresh Worker-2 pass 1 (`hunt/h97/verify-1`) dispatched.
    - Result: No bugs. Evidence: workspace `hunt/h97/hunt` + `hunt/h97/verify-1`; PG/sharded inapplicable by construction, floors unverified, per records.
    - Verification: Passed. Expected-before-diagnosis: CR-1 real-str keys only (typed refusal else); CR-2 dict base-slot/dataclass mapping walk, [] empty, None other; CR-3 identity None/UNSET only; CR-4 LOGIC>RELATED>LEAF, filter non-walkable None / order typed refusal, never supplied-as-[]; CR-5 depth<=cap passes (default 8, int knob named), >cap shared ConfigurationError, never RecursionError. Evidence: expectation.md written pre-diagnosis; reruns at hunt/h97/verify-1 — probe1 hunt-20261226T120657-58a913 57 PASS/0 FAIL/31 NOTE CONTROL=1; probe2 live hunt-20261226T120706-f46cea 9 PASS/0 FAIL (depth-9 filter + depth-14 cyclic order sentences verbatim, shallow controls clean, zero RecursionError); independent probe3 hunt-20261226T120817-68be0f 25 PASS/0 FAIL/9 NOTE (8-passes/9-refuses both walkers, hostile dict/list base slots, lazy+gettext keys typed-refused, non-walkable never []); heavy pytest hunt-20261226T120901-1ef2ff 118 passed/0 skipped. R1/R2/R3 programmatic-only robustness rows, fail-closed.
    - Cleanup: Released workspace `hunt/h97`; no files changed; record/probes kept under `.work/evidence/build-v0-0-15-4-hunt/h97/` for closeout gc.
    - docs/shadow/current/django_strawberry_framework__utils__input_values.stripped.py
    - docs/shadow/current/django_strawberry_framework__utils__input_values.overview.md
    - Prompt:
        - Use django_strawberry_framework/utils/input_values.py as the entry point. Read docs/shadow/current/django_strawberry_framework__utils__input_values.stripped.py and docs/shadow/current/django_strawberry_framework__utils__input_values.overview.md for baseline orientation, then hunt the connected live system and implement every confirmed root-cause fix.

- [x] django_strawberry_framework/utils/inputs.py
    - Status: fixed-low
    - Item: h98
    - Iteration: 2026-12-25 fresh Worker-1 dispatched; fix copy `fix-h98-inputs` only if a defect confirms.
    - Worker-1 pass 1: Fixed Low, two defects (D1 override-published Related* branch keyed off declarations downstream — BFS/filter bag/classifier publish-first resolution; D2 `build_strawberry_input_class` raw `SyntaxError` on non-identifier attrs now typed refusal) in `fix-h98-inputs`, gate PASS 26/26 at exactly 93,000/93,000 package lines, pin `refs/work/fix-h98-inputs/save-1`, audit ok 9/9 (record `.work/evidence/build-v0-0-15-4-hunt/h98/record-1.md`). Fresh Worker-2 pass 1 (`hunt/h98/verify-1`, verify copy `fix-h98-inputs-verify`) dispatched on the pin. Coordinator note: package at cap after this fix — later landings must fit the budget (fold/compress, gate-checked).\n    - Verification: revision-needed. D1/D2 confirmed fixed (pre-fix hunt-20261226T153215-eab68c; post-fix probe 27/29, 10 new nodes fail per-layer on hunk reverts; neighbours match). Challenges: R1 (blocks landing) `test_sets.py::test_visibility_unresolved_model_less_child_names_unresolved` passes on base production, fails with fix (1546 passed/1 failed/4 skipped) — `_published_related_filter` eagerly expands `_filter_table`, replacing the `<unresolved>` diagnostic; R2 (Low, pre-existing) override branch→leaf replacement still keyed off declarations (readers return `None` for published leaf). Severity Low for D1/D2/R1/R2 (all loud). Evidence `.work/evidence/build-v0-0-15-4-hunt/h98/verify-1/record-verify-1.md`.\n    - Iteration: 2026-12-25 workspace `hunt/h98/verify-1` released; fresh Worker-1 pass 2 dispatched on existing fix copy `fix-h98-inputs` (confirm R1/R2, preserve diagnostic, complete publish-first leaf-replace if same root), re-gate + save; Worker-2 re-verifies (verify-2) on the new pin.
    - Worker-1 pass 2: R1 + R2 both confirmed and fixed (R1: `_published_related_filter` answers None on expansion refusal so `<unresolved>` labelling returns; R2: `PUBLISHED_LEAF` sentinel three-way readers + classifier LEAF mark, same root no separate card); full `tests/filters/test_sets.py` 1547 passed/4 skipped; gate PASS 26/26 at 93,000/93,000; pin `refs/work/fix-h98-inputs/save-2` (record `.work/evidence/build-v0-0-15-4-hunt/h98/record-2.md`). Fresh Worker-2 pass 2 (`hunt/h98/verify-2`, verify copy `fix-h98-inputs-verify2`) dispatched on the pin.
    - Result: Fixed Low, committed `46addd0` (9 paths). Landing put package at 93,027/93,000 (27 over cap — h99/h100/h101 lines landed since pass-2 base); compression pass dispatched to remove ≥30 lines behavior-preservingly before close.
    - Verification: Passed. Expected-before-diagnosis: expectation.md (C1-C14 + D1/D2/R1/R2; R1 base <unresolved> preserved, R2 three-way readers serving leaf both families). Evidence: pre-fix workspace hunt-20261226T183340-05209e 13/27; post-fix probe 40/40 incl. exact-row live executes add/replace/leaf and R1 reader->None; 13 targeted nodes passed, full tests/filters/test_sets.py 1547 passed/4 skipped, neighbours 284/110/780+1skip/265; pass-2 hunks revert file-by-file -> R1/R2 fail per layer, all restored byte-identical; ruff/trailing-commas clean, zero suppression growth, package 93,000/93,000 in verify copy; audit ok 1/1.
    - Iteration: 2026-12-25 landed `46addd0` then measured 93,027/93,000 (27 over). Fresh Worker-1 pass 3 dispatched: behavior-preserving compression (fold twins/delete dead in h98-touched files first) in fresh copy at current HEAD, gate incl. line count, save; Worker-2 verify-3 re-checks behavior preservation. Item closes on that verdict; copies removed after.
    - Worker-1 pass 3: compression −57 lines (92,970/93,000; comments/docstrings −53 AST-identical modulo docstrings + one twin-refusal fold −2 + guard comment −2) in `fix-h98-inputs-3`, gate PASS 26/26, pin `refs/work/fix-h98-inputs-3/save-1` (record `.work/evidence/build-v0-0-15-4-hunt/h98/record-3.md`). Fresh Worker-2 pass 3 (`hunt/h98/verify-3`, verify copy `fix-h98-inputs-verify3`) dispatched.
    - Verification (pass 3): Passed. Expected-before-diagnosis: AST-identical modulo docstrings except the named inputs.py keyword/non-identifier fold with byte-identical messages; D1/D2/R1/R2 unchanged; package 92,970/93,000. Evidence: AST probe input_values equal, inputs diff single fold region, messages equal on 9 attrs; filters/sets, filters/inputs, orders/sets byte-identical to 46addd0; heavy 14 nodes passed compressed and with twin guards restored, utils+orders 320 passed, full tests/filters/test_sets.py 1547 passed/4 skipped; citations 54 OK, ruff/trailing-commas clean, line count 92,970/93,000 in verify copy.
    - Cleanup: compression landed 2 paths and committed `1f27f63` (package 92,970/93,000); `hunt/h98` workspaces released; copies `fix-h98-inputs`, `fix-h98-inputs-3`, `fix-h98-inputs-verify3` removed with their saves (verify-1/verify2 copies removed earlier); scratch evidence remains under `.work/evidence/build-v0-0-15-4-hunt/h98/`. Item closed.
    - docs/shadow/current/django_strawberry_framework__utils__inputs.stripped.py
    - docs/shadow/current/django_strawberry_framework__utils__inputs.overview.md
    - Prompt:
        - Use django_strawberry_framework/utils/inputs.py as the entry point. Read docs/shadow/current/django_strawberry_framework__utils__inputs.stripped.py and docs/shadow/current/django_strawberry_framework__utils__inputs.overview.md for baseline orientation, then hunt the connected live system and implement every confirmed root-cause fix.

- [x] django_strawberry_framework/utils/introspection.py
    - Status: fixed-low
    - Item: h99
    - Iteration: 2026-12-25 fresh Worker-1 dispatched; fix copy `fix-h99-introspec` only if a defect confirms.
    - Worker-1 pass 1: Fixed Low — `describe` final bare `{value!r}` branch let a builtin container holding a >4300-digit int raise raw `ValueError` past every typed-refusal caller (six callers proved); fix absorbs `ValueError` only for builtin-container-owned `__repr__` in `fix-h99-introspec`, gate PASS, pin `refs/work/fix-h99-introspec/save-1`, audit ok 5/5 (record `.work/evidence/build-v0-0-15-4-hunt/h99/record-1.md`). Fresh Worker-2 pass 1 (`hunt/h99/verify-1`, verify copy `fix-h99-introspec-verify`) dispatched on the pin.
    - Result: Fixed Low, committed `288c7f9`. `describe` absorbs `ValueError` only when the dispatched repr slot is a builtin container's own (MRO walk to first `__repr__` owner); consumer reprs still propagate. Adjacent bare `{raw_name!r}` sites in `types/base.py` left to that file's item (h79, already ticked — recorded in verify record).
    - Verification: Passed. Expected-before-diagnosis: from CR1–CR10, a builtin container (exact or slot-inheriting) holding a >4300-digit int must read `an unprintable <kind>` through `describe` so every typed-refusal caller lands `ConfigurationError`, while a consumer `__repr__`'s own `ValueError` still propagates (CR6 second level, CR10); severity Low and tier `tests/` agreed. Evidence: pre-fix workspace replay `hunt-20261226T135131-05cac3` 26/26 as predicted; post-fix verify-copy probes 26/26 + 5/5 MRO-ownership edges; production hunk reverted — exactly the 15 absorption probe rows and 8 test rows fail (8 failed/373 passed) vs 381 passed fixed; restored byte-identical (`95c1720546a4…`); `canonical.py` AST-identical modulo docstrings; ruff clean.
    - Cleanup: landed 5 paths and committed `288c7f9`; `hunt/h99` workspaces released; copies `fix-h99-introspec` + `fix-h99-introspec-verify` removed with their saves; scratch evidence remains under `.work/evidence/build-v0-0-15-4-hunt/h99/`.
    - docs/shadow/current/django_strawberry_framework__utils__introspection.stripped.py
    - docs/shadow/current/django_strawberry_framework__utils__introspection.overview.md
    - Prompt:
        - Use django_strawberry_framework/utils/introspection.py as the entry point. Read docs/shadow/current/django_strawberry_framework__utils__introspection.stripped.py and docs/shadow/current/django_strawberry_framework__utils__introspection.overview.md for baseline orientation, then hunt the connected live system and implement every confirmed root-cause fix.

- [x] django_strawberry_framework/utils/lazy.py
    - Status: fixed-low
    - Item: h100
    - Iteration: 2026-12-25 fresh Worker-1 dispatched; fix copy `fix-h100-lazy` only if a defect confirms.
    - Worker-1 pass 1: No bugs, no fix copy (record `.work/evidence/build-v0-0-15-4-hunt/h100/record-1.md`, audit ok 6/6; probes 28+20+8+5 rows, oracles 66 passed; robustness rows recorded, none filed). Fresh Worker-2 pass 1 (`hunt/h100/verify-1`) dispatched.
    - Verification: revision-needed. Confirmed Low defect: `permissions.py::_validate_fields` (via public `apply_cascade_permissions(fields=...)`) identity-checks/iterates the raw value, so `fields=SimpleLazyObject(lambda: None)` raises `ConfigurationError` where plain `None` walks all edges and the docstring promises judged-as-stood-for; sibling CR2 gates unwrap first and answer correctly. Evidence in `.work/evidence/build-v0-0-15-4-hunt/h100/verify-1/verify-record-1.md` (audit 8/8; attack run hunt-20261226T153125-364b0f). All other claims reproduced and agreed.
    - Iteration: 2026-12-25 workspace `hunt/h100/verify-1` released; fresh Worker-1 pass 2 dispatched to confirm the defect itself, fix at owner (unwrap-first in `_validate_fields`) + permanent test in `tests/test_permissions.py` in fix copy `fix-h100-lazy`; Worker-2 re-verifies on the pin.
    - Worker-1 pass 2: defect confirmed independently (hunt-20261226T154137-f29e58); fixed at owner unwrap-first via `iter_of` (net-zero production lines) in `fix-h100-lazy`, gate PASS 26/26 (92,987/93,000), pin `refs/work/fix-h100-lazy/save-1` (record `.work/evidence/build-v0-0-15-4-hunt/h100/record-2.md`). Fresh Worker-2 pass 2 (`hunt/h100/verify-2`, verify copy `fix-h100-lazy-verify`) dispatched on the pin.
    - Result: Fixed Low, committed `f85f135`. `_validate_fields` unwraps first (None-check/iterate unwrapped via `iter_of`); proxied None now walks all edges like plain None. Defect was in connected `permissions.py`, not the lazy target itself (target sound).
    - Verification: Passed. Expected-before-diagnosis: expectation.md (verify-2 scratch) written from CR1–CR6 + baseline `_validate_fields` docstring before diagnoses were read. Evidence: independent probe pre-fix at hunt/h100/verify-2 (hunt-20261226T161620-b6a29a, exit 0): proxy-none RAISED ConfigurationError calls=1 at owner and public entry, plain-none/proxy-list OK, proxy-str control refused; post-fix in fix-h100-lazy-verify: proxy-none=None calls=1, nested proxy-none=None, public query-equal-plain=True, all other shapes byte-identical; targeted via heavy 22 passed; production hunk reverted → 1 failed pre-fix error, restored byte-identical (1e53d7fb…); numstat 6/6 net-zero production, package 92,987/93,000; basedpyright 0 errors, no Any/cast/suppression growth; ruff clean. Severity Low confirmed.
    - Cleanup: landed 2 paths and committed `f85f135`; `hunt/h100` workspaces released; copies `fix-h100-lazy` + `fix-h100-lazy-verify` removed with their saves; scratch evidence remains under `.work/evidence/build-v0-0-15-4-hunt/h100/`.
    - docs/shadow/current/django_strawberry_framework__utils__lazy.stripped.py
    - docs/shadow/current/django_strawberry_framework__utils__lazy.overview.md
    - Prompt:
        - Use django_strawberry_framework/utils/lazy.py as the entry point. Read docs/shadow/current/django_strawberry_framework__utils__lazy.stripped.py and docs/shadow/current/django_strawberry_framework__utils__lazy.overview.md for baseline orientation, then hunt the connected live system and implement every confirmed root-cause fix.

- [x] django_strawberry_framework/utils/permissions.py
    - Status: fixed-low
    - Item: h101
    - Iteration: 2026-12-25 fresh Worker-1 dispatched; fix copy `fix-h101-permissi` only if a defect confirms.
    - Worker-1 pass 1: Fixed Low — `invoke_permission_method` non-callable slot spelled with bare `{method!r}` escaped raw `ValueError` for >4300-digit int slots instead of promised `ConfigurationError`; one-line `safe_repr` fix (net 0 package lines) in `fix-h101-permissi`, gate PASS, pin `refs/work/fix-h101-permissi/save-1`, audit ok 5/5 (record `.work/evidence/build-v0-0-15-4-hunt/h101/record-1.md`). Fresh Worker-2 pass 1 (`hunt/h101/verify-1`, verify copy `fix-h101-permissi-verify`) dispatched on the pin.
    - Result: Fixed Low, committed `9322c11`. Non-callable gate slot now spelled via `safe_repr` (`an unprintable <kind>` on digit-limit); ordinary rendering identical. Unit + live tests at both tiers.
    - Verification: Passed. Expected-before-diagnosis: recorded in `.work/evidence/build-v0-0-15-4-hunt/h101/verify-1/expectation.md` from CR1–CR10 + CR6 fail-closed invoker contract before the fix diff was read. Evidence: pre-fix workspace probe `hunt-20261226T183002-84f8d2` — control 42 → `ConfigurationError`, huge-int/list slots escape `ValueError`; post-fix typed refusal at owner + live (clean `data:null` + exact message, zero DB writes); production line reverted → 4 failed with pre-fix `ValueError` at the old line, restored byte-identical; targeted 92 passed via `heavy`; ruff clean; severity Low and both tiers agreed. Audit ok.
    - Cleanup: landed 3 paths and committed `9322c11`; `hunt/h101` workspaces released; copies `fix-h101-permissi` + `fix-h101-permissi-verify` removed with their saves; scratch evidence remains under `.work/evidence/build-v0-0-15-4-hunt/h101/`.
    - docs/shadow/current/django_strawberry_framework__utils__permissions.stripped.py
    - docs/shadow/current/django_strawberry_framework__utils__permissions.overview.md
    - Prompt:
        - Use django_strawberry_framework/utils/permissions.py as the entry point. Read docs/shadow/current/django_strawberry_framework__utils__permissions.stripped.py and docs/shadow/current/django_strawberry_framework__utils__permissions.overview.md for baseline orientation, then hunt the connected live system and implement every confirmed root-cause fix.

- [x] django_strawberry_framework/utils/policies.py
    - Status: no-bugs
    - Item: h102
    - Iteration: 2026-12-25 fresh Worker-1 dispatched; fix copy `fix-h102-policies` only if a defect confirms.
    - Worker-1 pass 1: No bugs, no fix copy (record `.work/evidence/build-v0-0-15-4-hunt/h102/record-1.md`, audit ok 5/5; probes 1–3 + oracle suites 309 passed; h99-delta R1 robustness row only). Fresh Worker-2 pass 1 (`hunt/h102/verify-1`) dispatched.
    - Result: No bugs. Evidence: workspace `hunt/h102/hunt` + `hunt/h102/verify-1`; construction-only boundary (no wire reach), PG/sharded inapplicable, floors unverified, per records.
    - Verification: Passed. Expected-before-diagnosis: recorded in `.work/evidence/build-v0-0-15-4-hunt/h102/verify-1/expectation.md` from CR1–CR9 before the diagnosis was read. Evidence: probe1 rerun hunt-20261226T184219-6952bc pass=23 fail=0 control_detected=1 (current-main rerun hunt-20261226T184551-9332bd pass=23, huge rows typed); probe2 hunt-20261226T184230-22bf6e pass=3; probe3 hunt-20261226T184255-75020b pass=4; independent attack hunt-20261226T184337-a20cd7 + hunt-20261226T184539-7f4505 (current main: all six huge rows typed 'an unprintable ...', gated-fails=0); targeted suites via heavy hunt-20261226T184438-b2c46e 309 passed; policies digest fe9d4806... identical at baseline/records/shared; R2-R5 robustness rows judged trusted-code. Audit ok 7/7.
    - Cleanup: Released workspace `hunt/h102`; no files changed; record/probes kept under `.work/evidence/build-v0-0-15-4-hunt/h102/` for closeout gc.
    - docs/shadow/current/django_strawberry_framework__utils__policies.stripped.py
    - docs/shadow/current/django_strawberry_framework__utils__policies.overview.md
    - Prompt:
        - Use django_strawberry_framework/utils/policies.py as the entry point. Read docs/shadow/current/django_strawberry_framework__utils__policies.stripped.py and docs/shadow/current/django_strawberry_framework__utils__policies.overview.md for baseline orientation, then hunt the connected live system and implement every confirmed root-cause fix.

- [x] django_strawberry_framework/utils/query_bind.py
    - Status: no-bugs
    - Item: h103
    - Iteration: 2026-12-25 fresh Worker-1 dispatched; fix copy `fix-h103-query` only if a defect confirms.
    - Worker-1 pass 1: No bugs, no fix copy (record `.work/evidence/build-v0-0-15-4-hunt/h103/record-1.md`, audit ok 13/13; probe5 boundaries 20/20, oracles 23 + live 198 passed; R1–R4 robustness rows only). Fresh Worker-2 pass 1 (`hunt/h103/verify-1`) dispatched.
    - Result: No bugs. Evidence: workspace `hunt/h103/hunt` + `hunt/h103/verify-1`; real-PG/floors unverified (CI), sharded inapplicable by construction, per records.
    - Verification: Passed. Expected-before-diagnosis: recorded in `.work/evidence/build-v0-0-15-4-hunt/h103/verify-1/expectation.md` from CR1–CR6 before replay/attacks. Evidence: probe5 20/20 (SQLite ±2^63 boundaries + PG typed-scalar stand-in both signs), probe2 19/2 (held-vs-built naming), probe3 shared-provenance `Exists` + async named refusals, probe6 count/str/reuse seams, independent probe 10/10 (exclude/range built-after-guard, OR-empty, async Exists, annotation alias, tuple __in, longest-prefix, held-unnamed OverflowError), `tests/utils/test_query_bind.py` 23 passed + live dated/serializer-bind suites 198 passed/63 skipped; audit ok 8/8. R1–R4 judged robustness on own trace (unreachable via shipped callers).
    - Cleanup: Released workspace `hunt/h103`; no files changed; record/probes kept under `.work/evidence/build-v0-0-15-4-hunt/h103/` for closeout gc.
    - docs/shadow/current/django_strawberry_framework__utils__query_bind.stripped.py
    - docs/shadow/current/django_strawberry_framework__utils__query_bind.overview.md
    - Prompt:
        - Use django_strawberry_framework/utils/query_bind.py as the entry point. Read docs/shadow/current/django_strawberry_framework__utils__query_bind.stripped.py and docs/shadow/current/django_strawberry_framework__utils__query_bind.overview.md for baseline orientation, then hunt the connected live system and implement every confirmed root-cause fix.

- [x] django_strawberry_framework/utils/querysets.py
    - Status: fixed-medium
    - Item: h104
    - Iteration: 2026-12-25 fresh Worker-1 dispatched; fix copy `fix-h104-queryset` only if a defect confirms.
    - Worker-1 pass 1: Fixed Medium — `_with_prefetch_children_served` examined only `lookup.queryset`; GenericPrefetch per-model querysets escaped all checks (windowed silently recomputed, cross-alias split, combined raw NotSupportedError) and Manager children crashed raw AttributeError instead of typed prefetch defect; fix iterates every child entry per-entry checks/serving in `fix-h104-queryset`, gate PASS (93,000/93,000 in copy), pin `refs/work/fix-h104-queryset/save-1`, audit ok 8/8 (record `.work/evidence/build-v0-0-15-4-hunt/h104/record-1.md`). Fresh Worker-2 pass 1 (`hunt/h104/verify-1`, verify copy `fix-h104-queryset-verify`) dispatched on the pin.
    - Result: Fixed Medium, committed `d87d10a`. Every lookup child queryset checked/served per entry; non-QuerySet entries typed-refused. 7 unit + 1 live HTTP tests.
    - Verification: Passed. Expected-before-diagnosis: every Prefetch child at any depth checked/served per-entry (spec-045 D2/D5), all defects typed ConfigurationError never raw (D6), sliced+to_attr acceptance unchanged (D4). Evidence: pre-fix workspace runs hunt-20261226T222325-b65c43 + hunt-20261226T222405-746ee6 (windowed generic silently served global-rank-2 pk=26; combined raw NotSupportedError; cross-alias raw ConnectionDoesNotExist; public-constructor Manager child raw AttributeError in seal); post-fix verify copy typed `prefetch` refusals per entry, combined generic served end-to-end, mixed entries refuse whole, lazy-QS clean served; tests 35 passed post-fix (7 new + 28 neighbours incl. sliced-child-with-to-attr) + 1 live HTTP passed, reverted 6 failed/1 passed (clean control); ruff clean, zero suppression growth, audit ok 2/2. Severity Medium (silent visibility recompute reproduced; sliced exclusion correct per D4); tiers accepted (generic unit-only — no fakeshop GFK publisher; manager-child live over HTTP).
    - Cleanup: landed 3 paths and committed `d87d10a`; `hunt/h104` workspaces released; copies `fix-h104-queryset` + `fix-h104-queryset-verify` removed with their saves; scratch evidence remains under `.work/evidence/build-v0-0-15-4-hunt/h104/`.
    - docs/shadow/current/django_strawberry_framework__utils__querysets.stripped.py
    - docs/shadow/current/django_strawberry_framework__utils__querysets.overview.md
    - Prompt:
        - Use django_strawberry_framework/utils/querysets.py as the entry point. Read docs/shadow/current/django_strawberry_framework__utils__querysets.stripped.py and docs/shadow/current/django_strawberry_framework__utils__querysets.overview.md for baseline orientation, then hunt the connected live system and implement every confirmed root-cause fix.

- [x] django_strawberry_framework/utils/relations.py
    - Status: fixed-low
    - Item: h105
    - Iteration: 2026-12-25 fresh Worker-1 dispatched; fix copy `fix-h105-relation` only if a defect confirms.
    - Worker-1 pass 1: Fixed Low, three defects (D1 bare `models.Model` raw AttributeError in strict/lenient relations readers; D2 pk-less abstract models crash key readers raw; D3 `generated_column_source` raw FieldDoesNotExist/AttributeError where CR7 promises None) at owner via `mro_attr` reads in `fix-h105-relation`, gate PASS, pin `refs/work/fix-h105-relation/save-1`, audit ok 10/10 (record `.work/evidence/build-v0-0-15-4-hunt/h105/record-1.md`). Fresh Worker-2 pass 1 (`hunt/h105/verify-1`, verify copy `fix-h105-relation-verify`) dispatched on the pin. Note: maintainer raised package cap to 95,000 (`b4b81da0b`) during hunt.
    - Result: Fixed Low, committed `0e2a50e`. Root/pk-less/no-field shapes answer CR1–CR7 typed/lenient answers at owner; `is_model_class` unchanged. 3 unit + 1 orders tests.
    - Verification: Passed. Expected-before-diagnosis: expectation.md C1–C9 (bare Model typed/lenient answers per reader, is_model_class root-inclusive True unchanged, abstract subclasses admitted with pk-less pk terminal None preserved, concrete pk/attname answers byte-identical, generated_column_source None for any non-generated column). Evidence: pre-fix workspace hunt-20261226T222416-f333a1 (D1 18/18 root rows raw AttributeError '_meta', D2 key readers raw on None pk, D3 FieldDoesNotExist on ghost column, OrderSet-over-Model raw) vs post-fix verify copy (classify→PathResolutionError, require→ConfigurationError, lenient→empty/None/verbatim, OrderSet→'invalid order path', D3 (None,None) with real Shelf generated round-trip unchanged); revert proof 4/4 new nodes fail then restored byte-identical 708907e6992a; oracle agree pre/post on 5 paths vs Django lookup_spawns_duplicates; attacks held (lazy proxy non-model, StrEnum typed, abstract-base publish preserved). Tests via heavy: relations+orders 667 passed, neighbours 320 passed/4 skipped — exactly as claimed. Severity Low confirmed (declaration-time, fail-loud, no wire/data/auth impact); tier confirmed (no live test owed: changed lines refuse/publish before any request; concrete preservation proved by live neighbours). R4 routing confirmed: FilterSet-over-Model and DjangoType-over-Model still raw post-fix — adjacent owners, correctly out of scope. Zero suppression growth; audit ok 2/2.
    - Cleanup: landed 3 paths and committed `0e2a50e`; `hunt/h105` workspaces released; copies `fix-h105-relation` + `fix-h105-relation-verify` removed with their saves; scratch evidence remains under `.work/evidence/build-v0-0-15-4-hunt/h105/`.
    - docs/shadow/current/django_strawberry_framework__utils__relations.stripped.py
    - docs/shadow/current/django_strawberry_framework__utils__relations.overview.md
    - Prompt:
        - Use django_strawberry_framework/utils/relations.py as the entry point. Read docs/shadow/current/django_strawberry_framework__utils__relations.stripped.py and docs/shadow/current/django_strawberry_framework__utils__relations.overview.md for baseline orientation, then hunt the connected live system and implement every confirmed root-cause fix.

- [x] django_strawberry_framework/utils/sessions.py
    - Status: no-bugs
    - Item: h106
    - Iteration: 2026-12-25 fresh Worker-1 dispatched; fix copy `fix-h106-session` only if a defect confirms.
    - Worker-1 pass 1: No bugs, no fix copy (record `.work/evidence/build-v0-0-15-4-hunt/h106/record-1.md`, audit ok 5/5 from shared-checkout pool — disclosed deviation: records-cwd binding keyed stale tree, evidence rerun `--fresh` bound to shared HEAD `0e2a50e7a`; probes 62+25 rows, suites 64 + live 5 + channels 4 passed). Fresh Worker-2 pass 1 (`hunt/h106/verify-1`) dispatched.
    - Result: No bugs. Evidence: workspace `hunt/h106/hunt` + `hunt/h106/verify-1`; PG/sharded inapplicable by construction, floor 3.10 unverified, per records.
    - Verification: Passed. Expected-before-diagnosis: CR-S1..CR-S7 expectation recorded first in verify-1/expectation.md. Evidence: probes replayed at hunt/h106/verify-1 shared-bound to HEAD 0e2a50e7a (probe1 30/0/32, probe2 21/0/4, independent probe3 46/0/16 incl. huge-int set/frozenset/nested typed, delattr AttributeError, 0/empty-lazy truthiness); suites 64 passed, live auth 5 passed, channels-logout 4 passed; audit ok 6/6 from shared cwd (records-cwd audit FAILs by pool locality, explained). TODO-13/14 + nested + cross-loop concur as trusted-code documentation rows; no wire input reaches engine/scope/state selection.
    - Cleanup: Released workspace `hunt/h106`; no files changed; record/probes kept under `.work/evidence/build-v0-0-15-4-hunt/h106/` for closeout gc.
    - docs/shadow/current/django_strawberry_framework__utils__sessions.stripped.py
    - docs/shadow/current/django_strawberry_framework__utils__sessions.overview.md
    - Prompt:
        - Use django_strawberry_framework/utils/sessions.py as the entry point. Read docs/shadow/current/django_strawberry_framework__utils__sessions.stripped.py and docs/shadow/current/django_strawberry_framework__utils__sessions.overview.md for baseline orientation, then hunt the connected live system and implement every confirmed root-cause fix.

- [x] django_strawberry_framework/utils/strings.py
    - Status: fixed-low
    - Item: h107
    - Iteration: 2026-12-25 fresh Worker-1 dispatched; fix copy `fix-h107-strings` only if a defect confirms.
    - Worker-1 pass 1: Fixed Low — assembled generated GraphQL names (`type_name_for`, `choice_enum_name`) published unchecked; legal non-ASCII names escaped schema construction as raw `GraphQLError` instead of `ConfigurationError` naming the declaration; fix moves `check_graphql_name` to cycle-free strings.py and validates at both seams in `fix-h107-strings`, gate PASS 26/26 round 2, pin `refs/work/fix-h107-strings/save-1`, audit ok 7/7 (record `.work/evidence/build-v0-0-15-4-hunt/h107/record-1.md`). Fresh Worker-2 pass 1 (`hunt/h107/verify-1`, verify copy `fix-h107-strings-verify`) dispatched on the pin.
    - Verification pass 1: revision-needed (scope only; filed fix passes everything — 34+3 nodes, revert 3 DID NOT RAISE, Low + finalize-tier confirmed). Blocker: `utils/inputs.py::generated_input_type_name` (model/form/serializer write-flavour spine) publishes unchecked (`CaféProbeFormInput` raw GraphQLError post-fix e2e) — same CR-3/feasibility/root. Coordinator ruling: complete at the spine in this item (h98 R2 precedent), not a separate card. Evidence `.work/evidence/build-v0-0-15-4-hunt/h107/verify-1/record.md`.\n    - Iteration: 2026-12-25 workspace `hunt/h107/verify-1` released; fresh Worker-1 pass 2 dispatched on existing fix copy `fix-h107-strings` (confirm spine escape, validate at `generated_input_type_name`, schema-build test, gate+save); Worker-2 re-verifies (verify-2) on the new pin.
    - Worker-1 pass 2: spine escape confirmed (all three flavour derivers unchecked) and fixed at `generated_input_type_name` owner + strings seam docstring; 4 new pins (spine, form finalize e2e, model/serializer spots); gate PASS round 3, pin `refs/work/fix-h107-strings/save-2` (record `.work/evidence/build-v0-0-15-4-hunt/h107/record-2.md`). Fresh Worker-2 pass 2 (`hunt/h107/verify-2`, verify copy `fix-h107-strings-verify2`) dispatched on the pin.
    - Result: Fixed Low, committed `034af69` (14 paths). Assembled names validated at `type_name_for`, `choice_enum_name`, and the `generated_input_type_name` spine via shared `check_graphql_name` in strings.py.
    - Verification: Passed. Expected-before-diagnosis: expectation.md (CR-1..CR-4 + CR-3 spine contract, written before record-1/record-2/verify-1 were read). Evidence: workspace pre-fix hunt-20261227T020518-a8861a (spine + all three flavour derivers unchecked, e2e raw GraphQLError 'CaféProbeFormInput', Plain control builds); verify-copy post-fix same probe (all café/dunder/digit stages typed ConfigurationError naming the base at spine + derivers, ASCII byte-identical, empty base 'Input' passes, e2e Café ConfigurationError); spine revert -> 4 new pins failed (DID NOT RAISE x3 + forms raw GraphQLError), pass-1 spot-revert -> 3 seam pins DID NOT RAISE, both restored hash-identical; targeted 19 passed (4 new + pass-1 neighbours) + 267 passed (test_strings + test_inputs whole files) via heavy; sibling audit clean (all deriver/builder/pascal_case consumers route through checked seams); ruff/format/trailing-commas clean, zero suppression growth. Severity Low and schema-build tier confirmed.
    - Cleanup: landed 14 paths and committed `034af69`; `hunt/h107` workspaces released; copies `fix-h107-strings`, `fix-h107-strings-verify`, `fix-h107-strings-verify2` removed with their saves; scratch evidence remains under `.work/evidence/build-v0-0-15-4-hunt/h107/`.
    - docs/shadow/current/django_strawberry_framework__utils__strings.stripped.py
    - docs/shadow/current/django_strawberry_framework__utils__strings.overview.md
    - Prompt:
        - Use django_strawberry_framework/utils/strings.py as the entry point. Read docs/shadow/current/django_strawberry_framework__utils__strings.stripped.py and docs/shadow/current/django_strawberry_framework__utils__strings.overview.md for baseline orientation, then hunt the connected live system and implement every confirmed root-cause fix.

- [x] django_strawberry_framework/utils/typing.py
    - Status: no-bugs
    - Item: h108
    - Iteration: 2026-12-25 fresh Worker-1 dispatched; fix copy `fix-h108-typing` only if a defect confirms.
    - Worker-1 pass 1: No bugs, no fix copy (record `.work/evidence/build-v0-0-15-4-hunt/h108/record-1.md`, audit ok 6/6; probes 1–3 + suites 85 passed; R1–R6 robustness rows only). Fresh Worker-2 pass 1 (`hunt/h108/verify-1`) dispatched.
    - Result: No bugs. Evidence: workspace `hunt/h108/hunt` + `hunt/h108/verify-1`; PG/sharded inapplicable by construction, floor unverified, per records.
    - Verification: Passed. Expected-before-diagnosis: CR-1..CR-8 as in expectation.md. Evidence: verify-1 reruns probe1 hunt-20261226T235516-331bb4, probe2 hunt-20261226T235525-e21c94, probe3 hunt-20261226T235534-fbca01, attack hunt-20261226T235616-9c53f9 (all exit 0, CONTROL OK), targeted suites hunt-20261226T235627-9cefa1 85 passed; typing digest 4fe8772a…245a bound on current shared HEAD 0e2a50e7; R1–R6 confirmed robustness rows only. Audit 6/6.
    - Cleanup: Released workspace `hunt/h108`; no files changed; record/probes kept under `.work/evidence/build-v0-0-15-4-hunt/h108/` for closeout gc.
    - docs/shadow/current/django_strawberry_framework__utils__typing.stripped.py
    - docs/shadow/current/django_strawberry_framework__utils__typing.overview.md
    - Prompt:
        - Use django_strawberry_framework/utils/typing.py as the entry point. Read docs/shadow/current/django_strawberry_framework__utils__typing.stripped.py and docs/shadow/current/django_strawberry_framework__utils__typing.overview.md for baseline orientation, then hunt the connected live system and implement every confirmed root-cause fix.

- [x] django_strawberry_framework/utils/widgets.py
    - Status: fixed-low
    - Item: h109
    - Iteration: 2026-12-25 fresh Worker-1 dispatched; fix copy `fix-h109-widgets` only if a defect confirms.
    - Worker-1 pass 1: Fixed Low — `reads_json_text` keyed only on `widget_keys == ["name"]`, so one-widget MultiWidgets reading the bare key answered True and JSON text cleaned to `['{"a": 1}']` instead of `[{"a": 1}]` (owner docstring: MultiWidget never text); fix also requires `_sub_widgets(widget, "name") is None` (+1 line) in `fix-h109-widgets`, gate PASS, pin `refs/work/fix-h109-widgets/save-1`, audit ok 4/4 (record `.work/evidence/build-v0-0-15-4-hunt/h109/record-1.md`). Fresh Worker-2 pass 1 (`hunt/h109/verify-1`, verify copy `fix-h109-widgets-verify`) dispatched on the pin.
    - Result: Fixed Low, committed `9c7ca04`. Bare-key assembling widgets never read JSON text; plain widgets unchanged. Unit + live HTTP pins.
    - Verification: Passed. Expected-before-diagnosis: recorded in expectation.md from B4 + reads_json_text docstring before reading the diff. Evidence: pre-fix workspace run hunt-20261227T013314-bec2d4 exit 0 (bare dict/suffixed/lazy all True, presented clean ['{"a": 1}']); post-fix probe in verify copy all False with whole-clean [{"a": 1}], attacks clean (SplitDateTime/SelectDate/RangeWidget/custom suffix False, TextInput True, B3 ConfigurationError unchanged); targeted tests 195 collected 80P/115S fixed vs 2F/1P reverted; ruff clean, zero suppression growth, audit ok 1/1. Low severity + tiers agreed.
    - Cleanup: landed 3 paths and committed `9c7ca04`; `hunt/h109` workspaces released; copies `fix-h109-widgets` + `fix-h109-widgets-verify` removed with their saves; scratch evidence remains under `.work/evidence/build-v0-0-15-4-hunt/h109/`.
    - docs/shadow/current/django_strawberry_framework__utils__widgets.stripped.py
    - docs/shadow/current/django_strawberry_framework__utils__widgets.overview.md
    - Prompt:
        - Use django_strawberry_framework/utils/widgets.py as the entry point. Read docs/shadow/current/django_strawberry_framework__utils__widgets.stripped.py and docs/shadow/current/django_strawberry_framework__utils__widgets.overview.md for baseline orientation, then hunt the connected live system and implement every confirmed root-cause fix.

- [x] django_strawberry_framework/utils/write_transaction.py
    - Status: no-bugs
    - Item: h110
    - Iteration: 2026-12-25 fresh Worker-1 dispatched; fix copy `fix-h110-write-tx` only if a defect confirms.
    - Worker-1 pass 1: No bugs, no fix copy (record `.work/evidence/build-v0-0-15-4-hunt/h110/record-1.md`, audit ok 11/11; probe2 positive control + barrier rows, suites 50P/1S + guards 8/8 + live atomicity 25P/3S; lexical slips/other-thread escape documented request-thread scope, robustness only). Fresh Worker-2 pass 1 (`hunt/h110/verify-1`) dispatched.
    - Result: No bugs. Evidence: workspace `hunt/h110/hunt` + `hunt/h110/verify-1`; PG real/sharded/floors unverified (no maintainer word), per records.
    - Verification: Passed. Expected-before-diagnosis: recorded in `h110/verify-1/expectation.md` before independent probes/tests (C1–C10). Evidence: probes 1–4 rerun at `hunt/h110/verify-1` (42 lexical rows; probe2 27/27 positive control + barrier rows; probe3 lifecycle; probe4 partial arming) + independent probe5 28/28 (nested disarm keeps outer barrier, nested empty phase closes grant, pre-existing `PRAGMA ON (1,)` preserved, hostile wire value bound as param only, pk substitution + UUID canonical, conflict gate on `needs_rollback`, thread-sensitive `sync_to_async` write rejected) + suites 50P/1S, guard nodes 9P, live atomicity 25P/3S; audit ok 9/9. Dismissals judged on own trace (wire values reach SQL only as bound params).
    - Cleanup: Released workspace `hunt/h110`; no files changed; record/probes kept under `.work/evidence/build-v0-0-15-4-hunt/h110/` for closeout gc.
    - docs/shadow/current/django_strawberry_framework__utils__write_transaction.stripped.py
    - docs/shadow/current/django_strawberry_framework__utils__write_transaction.overview.md
    - Prompt:
        - Use django_strawberry_framework/utils/write_transaction.py as the entry point. Read docs/shadow/current/django_strawberry_framework__utils__write_transaction.stripped.py and docs/shadow/current/django_strawberry_framework__utils__write_transaction.overview.md for baseline orientation, then hunt the connected live system and implement every confirmed root-cause fix.

- [x] django_strawberry_framework/utils/write_values.py
    - Status: no-bugs
    - Item: h111
    - Iteration: 2026-12-25 fresh Worker-1 dispatched; fix copy `fix-h111-write-val` only if a defect confirms.
    - Worker-1 pass 1: No bugs, no fix copy (record `.work/evidence/build-v0-0-15-4-hunt/h111/record-1.md`, audit ok 10/10; 5 probes 81 rows PASS across all three write flavours, oracles 283 + 43 passed; deferred-instance candidate disproved — Django normalizes `update_fields` before pre_save). Fresh Worker-2 pass 1 (`hunt/h111/verify-1`) dispatched.
    - Result: No bugs. Evidence: workspace `hunt/h111/hunt` + `hunt/h111/verify-1`; PG/sharded/floors unverified, per records.
    - Verification: Passed. Expected-before-diagnosis: recorded in `.work/evidence/build-v0-0-15-4-hunt/h111/verify-1/expectation.md` from C1–C8 before reading Worker-1's diagnosis/matrix. Evidence: probes 1–5 rerun byte-identical at `hunt/h111/verify-1` (32/32, 20/20, 7/7, 13/13, 9/9) + independent probe6 35/35 and probe7 mechanism trace + suites 283 passed and 43 passed/2 skipped through `heavy`; audit ok 12/12. Deferred-save diagnosis never queries on any flavour save shape probed; MTI `save_base` bypass escape judged robustness-only (no flavour calls save_base).
    - Cleanup: Released workspace `hunt/h111`; no files changed; record/probes kept under `.work/evidence/build-v0-0-15-4-hunt/h111/` for closeout gc.
    - docs/shadow/current/django_strawberry_framework__utils__write_values.stripped.py
    - docs/shadow/current/django_strawberry_framework__utils__write_values.overview.md
    - Prompt:
        - Use django_strawberry_framework/utils/write_values.py as the entry point. Read docs/shadow/current/django_strawberry_framework__utils__write_values.stripped.py and docs/shadow/current/django_strawberry_framework__utils__write_values.overview.md for baseline orientation, then hunt the connected live system and implement every confirmed root-cause fix.

- [x] django_strawberry_framework/views.py
    - Status: no-bugs
    - Item: h112
    - Iteration: 2026-12-25 fresh Worker-1 dispatched; fix copy `fix-h112-views` only if a defect confirms.
    - Worker-1 pass 1: No bugs, no fix copy (record `.work/evidence/build-v0-0-15-4-hunt/h112/record-1.md`, audit ok 6/6; probe1 91-row matrix, probe2 40 live wire rows, probe3 real-ASGI + handoff, suites 256 + 59 passed; 3 robustness rows fail feasibility gate). Fresh Worker-2 pass 1 (`hunt/h112/verify-1`) dispatched.
    - Result: No bugs. Evidence: workspace `hunt/h112/hunt` + `hunt/h112/verify-1`; PG/sharded inapplicable by construction, floors unverified, per records.
    - Verification: Passed. Expected-before-diagnosis: recorded in `.work/evidence/build-v0-0-15-4-hunt/h112/verify-1/expectation.md` before record-1 was read (spec-046 D6/7/9/10/17/18). Evidence: probes 1–3 rerun row-identical at hunt/h112/verify-1 (probe1 57P/33O/1 probe-artifact FAIL, probe2 6P/34O, probe3 6P/4O) + independent probe5 56P/15O/8 FAIL all adjudicated probe/transport artifacts (probe6 ASGI counted alpha/huge CL 413 4/4, WSGI unparsable-CL truncation is Django's content_length=0; probe7 valid-token CSRF+actor PASS, deep-nesting interpreter calibration) + suites 256 passed and 59 passed via heavy; audit ok 8/8. Robustness rows judged on own trace, agree Worker-1.
    - Cleanup: Released workspace `hunt/h112`; no files changed; record/probes kept under `.work/evidence/build-v0-0-15-4-hunt/h112/` for closeout gc.
    - docs/shadow/current/django_strawberry_framework__views.stripped.py
    - docs/shadow/current/django_strawberry_framework__views.overview.md
    - Prompt:
        - Use django_strawberry_framework/views.py as the entry point. Read docs/shadow/current/django_strawberry_framework__views.stripped.py and docs/shadow/current/django_strawberry_framework__views.overview.md for baseline orientation, then hunt the connected live system and implement every confirmed root-cause fix.

- [x] django_strawberry_framework/write_mixins.py
    - Status: no-bugs
    - Item: h113
    - Iteration: 2026-12-25 fresh Worker-1 dispatched; fix copy `fix-h113-write-mix` only if a defect confirms.
    - Worker-1 pass 1: No bugs, no fix copy (record `.work/evidence/build-v0-0-15-4-hunt/h113/record-1.md`, audit ok 7/7; probes 45+29+6 rows PASS, suites 95 passed; stale flag: shared write_mixins differs by h98-compression fold into `normalize_field_selection` — verifier re-checks on current shared). Fresh Worker-2 pass 1 (`hunt/h113/verify-1`) dispatched.
    - Result: No bugs. Evidence: workspace `hunt/h113/hunt` + `hunt/h113/verify-1`; PG/sharded inapplicable by construction, floors unverified, per records.
    - Verification: Passed. Expected-before-diagnosis: recorded in `.work/evidence/build-v0-0-15-4-hunt/h113/verify-1/expectation.md` from C1–C6 before probe bodies/adjudications were relied on. Evidence: probe1 rerun 45/0 (`hunt-20261227T025603-15d117`), probe2 rerun 29 PASS + I2/I3 adjudicated (`hunt-20261227T025614-61291b`), probe3 finalize-retry 6/6 (`hunt-20261227T025624-864b56`), independent probe4 26/0 (`hunt-20261227T025634-c6fe3c`: shared-text fold one-shot fields-first, StrEnum exact/dup, alias-vs-override, dict gated, seal rebind/del/vars inert, live-list-clear denied twice), suites via `heavy` 95 passed (`hunt-20261227T025651-8b2c0a`); audit ok 5/5. Shared binding vs records fold diff adjudicated (normalize_field_selection + kw_only reorder, all shared sites keyword).
    - Cleanup: Released workspace `hunt/h113`; no files changed; record/probes kept under `.work/evidence/build-v0-0-15-4-hunt/h113/` for closeout gc. All 113 file items closed.
    - docs/shadow/current/django_strawberry_framework__write_mixins.stripped.py
    - docs/shadow/current/django_strawberry_framework__write_mixins.overview.md
    - Prompt:
        - Use django_strawberry_framework/write_mixins.py as the entry point. Read docs/shadow/current/django_strawberry_framework__write_mixins.stripped.py and docs/shadow/current/django_strawberry_framework__write_mixins.overview.md for baseline orientation, then hunt the connected live system and implement every confirmed root-cause fix.

## Scenarios

- [x] Scenario: Pagination window semantics
    - Status: fixed-low
    - Iteration: 2026-12-25 fresh Worker-1 dispatched (`hunt/pagination/hunt`); fix copy `fix-s1-pagination` only if a defect confirms.
    - Worker-1 pass 1: Fixed Low D1 — keyset `last: 0` + `before:` served `hasNextPage: true` on empty window where `first: 0` serves `false` (R12/R8 broken; `_consume_fallback` read `first_supplied` before `last:0→first:0` conversion); 1-line fix in `fix-s1-pagination`, gate PASS, pin `refs/work/fix-s1-pagination/save-1`, audit ok 11/11 (record `.work/evidence/build-v0-0-15-4-hunt/pagination/record-1.md`). Fresh Worker-2 pass 1 (`hunt/pagination/verify-1`, verify copy `fix-s1-pagination-verify`) dispatched on the pin.
    - Result: Fixed Low, committed `8be7953`. Converted `last:0` page answers `hasNextPage` like `first:0` at the `_consume_fallback` discriminator. Live test added.
    - Verification: Passed. Expected-before-diagnosis: recorded in `.work/evidence/build-v0-0-15-4-hunt/pagination/verify-1/expectation.md` from R1–R14 before the fix diff was read. Evidence: pre-fix workspace replay reproduced signature exactly — probe1 54 PASS/2 FAIL (6 algebra mismatches, all `last:0+before:`), probe2 19 PASS/2 FAIL (nested oracle n=17 + async parity); post-fix verify copy probe1 56/56, probe2 21/21, independent probe3 attacks 34/34 (zero cells, nonzero exact flags, guard, tamper, LIMIT charge monotone); pre-fix probe3 27 PASS/7 FAIL (only zero-before cells). Targeted pytest via `heavy`: 25 passed post-fix; production line reverted in verify copy only, 1 failed/2 passed, restored byte-identical. Severity Low confirmed (flag-only on empty zero page; no leaked rows), live tier correct, audit ok 5/5.
    - Cleanup: landed 2 paths and committed `8be7953`; `hunt/pagination` workspaces released; copies `fix-s1-pagination` + `fix-s1-pagination-verify` removed with their saves; scratch evidence remains under `.work/evidence/build-v0-0-15-4-hunt/pagination/`.
    - Prompt:
        - connection.py, keyset.py, relay.py: cursor round trips fix schema, order and key context; first/last/after/before algebra; a bigger document never charges less on a named charge dimension. Hunt the contract across every entry point; implement every confirmed root-cause fix.

- [x] Scenario: Authorization and visibility across actors
    - Status: fixed-high
    - Iteration: 2026-12-25 fresh Worker-1 dispatched (`hunt/authorization/hunt`); fix copy `fix-s2-authorization` only if a defect confirms.
    - Worker-1 pass 1: one confirmed SENSITIVE High defect (abstract: planned many-side child seeded from a default manager whose `all()` override answers per request is treated cacheable by the cross-request plan cache — predicate checked only `get_queryset`, seed seam is `manager.all()`; cross-actor rows served on actor switch; violates CR-A6/CR-A3). Fix ready + gate PASS in `fix-s2-authorization` (pin `refs/work/fix-s2-authorization/save-1`) but NOT landed: HUNT sensitive path (SECURITY.md maintainer decides disclosure before any reproducer lands in tracked files). All other authorization axes verified clean (record `.work/evidence/build-v0-0-15-4-hunt/authorization/record-1.md`, audit ok from shared cwd). Fresh Worker-2 pass 1 (`hunt/authorization/verify-1`, verify copy `fix-s2-authorization-verify`) dispatched scratch-only on the pin.
    - Verification: Passed (sensitive, scratch-only). Expected-before-diagnosis: recorded in `.work/evidence/build-v0-0-15-4-hunt/authorization/verify-1/expectation.md` from CR-A1..CR-A7 before replay. Evidence: pre-fix workspace replay reproduced cross-request serving of another actor's seeded child rows from a cached plan (predicate row all()=False pre-fix; live second-actor read = cache hit serving first actor's rows), post-fix verify copy replans per request serving each actor its own rows; feasibility rechecked in installed Django source; reverted-predicate run failed the live test plus both all() predicate rows (3F/5P) and byte-identical restore passed; severity High independently confirmed. Counts: post-fix 11 passed (claimed 8 + 3 neighbours); ruff clean, zero suppression growth, spec-003 B1 rename sweep clean. Verify copy `fix-s2-authoriz-verify` (brief name exceeded 24-char limit), pin `refs/work/fix-s2-authoriz-verify/save-1`.
    - Status: blocked (sensitive). Maintainer decision owed (SECURITY.md path): disclosure ruling + landing ruling for fix copy `fix-s2-authorization` (gate PASS, verified; contains tracked reproducer test — must not land before the ruling). Copies `fix-s2-authorization` + `fix-s2-authoriz-verify` retained unlanded with saves; evidence scratch-only under `.work/evidence/build-v0-0-15-4-hunt/authorization/`. All non-sensitive axes of this scenario verified clean.
    - Iteration: 2026-12-27 no longer blocked: commit `023df9e89` on main carries the fix (code, unit and live tests, spec-003 wording; CHANGELOGTODO entry 1227).
    - Result: Fixed High, committed `023df9e89`. A default manager that overrides `all()` keeps its plan out of the cross-request cache, as one that overrides `get_queryset()` does (`utils/querysets.py::manager_answers_per_request`).
    - Prompt:
        - utils/querysets.py seal, mutations/permissions.py, resource_policy.py, optimizer/_context.py: forbidden rows absent across actor switches, prefetch and reverse relations, cache reuse across executions, awaitable truthiness, point-in-time authorization. Hunt the contract across every entry point; implement every confirmed root-cause fix.

- [x] Scenario: Transaction and session lifecycle under interruption
    - Status: fixed-low
    - Iteration: 2026-12-25 fresh Worker-1 dispatched (`hunt/transaction/hunt`); fix copy `fix-s3-transaction` only if a (non-sensitive) defect confirms.
    - Worker-1 pass 1: Fixed Low — `authorization_phase` unwound per-alias disarms with a bare loop; one alias's disarm failure skipped every later alias leaving its connection at SQLite `query_only=ON` (poisoning later writes on the thread; C-T6 per-alias restore violated; fail-closed preserved, availability only); index-tracked disarm loop (later disarms run, first failure re-raises) in `fix-s3-transaction`, gate PASS pass 4, pin `refs/work/fix-s3-transaction/save-1`, audit ok 4/4 (record `.work/evidence/build-v0-0-15-4-hunt/transaction/record-1.md`). Fresh Worker-2 pass 1 (`hunt/transaction/verify-1`, verify copy `fix-s3-transaction-verify`) dispatched on the pin.
    - Result: Fixed Low, committed `34b2763`. Later-alias disarms always run; first failure re-raises. Live barrier-disarm test added.
    - Verification: Passed. Expected-before-diagnosis: recorded in `.work/evidence/build-v0-0-15-4-hunt/transaction/verify-1/expectation.md` (C-T6 E1-E7) before the fix diff was read. Evidence: pre-fix probe hunt-20261227T075133-bba5f7 8 FAIL incl. second alias (1,) + readonly later write; post-fix probe core PASS; nested PASS; live test 1 passed fixed / 1 failed+1 error reverted in verify copy, restored byte-identical; oracle suite 50 passed 1 skipped; ruff + trailing-commas clean; zero suppression growth; audit ok. Severity Low concurred (availability only, fail-closed preserved); live tier correct.
    - Cleanup: landed 4 paths and committed `34b2763`; `hunt/transaction` workspaces released; copies `fix-s3-transaction` + `fix-s3-transact-verify` removed with their saves; scratch evidence remains under `.work/evidence/build-v0-0-15-4-hunt/transaction/`.
    - Prompt:
        - utils/write_transaction.py, the three write pipelines, consumers.py: locks, rollback, commit hooks, cancellation, sync_to_async boundaries, failure during failure handling. Hunt the contract across every entry point; implement every confirmed root-cause fix.

## Integration and final gate


- [x] Package integration
    - Status: no-bugs
    - Iteration: 2026-12-25 coordinator re-inventory: no package `.py` added/removed/renamed since baseline `3543648c` (93 modified); fresh Worker-1 dispatched (`hunt/integration/hunt`); fix copy `fix-integration` only if a (non-sensitive) defect confirms.
    - Worker-1 pass 1: No bugs, no fix copy (record `.work/evidence/build-v0-0-15-4-hunt/integration/record-1.md`, audit ok 11/11; re-inventory confirms 0 package add/remove/rename, 93 modified; import graph 127/127 three orders, exports/typing mirror/star coherent, version single-sourced, flavor parity, finalize lifecycle + remedy, actor-switch visibility ± plan cache, SDL semantic-current). Stale list: 54 verified items digest-moved by external movers (grouped by mover in record; h26/h28/h47/h52/h88/h90 priors superseded as current); re-dispatch owned by coordinator after integration verification. Fresh Worker-2 pass 1 (`hunt/integration/verify-1`) dispatched.
    - Result: No bugs. Evidence: workspace `hunt/integration/hunt` + `hunt/integration/verify-1`; PG/sharded/floor unverified, per records.
    - Verification: Passed. Expected-before-diagnosis: expectation.md (CR-I1..CR-I7, written pre-diagnosis). Evidence: shared-bound battery hunt-20261227T081752-acaf4c exit 0 all rows PASS (127x4 import orders + bogus control, __all__/TYPE_CHECKING/star + DRF-guard both ways, flavor parity, finalize-twice/late-remedy, actor A-B-A ± cache on data, SDL 16452==16452 + perturbed control); tests/base/test_init.py 15 passed; SDL+tests/test_apps.py 9 passed; stale sample 16/16; re-inventory + line count 92,972/95,000 re-derived. Corrections recorded by verifier: Worker-1 probes bound records tree (re-run shared-bound passes); stale count 54 is upper bound (scan5 dead arm) — per-item re-dispatch may prune doc-only movers.
    - Cleanup: Released workspace `hunt/integration`; no files changed; record/probes kept under `.work/evidence/build-v0-0-15-4-hunt/integration/` for closeout gc.
    - Iteration: 2026-12-25 stale re-verifications dispatched by mover cluster (fresh Worker-2 each): A `1da02d9bc` h30/h31/h51/h55/h70/h74; B `034af693a` h75/h79/h80/h81/h98; C `46addd036` h24/h25/h60; D `0d52e650f` h48/h49/h53/h54; E `38dcdd985` h16/h22/h68; F `f13b8854f` h02/h14/h17; G `6c14f334f` h13/h43; H `8e0201bfd` h45/h50; I `cd0a3b390` h37/h63; J singles (split J1/J2). Each re-derives code-digest movement with corrected token first (doc-only movers pruned without probe), then replays each truly-stale item's verdict core on current source.
    - Stale A (`1da02d9bc`): h30, h31, h51, h55, h70, h74 all code-moved + verdict-holds (record `.work/evidence/build-v0-0-15-4-hunt/stale-a/record.md`; targeted nodes pass on current shared HEAD `34b2763d8`).
    - Stale B (`034af693a`): h75, h79, h80, h81, h98 all code-moved + verdict-holds, no prunes (record `.work/evidence/build-v0-0-15-4-hunt/stale-b/record.md`).
    - Stale C (`46addd036`): h24, h25, h60 all code-moved + verdict-holds, no prunes (record `.work/evidence/build-v0-0-15-4-hunt/stale-c/record.md`).
    - Stale D (`0d52e650f`): h48, h49, h53, h54 all code-moved + verdict-holds, no prunes (record `.work/evidence/build-v0-0-15-4-hunt/stale-d/record.md`).
    - Stale E (`38dcdd985`): h16, h22, h68 all code-moved + verdict-holds (record `.work/evidence/build-v0-0-15-4-hunt/stale-e/record.md`).
    - Stale F (`f13b8854f`): h02, h14, h17 all code-moved + verdict-holds (record `.work/evidence/build-v0-0-15-4-hunt/stale-f/record.md`).
    - Stale G (`6c14f334f`): h13, h43 both code-moved + verdict-holds (record `.work/evidence/build-v0-0-15-4-hunt/stale-g/record.md`).
    - Stale H (`8e0201bfd`): h45, h50 both code-moved + verdict-holds (record `.work/evidence/build-v0-0-15-4-hunt/stale-h/record.md`).
    - Stale I (`cd0a3b390`): h37, h63 both code-moved + verdict-holds (record `.work/evidence/build-v0-0-15-4-hunt/stale-i/record.md`).
    - Stale J1 singles: h46 (target code-current, connected owner moved + holds), h34, h42, h58 code-moved + holds; h76, h73 code-current + holds (doc-only movers, corrected token unmoved); h59, h64, h61, h62, h69, h20 code-moved + holds — all twelve verdict-holds, none revision-needed (record `.work/evidence/build-v0-0-15-4-hunt/stale-j1/record.md`).
    - Stale J2 singles: h03, h11, h15 code-current + verdict-holds (doc-only movers); h19, h05, h06, h01, h08, h09, h97 code-moved + verdict-holds — all ten verdict-holds, none revision-needed (record `.work/evidence/build-v0-0-15-4-hunt/stale-j2/record.md`). All 54 stale candidates closed; final gate next.
    - Prompt:
        - Hunt the final live package across boundaries, including public exports and `__init__.py` files; implement every confirmed root-cause fix.

- [x] Final test gate
    - Status: complete; the sharded and Postgres rows wait for the weekly run
    - Lint gate: PASS — `heavy env DSF_WS_ROOT=/home/rio/.local/share/dsf-ws-15-4 uv run python scripts/workspace.py gate hunt --suites lint` from records copy, final run `hunt-20261227T095717-1291df` exit 0 (snapshot `1b9e482311efce4b133beb82bcb9d6f119491a34`; result `/home/rio/.local/share/dsf-ws-15-4/2b76ff483e557622/hunt/evidence/gate-hunt-20261227T102554-c2f0d4.json`). Earlier attempts failed only on typos in this progress file's truncated copy names (reworded; no code change).
    - Held landings retried: none landable — the one held fix (s2 sensitive) awaits the maintainer's SECURITY.md ruling (below); records copy lands at closeout with this file.
    - GitHub Actions: NOT dispatched — `gh` token for account riodw is invalid (`gh auth status`: token in default is invalid; re-authenticate with `gh auth login -h github.com`), so `gh workflow run django.yml` / `postgres.yml` could not be dispatched from this session. Carried suites (full suite + coverage gate, floor matrix, `FAKESHOP_SHARDED=1` rows, Postgres tier) therefore remain unverified on final main `34b2763d8` (package 92,972/95,000); maintainer action owed: renew `gh` auth, dispatch both workflows on current main, record run ids here. This is an environment/credential block, not a product failure: every fix copy gated PASS 26/26 before landing and every item ran targeted suites through `heavy`.
    - Iteration: 2026-12-27 GitHub Actions: `django.yml` run 52201680799 on `03fff856a`, which holds every commit of this run and `023df9e89`, passed: lint, the full suite on Python 3.14 with the latest Django and on the Python 3.10 / Django 5.2.20 floor, and the coverage gate. The `FAKESHOP_SHARDED=1` rows and `postgres.yml` have not run since this run's commits; the Monday schedule of both workflows carries them.
    - Owner: Worker-0
    - Prompt:
        - Run `uv run python scripts/workspace.py gate hunt --suites lint` (CI's lint job); the full suite, the floor cell, the 100% package coverage gate and the `FAKESHOP_SHARDED=1` / Postgres tiers never run locally. Record the GitHub Actions runs that carried them: the full `django.yml` matrix dispatched with `gh workflow run django.yml` and `postgres.yml` (HUNT.md "Integration and final gate").

## Owned changes

Path, item, symbols for every tracked edit or new file a verified item landed. A later item may build on a path listed here; any other dirty hunk is external.

- `django_strawberry_framework/extensions/error_policy.py`, `django_strawberry_framework/scalars.py` — h14 — variable-wrapper classification (`_is_unexpected` inner-error read), `BigInt` `GraphQLError` refusal — landing commit `65b4a125` (maintainer-landed, Worker-2 verified).
- `django_strawberry_framework/resource_policy.py` — h19 — `_BudgetScope.end`, `resource_budget` scope ending — landing commit `651cfbc6`.
- `django_strawberry_framework/extensions/resource_policy.py` — h19 — `_ResourcePolicyState.close` registration — landing commit `651cfbc6`.
- `docs/SPECS/spec-047-resource_policy-0_0_14.md` — h19 — Decision 2 restore paragraph + Test plan row — landing commit `651cfbc6`.
- `examples/fakeshop/test_query/test_resource_policy_api.py` — h19 — live setup-failure/nested-restore tests — landing commit `651cfbc6`.
- `django_strawberry_framework/extensions/operation_state.py` — h18 — `_operation_state` present-binding answer, plain setter dead-binding clear — landing commit `ce7e36f3`.
- `tests/extensions/test_operation_state.py` — h18 — copied-context permanent tests — landing commit `ce7e36f3`.
- `django_strawberry_framework/filters/base.py` — h20 — `RelatedFilter.get_queryset` querysetless refusal — landing commit `4360d8c6`.
- `tests/filters/test_base.py`, `examples/fakeshop/test_query/test_placeholder_related_filter_api.py` (new), `examples/fakeshop/apps/kanban/constants.py`, `docs/TREE.md` — h20 — refusal tests + generated listings — landing commit `4360d8c6`.
- `django_strawberry_framework/filters/finalizer.py`, `django_strawberry_framework/filters/inputs.py` — h22 — served-reach registration audit (`_served_reach`, `_flat_leaf_walk` hop check) — landing commit `1261d18e`.
- `docs/SPECS/spec-027-filters-0_0_8.md`, `tests/filters/test_finalizer.py` — h22 — served-reach wording + 11 tests — landing commit `1261d18e`.
- `django_strawberry_framework/forms/resolvers.py` — h28 — `_bind_under_form_keys` files-branch shallow copy — landing commit `dc9fa573`.
- `examples/fakeshop/test_query/test_uploads_api.py` — h28 — live prefixed QueryDict temp-upload test — landing commit `dc9fa573`.
- `django_strawberry_framework/management/commands/_imports.py`, `django_strawberry_framework/management/commands/inspect_django_type.py` — h34 — longest-prefix dotted walk (shorten on candidate/dot-prefix MNFE) — landing commit `d5c28c25`.
- `docs/GLOSSARY.md`, `docs/SPECS/spec-022-export_schema-0_0_7.md`, `docs/SPECS/spec-029-consumer_dx_cleanup-0_0_9.md`, `examples/fakeshop/db.sqlite3` (row 516), `tests/management/test_imports.py`, `tests/management/test_inspect_django_type.py` — h34 — round-trip wording/tests + generated Glossary row — landing commit `d5c28c25`.
- `docs/GLOSSARY.md`, `docs/README.md`, `examples/fakeshop/db.sqlite3` (row 446), `examples/fakeshop/test_query/test_debug_toolbar_api.py` — h35 — envelope-only introspection wording + live pin test (documentation-only; no production change) — landing commit `c994210a`.
- `django_strawberry_framework/optimizer/selections.py`, `django_strawberry_framework/types/resolvers.py` — h44 — `field_node_is_id_only` + forward-resolver elision gate — landing commit `9347a59d`.
- `examples/fakeshop/test_query/test_optimizer_union_elision_api.py` (new), `docs/TREE.md`, `examples/fakeshop/apps/kanban/constants.py` — h44 — live union elision tests + generated listings — landing commit `9347a59d`.
- `django_strawberry_framework/optimizer/nested_planner.py`, `django_strawberry_framework/optimizer/hints.py` — h46 — connection prefetch-hint plan-time refusal + ordinary-only docstring — landing commit `f018668e`.
- `tests/optimizer/test_walker.py`, `examples/fakeshop/test_query/test_optimizer_auto_api.py` — h46 — plan/live connection-hint refusal tests — landing commit `f018668e`.
- `django_strawberry_framework/types/finalizer.py` — h21 — retried-finalize rebinding of every type's filterset/orderset — landing commit `26627ff96` (maintainer-landed, Worker-2 verified).
- `django_strawberry_framework/connection.py` — h12 — `_resolve_last_page` count-first bounded fetch for offset last pages — landing commit `e0ee3b5ee` (maintainer-landed, Worker-2 verified).
- `django_strawberry_framework/filters/form_binding.py`, `django_strawberry_framework/filters/sets.py` — h23 — reset-binding so a self-cleaning filter form no longer recurses — landing commit `b3c8dc624` (maintainer-landed, Worker-2 verified).
- `django_strawberry_framework/filters/sets.py` — h25 — per-field permission gate runs before nested-branch derivation/validation — landing commit `1cdf3ab5d` (maintainer-landed, Worker-2 verified).
- `django_strawberry_framework/forms/sets.py`, `django_strawberry_framework/forms/inputs.py` — h29 (h27 extensions) — per-declaration relation-key refusal before cache lookup — landing commit `26d256d11` (maintainer-landed, Worker-2 verified).
- `django_strawberry_framework/mutations/inputs.py` — h38 — multi-table parent link never a mutation input — landing commit `ff951a588` (maintainer-landed, Worker-2 verified).
- `django_strawberry_framework/mutations/resolvers.py` — h41 — write answers the row its model's default manager hides (re-fetch) — landing commit `42d19fe94` (maintainer-landed, Worker-2 verified).
- `django_strawberry_framework/utils/context.py`, `tests/utils/test_context.py`, `examples/fakeshop/test_query/test_resource_policy_api.py` — h91 — delegating-context absent-key `KeyError` reads as missing (attribute read + clear) — landing commit `a04846c`.
- `django_strawberry_framework/auth/mutations.py`, `django_strawberry_framework/auth/queries.py`, `tests/auth/test_mutations.py`, `tests/auth/test_queries.py` — h93 — auth factories validate `directives=` before ledger declaration — landing commit `f9d08d1`.
- `django_strawberry_framework/rest_framework/serializer_converter.py`, `tests/rest_framework/test_converter.py` — h92 — annotation-less scalar conversion on serializer-only field refuses instead of publishing `Void` — landing commit `636bf42`.
- `django_strawberry_framework/utils/introspection.py`, `django_strawberry_framework/utils/canonical.py` (docstring), `tests/utils/test_introspection.py`, `tests/utils/test_canonical.py`, `tests/utils/test_inputs.py` — h99 — `describe` absorbs builtin-container repr `ValueError` (huge int member) as unprintable — landing commit `288c7f9`.
- `django_strawberry_framework/permissions.py`, `tests/test_permissions.py` — h100 — `_validate_fields` unwraps proxied `fields` before None-check/iterate — landing commit `f85f135`.
- `django_strawberry_framework/utils/permissions.py`, `tests/utils/test_permissions.py`, `examples/fakeshop/test_query/test_products_api.py` — h101 — `invoke_permission_method` spells non-callable slot via `safe_repr` — landing commit `9322c11`.
- `django_strawberry_framework/utils/inputs.py`, `django_strawberry_framework/utils/input_values.py`, `django_strawberry_framework/filters/inputs.py`, `django_strawberry_framework/filters/sets.py`, `django_strawberry_framework/orders/sets.py` (+ 4 test files) — h98 — published-entry BFS/bag/classifier resolution + `PUBLISHED_LEAF` sentinel + typed non-identifier refusal — landing commit `46addd0`; compression `utils/inputs.py` twin fold + `utils/input_values.py` comment condensation — commit `1f27f63` (package 92,970/93,000).
- `django_strawberry_framework/utils/querysets.py`, `tests/utils/test_querysets.py`, `examples/fakeshop/test_query/test_products_visibility_api.py` — h104 — `_with_prefetch_children_served` iterates every child queryset incl. GenericPrefetch entries — landing commit `d87d10a`.
- `django_strawberry_framework/utils/relations.py`, `tests/utils/test_relations.py`, `tests/orders/test_sets.py` — h105 — root/pk-less/no-field relations readers answer typed/lenient via `mro_attr` — landing commit `0e2a50e`.
- `django_strawberry_framework/utils/widgets.py`, `tests/utils/test_widgets.py`, `examples/fakeshop/test_query/test_form_widget_parts_api.py` — h109 — `reads_json_text` excludes assembling MultiWidgets via `_sub_widgets` — landing commit `9c7ca04`.
- `django_strawberry_framework/utils/strings.py`, `django_strawberry_framework/utils/inputs.py`, `django_strawberry_framework/sets_mixins.py`, `django_strawberry_framework/types/{converters,definition,base}.py` (+ 8 test files) — h107 — `check_graphql_name` validates assembled generated names at seams + spine — landing commit `034af69`.
- `django_strawberry_framework/connection.py`, `examples/fakeshop/test_query/test_keyset_api.py` — s1 pagination — `_consume_fallback` converted-page discriminator (`last == 0`) — landing commit `8be7953`.
- `django_strawberry_framework/utils/querysets.py`, `django_strawberry_framework/optimizer/nested_planner.py`, `django_strawberry_framework/optimizer/walker.py`, `docs/SPECS/spec-003-optimizer_nested_prefetch_chains-0_0_2.md`, `tests/utils/test_querysets.py`, `examples/fakeshop/test_query/test_manager_all_plan_cache_api.py` (new), `docs/TREE.md`, `examples/fakeshop/apps/kanban/constants.py` — s2 authorization — `manager_answers_per_request` keeps a per-request seed's plan uncached — landing commit `023df9e89`.
- `django_strawberry_framework/utils/write_transaction.py`, `examples/fakeshop/test_query/test_barrier_disarm_api.py` (new), `docs/TREE.md`, `examples/fakeshop/apps/kanban/constants.py` — s3 transaction — index-tracked per-alias barrier disarm loop — landing commit `34b2763`.

## Outcomes

Selected campaign complete (113 file items + 3 scenarios + package integration); nothing is blocked. Never whole-package clearance.

- File items: 113/113 closed — 61 no-bugs, 27 fixed-low, 2 fixed-medium in item statuses plus 18 `verified` maintainer-landed rechecks (h12 `e0ee3b5ee`, h21 `26627ff96`, h23 `b3c8dc624`, h25 `1cdf3ab5d`, h27+h29 `26d256d11`, h38 `ff951a588`, h41 `42d19fe94`, drift-accounted h44/h46/h82). This resumed session landed: h91 `a04846c`, h92 `636bf42`, h93 `f9d08d1`, h98 `46addd0`+`1f27f63`, h99 `288c7f9`, h100 `f85f135`, h101 `9322c11`, h104 `d87d10a`, h105 `0e2a50e`, h107 `034af69`, h109 `9c7ca04` (full ledger under `## Owned changes`).
- Scenarios: s1 pagination fixed-low `8be7953`; s3 transaction fixed-low `34b2763d8`; s2 authorization fixed-high `023df9e89`.
- Integration: no-bugs; re-inventory 0 package add/remove/rename (93 modified, 128 files, 92,972/95,000 lines at close).
- Stale: all 54 digest-moved verified items re-verified on current source by mover cluster (A–J2 records under evidence `stale-*/record.md`); every verdict held; 5 pruned as code-current (doc-only movers).
- Blocked: none.
- Final gate: lint PASS; full suite, floor and coverage PASS in Actions run 52201680799 on `03fff856a`. The sharded and Postgres rows are the weekly run's ("Final test gate").
- Commands actually run (all through `heavy`, targeted `-n0 --no-cov -p no:randomly`): per-item workspace probes + targeted pytest files/nodes (counts in each item block), every fix copy `work.py gate` PASS 26/26 incl. line count, `check_package_line_count.py` at landings, final `workspace.py gate hunt --suites lint` exit 0. Full suite/coverage/floor/sharded/Postgres tiers never run locally (Actions only, per AGENTS.md).
- Unexamined list: the Postgres and `FAKESHOP_SHARDED=1` cells of every item and scenario (weekly run). The non-defect rows h10, h79, h86, h93 and h94 left for the maintainer are closed in their items; robustness rows stay in the evidence records and are not defects under GOAL.md "Trust boundary".
- Closeout: records copy landed with this file; hunt workspaces released per item; every fix is on main, so no copy or evidence of this run is needed any longer.

Filled by Worker-0 at closeout before any scratch is removed.

# Bug hunt: 0.0.15

Status: complete
Mode: autonomous
Run id: `0.0.15-92e4efeb41640f38cae4167de27ae28c2217ef71`
Baseline commit: `92e4efeb41640f38cae4167de27ae28c2217ef71`
Run scope: this run hunted exactly one item, `django_strawberry_framework/utils/querysets.py`, by maintainer instruction. The other 101 file items, the three scenarios, package integration and the final gate were never dispatched here; "Items this run did not hunt" says what closed them.
Closed: 2026-12-28. The item prompts and the hunting brief, both generated text, are cut; `git show 21c1047c0:docs/bug_hunt/bug_hunt-0_0_15-querysets.md` holds the full file.

## Cycle baseline

`git status --short` at generation. Every path below is concurrent work: never edited, reverted, tidied, or attributed to an item. Worker 0 appends the `CYCLE_BASELINE` stash object once at start and nothing afterwards.

```text
 M AGENTS.md
 M START.md
 M docs/bug_hunt/HUNT.md
 D docs/bug_hunt/bug_hunt-0_0_15.md
 M docs/feedback.md
 M examples/fakeshop/test_query/test_transport_api.py
 M scripts/bug_hunt.py
 M tests/base/__init__.py
 M tests/base/test_conf.py
 M tests/base/test_init.py
 M tests/test_bug_hunt.py
?? docs/bug_hunt/bug_hunt-0_0_1555.md
?? docs/bug_hunt/worker-0.md
?? docs/bug_hunt/worker-1.md
?? docs/bug_hunt/worker-2.md
```

`CYCLE_BASELINE` = `3b5cf55ea5795fd2acf580d40e2adc0c191195b3`

## Hunted item

- [x] django_strawberry_framework/utils/querysets.py
    - Status: verified
    - Iteration: 1 — Worker 1 dispatched. ITEM_BASELINE `f4c98b853f229d3eb459765e8e9d3b9295e87043`; target digest at dispatch `3431cd8de10463bf40172dedc6a25fa15b09c18f`; workspace `<scratch>/hunt-ws/utils-querysets`.
    - Iteration: 1 — Worker 0 evidence table: package imported from `<scratch>/hunt-ws/utils-querysets/django_strawberry_framework/__init__.py` (re-printed by Worker 0 from inside the workspace, not taken on report); database target in-workspace; 4 + 18 tests collected, 0 setup-only errors; depended-on digest at run `3431cd8de10463bf40172dedc6a25fa15b09c18f` = digest at dispatch; positive control fails for the intended reason and passes for the concrete-target case; every claim carries a record link and a reach assertion (`_prefetch_relation_target_or_none(...) is _ProxyCategory`). No `invalid` and no `inconclusive` row fired; passed to Worker 2.
    - Iteration: 1 — Worker 2 dispatched expectation-first: phase 1 withheld Worker 1's diagnosis, the working-tree target, the item diff and Worker 1's workspace; Worker 2 recorded its expectation at `<scratch>/verify/expectation.md`, digest `238f5d024991004834b6c9c72942c32365549916`, before phase 2 handed over the diagnosis and the diff.
    - Defect: `_sealed_prefetch_related_lookups` compared the prefetch child's CONCRETE model against the DECLARED relation target. `_concrete_or_none` always reduces the child, while `_prefetch_relation_target_or_none` returns the raw `related_model`, which for a relation declared to a proxy model is the proxy class. `issubclass(<concrete>, <proxy of that concrete>)` is never true, so every prefetch child of a proxy-targeted relation failed the outer seal closed as `untrusted` -- including the relation's own proxy -- against the docstring's own promise that the check "must never fail-close a prefetch path Django supports". `optimizer/walker.py` keys its prefetch child on `field.related_model`, so the framework's own optimizer synthesised the refused shape with no consumer mistake.
    - Severity: Medium. Reachability: any read selecting a proxy-targeted relation, including through the optimizer with no hand-written `Prefetch`. Actor prerequisites: none. Likelihood: moderate. C/I/A: Availability only -- it fails closed, so no confidentiality or integrity loss. Blast radius: per-schema, every read of the affected path. Confidence: high, reproduced and failability-proved in both directions by two independent workspaces. No CVSS claimed.
    - Result: Fixed Medium. Files changed: `django_strawberry_framework/utils/querysets.py` (`::_sealed_prefetch_related_lookups` -- both operands reduced to their concrete model via the existing `_concrete_or_none`, docstring and inline comment restated to the concrete-table invariant), `tests/utils/test_querysets.py` (three rows: `test_prefetch_child_for_proxy_targeted_relation_seals[proxy]`, `[concrete]`, and the non-widening control `test_prefetch_child_over_unrelated_table_still_fails_for_proxy_target`). Validation: `uv run pytest tests/utils/test_querysets.py --no-cov -n0 -q` -> 319 passed, 3 failed, the 3 being the pre-existing HEAD failures recorded below; failability by reverting the production hunk in the workspace -> the two new rows fail, restored byte-identical, re-run passes; `uv run ruff format .` unchanged, `uv run ruff check --fix .` clean.
    - Verification: Passed. Expected-before-diagnosis: both the proxy-child and concrete-child cases must seal to `(plain QuerySet, None)` with a rebuilt exact `Prefetch` over a sealed child, because a proxy and its concrete model are one table and one row set, so refusing either is what the fail-closed prohibition forbids; predicted cause = asymmetric normalization of the two operands; predicted fix = reduce both to concrete and keep `issubclass` so the MTI-subclass direction still passes, without widening. Evidence: fresh workspace `<scratch>/hunt-ws/utils-querysets-verify`, package `__file__` and database `NAME` printed from inside it, run-time digests `f832cd25ed5b71e2470730e4a2b93bae02e0d29a` / `b78c436e2275c96d02b158c97ed0e3c9642cbb23`; 37 independently written probes across 5 modules, 37 collected / 37 passed / 0 skipped / 0 errors / exit 0 / 3.04s; positive control = reverting the one production expression in the verifier's workspace only -> 11 failures including both new parametrizations, restored byte-identical, re-run green; non-widening held for an unrelated model, a proxy of a DIFFERENT concrete model, a distinct concrete class on the same `db_table`, and both MTI directions; admission held for proxy, concrete, second proxy of the same concrete, proxy-of-proxy, O2O, M2M, self-referential, both reverse spellings, multi-segment and nested paths; the admitted prefetch was proved to actually FETCH the right rows against a seeded table, which the permanent tests do not cover; owner confirmed sole site by sweeping every `related_model` reader and every model-class `issubclass` in the package; one permitted shared-tree run `uv run pytest tests/utils/test_querysets.py --no-cov -n0 -k proxy` -> 4 passed, shared tree otherwise untouched. Cells covered: CPython 3.14.2 / Django 6.1 / SQLite / sync. `unverified`: Django floor, Postgres, `FAKESHOP_SHARDED=1`, ASGI transport.
    - Cleanup: Removed `<scratch>/hunt-ws/utils-querysets`, `<scratch>/hunt-ws/utils-querysets-verify` and `<scratch>/failability/` by explicit path. Retained `<scratch>/verify/` (the pre-diagnosis expectation record) and `<scratch>/headcheck/` (the pristine-HEAD archive backing the open item below) because both back findings the maintainer has not yet ruled on. No `docs/bug_hunt/temp-tests/` directory was created by this item. Unrelated work preserved: every path in `## Cycle baseline` is untouched, and `examples/fakeshop/db.sqlite3` went dirty mid-item from a concurrent session and was left exactly as found.
    - Since: `6212bca84` replaced the seal's proof of a hook's queryset with a clone and mistake checks. The rule holds in `django_strawberry_framework/utils/querysets.py::_with_prefetch_children_served`, which reduces the child's model and the relation's target to their concrete models before comparing them.

## Items this run did not hunt

- [x] The 96 other package files that still exist. Superseded: `bug_hunt-0_0_15_3.md` and `bug_hunt-0_0_15_4.md` each hold a ticked item for every one of them, and both runs are complete.
- [x] Five package files the package no longer has: `_cross_web_patches.py` and `_django_patches.py` (deleted by `73fd2001c`), `_graphql_core_patches.py` (`baf1ee0b5`), `utils/operation_lease.py` (`2b3737d10`) and `utils/private_state.py` (`2608d3a82`).
- [x] Scenarios: pagination window semantics, authorization and visibility across actors, transaction and session lifecycle under interruption. Superseded: hunted and closed in `bug_hunt-0_0_15_4.md` "Scenarios".
- [x] Package integration. Superseded: hunted in `bug_hunt-0_0_15_4.md` "Integration and final gate", no bugs.
- [x] Final test gate. Superseded by the gate of `bug_hunt-0_0_15_4.md`: Actions run 52201680799 on `03fff856a` passed. Its sharded and Postgres rows wait for the weekly run, as that file records.

## Owned changes

Path, item, symbols for every tracked edit or new file a verified item landed. A later item may build on a path listed here; any other dirty hunk is external.

| Path | Item | Symbols |
|---|---|---|
| `django_strawberry_framework/utils/querysets.py` | `utils/querysets.py` | `::_sealed_prefetch_related_lookups` (relation-target comparison, its docstring and its inline comment) |
| `tests/utils/test_querysets.py` | `utils/querysets.py` | `::test_prefetch_child_for_proxy_targeted_relation_seals`, `::test_prefetch_child_over_unrelated_table_still_fails_for_proxy_target`, and the module-level `managed = False` fixture models they declare |

No new files. `examples/fakeshop/db.sqlite3` is NOT in this ledger: it went dirty mid-item from a concurrent session, no item touched it, and it is external work.

## Notes left for the maintainer, settled

1. **Three tests failed at the baseline commit.** `tests/utils/test_querysets.py::test_reject_async_iterable_in_sync_context_names_the_flavor`, `::test_reject_async_iterable_in_sync_context_passes_sync_sources` and `::test_reject_async_iterable_in_sync_context_noop_under_async_execution` called `reject_async_iterable_in_sync_context` without the `async_executor` argument `92e4efeb` made required. Production was correct. Fixed: `24ee5f473` passes the argument, and the full suite passes in Actions.
2. **No live test reached a relation declared to a proxy model.** Fixed: `c662e797a` added `BranchNote.branch`, a foreign key to `ProxyBranch`. The live tests are `examples/fakeshop/test_query/test_library_api.py::test_library_consumer_prefetched_relation_keeps_target_visibility_over_http` (a child over the proxy and over the concrete model) and `::test_library_prefetch_child_over_unrelated_table_is_refused_over_http`.
3. **Unprobed lead in `django_strawberry_framework/types/finalizer.py::_bind_set_owner_common`:** it compares the type's declared model with the set's declared model, without reducing either to its concrete model. Not a defect: spec-027 Decision 4 and spec-028 Decision 6 state that the owner's model is the set's `Meta.model` or derives from it, and anything else is refused with `ConfigurationError`.

## Outcomes

One item hunted, one defect fixed, nothing open. This run claims no whole-package clearance; the later runs carry the rest.

- **Fixed:** `django_strawberry_framework/utils/querysets.py` -- proxy-targeted prefetch relation refused fail-closed. Medium, factors on the item. Owner file `django_strawberry_framework/utils/querysets.py::_sealed_prefetch_related_lookups`, the sole site in the package carrying the asymmetry. Permanent tests at package tier in `tests/utils/test_querysets.py`. Evidence records: Worker 1 target digest `3431cd8de10463bf40172dedc6a25fa15b09c18f` at probe time; Worker 2 run-time digests `f832cd25ed5b71e2470730e4a2b93bae02e0d29a` and `b78c436e2275c96d02b158c97ed0e3c9642cbb23`, pre-diagnosis expectation `238f5d024991004834b6c9c72942c32365549916`.
- **Cells covered:** CPython 3.14.2 / Django 6.1 / SQLite / sync. **`unverified`:** Django floor, Postgres, `FAKESHOP_SHARDED=1`, ASGI transport -- none authorized for this run.
- **Net source change vs cycle baseline:** two tracked files, `+74 / -4`, both in the ledger above.

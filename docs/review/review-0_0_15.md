# REVIEW plan: 0.0.15

Status: planned
Mode: autonomous
Run: 0.0.15 2026-12-05-1
Scope: changed since v0.0.15 (a3bff21d2468)

Method: [REVIEW.md][review]. This run starts with fresh findings and empty verification and
ownership records.

## Cycle baseline

`git status --short` at generation. Every path below is concurrent work: never edited, reverted,
tidied, or attributed to an item. Worker-0 appends the `CYCLE_BASELINE` stash object once at
start and nothing afterwards; drift goes on `Drift:` lines under the run heading.

```text
 M docs/bug_hunt/bug_hunt-0_0_15_2.md
```

CYCLE_BASELINE=3dbb2d0f4eb2f46bd920b1ad8ff6a1310642ae5d (`git stash create` using a private index on `47fe5830ab2ad84bee2d949a755c1930235293dd`)
Untracked under django_strawberry_framework/: none

## Bench baseline

Each figure is bound by the package digest and instrument ids in its provenance
header; `CYCLE_BASELINE` is recorded beside it, and each run's workspace run id
(REVIEW.md "Workspace"). `<scratch>` is the absolute session scratchpad, `<phase>`
either `baseline` or `gate`, each its own copy. The nested-fetch row runs in that
copy's own Postgres database (REVIEW.md "Database cells").
Worker-0 fills Baseline at cycle entry, Gate and Delta at the final gate.

| Command | Baseline | Gate | Delta |
|---|---|---|---|
| `uv run python scripts/workspace.py run review/bench/<phase> -- python scripts/bench_plan_cache.py --json <scratch>/bench/<phase>/plan_cache.json` | | | |
| `uv run python scripts/workspace.py run review/bench/<phase> -- python scripts/bench_optimizer_walk.py --json <scratch>/bench/<phase>/optimizer_walk.json` | | | |
| `uv run python scripts/workspace.py run review/bench/<phase> --cell pg -- python scripts/bench_nested_fetch.py --json <scratch>/bench/<phase>/nested_fetch.json` | | | |
| `uv run python scripts/workspace.py run review/bench/<phase> -- python scripts/importtime_report.py --rounds 5 --json <scratch>/bench/<phase>/importtime.json` | | | |

## How to work one item

`docs/review/REVIEW.md` is the method; this section only points into it.

- Roles and dispatch order: "Roles", "Cycle per file item".
- Per-axis looks-for list, instrument and record fields: "The three axes", "Severity".
- Evidence and measurement: "Ground rules", "Workspace".
- Dirty paths, item baselines, ledger rows: "Baseline and ownership".
- Artifact shapes and names: "Artifacts".
- Folder and project items: "Integration passes"; the gate: "Final gate and closeout".
- Plan drift before the first dispatch and before the gate:
  `uv run python scripts/review_plan.py reconcile --plan <this plan>`.

## Package root

- [ ] _boundary_ordering.py
    - Status: pending
    - Path class:
    - Artifacts: rev-_boundary_ordering.md, rev-_boundary_ordering.performance.md, rev-_boundary_ordering.mechanics.md, rev-_boundary_ordering.comments.md
- [ ] _completion.py
    - Status: pending
    - Path class:
    - Artifacts: rev-_completion.md, rev-_completion.performance.md, rev-_completion.mechanics.md, rev-_completion.comments.md
- [ ] _json_decode.py
    - Status: pending
    - Path class:
    - Artifacts: rev-_json_decode.md, rev-_json_decode.performance.md, rev-_json_decode.mechanics.md, rev-_json_decode.comments.md
- [ ] _request_body.py
    - Status: pending
    - Path class:
    - Artifacts: rev-_request_body.md, rev-_request_body.performance.md, rev-_request_body.mechanics.md, rev-_request_body.comments.md
- [ ] _strawberry_patches.py
    - Status: pending
    - Path class:
    - Artifacts: rev-_strawberry_patches.md, rev-_strawberry_patches.performance.md, rev-_strawberry_patches.mechanics.md, rev-_strawberry_patches.comments.md
- [ ] apps.py
    - Status: pending
    - Path class:
    - Artifacts: rev-apps.md, rev-apps.performance.md, rev-apps.mechanics.md, rev-apps.comments.md
- [ ] conf.py
    - Status: pending
    - Path class:
    - Artifacts: rev-conf.md, rev-conf.performance.md, rev-conf.mechanics.md, rev-conf.comments.md
- [ ] connection.py
    - Status: pending
    - Path class:
    - Artifacts: rev-connection.md, rev-connection.performance.md, rev-connection.mechanics.md, rev-connection.comments.md
- [ ] consumers.py
    - Status: pending
    - Path class:
    - Artifacts: rev-consumers.md, rev-consumers.performance.md, rev-consumers.mechanics.md, rev-consumers.comments.md
- [ ] error_policy.py
    - Status: pending
    - Path class:
    - Artifacts: rev-error_policy.md, rev-error_policy.performance.md, rev-error_policy.mechanics.md, rev-error_policy.comments.md
- [ ] exceptions.py
    - Status: pending
    - Path class:
    - Artifacts: rev-exceptions.md, rev-exceptions.performance.md, rev-exceptions.mechanics.md, rev-exceptions.comments.md
- [ ] keyset.py
    - Status: pending
    - Path class:
    - Artifacts: rev-keyset.md, rev-keyset.performance.md, rev-keyset.mechanics.md, rev-keyset.comments.md
- [ ] list_field.py
    - Status: pending
    - Path class:
    - Artifacts: rev-list_field.md, rev-list_field.performance.md, rev-list_field.mechanics.md, rev-list_field.comments.md
- [ ] permissions.py
    - Status: pending
    - Path class:
    - Artifacts: rev-permissions.md, rev-permissions.performance.md, rev-permissions.mechanics.md, rev-permissions.comments.md
- [ ] registry.py
    - Status: pending
    - Path class:
    - Artifacts: rev-registry.md, rev-registry.performance.md, rev-registry.mechanics.md, rev-registry.comments.md
- [ ] relay.py
    - Status: pending
    - Path class:
    - Artifacts: rev-relay.md, rev-relay.performance.md, rev-relay.mechanics.md, rev-relay.comments.md
- [ ] resource_policy.py
    - Status: pending
    - Path class:
    - Artifacts: rev-resource_policy.md, rev-resource_policy.performance.md, rev-resource_policy.mechanics.md, rev-resource_policy.comments.md
- [ ] routers.py
    - Status: pending
    - Path class:
    - Artifacts: rev-routers.md, rev-routers.performance.md, rev-routers.mechanics.md, rev-routers.comments.md
- [ ] scalars.py
    - Status: pending
    - Path class:
    - Artifacts: rev-scalars.md, rev-scalars.performance.md, rev-scalars.mechanics.md, rev-scalars.comments.md
- [ ] schema.py
    - Status: pending
    - Path class:
    - Artifacts: rev-schema.md, rev-schema.performance.md, rev-schema.mechanics.md, rev-schema.comments.md
- [ ] sets_mixins.py
    - Status: pending
    - Path class:
    - Artifacts: rev-sets_mixins.md, rev-sets_mixins.performance.md, rev-sets_mixins.mechanics.md, rev-sets_mixins.comments.md
- [ ] views.py
    - Status: pending
    - Path class:
    - Artifacts: rev-views.md, rev-views.performance.md, rev-views.mechanics.md, rev-views.comments.md
- [ ] write_mixins.py
    - Status: pending
    - Path class:
    - Artifacts: rev-write_mixins.md, rev-write_mixins.performance.md, rev-write_mixins.mechanics.md, rev-write_mixins.comments.md

## auth/

- [ ] auth/mutations.py
    - Status: pending
    - Path class:
    - Artifacts: rev-auth__mutations.md, rev-auth__mutations.performance.md, rev-auth__mutations.mechanics.md, rev-auth__mutations.comments.md
- [ ] auth/queries.py
    - Status: pending
    - Path class:
    - Artifacts: rev-auth__queries.md, rev-auth__queries.performance.md, rev-auth__queries.mechanics.md, rev-auth__queries.comments.md
- [ ] auth/sessions.py
    - Status: pending
    - Path class:
    - Artifacts: rev-auth__sessions.md, rev-auth__sessions.performance.md, rev-auth__sessions.mechanics.md, rev-auth__sessions.comments.md

## auth/ integration

- [ ] auth/ integration
    - Status: pending
    - Init files: `auth/__init__.py`
    - Artifacts: rev-auth.md, rev-auth.performance.md, rev-auth.mechanics.md, rev-auth.comments.md

## extensions/

- [ ] extensions/debug.py
    - Status: pending
    - Path class:
    - Artifacts: rev-extensions__debug.md, rev-extensions__debug.performance.md, rev-extensions__debug.mechanics.md, rev-extensions__debug.comments.md
- [ ] extensions/error_policy.py
    - Status: pending
    - Path class:
    - Artifacts: rev-extensions__error_policy.md, rev-extensions__error_policy.performance.md, rev-extensions__error_policy.mechanics.md, rev-extensions__error_policy.comments.md
- [ ] extensions/operation_state.py
    - Status: pending
    - Path class:
    - Artifacts: rev-extensions__operation_state.md, rev-extensions__operation_state.performance.md, rev-extensions__operation_state.mechanics.md, rev-extensions__operation_state.comments.md
- [ ] extensions/resource_policy.py
    - Status: pending
    - Path class:
    - Artifacts: rev-extensions__resource_policy.md, rev-extensions__resource_policy.performance.md, rev-extensions__resource_policy.mechanics.md, rev-extensions__resource_policy.comments.md

## extensions/ integration

- [ ] extensions/ integration
    - Status: pending
    - Init files: `extensions/__init__.py`
    - Artifacts: rev-extensions.md, rev-extensions.performance.md, rev-extensions.mechanics.md, rev-extensions.comments.md

## filters/

- [ ] filters/base.py
    - Status: pending
    - Path class:
    - Artifacts: rev-filters__base.md, rev-filters__base.performance.md, rev-filters__base.mechanics.md, rev-filters__base.comments.md
- [ ] filters/factories.py
    - Status: pending
    - Path class:
    - Artifacts: rev-filters__factories.md, rev-filters__factories.performance.md, rev-filters__factories.mechanics.md, rev-filters__factories.comments.md
- [ ] filters/form_binding.py
    - Status: pending
    - Path class:
    - Artifacts: rev-filters__form_binding.md, rev-filters__form_binding.performance.md, rev-filters__form_binding.mechanics.md, rev-filters__form_binding.comments.md
- [ ] filters/inputs.py
    - Status: pending
    - Path class:
    - Artifacts: rev-filters__inputs.md, rev-filters__inputs.performance.md, rev-filters__inputs.mechanics.md, rev-filters__inputs.comments.md
- [ ] filters/sets.py
    - Status: pending
    - Path class:
    - Artifacts: rev-filters__sets.md, rev-filters__sets.performance.md, rev-filters__sets.mechanics.md, rev-filters__sets.comments.md

## filters/ integration

- [ ] filters/ integration
    - Status: pending
    - Init files: `filters/__init__.py` (defines `_filter_input_annotation`, `filter_input_type`, `FilterInput`)
    - Artifacts: rev-filters.md, rev-filters.performance.md, rev-filters.mechanics.md, rev-filters.comments.md

## forms/

- [ ] forms/converter.py
    - Status: pending
    - Path class:
    - Artifacts: rev-forms__converter.md, rev-forms__converter.performance.md, rev-forms__converter.mechanics.md, rev-forms__converter.comments.md
- [ ] forms/inputs.py
    - Status: pending
    - Path class:
    - Artifacts: rev-forms__inputs.md, rev-forms__inputs.performance.md, rev-forms__inputs.mechanics.md, rev-forms__inputs.comments.md
- [ ] forms/resolvers.py
    - Status: pending
    - Path class:
    - Artifacts: rev-forms__resolvers.md, rev-forms__resolvers.performance.md, rev-forms__resolvers.mechanics.md, rev-forms__resolvers.comments.md
- [ ] forms/sets.py
    - Status: pending
    - Path class:
    - Artifacts: rev-forms__sets.md, rev-forms__sets.performance.md, rev-forms__sets.mechanics.md, rev-forms__sets.comments.md

## forms/ integration

- [ ] forms/ integration
    - Status: pending
    - Init files: `forms/__init__.py`
    - Artifacts: rev-forms.md, rev-forms.performance.md, rev-forms.mechanics.md, rev-forms.comments.md

## management/commands/

- [ ] management/commands/_imports.py
    - Status: pending
    - Path class:
    - Artifacts: rev-management__commands___imports.md, rev-management__commands___imports.performance.md, rev-management__commands___imports.mechanics.md, rev-management__commands___imports.comments.md
- [ ] management/commands/export_schema.py
    - Status: pending
    - Path class:
    - Artifacts: rev-management__commands__export_schema.md, rev-management__commands__export_schema.performance.md, rev-management__commands__export_schema.mechanics.md, rev-management__commands__export_schema.comments.md
- [ ] management/commands/inspect_django_type.py
    - Status: pending
    - Path class:
    - Artifacts: rev-management__commands__inspect_django_type.md, rev-management__commands__inspect_django_type.performance.md, rev-management__commands__inspect_django_type.mechanics.md, rev-management__commands__inspect_django_type.comments.md

## management/commands/ integration

- [ ] management/commands/ integration
    - Status: pending
    - Init files: `management/commands/__init__.py`
    - Artifacts: rev-management__commands.md, rev-management__commands.performance.md, rev-management__commands.mechanics.md, rev-management__commands.comments.md

## middleware/

- [ ] middleware/debug_toolbar.py
    - Status: pending
    - Path class:
    - Artifacts: rev-middleware__debug_toolbar.md, rev-middleware__debug_toolbar.performance.md, rev-middleware__debug_toolbar.mechanics.md, rev-middleware__debug_toolbar.comments.md
- [ ] middleware/request_body.py
    - Status: pending
    - Path class:
    - Artifacts: rev-middleware__request_body.md, rev-middleware__request_body.performance.md, rev-middleware__request_body.mechanics.md, rev-middleware__request_body.comments.md

## middleware/ integration

- [ ] middleware/ integration
    - Status: pending
    - Init files: `middleware/__init__.py`
    - Artifacts: rev-middleware.md, rev-middleware.performance.md, rev-middleware.mechanics.md, rev-middleware.comments.md

## mutations/

- [ ] mutations/fields.py
    - Status: pending
    - Path class:
    - Artifacts: rev-mutations__fields.md, rev-mutations__fields.performance.md, rev-mutations__fields.mechanics.md, rev-mutations__fields.comments.md
- [ ] mutations/inputs.py
    - Status: pending
    - Path class:
    - Artifacts: rev-mutations__inputs.md, rev-mutations__inputs.performance.md, rev-mutations__inputs.mechanics.md, rev-mutations__inputs.comments.md
- [ ] mutations/operations.py
    - Status: pending
    - Path class:
    - Artifacts: rev-mutations__operations.md, rev-mutations__operations.performance.md, rev-mutations__operations.mechanics.md, rev-mutations__operations.comments.md
- [ ] mutations/permissions.py
    - Status: pending
    - Path class:
    - Artifacts: rev-mutations__permissions.md, rev-mutations__permissions.performance.md, rev-mutations__permissions.mechanics.md, rev-mutations__permissions.comments.md
- [ ] mutations/resolvers.py
    - Status: pending
    - Path class:
    - Artifacts: rev-mutations__resolvers.md, rev-mutations__resolvers.performance.md, rev-mutations__resolvers.mechanics.md, rev-mutations__resolvers.comments.md
- [ ] mutations/sets.py
    - Status: pending
    - Path class:
    - Artifacts: rev-mutations__sets.md, rev-mutations__sets.performance.md, rev-mutations__sets.mechanics.md, rev-mutations__sets.comments.md

## mutations/ integration

- [ ] mutations/ integration
    - Status: pending
    - Init files: `mutations/__init__.py`
    - Artifacts: rev-mutations.md, rev-mutations.performance.md, rev-mutations.mechanics.md, rev-mutations.comments.md

## optimizer/

- [ ] optimizer/_context.py
    - Status: pending
    - Path class:
    - Artifacts: rev-optimizer___context.md, rev-optimizer___context.performance.md, rev-optimizer___context.mechanics.md, rev-optimizer___context.comments.md
- [ ] optimizer/extension.py
    - Status: pending
    - Path class:
    - Artifacts: rev-optimizer__extension.md, rev-optimizer__extension.performance.md, rev-optimizer__extension.mechanics.md, rev-optimizer__extension.comments.md
- [ ] optimizer/field_meta.py
    - Status: pending
    - Path class:
    - Artifacts: rev-optimizer__field_meta.md, rev-optimizer__field_meta.performance.md, rev-optimizer__field_meta.mechanics.md, rev-optimizer__field_meta.comments.md
- [ ] optimizer/hints.py
    - Status: pending
    - Path class:
    - Artifacts: rev-optimizer__hints.md, rev-optimizer__hints.performance.md, rev-optimizer__hints.mechanics.md, rev-optimizer__hints.comments.md
- [ ] optimizer/join_taxonomy.py
    - Status: pending
    - Path class:
    - Artifacts: rev-optimizer__join_taxonomy.md, rev-optimizer__join_taxonomy.performance.md, rev-optimizer__join_taxonomy.mechanics.md, rev-optimizer__join_taxonomy.comments.md
- [ ] optimizer/lateral_fetch.py
    - Status: pending
    - Path class:
    - Artifacts: rev-optimizer__lateral_fetch.md, rev-optimizer__lateral_fetch.performance.md, rev-optimizer__lateral_fetch.mechanics.md, rev-optimizer__lateral_fetch.comments.md
- [ ] optimizer/nested_fetch.py
    - Status: pending
    - Path class:
    - Artifacts: rev-optimizer__nested_fetch.md, rev-optimizer__nested_fetch.performance.md, rev-optimizer__nested_fetch.mechanics.md, rev-optimizer__nested_fetch.comments.md
- [ ] optimizer/nested_planner.py
    - Status: pending
    - Path class:
    - Artifacts: rev-optimizer__nested_planner.md, rev-optimizer__nested_planner.performance.md, rev-optimizer__nested_planner.mechanics.md, rev-optimizer__nested_planner.comments.md
- [ ] optimizer/plans.py
    - Status: pending
    - Path class:
    - Artifacts: rev-optimizer__plans.md, rev-optimizer__plans.performance.md, rev-optimizer__plans.mechanics.md, rev-optimizer__plans.comments.md
- [ ] optimizer/predicates.py
    - Status: pending
    - Path class:
    - Artifacts: rev-optimizer__predicates.md, rev-optimizer__predicates.performance.md, rev-optimizer__predicates.mechanics.md, rev-optimizer__predicates.comments.md
- [ ] optimizer/selections.py
    - Status: pending
    - Path class:
    - Artifacts: rev-optimizer__selections.md, rev-optimizer__selections.performance.md, rev-optimizer__selections.mechanics.md, rev-optimizer__selections.comments.md
- [ ] optimizer/single_parent_fetch.py
    - Status: pending
    - Path class:
    - Artifacts: rev-optimizer__single_parent_fetch.md, rev-optimizer__single_parent_fetch.performance.md, rev-optimizer__single_parent_fetch.mechanics.md, rev-optimizer__single_parent_fetch.comments.md
- [ ] optimizer/walker.py
    - Status: pending
    - Path class:
    - Artifacts: rev-optimizer__walker.md, rev-optimizer__walker.performance.md, rev-optimizer__walker.mechanics.md, rev-optimizer__walker.comments.md

## optimizer/ integration

- [ ] optimizer/ integration
    - Status: pending
    - Init files: `optimizer/__init__.py`
    - Artifacts: rev-optimizer.md, rev-optimizer.performance.md, rev-optimizer.mechanics.md, rev-optimizer.comments.md

## orders/

- [ ] orders/base.py
    - Status: pending
    - Path class:
    - Artifacts: rev-orders__base.md, rev-orders__base.performance.md, rev-orders__base.mechanics.md, rev-orders__base.comments.md
- [ ] orders/factories.py
    - Status: pending
    - Path class:
    - Artifacts: rev-orders__factories.md, rev-orders__factories.performance.md, rev-orders__factories.mechanics.md, rev-orders__factories.comments.md
- [ ] orders/inputs.py
    - Status: pending
    - Path class:
    - Artifacts: rev-orders__inputs.md, rev-orders__inputs.performance.md, rev-orders__inputs.mechanics.md, rev-orders__inputs.comments.md
- [ ] orders/sets.py
    - Status: pending
    - Path class:
    - Artifacts: rev-orders__sets.md, rev-orders__sets.performance.md, rev-orders__sets.mechanics.md, rev-orders__sets.comments.md

## orders/ integration

- [ ] orders/ integration
    - Status: pending
    - Init files: `orders/__init__.py` (defines `_order_input_annotation`, `order_input_type`, `OrderInput`)
    - Artifacts: rev-orders.md, rev-orders.performance.md, rev-orders.mechanics.md, rev-orders.comments.md

## rest_framework/

- [ ] rest_framework/accessors.py
    - Status: pending
    - Path class:
    - Artifacts: rev-rest_framework__accessors.md, rev-rest_framework__accessors.performance.md, rev-rest_framework__accessors.mechanics.md, rev-rest_framework__accessors.comments.md
- [ ] rest_framework/hook_context.py
    - Status: pending
    - Path class:
    - Artifacts: rev-rest_framework__hook_context.md, rev-rest_framework__hook_context.performance.md, rev-rest_framework__hook_context.mechanics.md, rev-rest_framework__hook_context.comments.md
- [ ] rest_framework/inputs.py
    - Status: pending
    - Path class:
    - Artifacts: rev-rest_framework__inputs.md, rev-rest_framework__inputs.performance.md, rev-rest_framework__inputs.mechanics.md, rev-rest_framework__inputs.comments.md
- [ ] rest_framework/resolvers.py
    - Status: pending
    - Path class:
    - Artifacts: rev-rest_framework__resolvers.md, rev-rest_framework__resolvers.performance.md, rev-rest_framework__resolvers.mechanics.md, rev-rest_framework__resolvers.comments.md
- [ ] rest_framework/serializer_converter.py
    - Status: pending
    - Path class:
    - Artifacts: rev-rest_framework__serializer_converter.md, rev-rest_framework__serializer_converter.performance.md, rev-rest_framework__serializer_converter.mechanics.md, rev-rest_framework__serializer_converter.comments.md
- [ ] rest_framework/sets.py
    - Status: pending
    - Path class:
    - Artifacts: rev-rest_framework__sets.md, rev-rest_framework__sets.performance.md, rev-rest_framework__sets.mechanics.md, rev-rest_framework__sets.comments.md
- [ ] rest_framework/validator_guard.py
    - Status: pending
    - Path class:
    - Artifacts: rev-rest_framework__validator_guard.md, rev-rest_framework__validator_guard.performance.md, rev-rest_framework__validator_guard.mechanics.md, rev-rest_framework__validator_guard.comments.md

## rest_framework/ integration

- [ ] rest_framework/ integration
    - Status: pending
    - Init files: `rest_framework/__init__.py` (defines `require_drf`)
    - Artifacts: rev-rest_framework.md, rev-rest_framework.performance.md, rev-rest_framework.mechanics.md, rev-rest_framework.comments.md

## testing/

- [ ] testing/_wrap.py
    - Status: pending
    - Path class:
    - Artifacts: rev-testing___wrap.md, rev-testing___wrap.performance.md, rev-testing___wrap.mechanics.md, rev-testing___wrap.comments.md
- [ ] testing/client.py
    - Status: pending
    - Path class:
    - Artifacts: rev-testing__client.md, rev-testing__client.performance.md, rev-testing__client.mechanics.md, rev-testing__client.comments.md
- [ ] testing/relay.py
    - Status: pending
    - Path class:
    - Artifacts: rev-testing__relay.md, rev-testing__relay.performance.md, rev-testing__relay.mechanics.md, rev-testing__relay.comments.md

## testing/ integration

- [ ] testing/ integration
    - Status: pending
    - Init files: `testing/__init__.py`
    - Artifacts: rev-testing.md, rev-testing.performance.md, rev-testing.mechanics.md, rev-testing.comments.md

## types/

- [ ] types/base.py
    - Status: pending
    - Path class:
    - Artifacts: rev-types__base.md, rev-types__base.performance.md, rev-types__base.mechanics.md, rev-types__base.comments.md
- [ ] types/converters.py
    - Status: pending
    - Path class:
    - Artifacts: rev-types__converters.md, rev-types__converters.performance.md, rev-types__converters.mechanics.md, rev-types__converters.comments.md
- [ ] types/definition.py
    - Status: pending
    - Path class:
    - Artifacts: rev-types__definition.md, rev-types__definition.performance.md, rev-types__definition.mechanics.md, rev-types__definition.comments.md
- [ ] types/finalizer.py
    - Status: pending
    - Path class:
    - Artifacts: rev-types__finalizer.md, rev-types__finalizer.performance.md, rev-types__finalizer.mechanics.md, rev-types__finalizer.comments.md
- [ ] types/relations.py
    - Status: pending
    - Path class:
    - Artifacts: rev-types__relations.md, rev-types__relations.performance.md, rev-types__relations.mechanics.md, rev-types__relations.comments.md
- [ ] types/relay.py
    - Status: pending
    - Path class:
    - Artifacts: rev-types__relay.md, rev-types__relay.performance.md, rev-types__relay.mechanics.md, rev-types__relay.comments.md
- [ ] types/resolvers.py
    - Status: pending
    - Path class:
    - Artifacts: rev-types__resolvers.md, rev-types__resolvers.performance.md, rev-types__resolvers.mechanics.md, rev-types__resolvers.comments.md

## types/ integration

- [ ] types/ integration
    - Status: pending
    - Init files: `types/__init__.py`
    - Artifacts: rev-types.md, rev-types.performance.md, rev-types.mechanics.md, rev-types.comments.md

## utils/

- [ ] utils/_array_field.py
    - Status: pending
    - Path class:
    - Artifacts: rev-utils___array_field.md, rev-utils___array_field.performance.md, rev-utils___array_field.mechanics.md, rev-utils___array_field.comments.md
- [ ] utils/_narrowing.py
    - Status: pending
    - Path class:
    - Artifacts: rev-utils___narrowing.md, rev-utils___narrowing.performance.md, rev-utils___narrowing.mechanics.md, rev-utils___narrowing.comments.md
- [ ] utils/_queryset_private.py
    - Status: pending
    - Path class:
    - Artifacts: rev-utils___queryset_private.md, rev-utils___queryset_private.performance.md, rev-utils___queryset_private.mechanics.md, rev-utils___queryset_private.comments.md
- [ ] utils/canonical.py
    - Status: pending
    - Path class:
    - Artifacts: rev-utils__canonical.md, rev-utils__canonical.performance.md, rev-utils__canonical.mechanics.md, rev-utils__canonical.comments.md
- [ ] utils/connections.py
    - Status: pending
    - Path class:
    - Artifacts: rev-utils__connections.md, rev-utils__connections.performance.md, rev-utils__connections.mechanics.md, rev-utils__connections.comments.md
- [ ] utils/converters.py
    - Status: pending
    - Path class:
    - Artifacts: rev-utils__converters.md, rev-utils__converters.performance.md, rev-utils__converters.mechanics.md, rev-utils__converters.comments.md
- [ ] utils/directives.py
    - Status: pending
    - Path class:
    - Artifacts: rev-utils__directives.md, rev-utils__directives.performance.md, rev-utils__directives.mechanics.md, rev-utils__directives.comments.md
- [ ] utils/errors.py
    - Status: pending
    - Path class:
    - Artifacts: rev-utils__errors.md, rev-utils__errors.performance.md, rev-utils__errors.mechanics.md, rev-utils__errors.comments.md
- [ ] utils/execution_mode.py
    - Status: pending
    - Path class:
    - Artifacts: rev-utils__execution_mode.md, rev-utils__execution_mode.performance.md, rev-utils__execution_mode.mechanics.md, rev-utils__execution_mode.comments.md
- [ ] utils/imports.py
    - Status: pending
    - Path class:
    - Artifacts: rev-utils__imports.md, rev-utils__imports.performance.md, rev-utils__imports.mechanics.md, rev-utils__imports.comments.md
- [ ] utils/input_values.py
    - Status: pending
    - Path class:
    - Artifacts: rev-utils__input_values.md, rev-utils__input_values.performance.md, rev-utils__input_values.mechanics.md, rev-utils__input_values.comments.md
- [ ] utils/inputs.py
    - Status: pending
    - Path class:
    - Artifacts: rev-utils__inputs.md, rev-utils__inputs.performance.md, rev-utils__inputs.mechanics.md, rev-utils__inputs.comments.md
- [ ] utils/introspection.py
    - Status: pending
    - Path class:
    - Artifacts: rev-utils__introspection.md, rev-utils__introspection.performance.md, rev-utils__introspection.mechanics.md, rev-utils__introspection.comments.md
- [ ] utils/lazy.py
    - Status: pending
    - Path class:
    - Artifacts: rev-utils__lazy.md, rev-utils__lazy.performance.md, rev-utils__lazy.mechanics.md, rev-utils__lazy.comments.md
- [ ] utils/permissions.py
    - Status: pending
    - Path class:
    - Artifacts: rev-utils__permissions.md, rev-utils__permissions.performance.md, rev-utils__permissions.mechanics.md, rev-utils__permissions.comments.md
- [ ] utils/policies.py
    - Status: pending
    - Path class:
    - Artifacts: rev-utils__policies.md, rev-utils__policies.performance.md, rev-utils__policies.mechanics.md, rev-utils__policies.comments.md
- [ ] utils/query_bind.py
    - Status: pending
    - Path class:
    - Artifacts: rev-utils__query_bind.md, rev-utils__query_bind.performance.md, rev-utils__query_bind.mechanics.md, rev-utils__query_bind.comments.md
- [ ] utils/querysets.py
    - Status: pending
    - Path class:
    - Artifacts: rev-utils__querysets.md, rev-utils__querysets.performance.md, rev-utils__querysets.mechanics.md, rev-utils__querysets.comments.md
- [ ] utils/relations.py
    - Status: pending
    - Path class:
    - Artifacts: rev-utils__relations.md, rev-utils__relations.performance.md, rev-utils__relations.mechanics.md, rev-utils__relations.comments.md
- [ ] utils/sessions.py
    - Status: pending
    - Path class:
    - Artifacts: rev-utils__sessions.md, rev-utils__sessions.performance.md, rev-utils__sessions.mechanics.md, rev-utils__sessions.comments.md
- [ ] utils/strings.py
    - Status: pending
    - Path class:
    - Artifacts: rev-utils__strings.md, rev-utils__strings.performance.md, rev-utils__strings.mechanics.md, rev-utils__strings.comments.md
- [ ] utils/typing.py
    - Status: pending
    - Path class:
    - Artifacts: rev-utils__typing.md, rev-utils__typing.performance.md, rev-utils__typing.mechanics.md, rev-utils__typing.comments.md
- [ ] utils/widgets.py
    - Status: pending
    - Path class:
    - Artifacts: rev-utils__widgets.md, rev-utils__widgets.performance.md, rev-utils__widgets.mechanics.md, rev-utils__widgets.comments.md
- [ ] utils/write_transaction.py
    - Status: pending
    - Path class:
    - Artifacts: rev-utils__write_transaction.md, rev-utils__write_transaction.performance.md, rev-utils__write_transaction.mechanics.md, rev-utils__write_transaction.comments.md
- [ ] utils/write_values.py
    - Status: pending
    - Path class:
    - Artifacts: rev-utils__write_values.md, rev-utils__write_values.performance.md, rev-utils__write_values.mechanics.md, rev-utils__write_values.comments.md

## utils/ integration

- [ ] utils/ integration
    - Status: pending
    - Init files: `utils/__init__.py`
    - Artifacts: rev-utils.md, rev-utils.performance.md, rev-utils.mechanics.md, rev-utils.comments.md

## Project

- [ ] Project integration
    - Status: pending
    - Covers: package-root modules as one component; public exports; import-time cost vs `## Bench baseline`; end-to-end lifecycle across folders; the package-root `__init__.py` (each folder's `__init__.py` is on its folder item)
    - Init files: `__init__.py` (defines `__getattr__`)
    - Artifacts: rev-project.md, rev-project.performance.md, rev-project.mechanics.md, rev-project.comments.md
- [ ] Final gate
    - Status: pending
    - Runs: `uv run python scripts/workspace.py gate review` (CI's lint job in a gate copy that keeps a git index; the default, floor, `FAKESHOP_SHARDED=1` and Postgres suites run only in GitHub Actions, the dispatched `django.yml` matrix and `postgres.yml`, each recorded w/ its run id and counts, REVIEW.md "Final gate and closeout"); every `## Pending execution` command from every artifact; the `## Bench baseline` commands at `<phase>` `gate`, delta recorded

## Out of scope this run

Not examined under `Scope: changed since v0.0.15 (a3bff21d2468)`; an unticked box here is not a pending
review of this run. A later run moves an item into its scope under its own `## Run` heading.

- [ ] _logger.py
    - Status: out-of-scope
    - Path class:
    - Artifacts: rev-_logger.md, rev-_logger.performance.md, rev-_logger.mechanics.md, rev-_logger.comments.md
- [ ] management/ integration
    - Status: out-of-scope
    - Init files: `management/__init__.py`
    - Artifacts: rev-management.md, rev-management.performance.md, rev-management.mechanics.md, rev-management.comments.md
- [ ] utils/context.py
    - Status: out-of-scope
    - Path class:
    - Artifacts: rev-utils__context.md, rev-utils__context.performance.md, rev-utils__context.mechanics.md, rev-utils__context.comments.md

## Decisions

Maintainer decisions the run surfaced: ruff rules to enable, trade-offs, contracts nobody could cite.

## Owned changes

One row per tracked edit or new file a verified item landed. A later item may build on a path
listed here; any other dirty hunk is external.

| Path | Item | Axis | Symbols changed |
|---|---|---|---|

## Outcomes

Filled by Worker-0 at closeout before any scratch is removed; a scoped run adds "Scope of this run".

<!-- LINK DEFINITIONS -->

<!-- Root -->

<!-- docs/ -->
[review]: REVIEW.md

<!-- docs/SPECS/ -->

<!-- docs/builder/ -->

<!-- django_strawberry_framework/ -->

<!-- tests/ -->

<!-- examples/ -->

<!-- scripts/ -->

<!-- .venv/ -->

<!-- External -->

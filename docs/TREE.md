# Reference Trees

This file is the detailed layout reference. It exists to preserve the package/test tree rationale, upstream layout comparisons, and per-file responsibilities without turning [`../README.md`][readme] into a second architecture document.

For install, local development, testing, and the canonical documentation map, start from [`../README.md`][readme].

The upstream trees are captured for reference while shaping `django-strawberry-framework`'s own subpackage layout. Filters applied: `__pycache__/` directories, package-internal `tests/` directories, `conftest.py`, and `*.pyc` files are excluded so both trees show only the library logic surface (the strawberry-django source checkout already keeps tests outside the package directory; graphene-django ships its tests inside the installed package, so they're filtered here for comparability). These three snapshots are hand-captured from the local checkouts named below and are NOT verified by `scripts/build_tree_md.py --check`, which regenerates only the sections from the current-layout heading down; the version recorded beside each source is their provenance.

## graphene_django

Source: `~/projects/django-graphene-filters/.venv/lib/python3.14/site-packages/graphene_django` (graphene-django 3.2.3, from the installed `dist-info`)

```bash
graphene_django/
├── debug/
│   ├── exception/
│   │   ├── __init__.py
│   │   ├── formating.py
│   │   └── types.py
│   ├── sql/
│   │   ├── __init__.py
│   │   ├── tracking.py
│   │   └── types.py
│   ├── __init__.py
│   ├── middleware.py
│   └── types.py
├── filter/
│   ├── filters/
│   │   ├── __init__.py
│   │   ├── array_filter.py
│   │   ├── global_id_filter.py
│   │   ├── list_filter.py
│   │   ├── range_filter.py
│   │   └── typed_filter.py
│   ├── __init__.py
│   ├── fields.py
│   ├── filterset.py
│   └── utils.py
├── forms/
│   ├── __init__.py
│   ├── converter.py
│   ├── forms.py
│   ├── mutation.py
│   └── types.py
├── management/
│   ├── commands/
│   │   ├── __init__.py
│   │   └── graphql_schema.py
│   └── __init__.py
├── rest_framework/
│   ├── __init__.py
│   ├── models.py
│   ├── mutation.py
│   ├── serializer_converter.py
│   └── types.py
├── static/
│   └── graphene_django/
│       └── graphiql.js
├── templates/
│   └── graphene/
│       └── graphiql.html
├── utils/
│   ├── __init__.py
│   ├── str_converters.py
│   ├── testing.py
│   └── utils.py
├── __init__.py
├── compat.py
├── constants.py
├── converter.py
├── fields.py
├── registry.py
├── settings.py
├── types.py
└── views.py
```

## strawberry_django

Source: `~/projects/strawberry-django-main/strawberry_django` (strawberry-django 0.82.1 per its `pyproject.toml`; a source download, not a git checkout)

```bash
strawberry_django/
├── auth/
│   ├── __init__.py
│   ├── mutations.py
│   ├── queries.py
│   └── utils.py
├── extensions/
│   ├── __init__.py
│   ├── django_cache_base.py
│   └── django_validation_cache.py
├── federation/
│   ├── __init__.py
│   ├── field.py
│   ├── resolve.py
│   └── type.py
├── fields/
│   ├── __init__.py
│   ├── base.py
│   ├── field.py
│   ├── filter_order.py
│   ├── filter_types.py
│   └── types.py
├── integrations/
│   ├── __init__.py
│   └── guardian.py
├── management/
│   ├── commands/
│   │   ├── __init__.py
│   │   └── export_schema.py
│   └── __init__.py
├── middlewares/
│   ├── __init__.py
│   └── debug_toolbar.py
├── mutations/
│   ├── __init__.py
│   ├── fields.py
│   ├── mutations.py
│   ├── resolvers.py
│   └── types.py
├── relay/
│   ├── __init__.py
│   ├── cursor_connection.py
│   ├── list_connection.py
│   └── utils.py
├── templates/
│   └── strawberry_django/
│       └── debug_toolbar.html
├── test/
│   ├── __init__.py
│   └── client.py
├── utils/
│   ├── __init__.py
│   ├── gql_compat.py
│   ├── inspect.py
│   ├── patches.py
│   ├── pyutils.py
│   ├── query.py
│   ├── requests.py
│   └── typing.py
├── __init__.py
├── apps.py
├── arguments.py
├── descriptors.py
├── exceptions.py
├── filters.py
├── optimizer.py
├── ordering.py
├── pagination.py
├── permissions.py
├── py.typed
├── queryset.py
├── resolvers.py
├── routers.py
├── settings.py
└── type.py
```

## django_graphene_filters

Source: `~/projects/django-graphene-filters/django_graphene_filters` (django-graphene-filters 1.0.0, git `9ab2662`)

```bash
django_graphene_filters/
├── __init__.py
├── aggregate_arguments_factory.py
├── aggregate_types.py
├── aggregateset.py
├── conf.py
├── connection_field.py
├── fieldset.py
├── filter_arguments_factory.py
├── filters.py
├── filterset.py
├── filterset_factories.py
├── input_data_factories.py
├── input_types.py
├── mixins.py
├── object_type.py
├── order_arguments_factory.py
├── orders.py
├── orderset.py
├── permissions.py
└── utils.py
```

## django_strawberry_framework (current source layout)

A logical source layout rather than a literal directory listing: every `__init__.py` file (including the package root's, which owns the public exports) and every `__pycache__/`, `migrations/` directory are omitted from the trees below, and each rendered directory is summarized from its own `__init__.py` docstring.

Source: `django_strawberry_framework/`

```text
django_strawberry_framework/    # Public API of django-strawberry-framework, a DRF-inspired Django integration for Strawberry GraphQL.
├── _boundary_ordering.py         # The marks the request-body boundary's ordering rests on.
├── _completion.py                # Window that joins a generated mutation's async payload completion before its atomic exits.
├── _json_decode.py               # Strawberry's JSON decode seam, refusing an over-long integer literal as malformed JSON.
├── _logger.py                    # The package logger, in a leaf module so the package ``__init__`` imports it like any name.
├── _request_body.py              # The one place the package touches Django's private request-body internals.
├── _strawberry_patches.py        # Rebind Strawberry's Relay connection-page check, applied at app load.
├── apps.py                       # Django ``AppConfig`` - registers the package and applies its Strawberry patches at app load.
├── conf.py                       # Package settings, read from the host project's ``DJANGO_STRAWBERRY_FRAMEWORK`` dict.
├── connection.py                 # ``DjangoConnection[T]`` + ``DjangoConnectionField`` - the Relay cursor-pagination surface.
├── consumers.py                  # The WebSocket Host boundary, the GraphQL consumer, and its two revalidation checkpoints.
├── error_policy.py               # ``ErrorPolicy`` - what an unexpected exception says to a client in production.
├── exceptions.py                 # Exceptions raised by django-strawberry-framework.
├── keyset.py                     # Keyset (value-encoded) stable cursors - the ``Meta.cursor_field`` opt-in.
├── list_field.py                 # ``DjangoListField`` - non-Relay ``list[T]`` field for root Query fields.
├── permissions.py                # Call-time cascade visibility: ``apply_cascade_permissions`` (sync + async).
├── py.typed
├── registry.py                   # Registry for ``DjangoType`` metadata, choice enums, and subsystem lifecycles.
├── relay.py                      # Root Relay refetch fields - ``DjangoNodeField`` / ``DjangoNodesField``.
├── resource_policy.py            # ``ResourcePolicy`` - the one immutable execution resource budget for a request.
├── routers.py                    # Channels ASGI router: Django owns HTTP, the package composes WebSocket.
├── scalars.py                    # Public GraphQL scalars + the ``strawberry_config()`` schema-config factory.
├── schema.py                     # ``DjangoSchema`` - the schema whose mutation transactions span response completion.
├── sets_mixins.py                # Mixins and lifecycle machinery shared by the ``FilterSet`` and ``OrderSet`` families.
├── views.py                      # The package's Django GraphQL HTTP endpoint, declared in the consumer's URLconf.
├── write_mixins.py               # Lifecycle machinery shared by the write-flavor ``Mutation`` families.
├── auth/    # Opt-in session-auth field factories.
│   ├── mutations.py              # Session-auth mutation factories + the phase-2.5 auth bind.
│   ├── queries.py                # The ``current_user()`` query-field factory.
│   └── sessions.py               # The auth session boundary: transport classification, session pre-check, scope lock, capability.
├── extensions/    # Strawberry schema extensions supplied by django-strawberry-framework.
│   ├── debug.py                  # ``DjangoDebugExtension`` - Django query-log SQL and execution exceptions in the response.
│   ├── error_policy.py           # ``DjangoErrorPolicyExtension`` - the response-side enforcement of ``ErrorPolicy``.
│   ├── operation_state.py        # One operation's state, for an extension object that Strawberry can give to several operations.
│   └── resource_policy.py        # ``DjangoResourcePolicyExtension`` - the request-side enforcement of ``ResourcePolicy``.
├── filters/    # Filtering subsystem - declarative ``FilterSet`` classes that become GraphQL ``filter:`` arguments.
│   ├── base.py                   # Filter primitives + ``RelatedFilter``.
│   ├── factories.py              # Filter input-class BFS factory.
│   ├── finalizer.py              # Filter family's phase-2.5 binding: its expansion, its audits and its binder.
│   ├── form_binding.py           # Bind normalized filter values through the actual consumer form and widget readers.
│   ├── inputs.py                 # Filter input namespace, lookup-name scaffolding, and shape converters.
│   ├── provenance.py             # Where a filter instance came from, and which declaration it stands for.
│   └── sets.py                   # ``FilterSet`` + ``FilterSetMetaclass`` - declaration, validation, and the apply pipeline.
├── forms/    # Form-mutations subsystem - the Django-``Form`` / ``ModelForm`` write side.
│   ├── converter.py              # Form-field -> Strawberry annotation conversion + the decode kinds the form resolver reads.
│   ├── inputs.py                 # Form-derived ``@strawberry.input`` generation substrate.
│   ├── resolvers.py              # The sync + async form-mutation resolver pipeline.
│   └── sets.py                   # The ``DjangoFormMutation`` / ``DjangoModelFormMutation`` bases + ``Meta`` validation + bind.
├── management/    # Django management namespace for the framework's ``manage.py`` commands.
│   └── commands/    # Implementations of the framework's ``manage.py`` commands (``export_schema``, ``inspect_django_type``).
│       ├── _imports.py           # Import helpers that translate bad management-command paths to ``CommandError``.
│       ├── export_schema.py      # manage.py export_schema - print or write the GraphQL SDL for a Strawberry schema symbol.
│       └── inspect_django_type.py  # manage.py inspect_django_type - print a DjangoType's per-field GraphQL resolution table.
├── middleware/    # Django HTTP middleware integrations for django-strawberry-framework.
│   ├── debug_toolbar.py          # Debug-toolbar middleware exposing panels for Strawberry Django GraphQL views.
│   └── request_body.py           # The package's raw-request-body boundary, expressed as a ``MIDDLEWARE`` entry.
├── mutations/    # Mutations subsystem - the write side.
│   ├── fields.py                 # ``DjangoMutationField`` - the write-side field factory.
│   ├── inputs.py                 # Generated mutation-input namespace and the payload wrapper.
│   ├── operations.py             # Operation vocabulary for generated model-backed mutations.
│   ├── permissions.py            # Shared mutation authorization: permission execution, model permissions, and model-less deny-by-default.
│   ├── resolvers.py              # The sync + async create / update / delete write pipeline + the skeleton every flavor rides.
│   └── sets.py                   # ``DjangoMutation`` declarations, model-backed validation, and phase-2.5 binding.
├── optimizer/    # Optimizer subsystem - selection-driven queryset planning via ``DjangoOptimizerExtension`` (N+1 prevention).
│   ├── _context.py               # Optimizer <-> resolver context hand-off: the optimizer's stash keys and its per-execution frame.
│   ├── extension.py              # ``DjangoOptimizerExtension`` - Strawberry schema extension solving N+1 via queryset plans.
│   ├── field_meta.py             # ``FieldMeta`` - precomputed Django field metadata for the optimizer walker.
│   ├── hints.py                  # ``OptimizerHint`` - typed wrapper for ``Meta.optimizer_hints`` values.
│   ├── join_taxonomy.py          # Parent/child join-condition taxonomy for nested-connection fetch planning.
│   ├── lateral_fetch.py          # Postgres ``CROSS JOIN LATERAL`` fetch strategy for nested connections.
│   ├── nested_fetch.py           # Pluggable nested-connection fetch strategies (the Prisma-style seam).
│   ├── nested_planner.py         # Transactional planner for nested Relay connection selections.
│   ├── plans.py                  # ``OptimizationPlan`` - the shape the walker emits and the extension consumes.
│   ├── predicates.py             # Row-preserving ORM predicate primitives.
│   ├── selections.py             # Selection-tree traversal substrate - the AST and converted-selection adapters.
│   ├── single_parent_fetch.py    # Runtime single-parent degenerate fast path for the windowed nested prefetch.
│   └── walker.py                 # Selection walker that emits the ``OptimizationPlan``, delegating nested Relay connections.
├── orders/    # Ordering subsystem - declarative ``OrderSet`` classes that become GraphQL ``orderBy:`` arguments.
│   ├── base.py                   # ``RelatedOrder`` - the nested-path ordering primitive.
│   ├── factories.py              # Order input-class BFS factory.
│   ├── finalizer.py              # Order family's phase-2.5 binding: its expansion, its audit and its binder.
│   ├── inputs.py                 # Order input namespace, direction enum, and input-data adapters.
│   └── sets.py                   # ``OrderSet`` + ``OrderSetMetaclass`` - declaration, validation, and the apply pipeline.
├── rest_framework/    # DRF serializer mutations: generated inputs, conversion, binding, and execution behind an import guard.
│   ├── accessors.py              # Typed reads of the DRF attributes djangorestframework-stubs declares with bare generics.
│   ├── hook_context.py           # The frozen serializer-hook context.
│   ├── inputs.py                 # DRF-serializer-derived ``@strawberry.input`` generation substrate.
│   ├── resolvers.py              # The sync + async serializer-mutation resolver pipeline.
│   ├── serializer_converter.py   # DRF serializer-field -> Strawberry input conversion + the per-input-field reverse map.
│   ├── sets.py                   # Declarations and input binding for DRF serializer mutations.
│   └── validator_guard.py        # Keep DRF's validator call in control while guarding its actual ORM operations.
├── templates/
│   └── django_strawberry_framework/
│       └── debug_toolbar.html
├── testing/    # Consumer test utilities for GraphQL clients, connection wrapping, and Relay GlobalID helpers.
│   ├── _wrap.py                  # Cooperative connection-method wrapping for consumer test instrumentation.
│   ├── client.py                 # Consumer-facing GraphQL test client family - live HTTP test ergonomics.
│   └── relay.py                  # Public Relay test helpers - ``global_id_for`` / ``decode_global_id``.
├── types/    # Type-system subsystem - ``DjangoType``, field/relation conversion, Relay integration, and finalization.
│   ├── base.py                   # ``DjangoType`` - Meta-class-driven Django-model-to-Strawberry-type adapter.
│   ├── converters.py             # Django model-field -> Strawberry type conversion, choice enums, and file / image output types.
│   ├── definition.py             # ``DjangoTypeDefinition`` - canonical metadata for collected ``DjangoType`` classes.
│   ├── finalizer.py              # ``finalize_django_types()`` - the once-only finalization gate for collected ``DjangoType`` classes.
│   ├── relations.py              # The pending-relation sentinel for definition-order-independent ``DjangoType`` finalization.
│   ├── relay.py                  # Internal Relay helpers - interface injection, node resolver defaults, and GlobalID strategies.
│   └── resolvers.py              # Generated relation and file-field resolvers for finalized ``DjangoType`` classes.
└── utils/    # Cross-cutting infrastructure shared across django-strawberry-framework subsystems.
    ├── _array_field.py           # The one owner of the soft-imported ``ArrayField`` class and the read of its element column.
    ├── _narrowing.py             # Narrowing predicates and typed base slots for values whose type is only ``object``.
    ├── _queryset_private.py      # Typed reads and writes of the ``QuerySet`` and row state Django keeps in private attributes.
    ├── connections.py            # Shared connection contracts for sidecars, fetch modes, offset cursors, windows, and page bounds.
    ├── context.py                # Shape-agnostic read / write / delete helpers for Strawberry's ``info.context``.
    ├── directives.py             # Construction-time validation for the consumer-supplied ``directives=`` forward.
    ├── errors.py                 # The ``FieldError`` envelope type and the write-error constructors shared by every write flavor.
    ├── execution_mode.py         # Which GraphQL executor is driving this resolver, as a fact rather than a guess.
    ├── imports.py                # Import helpers for best-effort, loaded-only, and guarded optional-dependency lookups.
    ├── input_values.py           # Set-input traversal substrate shared by the FilterSet and OrderSet families.
    ├── inputs.py                 # Generated-input construction and lifecycle primitives shared by set and write families.
    ├── introspection.py          # Class and callable identity for the package's own reads, and the spellings error messages use.
    ├── lazy.py                   # Django lazy-proxy unwrapping: the object a ``LazyObject`` stands for, before a type check.
    ├── permissions.py            # Permission-gate primitives and Django/Channels request-context decoding.
    ├── policies.py               # Shared schema-construction policy normalization.
    ├── query_bind.py             # Guard the one ORM compilation a uniqueness check actually performs.
    ├── querysets.py              # Shared query-source, field-coercion, sync/async hook, and visibility contracts.
    ├── relations.py              # Relation-shape helpers shared by converters, resolvers, the optimizer, and input selectors.
    ├── sessions.py               # The session-engine resolver and the connection actor lease, shared across the opt-in boundary.
    ├── strings.py                # GraphQL/Django naming helpers for case conversion and lookup-path flattening.
    ├── typing.py                 # Async-callable detection and type-unwrapping helpers for Strawberry and GraphQL types.
    ├── widgets.py                # The form-data keys a Django widget reads, the entries binding a value, and what it reads back.
    ├── write_transaction.py      # Write-transaction plumbing: the managed alias, alias pinning, row locks, and conflicts.
    └── write_values.py           # Neutral write-value primitives shared by the model, form, and serializer flavors.
```

## django_strawberry_framework (target package layout)

The current package tree merged with every not-yet-existing path linked from a WIP/TODO card. Planned paths are `TrackedPath` rows in the board database (`examples/fakeshop/db.sqlite3`), which is the canonical source; [`KANBAN.md`][kanban] is another rendering of the same rows, so a correction belongs in the database, not in either document. Each planned entry names the card that introduces it; backlog cards and DONE-card historical paths are ignored.

Source: `django_strawberry_framework/ (+ planned card paths)`

```text
django_strawberry_framework/    # Public API of django-strawberry-framework, a DRF-inspired Django integration for Strawberry GraphQL.
├── _boundary_ordering.py         # The marks the request-body boundary's ordering rests on.
├── _completion.py                # Window that joins a generated mutation's async payload completion before its atomic exits.
├── _json_decode.py               # Strawberry's JSON decode seam, refusing an over-long integer literal as malformed JSON.
├── _logger.py                    # The package logger, in a leaf module so the package ``__init__`` imports it like any name.
├── _request_body.py              # The one place the package touches Django's private request-body internals.
├── _strawberry_patches.py        # Rebind Strawberry's Relay connection-page check, applied at app load.
├── apps.py                       # Django ``AppConfig`` - registers the package and applies its Strawberry patches at app load.
├── conf.py                       # Package settings, read from the host project's ``DJANGO_STRAWBERRY_FRAMEWORK`` dict.
├── connection.py                 # ``DjangoConnection[T]`` + ``DjangoConnectionField`` - the Relay cursor-pagination surface.
├── consumers.py                  # The WebSocket Host boundary, the GraphQL consumer, and its two revalidation checkpoints.
├── error_policy.py               # ``ErrorPolicy`` - what an unexpected exception says to a client in production.
├── exceptions.py                 # Exceptions raised by django-strawberry-framework.
├── keyset.py                     # Keyset (value-encoded) stable cursors - the ``Meta.cursor_field`` opt-in.
├── list_field.py                 # ``DjangoListField`` - non-Relay ``list[T]`` field for root Query fields.
├── py.typed
├── registry.py                   # Registry for ``DjangoType`` metadata, choice enums, and subsystem lifecycles.
├── relay.py                      # Root Relay refetch fields - ``DjangoNodeField`` / ``DjangoNodesField``.
├── resource_policy.py            # ``ResourcePolicy`` - the one immutable execution resource budget for a request.
├── routers.py                    # Channels ASGI router: Django owns HTTP, the package composes WebSocket.
├── scalars.py                    # Public GraphQL scalars + the ``strawberry_config()`` schema-config factory.
├── schema.py                     # ``DjangoSchema`` - the schema whose mutation transactions span response completion.
├── sets_mixins.py                # Mixins and lifecycle machinery shared by the ``FilterSet`` and ``OrderSet`` families.
├── views.py                      # The package's Django GraphQL HTTP endpoint, declared in the consumer's URLconf.
├── write_mixins.py               # Lifecycle machinery shared by the write-flavor ``Mutation`` families.
├── aggregates/    # planned by TODO-BETA-065-0.1.3 - Declarative AggregateSet output types with related, permissioned, selection-aware sync/async statistics.
├── auth/    # Opt-in session-auth field factories.
│   ├── mutations.py              # Session-auth mutation factories + the phase-2.5 auth bind.
│   ├── queries.py                # The ``current_user()`` query-field factory.
│   └── sessions.py               # The auth session boundary: transport classification, session pre-check, scope lock, capability.
├── extensions/    # Strawberry schema extensions supplied by django-strawberry-framework.
│   ├── debug.py                  # ``DjangoDebugExtension`` - Django query-log SQL and execution exceptions in the response.
│   ├── error_policy.py           # ``DjangoErrorPolicyExtension`` - the response-side enforcement of ``ErrorPolicy``.
│   ├── graph.py                  # planned by TODO-BETA-060-0.1.1 - Graph substrate: shared graph policy and dependency planning.
│   ├── operation_state.py        # One operation's state, for an extension object that Strawberry can give to several operations.
│   └── resource_policy.py        # ``DjangoResourcePolicyExtension`` - the request-side enforcement of ``ResourcePolicy``.
├── fieldset/    # planned by TODO-BETA-061-0.1.1 - FieldSet computed fields, resolver overrides, field permissions, and optimizer dependencies.
├── filters/    # Filtering subsystem - declarative ``FilterSet`` classes that become GraphQL ``filter:`` arguments.
│   ├── base.py                   # Filter primitives + ``RelatedFilter``.
│   ├── factories.py              # Filter input-class BFS factory.
│   ├── finalizer.py              # Filter family's phase-2.5 binding: its expansion, its audits and its binder.
│   ├── form_binding.py           # Bind normalized filter values through the actual consumer form and widget readers.
│   ├── inputs.py                 # Filter input namespace, lookup-name scaffolding, and shape converters.
│   ├── provenance.py             # Where a filter instance came from, and which declaration it stands for.
│   └── sets.py                   # ``FilterSet`` + ``FilterSetMetaclass`` - declaration, validation, and the apply pipeline.
├── forms/    # Form-mutations subsystem - the Django-``Form`` / ``ModelForm`` write side.
│   ├── converter.py              # Form-field -> Strawberry annotation conversion + the decode kinds the form resolver reads.
│   ├── inputs.py                 # Form-derived ``@strawberry.input`` generation substrate.
│   ├── resolvers.py              # The sync + async form-mutation resolver pipeline.
│   └── sets.py                   # The ``DjangoFormMutation`` / ``DjangoModelFormMutation`` bases + ``Meta`` validation + bind.
├── graph/    # planned by TODO-BETA-060-0.1.1 - Graph substrate: shared graph policy and dependency planning.
├── management/    # Django management namespace for the framework's ``manage.py`` commands.
│   └── commands/    # Implementations of the framework's ``manage.py`` commands (``export_schema``, ``inspect_django_type``).
│       ├── _imports.py           # Import helpers that translate bad management-command paths to ``CommandError``.
│       ├── export_schema.py      # manage.py export_schema - print or write the GraphQL SDL for a Strawberry schema symbol.
│       └── inspect_django_type.py  # manage.py inspect_django_type - print a DjangoType's per-field GraphQL resolution table.
├── middleware/    # Django HTTP middleware integrations for django-strawberry-framework.
│   ├── debug_toolbar.py          # Debug-toolbar middleware exposing panels for Strawberry Django GraphQL views.
│   └── request_body.py           # The package's raw-request-body boundary, expressed as a ``MIDDLEWARE`` entry.
├── mutations/    # Mutations subsystem - the write side.
│   ├── fields.py                 # ``DjangoMutationField`` - the write-side field factory.
│   ├── inputs.py                 # Generated mutation-input namespace and the payload wrapper.
│   ├── operations.py             # Operation vocabulary for generated model-backed mutations.
│   ├── permissions.py            # Shared mutation authorization: permission execution, model permissions, and model-less deny-by-default.
│   ├── resolvers.py              # The sync + async create / update / delete write pipeline + the skeleton every flavor rides.
│   └── sets.py                   # ``DjangoMutation`` declarations, model-backed validation, and phase-2.5 binding.
├── optimizer/    # Optimizer subsystem - selection-driven queryset planning via ``DjangoOptimizerExtension`` (N+1 prevention).
│   ├── _context.py               # Optimizer <-> resolver context hand-off: the optimizer's stash keys and its per-execution frame.
│   ├── extension.py              # ``DjangoOptimizerExtension`` - Strawberry schema extension solving N+1 via queryset plans.
│   ├── field_meta.py             # ``FieldMeta`` - precomputed Django field metadata for the optimizer walker.
│   ├── hints.py                  # ``OptimizerHint`` - typed wrapper for ``Meta.optimizer_hints`` values.
│   ├── join_taxonomy.py          # Parent/child join-condition taxonomy for nested-connection fetch planning.
│   ├── lateral_fetch.py          # Postgres ``CROSS JOIN LATERAL`` fetch strategy for nested connections.
│   ├── nested_fetch.py           # Pluggable nested-connection fetch strategies (the Prisma-style seam).
│   ├── nested_planner.py         # Transactional planner for nested Relay connection selections.
│   ├── plans.py                  # ``OptimizationPlan`` - the shape the walker emits and the extension consumes.
│   ├── predicates.py             # Row-preserving ORM predicate primitives.
│   ├── selections.py             # Selection-tree traversal substrate - the AST and converted-selection adapters.
│   ├── single_parent_fetch.py    # Runtime single-parent degenerate fast path for the windowed nested prefetch.
│   └── walker.py                 # Selection walker that emits the ``OptimizationPlan``, delegating nested Relay connections.
├── orders/    # Ordering subsystem - declarative ``OrderSet`` classes that become GraphQL ``orderBy:`` arguments.
│   ├── base.py                   # ``RelatedOrder`` - the nested-path ordering primitive.
│   ├── factories.py              # Order input-class BFS factory.
│   ├── finalizer.py              # Order family's phase-2.5 binding: its expansion, its audit and its binder.
│   ├── inputs.py                 # Order input namespace, direction enum, and input-data adapters.
│   └── sets.py                   # ``OrderSet`` + ``OrderSetMetaclass`` - declaration, validation, and the apply pipeline.
├── permissions/    # planned by TODO-BETA-067-0.1.4 - Cascade-permission package migration plus opt-in node-sentinel redaction (``Meta.redaction_mode``).
├── rest_framework/    # DRF serializer mutations: generated inputs, conversion, binding, and execution behind an import guard.
│   ├── accessors.py              # Typed reads of the DRF attributes djangorestframework-stubs declares with bare generics.
│   ├── hook_context.py           # The frozen serializer-hook context.
│   ├── inputs.py                 # DRF-serializer-derived ``@strawberry.input`` generation substrate.
│   ├── resolvers.py              # The sync + async serializer-mutation resolver pipeline.
│   ├── serializer_converter.py   # DRF serializer-field -> Strawberry input conversion + the per-input-field reverse map.
│   ├── sets.py                   # Declarations and input binding for DRF serializer mutations.
│   └── validator_guard.py        # Keep DRF's validator call in control while guarding its actual ORM operations.
├── rules/    # planned by TODO-BETA-062-0.1.2 - Declared row visibility (`Rule`, `visibility`).
├── templates/
│   └── django_strawberry_framework/
│       └── debug_toolbar.html
├── testing/    # Consumer test utilities for GraphQL clients, connection wrapping, and Relay GlobalID helpers.
│   ├── _wrap.py                  # Cooperative connection-method wrapping for consumer test instrumentation.
│   ├── client.py                 # Consumer-facing GraphQL test client family - live HTTP test ergonomics.
│   └── relay.py                  # Public Relay test helpers - ``global_id_for`` / ``decode_global_id``.
├── types/    # Type-system subsystem - ``DjangoType``, field/relation conversion, Relay integration, and finalization.
│   ├── base.py                   # ``DjangoType`` - Meta-class-driven Django-model-to-Strawberry-type adapter.
│   ├── converters.py             # Django model-field -> Strawberry type conversion, choice enums, and file / image output types.
│   ├── definition.py             # ``DjangoTypeDefinition`` - canonical metadata for collected ``DjangoType`` classes.
│   ├── finalizer.py              # ``finalize_django_types()`` - the once-only finalization gate for collected ``DjangoType`` classes.
│   ├── relations.py              # The pending-relation sentinel for definition-order-independent ``DjangoType`` finalization.
│   ├── relay.py                  # Internal Relay helpers - interface injection, node resolver defaults, and GlobalID strategies.
│   └── resolvers.py              # Generated relation and file-field resolvers for finalized ``DjangoType`` classes.
└── utils/    # Cross-cutting infrastructure shared across django-strawberry-framework subsystems.
    ├── _array_field.py           # The one owner of the soft-imported ``ArrayField`` class and the read of its element column.
    ├── _narrowing.py             # Narrowing predicates and typed base slots for values whose type is only ``object``.
    ├── _queryset_private.py      # Typed reads and writes of the ``QuerySet`` and row state Django keeps in private attributes.
    ├── connections.py            # Shared connection contracts for sidecars, fetch modes, offset cursors, windows, and page bounds.
    ├── context.py                # Shape-agnostic read / write / delete helpers for Strawberry's ``info.context``.
    ├── directives.py             # Construction-time validation for the consumer-supplied ``directives=`` forward.
    ├── errors.py                 # The ``FieldError`` envelope type and the write-error constructors shared by every write flavor.
    ├── execution_mode.py         # Which GraphQL executor is driving this resolver, as a fact rather than a guess.
    ├── imports.py                # Import helpers for best-effort, loaded-only, and guarded optional-dependency lookups.
    ├── input_values.py           # Set-input traversal substrate shared by the FilterSet and OrderSet families.
    ├── inputs.py                 # Generated-input construction and lifecycle primitives shared by set and write families.
    ├── introspection.py          # Class and callable identity for the package's own reads, and the spellings error messages use.
    ├── lazy.py                   # Django lazy-proxy unwrapping: the object a ``LazyObject`` stands for, before a type check.
    ├── permissions.py            # Permission-gate primitives and Django/Channels request-context decoding.
    ├── policies.py               # Shared schema-construction policy normalization.
    ├── predicates.py             # planned by TODO-BETA-060-0.1.1 - Graph substrate: shared graph policy and dependency planning.
    ├── query_bind.py             # Guard the one ORM compilation a uniqueness check actually performs.
    ├── querysets.py              # Shared query-source, field-coercion, sync/async hook, and visibility contracts.
    ├── relations.py              # Relation-shape helpers shared by converters, resolvers, the optimizer, and input selectors.
    ├── sessions.py               # The session-engine resolver and the connection actor lease, shared across the opt-in boundary.
    ├── strings.py                # GraphQL/Django naming helpers for case conversion and lookup-path flattening.
    ├── typing.py                 # Async-callable detection and type-unwrapping helpers for Strawberry and GraphQL types.
    ├── widgets.py                # The form-data keys a Django widget reads, the entries binding a value, and what it reads back.
    ├── write_transaction.py      # Write-transaction plumbing: the managed alias, alias pinning, row locks, and conflicts.
    └── write_values.py           # Neutral write-value primitives shared by the model, form, and serializer flavors.
```


## Test layout

Tests live in four deliberate places, each chosen by what the test is proving. The root `tests/` tree protects package internals and repository tooling; its subsystem directories broadly mirror `django_strawberry_framework/`. `examples/fakeshop/apps/<app>/tests/` protects one Django app at a time without live HTTP. `examples/fakeshop/tests/` protects project-level fakeshop behavior that belongs to no single app. `examples/fakeshop/test_query/` is the live `/graphql/` acceptance surface.

**Coverage priority.** If a package line can be covered by a real fakeshop GraphQL request, put that test in `examples/fakeshop/test_query/`. Use the non-live fakeshop trees for services, models, admin, commands, URLs, or in-process schema execution. Use root `tests/` for repository tooling, package internals, invalid configuration, registry/finalizer mechanics, and paths unreachable through a realistic GraphQL request. Mock only when the real path is impossible. These placement rules are pinned in [`AGENTS.md`][agents].

### Current test trees

Source: `tests/`

```text
tests/    # Package, integration, and repository-tool tests for django_strawberry_framework.
├── _app_registry.py              # Restore test-local Django model registrations across every test tree.
├── _catalog_data.py              # Select and reshape saved catalog rows produced by the product service seed.
├── _cleaned_filter_sets.py       # Shared consumer filter declarations and rows for scalar range and list form contracts.
├── _connection_field_schemas.py  # Shared consumer connection declarations for package and live HTTP tests.
├── _db_connections.py            # Close SQLite task and executor connections across every test tree.
├── _definition.py                # Real ``DjangoTypeDefinition`` records built directly, without declaring or registering a type.
├── _django_private.py            # Typed views of Django's private attributes that django-stubs omits.
├── _execution.py                 # Real Strawberry ``ExecutionContext`` objects for tests that drive an extension hook directly.
├── _filter_key_models.py         # Shared real primary-key column models for package metadata and native primitive acceptance.
├── _generated_inputs.py          # Shared keyword-constructor view of run-time-generated GraphQL input classes.
├── _idioms.py                    # Shared test idioms written so the type checker can follow them.
├── _info.py                      # Real Strawberry ``Info`` objects for tests that call a resolver-side entry point directly.
├── _lateral_data.py              # Shared PostgreSQL periodical fixture rows for HTTP paging and internal EXPLAIN tests.
├── _mti_relations.py             # Real MTI-parent forward-M2M fixtures shared by live and private resolver tests.
├── _postgres_fields.py           # Shared PostgreSQL container-field doubles that run without ``django.contrib.postgres``.
├── _postgresql_stand_in.py       # Shared database alias that reads as PostgreSQL on every test tier, never opened.
├── _relation_connection_schemas.py  # Consumer graph builders shared by connection wire tests and private window-state tests.
├── _relation_fixtures.py         # Shared TEST-ONLY relation fixture models.
├── _soft_dependency.py           # Shared soft-dependency absence simulation for the optional-import guards.
├── _subprocess.py                # Shared fresh-interpreter isolation for tests whose claim is about a clean process.
├── _windows.py                   # Planned connection windows built directly, for tests that run no optimizer.
├── _workflows.py                 # Readers for the CI workflows under ``.github/workflows/``: YAML walkers, ``run`` commands, uv.
├── conftest.py                   # Shared package-test fixtures: registry isolation, script imports, stop signals, budgets.
├── test_app_registry_restore.py  # The suite-wide app-registry restore keeps a module-scope model registered.
├── test_apps.py                  # AppConfig tests for package registration and upstream patch dispatch.
├── test_bench_common.py          # Script tests for the measurement plumbing the bench scripts share.
├── test_bug_hunt.py              # Repo-tooling tests for the bug-hunt progress generator and its snapshot helper.
├── test_build_kanban_html.py     # Tests for KANBAN version-tuple parsing, placeholder resolvability, and truncation.
├── test_build_kanban_md.py       # Tests for KANBAN markdown rendering: glossary inlining and card-ref resolution.
├── test_build_tree_md.py         # Tests for TREE renderer planned descriptions, replacements, and source discovery.
├── test_census_test_models.py    # Script tests for the test-model census's name resolution.
├── test_check_all_spec_glossaries.py  # Script tests for the every-spec glossary gate in ``scripts/check_all_spec_glossaries.py``.
├── test_check_annotation_subscripts.py  # Script tests for the ``annotation-subscripts`` gate in ``scripts/check_annotation_subscripts.py``.
├── test_check_citations.py       # Script tests for the ``path::Symbol`` citation gate.
├── test_check_dead_code.py       # Script tests for the dead-code gate in ``scripts/check_dead_code.py``.
├── test_check_noqa_suppressions.py  # Script tests for the ``check-noqa-suppressions`` gate in ``scripts/check_noqa_suppressions.py``.
├── test_check_package_line_count.py  # Script tests for the package line limit in ``scripts/check_package_line_count.py``.
├── test_check_public_types.py    # Script tests for the public-API type-completeness gate in ``scripts/check_public_types.py``.
├── test_check_spec_glossary.py   # Script tests for the spec terms-CSV glossary gate.
├── test_check_trailing_commas.py # Script tests for the ``source-layout`` gate in ``scripts/check_trailing_commas.py``.
├── test_check_truthful_reads.py  # Script tests for the ``truthful-reads`` gate in ``scripts/check_truthful_reads.py``.
├── test_check_type_suppressions.py  # Script tests for the ``check-type-suppressions`` gate in ``scripts/check_type_suppressions.py``.
├── test_ci_governance.py         # Governance tests for CI workflows, Dependabot, install floors and first-party source.
├── test_clean_up.py              # Script tests for clean_up generated-artifact deletion boundaries.
├── test_completion.py            # Completion source audits and window ownership that a wire response cannot inspect.
├── test_connection.py            # DjangoConnection construction, window internals, exception identity and optimizer short-circuit tests.
├── test_consumer_base_check.py   # The revalidating consumer factory proves its bases carry the hooks it overrides.
├── test_consumers.py             # Construction-time and handshake-projection units for the WebSocket consumer.
├── test_count_queries.py         # Script tests for the N+1 detector's verdict and comparison logic.
├── test_definition_builder.py    # Smoke test proving the shared ``tests/_definition.py`` builder hands out what it promises.
├── test_django_shards.py         # Script tests for ``scripts/django_shards.py``, the shard assignment of ``django.yml``.
├── test_error_policy.py          # ``ErrorPolicy`` construction, precedence, and install position.
├── test_exceptions.py            # Exception hierarchy: inheritance, GraphQL translation, typed-message renders.
├── test_execution.py             # Smoke tests proving the shared ``tests/_execution.py`` builder hands out what it promises.
├── test_export_dry_review.py     # Repo-tooling tests for the DRY review plan, audit, and check CLI.
├── test_fleet.py                 # Script tests for ``docs/fleet/scripts/fleet.py``, the machine list's one reader.
├── test_fleet_personal.py        # Script tests for ``docs/fleet/scripts/setup/ubuntu/personal.py``, a fleet box's personal layer.
├── test_fleet_setup.py           # Script tests for ``docs/fleet/scripts/fleet_setup.py``, the one-command setup of a new fleet machine.
├── test_fleet_stop.py            # Script tests for ``docs/fleet/scripts/fleet_stop.py``, the one-command stop of fleet syncing.
├── test_fleet_sync.py            # Repo-tooling tests for the fleet sync of private working copies, pins, evidence and main.
├── test_fleet_update.py          # Script tests for ``docs/fleet/scripts/fleet_update.py``, the fleet's pinned-version updater.
├── test_git.py                   # Repo-tooling tests for the scripts' one git runner and every site that reads through it.
├── test_idioms.py                # Smoke tests proving the shared ``tests/_idioms.py`` order helpers hand out what they promise.
├── test_info.py                  # Smoke tests proving the shared ``tests/_info.py`` builders hand out what they promise.
├── test_keyset.py                # Package-side keyset-cursor tests: codec, bounds, window shapes, lateral seek.
├── test_keyset_connection.py     # Package-side keyset connection tests for cursor state, window fallbacks and planner helpers.
├── test_lateral_pg_parity.py     # PostgreSQL tests for internal JSON adapters, connection cleanup and EXPLAIN index usability.
├── test_list_field.py            # Package-side DjangoListField tests for construction-time validation, helper mechanics and internals.
├── test_live_batch.py            # Script tests for ``scripts/live_batch.py``, which sends live tests to one real server.
├── test_live_suite_schema.py     # Script test for ``examples/fakeshop/test_query/conftest.py``: who finds the project schema.
├── test_load_balancing.py        # Script tests for ``docs/fleet/scripts/load_balancing.py``, the fleet machine picker.
├── test_load_chart.py            # Script tests for ``scripts/load_chart.py`` and ``scripts/_time_split.py``, the load test's charts.
├── test_load_test.py             # Script tests for ``scripts/load_test.py``, which loads fakeshop on a production server.
├── test_locks.py                 # Script tests for ``scripts/_locks.py``: the shared lock rule and a checkout's one-at-a-time tool locks.
├── test_model_field_annotations.py  # Model field annotations agree with the fields they annotate.
├── test_permissions.py           # Package-only cascade-permission pins that no live GraphQL request can express.
├── test_postgres_shards.py       # Script tests for ``scripts/postgres_shards.py``, the Postgres tier's shard assignment.
├── test_predicate_pg_explain.py  # Postgres planner regression for the row-preserving filter, logic and cascade predicates.
├── test_prove_failability.py     # Script tests for the failability-proof runner's refusals and restore proof.
├── test_public_inference.py      # What a consumer's type checker infers for the public API, pinned with ``assert_type``.
├── test_registry.py              # TypeRegistry and finalization tests for lookups, primaries, lifecycle callbacks, retries, and reset.
├── test_relation_fixtures.py     # The composite relation fixture drops its unmanaged tables after use.
├── test_relay_connection.py      # Relation-connection construction, registry lifecycle and private window-state tests.
├── test_relay_node_field.py      # Package Relay refetch construction, identity, write-decode and exception-class contracts.
├── test_resource_policy.py       # ``ResourcePolicy`` construction, narrowing, threading, and walker edge cases.
├── test_review_changed_python_diffs.py  # Repo-tooling tests for the commit-vs-HEAD stripped diff helper.
├── test_review_inspect.py        # Repo-tooling tests for the static review inspector ``scripts/review_inspect.py``.
├── test_review_plan.py           # Repo-tooling tests for the REVIEW plan generator, scope lister and reconciler.
├── test_routers.py               # Channels router tests: the protocol split, WebSocket wrappers and consumer seam, lazy imports.
├── test_scalars.py               # Scalar tests for BigInt, Upload, and the framework StrawberryConfig helper.
├── test_schema.py                # Behavioral tests for ``DjangoSchema`` and its mutation execution context.
├── test_sets_mixins.py           # Pins for set-family mixins shared by ``FilterSet`` and ``OrderSet``.
├── test_shared_checkout_guard.py # Tests for ``scripts/shared_checkout_guard.py``: the Claude edit hook and the pytest guard.
├── test_sqlite_rows.py           # Script tests for ``scripts/_sqlite_rows.py``, the row-level merge ``work.py land`` runs.
├── test_strawberry_patches.py    # Tests for the Strawberry connection-page rebind.
├── test_typing_delta.py          # Script tests for the typing-change report in ``scripts/typing_delta.py``.
├── test_views.py                 # Package-tier contracts for the package's Django GraphQL views.
├── test_work.py                  # Repo-tooling tests for the private-working-copy manager's names, copies, pins, landing and cleanup.
├── test_workspace.py             # Repo-tooling tests for the agentflow workspace tool's copies, pool, evidence and cleanup.
├── test_write_mixins.py          # Pins for the write-flavor substrate shared by every ``Mutation`` family.
├── auth/    # Package-internal tests for the opt-in auth subsystem.
│   ├── _helpers.py               # Shared auth-test helpers the individual test modules import.
│   ├── conftest.py               # Shared fixtures for the auth test modules.
│   ├── test_mutations.py         # Auth mutation tests for declaration and bind lifecycles, operations, registration, and permissions.
│   ├── test_queries.py           # Current-user query tests for alias binding, permission gates, and sync/async resolution.
│   └── test_sessions.py          # Transport classification, session pre-check, scope lock, and capability tests.
├── base/    # Frozen base tests for settings, initialization, version, logging, and public exports.
│   ├── test_conf.py              # Package settings-reader tests for DJANGO_STRAWBERRY_FRAMEWORK.
│   └── test_init.py              # Package init tests for version metadata and public exports.
├── extensions/    # Tests for package Strawberry schema extensions.
│   ├── test_debug.py             # DjangoDebugExtension tests for payload serialization, SQL capture, errors, and execution isolation.
│   └── test_operation_state.py   # The operation-state boundary: what one operation reads, writes, and leaves behind.
├── filters/    # Package tests for the FilterSet subsystem.
│   ├── test_all_lookups.py       # Per-field ``"__all__"`` lookup expansion: foreign registrations and text-pattern lookups.
│   ├── test_base.py              # Filter primitive tests for typed, list, range, global-ID, and related filters.
│   ├── test_factories.py         # FilterArgumentsFactory tests for BFS input generation.
│   ├── test_finalizer.py         # Finalizer tests for filter binding, owner-aware materialization, and orphan validation.
│   ├── test_form_binding.py      # Filter form overlays preserve lazy mapping reads and QueryDict copy protocols.
│   ├── test_inputs.py            # Filter input-generation tests for lookup naming, field construction, normalization, references, and reset.
│   ├── test_operator_bag_reads.py  # A dict is a per-field operator bag only when every key is a lookup-attr string.
│   ├── test_relation_quantifiers.py  # The inputs a ``RelatedFilter`` generates by relation: names, kinds and the build refusal.
│   ├── test_sets.py              # FilterSet construction, generation provenance, form data, callback counts, and object identity.
│   └── fixtures/    # Fixture modules for filter lazy resolution and cyclic input-generation tests.
│       └── filtersets.py         # Fixture FilterSet declarations for cross-module lazy resolution and self-referential cycle handling.
├── forms/    # Package tests for form conversion, generated inputs, and form-backed mutation behavior.
│   ├── _shapes.py                # Shape helpers for the form-input tests: a form class and its narrowing in, the generator's answer out.
│   ├── test_converter.py         # Converter tests for the form-field -> Strawberry annotation registry.
│   ├── test_inputs.py            # Form-derived input tests for the generated ``<FormClass>Input`` / ``PartialInput``.
│   ├── test_resolvers.py         # Form-mutation construction, omitted-field, binding and save-time seam tests.
│   └── test_sets.py              # ``DjangoFormMutation`` / ``DjangoModelFormMutation`` bases, ``Meta`` validation, and the bind.
├── management/    # Package tests for django-strawberry-framework management commands.
│   ├── test_export_schema.py     # Package tests for export_schema contracts that need no project schema.
│   ├── test_imports.py           # Package tests for management-command import helpers' CommandError wrapping.
│   └── test_inspect_django_type.py  # Package tests for inspect_django_type helpers and throwaway-type branches.
├── middleware/    # Tests for package Django middleware integrations.
│   └── test_debug_toolbar.py     # Package tests for ``DebugToolbarMiddleware`` guards, bails, and the GraphiQL bridge source.
├── mutations/    # Package tests for the mutations subsystem (DjangoMutation + generated inputs).
│   ├── test_fields.py            # ``DjangoMutationField`` factory tests.
│   ├── test_inputs.py            # Mutation input tests for generated Input/PartialInput, FieldError, and the payload wrapper.
│   ├── test_operations.py        # Tests for the canonical mutation operation vocabulary (operations.py).
│   ├── test_permissions.py       # Mutation permission construction, hidden exception state, and direct helper contracts.
│   ├── test_resolvers.py         # Write-pipeline resolver tests.
│   ├── test_sets.py              # ``DjangoMutation`` base, ``Meta`` validation, registration, and the phase-2.5 bind.
│   ├── test_step_failure.py      # The write skeleton tells a failed step from a step whose product is a list.
│   └── test_write_transaction.py # The mutation write-transaction contract (``DjangoSchema`` + ``utils/write_transaction.py``).
├── optimizer/    # Package tests for optimizer plans, application, extensions, selections, and nested-fetch strategies.
│   ├── _builders.py              # Shared builders for the optimizer test package.
│   ├── _link_models.py           # Test-local models whose relations join on links other than a pk ``ForeignKey``.
│   ├── _spelling_models.py       # Test-local models whose reverse one-to-one spells its query name and accessor apart.
│   ├── test_definition_order.py  # Optimizer tests for definition-order-independent DjangoType relation graphs.
│   ├── test_extension.py         # DjangoOptimizerExtension tests for gating, caching, strictness, schema audit, context, and querysets.
│   ├── test_field_meta.py        # FieldMeta tests for precomputed relation metadata used by optimizer planning.
│   ├── test_hints.py             # What an ``OptimizerHint`` holds and what it refuses.
│   ├── test_join_taxonomy.py     # Tests for the join-condition taxonomy (``optimizer/join_taxonomy.py``).
│   ├── test_lateral_fetch.py     # Tests for the Postgres lateral fetch strategy (``optimizer/lateral_fetch.py``).
│   ├── test_multi_db.py          # Optimizer-plan tests for multi-database cooperation and DB-alias preservation.
│   ├── test_nested_fetch.py      # Tests for the nested-connection fetch-strategy seam (``optimizer/nested_fetch.py``).
│   ├── test_nested_index_advisory.py  # Composite-index advisory unit matrix for nested connection strategies.
│   ├── test_plans.py             # OptimizationPlan tests for lifecycle, ORM reconciliation, paths, ordering, and window pagination.
│   ├── test_predicates.py        # Executable ORM tests for the correlated-EXISTS predicate primitive.
│   ├── test_selections.py        # Tests for the selection-traversal substrate (``optimizer/selections.py``).
│   ├── test_single_parent_fetch.py  # Tests for the single-parent window fast path (``optimizer/single_parent_fetch.py``).
│   └── test_walker.py            # Selection-walker tests for GraphQL selection to ORM OptimizationPlan conversion.
├── orders/    # Package tests for the OrderSet subsystem.
│   ├── test_base.py              # RelatedOrder binding and lazy-resolution tests plus Meta.orderset_class promotion and validation.
│   ├── test_composition.py       # Filter and order finalization shares input namespaces, caches, and the neutral related-set mixin.
│   ├── test_factories.py         # Order factory tests for traversal, input annotations, cache identity, and validation.
│   ├── test_finalizer.py         # Finalizer tests for order binding, Meta.orderset_class promotion, and orphan validation.
│   ├── test_inputs.py            # Order input tests for Ordering enum, input materialization, reset, and normalization.
│   └── test_sets.py              # OrderSet tests for Meta collection, validation, sync/async apply, and permission scope.
├── rest_framework/    # Package-internal DRF serializer-mutation tests.
│   ├── test_accessors.py         # The typed DRF reads every package module (and its tests) go through.
│   ├── test_converter.py         # Converter tests for the DRF serializer-field -> Strawberry annotation registry.
│   ├── test_dry_import_ratchet.py  # The serializer flavor IMPORTS its shared substrate; it never redefines it.
│   ├── test_inputs.py            # Serializer-derived input tests for the generated ``<Serializer>Input`` / ``PartialInput``.
│   ├── test_resolvers.py         # Serializer-mutation resolver internals a live products `/graphql/` cannot drive.
│   ├── test_sets.py              # ``SerializerMutation`` base, ``Meta`` validation, and the phase-2.5 bind.
│   └── test_soft_dependency.py   # The DRF soft-dependency import guard.
├── testing/    # Package tests for public consumer testing utilities.
│   ├── test_client.py            # DB-free test-client tests for endpoints, multipart bodies, responses, mixin assertions, and exports.
│   ├── test_relay.py             # Public Relay helper tests for global_id_for and decode_global_id.
│   └── test_wrap.py              # Connection-method wrapping tests for cooperative consumer instrumentation.
├── types/    # Package tests for the DjangoType subsystem.
│   ├── test_base.py              # DjangoType tests for Meta validation, scalar mapping, relations, registry, and get_queryset.
│   ├── test_choice_entry_shapes.py  # A choice entry is unpacked as a pair only once it is proven iterable.
│   ├── test_converters.py        # Converter tests for scalars, enums, relations, PostgreSQL containers, and file/image output objects.
│   ├── test_definition_order.py  # Declaration-order traps and Relay id-annotation rules no GraphQL request observes.
│   ├── test_definition_order_schema.py  # Schema-build tests for definition-order-independent DjangoType finalization.
│   ├── test_definition_relations.py  # DjangoTypeDefinition tests for related-target lookup, GraphQL naming, and Relay ID detection.
│   ├── test_finalizer.py         # Finalizer malformed-state boundaries and the sidecar family bind order.
│   ├── test_generic_foreign_key.py  # DjangoType tests for GenericForeignKey rejection and GenericRelation support.
│   ├── test_relations.py         # PendingRelationAnnotation tests for the sentinel annotation repr.
│   ├── test_relay_interfaces.py  # DjangoType Relay interface tests for Node wiring and resolver contracts.
│   ├── test_resolvers.py         # Relation resolver tests for FK-id elision, N+1 strictness, and multi-database routing.
│   └── fixtures/    # Fixture modules for cross-module DjangoType resolution tests.
│       ├── branch_module.py      # Cross-module fixture declaring BranchType and BranchFilter together.
│       ├── lazy_relation_target_module.py  # Cross-module fixture holding the target of a ``strawberry.lazy`` relation override.
│       └── shelf_module.py       # Cross-module fixture declaring ShelfType and ShelfFilter together.
└── utils/    # Package tests for shared utility helpers.
    ├── test_connections.py       # Unit tests for the shared connection planner/resolver contracts.
    ├── test_context.py           # Tests for the shared request-context read / write / delete dispatch.
    ├── test_directives.py        # Tests for the shared field-directives validation (``utils/directives.py``).
    ├── test_errors.py            # Shared mutation-error constructors: leaf shapes, the Django mapper, the code vocabulary.
    ├── test_execution_mode.py    # ``utils/execution_mode.py`` - which GraphQL executor is driving this resolver.
    ├── test_imports.py           # Tests for the shared optional-import helpers (``utils/imports.py``).
    ├── test_init.py              # Package-init tests pinning the ``utils`` package's re-export surface.
    ├── test_input_values.py      # Tests for the neutral set-input traversal substrate (``utils/input_values.py``).
    ├── test_inputs.py            # Tests for the shared generated-input substrate (``utils/inputs.py``).
    ├── test_introspection.py     # Tests for ``django_strawberry_framework/utils/introspection.py``.
    ├── test_lazy.py              # Tests for Django lazy-proxy unwrapping (``utils/lazy.py::unwrap_lazy_object``).
    ├── test_narrowing.py         # Tests for ``django_strawberry_framework/utils/_narrowing.py``'s checked narrowings.
    ├── test_permissions.py       # Tests for input permissions, relation-path gates, and Django/Channels request decoding.
    ├── test_policies.py          # ``utils/policies.py::resolve_policy`` - the shared schema-construction resolver.
    ├── test_query_bind.py        # The PostgreSQL integer bind rules a DRF uniqueness validator's guarded query applies.
    ├── test_querysets.py         # Tests for the shared query-source / visibility substrate (``utils/querysets.py``).
    ├── test_related_declaration_keys.py  # The permission walk's related-declaration read holds a collection to attribute-name keys.
    ├── test_relations.py         # Relation utility tests for kinds, many-side detection, and instance accessors.
    ├── test_sessions.py          # Behavioral tests for the session-engine resolver and connection actor lease.
    ├── test_strings.py           # String utility tests for Pascal case conversion and Django lookup-path flattening.
    ├── test_typing.py            # Typing utility tests for async-callable detection and Strawberry and GraphQL unwrapping.
    ├── test_widgets.py           # Tests for the form-data keys a widget reads (``utils/widgets.py``).
    └── test_write_values.py      # Direct pins of write-value decode internals a GraphQL request cannot name.
```


Source: `examples/fakeshop/apps/*/tests/`

```text
examples/fakeshop/apps/    # Per-Django-app, non-live tests that stay beside the app they protect.
├── glossary/
│   └── tests/    # Non-live app tests for glossary models, factories, and import commands.
│       ├── test_factories.py     # Glossary factory tests for canonical reuse, unique identities, overrides, and relationships.
│       ├── test_import_spec_terms.py  # Glossary import command tests for DONE-card spec term extraction.
│       └── test_models.py        # Glossary model tests for term edges, aliases, categories, and spec mentions.
├── kanban/
│   └── tests/    # Non-live app tests for kanban commands, services, signals, and board invariants.
│       ├── test_admin.py         # Kanban admin tests: the card form shows a card's status and never writes it.
│       ├── test_commands.py      # Kanban command tests for the merged ``import_card_files`` workflow.
│       ├── test_migrations.py    # Kanban data-migration contract tests.
│       ├── test_services.py      # Kanban service tests for card resolution, creation, tracked paths, validation, and rollback.
│       ├── test_services_gaps.py # Kanban service tests for database consistency, card placement and tracked-path state.
│       ├── test_signals.py       # Kanban signal tests for dependencies, done-card guards, blocking, and ordering.
│       ├── test_uuid.py          # Tests for the UUID side-table wiring and its one-hot link constraint.
│       └── test_worklog.py       # Kanban work-tracking tests for card status, transitions, attempts, decisions, and readiness.
├── library/
│   └── tests/    # Non-live app tests for library models, schema exposure, and declaration-order invariants.
│       ├── test_models.py        # Library model tests for string rendering, relation traversal, inheritance, and per-shelf title uniqueness.
│       └── test_schema.py        # Library schema test for the declaration-order invariant the app deliberately carries.
├── products/
│   └── tests/    # Non-live app tests for products admin, commands, models, and services.
│       ├── test_admin.py         # Products admin tests for the seed and delete actions on the user and item changelists.
│       ├── test_commands.py      # Products command tests for catalog/user lifecycle and shard seeding.
│       ├── test_models.py        # Products model tests for example-domain __str__ implementations.
│       └── test_services.py      # Products service tests for Faker discovery, catalog lifecycle, and user lifecycle.
└── scalars/
    └── tests/    # Non-live app tests for scalar substrate models.
        └── test_models.py        # Scalars model tests for string rendering, relation traversal, and uniqueness rules.
```


Source: `examples/fakeshop/tests/`

```text
examples/fakeshop/tests/    # Project/config-level fakeshop tests that belong to no single app and do not use live /graphql HTTP.
├── conftest.py                   # Shared fixtures for the fakeshop project/config-level tests.
├── test_export_schema.py         # Fakeshop project command tests for export_schema and the committed SDL snapshot.
├── test_graphql_client.py        # Fakeshop's live-tier SQL readers name each captured statement's own table.
├── test_inspect_django_type.py   # Fakeshop project command tests for inspect_django_type against example DjangoTypes.
├── test_settings_guard.py        # Fakeshop settings-module pin: the development fixture fails loudly as production.
└── test_urls.py                  # Fakeshop project URL tests for the index view and URL configuration.
```


Source: `examples/fakeshop/test_query/`

```text
examples/fakeshop/test_query/    # Live GraphQL HTTP tests for fakeshop's consumer-visible API.
├── README.md                     # The manual for writing tests in this repository: where a test goes, what it must prove, how a shortcut test becomes a real one, and what the fakeshop live tier owes every package line it can reach.
├── conftest.py                   # Shared fixtures for the fakeshop acceptance (live ``/graphql/``) suites.
├── test_auth_api.py              # Live ``/graphql/`` auth API acceptance tests.
├── test_backend_bindability_api.py  # Real-backend numeric format and timezone-setting filter boundaries over HTTP.
├── test_barrier_disarm_api.py    # Live HTTP acceptance for the authorization barrier: refused saves and disarm failures.
├── test_client_api.py            # Live GraphQL HTTP acceptance tests for the ``testing`` package's test-client family.
├── test_combined_visibility_api.py  # Live GraphQL HTTP tests for a combined ``get_queryset`` result served as its primary-key set.
├── test_completion_lifecycle.py  # Live HTTP acceptance for owned async mutation completion and stable error delivery.
├── test_conjoined_walked_leaf_api.py  # A walked ``conjoined`` multiple-choice leaf keeps a parent reaching a visible row for each value.
├── test_connection_fields_api.py # Live HTTP root-connection sources, pagination, sidecars and visibility contracts.
├── test_connection_names_api.py  # Live connection selection names and row-fetch elision under schema name conversion.
├── test_connection_pagination_api.py  # Live /graphql pagination error containment and ``totalCount`` gating for connections.
├── test_converter_outputs_api.py # Native HTTP converter verdicts requiring consumer scalar or column declarations.
├── test_crossing_lookup_filters_api.py  # A declared filter whose ``lookup_expr`` crosses a relation answers as its joined spelling.
├── test_dated_entry_writes_api.py  # Live GraphQL HTTP tests for Django's date checks and a text-mapped duration on every write flavor.
├── test_debug_extension_api.py   # Live GraphQL HTTP tests for the ``DjangoDebugExtension`` request-visible contract.
├── test_debug_toolbar_api.py     # Live HTTP tests for ``DebugToolbarMiddleware`` across GraphQL, panel, and pass-through routes.
├── test_decimal_column_name_readback_api.py  # Live model, ModelForm and serializer writes through SQLite column-name conversion.
├── test_decimal_writes_api.py    # Live HTTP tests for a decimal the database cannot hold, sent through every write flavor.
├── test_declared_key_forms_api.py  # Native key filters publish their stored-column scalar and validate raw key bounds over HTTP.
├── test_declared_key_primitives_api.py  # Declared key primitives compare the real column stored by scalar and relation-valued keys.
├── test_declared_temporal_bindability_api.py  # Declared temporal filters and resolver annotations use the real database's bind boundary.
├── test_direct_filter_actor_api.py  # A set built outside the GraphQL pipeline scopes its hops as the request's actor sees them.
├── test_direct_filter_primitives_api.py  # Ordinary JSON arguments reach the public filter primitives directly.
├── test_enum_member_filter_values_api.py  # Filter names and choice values spelled as mixin enum members answer as their values over HTTP.
├── test_error_policy_api.py      # Live production error policy tests over JSON and GraphQL Server-Sent Events.
├── test_explicit_temporal_arguments_api.py  # Consumer calendar arguments reach temporal filtering without a generated filter argument.
├── test_extension_isolation_api.py  # Live GraphQL HTTP tests for what one operation's extensions may be answered from.
├── test_filter_absence_api.py    # Live filtering contracts for optional child leaves whose absence would constrain their own form.
├── test_filter_apply_arguments_api.py  # Consumer JSON arguments preserve filtering, inactive logic and malformed-value refusals.
├── test_filter_apply_compatibility_api.py  # The public FilterSet.apply compatibility entry point returns rows or its exact sync recourse.
├── test_filter_consumer_contracts_api.py  # Consumer filters preserve queryset returns, distinctness and projected branch gates over HTTP.
├── test_filter_copy_keys_api.py  # Copied filters bind by the exact keys their real widgets read without naming a prefix sibling.
├── test_filter_declarations_api.py  # Consumer filter declarations publish inputs and apply callbacks and postponed annotations over HTTP.
├── test_filter_logic_customization_api.py  # Authored excluded-empty memberships and queryset overrides keep their logical-arm meaning.
├── test_filter_lookup_catalog_api.py  # Consumer filter overrides retain usable text-pattern lookups in the all-lookup catalog.
├── test_filter_normalizer_arguments_api.py  # Ordinary JSON consumers retain each list normalizer arm's refusals and admitted forms.
├── test_filter_publication_api.py  # Generated filter and write inputs keep their declared shapes over HTTP, shared names included.
├── test_filter_querysets_api.py  # Live HTTP filters preserve consumer row occurrences and paginate generated deep loan predicates.
├── test_filter_widget_binding_api.py  # Native filter widgets read supplied values through their bound forms over HTTP.
├── test_flat_copy_binding_api.py # A walked flat copy filters as a filter of the hop's target set, model included.
├── test_form_agreement_api.py    # Live HTTP form tests: a bound form's choices and instance must agree with its mutation.
├── test_form_construction_api.py # Live HTTP form construction, validation and narrowed-update contracts.
├── test_form_empty_values_api.py # Live HTTP model-form writes of an empty value: stored, or refused under the column it empties.
├── test_form_omitted_values_api.py  # Live HTTP form updates over omitted columns and JSON form fields: what each stores.
├── test_form_relation_binding_api.py  # Live HTTP form tests: omitted, supplied, replaced and null-cleaned relation keys, refusals.
├── test_form_update_hooks_api.py # Live HTTP tests for what consumer hooks and overrides do to a model form's write.
├── test_form_widget_parts_api.py # Live HTTP form writes over fields whose widget reads several form-data keys.
├── test_generated_relation_filters_api.py  # Native HTTP generated relation filters over Relay keys, ForeignObject and to_field links.
├── test_generated_reverse_filters_api.py  # Generated reverse relation predicates through native sync and async HTTP.
├── test_generic_connection_api.py  # Live HTTP tests for generic-connection content types, projection and pagination.
├── test_generic_connection_sharded_api.py  # Live HTTP tests for generic-connection content-type isolation across database aliases.
├── test_generic_key_api.py       # A generic key's row is served through the hook of the type its annotation publishes it as.
├── test_globalid_filter_strategies_api.py  # GlobalID filters accept only the target's configured emitted identifier spellings.
├── test_globalid_naming_api.py   # Live GraphQL HTTP tests for type-strategy GlobalIDs under a type-renaming name converter.
├── test_glossary_api.py          # Live GraphQL HTTP tests for the glossary docs-as-data API.
├── test_hook_link_joins_api.py   # A ``get_queryset`` hook may join the many-to-many link its own relation is read through.
├── test_input_shapes_api.py      # Live GraphQL HTTP tests for generated mutation input shapes and payload slots.
├── test_joined_relation_visibility_api.py  # Live GraphQL proof that a consumer JOIN never outranks a planned visibility ``Prefetch``.
├── test_json_filter_typing_api.py  # Consumer filters over a JSON column publish and compare the kind their own form cleans.
├── test_kanban_api.py            # Live GraphQL HTTP tests for the kanban board docs-as-data API.
├── test_kanban_mutations_api.py  # Live GraphQL HTTP tests for the kanban write surface.
├── test_keyset_api.py            # Live GraphQL HTTP tests for keyset (``Meta.cursor_field``) cursor pagination.
├── test_keyset_order_terms_api.py  # Live keyset ordering over consumer visibility hooks and a multi-column ForeignObject.
├── test_lateral_strategy_api.py  # Live PostgreSQL HTTP tests for lateral strategy parity, paging, visibility and custom joins.
├── test_lazy_filter_names_api.py # Live GraphQL HTTP tests for declared filters whose ``field_name`` or ``lookup_expr`` is lazy text.
├── test_library_api.py           # Live GraphQL HTTP tests for the library app's read/write, Relay, keyset, and optimizer surface.
├── test_library_generated_api.py # Live GraphQL HTTP tests for the library ``Shelf``'s database-computed (``GeneratedField``) columns.
├── test_library_inheritance_api.py  # Live GraphQL HTTP tests for the library inheritance, proxy, and relation-shape surface.
├── test_library_shapes_api.py    # Live GraphQL HTTP tests for the library relation shapes the optimizer plans specially.
├── test_list_field_api.py        # Live sync-HTTP contract for ``DjangoListField`` arguments.
├── test_list_field_async_api.py  # Live async-HTTP contract for ``DjangoListField`` arguments.
├── test_list_filter_range_bounds_api.py  # A shipped ``ListFilter`` with ``range`` applies exactly two bounds; any other count is refused.
├── test_manager_all_plan_cache_api.py  # A planned child seeded by a manager ``all()`` override is rebuilt per request.
├── test_model_mutation_columns_api.py  # Live HTTP tests for a model mutation over the save overrides, tables and rules its columns carry.
├── test_model_mutation_flows_api.py  # Live HTTP tests for mutation identities, relation decoding, hook state and write errors.
├── test_mti_composite_relations_api.py  # Native HTTP relation verdicts needing MTI-forward-M2M or composite-key parents.
├── test_multi_db.py              # Live GraphQL HTTP tests for sharded resolver isolation and multi-database debug capture.
├── test_mutation_atomicity.py    # Live HTTP acceptance for the mutation transaction that spans response completion.
├── test_mutation_error_keys_api.py  # Live HTTP writes key each validator error to the GraphQL input field the client sent.
├── test_mutation_permissions_api.py  # Live HTTP tests for consumer-declared mutation authorization and its configuration boundary.
├── test_node_refetch_api.py      # Native HTTP Relay refetch contracts requiring consumer declarations.
├── test_optimizer_auto_api.py    # Live ``/graphql/`` coverage for routed nested-fetch strategy selection.
├── test_optimizer_union_elision_api.py  # Live GraphQL HTTP tests: FK-id elision below a union-typed list root.
├── test_order_apply_arguments_api.py  # Unbound consumer ordering uses the queryset model to preserve one row per root.
├── test_order_hook_joins_api.py  # A to-many ``orderBy`` term arranges the rows a ``get_queryset`` hook returned and changes none of them.
├── test_order_target_scope_api.py  # A declared order hop is scoped by its target set's bound type only where its rows are the reached rows.
├── test_paging_sweep_api.py      # Live GraphQL HTTP sweep comparing every page of a connection with a slice of its rows.
├── test_placeholder_related_filter_api.py  # A bare ``RelatedFilter(None)`` placeholder on an unserved set refuses its queries by name.
├── test_postgres_array_filter_bindability_api.py  # Real PostgreSQL array filter inputs are refused or applied through native HTTP consumers.
├── test_prefetch_routing_api.py  # Live GraphQL HTTP tests for the rows two overlapping requests route their prefetches by.
├── test_prefetch_routing_sharded_api.py  # Live GraphQL HTTP tests for two overlapping requests that read two databases.
├── test_products_api.py          # Live GraphQL HTTP tests for products reads, mutations, permissions, optimization, and request parsing.
├── test_products_visibility_api.py  # Live GraphQL proof that generated relations enforce target visibility themselves.
├── test_projected_owned_filters_api.py  # Native HTTP owners for projected methods and filters carrying their own callable.
├── test_range_filter_declared_lookup_api.py  # A declared ``RangeFilter`` compares two bounds as a range whatever lookup it declares.
├── test_raw_filter_forms_api.py  # Consumer JSON and raw arguments preserve filter forms, widget keys and public primitive calls.
├── test_raw_relation_filter_arguments_api.py  # Raw relation filters reached through ordinary public scalar Query arguments.
├── test_raw_relation_key_forms_api.py  # Unbound raw relation forms compare target primary keys and drop uncoercible members over HTTP.
├── test_related_declaration_names_api.py  # A related declaration named like a metaclass attribute survives a base that does not declare it.
├── test_related_filter_flat_api.py  # Live contracts of ``RelatedFilter(flat=False)`` on the shipped reading-list cycle.
├── test_relation_authority_worlds_api.py  # Live relation leaves answer over each relation kind's visible target rows.
├── test_relation_authority_worlds_sharded_api.py  # Walked relation leaves use their root queryset's database on every correlation link.
├── test_relation_connection_introspection_api.py  # Live HTTP introspection tests for consumer relation shapes and target-owned connection fields.
├── test_relation_connections_api.py  # Live HTTP tests for relation-connection windows, fallbacks, hints and strategy parity.
├── test_relation_deadline_api.py # Live pins: the execution deadline stops nested relation resolvers.
├── test_relation_filter_boundaries_api.py  # Native HTTP relation filters over ancestor models, child models and admitted querysets.
├── test_relation_filter_defaults_api.py  # Consumer relation forms apply defaults, await scoped methods and refuse unresolved active hops.
├── test_relation_filter_form_paths_api.py  # Consumer form relation keys and projected reentry preserve their target and root universes.
├── test_relation_identity_columns_api.py  # Raw relation identities use the target's stored key column through native HTTP filters.
├── test_relation_key_overrides_api.py  # A class-level ``filter`` override on a walked relation key runs as declared, over visible rows.
├── test_relation_key_writes_api.py  # Live HTTP tests for writes that set a relation through the columns and key values it stores.
├── test_relation_leaf_sql_api.py # Walked relation predicates preserve null extension, orphan-safe negation and independent SQL.
├── test_relation_link_api.py     # Live HTTP execution over relation links beyond a plain pk ``ForeignKey`` onto the row's own model.
├── test_relation_options_api.py  # A relation redeclared with ``strawberry.field(...)`` options is read by the generated resolver.
├── test_relation_quantifier_sets_api.py  # A consumer set's quantified and flagged branches: paths, child forms, gates, hooks and refusals.
├── test_relation_quantifiers_api.py  # ``some`` / ``none`` / ``every`` and ``<relation>IsNull`` keep the rows their words say, over HTTP.
├── test_relation_reentry_api.py  # Live HTTP relation filters and orders read their bound or registered target type.
├── test_relation_spelling_api.py # Live HTTP optimizer execution over a reverse one-to-one whose query name and accessor differ.
├── test_relations_async_api.py   # Live GraphQL proof that generated relations lazy-load and read prefetches in async.
├── test_required_filter_omission_api.py  # A served set with a ``required`` own filter refuses a request that supplies no filter input.
├── test_resource_policy_api.py   # Live ``/graphql/`` execution-resource-policy acceptance tests.
├── test_save_time_refused_row_api.py  # Live HTTP: a save-time failure names a column only of the save that raised it.
├── test_save_time_written_value_api.py  # Live HTTP: a save-time failure names a column only for the value its save sent and had refused.
├── test_scalar_predicate_binding_api.py  # Native scalar predicates preserve Django's transformed, duration and backend binding semantics.
├── test_scalars_api.py           # Live GraphQL HTTP tests for scalar wire formats, filtering, relations, and optimizer behavior.
├── test_scalars_filter_api.py    # Live GraphQL HTTP tests for scalar filtering, ordering, and related-queryset behavior.
├── test_scalars_mutation_api.py  # Live GraphQL HTTP tests for model input normalization and database storability.
├── test_schema_composition_api.py  # Live ``/graphql/`` proof that fakeshop's composed project schema publishes every app's surface.
├── test_secondary_relation_visibility_api.py  # A relation annotated to a secondary type resolves its rows through that secondary's row rule.
├── test_serializer_runtime_api.py  # Live HTTP serializer tests for save errors, runtime-only fields and post-save conflicts.
├── test_serializer_validator_bind_api.py  # Live HTTP coverage for the values DRF uniqueness validators actually bind.
├── test_serializer_validator_bind_sharded_api.py  # Live sharded HTTP checks for conditional DRF uniqueness on the write alias.
├── test_single_parent_fastpath_api.py  # Live GraphQL HTTP tests for the single-parent windowed-prefetch fast path.
├── test_transport_api.py         # Live ``/graphql/`` transport-boundary acceptance tests.
├── test_transport_chain_api.py   # Live HTTP tests for configured middleware policies and GraphQL callback fallbacks.
├── test_transport_encoding_api.py  # Live HTTP tests for multipart codecs, form encodings and the GET query-string decode.
├── test_unconstraining_overrides_api.py  # A walked filter override answering a value with every row it was given keeps every parent.
├── test_unenforced_key_api.py    # An id-only forward relation over a key the database does not enforce answers as its join does.
├── test_uploads_api.py           # Live GraphQL HTTP tests for the file / image field wire contract.
├── test_visible_relation_boundaries_api.py  # Native HTTP visibility across async hops, multi-relation branches and bound re-entry.
├── test_visible_relation_keys_api.py  # Native HTTP visible target keys and fully undeclared relation paths.
├── test_visible_to_field_filters_api.py  # Native nullable to_field visibility, with raw PK and stored-name carriers distinguished.
├── test_window_visibility_api.py # Live GraphQL HTTP tests for a ``get_queryset`` hook that keeps rows by a window or ``DISTINCT ON``.
├── test_write_id_exact_value_api.py  # A write id and a relation id name their row by the key column's value, as ``node(id:)`` does.
├── test_write_payload_routing_api.py  # Live GraphQL HTTP tests for the database a mutation's payload is read from.
└── test_write_payload_routing_sharded_api.py  # Live GraphQL HTTP tests for a mutation's payload under a primary/replica router.
```


### Target test shape

The current test trees merged with the not-yet-existing test paths linked from WIP/TODO cards, annotated the same way as the target package layout. Test roots without planned additions match their current trees above.

Source: `tests/ (+ planned card paths)`

```text
tests/    # Package, integration, and repository-tool tests for django_strawberry_framework.
├── _app_registry.py              # Restore test-local Django model registrations across every test tree.
├── _catalog_data.py              # Select and reshape saved catalog rows produced by the product service seed.
├── _cleaned_filter_sets.py       # Shared consumer filter declarations and rows for scalar range and list form contracts.
├── _connection_field_schemas.py  # Shared consumer connection declarations for package and live HTTP tests.
├── _db_connections.py            # Close SQLite task and executor connections across every test tree.
├── _definition.py                # Real ``DjangoTypeDefinition`` records built directly, without declaring or registering a type.
├── _django_private.py            # Typed views of Django's private attributes that django-stubs omits.
├── _execution.py                 # Real Strawberry ``ExecutionContext`` objects for tests that drive an extension hook directly.
├── _filter_key_models.py         # Shared real primary-key column models for package metadata and native primitive acceptance.
├── _generated_inputs.py          # Shared keyword-constructor view of run-time-generated GraphQL input classes.
├── _idioms.py                    # Shared test idioms written so the type checker can follow them.
├── _info.py                      # Real Strawberry ``Info`` objects for tests that call a resolver-side entry point directly.
├── _lateral_data.py              # Shared PostgreSQL periodical fixture rows for HTTP paging and internal EXPLAIN tests.
├── _mti_relations.py             # Real MTI-parent forward-M2M fixtures shared by live and private resolver tests.
├── _postgres_fields.py           # Shared PostgreSQL container-field doubles that run without ``django.contrib.postgres``.
├── _postgresql_stand_in.py       # Shared database alias that reads as PostgreSQL on every test tier, never opened.
├── _relation_connection_schemas.py  # Consumer graph builders shared by connection wire tests and private window-state tests.
├── _relation_fixtures.py         # Shared TEST-ONLY relation fixture models.
├── _soft_dependency.py           # Shared soft-dependency absence simulation for the optional-import guards.
├── _subprocess.py                # Shared fresh-interpreter isolation for tests whose claim is about a clean process.
├── _windows.py                   # Planned connection windows built directly, for tests that run no optimizer.
├── _workflows.py                 # Readers for the CI workflows under ``.github/workflows/``: YAML walkers, ``run`` commands, uv.
├── conftest.py                   # Shared package-test fixtures: registry isolation, script imports, stop signals, budgets.
├── test_app_registry_restore.py  # The suite-wide app-registry restore keeps a module-scope model registered.
├── test_apps.py                  # AppConfig tests for package registration and upstream patch dispatch.
├── test_bench_common.py          # Script tests for the measurement plumbing the bench scripts share.
├── test_bug_hunt.py              # Repo-tooling tests for the bug-hunt progress generator and its snapshot helper.
├── test_build_kanban_html.py     # Tests for KANBAN version-tuple parsing, placeholder resolvability, and truncation.
├── test_build_kanban_md.py       # Tests for KANBAN markdown rendering: glossary inlining and card-ref resolution.
├── test_build_tree_md.py         # Tests for TREE renderer planned descriptions, replacements, and source discovery.
├── test_census_test_models.py    # Script tests for the test-model census's name resolution.
├── test_check_all_spec_glossaries.py  # Script tests for the every-spec glossary gate in ``scripts/check_all_spec_glossaries.py``.
├── test_check_annotation_subscripts.py  # Script tests for the ``annotation-subscripts`` gate in ``scripts/check_annotation_subscripts.py``.
├── test_check_citations.py       # Script tests for the ``path::Symbol`` citation gate.
├── test_check_dead_code.py       # Script tests for the dead-code gate in ``scripts/check_dead_code.py``.
├── test_check_noqa_suppressions.py  # Script tests for the ``check-noqa-suppressions`` gate in ``scripts/check_noqa_suppressions.py``.
├── test_check_package_line_count.py  # Script tests for the package line limit in ``scripts/check_package_line_count.py``.
├── test_check_public_types.py    # Script tests for the public-API type-completeness gate in ``scripts/check_public_types.py``.
├── test_check_spec_glossary.py   # Script tests for the spec terms-CSV glossary gate.
├── test_check_trailing_commas.py # Script tests for the ``source-layout`` gate in ``scripts/check_trailing_commas.py``.
├── test_check_truthful_reads.py  # Script tests for the ``truthful-reads`` gate in ``scripts/check_truthful_reads.py``.
├── test_check_type_suppressions.py  # Script tests for the ``check-type-suppressions`` gate in ``scripts/check_type_suppressions.py``.
├── test_ci_governance.py         # Governance tests for CI workflows, Dependabot, install floors and first-party source.
├── test_clean_up.py              # Script tests for clean_up generated-artifact deletion boundaries.
├── test_completion.py            # Completion source audits and window ownership that a wire response cannot inspect.
├── test_connection.py            # DjangoConnection construction, window internals, exception identity and optimizer short-circuit tests.
├── test_consumer_base_check.py   # The revalidating consumer factory proves its bases carry the hooks it overrides.
├── test_consumers.py             # Construction-time and handshake-projection units for the WebSocket consumer.
├── test_count_queries.py         # Script tests for the N+1 detector's verdict and comparison logic.
├── test_definition_builder.py    # Smoke test proving the shared ``tests/_definition.py`` builder hands out what it promises.
├── test_django_shards.py         # Script tests for ``scripts/django_shards.py``, the shard assignment of ``django.yml``.
├── test_error_policy.py          # ``ErrorPolicy`` construction, precedence, and install position.
├── test_exceptions.py            # Exception hierarchy: inheritance, GraphQL translation, typed-message renders.
├── test_execution.py             # Smoke tests proving the shared ``tests/_execution.py`` builder hands out what it promises.
├── test_export_dry_review.py     # Repo-tooling tests for the DRY review plan, audit, and check CLI.
├── test_fleet.py                 # Script tests for ``docs/fleet/scripts/fleet.py``, the machine list's one reader.
├── test_fleet_personal.py        # Script tests for ``docs/fleet/scripts/setup/ubuntu/personal.py``, a fleet box's personal layer.
├── test_fleet_setup.py           # Script tests for ``docs/fleet/scripts/fleet_setup.py``, the one-command setup of a new fleet machine.
├── test_fleet_stop.py            # Script tests for ``docs/fleet/scripts/fleet_stop.py``, the one-command stop of fleet syncing.
├── test_fleet_sync.py            # Repo-tooling tests for the fleet sync of private working copies, pins, evidence and main.
├── test_fleet_update.py          # Script tests for ``docs/fleet/scripts/fleet_update.py``, the fleet's pinned-version updater.
├── test_git.py                   # Repo-tooling tests for the scripts' one git runner and every site that reads through it.
├── test_idioms.py                # Smoke tests proving the shared ``tests/_idioms.py`` order helpers hand out what they promise.
├── test_info.py                  # Smoke tests proving the shared ``tests/_info.py`` builders hand out what they promise.
├── test_keyset.py                # Package-side keyset-cursor tests: codec, bounds, window shapes, lateral seek.
├── test_keyset_connection.py     # Package-side keyset connection tests for cursor state, window fallbacks and planner helpers.
├── test_lateral_pg_parity.py     # PostgreSQL tests for internal JSON adapters, connection cleanup and EXPLAIN index usability.
├── test_list_field.py            # Package-side DjangoListField tests for construction-time validation, helper mechanics and internals.
├── test_live_batch.py            # Script tests for ``scripts/live_batch.py``, which sends live tests to one real server.
├── test_live_suite_schema.py     # Script test for ``examples/fakeshop/test_query/conftest.py``: who finds the project schema.
├── test_load_balancing.py        # Script tests for ``docs/fleet/scripts/load_balancing.py``, the fleet machine picker.
├── test_load_chart.py            # Script tests for ``scripts/load_chart.py`` and ``scripts/_time_split.py``, the load test's charts.
├── test_load_test.py             # Script tests for ``scripts/load_test.py``, which loads fakeshop on a production server.
├── test_locks.py                 # Script tests for ``scripts/_locks.py``: the shared lock rule and a checkout's one-at-a-time tool locks.
├── test_model_field_annotations.py  # Model field annotations agree with the fields they annotate.
├── test_permissions.py           # Package-only cascade-permission pins that no live GraphQL request can express.
├── test_postgres_shards.py       # Script tests for ``scripts/postgres_shards.py``, the Postgres tier's shard assignment.
├── test_predicate_pg_explain.py  # Postgres planner regression for the row-preserving filter, logic and cascade predicates.
├── test_prove_failability.py     # Script tests for the failability-proof runner's refusals and restore proof.
├── test_public_inference.py      # What a consumer's type checker infers for the public API, pinned with ``assert_type``.
├── test_registry.py              # TypeRegistry and finalization tests for lookups, primaries, lifecycle callbacks, retries, and reset.
├── test_relation_fixtures.py     # The composite relation fixture drops its unmanaged tables after use.
├── test_relay_connection.py      # Relation-connection construction, registry lifecycle and private window-state tests.
├── test_relay_node_field.py      # Package Relay refetch construction, identity, write-decode and exception-class contracts.
├── test_resource_policy.py       # ``ResourcePolicy`` construction, narrowing, threading, and walker edge cases.
├── test_review_changed_python_diffs.py  # Repo-tooling tests for the commit-vs-HEAD stripped diff helper.
├── test_review_inspect.py        # Repo-tooling tests for the static review inspector ``scripts/review_inspect.py``.
├── test_review_plan.py           # Repo-tooling tests for the REVIEW plan generator, scope lister and reconciler.
├── test_routers.py               # Channels router tests: the protocol split, WebSocket wrappers and consumer seam, lazy imports.
├── test_scalars.py               # Scalar tests for BigInt, Upload, and the framework StrawberryConfig helper.
├── test_schema.py                # Behavioral tests for ``DjangoSchema`` and its mutation execution context.
├── test_sets_mixins.py           # Pins for set-family mixins shared by ``FilterSet`` and ``OrderSet``.
├── test_shared_checkout_guard.py # Tests for ``scripts/shared_checkout_guard.py``: the Claude edit hook and the pytest guard.
├── test_sqlite_rows.py           # Script tests for ``scripts/_sqlite_rows.py``, the row-level merge ``work.py land`` runs.
├── test_strawberry_patches.py    # Tests for the Strawberry connection-page rebind.
├── test_typing_delta.py          # Script tests for the typing-change report in ``scripts/typing_delta.py``.
├── test_views.py                 # Package-tier contracts for the package's Django GraphQL views.
├── test_work.py                  # Repo-tooling tests for the private-working-copy manager's names, copies, pins, landing and cleanup.
├── test_workspace.py             # Repo-tooling tests for the agentflow workspace tool's copies, pool, evidence and cleanup.
├── test_write_mixins.py          # Pins for the write-flavor substrate shared by every ``Mutation`` family.
├── aggregates/    # planned by TODO-BETA-065-0.1.3 - Mirrored package tests for the aggregates subsystem.
├── auth/    # Package-internal tests for the opt-in auth subsystem.
│   ├── _helpers.py               # Shared auth-test helpers the individual test modules import.
│   ├── conftest.py               # Shared fixtures for the auth test modules.
│   ├── test_mutations.py         # Auth mutation tests for declaration and bind lifecycles, operations, registration, and permissions.
│   ├── test_queries.py           # Current-user query tests for alias binding, permission gates, and sync/async resolution.
│   └── test_sessions.py          # Transport classification, session pre-check, scope lock, and capability tests.
├── base/    # Frozen base tests for settings, initialization, version, logging, and public exports.
│   ├── test_conf.py              # Package settings-reader tests for DJANGO_STRAWBERRY_FRAMEWORK.
│   └── test_init.py              # Package init tests for version metadata and public exports.
├── extensions/    # Tests for package Strawberry schema extensions.
│   ├── test_debug.py             # DjangoDebugExtension tests for payload serialization, SQL capture, errors, and execution isolation.
│   └── test_operation_state.py   # The operation-state boundary: what one operation reads, writes, and leaves behind.
├── fieldset/    # planned by TODO-BETA-061-0.1.1 - Mirrored package tests for the fieldset subsystem.
├── filters/    # Package tests for the FilterSet subsystem.
│   ├── test_all_lookups.py       # Per-field ``"__all__"`` lookup expansion: foreign registrations and text-pattern lookups.
│   ├── test_base.py              # Filter primitive tests for typed, list, range, global-ID, and related filters.
│   ├── test_factories.py         # FilterArgumentsFactory tests for BFS input generation.
│   ├── test_finalizer.py         # Finalizer tests for filter binding, owner-aware materialization, and orphan validation.
│   ├── test_form_binding.py      # Filter form overlays preserve lazy mapping reads and QueryDict copy protocols.
│   ├── test_inputs.py            # Filter input-generation tests for lookup naming, field construction, normalization, references, and reset.
│   ├── test_operator_bag_reads.py  # A dict is a per-field operator bag only when every key is a lookup-attr string.
│   ├── test_pg_full_text.py      # planned by TODO-BETA-064-0.1.2 - Postgres full-text search filter primitives.
│   ├── test_relation_quantifiers.py  # The inputs a ``RelatedFilter`` generates by relation: names, kinds and the build refusal.
│   ├── test_search_fields.py     # planned by TODO-BETA-063-0.1.2 - `Meta.search_fields` support.
│   ├── test_sets.py              # FilterSet construction, generation provenance, form data, callback counts, and object identity.
│   └── fixtures/    # Fixture modules for filter lazy resolution and cyclic input-generation tests.
│       └── filtersets.py         # Fixture FilterSet declarations for cross-module lazy resolution and self-referential cycle handling.
├── forms/    # Package tests for form conversion, generated inputs, and form-backed mutation behavior.
│   ├── _shapes.py                # Shape helpers for the form-input tests: a form class and its narrowing in, the generator's answer out.
│   ├── test_converter.py         # Converter tests for the form-field -> Strawberry annotation registry.
│   ├── test_inputs.py            # Form-derived input tests for the generated ``<FormClass>Input`` / ``PartialInput``.
│   ├── test_resolvers.py         # Form-mutation construction, omitted-field, binding and save-time seam tests.
│   └── test_sets.py              # ``DjangoFormMutation`` / ``DjangoModelFormMutation`` bases, ``Meta`` validation, and the bind.
├── graph/    # planned by TODO-BETA-060-0.1.1 - Graph substrate: shared graph policy and dependency planning.
├── management/    # Package tests for django-strawberry-framework management commands.
│   ├── test_export_schema.py     # Package tests for export_schema contracts that need no project schema.
│   ├── test_imports.py           # Package tests for management-command import helpers' CommandError wrapping.
│   └── test_inspect_django_type.py  # Package tests for inspect_django_type helpers and throwaway-type branches.
├── middleware/    # Tests for package Django middleware integrations.
│   └── test_debug_toolbar.py     # Package tests for ``DebugToolbarMiddleware`` guards, bails, and the GraphiQL bridge source.
├── mutations/    # Package tests for the mutations subsystem (DjangoMutation + generated inputs).
│   ├── test_fields.py            # ``DjangoMutationField`` factory tests.
│   ├── test_inputs.py            # Mutation input tests for generated Input/PartialInput, FieldError, and the payload wrapper.
│   ├── test_operations.py        # Tests for the canonical mutation operation vocabulary (operations.py).
│   ├── test_permissions.py       # Mutation permission construction, hidden exception state, and direct helper contracts.
│   ├── test_resolvers.py         # Write-pipeline resolver tests.
│   ├── test_sets.py              # ``DjangoMutation`` base, ``Meta`` validation, registration, and the phase-2.5 bind.
│   ├── test_step_failure.py      # The write skeleton tells a failed step from a step whose product is a list.
│   └── test_write_transaction.py # The mutation write-transaction contract (``DjangoSchema`` + ``utils/write_transaction.py``).
├── optimizer/    # Package tests for optimizer plans, application, extensions, selections, and nested-fetch strategies.
│   ├── _builders.py              # Shared builders for the optimizer test package.
│   ├── _link_models.py           # Test-local models whose relations join on links other than a pk ``ForeignKey``.
│   ├── _spelling_models.py       # Test-local models whose reverse one-to-one spells its query name and accessor apart.
│   ├── test_definition_order.py  # Optimizer tests for definition-order-independent DjangoType relation graphs.
│   ├── test_extension.py         # DjangoOptimizerExtension tests for gating, caching, strictness, schema audit, context, and querysets.
│   ├── test_field_meta.py        # FieldMeta tests for precomputed relation metadata used by optimizer planning.
│   ├── test_hints.py             # What an ``OptimizerHint`` holds and what it refuses.
│   ├── test_join_taxonomy.py     # Tests for the join-condition taxonomy (``optimizer/join_taxonomy.py``).
│   ├── test_lateral_fetch.py     # Tests for the Postgres lateral fetch strategy (``optimizer/lateral_fetch.py``).
│   ├── test_multi_db.py          # Optimizer-plan tests for multi-database cooperation and DB-alias preservation.
│   ├── test_nested_fetch.py      # Tests for the nested-connection fetch-strategy seam (``optimizer/nested_fetch.py``).
│   ├── test_nested_index_advisory.py  # Composite-index advisory unit matrix for nested connection strategies.
│   ├── test_plans.py             # OptimizationPlan tests for lifecycle, ORM reconciliation, paths, ordering, and window pagination.
│   ├── test_predicates.py        # Executable ORM tests for the correlated-EXISTS predicate primitive.
│   ├── test_selections.py        # Tests for the selection-traversal substrate (``optimizer/selections.py``).
│   ├── test_single_parent_fetch.py  # Tests for the single-parent window fast path (``optimizer/single_parent_fetch.py``).
│   └── test_walker.py            # Selection-walker tests for GraphQL selection to ORM OptimizationPlan conversion.
├── orders/    # Package tests for the OrderSet subsystem.
│   ├── test_base.py              # RelatedOrder binding and lazy-resolution tests plus Meta.orderset_class promotion and validation.
│   ├── test_composition.py       # Filter and order finalization shares input namespaces, caches, and the neutral related-set mixin.
│   ├── test_factories.py         # Order factory tests for traversal, input annotations, cache identity, and validation.
│   ├── test_finalizer.py         # Finalizer tests for order binding, Meta.orderset_class promotion, and orphan validation.
│   ├── test_inputs.py            # Order input tests for Ordering enum, input materialization, reset, and normalization.
│   └── test_sets.py              # OrderSet tests for Meta collection, validation, sync/async apply, and permission scope.
├── rest_framework/    # Package-internal DRF serializer-mutation tests.
│   ├── test_accessors.py         # The typed DRF reads every package module (and its tests) go through.
│   ├── test_converter.py         # Converter tests for the DRF serializer-field -> Strawberry annotation registry.
│   ├── test_dry_import_ratchet.py  # The serializer flavor IMPORTS its shared substrate; it never redefines it.
│   ├── test_inputs.py            # Serializer-derived input tests for the generated ``<Serializer>Input`` / ``PartialInput``.
│   ├── test_resolvers.py         # Serializer-mutation resolver internals a live products `/graphql/` cannot drive.
│   ├── test_sets.py              # ``SerializerMutation`` base, ``Meta`` validation, and the phase-2.5 bind.
│   └── test_soft_dependency.py   # The DRF soft-dependency import guard.
├── rules/    # planned by TODO-BETA-062-0.1.2 - Declared row visibility (`Rule`, `visibility`).
├── testing/    # Package tests for public consumer testing utilities.
│   ├── test_client.py            # DB-free test-client tests for endpoints, multipart bodies, responses, mixin assertions, and exports.
│   ├── test_relay.py             # Public Relay helper tests for global_id_for and decode_global_id.
│   └── test_wrap.py              # Connection-method wrapping tests for cooperative consumer instrumentation.
├── types/    # Package tests for the DjangoType subsystem.
│   ├── test_base.py              # DjangoType tests for Meta validation, scalar mapping, relations, registry, and get_queryset.
│   ├── test_choice_entry_shapes.py  # A choice entry is unpacked as a pair only once it is proven iterable.
│   ├── test_converters.py        # Converter tests for scalars, enums, relations, PostgreSQL containers, and file/image output objects.
│   ├── test_definition_order.py  # Declaration-order traps and Relay id-annotation rules no GraphQL request observes.
│   ├── test_definition_order_schema.py  # Schema-build tests for definition-order-independent DjangoType finalization.
│   ├── test_definition_relations.py  # DjangoTypeDefinition tests for related-target lookup, GraphQL naming, and Relay ID detection.
│   ├── test_finalizer.py         # Finalizer malformed-state boundaries and the sidecar family bind order.
│   ├── test_generic_foreign_key.py  # DjangoType tests for GenericForeignKey rejection and GenericRelation support.
│   ├── test_relations.py         # PendingRelationAnnotation tests for the sentinel annotation repr.
│   ├── test_relay_interfaces.py  # DjangoType Relay interface tests for Node wiring and resolver contracts.
│   ├── test_resolvers.py         # Relation resolver tests for FK-id elision, N+1 strictness, and multi-database routing.
│   └── fixtures/    # Fixture modules for cross-module DjangoType resolution tests.
│       ├── branch_module.py      # Cross-module fixture declaring BranchType and BranchFilter together.
│       ├── lazy_relation_target_module.py  # Cross-module fixture holding the target of a ``strawberry.lazy`` relation override.
│       └── shelf_module.py       # Cross-module fixture declaring ShelfType and ShelfFilter together.
└── utils/    # Package tests for shared utility helpers.
    ├── test_connections.py       # Unit tests for the shared connection planner/resolver contracts.
    ├── test_context.py           # Tests for the shared request-context read / write / delete dispatch.
    ├── test_directives.py        # Tests for the shared field-directives validation (``utils/directives.py``).
    ├── test_errors.py            # Shared mutation-error constructors: leaf shapes, the Django mapper, the code vocabulary.
    ├── test_execution_mode.py    # ``utils/execution_mode.py`` - which GraphQL executor is driving this resolver.
    ├── test_imports.py           # Tests for the shared optional-import helpers (``utils/imports.py``).
    ├── test_init.py              # Package-init tests pinning the ``utils`` package's re-export surface.
    ├── test_input_values.py      # Tests for the neutral set-input traversal substrate (``utils/input_values.py``).
    ├── test_inputs.py            # Tests for the shared generated-input substrate (``utils/inputs.py``).
    ├── test_introspection.py     # Tests for ``django_strawberry_framework/utils/introspection.py``.
    ├── test_lazy.py              # Tests for Django lazy-proxy unwrapping (``utils/lazy.py::unwrap_lazy_object``).
    ├── test_narrowing.py         # Tests for ``django_strawberry_framework/utils/_narrowing.py``'s checked narrowings.
    ├── test_permissions.py       # Tests for input permissions, relation-path gates, and Django/Channels request decoding.
    ├── test_policies.py          # ``utils/policies.py::resolve_policy`` - the shared schema-construction resolver.
    ├── test_query_bind.py        # The PostgreSQL integer bind rules a DRF uniqueness validator's guarded query applies.
    ├── test_querysets.py         # Tests for the shared query-source / visibility substrate (``utils/querysets.py``).
    ├── test_related_declaration_keys.py  # The permission walk's related-declaration read holds a collection to attribute-name keys.
    ├── test_relations.py         # Relation utility tests for kinds, many-side detection, and instance accessors.
    ├── test_sessions.py          # Behavioral tests for the session-engine resolver and connection actor lease.
    ├── test_strings.py           # String utility tests for Pascal case conversion and Django lookup-path flattening.
    ├── test_typing.py            # Typing utility tests for async-callable detection and Strawberry and GraphQL unwrapping.
    ├── test_widgets.py           # Tests for the form-data keys a widget reads (``utils/widgets.py``).
    └── test_write_values.py      # Direct pins of write-value decode internals a GraphQL request cannot name.
```


## Fakeshop example project

### Project tree

Source: `examples/fakeshop/`

```text
examples/fakeshop/    # A Django project that exercises the shipped surface of django-strawberry-framework end to end, and the tutorial that walks through it.
├── _list_field_cases.py          # Ordering cases, project expressions and context helpers the live list-field suites share.
├── drf_serializers.py            # Shared DRF ``ModelSerializer`` base for the fakeshop apps' serializer-mutation surfaces.
├── form_rows.py                  # Model-form writes over test-made tables, posted to a live module's own mount.
├── graphql_client.py             # Shared live-``/graphql/`` HTTP helpers for the fakeshop acceptance suites.
├── manage.py                     # Django command-line entry point for the fakeshop example project.
├── schema_reload.py              # Shared complete-reload helper for fakeshop tests that rebuild ``config.schema``.
├── strategy_schemas.py           # Shared DjangoType/schema builders for strategy comparison harnesses.
├── config/    # Project orchestration package for fakeshop settings, URLs, WSGI, and schema composition.
│   ├── schema.py                 # Project GraphQL schema composing every app query and mutation with finalization and optimization.
│   ├── settings.py               # Django settings for fakeshop's SQLite, sharded-SQLite, and Postgres modes.
│   ├── test_settings.py          # Pytest-only settings layered over the shipped fakeshop configuration.
│   ├── urls.py                   # Fakeshop routes for index, admin, auth, multipart GraphQL/CSRF, and debug-toolbar endpoints.
│   └── wsgi.py                   # WSGI application entry point for the fakeshop example project.
└── apps/    # Domain-app namespace imported as ``apps.<app_name>`` from the fakeshop project root.
    ├── accounts/    # Schema-only accounts app exposing session-auth fields over Django's ``auth.User``.
    │   ├── apps.py               # Django app configuration for the schema-only accounts surface.
    │   └── schema.py             # Fakeshop GraphQL auth surface.
    ├── glossary/    # Glossary app storing documentation terms and spec-term audit rows.
    │   ├── admin.py              # Admin registrations for the glossary data app.
    │   ├── apps.py               # Django app configuration for the glossary data app.
    │   ├── factories.py          # Test-data factories for the glossary app.
    │   ├── filters.py            # FilterSet declarations for the glossary data app.
    │   ├── models.py             # Relational source of truth for ``docs/GLOSSARY.md``.
    │   ├── orders.py             # OrderSet declarations for the glossary data app.
    │   ├── schema.py             # GraphQL schema for the glossary data app.
    │   └── management/    # Django management namespace for glossary import workflows.
    │       └── commands/    # Glossary management commands for importing spec-term companion data.
    │           └── import_spec_terms.py  # Import spec companion CSVs into glossary mentions and done-card links.
    ├── kanban/    # Kanban app storing board data and export metadata for ``KANBAN.md`` and ``KANBAN.html``.
    │   ├── admin.py              # Admin registrations so the board is browsable at ``/admin``.
    │   ├── apps.py               # Django app configuration that registers kanban consistency signals at startup.
    │   ├── constants.py          # Generated kanban allowlist of tracked repository paths (files + directories).
    │   ├── constraints.py        # Custom DB expression that keeps the UUIDModel one-hot constraint flat in migrations.
    │   ├── factories.py          # Test-data factories for the kanban app.
    │   ├── filters.py            # FilterSet declarations for the kanban board.
    │   ├── models.py             # Relational source of truth for this repository's ``KANBAN.md`` and ``KANBAN.html`` exports.
    │   ├── orders.py             # OrderSet declarations for the kanban board app.
    │   ├── schema.py             # GraphQL schema for the kanban board.
    │   ├── services.py           # The sanctioned write API for the kanban app.
    │   ├── signals.py            # Kanban signal receivers: guards + side-table wiring only.
    │   └── management/    # Django management namespace for kanban tracked-path imports.
    │       └── commands/    # Kanban management commands for changed-file and predicted-path imports.
    │           └── import_card_files.py  # manage.py import_card_files - replace kanban card package/path links.
    ├── library/    # Library app exercising relation graphs, keyset connections, and live model/form/serializer mutations.
    │   ├── apps.py               # Django app configuration for the library acceptance app.
    │   ├── filters.py            # FilterSet declarations for the library acceptance app.
    │   ├── filters_genre.py      # Cross-module fixture for the absolute-import-path ``RelatedFilter``.
    │   ├── forms.py              # Forms for the library app's live form-mutation surface.
    │   ├── models.py             # Managed models for library acceptance coverage.
    │   ├── orders.py             # OrderSet declarations for library relation-graph and keyset-cursor acceptance coverage.
    │   ├── orders_genre.py       # Cross-module fixture for the absolute-import-path ``RelatedOrder``.
    │   ├── schema.py             # Library GraphQL relation, optimizer, Relay/keyset, and model/form/serializer mutation surface.
    │   └── serializers.py        # DRF serializers for library mutation hooks, input shapes, visibility, locking, and nested writes.
    ├── products/    # Products app exercising a seedable catalog, Relay permissions, uploads, and three mutation flavors.
    │   ├── admin.py              # Admin registrations and shortcuts for inspecting, seeding, and deleting catalog data and test users.
    │   ├── apps.py               # Django app configuration for the fakeshop products domain.
    │   ├── fields.py             # Dormant cookbook-shaped FieldSet examples staged for the planned products fieldset surface.
    │   ├── filters.py            # FilterSet declarations for the fakeshop products app.
    │   ├── forms.py              # Consumer Django forms for the products live form-mutation surface.
    │   ├── models.py             # Faker-shaped product catalog.
    │   ├── orders.py             # OrderSet declarations for the fakeshop products app.
    │   ├── schema.py             # Products Relay connections and permissioned model-, form-, and serializer-backed mutations.
    │   ├── serializers.py        # DRF serializers for the products live serializer-mutation surface.
    │   ├── services.py           # Faker catalog seeding, user lifecycle, cascade fixtures, and catalog cleanup services.
    │   └── management/    # Management-command namespace for products data and user fixtures.
    │       └── commands/    # Django management commands for products fixture setup and teardown.
    │           ├── create_users.py  # Create permission-shaped products test users for admin and API access checks.
    │           ├── delete_data.py  # Delete seeded products catalog rows by count, item scope, or full catalog scope.
    │           ├── delete_users.py  # Delete generated products test users without touching superusers.
    │           ├── seed_data.py  # Seed Faker-backed products catalog rows up to a requested per-provider count.
    │           └── seed_shards.py  # Prepare the secondary shard SQLite DB for multi-DB products coverage.
    └── scalars/    # Scalars app exercising wire formats, filtering, file/image output, and multipart mutations.
        ├── apps.py               # Django app configuration for the scalar acceptance app.
        ├── filters.py            # FilterSet declarations for the scalars acceptance app.
        ├── forms.py              # Consumer Django forms for the scalars app's live form-mutation surface.
        ├── models.py             # Models for scalar conversion, optimizer visibility, consumer overrides, and file/image uploads.
        ├── orders.py             # OrderSet declarations for the scalars acceptance app.
        ├── schema.py             # GraphQL schema for scalar conversion, overrides, optimizer visibility, and file/image uploads.
        └── serializers.py        # DRF serializers for the scalars app's live serializer-mutation surface.
```

### App roles

Each app owns a focused example surface: accounts for session auth, products for catalog and write APIs, library for relation and mutation matrices, scalars for converter and upload coverage, and kanban/glossary for repository docs rendered from database rows.

The namespace stays concrete: model-backed apps contribute real models, schema objects, and app-local tests, while schema-only accounts exercises Django's ``auth.User`` through the shared live HTTP suite.

`apps.accounts/`

It owns ``UserType`` plus login, logout, and register mutations and the ``me`` query without introducing app models; live ``/graphql/`` coverage lives in ``test_query/test_auth_api.py``.

`apps.glossary/`

It backs the exported ``docs/GLOSSARY.md`` file and keeps term aliases, categories, relationships, and spec mentions queryable through the same GraphQL surface used by the markdown exporter.

It also ties completed design specs back to the board: spec companion CSVs become ``GlossarySpecMention`` rows, and done-card glossary links are reconciled so rendered documentation, kanban metadata, and GraphQL API reads describe the same vocabulary.

Management commands:
- `manage.py import_spec_terms` - Import spec companion CSVs into glossary mentions and done-card links.

`apps.kanban/`

It is the database source for the root ``KANBAN.md`` export and ``KANBAN.html`` dashboard data, including card ordering, dependency integrity, release targeting, glossary links, and reusable prose sections shared with other docs-as-data exporters.

It owns the board invariants rather than leaving them in importer scripts: card numbers, status placement, dependency edges, dependency prose, card references, and reusable BoardDoc prose are validated in app services/signals so every entry point behaves the same way.

Management commands:
- `manage.py import_card_files` - Replace kanban card package/path links.

`apps.library/`

It is the primary relational acceptance surface: live GraphQL tests use it to prove foreign keys, reverse relations, one-to-one links, many-to-many joins, Relay nodes, optimizer hints, consumer queryset shaping, BigInt round-tripping, periodical/issue keyset connections, and mutation edge cases including raw-PK relations and nested writes.

It deliberately stays service-free: tests create rows inline so relation behavior, queryset planning, and computed fields remain visible without a fixture abstraction hiding the model graph being exercised.

`apps.products/`

It carries Category, Item, Property, and Entry data plus Faker-backed services, management commands, admin shortcuts, Relay connections, filter/order sidecars, cascade visibility, upload inputs, and model/form/serializer mutations.

It is the operational fixture app: services and management commands create users, seed/delete catalog rows, and prepare sharded data; non-live tests cover admin and tooling, while schema behavior is exercised through live GraphQL HTTP.

Management commands:
- `manage.py create_users` - Create permission-shaped products test users for admin and API access checks.
- `manage.py delete_data` - Delete seeded products catalog rows by count, item scope, or full catalog scope.
- `manage.py delete_users` - Delete generated products test users without touching superusers.
- `manage.py seed_data` - Seed Faker-backed products catalog rows up to a requested per-provider count.
- `manage.py seed_shards` - Prepare the secondary shard SQLite DB for multi-DB products coverage.

`apps.scalars/`

It provides nullable and non-null scalar fixtures, relation edges, and override cases that let live GraphQL tests pin scalar conversion, serialization, filtering, schema introspection, structured file/image reads, and model/form Upload mutations.

It keeps scalar edge cases isolated from richer domain fixtures so converter behavior can be tested directly, then rechecked through live query filters and GraphQL response serialization without catalog or library model noise.

<!-- LINK DEFINITIONS -->

<!-- Root -->
[agents]: ../AGENTS.md
[kanban]: ../KANBAN.md
[readme]: ../README.md

<!-- docs/ -->

<!-- docs/SPECS/ -->

<!-- docs/builder/ -->

<!-- django_strawberry_framework/ -->

<!-- tests/ -->

<!-- examples/ -->

<!-- scripts/ -->

<!-- .venv/ -->

<!-- External -->

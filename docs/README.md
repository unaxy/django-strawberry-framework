# django-strawberry-framework

`django-strawberry-framework` is a DRF-shaped Django integration for Strawberry GraphQL: you declare GraphQL types from Django models with `class Meta` instead of stacking decorators on consumer classes.

This is the how-to guide — install it, wire a schema, read data, write data, deploy it. For the project pitch and the documentation map, start from [`../README.md`][readme]; for contributor workflow, [`../CONTRIBUTING.md`][contributing].

## Installation

```shell
pip install django-strawberry-framework
uv add django-strawberry-framework
```

Requires Python 3.10-3.14 and Django 5.2.20 or later (5.2, 6.0 and 6.1 are tested). pip pulls in `strawberry-graphql>=0.328.0`, `graphql-core>=3.3.1,<3.4`, `django-filter>=25.2`, `typing-extensions>=4.14.0`, `asgiref>=3.9.1` and `cross-web>=0.6.0`. Four optional packages are never installed for you, and each enables one feature: `channels>=4.3.2` the WebSocket router (`DjangoGraphQLProtocolRouter`), `djangorestframework>=3.17.0` `SerializerMutation`, `cryptography>=44.0.0` `Meta.cursor_field` keyset cursors, and `django-debug-toolbar>=7.0.0` the toolbar middleware.

Add `"django_strawberry_framework"` to `INSTALLED_APPS`: the package's `AppConfig.ready()` applies its one upstream-bug patch, the Relay connection-page check rebind (gated by the `APPLY_UPSTREAM_PATCHES` setting), and app registration is what makes the `inspect_django_type` / `export_schema` management commands and the debug-toolbar middleware's app template resolve.

The package ships type information (`py.typed`) for a static checker. At runtime it needs no `django-stubs-ext` patch: every module imports on every supported Python, and no annotation subscripts a Django class that only the stubs make generic. Evaluating its annotations yourself with `typing.get_type_hints` is not supported, the same as on the Strawberry and graphql-core classes many of its types subclass: an annotation may name a type imported only for the checker, which raises `NameError`. `OptimizerHint` is the one exception; its annotations resolve, so a runtime validator can read the hints you build.

## Quick start

```python
import strawberry
from django_strawberry_framework import DjangoListField, DjangoOptimizerExtension, DjangoSchema, DjangoType, finalize_django_types, strawberry_config
from myapp.models import Category, Item


class CategoryType(DjangoType):
    class Meta:
        model = Category
        fields = ("id", "name", "items")


class ItemType(DjangoType):
    class Meta:
        model = Item
        fields = ("id", "name", "category")


@strawberry.type
class Query:
    all_items: list[ItemType] = DjangoListField(ItemType)


finalize_django_types()

_optimizer = DjangoOptimizerExtension()
schema = DjangoSchema(
    query=Query,
    config=strawberry_config(),
    extensions=[lambda: _optimizer],
)
```

The optimizer is a module-level singleton wrapped in a factory. That preserves the instance-bound [plan cache][glossary-plan-cache] (Strawberry runs the callable once per request and gets the same instance back) and emits no deprecation warning, because the entry is a callable rather than an instance. One instance may serve several schemas: each plan is keyed by the schema that executes it and the connection cap it was planned under, so a schema is never answered from a plan built under another schema's `relay_max_results`, page caps or published names.

The extension list obeys three separate rules.

**Enforcement is configured, not installed.** The resource and error policies are declared through `DjangoSchema(resource_policy=..., error_policy=...)`, and the schema builds its own authority extension per operation from those policies. An exact authority instance in `extensions=` is read once as that same declaration and folded into the schema; a subclass of either extension, or a factory that resolves to one, is an ordinary entry that runs beside the schema's own and configures nothing. Moving such an instance into a factory is therefore not a migration — the keyword argument is. [Production error policy](#production-error-policy) states the rule in full.

**Ordinary extensions follow upstream's spellings.** A class or a factory. An instance carries Strawberry's own `DeprecationWarning` unchanged, because an entry that is not this package's own reaches upstream exactly as you wrote it and no instance-only meaning is defined here.

**Per-operation isolation of the package's own extensions is the guarantee this package adds.** `DjangoSchema` gives every extension it manages — its authorities, its optimizer under a class entry or a factory result, the singleton-in-a-factory recipe above included, its debug extension — one state per operation, which is why `extensions=[lambda: _optimizer]` is safe on this schema where upstream says a shared instance is not. A plain `strawberry.Schema` binds none of it, and a third-party extension keeps upstream's lifecycle wherever it is listed, except that `DjangoSchema` also tears down an `on_operation` or `on_execute` hook when a later one's setup raises. See [per-operation extension isolation][glossary-per-operation-extension-isolation].

Relation fields may point at target types declared earlier or later; `finalize_django_types()` resolves them all once every `DjangoType` module has been imported.

### Relay Node

Add `Meta.interfaces = (relay.Node,)` to declare a Relay-node-shaped type; the package wires `id: ID!`, three `resolve_*` defaults (a single id reaches `resolve_nodes` as a batch of one, unless the type declares its own `resolve_node`), and `is_type_of` injection with no decorators on your class.

```python
from strawberry import relay


class CategoryNode(DjangoType):
    class Meta:
        model = Category
        fields = ("id", "name")
        interfaces = (relay.Node,)
```

The default `GlobalID` payload is the Django model label (`products.item:42`), not the GraphQL type name, so renaming a type does not invalidate cached IDs. `Meta.globalid_strategy` (per type) and `RELAY_GLOBALID_STRATEGY` (schema-wide) select `model` (default), `type`, `type+model` (decoding old type-anchored IDs while emitting model-anchored ones), or a callable encoder. Under `type` the payload is the name the schema publishes for the type, its `__typename`: a `NameConverter` passed through `strawberry_config(name_converter=...)` that renames object types renames the IDs too, and every `node` / `nodes` refetch, mutation id and `GlobalID` filter of that schema reads them back by the same name. A `resolve_id` override must return the value the type's ids are looked up by (the key, or the `relay.NodeID` column; the primary type's under a model label): an id carrying any other value names another row, or none, and finalization cannot see it.

> **Multiple `DjangoType`s per model under the `model` default.** A model-label payload is shared by every `DjangoType` over that model and always decodes to the model's **primary** type (`Meta.primary`), so a secondary Relay-Node type's IDs refetch as the primary, taking the primary's `get_queryset` scope with them. Finalization warns and names the collapsing secondaries; give a secondary its own identity with `Meta.globalid_strategy = "type"`. A secondary whose ids carry another column than the primary's (a `relay.NodeID` on either type) must do so, or both types declare the same `relay.NodeID`: under `model` or `type+model` its ids would name other rows of the primary, so finalization raises `ConfigurationError`. A secondary runs the `get_queryset` its own class has, declared or inherited, not the primary's by registration: under `type` the secondary's ids decode to the secondary (as a type-name id does under `type+model`, whose emitted model-label ids decode to the primary), so `node` / `nodes` and its own roots run the secondary's hook, and a secondary with no hook of its own, declared or inherited, serves rows the primary's hook hides; declare `get_queryset` on the secondary, calling the primary's when it should match. A model-label id decodes to the primary even where the executing schema publishes only a secondary over that model, so `node` / `nodes` refuse it there as `GLOBALID_INVALID`: publish the primary, or give the secondary `type` ids.

> **Which type a row answers as under an interface or a union.** The possible type whose model is nearest the row's own class: a multi-table child answers as the child's type when that type is possible there, else as its nearest parent's, whatever order the types are listed in. Two `DjangoType`s on one model are equally near, so the resolver picks one with `strawberry.cast(StaffItemType, item)`; a cast also overrides the nearest type. An interface that declares Strawberry's own `resolve_type` chooses instead of this rule. A field typed as one `DjangoType` takes a child row as that type. The columns selected on the answering type are read off the row, so a resolver that narrows its rows with `.only()` keeps the columns of every type it can answer as: a deferred one loads with a query per row, and raises `SynchronousOnlyOperation` under async execution.

See [the Relay Node integration entry][glossary-relay-node-integration] and [`Meta.globalid_strategy`][glossary-metaglobalid_strategy].

## What just happened?

- `class Meta` tells the package which Django model and fields become a Strawberry type.
- Returning a `QuerySet` from the root resolver gives the optimizer something it can shape.
- `DjangoOptimizerExtension()` walks the selected fields once at the root and applies one ORM plan.
- Nested relations become joins, prefetches, and projections without replacing your queryset.

The optimizer works with a queryset you already shaped. A `select_related` or `prefetch_related` your resolver or a `get_queryset` hook applies is kept, and a `Prefetch(..., queryset=...)` of yours supplies the rows of its relation, as it does without the optimizer: it stays in place of the prefetch the optimizer would plan, and on a forward relation the optimizer would join (or serve an id-only selection from the source row's key) the optimizer drops that join and that shortcut, loads any relation it would join beneath yours with one prefetch over your rows, and leaves your rows exactly as your queryset filters and annotates them. A plain lookup string, a `Prefetch` without a queryset, a `Prefetch` with `to_attr` and a relation your own `select_related` joins keep the planned join. A reverse one-to-one between two models that share inherited columns, other than the parent link read off the parent model itself (a multi-table child of `Place` that also declares `twin = OneToOneField(Place, related_name="twin_of")`, read as `twinOf`), is always a prefetch, one more query and never one per row: Django's own JOIN of such a relation fills the shared columns (`id`, `name`) from the wrong row or loads them once per row, so the optimizer replaces your `select_related` or `OptimizerHint.select_related()` onto a relation the query selects. Without the optimizer your `select_related` there is Django's, wrong row included; plain attribute access is right. A reverse foreign key or one-to-one onto a second parent (`class Cafe(Place, Licence)`, `Fine.licence` read as `fines`) is batched off `Cafe` and read once per row off a child of `Cafe`, and so is one onto the parent of a multi-table child with a primary key of its own, off a child of that child: Django's prefetch looks for the relatives of such a grandchild under the grandchild's own key, another parent's, so `strictness="raise"` reports the relation instead, and your own `prefetch_related` or `OptimizerHint.prefetch(...)` on it raises `KeyError` or answers another row's relatives, with or without the optimizer. Selected over the parent link (`{ cafePtr { fines { ... } } }`) it is batched; a one-to-one the optimizer joins and a many-to-many need no such detour. A relation whose target type has its own `get_queryset` hook is read through that hook, which scopes what the viewer may see: the optimizer replaces your `select_related` onto it with a `Prefetch` the hook scopes, and a `Prefetch` of yours in a `prefetch_related` onto it is narrowed by the hook in the same single query (your queryset is the starting rows, the hook decides which of them the viewer sees). That holds for an unsliced `Prefetch` queryset over the relation's own target model, a proxy of it or its concrete model, with no explicit `.using(...)`: one with an explicit `.using(...)` is refused with `ConfigurationError`, a sliced one fails with Django's `TypeError` as it does without the optimizer, and one over another table (a multi-table child's, say) is re-read through the hook for each parent row, one query per parent. So is a relation with a hook whose rows your own code loaded ahead of the optimizer's `Prefetch`: a lookup inside a `Prefetch` queryset (`Prefetch("patron", queryset=Patron.objects.prefetch_related("loans"))` on cards) other than one onto a foreign key the optimizer would join or a one-to-one it leads back over (`Prefetch("card", queryset=MembershipCard.objects.prefetch_related("patron__loans"))` on patrons), one leading back to rows already loaded (`card__patron__loans` on patrons), or `prefetch_related_objects`. A relation taken back to the row it was reached from (`card { patron { name loans { note } } }` or `loans { patron { name } }` on patrons) is that row: its columns load in the row's own query, and the relations behind a one-to-one in one query for all rows. [Queryset diffing][glossary-queryset-diffing] lists where a relation behind it loads per row instead, which `strictness` reports. The optimizer widens `.only(...)` and `.defer(...)` on rows it plans, including columns the selection reads and keys Django needs to join and attach rows. This applies to queries, mutations and subscriptions. A prefetch hint or a consumer prefetch that takes over a relation stops planning at that relation and below it. A forward relation the optimizer joins stays in the plan, as does a lookup string it absorbs into its own prefetch. On unplanned rows, check the projections in your `Prefetch` queryset, hooks and default managers, including those on deeper relations. A selected column any of these projections defers loads lazily per row, and on the async transport that load raises `SynchronousOnlyOperation`, which the client receives as the masked unexpected error (with `DEBUG` off), so project that queryset, and the hook's projection there, with every column the selection reads and the columns Django matches the relation's rows to their parents by (a reverse foreign key's key column, a `to_field` foreign key's target column, say), which Django otherwise loads once per row as it attaches them. A queryset that carries no `.only()` / `.defer()` is projected to the selection only under a query; a mutation or subscription loads every column. The optimizer plans a row's projection from the selection, never from the columns your own code reads off the row (code such as a resolver, a `resolve_id`, a callable `GlobalID` strategy, a `resolve_typename` override or a `relay.NodeID` naming a model property): a column that code reads and the projection leaves out loads once per row on first read, on a forward join, a root list, a root connection, a prefetched list child and a nested connection alike; `strictness="raise"` does not report that load (it watches relation access), and on the async transport Django refuses it inside the event loop, so the field answers an error. Id code (a callable `Meta.globalid_strategy` or `RELAY_GLOBALID_STRATEGY`, a `resolve_typename` override, a `resolve_id`, a `relay.NodeID` naming a property) must be a deterministic pure function of the row's identity, so reading another column there is outside the contract; `node` / `nodes` refetch loads the row whole, a mutation payload loads every column and a `GlobalID` filter only decodes (refetch and filters refuse a `callable` or `custom` id: those strategies are encode-only), so none of them meets it. Name such a column in a `.only(...)` your resolver or a `get_queryset` hook applies, which is widened to the selection, except where the hook's projection is not widened (above): there it must already name the column. A column id code reads is carried by `.only("<column>")` in the target type's hook, which on a joined relation serves the rows by a `Prefetch` in place of the JOIN and makes the plan uncacheable; by `.only("<relation>__<column>")` in the source type's hook or your resolver's queryset, which keeps the JOIN and loads the column in its one statement on both transports; or, when the id is exactly one column, by `relay.NodeID` on that column. A hand-written root resolver never runs its type's `get_queryset`, so there your resolver's queryset carries the `.only(...)`. Build each `Prefetch(..., queryset=...)` inside your resolver or hook, never once on a class or a module: Django writes a request's parent rows into that queryset and picks the database from them, so two requests running one shared object at once can be served each other's rows when they read different databases, with or without the optimizer, and even with one database an ordered or filtered connection beside that list can be refused (a `Prefetch` in `Meta.optimizer_hints` is safe, since the optimizer runs a copy of it per request). See [queryset diffing][glossary-queryset-diffing] and [`only()` projection][glossary-only-projection].

When the optimizer loads a selected list or foreign key, your resolvers and model properties see the same rows and columns through `self.<relation>`, so what they read depends on the query. If the target type's `get_queryset` hides a seat, `self.seats.count()` leaves it out, a nullable `self.seat` reads as `None` and a non-null one raises `RelatedObjectDoesNotExist`. When the query does not select the relation, or selects only its `seatsConnection`, `self.seats` reads every seat, the hidden one included.

A resolver that returns `self.seats.all()` reuses the prefetched list. Returning `self.seats.filter(...)` runs one query per parent and keeps the hook's restriction. With either result, reading a deferred column (one the client did not select on the relation) costs a query per row in sync and raises `SynchronousOnlyOperation` in async. Test a computed field beside another column (`{ id label }`): selected alone it gets whole rows, so a column it reads and nothing selects goes unnoticed. For your own rows, query the model directly. That costs one query per parent and skips the type's `get_queryset`, so apply visibility rules yourself. On the async transport, a resolver that runs the query itself (`.count()`, `list(...)`) is an `async def` using Django's async API.

A relation you resolve yourself (`strawberry.field(resolver=...)` or `@strawberry.field` in the type's own body) is planned only when `Meta.optimizer_hints` names it. Without a hint a resolver that returns `self.book` loads one book per row, which `strictness` does not report (it watches the generated resolvers) and the async transport refuses inside the event loop. With `OptimizerHint.select_related()` or `OptimizerHint.prefetch_related()` the book is joined or prefetched whatever the query selects below it, its `id` alone included, so that resolver runs no query of its own. The loaded row carries the columns the query selects; a resolver that reads others takes `OptimizerHint.prefetch(Prefetch("book", queryset=...))`, whose queryset names what it loads. The rows pass the `get_queryset` of the related model's registered type, or of the type an annotation on the field names; a secondary type only the resolver's return type names is not asked. A `GenericForeignKey` names no related model, so no hook is asked about the rows your resolver reads off it, annotated or not: the resolver has to leave out the ones a viewer may not see. See [`OptimizerHint`][glossary-optimizerhint].

A relation you annotate with a `DjangoType` serves that type's rows, and the type may be over another model of the related model's table: a proxy of it (`author: StaffType`, over a proxy `Staff` of the `Author` the key names), or the concrete model where the key names a proxy, whether or not the related model has a type of its own. The type's `get_queryset` is handed the relation's rows in its own model's default manager's queryset class, so it can call the methods you wrote there, and each row it completes is an instance of its model (the related model's own instances where that model is a proxy of it and the type has no hook). This costs no query more than a type over the related model. The rows are the relation's: a related model's default manager still filters a many side, and the proxy lends its manager's class, not that manager's filter nor its own `Meta.ordering`. A row Django loaded as the related model (through a JOIN, say) is built again as the proxy by its `from_db`, so its `__init__` and `post_init` receivers run as on any row of the proxy. The row your own code reads off the parent (`self.author`) is the one that was loaded, so under the optimizer a relation with a hook holds instances of the published type's model there too. A type over a multi-table child or parent is over another table and does not serve the relation: the related model's registered type scopes the rows, and an annotation whose type has a `get_queryset` that rows would skip raises `ConfigurationError` at `finalize_django_types()`. So does a union or an interface with such a member; a union of a child's type and its parent's is fine on a relation to the child, since every row answers as the child's type. A resolver you write yourself supplies its own rows, so under a proxy's type it returns the proxy's (`Staff.objects.all()`): a row of the concrete model is refused with `Expected value of type 'StaffType' but got: <Author instance>.`

## Schema setup

`finalize_django_types()` must run once during single-threaded import/schema setup, after every module that defines `DjangoType` classes has been imported and before the schema is constructed. The most common failure mode is forgetting to import a module that contains a related type before finalization.

```python
from django_strawberry_framework import DjangoOptimizerExtension, DjangoSchema, finalize_django_types, strawberry_config

from myapp import types as _types  # noqa: F401

finalize_django_types()
_optimizer = DjangoOptimizerExtension()
schema = DjangoSchema(query=Query, config=strawberry_config(), extensions=[lambda: _optimizer])
```

Calling `finalize_django_types()` after the `DjangoSchema(...)` construction instead fails that construction: a field typed as a `DjangoType` not yet finalized raises `TypeError` (`... fields cannot be resolved. Unexpected type ...`), whether or not that type has relations.

`manage.py inspect_django_type BookType --schema config.schema` imports the project schema and prints the type's per-field resolution table when a conversion is not what you expected. `manage.py export_schema config.schema` prints the SDL, or writes it to a file with `--path FILE`. Both schema selectors take `module[:symbol]`, the symbol defaulting to `schema`.

### `DjangoSchema` is required for generated mutations

A schema exposing any generated mutation (`DjangoMutationField` over a `DjangoMutation` / `DjangoModelFormMutation` / `DjangoFormMutation` / `SerializerMutation`) must be constructed as `DjangoSchema`:

```python
from django_strawberry_framework import DjangoSchema, strawberry_config

schema = DjangoSchema(
    query=Query,
    mutation=Mutation,
    config=strawberry_config(),
    extensions=[lambda: _optimizer],
)
```

`DjangoSchema` installs `DjangoMutationExecutionContext`, which holds each generated top-level mutation field's `transaction.atomic()` open **through GraphQL response completion**: a payload that cannot be serialized rolls the write back instead of committing behind a `data: null` response. Any error under the field does: one in a nullable payload field nulls that field alone, so the payload still shows the object with the values it was written with, and an empty `errors`, although nothing was stored. A client reads a top-level error whose `path` starts at the mutation's field as a failed write. Under async execution each window runs on a private thread and database connection nothing outside it can reach, except under a sync caller blocked in `async_to_sync`, where the window runs on that caller's thread and nests in whatever transaction the caller holds, as sync execution does. A private window opens its connection as it starts and closes it as it ends, whatever `CONN_MAX_AGE` says. On PostgreSQL, Django's `pool` option, which needs `CONN_MAX_AGE` at `0`, lets it take an open connection instead; set `CONN_HEALTH_CHECKS` to `True` with it, so that the pool checks a connection before handing it out. A window whose connection was closed inside it (Channels' `database_sync_to_async` in a payload resolver does that) fails with an error instead of reporting a write that was never stored. An error the transaction raises as it ends is a top-level error at the mutation's field, never an entry in the payload's `errors`. A constraint the database checks only at commit (a foreign key, which Django creates deferred on PostgreSQL and SQLite, that `on_delete=DO_NOTHING` leaves dangling; a deferrable `UniqueConstraint`) fails there with nothing written. A `transaction.on_commit(...)` callback runs after the commit, so one that raises leaves the row stored although the client reads an error; `robust=True` makes Django log the error and run the remaining callbacks, and the mutation answers its payload. Inside an enclosing transaction (`ATOMIC_REQUESTS`, a caller's `atomic()`) both wait for that one to commit, after the field has answered, and fail the request instead. Under plain `strawberry.Schema` the write pipeline refuses to run, failing with a `ConfigurationError` before any database work. Serial top-level mutation fields each get an independent transaction; generated payloads are non-null, so a failing field nulls the whole `data` object, including earlier fields whose transactions already committed, and a client that must see each outcome sends one generated mutation per operation. query-only schemas are unaffected, and your own execution context subclasses `DjangoMutationExecutionContext` and arrives as `execution_context_class=`.

`DjangoSchema` also names the declarations behind a generated type-name clash. Two generated input types of different fields under one GraphQL name (a `FilterSet` and an `OrderSet` both named `Foo`, or a model input and a form or serializer input deriving one name) cannot share a schema; Strawberry refuses the pair with `DuplicatedTypeName`, which `DjangoSchema` restates as a `ConfigurationError` naming both declarations. A clash reached from one `FilterSet` raises at `finalize_django_types()` under either schema class.

### Production error policy

`DjangoSchema` also resolves a production error policy once at construction and installs the extension that applies it. Under `settings.DEBUG = False`, the policy replaces each unexpected error in a result with `"message": "An unexpected error occurred."` and an identifier under `extensions.correlationId`. The `django_strawberry_framework` logger records the original exception and traceback at `ERROR` with that identifier. If an exception escapes a stream after its first frame, the stream ends without a further error entry. Deliberate client-facing errors keep their contract, and the rule that decides is structural rather than an allowlist of codes:

| Error shape | Reaches the client as |
|---|---|
| parse / syntax / validation error (no originating exception) | unchanged |
| a framework-raised `GraphQLError` (`GLOBALID_INVALID`, `FILTER_INVALID`, `RESOURCE_LIMIT_EXCEEDED`, `PAGINATION_INVALID` for a connection pagination rejection ([`PaginationArgumentError`][glossary-paginationargumenterror]: a malformed offset `after` / `before`, a negative or over-cap `first` / `last`, the `first` + `last` guard), the argument rejections, the `Not authorized to ...` denial) | unchanged, with its `extensions.code` where it has one |
| a `GraphQLError` you raise yourself | unchanged, unless it carries another error as its `original_error`, when it may be masked (below); `extensions.code` is present only if you supplied it |
| a custom scalar whose `parse_value` raises `GraphQLError` | unchanged, whether the value came as a literal or a variable, unless it carries a plain exception as `original_error` (below) |
| any other exception from a resolver, a hook or a scalar's `parse_value` reported in a result | the policy message + a fresh `correlationId`, but for a variable default first refused during execution (below) |
| graphql-core's own refusal of a resolved value: a stored choice the enum does not declare, an integer past 32 bits, text for a number, a row of another type, also where your scalar or a field's resolver called graphql-core for it, or that resolver raised again the refused variable of an operation it ran | the policy message + a fresh `correlationId`; the value is in the server log alone. Two marks identify it (below) |

A `GraphQLError` that a scalar, a hook or a subscription's source raises with a plain exception as its `original_error` may be masked; raise it `from` that exception to keep the message. When a variable's default is first refused during execution, because the document was not validated for this request or your scalar accepted the value at validation and refuses it afterwards, graphql-core's message quotes the scalar's exception and its error keeps no reference to it, so the policy leaves that message as it is. A scalar that raises a `GraphQLError` there chooses the text that is quoted. Two marks identify graphql-core's own refusal: the field it failed and the graphql-core code that raised it. When either is missing, the policy leaves its message too. The first is missing when a subscription's source or a hook raises the refusal outside a field. The second is missing when you raise again the error of an operation you ran, and that operation refused the shape of a value (an input object with a missing or unknown field, for example), refused an argument during execution and quoted no scalar's plain exception in it, or quoted such an exception in any other refusal. Raise a `GraphQLError` of your own in those places. One that has a refused variable's error as its `original_error` and copies that error's `nodes` is read as that error; leave `nodes` out to keep your message.

A validation envelope (`FieldError` rows on a mutation payload) is `data`, not an error, and is untouched. Under `settings.DEBUG` the policy is a pass-through. Configure it with `DjangoSchema(error_policy=...)` or the `DJANGO_STRAWBERRY_FRAMEWORK["ERROR_POLICY"]` setting (the constructor argument wins), and opt out explicitly:

```python
from django_strawberry_framework import DjangoSchema, strawberry_config

schema = DjangoSchema(
    query=Query,
    config=strawberry_config(),
    error_policy={
        "message": "Something went wrong. Quote the correlation id when you report it.",
        "correlation_extension_key": "traceId",
    },
)

# Opt-out, for a consumer who owns their own masking:
schema = DjangoSchema(query=Query, config=strawberry_config(), error_policy={"enabled": False})
```

The extension runs **first** in every operation's chain. Strawberry unwinds teardowns in reverse order, so your extensions can read `GraphQLError.original_error` before masking. On `execute` and `execute_sync`, Strawberry can turn a hook failure into a result after teardown. `DjangoSchema` applies the policy again at final return, leaving already masked errors alone. An extension factory or class that raises a plain exception when an operation calls it is masked too.

**Streams.** On WebSocket, `multipart-subscription` and `graphql-sse` transports, Strawberry calls `on_stream_result` for each frame it yields. The extension masks that frame in place before your frame hooks run. Each masked error has its own correlation ID. Strawberry's own refusal of a streamed request, such as an unknown operation name, arrives masked too. Its `strawberry.execution` logger records each error before masking, with any client input the message quotes, so filter that log where such input is sensitive.

When masking is active and an ordinary exception escapes the stream before the first frame, `DjangoSchema` creates one masked error frame. This frame skips the frame hooks. An escaping `GraphQLError`, a failure after the first frame or an exception escaping with masking disabled ends the stream without an additional error entry. A plain `strawberry.Schema` with the exported extension lacks the final-return and first-frame handling that `DjangoSchema` provides.

A resolver error raised after the operation's result was built, during extension result
collection or an awaiting HTTP result hook, is absent from the published list.
`DjangoSchema` also masks at final return to cover hook-failure results. Masking keeps the
order of the errors, and leaves deliberate and already masked ones as they are; debug and
disabled policies remain pass-through. The standalone extension's documented
hook-failure limitation still applies.

The schema owns both, and `extensions=` carries your own extensions. `DjangoSchema` builds one error-policy extension and one resource-policy extension per operation from the configuration it was constructed with, so every request is bounded and masked whatever the extension list says. Configure them with `DjangoSchema(resource_policy=..., error_policy=...)`; passing `DjangoResourcePolicyExtension(policy=...)` as an entry still works and is read as that same declaration, with the entry folded into the schema rather than kept. Declaring the policy twice raises `ConfigurationError` at construction; a subclass of either extension, or a factory returning one, is an ordinary entry and configures nothing. A `config=` with Strawberry's `enable_experimental_incremental_execution` set is refused at construction the same way: masking, the resource bounds and a generated mutation's transaction each hold for one response per operation, and a `@defer` / `@stream` payload is delivered outside it.

## Reading data

### `DjangoListField` — a plain list

The smallest root field: a non-Relay `list[T]` with no Relay envelope, edges, or page info.

```python
from django_strawberry_framework import DjangoListField


@strawberry.type
class Query:
    all_branches: list[BranchType] = DjangoListField(BranchType)
    some_branches: list[BranchType] = DjangoListField(BranchType, max_rows=50)
```

Outer nullability comes from your annotation: `list[T]` renders `[T!]!`, `list[T] | None` renders `[T!]`. The default resolver pulls `model._default_manager.all()` and applies the type's `get_queryset` in sync and async contexts; your own `resolver=` overrides the body, and a `Manager` or `QuerySet` return still goes through `get_queryset`.

Every list field publishes nullable optional `offset` and `limit` arguments (`Int`), with
wire names governed by the schema's active naming converter (defaulting to camelCase `offset`
and `limit`), as are the generated filter, order and mutation input fields. When the target type declares `Meta.orderset_class`, a typed `orderBy` argument
is conditionally published alongside them. The resolver executes a single pipeline: type
visibility (`get_queryset`) runs first, user ordering (`OrderSet`) applies second, and a
single row-bounding window (`offset:offset + limit`) slices the result last.

Both coordinates are bounded by the request's
[execution resource policy][glossary-execution-resource-policy]: client `limit` is capped by
`max_list_rows` (or a trusted field `max_rows`), and client `offset` cannot exceed
`max_list_rows`. These bounds represent accepted-coordinate ceilings on returned rows and
skips, not database row-scan budgets. A published `offset` is a runtime precondition rather
than a pagination claim: `offset > 0` requires a materially active order from `orderBy` or a
still-effective model `Meta.ordering`, raising [`ListArgumentError`][glossary-listargumenterror]
with `reason: "order_required"` when neither is present. An order a resolver or
`get_queryset` hook applied is not an order source. The order Django will compile must also
draw none of its terms at random: `"?"` or `Random()`, alone or mixed with other terms, behind
an annotation alias, inside a composition or condition, or reached through a relation's
`Meta.ordering`, is refused exactly as an absent order is. Nothing else about the order is
judged; an order Django itself cannot compile fails with Django's own error, as it does at
`offset: 0`.

The contract is strictly **ordered offset**, not stable or repeatable pagination. Flat lists
inject no primary-key tiebreaker and no `DISTINCT`; consumers wanting deterministic
pagination across pages with duplicate values must append a unique final term to the ordering
themselves. Under async execution the field's queryset, and any lazy `QuerySet` a plain
resolver hands a list field, completes off the event loop through graphql-core's
[async queryset completion][glossary-async-queryset-completion] without
requiring `DJANGO_ALLOW_ASYNC_UNSAFE`. See
[`GLOSSARY.md#djangolistfield`][glossary-djangolistfield].

Which of those two paths a field takes is decided by the entry point you called, not by
whether an event loop happens to be running: on a `DjangoSchema`, `execute_sync` is the
synchronous executor and `execute` / `stream` / `subscribe` are the asynchronous one. That
matters where the two disagree - calling `info.schema.execute_sync(...)` on the event-loop
thread of an awaited operation, for instance - and there a field raises `SyncMisuseError` naming
its two recourses rather than handing the synchronous executor a value it cannot complete. A plain
`strawberry.Schema` does not build the package's runner and records no mode of its own: its
fields read the mode an enclosing `DjangoSchema` operation bound, where their context
inherits one, and otherwise fall back to the ambient event loop, and either answer can differ
from the executor running that schema's operation. Use `DjangoSchema` wherever the entry
point must decide.

### `DjangoConnectionField` — Relay connections

Over a Relay-Node-shaped type, one line gives you `edges` / `node` / `pageInfo` cursor pagination, plus `filter:` and `orderBy:` arguments derived from the type's `Meta.filterset_class` / `Meta.orderset_class`:

```python
from django_strawberry_framework import DjangoConnection, DjangoConnectionField


@strawberry.type
class Query:
    all_categories: DjangoConnection[CategoryNode] = DjangoConnectionField(CategoryNode)
```

No hand-written list resolver, no parallel argument declarations. `totalCount` is opt-in per type with `Meta.connection = {"total_count": True}`, counted on the post-filter, pre-slice queryset and gated on selection. The pipeline is `get_queryset` visibility, `filter`, `orderBy`, a deterministic pk tiebreaker, the optimizer plan, then the cursor slice; keyset cursors come from `Meta.cursor_field`. Rows a `get_queryset` join repeats are paged and counted as they are, except that `totalCount` leaves out the copies an order of the hook's own across a to-many relation makes (`order_by("loans")`; order by an aggregate or a subquery there); a keyset cursor cannot point between two copies of one row, so keyset pages serve every distinct row and can skip copies. Use `distinct()` or `pk__in` in the hook to return each row once. As on the list field, the entry point you called picks the path for every connection whose `resolver=` is not `async def`: under `execute_sync` the pipeline runs synchronously, and under `await schema.execute` (the async view) every such connection, the default one, a plain `def` `resolver=` and each `<field>Connection` sibling included, runs it asynchronously, so the filter and order sets validate their input and run their permission checks off the event loop, and a root connection awaits an `async def get_queryset`. An `async def` `resolver=` always runs the asynchronous pipeline and needs `await schema.execute`. See [`GLOSSARY.md#djangoconnectionfield`][glossary-djangoconnectionfield].

Generated many-side relations on a Relay-Node type whose target is also Relay-Node-shaped render by default as a `<field>Connection` alone; `Meta.relation_shapes = {"<field>": "list" | "connection" | "both"}` selects per relation, and an opted-in raw list is row-bounded by the resource policy.

### Node refetch

```python
from django_strawberry_framework import DjangoNodeField, DjangoNodesField


@strawberry.type
class Query:
    node: relay.Node | None = DjangoNodeField()
    nodes: list[relay.Node | None] = DjangoNodesField()
    genre: GenreType | None = DjangoNodeField(GenreType)  # typed form
```

The `id:` argument is a raw `ID!` decoded server-side, so the client's claim about which type an id belongs to is never trusted. Resolution honors the `get_queryset` of the type the id decodes to: a model-label id runs the model's primary type's hook, a type-name id the hook of the type it names (a `type`-strategy secondary's own, not its primary's). Hidden, missing, and uncoercible-pk ids return `null` with no existence leak, while a malformed id raises a `GraphQLError` with `extensions={"code": "GLOBALID_INVALID"}`, as does a well-formed id naming a Relay type the executing schema does not publish (a registered type no root, relation or `types=` entry reaches, or an id another schema over the same registry emitted) or a type the field's annotation cannot return (a bare field annotated with a union or a narrower interface refetches only the types it holds), refused before any query whether or not the row is visible; any of them anywhere in a `nodes` list fails the whole field. `DjangoSchema` refuses at construction a typed field whose annotation cannot return its target (`genre: AuthorType | None = DjangoNodeField(GenreType)`). `nodes` is per-type batched and order-preserving, with duplicate ids and `null` holes supported. An id names its row by the id column's value, not its spelling (`07` is pk `7`, a datetime in any UTC offset is the stored instant), and by that value alone: equality a database collation adds is no part of it, so under a case-insensitive collation (SQLite `NOCASE`, a MySQL case-insensitive (`_ci`) collation, a PostgreSQL nondeterministic collation) an id matching the stored key only through the collation (`ABC` for `abc`) is `null` from `node` / `nodes` and names no row as an update / delete `id` or a relation id (the `not_found` or relation `invalid` error an id no row holds gets), where Django's `filter(pk=...)` finds the row; a `GlobalID` filter compares in the database instead (Filtering with `FilterSet` below). Under `USE_TZ` a naive datetime id on a `DateTimeField` key is read in the default time zone, as Django's own lookup reads it, a date-only spelling as its midnight. On SQLite a `DecimalField` key past 15 significant digits is not reliably addressable: SQLite stores a non-integral value, or an integral one beyond the 64-bit range, as a float, Django reads a decimal back through a float's 15 significant digits (an integral one too before Django 6.1), and a column with decimal places binds even an integral key in a spelling SQLite compares as a float, so neither the written value nor the id emitted for the row need name it through `node` / `nodes`, an update / delete `id` or a relation id; key such a model by a value the column holds exactly (an integer or text key, or a PostgreSQL or MySQL decimal). For tests, `django_strawberry_framework.testing.relay` exports `global_id_for(type_cls, id, *, schema=None)` and `decode_global_id(gid, *, schema=None)`; pass `schema=` for a `type`-strategy ID under a converter that renames object types (without it both use the default converter's spelling). See [`GLOSSARY.md#djangonodefield`][glossary-djangonodefield].

### Filtering with `FilterSet`

Declare filters the `django-filter` way:

```python
from graphql import GraphQLError

from django_strawberry_framework.filters import FilterSet, RelatedFilter


class CategoryFilter(FilterSet):
    class Meta:
        model = models.Category
        fields = {
            "id": "__all__",
            "name": "__all__",
            "items__name": ["icontains"],
        }

    def check_name_permission(self, request):
        """Only staff may filter by Category.name."""
        user = getattr(request, "user", None)
        if not user or not user.is_staff:
            raise GraphQLError("You must be a staff user to filter by Category name.")


class ItemFilter(FilterSet):
    category = RelatedFilter(CategoryFilter, field_name="category")
    entries = RelatedFilter("EntryFilter", field_name="entries")

    class Meta:
        model = models.Item
        fields = {"id": "__all__", "name": "__all__", "category__name": "__all__"}

    def check_category_permission(self, request):
        """Return form: True (or None) allows, anything else denies."""
        user = getattr(request, "user", None)
        return bool(user and user.is_authenticated)
```

Name the class on the wrapping type's `Meta.filterset_class` (shown with `orderset_class` below) and every `DjangoConnectionField` over it grows a `filter:` argument. A set named there declares a `Meta.model` that is the type's model or a model it derives from (`Meta.fields = []` publishes only its declared filters); one without `Meta.model` is refused at `finalize_django_types()`; a `FilterSet` without `Meta.model` is a base for such subclasses or a raw django-filter set. `Meta.fields` takes the dict form or the `"__all__"` shorthand (the field's concrete lookups; transforms are left out, and so are the `django.contrib.postgres` lookups Django registers onto core fields, such as `contained_by` on numeric and temporal fields and `search` / `trigram_similar` on text fields, so the published inputs do not depend on whether a PostgreSQL driver is installed; declare `search` or a trigram lookup by name to opt in; so is any lookup class that is not Django's own, one a project or a third-party app registers or a subclass of a Django lookup, on every set). Django's text-pattern lookups (`iexact`, `contains` / `icontains`, `startswith` / `istartswith`, `endswith` / `iendswith`, `regex` / `iregex`) come with `"__all__"` only on a text column, one whose django-filter default is `CharFilter` (`CharField` and its subclasses, `TextField`, `GenericIPAddressField`, `FilePathField`); a date, time, number, Boolean or UUID column gets `exact`, `in`, `isNull` and its comparisons. Generated filter, order and mutation input fields are named by the schema's naming config like output fields: `iContains` / `createdDate` by default, `i_contains` / `created_date` under `auto_camel_case=False`, a custom `NameConverter`'s spelling otherwise. `in`, `and`, `or` and `not` are Python keywords, so each carries an explicit `name=` and keeps that spelling whether or not `auto_camel_case` is on; a converter that overrides `get_graphql_name` respells them as it respells any explicit name (`IN`, `OR` under one that upper-cases every name), and the filter reads the respelled keys. Two generated fields the converter names alike (`field_2` beside `field2` by default) are refused when the `DjangoSchema` is built, naming the set or mutation, the two members they are generated from and how to remove a member of the pair. Narrow a listed member out with `Meta.fields` / `Meta.exclude` or rename or remove a declaration. `Meta.exclude` refuses declared names. If a declaration replaces a generated member, remove both sources. Reserved logic keys stay fixed, so change the other member or have the name converter distinguish the two. A model mutation can rename a field through `Meta.input_class`. With the default converter, `auto_camel_case=False` also keeps `field_2` and `field2` distinct. A plain `strawberry.Schema` runs no such check: it publishes one of the two fields and silently drops the other. The text-column rule for pattern lookups applies where the package's default filter serves the column: a column whose filter you supply through `Meta.filter_overrides` (or a `FILTER_DEFAULTS` of your own), a `JSONField` or `FileField` made filterable that way included, keeps every lookup, since your filter class decides what it accepts. Building the schema still refuses a lookup a served set's input cannot type: over an `ArrayField` a list filter (`ArrayFilter`, `ListFilter`) types only `exact`, `contains`, `contained_by` and `overlap`, and a `BooleanFilter` the null test, so a served set's per-field `"__all__"` under `Meta.filter_overrides = {ArrayField: {"filter_class": ArrayFilter}}` is refused naming the first lookup it cannot type (`iexact`); list the lookups you want (`{"tags": ["exact", "contains", "contained_by", "overlap", "isnull"]}`, the null test generated as a `BooleanFilter`). A declared filter (or a `Meta.filter_overrides` selection) applied to its column with no transform is published as that column; when its own form and lookup answer no value of the column (a `TimeFilter` on a `DateTimeField`, a `UUIDFilter` on an integer column, a `BooleanFilter` on a date, `class DateRangesInFilter(BaseInFilter, DateRangeFilter)` on a text or date column, a CSV `ChoiceFilter` whose `choices` keys spell no date of a `DateField`), building the schema raises `ConfigurationError` naming the filter, the column, its form field and the lookup. A lookup the generated set leaves out is not a filter, so django-filter form data naming it (a DRF `DjangoFilterBackend` query string such as `price__contains=`) is ignored as any unknown key is. Listed by name on such a column, a pattern lookup is a `String` input the backend matches against its own text rendering of the column, as Django's ORM matches it, so the answer follows the backend (SQLite stores a UTC datetime as `2021-06-15 09:30:00`, PostgreSQL renders a `timestamptz` as `2021-06-15 09:30:00+00`); ask a calendar question with `range` or a comparison instead. On a Relay node's filter set the `id` key is a `GlobalID` taking `exact`, `in` and `isNull` (`gt` or `range` on it is refused at `finalize_django_types()`, and so is `exact` or `in` on a type whose GlobalID strategy is `callable` or `custom`; a filter you declare on the column, `NumberFilter(field_name="id", lookup_expr="gt")` over an integer key, compares the raw key instead), on a multi-table child's inherited `id` too: it takes the child's own `id`, while a filter on the parent link (`"place_ptr"`, which `pk` also names there) takes the parent's; a dotted key ending on the same column (`"archive_genres__books__id"` on a book set) filters the row it reaches by its plain column, with every lookup. A key naming a relation itself (`"category": ["exact", "in"]`) filters by the related row's identity: a `GlobalID` when the target type (the type registered for the model the key's last relation points at) is a Relay node, otherwise the raw primary key typed from its column, as a list for `in` and for a reverse FK or M2M key. A `GlobalID` compares the column the target type's id carries, the primary key unless a `relay.NodeID[...]` annotation names another, on the type's own `id` key and through every relation alike (a `to_field` key included): an id no row carries matches nothing, as `node(id:)` returns `null` for it, and a node id that column cannot hold answers `GLOBALID_INVALID`. The comparison is the database's: under a case-insensitive collation a `GlobalID` filter matches the row an id names only through that collation, where `node(id:)` answers `null`. A `relay.NodeID` over an attribute no column holds (one the type's `get_queryset` annotates) compares only on the rows that hook returns: the type's own `id` key, a `RelatedFilter` hop into its filter set, flat or nested alike (a flat field over such an annotation, a declared filter's included, answers as its nested spelling), and a relation key into that type (`books`; forward or to-many, declared or generated), which compares it over the type's rows the walk reaches, as a leaf ending on the type's primary key (`books__id`) does. Over rows another type's `get_queryset` scopes (a re-entry into a set wired to another type of the model), and for a relation key whose class overrides `filter` (consumer code that runs as declared, across the relation, on rows the hook never touched), it answers `GLOBALID_UNVALIDATABLE`. `isNull` on every relation key, a `ForeignObject` of any link width or a `GenericRelation` included, is a Boolean null test. A whole-set `fields = "__all__"` includes forward FK columns and the primary key but never reverse relations or M2M managers; `Meta.exclude` with no `Meta.fields` is the same sweep, and a name `Meta.exclude` lists, the primary key included, is never a filter key. Each excluded name must be a field of `Meta.model` or a `Meta.fields` entry, and the `Meta` itself may declare only the keys django-filter reads plus `filter_fields`; a typo in either raises `ConfigurationError` when the class is created, and a declared filter, a declared `RelatedFilter` included, is published whatever `Meta.exclude` says, so an exclude naming one raises `ConfigurationError` naming the remedy (remove the declaration, or disable an inherited one with `<name> = None`). A `ModelChoiceFilter` or `ModelMultipleChoiceFilter` you declare yourself keeps its own form validation: it takes the value its form field cleans (the target's primary key, or its `to_field_name` column; `to_field_name="pk"` is the primary key), typed from that column of its `queryset`'s model, or, when `queryset` is a callable (which names its model only once a request arrives), of the model its `field_name` path ends on (the last relation's target, or the set's own model for a path crossing none: `field_name="branch__name", to_field_name="name"` reads `Branch.name`), as a list for the multiple form. A `to_field_name` naming no column of that model, or a callable `queryset` whose `field_name` is no path of fields on the set's model, is a `ConfigurationError` when the schema is built. Its `queryset` still decides which values are valid, so scope it to what the viewer may see when a hidden row must not be told apart from a missing one. A filter you declare under a name that is also a `Meta.fields` key joins that field's lookups, each lookup still running its own filter; it takes the place of the `exact` filter that key would generate, whatever its own lookup, and declaring it with one of the key's other generated lookups is a loud error at finalization. `RelatedFilter` traverses relations and accepts a class, an absolute import path, or an unqualified name for circular cases; unless `HIDE_FLAT_FILTERS` is set, the target filter set's fields also appear flat on the parent (`shelfHomeBranch` for a `ShelfFilter.home_branch` reached through `shelf`), through a cycle of filter sets a flat path stops at the first filter set it reaches a second time, which contributes its own fields there, and a flat declared model-choice filter validates against its own `queryset` there too. A flat field whose path the package walks (below), a flat copy that does not run inside its filter set or a filter of the set's own over a relation path, runs past the relations it walks as a filter of the last one's target, bound to that target's model as django-filter binds a set's own filters, so one reading its model while it filters (django-filter's `AllValuesMultipleFilter`, a `field` or `filter` of your own calling `get_model_field(self.model, self.field_name)`) answers as its nested spelling, from a filter set you construct yourself too; its form field, which validates the value, is the parent's copy (an `AllValuesMultipleFilter` copy offers the values the parent's rows reach through the relation). `HIDE_FLAT_FILTERS` hides those flat copies, under whatever key a `get_filters()` override holds them, and never a filter the set holds itself: a `Meta.fields` traversal that the target set does not itself publish, such as `"shelf__topic": ["istartswith"]` beside `shelf = RelatedFilter(ShelfFilter)`, stays flat (one it does publish is the expansion's copy, which takes the key). A `get_filters()` classmethod override is the set's filters everywhere: what it returns over `super().get_filters()`, filters added, removed or renamed, is the set's own input and form, its nested branch under a parent, the flat copies a parent publishes and what it contributes around a cycle, and the package runs it when the schema is built, never per request. It may drop a `RelatedFilter` branch; one that adds, renames or replaces a branch is refused when the schema is built, since a branch is read from its class declaration. The flat fields grow with every path through the `RelatedFilter` graph, factorially for a dense cycle, so one filter set's flat filters are capped by `DJANGO_STRAWBERRY_FRAMEWORK["MAX_FLAT_FILTERS"]` (default `10_000`, a non-negative int with no off switch): a set past it fails at finalization with a `ConfigurationError` naming the set, the declaration and the path, and the remedy is to mark the crossing set's declarations `RelatedFilter(..., flat=False)` or raise the limit; the limit counts each set's net key growth, so a copy replacing a key the set already has adds none, and a target behind a `flat=False` declaration still builds, and is capped, on its own. `HIDE_FLAT_FILTERS` takes the flat fields out of the schema but not out of that limit, since a client sending django-filter form data can still name a flat key on an enabled declaration. `RelatedFilter(..., flat=False)` (keyword-only, a `bool`) keeps a declaration's nested branch and drops its flat copies, and the flat and nested shapes differ in meaning (a flat key matches a parent through any one related row, a nested branch through one row meeting all of its conditions), so it removes a capability and clients regenerate their schema. A form-data key only the copy registered is ignored, as django-filter ignores any unknown key; your set's own filters stay, its `Meta.fields` traversals across the relation included, and a key of your own that an enabled copy would take over is your filter again with all of its behavior: its omitted value (a checkbox's `False`), `required` on a form that holds it, `lookup_expr`, `exclude`, its widget, a shown field under `HIDE_FLAT_FILTERS`, and a `method=` that runs on the parent rows with no relation gate or target visibility, as any `method=` of the set's own does. A `get_filters()` override reading a copied key finds it absent once the declaration it came from is disabled. A GraphQL request copies the set's own filters and the flat filters it names, so their number costs startup rather than every request. A flat filter the request does not name is not on its form and applies nothing, whatever its absence would do: a `required` or disabled filter, a checkbox or other widget, an `empty_value`, a `ChoiceFilter` whose `null_value` is the empty value or a `filter` of your own acts only on the form of the set that declares it, at that set's root or inside an active nested branch, or when the request names its flat copy. So a `required` child filter is required wherever its own filter set's form is built, never on a parent request that leaves its flat copy out. A connection over a set with a filter of its own flagged `required` binds that set's form even when `filter:` is omitted, `null` or an unset variable, at a root connection and in a nested `<relation>Connection` alike, so the request answers what `filter: {}` answers: `FILTER_INVALID` where the required field refuses an absent value (a `required` `BooleanFilter`'s `NullBooleanField` does not), and every filter of the set's own that acts on an absent value acts. On a set with no `required` filter of its own, those filters (a checkbox, a disabled field's `initial`, an `empty_value` or `null_value`, a `filter` of your own) act on `filter: {}` but not on an omitted `filter:`, which leaves the form unbound and the rows unfiltered, as django-filter's `FilterView` does with an empty query. The same holds for a set with its own `Meta.form` or its own `filter_queryset` / `qs` / `form` / `get_form_class` / `errors` / `is_valid`: code there reads a flat filter's cleaned value with `.get`, since an unnamed one is absent, and an unnamed flat filter a form of your own still carries is never applied, though that form still validates what it carries whenever it is bound (a `required` field there refuses a request that gives `filter:`, `filter: {}` included), while an omitted, `null` or unset `filter:` binds no form of a set without a `required` filter of its own, so neither that field nor the form's `clean()` runs (declare the requirement as a `required` filter of the set's own to have an omitted `filter:` refused). A filter set you construct yourself, or one a django-filter view or DRF's `DjangoFilterBackend` builds, copies every filter as django-filter does, so its form renders every flat field. A set's first use is its first construction (or the package's first read of it, an `apply_sync` / `apply_async` or `get_filters()` call): a set no type serves, a plain subclass of a served set included (it publishes a table of its own), publishes its filter table then, so its flat keys walk their hops for that very request, and a declaration its publication refuses raises `ConfigurationError` from that construction and every later one until fixed. Add a filter through a declaration or a `get_filters()` override: a `base_filters` entry assigned on the class before its first use is replaced by the published table, as a served set's is when the schema builds. A flat copy of a child filter whose behavior the child filter set owns (a `method=` filter, a filter holding a `filter` you set on the filter instance yourself, or any filter of a child that overrides `__init__`) runs inside that child filter set and keeps the parent rows whose relation reaches a matching child row, whatever its `exclude` when it holds a `filter` of its own, which applies `exclude` itself. Such a filter declared on the parent over a relation path runs over the parent's rows and owns its scoping. A flat field whose path crosses a relation (an expanded field, a `Meta.fields` path such as `"shelf__topic"` or `"items__name"`, or a key naming a relation itself) answers as Django would if every row the target type's `get_queryset` hides, and every row the explicit `queryset=` of a declaration the path crosses excludes, did not exist, whether or not a `RelatedFilter` declares the relation: a relation no `RelatedFilter` declares reads the `get_queryset` of the type registered for its model (a target with no registered type, or whose type keeps the default hook, filters the raw relation), and so does each intermediate model of a `RelatedFilter` whose `field_name` spans several relations. A name past a declared relation, or past an undeclared one whose target type's `get_queryset` scopes it, is a name of the model that relation reaches, an annotation that hook adds included, and never the filtered queryset's own annotation of the same name (`parent__twice` reads the parent rows' `twice` even where the rows filtered annotate a `twice` of their own); an undeclared leaf over a hop whose target type keeps the default `get_queryset` is handed to Django, which reads the outer annotation of that name (`Query.names_to_path`'s fallback). A path starting at a `FilteredRelation` alias the filtered queryset holds (`vshelf__code` over `.alias(vshelf=FilteredRelation("shelf", condition=...))`, added by a type's `get_queryset`, the queryset you hand the set or your `filter_queryset`) answers the same way over the relations the alias joins, its condition included (an `F()` reading a column or an annotation of the queryset alike, except an annotation reading a table alias a filter over the alias joins again (such as a relation the alias crosses before its last, the alias it starts at, a join Django numbers), which Django would rebind to that join, unless every step there is a forward key, which reaches the same row: that alias is refused with `ConfigurationError`, as is one whose `relation_name` names no relation, which Django accepts): the row the alias joins is one its target type shows, and so is each row an alias over several relations (`FilteredRelation("shelf__branch")`, or one starting at another alias) passes through, so `vshelf__isnull` reads a book whose joined shelf is hidden as having none. A `GlobalIDFilter` or `GlobalIDMultipleChoiceFilter` whose `field_name` starts at the alias (`vshelf`, `vshelf__id`) decodes against the type registered for the relation the alias joins and decodes, validates and refuses as the same filter over that relation does, over the rows Django's join of the alias reads (its condition applied): an id of another type is a type mismatch, an encode-only or non-Relay target `GLOBALID_UNVALIDATABLE`, a node id the target's key cannot hold `GLOBALID_INVALID`; the schema build cannot see an alias, so an encode-only target through one is refused on each request rather than when the schema builds. An alias your `filter_queryset` adds exists only once the set filters, after `apply_async` has awaited every hook it can see: a target type whose `get_queryset` is async-only raises `SyncMisuseError` there, so add the alias to the queryset you pass or to a type's `get_queryset`. A `queryset=` bounds only the paths that cross its declaration: a dotted key on another set reaching the same relation (`branch__shelves__topic` on a shelf set that declares no `branch`) answers over the rows the target types show, outside that `queryset=` too, so hide rows every route must not reach in `get_queryset`. `shelfTopic` never matches a book through a shelf the viewer cannot see, a key naming a hidden row matches nothing (a `RelatedFilter` head in raw form data refuses it, below), its `isNull: true` also matches a parent with no visible related row, a `conjoined=True` multiple-choice filter keeps a parent whose visible related rows meet each value, two values possibly met by different rows (django-filter gives each value a join of its own), and a declared `exclude=True` filter keeps the parents its positive spelling does not (a `conjoined` one, its unconjoined spelling's: django-filter excludes each value in turn). On a non-null forward key named itself (`{"shelf": ["isnull"]}` in `Meta.fields`, as the fakeshop `ShelfLabelFilter` declares it), that is exactly the parents whose key names no row the viewer sees, so over a type whose `get_queryset` does not cascade across the key it singles out the rows whose related row is hidden; cascading is that hook's contract ([Visibility and permissions](#visibility-and-permissions)). A filter subclass overriding `filter` on a relation key the path walks (a to-many key, or a forward key two or more relations away) runs once as declared, with its own `field_name`, the value its form cleaned and the parent's rows, and keeps only the parents that also reach a visible related row (on a forward key the one its path reads, whatever its value; on a to-many key one its value names: its value names the rows it keeps), and `exclude=True` negates, which the package applies at the parent, handing it `exclude` off (and `conjoined` with it, the negation being the unconjoined filter's); a path its own Python reaches beyond its value is its own scoping, as for a `method=` filter. A value naming no row of the relation's target (an empty or absent choice, instances or a key of another model, a value the key's own comparison skips or refuses) runs a to-many key's override as declared over the set's own rows, its `field_name` an alias of its relation (`<relation>_visible`) joined only to the related rows the request may see (a many-to-many through its through rows onto visible targets only; a path starting at a non-null forward key the database enforces joined round its target, so a parent whose related row is hidden is kept, while a `related_name="+"`, bare `ForeignObject`, `db_constraint=False` or multi-table-inheritance-child key keeps Django's inner join; a many-to-many whose through key onto its source Django gives no reverse name of its own (an auto-created self-referential one read forward, symmetrical or not) runs re-bound to the target key over the visible targets instead), so a default it reads (a key, model instances, a queryset), a path it continues past the relation (`__pk__in`, `__code`, `__isnull`) and Django's own refusal answer as unwalked, over visible rows. A `MultipleChoiceFilter` whose `get_filter_predicate` you override runs the same way, except that its predicate decides which rows a value means (a code it translates included), so on a to-many key its value names no row and the predicate it builds on its `field_name` reads only visible related rows. The request's visibility reaches the override only through its `field_name`: a relation its own Python names (`qs.filter(shelves__in=...)`) reads every related row and is its own scoping, as for a `method=` filter. An `isNull` override runs over the visible related rows, as the related rows' own filter. The nested spelling stays existential (`shelf: { topic: { isNull: true } }` needs a visible shelf with no topic), so the two spellings agree on every lookup sent, except `isNull: true`, `exclude=True` and `conjoined=True` (the flat field keeps a parent whose related rows meet the values between them, where the nested branch needs one related row meeting them all); a nested branch also builds its child set's form, where the child's own filters whose absence acts apply as they do at the child's root. Every flat field remains its own predicate, so two flat fields over a reverse FK or M2M may match through different related rows, while one nested branch (under `some` for a to-many relation) needs a single related row matching all of its fields. `check_<field>_permission(self, request)` gates a field and fires only when the input names it. It allows by returning `None` or `True` and denies by raising or by returning anything else: a returned `False`, `0` or other value raises the plain `GraphQLError` `Not authorized to use <field> on <FilterSet>.`, the same top-level error a raising gate produces, so a DRF-style `return user.is_staff` never reads as an allow. A flat field spelled through a relation fires the gates its nested spelling fires. A filter you declare whose `lookup_expr` crosses a relation (`ListFilter(field_name="shelf", lookup_expr="tier__in")`) answers as `field_name="shelf__tier", lookup_expr="in"` does: its elements are typed and cleaned as `tier`, the `shelf` hop is scoped and gated, a to-many crossing included, while its input keeps the key you declared (`tierIn`) and the filter keeps its own `field_name` and `lookup_expr` for your code to read; a GlobalID filter crossing a relation (`GlobalIDFilter(field_name="shelf", lookup_expr="branch")`) validates the crossed relation's type; a `method=` filter reads its pair as declared. A `ListFilter`, `ArrayFilter` or `RangeFilter` declared over a path only the queryset handed to the set resolves (an annotation a resolver or a target type's `get_queryset` adds, a `FilteredRelation` alias and the columns past it) cleans each member and bound as that queryset compares it, under the package's `FilterSet` and a plain django-filter one alike, where its `field_name` names the path (a `lookup_expr` naming it, `field_name="shelf", lookup_expr="held__in"` over `annotate(shelf__held=...)`, is refused when the package's set publishes and gets no cleaner under a plain django-filter parent): as the annotation's output field, the column past the alias or the alias's target key, so a value it cannot hold is a form error (`FILTER_INVALID` over GraphQL), an integer member naming no row drops and an integer `range` bound past the column widens or empties the match as the column's does; its input stays `String`, since no queryset exists when the schema is built, a set handed no queryset leaves the path to Django, and a `method=` filter receives each value as sent. Under the package's `FilterSet` the same holds for an annotation or alias the set's own `filter_queryset` override adds before it calls `super()`, and for a column past a `FilteredRelation` alias it adds (not for that alias compared as the relation itself): each such value is cleaned and bind-asked over the queryset the override passes on, when the set's `qs` is built (`FILTER_INVALID` over GraphQL); the set's `is_valid()` and `errors` build `qs` to report the refusal (DRF's `DjangoFilterBackend` answers its 400 and a strict `FilterView` no row), a bare `.qs` read first applies the leaves that cleaned and reports the refusal in `errors` afterwards, and the form's own `form.is_valid()`, asked directly, sees it only once `qs` is built; under `is_valid()` / `errors` a form a field's own cleaning already refuses is not handed to `filter_queryset`, so that error answers alone, while a bare `.qs` read first still filters it and reports the late refusal beside it. A consumer override of the set's `is_valid()` or `errors` calls `super()` to keep that refusal. A class-level `filter` override on a crossing `lookup_expr` follows the two override rules above for the path walked: into a related column it runs over the crossed hop's visible rows with the walked `field_name` / `lookup_expr` (`field_name="tier", lookup_expr="in"`), as it does under `field_name="shelf__tier"`, and ending on a relation key (`field_name="shelf", lookup_expr="branch"`) it runs once as declared, with its own declared pair, except that a to-many key's value naming no row runs it on a copy whose `field_name` is the relation's alias and whose `lookup_expr` is the lookup the walked path applies where it ends (`exact` for `field_name="shelves", lookup_expr="books"`); either way the filter object keeps its declared pair. Logical `and` / `or` / `not` operators come with the generated input, and an orphan sidecar is a loud error at finalization. A value a filter's form field rejects answers `Invalid filter input` with `extensions.code` `FILTER_INVALID` and the form's errors by field, each keyed by the field's path from the filter root (`shelf__branch__name` nested or flat, `shelves__some__code` under a to-many branch's operator, `or_0__title` inside the first `or` arm), and so does text the package refuses to store (a lone surrogate or an embedded NUL, sent as a `\ud800` or `\u0000` escape in the variables), with the message and code the write envelope uses for it, on every backend and for every filter; a GlobalID filter answers such text with `GLOBALID_INVALID` unless a `filter` of its own (a `method=` included) replaces its decode. A datetime a split date / time widget (a nested `SplitDateTimeWidget` in a range field) cannot convert to the current time zone's wall clock, one whose date there leaves years 1..9999, is that field's `FILTER_INVALID` refusal too (`invalid`, `"Enter a value the current time zone can represent."`). A temporal, duration or decimal value the form accepts but the database the query runs on cannot bind answers `FILTER_INVALID` too, keyed to its field with `Enter a value the database can represent.` and code `invalid` (a value your form's `clean` supplies for a field its `__init__` removed is keyed to `__all__`, as Django keys an error a form `clean` raises, and leaves `cleaned_data`): on SQLite, MySQL and Oracle an aware time, an aware datetime outside years 1..9999 once projected onto the connection's time zone (a naive one made aware under a non-UTC `TIME_ZONE` included) and any aware datetime when `USE_TZ` is false, and on every backend a `year` / `iso_year` comparison (`exact`, `gt`, `gte`, `lt`, `lte`) whose first or last instant leaves years 1..9999 (`iso_year` 9999 included; on SQLite, MySQL and Oracle a datetime column's bounds projected onto the connection's time zone, a date column's bounds being dates that are never projected), an integer transform's member or bound (`year`, `iso_year`, an `ArrayField`'s `len`, a transform you register with an `IntegerField` output, whatever its column) outside the integer range the database stores for it (64 bits on SQLite, 32 on PostgreSQL), an integer an `ArrayField` of integers binds (an element of `contains`, `exact`, `overlap`, `gt`, an index or a slice) outside the range the database stores for its element column, and, where a duration binds as its microsecond count (SQLite, MySQL), a duration whose microsecond count lies past 64 bits either way (2**63 microseconds is 106751991 days 04:00:54.775808). On PostgreSQL it is also an aware datetime or time whose UTC offset the server refuses: 16:00 or more either way, or an offset carrying a fraction of a second, when parameters are bound as text (psycopg 2, or psycopg 3 unless the connection binds on the server: `OPTIONS["server_side_binding"]`, or an `OPTIONS["cursor_factory"]` that is not a `ClientCursor`); under server-side binding a datetime of any offset filters, while a time whose offset is 16:00 or more is still refused. An `ArrayField` of datetimes or times is held element by element: an element its lookup binds alone (`contains`, `exact`, an index or slice) follows the connection's binding mode, and one in a list it binds whole (`gt`, `in`) is bound as text in either mode, where psycopg also refuses a naive time ahead of an aware one. On PostgreSQL a decimal is held to `numeric`'s format whatever the column's `max_digits`: a spelling needing more than 131072 digits before the point or 16383 after (`-1e1000000`, `1e-16384`) is refused, in a list or range and an `ArrayField` of decimals too. On SQLite a decimal filter value the form accepts is compared as a double, not refused for its spelling: a non-zero value below the smallest double (`1e-1000000`) compares as zero, so `exact` matches a stored `0` and `lt` leaves it out, and values differing only past a double's 15 to 17 significant digits can compare equal. A filter over an annotation your queryset adds is held to the annotation's `output_field`; a `method=` filter's value is yours to check. A declared filter whose `field_class` is `forms.JSONField` publishes `JSON` when it is a `method=` filter or compares a column holding JSON as given (its CSV `in` publishes `[JSON!]`), and is bound the field's `prepare_value` of the value sent (of each member, for the CSV filter), the JSON text an HTML form posts: a JSON string reaches it as that string, Django's `JSONString`, which its lookup or your `method=` compares as its text, never refused or read as the value its text spells. Typed `String` (over a text column), it is sent the posted text itself. django-filter skips its empty values (`""`, `{}`, `[]`) as it does for any filter. A filter you declare whose `field_name` and `lookup_expr` Django resolves on no queryset (`NumberFilter(field_name="price__gt")`, a `lookup_expr` no field registers, `icontains` on any relation, a foreign key, a reverse relation or a many-to-many alike) is refused with `ConfigurationError` when its set publishes, at schema build for a set a type serves and at its first use for one no type serves, naming the part Django refuses and, for a relation, the column to name past it instead, where it names one (`items__id` with `icontains`); a `method=` filter or your own `filter` over the same path, and a `field_name` starting with an annotation or naming a name past a relation the related model lacks, are left to the request (a name past a `GenericForeignKey` too: annotate it on the queryset the set filters, `content_object__name`, or the request answers a `ConfigurationError` naming the key; a `MultipleChoiceFilter` whose `get_filter_predicate` you override, a `GlobalIDMultipleChoiceFilter`'s off its `in` lookup included, builds its own predicate, so its path is not judged when its set publishes or applies, though served on the key itself its input still finds no scalar). A `lookup_expr`, or a `field_name` name past a column, that only an annotation of the whole argument holds is refused all the same (`CharFilter(field_name="tag", lookup_expr="bogus")` over `annotate(tag__bogus=...)`): name the annotation in `field_name`. A `ListFilter` or `ArrayFilter` publishes a list and applies it through its lookup, so one whose lookup compares a single value (`ListFilter(field_name="email")` under django-filter's default `exact`, `gte`, `icontains`, `isnull`, `year`, an `ArrayField`'s `len`) is refused the same way and at the same times, naming the Django lookup it applies: declare `in`, `range` or a transform ending in either (`year__in`), or read the list in `method=`; `has_keys` / `has_any_keys`, a `JSONField`'s, `RangeField`'s or `CompositePrimaryKey`'s own comparisons and an `ArrayField` column's whole-array lookups take the list too, and a column whose field class is your own or a third party's is not judged. A `range` list takes exactly two bounds: one or three is `FILTER_INVALID` with django-filter's `invalid_values` (`Range query expects two values.`), and `[]` matches no row. A `ModelChoiceFilter` or `ModelMultipleChoiceFilter` with no queryset (none passed, or a `Meta.filter_overrides` entry with no `extra` returning one) has no rows for its form field to look a value up in, so every request building the set's form would fail: it is refused the same way and at the same times, naming the set, the filter and its `field_name`. Pass `queryset=` (a model queryset, or a callable taking the request), override the filter's `get_queryset(request)`, or give the override an `extra` returning `{"queryset": ...}`; a filter overriding `get_queryset` or `field`, a form field class whose own `__init__` supplies the queryset, and a set overriding `__init__`, `get_form_class` or `form` are trusted to supply it per request. A filter you declare whose `field_name` ends on a relation (`CharFilter(field_name="branch")`, a `ListFilter` over a reverse relation or a many-to-many, a `method=` filter on one alike), other than a null test on a relation Django joins (`BooleanFilter(field_name="branch", lookup_expr="isnull")`, a `Boolean` input), is refused when the schema is built, since a relation's value is a related row's key: list the relation in `Meta.fields` (a filter typed by that key), declare a `ModelChoiceFilter` / `ModelMultipleChoiceFilter`, name the related column past it (`branch__id`), or filter the related row's own fields through a `RelatedFilter`; a `GenericForeignKey` is filtered through the `GenericRelation` reversing it or its content type and object id columns, a `CompositePrimaryKey` by its columns, and a column whose class no `SCALAR_MAP` entry covers takes an entry for that class.

Text matching is the database's: the package adds no case rule to Django's lookups, so one filter can answer differently in development and production. On SQLite `contains`, `startsWith` and `endsWith` ignore ASCII case, and `iContains` and its siblings fold ASCII letters only (`é` does not match `É`). On PostgreSQL the first three are case-sensitive, and the `i` forms fold accented letters as the database's locale does.

A walked leaf run by shipped code answers each parent once, whatever its `distinct`; Django's plain join over the same to-many path repeats a parent per matching related row. It is row-preserving over the queryset it is handed: a row that queryset already repeats stays repeated, its own or an override's `distinct()` or aggregate acting only on the related rows, except that, without `exclude`, a shipped filter comparing a forward key the set's own rows store and a relation key's override that runs as declared, forward or to-many, answer with their own rows (so a `ModelMultipleChoiceFilter` on such a forward key, `distinct=True` by default, collapses repeated parents); collapse repeated rows in the resolver, `get_queryset` or `filter_queryset`.

A package set reads every filter's `field_name` and `lookup_expr` as the text they render, on every path, walked or not: a name spelled as lazy translation text (`gettext_lazy("tag__label")`) or a `SimpleLazyObject` answers what its plain `str` spelling answers, so does a `str` subclass whose `str()` spells something else (a `(str, Enum)` member answers what its value answers), a `method=` receives the text, a class-level `filter` override reads `self.field_name` as text, and the declaration itself keeps the lazy object (stock django-filter refuses a lazily named multiple-choice filter).

A nested branch's shape follows its relation. A to-many one (a reverse foreign key, a many-to-many, a generic relation, or a `field_name` crossing one) takes `some`, `none` and `every`, each holding the target filter set's input; a to-one one takes that input itself and gains a `<relation>IsNull` flag beside it:

```graphql
{
  # Branches with an "A" shelf and no "Z" shelf, whose every shelf holds the general topic.
  allLibraryBranches(
    filter: {
      shelves: {
        some: { code: { exact: "A" } }
        none: { code: { exact: "Z" } }
        every: { topic: { exact: "general" } }
      }
    }
  ) {
    name
  }

  # Shelves standing at no branch the viewer can see.
  allLibraryShelves(filter: { branchIsNull: true }) {
    code
  }
}
```

| Input | Keeps the parents |
| --- | --- |
| `some: P` | with a related row matching `P` |
| `none: P` | with no related row matching `P` |
| `every: P` | with no related row that fails to match `P`, so also those with no related row |
| `some: {}` / `none: {}` | with a related row / with none |
| `every: {}` | all; it is a true test, so `not` of it keeps none |
| `<relation>IsNull: false` / `true` | with the related row / without it |

The operators of one wrapper are ANDed. Only the rows the target type's `get_queryset` shows and the declaration's `queryset=` admits count: a hidden row satisfies no `some` and fails no `every`. A row whose predicate is `NULL` does not match it, so it fails `every`. `every` runs the child filter set's whole form once the input names one of its fields, the defaults of its other filters included. With a checkbox that keeps unflagged rows by default:

```python
class IssueFilter(FilterSet):
    embargoed = BooleanFilter(field_name="embargoed", widget=forms.CheckboxInput)

    class Meta:
        model = models.Issue
        fields = {"title": ["exact"]}
```

`issues: { every: { title: { exact: "A" } } }` keeps the periodicals whose every issue is titled `A` *and* is not embargoed, since an unchecked box means `embargoed = False`; name the box to ask for the other rows. `issues: { every: {} }` names no field and builds no form. `check_issues_permission` fires for every shape of the branch but `null`, an empty wrapper and a flag included.

Five empty-value rules worth knowing, all for the filters the package generates. An explicit empty list on a membership lookup (`in` on any column, a relation key's `in` or many-side `exact`) means "in the empty set" and matches no rows, as Django's own `filter(field__in=[])` does, and `not` of it matches every row; omitting the filter or sending `null` is the no-constraint form, and so is an empty `?field__in=` on a column's `in` sent through `DjangoFilterBackend`. An explicit empty list on a generated `range` is a no-constraint form too, on any column: `range: []` names no bounds, so it keeps every row, and `not` of it keeps every row as well. A logical arm that constrains nothing (`{}`, or only `null` lookups) is the identity, as Django's `Q()` is: `not: {}` matches every row and `or: [{}, real]` is the real arm, never every row. An empty `RelatedFilter` branch applies no constraint, in an arm too: `shelves: {}` and `branch: {}` keep every parent, as `shelves: null` does; ask for a related row with `shelves: { some: {} }` or `branchIsNull: false`, and for none with `shelves: { none: {} }` or `branchIsNull: true`. A filter set that overrides django-filter's `qs` composes every arm as the rows its `qs` returns, so there such an arm is whatever the override returns. Every lookup that publishes a choice column's enum (`exact`, `iExact`, `contains`, `gt` and every other single-value lookup) treats every member as a value: `BLANK` (the `""` a `blank=True` text choice column stores) filters `""`, so `exact: BLANK` and `iExact: BLANK` match only blank rows, and a member whose value is `"null"` matches `"null"`, never `NULL`; a plain string `exact: ""`, and an empty `?field=` sent to the same `FilterSet` through django-filter's `DjangoFilterBackend`, apply no constraint. A filter you declare yourself keeps its class's own empty-value rule instead: the package's `ListFilter` and `GlobalIDMultipleChoiceFilter` read an explicit empty list as the empty set and its `ArrayFilter` hands it to its lookup, while one sent to a declared `ModelMultipleChoiceFilter` applies no constraint, and a `filter` override or a `method=` that answers a value with every row it was given, as a new queryset (`qs.distinct()`, `qs.all()`, `qs.order_by()`) or as `qs` itself, applies none either: a leaf walking a relation keeps every row, a `NULL` key and a hidden related row included, and a logical arm holding only such leaves is the identity. Generated integer `in` filters on an integer column coerce every member through the Django model field and discard failures (a fractional member names no row and is dropped, never truncated to an integer), so an all-invalid list matches no rows rather than widening into an unfiltered query; one through an integer transform (`year__in`, `iso_year__in`, an `ArrayField`'s `len__in`, a transform you register with an `IntegerField` output) compares the transform's output, so a year no row holds matches nothing and an integer transform's member past the database's integer range is refused as invalid input. A generated flat path crossing a reverse FK or M2M is one correlated `EXISTS`: it repeats no parent and keeps a row the queryset it is handed repeats. On a set overriding `__init__` or shadowing `FILTER_DEFAULTS`, or under a `django-filter` release outside the audited range, it runs django-filter's own filter with `distinct=True` instead, which collapses every repeated row. See [`GLOSSARY.md#filterset`][glossary-filterset].

**Joins a hook only selects through.** Filter membership (walked leaves, logical arms, admitted rows) is Django's own `pk__in` / `Exists` over the rows a hook returns, which keeps a queryset's `WHERE` but not an INNER join it carries only for `select_related` or an ordering. Such a join can drop a row only across a non-null `ForeignKey(db_constraint=False)` or bare `ForeignObject` whose key names no row; to exclude those rows from filter matches, say so as a queryset predicate.

The integer comparisons (`exact`, `gt`, `gte`, `lt`, `lte`, `range`) truncate a fractional value toward zero on raw form data (`FilterSet(data=...)`, `DjangoFilterBackend`), as a stock django-filter `NumberFilter` does, whereas an `in` member is dropped (above). The `NumberFilter` form field is a `DecimalField`, which cleans `"1.5"` to a `Decimal`: Django's float ceiling skips it and the column's `int()` truncates it, so `gte=1.5` matches a row holding 1 and `lt=1.5` drops it. The GraphQL `Int` / `BigInt` scalars refuse a fraction before either rule runs. A number past the column's range, which that `DecimalField` accepts with no lower bound (`-1e1000000`), is answered from the end it lies past without converting it: a comparison matches nothing or every row, an `in` member drops and a `range` bound widens or empties, while a text-pattern lookup (`contains`, `regex`) compares the number's own spelling, as Django never converts it there.

Raw form data under the package's `FilterSet` (`FilterSet(data=...)`, `DjangoFilterBackend`, django-filter's `FilterView`) is refused where the GraphQL input is: text the package refuses (a lone surrogate, a NUL) and a value the database cannot bind (on SQLite and MySQL a duration whose microsecond count lies past 64 bits, on every backend a `year` comparison past 9999) are the form's own errors, with the messages the typed input answers, so `is_valid()` is false, `DjangoFilterBackend` answers 400 and a `strict` `FilterView` lists no row. A bare `.qs` read of such a form applies only the leaves that cleaned, as django-filter does for any invalid form (none once text is refused), so call `is_valid()` or read `errors` first.

Such a set scopes its relations as GraphQL does for the same user: every `DjangoType.get_queryset` a walked key, a relation key or a logical arm reaches receives an `info` whose `context.request` is the request the set was built with (DRF's `Request` under `DjangoFilterBackend`), so a hook reading `info.context.request.user` answers for the request's actor. No Strawberry `Info` exists outside a GraphQL execution, so that `info` carries the context only; a set built with no request hands each hook `None`.

A `RelatedFilter` head the form data names (`shelf=<pk>` for `shelf = RelatedFilter(ShelfFilter)`, or a flat copy such as `shelves__books__shelf=<pk>`) is a relation key there, and GraphQL never names one. Its key is validated against the head's `queryset=` (the target model's rows by default) within the rows the target type's `get_queryset` lets the request see, so the key of a row the viewer cannot see is refused with the form's `invalid_choice`, the same body a key naming no row gets (`DjangoFilterBackend` answers 400 for both). It matches through the rows each relation shows and each declaration's `queryset=` admits, the hops above a copied head included, as the relation key does; a to-many head's `Select` widget reads the last value sent. Under a `null_label` its null value is the relation's null test over the rows each relation shows and each declaration's `queryset=` admits, so it also matches a parent whose related rows are all hidden or outside that `queryset=`. The same holds for any declared model-choice or choice filter whose path walks a relation, not only a head: a `ModelChoiceFilter` / `ModelMultipleChoiceFilter` under a `null_label` (forward or to-many, by key or `to_field_name`, on raw form data, and over GraphQL where its key is a `String`, so `"null"` can be sent) and a `ChoiceFilter` / `MultipleChoiceFilter` ending on a related column (a generated choice filter's raw `null` under `FILTERS_NULL_CHOICE_LABEL` too) read their null value as the null test Django builds for it, over the visible rows; beside other values it is ORed with them (`conjoined`: ANDed), and `exclude=True` negates both. Where Django builds no null test for it (a JSON key's `null`) the value runs as sent. A head whose path crosses a `RelatedFilter` whose target model no `DjangoType` is registered for, which a set a type serves can hold only where its `get_filters()` override drops that branch (one it serves is refused when the schema is built), is applied as declared, over its declaration's queryset alone: the walk does not read it, so neither a hop's `get_queryset` nor the `queryset=` of a declaration above it scopes what it matches (the walked key through the same relation raises `ConfigurationError`), and a `method=` head receives the row its form validated. A head overriding `filter` follows the rule for an overridden relation key (above): a to-many head runs once as declared and keeps only the parents that also reach a visible row its value names, a forward one two or more relations away runs once as declared and keeps only the parents reaching a visible related row, a forward head one relation away compares the stored key it holds, and the null value of each, which names no row, reaches it unchanged and runs as declared over its relation joined only to the rows each relation shows and each declaration's `queryset=` admits. A declared model-choice filter overriding `filter` on a to-many path receives its null value the same way; on a forward path it runs any value it is sent, its null value included, by the overridden relation-key rule. A set whose `form` you override without calling `super()` still walks a named head, but its form validates the key over the declaration's queryset, so a hidden row's key is a valid choice that matches nothing. A sliced `queryset=` is left as it is (Django refuses every key there), and a walk through its declaration, a head's null value or a key through it to a relation beyond, admits the visible rows the slice holds, the walked key through it and a nested `filter:` branch under it included. A head the form data leaves out runs no `get_queryset`.

### Ordering with `OrderSet`

```python
from django_strawberry_framework.orders import OrderSet, RelatedOrder


class ItemOrder(OrderSet):
    category = RelatedOrder("CategoryOrder", field_name="category")

    class Meta:
        model = models.Item
        fields = ["name", "created_date"]


class ItemType(DjangoType):
    class Meta:
        model = models.Item
        fields = ("id", "name", "category", "entries")
        interfaces = (relay.Node,)
        filterset_class = filters.ItemFilter
        orderset_class = orders.ItemOrder
```

`Meta.fields` is a re-readable collection of field names and paths, or `"__all__"` for every column-backed field (forward FK columns included, reverse relations and M2M managers excluded) plus each forward `ForeignObject`, which orders by its carrier columns in link order like Django's `order_by("<link>")`. `Meta.exclude` narrows it as it narrows a `FilterSet`: each listed name (the primary key included) leaves the `"__all__"` sweep or the declared names, `Meta.exclude` alone means `"__all__"` minus those names (so it needs `Meta.model`), and a declared `RelatedOrder` is published whatever the exclude says, so an exclude naming one raises `ConfigurationError` naming the remedy (remove the declaration, or disable an inherited one with `<name> = None`). An excluded name that is no model field and no `Meta.fields` entry raises `ConfigurationError` too, and so does any `Meta` key besides `model` / `fields` / `exclude`. The public `Ordering` enum carries six members with NULLS positioning. `RelatedOrder` mirrors `RelatedFilter` (an `OrderSet` class, an import path, the unqualified name shown above, a zero-argument factory, or `None` to omit the branch). Its `field_name` must be a path of relations, and a target set wired to a type must be wired to one of the model that path reaches, a proxy of it, or a multi-table-inheritance parent or child of it keyed by the same column; a target set no type is wired to reads the relation's own type for visibility. Finalize refuses a declaration that breaks either rule, and so does an `apply_sync` / `apply_async` a resolver calls on a set no type is wired to, for the branches its input uses. The `check_<field>_permission` gates apply on the same active-input-only terms, and a term across a to-many path orders each row by the `Min` (ascending) or `Max` (descending) of its related values, read in a subquery of its own: it returns the rows and annotations `get_queryset` made, a row the hook's join repeats staying repeated as under any other order. That subquery looks up the link once per row, so index a link that has none (a key declared `db_index=False`, the columns of a `ForeignObject`, a generic relation's `object_id`) before ordering a large table through it. A term through a relation, declared by a `RelatedOrder` or spelled as a `Meta.fields` path, reads only the related rows the target type's `get_queryset` shows: a hidden related row sorts exactly where a missing one would (a to-one value is `NULL`, placed by the direction's `NULLS` variant; a to-many `Min` / `Max` skips it), so a path crossing a relation whose type can hide rows can be `NULL` and a `Meta.cursor_field` connection refuses it as an `orderBy:` term. Omitted fields and explicit `null` directions contribute no ordering term. See [`GLOSSARY.md#orderset`][glossary-orderset].

`DjangoConnectionField` publishes and applies both sidecars its target type declares, `DjangoListField` the order set. Wire either onto a hand-written resolver with the argument annotations `FilterInput[...]` and `OrderInput[...]` (an `OrderInput` is one element, so the argument is a list of them):

```python
from django.db.models import QuerySet

from django_strawberry_framework.filters import FilterInput
from django_strawberry_framework.orders import OrderInput


@strawberry.field(graphql_type=list[PatronType])
def all_patrons(
    self,
    info: strawberry.Info,
    filter: FilterInput[filters.PatronFilter] | None = None,  # noqa: A002
    order_by: list[OrderInput[orders.PatronOrder]] | None = None,
) -> QuerySet[models.Patron]:
    queryset = PatronType.get_queryset(models.Patron.objects.order_by("id"), info)
    if filter is not None:
        queryset = filters.PatronFilter.apply_sync(filter, queryset, info)
    if order_by is not None:
        queryset = orders.PatronOrder.apply_sync(order_by, queryset, info)
    return queryset
```

`FilterInput[PatronFilter]` builds the same `filter: PatronFilterInputType` argument as the call form `filter_input_type(PatronFilter)`, but it is a valid type expression, so a type checker accepts it and rejects a non-`FilterSet` subscript; the same holds for `OrderInput` and `order_input_type`. The value the resolver receives is a generated input object whose one use is the `apply_sync` / `apply_async` call. `graphql_type=` states the GraphQL return type, so the Python annotation can say what the resolver actually returns, a `QuerySet` of `Patron` rows; the schema is unchanged. Both `apply_sync` calls return a queryset of the model they were given. Apply a set with a `required` filter of its own without the `if filter is not None` guard: `apply_sync(None, ...)` binds the form with no data, as the connection does, so the request answers what `filter: {}` answers.

### Nested connection indexing

A nested `<field>Connection`'s `edges { node }` selection is fetched with one windowed `Prefetch` for each path it is selected on, rather than one query per parent. Aliases on one path share it when their arguments are equal, and take one each when they differ. A path on which a one-to-one leads back to a row that already holds the connection shares its rows when the arguments are equal, they answer what the page selects (its columns, its `hasNextPage` or `totalCount`), and both select the same relations below. A connection resolves per parent row instead when it carries a `filter:` or `orderBy:` argument, when it pages backward from an `after:` cursor (`last:` with `after:`; on a type with `Meta.cursor_field`, any `before:` page and any `last:` page other than `last: 0`), when its target type's filter set has a `required` filter of its own (reported under `strictness="raise"` whether or not `filter:` is given, as any nested connection that runs its filter step is), or when its target type's `get_queryset` returns a distinct queryset or one ordered at random. A locking (`select_for_update()`) hook return is not windowed either: each parent's page is read from it, under Django's own `select_for_update()` rule (on a database that locks rows, the read must run inside a transaction). `strictness="warn"` or `"raise"` reports each of these; see [connection-aware optimizer planning][glossary-connection-aware-optimizer-planning]. A page read per parent starts from the relation's rows and loads what it selects itself, whatever a list of the same relation beside it (`relation_shapes = {"<field>": "both"}`) selects. A `Prefetch(..., queryset=...)` of yours for the relation, from your resolver or a `get_queryset` hook, supplies the connection's rows as it does the list's: the windowed fetch starts from your queryset, with its filters and its order. One that is distinct, locking, ordered at random, over another model (a proxy), or routed by `.using(...)` onto a type with a `get_queryset` hook, is read per parent instead. A plain lookup string, or a `Prefetch` with a `to_attr`, supplies nothing. The backend is a pluggable strategy — `"windowed"` (default), Postgres `"lateral"`, or `"auto"` — chosen per extension instance with `nested_connection_strategy=` or the `NESTED_CONNECTION_STRATEGY` setting, and overridable for a single field:

```python
from django_strawberry_framework import DjangoType, OptimizerHint


class ShelfType(DjangoType):
    class Meta:
        model = Shelf
        fields = "__all__"
        optimizer_hints = {
            # Request the Postgres lateral strategy for this field.
            "books": OptimizerHint.strategy("lateral"),
        }
```

The name is validated when `Meta.optimizer_hints` is built, so a typo raises `ConfigurationError` at import rather than at query time, and the override never enters the plan cache key.

On PostgreSQL, a child queryset with a non-default `QuerySet.fetch_mode()` (Django 6.1+) runs the windowed query under `lateral` and `auto`, so Django keeps its row loading (peer loading included).

Both backends partition each parent's page by the window's partition column and order by the connection's deterministic order as Django compiles it (an order naming a relation orders by the related model's `Meta.ordering` when it declares one, which the lateral backend leaves to the windowed body once it names another table; a multi-column `ForeignObject` orders by its carrier columns regardless), so when the partition column and the order columns share the related model's table, the database can serve a page **from an index** whose leading columns match the window's: `(partition column, order columns..., pk)` for a reverse FK or a one-column reverse `ForeignObject`, `(content_type_id, object_id, order columns..., pk)` for a `GenericRelation`. A reverse `ForeignObject` joined on more than one column has no single partition column, so its nested connection resolves per parent. A random child order (`"?"` or `Random()`, from a `get_queryset` hook or `Meta.ordering`, directly or through a relation name whose model orders at random) resolves per parent too: the window evaluates its order more than once per statement and each evaluation of a random term is a separate draw, while one per-parent page query draws once. An M2M's partition column is the through table's parent foreign key while the window orders by the related model's columns, so no single index serves a page whose order names any related-model column besides the pk; a pk-only order is the link itself when the through table's child key targets the pk, which a through-table index leading `(parent_fk, child_fk)` can serve. The advisory names only columns on the related model's own table and stays silent when any column the window names lives elsewhere: every M2M window either way, and a multi-table-inheritance child that inherits one from a parent table (a generic link's object-id or content-type column, or an order column such as a parent's `name`, which Django's `models.E016` check forbids any child index to name). Direction matters — a B-tree serves the requested order or its full reverse after the equality-constrained prefix, never a partial flip, so `ORDER BY title ASC, id DESC` needs `(shelf_id, title, -id)`. The optimizer logs an advisory naming the recommended index (at `WARNING` with `settings.DEBUG` on, at `DEBUG` otherwise) when the model's (a proxy's concrete model's) declared metadata carries no covering one, once per plan shape while that shape stays in a bounded cache; it claims coverage only for ordinary B-tree shapes and stays silent when it cannot prove absence.

**Single-parent fast path.** Numbering every child of a partition is wasteful when a windowed prefetch runs for exactly one parent, so a default-on optimization inside the windowed strategy detects that case — one parent id, a direct FK, a count-free bounded first page — and runs a plain filtered `LIMIT`, synthesizing row numbers in Python. Under `"lateral"` / `"auto"` the lateral backend serves eligible shapes first and only a lateral downgrade reaches this wrapper. Within the windowed body every other shape runs the identical planned window: a performance downgrade, never a wrong page. Disable it with `DJANGO_STRAWBERRY_FRAMEWORK["SINGLE_PARENT_FAST_PATH"] = False`, read at fetch time.

### Database-computed columns

A `GeneratedField` reads, filters and orders as the column its `output_field` describes: `code_length = models.GeneratedField(expression=Length("code"), output_field=models.BigIntegerField(), db_persist=True)` publishes `codeLength: BigInt!`, takes the integer lookups and orders like any column. It is nullable in the SDL when either the `GeneratedField` or its `output_field` declares `null=True` (the database enforces neither flag; `Meta.required_overrides` / `Meta.nullable_overrides` still decide), its `choices` give the choice enum (`BLANK` only for a text output), and it is read-only: Django makes it non-editable, so no generated write input carries it. A file or image `output_field`, an output with no scalar conversion, and an `ArrayField` output whose element declares choices are refused with `ConfigurationError` naming the generated field.

### File and image output

`FileField` and `ImageField` columns read as the structured `DjangoFileType` / `DjangoImageType` objects: `name`, `size`, `url`, plus `width` / `height` on images. The object is nullable regardless of the column's `null` / `blank`, so an empty stored file resolves to `null`. The server's absolute filesystem `path` is deliberately **not** in the default output: it is deployment metadata that can carry usernames, release directories, container mounts, and tenant layout, none of which a client needs to render a file. If a selection breaks, it was selecting `path` — either drop it (`url` fetches the file, `name` is the stored key) or opt the column in:

```python
class MediaSpecimenType(DjangoType):
    class Meta:
        model = MediaSpecimen
        fields = ("id", "label", "attachment", "image")
        # `attachment` gains `path`; `image` does not.
        filesystem_path_fields = ("attachment",)
```

The opt-in is per column, so one class shows every path it publishes. The opted-in column's GraphQL type name changes with it (`DjangoFileType` becomes `DjangoFilePathType`, `DjangoImageType` becomes `DjangoImagePathType`) and every other subfield is unchanged, so `{ attachment { name path url } }` ports as written. Naming a column that cannot work raises `ConfigurationError` at type creation rather than silently no-opping. `Meta.nullable_overrides` / `Meta.required_overrides` separately decouple a non-relation field's GraphQL nullability from its Django column without a migration; see [`GLOSSARY.md#metanullable_overrides`][glossary-metanullable_overrides].

`size`, `url`, `path`, `width` and `height` call the storage when a client selects them, on the thread that runs the resolver. Under `AsyncDjangoGraphQLView` that is the event loop, so a remote storage's request, or opening an image to measure it, holds up every other request on the loop. There, publish what clients need as model columns (an `ImageField`'s `width_field` / `height_field`, a stored size) or serve the schema from `DjangoGraphQLView`.

## Visibility and permissions

Row visibility is one classmethod, and every surface the package ships routes through it: list fields, connections, node refetch, relation traversal, and the mutation `update` / `delete` locate.

```python
import strawberry
from django.db.models import QuerySet
from typing_extensions import override

from django_strawberry_framework import DjangoType, apply_cascade_permissions


class ItemType(DjangoType):
    class Meta:
        model = models.Item
        fields = ("id", "name", "category", "entries")
        interfaces = (relay.Node,)

    @classmethod
    @override
    def get_queryset(
        cls,
        queryset: QuerySet[models.Item],
        info: strawberry.Info,
    ) -> QuerySet[models.Item]:
        user = getattr(getattr(info.context, "request", None), "user", None)
        if user and user.is_staff:
            return queryset
        return apply_cascade_permissions(cls, queryset.filter(is_private=False), info)
```

The example reads the HTTP views' context. Over the WebSocket transport Strawberry's context is a `dict`, so `getattr(info.context, "request", None)` is `None` there and this hook answers as for an anonymous viewer.

The framework calls the hook as `get_queryset(queryset, info)` and passes nothing else, so the override declares exactly those two parameters; `apply_cascade_permissions` returns a fresh instance of the queryset's own class, same model and row type, so project methods chain after it; attributes set outside Django's constructor arguments are not carried. The hook returns rows drawn from the `queryset` it is given. A read made per parent hands it that parent's rows and does not narrow the result again: a relation list, relation connection or single-valued relation the optimizer does not plan, and a `DjangoListField` or `DjangoConnectionField` on a type with a `resolver=`, optimizer or not. There a hook that starts over from `Model.objects` shows every parent the same rows, or another parent's related object. A relation the optimizer plans hides the mistake, since its `Prefetch` matches the rows to their parents. A hook may join the many-to-many relation it is read through: on a `BookType`, `filter(genres__name="public")` shows a genre each of its books that is public as well, and `annotate(n=Count("genres"))` counts every genre of the book, because the joins the hook makes are never the ones the read adds. Rows your own `resolver=` returns keep Django's joins instead: over `root.books.all()` that `Count` shares the join the books were read by and answers 1. So does the queryset of your own `Prefetch`: `Prefetch("books", Book.objects.filter(genres__name="Poetry"))` on genres lists books under Poetry alone, so find them by key (`pk__in`) to list them under their other genres too. A default manager that filters over that relation keeps its own join as well, with one exception: a type with no `get_queryset` is planned as Django's own `prefetch_related`, which narrows the manager's join to each parent and drops the rows that join does not name. A join the hook makes still counts each row once per link the read reaches it by, so over a `through` model that can link one pair twice, count with `distinct=True`. `queryset` is a fresh instance of the `QuerySet` class that supplied it, for every framework-seeded read the one behind the model's default manager (`MyQuerySet.as_manager()`, `Manager.from_queryset(MyQuerySet)`), so the hook can call that class's own methods; it carries the source's filters, annotations, ordering, routing, hints and prefetch lookups, but not attributes your class sets on an instance outside Django's constructor arguments. A read that starts at the model (a root list or connection, a Relay id lookup, a write's target rows) and a nested many-side list or connection (Django's related managers subclass the default manager's class) are sourced from the default manager, so those filters, annotations and ordering are the manager's own. The package calls that manager wherever it seeds a read, which under `AsyncDjangoGraphQLView` is the event loop ([Transport](#transport)), so its `get_queryset` stays lazy and a read it needs belongs in the type's synchronous `get_queryset`, or, for a list or connection root's own seed, behind the field's `resolver=`. A read that reaches the model across a relation (a filter or ordering hop, a cascade edge, a single-valued relation) starts from every row of the model, in that same class, since Django's join reads no manager: the default manager's own `get_queryset` override contributes only its class and its routing there (its router hints, and the alias of its `.using(...)` where the read pins no database), no filter, annotation, ordering or other query state. A filter or hook that names a column the manager annotates is answered at a root and in a nested list or connection, and across a hop, a cascade edge or a single-valued relation only when the type's `get_queryset` adds it. `info` is always the schema's `strawberry.Info` (its configured `info_class`) for the resolver running the hook. When the optimizer bakes a nested relation's hook into a `Prefetch`, that resolver is the field whose plan reaches the relation, so `info.field_name` and `info.selected_fields` describe that field, not the nested one.

`apply_cascade_permissions(cls, queryset, info)` (async twin `aapply_cascade_permissions`) cascades this type's visibility across its single-column concrete forward FK and OneToOne edges, dropping parent rows whose targets the target type's own `get_queryset` hides. The target type is the one this type publishes the relation as: the secondary its annotation names (`category: AdminCategoryType`), else the related model's [`Meta.primary`][glossary-metaprimary] or only type, which also answers for a relation left out of this type's `Meta.fields` and for one a `strawberry.field(resolver=...)` serves with no class annotation. This keeps a nested non-null `category { ... }` selection from reaching a row the viewer cannot see. Visibility predicates compile as inline subqueries in the caller's `SELECT`. Target hooks run while building the queryset and may perform their own database reads. The cascade fails closed on every boundary that SQL depends on. A recursive graph raises a path-rich `ConfigurationError` (`fields=[]` is the one permitted re-entrant shape), MTI parent links cascade, and `GenericForeignKey` and forward `ForeignObject` relations outside the `ForeignKey` family preflight closed. See [`GLOSSARY.md#apply_cascade_permissions`][glossary-apply-cascade-permissions].

Cascading is the hook's contract, and the package cannot tell whether a hook keeps it: a type with a non-null forward key into a type whose `get_queryset` hides rows calls `apply_cascade_permissions` from its own hook, and narrows by hand an edge the helper cannot walk (a `GenericForeignKey`, a forward `ForeignObject` that is not a `ForeignKey`). A type whose hook does neither shows rows whose key names a row the viewer cannot see, and each reads as a row whose related row is missing: the relation resolves `null`, so the non-null relation field is a completion error the default error policy masks as `An unexpected error occurred.` (under a non-null root list of non-null items, `data: null` with one error at that row's relation path), and a filter's `isNull: true` on the key matches the row ([Filtering with `FilterSet`](#filtering-with-filterset)). A viewer the target's hook admits is served the row and its relation.

A `GenericForeignKey` names no target model, so a type that selects one annotates it, with one type, a union or an interface (`content_object: BranchType | None`), or gives it a resolver, whose rows no hook narrows. With an annotation alone, the hook asked about its row is that of the type the row is published as, a row it hides resolves `null` as above, and the optimizer prefetches the key in one statement for each content type; a published type with a `get_queryset` adds one statement for each row. A relation selected below the key is read for each row. The prefetch reads the database the rows holding the key came from (`.using("archive")`, or the replica a router picked for them), at any depth, where Django's own prefetch by name would ask the router again and could read another. `OptimizerHint.prefetch(GenericPrefetch("content_object", [Branch.objects.using("archive")]))` names the querysets itself. A `prefetch_related("content_object")` of your own resolver is Django's, and so is the key of a `Prefetch("content_object__shelves", queryset=...)` you hint or add in a hook.

Every framework-owned invocation runs the hook through one boundary that checks its return (a `QuerySet` over the type's concrete table, on the resolution's database alias, of model rows on read surfaces, unsliced where the surface composes onto it) and hands the surface a fresh clone of it (`QuerySet.all()`, the hook's own class kept, any fetched rows dropped); a return that fails a check raises `ConfigurationError`. A `union()` / `intersection()` / `difference()` return is served as the set of primary keys it selects, so every surface can narrow, order and prefetch it; a combination that set cannot represent (`union(all=True)` duplicates, a branch's annotations or `.values()`, an ordering by anything but a column name or an `F()` over a column, a slice) fails closed with a `ConfigurationError` naming what would be lost. A return that filters by a window function's value (`filter()` on an annotated or aliased `Window`, or a `Window` compared inline) fails closed with a `ConfigurationError` on every surface: Django evaluates that filter over the rows the query's other filters keep, so each filter a surface adds would recompute the window. Rank the model's own rows in a subquery instead (`queryset.filter(pk__in=<Model.objects ranked>.values("pk"))`): ranking the queryset the hook is handed passes the check but ranks whatever rows each surface hands it; a window the return selects but never compares, and a windowed branch of a `union()`, are served. A default manager that filters by a window is refused the same way, hook or no hook, wherever the framework reads the rows of a model that has a `DjangoType`: at the root and below a many-side relation. A hook that keeps one row per value with `distinct("field")` (PostgreSQL's `DISTINCT ON`) fails closed the same way, for the same reason: the database picks those rows after every filter, so a filter the surface adds would pick rows the hook hides. Pick them in a subquery instead (`queryset.filter(pk__in=Model.objects.order_by(...).distinct("field").values("pk"))`); an annotation named in `distinct(...)` does not survive `.values("pk")`, so rank by a `Window` in the subquery there. Plain `distinct()`, a `DISTINCT ON` branch of a `union()`, and a `DISTINCT ON` the hook was handed by its source (a `resolver=` queryset) are served. Full contract: [the sealed execution queryset entry][glossary-sealed-execution-queryset].

Two narrower gates sit alongside it: `check_<field>_permission(self, request)` on a `FilterSet` or `OrderSet` denies a single filter or ordering field (by raising, or by returning anything but `None` / `True`; a declared filter asks the gate of its own name, a generated one the gate of its `field_name` whatever its lookup, and one a `get_filters()` override adds or re-keys both, its `field_name`'s first and then its own name's less the lookup suffix, so `extra__icontains` asks `check_extra_permission`; a lookup sent as `null` asks the `field_name` gate alone), and `Meta.permission_classes` on a mutation decides who may **write** — a separate contract, because can-view is not can-write.

## Writing data

Three write flavors share one `class Meta` surface, one `FieldError` envelope, and one authorization contract. Each is exposed on the schema's `Mutation` type through the `DjangoMutationField` factory, assigned with **no** class annotation, since the generated payload has no importable name at import time.

Every model-backed mutation returns a generated `<Name>Payload` carrying the written object in a uniform slot (`node` for a Relay-Node target, `result` otherwise) plus `errors: [FieldError!]!`, each `FieldError` a `field` path, its `path` segments, `messages` and `codes`. Validation failures populate that envelope and return a null object, and so does a Django `ValidationError` your own code raises while the write runs (a model `save()` / `delete()` override, a `pre_save` / `post_save` / `m2m_changed` / `pre_delete` receiver, a form `save()` or `perform_mutate`), with whatever it wrote rolled back. Text is refused at decode, on every flavor and every database: a string, list element or `JSON` key or value holding a lone surrogate is an `invalid` error, and one holding an embedded NUL (`\u0000`, which PostgreSQL cannot store) is Django's own `"Null characters are not allowed."` / `null_characters_not_allowed`, the error a form or DRF `CharField` gives it, keyed to the leaf's path (a refused `JSON` key to the dict); a NUL in an `id`, relation id or `node(id:)` names no row. A datetime or time the database cannot store is refused before the write too, on every flavor: on SQLite, MySQL and Oracle an aware datetime outside years 1..9999 once projected onto the connection's time zone (a naive one made aware under a non-UTC `TIME_ZONE` included), any aware datetime when `USE_TZ` is false and an aware time; on PostgreSQL an aware datetime whose wall clock in the session time zone leaves years 1..9999, which it would store but could not read back, and an aware datetime or time whose UTC offset the server refuses, as a filter refuses it (the serializer's DRF `DateTimeField` projects a datetime onto the current time zone first, so only its times are held to the offset; an `ArrayField` element, which psycopg binds as text, is held to the text rule even under server-side binding, and on psycopg 3 the list as a whole must be one the driver can dump: it dumps every element with one dumper, so a naive time beside an aware one can be refused though each stores alone). A date or naive datetime a `DateTimeField` column holds (one a serializer `validate_<field>` hook returns, an `ArrayField` element) is held as the datetime Django stores for it: a date as its midnight, made aware in the default time zone under `USE_TZ`. Every temporal and duration column asks Django's own save-time preparation, so an aware datetime a `DateField` column holds (one a serializer `validate_<field>` hook, a form `clean_<field>` or `clean()`, or a model `clean()` returns) whose date in the default time zone leaves years 1..9999 is refused on every backend, and on SQLite and MySQL, which bind a duration as its microsecond count, a duration past 64 bits of microseconds either way (2**63 microseconds is 106751991 days 04:00:54.775808; on the model flavor also one Django parses from the text of a `DurationField` you map to a `str` scalar). Each is the field's `invalid` error `"Enter a value the database can represent."`, the message a filter gives the same value; a serializer's own DRF `overflow` error, raised during its validation, comes first. The value checked is the one the instance holds after each flavor's own validation, including what a hook or model `clean()` set, which a `save()` override's later rewrite does not change. A `unique_for_date` / `unique_for_year` check bounds its year in the current time zone (the one `timezone.activate` set, else `TIME_ZONE`), and SQLite, MySQL and Oracle project each bound onto the connection's time zone: a storable datetime in year 9999 west of UTC, or year 1 east of it, is a year the check cannot bound, the date field's `invalid` error `"Enter a date whose whole year the current time zone can represent."` on the model and `ModelForm` flavors (the validated field's when an update omits the date field) and `"Enter a value the database can represent."` on the serializer flavor, never a masked error. A `DurationField` a project maps to a text scalar answers text past `timedelta`'s range with Django's `forms.DurationField` `overflow` error on every flavor. Each flavor also holds the value before its own validation converts it or binds it in a query: a `ModelForm` before its model validation inside `is_valid()` converts it (a hook's aware datetime made naive for a `DateField`) or a uniqueness or constraint check binds it (`unique=True`, `unique_together`, a `UniqueConstraint`, conditional ones included), where the database's own refusal would escape as an unexpected error, so the column is that same error beside the form's other errors; a serializer before DRF's uniqueness validators bind it, a `validate_<field>` hook's value included. A value your code sets on a column the input does not carry is yours, and fails at the save. A `SplitDateTimeField`'s widget splits a datetime into the current time zone's date and time, so one whose wall clock there leaves years 1..9999 (`0001-01-01T00:30:00+00:00` under `America/New_York`, which the database stores) is that field's `invalid` error `"Enter a value the current time zone can represent."`, an update omitting the field over such a stored value included. An update that omits a `SplitDateTimeField` whose stored time falls in the hour a clock change repeats is refused as `invalid`, as Django's own form refuses it: its two inputs carry no UTC offset. Send another time, or use a `DateTimeField`. DRF answers that `overflow` error only for an aware datetime it cannot project onto the current time zone and raises a raw `OverflowError` for the other datetimes it cannot place, so the serializer flavor fails each of those `DateTimeField`s (a subclass, a `ListField` child or a nested serializer's included) with the same `overflow` error `"Datetime value out of range."`: a naive datetime that leaves years 1..9999 once made aware under a non-UTC `TIME_ZONE`, and an aware datetime whose UTC projection leaves them under `USE_TZ = False`. A `to_internal_value` override that handles the `OverflowError` itself keeps its own answer. A decimal PostgreSQL's `numeric` cannot hold (more than 131072 digits before the point or 16383 after, as written, or a zero whose written exponent the server refuses) is refused before the write on PostgreSQL too, on every flavor, with the same `invalid` error, when the column's own validators accept it (its `DecimalValidator` passes any finite decimal in a `DecimalField` with no `max_digits`, and in a bounded one a zero with a huge exponent, since it counts no digit for it). The model and `ModelForm` flavors run the column's validators, so a value they refuse keeps their own error. A field the serializer declares itself runs only its own validation, not the column's validators (a field `ModelSerializer` builds carries them), so declare each such field as strict as its column. SQLite stores a decimal as an integer or its nearest double, so digits past about 15 significant ones are rounded and a value past a double's range is stored as an infinity or as zero; a column with `max_digits` cannot read back an infinity or a value rounded past its digits (`9999999999999999.9999` in a `DecimalField(20, 4)` is stored as `10000000000000000`), so such a value its validators accept is the same `invalid` error, nothing written, while a column with no `max_digits` reads the infinity back as `Infinity`. A nested writable serializer's values are written by your own `create()` / `update()`, so none of them, temporal or decimal, is held to these save rules. A value a DRF uniqueness validator binds in a query is held at every level, a nested item's, a plain nested `Serializer`'s declared `UniqueValidator`'s and a root serializer-only field's over another model included, to what the database refuses at that bind: on SQLite a duration past 64 bits of microseconds or an instant past year 9999 in UTC, on PostgreSQL a UTC offset or a decimal past `numeric` the server refuses, each the field's `invalid` error at its nested path (`children.1.span`) with nothing written. An aware time, whose bind DRF reads as no duplicate, and a value the validator binds in no query (DRF answers a missing field's `required` error and skips an update whose checked values are unchanged and a checked `None`) are left to DRF and to `create()` / `update()`. A database `IntegrityError` there is an `"__all__"` envelope error too, including a create racing another writer for the same client-assigned key: the create INSERTs, so the row committed first is never overwritten. (A serializer's create over a multi-table child is the exception, [below](#serializer-mutations).) A `blank=True, null=False` column with no default that a create leaves out, that a `ModelForm` cleans to an empty value the column cannot store (a `blank=False, null=False` column too, when the consumer form declares its field `required=False`), or that a serializer's declared `allow_null` field sets to `None`, is that column's field-keyed `null` error instead, the one an explicit `null` gets, named only after the refused save and only when that save's own exception is the refusal of an empty value it sent (the database's `NOT NULL`, or one of those columns' own preparation refusing a `""`), every empty column of the row then named, so a `save()` that fills the value in still writes, a column whose own preparation sends a value for `None` (django-extensions' `JSONField` sends the JSON text `"null"`) is never named, another column's own exception raised inside the save (a `ValueError` or `ValidationError` from its preparation, a `DataError`) propagates or maps as raised whatever empty value the row holds, and an exception your `save()` raises over the row's own `IntegrityError` (a `ValidationError` raised `from` it) keeps the column's error; a `pre_save` that fills the value without writing it back onto the instance, as Django's custom-field documentation requires, and a database trigger that fills it are read as the `None` the instance holds, and a failure one of the save's own `pre_save` / `post_save` receivers raises (whenever you connected it) is the `"__all__"` `constraint` envelope or propagates as raised. A flavor's own documented save-time mappings (a serializer's DRF `ValidationError`) still apply; any other exception from that code, a `ValueError` included, is a top-level error. A **write-authorization denial is a top-level `GraphQLError`**, never an envelope entry. `Meta.permission_classes` defaults to `[DjangoModelPermission]` (a signed-in user holding the Django `add` / `change` / `delete` model perm), and an explicit `permission_classes = []` is the deliberate allow-any opt-out. The one exception is a model-less `DjangoFormMutation`: its payload is `ok` plus `errors` with no object slot, and with no model to derive perms from it defaults to `DenyAll` (details in the form section below).

Every flavor keys a `FieldError` to the GraphQL input field the client sent: a decode error, `serializer.errors`, and a validator error (`full_clean()`, `form.errors`, a Django `ValidationError` raised while saving) alike. A forward key reports as `categoryId` whether the validator names it `category` or `category_id`, a multi-word `is_private` as `isPrivate`, a `Meta.input_class` rename as the renamed field, and every other input field, generated or declared without `name=`, under the name your schema's naming config published for it (`isbn_10` as `isbn10` by default, as `isbn_10` under `auto_camel_case=False`), with `path` the one-segment `["categoryId"]`. A non-field error keys to `"__all__"` with an empty `path`. An error on a field the input does not expose (a `Meta.fields` narrowing, a model `clean()` naming another column) keeps its validator-side name, the model, form or serializer field name, since there is no input field to report. A rename onto the name of such an unexposed field (an input field renamed `category` beside an unexposed FK `category`) makes both errors arrive under one key; nothing refuses that shape, so avoid it when the two must stay distinguishable. A Django `ValidationError` names fields but not the model or nested item they belong to, so each flavor reads every name it carries one level, against one field set: the model, `ModelForm` and serializer flavors read it as a field of the mutation's own model, the model-less `DjangoFormMutation` as a field of its form. An error your save-time code raises about another row (a related object a receiver validates, a nested serializer item) arrives under the input backing a same-named field of that set, or under its own name when none does. No name is re-keyed onto a nested path: a name your code writes as a dotted path (`ValidationError({"shelves.1.code": [...]})`) arrives verbatim, its `path` split at the dots, no segment renamed. There is no casing setting: the key is always the input name, and `"__all__"` stays as written.

An `update` / `delete` takes `id: ID!`, read by the same Relay test that picks the slot: a
Relay-Node target takes its `GlobalID` (a malformed or wrong-model id is an `invalid`
`FieldError` on `id`), any other target takes its raw pk as the string (`"42"`). Either way
an uncoercible pk, a missing row, and a row the target's `get_queryset` hides are the same
`not_found` `FieldError` on `id`, and so is an id equal to the stored key only under the key
column's collation: an `id` names its row by the key column's value, as `node(id:)` does.
An id whose `relay.NodeID` names no column (an annotation your `get_queryset` adds, or a model
property) names no row a write can find, even when its text equals some row's primary key: an
`update` / `delete` answers the same `not_found`, and a relation id the relation's `invalid`
error. An annotated one is also missing from the payload row, so selecting `id` on the
payload's object fails unless the model's default manager adds the annotation too.
Under a custom `NameConverter` these errors, and the `conflict` of a row a concurrent write
removed, key `field` and `path` to the name your schema published for the argument (`ID`
under one that upper-cases names).

A write runs on one database alias, and the permission check of a mutation with `permission_classes` may also read the aliases your router sends the auth models to (the user model, `auth.Permission` / `Group`, `contenttypes` and `sessions.Session`), as a primary/replica router does. The router is asked once for each model before the check, so its read answer for these models must stay the same through the mutation: a router that picks a replica at random can send a read to an alias the check did not open, and that mutation fails with an error and writes nothing. Give the auth models one fixed read alias. Each such alias is read inside a transaction the database itself holds read-only and that is always rolled back, so a permission backend cannot write there. That read-only mode exists on PostgreSQL and SQLite only: on any other vendor, such a router makes every mutation with `permission_classes` fail with a `ConfigurationError`, and the fix is to route auth and the write to the same alias. On PostgreSQL it costs one read-only, rolled-back transaction per auth alias per mutation; `permission_classes = []` skips the check and the transaction. From the permission check until the mutation's resolver returns, any read outside the write alias is refused (only the permission check itself may read the auth aliases), the reads Django's own model validation routes through your router's `db_for_read` included: a `unique=True` field's or `unique_together` entry's check, a foreign key's existence check and a `ModelForm` model-choice field's lookup. So under a router that reads a model from another alias than it writes it, a model or `ModelForm` create or update that runs one of those checks fails with a `ConfigurationError`; a `UniqueConstraint` validates on the write alias, and the serializer flavor pins its validator and relation querysets there. The full rule is in the barrier paragraph of [`GLOSSARY.md#serializermutation`][glossary-serializermutation], and it applies to every write flavor. The payload is read from the write alias too: the written row and every relation the optimizer plans below it. A relation nothing planned (a connection with `filter:` or `orderBy:`, one hinted `SKIP`, or any relation without the optimizer) is read after the resolver returns, from the database your router's `db_for_read` names, so under a router that always answers a replica it can show rows from before the write; a router that returns `hints["instance"]._state.db` when it is given an `instance` reads it beside the written row. A relation your own manager, `get_queryset` or hint prefetches by name (`prefetch_related("genres")`) also follows the router, and is refused if that is another database: give it a queryset (`Prefetch("genres", queryset=Genre.objects.all())`) to have it read with the payload.

### Model mutations

```python
from django_strawberry_framework import DjangoMutation, DjangoMutationField


class CreateItem(DjangoMutation):
    class Meta:
        model = models.Item
        operation = "create"


class UpdateItem(DjangoMutation):
    class Meta:
        model = models.Item
        operation = "update"


class DeleteItem(DjangoMutation):
    class Meta:
        model = models.Item
        operation = "delete"


@strawberry.type
class Mutation:
    create_item = DjangoMutationField(CreateItem)
    update_item = DjangoMutationField(UpdateItem)
    delete_item = DjangoMutationField(DeleteItem)
```

`<Model>Input` and `<Model>PartialInput` are generated from `Meta.model` reusing the read-side converters (forward FK / OneToOne become `<field>_id`, M2M `list[id]`, `FileField` / `ImageField` `Upload`; a relation id names the related row by its key column's value, as `node(id:)` does, and a `to_field` relation stores that row's `to_field` key; an update input never carries the primary key, a composite key's member columns included, while a create takes a client-assigned key such as a `OneToOneField(primary_key=True)`, a text key or a composite key's member columns, and saves it as an INSERT, so a `save()` override must pass `force_insert` through); `Meta.fields` / `Meta.exclude` narrow them (a narrowed input's name lists its fields, so two apps' models of one class name, whose full inputs would share a name and are refused at `finalize_django_types()`, both take mutations once one selects different fields) and `Meta.input_class` / `Meta.partial_input_class` supply the fields they declare while the generator fills the rest (a field they declare as `strawberry.Maybe` is refused at `finalize_django_types()`, since the decode reads plain values). The pipeline is visibility-scoped locate (update and delete only), authorize, decode relations, `full_clean()`, write, optimizer-planned re-fetch. Authorizing before decoding is deliberate, so a denied caller cannot probe related-object visibility, and locating through `get_queryset` first means a hidden row is not-found rather than forbidden.

Async generated-mutation completion joins already-running engine-owned field and
list-item siblings before the atomic exits after a propagating failure. Ordinary
exceptions let siblings finish, preserving shared DataLoader futures for surviving
branches. Caller cancellation cancels the siblings once and drains their cleanup;
repeated cancellation still waits for it. Nullable failures keep surviving siblings
running under upstream semantics. This ownership is per execution context and mutation
window; ordinary queries, unmarked mutations and application-created background tasks
retain upstream behavior. The mandatory boundary is independent of
`APPLY_UPSTREAM_PATCHES`, which gates only the package's upstream-bug workarounds, never
this boundary. Its upstream-method audit runs lazily when an async generated-mutation window
opens and ignores docstrings, comments and formatting. Wrapped methods, unavailable
source and unaudited executable changes refuse that window with an explicit runtime
error; package imports, queries and synchronous execution do not require the audit.

Four behaviors are easy to trip over. M2M inputs are **replacements**: a list becomes the complete membership, `[]` clears, omission leaves an update unchanged, explicit `null` is a field error. Relation visibility exists only where the related model has a registered primary `DjangoType`; without one, raw primary keys get existence checks only and any existing row may be attached. The post-write row is re-fetched through the **default manager**, so an update moving a row out of the actor's read scope still returns it. That row carries nothing the type's `get_queryset` annotates, and neither do `login`'s user and `me`: a field that reads such an annotation off one of them raises `AttributeError`, and on a generated mutation the error rolls the write back. Annotate on the model's default manager as well as in the hook: the manager serves the payload row, and `login`'s user and `me` where Django's `ModelBackend` loads them, while the hook serves a row reached across a single-valued relation, which the manager's annotations do not reach. Write an aggregate you add in both as a subquery, or a count with `distinct=True`, so that neither copy multiplies the other. An annotation that reads the request cannot go on a manager, so its field must answer a row without it. A payload row the default manager hides carries neither the manager's annotations nor the hook's. A delete payload holds the row and the relations the optimizer plans, loaded before the delete. Anything else it selects (a connection with `filter:`, `orderBy:` or `last:` with `after:`, a resolver's own query, any relation without the optimizer) is read after the row is gone, and is empty or `null` with no error: query it before you delete. And because the transaction spans response completion, external effects must be scheduled with `transaction.on_commit(..., robust=True)`; without `robust=True`, a callback that raises (a queue that is down) fails the answer of a write that is stored. A mutation that writes to another database than `default` also names it, `using=<write alias>` (a signal receiver is passed it as `using`): without it the callback goes to `default`, and with no transaction open there Django runs it at once, even if the write is then rolled back.

Every model-backed flavor locks its target and relation rows by default (`Meta.select_for_update`; `False` opts out), and a row that disappears mid-operation returns the in-band `conflict` `FieldError` rather than a silent success: an update never re-inserts a located row a concurrent transaction deleted, on any table of a multi-table row, in the model, `ModelForm` and serializer flavors alike. See [`GLOSSARY.md#djangomutation`][glossary-djangomutation] for the full contract, including row locking, the single write alias, and the point-in-time authorization rule.

### Form mutations

Reuse a Django form you already have. `Meta.form_class` (plus optional `fields` / `exclude`) is the whole declaration:

```python
from django_strawberry_framework import DjangoFormMutation, DjangoModelFormMutation


class CreateItemViaForm(DjangoModelFormMutation):
    class Meta:
        form_class = forms.ItemModelForm
        operation = "create"


class SubmitContact(DjangoFormMutation):
    class Meta:
        form_class = forms.ContactForm
        permission_classes = []
```

The two bases return different payloads on purpose. `DjangoModelFormMutation` is a `DjangoMutation` subclass, so it returns the saved object in `node` / `result` plus `errors`, and takes `operation = "create"` or `"update"` (there is no form delete). `DjangoFormMutation` is model-less: no object slot, a payload pinned to `ok: Boolean!` and `errors: [FieldError!]!`, and a `perform_mutate` hook for the side effect. Input shape comes from the form's declared fields (an update input never carries the primary key, a composite key's member columns included; a create takes a client-assigned key), so a plain `Form` can declare fields no model has. A `ModelForm` field named after a model column is typed by that column, except where the form field reads another shape than the column stores: a `MultipleChoiceField` over a single-value column that lists no choices, and a built-in single-value form field (`ChoiceField`, `CharField`, `IntegerField`, ...) over an `ArrayField`, are each typed by what the form field reads (a list, one value), the form's `clean_<field>` turning it into the column's value (a value the form accepts and leaves un-wrapped reaches Django's list validation inside `is_valid()` as a scalar and fails there with Django's own exception (`JSONDecodeError`, `TypeError`): a top-level error, masked under the [production error policy](#production-error-policy); text that is itself a JSON array is read as the list). A built-in single-value form field (`CharField`, `ChoiceField`, `IntegerField`, `BooleanField`, ...) over a `JSONField` listing no choices is typed by the form field too (`String`, `Int`, `Boolean`), since the column stores what the field cleans as given: the form reads the client's text as an HTML post carries it, so a plain `CharField` stores the text as a JSON string and a form reading JSON text parses it in its own `to_python` or `clean_<field>`, while a JSON object or list sent to it is GraphQL's coercion error (a `forms.JSONField`, a `MultipleChoiceField` and a bare `forms.Field` keep `JSON`, and a choice field over a `JSONField` listing choices keeps the column's choice enum). A `forms.JSONField` (a subclass included) reading one form-data key parses a string as JSON text, so a value its input sends (`JSON`, a choice enum, any scalar but `String`) is bound as the field's `prepare_value` of it, the JSON text an HTML form posts, which the field parses back with its decoder: a JSON string is stored as that string, never refused or read as the value its text spells, and `{}` / `[]` are stored as sent; an explicit `null` stays `None`, and a `disabled` field, a field your `__init__` rebuilds as another kind and a value a `get_form` / `get_form_kwargs` hook changes are left as bound. Typed `String` (over a text column listing no choices), it is sent the posted text itself. An update omitting such a field, or a `forms.JSONField` over any column, cleans its initial, the stored Python value, never the text `prepare_value` presents for it: a `forms.JSONField` returns it as is, a form whose `__init__` sets `self.initial[name]` to the stored value's JSON text, which its `clean_<field>` parses, reads it back, a plain `CharField`, which cleans a stored object to its Python text, keeps the stored value, and a field of your own must clean the Python value (below). A `forms.JSONField`'s `prepare_value` must round-trip through its `to_python` with the column's encoder and decoder, as Django's edit round trip requires: a value sent whose presentation its `to_python` cannot parse is that field's own `FieldError` (`invalid` from `forms.JSONField`'s `to_python`), and nothing is written. Either way the field must be of the column's kind (a `ModelChoiceField` / `ModelMultipleChoiceField` over a relation of its cardinality, a `FileField`, or any field rendered with a `forms.FileInput`, over a file column, a scalar field over any other column or over a relation, whose id it then takes), or the schema build raises `ConfigurationError`; an update binds every declared field, so this holds for one its input leaves out too. A built-in temporal form field (`DateField`, `DateTimeField`, `TimeField`, `DurationField`, `SplitDateTimeField`) over a date, date-time or time column must also read that column's value, or the schema build raises `ConfigurationError` the same way: the column's own form field and a `SplitDateTimeField` over a `DateTimeField` read it, as do a `CharField` and a subclass overriding `to_python` or `clean`, while a `DateField` over a `TimeField` would fail every write, one over a `DateTimeField` would store midnight, and a `DateTimeField` over a `DateField` makes the date midnight in the current time zone, so a current zone ahead of the default would store an earlier day. `form.errors` map onto the same envelope, each form field's error under its published input field (`categoryId` for a `category` choice field) and non-field errors under `"__all__"`. A Django `ValidationError` raised by `form.save()` or `perform_mutate` (or a model `save()` / signal under them) keys the same way: by form field name on a plain form, by model field name (`category` or `category_id` to `categoryId`) on a `ModelForm`. On a `ModelForm` update, and a create over a client-assigned key, the form's `save()` is called with `commit=False` and the package saves the row it returned and calls `form.save_m2m()`, as Django's admin does, so work a `ModelForm.save()` override does only when committing does not run there. The create saves it as an INSERT (the model's `save()` receives `force_insert`), the update as an UPDATE (the model's `save()` receives `force_update`, plus `update_fields` naming every loaded column when the row spans multi-table parents), so the model's `save()` must pass keyword arguments through; an override that saves the instance itself under `commit=False` makes a plain `save()`.

A relation id names its row by its primary key column's value (never through the column's collation alone), and the form is handed the key its choice field reads off that row, so a `to_field_name` other than the primary key must be a column of the target that is unique on its own, as Django requires of a `ForeignKey.to_field`; any other key is a `ConfigurationError` at schema build. The form your `get_form` or `__init__` builds must look that key up as the class-level field does, in the same model (or a subclass) and by the same column: reassigning the queryset to scope the choices per request is fine, while a field rebuilt over another model or another `to_field_name` fails the request with a `ConfigurationError` before validation, and nothing is written. A class-level queryset over another model than the relation's (neither its model nor a subclass), on a form with no `__init__` or `order_fields` of its own and a mutation keeping the default `get_form`, can never agree, so it is a `ConfigurationError` at schema build when every write binds it (any update, a create whose input requires it; a create sending an optional one is refused at request time instead); assign the queryset in `__init__` or `get_form` when it is only known per request. The form your `get_form` returns must also be a `ModelForm` whose `instance` is a row of the mutation's model (or of an MTI child or proxy subclass of it): the save writes the instance's table, so a form over another model, or a plain `Form` with no instance, fails the request with a `ConfigurationError` before validation, and nothing is written. A `save()` override that replaces `form.instance` with another model's row fails the same way after the save, and its write rolls back.

A form under a prefix is bound under it. With a class-level `prefix`, a `get_form_kwargs` that adds `prefix=`, or a `get_form` that passes the package's `data` / `files` (or a copy) to a prefixed form, the package keys the client's values through the form's `add_prefix` (`item-name` for `name`), so the form reads every value sent and an explicit `null` is answered as on an unprefixed form. A field whose widget reads several keys (Django's `SplitDateTimeField`, a `MultiValueField` over a `MultiWidget`, PostgreSQL's `SplitArrayField`) is bound under each of them, a list split one element per key and padded to the field's `size`, and a list longer than `size` is refused as that field's `max_length` error with nothing written (Django's own rules still apply: a required `SplitArrayField` sent a list with no truthy element answers "This field is required.", and a `disabled` field reads its stored value). A mapping that already holds a key the form reads was keyed by your hook and is kept as bound, except that a whole value it holds for a multi-key widget field gets its parts added beside it. A `MultiWidget` splits that value with its own `decompress`, which takes the field's value (a `datetime` for `SplitDateTimeField`), so a hook or a form `__init__` that rebinds the values as their text (`QueryDict(urlencode(data))`, each value's `str()`) gives it nothing to split: what `decompress` raises (an `AttributeError` for a datetime's text) propagates before `is_valid()`, with nothing written. A `datetime` `SplitDateTimeWidget.decompress` cannot convert to the current time zone's wall clock (one whose date there leaves years 1..9999) is that field's `invalid` error `"Enter a value the current time zone can represent."` instead, sent or stored for an omitted field, with nothing written. Keep the package's values (a `QueryDict` built with `setlist`, never their text) or bind the parts under the widget's own keys. Errors stay keyed by the GraphQL input field.

One sharp edge: a `ModelForm` update is partial only at the GraphQL input boundary. Every declared field stays on the form. Each field the input omits is cleaned as a Django `disabled` field: from its initial, never from posted data. That initial is the stored value, or an initial your code sets. For a declared field over a column your `Meta.fields` or `Meta.exclude` leaves out, it is the column's stored value. Under a `to_field_name`, an omitted relation's initial is the related row's key in that column. Django then validates the whole form in one pass, as it validates a complete form. So your `get_form` returns the form before its validation runs: Django caches a form's first validation, and `is_valid()`, `errors`, `add_error()` and rendering a visible field each run it. A form returned already validated is refused as a `ConfigurationError` with nothing written, on create, update and plain form alike. A veto belongs in the form's `clean()` or `clean_<field>()`. Each `clean_<field>` runs, a form `clean()` reads every field in `cleaned_data`, and a model `clean()` error may name an omitted field. Uniqueness runs through your `validate_unique()` with your `Meta.error_messages`. So an untouched stored value that no longer satisfies the form blocks the requested change. That includes a choice field whose input is narrowed to the values the form admits: Django's own form validation refuses a stored value outside them. It includes a foreign key whose stored key names no row (a `db_constraint=False` key left dangling). When the form field looks its choice up by another column than the one the key stores, the omitted field fails with its own "Select a valid choice" error. The stored key is never read as the form's key, which could link an unrelated row. A single relation whose key in the form field's own lookup column is `""` fails the same way, omitted or supplied. Django's `ModelChoiceField` reads `""` as no choice, so that key would clear the relation instead of naming the row. Send a valid replacement in the same request, or repair the row out of band.

That refusal names the field and keeps its code, and never quotes the stored value, which the client did not send and may not be allowed to read. Where a message of Django's, or one your field or validator words with `%(value)s`, asks for the value, it reads "The current value" ("Select a valid choice. The current value is not one of the available choices."); one that reads the number a limit compares (a text's length), lists keys (a `KeysValidator`'s), or refuses an item of an array, is "Enter a valid value.", and its code still says which rule refused it. The same holds for a `disabled` field, whatever the client sends for it, and for a value a hook binds for a field the client did not send. Your validator hands the value over as Django's own do, `ValidationError("%(value)s is closed.", params={"value": value})`: a text it already put the value into (an f-string) is sent as worded. An error your own `clean_<field>`, form `clean()` or model `clean()` raises is sent as you word it, and a value the client sent may be quoted back to it. On every flavor an error your `save()` raises is sent as raised, so a model `save()` that calls `full_clean()` can quote a stored value: catch the error there, or repair the row.

Inside your form, an omitted field looks like a disabled one, except a file field (below). `self.fields[name].disabled` is `True` for it during `clean()` and `save()`. `form.data` holds only the keys the request sent, plus any a hook bound, so read an omitted field from `cleaned_data` or `self.instance`. `cleaned_data` holds the form field's cleaning of the stored value, and a `DateTimeInput` drops microseconds there. The column itself keeps the stored value exactly. Once the form is valid, an omitted column keeps its stored value wherever the form field's own cleaning would rewrite it (a `CharField`'s stripped text, its text of a JSON value, its `""` for a stored `NULL`, a consumer `ModelChoiceField`'s row for a stored `NULL`). A field you declare `disabled` keeps its stored value the same way, whether the input omits it or sends a value. A many-to-many follows the same rule: an update that omits it does not write it, so what your form's `save()`, a model `save()` or a signal receiver links during the save stays. A value your code gives it (a `clean_<field>`, a form `clean()`, `cleaned_data` in the form's `save()`) is written as the complete membership, even one naming the stored members, and so is an initial of yours other than the stored members. As Django answers for any disabled field, `changed_data` and `has_changed()` never report a disabled omitted field during validation and the save. The field is enabled again once the write ends, however it ends, so a first `changed_data` read after that is Django's answer for the enabled field. Still, one field object must not be declared under two names or shared between forms: two names over one object is refused as a `ConfigurationError`, and two requests running at once would share the flag.

An initial your code sets (a `get_form_kwargs` `initial=`, a form `__init__`, a `get_initial_for_field` override) is yours and is written as the form cleans it. Django hands a disabled field's `clean()` that initial as the Python value, never the text `prepare_value` presents for it. So a field of your own must clean its Python value, as Django's own fields do. A `ValidationError` its `clean()` raises for that value is the omitted field's own `FieldError`, and nothing is written; any other exception propagates as a top-level error. A value your `get_form` or `get_form_kwargs` binds for an omitted field is yours, under any key the field reads: its name, its prefixed name, or the parts a multi-key widget reads. So is a value a form `__init__` binds into `self.data` for it. That field is not disabled and is written as the form cleans it. A key the request supplied for another field you declare never counts as such a value. A file field is never disabled: an omitted file keeps its stored file, and a clear checkbox key or an upload your hook binds is read. It is cleaned as Django cleans a form posted without an upload. A `forms.FileField` cleans that to the stored file, so a value its `clean_<field>` returns is written as returned, `""` clearing the file. A field that is a file field only by its file widget cleans `None`, so it must accept `None`: a required one refuses the update with its own `required` error, which Django's own `FileField` avoids through its initial. For such a field an empty value, from its cleaning, a `clean_<field>`, a form `clean()` or a model `clean()`, keeps the stored file (write a clear in `save()`), while a non-empty value from any of them is written. So `changed_data` answers for an omitted file field as Django does for a form posted without an upload: a `forms.FileField` is not reported, and a field of your own with a file widget answers through its own `has_changed()`. A value a `clean_<field>`, a form `clean()` or a model `clean()` sets for an omitted field is yours and is written. The exception is a column's value equal to the form field's own cleaning of the stored value: it cannot be told from that cleaning and keeps the stored value, so write such a value in `save()`. See [`DjangoFormMutation`][glossary-djangoformmutation] and [`DjangoModelFormMutation`][glossary-djangomodelformmutation].

### Serializer mutations

If your validation already lives in a DRF serializer, point at it:

```python
from django_strawberry_framework import SerializerMutation


class CreateItemViaSerializer(SerializerMutation):
    class Meta:
        serializer_class = serializers.ItemSerializer
        operation = "create"
```

`SerializerMutation` subclasses `DjangoMutation` and rides the same pipeline and envelope; the input is serializer-derived rather than model-column derived (an update input never carries the primary key, under any field spelling of it, a composite key's member columns included; a create takes a client-assigned key, and a key relation is bound by its name: its `attname` or `source="pk"` is refused at build, as is any field, declared or built by the serializer, whose kind disagrees with the column it writes: a relation or file field over a scalar column, the primary key included, or anything but a `FileField` over a file column, a reverse relation bound by its query name instead of its accessor, or a relation whose queryset is over another model than its target, a proxy or subclass of it included), and its validation, decode and DRF `ValidationError` errors follow the same input-name keying at every nesting depth (`shelves.1.code`), so a renamed field's error arrives as the client spelled it; a Django `ValidationError` your `save()` raises keys against the serializer's own model, so one on the model field behind a `source=` arrives under the renamed input. To fail one nested item at save time, raise DRF's `serializers.ValidationError` in the nested shape (`{"shelves": [{}, {"code": ["..."]}]}`), which keys to that item's path. `Meta.operation` is `"create"` or `"update"` only, and the update target is located by decoding `id:` through `get_queryset` rather than a `lookup_field`.

`get_serializer_kwargs` is constructor-only: over whatever it returns, and without an error, the framework sets `data`, `context["request"]` (Django's request, not DRF's, with no `context["view"]` beside it) and `context["write_alias"]`, and on an update `instance` and `partial=True`. A create runs your serializer's own `create()`, and DRF's `ModelSerializer.create()` forces the INSERT on the model's own table only. So where a multi-table child takes its key from the client, a parent row already stored under that key is updated and becomes the new row's parent, as in plain DRF. DRF's own uniqueness check refuses such a key unless you declare the key field yourself or another writer commits the row after the check. To refuse it always, save with `force_insert=(models.Model,)` in your `create()`, as a `DjangoMutation` does. Every hook receives a frozen `SerializerHookContext` plus a copy of the decoded data (for `get_serializer_kwargs`, with the injected values merged in) instead of the live located row. From the permission check until the resolver returns, the pipeline is database-read-only under an alias guard, so writes in those phases happen only inside `serializer.save()`. `djangorestframework` is a **soft** dependency, so `SerializerMutation` is a lazy root export resolved through `__getattr__` and absent from `__all__`. See [`GLOSSARY.md#serializermutation`][glossary-serializermutation].

### Session auth

Opt-in `login` / `logout` / `register` field factories plus a `current_user` query helper live in `django_strawberry_framework.auth` and are not re-exported from the package root:

```python
from django_strawberry_framework.auth import current_user, login_mutation, logout_mutation, register_mutation


@strawberry.type
class Query:
    me = current_user()


@strawberry.type
class Mutation:
    login = login_mutation()
    logout = logout_mutation()
    register = register_mutation()
```

Each factory declares a class, so call them before `finalize_django_types()`; one called after it raises `ConfigurationError`.

The family defaults to an empty `permission_classes` list, which allows any caller — the documented inversion of the write family's deny-by-default, since login and register must serve the anonymous caller — and every factory still takes `permission_classes=`. `register` rides the create pipeline adding `validate_password` and `set_password`, so the plaintext password is never persisted; it derives its input from `USERNAME_FIELD`, distinct `REQUIRED_FIELDS`, and `password`, and refuses to auto-expose `is_active` / `is_staff` / `is_superuser` / `groups` / `user_permissions`. The user type's field selection **is** the authenticated read surface, so keep `password` and privilege columns out of it.

The framework provides no brute-force throttling or rate limiting; attach a `permission_classes` gate or edge middleware before exposing login publicly (a worked gate is under [Production security profile](#production-security-profile)). Wrong password, unknown user, inactive user, and backend `PermissionDenied` all collapse to one byte-identical failed-login envelope, though there is no constant-time guarantee across custom backends. `logout` returns `ok: true` only when an authenticated actor existed before teardown.

**Transport support.** `login` and `logout` classify the request transport before any credential work:

| Transport | `login` | `logout` |
|---|---|---|
| Django `HttpRequest` (sync or async) | supported | supported |
| Channels HTTP scope | supported | supported |
| Channels WebSocket, server-side session engine | **rejected before authentication** | supported |
| Channels WebSocket, signed-cookie session engine | **rejected before authentication** | **rejected before mutation** |
| Missing session middleware | rejected | rejected |

WebSocket `login` is rejected because login rotates the session key and an established socket cannot return the replacement cookie: a "success" would establish a session the browser could never claim. WebSocket `logout` is rejected on the signed-cookie engine because there is no server-side record to revoke — the check resolves the configured engine's `SessionStore` and rejects only when it subclasses Django's signed-cookie store, so a custom client-side engine that does not is treated as server-side and must not be used with WebSocket logout. Both rejections are top-level execution errors, distinct from the failed-login envelope. See [`GLOSSARY.md#auth-mutations`][glossary-auth-mutations].

## Transport

GraphQL over **HTTP** is a normal Django view in your own URLconf; GraphQL over **WebSocket** is the Channels router. Splitting them is the point: every GraphQL HTTP request traverses your project's real `MIDDLEWARE` — the `ALLOWED_HOSTS` check, `CsrfViewMiddleware`, `SecurityMiddleware`'s headers, session and authentication, cache policy — exactly as under WSGI. You do not need `channels` for the HTTP half: `django_strawberry_framework.views` is channels-free.

Mount one of the two views, chosen by the shape of your resolvers rather than by the transport: `AsyncDjangoGraphQLView` when they are `async def`, `DjangoGraphQLView` when they are plain `def`. Each fails the other's shape: the sync view cannot run an `async def` resolver, and the async view runs a plain `def` resolver on the event loop, where reading the database raises Django's "You cannot call this from an async context".

```python
# myproject/urls.py
from django.urls import path

from django_strawberry_framework.views import AsyncDjangoGraphQLView, DjangoGraphQLView

from myproject.schema import schema

urlpatterns = [
    # plain def resolvers:
    path("graphql/", DjangoGraphQLView.as_view(schema=schema)),
    # or, for async def resolvers:
    # path("graphql/", AsyncDjangoGraphQLView.as_view(schema=schema)),
]
```

`AsyncDjangoGraphQLView` is the async twin with an identical surface; `as_view()` returns a coroutine function Django dispatches with no thread hop. A synchronous `get_queryset` runs in a thread-sensitive `sync_to_async` worker on this view, as does an optimizer plan build that runs one, whether the root resolver is `async def` or plain `def`, so a hook may read the database (`user.has_perm`, an `.exists()`) as it does on the sync view. A plain `def` resolver, a nested resolver and a model property run on the event loop under this view, and the package does not move them to a worker: a lazy `QuerySet` one returns to a list field (or a `Manager`, returned to a `DjangoListField` or `DjangoConnectionField` or at a root the optimizer serves) is fetched off the loop, but code that evaluates a queryset or otherwise reads the database (`list(qs)`, `if qs:`, `.first()`, `.count()`) raises `SynchronousOnlyOperation` there and belongs in an `async def` resolver using Django's async API (`[x async for x in qs]`, `.afirst()`) or behind `sync_to_async`. The same holds for a plain `def` resolver's `FilterSet.apply_sync` / `OrderSet.apply_sync` call, which runs form validation, the `check_<field>_permission` gates and each active related branch's target `get_queryset` on the loop: under this view such a resolver is `async def` and awaits `apply_async`. A value a `DjangoListField` `resolver=` returns that is neither a `QuerySet` nor a `Manager` but offers the synchronous iteration protocol is read through that protocol on the loop under this view, whether the resolver is `async def` or not, so such a value whose iteration reads the database raises `SynchronousOnlyOperation` there. Wherever the package seeds a read from a model's default manager (`_default_manager.all()`), that manager's `get_queryset` runs on the caller's thread, as Django's own async ORM calls it (`await Model.objects.acount()`); under this view that is the event loop at a `DjangoListField` or `DjangoConnectionField` root with no `resolver=`, a `node` / `nodes` refetch, the visibility re-check of a single-valued relation whose target type declares `get_queryset` when no optimizer plans that relation, the related-model rows an `orderBy` crossing a relation to a type that declares `get_queryset` reads, and the related-model rows a `filter` crossing a related branch reads. So a default manager's `get_queryset` stays lazy under this view: one that reads the database raises `SynchronousOnlyOperation` at those sites where `DjangoGraphQLView` answers. Move that read into the type's synchronous `get_queryset`, which runs in the worker (an `async def` one runs on the loop), or, for a list or connection root's own seed, return the manager from the field's `resolver=`, which is fetched off the loop. Before executing, the view also evaluates Django's lazy `request.user` in one `sync_to_async` worker, so code that reads the request actor on the event loop (a plain sync resolver, an `async def get_queryset` before its first `await`) works for a logged-in session instead of raising `SynchronousOnlyOperation`. Both are leaf-module imports, deliberately not package-root exports. The subclasses add two boundary policies over the raw body — a cumulative byte cap enforced before the view parses or executes anything (`MAX_REQUEST_BODY_BYTES`, default 1 MiB, per-mount `as_view(max_request_body_bytes=...)`, returning `413`) and a strict UTF-8 wire contract — neither riding the `APPLY_UPSTREAM_PATCHES` kill switch. See [`GLOSSARY.md#djangographqlview`][glossary-djangographqlview].

**`APPEND_SLASH`.** Mounting at `"graphql/"` means a client POSTing to `/graphql` gets a `301` under `DEBUG=False` and a `RuntimeError` about lost POST data under `DEBUG=True`, and most clients do not re-POST a redirect, so point them at the exact path. For the slash-less spelling, mount at `path("graphql", ...)` and set `TESTING_ENDPOINT` to match.

### The Channels router

Use the Channels router for GraphQL operations over WebSocket, including subscriptions. An HTTP-only deployment serves `get_asgi_application()` (or WSGI) with just the `urlpatterns` entry above.

```python
# myproject/asgi.py
import os

os.environ.setdefault("DJANGO_SETTINGS_MODULE", "myproject.settings")

from django.core.asgi import get_asgi_application

django_asgi_app = get_asgi_application()

from django_strawberry_framework.routers import DjangoGraphQLProtocolRouter

from myproject.schema import schema

# `django_asgi_app` IS the "http" value: every HTTP request, GraphQL included,
# goes through Django. The router composes WebSocket only - Host check >
# AllowedHostsOriginValidator > AuthMiddlewareStack > URLRouter > the consumer.
application = DjangoGraphQLProtocolRouter(
    schema,
    django_asgi_app,
    websocket_url_pattern=r"^graphql/?$",  # the default
)
```

`channels` is a soft dependency: importing the package or the submodule stays channels-free, and only symbol access raises the install-hint `ImportError`. See [`GLOSSARY.md#djangographqlprotocolrouter`][glossary-djangographqlprotocolrouter].

### Deployment guidance

**CSRF.** The endpoint is an ordinary CSRF-protected Django view, so cookie-backed session authentication is protected on the same terms as the rest of your site. Keep it enabled, follow [Django's CSRF guidance][django-csrf], and exercise the deployed view with `Client(enforce_csrf_checks=True)` ([Django's test-client CSRF checks][django-test-client-csrf]). If you serve the in-browser IDE, wrap the mount in `ensure_csrf_cookie` so the GET that serves it sets the `csrftoken` cookie the POST needs. The callback is marked `csrf_exempt` on the outside as an **ordering mechanism, not a bypass**: after the body cap the view runs Django's complete check itself, unless that check has already run, so the endpoint stays protected even where `CsrfViewMiddleware` was omitted.

**If you subclass `CsrfViewMiddleware`, install the boundary middleware.** The view's own check is Django's *stock* class, so a project whose `MIDDLEWARE` names a subclass would quietly lose those additions here. Move the ordering into the chain, **immediately before your CSRF entry**:

```python
MIDDLEWARE = [
    # ...
    "django_strawberry_framework.middleware.request_body.GraphQLRequestBodyBoundaryMiddleware",
    "myproject.middleware.MyCsrfViewMiddleware",  # your CsrfViewMiddleware subclass
    # ...
]
```

It runs the body boundary from that position, then your CSRF class runs in full. A `CsrfViewMiddleware`, or a subclass, listed before the first boundary entry is refused at startup with `ConfigurationError`, because it would skip the endpoint; a project that never edits `MIDDLEWARE` keeps the view-local arrangement.

If a wrapper carries one configured view's attributes, as a `functools.wraps` copy or an object that forwards them does, and dispatches a different mount, the middleware first checks the mount whose attributes it carries. The dispatched view also checks its own cap, potentially after CSRF parses a multipart form. Both limits apply. To keep the dispatched view's limit ahead of parsing, copy a bare `DjangoGraphQLView.as_view()` without a schema so the middleware leaves ordering to that view. The view then makes the CSRF check itself, with Django's stock class.

If a decorator or a later middleware's `process_view` changes the URL arguments, the middleware sets a view up with the arguments Django resolved, and the request is served by a second view set up with the arguments the callback received. Replacing a value with an equal one counts as a change. `setup` runs on both, and the second view checks its own cap the same way.

The middleware runs `setup` before later `process_view` hooks and before the mount's decorators, and outside the event loop even for the async view. So that run cannot read what a later hook or a decorator adds, and has to work with the URL arguments Django resolved. If it raises there, Django answers the error without calling `process_exception`. The decorators do not see a request the middleware refuses.

**The request-body cap is two layers, and you need both.** For a JSON body the application cap guarantees nothing is parsed, allocated, or executed past the limit, but not that the bytes were never *received*: Django's ASGI handler has already drained the request into a spooled temporary file before any application cap can run, and the package relies on no ASGI server to cap the total body (Daphne ships no such limit). An edge cap is therefore a co-requirement, never an alternative:

```nginx
location /graphql/ {
    client_max_body_size 1m;   # nginx answers 413 itself
    proxy_pass http://asgi_upstream;
}
```

For a `multipart/form-data` POST the view checks only the **declared** `Content-Length`. An over-limit declaration gets a `413` before `MultiPartParser` runs, except for the second check in the two cases described above and where your own middleware, or a wrapper that drops the view's attributes, lets something read `request.POST` first. Reading the actual bytes would defeat Django's streaming upload handlers. A form that declares less than it sends therefore reaches the parser, and under ASGI Django parses all of it, so for uploads the proxy cap is the actual body limit, not a backstop. An upload must declare its length: without a `Content-Length` Django parses no field and no file. `MAX_REQUEST_BODY_BYTES` sets no file count or per-file size of its own either — bound the count with `DATA_UPLOAD_MAX_NUMBER_FILES` and the sizes at the proxy and in your own per-file validation (`FILE_UPLOAD_MAX_MEMORY_SIZE` only decides memory versus a temporary file; it accepts any size).

**One UTF-8 wire.** A package view accepts UTF-8 request bodies and only UTF-8; UTF-16 / UTF-32 and a leading UTF-8 BOM get the same controlled `400` a malformed body gets, and the contract reaches the two multipart control fields (`operations` and `map`) too. Every GET query-string parameter (`operationName` as much as `query`, `variables` and `extensions`) stays outside it, since the package applies no encoding guard on GET: Django decodes the query string, under WSGI with a usable declared `charset` as its codec, and an undecodable percent-escape becomes `U+FFFD`.

**Cache and headers.** An authenticated response must never be served from a shared cache to a different actor: Django patches `Vary: Cookie` once the session is read, but a proxy or CDN has to honor it, so mark the location uncacheable at the edge. `SecurityMiddleware`'s headers apply to the route because it is a Django view.

**WebSocket handshakes are validated on `Host` and on `Origin`.** Two separate router-owned checks, neither substituting for the other. `Origin` is Channels' `AllowedHostsOriginValidator`; `Host` is the package's own private validator, composed outermost, which hands the handshake's `Host` / `X-Forwarded-Host` headers and server address to Django's own ASGI request and calls `request.get_host()`, so your existing `ALLOWED_HOSTS` and `USE_X_FORWARDED_HOST` govern a handshake exactly as they govern an HTTP request. **No new setting exists.** Only a `DisallowedHost` becomes a denial, and it precedes authentication and consumer construction. A Channels consumer runs no `CsrfViewMiddleware`, so these two checks are that protocol's handshake defence rather than a token. Where the installed Strawberry has a consumer-side Origin check, it defers to Channels' verdict in the package consumer; an injected consumer keeps Strawberry's own.

**WebSocket freshness and revocation.** The default consumer revalidates the session actor when an operation is admitted and again before every information-bearing frame an already-admitted operation puts on the wire, because admission alone never sees a running subscription again. A revoked actor can therefore neither admit another operation nor emit another frame; at whichever checkpoint notices first, the whole connection closes with `4403` / `"Forbidden"`. A logout made elsewhere revokes only where `SESSION_ENGINE` keeps the session server-side; under `signed_cookies` the socket stays open. [Connection-scoped revocation][glossary-connection-scoped-revocation] lists what closes a socket under each engine and what a signed-cookie project can do. `websocket_revalidation_window=` (seconds, default `0.0` = revalidate every time) is the maximum age of a validation that may still authorize one. Each revalidation is a database read, and under Django's default `CONN_MAX_AGE` of `0` each read also opens a connection. In a process that serves only WebSockets, a positive `CONN_MAX_AGE` keeps that connection open, which makes every revalidation cheaper and delays none. Set `CONN_HEALTH_CHECKS` to `True` with it: otherwise the first read after the database drops the connection fails, and a valid socket is closed as revoked. Where the same process serves HTTP under ASGI, Django runs each request on a thread of its own, so a connection kept there is never reused and can stay open after the request; Django's `pool` option for PostgreSQL is the alternative there, and it needs `CONN_HEALTH_CHECKS` for the same reason. Detection is event-boundary-driven, so a revoked socket that never produces another event stays open: a resource-exhaustion concern to budget for, not an authorization hole. An event is resolved with the user row of the last revalidation, however long ago that was. So on an idle socket, the first event after a signed-in user loses `is_staff` still shows what staff may see, and a later event shows the change: the next one by default, or, under a positive window, the first one resolved after the window has run out and the socket has read the user again. That holds for code that takes the user from the request each time, never for one kept in a variable. A synchronous `get_queryset` that must see the change at once queries the user's row by its key, as in `User.objects.filter(pk=user.pk, is_staff=True).exists()`; an `async def` hook or resolver awaits `.aexists()`. `has_perm` keeps its answers on the user object, so a removed permission can show for as long; ask it of a newly queried user.

**Subscriptions over HTTP.** A `graphql-sse` or `multipart-subscription` stream keeps the user of the request that opened it until the stream ends: nothing revalidates it, so a logout or a deactivated account doesn't close it. Limit how long a stream may live at your server or proxy, or serve subscriptions over WebSocket where a revoked user must be cut off.

**Connection lifetime.** The package imposes no maximum, because there is no correct default; enforce it in the deployment (Daphne's `--websocket_timeout` and message/frame size flags, nginx's `proxy_read_timeout` on the WebSocket location). Upstream's `connection_init_wait_timeout`, `keep_alive`, and `max_subscriptions_per_connection` are `GraphQLWSConsumer` constructor arguments, reached through `websocket_consumer_class=`: a subclass whose `__init__` passes them to `super().__init__`, or a factory returning `GraphQLWSConsumer.as_asgi(schema=schema, keep_alive=True, ...)`. An injected consumer still sits inside all three wrappers, but opts **out** of the package's revalidation, which is why injecting one alongside a positive `websocket_revalidation_window` is a construction error rather than a silently ignored argument.

## Production security profile

One auditable list for taking a schema from "runs" to "internet-facing". Start with Django's own [deployment checklist and `manage.py check --deploy`][django-deploy-checklist], which audits the Django-settings half; nothing below repeats it. Two settings it will not flag: set `SECURE_PROXY_SSL_HEADER` and `USE_X_FORWARDED_HOST` **only** behind a proxy you control that strips the client's own values for those headers, since each turns a client-forgeable header into trusted fact.

**The declared Django floor is not a secure-version recommendation.** `pyproject.toml` declares `Django>=5.2.20` as an API-compatibility statement frozen at release time; install the newest security patch in whichever supported series you have chosen (`5.2.x`, `6.0.x`, `6.1.x`).

### The trust boundary

Three trust levels, and every row below reads against them.

- **Untrusted: the wire.** Every GraphQL document, variable, header, upload and transport frame. Every bound in this section exists for that input.
- **Validated, then trusted: configuration.** Schema and policy arguments are validated at construction into frozen policies the schema exposes read-only. After that the package answers from its own record rather than re-deriving it per request.
- **Trusted: application Python.** A resolver, a `get_queryset` hook, an `OrderSet.apply_*` override, a project `QuerySet` class, an extension factory. The package validates what it can establish mechanically about their **results** — shape, model, routing, evaluation state — and states the contract each must keep; it does not promise to contain code running inside its own process. [Visibility and permissions](#visibility-and-permissions) is the worked example: a hook's return is checked for the shape a surface composes onto and cloned, and a wrong shape fails closed.

That last boundary is Django's own. A report is a defect here when the code it needs could feasibly exist in a project using supported public API and the input that triggers it arrives over the wire or through ordinary configuration, and not when it depends on calling private internals unsafely ([Django's security policy][django-security-policy]).

Your hooks are not wrapped: an exception raised by a resolver, a `get_queryset`, a permission check or an object's own `__repr__` propagates unchanged to the [production error policy](#production-error-policy), which masks it under `DEBUG=False`. `SystemExit`, `KeyboardInterrupt`, `GeneratorExit` and task cancellation always propagate.

This package sits on Django, Strawberry and graphql-core and is no more secure than they are. What it guarantees beyond them — a bounded raw list, per-operation isolation of its own extensions, an error masked for the right operation — it states as its own; [`../GOAL.md`][goal] owns the boundary these rows are read against.

### What the package already defaults to safe

Verify these on the deployed endpoint rather than configuring them; the two SDL rows read the `manage.py export_schema` output. They hold for the package surfaces, not for plain Strawberry: masking and the operation budget are installed by `DjangoSchema`, the body and UTF-8 boundaries by `DjangoGraphQLView` / `AsyncDjangoGraphQLView`, and the handshake and revalidation rows by the package router with its default consumer.

| Guarantee | Since | Mechanical check |
|---|---|---|
| Unexpected resolver, hook and value-completion errors in results are masked under `DEBUG=False` — see [Production error policy](#production-error-policy) | `0.0.14` | force one; the response carries the policy message + `correlationId`, never the exception's text |
| `DjangoDebugExtension` fails closed under `DEBUG=False` | `0.0.14` | a schema listing it answers with no `extensions.debug` unless `allow_unsafe_production=True` is in the code |
| One execution resource budget (document tokens, depth, selections, aliases, variable cardinality, list rows, uploads, deadline) | `0.0.14` | an over-budget document or variable payload is refused with `extensions.code = "RESOURCE_LIMIT_EXCEEDED"` |
| Cumulative request-body cap applied before parsing | `0.0.14` | POST `MAX_REQUEST_BODY_BYTES` + 1 junk bytes → `413` |
| Strict UTF-8 wire contract | `0.0.14` | a UTF-16 body → the controlled `400` |
| By default, a generated many-side relation between two Relay-Node-shaped types exposes the bounded connection only; any other is a raw list that serves at most `max_list_rows` rows, though the optimizer loads every visible child of the selected parents for it | `0.0.14` | the exported SDL carries no raw list sibling you did not opt into |
| File/image output carries no filesystem `path` unless `Meta.filesystem_path_fields` names the column | `0.0.14` | grep the exported SDL for `DjangoFilePathType` and `DjangoImagePathType` |
| Generated writes deny by default (`[]` is the explicit opt-out) | `0.0.11` | an unauthorized generated mutation → the `Not authorized to ...` error |
| WebSocket handshakes validate `Host` **and** `Origin`; established sockets revalidate the session actor | `0.0.14` | a hostile handshake is denied; under a server-side session engine, a socket surviving an external logout closes `4403` at its next protected checkpoint (the next operation, or a `next` / `data` / `error` frame; `ping`, `pong`, keep-alive, and `complete` are not revalidated); `signed_cookies` differs, see [Connection-scoped revocation][glossary-connection-scoped-revocation] |

### The production GraphQL mount

```python
from django.urls import path
from graphql import NoSchemaIntrospectionCustomRule
from strawberry.extensions import AddValidationRules

from django_strawberry_framework import DjangoSchema, strawberry_config
from django_strawberry_framework.views import DjangoGraphQLView

schema = DjangoSchema(
    query=Query,
    mutation=Mutation,
    config=strawberry_config(),
    # A factory, not an instance: an instance would be shared across requests.
    extensions=[lambda: AddValidationRules([NoSchemaIntrospectionCustomRule])],
)

urlpatterns = [
    path(
        "graphql/",
        DjangoGraphQLView.as_view(
            schema=schema,
            graphql_ide=None,            # no GraphiQL / Pathfinder HTML
            allow_queries_via_get=False, # POST-only
        ),
    ),
]
```

Disabling introspection narrows reconnaissance; it is **not** an authorization boundary. `__typename` still answers, field names leak through error messages, and a client that already knows the schema loses nothing — row visibility and permission classes remain the boundary. The recipe is exercised as one unit by the live transport suite, so it is a supported configuration rather than a suggestion.

**CORS.** The package adds no CORS headers and needs none for same-origin use; the strongest configuration is not installing CORS middleware here at all. If cross-origin browser clients are real, scope it precisely — explicit origins, never `*` with credentials — since a permissive credentialed policy re-opens exactly the cross-site request class CSRF protection otherwise closes.

**Edge cache and rate limiting.** Mark the GraphQL location uncacheable at the edge and rate-limit it there: the resource budget bounds what one operation may cost, not how many a client may send.

### Relay GlobalIDs are encodings, not capabilities

A `GlobalID` is an addressing scheme: under the default `model` strategy it decodes to a model label and a predictable primary key, so any client can mint the ID of any row by guessing small integers. Possession of one **must never be treated as permission**. The authorization boundary is the type's visibility policy, which node refetch, connections, and generated mutations all locate through. Application code that takes a `GlobalID` to the ORM directly has stepped around that boundary and owns the check itself.

### Uploads: the package bounds bytes, the deployment owns content

With `multipart_uploads_enabled=True` the package bounds the declared multipart request size and the budget's upload count, per-file bytes, and aggregate bytes. The declared-size cap applies first: a request declaring more than `MAX_REQUEST_BODY_BYTES` (1 MiB by default) gets a `413`, although the default budget allows 10 MiB per file. A mount that takes larger uploads needs a larger `max_request_body_bytes=` (or setting) and a proxy cap that admits them. The *content* of an accepted file is a deployment responsibility, as for any Django upload:

- extension / content-type / magic-byte validation, plus malware scanning where the threat model calls for it;
- storage permissions and a location never served as executable content;
- `Content-Disposition: attachment` (or a sandboxed domain) on browser-reachable downloads, so a stored HTML/SVG file cannot become stored XSS on your origin;
- signed or private URL policy on the storage backend, plus `DATA_UPLOAD_MAX_NUMBER_FILES` / `FILE_UPLOAD_MAX_MEMORY_SIZE` and the proxy body cap.

`name` is the **storage object key** and under many layouts embeds user-supplied filenames or tenant conventions, so treat it as published application data; `url` is whatever the backend builds, public and permanent on some backends and signed and expiring on others.

### Login and registration are anonymous surfaces — throttle them

`login_mutation()` / `register_mutation()` allow any caller by default (an empty `permission_classes` list) and the framework adds no brute-force protection. Throttling is consumer-owned; the smallest real gate is a permission class over Django's cache:

```python
import strawberry
from django.core.cache import cache

from django_strawberry_framework.auth import login_mutation


class LoginAttemptThrottle:
    # At most 5 login attempts per username per 5 minutes, fail-closed.
    def has_permission(self, info, mutation, operation, data, instance=None):
        key = f"login-attempts:{data['username']}"
        if cache.add(key, 1, timeout=300):
            return True
        return cache.incr(key) <= 5


@strawberry.type
class Mutation:
    login = login_mutation(permission_classes=[LoginAttemptThrottle])
```

A cache-keyed counter is a floor, not a ceiling: it resets on eviction and counts attempts, not outcomes. A deployment needing lockout, per-IP dimensions, or audit trails should use its edge rate limiter and keep this as defense in depth.

### The example project is a fixture, never a deployment

`examples/fakeshop/` exists to exercise the package: `DEBUG=True`, a checked-in `SECRET_KEY`, GraphiQL, the debug toolbar, multipart uploads, and intentional `permission_classes = []` demonstrations are all deliberate. Its settings module refuses to load with `DEBUG` off, so the likeliest accident fails loudly. Copy the mount recipe above into a separate project, not the fakeshop settings.

## Development tooling

### Response debug extension

`DjangoDebugExtension` captures an operation's SQL and raised execution exceptions into `extensions.debug`. SQL capture needs synchronous execution: under async execution (`AsyncDjangoGraphQLView`, the WebSocket consumer) ORM work runs on worker threads' own connections, so the `sql` list is normally empty. Pass the **class**, not an instance, so Strawberry constructs a fresh one per operation and its capture state stays operation-local:

```python
from django_strawberry_framework import DjangoSchema, strawberry_config
from django_strawberry_framework.extensions import DjangoDebugExtension

schema = DjangoSchema(
    query=Query,
    config=strawberry_config(),
    extensions=[lambda: _optimizer, DjangoDebugExtension],
)
```

It brackets every configured connection separately and aggregates rows from every alias used into one `sql` list, each row carrying its `alias` and `vendor`; rows keep per-connection log order, so the list is not a cross-database timeline, and an unused alias contributes nothing.

Never enable it on an internet-facing schema: it returns interpolated SQL values and unmasked exception messages and tracebacks. **It fails closed if you do** — with `settings.DEBUG` false and no acknowledgement it acquires no cursor, publishes no `debug` key, and logs one warning, while the operation runs normally. For a controlled reason to run it with `DEBUG` off, say so with `DjangoDebugExtension(allow_unsafe_production=True)` inside the factory. See [`GLOSSARY.md#djangodebugextension`][glossary-djangodebugextension].

### django-debug-toolbar

`DebugToolbarMiddleware` updates the toolbar's panels, the SQL panel included, on the open GraphiQL page after each operation. Install `django-debug-toolbar>=7.0.0`, then wire the toolbar's normal prerequisites with one replacement:

```python
from debug_toolbar.toolbar import debug_toolbar_urls

INSTALLED_APPS += ["debug_toolbar"]  # beside django.contrib.staticfiles and django_strawberry_framework, already listed

MIDDLEWARE = [
    "django.middleware.security.SecurityMiddleware",
    # any response-encoding middleware, such as GZipMiddleware, goes above the toolbar
    "django_strawberry_framework.middleware.debug_toolbar.DebugToolbarMiddleware",
    # ...your other existing middleware (sessions, CSRF, authentication, ...) stays here
]

INTERNAL_IPS = ["127.0.0.1"]

urlpatterns += debug_toolbar_urls()
```

The package middleware **replaces** `"debug_toolbar.middleware.DebugToolbarMiddleware"`; never list both, since the subclass already runs the stock pipeline. Keep `debug_toolbar_urls()` in the URLconf while it is active: without its routes, `NoReverseMatch` is raised for every response the toolbar handles or, under the toolbar's `RENDER_PANELS=True`, for the GraphiQL page among others. Gating is the stock toolbar's (`DEBUG`, `SHOW_TOOLBAR_CALLBACK`, `INTERNAL_IPS`), but injection is view-scoped rather than IDE-scoped: whenever the gate is open, a Strawberry Django view's `application/json` object response gains a top-level `debugToolbar` key, programmatic clients included, and the GraphiQL bridge removes it only inside the IDE. The package leaves the response body unchanged when the JSON envelope names the operation `IntrospectionQuery`, when the response streams or carries `Content-Encoding` (so list it after any response-encoding middleware, as above), when it cannot decode the body as a JSON object, and when the body nests deeper than the running thread can decode or re-encode. This guard covers the package's own JSON processing. The stock `HistoryPanel` can still fail on a deeply nested request body. Disable that panel when working with such requests. See [the debug-toolbar middleware entry][glossary-debug-toolbar-middleware].

### Testing GraphQL endpoints

```python
from django_strawberry_framework.testing import TestClient


def test_items(db):
    response = TestClient().query("{ allItems(first: 1) { edges { node { name } } } }")

    assert response.errors is None
    assert response.response.status_code == 200
```

`TestClient` / `AsyncTestClient` and the `GraphQLTestMixin` / `GraphQLTestCase` unittest family all drive Django's in-process test client and return a typed `Response` carrying `errors`, `data`, `extensions`, and the raw Django response. The endpoint is the per-call `query(..., url=...)`, else the client's constructor `path=` (on a test case, the `GRAPHQL_URL` class attribute), else `DJANGO_STRAWBERRY_FRAMEWORK["TESTING_ENDPOINT"]`, else `"/graphql/"`.

The flavors differ on error assertions on purpose: `TestClient.query()` and `AsyncTestClient.query()` default to `assert_no_errors=True` and raise, while `GraphQLTestMixin.query()` defaults to `False` so a test can call `assertResponseNoErrors()` / `assertResponseHasErrors()`. An endpoint typo is a transport misconfiguration, not a GraphQL error, and the client does not wrap it: decoding its non-JSON body raises `ValueError` (on a JSON post Django's `response.json()`, which names a non-JSON `Content-Type`). See [`TestClient`][glossary-testclient] and [`GraphQLTestCase`][glossary-graphqltestcase] for multipart uploads, authentication brackets, and async usage.

## Running the example project

The repository ships a fakeshop example exercising the shipped surface against a real Django app.

```shell
# Apply migrations to the example app
uv run python examples/fakeshop/manage.py migrate

# Start the dev server (admin + GraphiQL at /graphql/)
uv run python examples/fakeshop/manage.py runserver
```

The dev landing page at `/` links to GraphiQL and the admin, and has buttons that seed and delete the example data once you are logged in to the admin as a superuser. For the full walkthrough see [`../examples/fakeshop/README.md`][fakeshop-readme].

### Seeding the example database

The example discovers all Faker providers at runtime. `seed_data` is idempotent: it ensures at least N items exist per provider and creates only the shortfall.

```shell
uv run python examples/fakeshop/manage.py seed_data       # 5 items per provider
uv run python examples/fakeshop/manage.py seed_data 50
uv run python examples/fakeshop/manage.py delete_data 10  # first 10 items + entries
uv run python examples/fakeshop/manage.py delete_data all
uv run python examples/fakeshop/manage.py delete_data everything  # wipe the four catalog tables
```

### Test users

Each set creates 6 users for exercising `get_queryset` permission branches: 1 staff, 1 with no perms, 4 per-model `view_*` holders. All share password `admin`; superusers are never deleted.

```shell
uv run python examples/fakeshop/manage.py create_users      # 1 set (6 users)
uv run python examples/fakeshop/manage.py create_users 3    # 3 sets (18 users)
uv run python examples/fakeshop/manage.py delete_users all
uv run python examples/fakeshop/manage.py delete_users 5
```

### Sharded mode (multi-DB)

An additive two-alias layout for exercising multi-database scenarios, toggled with `FAKESHOP_SHARDED=1`:

```shell
# Materialize the secondary shard SQLite file with the default small seed (idempotent)
FAKESHOP_SHARDED=1 uv run python examples/fakeshop/manage.py seed_shards
```

`db_shard_b.sqlite3` is a tracked fixture. The stress seed below creates roughly a million catalog rows and rewrites that file, so run it only against a scratch copy (`DJANGO_STRAWBERRY_KANBAN_DB` repoints the default alias; copy the shard file aside as well):

```shell
FAKESHOP_SHARDED=1 uv run python examples/fakeshop/manage.py seed_shards --count 5000
```

`default` keeps pointing at `db.sqlite3` and `shard_b` adds `db_shard_b.sqlite3`, so one dev workflow populates the default alias either way. For the cooperation contract these shards run against — explicit `.using()` `_db` preservation, FK-id elision router hints, consumer `Prefetch(queryset=…)` alias round-trips onto a target type with no `get_queryset` hook, and strictness under non-default aliases — see [`GLOSSARY.md#multi-database-cooperation`][glossary-multi-database-cooperation].

## Using the package from a local checkout

To develop against a local checkout from another Django project, add `django-strawberry-framework` to that project's `pyproject.toml` dependencies, point it at the checkout, and run `uv sync`:

```toml
# In your project's pyproject.toml
[tool.uv.sources]
django-strawberry-framework = { path = "../django-strawberry-framework", editable = true }
```

## Where next

[`../TODAY.md`][today] is the current capability snapshot. [`GLOSSARY.md`][glossary] is the per-feature catalog of every shipped, planned, and deferred capability, deep-linkable by anchor (`GLOSSARY.md#filterset`). [`../KANBAN.md`][kanban] carries the roadmap, including the beta line still ahead — `FieldSet`, `Meta.search_fields` and full-text search, aggregates, mutation idempotency keys. [`../GOAL.md`][goal] is the destination and the migration-shape diffs against the two upstreams.

<!-- LINK DEFINITIONS -->

<!-- Root -->
[contributing]: ../CONTRIBUTING.md
[goal]: ../GOAL.md
[kanban]: ../KANBAN.md
[readme]: ../README.md
[today]: ../TODAY.md

<!-- docs/ -->
[glossary]: GLOSSARY.md
[glossary-apply-cascade-permissions]: GLOSSARY.md#apply_cascade_permissions
[glossary-async-queryset-completion]: GLOSSARY.md#async-queryset-completion
[glossary-auth-mutations]: GLOSSARY.md#auth-mutations
[glossary-connection-aware-optimizer-planning]: GLOSSARY.md#connection-aware-optimizer-planning
[glossary-connection-scoped-revocation]: GLOSSARY.md#connection-scoped-revocation
[glossary-debug-toolbar-middleware]: GLOSSARY.md#debug-toolbar-middleware
[glossary-djangoconnectionfield]: GLOSSARY.md#djangoconnectionfield
[glossary-djangodebugextension]: GLOSSARY.md#djangodebugextension
[glossary-djangoformmutation]: GLOSSARY.md#djangoformmutation
[glossary-djangographqlprotocolrouter]: GLOSSARY.md#djangographqlprotocolrouter
[glossary-djangographqlview]: GLOSSARY.md#djangographqlview
[glossary-djangolistfield]: GLOSSARY.md#djangolistfield
[glossary-djangomodelformmutation]: GLOSSARY.md#djangomodelformmutation
[glossary-djangomutation]: GLOSSARY.md#djangomutation
[glossary-djangonodefield]: GLOSSARY.md#djangonodefield
[glossary-execution-resource-policy]: GLOSSARY.md#execution-resource-policy
[glossary-filterset]: GLOSSARY.md#filterset
[glossary-graphqltestcase]: GLOSSARY.md#graphqltestcase
[glossary-listargumenterror]: GLOSSARY.md#listargumenterror
[glossary-metaglobalid_strategy]: GLOSSARY.md#metaglobalid_strategy
[glossary-metanullable_overrides]: GLOSSARY.md#metanullable_overrides
[glossary-metaprimary]: GLOSSARY.md#metaprimary
[glossary-multi-database-cooperation]: GLOSSARY.md#multi-database-cooperation
[glossary-only-projection]: GLOSSARY.md#only-projection
[glossary-optimizerhint]: GLOSSARY.md#optimizerhint
[glossary-orderset]: GLOSSARY.md#orderset
[glossary-paginationargumenterror]: GLOSSARY.md#paginationargumenterror
[glossary-per-operation-extension-isolation]: GLOSSARY.md#per-operation-extension-isolation
[glossary-plan-cache]: GLOSSARY.md#plan-cache
[glossary-queryset-diffing]: GLOSSARY.md#queryset-diffing
[glossary-relay-node-integration]: GLOSSARY.md#relay-node-integration
[glossary-sealed-execution-queryset]: GLOSSARY.md#sealed-execution-queryset
[glossary-serializermutation]: GLOSSARY.md#serializermutation
[glossary-testclient]: GLOSSARY.md#testclient

<!-- docs/SPECS/ -->

<!-- docs/builder/ -->

<!-- django_strawberry_framework/ -->

<!-- tests/ -->

<!-- examples/ -->
[fakeshop-readme]: ../examples/fakeshop/README.md

<!-- scripts/ -->

<!-- .venv/ -->

<!-- External -->
[django-csrf]: https://docs.djangoproject.com/en/5.2/howto/csrf/
[django-deploy-checklist]: https://docs.djangoproject.com/en/5.2/howto/deployment/checklist/
[django-security-policy]: https://docs.djangoproject.com/en/5.2/internals/security/#code-under-test-must-feasibly-exist-in-a-django-project
[django-test-client-csrf]: https://docs.djangoproject.com/en/5.2/topics/testing/tools/#the-test-client

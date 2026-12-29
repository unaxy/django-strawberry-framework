# Spec: Secure output and error defaults — drop the filesystem path, fail the debug extension closed, mask production errors

Targeted at `0.0.14` (card [`DONE-048-0.0.14`][kanban]), one of four security cards on
that line beside [`spec-046`][spec-046] (transport security), [`spec-047`][spec-047] (the
execution resource policy), and [`spec-049`][spec-049] (dependency and CI hardening). It
makes three defaults safe: generated file output publishes no absolute server path, the
debug extension fails closed under `DEBUG=False`, and `DjangoSchema` masks unexpected
exceptions in production.

Rejected alternatives live in the companion
[`spec-048-secure_output_defaults-0_0_14-rationale.md`][rationale].

**This card contains an intentional, documented alpha breaking change**
([Decision 4](#decision-4--the-break-is-justified-and-carries-a-one-line-migration)): the
`path` field is absent from every generated file and image output in the default schema.
The package's documented API freeze begins at `1.0.0`, and correcting a confirmed
security-boundary default during alpha outranks migration convenience, as it did for
cards 046 and 047.

Status: **SHIPPED — all five slices are built and released.** The `Status:` line is the
completion source of truth (the shipped-spec convention); the Slice checklist boxes below
stay unticked.

**Version boundary** (see
[Decision 12](#decision-12--the-version-bump-belongs-to-the-joint-cut)): this card owns no
version state.

## Key glossary references

Terms this spec relies on (statuses per [`docs/GLOSSARY.md`][glossary]):

- [`DjangoFileType`][glossary-djangofiletype], [`DjangoImageType`][glossary-djangoimagetype]
  — the generated file/image output objects whose default field set loses `path`.
- [Specialized scalar conversions][glossary-specialized-scalar-conversions],
  [Scalar field conversion][glossary-scalar-field-conversion] — the conversion surface that
  picks which of those objects a `FileField` / `ImageField` column renders as.
- [`Upload` scalar][glossary-upload-scalar] — the write-side counterpart; unchanged here,
  named so the two halves of the file surface are not confused.
- [`DjangoType`][glossary-djangotype], [`Meta.model`][glossary-metamodel],
  [`Meta.fields`][glossary-metafields], [`Meta.exclude`][glossary-metaexclude] — the type
  declaration the opt-in key joins.
- [`Meta.nullable_overrides`][glossary-metanullable_overrides],
  [`Meta.required_overrides`][glossary-metarequired_overrides] — the exact validation
  precedent the opt-in `Meta` key copies, field for field.
- [`ConfigurationError`][glossary-configurationerror] — the typed build-time failure for an
  invalid opt-in target.
- [Relation handling][glossary-relation-handling],
  [Definition-order independence][glossary-definition-order-independence],
  [`finalize_django_types`][glossary-finalize_django_types] — the build pipeline the
  opt-in threads through.
- [`DjangoDebugExtension`][glossary-djangodebugextension],
  [Developer-only debug posture][glossary-developer-only-debug-posture],
  [Debug payload availability][glossary-debug-payload-availability],
  [Debug SQL row][glossary-debug-sql-row],
  [Debug exception row][glossary-debug-exception-row],
  [Django debug-cursor capture][glossary-django-debug-cursor-capture],
  [Reference-counted cursor coordinator][glossary-reference-counted-cursor-coordinator],
  [Bounded query-log rollover][glossary-bounded-query-log-rollover],
  [Async SQL-capture boundary][glossary-async-sql-capture-boundary] — the diagnostic
  subsystem that carries a gate and a set of caps.
- [Masking-extension ordering][glossary-masking-extension-ordering] — the rule
  that the debug extension must tear down before any masking extension; the error
  policy has to obey it from the other side.
- [Response-extension merge semantics][glossary-response-extension-merge-semantics],
  [Response-extensions debug middleware][glossary-response-extensions-debug-middleware],
  [Graphene debug migration][glossary-graphene-debug-migration] — the contracts of the
  debug payload that the caps must not break.
- [Debug-toolbar middleware][glossary-debug-toolbar-middleware] — the separate server-side
  toolbar; it does not read the debug payload.
- [Strawberry extension lifecycle][glossary-strawberry-extension-lifecycle],
  [Per-operation extension isolation][glossary-per-operation-extension-isolation] — the
  construction and per-request semantics both gates depend on.
- [Execution resource policy][glossary-execution-resource-policy],
  [`ResourcePolicy`][glossary-resourcepolicy],
  [`DjangoResourcePolicyExtension`][glossary-djangoresourcepolicyextension] — the
  policy-object precedent this card copies for errors, down to the settings key shape and
  the auto-install seam.
- [`FieldError` envelope][glossary-fielderror-envelope] — the validation surface that is
  `data`, not `errors`, and is therefore untouched by masking.
- [Per-field permission hooks][glossary-per-field-permission-hooks] — the planned read gate,
  rejected as an alternative for the path opt-in.
- [`SerializerMutation`][glossary-serializermutation],
  [`DjangoMutation`][glossary-djangomutation],
  [`DjangoModelFormMutation`][glossary-djangomodelformmutation] — the write surfaces whose
  deliberate rejections must survive the mask.
- [`SyncMisuseError`][glossary-syncmisuseerror] — the multiple-inheritance precedent (a
  package error that is also a built-in exception type) `ResourceLimitExceeded` follows to be
  both a package error and a `GraphQLError`.
- [`request_from_info`][glossary-request_from_info] — the info-to-request seam an
  extension would use if it ever needed the request; neither extension here reads it.
- [`TestClient`][glossary-testclient], [Probe URLconf][glossary-probe-urlconf],
  [`seed_data`][glossary-seed_data],
  [Live-first coverage mandate][glossary-live-first-coverage-mandate] — the test tiers and
  disciplines that decide where each regression lives.
- [Joint version cut][glossary-joint-version-cut] — the release rule that owns the version
  bump, never this card's slices.

Terms this spec adds to the glossary:
[`Meta.filesystem_path_fields`][glossary-metafilesystem_path_fields] (the opt-in key),
[`DjangoFilePathType`][glossary-djangofilepathtype] and
[`DjangoImagePathType`][glossary-djangoimagepathtype] (the two opt-in output types),
[`ErrorPolicy`][glossary-errorpolicy] (the policy object),
[`DjangoErrorPolicyExtension`][glossary-djangoerrorpolicyextension] (the masking
extension), the Production error policy, Structural error classification, Correlation
identifier, Debug fail-closed gate, and Debug payload caps entries, and a gate paragraph
folded into the existing
[`DjangoDebugExtension`][glossary-djangodebugextension] and
[Developer-only debug posture][glossary-developer-only-debug-posture] entries.

## Slice checklist

Each top-level item maps to one commit / PR.

- [ ] **Slice 1 — the safe file default and its opt-in**
      `types/converters.py`: `path` leaves [`DjangoFileType`][glossary-djangofiletype] /
      [`DjangoImageType`][glossary-djangoimagetype] for a private
      `_FileSystemPathFields` mixin, composed into two public
      `DjangoFilePathType` / `DjangoImagePathType`; `convert_field_output` takes
      `expose_filesystem_path=`. `types/base.py`: the `Meta.filesystem_path_fields`
      snapshot, its validation, and the frozenset threaded into `_build_annotations`.
- [ ] **Slice 2 — the debug extension fails closed and bounds its payload**
      `extensions/debug.py`: the keyword-only `allow_unsafe_production` acknowledgement,
      the `settings.DEBUG` gate that makes the extension inert, the one warning, and the six
      module-level payload caps behind one shared truncation helper.
- [ ] **Slice 3 — the production error policy**
      `error_policy.py` (`ErrorPolicy`, `DEFAULT_ERROR_POLICY`, `resolve_error_policy`),
      `conf.py::error_policy_setting()` and `ERROR_POLICY_KEY`,
      `extensions/error_policy.py::DjangoErrorPolicyExtension`, and the
      `DjangoSchema(error_policy=…)` resolution with the extension first in every
      operation's chain.
- [ ] **Slice 4 — tests across the three trees**
      Live rows in `examples/fakeshop/test_query/`, package rows in `tests/`, and the
      per-app rows the SDL and settings-override probes need.
- [ ] **Slice 5 — docs fold-in**
      `docs/GLOSSARY.md`, `docs/README.md`, `docs/TREE.md`, `README.md`, `TODAY.md`,
      and `KANBAN.md`.

## Problem statement

Three independent defaults each hand a client information the client was never meant to
have, and each of the three is safe only because someone remembered something.

**A generated file output must not publish an absolute server path by default.**
`FieldFile.path` is the absolute filesystem path. A `path` subfield on the default file
output would hand it, on every `FileField` and `ImageField` column of every
[`DjangoType`][glossary-djangotype] in every schema this package generates, to any client
that can reach the row — whenever the storage backend supports one. So the default
`DjangoFileType` and [`DjangoImageType`][glossary-djangoimagetype] carry no `path`; the
subfield is defined once on `types/converters.py::_FileSystemPathFields.path` and published
only by `types/converters.py::DjangoFilePathType` /
`types/converters.py::DjangoImagePathType`, which a column reaches by naming itself in
`Meta.filesystem_path_fields`. Row visibility still governs *which* file-bearing object a
client can reach, but an absolute deployment path is unnecessary metadata on top of that: it
leaks usernames, release directory names, container mount points, tenant layout, and
storage conventions, and it is exactly the material that turns a later traversal, template,
or logging defect into an exploitable one. The stored `name` can also expose a storage key,
but `name` is frequently application data a client legitimately renders, so it does not
justify the same unconditional removal — its sensitivity is documented instead.

**A diagnostic extension must not be armed in production by a single list entry.**
`extensions/debug.py::DjangoDebugExtension` publishes interpolated SQL parameter values,
exception types, exception messages, and tracebacks carrying server paths, and the
response containing them is routinely copied into logs, tickets, and error trackers. A
docstring warning never to enable it on an internet-facing schema is not a sufficient
guard for a response feature whose entire purpose is to publish secrets: the extension
itself has to consult `settings.DEBUG` and give a deployment one explicit place to state
intent. Its payload also has to be bounded, or a large operation's query log and exception
chain amplify into an enormous response.

**An unexpected exception's literal message must not reach the client.** graphql-core
returns unhandled resolver and hook exceptions verbatim unless something masks them, so
`ValueError("internal tenant secret /srv/private")` raised inside a resolver arrives at the
client with that message intact. On a plain Strawberry schema the remedy is opt-in
(`MaskErrors`, or a `Schema.process_errors` override). The package's *required* schema
class, [`DjangoSchema`][glossary-djangoschema], already centralizes mutation
integrity and the execution resource policy ([`spec-047`][spec-047]), so it is precisely the
place a production error policy belongs. A production deployment should not become unsafe
by forgetting one Strawberry extension.

The three share one root cause: **the safe behavior was available but optional, and the
default was the unsafe one.** In each case the correction is to move the safe behavior into
the default and make the unsafe behavior an explicit, auditable declaration.

## Current state

What this card builds on:

- `types/converters.py::_safe_file_attr` guards every storage-backed file attribute with a
  narrow `(ValueError, OSError, NotImplementedError)` catch, deliberately letting
  `SuspiciousFileOperation` propagate; `name` is read directly.
- `types/base.py` validates [`Meta.nullable_overrides`][glossary-metanullable_overrides]
  and [`Meta.required_overrides`][glossary-metarequired_overrides] in the `_ValidatedMeta`
  snapshot and threads both as frozensets into `_build_annotations`.
- `resource_policy.py` + `conf.py::resource_policy_setting()` are the shape for "one frozen
  policy dataclass, one thin settings reader, one resolve function with a three-level
  precedence ladder"; both policies delegate that contract to
  `utils/policies.py::resolve_policy`.
- `schema.py::DjangoSchema` resolves both policies once at construction and builds the enforcement
  extensions around the consumer's own on every operation (`DjangoSchema.get_extensions`).
- Every framework-owned client rejection is raised as a `graphql.GraphQLError` — the
  GlobalID rejections, `ResourceLimitExceeded`, the connection / keyset / filter
  rejections, and `mutations/resolvers.py`'s permission denial.

## Goals

1. **The default output is safe.** A schema built with no security-specific configuration
   publishes no absolute filesystem path, no diagnostic payload under `DEBUG=False`, and no
   unexpected exception's literal message.
2. **Every unsafe behavior remains reachable, but only by an explicit, auditable
   declaration** — a `Meta` key on the type, a constructor argument on the extension, or an
   error policy whose `enabled` is false. No package setting arms the path or the debug payload;
   the `ERROR_POLICY` setting can turn masking off for every `DjangoSchema` that passes no
   `error_policy=` argument.
3. **Deliberate client-facing errors keep their contract.** Parse errors, validation
   errors, [`FieldError` envelopes][glossary-fielderror-envelope], and every audited
   framework `GraphQLError` code survive the mask untouched.
4. **Fail closed, not fail loud.** A diagnostics misconfiguration must not become an
   outage; a masking policy must not become a way to hide a field's identity.
5. **One implementation per behavior**, shared by sync and async, by both WebSocket
   protocols, and by every transport — because each is applied in a `SchemaExtension`
   hook, at the schema's own return, or at type construction, never in a per-transport branch.
6. **The correlation identifier is the contract.** What reaches the client must be enough
   to find the exception in the log and nothing more.

## Non-goals

- **Removing `name` from the default file output.** `name` can expose a storage key, but it
  is regularly the value an application renders. Its sensitivity is documented in
  [`docs/GLOSSARY.md`][glossary]; it is not removed.
- **A general PII or field-level redaction framework.** This card removes one field that is
  never client data. A declarative "sensitive field" vocabulary is a much larger surface
  with its own directive and introspection questions.
- **Structured / JSON logging.** The correlation id goes to the package logger at `ERROR`
  with `exc_info`; how a deployment formats, ships, or indexes that record is the
  deployment's concern.
- **Error reporting integrations** (Sentry and friends). A consumer's own extension or
  logging handler already receives the exception; the package does not grow a vendor seam.
- **Rate-limiting or throttling the error path.** A masked error still logs; log volume is a
  deployment concern, tracked in
  [Risks and open questions](#risks-and-open-questions).
- **Bounding the debug payload by wall-clock or query time.** The caps here are structural
  (rows and characters).

## Borrowing posture

`strawberry-graphql-django` ships `DjangoFileType` with `name` / `path` / `size` / `url`
and `DjangoImageType` adding `width` / `height`; this package's shape was copied from it.
Continuing to copy it is exactly the finding: an upstream default is not a security
argument, and this package's whole positioning is that a Django-shaped default should be a
*safe* Django-shaped default. `graphene-django` exposes no structured file type at all, so
[Single-upstream parity][glossary-single-upstream-parity] already makes the field optional
rather than foundational. **The divergence is deliberate and is stated in the glossary
entry**, so a reader migrating from either upstream finds it rather than discovering it.

`graphene-django`'s `DjangoDebug` has no `DEBUG` gate either. Neither upstream ships a
production error policy; Strawberry ships `MaskErrors` as an optional extension.

What is borrowed:

- **The mechanism.** Both behaviors are `SchemaExtension` hooks, and the error policy's
  replacement error is an ordinary `GraphQLError`. Every transport already renders a
  `GraphQLError`, so no transport needs a translation layer; the masking still has to be applied
  at every seam that delivers a result (Decision 11).
- **`MaskErrors`' idea** that masking belongs in an `on_operation` teardown that rewrites
  `result.errors`.
- **The `ErrorPolicy` object's shape**, borrowed from this package's own
  [`ResourcePolicy`][glossary-resourcepolicy] rather than from an upstream: a frozen
  dataclass, a `resolve_*` function with a three-level precedence ladder, a thin `conf.py`
  reader, and a `DjangoSchema` argument resolved once at construction.

What is deliberately **not** borrowed: `MaskErrors`' all-or-nothing default predicate and
its silence, `Schema.process_errors` as the masking seam, and upstream's `path` field.
Why each was declined is in the [rationale][rationale].

## User-facing API

### Opting a column back into a filesystem path

```python
class DocumentType(DjangoType):
    class Meta:
        model = Document
        fields = ("id", "title", "attachment")
        # Loud, per-field, per-type. The generated `attachment` field becomes
        # `DjangoFilePathType` (or `DjangoImagePathType` for an ImageField),
        # which is `DjangoFileType` plus a `path` carrying a security warning
        # in its own field description.
        filesystem_path_fields = ("attachment",)
```

Accepted values are any non-string sequence or set (a `tuple`, `list`, `set`, or
`frozenset`) of column names selected by [`Meta.fields`][glossary-metafields] /
[`Meta.exclude`][glossary-metaexclude]. Anything else
— an unknown name, a name the type does not select, a column whose annotation or
`strawberry.field` the consumer already owns, or a non-file column (a relation target
included) — raises [`ConfigurationError`][glossary-configurationerror] naming the offending
field at type-construction time.

The resulting SDL:

```graphql
type DocumentType {
  id: Int!
  title: String!
  attachment: DjangoFilePathType
}

type DjangoFilePathType {
  name: String!
  size: Int
  url: String
  """
  SECURITY: the file's absolute path on the server filesystem. Opted in per column via Meta.filesystem_path_fields; it is deployment metadata, not client data. Null when the storage backend cannot produce one.
  """
  path: String
}
```

A schema that does not opt in emits `DjangoFileType` / `DjangoImageType`, which carry no
`path` field at all — not a nullable one, not a permission-guarded one. The field does not
exist in the SDL.

### Running the debug extension where `DEBUG` is false

```python
schema = DjangoSchema(
    query=Query,
    extensions=[
        # Default (and the only spelling most schemas should ever use): the
        # bare class. Inert whenever settings.DEBUG is false.
        DjangoDebugExtension,
    ],
)

controlled_diagnostic_schema = DjangoSchema(
    query=Query,
    extensions=[
        # The explicit acknowledgement. A factory, not an instance, so the
        # fresh-per-operation contract still holds.
        lambda: DjangoDebugExtension(allow_unsafe_production=True),
    ],
)
```

### The production error policy

```python
from django_strawberry_framework import DjangoSchema, ErrorPolicy

schema = DjangoSchema(
    query=Query,
    mutation=Mutation,
    error_policy=ErrorPolicy(message="Something went wrong. Please contact support."),
)
```

`error_policy=` also accepts a plain mapping applied over the package defaults, and
`error_policy={"enabled": False}` is the explicit opt-out.

```python
DJANGO_STRAWBERRY_FRAMEWORK = {
    "ERROR_POLICY": {
        "message": "An unexpected error occurred.",
        "correlation_extension_key": "correlationId",
    },
}
```

Precedence, highest first: the `DjangoSchema(error_policy=…)` argument, the setting, the
package defaults. The resolved policy is exposed as `schema.error_policy`.

### The masked error on the wire

```json
{
  "data": {
    "expensiveReport": null
  },
  "errors": [
    {
      "message": "An unexpected error occurred.",
      "path": [
        "expensiveReport"
      ],
      "locations": [
        {
          "line": 2,
          "column": 3
        }
      ],
      "extensions": {
        "correlationId": "9f2c41a07b1e4d5c8a3f6b2d0e7c15a4"
      }
    }
  ]
}
```

The matching server-side log record, at `ERROR` on the `django_strawberry_framework`
logger, carries the correlation id in its message text and the original exception as
`exc_info`.

## Architectural decisions

### Decision 1 — `path` leaves the safe default for two composed opt-in types

`types/converters.py` defines [`DjangoFileType`][glossary-djangofiletype] with `name`
(non-null) / `size` / `url`, and [`DjangoImageType`][glossary-djangoimagetype] subclassing
it with `width` / `height`. The single `path` resolver lives on a private
`@strawberry.type`-decorated mixin, `_FileSystemPathFields` (decorated because Strawberry
collects inherited fields only from bases carrying a type definition), and two **public**
output types compose it:

```python
class DjangoFilePathType(DjangoFileType, _FileSystemPathFields): ...
class DjangoImagePathType(DjangoImageType, _FileSystemPathFields): ...
```

Four properties follow, and each is load-bearing:

- **The field is gone from the SDL, not merely null.** A field that exists and always
  answers `null` still tells a client the concept exists, still appears in introspection,
  and is one line of "temporary" code away from answering. Absence is the only honest
  removal.
- **One `path` definition, not two.** The mixin means the resolver, its narrow storage
  guard, and its security description exist once. Two copies of a security-sensitive
  resolver drift, and the drift is silent.
- **The description is the warning.** The `path` field's own description states, in the
  SDL a consumer generates and reads, that this is the absolute filesystem path on the
  server and that it was opted into. The warning travels with the field.
- **The opt-in types subclass the safe ones in PYTHON**, so the shared members —
  `name` / `size` / `url`, plus `width` / `height` on the image pair — have exactly one
  definition and one set of resolvers, and a later improvement to the file surface reaches
  the opt-in shapes for free. This is a source-level property and nothing more: in the SDL
  the four types are four unrelated GraphQL objects, so a fragment whose type condition
  names `DjangoFileType` does **not** match a field typed `DjangoFilePathType`. That is
  what the migration note in
  [Decision 4](#decision-4--the-break-is-justified-and-carries-a-one-line-migration) means
  by "a client whose query names the type in a fragment condition updates that name";
  Python inheritance is not GraphQL subtyping, and only an `interface` would be.

*Alternatives rejected: see the [rationale][rationale] (deleting `path` entirely, a
nullable always-`None` `path`, a global settings flag, a permission class on the field).*

### Decision 2 — The opt-in is a per-field `Meta` key, validated exactly like the override sets

`Meta.filesystem_path_fields` is a `tuple` / `list` / `set` / `frozenset` of column names on a
[`DjangoType`][glossary-djangotype]. The opt-in is a `Meta` key rather than a server-only
field, because the `Meta` class is this package's entire consumer surface and a security
decision belongs where a reviewer already looks.

Threading mirrors [`Meta.nullable_overrides`][glossary-metanullable_overrides] and
[`Meta.required_overrides`][glossary-metarequired_overrides] field for field:

1. The `_ValidatedMeta` snapshot normalizes the declaration into a `frozenset[str]` through
   the same `_normalize_sequence_spec` helper both override sets use. That helper accepts
   any non-string `Sequence` **or** `Set` — every key routed through it names an unordered
   set of field names, and three of the four normalize to a `frozenset` on the next line, so
   refusing the literal a consumer would write for a set would be a shape gate contradicting
   its own semantics. A `str` stays refused (it is iterable, so one field name would be read
   as a sequence of single-character names). The helper takes the key's NAME and puts it in
   the rejection message, so a mistyped `filesystem_path_fields` is not reported against
   `Meta.exclude`.
2. A validation pass that is the structural sibling of the override sets' own
   (`types/base.py::_validate_filesystem_path_targets`, run at type creation after field
   selection) rejects an illegal path target, with four named failures, each raising
   [`ConfigurationError`][glossary-configurationerror] naming the offending field: **unknown
   name** (no such model field), **non-selected name** (excluded by
   [`Meta.fields`][glossary-metafields] / [`Meta.exclude`][glossary-metaexclude]),
   **consumer-authored column** (a consumer annotation or `strawberry.field` already owns
   that field's output type, so the opt-in could not take effect), and **non-file column**
   (any selected field whose output type is not a file/image object — which is how a
   relation target is refused too, since a `ForeignKey` / M2M has no file to publish).
   The first two reuse `_selected_meta_targets`, so their consumer-visible shape matches
   every other `Meta.*` target key; the last two are this key's own domain checks.
3. The frozenset threads into `types/base.py::_build_annotations` and on into
   `types/converters.py::convert_field_output(..., expose_filesystem_path=...)`, whose only
   job is to pick the path-bearing sibling type from a single mapping
   (`DjangoImageType -> DjangoImagePathType`, `DjangoFileType -> DjangoFilePathType`).

**Reusing the override-set precedent is not stylistic.** It means there is one place a new
`Meta` key's normalization lives, one place its per-target validation lives, and one place
the resulting frozenset enters annotation building. A parallel path would be the first
divergent `Meta`-key pipeline in the package.

**A build-time failure, not a runtime one**, as it is for the override sets:
a typo'd opt-in must not silently fail open into "no path" (invisible) or silently fail
closed into a crash on the first query (late). The type refuses to build and names the
field.

*Alternatives rejected: see the [rationale][rationale] (a schema-wide settings key, a
consumer-authored `strawberry.field` as THE answer, a marker on the Django model field, a
negative `Meta.hide_filesystem_path` key).*

### Decision 3 — Path failures stay narrow, and are never masked

`_safe_file_attr`'s catch is narrow — `(ValueError, OSError, NotImplementedError)` — and
`SuspiciousFileOperation` propagates. Nothing about the guard widens.

A guard that swallows the *failure* to compute a path is only defensible if the *success*
is also withheld; otherwise the package would treat the value as dangerous only when it
cannot produce it. The default therefore **withholds the successful path**, rather than
widening the guard to swallow more.

Widening the catch would be a strict regression. A broader `except Exception` around a
storage call hides a misconfigured backend, a credential failure, and a real bug behind a
`null`, which is precisely the shape the package refuses elsewhere. And the fields that
*remain* in the default — `size` and `url` — must keep degrading safely on a remote storage
backend that cannot answer, which the existing narrow guard already does and which the test
plan re-pins.

### Decision 4 — The break is justified, and carries a one-line migration

`path` is absent from every generated file and image output in the default schema. This is
a compatibility break for any client selecting it.

It is justified on the same terms cards 046 and 047 used: the API freeze begins at `1.0.0`;
an absolute server path in the default output is a security-boundary defect; the break is
discovered at schema build or at query time as a clear "field does not exist" rather than as
silent behavior drift; and every shim that preserves a disclosure for one more release
preserves it on schemas that never asked for it.

The migration note is one line of `Meta` and one SDL type rename:

```python
class DocumentType(DjangoType):
    class Meta:
        model = Document
        fields = ("id", "title", "attachment")
        # NEW: restores `path`
        filesystem_path_fields = ("attachment",)
```

with the consequence that `attachment`'s type name in the SDL becomes
`DjangoFilePathType` (or `DjangoImagePathType`). A client whose query names the type in a
fragment condition or an inline fragment updates that name; a client that only selects
fields does not change at all. The note lives in `docs/README.md`, where a migrating reader
is already looking.

*Alternatives rejected: see the [rationale][rationale] (a warning deprecation release, a
settings flag restoring the old default, narrower path-less siblings beside an unsafe
default).*

### Decision 5 — The debug extension fails CLOSED under `DEBUG=False`, by going inert

[`DjangoDebugExtension`][glossary-djangodebugextension] takes one keyword-only argument:

```python
def __init__(self, *, allow_unsafe_production: bool = False) -> None: ...
```

Keyword-only, defaulted to the safe value. Strawberry constructs a bare class entry with
**zero arguments**, so the ubiquitous spelling `extensions=[DjangoDebugExtension]` gets the
safe default for free — the safe path requires no consumer action, which is the property
that makes it a default rather than a suggestion. The documented acknowledgement spelling is
a factory:

```python
extensions=[lambda: DjangoDebugExtension(allow_unsafe_production=True)]
```

**The acknowledgement must be a real `bool`, and a non-bool is a
[`ConfigurationError`][glossary-configurationerror] at construction** — never a truthiness
test. Every string a deployment plausibly reaches for here is TRUTHY: an environment
variable read straight through, `"false"`, `"0"`, `"no"`. Interpreting one would ARM the
production disclosure in the very act of refusing it, which is the worst available failure
mode for the gate that decides whether a response carries unmasked tracebacks and
interpolated SQL. This is `ErrorPolicy.__post_init__`'s rule applied to the same kind of
flag, and it fails at construction — so a schema carrying a misspelled acknowledgement
fails when the engine builds the per-operation instance rather than answering that
operation with the disclosure.

A factory, not a pre-built instance, so the fresh-per-operation contract
([Per-operation extension isolation][glossary-per-operation-extension-isolation]) still
holds. The validated acknowledgement is the instance's `allow_unsafe_production`
attribute, set at construction.

At operation start the extension reads `django.conf.settings.DEBUG`. When it is anything but
the boolean `True` and the disclosure is not acknowledged, the extension is **INERT**: it
acquires no debug cursor, takes no query-log snapshot, builds no payload, and `get_results()`
returns `{}`. It also logs **one** warning through the package logger, naming the schema
misconfiguration, so the condition is discoverable in a log rather than only as an absent key.

Inertness is chosen carefully, and each half matters:

- **It is fully inert, not merely payload-suppressed.** Building the payload and then
  discarding it would still force `force_debug_cursor` on every connection, which changes
  the database wrapper's behavior and costs memory on the query log for an operation that
  will publish nothing. The gate belongs before the acquisition, not after it.
- **It reads `DEBUG` at operation start, not at import.** `settings.DEBUG` is legitimately
  overridden per test and per settings module, and an import-time read pins whichever value
  happened to be live when the module first loaded.

*Alternatives rejected: see the [rationale][rationale] (raising at operation start — a
denial-of-service lever, refusing at schema construction, a global settings key, gating on
a package-owned production flag instead of `DEBUG`).*

### Decision 6 — Deterministic, marked payload caps as module constants

`extensions/debug.py` carries six module-level constants, and no settings key:

| Constant | Value | Bounds |
|---|---|---|
| `_MAX_SQL_ROWS` | `100` | SQL rows admitted to the payload. |
| `_MAX_EXCEPTION_ROWS` | `25` | Exception rows admitted to the payload. |
| `_MAX_SQL_TEXT_CHARS` | `4096` | Characters of one serialized SQL statement. |
| `_MAX_EXCEPTION_MESSAGE_CHARS` | `4096` | Characters of one exception message. |
| `_MAX_EXCEPTION_STACK_CHARS` | `16384` | Characters of one serialized traceback. |
| `_MAX_PAYLOAD_TEXT_CHARS` | `262144` | Summed characters of the admitted rows' variable-length STRING values. |

**No settings key**, per [`AGENTS.md`][agents]: a bound on a development-only diagnostic that
nobody has asked to tune does not need a public knob, and adding one preemptively is what
that rule forbids. The caps are not configurable
([Decision 13](#decision-13--what-the-masking-rule-does-not-reach)).

Truncation is **deterministic and marked**:

- An over-long string is cut to its first N characters and suffixed with the single shared
  literal `_TRUNCATION_MARKER = "... [truncated]"`. One literal, one helper, so a consumer
  can detect truncation with one comparison rather than three.
- **Rows beyond the row cap are dropped from the TAIL.** The earliest queries are the ones
  that explain how the operation started, and a diagnostic that keeps only the last hundred
  of a thousand queries tells you about the symptom rather than the cause.
- **Admission also stops once the running character total would exceed
  `_MAX_PAYLOAD_TEXT_CHARS`**, so a payload cannot be enormous through many rows that each
  fit their own cap. The constant is named for what it measures: the summed length of the
  rows' variable-length string values. It is deliberately **not** a ceiling on the encoded
  payload's byte size — the fixed cost of keys, quoting, separators, and numeric values is
  excluded, because that cost belongs to the wire encoder rather than to the diagnostic, and
  counting it would move the budget whenever the encoder moved. The variable text is the
  part an operation can inflate without bound, and that is the part this bounds.
- **The budget is spent on EXCEPTION rows before SQL rows**, which is a second ordering,
  independent of the row-count cap's keep-the-earliest rule. A failing operation whose
  tracebacks exhaust the budget therefore publishes no SQL at all: the exception rows are
  the ones that explain the failure the reader came for.

**Both lists remain always present**, even when empty and even when every row was dropped.
The wire contract established by spec-044 — `debug.sql` and `debug.exceptions` are lists —
is unchanged, so [Response-extension merge semantics][glossary-response-extension-merge-semantics],
the [Response-extensions debug middleware][glossary-response-extensions-debug-middleware],
and the [Graphene debug migration][glossary-graphene-debug-migration] mapping all keep
working against a capped payload.

**The ordering rule is contractual: the text cuts and the shared budget apply AFTER
serialization and BEFORE the payload is stashed**, in one shared helper that both the SQL and
the exception paths call. The row counts also bind earlier, at collection
(`django_strawberry_framework/extensions/debug.py::_collect_exceptions` and
`django_strawberry_framework/extensions/debug.py::_query_log_entries_since`), so a row past a
count is never serialized. Truncating
before serialization would mean truncating a structure rather than a string and would give
the two paths different definitions of "too long"; truncating after the stash would mean the
uncapped payload existed in memory, which is the thing being bounded. One helper means the
two paths cannot drift on marker text, cut position, or the running total.

### Decision 7 — `DjangoSchema` gets a first-class production error policy, shaped like the resource policy

Four surfaces, each mirroring a resource-policy one:

- **`django_strawberry_framework/error_policy.py`** owns a frozen dataclass:

  ```python
  @dataclass(frozen=True)
  class ErrorPolicy:
      enabled: bool = True
      message: str = "An unexpected error occurred."
      correlation_extension_key: str = "correlationId"
  ```

  whose `__post_init__` refuses a non-`bool` `enabled` and an empty or non-`str` `message` /
  `correlation_extension_key` (exact type tests). It exports `DEFAULT_ERROR_POLICY`.
  That value is the fallback for construction with no override and for standalone extensions without
  an `ErrorPolicy` on their schema. `resolve_error_policy(explicit)` shares
  `resource_policy.py::resolve_resource_policy`'s contract through
  `utils/policies.py::resolve_policy`: the `DjangoSchema(error_policy=…)` argument >
  `DJANGO_STRAWBERRY_FRAMEWORK["ERROR_POLICY"]` > package defaults, an instance from either
  slot used as it stands and a mapping applied over the defaults, with an
  unknown key raising [`ConfigurationError`][glossary-configurationerror] naming it.
- **`conf.py::error_policy_setting()`** with `ERROR_POLICY_KEY = "ERROR_POLICY"` — a thin
  reader that validates nothing, exactly like `resource_policy_setting()`. `conf.py` stays a
  reader; the policy object owns every domain check.
- **`extensions/error_policy.py::DjangoErrorPolicyExtension`** performing the masking, plus
  the module-level helpers every seam shares: `mask_execution_result` (classify, replace),
  `masking_is_active` (the `enabled` / `DEBUG` gate), `is_maskable_result` (the shape gate),
  and `schema_error_policy` (read a schema's policy). The policy read is **`isinstance`-guarded**, as
  `extensions/resource_policy.py::DjangoResourcePolicyExtension._resolved_policy` guards its
  own: a schema carrying something that is not an `ErrorPolicy` — or none, as a plain
  `strawberry.Schema` a consumer wired the extension into by hand — falls back to the
  package's own masking policy, `DEFAULT_ERROR_POLICY`, rather than being read for
  truthiness, which could silently disable masking.
- **`schema.py::DjangoSchema.__init__`** takes
  `error_policy: ErrorPolicy | Mapping[str, object] | None = None`, resolves it once at
  construction, and exposes it as `schema.error_policy` — a read-only attribute, so assigning
  it raises `AttributeError`.

**Resolved once at construction** so an invalid policy fails when the schema is built rather than
on the first request that happens to raise. **Frozen** so a resolver holding the policy cannot
loosen it. **Mirroring the resource policy exactly** so the package has one policy-object
idiom rather than two similar ones — a future third policy has an obvious shape, and a
reader who has understood one has understood all of them.

**The masking authority is the schema's, never an `extensions=` entry.** `DjangoSchema`
builds a fresh `DjangoErrorPolicyExtension` for every operation from its error policy
(`DjangoSchema.get_extensions`), so the opt-out is always a resolved policy whose `enabled` is false, from the
`DjangoSchema(error_policy={"enabled": False})` argument or, when that argument is omitted, from
the `ERROR_POLICY` setting, never from an `extensions=` entry. It keeps the extension in the
chain and makes every masking seam a no-op. A `DjangoErrorPolicyExtension` class or instance supplied in
`extensions=` declares the schema-owned masker. The schema drops the direct entry, installs
its own masker and preserves the relative order of consumer entries. A subclass or a factory
that resolves to the masker stays behind the schema's own as an ordinary consumer entry.
The same rule governs
[`DjangoResourcePolicyExtension`][glossary-djangoresourcepolicyextension] ([`spec-047`][spec-047]).

*Alternatives rejected: see the [rationale][rationale] (a boolean `mask_errors=True`, a
settings-key-only configuration, validating in the settings reader instead of the
dataclass).*

### Decision 8 — The classification rule is STRUCTURAL, not an allowlist

In the extension's `on_operation` teardown, each error on the result is classified by
**shape**, not by code:

| Condition | Verdict |
|---|---|
| `error.original_error is None` | Nothing is wrapped: a parse or validation error, a request error graphql-core builds itself, or a `GraphQLError` an extension raised or reported. **Untouched.** |
| `isinstance(error.original_error, GraphQLError)` | A deliberate client-facing error. **Untouched**, unless it is graphql-core's refusal of a value a field's code gave it: **Masked** (below). |
| anything else | Unexpected. **Masked.** |

**The rule reads through graphql-core's `located_error` wrapping, which is what makes it
cover the COMPLETION phase and not merely the resolve phase.** Every plain exception graphql-core
surfaces from a field arrives as a `GraphQLError` whose `original_error` is that exception —
whether it escaped the resolver, escaped an awaited value, or was raised while *completing*
the resolved value: non-nullable `null` propagation, list-item completion, a custom scalar's
`serialize`. So a resolver failure that reaches the client through completion is still an
unexpected plain exception here and is still masked, and graphql-core's own completion
`TypeError` is masked for the same structural reason. A masked surface with
a hole shaped like the completion phase would look identical to a correct one on every
resolve-phase test, so the completion shapes carry live rows of their own.

**graphql-core's own refusal of a resolved value is masked.** graphql-core quotes a value its
output type refuses (a stored choice the enum does not declare, an integer past 32 bits, text or
`NaN` for a number, a row of another type, a subscription's return value that is no stream) in a
`GraphQLError` of its own, and nobody wrote that message for the client. The frame that raised the error tells it from a deliberate one
(`extensions/error_policy.py::_is_engine_refusal`): graphql-core's enum, built-in scalars and
execution modules raise refusals, also when a consumer's scalar or resolver called them. The
client keeps `path` and `locations`, and the value is in the log record alone. Untouched are a
`GraphQLError` consumer code raised while the value completed (a custom scalar's `serialize`, the
resolved iterable, an object's `__str__`, a `resolve_type`), one the resolver returned, one
consumer code built over a refusal (it carries the refusal as its `original_error`), and an
argument or directive graphql-core refuses, which describes the client's own
document, unless the refusal quotes a scalar's plain exception (below). The rule reads the
error alone, so it costs a request nothing until a field fails, and it holds on a plain
`strawberry.Schema` with the extension as on `DjangoSchema`, under any execution context.

graphql-core itself builds an error over a refusal in two places, a field's error and the report
of a refused variable, and quotes the refusal in both. Nobody chose those words either, so the
rule reads through both (`extensions/error_policy.py::_is_reworded`). The report counts as
graphql-core's when it points at the variable's definition. When a resolver raises the report of
an operation it ran, a field's code gave that operation the value, so the error is masked, but for
the refusals [Decision 13](#decision-13--what-the-masking-rule-does-not-reach) names. Words an
author put over the report, or a scalar inside it, are kept. An author's error that has the
report's `nodes`, and the report or the report's own `original_error` as its `original_error`, has
the report's shape and is masked where the report is; without `nodes=` its words are kept.

Because of that wrapping, a plain exception escaping a field never reaches the
`original_error is None` row. That row holds parse and validation errors, the request-level
errors graphql-core builds itself (an exceeded variable-coercion error limit, for example), and
a `GraphQLError` an extension raises or reports, a document over a resource bound included.
On the async paths a parse or validation failure
reaches the teardown as a strawberry `PreExecutionError` (which IS an `ExecutionResult`, so the
shape gate admits it); on the sync path it arrives as a plain strawberry `ExecutionResult`.

**A refused variable or argument is classified by the error inside graphql-core's wrapper.**
graphql-core reports a variable it cannot coerce as `Variable '$v' has invalid value: ...`, a
`GraphQLError` whose `original_error` is the `GraphQLError` that value coercion produced. An
argument refused only when its field executes, as an object literal holding a variable can be,
is reported as `Argument 'a' has invalid value: ...`, and the field's error stands around that
refusal the same way. Nobody raised either outer error deliberately, so the table reads the
inner one (`extensions/error_policy.py::_raised_error`). A scalar whose `parse_value` raises a plain
exception is therefore masked on both routes exactly as it is by literal, and the log record
carries that exception. The refusal of an argument is told from a `GraphQLError` consumer code
built by the frame of graphql-core's argument coercion that raised it
(`extensions/error_policy.py::_is_argument_refusal`). A scalar that raises `GraphQLError` keeps
its message on every route, which is how a scalar speaks to the client; the package's own
`BigInt` does so. The exception is a `GraphQLError` that carries a plain exception as its
`original_error`, which may be masked by the third row: raised `from` that exception instead, it
keeps its message.

The second row is the whole decision. **Every framework rejection in this package is
a `GraphQLError`** — the GlobalID rejections (`GLOBALID_INVALID`), `ResourceLimitExceeded`
(`RESOURCE_LIMIT_EXCEEDED`, which multiple-inherits `GraphQLError` on the
[`SyncMisuseError`][glossary-syncmisuseerror] precedent), the connection / keyset pagination
argument rejections (`PAGINATION_INVALID`), the other connection / keyset / filter rejections,
and `mutations/resolvers.py`'s `"Not authorized to ..."` permission denial. A
consumer who raises a `GraphQLError` from their own resolver is making the identical
statement: *this message is for the client*. So the rule is not a heuristic about this
package's internals; it is the GraphQL type system's own way of saying "client-facing".

The rule is structural rather than a curated `extensions.code` allowlist because an
unmaintained allowlist masks the next deliberate rejection, a consumer's own `GraphQLError`
included. **The structural rule needs no registration step, and it still masks a plain
exception.** *The full comparison is
in the [rationale][rationale].*

[`FieldError` envelopes][glossary-fielderror-envelope] need no rule at all: a validation
failure from a form or serializer mutation is returned in `data` as a structured payload,
not raised as an error. They are untouched **by construction**, and this is stated so a
future reader does not add a redundant carve-out for them. What a message in one may quote
is the write flavor's rule: an update's form error never quotes a stored value the request did
not send (spec-038 Decision 8).

*Alternatives rejected: see the [rationale][rationale] (a curated `extensions.code`
allowlist, a module-prefix check on the spoofable `__module__`, an opt-in exception base
class).*

### Decision 9 — Masking is gated on `DEBUG`, and the correlation id is what reaches the client

**When `settings.DEBUG` is the boolean `True` the policy is a pass-through.** Development
keeps its real messages; a masked stack trace in a developer's browser is a worse day for
everyone and teaches the developer to disable the policy wholesale. Read at operation time,
for the same reason Decision 5 reads it there.

Under any other `DEBUG` value, while `policy.enabled` is true, each unexpected error is
**replaced**, not mutated, by a fresh error:

```python
GraphQLError(
    policy.message,
    nodes=error.nodes,
    source=error.source,
    positions=error.positions,
    path=error.path,
    original_error=None,
    extensions={policy.correlation_extension_key: correlation_id},
)
```

- **The original `nodes` / `source` / `positions` / `path` are retained.** A client still
  learns WHICH field failed, which is not sensitive — the schema is public and the client
  wrote the query. Dropping them turns every partial failure into an unattributable one and
  breaks client-side error-to-field mapping for no security gain.
- **`original_error=None`** so nothing downstream (another extension, a logger, a
  transport) can recover the message from the object that reaches the wire.
- **A fresh object, not an in-place edit**, because a `GraphQLError` mutated in place may
  still be referenced by whatever raised it, and because "replace the entry in
  `result.errors`" is a single, auditable operation.

**The id format is pinned: `uuid.uuid4().hex`** — 32 lowercase hex characters, no dashes,
grep-safe, log-safe, URL-safe, and safe to read aloud over a support call. Random rather
than derived: a hash of the message or the traceback would be an oracle, letting a client
distinguish two errors or confirm a guess about the exception text.

**One fresh id PER MASKED ERROR, not per operation.** A response carrying two unrelated
failures logs two exceptions; a single per-operation id would make the client's report
ambiguous about which of them they hit, which is the exact question the id exists to answer.

**The log destination is pinned**: the package logger `django_strawberry_framework` (the
`logger` declared in `django_strawberry_framework/_logger.py` and re-exported by the package
`__init__.py`), at `ERROR`, with `exc_info` set to the original exception, and **the
correlation id in the message text** so a deployment with plain-text logging and no structured
`extra` handling still resolves a client's report with one `grep`.

**Message configurability is pinned**: `ErrorPolicy.message`, settable through the schema
argument or the setting. A single stable string with **no interpolation** of the original
error, the exception type, or the field name — an interpolated message is a disclosure
channel wearing a template's clothes, and the whole card is about not having one.

*Alternatives rejected: see the [rationale][rationale] (Strawberry's `MaskErrors`,
overriding `Schema.process_errors`, a per-operation single id, omitting
`path` / `locations`, a counter or derived hash as the id).*

### Decision 10 — Extension ORDER is load-bearing, and the error policy is FIRST

Every operation's chain is `[DjangoErrorPolicyExtension, *consumer extensions,
DjangoResourcePolicyExtension, …]` (`schema.py::DjangoSchema.get_extensions`): the error policy at
**index 0**, the consumer's extensions in their own order behind it.

`on_operation` teardowns unwind **LIFO**, so the FIRST-listed extension tears down **LAST**.
Listing it first therefore guarantees the policy masks *after* everything else has had its turn —
critically, after [`DjangoDebugExtension`][glossary-djangodebugextension], which must read
`original_error` to build its exception rows and whose docstring already documents
"list after any masking extension"
([Masking-extension ordering][glossary-masking-extension-ordering]). It also runs after any
consumer masking extension, so a consumer's own policy sees the originals it expects.
A frame `Schema.stream` yields is the exception: it is masked in `on_stream_result`, whose hooks enter in
list order, so there every consumer hook reads the masked errors (Decision 11).

**The resource policy sits behind the consumer's extensions for the mirror-image reason.**
It does its work in the **setup** half — it gates a request before execution, and setup
runs in list order, so placing it after the consumer's extensions sets it up last. The
error policy does its work entirely in the **teardown** half, and teardown runs in reverse
list order, so placing it first tears it down last. **One rule states both: put the
extension where its own half of the lifecycle runs LAST**, because both policies are the
final word on their side of the operation.
`tests/test_error_policy.py::test_the_error_policy_extension_runs_first_in_every_chain`
pins both positions, so a future refactor that "tidies" them into a symmetric shape fails
loudly rather than silently un-masking the debug payload's exception rows.

*Alternatives rejected: see the [rationale][rationale] (appending for symmetry, documenting
the order for the consumer, masking in `get_results` or in the view).*

### Decision 11 — Sync/async parity comes from the hook; a STREAMED operation and a HOOK failure need their own seams

The teardown is **one synchronous generator** serving both execution colors — the engine
enters sync generator hooks on the async path too. This is the precedent
[`DjangoDebugExtension`][glossary-djangodebugextension] already set with its own
`on_operation`, and it is why there is exactly one masking implementation and no
color-specific branch to keep in step.

The single implementation handles both result shapes it can be handed: graphql-core's
`ExecutionResult` and Strawberry's `ExecutionResult` — the shared shape gate is
`is_maskable_result`, which every seam asks so none can drift on the question. Both
admitted shapes expose an `errors` sequence; the masking reads it, replaces the entries it
must, and the extension assigns the list back. A result that is `None` (what a
subscription with no event leaves), has no error list, or is not
an admitted shape is a no-op, and so is an empty list.

**One seam is not enough, because a response is not always one result.** A query or a
mutation answered through `schema.execute` produces exactly one already-torn-down
`ExecutionResult`, and final return follows extension result collection. A **streamed
operation** is not: a subscription delivers one `ExecutionResult` per EVENT through the
result source the transport iterates, and a query or mutation run over a streaming
transport (`graphql-transport-ws` dispatches EVERY operation type through `schema.stream`
from strawberry-graphql 0.319.0 on) has its single result yielded from *inside* the
operation lifecycle. Either way the operation teardown runs only when the operation
*ends* — so masking bolted to the teardown alone is a **complete no-op for every streamed
result**: the raw exception message is serialized and sent long before the teardown runs,
and the teardown then rewrites a result nobody reads. Transport parity is therefore NOT a
free structural property; it is a property of applying the policy at every seam that
delivers a result.

The second seam is Strawberry's own streaming hook,
`extensions/error_policy.py::DjangoErrorPolicyExtension.on_stream_result`. `Schema.stream`
brackets every frame it yields with `on_stream_result`, `subscribe` is a thin wrapper over
`stream`, and every streaming transport calls one of the two (both WebSocket protocols, and
the async view's `multipart-subscription` and `graphql-sse` transports), so one hook sees
every frame `Schema.stream` yields, on `DjangoSchema` and on a plain
`strawberry.Schema` that lists the extension. The hook masks each frame before the transport
renders it, through the same `mask_execution_result` the teardown uses: one classifier, one
replacement builder, three application sites. A raw graphql-core incremental-delivery frame
(`@defer` / `@stream`), which is neither `ExecutionResult` class (the initial frame has its own flat
`errors`, a later frame nests its errors inside its incremental payloads), is excluded by
`is_maskable_result` and passes through untouched; no
`DjangoSchema` operation produces one (Decision 13). Two further properties are pinned:

- **A streamed frame is masked IN PLACE.** The hook cannot replace the frame `Schema.stream`
  yields, so the masked error list is adopted onto it, and that frame is the engine's own
  `execution_context.result`. The operation teardown then finds only masked errors, so no
  error is masked or logged twice. The cost is ordering: on a streamed operation every
  consumer `on_stream_result` hook and every `on_operation` teardown reads the masked
  errors, not `original_error`; the `extensions` a frame carries, the
  [`DjangoDebugExtension`][glossary-djangodebugextension] payload included, are built before
  the hook runs.
- **The policy and the `DEBUG` pass-through are read per frame**, the same granularity the
  teardown reads them at.

A validation error before execution on a subscription (`PreExecutionError`, the operation-scoped `error`
frame) travels through the same seam and passes the classifier untouched, because a
validation error carries no `original_error`.

**Hook failures at the schema boundary.** On `execute` and `execute_sync`, Strawberry
can turn an exception escaping an extension hook into a result after the operation's
teardowns have finished. `schema.py::DjangoSchema._masked_return` applies the same policy
to the returned result. An already masked error has no `original_error`, so it keeps
its identity and correlation id.

Strawberry resolves the `extensions=` entries before that lifecycle starts, so a factory or
class entry that raises there has no hook to fail in. With masking active,
`schema.py::DjangoSchema.get_extensions` masks a plain exception raised there through
`schema.py::DjangoSchema._masked_escape`, and `execute`, `execute_sync` and a stream each
answer with that one result. A `GraphQLError`, or an exception under a pass-through policy,
propagates to the caller as raised.

For streams, `extensions/operation_state.py::_ResumedStream` forwards `asend`, `athrow`
and `aclose` to the source. With masking active, if a plain exception escapes while
producing the first frame, `schema.py::DjangoSchema._masked_escape` builds one
`PreExecutionError` through `_masked_return`. This frame skips `on_stream_result`.
An escaping `GraphQLError`, an exception after the first frame or an exception under
a pass-through policy propagates to the caller and ends the stream without a new error
entry. A plain `strawberry.Schema` with the exported extension lacks both schema checks.

A resolver error raised after the operation's result was built, during extension result
collection or an awaiting HTTP result hook, is absent from the published list.
`DjangoSchema` also masks at final return to cover hook-failure results. Masking keeps the
order of the errors, and leaves deliberate and already masked ones as they are; debug and
disabled policies remain pass-through. The standalone extension's documented
hook-failure limitation still applies.

*Alternatives rejected: see the [rationale][rationale] (the transport's frame writer, the
package consumer's result source, a schema subclass, accepting the gap for subscriptions, an
upper strawberry version bound instead of wrapping the renamed upstream seam).*

### Decision 12 — The version bump belongs to the joint cut

This card moves no version state. The release is single-sourced in
`django_strawberry_framework/__init__.py` `__version__`, which hatchling reads, and under the
[joint version cut][glossary-joint-version-cut] rule the bump and the release wording
belong to the cut, never to an individual card's slices. Slice 5 owns the documentation
fold-in only.

### Decision 13 — What the masking rule does not reach

**Decision.** The six consequences below follow from
[Decision 8](#decision-8--the-classification-rule-is-structural-not-an-allowlist)'s structural
rule and from where the masking hook is installed. Each is a boundary of the shipped contract
rather than a gap in it, and a later pass must not read one as an omission.

**An upstream rejection raised as a plain exception is masked; connection pagination is the
package's own.** The rule is structural rather than an allowlist: an error with no
`original_error`, or whose `original_error` is a `GraphQLError`, is left untouched, and anything else is masked
(a refused variable or argument is read through graphql-core's wrapper first, and graphql-core's
own refusal of a value a field's code gave it is masked, Decision 8). A library
below the package that rejects an input by raising a plain `ValueError` / `TypeError` therefore
reaches the client as `policy.message` plus a correlation id. Connection pagination arguments
do not take that path. The package validates every offset `after` / `before` / `first` /
`last` itself (`utils/connections.py::offset_engine_arguments`) before Strawberry's
`SliceMetadata.from_arguments` runs, so on the offset path the engine's own checks are never
reached, and the keyset fork applies the same bound check
(`utils/connections.py::assert_relay_pagination_bound`). Each rejection is raised as
`PaginationArgumentError`, a deliberate `GraphQLError`, so it passes the policy unmasked with
its message (the engine's wording, under the published argument name) and `extensions.code` `PAGINATION_INVALID`
(`utils/errors.py::PAGINATION_INVALID_ERROR_CODE`, set by the class so no raise site spells
it), as do the keyset codec's cursor rejection (`keyset.py::decode_keyset_cursor`) and the
package's `first` + `last` mutual-exclusivity guard (`utils/connections.py::guard_first_and_last`).
What the policy masks on a connection is only what did not come from that validation: an
exception from a consumer source or from row hydration, which the package never catches and
re-raises as client-facing text.

**A variable default first refused during execution travels as graphql-core words it.**
graphql-core coerces a variable's default when execution starts. Its message for a refused one
quotes the exception the scalar raised, and its error keeps no reference to that exception, so
the rule reads an error with nothing behind it and leaves it untouched. A default refused while
the document is validated is masked. Execution is the first to refuse one when the document was
not validated for this request, or when the scalar accepted the value at validation and refuses it
afterwards.

**A refusal the rule cannot recognize travels as graphql-core words it.** Decision 8 knows
graphql-core's refusal of a server value by two marks: it failed a field, so the error has a
`path`, and a frame of graphql-core raised it over that value. An error raised outside a field, by
a subscription's source or a hook, lacks the first. The error of an operation that server code ran
and raises again lacks the second when graphql-core only built the refusal (an input object of the
wrong shape), refused an argument during execution and quotes no scalar's plain exception in it, or
quotes such an exception in any other refusal. Each then has the shape of an error an author wrote
and is left untouched. Code that passes such an error on chooses what the client reads, by raising
a `GraphQLError` of its own.

**Strawberry's yielded frames use the extension on every transport.** The extension
masks them in `on_stream_result`, so a hand-built or injected
`GraphQLWSConsumer` and the async view's `multipart-subscription` and `graphql-sse`
transports are masked per frame exactly as the package router's consumer is. A plain
`strawberry.Schema` that does not list `DjangoErrorPolicyExtension` is masked on no
transport. Decision 11 describes the separate frame `DjangoSchema` can produce when a
hook fails before Strawberry yields its first frame.

**Incremental delivery is refused, not masked.** A `@defer` / `@stream` payload is delivered
after the one response the masking hook is installed on, so no seam here reaches it.
`DjangoSchema` therefore refuses a `config=` with Strawberry's
`enable_experimental_incremental_execution` set, raising `ConfigurationError` at construction
(`django_strawberry_framework/schema.py::DjangoSchema.__init__`), and no `DjangoSchema`
operation produces an incremental frame. The shape exclusion in `is_maskable_result` stays for
the frame type upstream's signatures still name; a consumer assembling a plain
`strawberry.Schema` around the exported extension with the flag on gets the errors of the
initial frame and of every deferred payload unmasked, the same boundary as a hook failure there.

**The debug payload caps are not configurable, and that is not an omission.**
[`AGENTS.md`][agents] pins the rule: add a settings key when the feature that needs it lands, not
in anticipation. A deployment wanting a different ceiling is a deployment running the debug
extension in production, which
[Decision 5](#decision-5--the-debug-extension-fails-closed-under-debugfalse-by-going-inert)
already refuses by default. Revisit only if a real consumer need appears — not because six module
constants look like they want a setting.

## Implementation plan

| Slice | Files | Delta |
|---|---|---|
| 1 | `types/converters.py` | `path` moves to `_FileSystemPathFields`; `DjangoFilePathType` / `DjangoImagePathType`; the safe-to-path type mapping; `convert_field_output(..., expose_filesystem_path=…)`. |
| 1 | `types/base.py` | `filesystem_path_fields` in the `_ValidatedMeta` snapshot and the `Meta`-key allowlist; the four-failure validation pass; the frozenset threaded into `_build_annotations`. |
| 1 | `__init__.py`, `types/__init__.py` | Exports for the two public opt-in output types. |
| 2 | `extensions/debug.py` | `__init__(*, allow_unsafe_production=False)`; the operation-start `settings.DEBUG` gate and its single warning; the six caps, `_TRUNCATION_MARKER`, and the one shared truncation/admission helper (`_apply_payload_caps`) that `_build_payload` runs over the serialized SQL and exception rows before the payload is stashed. |
| 3 | `error_policy.py` | `ErrorPolicy`, `DEFAULT_ERROR_POLICY`, `resolve_error_policy`, `new_correlation_id`. |
| 3 | `conf.py` | `ERROR_POLICY_KEY` and `error_policy_setting()`, a thin reader that validates nothing. |
| 3 | `extensions/error_policy.py` | `DjangoErrorPolicyExtension`: the teardown, the streamed-frame hook (`on_stream_result`), the structural classifier, the replacement builder, the log call, and the shared `mask_execution_result` / `masking_is_active` / `is_maskable_result` / `schema_error_policy` helpers. |
| 3 | `extensions/__init__.py`, `__init__.py` | Exports; the extension is root-exported because it is part of the default recipe. |
| 3 | `schema.py` | `DjangoSchema(error_policy=…)` resolved at construction, `schema.error_policy` (read-only), `get_extensions` (the error policy first), `_consumer_extension_entries` (a supplied masker dropped), and `_masked_return` on `execute` / `execute_sync`. |
| 4 | `examples/fakeshop/test_query/`, `examples/fakeshop/apps/*/tests/`, `tests/` | The rows in [Test plan](#test-plan). |
| 5 | `docs/GLOSSARY.md` (DB), `docs/README.md`, `docs/TREE.md`, `README.md`, `TODAY.md`, `KANBAN.md` (DB) | Fold-in and the migration note. |

## Helper-reuse obligations (DRY)

- **`_FileSystemPathFields` is the only `path` resolver.** No second definition, in the
  package or in the example project.
- **`_safe_file_attr` remains the only storage-attribute guard**, and the mixin uses it
  unchanged. A new file attribute does not get its own `try`.
- **The `_ValidatedMeta` normalization helper is the only `Meta`-sequence normalizer.**
  `filesystem_path_fields` uses the same `_normalize_sequence_spec` the override sets use.
- **One truncation helper** in `extensions/debug.py` owns the marker, the cut, and the
  running payload total. Neither serializer may open-code a `[:N]`.
- **`resolve_error_policy` mirrors `resolve_resource_policy`'s ladder**; neither carries a
  second precedence rule, and a future third policy copies the same shape.
- **`ErrorPolicy.__post_init__` is the only check on the policy's field values**;
  `utils/policies.py::resolve_policy` refuses an override of the wrong shape, a non-string key
  and an unknown key, and `conf.py::error_policy_setting` validates nothing.
- **`DjangoErrorPolicyExtension`'s classifier is one function**, and the replacement builder
  is one function, so the sync and async result shapes cannot diverge on either.
- **`mask_execution_result` is the ONLY application of the policy**, called by the operation
  teardown, by `extensions/error_policy.py::DjangoErrorPolicyExtension.on_stream_result`, and by
  `schema.py::DjangoSchema._masked_return`. No seam re-states the classification, the
  replacement shape, the correlation id, the `DEBUG` gate, or the shape gate — each calls
  `masking_is_active` for the gate and `is_maskable_result` for the shape.
- **[`request_from_info`][glossary-request_from_info] is the only info-to-request seam** if
  the extension ever needs the request; it does not re-derive one.

## Edge cases and constraints

- **Late resolver errors during async result-hook I/O.** A resolver error raised after the
  operation's result was built is not published, whatever the class of the earlier errors: no
  supported graphql-core release adds an error to a result it has returned. The policy keeps no
  copy of the list to guard against one.
- **A `FileField` on a model but not selected by [`Meta.fields`][glossary-metafields]** and
  named in `filesystem_path_fields` is a `ConfigurationError`, not a silent no-op — a
  declaration that does nothing is a bug the consumer wants to hear about.
- **An `ImageField` opted in** yields `DjangoImagePathType`, never `DjangoFilePathType`; the
  mapping is keyed on the resolved safe type, which the existing MRO walk already produced,
  so a consumer `ImageField` subclass follows automatically.
- **An empty `filesystem_path_fields = ()`** is legal and means exactly the default. It is
  not an error, so a configuration generator can emit the key unconditionally.
- **A remote storage backend that raises `NotImplementedError` for `path`** still degrades
  to `null` on an opted-in field, through the unchanged `_safe_file_attr`; `size` and `url`
  keep degrading on the retained fields.
- **`SuspiciousFileOperation` still propagates** from every file attribute, opted-in or not.
- **The example project's aggregate schema keeps `path` off every DEFAULT output**, which a
  live introspection probe over `/graphql/` proves: `DjangoFileType` / `DjangoImageType`
  publish no `path` field, and `MediaSpecimenType` keeps both of its columns on them. The
  opt-in is demonstrated in the SAME live schema rather than in a throwaway probe schema, by
  a second type over the same model — `MediaSpecimenWithPathType`, `primary = False`, naming
  `attachment` and deliberately NOT `image`. That is the stronger arrangement and it is what
  ships: the per-column claim is only worth anything against a schema where an un-opted
  column exists beside an opted-in one, and the live rows pin exactly that (`attachment` is
  `DjangoFilePathType` and resolves a real absolute path, `image` stays `DjangoImageType`,
  and the same request cannot even ask `MediaSpecimenType` for a path).
- **The debug extension under `DEBUG=False` with the acknowledgement** behaves exactly as
  under `DEBUG=True`, caps included. The acknowledgement suppresses the gate, not the caps.
- **The debug warning fires once per operation**, on the operation that was gated — not once
  per process. A per-process warning is invisible in a long-lived worker that started before
  the misconfiguration mattered.
- **A query or mutation that produces no SQL and no exceptions** still publishes both lists, empty,
  under `DEBUG=True`. Caps never remove a key.
- **No single row can be refused by the payload budget on its own.** The per-row limits
  bound one row's text to at most ~20K characters, an order of magnitude below
  `_MAX_PAYLOAD_TEXT_CHARS`, so "the first row already exceeds the budget" is unreachable by
  construction rather than a case with a fallback. Admission stops at the first row that
  would exceed the RUNNING total, which only a row with predecessors can do.
- **An error with `original_error` set to a `GraphQLError` that itself wraps a plain
  exception** is untouched: someone deliberately wrapped it and chose the outer message. The
  wrappers nobody chose are graphql-core's own around a refused variable or argument, which
  [Decision 8](#decision-8--the-classification-rule-is-structural-not-an-allowlist) reads through.
- **`policy.enabled = False`** leaves the extension in every operation's chain and its
  teardown a no-op, so the opt-out is a recorded decision rather than a missing extension.
- **A schema constructed with `DEBUG=True` and executed with `DEBUG=False`** masks, because
  the gate is read at operation time; a settings override in a test therefore takes effect
  without rebuilding the schema.
- **A correlation id is generated only for errors that are actually masked**, so an
  operation whose only failure was a deliberate rejection writes no masked-error record to the
  `django_strawberry_framework` logger (Strawberry's own `strawberry.execution` logger records
  execution errors, deliberate ones included).
- **A streamed operation's errors are masked PER YIELDED RESULT**, in
  `extensions/error_policy.py::DjangoErrorPolicyExtension.on_stream_result` — every
  subscription event on every streaming transport, and the single result of a query or
  mutation dispatched through `schema.stream` — each masked error with its own correlation
  id and its own log record. The operation teardown still runs at the operation's end, and
  by then it has nothing left to do — every result was masked in place on its way out
  (Decision 11). A frame `DjangoSchema` builds for a plain exception that escapes the stream
  before its first frame is masked by `schema.py::DjangoSchema._masked_return` instead.

## Test plan

Placement follows the [`AGENTS.md`][agents] test-placement and test-through-real-usage
rules and the [live-first coverage mandate][glossary-live-first-coverage-mandate]:
anything reachable through a real GraphQL query goes to `examples/fakeshop/test_query/`
over HTTP via [`TestClient`][glossary-testclient]; a [probe URLconf][glossary-probe-urlconf]
mounts the package view over a narrow probe schema when the aggregate fakeshop schema
cannot express the case; `tests/` covers only what no request can reach. Every catalog
row opens with [`seed_data(N)`][glossary-seed_data].

**Live tier — `examples/fakeshop/test_query/test_uploads_api.py`.** The file/image output
surface has one live home, so the rows live there:

- Introspection over the live schema finds **no** `path` field on `DjangoFileType` or
  `DjangoImageType`, and `DjangoFileType`'s fields are exactly `name` / `size` / `url`.
- The retained fields still answer: `name`, `size`, `url` on a real file-bearing row; `size`
  degrades to `null` (not an error) for a file gone from storage while the unguarded, non-null
  `name` still resolves, and an opted-in `path` degrades alone on a backend without absolute
  paths, proving Decision 3's narrow guard is intact.
- The SHIPPED aggregate schema's own `MediaSpecimenWithPathType` (`primary = False`, naming
  `attachment` only) exposes `DjangoFilePathType` with a working absolute `path`, while its
  own `image` stays `DjangoImageType` — the per-column claim, made against a schema where an
  un-opted column sits beside the opted-in one.
- The opt-in is absent unless declared: `MediaSpecimenType`, over the same model without the
  key, has no `path` at all, and the same request that reads a path off the opted-in type
  cannot even ask the default type for one.

**Live tier — `examples/fakeshop/test_query/test_debug_extension_api.py`.**

- Under `DEBUG=False`, a probe schema listing `DjangoDebugExtension` returns **no** `debug`
  key, and one warning is captured on the `django_strawberry_framework` logger.
- Under `DEBUG=False` with `lambda: DjangoDebugExtension(allow_unsafe_production=True)`, the
  payload is present and complete.
- A malformed `DEBUG` value (`"False"`, `1`, an object) keeps the bare class withheld; the bare
  class publishing under `DEBUG=True` is pinned in `tests/extensions/test_debug.py`.
- The aggregate fakeshop schema publishes no `debug` key — the "stays debug-free" row.
- An over-cap exception message is truncated in the published payload and ends with
  `_TRUNCATION_MARKER`.
- Fresh-instance isolation: the acknowledged factory keeps one instance per operation, and a
  parse failure never republishes the previous operation's payload.

**Live tier — `examples/fakeshop/test_query/test_error_policy_api.py`.**

- Under `DEBUG=False`, a probe resolver raising `ValueError("internal tenant secret
  /srv/private")` returns the policy message, a 32-hex-character correlation id under
  `correlationId`, the original `path`, and **not** the original text anywhere in the
  response body.
- The matching log record exists on the `django_strawberry_framework` logger at `ERROR`,
  carries the same id in its message, and has `exc_info` set.
- Untouched classes, one row each: a parse error, a validation error, a
  `GLOBALID_INVALID` rejection, a `RESOURCE_LIMIT_EXCEEDED` rejection, a
  `"Not authorized to ..."` permission denial, and a
  [`FieldError` envelope][glossary-fielderror-envelope] returned in `data`. The
  `PAGINATION_INVALID` rows (an offset page size, an offset cursor, `first` with `last`, and a
  keyset cursor) are
  `examples/fakeshop/test_query/test_connection_pagination_api.py::test_pagination_rejection_carries_the_pagination_invalid_code`.
- A consumer resolver raising its own `GraphQLError` is untouched, one wrapping a plain
  exception included.
- A stored choice the schema no longer declares is masked over the shipped schema and the probe
  mounts, sync and async, with the value in the log record alone; graphql-core's refusal of a
  resolved value is masked at every output type (`int`, `float`, `bool`, `String`, `ID`, list,
  object, interface, nested positions, a custom scalar that calls graphql-core's `Int`), after an
  awaited value or type check, inside a generated mutation's payload (the write rolled back), on
  a streamed subscription event, for a subscription that returns no stream and on a plain
  `strawberry.Schema`. A `GraphQLError` the resolver returned, or an item, an iterable, a value's
  `__str__` or a custom scalar's `serialize` gave, one a resolver or a scalar built over
  graphql-core's refusal, and a refused field or directive argument, keep their messages, as do
  the client's own refused variable and literal.
- The refused variable of an operation a resolver ran is masked when the resolver raises the error
  again, also where a scalar refused it with the error of an operation nested deeper. A scalar's
  own message inside that error, and an author's over it, are kept; an author's error over it
  that copies its `nodes` is masked.
- A scalar whose `parse_value` raises a plain exception is masked, with the exception logged,
  as a literal, a variable, a list item in a variable, an input field in a variable, and an
  argument literal or list of literals holding a variable. A scalar raising `GraphQLError`
  keeps its message as a literal and as a variable, and one that asks graphql-core's `Int`
  keeps the refusal of an executing argument.
- Two unexpected failures in one response carry **two different** ids and produce two log
  records.
- Under `DEBUG=True`, the literal message is returned (the pass-through row).
- `DjangoSchema(error_policy={"enabled": False})` returns the literal message under
  `DEBUG=False`.
- A custom `message` and a custom `correlation_extension_key` both reach the wire.
- Sync/async parity: the sync and async mounts return byte-identical error entries apart
  from the id itself.
- A factory entry resolving to the masker runs as an ordinary entry, and the response is
  masked once.
- An exception escaping a consumer HOOK is masked like a resolver exception, on both
  execution colors, with exactly one masked entry and one log record (Decision 11's third
  seam); a hook raising its own `GraphQLError` is untouched.
- The `graphql-sse` mount exercises validation setup, validation teardown and execution
  setup failures. Expect one masked event and one matching log record, including when
  Strawberry already converted the failure into a result. A failing teardown after the
  first event adds no error event. An escaping `GraphQLError`, debug mode and an explicit
  opt-out each leave a pre-frame exception to propagate without a new event.

**HTTP subscription frames.**
`examples/fakeshop/test_query/test_error_policy_api.py::test_a_streamed_subscription_event_carries_the_policy_message`
checks the policy message on a failing event over both `multipart-subscription` and
`graphql-sse` on a subscription mount beside fakeshop, and
`test_an_opted_out_policy_leaves_a_streamed_subscription_event_unmasked` the exception
text the same frame carries under the opt-out.

**Consumer tier — `tests/test_routers.py`.** On both WebSocket protocols, a failing
operation setup before the first frame produces one masked error with a correlation id
matching the server log. Per-frame masking on the WebSocket transport
(Decision 11): a subscription emitting TWO events whose payload field raises
delivers two masked frames on BOTH protocols — the policy message, a distinct 32-hex
correlation id per event, the retained `path`, the successful part of `data` intact, the
exception's own text absent from the raw frame, and one server-side log record per id
carrying the original exception. Requiring two events is what separates per-delivery masking
from a single pass over a final result. The control row on the same subscription with
`error_policy={"enabled": False}` returns the resolver's own message, so the seam is the
policy's and not a blanket rewrite. These rows sit at the consumer tier rather than the live one because
`examples/fakeshop` has no subscription app and `django.test.Client` cannot reach a WebSocket;
under the [live-first coverage mandate][glossary-live-first-coverage-mandate] that is a
substitution, not a preference.

**Package tier — `tests/test_error_policy.py`.** What no request can express: every
`ErrorPolicy` field's validation including the unknown-key rejection; the three-level
precedence ladder; the settings-shape rejections; a mixed error list keeping its order,
with the deliberate entry untouched and the masked one carrying `original_error=None`; the
`None`-result and empty-errors no-ops; both `ExecutionResult` shapes; the policy read with the
attribute absent and with a real `ErrorPolicy` (`tests/utils/test_policies.py` pins that an
instance override is used as it is);
`mask_execution_result`'s copy contract — same object when nothing was masked; one
classification for every row that raises one stored exception, and separate verdicts for an
error and the one it caused; a `GraphQLError` built over a nested operation's coercion failure,
and a scalar's own refusal of an executing argument, both kept; the streamed-frame
hook masking a frame in place and passing an incremental-delivery frame untouched. Live
`test_completion_lifecycle.py` covers late sibling errors on managed and standalone schemas
and supplied query execution contexts. A masked copy leaves the engine result
holding its original errors. The package tier also pins the chain contract
(`test_the_error_policy_extension_runs_first_in_every_chain`, a consumer extension kept in
order behind the policy, and a supplied masker declaring rather than duplicating the automatic
one). The direct proof of Decision 10, a debug factory beside a declared masker still capturing
the original exception, is live:
`examples/fakeshop/test_query/test_error_policy_api.py::test_a_declared_policy_beside_a_debug_factory_preserves_debug_exception_capture`.
The `original_error is None` row runs a real ASYNC operation that fails validation, whose
`PreExecutionError` reaches the branch.

**Package tier — `tests/types/test_base.py` / `tests/types/test_converters.py` additions.** The
`filesystem_path_fields` `ConfigurationError` rows (unknown, non-selected, consumer-authored,
non-file), the normalization of `list` / `tuple` / `set` /
`frozenset` for the opt-in key and of `frozenset` for its sibling keys, the guard's rejection message naming
the key the consumer wrote, and the safe-to-path type mapping over an `ImageField` subclass.

**Package tier — `tests/extensions/test_debug.py` additions.** The `__init__` signature's
keyword-only default, its refusal of every non-bool acknowledgement (`"false"` above all, the
truthy literal that would otherwise arm the disclosure), the gate's
operation-time read and its inert path (no bracket, no snapshot), and the caps over
synthetic rows: each string cut at its own limit and marked, the row-count caps keeping
exactly the earliest rows, the shared budget counting every string value of a row, admitting
exceptions first and stopping at the first over-budget row, and both lists present when
empty — the pure-function rows a live query cannot pin precisely. The consequence that a schema carrying a refused
acknowledgement raises rather than disclosing is live:
`examples/fakeshop/test_query/test_debug_extension_api.py::test_a_refused_acknowledgement_on_a_plain_schema_raises_to_the_caller`.

**Base tier.** `tests/base/test_init.py` pins the `ErrorPolicy` /
`DjangoErrorPolicyExtension` / `DjangoFilePathType` / `DjangoImagePathType` exports;
`tests/base/test_conf.py` pins the `error_policy_setting()` rows.

## Doc updates

- `docs/GLOSSARY.md` (DB-backed, rendered by `scripts/build_glossary_md.py` — edit the
  fakeshop glossary app's DB and re-render, never hand-edit): entries for
  **`Meta.filesystem_path_fields`**, **`DjangoFilePathType`**, **`DjangoImagePathType`**,
  **`ErrorPolicy`**, **`DjangoErrorPolicyExtension`**, **Production error policy**,
  **Structural error classification**, **Correlation identifier**, **Debug fail-closed gate**,
  and **Debug payload caps**; the gate and the caps summarised in
  [`DjangoDebugExtension`][glossary-djangodebugextension] and
  [Developer-only debug posture][glossary-developer-only-debug-posture]; updated bodies for
  [`DjangoFileType`][glossary-djangofiletype] and
  [`DjangoImageType`][glossary-djangoimagetype] recording the removal, the divergence from
  `strawberry-graphql-django`, and the documented sensitivity of `name`; a note in
  [Masking-extension ordering][glossary-masking-extension-ordering] that the package's own
  policy is first in every chain.
- `docs/README.md`: the migration note for the `path` removal, and the production-error-
  policy section under the security guidance.
- `docs/TREE.md`: regenerated (`scripts/build_tree_md.py`) for `error_policy.py` and
  `extensions/error_policy.py`; both need module docstrings or the render fails.
- `README.md`: the migration note in prose, and the secure-defaults line in the positioning
  section.
- `TODAY.md`: the three secure defaults in the shipped snapshot.
- `KANBAN.md` (DB-backed): card 048 in Done.

## Risks and open questions

Each risk's pre-planned fallback position, should a real consumer need appear, is in the
[rationale][rationale].

- **The `path` removal has no telemetry.** A consumer discovers it as a validation error on
  their next query rather than through a deprecation warning. Accepted, and it is the same
  trade card 047 accepted for the relation-shape default: an immediate, unambiguous failure
  beats a warning nobody reads.
- **The opt-in changes the SDL type NAME, not just the field set.** A client using a
  fragment type condition on `DjangoFileType` against an opted-in field must update it.
  Accepted, because the alternative — one type whose fields vary — is not expressible in
  GraphQL.
- **The debug caps are not configurable.** Module constants, per [`AGENTS.md`][agents]'s
  "add a settings key only when the feature needs it".
- **Masked errors log one record each, so an error storm is a log storm.** Accepted — a
  deployment's logging stack already owns rate limiting, and dropping error records to save
  volume would defeat the correlation id.
- **`correlationId` could collide** with a consumer's own extension key. It is configurable
  (`correlation_extension_key`), and the default matches the common convention.
- **The structural classifier trusts consumer `GraphQLError`s.** A consumer who raises
  `GraphQLError(str(exc))` from a bare `except` re-opens the disclosure in their own code.
  Documented — consumer code is trusted, which is the package's standing posture.
- **`settings.DEBUG` is the gate for two unrelated behaviors** (the debug extension and the
  masking policy), so a deployment that runs `DEBUG=True` in a staging environment reachable
  by untrusted clients gets neither protection. Accepted: that deployment is already outside
  Django's own security model, and inventing a package-specific production flag would create
  a second source of truth that can disagree with Django's.

## Out of scope (explicitly tracked elsewhere)

- Dependency and CI hardening — [`spec-049`][spec-049].
- The execution resource policy — [`spec-047`][spec-047].
- Transport security — [`spec-046`][spec-046].
- Field-level cost annotation — deferred by [`spec-047`][spec-047]'s risks section.
- A declarative sensitive-field / redaction vocabulary — not carded.
- Response-byte accounting — deferred by [`spec-047`][spec-047]; the debug caps here bound
  one diagnostic payload, not the response.

## Definition of done

- [ ] `path` is absent from [`DjangoFileType`][glossary-djangofiletype] and
      [`DjangoImageType`][glossary-djangoimagetype] and from the default generated SDL;
      `DjangoFilePathType` / `DjangoImagePathType` compose one shared, security-described
      `path` resolver and are reachable only through `Meta.filesystem_path_fields`.
- [ ] `Meta.filesystem_path_fields` is validated in the `_ValidatedMeta` snapshot on the
      same terms as [`Meta.nullable_overrides`][glossary-metanullable_overrides] /
      [`Meta.required_overrides`][glossary-metarequired_overrides], raising
      [`ConfigurationError`][glossary-configurationerror] naming the offending field for an
      unknown, non-selected, consumer-authored, or non-file target (a relation being refused
      as a non-file column).
- [ ] `_safe_file_attr`'s narrow catch is unchanged and `SuspiciousFileOperation` still
      propagates; the retained fields still degrade safely on a storage backend that cannot
      answer.
- [ ] [`DjangoDebugExtension`][glossary-djangodebugextension] has a keyword-only
      `allow_unsafe_production` defaulting to `False`, is fully inert under `DEBUG=False`
      without it (no cursor, no snapshot, no payload, `{}` from `get_results`, one warning),
      and publishes the capped payload with it.
- [ ] The debug payload is bounded by six module constants through one shared helper applied
      after serialization and before the stash; truncation is marked with one shared literal,
      rows drop from the tail, and both lists are always present.
- [ ] `ErrorPolicy`, `resolve_error_policy`, `conf.py::error_policy_setting()`, and
      `DjangoErrorPolicyExtension` exist; a resolver error raised after the operation's
      result was built is not published;
      `DjangoSchema` also masks hook-failure results at final return and a plain exception a
      stream raises before its first frame, resolves the policy once at
      construction, exposes `schema.error_policy` read-only, and puts the extension FIRST in
      every operation's chain.
- [ ] Under `DEBUG=False` with the policy enabled, an unexpected error in a result reaches the
      client as `policy.message` plus a `uuid4().hex` correlation id with its
      nodes / source / positions / path retained and `original_error` cleared, and reaches
      the `django_strawberry_framework` logger at `ERROR` with `exc_info` and the same id in
      the message text; parse errors, validation errors, every framework `GraphQLError`
      code, permission denials, and [`FieldError` envelopes][glossary-fielderror-envelope]
      are untouched.
- [ ] `execute` and `execute_sync` mask hook failures at final return. With masking active,
      a plain exception escaping a stream before its first frame yields one masked error.
      A failure escaping after the first frame ends the stream without an extra error.
- [ ] Every frame `Schema.stream` yields is masked by the extension's own `on_stream_result`, on every
      streaming transport, and `docs/README.md`'s production-error-policy section says so
      ([Decision 13](#decision-13--what-the-masking-rule-does-not-reach)).
- [ ] Full suite green at `fail_under = 100` for `django_strawberry_framework`; `ruff
      format --check`, `ruff check`, `scripts/check_trailing_commas.py --check`,
      `manage.py check` and `makemigrations --check --dry-run` all clean.
- [ ] Docs folded in with the migration note; the version bump is the joint cut's
      ([Decision 12](#decision-12--the-version-bump-belongs-to-the-joint-cut)).

<!-- LINK DEFINITIONS -->

<!-- Root -->
[agents]: ../../AGENTS.md
[kanban]: ../../KANBAN.md

<!-- docs/ -->
[glossary-async-sql-capture-boundary]: ../GLOSSARY.md#async-sql-capture-boundary
[glossary-bounded-query-log-rollover]: ../GLOSSARY.md#bounded-query-log-rollover
[glossary-configurationerror]: ../GLOSSARY.md#configurationerror
[glossary-debug-exception-row]: ../GLOSSARY.md#debug-exception-row
[glossary-debug-payload-availability]: ../GLOSSARY.md#debug-payload-availability
[glossary-debug-sql-row]: ../GLOSSARY.md#debug-sql-row
[glossary-debug-toolbar-middleware]: ../GLOSSARY.md#debug-toolbar-middleware
[glossary-definition-order-independence]: ../GLOSSARY.md#definition-order-independence
[glossary-developer-only-debug-posture]: ../GLOSSARY.md#developer-only-debug-posture
[glossary-django-debug-cursor-capture]: ../GLOSSARY.md#django-debug-cursor-capture
[glossary-djangodebugextension]: ../GLOSSARY.md#djangodebugextension
[glossary-djangoerrorpolicyextension]: ../GLOSSARY.md#djangoerrorpolicyextension
[glossary-djangofilepathtype]: ../GLOSSARY.md#djangofilepathtype
[glossary-djangofiletype]: ../GLOSSARY.md#djangofiletype
[glossary-djangoimagepathtype]: ../GLOSSARY.md#djangoimagepathtype
[glossary-djangoimagetype]: ../GLOSSARY.md#djangoimagetype
[glossary-djangomodelformmutation]: ../GLOSSARY.md#djangomodelformmutation
[glossary-djangomutation]: ../GLOSSARY.md#djangomutation
[glossary-djangoresourcepolicyextension]: ../GLOSSARY.md#djangoresourcepolicyextension
[glossary-djangoschema]: ../GLOSSARY.md#djangoschema
[glossary-djangotype]: ../GLOSSARY.md#djangotype
[glossary-errorpolicy]: ../GLOSSARY.md#errorpolicy
[glossary-execution-resource-policy]: ../GLOSSARY.md#execution-resource-policy
[glossary-fielderror-envelope]: ../GLOSSARY.md#fielderror-envelope
[glossary-finalize_django_types]: ../GLOSSARY.md#finalize_django_types
[glossary-graphene-debug-migration]: ../GLOSSARY.md#graphene-debug-migration
[glossary-joint-version-cut]: ../GLOSSARY.md#joint-version-cut
[glossary-live-first-coverage-mandate]: ../GLOSSARY.md#live-first-coverage-mandate
[glossary-masking-extension-ordering]: ../GLOSSARY.md#masking-extension-ordering
[glossary-metaexclude]: ../GLOSSARY.md#metaexclude
[glossary-metafields]: ../GLOSSARY.md#metafields
[glossary-metafilesystem_path_fields]: ../GLOSSARY.md#metafilesystem_path_fields
[glossary-metamodel]: ../GLOSSARY.md#metamodel
[glossary-metanullable_overrides]: ../GLOSSARY.md#metanullable_overrides
[glossary-metarequired_overrides]: ../GLOSSARY.md#metarequired_overrides
[glossary-per-field-permission-hooks]: ../GLOSSARY.md#per-field-permission-hooks
[glossary-per-operation-extension-isolation]: ../GLOSSARY.md#per-operation-extension-isolation
[glossary-probe-urlconf]: ../GLOSSARY.md#probe-urlconf
[glossary-reference-counted-cursor-coordinator]: ../GLOSSARY.md#reference-counted-cursor-coordinator
[glossary-relation-handling]: ../GLOSSARY.md#relation-handling
[glossary-request_from_info]: ../GLOSSARY.md#request_from_info
[glossary-resourcepolicy]: ../GLOSSARY.md#resourcepolicy
[glossary-response-extension-merge-semantics]: ../GLOSSARY.md#response-extension-merge-semantics
[glossary-response-extensions-debug-middleware]: ../GLOSSARY.md#response-extensions-debug-middleware
[glossary-scalar-field-conversion]: ../GLOSSARY.md#scalar-field-conversion
[glossary-seed_data]: ../GLOSSARY.md#seed_data
[glossary-serializermutation]: ../GLOSSARY.md#serializermutation
[glossary-single-upstream-parity]: ../GLOSSARY.md#single-upstream-parity
[glossary-specialized-scalar-conversions]: ../GLOSSARY.md#specialized-scalar-conversions
[glossary-strawberry-extension-lifecycle]: ../GLOSSARY.md#strawberry-extension-lifecycle
[glossary-syncmisuseerror]: ../GLOSSARY.md#syncmisuseerror
[glossary-testclient]: ../GLOSSARY.md#testclient
[glossary-upload-scalar]: ../GLOSSARY.md#upload-scalar
[glossary]: ../GLOSSARY.md

<!-- docs/SPECS/ -->
[rationale]: appx/spec-048-secure_output_defaults-0_0_14-rationale.md
[spec-046]: spec-046-transport_security-0_0_14.md
[spec-047]: spec-047-resource_policy-0_0_14.md
[spec-049]: spec-049-dependency_ci_hardening-0_0_14.md

<!-- docs/builder/ -->

<!-- django_strawberry_framework/ -->

<!-- tests/ -->

<!-- examples/ -->

<!-- scripts/ -->

<!-- .venv/ -->

<!-- External -->

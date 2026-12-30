# Spec: Upstream parity-gap closure — close the six build-side deltas the `0.1.0` parity audit left, before the beta cut

Planned for `0.0.16` (card `WIP-ALPHA-052-0.0.16`). Card `055` lands last on
the shared `0.0.16` line and carries the version bump; this card bumps nothing
([Decision 9](#decision-9--joint-0016-cut--this-card-bumps-nothing)).

This is a **parity card**: six small items, each against a named
⚛️ graphene-django or 🍓 strawberry-graphql-django behavior, grouped because
no other card owns them. None is a new subsystem.

1. **A `through=` guard**
   ([Decision 2](#decision-2--the-through-guard-is-a-write-side-predicate-raised-before-any-request)):
   a generated write that cannot fill a many-to-many's through row is refused
   before the schema serves a request.
2. **`GeneratedField` support**
   ([Decision 3](#decision-3--a-generatedfield-converts-through-its-output_field-and-never-enters-a-write-input)):
   a generated column reads, filters and orders as the column its
   `output_field` describes.
3. **Model `help_text` as the SDL description**
   ([Decision 4](#decision-4--help_text-is-always-on-no-setting),
   [Decision 5](#decision-5--the-description-is-attached-where-each-field-object-is-built)).
4. **`django-choices-field` enum reuse**
   ([Decision 6](#decision-6--a-declared-choices_enum-is-reused-through-soft-dependency-detection)):
   a column's own `choices_enum` is published instead of a generated copy.
5. **`FieldError` keying**
   ([Decision 7](#decision-7--fielderror-keying-is-the-shipped-key-map-contract-no-toggle)).
6. **`PAGINATION_INVALID`**
   ([Decision 8](#decision-8--pagination-rejections-carry-pagination_invalid-shipped)).

Status: **PARTIALLY BUILT**. Built: item 2 (Slice 2), item 5 and item 6.
Outstanding: item 1 (Slice 1), item 3 (Slice 3), item 4 (Slice 4) and the
wrap (Slice 5).

Permission caveat: `AGENTS.md` prohibits `CHANGELOG.md` edits without
explicit permission, and **this spec grants none**. Card `055` writes the
`0.0.16` entry.

---

## Key glossary references

Terms this spec relies on (statuses per [`docs/GLOSSARY.md`][glossary]):

- Read side: [`DjangoType`][glossary-djangotype],
  [`finalize_django_types`][glossary-finalize_django_types],
  [Scalar field conversion][glossary-scalar-field-conversion],
  [Specialized scalar conversions][glossary-specialized-scalar-conversions],
  [Choice enum generation][glossary-choice-enum-generation],
  [`DjangoFileType`][glossary-djangofiletype],
  [`DjangoImageType`][glossary-djangoimagetype],
  [Relation handling][glossary-relation-handling],
  [`DjangoConnectionField`][glossary-djangoconnectionfield],
  [Relay Node integration][glossary-relay-node-integration],
  [Scalar field override semantics][glossary-scalar-field-override-semantics],
  [`auto`-typed annotations][glossary-auto-typed-annotations].
- `Meta` keys: [`Meta.model`][glossary-metamodel],
  [`Meta.fields`][glossary-metafields], [`Meta.exclude`][glossary-metaexclude],
  [`Meta.nullable_overrides`][glossary-metanullable_overrides],
  [`Meta.required_overrides`][glossary-metarequired_overrides],
  [`Meta.filesystem_path_fields`][glossary-metafilesystem_path_fields],
  [`Meta.relation_shapes`][glossary-metarelation_shapes],
  [`Meta.choice_enum_names`][glossary-metachoice_enum_names].
- Filters and orders: [`FilterSet`][glossary-filterset],
  [`OrderSet`][glossary-orderset].
- Write side: [Input type generation][glossary-input-type-generation],
  [`DjangoMutation`][glossary-djangomutation],
  [`DjangoModelFormMutation`][glossary-djangomodelformmutation],
  [`DjangoFormMutation`][glossary-djangoformmutation],
  [`SerializerMutation`][glossary-serializermutation],
  [Auth mutations][glossary-auth-mutations].
- Errors: [`ConfigurationError`][glossary-configurationerror],
  [`FieldError` envelope][glossary-fielderror-envelope],
  [`PaginationArgumentError`][glossary-paginationargumenterror],
  [Production error policy][glossary-production-error-policy].
- Discipline: [Soft dependency][glossary-soft-dependency],
  [Eviction-simulated absence][glossary-eviction-simulated-absence],
  [Schema introspection management command][glossary-schema-introspection-management-command],
  [Schema export management command][glossary-schema-export-management-command],
  [Joint version cut][glossary-joint-version-cut],
  [Live-first coverage mandate][glossary-live-first-coverage-mandate].

## Slice checklist

Each top-level item is one commit. Slice 1 goes first and Slice 5 last;
Slices 3 and 4 do not depend on each other. Slices 1, 3 and 4 are about 120
package lines together. The only migration left is Slice 3's.

- [ ] **Slice 1 — The `through=` guard**
      ([Decision 2](#decision-2--the-through-guard-is-a-write-side-predicate-raised-before-any-request))
  - [ ] `refuse_required_through_columns` in
        `django_strawberry_framework/utils/relations.py`.
  - [ ] Its three calls: model flavor, form flavor, serializer flavor.
  - [ ] Package tests, and the `docs/README.md` sentence.
- [ ] **Slice 2 — `GeneratedField`** (built)
      ([Decision 3](#decision-3--a-generatedfield-converts-through-its-output_field-and-never-enters-a-write-input))
  - [ ] The computed column, the conversion unwrap and its refusals.
  - [ ] The filter, keyset, identity and inspection reads.
  - [ ] The two library `Shelf` fixture columns, live and package tests, and
        the `docs/README.md` section.
- [ ] **Slice 3 — `help_text` descriptions**
      ([Decision 4](#decision-4--help_text-is-always-on-no-setting),
      [Decision 5](#decision-5--the-description-is-attached-where-each-field-object-is-built))
  - [ ] The `help_text_description` helper, also read by
        `serializer_field_description`.
  - [ ] Output side: relations and file columns, the connection sibling,
        scalars.
  - [ ] Input side: the model and form input builders.
  - [ ] A `help_text` on the library app's existing `Book.genres`, with its
        one `AlterField` migration (the next free number); no new column. The
        field sits in a module constant with a quoted annotation, as
        `examples/fakeshop/apps/library/migrations/0017_series_and_printing_relations.py`
        does, since basedpyright rejects the bare `makemigrations` output.
  - [ ] `examples/fakeshop/schema.graphql` refreshed; live and package tests;
        the `docs/README.md` sentence.
- [ ] **Slice 4 — `choices_enum` reuse**
      ([Decision 6](#decision-6--a-declared-choices_enum-is-reused-through-soft-dependency-detection))
  - [ ] The reuse branch in
        `django_strawberry_framework/types/converters.py::convert_choices_to_enum`.
  - [ ] The two blank rules: `_column_admits_empty_string` and
        `_reject_choice_values_the_column_does_not_list`.
  - [ ] `django-choices-field>=4.0.0` in `[dependency-groups].dev`, with
        `uv.lock`.
  - [ ] Live and package tests, and the doc sentences.
- [ ] **Slice 5 — Verification, card amendments, docs fold-in, card wrap (no version cut)**
  - [ ] Verify the rows on cards `074` and `055`, amend the seven card rows and
        add card `055`'s row
        ([Decision 11](#decision-11--board-rows-cross-card-rows-are-verified-the-cards-own-stale-rows-are-amended)).
  - [ ] Verify the version reads `0.0.16` and move nothing.
  - [ ] Fold the docs in and flip the card to Done, in the order
        [Doc updates](#doc-updates) gives.

## Problem statement

The beta line is defined as feature parity with both upstreams, and card
`TODO-ALPHA-059-0.1.0` (the beta cut) asserts it. Three of the audit's six
gaps are still open: a through model with a required extra column fails every
write that links a new target, a model's `help_text` never reaches the SDL,
and a `django-choices-field` column publishes a second copy of the project's
own enum.

## Current state

- **`through=`**: `django_strawberry_framework/mutations/resolvers.py::_assign_m2m`
  calls `.set(keys)` with no `through_defaults`, as Django's `ModelForm` and
  DRF's `ModelSerializer` do. A required extra column raises an
  `IntegrityError`, which reaches the client as the generic `"__all__"`
  constraint error of the `FieldError` envelope and names neither the through
  model nor the column. Two fakeshop throughs have a required extra column,
  `GlossaryTermLink.kind` and `ParityClaim.level`; no generated mutation
  writes either.
- **`help_text`**: only the serializer flavor publishes it
  (`django_strawberry_framework/rest_framework/serializer_converter.py::serializer_field_description`).
  No example app model sets one, but the schema exposes Django's own
  `User.username`, which has a lazy one.
- **`choices_enum`**: `convert_choices_to_enum` always builds an enum from the
  raw choices. `django-choices-field` is not installed and nothing in the
  package names it.
- **`GeneratedField`, `FieldError` keying, `PAGINATION_INVALID`**: built, as
  Decisions 3, 7 and 8 describe.

## Goals

- A generated write the guard finds certain to leave a through column unfilled
  is refused by name before any request; every other many-to-many writes as it
  does today.
- A generated column behaves as the column it computes and is never written.
- A documented column is documented in the SDL, on outputs and inputs, with
  no setting.
- A `choices_enum` publishes as the project's own enum on the read type, the
  filters and every input that takes the column's own enum.

## Non-goals

- **No `through_defaults` input.** Card `074` owns that refusal; its remedy is
  a consumer-authored mutation over the through model.
- **No description on filter or order inputs.** `help_text` describes the
  column, not a lookup object.
- **No reverse-relation description.** The forward field's text describes the
  other side.
- **No enum naming change.** Card `TODO-BETA-068-0.1.4` owns
  `convert_choices_to_enum` naming and `Meta.choice_enum_names`.

## Borrowing posture

- 🍓 [`strawberry_django/fields/types.py`][upstream-strawberry-field-types] #"GeneratedField"
  maps a generated column through its `output_field`. Adopted; 🍓 reads
  nullability from `output_field.null` alone, this package from either field.
  ⚛️ has no `GeneratedField` handling.
- 🍓 [`strawberry_django/fields/types.py`][upstream-strawberry-field-types] #"TextChoicesField"
  reuses `choices_enum` and wraps it only when it is not already a Strawberry
  enum. Adopted, without 🍓's import of the optional package.
- ⚛️ [`graphene_django/converter.py`][upstream-graphene-converter] #"get_django_field_description"
  publishes `help_text` unconditionally, and
  [`graphene_django/forms/converter.py`][upstream-graphene-form-converter]
  does it from the form field. Adopted. 🍓 puts it behind
  [`strawberry_django/settings.py`][upstream-strawberry-settings] #"FIELD_DESCRIPTION_FROM_HELP_TEXT".
  Both also describe a reverse relation with the forward field's text; this
  package does not.
- ⚛️ [`graphene_django/settings.py`][upstream-graphene-settings] #"CAMELCASE_ERRORS"
  is a casing toggle over error keys. Not adopted
  ([Decision 7](#decision-7--fielderror-keying-is-the-shipped-key-map-contract-no-toggle)).
- 🍓 `update_m2m` in
  [`strawberry_django/mutations/resolvers.py`][upstream-strawberry-mutation-resolvers]
  accepts `through_defaults` per row. Not adopted (Non-goals); ⚛️ guards
  nothing.

## User-facing API

No new `Meta` key, setting or export.

```python
class Shelf(models.Model):
    code = models.TextField(help_text="Printed on the shelf's end panel.")
    code_length = models.GeneratedField(
        expression=Length("code"), output_field=models.IntegerField(), db_persist=True,
    )
    grade = TextChoicesField(choices_enum=ShelfGrade, default=ShelfGrade.STANDARD)


class ShelfType(DjangoType):
    class Meta:
        model = Shelf
        fields = "__all__"
```

- `code` carries `"""Printed on the shelf's end panel."""` on the type and on
  the generated inputs.
- `codeLength: Int!` is readable, filterable and orderable, and in no
  generated input.
- `grade` publishes the project's `ShelfGrade` enum.
- A mutation that would write a many-to-many through a model with a required
  extra column raises:

  ```
  ConfigurationError: CreateTerm writes the many-to-many
  glossary.GlossaryTerm.related_terms through GlossaryTermLink, whose required
  column(s) 'kind' a generated write cannot fill. Give the column(s) a default
  or make them nullable, leave the relation out of the input (if its field is
  optional or supplied in code), or override the form or serializer method that
  writes the relation.
  ```

  The facts it names are the contract; the Slice 1 tests pin the final wording.

## Architectural decisions

### Decision 1 — Card scope: six items, one charter; the two shipped items are verified, not rebuilt

The card closes exactly the six items. Items 5 and 6 are built and pinned, and
CI runs their tests, so they need no code here. Anything found mid-slice that
is not one of the six gets its own card.

### Decision 2 — The `through=` guard is a write-side predicate, raised before any request

**The helper.** `refuse_required_through_columns(owner, field)` in
`django_strawberry_framework/utils/relations.py` holds the predicate, the
message and the raise. It returns at once unless `field` is a forward
`ManyToManyField`
(`django_strawberry_framework/utils/relations.py::is_forward_many_to_many`).
A concrete column of the through model is **required** when all hold:

- it is not one of the two link keys
  (`django_strawberry_framework/utils/relations.py::m2m_through_link_fields`),
  not `_meta.auto_field`, not the `_order` column (`OrderWrt`) of
  `Meta.order_with_respect_to`, which `bulk_create` fills on Django 6.0+, and
  has neither `auto_now` nor `auto_now_add`;
- none of `null`, `has_default()` and `has_db_default()` is true of it;
- `empty_strings_allowed` is false of it, or its `get_prep_value("")`, asked
  only when that is true, is `None`.

**What it promises.** The guard refuses only a column that Django's
`bulk_create` of a bare through row is certain to leave unfilled. Whatever it
misses keeps today's request-time `"__all__"` constraint error by design, and
is no reason to widen the predicate. It judges the declaration, not the
request, so a mutation is refused even if an update that adds no link would
work. Any other refusal of a working write is a defect, except the two that end
this Decision.

Django could answer instead, by building a bare through row and preparing each
column's `pre_save` value for the database. That would run the project's column
defaults and any custom `pre_save` while the schema loads, when a query in
either can fail (before migrations have run, for example), so the predicate
reads the declaration, `get_prep_value("")` included.

A `TextField()` is filled with `""`, and `blank` plays no part. A
`TextChoicesField` is required, since it saves that `""` as `None`; the column
itself answers, with no check for the library. A `GeneratedField` needs no
clause, since it allows `""` and keeps it. A multi-table parent link gets no
exception, since `bulk_create` cannot write such a through model.

Any required column raises a `ConfigurationError` naming the owner, the
relation (`django_strawberry_framework/utils/relations.py::_through_relation`),
the through model, the columns and the remedies. The owner is the mutation
class for the model and serializer calls and the form class for the form call,
which has no mutation in scope.

**The three calls**, each over the narrowed input fields only, so
`Meta.exclude` or `Meta.fields` on the mutation is an escape. On a form or
serializer create the dropped field must be optional or supplied in code, or
`django_strawberry_framework/forms/inputs.py::guard_required_fields` or
`django_strawberry_framework/rest_framework/inputs.py::guard_create_required_serializer_fields`
raises:

| Flavor | Where | Over | Raises at | Skipped when |
|---|---|---|---|---|
| model | `django_strawberry_framework/mutations/sets.py::DjangoMutation._validate_meta` | the `selected` columns of the `mutation_input_shape` it derives today | class creation | never |
| form | `django_strawberry_framework/forms/inputs.py::build_form_input_class` | the `shape.columns` behind `shape.effective` | bind | `introspection.overrides(form_class, forms.BaseModelForm, "save", "_save_m2m")` |
| serializer | `django_strawberry_framework/rest_framework/sets.py::SerializerMutation.build_input` | the root `effective` fields | bind | `introspection.overrides(serializer_class, serializers.ModelSerializer, "save", <create or update>)` |

`introspection.overrides` is
`django_strawberry_framework/utils/introspection.py::overrides`; the last name
is the method the mutation's operation calls. Bind runs inside
`finalize_django_types()`. The auth `register` mutation is a `DjangoMutation`
and rides the model call.

The serializer call finds the column by passing `field.source or name`, where
`name` is the field's key in `effective`, to
`django_strawberry_framework/utils/relations.py::written_model_field`, as the
package's other callers do, since that parameter is a `str`. The call does not
belong in
`django_strawberry_framework/rest_framework/inputs.py::_walk_serializer_fields`:
that walk also runs for nested serializers, whose rows the parent's own
`create()` / `update()` writes, and for a speculative default-shape walk that
swallows `ConfigurationError`.

**The skip rule.** An author who overrides the method that performs the write
owns that write, working or not.

**Limits.** The guard misses:

- an override that only calls `super()`;
- a `ModelForm` whose `save()` override writes the through rows only when
  committing, on an update or a create whose key the client assigns: both call
  `form.save(commit=False)`, then `form.save_m2m()`. Overriding `_save_m2m`
  instead covers every path;
- the `_order` column on Django 5.2, whose `bulk_create` does not fill it;
- a relation left out of the input whose values the author's own code supplies
  (`Meta.injected_fields`, or a `get_form_kwargs` / `get_form` override);
- a relation inside a nested serializer;
- a hand-declared serializer field over the reverse side of a relation;
- a filled column that collides in a unique set, which depends on stored rows.

A text column with plain `choices`, no default and no `blank` is outside the
guard, since it is filled with `""`: the write succeeds, and a later read of
that row through the column's generated enum fails.

A read-only `DjangoType` over the model is never refused, because it writes no
through row. Two wrong refusals stay. A column that only something outside its
declaration fills (its own custom `pre_save`, the through model's manager, a
database trigger) is reported as required; a `default` clears it. A `ModelForm`
that declares the relation as a form field but leaves it out of its own
`Meta.fields` is refused, although Django's `_save_m2m` then writes nothing;
overriding `_save_m2m` clears it.

### Decision 3 — A `GeneratedField` converts through its `output_field` and never enters a write input

Built in Slice 2. This Decision is the one home of its contract.

**The computed column.**
`django_strawberry_framework/utils/relations.py::generated_column` returns the
column a `GeneratedField` computes: a clone of its `output_field` bound under
the generated field's model, `db_column` and name (an `ArrayField` output
binds its `base_field` with it). One clone is filed per field and model.

- `choices`, `blank` and `help_text` are the generated field's own. Choices on
  the `output_field` are ignored, because Django never validates them.
- `null` is `GeneratedField.null or output_field.null`. The database enforces
  neither flag, so either one is the project saying the expression can be
  null. With neither, the SDL is non-null and a `NULL` row is a resolver
  error. `Meta.nullable_overrides` and `Meta.required_overrides` decide over
  both.
- `empty_strings_allowed` is the output class's, so a choice enum gets a
  `BLANK` member for a text output that reads `""` back as text and never for
  an integer one, although Django forces `blank=True`.

The clone answers classification reads only. A query, ordering or projection
names the generated field by its path;
`django_strawberry_framework/utils/relations.py::generated_column_source`
reads the generated field back from the clone.

**Lookups** are never read off the clone. Django's query resolves a generated
column's lookups and transforms on the `output_field` instance, where a
project may register its own, so every read uses that instance's registry
(`django_strawberry_framework/utils/relations.py::lookup_registry`) and every
walk starts from the generated field's own column
(`django_strawberry_framework/utils/relations.py::lookup_operand`). The copy
of the output class's lookups that Django files on the generated field is not
used: it misses later registrations. A lookup registered only on the
`GeneratedField` is upstream's `FieldLookupError` for a generated filter, and
a `ConfigurationError` when the set publishes for a declared filter that runs
a shipped `filter`
(`django_strawberry_framework/filters/base.py::refuse_unresolvable_lookup`); a
consumer `filter` or `method=` is not judged there.

**Conversion.** `django_strawberry_framework/types/converters.py::scalar_route`
routes a `GeneratedField` first, as its computed column, so an `ArrayField` or
`HStoreField` output takes its container arm and any other output takes the
`SCALAR_MAP` entry of its own class, MRO walked. A
`SCALAR_MAP[models.GeneratedField]` entry is never consulted.
`django_strawberry_framework/types/converters.py::convert_scalar` keys a
choice enum on the generated field's model and name.
`django_strawberry_framework/types/converters.py::_scalar_map_entry` unwraps
the same way, so a filter and a type publish one scalar; an arm in
`convert_field_output` would leave the filter side behind.

**Refusals.** `django_strawberry_framework/types/converters.py::_generated_output_issue`
classifies three outputs that cannot be published:

- a file or image output, since a database expression stores no file (so
  `Meta.filesystem_path_fields` never applies to a generated column);
- an output class with no `SCALAR_MAP` ancestor that is no `ArrayField` /
  `HStoreField`;
- an `ArrayField` output whose `base_field` declares choices.

Each is a `ConfigurationError` naming the generated field, re-read on every
call so a later `SCALAR_MAP` entry counts. The type side raises in
`django_strawberry_framework/types/converters.py::generated_output_field` at
type creation. The filter side raises in
`django_strawberry_framework/filters/sets.py::FilterSet.filter_for_lookup` for
a `Meta.fields` leaf when the set is defined, and in
`django_strawberry_framework/filters/inputs.py::_refuse_generated_filter_output`
for a declared filter when its input is built. Outer choices on an array
output are refused by `convert_scalar`, as on any array. The escapes are
`Meta.exclude`, a consumer-authored field on the type (an annotation-only
override or an assigned `strawberry.field`), and a `SCALAR_MAP` entry for an
unregistered output class.

**Filters.** `django_strawberry_framework/filters/sets.py::FilterSet._selected_column`
names the field django-filter selects a filter class for: the `GeneratedField`
itself when `FILTER_DEFAULTS` merged with `Meta.filter_overrides` has an entry
for its class, so a project's override is reached as written, else the
computed column, because upstream has no `GeneratedField` row. Upstream's
selection and the ownership oracle read that one answer; the package's own
reroutes (text pattern, choice, integer `in` and `range`) read the computed
column.
`django_strawberry_framework/filters/sets.py::_generated_filter_field` gives
the selection the operand of a lookup or transform.

- A choice-bearing generated column gets the enum filters.
- The per-field spelling `fields = {"code_length": "__all__"}` publishes the
  lookups of the `output_field` instance's registry
  (`django_strawberry_framework/filters/sets.py::_lookups_for_field`), so two
  generated columns of different output types publish their own.
- At request time
  `django_strawberry_framework/filters/base.py::_model_resolved_field` answers
  a path naming a `GeneratedField` with its computed column, so the input
  type, the form field and the integer range guards read the output class:
  an `in` member past the range is dropped, and a `range` bound past it is
  never bound raw.
- A target-less GlobalID filter codes its node id through the computed column
  (`django_strawberry_framework/filters/base.py::_unresolved_target_node_id`).

Orders need nothing: a generated column is a real column.

**Other reads of the computed column:**

- the array helpers
  `django_strawberry_framework/utils/_array_field.py::array_element_field` and
  `django_strawberry_framework/utils/_array_field.py::array_leaf_field`;
- keyset cursors, for nullability and codec:
  `django_strawberry_framework/keyset.py::validate_cursor_field_columns`,
  `django_strawberry_framework/keyset.py::cursor_columns_for` and
  `django_strawberry_framework/optimizer/plans.py::effective_cursor_state`;
- identity: a value is cast by the declared field's own codec, then by the
  computed column when it is stored in a generated one
  (`django_strawberry_framework/utils/querysets.py::_value_codecs`), and the
  storage checks read
  `django_strawberry_framework/utils/relations.py::stored_value_link`. So a
  `relay.NodeID` over a generated column refetches, an id past the column's
  range names no row, and a key whose `to_field` is a generated column works;
- `inspect_django_type`, which prints `GeneratedField -> <output label>`
  (`django_strawberry_framework/management/commands/inspect_django_type.py::_scalar_route_label`).

**Writes.** Django forces `editable=False`, so no flavor derives an input field
from the column; there is no package code for it, only tests. A form or
serializer field the author declares under that name is still published and
stays the author's own. A payload read after an update carries the recomputed
value, whether the backend returned it or deferred it.

**Fixture.** Library `Shelf.code_length` (non-null, `BigIntegerField` output)
and `Shelf.topic_length` (nullable `IntegerField` output), migration
`examples/fakeshop/apps/library/migrations/0020_shelf_code_length_topic_length.py`.

### Decision 4 — `help_text` is always on; no setting

A column's `help_text` is the description of every field the package
synthesizes for it, output and input. There is no setting, because the only
sane value is "on".

- A consumer-authored field is untouched: an explicit description wins, and an
  annotation-only override (`code: str`) publishes none. That override is the
  per-field opt-out, on scalars and relations alike.
- An `auto` annotation is synthesized, so it gets the text.
- An empty or missing `help_text` publishes no description.
- A lazy translation renders in the language active when the field is built.

**The helper.** `help_text_description(field)` in
`django_strawberry_framework/utils/introspection.py`, beside
`django_strawberry_framework/utils/introspection.py::text`, returns `None` when
the field's `help_text` is missing or falsy (read with `getattr(..., None)`,
since a reverse relation has none), and otherwise returns it rendered through
`text`.
`django_strawberry_framework/rest_framework/serializer_converter.py::serializer_field_description`
uses it for its text part and keeps its constraint summary. A truthy value
that is not text is rendered, not refused.

### Decision 5 — The description is attached where each field object is built

**Relations and file columns**, in
`django_strawberry_framework/types/resolvers.py::_attach_generated_resolvers`:
pass `description=` to the `strawberry.field(...)` it already builds. Withhold
the description when the name is in `consumer_authored_fields`. The relation
resolver keeps its narrower skip, `consumer_assigned_relation_fields`, so an
annotation-only relation override gets its resolver and no text.

**The connection sibling**, in
`django_strawberry_framework/types/finalizer.py::_synthesize_relation_connections`:
set the same text on the `<field>Connection` field. `"connection"` is the
default `Meta.relation_shapes` value and removes the list field, so without
this the text would vanish.

**Scalars**, in
`django_strawberry_framework/types/finalizer.py::finalize_django_types`:
inside the Phase 3 loop, immediately before that type's own `strawberry.type`
call, assign `strawberry.field(description=...)` for a selected field that has
a text, when its name

- is annotated on the type (so a Relay type's suppressed primary key is left
  alone),
- is not in `consumer_authored_fields`, and
- is stored as an attribute by no class in the MRO
  (`django_strawberry_framework/utils/introspection.py::class_mro_attr`, passed
  `django_strawberry_framework/types/finalizer.py::_MISSING_CLASS_MEMBER` as
  its default, so a mixin's `title = None` counts as stored), so a mixin's
  field, plain default or property is left alone.

The place matters: attached any earlier, a child type would see its parent's
not-yet-decorated field and lose its own text.

**Inputs**: one `description` keyword each, in the field kwargs of
`django_strawberry_framework/mutations/inputs.py::build_mutation_input` (the
column's text) and
`django_strawberry_framework/forms/inputs.py::build_form_input_class` (the
form field's own text, never the column's; a `ModelForm` copies the column's
text onto its field).
`django_strawberry_framework/forms/inputs.py::_form_basis_content_identity`
does not change: the generated input name ignores the text, so adding it would
make a schema that builds today raise. Two hook-supplied field sets that
differ only in `help_text` therefore share the first one's input.

### Decision 6 — A declared `choices_enum` is reused through soft-dependency detection

In `django_strawberry_framework/types/converters.py::convert_choices_to_enum`,
after the registry cache check: when the field is an instance of a class that
`django_strawberry_framework/utils/imports.py::loaded_attr` returns, called as
`loaded_attr("django_choices_field", "TextChoicesField")` and the same for
`"IntegerChoicesField"`, and the field's `choices_enum` is not one the library
made
(`django_strawberry_framework/utils/introspection.py::defined_in`, called as
`defined_in(choices_enum, ("django_choices_field",))`):

1. wrap `choices_enum` with `strawberry.enum` only when
   `strawberry.types.enum.has_enum_definition` is false of it, so an already
   decorated enum keeps the project's name and description;
2. register it under `(model, field_name)`, as a generated enum is;
3. return it.

Everything else takes the generated path. That includes a field declared with
plain `choices=`: the library sets `choices_enum` on it too, to an enum it
always names `ChoicesEnum`, and two of those break the schema build. It also
includes the computed column of a `GeneratedField`, whose clone is rebuilt
from its `choices`. `loaded_attr` never imports: a model that declares the
field has already loaded the module, and absence is the plain generated path.

- A reused enum publishes its member names (`STANDARD`); a generated enum's
  members are spelled from the stored values (`std`). Adopting reuse therefore
  changes a column's published values.
- Two inputs still publish a generated enum of their own: a hand-declared
  serializer `ChoiceField`, and a form `ChoiceField` that lists fewer values
  than the column.
- No `BLANK` member is added to the reused enum and a blank column is not
  refused: a blank `TextChoicesField` must also be `null=True` and reads `""`
  as `None`. Two rules, below, make that hold on the write side too. A
  hand-declared `ChoiceField` with `allow_blank=True` keeps `BLANK` in its own
  enum, and writing it stores null.
- Member names are not checked: graphql-core refuses an unpublishable one at
  schema build, and an enum may publish by value or through the name
  converter.
- `registry.clear()` needs no teardown: the enum keeps its Strawberry
  definition, so step 1 finds it and does not wrap again.
- A name collision, with a generated enum or between two declared enums of one
  class name (two models that each nest `class Status(TextChoices)`), stays
  Strawberry's own `DuplicatedTypeName`. The remedy is to decorate the declared
  enum, `@strawberry.enum(name="BookStatus")`, which step 1 keeps. Card `068`
  owns generated naming.

**The two blank rules.** Both are the column's own, with no check for the
library:

- `django_strawberry_framework/types/converters.py::_column_admits_empty_string`
  also requires that `column.to_python("")` is not `None`, checked last, after
  `blank` and `empty_strings_allowed`, because an integer column's
  `to_python("")` raises. The write side reads the same function, through
  `choice_column_pairs` and `choice_column_values`, so a required form
  `ChoiceField` over the column does not get a second enum. A blank
  `TextChoicesField` declared with plain `choices=` loses its unreadable
  `BLANK` member too; a plain Django text column keeps its own.
- `django_strawberry_framework/rest_framework/serializer_converter.py::_reject_choice_values_the_column_does_not_list`
  accepts an admitted value that the column reads back (`_stored_choice_value`)
  as `None` when the column is `null=True`, since it stores null. DRF builds a
  nullable blank `TextChoicesField` with `allow_blank=True`, so a default
  `ModelSerializer` over one would otherwise raise `ConfigurationError`. `""`
  over an `IntegerField` stays refused, since `to_python("")` raises there.

`django-choices-field>=4.0.0` joins `[dependency-groups].dev` and `uv.lock`
with no upper cap: `5.0.0` declares support for Django 6.1 and Python 3.14 but
needs Python 3.11, and the 3.10 floor resolves `4.0.0`. It is a development
dependency only: no packaging extra, and no `*_FLOOR` constant or
`SOFT_FLOOR_PACKAGES` entry, since no install hint names it.

### Decision 7 — `FieldError` keying is the shipped key-map contract; no toggle

Built. Every flavor keys a `FieldError` to the input field the client sent,
through `django_strawberry_framework/utils/errors.py::build_error_key_map`. A
non-field error is `"__all__"`, and a name the input does not expose keeps its
validator-side name. There is no casing setting, because a casing function
cannot express a foreign key suffix (`category` / `categoryId`) or a renamed
input field. `examples/fakeshop/test_query/test_mutation_error_keys_api.py`
pins the matrix.

### Decision 8 — Pagination rejections carry `PAGINATION_INVALID` (shipped)

Built. Every `django_strawberry_framework/utils/connections.py::PaginationArgumentError`
carries `extensions.code`
`django_strawberry_framework/utils/errors.py::PAGINATION_INVALID_ERROR_CODE`,
which the production error policy passes through unmasked.
`examples/fakeshop/test_query/test_connection_pagination_api.py` pins it.

### Decision 9 — Joint `0.0.16` cut — this card bumps nothing

Cards `052` to `055` share `0.0.16`, a joint version cut owned by the last to
land, card `055` ([`spec-055`][spec-055], Decision 11). The version already
reads `0.0.16`. This card moves no version, writes no `CHANGELOG.md` entry and
flips no GLOSSARY status; its new GLOSSARY rows read planned for `0.0.16`.

### Decision 10 — TODO anchors stage the unbuilt slices

A slice that lands in more than one commit places `TODO(spec-052 slice N)` at
the sites it still has to change and removes them in the commit that finishes
it. A slice that lands whole places none.

### Decision 11 — Board rows: cross-card rows are verified, the card's own stale rows are amended

Slice 5 edits the board in the kanban DB, never in the rendered files.

**Verify** the rows already on the board, and edit only on a mismatch:

- card `074`: the `CAMELCASE_ERRORS` row and the `through_defaults` refusal;
- card `055`: the joint-cut sentence in its Slice 5, the GLOSSARY-flip DoD and
  the dependency on this card.

**Add to card `055`** one row: its `CHANGELOG.md` entry names the new SDL
descriptions, `help_text` on every generated output and input field.

**Amend these seven `CardItem` rows** of this card, whose words are false for
what ships. The other rows stay.

- **1475** (scope). Everything before "Fail-loud is package doctrine" becomes:

  > A `through=` guard: a many-to-many whose through model has a required
  > extra column (beyond the two link keys, with no null, default or database
  > default, and nothing Django fills on insert) is refused with a
  > `ConfigurationError` naming the relation, the through model and the
  > columns, on the class whose generated write would call `.set()`. The model
  > flavor raises when the mutation class is created; the `ModelForm` and
  > serializer flavors raise when their input binds in
  > `finalize_django_types()`. A form or serializer that overrides the method
  > performing the write owns that write and is not refused, and a read-only
  > `DjangoType` never is.

- **1476** (scope). The first sentence becomes:

  > `GeneratedField` support: resolve the type from the field's `output_field`
  > in `django_strawberry_framework/types/converters.py::scalar_route`, so
  > types and filters publish one scalar (the upstream answer — 🍓
  > `strawberry_django/fields/types.py` #"GeneratedField"), make it nullable
  > when either the field or its `output_field` declares `null`, and exclude
  > the column from generated write inputs since it is database-computed.

- **1477** (scope) becomes:

  > Model `help_text` as the SDL field description: always on, with no
  > setting, on every generated output and input field. An explicit
  > consumer-declared description wins, and an annotation-only override
  > publishes none.

- **1481** (DoD) becomes:

  > A `through=` M2M with required extra columns fails before any request, on
  > the class that would write it, with a `ConfigurationError` naming the
  > through model and columns; an auto-created or fully-defaulted through
  > model is unaffected; package tests pin the refusal, and live coverage
  > proves an auto-created through still reaches `.set()`.

- **1482** (DoD) becomes:

  > A `GeneratedField` reached through `Meta.fields = "__all__"` or an
  > explicit field list converts via its `output_field` type, is nullable when
  > either the field or its `output_field` declares `null`, is absent from
  > generated write inputs, and is live-probed end-to-end.

- **1485** (DoD) becomes:

  > `FieldError.field` keying is uniform across every flavor:
  > `examples/fakeshop/test_query/test_mutation_error_keys_api.py` pins a
  > multi-word snake_case field live on the model, `ModelForm`, plain form,
  > serializer and `register` flavors.

- **1504** (note) becomes:

  > `docs/spec-052-parity_gap_closure-0_0_16.md` is the card's spec of record.

## Implementation plan

| Slice | Package files | New code |
|---|---|---|
| 1 | `utils/relations.py`, `mutations/sets.py`, `forms/inputs.py`, `rest_framework/sets.py` | one helper, three calls |
| 2 (built) | see [Decision 3](#decision-3--a-generatedfield-converts-through-its-output_field-and-never-enters-a-write-input) | none left |
| 3 | `utils/introspection.py`, `types/resolvers.py`, `types/finalizer.py`, `mutations/inputs.py`, `forms/inputs.py`, `rest_framework/serializer_converter.py` | one helper, a description at each site that builds a field |
| 4 | `types/converters.py`, `rest_framework/serializer_converter.py` | one branch, two one-line rules |
| 5 | none | docs and board only |

Each of the two new helpers is the only home of its rule: the guard's
predicate and message are not exported separately, and no site reads
`help_text` itself.

## Edge cases and constraints

- **Self-referential through with `through_fields`**: only the two named link
  keys are exempt; a third key to the same model is an extra column like any
  other. A symmetrical relation is guarded the same way.
- **A `GeneratedField` with a `help_text`** is described like any column.
- **A plain `Form`** (`DjangoFormMutation`) has no model column, so the guard
  never applies; its fields' `help_text` is published.
- **`django_choices_field`'s other field classes**, and a `TextChoicesField` or
  `IntegerChoicesField` declared with plain `choices=`, take the generated
  path, with no `BLANK` member where the column reads `""` as `None`.

## Test plan

Live tests go in `examples/fakeshop/test_query/`. Package tests are for what
the live schema cannot show, such as a refusal that stops it from loading.

- **Slice 1** — package tier. No new live test: the `altBranches` write in
  `examples/fakeshop/test_query/test_resource_policy_api.py::test_raw_pk_relation_lists_at_the_bound_execute`
  already proves `.set()` on an auto-created through.
  - `GlossaryTerm.related_terms` is refused, naming `kind`, on each flavor.
    The serializer declares the relation explicitly, since DRF makes a
    custom-through relation read-only.
  - `Card.glossary_terms` is accepted.
  - `Meta.exclude` of the relation builds; its field is not required
    (`blank=True`, and `required=False` on the declared serializer field).
  - One skip each for the form and the serializer flavor.
  - One row per predicate branch, a required `TextChoicesField` included: a
    `CharField` subclass in the test whose `get_prep_value("")` returns `None`
    stands in for it, so this slice does not need the library. A through model
    with `order_with_respect_to` is accepted.
- **Slice 2** — built. Live:
  `examples/fakeshop/test_query/test_library_generated_api.py`. In-process:
  `examples/fakeshop/tests/test_inspect_django_type.py`. Package tier: the
  modules under `tests/` that mirror the files Decision 3 names.
- **Slice 3**
  - Live, over the shipped schema: `Book.genres`, which `BookType` publishes
    as a list and a connection (`relation_shapes = {"genres": "both"}`) and
    `examples/fakeshop/apps/library/forms.py::BookGenresModelForm` as a form
    input (`examples/fakeshop/test_query/test_library_api.py`); and
    `username` on `UserType` and `RegisterInput`, whose text is Django's own
    (`examples/fakeshop/test_query/test_auth_api.py`).
  - Package: an explicit description wins; an annotation-only override
    publishes none, on a scalar and on a relation; lazy text renders; over a
    scalar column, a guarded mixin field without a default still raises, and a
    mixin field with a default, guarded or not, is still published; a child of
    a concrete parent type keeps the text.
  - `examples/fakeshop/tests/test_export_schema.py::test_fakeshop_sdl_matches_the_committed_snapshot`
    covers the SDL; its docstring gives the refresh commands. No new export
    test.
- **Slice 4**
  - Live, in `examples/fakeshop/test_query/test_converter_outputs_api.py`,
    with that suite's pattern of a model declared in the test with
    `managed = False`, so no example column and no migration: read, filter,
    write, and one enum type in the SDL. A nullable blank column is read and
    written through a default `ModelSerializer` and publishes no `BLANK`.
  - Package: with `django_choices_field` blocked by
    `tests/_soft_dependency.py::blocked_modules`, a choices column publishes
    its generated enum as before; an already decorated enum keeps the
    project's definition; two fields declared with plain `choices=` publish
    their own generated enums; a required form `ChoiceField` over a nullable
    blank column reuses the one enum; and `""` over an integer choices column
    is still refused.
- **Slice 5** — no new test.

## Doc updates

- **Slice 1**: `docs/README.md` "Model mutations", where it says a
  many-to-many input replaces the set: one sentence on the refusal and its
  remedies.
- **Slice 3**: `docs/README.md` "What just happened?": `help_text` is the
  field description, an explicit description wins, an annotation-only
  override opts out.
- **Slice 4**: `docs/README.md` "Installation", after the four optional
  packages: a `django-choices-field` column's `choices_enum` is reused, and
  `@strawberry.enum(name=...)` on the enum resolves a name collision.
  `START.md` "Soft deps": `django-choices-field`, observed only and not
  floor-pinned.
- **Slice 5**, in this order, since `import_spec_terms` reads only Done cards:
  1. add the glossary DB rows, one each for the through guard,
     `GeneratedField`, `help_text` descriptions and `choices_enum` reuse, and
     append each new anchor to this spec's `-terms.csv` with a link here; in
     the "Choice enum generation" row's body, say that a declared
     `choices_enum` is reused under its own member names, that a blank text
     column that reads `""` back as `None` gets no `BLANK`, and that a
     serializer's `""` over a nullable such column is accepted and stored as
     null; and limit "The member is the same on read, filter input and every
     write flavor", false for a declared enum on Decision 6's two inputs that
     publish their own;
  2. link one term from that CSV to the card (one `CardGlossaryTerm`), since
     a card with no linked term cannot be saved as Done
     (`docs/builder/worker-0.md` "Procedure" has the mechanics);
  3. flip the card to Done;
  4. run `manage.py import_spec_terms`, which writes the full set of links;
  5. regenerate `docs/GLOSSARY.md`, `docs/TREE.md`, `KANBAN.md` and
     `KANBAN.html`;
  6. in `TODAY.md` row 7, remove the "three small parity gaps open" clause and
     the parity-gap closure link, with its link definition if unused, and drop
     "parity-gap closure" from the "Release and acceptance work" paragraph.

## Risks and open questions

- **Card `055` works on shared files.** Read each target at `HEAD` when its
  slice starts. If `055` were to land first, the joint cut follows whichever
  card lands last.
- **The SDL changes for every documented column**, `User.username` included.
  That is the point of item 3; card `055`'s changelog row covers it.

## Out of scope (explicitly tracked elsewhere)

- `through_defaults` support: refused on card `074`.
- Enum naming and the enum cache: card `068`.
- The `0.0.16` cut, `CHANGELOG.md` entry and GLOSSARY status flips: card
  `055`.
- The beta cut and its parity claim: card `059`.

## Definition of done

- [ ] Slice 1: the guard refuses on all three flavors as Decision 2 states,
      and its tests pass.
- [ ] Slice 2: `GeneratedField` behaves as Decision 3 states, pinned live.
- [ ] Slice 3: `help_text` is published as Decisions 4 and 5 state, and
      `examples/fakeshop/schema.graphql` is refreshed.
- [ ] Slice 4: a declared `choices_enum` is the enum on the read type, the
      filters and every input that takes the column's own enum, and the absence
      of `django-choices-field` changes nothing.
- [ ] Items 5 and 6: their tests are green in CI.
- [ ] Slice 5: the seven card rows are amended, card `055`'s row is added, and
      the rows on cards `074` and `055` are confirmed.
- [ ] Docs folded in, the card flipped Done, `import_spec_terms --check` green,
      and the glossary and board regenerated.
- [ ] Full suite green under `fail_under = 100` in GitHub Actions. No version
      move, GLOSSARY status flip or `CHANGELOG.md` entry.

<!-- LINK DEFINITIONS -->

<!-- Root -->

<!-- docs/ -->
[glossary]: GLOSSARY.md
[glossary-auth-mutations]: GLOSSARY.md#auth-mutations
[glossary-auto-typed-annotations]: GLOSSARY.md#auto-typed-annotations
[glossary-choice-enum-generation]: GLOSSARY.md#choice-enum-generation
[glossary-configurationerror]: GLOSSARY.md#configurationerror
[glossary-djangoconnectionfield]: GLOSSARY.md#djangoconnectionfield
[glossary-djangofiletype]: GLOSSARY.md#djangofiletype
[glossary-djangoformmutation]: GLOSSARY.md#djangoformmutation
[glossary-djangoimagetype]: GLOSSARY.md#djangoimagetype
[glossary-djangomodelformmutation]: GLOSSARY.md#djangomodelformmutation
[glossary-djangomutation]: GLOSSARY.md#djangomutation
[glossary-djangotype]: GLOSSARY.md#djangotype
[glossary-eviction-simulated-absence]: GLOSSARY.md#eviction-simulated-absence
[glossary-fielderror-envelope]: GLOSSARY.md#fielderror-envelope
[glossary-filterset]: GLOSSARY.md#filterset
[glossary-finalize_django_types]: GLOSSARY.md#finalize_django_types
[glossary-input-type-generation]: GLOSSARY.md#input-type-generation
[glossary-joint-version-cut]: GLOSSARY.md#joint-version-cut
[glossary-live-first-coverage-mandate]: GLOSSARY.md#live-first-coverage-mandate
[glossary-metachoice_enum_names]: GLOSSARY.md#metachoice_enum_names
[glossary-metaexclude]: GLOSSARY.md#metaexclude
[glossary-metafields]: GLOSSARY.md#metafields
[glossary-metafilesystem_path_fields]: GLOSSARY.md#metafilesystem_path_fields
[glossary-metamodel]: GLOSSARY.md#metamodel
[glossary-metanullable_overrides]: GLOSSARY.md#metanullable_overrides
[glossary-metarelation_shapes]: GLOSSARY.md#metarelation_shapes
[glossary-metarequired_overrides]: GLOSSARY.md#metarequired_overrides
[glossary-orderset]: GLOSSARY.md#orderset
[glossary-paginationargumenterror]: GLOSSARY.md#paginationargumenterror
[glossary-production-error-policy]: GLOSSARY.md#production-error-policy
[glossary-relation-handling]: GLOSSARY.md#relation-handling
[glossary-relay-node-integration]: GLOSSARY.md#relay-node-integration
[glossary-scalar-field-conversion]: GLOSSARY.md#scalar-field-conversion
[glossary-scalar-field-override-semantics]: GLOSSARY.md#scalar-field-override-semantics
[glossary-schema-export-management-command]: GLOSSARY.md#schema-export-management-command
[glossary-schema-introspection-management-command]: GLOSSARY.md#schema-introspection-management-command
[glossary-serializermutation]: GLOSSARY.md#serializermutation
[glossary-soft-dependency]: GLOSSARY.md#soft-dependency
[glossary-specialized-scalar-conversions]: GLOSSARY.md#specialized-scalar-conversions

<!-- docs/SPECS/ -->
[spec-055]: SPECS/spec-055-boundary_dry_squeeze-0_0_16.md

<!-- docs/builder/ -->

<!-- django_strawberry_framework/ -->

<!-- tests/ -->

<!-- examples/ -->

<!-- scripts/ -->

<!-- .venv/ -->

<!-- External -->
[upstream-graphene-converter]: ../../django-graphene-filters/.venv/lib/python3.14/site-packages/graphene_django/converter.py
[upstream-graphene-form-converter]: ../../django-graphene-filters/.venv/lib/python3.14/site-packages/graphene_django/forms/converter.py
[upstream-graphene-settings]: ../../django-graphene-filters/.venv/lib/python3.14/site-packages/graphene_django/settings.py
[upstream-strawberry-field-types]: ../../strawberry-django-main/strawberry_django/fields/types.py
[upstream-strawberry-mutation-resolvers]: ../../strawberry-django-main/strawberry_django/mutations/resolvers.py
[upstream-strawberry-settings]: ../../strawberry-django-main/strawberry_django/settings.py

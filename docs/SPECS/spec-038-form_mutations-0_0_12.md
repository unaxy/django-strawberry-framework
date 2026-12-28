# Spec: Form-based mutations — `DjangoFormMutation` / `DjangoModelFormMutation` on the DRF-shaped `class Meta` surface, reusing the shared `FieldError` envelope and the `DjangoMutation` foundation

The **form-validated** write flavor on top of the model-driven mutation
foundation [`spec-036`][spec-036] defines: two bases —
[`DjangoFormMutation`][glossary-djangoformmutation] (a Django `Form`) and
[`DjangoModelFormMutation`][glossary-djangomodelformmutation] (a `ModelForm`) —
declared through a nested `class Meta` (`Meta.form_class`, the DRF / graphene-django
shape, **not** graphene's `MutationOptions` / `__init_subclass_with_meta__`
pattern). It is a Required [`graphene-django`][upstream-forms-mutation] parity item:
graphene-django ships `DjangoFormMutation` / `DjangoModelFormMutation` as the
dominant write-side abstraction for consumers who already encode their validation in
a `Form` / `ModelForm`. The flavor reuses the contracts [`spec-036`][spec-036]
defines: the shared [`errors: list[FieldError]`][glossary-fielderror-envelope]
envelope (populated here from `form.errors`), the generated `<Name>Payload` wrapper
with its uniform `node` / `result` object slot, the
[`DjangoMutationField`][glossary-djangomutationfield] exposure factory, the
write-authorization seam ([`DjangoModelPermission`][glossary-djangomodelpermission] /
`Meta.permission_classes` / `check_permission`), and the overridable
[`_resolve_model`][spec-036] seam ([`spec-036`][spec-036] Decision 5) through which
the form flavor supplies its model from `form_class._meta.model`. The form-specific
machinery is the `forms/converter.py` form-field → Strawberry-input mapping and a
form pipeline (`is_valid()` → `form.errors` → `FieldError` → `form.save()`) in place
of the model-construct + `full_clean()` heart of the [`spec-036`][spec-036] resolver.

Status: **SHIPPED (`0.0.12`)** — card [`DONE-038-0.0.12`][kanban]. The
[Slice checklist](#slice-checklist) stays unticked; the `Status:` line is the
completion source of truth.

Owner: package maintainer.

Related specs: [`spec-036-mutations-0_0_11.md`][spec-036] (the foundation this flavor
extends: the [`FieldError` envelope][glossary-fielderror-envelope], the
`<Name>Payload` uniform slot, the [`DjangoMutationField`][glossary-djangomutationfield]
factory, the [`DjangoModelPermission`][glossary-djangomodelpermission] write-auth
seam, and the [`_resolve_model`][spec-036] hook);
[`spec-037-upload_file_image_mapping-0_0_11.md`][spec-037] (the
[`Upload`][glossary-upload-scalar] scalar a form's `forms.FileField` /
`forms.ImageField` maps to, [Edge cases](#edge-cases-and-constraints));
[`spec-034-permissions-0_0_10.md`][spec-034] (the [`get_queryset`][glossary-get_queryset-visibility-hook]
visibility hook the `update` locate composes with);
[`spec-027-filters-0_0_8.md`][spec-027] / [`spec-028-orders-0_0_8.md`][spec-028]
(the set-family subpackage layout / phase-2.5 binding / materialize-before-`Schema`
discipline `mutations/` and `forms/` follow);
[`spec-010-foundation-0_0_4.md`][spec-010] (the relation-override contract the
input generation honors).

Each Decision's justification and rejected alternatives live in the rationale companion
[`docs/SPECS/appx/spec-038-form_mutations-0_0_12-rationale.md`][spec-038-rationale].

## Key glossary references

Skim these [`docs/GLOSSARY.md`][glossary] entries first — they anchor the
vocabulary used throughout the spec:

- [`DjangoFormMutation`][glossary-djangoformmutation] /
  [`DjangoModelFormMutation`][glossary-djangomodelformmutation] — the two subjects.
  Both consume a Django `Form` / `ModelForm` (`Meta.form_class`) and surface
  validation through the shared [`FieldError` envelope][glossary-fielderror-envelope]
  (populated from `form.errors`). **The one point the entries must not blur:**
  **only `DjangoModelFormMutation` subclasses [`DjangoMutation`][glossary-djangomutation]**
  (it has a model, so it returns the post-save object in the uniform `node` / `result`
  slot), while the **plain `DjangoFormMutation` is a model-less sibling** — its own
  declaration ledger, no `DjangoType` object slot, the pinned `ok` + `errors` payload
  ([Decision 6](#decision-6--base-class-strategy-djangomodelformmutation-rides-the-djangomutation-base-the-plain-form-is-the-model-less-sibling)) —
  accepted by the **generalized mutation-field family**
  ([Decision 5](#decision-5--public-surface-djangoformmutation--djangomodelformmutation-exported-from-the-root)).
- [`DjangoMutation`][glossary-djangomutation] /
  [Input type generation][glossary-input-type-generation] /
  [`DjangoMutationField`][glossary-djangomutationfield] — the
  [`spec-036`][spec-036] foundation the form flavor builds on. The form flavor reuses the
  [`DjangoMutationField`][glossary-djangomutationfield] exposure factory and the
  generated-payload lifecycle, and `DjangoModelFormMutation` subclasses the
  [`DjangoMutation`][glossary-djangomutation] base outright; the input *generation*,
  by contrast, is **form-derived here**, not model-derived
  ([Decision 7](#decision-7--form-field--strawberry-input-mapping-the-form-is-the-input-source-of-truth)).
- [`FieldError` envelope][glossary-fielderror-envelope] — the shared error contract
  [`spec-036`][spec-036] defines for every write flavor. A form mutation maps
  `form.errors` (a `field → [messages]` dict, with the form's `NON_FIELD_ERRORS`
  bucket) onto that same envelope, keying form-level errors to the same
  `"__all__"` sentinel `036` pinned
  ([Decision 8](#decision-8--resolver-pipeline-instantiate--is_valid--formerrors--save--optimizer-re-fetch--payload)).
- [`DjangoModelPermission`][glossary-djangomodelpermission] — the default
  write-authorization class the `ModelForm` flavor inherits unchanged (the form's
  model resolves the `add` / `change` perm); the plain-`Form` flavor's permission
  default is settled in
  [Decision 11](#decision-11--write-authorization-reuse-the-036-seam-djangomodelpermission-for-the-modelform-explicit-classes-for-the-plain-form).
- [`get_queryset` visibility hook][glossary-get_queryset-visibility-hook] /
  [`apply_cascade_permissions`][glossary-apply_cascade_permissions] — the
  visibility seam the `update` locate composes with: a `DjangoModelFormMutation`
  `update` binds the form to a row located through the target type's
  [`get_queryset`][glossary-get_queryset-visibility-hook], so a hidden row is
  not-found, never an existence leak — the same contract `036`'s model-driven
  `update` uses
  ([Decision 8](#decision-8--resolver-pipeline-instantiate--is_valid--formerrors--save--optimizer-re-fetch--payload)).
- [`DjangoOptimizerExtension`][glossary-djangooptimizerextension] /
  [`only()` projection][glossary-only-projection] — the post-save re-fetch
  cooperation. The `ModelForm` payload's object is re-fetched and optimizer-planned
  for the response selection through the **same** `036` re-fetch path, so the
  [`spec-035`][spec-035] **G2** mutation gate (keep `select_related` /
  `prefetch_related`, introduce no `.only(...)`) comes for free
  ([Decision 9](#decision-9--optimizer-composition-the-modelform-payload-re-fetch-rides-the-spec-036-g2-path)).
- [`Meta.primary`][glossary-metaprimary] / [`Meta.model`][glossary-metamodel] /
  [`DjangoType`][glossary-djangotype] — the return-payload type resolves the form
  model's **primary** [`DjangoType`][glossary-djangotype] through the registry
  primary lookup, exactly as `036`'s `DjangoMutation` does
  ([Decision 6](#decision-6--base-class-strategy-djangomodelformmutation-rides-the-djangomutation-base-the-plain-form-is-the-model-less-sibling)).
- [`Meta.fields`][glossary-metafields] / [`Meta.exclude`][glossary-metaexclude] —
  the `only_fields` / `exclude_fields` graphene-django surface, here named for the
  package's own [`Meta.fields`][glossary-metafields] / [`Meta.exclude`][glossary-metaexclude]
  shape, narrowing which **form** fields become input fields
  ([Decision 7](#decision-7--form-field--strawberry-input-mapping-the-form-is-the-input-source-of-truth)).
- [Scalar field conversion][glossary-scalar-field-conversion] /
  [Choice enum generation][glossary-choice-enum-generation] /
  [`Upload` scalar][glossary-upload-scalar] — the converters the form-field mapping
  reuses where a form field's type overlaps a Django column type (so a
  form-derived input field resolves to the same scalar / enum / `Upload` the
  read side and the `036` model-driven input use; a choice field whose static
  choices admit fewer of the column's values publishes a generated enum of the
  values it admits)
  ([Decision 7](#decision-7--form-field--strawberry-input-mapping-the-form-is-the-input-source-of-truth)).
- [`ConfigurationError`][glossary-configurationerror] /
  [`SyncMisuseError`][glossary-syncmisuseerror] — the validation / misuse
  exceptions the form flavor raises: `ConfigurationError` at form-mutation-class
  creation (missing `Meta.form_class`, a non-`Form` / non-`ModelForm` value, a
  `ModelForm` with no resolvable model), and `SyncMisuseError` when a sync form
  pipeline meets an `async def` target
  [`get_queryset`][glossary-get_queryset-visibility-hook] (the discipline `036`
  routes through).
- [`SerializerMutation`][glossary-serializermutation] / [Auth mutations][glossary-auth-mutations]
  — the sibling write flavors on the same `036` envelope; named here only to fix
  the out-of-scope boundary ([Out of scope](#out-of-scope-explicitly-tracked-elsewhere)).
- [Cross-subsystem invariants][glossary-cross-subsystem-invariants] /
  [`FieldSet`][glossary-fieldset] / [Per-field permission hooks][glossary-per-field-permission-hooks]
  — the invariant a form mutation keeps (a `DjangoType` `Meta` key is promoted only
  when its subsystem applies it end-to-end). A form mutation adds **no** `DjangoType`
  `Meta` key, so [`DEFERRED_META_KEYS`][types-base] is untouched
  ([Decision 13](#decision-13--finalization-seam-reuse-the-mutation-phase-25-bind-no-deferred_meta_keys-change)).

Project conventions that shape the flavor:

- [`AGENTS.md`][agents] — the test-placement rule (package-internal form-converter /
  base / resolver mechanics under [`tests/forms/`][test-forms] mirroring source;
  live consumer behavior over `/graphql/` when a realistic request reaches it —
  [Decision 12](#decision-12--live-coverage-products-grows-a-modelform-and-a-plain-form-mutation));
  the settings-keys-only-when-needed rule (the form flavor adds no settings key).
- [`START.md`][start] — "Meta classes on every consumer surface": the decisive rule
  for [Decision 3](#decision-3--class-meta-surface-not-graphenes-mutationoptions);
  also the behavior-from-`strawberry-graphql-django`, surface-from-`django-graphene-filters`
  + DRF rule (the form mutation is a graphene-django surface borrow on a Strawberry
  engine).
- [`CONTRIBUTING.md`][contributing] — the 100% coverage target
  (`fail_under = 100`); every converter branch, the `is_valid()` / `form.errors`
  paths, the `save()` path, and both base classes earn coverage in
  [`tests/forms/`][test-forms] plus the live products suite.
- [`GOAL.md`][goal] — success-criterion 6 ("Write mutations declaratively from
  `ModelForm`, `ModelSerializer`, or auto-generated `Input` types — one shared
  `errors: [FieldError!]!` envelope across every flavor"); the form flavor is
  criterion 6's `ModelForm` flavor, plus the plain-`Form` flavor, which is **not** a
  criterion-6 item (criterion 6 names `ModelForm` / `ModelSerializer` / `Input`, not a
  bare `Form`): it is a graphene-django parity addition.

## Slice checklist

**Five slices: form-field converter + input generation (Slice 1), the two base
classes (Slice 2), the resolver pipeline + field exposure (Slice 3), the products
live form surface (Slice 4), and the docs (Slice 5).** Slices 1–3 are
package-internal; Slice 4 is the live consumer surface.

- [ ] Slice 1: form-field → Strawberry input mapping + the form-derived input
  generator (per
  [Decision 7](#decision-7--form-field--strawberry-input-mapping-the-form-is-the-input-source-of-truth))
  - [ ] [`forms/converter.py`][forms-converter]: a `convert_form_field(field)`
    registry (the graphene-django [`convert_form_field`][upstream-forms-converter]
    parity shape) returning the Strawberry annotation + required-ness for each
    supported form-field class (`CharField` / `ChoiceField` → `str`, `IntegerField` →
    `int`, `BooleanField` → `bool`, `FloatField` → `float`, `DecimalField` → `Decimal`,
    `DateField` / `DateTimeField` / `TimeField` → Python-native, `UUIDField` →
    `uuid.UUID`, `JSONField` → `strawberry.scalars.JSON` (its own row, or the
    `CharField` parent types a JSON payload as `String`),
    `ModelChoiceField` → the target's id, `ModelMultipleChoiceField` /
    `MultipleChoiceField` → `list[<id>]` / `list[str]`, `forms.FileField` /
    `forms.ImageField`, or any field rendered with a `forms.FileInput`, →
    [`Upload`][glossary-upload-scalar]). **Fail-loud dispatch:** the fallthrough default **raises** — supported classes are registered
    individually (subclasses map via MRO), bare `forms.Field` is an explicit exact-type
    special case → `str`, and **no base-`forms.Field` catch-all** is registered (which
    would shadow the raise), so a custom `forms.Field` subclass with no supported
    ancestor raises [`ConfigurationError`][glossary-configurationerror] naming the field
    and class. Where a form field maps to a Django column type the read side already
    converts, reuse the [Scalar field conversion][glossary-scalar-field-conversion] /
    [Choice enum generation][glossary-choice-enum-generation] registry rather than
    re-deriving the scalar; a choice field whose static choices admit fewer of a choice
    column's values publishes a generated enum of the admitted column values instead,
    and a field whose kind (`form_field_kind`) disagrees with its backing column's, other
    than a scalar field over a relation column, is a `ConfigurationError`; a built-in
    single-value field over a `JSONField` listing no choices (a column holding each value
    as given) is typed as the same field off-column (a `CharField` `String`), since the
    column stores what the field cleans.
    Record, per generated input field, a
    [`utils/inputs.py`][utils-inputs]`::InputFieldSpec` — the one reverse-map record
    type every write flavor shares, whose `target_name` on this path is the form's
    declared field name — carrying `kind ∈ {scalar, relation_single, relation_multi,
    file}` and a relation's build-time `related_model`, so the resolver can build a
    form-field-keyed payload: `categoryId` / `category_id`
    → `category` / `relation_single`, an `Upload` field flagged `file`
    ([Decision 7](#decision-7--form-field--strawberry-input-mapping-the-form-is-the-input-source-of-truth)). This module
    re-exports the four `kind` constants from
    [`utils/inputs.py`][utils-inputs], which defines them and the record type.
  - [ ] [`forms/inputs.py`][forms-inputs] (its own module, per the committed
    four-module `forms/` layout — [Decision 4](#decision-4--module-and-test-locations-forms-subpackage-mirroring-mutations)):
    build **two** `@strawberry.input` classes from the **form's declared fields**
    (`form_class.base_fields`, narrowed by `Meta.fields` / `Meta.exclude`) — `<FormClass>Input`
    (create; each field's requiredness from `field.required`, graphene-django parity)
    and `<FormClass>PartialInput` (update; model-backed fields optional, a **non-model
    extra field keeps its `field.required`**) — under the **shape-identity +
    naming + collision discipline** of `036` adapted to forms: identity `(form_class,
    operation kind, frozenset(effective field names), field-discovery basis content
    identity)`, canonical `<FormClass>Input` /
    shape-derived narrowed names, identical shapes dedupe (fields in the basis order
    whatever order `Meta.fields` lists them in), two distinct shapes on one
    name → finalize-time [`ConfigurationError`][glossary-configurationerror].
    Reuse [`utils/inputs.py`][utils-inputs]'s `build_strawberry_input_class` +
    `materialize_generated_input_class` core (the latter's ledger gives the collision
    raise for free) and materialize as module globals of the `forms` input namespace
    for the [`strawberry.lazy`][glossary-djangomutationfield] forward-ref. Normalize +
    fail-loud `Meta.fields` / `Meta.exclude` against `form_class.base_fields` (bare string,
    a lazy translation string or bytes-like value included, duplicates, unknown names,
    empty effective set → `ConfigurationError`, via the shared
    `utils/inputs.py::resolve_effective_fields` spine).
  - [ ] Package coverage: [`tests/forms/test_converter.py`][test-forms] — each
    supported scalar form-field class → its annotation + required-ness; the relation
    and file decode kinds; the unknown
    form-field [`ConfigurationError`][glossary-configurationerror]. And
    [`tests/forms/test_inputs.py`][test-forms] — the
    `ModelChoiceField` / `ModelMultipleChoiceField` id mapping (Relay-`GlobalID`
    vs raw pk by the target's primary [`DjangoType`][glossary-djangotype]); the
    `forms.FileField` → [`Upload`][glossary-upload-scalar] mapping; the form-derived
    input shape (fields
    from `form_class.base_fields`, required-ness from `field.required`, `Meta.fields` /
    `Meta.exclude` narrowing, a form-only non-model field included), materialized as a
    module global.
- [ ] Slice 2: the `DjangoFormMutation` / `DjangoModelFormMutation` bases + `Meta`
  validation + the phase-2.5 bind (per
  [Decision 5](#decision-5--public-surface-djangoformmutation--djangomodelformmutation-exported-from-the-root)
  /
  [Decision 6](#decision-6--base-class-strategy-djangomodelformmutation-rides-the-djangomutation-base-the-plain-form-is-the-model-less-sibling))
  - [ ] [`mutations/sets.py`][mutations-sets]: the class-creation validation is the
    overridable `DjangoMutation._validate_meta(meta)` classmethod the metaclass
    invokes (the model base's own body validates the model matrix), beside the
    overridable `build_input(meta, primary_type)` bind hook +
    `input_type_name(meta)` / `input_module_path` + `resolve_sync` / `resolve_async`
    seams ([Decision 5](#decision-5--public-surface-djangoformmutation--djangomodelformmutation-exported-from-the-root)
    / [Decision 6](#decision-6--base-class-strategy-djangomodelformmutation-rides-the-djangomutation-base-the-plain-form-is-the-model-less-sibling)),
    each defaulting to the model behavior.
  - [ ] [`forms/sets.py`][forms-sets]: `DjangoModelFormMutation` (subclasses
    [`DjangoMutation`][glossary-djangomutation], overriding [`_resolve_model`][spec-036]
    → `Meta.form_class._meta.model`, plus the `_validate_meta` / `build_input` /
    `input_type_name` / `input_module_path` seams above, with `_resolver_module` /
    `_resolver_entry` pointing the inherited `resolve_sync` at the form pipeline) and
    `DjangoFormMutation` (the model-less sibling — the shared metaclass over its own declaration
    registry + `bind_form_mutations()` wired into [`types/finalizer.py`][types-finalizer],
    [Decision 6](#decision-6--base-class-strategy-djangomodelformmutation-rides-the-djangomutation-base-the-plain-form-is-the-model-less-sibling)
    / [Decision 13](#decision-13--finalization-seam-reuse-the-mutation-phase-25-bind-no-deferred_meta_keys-change)).
    The form-flavor `_validate_meta` override: `Meta.form_class` is required. In
    Django, **`forms.ModelForm` is NOT a subclass of `forms.Form`** — both are
    siblings under `forms.BaseForm` (`issubclass(ModelForm, Form)` is `False`;
    `ModelForm` → `BaseModelForm` → `BaseForm`, `Form` → `BaseForm`). So the plain
    `DjangoFormMutation` **checks `issubclass(form_class, forms.ModelForm)` first** and
    raises a `ConfigurationError` naming `DjangoModelFormMutation` as the correct base
    (a *targeted* message — without this explicit check a bare `issubclass(…,
    forms.Form)` gate would still reject a `ModelForm`, but with a confusing generic
    "not a `Form`" message; and the targeting matters because, were a `ModelForm` let
    through, it would silently write via `form.save()` and return only `{ ok errors }`
    with no object slot, no `DjangoModelPermission` default, and no optimizer re-fetch,
    defeating the two-base split). It then requires a `forms.Form` subclass.
    `DjangoModelFormMutation` requires a `forms.ModelForm` subclass. The check runs
    **before** `_resolve_model` (so a missing / wrong-type `form_class` is a clean
    [`ConfigurationError`][glossary-configurationerror], never a raw `AttributeError`
    from `form_class._meta.model`); a `ModelForm` with no resolvable `_meta.model`
    raises. **`operation` is split by base:** `DjangoModelFormMutation` requires
    `Meta.operation ∈ {"create", "update"}` (a `"delete"` form mutation is **rejected**
    — the form flavor has no delete pipeline,
    [Decision 10](#decision-10--operations-create--update-for-the-modelform-no-form-delete)),
    and its shape-identity operation component is that value; the plain
    `DjangoFormMutation` **rejects any `Meta.operation`** as unsupported (a model-less
    mutation has no model operation — Decision 10) and uses the fixed identity
    sentinel **`"form"`** for the operation component of its input-shape cache key,
    whose fourth component is the field-discovery basis content identity
    ([Decision 7](#decision-7--form-field--strawberry-input-mapping-the-form-is-the-input-source-of-truth)).
    There are **two** allowed-key sets, not one:
    `forms/sets.py::_ALLOWED_MODELFORM_META_KEYS` is
    `MODEL_BACKED_WRITE_META_KEYS | {form_class}` =
    `{fields, exclude, permission_classes, operation, select_for_update, form_class}`,
    and `forms/sets.py::_ALLOWED_PLAIN_FORM_META_KEYS` is
    `COMMON_WRITE_META_KEYS | {form_class}` =
    `{fields, exclude, permission_classes, form_class}`. Both add `form_class` and drop
    `model` / `input_class` / `partial_input_class`; the plain set additionally drops
    `operation` (Decision 10) **and** `select_for_update`, since row locking is a
    model-backed key a model-less mutation has nothing to lock with.
    `Meta.fields` / `Meta.exclude` are mutually exclusive.
  - [ ] No change to [`DEFERRED_META_KEYS`][types-base] / `ALLOWED_META_KEYS`: a
    form-mutation `Meta` is its own validation namespace
    ([Decision 13](#decision-13--finalization-seam-reuse-the-mutation-phase-25-bind-no-deferred_meta_keys-change)).
  - [ ] Package coverage: [`tests/forms/test_sets.py`][test-forms] — the `Meta`
    validation matrix (missing / wrong-type `form_class`, a `ModelForm` on the plain
    base rejected naming `DjangoModelFormMutation`, `ModelForm`-with-no-model,
    `DjangoModelFormMutation` `operation = "delete"` rejected
    (`tests/test_write_mixins.py::test_every_flavor_applies_the_shared_meta_rules`),
    **any `Meta.operation`
    on the plain base rejected**, `form_class` accepted as a known key,
    `fields` + `exclude` both set, unknown key), **plain-form input dedupe** (the
    `"form"` sentinel — two plain mutations over one form + effective set dedupe),
    registration, finalizer binding (both the `DjangoMutation`-path bind and the
    `bind_form_mutations()` path), the no-registered-primary-type error for
    `DjangoModelFormMutation`
    (`tests/test_write_mixins.py::test_every_flavor_without_a_registered_primary_type_fails_finalize`),
    and, in [`tests/mutations/test_sets.py`][test-mutations], the
    model-flavor seam defaults (a `DjangoMutation` validates +
    materializes its model-column input).
- [ ] Slice 3: the form resolver pipeline + `DjangoMutationField` exposure (per
  [Decision 8](#decision-8--resolver-pipeline-instantiate--is_valid--formerrors--save--optimizer-re-fetch--payload)
  /
  [Decision 9](#decision-9--optimizer-composition-the-modelform-payload-re-fetch-rides-the-spec-036-g2-path))
  - [ ] [`forms/resolvers.py`][forms-resolvers]: the sync + async pipeline, in the
    order **locate → authorize → decode → construct/validate → write → re-fetch →
    return** ([Decision 8](#decision-8--resolver-pipeline-instantiate--is_valid--formerrors--save--optimizer-re-fetch--payload)) —
    (`update`) **locate** the row through the target type's
    [`get_queryset`][glossary-get_queryset-visibility-hook] (not-found → a `FieldError`
    on `id`, no existence leak); **authorize** via the inherited `check_permission` /
    `Meta.permission_classes`, **before** the decode, since the decode issues
    visibility-scoped queries an unauthorized caller must not be able to probe;
    **decode** the `data:` input via the reverse map into a form-field-keyed
    `provided_data` and a `provided_files` (files kept out of `data`), each relation id
    — `GlobalID` *or* **raw pk** — type-checked, resolved to the **visible** object
    through the related primary `DjangoType.get_queryset` (both branches) and
    converted by `to_field_name`
    (`obj.serializable_value(field.to_field_name)`, or `obj.pk` when the field sets
    none; a field that is no model-choice field takes the key the relation stores) before
    landing under the form field name, a hidden target, a visible one
    whose stored `to_field` key is `NULL`, or one an id matches only through the key
    column's collation, → field-keyed `FieldError`;
    **construct** the form once via the overridable
    `get_form_kwargs(info, *, data, files, instance=None)` hook — create:
    `form_class(**get_form_kwargs(info, data=provided_data, files=provided_files))`;
    **update (partial):** `form_class(**get_form_kwargs(info, data=provided_data,
    files=provided_files, instance=<row>))`, then every field of the form's **full
    declared** field set the input omitted and nothing bound, a file field excepted, is
    disabled on the bound form, so Django
    cleans its initial, the stored value (omitted fields preserved; a `forms.JSONField`
    sent a value binds its `prepare_value` of it, so a JSON string is stored as that
    string); **bind**
    each value under the keys its widget reads
    (`form.add_prefix`, a multi-key widget's own keys; a list longer than a
    `SplitArrayWidget`'s `size` → that field's `max_length` error; a
    `MultiWidget`'s `decompress` answering no list → a `ConfigurationError` before
    `is_valid()`, nothing written; a datetime `SplitDateTimeWidget.decompress` cannot
    convert to the current time zone's wall clock → that field's `invalid` error "Enter a
    value the current time zone can represent.", nothing written); **validate** via
    `form.is_valid()` — a failure maps
    `form.errors` onto the [`FieldError` envelope][glossary-fielderror-envelope] (each
    form field name re-keyed to the GraphQL input field the client sent, the form's
    `NON_FIELD_ERRORS` bucket → the `"__all__"` sentinel `036` defined, via the reused
    `validation_error_to_field_errors(ValidationError(form.errors.as_data()), key_map)`)
    and returns a null-object payload (on an update whose located row a concurrent
    transaction removed meanwhile, the skeleton's probe answers the `conflict` envelope
    on `id` instead); an explicit `null` a `null=False` column's own form field cleaned
    to a storable value (a `BooleanField`'s `False`, a `blank=True` text or
    text-choice column's `""`) → that column's field-keyed `null` error, nothing
    written; the same cleaning on a `null=True` column (a checkbox's `False`, an
    `ArrayField`'s `[]`, a consumer `CharField`'s `""` over a numeric, temporal or UUID
    column, a consumer `ModelChoiceField`'s row over a foreign key; a text column keeps
    a `""`) of an explicit `null`, or of a create's omission
    of a column with no `default` (nothing bound under any key the field's widget reads),
    → `NULL` stored, a model `clean()`'s value written;
    an update omitting a column, a foreign key's included, keeps its stored value
    (`NULL` included) where the form field's own cleaning of it would rewrite it, as
    does a `disabled` field's
    column, sent or omitted (the microseconds its `DateTimeInput` / `TimeInput` initial
    zeroes included), while a value a `get_form` /
    `get_form_kwargs` hook binds, a `clean_<field>` / form `clean()` sets or a model
    `clean()` sets is written, except a `clean_<field>`, form `clean()` or model
    `clean()` value equal to the form field's own cleaning of the
    stored value, which keeps the stored value (a consumer `save()` writes such a
    value); **write** via the form's
    save (`ModelForm`; an
    update and a client-assigned-key create split around `commit=False`) /
    `perform_mutate` (plain form), **wrapped by the `036` save-time mappers**
    (`save_or_field_errors`; a `ModelForm` update `forced_save_or_field_errors`: an
    `IntegrityError` or a consumer save-time Django `ValidationError` → envelope, a
    located row deleted before the update → `conflict`, no top-level error at write), the
    `ModelForm` save also mapping a `null=False` column the form cleaned
    to a value it cannot store (`None`, or `""` on a column that stores no empty string: a non-text choice column, an `ArrayField`) onto that
    column's field-keyed `null` error, and a `""` consumer code sets on a `null=True`
    column onto the column's own `to_python` refusal (code `invalid`) where it raises one,
    every such column of the row named only when the refused save's own exception is one
    of them refusing its value as its preparation sends it (another column's own
    exception raised inside the save propagates or maps as raised);
    **re-fetch**
    the saved object by pk + optimizer-plan (the `ModelForm` flavor); **return** the
    `<Name>Payload` (`node` / `result` for the `ModelForm`, the pinned `ok` + `errors`
    for the plain form). The whole pipeline runs inside one `transaction.atomic()`
    pinned to one write alias, behind a pre-transaction deadline check and over an
    immutable post-locate `authorized_pk` snapshot, and
    the async path runs the sync body in one `sync_to_async(thread_sensitive=True)`
    call — the same boundary `036` set.
  - [ ] [`mutations/fields.py`][mutations-fields]:
    [`DjangoMutationField`][glossary-djangomutationfield] is generic along three axes
    ([Decision 5](#decision-5--public-surface-djangoformmutation--djangomodelformmutation-exported-from-the-root)) —
    (a) the `_validate_mutation_target` check accepts the whole mutation family
    (it needs only the target's own validated `Meta`, recorded in a declaration
    ledger, not `issubclass(DjangoMutation)`); (b) `_resolve` dispatches to
    `mutation_cls.resolve_sync` / `resolve_async`, so a form flavor routes to
    [`forms/resolvers.py`][forms-resolvers]; (c) the synthesized `data:` lazy ref
    consults `mutation_cls.input_type_name(meta)` + `input_module_path`.
  - [ ] A valid `ModelForm` whose instance holds a value the database cannot store (a
    date, datetime, time or duration, a `clean_<field>`'s, form `clean()`'s or model
    `clean()`'s included; a decimal its column's own validators accept that
    PostgreSQL's `numeric` cannot hold or that SQLite stores as a value a bounded
    column cannot read back) answers that field's `invalid` error before the save,
    with nothing written; inside `is_valid()` such a column is that error before model
    validation converts it or a uniqueness or constraint check binds it in a query,
    beside the form's other errors; a `unique_for_date` / `unique_for_year` date check
    whose year the current time zone cannot bound is the date field's `invalid` error
    ([Decision 8](#decision-8--resolver-pipeline-instantiate--is_valid--formerrors--save--optimizer-re-fetch--payload)).
  - [ ] Package coverage: [`tests/forms/test_resolvers.py`][test-forms] — create /
    update happy paths, the `form.errors` → envelope (incl. a `NON_FIELD_ERRORS`
    `clean()` error → `"__all__"`), the **decode split** (`categoryId` → `{"category":
    pk}` in `data=`, an `Upload` → `files=`), the **partial update's disabled omitted fields**
    (omitted scalar / FK / M2M / file preserved, an omitted column a form field's
    cleaning would rewrite kept as stored while a consumer hook's, `clean_<field>`'s,
    form `clean()`'s or model `clean()`'s value other than that cleaning is written;
    `unique_item_per_category` on a one-field change), the **plain-form `ok` + `errors` payload**,
    sync + async, and the G2 plan-shape (the
    `ModelForm` re-fetch keeps `select_related` / `prefetch_related` and introduces no
    `.only(...)`). The `perform_mutate` default is pinned in
    [`tests/forms/test_sets.py`][test-forms] and its override live in
    `examples/fakeshop/test_query/test_form_construction_api.py`; the visibility-scoped
    `update` locate (hidden row → not-found) and write-auth denial vs success are live in
    [`test_products_api.py`][test-products-api].
- [ ] Slice 4: the products live form surface (per
  [Decision 12](#decision-12--live-coverage-products-grows-a-modelform-and-a-plain-form-mutation))
  - [ ] [`examples/fakeshop/apps/products/forms.py`][products-forms]: the
    `ItemModelForm` (`forms.ModelForm` over `Item`, with a `clean_name`),
    `ItemFileModelForm` (adds `Item.attachment`, the nullable `FileField`),
    `StampedItemModelForm` (requires a `user` constructor kwarg),
    `DefaultCategoryItemModelForm` (narrows `category` away and takes it as a kwarg),
    `ItemHoldModelForm` (over `ItemHold`, whose `item` is `blank=True, null=False`),
    and the plain `ContactForm` / `PingForm`; `products/schema.py` wraps them in
    `CreateItemViaForm` / `UpdateItemViaForm`, `CreateItemWithFileViaForm` /
    `UpdateItemWithFileViaForm`, `CreateStampedItemViaForm`,
    `CreateDefaultCategoryItemViaForm`, `CreateItemHoldViaForm` (each a
    `DjangoModelFormMutation`) and
    `SubmitContact` / `SubmitPing` (each a `DjangoFormMutation`).
  - [ ] [`test_products_api.py`][test-products-api] (seeded via `seed_data` /
    `create_users`): live `/graphql/` create / update through the `ModelForm`
    mutation; `categoryId` validating + writing through the form's `category` field;
    **partial-update preservation** (a `name`-only update preserves `category` /
    `description`, and `unique_item_per_category` fires on a one-field change); the
    `form.errors` envelope (`clean_<field>` keyed to the field's input name; the
    constraint error keyed to `"__all__"`); write authorization; the visibility-scoped `update`; **a
    raw `django.test.Client` multipart upload** to a form-backed `Upload` field
    (the file-routing contract); and the plain `Form` mutation's **success**
    (`ok: true`) **and** validation-failure (`ok: false`, field-keyed `errors`) shapes.
- [ ] Slice 5: doc updates (per [Doc updates](#doc-updates))
  - [ ] [`docs/GLOSSARY.md`][glossary] carries
    [`DjangoFormMutation`][glossary-djangoformmutation] /
    [`DjangoModelFormMutation`][glossary-djangomodelformmutation] as shipped, in
    **Public exports**, the **Index** and the **Mutations** browse-by-category row;
    [`docs/README.md`][docs-readme] / [`README.md`][readme] list form mutations;
    [`GOAL.md`][goal] criterion 6 names the `ModelForm` flavor; [`TODAY.md`][today]
    notes the products `ModelForm` write surface; [`docs/TREE.md`][tree] carries the
    `forms/` / [`tests/forms/`][test-forms] summary lines.

## Problem statement

The package's model-driven write side ([`spec-036`][spec-036]) is the
[`DjangoMutation`][glossary-djangomutation] base, auto-generated
[`Input` / `PartialInput`][glossary-input-type-generation] types, the shared
[`FieldError` envelope][glossary-fielderror-envelope], and `create` / `update` /
`delete` resolvers. It validates a write through Django **model** machinery —
construct / locate the instance, call `full_clean()`, `save()`.

But a large class of Django consumers already encode their write validation in a
`Form` / `ModelForm`, not on the model. graphene-django serves them with
[`DjangoFormMutation`][upstream-forms-mutation] (a plain `Form`) and
`DjangoModelFormMutation` (a `ModelForm`): the mutation runs `form.is_valid()`,
surfaces `form.errors` to the client, and `form.save()`s the object — reusing the
consumer's existing form, including its custom `clean_<field>` / `clean()` validation,
its widget coercions, and its declared (non-model) fields. Without an equivalent, a
graphene-django migrant with form-backed mutations must:

- rewrite each form's field-level and cross-field validation against the model's
  `full_clean()` (losing the `clean_<field>` / `clean()` logic the form already
  carries), and
- re-declare the input shape against the model's editable columns rather than the
  form's declared fields (a plain `Form` may declare fields that are *not* model
  columns — a `confirm_email`, a `captcha`, a computed field — which the
  model-driven [`spec-036`][spec-036] generator cannot express).

This is a Required `graphene-django` parity item with a single upstream
(`strawberry-graphql-django` ships no form-mutation flavor): graphene-django ships form
mutations as a first-class write surface, and [`GOAL.md`][goal] success-criterion 6
names `ModelForm` explicitly as a target write flavor. The flavor is **small in new
machinery** because [`spec-036`][spec-036] defines the reusable contracts (the
[`FieldError` envelope][glossary-fielderror-envelope], the payload wrapper, the
[`DjangoMutationField`][glossary-djangomutationfield] factory, the
[`DjangoModelPermission`][glossary-djangomodelpermission] seam, the
[`_resolve_model`][spec-036] hook): the form-specific parts are the form-field →
input mapping and the `is_valid()` → `form.errors` → `save()` pipeline that replaces
the model-construct + `full_clean()` heart.

## Current state

- **The flavor lives in `django_strawberry_framework/forms/`**:
  [`converter.py`][forms-converter] (`convert_form_field` + the decode-kind
  classifier `form_field_kind`), [`inputs.py`][forms-inputs] (the form-derived `<FormClass>Input` /
  `<FormClass>PartialInput` builder and its input namespace), [`sets.py`][forms-sets]
  (`DjangoModelFormMutation`, `DjangoFormMutation`, their `Meta` validation,
  `bind_form_mutations()`), and [`resolvers.py`][forms-resolvers] (the form pipeline).
  The package root [`__init__.py`][init] exports `DjangoFormMutation` /
  `DjangoModelFormMutation` beside the `036` mutation symbols.
- **It composes the `036` foundation through seams.**
  [`mutations/sets.py`][mutations-sets] `DjangoMutation` exposes the overridable
  [`_resolve_model(meta)`][spec-036], `_validate_meta(meta)`, `build_input(meta,
  primary_type)`, `input_type_name(meta)` / `input_module_path` and
  `resolve_sync` / `resolve_async` seams; `DjangoModelFormMutation` overrides each
  of the first four and points `resolve_sync` at the form pipeline through its
  `_resolver_module` / `_resolver_entry`, which `resolve_async` runs in one
  `sync_to_async` call.
  [`mutations/inputs.py`][mutations-inputs] carries the `build_payload_type`
  wrapper (the uniform `node` / `result` slot via `payload_object_slot`) over the
  public [`FieldError`][glossary-fielderror-envelope] type, which `utils/errors.py`
  defines beside the `NON_FIELD_ERROR_KEY = "__all__"` sentinel.
  [`mutations/resolvers.py`][mutations-resolvers] carries the helpers the form
  pipeline calls rather than re-implements: `run_write_pipeline_sync` (the
  one-`transaction.atomic()` skeleton), `locate_instance`, `authorize_or_raise`,
  `refetch_optimized`, `save_or_field_errors`, `make_resolver_entry`; the
  `validation_error_to_field_errors` mapper lives in `utils/errors.py`.
  [`mutations/fields.py`][mutations-fields]'s
  [`DjangoMutationField`][glossary-djangomutationfield] accepts any class a
  declaration ledger records (by identity).
  [`mutations/permissions.py`][mutations-permissions]'s
  [`DjangoModelPermission`][glossary-djangomodelpermission] checks the model the
  mutation resolved through `_resolve_model` at declaration, so the `ModelForm`
  flavor authorizes through the same default; `DenyAll` is the plain form's unset
  default.
- **The products app demonstrates both flavors** (`apps/products/forms.py` +
  `apps/products/schema.py`). The `Item` model carries the
  `unique_item_per_category` `UniqueConstraint` — a `ModelForm` over `Item` surfaces
  it as a `NON_FIELD_ERRORS` form error, the live `"__all__"`-sentinel coverage
  ([Decision 12](#decision-12--live-coverage-products-grows-a-modelform-and-a-plain-form-mutation)).

## Goals

1. **Ship `DjangoFormMutation` and `DjangoModelFormMutation` on the `class Meta`
   surface.** Both declared as a class with a nested `Meta` (`form_class` +
   optional `fields` / `exclude`), not a graphene `MutationOptions` /
   `__init_subclass_with_meta__` flow
   ([Decision 3](#decision-3--class-meta-surface-not-graphenes-mutationoptions) /
   [Decision 5](#decision-5--public-surface-djangoformmutation--djangomodelformmutation-exported-from-the-root)).
2. **Derive the input from the form's declared fields.** A `forms/converter.py`
   form-field → Strawberry-annotation registry, reusing the read-side scalar /
   enum / [`Upload`][glossary-upload-scalar] converters where the field types
   overlap, so the input shape is the form's contract — including fields a model
   does not have
   ([Decision 7](#decision-7--form-field--strawberry-input-mapping-the-form-is-the-input-source-of-truth)).
3. **Reuse the shared `FieldError` envelope.** Map `form.errors` (and the form's
   `NON_FIELD_ERRORS` bucket) onto the one
   [`FieldError`][glossary-fielderror-envelope] envelope `036` defined
   ([Decision 8](#decision-8--resolver-pipeline-instantiate--is_valid--formerrors--save--optimizer-re-fetch--payload)).
4. **Run the write through the form.** `form.is_valid()` → `form.save()`, sync and
   async, inside the one-`transaction.atomic()` boundary `036` set; the `ModelForm`
   payload's object is re-fetched and optimizer-planned for the response selection
   ([Decision 8](#decision-8--resolver-pipeline-instantiate--is_valid--formerrors--save--optimizer-re-fetch--payload)
   /
   [Decision 9](#decision-9--optimizer-composition-the-modelform-payload-re-fetch-rides-the-spec-036-g2-path)).
5. **Compose with the shipped permission + visibility seams.** The `ModelForm`
   flavor inherits [`DjangoModelPermission`][glossary-djangomodelpermission]
   write-auth and the visibility-scoped `update` locate unchanged
   ([Decision 11](#decision-11--write-authorization-reuse-the-036-seam-djangomodelpermission-for-the-modelform-explicit-classes-for-the-plain-form)).
6. **Ship the products live form surface** (Slice 4).

## Non-goals

- **DRF serializer mutations and auth mutations.** [`SerializerMutation`][glossary-serializermutation]
  (`Meta.serializer_class`) and [Auth mutations][glossary-auth-mutations] are sibling
  flavors with their own specs; they reuse the same envelope
  ([Out of scope](#out-of-scope-explicitly-tracked-elsewhere)).
- **Changing the `036` model-driven generator or the `FieldError` envelope.** The
  form flavor adds no member to [`FieldError`][glossary-fielderror-envelope] and does
  not re-open [`mutations/inputs.py`][mutations-inputs]'s model-column generator
  ([Decision 2](#decision-2--card-scope-boundary-the-two-form-flavors-ship-serializer--auth-stay-out-the-frozen-036-contracts-are-reused-unchanged)).
- **The `TestClient` *ergonomic* helper, NOT file-field correctness.** The form
  flavor **owns the runtime correctness** of `forms.FileField` / `forms.ImageField`:
  the `Upload` input typing, the `data=` / `files=` decode split, and
  `form_class(data=, files=, instance=)` construction
  ([Decision 8](#decision-8--resolver-pipeline-instantiate--is_valid--formerrors--save--optimizer-re-fetch--payload)),
  proven by a raw `django.test.Client` multipart live test for a form-backed
  `Upload` field (Slice 4). The *ergonomic* `TestClient` / `AsyncTestClient` wrapper
  is [`django_strawberry_framework/testing/`][testing-package]
  ([`TestClient`][glossary-testclient], [Edge cases](#edge-cases-and-constraints)).
- **Form `delete`.** graphene-django form mutations are create / update only; a
  `ModelForm` does not delete. A `delete` write stays the model-driven
  [`DjangoMutation`][glossary-djangomutation] (`Meta.operation = "delete"`)
  ([Decision 10](#decision-10--operations-create--update-for-the-modelform-no-form-delete)).
- **`Meta.return_field_name`.** graphene-django's per-mutation output-field-name
  key is **not** adopted; the `036`-frozen uniform `node` / `result` slot
  supersedes it for one cross-flavor client contract
  ([Decision 6](#decision-6--base-class-strategy-djangomodelformmutation-rides-the-djangomutation-base-the-plain-form-is-the-model-less-sibling)).
- **A new `DjangoType` `Meta` key or settings key**
  ([Decision 13](#decision-13--finalization-seam-reuse-the-mutation-phase-25-bind-no-deferred_meta_keys-change)).

## Borrowing posture

Form mutations are **Required `graphene-django` parity** with a single upstream:
`strawberry-graphql-django` ships no form-mutation flavor. The borrowing splits along the package's standing line — *surface-wise* copy
`graphene-django` / DRF (the `class Meta` + `Form` / `ModelForm` shape every Django
developer already knows), *behaviorally* keep the Strawberry engine and the
package's own optimizer-composed, permission-scoped, async-capable pipeline. The
*capabilities* of graphene-django's form mutations (run the form's validation,
surface `form.errors`, `form.save()` the object) are adopted at the **outcome**
level; the graphene `MutationOptions` / `ClientIDMutation` / `__init_subclass_with_meta__`
mechanism is **explicitly rejected** — it is the decorator-adjacent
metaclass-options surface the package replaces with a nested `class Meta`.

### Reference-package parity checkpoint

| Upstream | `django-strawberry-framework` | Status |
| --- | --- | --- |
| [`graphene_django.forms.mutation.DjangoFormMutation`][upstream-forms-mutation] (plain `Form`, `MutationOptions`) | [`DjangoFormMutation`][glossary-djangoformmutation] base + nested `Meta.form_class` ([Decision 3](#decision-3--class-meta-surface-not-graphenes-mutationoptions) / [Decision 6](#decision-6--base-class-strategy-djangomodelformmutation-rides-the-djangomutation-base-the-plain-form-is-the-model-less-sibling)) | shipped — borrow the capability, reject the `MutationOptions` surface |
| [`graphene_django.forms.mutation.DjangoModelFormMutation`][upstream-forms-mutation] (`ModelForm`, `model` from `form_class._meta.model`) | [`DjangoModelFormMutation`][glossary-djangomodelformmutation] subclassing [`DjangoMutation`][glossary-djangomutation] via the [`_resolve_model`][spec-036] seam ([Decision 6](#decision-6--base-class-strategy-djangomodelformmutation-rides-the-djangomutation-base-the-plain-form-is-the-model-less-sibling)) | shipped — required parity |
| [`fields_for_form` + `convert_form_field`][upstream-forms-converter] (Django form field → GraphQL type) | [`forms/converter.py`][forms-converter] `convert_form_field` registry, reusing the read-side [scalar][glossary-scalar-field-conversion] / [choice-enum][glossary-choice-enum-generation] / [`Upload`][glossary-upload-scalar] converters where overlapping ([Decision 7](#decision-7--form-field--strawberry-input-mapping-the-form-is-the-input-source-of-truth)) | shipped — required parity |
| [`ErrorType.from_errors(form.errors)`][upstream-forms-types] on the payload | `form.errors` → the shared [`FieldError` envelope][glossary-fielderror-envelope], `NON_FIELD_ERRORS` → the `"__all__"` sentinel ([Decision 8](#decision-8--resolver-pipeline-instantiate--is_valid--formerrors--save--optimizer-re-fetch--payload)) | shipped — reuse the `036` envelope, adding no member |
| graphene-django `Meta.return_field_name` (per-mutation output field name) | not adopted — the `036` uniform `node` / `result` slot supersedes it ([Decision 6](#decision-6--base-class-strategy-djangomodelformmutation-rides-the-djangomutation-base-the-plain-form-is-the-model-less-sibling)) | deliberate non-adoption |
| graphene-django `DjangoModelFormMutation` **full** update (a bound form over the raw input) | **partial** update: each omitted non-file field disabled on the form bound to the located instance, so it cleans its stored value ([Decision 8](#decision-8--resolver-pipeline-instantiate--is_valid--formerrors--save--optimizer-re-fetch--payload)) | deliberate divergence — matches the package's own `036` `PartialInput` contract |
| graphene-django form file fields (none: `get_form_kwargs` passes `data=` and `instance=`, never `files=`) | `Upload` input typing + the `data=` / `files=` decode split + `form_class(data=, files=, instance=)` ([Decision 8](#decision-8--resolver-pipeline-instantiate--is_valid--formerrors--save--optimizer-re-fetch--payload)) | shipped — runtime correctness owned here (raw multipart live test) |
| graphene-django [`get_form` / `get_form_kwargs`][upstream-forms-mutation] (constructor-kwarg seam) | `get_form_kwargs(info, *, data, files, instance=None)` / `get_form(...)` hooks (default the package kwargs) + schema-time discovery via `form_class.base_fields` / `get_form_fields()` ([Decision 7](#decision-7--form-field--strawberry-input-mapping-the-form-is-the-input-source-of-truth) / [Decision 8](#decision-8--resolver-pipeline-instantiate--is_valid--formerrors--save--optimizer-re-fetch--payload)) | shipped — parity seam for migrated forms needing `user` / request / tenant |
| graphene-django relation visibility (none — form's own queryset only) | every relation id (Relay + raw pk) visibility-checked through the related primary `get_queryset` before the form, then projected to its form key (a model-choice field's `to_field_name`, else the key the relation stores) ([Decision 7](#decision-7--form-field--strawberry-input-mapping-the-form-is-the-input-source-of-truth)) | package security invariant beyond graphene parity (the `036` contract, raw-pk gap closed) |
| graphene `MutationOptions` / `ClientIDMutation` / `__init_subclass_with_meta__` | rejected for a nested `class Meta` base ([Decision 3](#decision-3--class-meta-surface-not-graphenes-mutationoptions)) | deliberately not borrowed |

### From `graphene-django` — borrow the user-facing shape

- **`Form` / `ModelForm` consumption.** The mutation runs the consumer's existing
  form — `form_class(data=…, files=…)` (create) / `form_class(data=…, files=…,
  instance=<row>)` with each omitted non-file field disabled (update), `form.is_valid()`,
  `form.save()`. The form's `clean_<field>` / `clean()` validation and widget
  coercions are honored for free; the one deliberate divergence is **partial** update
  semantics (graphene-django's form update is full), via the
  [Decision 8](#decision-8--resolver-pipeline-instantiate--is_valid--formerrors--save--optimizer-re-fetch--payload)
  disabled omitted fields, for consistency with the model-driven `036` `PartialInput`.
- **`form.errors` → field-keyed envelope.** graphene-django's
  `ErrorType.from_errors(form.errors)` is the parity shape; here it maps onto the
  shared `036` [`FieldError`][glossary-fielderror-envelope].

### From `strawberry-graphql-django` — borrow the runtime composition

- **Optimizer-composed return + permission scoping.** The `ModelForm` payload's
  object rides the same `036` optimizer re-fetch + visibility-scoped `update`
  locate the model-driven mutation uses — Strawberry-native, async-capable.

### Explicitly do not borrow

- **graphene's `MutationOptions` / `__init_subclass_with_meta__` / `ClientIDMutation`.**
  Rejected: the metaclass-options + relay-mutation surface the package's nested
  `class Meta` replaces ([Decision 3](#decision-3--class-meta-surface-not-graphenes-mutationoptions)).
- **`Meta.return_field_name`.** Rejected for the `036`-frozen uniform slot
  ([Decision 6](#decision-6--base-class-strategy-djangomodelformmutation-rides-the-djangomutation-base-the-plain-form-is-the-model-less-sibling)).
- **A second `errors` envelope shape.** Rejected: one shared
  envelope across flavors; the `036` [`FieldError`][glossary-fielderror-envelope]
  is reused unchanged.

## User-facing API

Two new base classes, no new `DjangoType` `Meta` key. A consumer wraps a
`ModelForm` they already have:

```python
import strawberry
from django import forms

from django_strawberry_framework import (
    DjangoModelFormMutation,
    DjangoMutationField,
)

from . import models


class ItemModelForm(forms.ModelForm):
    class Meta:
        model = models.Item
        fields = ("name", "description", "category", "is_private")

    def clean_name(self):
        name = self.cleaned_data["name"]
        if name.lower() == "forbidden":
            raise forms.ValidationError("That name is reserved.")
        return name


class CreateItemViaForm(DjangoModelFormMutation):
    class Meta:
        # model resolves via form_class._meta.model
        form_class = ItemModelForm
        operation = "create"


class UpdateItemViaForm(DjangoModelFormMutation):
    class Meta:
        form_class = ItemModelForm
        operation = "update"


@strawberry.type
class Mutation:
    # Exposed through the shipped DjangoMutationField — no class-attribute
    # annotation; the <Name>Payload is materialized at finalization.
    create_item_via_form = DjangoMutationField(CreateItemViaForm)
    update_item_via_form = DjangoMutationField(UpdateItemViaForm)
```

generates:

```graphql
type Mutation {
  createItemViaForm(data: ItemModelFormInput!): CreateItemViaFormPayload!
  updateItemViaForm(id: ID!, data: ItemModelFormPartialInput!): UpdateItemViaFormPayload!
}

input ItemModelFormInput {
  name: String!
  description: String
  categoryId: ID!
  isPrivate: Boolean
}

type CreateItemViaFormPayload {
  node: ItemType
  errors: [FieldError!]!
}
```

The input fields are the **form's** declared fields (`ItemModelForm.Meta.fields`),
not the model's editable columns — `description` is optional because the form field
`required` is `False` (graphene-django parity). The relation input keeps the
cross-flavor `categoryId` GraphQL name, but the resolver decodes it to the **form
field** `category` (`{"category": pk}`) so the bound `ModelForm` validates it
natively — not via a raw model `setattr`
([Decision 7](#decision-7--form-field--strawberry-input-mapping-the-form-is-the-input-source-of-truth)
reverse map). On success the payload's `node` is the saved object re-fetched and
optimizer-planned for the response selection; on a `form.is_valid()` failure `node`
is `null` and `errors` carries one [`FieldError`][glossary-fielderror-envelope] per
offending field, keyed to the input field the client sent (`categoryId` for the form's
`category`), with the form's `NON_FIELD_ERRORS` (cross-field `clean()`,
model-constraint) bucket keyed to the `"__all__"` sentinel.

**`update` is a true partial update.** `updateItemViaForm` takes
`ItemModelFormPartialInput` — all-optional here because `ItemModelForm` declares only
model-backed fields (a required *non-model* extra field, were there one, stays
required, [Decision 8](#decision-8--resolver-pipeline-instantiate--is_valid--formerrors--save--optimizer-re-fetch--payload));
the resolver locates the row through
`ItemType.get_queryset(...)` (a row the caller cannot see is a not-found `FieldError`
on `id`, never an existence leak), then binds the provided fields to a form over the
located row and disables every field the input omitted and nothing bound (a file field
excepted), so each disabled one cleans the row's current value
([Decision 8](#decision-8--resolver-pipeline-instantiate--is_valid--formerrors--save--optimizer-re-fetch--payload)).
So changing only `name` preserves `category` / `description` / `isPrivate` (and any
file field), while `unique_item_per_category` still validates against the unchanged
`category` — the `036` `PartialInput` contract, not graphene-django's full-update
form. Write authorization is the inherited
[`DjangoModelPermission`][glossary-djangomodelpermission] default (the `add` /
`change` model perm).

A plain `Form` (no model) wraps the same way through
[`DjangoFormMutation`][glossary-djangoformmutation], but its payload has **no
`DjangoType` object slot** — it is the pinned two-field shape
([Decision 6](#decision-6--base-class-strategy-djangomodelformmutation-rides-the-djangomutation-base-the-plain-form-is-the-model-less-sibling)):

```graphql
type Mutation {
  subscribeToNewsletter(data: NewsletterFormInput!): SubscribeToNewsletterPayload!
}

type SubscribeToNewsletterPayload {
  ok: Boolean!
  errors: [FieldError!]!
}
```

On success `perform_mutate(self, form, info)` runs (default: `form.save()` if present,
else no-op; the consumer overrides it for the real side effect) and the payload is
`ok: true, errors: []`; on a validation failure `ok: false` with the field-keyed
`errors`. No cleaned-data is echoed (a model-less form returns a success flag, not
data — a consumer needing data back uses a `DjangoModelFormMutation`).

### Error shapes

- A `Meta` with no `form_class`; a `DjangoFormMutation` whose `form_class` is a
  `forms.ModelForm` (wrong base — checked first, the error names
  `DjangoModelFormMutation`) or is not a `forms.Form` subclass; a
  `DjangoModelFormMutation` whose `form_class` is not a `forms.ModelForm`, or whose
  `form_class._meta.model` is unresolvable; a bare-string
  / duplicate-name / unknown-name `Meta.fields` / `Meta.exclude` (validated against
  `form_class.base_fields`); or an empty effective field set — each raises
  [`ConfigurationError`][glossary-configurationerror] at mutation-class creation /
  finalization, naming the offending key.
- A `form.is_valid()` failure populates the
  [`FieldError` envelope][glossary-fielderror-envelope] (a null-object payload),
  **not** a top-level `GraphQLError`. A form field error keys to the field's
  published GraphQL input name (`category` → `categoryId`; a field outside the input
  keeps its form name); a `clean()` / `NON_FIELD_ERRORS` error keys to the `"__all__"` sentinel.
- A write the caller is not authorized to perform
  ([`DjangoModelPermission`][glossary-djangomodelpermission] / `check_permission`
  denial) raises a top-level `GraphQLError`, **not** a `FieldError` entry — the same
  split [`spec-036`][spec-036] Decision 15 set.
- A sync form mutation whose target type has an `async def`
  [`get_queryset`][glossary-get_queryset-visibility-hook] raises
  [`SyncMisuseError`][glossary-syncmisuseerror] (coroutine closed first), the
  standing discipline.

## Architectural decisions

### Decision 1 — Spec filename and canonical naming

The spec file lives at **`docs/SPECS/spec-038-form_mutations-0_0_12.md`**.

Rationale companion: [Decision 1][rationale-d1].

### Decision 2 — Card-scope boundary: the two form flavors ship; serializer / auth stay out; the frozen `036` contracts are reused unchanged

The form flavor covers the **form-validated** write path end-to-end: the
[`DjangoFormMutation`][glossary-djangoformmutation] /
[`DjangoModelFormMutation`][glossary-djangomodelformmutation] bases, the
form-field → input mapping, the `is_valid()` → `form.errors` → `save()` pipeline,
and the products live form surface. The adjacent flavors are separate:

- **DRF serializer mutations** ([`SerializerMutation`][glossary-serializermutation])
  in [`django_strawberry_framework/rest_framework/`][rest-framework-package].
- **Auth mutations** ([Auth mutations][glossary-auth-mutations]) in
  [`django_strawberry_framework/auth/mutations.py`][auth-mutations].

It **reuses the contracts [`spec-036`][spec-036] defines**: the
[`FieldError` envelope][glossary-fielderror-envelope], the `<Name>Payload` wrapper
(uniform `node` / `result` slot), the
[`DjangoMutationField`][glossary-djangomutationfield] factory, the
[`DjangoModelPermission`][glossary-djangomodelpermission] / `Meta.permission_classes`
/ `check_permission` write-auth seam, and the [`_resolve_model`][spec-036] hook. The
form flavor adds **no** member to [`FieldError`][glossary-fielderror-envelope] and
does not re-open the `036` model-column input generator (the form generator is a
separate module). The envelope type itself is **additive** — a member may be added
(it carries `codes` and `path`), never removed or retyped.

Rationale companion: [Decision 2][rationale-d2].

### Decision 3 — `class Meta` surface, not graphene's `MutationOptions`

A form mutation is a **base class with a nested `class Meta`** (`form_class` +
optional `fields` / `exclude` + `operation` for the `ModelForm` flavor), declared
exactly like every other consumer surface in the package
([`DjangoType`][glossary-djangotype] / [`FilterSet`][glossary-filterset] /
[`OrderSet`][glossary-orderset]). It is **not** graphene's
`MutationOptions` / `__init_subclass_with_meta__(form_class=..., model=...,
return_field_name=...)` keyword-options flow, and **not** a `ClientIDMutation`
lineage.

Rationale companion: [Decision 3][rationale-d3].

### Decision 4 — Module and test locations: `forms/` subpackage mirroring `mutations/`

- **Source:** `django_strawberry_framework/forms/`, split in the spirit of the
  [`mutations/`][mutations-sets] subpackage: [`converter.py`][forms-converter] (the
  form-field → annotation registry), [`inputs.py`][forms-inputs] (the form-derived
  input + the namespace materialization), [`sets.py`][forms-sets]
  (`DjangoFormMutation` / `DjangoModelFormMutation` + `Meta` validation
  + the bind hook), and [`resolvers.py`][forms-resolvers] (the form pipeline). It
  reuses [`mutations/`][mutations-fields]'s
  [`DjangoMutationField`][glossary-djangomutationfield] and
  [`FieldError`][glossary-fielderror-envelope] rather than re-declaring them.
- **Tests:** [`tests/forms/`][test-forms] mirroring the source modules
  (`test_converter.py` / `test_inputs.py` / `test_sets.py` / `test_resolvers.py`);
  live coverage in [`test_products_api.py`][test-products-api] and the library /
  scalars live suites.

Rationale companion: [Decision 4][rationale-d4].

### Decision 5 — Public surface: `DjangoFormMutation` / `DjangoModelFormMutation` exported from the root

Two public symbols, re-exported from [`__init__.py`][init] and listed in `__all__`:

- `DjangoFormMutation` — the plain-`Form` base.
- `DjangoModelFormMutation` — the `ModelForm` base.

No form-specific field factory or error type: both flavors are exposed through
[`DjangoMutationField`][glossary-djangomutationfield] and return the shared
[`FieldError`][glossary-fielderror-envelope] envelope. The factory is generic over
the write family on three axes, each an overridable seam on the mutation base (the
seam set is the spine of
[Decision 6](#decision-6--base-class-strategy-djangomodelformmutation-rides-the-djangomutation-base-the-plain-form-is-the-model-less-sibling);
[`SerializerMutation`][glossary-serializermutation] rides the same seams):

1. **Target check.** [`mutations/fields.py`][mutations-fields]
   `_validate_mutation_target` does not assert
   `issubclass(mutation_cls, DjangoMutation)`: the model-less plain
   `DjangoFormMutation` is not one. A non-class target is refused first; any other
   class without its own `_mutation_meta` (not a mutation, an abstract base, or a
   child that only inherits `Meta`) is refused next. It does **not** require `_input_class` / `_payload_type_name`:
   those are **bind** outputs, and the field is constructed at import — when
   `@strawberry.type class Mutation` evaluates — before the bind runs. Concreteness
   is a separate check of the class's **own** `_mutation_meta` snapshot plus current
   membership, by identity, of a declaration ledger (`iter_mutations()` or
   `iter_form_mutations()`; equality would let a drained class equal to its
   redeclaration pass), because an MRO lookup would let an unregistered child inherit
   its parent's snapshot and a stale own snapshot can outlive a `registry.clear()`.
2. **Resolver dispatch.** `DjangoMutationField._resolve` calls
   `mutation_cls.resolve_sync` / `resolve_async`: the model base's seams delegate to
   [`mutations/resolvers.py`][mutations-resolvers]'s model pipeline, the form flavors'
   to [`forms/resolvers.py`][forms-resolvers]
   ([Decision 8](#decision-8--resolver-pipeline-instantiate--is_valid--formerrors--save--optimizer-re-fetch--payload)).
   The plain form's seams take no `id`, so `_resolve` passes `id=` only when the
   operation is not the `"form"` sentinel.
3. **The `data:` input-ref.** `_synthesized_mutation_signature` builds the `data:`
   annotation from `_lazy_ref(mutation_cls.input_type_name(meta),
   mutation_cls.input_module_path)`. The model flavor names the model-column input in
   the `mutations.inputs` namespace (e.g. `ItemInput`); the form flavors name the
   form-derived input in the `forms.inputs` namespace (e.g. `ItemModelFormInput`)
   ([Decision 7](#decision-7--form-field--strawberry-input-mapping-the-form-is-the-input-source-of-truth)).
   The **payload** ref always names `mutations.inputs`: the form flavors, like the
   model flavor, materialize their `<Name>Payload` there.

Rationale companion: [Decision 5][rationale-d5].

### Decision 6 — Base-class strategy: `DjangoModelFormMutation` rides the `DjangoMutation` base; the plain form is the model-less sibling

**`DjangoModelFormMutation` subclasses [`DjangoMutation`][glossary-djangomutation]**,
overriding [`_resolve_model`][spec-036] to return `Meta.form_class._meta.model`. It
reuses what the base provides — the primary [`DjangoType`][glossary-djangotype]
payload resolution (the uniform `node` / `result` slot), the
[`DjangoModelPermission`][glossary-djangomodelpermission] default (which checks the
model the class resolved through `_resolve_model` at declaration, so the override
authorizes it for free), the visibility-scoped `update` locate, the optimizer
re-fetch, and the phase-2.5
[`bind_mutations`][mutations-sets] pass — and overrides the base's four write-path
seams (the model flavor keeps every default; [`SerializerMutation`][glossary-serializermutation]
overrides the same seams):

- **Class-creation `Meta` validation.** The metaclass invokes the overridable
  `DjangoMutation._validate_meta(meta)` classmethod; the model base's own body
  validates the model matrix (allowed keys `_ALLOWED_MUTATION_META_KEYS`, no
  `form_class`, `operation ∈ {"create", "update", "delete"}`). The `ModelForm`
  override uses its own allowed-key set — the two form flavors differ: the
  `ModelForm` set is `MODEL_BACKED_WRITE_META_KEYS | {form_class}` and the plain set
  is `COMMON_WRITE_META_KEYS | {form_class}`, so both add `form_class` and drop
  `model` / `input_class` / `partial_input_class`, and the plain set additionally has
  neither `operation` nor `select_for_update`. It restricts `operation` to
  `{"create", "update"}` (rejecting `delete` at class creation), and validates
  `Meta.form_class` presence + `forms.ModelForm`-subclass **before** delegating to
  `_resolve_model`, so a missing / wrong-type `form_class` is a clean
  [`ConfigurationError`][glossary-configurationerror] naming the key, never a raw
  `AttributeError` from `form_class._meta.model` and never the base's "set
  `Meta.model`" message.
- **Input generation (at the bind).** The bind materializes the input through the
  overridable `DjangoMutation.build_input(meta, primary_type)` hook: the model
  default builds a **model-column** `<Model>Input` via `build_mutation_input(meta.model,
  …)`; the form override builds the **form-derived** input from the
  [`forms/`][forms-inputs] generator
  ([Decision 7](#decision-7--form-field--strawberry-input-mapping-the-form-is-the-input-source-of-truth)).
- **The `data:` input-ref name + module** (the [`DjangoMutationField`][glossary-djangomutationfield]
  seam, [Decision 5](#decision-5--public-surface-djangoformmutation--djangomodelformmutation-exported-from-the-root)).
- **Resolver dispatch** (`form.is_valid()` / `form.save()` vs `model(**attrs)` +
  `full_clean()`, [Decision 5](#decision-5--public-surface-djangoformmutation--djangomodelformmutation-exported-from-the-root)
  / [Decision 8](#decision-8--resolver-pipeline-instantiate--is_valid--formerrors--save--optimizer-re-fetch--payload)).

**`DjangoFormMutation` (plain `Form`) is the model-less sibling.** A plain `Form` has
no model, so it cannot resolve a primary [`DjangoType`][glossary-djangotype] payload
or inherit [`DjangoMutation`][glossary-djangomutation]'s resolvable-model contract.
It is a lighter base on the shared `DjangoMutationMetaclass`
[`write_mixins.py`][write-mixins] defines, whose register hook
`_register_declaration = staticmethod(_form_mutation_declaration_registry.register)` binds it to the
plain form's own disjoint declaration ledger — that shares the form pipeline
(`is_valid()` → `form.errors` → `FieldError` → `perform_mutate`) and the converter,
but its payload carries **no DjangoType object slot**. Because it is **not** a
[`DjangoMutation`][glossary-djangomutation] subclass, `register_mutation` /
[`bind_mutations`][mutations-sets] (which iterate the `DjangoMutation` declaration
registry) do not see it, so it has its **own** registration + bind machinery
([Decision 13](#decision-13--finalization-seam-reuse-the-mutation-phase-25-bind-no-deferred_meta_keys-change)):
a `forms/sets.py` declaration registry whose `clear_form_mutation_registry` runs on
`registry.clear()` + a `bind_form_mutations()` entry point wired into
[`types/finalizer.py`][types-finalizer]'s phase-2.5 window alongside `bind_mutations()`.
**Pinned plain-form payload contract.** The generated `<Name>Payload` for a plain
`DjangoFormMutation` is
**exactly two fields**: `ok: Boolean!` and `errors: [FieldError!]!`. No cleaned-data
output fields are generated. The success/failure contract: on `form.is_valid()`
success, `perform_mutate` runs and the payload is `ok: true, errors: []`; on a
validation failure, `perform_mutate` does **not** run and the payload is `ok: false`
with one `FieldError` per offending field (the form's `NON_FIELD_ERRORS` bucket under
the `"__all__"` sentinel) — the same envelope every flavor returns. A write-auth
denial is a top-level `GraphQLError`, never a payload (`036` Decision 15). The
side-effect hook is **`perform_mutate(self, form, info) -> None`**: the default calls
`form.save()` when the form exposes it (a `ModelForm` would, but the plain flavor is
for non-`ModelForm` forms) and is otherwise a no-op; a consumer overrides it for the
real action (send mail or enqueue a job, each scheduled with
`transaction.on_commit(..., robust=True)`, so a callback that raises does not fail the
answer of a stored write) and returns `None`. The payload shape does not
mirror input narrowing (there are no output fields to narrow), has no nullable
ambiguity (`ok` is non-null, `errors` is the non-null list of non-null `FieldError`),
and needs no per-field descriptions.

**`Meta.return_field_name` is not adopted.** graphene-django lets a `ModelForm`
mutation name its output field; [`spec-036`][spec-036] Decision 7 **froze**
the uniform `node` / `result` slot precisely to keep one client contract across
flavors and to dodge model-name collisions (`Property` → `property`). The form flavor
inherits that frozen slot ([Risks and open questions][rationale-risks]).

Rationale companion: [Decision 6][rationale-d6].

### Decision 7 — Form-field → Strawberry input mapping: the form is the input source of truth

The input type derives from the **form's declared fields**
(`form_class.base_fields`, the stable class-level set — schema-time field discovery
above), not the model's editable columns: the input carries one field per form field the
operation's input keeps; a column-backed field is typed by its column and must share its
kind, except a scalar field over a relation column (below).
[`forms/converter.py`][forms-converter]
ships a `convert_form_field(field)` registry (the [graphene-django parity
shape][upstream-forms-converter]) returning each form field's Strawberry annotation +
required-ness from `field.required`:

- text-like (`CharField` / `EmailField` / `SlugField` / `URLField` / `RegexField` /
  `ChoiceField` / base `Field`) → `str`; `IntegerField` → `int`; `BooleanField` →
  `bool`; `FloatField` → `float`; `DecimalField` → `Decimal`; `UUIDField` →
  `uuid.UUID`; `JSONField` → `strawberry.scalars.JSON`; `DateField` /
  `DateTimeField` / `TimeField` → the Python-native types; `MultipleChoiceField` →
  `list[str]`. Resolution is a `type(field).__mro__` walk, so the most-specific
  registered class wins regardless of registration order — and `JSONField` **must**
  carry its own row even though it subclasses `CharField`, because otherwise the
  parent's entry types a JSON payload as `String` and rejects the object / array
  literals the form field itself accepts.
- `NullBooleanField` → `bool | None`. Its requiredness is a **three**-case rule and
  the one requiredness decision in the subsystem, single-sited in
  [`forms/converter.py`][forms-converter]`::form_field_required` and shared by the
  annotation path and [`forms/inputs.py`][forms-inputs]'s build site so the
  column-backed and column-less paths cannot drift: an **exact** `NullBooleanField` is
  forced optional (its `validate` is a no-op, so a declared `required=True` could
  never be enforced); a **subclass** keeps its declared requiredness, since it may
  override validation and genuinely reject omission (and so carries a non-null
  `bool`); and a field backed by a **non-null model column** keeps `required=True`,
  since model validation rejects `None` after the form field's no-op and the non-null
  annotation refuses it before execution instead.
- `ModelChoiceField` → the target model's id (`ID`, the raw GlobalID string, when the target's
  primary [`DjangoType`][glossary-djangotype] is Relay-Node-shaped, else the scalar of
  the column storing the target's primary key, a one-to-one key or parent-link chain
  followed to the column it references — reusing the [`mutations/inputs.py`][mutations-inputs]
  `relation_input_annotation` strategy); `ModelMultipleChoiceField` →
  `list[<id>]`.
- `forms.FileField` / `forms.ImageField`, and any field whose widget is a `forms.FileInput`
  (`ClearableFileInput` included, the widget whose `value_from_datadict` reads `files`: a
  custom field rendered with `ClearableFileInput`, a `CharField` with `FileInput`) → the
  [`Upload`][glossary-upload-scalar] scalar ([`spec-037`][spec-037]).

**A column-backed field keeps its column's kind.** A `ModelForm` field named after a model
column is typed and decoded by that column
([`mutations/inputs.py`][mutations-inputs]`::model_column_write_kind`: a relation id, an
`Upload`, a scalar), while the bound form reads it by the field's own kind
(`django_strawberry_framework/forms/converter.py::form_field_kind`), so the two must agree. A
relation form field over a column that is no relation or over a relation of the other
cardinality, a file field (a `FileField`, or a field with a `forms.FileInput` widget) over a
column that is no file column, and a scalar field over a file column are a schema-build [`ConfigurationError`][glossary-configurationerror]
(`django_strawberry_framework/forms/inputs.py::require_column_kind_agreement`) on any field
the operation binds: every declared field for an update, whose bound form validates the
fields the input leaves out at their stored values, and the input's own fields for a create. A scalar field over a
relation column agrees: it takes the relation's id input, and the decode hands it the
visible row's key, as an HTML form posts it, for the form to resolve (a `clean_<field>`
returning the row). A built-in temporal form field must also read its temporal column's
value, which the input carries as the column's own Python type: Django's `DateField`,
`DateTimeField`, `TimeField`, `DurationField` and `SplitDateTimeField` each read only the
kind they parse, so one over a `DateField`, `DateTimeField` or `TimeField` column is refused
at the same build
(`django_strawberry_framework/forms/inputs.py::_require_temporal_reader`) unless it is the
form class the column's own `formfield()` builds or admin's `SplitDateTimeField` over a
`DateTimeField`, or its class overrides `to_python` or `clean`: a `DateField` over a
`TimeField` column fails every value, one over a `DateTimeField` column stores midnight, and
a `DateTimeField` over a `DateField` column makes the date midnight in the current time zone,
so a current zone ahead of the default stores an earlier day. A `CharField` over a
temporal column reads the value's text and builds; a `DurationField` column, whose input
scalar a `SCALAR_MAP` entry decides, is not checked.

**The related model for a relation field's id basis.** A `ModelForm` relation
field has a backing column, so the related model (and its primary
[`DjangoType`][glossary-djangotype], which decides Relay-`GlobalID` vs raw pk) is
resolved through that column (`form_class._meta.model._meta.get_field(name)` →
`column.related_model`). A **plain `Form`** `ModelChoiceField` /
`ModelMultipleChoiceField` (a form-declared relation with no model column) has no
such column, so its related model is its **`field.queryset.model`**; the identical
Relay-`GlobalID`-vs-raw-pk rule and `<name>_id` / `list[<id>]` scheme then apply, so
the wire contract is uniform across the model-backed and model-less relation paths.
The [`forms/resolvers.py`][forms-resolvers] decode (the relation visibility check in
[Decision 8](#decision-8--resolver-pipeline-instantiate--is_valid--formerrors--save--optimizer-re-fetch--payload))
resolves the same related primary type by the **same basis** — `column.related_model`
for a model-backed relation, `field.queryset.model` for a model-less one — so the
input id type and the decode's visibility query agree.

**Where a form field overlaps a Django column type, reuse the read-side converters.**
A `ChoiceField` whose choices come from a model's `choices` should resolve to the
**same** generated Strawberry enum the read [`DjangoType`][glossary-djangotype] and
the `036` model-driven input synthesize (a symmetric wire contract), routing through
the [Choice enum generation][glossary-choice-enum-generation] /
[Scalar field conversion][glossary-scalar-field-conversion] registry rather than a
parallel mapping. **The reuse mechanism matters** because
[`types/converters.py`][types-converters]'s `convert_scalar` / `scalar_for_field` are keyed
on `models.Field` subclasses (an MRO walk), **not** on `forms.Field`: the overlap
reuse is reachable only for a **`ModelForm`** field that has a backing column —
resolve it via `form_class._meta.model._meta.get_field(name)` and route the column
through `convert_scalar` / `convert_choices_to_enum` (and a relation through
[`mutations/inputs.py`][mutations-inputs] `relation_input_annotation`). The form validates
the value, so a choice field whose **static choices admit fewer of the column's
values than the column lists** publishes a generated `<Input><Field>Enum` of exactly the
admitted values instead (members and values the column's, flattened from a grouped column;
`BLANK` only where the column lists `""` and the form admits it: a single-value field that is
not required, or a list field whose choices list `""`),
built by the shared `build_enum_from_choices` core
(`django_strawberry_framework/forms/inputs.py::_form_choice_narrowing`); a field admitting
every listed value (Django's generated `TypedChoiceField`, an equal set, a superset whose
extra values the column never stores) keeps the read enum. A `MultipleChoiceField` narrows
an `ArrayField`'s `base_field` elements and is a schema-build
[`ConfigurationError`][glossary-configurationerror] over a single-value choice column (it
writes a list). A field whose input shape disagrees with its column's is typed as the same
field off-column (`convert_form_field`), since the form field, not the column, reads the
value and a `clean_<field>` turns it into the column's
(`django_strawberry_framework/forms/inputs.py::_input_shape_disagrees`), in two directions:
a `MultipleChoiceField` / `TypedMultipleChoiceField` over a single-value column that lists
no choices and is neither an `ArrayField` nor a `JSONField` (a text column a
`clean_<field>` joins the list into) is `list[str]`; a built-in single-value form field over
an `ArrayField` (a `ChoiceField`, `TypedChoiceField`, `CharField`, `IntegerField`, ... a
`clean_<field>` wraps into a list) is that value's scalar. Both facts are the converter's:
whether a form field reads a list
(`django_strawberry_framework/forms/converter.py::form_field_reads_list`: a
`MultipleChoiceField`, a `JSONField`, PostgreSQL's `SimpleArrayField` and
`SplitArrayField`, subclasses included) and whether it is a built-in single-value field
(`django_strawberry_framework/forms/converter.py::form_field_reads_one_value`: a registered
scalar form field, subclasses included, reading no list). So the default `ModelForm` field
over an `ArrayField` (the `SimpleArrayField` `ArrayField.formfield` builds) keeps the
column's list, and so do a bare `forms.Field` and a consumer field no registered class
covers, whose `to_python` may read the list. A `SplitArrayField` reads its list from one
form-data key per index (its `SplitArrayWidget`), so the list is bound one element per key,
padded to `size` with `None`, and a list longer than `size` is refused
([Decision 8](#decision-8--resolver-pipeline-instantiate--is_valid--formerrors--save--optimizer-re-fetch--payload)
step 4). A single-value `ChoiceField` over an `ArrayField` whose `base_field` lists choices is
typed by that `base_field` (`django_strawberry_framework/forms/inputs.py::_input_typing_column`):
the element's read enum, the one the column's list carries, narrowed by the form's choices as
a single-value choice column is. The package never wraps or joins the value itself. A
value the form accepts and leaves un-wrapped reaches Django's list validation inside
`is_valid()` as a scalar and fails there with Django's own exception (`JSONDecodeError`,
`TypeError`): a top-level error, masked under the error policy; text that is itself a JSON
array is read as the list (an empty value cleaned to `""` over a `null=False`
column is that column's `null` error, Decision 8 step 5). A
create's and an update's build each log one `logger.warning` per such field it binds, naming
its direction and what the form must do to turn the input into the column's value
(`django_strawberry_framework/forms/inputs.py::_advise_shape_disagreement`); an update's also
names the initial: an omitted one cleans the form's own initial (Decision 8), which must
present the stored value in the field's shape. A field reading a list or any JSON value over a
`JSONField` column (a `MultipleChoiceField`, a `forms.JSONField`), and a bare `forms.Field` or a
consumer field no registered class covers, keep `JSON`. A built-in single-value form field
(`django_strawberry_framework/forms/converter.py::form_field_reads_one_value`: a `CharField`, its
`Textarea` and subclasses, a `ChoiceField`, an `IntegerField`, a `BooleanField`, ...) over a
column that stores each value as the kind it is handed
(`django_strawberry_framework/types/converters.py::holds_values_as_given`: a `JSONField`, or a
subclass overriding neither `to_python` nor `get_prep_value`) listing no choices is typed as the
same field off-column
(`django_strawberry_framework/forms/inputs.py::_reads_one_value_of_held_json`), as
graphene-django types every form field and as a filter's form types a value over such a column
(spec-027): the column stores what the field cleans as given, so a `CharField` handed a decoded
object would store its Python text (`"{'a': 1}"`) as a JSON string and a `BooleanField` its
truthiness. The input is `String` (`Int`, `Boolean`, ...), the form reads the client's text as an
HTML post carries it, and a form that reads JSON text parses it itself (a `to_python`, a
`clean_<field>`); a non-string value is GraphQL's variable coercion error, nothing written. No
warning is logged: the plain `CharField` stores the text as a JSON string, Django's own behavior.
An update omitting such a field cleans its initial, the stored Python value (Decision 8).
A field admitting no non-empty value the column lists is a
`ConfigurationError` (its input could carry at most the empty value, so no non-empty value
passes the form). The input is built once, at schema
build, from the field basis, so callable choices (re-evaluated on every read) and choices
assigned in `__init__` are request-time state: they keep the column's enum and the bound form
refuses a value outside its request-time choices. The narrowing covers the values a client
sends; a partial update validates an omitted narrowed field's stored value (cleaned
from the row, Decision 8) against the form's choices, as Django's form does, so a row holding a value the form does not admit
cannot be partially updated through that form (a field-keyed `invalid_choice` error,
nothing written) until the request sends an admitted replacement. A **plain
`Form`** field with no model column (a `captcha`, a `confirm_email`) has no read-side
equivalent and necessarily uses the form-field → Strawberry table in
[`forms/converter.py`][forms-converter] — which is therefore genuinely net-new
machinery for the model-less case, **not** a parallel copy of the scalar table for the
model-backed case (the explicit guard against the over-DRY-into-drift trap). That table
(`django_strawberry_framework/forms/converter.py::FORM_FIELD_SCALARS`) is also the one a
filter input reads to type a value its own form cleans
(`django_strawberry_framework/filters/inputs.py::_scalar_from_form_field`), so a form field
publishes one scalar on both surfaces (a class no row covers publishes `String` there,
since a filter form cleans querystring text). An
unknown form-field class raises [`ConfigurationError`][glossary-configurationerror]
naming the field and class (the graphene-django `convert_form_field`
`ImproperlyConfigured` parity, raised as the package's own exception).

**The fail-loud contract requires NOT registering a base-`forms.Field` catch-all.** A naive `functools.singledispatch` with `forms.Field` registered → `str` makes
**every** custom `forms.Field` subclass dispatch to that catch-all, so the
unknown-field raise becomes **unreachable** and a consumer's custom field silently
becomes `String`. So the registry's **fallthrough (unregistered) default RAISES**
`ConfigurationError`, and the supported classes are registered *individually*
(`CharField`, `IntegerField`, … — their subclasses, e.g. `EmailField` /
`SlugField` / `RegexField` under `CharField`, still map via the dispatch MRO, the
parity behavior). A bare **`forms.Field`** is handled as an **explicit exact-type
special case** → `str` (so the listed "base `Field` → `str`" still holds), **not** as a
catch-all registration. The upshot: a known field or a subclass of one maps; a bare
`forms.Field` maps to `str`; a custom `class CustomField(forms.Field)` with no
supported ancestor hits the raising default — proven by a `CustomField(forms.Field)`
test asserting the raise.

**Per-field metadata: the `input_attr` → `form_field_name` reverse map.** The
generated input GraphQL names follow the cross-flavor `036` convention so the wire
contract is uniform across mutation flavors — a `ModelChoiceField` named `category`
generates `categoryId` (python attr `category_id`), a scalar/`MultipleChoice`/file
field keeps its own name. But a **bound Django form is keyed by form-field name**
(`ItemModelForm(data={"category": pk})`, **not** `{"category_id": pk}` — the latter
makes the form think `category` is missing). So `forms/inputs.py` **retains, per
generated input field, a [`utils/inputs.py`][utils-inputs]`::InputFieldSpec`** that
`forms/resolvers.py` consults at decode. That is the single reverse-map record type
every write flavor shares: `input_attr` (the generated Strawberry attr) and
`graphql_name` (the bind-time prediction; a request reads the published name, per
[`spec-051`][spec-051]) map to `target_name` — the form's own
declared field name on this path — plus a `kind ∈ {scalar, relation_single,
relation_multi, file}` and, for a relation, the `related_model` recorded at build time
so the decode never re-discovers it per request. The four `kind` constants are defined
in [`utils/inputs.py`][utils-inputs] beside the record type and re-exported by
[`forms/converter.py`][forms-converter]. The mappings:

- `category_id` / `categoryId` → form field `category`, kind `relation_single`
  (the form relation decoder below type-checks the id — `GlobalID` *or* raw pk —
  resolves the **visible** object through the related primary type's `get_queryset`,
  and places its `to_field_name` value (default `obj.pk`) under `category`, which the
  bound `ModelChoiceField.to_python` then resolves).
- `genres` → form field `genres`, kind `relation_multi` (each element decoded,
  visibility-checked, and `to_field_name`-converted the same way, then placed as a
  list under `genres` for `ModelMultipleChoiceField`).
- `avatar` → form field `avatar`, kind `file` (routed to `files=`, see
  [Decision 8](#decision-8--resolver-pipeline-instantiate--is_valid--formerrors--save--optimizer-re-fetch--payload)).
- every plain scalar → identity (`name` → `name`, kind `scalar`).

The reverse map is the single fix for the "`category_id` vs `category`" hazard: the
generated input may *expose* `categoryId` (parity), but the decode always produces a
**form-field-keyed** dict the bound form validates natively — never accidental
model-assignment semantics. Package + live tests prove the relation field validates
**through the form** (`clean_<field>` runs), not through a raw model `setattr`.

**The relation decode visibility-checks EVERY branch — Relay `GlobalID` AND raw pk.**
A default `ModelForm`'s relation queryset is `Category.objects.all()` — **not**
request-scoped — so the visibility gate must run before the form, and it must cover
the **non-Relay raw-pk branch** too: a raw-pk target has no `GlobalID` to scope, so a
decoder that visibility-checks only the Relay branch lets a writer attach a hidden
related object. The gate is therefore owned by one shared spine,
[`utils/write_values.py`][utils-write-values]`::decode_visible_relation`, which every
write flavor rides and which the form flavor only *colors*: the spine (i) skips a
clear / no-value unchanged, so the bound form's own validation decides required-ness
(the form's clear is the WHOLE relation value in the field's `empty_values`: a single
`null` or `""`, or an M2M `null` or empty list; a list element is never a clear, so an
M2M element such as a raw text pk `""` gets steps (ii)-(iv) like any id, and a hidden or
missing row is the same per-element relation error rather than an undecoded key the
`ModelMultipleChoiceField` would look up, linking a hidden row or reading a pk as
another row's `to_field_name` value),
(ii) type-checks and coerces the id (a bad `GlobalID` or an uncoercible raw pk, a text
id holding an embedded NUL included since it names no row, is the
uniform field-keyed `FieldError`; a coerced pk holding unencodable text, such as a lone
surrogate in the id of a text-keyed target, is the text preflight's field-keyed `invalid`
error, keyed to the element's index in a list, before any query binds that id), (iii) for **both**
branches **resolves the object
from the related primary [`DjangoType`][glossary-djangotype]'s
[`get_queryset`][glossary-get_queryset-visibility-hook]** (the same
`apply_type_visibility_sync(initial_queryset(...))` query every read surface applies) —
a pk not in that visible set is the same no-existence-leak field-keyed `FieldError`,
whether it arrived as a `GlobalID` or a raw pk — and (iv) projects the visible object
to the flavor's bound value. An M2M list takes steps (ii)-(iv) as one batch,
`utils/write_values.py::decode_visible_relation_ids`: one visibility query whatever its
length, the first failing member in list order answering for the list. The form's colouring is the `empty_values` skip and the
form-key projection below; `decode_field_handlers` /
`decode_provided_fields` own the `UNSET` strip and the `kind` dispatch around it. The
form's own `queryset` is then a *secondary* guard, not the only one.

**`to_field_name` is honored when converting the object back to the form's key.**
A `ModelChoiceField` may set `to_field_name` (and a
`ForeignKey(to_field="slug")` generates exactly that), so `to_python` looks the object
up by the configured field, **not** `pk` — feeding a raw `pk` would make a valid
GraphQL id fail form validation. So after the visibility query yields the visible
**object**, the decoder converts it with the form field's own key:
`obj.serializable_value(field.to_field_name)` when `to_field_name` is set, else
`obj.pk`, and places that under the form field name (per element for
`ModelMultipleChoiceField`). A field that is no model-choice field (a scalar field over a
relation column, Decision 7) is handed the key the relation stores instead
(`django_strawberry_framework/forms/resolvers.py::_form_key_of`). The input build admits only a `to_field_name` that names
one row the decoded row carries: unset, `""`, `"pk"`, or a concrete field of the target,
by name or attname, that is unique on its own (`unique=True`, a one-field
`unique_together` entry, or a `UniqueConstraint` over it alone with no condition:
Django's fields.E311 test for a `ForeignKey.to_field`, extended to the declarations the
target inherits, as E311 reads only the target's own)
(`django_strawberry_framework/forms/inputs.py::require_readable_choice_keys`, run over
the fields the operation binds: the full declared field set for an update, whose
bound form validates every declared field, and the input's own fields for a create; and
run for every declaration before the shape cache is read, because `to_field_name` shapes
no input and is no part of the shape identity, so a sibling declaration over the same
form never stands in for the check).
A lookup path, an annotation, a property, an unknown name or a column two rows may share
is a schema-build `ConfigurationError`, never a fall back to `obj.pk`: the form's
`queryset.get(<to_field_name>=key)` would resolve another row or raise
`MultipleObjectsReturned`, and a `ModelMultipleChoiceField` would link every row sharing
the key, a hidden one included; an annotation `to_field_name`, which plain Django
accepts, is refused for that reason. The bound form must look the key up the same way:
each bound model-choice field, which an `__init__` or `get_form` override may rebuild,
must query the target model or a subclass of it and resolve its choice by the same
column as the class-level field the decode read, every spelling of the primary key
counting as one column
(`django_strawberry_framework/forms/resolvers.py::_assert_bound_choice_agreement`, run
after `get_form` and before `is_valid()` over every bound name, an update's
omitted relations included). A disagreeing field is a `ConfigurationError` on the
request with nothing written. The bound `ModelForm`'s `instance` must likewise be a row of
the mutation's model or a subclass of it (an MTI child or a proxy subclass), the table its
save writes, never another model's, a concrete base of a proxy-backed mutation's model, a
sibling proxy or an MTI parent
(`django_strawberry_framework/forms/resolvers.py::_require_backing_row`, run after
`get_form` and before any bind or `is_valid()`, and again on the saved instance inside the
pipeline transaction); a form with no instance or an instance of another model is a
`ConfigurationError` on the request with nothing written. Reassigning the queryset over the same model and key (the
request-scoped choices idiom) agrees, and a bound field that is no longer a model-choice
field or has no queryset is left to the form. Where the bound field is certain to be the
class-level one (a `ModelForm` that resolves `__init__` and `order_fields` to Django's own,
under a mutation that keeps the default `get_form`), a column-backed model-choice field whose
class-level queryset is over a model that is neither the column's related model nor a
subclass of it would fail every request that binds it, so it is a schema-build
`ConfigurationError` instead wherever every write binds it
(`django_strawberry_framework/forms/inputs.py::require_class_choice_models`, run per
declaration over every declared field for an update, whose bound form validates them all,
and for a create over the input's fields the input makes required, its non-null
arguments). A create may omit an optional field and then never binds it, so such a field
builds and only a create that sends it is refused at request time; an
`__init__`, `order_fields` or `get_form` override that may reassign the queryset leaves the
field to the request-time check. A visible row
whose stored key (the column a `ForeignKey(to_field=…)` stores) is `NULL` names no row,
whatever column the form field is keyed by: the spine's visibility read admits only rows
whose key is set (`django_strawberry_framework/utils/querysets.py::linkable_rows`), so it
is the uniform relation `FieldError`, never a bound key that stores `NULL` and clears the
relation. A hidden-`Category` id (Relay or raw pk) therefore returns
the **identical** field-keyed `FieldError` the model-driven mutation returns — proven
by live + package tests over a Relay primary AND a non-Relay (raw-pk) primary, for both
single and multi relations. A single `ModelChoiceField` cannot name a visible row whose
form-key value is in the field's `empty_values` (a `to_field_name` column holding `""`):
`ModelChoiceField.to_python` answers `None` for such a value before its lookup, so
binding it would clear the relation the client named. The decoder reports it as the
form field's own `invalid_choice` error keyed to the input field, before any form is
bound (`django_strawberry_framework/forms/resolvers.py::_unrepresentable_choice`, the same check an omitted
relation's stored key passes in Decision 8). A `ModelMultipleChoiceField` looks every member
key up, `""` included, so a member keyed `""` is linked, not refused.

**Two generated inputs: create (`field.required`) + partial.** Like the `036`
`Input` / `PartialInput` split, the form flavor generates `<FormClass>Input` (create;
each field's requiredness from the form field's `field.required`) and
`<FormClass>PartialInput` (update). In the partial input, **model-backed** form fields
are forced optional — [Decision 8](#decision-8--resolver-pipeline-instantiate--is_valid--formerrors--save--optimizer-re-fetch--payload)
cleans an omitted one from the located row — but a **non-model** extra form
field (a `confirm`, a captcha, an action flag, with no model column holding a stored
value) keeps its declared `field.required` (see
[Decision 8](#decision-8--resolver-pipeline-instantiate--is_valid--formerrors--save--optimizer-re-fetch--payload)'s
required-extra-field rule), so a required extra field stays required on update and an
optional one may be omitted.

**An update input never carries the primary key.** A `ModelForm` field whose backing
column is the model's primary key (a `OneToOneField(primary_key=True)` such as
`PatronProfile.patron`, a client-assigned text key such as `Edition.isbn_13`, a member column
of a `CompositePrimaryKey`) is a create
input (a create names its row by it) and is left out of `<FormClass>PartialInput`: the
mutation's `id` argument names the row, and `construct_instance` would assign a sent key
to the located instance so that `save()` updates or inserts a different row (an
`editable=False` key is exempt: `construct_instance` never writes it, so a declared field
named like one stays an input). Decision 8
disables the omitted field on the bound form, so the form still
validates it at its stored value. An update `Meta.fields` naming such a field raises
[`ConfigurationError`][glossary-configurationerror] at class creation, an update
`Meta.exclude` naming it is accepted as the no-op it states, and a form whose only field
is the key has no update input (the empty-input error). The canonical
`<FormClass>PartialInput` name is the full shape minus the key
(`django_strawberry_framework/forms/inputs.py::resolve_effective_form_fields`).

**Shape identity + naming + collision (the `036` discipline).** A generated form
input's identity is **not** its name — it is the tuple **`(form_class, operation
kind, frozenset(effective field names after `Meta.fields` / `Meta.exclude`),
field-discovery basis content identity)`**, parallel to `036`'s `(model, operation kind,
effective field set)` ([`mutations/inputs.py`][mutations-inputs]
`mutation_input_shape`) plus one component the form
flavor needs. The fourth component is the **basis content** the `get_form_fields` hook
contributes: `forms/inputs.py::_form_basis_content_identity`
projects each basis field to its converter-dispatch type, its decode kind (which a
`FileInput` widget makes `file`), its requiredness, its
queryset's model when it has one and the column values a choice field narrows
its enum to, so two mutations over one form whose hooks
produce identical bases dedupe onto one input, and any content difference builds a
separate one. The **operation kind** component is the
`DjangoModelFormMutation`'s `"create"` / `"update"`, or the fixed sentinel **`"form"`**
for a plain `DjangoFormMutation` (which has no model operation) — so a plain
form's input cache key is well-defined (`(form_class, "form", effective set, basis content)`) and two
plain mutations over the same form + effective set dedupe. Keying on the **form class object** (not its `__name__`)
captures the field *representation* — two forms with the same field names but
different field types are different `form_class`es, so they never wrongly dedupe. The
generated GraphQL **name** is the canonical `<FormClass.__name__>Input` /
`<FormClass.__name__>PartialInput` for the **full** effective shape, and a
**deterministic shape-derived name** (the model-flavor's injective sorted-field-token
scheme) for a **narrowed** (`Meta.fields` / `Meta.exclude`) shape — so two different
narrowings of one form get distinct names, and two narrowings to the *same* effective
set dedupe. `Meta.fields` selects and the basis orders: the input's fields follow the
field basis (`base_fields`, or the `get_form_fields` hook's mapping) whatever order
`Meta.fields` lists them in ([`utils/inputs.py::in_basis_order`][utils-inputs]), as the
model flavor's follow its columns, so the effective set is the whole of the shape.
**Two distinct shapes that resolve to the same generated GraphQL name raise
[`ConfigurationError`][glossary-configurationerror] at finalization** — this is the
**fail-loud fix** for the two collision cases: (a) the same
`ItemModelForm` used by two mutations with different effective field sets (distinct
shape-derived names; no clash, but if a narrowing collides with the canonical name it
raises), and (b) two **different** `ItemForm` / `NewsletterForm` classes with the same
`__name__` — both emit `<__name__>Input`, and because they are **distinct `form_class`
identities they can never dedupe** (dedupe is only within one `form_class` + effective
set), so this **always raises** regardless of whether their field shapes happen to
match; the consumer disambiguates by renaming one form (there is no name-override
`Meta` key). Only repeats of the **same** `(form_class, operation kind, effective
set, basis content)` dedupe to one materialized class. The raise comes from
[`utils/inputs.py`][utils-inputs]`::materialize_generated_input_class`, whose ledger
raises on a second *different* class under one name (the `036` raise), so the form
flavor has the early-`ConfigurationError`-not-late-Strawberry-error posture. The name ledger is per family; a name another family also derives (a model input, a `ModelForm` or serializer class whose name meets it, a filter or order input) is the cross-family type-name claim at [`utils/inputs.py::claim_generated_type_name`][utils-inputs]: identical fields merge into one type, and two shapes fail any schema serving both with Strawberry's `DuplicatedTypeName`, which [`DjangoSchema`][glossary-djangoschema] restates naming both declarations.

**`Meta.fields` / `Meta.exclude` are normalized + fail-loud against
`form_class.base_fields`.** The form base validates the narrowing at **class
creation** through the narrowing spine it shares with the serializer flavor
([`utils/inputs.py`][utils-inputs]`::resolve_effective_fields`): a bare string
(`fields = "name"`) is rejected (it
would iterate as characters; a lazy translation string (`gettext_lazy("name")`) and a bytes-like value are bare strings here, refused with the same message ([`utils/_narrowing.py::is_text_atom`][utils-narrowing]); every lazy `Promise` counts whatever result class it wraps, so a lazy list is refused too, while a `SimpleLazyObject` is judged as the object it stands for), duplicate names are rejected, a `set` / `frozenset` `fields` or `exclude` is accepted, since the form input takes the basis order (only the serializer flavor, whose input keeps the declared order, refuses a set `fields`), and is stored sorted by `utils/canonical.py::canonical_sort_key` (`utils/inputs.py::normalize_field_name_sequence`'s `ordered` switch), `fields` and `exclude`
are mutually exclusive, and a name that is not in `form_class.base_fields` raises
[`ConfigurationError`][glossary-configurationerror] naming the unknown field (a typo
like `fields = ("emial",)` fails loud, never silently shrinks the input). An
**empty effective field set** (a `fields = ()`, an `exclude` that drops every field,
or a form with no fields) raises [`ConfigurationError`][glossary-configurationerror]
at class creation — never a bare empty `@strawberry.input` that Strawberry rejects
only at schema build (the `036` empty-input guard, applied to `form.base_fields`).

**A `create` narrowing that drops a required form field is rejected.** A bound
form fails required-validation for any `field.required` field absent from its bound
`data=`, and `initial` is **not** a substitute for submitted data — so a `create`
whose effective field set (after `Meta.fields` / `Meta.exclude`) omits a still-declared
required form field would compile to a schema that *looks* valid but can **never**
succeed. The bind therefore raises [`ConfigurationError`][glossary-configurationerror]
([`forms/inputs.py`][forms-inputs]`::guard_required_fields`, run per mutation
declaration, not per cached input shape), naming the missing required field(s), when
the input is create-shaped and the narrowing excludes any `field.required` form field
(covering **both** `Meta.fields` and `Meta.exclude`). The escape hatch is an overridable
`get_form_kwargs` / `get_form` ([Decision 8](#decision-8--resolver-pipeline-instantiate--is_valid--formerrors--save--optimizer-re-fetch--payload))
that supplies those values before binding: when the consumer has overridden that hook,
the guard is waived (it cannot know *which* fields the override injects, so it trusts
the explicit override rather than block a legitimate scoped form).

**The guard narrows on `update`, keyed on that one waiver.** `update` is not exempt,
only narrower: a required **model-backed** field dropped from a partial input is
harmless, because [Decision 8](#decision-8--resolver-pipeline-instantiate--is_valid--formerrors--save--optimizer-re-fetch--payload) cleans it
from the located row — but a required **column-less** field (a declarative
`confirm = forms.CharField(required=True)`) has no stored value, so
dropping it finalizes a form whose bound validation fails on every request while the
schema still builds. The same [`forms/inputs.py`][forms-inputs]`::guard_required_fields`,
called with `partial=True`, rejects that narrowing at bind, naming the field(s). Scoping the
partial check to column-less fields is load-bearing: the create check here would wrongly reject
the model-backed fields with a stored value the partial path legitimately drops.

**Materialization + the `data:`-ref seam.** [`forms/inputs.py`][forms-inputs] builds
one `@strawberry.input` from the form fields — reusing
[`utils/inputs.py`][utils-inputs]'s single-sited `build_strawberry_input_class` +
`materialize_generated_input_class` core (the same machinery `mutations/inputs.py` /
`orders/inputs.py` wrap, with its own `forms` module path + `family_label` + ledger),
not a hand-rolled `setattr` — and materializes it as a module global of the **`forms`
input namespace** under a form-derived name (`<FormClass>Input`, e.g.
`ItemModelFormInput`) — a name and a shape distinct from the `036` model-column
`<Model>Input` in `mutations.inputs`. So the [`DjangoMutationField`][glossary-djangomutationfield]
`data:` lazy ref **cannot** use the model flavor's default `DjangoMutation.input_type_name(meta)` (model columns) +
`INPUTS_MODULE_PATH` (`mutations.inputs`): the form flavor overrides the
`input_type_name(meta)` + `input_module_path` seams
([Decision 5](#decision-5--public-surface-djangoformmutation--djangomodelformmutation-exported-from-the-root))
so the synthesized `data:` ref names the form input in the `forms` namespace, and the
bind's `build_input(meta, primary_type)` hook
([Decision 6](#decision-6--base-class-strategy-djangomodelformmutation-rides-the-djangomutation-base-the-plain-form-is-the-model-less-sibling))
materializes exactly that class — so the ref the field synthesizes and the class the
bind materializes are one and the same (the lifecycle discipline the set families and
`036` already follow).

**Schema-time field discovery reads `form_class.base_fields`, never an instance
(the kwarg-requiring-form case).** The input shape is derived from
**`form_class.base_fields`** — the class-level declared-fields dict Django's
`DeclarativeFieldsMetaclass` / `ModelFormMetaclass` populate at class creation (for a
`ModelForm`, `base_fields` already includes the model-derived fields). Reading it
needs **no instantiation**, so a form whose `__init__` requires constructor kwargs
(`user`, `request`, a tenant — common in migrated forms) still has a discoverable,
**request-independent stable** field shape (a form that mutates `self.fields` in
`__init__` by request could not be a stable GraphQL input anyway). An overridable
classmethod **`get_form_fields(cls) -> dict[str, forms.Field]`** (default:
`form_class.base_fields`) lets a consumer customize the discovered set; whatever it
returns must be stable across requests. A returned key is read as its text: a `StrEnum` /
`TextChoices` member names the input attribute by the exact `str` it spells, and a
non-string key is refused with a `ConfigurationError`, and so is a returned value that is no
`Mapping`; a mapping is the consumer's and is copied untouched, so what its item read raises
propagates. Instantiating `form_class()` no-arg to read
`form.fields` is **not** an option: it breaks for exactly the kwarg-requiring forms
this rule exists to serve.

Rationale companion: [Decision 7][rationale-d7].

### Decision 8 — Resolver pipeline: instantiate → `is_valid()` → `form.errors` → `save()` → optimizer re-fetch → payload

[`forms/resolvers.py`][forms-resolvers] runs one pipeline per flavor, sync and async,
swapping the model-construct + `full_clean()` heart of the
[`mutations/resolvers.py`][mutations-resolvers] pipeline for the form's own
validation and write, but **reusing the surrounding `036` steps**. The order is
**locate → authorize → decode → construct/validate → write → re-fetch → return**, and
**authorize runs BEFORE the relation decode** — the same authorize-first order the `036`
model path uses. That ordering is a security boundary, not a preference: the decode
issues visibility-scoped `get_queryset` queries, so decoding first would let an
unauthorized caller probe related-object visibility by id, and a write-auth denial
(top-level `GraphQLError`) versus an in-band relation
[`FieldError`][glossary-fielderror-envelope] is an observable distinction. Authorizing
first collapses both to the denial. Every flavor reusing this pipeline (including
[`SerializerMutation`][glossary-serializermutation]) authorizes before decoding
relations. The order is single-sited in
[`mutations/resolvers.py`][mutations-resolvers] `::run_write_pipeline_sync` #"BEFORE decode",
whose own docstring pins it and which every write flavor rides.

1. **Locate** (`update`, `ModelForm` only): the top-level `id:` argument is
   `strawberry.ID` (a raw **string** the package decodes server-side via the
   reused `036` `coerce_lookup_id`, a GlobalID for a Relay primary and a raw pk otherwise — the same `node(id: ID!)` contract the shipped
   [`DjangoNodeField`][glossary-djangonodefield] uses, and the same raw `ID` string a
   Relay relation `data:` field carries into the relation decode); a malformed / wrong-model / uncoercible `id:` (a text
   id holding an embedded NUL names no row: the not-found error), or a
   raw pk holding unencodable text (a lone surrogate in a text-keyed primary's id), is an
   `id`-keyed `FieldError` **before** any lookup (no existence leak — the mutation
   surface returns the `FieldError` envelope, **not** the node field's
   `null` / `GLOBALID_INVALID`). The row is then resolved through the target type's
   [`get_queryset`][glossary-get_queryset-visibility-hook] (the `036`
   `locate_instance`); a miss (hidden or genuinely absent — indistinguishable), and a
   row the id matches only through the key column's collation
   (`django_strawberry_framework/utils/querysets.py::names_row`), is a not-found
   `FieldError` on `id`. This step
   **only locates** — the form is **not** constructed here (the located row is
   carried to step 4 as the `instance=` kwarg), so the form is built exactly once, in
   step 4, from the provided `data=` / `files=` payload. (graphene-django builds
   its form once too via `get_form_kwargs`, but as a *full* update; the package's
   step-4 disabling of the omitted fields is what adds true partial semantics on top of
   that single construction.)
2. **Authorize**: the inherited `check_permission` / `Meta.permission_classes`
   (before validation for `create`; after the locate for `update`). A denial raises
   a top-level `GraphQLError` ([`spec-036`][spec-036] Decision 15).
3. **Decode** the `data:` input into **two `dict`s keyed by FORM-field name** —
   `provided_data` (scalars, choice-enum raw values, and relation pks / pk-lists) and
   `provided_files` (uploaded files) — using the shared
   [`utils/inputs.py`][utils-inputs]`::InputFieldSpec` reverse-map record of
   [Decision 7](#decision-7--form-field--strawberry-input-mapping-the-form-is-the-input-source-of-truth)
   (`UNSET` stripped). A
   `relation_single` / `relation_multi` field runs the **form relation decoder**
   ([Decision 7](#decision-7--form-field--strawberry-input-mapping-the-form-is-the-input-source-of-truth)) over the
   shared [`utils/write_values.py`][utils-write-values]`::decode_visible_relation`
   spine (a `relation_multi` list over its batched twin
   [`utils/write_values.py`][utils-write-values]`::decode_visible_relation_ids`,
   one visibility query per list), the single owner of the cross-flavor invariant that a writer never attaches
   a row it cannot see: it type-checks each id (`GlobalID` *or* raw pk; wrong-model /
   uncoercible / unencodable text → field-keyed `FieldError`, the `036` id-type-check contract), **resolves the
   visible object through the related primary `DjangoType.get_queryset` for BOTH
   branches** (a hidden / unseeable target is the same field-keyed `FieldError`, no
   existence leak; so is a visible target whose stored `to_field` key is `NULL`, and one
   the id matches only through the key column's collation, `names_row`), and
   lands the object's `to_field_name` value (default `obj.pk`; for a field that is no
   model-choice field, the key the relation stores) under the form field name (`{form_field_name: value}` / `{form_field_name: [value,
   …]}`); a `file` field lands its uploaded value in **`provided_files`**, not
   `provided_data` (the file-routing fix below); a `scalar` choice-enum member is
   unwrapped to its raw value. The split by `kind` is the single point that keeps
   form-field names,
   visibility-checked relation pks, and file uploads each going to the right place. A forward
   `ForeignObject` that is not a `ForeignKey` has no relation field to decode: the form
   writes its carrier columns as ordinary fields, so once `is_valid()` has built the
   instance, each link a sent carrier belongs to is read from the instance's carriers
   (sent and kept alike) through the target's visibility
   ([`utils/write_values.py`][utils-write-values]`::hidden_carrier_errors`), and a hidden or
   missing row is the relation `FieldError` on each carrier sent, before `form.save()`; a
   `NULL` carrier names no row
   (`examples/fakeshop/test_query/test_relation_key_writes_api.py::test_carriers_naming_a_hidden_parent_answer_exactly_as_a_missing_one`,
   `examples/fakeshop/test_query/test_relation_key_writes_api.py::test_a_partial_carrier_naming_a_visible_parent_is_written`,
   `examples/fakeshop/test_query/test_relation_key_writes_api.py::test_an_update_sending_no_carrier_never_reads_the_stored_link`).
4. **Construct + validate** the form **once**, through the overridable
   **`get_form_kwargs(self, info, *, data, files, instance=None) -> dict`** hook (the
   graphene-django `get_form_kwargs` parity seam, used by `create`, `update`, and
   the plain form). The default returns `{"data": data, "files": files}` (plus
   `"instance": instance` when non-`None`), and the resolver builds the form as
   `form_class(**self.get_form_kwargs(info, data=…, files=…, instance=…))`. A consumer
   overrides it to inject constructor kwargs migrated forms need — `user=…`,
   `request=…`, a tenant — or to pass the request-scoped `ModelChoiceField` queryset
   the form narrows with in its own `__init__`: `get_form_kwargs` returns
   **constructor kwargs**, so the hook is the channel and the form applies it,
   **without changing the generated input shape** (the input is derived from
   `get_form_fields()`, [Decision 7](#decision-7--form-field--strawberry-input-mapping-the-form-is-the-input-source-of-truth),
   independent of `get_form_kwargs`). A hook that injects a value the narrowed input
   cannot carry is only **observably** working if a test asserts the **written row**:
   the wire envelope of a failed write is identical whether the injection ran or not,
   because a missing non-nullable FK raises `IntegrityError` too and maps to the same
   `"__all__"` envelope. A `get_form(self, info, *, data, files,
   instance=None)` hook (default: `form_class(**self.get_form_kwargs(...))`) is the
   coarser override for full control, within the row-model rule: on the `ModelForm`
   flavor the form it returns must hold a row of the mutation's model (or a subclass) as
   its `instance`, since the save writes the instance's table, or the request is a
   `ConfigurationError` before `is_valid()` with nothing written
   (`django_strawberry_framework/forms/resolvers.py::_require_backing_row`). It returns the
   form before its validation runs: Django caches a form's first validation, which
   `is_valid()`, `errors`, `add_error()` and rendering a visible field each run, so a form
   returned already validated is a `ConfigurationError` before any bind, nothing written,
   on create, update and plain form alike. A veto
   belongs in the form's `clean()` / `clean_<field>()`
   (`django_strawberry_framework/forms/resolvers.py::_bound_form_or_field_errors`). This **does not replace** the relation-visibility
   gate (step 3, which runs before the form regardless) — `get_form_kwargs` adds
   request-scoping on top of, not instead of, the visibility check. A form reads each
   field from the keys its widget reads under `form.add_prefix(<field>)`: a prefixed form
   reads `<prefix>-<field>` (a class-level `prefix`, a `get_form_kwargs` `prefix=`, a
   `get_form` passing the package's mapping or a copy of it with a prefix), and a widget
   reading several keys reads its parts under that name's own keys (a `MultiWidget`, such
   as `SplitDateTimeField`'s, `<field>_0` / `<field>_1` per `widgets_names`; PostgreSQL's
   `SplitArrayWidget`, `SplitArrayField`'s, `<field>_0` .. `<field>_<size - 1>`), so each
   value is bound under those keys. The rule is by content, each of the built form's
   `data` / `files` on its own: a `data` mapping holding a form field's bare name and none
   of the keys the form reads it under is re-keyed on the built form, before the package
   or `is_valid()` reads it, through the bound form's own fields: each value whole under
   `form.add_prefix(<field>)` and its parts under the widget's keys (a `MultiWidget` splits
   a value that is no list with its own `decompress`, as its `get_context` does; a
   `SplitArrayWidget` gets one element per index, padded to its `size` with `None`, so an
   empty list is bound and never read as omitted); a `files` mapping is re-keyed under the
   prefix alone. `decompress` takes the field's value, which Django assumes valid (a
   `datetime` for `SplitDateTimeWidget`), so an answer that is no list or tuple is a
   `ConfigurationError` naming the key and the widget's part keys, raised while the form is
   bound, before `is_valid()`, with nothing written. A `ValidationError` it raises is that
   field's error. An `OverflowError` it raises for a datetime whose wall clock in the
   current time zone leaves years 1..9999, which `to_current_timezone` cannot convert, is
   that field's `invalid` error "Enter a value the current time zone can represent.", also
   for an omitted field's stored value, and any other `OverflowError` is the same
   `ConfigurationError`, chained to it. Any other exception propagates (the
   `AttributeError` for the text a hook or a form's `__init__` rebinds for a datetime)
   (`django_strawberry_framework/utils/widgets.py::_decompressed`).
   The form's own `__init__` sees the field-keyed mapping
   (`django_strawberry_framework/forms/resolvers.py::_bind_under_form_keys`; the keys a
   widget reads are `django_strawberry_framework/utils/widgets.py::widget_keys` /
   `django_strawberry_framework/utils/widgets.py::widget_entries`, the owner the filter
   side's `multi_widget_keys` lives in). A list longer than a `SplitArrayWidget`'s `size`
   (sent, or an omitted field's initial), whose tail
   the widget would drop, is refused before `is_valid()` as that field's error with
   Django's own `ArrayMaxLengthValidator` message (for an omitted field "Enter a valid
   value.", since a refusal reads nothing off a value the request did not send) and code
   `max_length`, keyed like every field error, nothing written. Only those field names
   move; any other key (a CSRF token,
   an extra value a consumer `clean()` reads) stays as bound, as a prefixed Django form
   leaves it. The bound mapping is never mutated: a re-keyed copy replaces it (a
   `MultiValueDict`, an immutable `QueryDict` included, as a copy of its own type, each
   part as its one entry; a files `dict` as a `MultiValueDict` whose `get` answers each
   value unchanged). A mapping already holding a key the form reads was keyed by its
   builder, wholly or partly, and is left alone, except that a multi-key widget field
   whose whole value it holds under `form.add_prefix(<field>)`, with none of the widget's
   part keys, gets those parts bound beside it (the same split and `size` refusal;
   `django_strawberry_framework/forms/resolvers.py::_kept_whole_values`). A `disabled`
   field reads no data (Django cleans its initial), so it is bound whole, never split nor
   refused. A `MultiValueDict` holding several values for a field (`setlist`, a `doseq`
   query string) is read as the list of them, one value as that value. Every later read or write of a bound
   value (the explicit-`null` and required-file checks of step 5, an omitted list field's
   initial) goes through the same keys
   (`django_strawberry_framework/forms/resolvers.py::_bound_form_value` reads the whole
   value under `form.add_prefix`, so an explicit `null` reads as `None` whatever the
   widget; `django_strawberry_framework/forms/resolvers.py::_bind_form_values` binds a
   JSON text presentation whole under it), so a consumer `add_prefix` override is honoured; `form.errors` stays
   keyed by field name. A `forms.JSONField` (a subclass included) whose widget reads one
   key parses a string as JSON text
   (`django_strawberry_framework/utils/widgets.py::reads_json_text`), so a value its
   input hands it as a value (typed `JSON`, a choice enum or any scalar but `String`,
   recorded at build on `django_strawberry_framework/utils/inputs.py::InputFieldSpec` as
   `binds_json_text`) is bound, once the form is built and re-keyed, as the bound field's
   `prepare_value` of it, the JSON text an HTML form posts, which the field parses back
   with its decoder
   (`django_strawberry_framework/forms/resolvers.py::_bind_provided_presentations`): a
   JSON string is stored as that string, never refused or read as the value its text
   spells, and `{}` / `[]` as sent. An explicit `null` stays `None`; a bound field an
   `__init__` or `get_form` rebuilt as another kind, a `disabled` field and a value a
   `get_form` / `get_form_kwargs` hook replaced (in a copy or in place) are left as bound.
   Typed `String` (a text column listing no choices), the client sends the posted text
   itself. The field's `prepare_value` must round-trip through its `to_python` with the
   column's encoder and decoder, as Django's edit round trip requires. The form
   is built with the `data=` / `files=` split Django requires (a bound form reads
   scalars/relations from `data=` and uploaded files from `files=` — an `UploadedFile`
   in `data=` does **not** validate):
   - **`create`** — `data = provided_data`, `files = provided_files`, then
     `form_class(**get_form_kwargs(info, data=provided_data, files=provided_files))`.
   - **`update` (the pinned partial-update contract)** — an update changes a column or a
     relation only when the request, or the consumer's code, gave it a value. A bound `ModelForm`
     validates **every** field, so handing it only the provided fields would reject a
     valid partial update (missing-required) or clear omitted optional fields. So the
     resolver binds `data = provided_data` and `files = provided_files` (an explicit
     `null` file is bound as Django's clear sentinel `False`, see
     [Edge cases](#edge-cases-and-constraints)), builds
     `form_class(**get_form_kwargs(info, data=data, files=files, instance=<located row>))`,
     and then **disables every declared field the input omitted** on the bound form
     (`django_strawberry_framework/forms/resolvers.py::_disable_omitted`). Django cleans a
     `disabled` field's initial, never bound data, and `ModelForm` builds that initial from
     the located row through `model_to_dict`, so the form validates the whole row in one
     pass, exactly as Django validates a complete form. Django hands the field's `clean()`
     the initial as is, except under a `SplitArrayWidget`: `SplitArrayField.clean` indexes
     `size` elements and never pads, so the omitted field cleans the list the widget reads
     back for the initial, one element per index padded with `None`
     (`django_strawberry_framework/utils/widgets.py::split_array_reading`), the list it
     cleans when the same value is sent. A field named by a foreign key's `attname` (an extra
     `category_id`) is typed by that column and optional like one named `category`
     (`django_strawberry_framework/forms/inputs.py::backing_column`), so an update omitting it
     cleans the column's stored key.
     - **The omitted set is the form's FULL declared field set** (`get_form_fields()`)
       minus the provided names, not the narrowed input: a `Meta.fields` /
       `Meta.exclude` narrowing drops fields from the GraphQL input, but the bound
       `ModelForm` still validates every field it declares, so an excluded
       model-backed field is still validated, at its stored value.
     - **A field a hook bound a value for is not disabled.** The decode binds nothing for
       an omitted field, so a key the bound form holds for it, in `data` or `files`, under
       `form.add_prefix(<field>)` or any key its widget reads (a `MultiWidget`'s parts, a
       `SelectDateWidget`'s year / month / day keys), is the consumer's
       (`django_strawberry_framework/forms/resolvers.py::_binds_nothing`): key presence
       decides, never the widget's `value_omitted_from_data` (`CheckboxInput` answers
       `False` for an absent key). A value a form `__init__` binds into `self.data` counts
       the same way. A key the decode supplied for a sent field never counts (a declared
       `value_year` the input sends beside an omitted `SelectDateWidget` `value`). A name the bound form no longer declares, and a field
       the consumer already declared `disabled`, are left as they are. `form.fields` is the
       deep copy `BaseForm.__init__` makes of `base_fields`, and the write step enables each
       field it disabled again once the write ends, however it ends
       (`django_strawberry_framework/forms/resolvers.py::_modelform_write_step`), so a field
       object a `get_form` hook shares across forms is never left disabled for a later
       request. A disabled field is never in `changed_data`, Django's own answer (an omitted
       file field is not disabled; see the file-field rule below): a `changed_data` read
       before (a `get_form` hook, a form `__init__`) is a Django `cached_property` computed
       while the field was enabled, so the resolver drops it once the form is bound and
       disabled, before `is_valid()`
       (`django_strawberry_framework/forms/resolvers.py::_bound_form_or_field_errors`).
       During validation and the write a disabled omitted field is never reported; a first
       read after the write ends is Django's answer for the enabled field, which reports
       it. One field object the form holds under two names is a request-time
       `ConfigurationError` naming both, nothing written: disabling it for the omitted name
       would disable the sent one and drop its value. A field object shared between forms
       is never left disabled, but two requests running at once would share the flag, so it
       must not be shared.
     - **What the consumer's form sees.** `self.fields[<field>].disabled` is `True` for an
       omitted field during `clean()` and `save()`, except a file field (below). `form.data`
       holds only the keys the request sent, plus any a hook bound, so an omitted field is
       read from `cleaned_data` or `self.instance`. `cleaned_data` holds the form field's
       cleaning of the stored value (a `DateTimeInput` drops microseconds there), while the
       column keeps the stored value exactly. A declared field over an editable column
       `Meta.fields` / `Meta.exclude` keeps out of the `model_to_dict` initial, with no
       initial of its own or the consumer's, gets the column's stored value as
       `model_to_dict` reads it, and so does one over a non-editable many-to-many, which
       `model_to_dict` leaves out and `save_m2m()` writes. Each initial the resolver sets
       (that stored value, a single relation's key under `to_field_name`) is reflected in the
       cached `BoundField.initial` that Django's disabled-field cleaning reads. The resolver
       refreshes an injected column's initial and updates a projected relation's
       already-resolved bound value.
     - **A field only the bound form has.** A field the form's `__init__` or a `get_form`
       hook adds, or one a `get_form_fields()` override leaves out, is no input field, so the
       request can give it no value. Over a column or a
       many-to-many the save writes (one over a non-editable many-to-many, on a form whose
       `Meta` names no `fields`) an update treats it as an omitted field: it is disabled, and
       the stored value or members stay unless the consumer's code gives it a value (an
       `initial` from `get_form_kwargs` is one, and is written). The kept value is validated
       like any omitted field's, so a field whose choices leave the stored value out refuses
       the update with its own error.
     - **A file field is never disabled.** A file field is Decision 7's upload kind
       (`django_strawberry_framework/forms/converter.py::form_field_kind`: a `FileField` /
       `ImageField`, or any field whose widget is a `forms.FileInput`). Django cleans a
       disabled file field's initial, the stored `FieldFile`: `FileField.to_python` makes a
       storage `size()` read (an `ImageField` also opens the file for Pillow), and a custom
       field's `clean()` gets the stored file where it expects an upload, while an unbound
       one cleans the omitted upload's `None`, as Django cleans a form posted without an
       upload. A `FileField` cleans it to the stored file (`FileField.clean(None, initial)`
       answers the initial), so the file is kept, and a value its `clean_<field>` returns is
       written as returned (`""` clears the file). A field that is a file field only by its
       widget cleans `None`, so it must accept `None`: a required one refuses the update
       with its own `required` error, which Django's `FileField` avoids through its initial.
       For such a field nothing bound, an empty value, from its cleaning (a `CharField` with
       a `FileInput` cleans `""`, which the model `FileField.save_form_data` stores as a
       clear), a `clean_<field>`, a form `clean()` or a model `clean()`, keeps the stored
       file: once the form is valid, an instance still holding an empty value for the column
       gets the stored file back
       (`django_strawberry_framework/forms/resolvers.py::_keep_disabled_columns`), so a
       clear is written in `save()`; a non-empty value from any of them is written. An
       upload or a `ClearableFileInput` clear key a hook binds is read: that field is bound,
       never kept this way. Enabled, an omitted file field is in `changed_data` as Django
       answers for a form posted without an upload: `FileField.has_changed` leaves it out,
       and a consumer field with a file widget answers through its own `has_changed()`.
     - **The field cleans its Python initial.** Django hands a disabled field's `clean()`
       its initial as the Python value, never the text `prepare_value` presents: Django's
       own fields take it (`forms.JSONField` returns it as is, `MultiValueField` splits one
       that is no list by its widget's `decompress` and cleans the parts,
       `ModelMultipleChoiceField.clean` reads a list of related rows through its own
       `prepare_value`, by the `to_field_name` key). A field over a forward M2M that is no
       model-choice field reads keys, so the rows `model_to_dict` reads for it are
       presented as the key each stores, the value a sent list decodes to. A consumer field whose `clean()`
       cannot take its Python initial raises: a `ValidationError` is the omitted field's own
       `FieldError` through `_form_errors_to_field_errors`, nothing written, and any other
       exception propagates as a top-level error. A field whose
       input shape disagrees with its column (Decision 7: a `MultipleChoiceField` over a
       column without choices that is neither an `ArrayField` nor a `JSONField`, a built-in
       single-value field over an `ArrayField`) cleans the stored value in the column's
       shape, which it refuses unless the form presents it in the field's shape
       (`self.initial[<field>]` in `__init__`, a `get_initial_for_field` override), or,
       through a field that accepts the stored list itself, writes the value it makes of
       it; the build warns of each such field. An initial the field's widget cannot present
       (a list longer than a `SplitArrayWidget`'s `size`, a `datetime` a
       `SplitDateTimeWidget` cannot split into the current time zone's wall clock) is that
       field's error before `is_valid()`, as a sent one is.
     - **A single FK's form key must be one the form field looks up.** A NULL column
       cleans to the form's empty value. A non-null stored key passes one representability
       check (`django_strawberry_framework/forms/resolvers.py::_unrepresentable_choice`)
       before `is_valid()`, and a failure is the form field's own `invalid_choice` error
       mapped through `_form_errors_to_field_errors`: nothing is written, and the stored
       key is never reinterpreted or replaced by an empty value. When the field resolves
       its choice by the column the relation stores (`to_field_name or "pk"` names
       `ForeignKey.target_field`, as every generated field does,
       `django_strawberry_framework/forms/resolvers.py::_stored_key_is_form_key`), the
       stored key is the form key and no related row is read; otherwise (a `to_field_name`
       naming another column, or a `to_field_name`-**less** field over a
       `ForeignKey(to_field=…)`) the field's initial is set to its `prepare_value` of the
       related row. Two keys fail the check. A form key in the field's `empty_values` (a
       `to_field` or text key holding `""`) cleans to empty in `ModelChoiceField.to_python`
       before any lookup, so it would clear the relation whether or not a row carries it;
       the stored-column case is decided by the stored value alone, with no query. And a
       projected key's related row that is missing (a `db_constraint=False` key left
       dangling) has no form-key value: the stored key and the form key are different
       namespaces, so cleaning the stored key could resolve an unrelated row whose form
       key equals it. When the form key is the stored column and is not empty, the
       field's own lookup already refuses a dangling key with the same error. An initial
       consumer code sets for the field is the consumer's and is cleaned as given. A
       provided relation passes the same check at its decode (Decision 7).

     This yields true partial
     semantics — omitted scalars,
     FKs, M2Ms, and files are preserved; provided fields update — **and** the form
     validates the full row in one pass: `unique_item_per_category` validates correctly
     when only `name` changes (the unchanged `category` is cleaned from the instance), a
     form `clean()` reads every field in `cleaned_data`, a model `clean()` error keyed to
     an omitted field lands on that field, and uniqueness runs through the form's own
     `validate_unique()` with its `Meta.error_messages`. The
     form validates each omitted field's cleaning of its stored value, so a field or
     uniqueness refusal of that cleaned value still blocks the update; once the form
     is valid, each disabled non-file column `construct_instance` writes, an omitted
     field's or one the consumer declared `disabled`, sent or omitted, gets its stored
     value back on the instance (`Field.save_form_data`; a foreign key's non-null stored
     key through its `attname`, since `ForeignKey.save_form_data` takes a row) where the
     form field's own cleaning rewrote it (a `CharField`'s `strip` of a text column, its
     text of a `JSONField` value, its `""` for a stored `NULL`, a date a `DateField`
     subclass reads off a `DateTimeField`, the zeroed microseconds a `DateTimeInput`,
     `TimeInput` or `SplitDateTimeWidget` presents a stored `datetime` / `time` with, a
     consumer `ModelChoiceField`'s row for a stored `NULL` or another row for a stored
     one)
     (`django_strawberry_framework/forms/resolvers.py::_keep_disabled_columns`). A value a
     `get_form` / `get_form_kwargs` hook binds for an omitted field (in a copy of the data
     or set in place in the mapping it is handed), a
     `clean_<field>` or form `clean()` sets, or a model `clean()` sets for an omitted
     field is the consumer's and is written, as is anything a consumer `save()` writes
     after: an empty one over a column with a `default` too, which Django's
     `construct_instance` alone would leave as stored, its field having read nothing posted
     (`django_strawberry_framework/forms/resolvers.py::_write_empty_values`); a `clean_<field>`,
     form `clean()` or model `clean()` value
     equal to the form field's own cleaning of the stored value cannot
     be told from that cleaning and keeps the stored value, so a consumer `save()` is
     where such a value is written. The resolver records the argument and result of the
     field's native cleaning inside Django's validation, copying mutable containers before
     subsequent hooks can change them. It compares the consumed initial to the stored
     value, or to the list a `SplitArrayWidget` reads back for it, asking Django's base
     form for the widget's presentation when necessary
     (`django_strawberry_framework/forms/resolvers.py::_is_stored_initial`), so an omitted
     `SplitArrayField` keeping trailing nulls keeps a stored list shorter than `size`, or a
     stored `NULL`, as stored. An initial
     consumer code sets (a `get_form_kwargs` `initial=`, an `__init__`, a
     `get_initial_for_field` override) is written as the form cleans it when distinguishable
     from the stored initial; one that cleans empty is written over a column with a `default`
     only where the column can hold it (a `None` where it is `null=True`, a `""` where it
     stores the empty string), and the stored value stays otherwise. Under a `get_form` hook that hands the form another instance (a fresh
     copy of the row), the value that instance holds for the omitted column is the one
     kept. It
     matches the `036` model-driven `PartialInput` contract (consistent partial-update
     UX across both mutation flavors), not graphene-django's full-update form.
     - **A many-to-many nothing gave a value is not written.** `form.save_m2m()` sets each
       relation to its cleaned value, and an omitted one's is the membership read before the
       save, so writing it would undo what the save's own code (the form's `save()`, a model
       `save()`, a `post_save` receiver) did to the relation. The package leaves such a
       relation out of that call (`django_strawberry_framework/forms/resolvers.py::_save_update`):
       a `disabled` field's, omitted or the consumer's, whose initial is the stored
       membership, or that has none (Django gives the field of a non-editable relation none),
       and whose `cleaned_data` still holds the very object the field's own
       cleaning returned, unchanged. The form's options are copied for that call, so the form
       class, which other requests share, keeps its own. Any other value is the consumer's and is the complete
       membership, one naming the stored members included: what a `clean_<field>`, a form
       `clean()` or the form's `save()` puts in `cleaned_data`, or an initial other than the
       stored membership. `cleaned_data` keeps the stored members, so a form's own `save_m2m`
       or `_save_m2m` reads them, and what it writes itself is its own. A value the request
       sends is the complete membership, whatever the save's own code linked. A create has
       no stored membership: it saves as Django does, and an omitted many-to-many is written
       as the empty list its field cleans.
     - **A refusal never quotes a value the request did not send.** The update is refused,
       as Django's form refuses it, and the error keeps its field, its code and its own
       words. The value is withheld
       (`django_strawberry_framework/forms/resolvers.py::_withhold_value`): the client did
       not send it, and the mutation's type may not publish the column. The parameters
       Django's messages read the refused value under (`value`, `pk`, `extension`,
       `datetime`) read "The current value". A message that reads the number a limit compares
       (`show_value`, a text's length), one that lists `keys` (a `KeysValidator`'s, unknown or
       missing), and an array item's, which Django hands on with the item's own text already
       rendered, is Django's generic "Enter a valid value.". A message stating only the rule
       ("Ensure this value is less than or equal to 5.") is unchanged. The rule covers every
       field of an update's form the request sent no value for, whatever a hook binds for it,
       one the form's `__init__` adds included, and every `disabled` one, sent or omitted, over
       the refusals of the form field's own `clean()` (its validators and `error_messages`
       included), of a widget that cannot present the value, and of the instance's
       `clean_fields()`. A value the request sent may be quoted back. What a `clean_<field>`,
       a form `clean()` or a model `clean()` raises is the consumer's text and is sent as
       worded, on a field none of those refusals named. So is a validator's message its author
       already put the value into, with no parameter to withhold, and a `ValidationError`
       save-time code raises on any flavor, one from a model `save()` that calls
       `full_clean()` included. The model and serializer flavors validate only what the
       request sent, so they refuse no stored value.
     - **Required extra (non-model) form fields.** An omitted model-backed field cleans
       its stored value, but a `ModelForm`'s extra declared field with no model
       column (a `confirm`, a captcha, an action flag) has **no stored value**. The
       pinned rule: in the `<FormClass>PartialInput`, model-backed
       fields are forced optional (cleaned from the row when omitted), but a **non-model
       form field keeps
       its declared `field.required`** ([Decision 7](#decision-7--form-field--strawberry-input-mapping-the-form-is-the-input-source-of-truth)).
       So a **required** extra field stays required on update (the caller must supply
       it — it is in `provided_data`, never silently `None`), while an **optional**
       extra field may be omitted (disabled, the bound form cleans its own `initial` /
       empty value). This avoids both failure modes — an all-optional
       input that lets a caller omit a required extra field (then the bound form fails
       required validation confusingly) and a meaningless empty `initial`.
   Then `form.is_valid()`. A failure maps `form.errors` onto the
   [`FieldError` envelope][glossary-fielderror-envelope] by **reusing the `036`
   mapper directly, not a parallel one**: `form.errors.as_data()` yields the
   `{field: [ValidationError, …]}` shape that
   [`utils/errors.py`][utils-errors]`::validation_error_to_field_errors`
   already consumes through its `error_dict` branch, so the form pipeline calls
   `validation_error_to_field_errors(ValidationError(form.errors.as_data()), key_map)`
   — the form's `NON_FIELD_ERRORS` bucket lands on the `"__all__"` sentinel
   (`NON_FIELD_ERROR_KEY`) for free, exactly as a model `full_clean()` failure does,
   and each form field name is re-keyed to the GraphQL input field the client sent
   (`category` → `categoryId`) through the key map
   `django_strawberry_framework/utils/errors.py::build_error_key_map` builds over the
   specs named as the executing schema published them
   (`django_strawberry_framework/utils/inputs.py::published_input_specs`; a form spec's
   `target_name` is the form field name;
   `django_strawberry_framework/forms/resolvers.py::_form_errors_to_field_errors`). A
   form field the input does not expose (a `Meta.fields` narrowing) keeps its form field
   name. This is graphene-django's `ErrorType.from_errors(form.errors)` outcome (the
   error names the input the client sent), reached through a map rather than its
   `CAMELCASE_ERRORS` casing, because an input name here is not always the camel-cased
   form field name. Returns a null-object payload.
5. **Write**: a `ModelForm` update, and a `ModelForm` create whose row Django would write
   UPDATE-then-INSERT (a client-assigned key,
   `django_strawberry_framework/mutations/resolvers.py::adds_by_update_first`), split
   the save the way Django's admin does: the form's `save()` is called with
   `commit=False`, the package saves the row it returned and calls `form.save_m2m()`
   (on an update without the relations nothing gave a value, step 4), so work a
   `ModelForm.save()` override does only when committing does not run there (an override that saves the instance itself under `commit=False` makes a plain
   `save()`). A create saves it as an INSERT through
   `django_strawberry_framework/mutations/resolvers.py::save_new_row`, whose
   `force_insert` the model's `save()` receives, per Django's override contract of
   passing keyword arguments through: a row committed under that key between
   `is_valid()` and the save is the `IntegrityError` envelope below, never
   overwritten. An update saves it as an UPDATE through
   `django_strawberry_framework/mutations/resolvers.py::save_located_row` (the model's
   `save()` receives `force_update`, plus `update_fields` naming every loaded column
   when the row spans multi-table parents, and passes them through by the same
   contract), run inside
   `django_strawberry_framework/mutations/resolvers.py::forced_save_or_field_errors`:
   a located row a concurrent transaction deleted after the locate is the `conflict`
   envelope on `id`, never re-inserted. Every other create is one `form.save()`
   (commit=True; M2M written via the internal `save_m2m()`). For a plain `Form`,
   `perform_mutate(self, form, info)` runs the form's side effect per the pinned
   plain-form contract
   ([Decision 6](#decision-6--base-class-strategy-djangomodelformmutation-rides-the-djangomutation-base-the-plain-form-is-the-model-less-sibling)):
   the default calls `form.save()` when present, else is a no-op, and a consumer
   overrides it for a custom action. **The save is wrapped by the `036` save-time
   `IntegrityError` → `FieldError` mapper, not left to bubble.** A `form.is_valid()`
   pass can still lose a concurrent-uniqueness race or hit a residual DB constraint at
   `save()`; the write runs through the shipped
   [`mutations/resolvers.py`][mutations-resolvers]`::save_or_field_errors`, so that
   `IntegrityError` class returns the **same
   null-object + `FieldError` envelope** the model-driven path returns (the same
   message policy / `"__all__"` keying), **never** a top-level `GraphQLError` / 500 —
   preserving the cross-flavor envelope contract at write time as well as validation
   time. This wraps **both** the `ModelForm` save and the plain-form
   `perform_mutate` default save path (a `ModelForm` update through its update-side
   counterpart `forced_save_or_field_errors`, the same mappings plus `conflict`).
   Runs inside the one `transaction.atomic()` boundary (the `IntegrityError` is caught at the resolver, so the atomic block is
   exited cleanly with the envelope as the result). A constraint the database checks only
   at COMMIT is raised after the save returned, so it is a top-level error at the mutation
   field instead (spec-036 Decision 8). **A save-time Django
   `ValidationError` maps the same way.** A `ValidationError` raised by consumer
   save-time code (a `ModelForm.save()` / `Model.save()` override, a `pre_save` /
   `post_save` / `m2m_changed` receiver, a plain-form `perform_mutate`) returns the
   null-object / `{ ok: false }` envelope through the same `save_or_field_errors`
   (`forced_save_or_field_errors` on a `ModelForm` update),
   keyed to the GraphQL input names: by form field name on the plain form
   (`build_error_key_map`), by every name Django keys the backing model field by on the
   `ModelForm` (`django_strawberry_framework/utils/errors.py::save_time_error_key_map`,
   shared with the serializer flavor). The envelope rolls back whatever the save wrote
   before it raised; any other exception (a `ValueError` included) propagates. **Before
   the save, the `ModelForm` refuses an explicit `null` its form field coerced to a
   storable value** ([`forms/resolvers.py`][forms-resolvers]`::_coerced_null_fields`):
   for a form-declared, non-`disabled`, editable non-pk column that
   `construct_instance` writes (its `Meta.fields` / `Meta.exclude` keep it) and whose
   bound `form.data` (what `get_form` bound, after any override, read under
   `form.add_prefix(<field>)`) holds `None` (an explicit `null`; an update's omitted
   field is disabled and keeps its stored `NULL`, step 4), or, on a create, nothing under any key the field's widget reads, in
   `form.data` or `form.files`, for a `null=True` column with no `default` (the input
   omitted it and no hook bound a value or its parts; Django's
   `construct_instance` keeps a default only for a column that has one), a cleaned value
   equal to the form field's own cleaning of that `None` or absent key, on the
   instance as neither `None` nor a `""` a `null=False` column cannot store, means the
   save would write a value the client never sent: `CheckboxInput` reads `None` as
   `False` on a `BooleanField`, and the `CharField` / `TypedChoiceField` of a text or
   text-choice column cleans it to `""` (a consumer `CharField` over a `JSONField` or an
   `HStoreField` column does too: both store `""`, the JSON string and the empty hstore,
   so neither is the `""` the save-time diagnosis names; a consumer `CharField`,
   `ChoiceField` or `TypedChoiceField` over a numeric, temporal or UUID `null=True`
   column cleans it to a `""` that column cannot store), and PostgreSQL's
   `SimpleArrayField` / `SplitArrayField` and `HStoreField` form fields clean it to `[]`
   (a `SplitArrayField` keeping trailing nulls to `size` `None` elements) and `{}`; a
   consumer `ModelChoiceField` over a foreign key may clean it to a row, compared by the
   key the forward descriptor writes for it (its `ForeignKey.target_field` value). A
   `null=False` such column is the field-keyed error with the
   field, code `null` and path the model flavor answers the same input with, and the
   column's Django `error_messages["null"]` as the message, and nothing is written.
   **A `null=True` such column stores `NULL`**
   ([`forms/resolvers.py`][forms-resolvers]`::_modelform_write_step`): the model field's
   `save_form_data(instance, None)` replaces the cleaned value on the instance before the
   save, so the column keeps the `NULL` the client sent, as the model
   flavor writes it on a `blank=True` column and Django's own form field cleans to there,
   and a consumer `save()` running after it may
   still write another value; a `null=True` text column (`empty_strings_allowed`) keeps a
   `""` its form field cleaned the `None` to, Django's empty value for it, and any other
   value there stores `NULL`. A
   cleaned value the consumer form supplies instead (a `clean_<field>` / `clean()`
   default) is written, as is a `disabled` field's initial (its stored value kept as
   stored, step 4) and, on a `null=True` column, a
   model `clean()`'s value the instance holds in place of the form field's own cleaning
   (`django_strawberry_framework/forms/resolvers.py::_holds_own_cleaning`); one equal to the form field's
   own cleaning (a `clean_<field>` or `clean()` answering `False` for a checkbox's
   `None`) cannot be told from it and is read as that cleaning, so a consumer `save()` is
   where such a value is written. An M2M empty value clears the relation, a
   file is bound through `files=`
   (an explicit `null` on an update is the clear sentinel `False`), and a form-required field fails
   `is_valid()` with its own `required` error first, so none of them is checked. **Before
   the save, the `ModelForm` also refuses a temporal, duration or decimal value the database
   cannot store** ([`forms/resolvers.py`][forms-resolvers]`::_unstorable_value_errors`): Django's
   `DateTimeField` / `TimeField` form fields range-check nothing past what Python parses,
   so every concrete column the cleaned data names is read from `form.instance` (the value
   the save writes; a date an `ArrayField` of datetimes still holds after
   `Model.clean_fields` is read as the midnight Django stores for it) and held to
   `django_strawberry_framework/utils/errors.py::unstorable_value` on the pinned alias, the
   rule the model flavor's decode applies. A `forms.DecimalField` and the model's
   `DecimalValidator` hold no digits for a column with no `max_digits` (and count none for
   a zero's positive exponent), so on PostgreSQL a decimal past `numeric`'s format the
   column's own validators accept is refused
   (`django_strawberry_framework/utils/errors.py::unstorable_decimal`), and on SQLite,
   which stores a decimal as an integer or its nearest double, one a bounded column cannot
   read back (stored as an infinity, or rounded past its digits) is refused too. A temporal
   or duration column is held to
   `django_strawberry_framework/utils/errors.py::unstorable_temporal` (on psycopg 3 an
   `ArrayField` list is also asked of the driver as a whole, which dumps every element with
   one dumper and so can refuse a naive time beside an aware one; a `DurationField` past 64
   bits of microseconds on SQLite or MySQL, which bind it as that integer, is refused by
   the same rule, Django's own save-time preparation on that alias); a refused column is the
   form field's `invalid` error `"Enter a value the database can represent."` and nothing
   is written. The value read is the one the save writes, whatever set it (a form field's
   cleaning, a `clean_<field>`, a form `clean()`, a model `clean()`). Inside `is_valid()`
   the same rule holds each column before Django's model validation converts it or binds it
   in a query, where the database's own refusal is no `ValidationError`: `clean_fields()`
   (`DateField.to_python` raising `OverflowError` making a hook's aware datetime naive in
   the default time zone), `validate_unique()` and `validate_constraints()` (SQLite's
   adapter `ValueError` for an aware time, or an aware datetime under `USE_TZ = False`;
   PostgreSQL's `DataError` for a decimal past `numeric`, which a conditional
   `UniqueConstraint` reads as a violation). For the length of `is_valid()` each of the three
   is shadowed on `form.instance` (a model's own override, or one a `get_form` hook set on
   the instance, still runs, once): a column outside the `exclude` it is handed whose value
   the rule refuses is added as the form field's `invalid` error (`form.add_error`), and
   every column refused so far joins the `exclude` the original runs with, so Django never
   converts or binds it; the instance's own attributes are put back after `is_valid()`
   ([`forms/resolvers.py`][forms-resolvers]`::_unstorable_values_kept_from_checks`). The
   instance's `unique_for_date` / `unique_for_year` date checks run there under
   `django_strawberry_framework/utils/query_bind.py::date_checks_guarded` (on an audited
   `Model._perform_date_checks` body; any other runs unguarded), the per-query
   `guard_query` the serializer flavor's validators carry: Django bounds a `__year`
   lookup's year in the current time zone (`timezone.activate`, else `TIME_ZONE`) and SQLite,
   MySQL and Oracle project each bound onto the connection's time zone, so a storable
   datetime in year 9999 west of UTC or year 1 east of it is added as the date field's
   `invalid` error `"Enter a date whose whole year the current time zone can represent."`
   (`form.add_error`; the validated field's when the input omits the date field, which the
   whole-row form then answers for each such check), never the query's `OverflowError`. An
   omitted or disabled column an update keeps, and a column the form declares no field for
   (a form `clean()` setting it, checked by a `validate_unique()` called with no `exclude`),
   joins the `exclude` without an error: the kept column's stored value is held again after
   `is_valid()`, and the other is answered there. A value no check held (a form `clean()`
   skipping `super().clean()` under a model `clean()` setting it) is refused after
   `is_valid()`. An exception `is_valid()` raises (a hook's own
   `OverflowError`, any other, a plain form's) is the application's and propagates
   ([`forms/resolvers.py`][forms-resolvers]`::_bound_form_or_field_errors`). **The
   `ModelForm` save also maps the one other failure a valid `ModelForm` reaches on its own**
   ([`forms/resolvers.py`][forms-resolvers]`::_modelform_save_or_field_errors`): over
   a `blank=True, null=False` column the form field is optional, so an explicit `null`
   (or an omission with no column default) cleans to an empty value and
   `Model.clean_fields` skips it; over a `blank=False, null=False` column a consumer form
   may declare the field `required=False`, and Django's
   `BaseModelForm._get_validation_exclusions` then leaves the column out of `full_clean`
   when it cleans to an empty value, so no model validation reads it either. Most form fields (`ModelChoiceField`, `IntegerField`,
   `DateField`, ...) clean it to `None`, which the database refuses with a `NOT NULL`
   `IntegrityError`; on a non-text choice column Django's form field keeps
   `TypedChoiceField(empty_value="")`, a `ChoiceField`, `TypedChoiceField` or `CharField`
   a consumer form declares over a non-text column cleans to `""` too, and `save()`
   refuses that `""` with a
   `ValueError` (e.g. an integer / float `get_prep_value`) or `ValidationError` (e.g. a
   decimal / date / UUID / boolean `to_python`); an optional single-value form field over an
   `ArrayField` (a `ChoiceField`, `TypedChoiceField` or `CharField` whose `clean_<field>`, if
   any, wraps only a non-empty value) cleans to its `empty_value` `""` too, which PostgreSQL
   refuses at the save with a `DataError` (malformed array literal). After that failed save, a form-declared
   editable non-pk column holding `None` on a `null=False` column, or `""` on a `null=False`
   column that stores no empty string, that the refused save of the form's instance writes (no
   `update_fields`, or the column named there by field name or `attname`, as recorded at
   `pre_save` by `django_strawberry_framework/utils/write_values.py::attempted_saves` for
   every row of the mutation's model, a proxy of it or a multi-table child, so a consumer
   `save()` that binds `form.instance` to such a row before saving it is read too; the
   refused save is the recorded save the caught exception propagated out of, or out of
   its explicit `raise ... from` cause or the refusal consumer code raised it over
   without `from` (or `from None`): in the handler's own frame, or, for a database
   error, anywhere (a helper, a class context manager's `__exit__`), since Django raises
   every database error it translates `from` the driver's error; among the errors a
   write flavor catches, its own causeless raisers are its delete refusals
   (`ProtectedError`, `RestrictedError`, read as a fallback's own failure) and the MySQL /
   Oracle cursor wrappers, which raise inside the driver error's handler (the walk stops
   at the driver error). So a helper's `IntegrityError("taken")` after its own check reads
   as the instance's refusal, and on MySQL / Oracle a fallback's failure consumer code
   re-raises inside the instance's handler (`raise err`, `async_to_sync`) does too;
   a non-database exception raised outside the handler's frame
   without `from` is not followed, and each exception is read once, so a chain that
   loops back on itself ends where it repeats. The
   innermost such save wins when saves nest, never a save the exception left through one
   of its own `pre_save` / `post_save` receivers, whatever order it was connected in,
   `django_strawberry_framework/utils/write_values.py::refused_save`), is reported
   (`django_strawberry_framework/forms/resolvers.py::_unstorable_cleaned_fields`) as the
   field-keyed error with the same field, code `null` and path the model flavor answers
   the same input with (an explicit `null` on a non-nullable column or foreign key at
   decode, an omitted one after its failed INSERT, through the same column walk,
   `django_strawberry_framework/utils/write_values.py::unstorable_columns`), and the column's
   Django `error_messages["null"]` as the message, the model flavor's message too
   (`django_strawberry_framework/utils/errors.py::null_field_error`), so a custom or
   translated message is sent as is. A `""` consumer code sets on a `null=True` column the
   refused save writes (a `clean_<field>`, a `get_form` / `get_form_kwargs` binding; the
   form field's own cleaning of a client's
   `null` or create omission is stored as `NULL` before the save) is named only where the
   column's own `to_python("")` raises a `ValidationError`, and is that error, keyed and
   pathed like the `null` error: Django's code `invalid` and message with its `params`
   applied (`django_strawberry_framework/forms/resolvers.py::_blank_type_errors`), so a custom
   or translated message is sent as is. A `None` counts only when its `get_db_prep_save`
   sends it as `NULL`, so a column whose preparation sends a value for it
   (django-extensions' `JSONField` sends `"null"`) is never named. The row's empty
   columns are named only when the refused save's own exception (the one its save call
   raised, `refused_save` returns it, so an `IntegrityError` consumer code raised a
   `ValidationError` over keeps it) is the refusal of one of them as its preparation
   sends it (`django_strawberry_framework/utils/write_values.py::refused_as_prepared`): a
   `NULL` under an `IntegrityError`, a `""` its preparation refuses with that
   exception's class and arguments, or sends unchanged under a `DataError`; then every
   one of them is named, since the save stopped at the first. Another column's own
   `ValueError` / `ValidationError` / `DataError` raised inside the save names none: that
   exception propagates or maps as raised. A `pre_save` that fills the
   value without writing it back, and a database trigger that fills it, are read as the
   `None` the instance holds, and a column's own preparation raising an `IntegrityError`
   cannot be told from the database's refusal. The check reads only the in-memory instance, so no query runs on a
   connection the `IntegrityError` / `DataError` left unusable. When no column explains the
   exception (a model `save()` narrowed by `update_fields` away from the column, one
   that raised before saving the instance, one writing the row through a path that sends
   no `pre_save`, `bulk_create` or `QuerySet.update()`, a save of another row, a `""` on a
   `null=True` column whose `to_python` accepts it or raises no `ValidationError`, and a
   failure another write raises, after a refused save of the instance consumer code caught
   and swallowed or not, or while handling it, included), an `IntegrityError` is the `"__all__"` envelope above, a `ValueError` or
   `DataError` propagates unchanged and a `ValidationError` is the consumer's own, mapped as above. The check runs on the instance after the
   save attempt, never before it, so a model `save()` that fills the blank value in
   (the reason Django keeps the shape) still writes. The returned envelope rolls the
   atomic block back exactly as the `IntegrityError` envelope does.
6. **Re-fetch** (`ModelForm`): re-read the saved row by pk and optimizer-plan it for
   the response selection through the `036` `refetch_optimized`
   ([Decision 9](#decision-9--optimizer-composition-the-modelform-payload-re-fetch-rides-the-spec-036-g2-path)).
7. **Return** the `<Name>Payload` (the saved object in the uniform slot + empty
   `errors` on success; null object + populated `errors` on failure).

**Helper reuse — share, do not re-implement.** Steps 1 / 2 / 6 / 7 are not
form-local code. The seven-step sequence above is a **shared pipeline runner the form
flavor parameterizes**, not a form-local body calling helpers one by one:
[`forms/resolvers.py`][forms-resolvers] imports `make_resolver_entry` and
`run_write_pipeline_sync` from [`mutations/resolvers.py`][mutations-resolvers] and
`pipeline_write_phase` from
[`utils/write_transaction.py`][utils-write-transaction], and supplies only the
flavor's two steps: the decode (step 3), and the write step that constructs, validates and
saves (steps 4 and 5); the orchestration, the transaction boundary and
the authorize-before-decode ordering are owned once, in the runner. The pipeline
helpers the runner composes are public, and live in three modules:

- [`mutations/resolvers.py`][mutations-resolvers] — `locate_instance` (the
  visibility-scoped `update` locate, a security contract), `coerce_lookup_id` /
  `not_found_error` (the server-side `id` decode + not-found shape),
  `authorize_or_raise` (the write-auth gate), `refetch_optimized`
  ([Decision 9](#decision-9--optimizer-composition-the-modelform-payload-re-fetch-rides-the-spec-036-g2-path)),
  and `save_or_field_errors` (the
  save-time `IntegrityError` / Django `ValidationError` → `FieldError` mapper reused
  per step 5, wrapping a zero-arg save callable and a lazily built error key map; the
  `ModelForm` flavor calls it through
  `_modelform_save_or_field_errors`, which adds step 5's unstorable
  `null=False` column mapping), and `forced_save_or_field_errors` (its update-side counterpart, adding the
  disappearing-row `conflict` envelope, which the `ModelForm` update hands its
  `commit=False` split).
- [`utils/errors.py`][utils-errors] — `validation_error_to_field_errors` and
  `build_error_key_map` (the validation-error mapper and its input-name key map, reused
  per step 4), and `save_time_error_key_map` (the `ModelForm`'s step-5 key map).
- [`utils/write_values.py`][utils-write-values] — `raw_choice_value` (the choice-enum
  unwrap) alongside the relation-decode spine of step 3.

`payload_object_slot`, the uniform-slot accessor the success payload is built through, lives
in [`mutations/inputs.py`][mutations-inputs]. The form flavor reaches none of this by
re-implementation and none of it through another module's privates.

**How this pipeline fires.** `DjangoMutationField._resolve` calls the overridable
`resolve_sync` / `resolve_async` classmethods on the
mutation class ([Decision 5](#decision-5--public-surface-djangoformmutation--djangomodelformmutation-exported-from-the-root)), and the model
base's `resolve_sync` dispatches to the module and entry its `_resolver_module` /
`_resolver_entry` class attributes name, [`mutations/resolvers.py`][mutations-resolvers]
by default, and its `resolve_async` runs `resolve_sync` in one
`sync_to_async(thread_sensitive=True)` call. The `ModelForm` flavor sets them to the form
entry; the plain flavor declares its own pair with the model-less `(info, *, data)` signature — matching the `id`-gate that
skips the `"form"` operation
([`mutations/fields.py`][mutations-fields] #"mutation_cls._mutation_meta.operation !="),
so a model-less mutation is never given an `id:`
argument. `bind_form_mutations()` is likewise one call to the shared
`bind_write_declarations`, and the operation vocabulary the sentences above spell out
(`NON_DELETE_WRITE_OPERATIONS`, `NON_DELETE_OPERATION_INPUT_KIND`) is owned by
[`mutations/operations.py`][mutations-operations] so no flavor re-spells it, with the
refusal of any other operation in `write_mixins.py::require_operation`. A
`ModelForm`'s
[`form.save()`][upstream-forms-mutation] with `commit=True` writes its M2M rows
(`save_m2m()` runs inside `save()`), so a create is a single `form.save()` inside the
one `transaction.atomic()` with no separate M2M step, except the client-assigned-key
create; that create and every update use the admin-style split, which calls
`form.save_m2m()` itself inside the same block (an update inside its forced update's
savepoint).

The async path runs the whole sync body in one
`sync_to_async(thread_sensitive=True)` call, and a sync pipeline meeting an
`async def` [`get_queryset`][glossary-get_queryset-visibility-hook] raises
[`SyncMisuseError`][glossary-syncmisuseerror] — both inherited from the `036`
boundary discipline.

**The runner's boundary is more than the one `transaction.atomic()`**, and a form
mutation inherits every part of it: `check_deadline(info)` runs **before** the
pipeline's own transaction opens, so an operation already past its budget never starts a write; the
transaction is opened and pinned to one write alias
(`open_write_pipeline` / `pipeline_alias_guard` / `check_instance_write_alias`), so a
step cannot silently write through a second connection; and an immutable
`authorized_pk` snapshot is captured right after the locate, so a
later step cannot retarget the write to a row the caller was not authorized for. A
step returning a `StepFailure` (its `errors: list[FieldError]`) marks the block for rollback, so a partial write
followed by a validation failure never commits; on an update whose located row the
skeleton's probe (`django_strawberry_framework/utils/write_transaction.py::located_row_vanished`)
then finds gone, that envelope is `conflict` on `id` in place of the step's errors.

Rationale companion: [Decision 8][rationale-d8].

### Decision 9 — Optimizer composition: the `ModelForm` payload re-fetch rides the `spec-036` G2 path

The `ModelForm` payload's object (pipeline step 6) is re-fetched by pk and routed
through the **same** `036` `refetch_optimized` /
[`DjangoOptimizerExtension`][glossary-djangooptimizerextension] path the model-driven
mutation uses. Because the operation is a mutation, the [`spec-035`][spec-035] **G2**
gate keeps `select_related` / `prefetch_related` and introduces no
[`.only(...)`][glossary-only-projection] on a queryset that carries none (a projection
the target type's default manager carries is widened to the selection) — so the
re-fetched instance carries no deferred-field set of the optimizer's making. The re-fetch is **by pk without the visibility
filter** (the `036` re-fetch exception: the actor just wrote the row, so round-tripping
their own write is not an existence leak), so the payload row carries none of the hook's
annotations either, and [`spec-036`][spec-036] Decision 9 names where to put one a payload
field reads.

Rationale companion: [Decision 9][rationale-d9].

### Decision 10 — Operations: `create` / `update` for the `ModelForm`, no form `delete`

`DjangoModelFormMutation` reuses `Meta.operation` ∈ `{"create", "update"}` (the
`036` selector). A form `delete` is **not** shipped: graphene-django's form mutations
are create / update only, a `ModelForm` does not delete a row, and the model-driven
[`DjangoMutation`][glossary-djangomutation] (`Meta.operation = "delete"`) already
covers deletion. The plain `DjangoFormMutation` has no model operation — its action
is the form's `perform_mutate`, so it does not declare `Meta.operation`, and its
`_validate_meta` **rejects** any `Meta.operation` (create / update / delete alike) as
unsupported rather than silently accepting a meaningless value; its input-shape
identity uses the fixed `"form"` sentinel for the operation component
([Decision 7](#decision-7--form-field--strawberry-input-mapping-the-form-is-the-input-source-of-truth)).
The split is per base and total: `DjangoModelFormMutation` validates
`operation ∈ {"create", "update"}`; the plain `DjangoFormMutation` rejects `operation`
outright. No shared rule spans both.

Rationale companion: [Decision 10][rationale-d10].

### Decision 11 — Write authorization: reuse the `036` seam (`DjangoModelPermission` for the `ModelForm`, explicit classes for the plain form)

The `ModelForm` flavor inherits [`DjangoModelPermission`][glossary-djangomodelpermission]
unchanged: because `has_permission` checks the model the class resolved through the
`_resolve_model` override
([Decision 6](#decision-6--base-class-strategy-djangomodelformmutation-rides-the-djangomutation-base-the-plain-form-is-the-model-less-sibling))
at declaration, the `add` / `change` model-permission default works for free — an
anonymous or under-privileged caller is denied before the form runs. The visibility-scoped
`update` locate (Decision 8 step 1) and the write-auth check are the same separate
layers `036` set ("can view" ≠ "can write").

The **plain `Form`** has no model, so the model-permission default cannot apply, and
the posture is **deny by default**: an *unset* `Meta.permission_classes` on a plain
form resolves to `(DenyAll,)`
([`forms/sets.py`][forms-sets]`::DjangoFormMutation._validate_meta`), so a real gate is the
consumer's explicit `Meta.permission_classes` and a **public** plain-form write is an
explicit opt-in (`Meta.permission_classes = []`, the `036` AllowAny opt-out). An unset
key is never a configuration error.

The plain base additionally **rejects a `DjangoModelPermission` that does not override
`has_permission`** (the class itself or a subclass inheriting its hook) in
`Meta.permission_classes` at class creation. That hook checks the model the mutation
validated at declaration and maps the operation to an `add` / `change` / `delete`
codename; a model-less `DjangoFormMutation` supplies neither (its validated snapshot
carries no model, and its operation is the `"form"` sentinel), so it would be a raw
error at request time for every signed-in caller (an anonymous caller is denied before
the model is read). The reject is the shared
`model_less=True` guard of
[`write_mixins.py`][write-mixins]`::_validate_permission_classes` (the model-less auth
fields pass it too); its message names the site, the class, and the remedies (override
`has_permission`, omit `permission_classes` for the deny-by-default, or set `[]` to allow
any). A subclass that overrides `has_permission` decides without the model and is
admitted; an override that calls `super().has_permission(...)` is not guarded: the
base hook raises for a signed-in caller and denies an anonymous one.

Rationale companion: [Decision 11][rationale-d11].

### Decision 12 — Live coverage: products grows a `ModelForm` and a plain `Form` mutation

The products app carries the primary live form surface:
`examples/fakeshop/apps/products/forms.py` declares `ItemModelForm` (`forms.ModelForm`
over `Item`, with a `clean_name` for field-level coverage and the model's
`unique_item_per_category` constraint for the `"__all__"`-sentinel coverage) and the
plain `ContactForm`, and `products/schema.py` exposes them via
[`DjangoMutationField`][glossary-djangomutationfield].
[`test_products_api.py`][test-products-api] (seeded via `seed_data` /
`create_users`) pins the create / update happy paths, the `form.errors` envelope
(field-level and `"__all__"`), write authorization, and the visibility-scoped
`update`. Products is the home because it carries the `Item` constraint and the `036`
`Mutation` wiring.

**The live form surface spans several example apps**, and each earns its place:

- **`products`** — nineteen form mutations: `createItemViaForm`, `updateItemViaForm`,
  `createItemWithFileViaForm`, `updateItemWithFileViaForm`,
  `createDefaultCategoryItemViaForm`, `createStampedItemViaForm`,
  `createItemHoldViaForm`, `submitContact`, `submitPing`, the prefixed-form pairs
  `createItemViaPrefixedForm` / `updateItemViaPrefixedForm`,
  `createItemViaKwargsPrefixedForm` / `updateItemViaKwargsPrefixedForm`,
  `createItemViaCopiedKwargsPrefixedForm` / `updateItemViaCopiedKwargsPrefixedForm` and
  `createItemViaRekeyedPrefixedForm` / `updateItemViaRekeyedPrefixedForm`, and
  `updateItemWithRequiredFileViaPrefixedForm` /
  `updateItemWithRequiredFileViaRekeyedPrefixedForm`, over `ItemModelForm` (with a
  `clean_<field>`), `ItemFileModelForm`, `DefaultCategoryItemModelForm` (the write-time
  `IntegrityError` case), `StampedItemModelForm` (kwarg-requiring, the
  `get_form_kwargs` case), `ItemHoldModelForm` (the explicit-`null` `blank=True,
  null=False` foreign key), `ItemFlagsModelForm` / `PrefixedItemFlagsModelForm` and
  `PrefixedRequiredFileItemModelForm` (a form prefix from the class, from
  `get_form_kwargs`, or from a re-keying `get_form`), `ContactForm` and `PingForm` (the
  `DenyAll` default).
- **`library`** — `CreateShelfViaForm`, `UpdateShelfViaForm`, `UpdateBookViaForm`,
  `UpdateBookAtRepairDeskViaForm`, `UpdatePatronProfileViaForm`,
  `UpdatePatronProfileByGenreNameViaForm`, `CreatePatronProfileViaForm`,
  `CreatePrintingViaForm`, `UpdatePrintingViaForm`, `UpdateEditionViaForm`,
  `UpdateLendingDeskViaForm`, `CreateKioskFaultViaForm`, `CreateInterlibraryLoanViaForm`,
  `UpdateInterlibraryLoanViaForm`, `CreateBranchWithShelf` and `CreateBranchPair` over
  `ShelfRelationsForm` / `BookGenresModelForm` / `BookRepairDeskForm` /
  `PatronProfileGenreForm` / `PatronProfileGenreNameForm` / `PrintingForm` /
  `EditionImprintForm` / `LendingDeskForm` / `KioskFaultForm` / `InterlibraryLoanForm` /
  `BranchWithShelfForm` / `BranchPairForm`, plus the branch-city-picks mutations over
  `BranchCityPicksForm` / `BranchCityPicksSplitForm`, mounted only under the
  `FAKESHOP_TEST_BRANCH_CITY_PICKS` setting. Library carries the cases products cannot:
  the **non-Relay raw-pk** relation decode, the `to_field_name` conversion, the
  request-scoped-`queryset` idiom, the plain-form `perform_mutate` rollback, the
  write-time blank integer choice column (`Shelf.tier`), the narrowed form choice field
  (`UpdateBookAtRepairDeskViaForm` over `BookRepairDeskForm`, whose `circulation_status`
  admits two of the column's three values), and a declared pk-keyed `ModelChoiceField`
  over the `to_field` key `PatronProfile.favorite_genre` (`UpdatePatronProfileViaForm`) beside
  the generated name-keyed one (`UpdatePatronProfileByGenreNameViaForm`).
- **`scalars`** — `CreateMediaSpecimenImageViaForm`, the image-column flavor of the
  `Upload` routing, and the form mutations over `ScalarSpecimen`,
  `NullableScalarSpecimen`, `UniqueScalarSpecimen` and `DatedEntrySpecimen`: the temporal,
  split-widget, posted-text, disabled-field, nullable-column, JSON, uniqueness and
  `unique_for_date` cases.

The `kanban` docs-as-data app also writes through plain `DjangoFormMutation`
subclasses (its board-service mutations), outside this flavor's acceptance matrix.

Rationale companion: [Decision 12][rationale-d12].

### Decision 13 — Finalization seam: reuse the mutation phase-2.5 bind, no `DEFERRED_META_KEYS` change

**`DjangoModelFormMutation` binds through the [`bind_mutations`][mutations-sets]
pass** (it is a [`DjangoMutation`][glossary-djangomutation] subclass, so its metaclass
calls `register_mutation` and the bind resolves its primary
[`DjangoType`][glossary-djangotype] and materializes its `<Name>Payload`). The bind's
input-materialization step is the overridable
`build_input(meta, primary_type)` hook
([Decision 6](#decision-6--base-class-strategy-djangomodelformmutation-rides-the-djangomutation-base-the-plain-form-is-the-model-less-sibling)),
so the form flavor materializes the **form-derived** input under its form-derived name
in the `forms` input namespace, before `strawberry.Schema(...)`, exactly as the `036`
and set-family inputs materialize (the lifecycle discipline is shared; the
*generator* differs). The payload (`build_payload_type`), primary-type resolution, and
the `registry.clear()` co-clear apply as for the model flavor.

**The plain `DjangoFormMutation` is model-less and not a
[`DjangoMutation`][glossary-djangomutation] subclass**, so `bind_mutations` never sees
it. It has its **own** machinery: a `forms/sets.py` declaration registry
(registered through `DjangoFormMutation._register_declaration`, read by `iter_form_mutations`, cleared by `clear_form_mutation_registry`)
and a `bind_form_mutations()` entry point — one call to the shared
`bind_write_declarations` — that materializes each plain form's model-less input +
payload. **`registry.clear()` clears THREE form rows**, and it names none of them:
each owner **announces its own clear** via `register_subsystem_clear(...)` under a
stable owner key, and `registry.clear()` drains `iter_subsystem_clears()`. That keeps
[`registry.py`][registry] free of any per-subsystem import, and makes a reload replace
an owner's callback rather than duplicate it. The three rows are
`clear_form_input_namespace` (owner `forms.input_namespace`, registered
`before_bind=True` — the generated form-input globals ledger; every payload, the plain form's included,
lives in the `mutations.inputs` ledger, which its own row (owner
`mutations.input_namespace`) clears),
`clear_form_mutation_registry` (owner `forms.declarations` — the plain-form
declaration registry above), and `clear_form_shape_build_cache` (owner
`forms.shape_cache`, registered `before_bind=True` — the form-input build cache, the
twin of the model-flavor shape cache, so two mutations over one form-shape dedupe to one
materialized input instead of tripping the materialize collision; the pre-bind reset
empties it before `bind_mutations()` builds the `ModelForm` inputs, so a retry after a
failed finalize never reuses a class the failed pass built). `bind_form_mutations()`
is **wired into [`types/finalizer.py`][types-finalizer]'s phase-2.5 window** alongside
`bind_mutations()` and the set-family binds — no new public finalize entry point; it
hangs off the single [`finalize_django_types()`][glossary-finalize_django_types] call.

**The two ledgers stay separate; the registry *mechanics* are shared.** The
`DjangoMutation` registry and the plain-form registry are two independent ledgers —
different declaration namespaces with different `bind_*` entry points and different
`registry.clear()` rows, so merging the *storage* would be over-DRY. The mechanics
(identity-dedup append, post-`mark_finalized()` reject, `.clear()`, ordered `tuple(...)`
snapshot) are single-sourced in
[`write_mixins.py`][write-mixins]`::DeclarationRegistry`, which both
`mutations/sets.py` and `forms/sets.py` instantiate, each instance over its own private
list.

**No change to [`DEFERRED_META_KEYS`][types-base] / `ALLOWED_META_KEYS`**: a
form-mutation `Meta` is its own validation namespace
([Decision 6](#decision-6--base-class-strategy-djangomodelformmutation-rides-the-djangomutation-base-the-plain-form-is-the-model-less-sibling)),
not a [`DjangoType`][glossary-djangotype] `Meta` key — honoring the
[Cross-subsystem invariants][glossary-cross-subsystem-invariants] rule (promote a
`DjangoType` `Meta` key only when its subsystem applies it end-to-end).

Rationale companion: [Decision 13][rationale-d13].

### Decision 14 — This card owns the `0.0.12` version bump

The form flavor first shipped in the `0.0.12` release. The release is single-sourced
in `__version__` in [`__init__.py`][init]
([`AGENTS.md`][agents] #"The release is single-sourced"); [`pyproject.toml`][pyproject]
derives its packaging metadata from it via `[tool.hatch.version]`.

Rationale companion: [Decision 14][rationale-d14].

## Implementation plan

| Slice | Files | Tests |
| --- | --- | --- |
| 1 — form-field converter + reverse map + the two form-derived inputs | [`forms/converter.py`][forms-converter] (`convert_form_field` fail-loud dispatch + `form_field_kind`, over the four `kind` constants of [`utils/inputs.py`][utils-inputs]), [`forms/inputs.py`][forms-inputs] (`<FormClass>Input` + `<FormClass>PartialInput` from `base_fields`, the per-field [`utils/inputs.py`][utils-inputs]`::InputFieldSpec` reverse-map record, a choice field's narrowed column enum, shape identity, narrowing + create / partial required guards, `get_form_fields()` basis), [`forms/__init__.py`][forms-init] | [`tests/forms/test_converter.py`][test-forms] + [`tests/forms/test_inputs.py`][test-forms] — every form-field class, id mapping, `Upload`, the reverse-map + `kind` flag, custom-field raise, `base_fields` discovery, the create + partial input shapes, shape-identity collision/dedupe, `Meta.fields`/`exclude` fail-loud + empty-set + required guards |
| 2 — the two base classes + `Meta` validation + bind seams | [`forms/sets.py`][forms-sets] (the form bases, their declaration registry via the shared `DeclarationRegistry`), [`mutations/sets.py`][mutations-sets] (the overridable `_validate_meta` / `build_input` / `input_type_name` / `input_module_path` / `resolve_sync` / `resolve_async` seams, model-defaulted), [`mutations/inputs.py`][mutations-inputs] (`build_payload_type` emits the model-less `{ ok errors }` plain-form payload from the same builder + materialize ledger, selected by a `resolve_object_type` returning `None`), [`types/finalizer.py`][types-finalizer] (`bind_form_mutations()` in phase 2.5), the three form clear rows announced via `register_subsystem_clear` and drained by [`registry.py`][registry]'s `iter_subsystem_clears()`, [`__init__.py`][init] (two exports) | [`tests/forms/test_sets.py`][test-forms] + [`tests/mutations/test_sets.py`][test-mutations] + `tests/test_write_mixins.py` — `Meta` matrix incl. `delete`-rejected + `form_class`-accepted, both bind paths, no-primary error, model-flavor seam defaults |
| 3 — form relation decoder + resolver pipeline + field-factory dispatch | [`forms/resolvers.py`][forms-resolvers] (the visibility-on-every-branch form relation decoder, the `kind`-split decode, the partial update's disabling of omitted fields, the entry over `run_write_pipeline_sync`), [`forms/sets.py`][forms-sets] (the `ModelForm` base's `_resolver_module` / `_resolver_entry` naming the form entry and the plain base's own model-less pair, `get_form_kwargs` / `get_form` construction hooks on both bases, `perform_mutate` / `check_permission` on the plain base, the `guard_required` waiver, `_input_field_specs` stashed at bind for the decode reverse map), [`mutations/fields.py`][mutations-fields] (the own-`_mutation_meta` + declaration-ledger target check, `resolve_sync` / `resolve_async` dispatch with the `operation != "form"` `id` gate, `data:` lazy-ref via `input_type_name` / `input_module_path`) | [`tests/forms/test_resolvers.py`][test-forms] + [`tests/mutations/test_fields.py`][test-mutations] — create/update, decode `data=`/`files=` split, relation visibility on Relay **and** raw-pk single+multi (live, in `test_products_api.py`, `test_library_api.py` and `test_form_relation_binding_api.py::test_form_relay_m2m_member_the_target_hook_hides_is_refused`), `to_field_name`, `IntegrityError` envelope, `get_form_kwargs`/`get_form` hooks, partial-update preservation + required-extra rule, envelope + `"__all__"`, plain-form `ok`+`errors`, visibility locate and write-auth (live, in [`test_products_api.py`][test-products-api]), sync+async, G2 plan-shape, model-flavor dispatch |
| 4 — products live form surface | [`products/forms.py`][products-forms], [`products/schema.py`][products-schema], `Item.attachment` | [`test_products_api.py`][test-products-api] — live create/update via `ModelForm`, `categoryId`-through-form, partial-update preservation, `form.errors` envelope, write-auth, a raw multipart `Upload` test, plain-form success + validation + deny-by-default |
| 5 — docs | [`docs/GLOSSARY.md`][glossary], [`docs/README.md`][docs-readme], [`README.md`][readme], [`GOAL.md`][goal], [`TODAY.md`][today], [`docs/TREE.md`][tree] | — |

## Edge cases and constraints

- **Form-only fields (no model column).** A plain `Form` field with no model column
  (a `confirm_email`, a `captcha`) becomes an input field via the form converter and
  is validated by the form; it never reaches a model write. This is exactly why the
  input derives from the form, not the model
  ([Decision 7](#decision-7--form-field--strawberry-input-mapping-the-form-is-the-input-source-of-truth)).
- **`ModelForm` `clean()` / `NON_FIELD_ERRORS`.** A cross-field `clean()` error or a
  model-constraint error (`Item.unique_item_per_category`) surfaces in
  `form.errors[NON_FIELD_ERRORS]`, mapped to the `"__all__"` sentinel `036` defined —
  the same key a model-driven multi-field-constraint `ValidationError` uses, so the
  client contract is identical across flavors.
- **A `get_form` form over another row model.** A `ModelForm` saves the row its
  `instance` holds, so the form `get_form` returns must hold a row of the mutation's model
  or a subclass's (an MTI child, a proxy subclass); a form over another model (a coincident
  pk would otherwise answer success with another row's data), a plain `Form` with no
  instance, an MTI parent's form, and a concrete base's or a sibling proxy's form under a
  proxy-backed mutation are a request-time `ConfigurationError` before `is_valid()`, nothing
  written. A `ModelForm` over another model handed the located row writes the located row's
  table and is admitted. A `save()` that leaves another model's row on `form.instance` is the
  same refusal after the save, its write rolled back with the pipeline transaction
  (`django_strawberry_framework/forms/resolvers.py::_require_backing_row`). The message names
  the instance's class, never the row, whose `__str__` may read a relation an unsaved row
  does not hold.
- **`update` partial-update preservation.** The resolver binds the provided fields to
  `form_class(data=, files=, instance=<row located via get_queryset>)` and disables
  every non-file field of the form's **full declared** field set the input omitted, so
  Django cleans each one's initial, the stored value
  ([Decision 8](#decision-8--resolver-pipeline-instantiate--is_valid--formerrors--save--optimizer-re-fetch--payload)).
  So a `name`-only update preserves the unprovided scalar (`description`), the FK
  (`category`), the M2M (`genres`), and any file field (never disabled; omitted → kept:
  Django's `FileField` cleans to the stored file, and another file field's empty cleaned
  value never replaces it). An initial consumer code sets for an omitted field is
  cleaned and written (an empty one over a column with a `default`, only where the column can
  hold it); a value a hook binds under any key the field reads, its widget's
  part keys included, is the consumer's and the field is not disabled; a consumer field
  whose `clean()` cannot take its Python initial raises. An omitted column keeps
  its stored value even where the form field's own cleaning would rewrite it (a
  stripped `"  padded  "`, a `JSONField` value's text, `""` for a stored `NULL`, a
  lossy `DateField` subclass's midnight, a consumer `ModelChoiceField`'s row for a
  stored `NULL`): the form validates the cleaned value, so its
  refusal still blocks the update, and the instance gets the stored value back before
  the save. A `disabled` field's column keeps its stored value the same way, sent or
  omitted, the microseconds a `DateTimeInput`, `TimeInput` or `SplitDateTimeWidget`
  zeroes in the initial it presents included; an initial consumer code sets is written.
  A value a `get_form` / `get_form_kwargs` hook binds, a `clean_<field>` /
  form `clean()` sets or a model `clean()` sets for the omitted field is the
  consumer's and is written, except a `clean_<field>`, form `clean()` or model
  `clean()` value equal to the form field's own cleaning of the
  stored value, which cannot be told from it and keeps the stored value (a consumer
  `save()` is where such a value is written). A `get_form` hook's rebound instance's
  own value for the omitted column is the one kept; a provided **non-file**
  optional field the consumer wants emptied is sent explicitly (e.g. `""` for a
  `CharField`). A hidden row is not-found before the form runs.
- **File / image form fields: upload, preserve, clear.**
  `forms.FileField` / `forms.ImageField` map to the
  [`Upload`][glossary-upload-scalar] scalar ([`spec-037`][spec-037]) on input, and the
  resolver routes uploaded values into the form's **`files=`** argument (a bound Django
  form reads files from `files=`, never `data=`), so `form_class(data=…, files=…,
  instance=…)` validates them — proven by a raw `django.test.Client` multipart live
  test (Slice 4). The three file actions are **upload** (provide an `Upload`),
  **preserve** (omit it on partial update → kept: Django's `FileField` cleans to the
  bound `ModelForm(instance=…)`'s `initial`, and another file field's empty cleaned
  value never replaces the stored file) and **clear** (an explicit `null` on update).
  Django's `FileField` reads `None` as "no change" and `False` as "clear" (the value
  `ClearableFileInput` returns for its checked clear box), so the update binds an
  explicit `null` through `files=` as `False`
  ([`forms/resolvers.py`][forms-resolvers]`::_file_clears`): an optional `FileField`
  cleans it to `False` and the model field's `save_form_data` stores the empty name,
  whether the column is `null=True` or not. A `CharField` with a `FileInput` would clean
  `False` to the text `"False"`, stored as the file's name, so once `get_form` built the
  form, a bound field other than a `FileField` still holding the `False` is bound `""`
  instead ([`forms/resolvers.py`][forms-resolvers]`::_bound_form_or_field_errors`) and
  cleans it its own way: a field cleaning it to `""` stores the empty name, one cleaning
  it to `None` keeps the stored file, and one refusing it answers its own error. A
  required `FileField` cannot clear
  (`clean(False, initial)` validates it as `None` and returns the stored file), so
  that `null` is the field's own `required` error, the create's answer to it
  (`_required_file_clears`, reading `form.files` under `form.add_prefix(<field>)`), and
  nothing is written. A create has no stored file, so
  its `null` stays `None`.
- **A `ModelForm` whose `Meta.fields` omits an editable column.** The omitted column
  is simply not an input field — the form's contract governs the write surface
  (graphene-django parity), and the model's column default applies on `save()`.
- **A `ChoiceField` over model `choices`.** Resolves to the same generated enum the
  read side uses ([Choice enum generation][glossary-choice-enum-generation]); the
  decode unwraps the enum member to its raw choice value before the form sees it
  (through the shared [`utils/write_values.py`][utils-write-values]`::raw_choice_value`).
  A declared field whose static choices admit fewer of the column's values publishes the
  generated enum of the admitted values ([Decision 7](#decision-7--form-field--strawberry-input-mapping-the-form-is-the-input-source-of-truth));
  one admitting none of the column's non-empty values, or a `MultipleChoiceField` over a
  single-value choice column,
  is a schema-build `ConfigurationError`.
  A partial update validates an omitted narrowed field's stored value against the form's
  choices, as Django's form does: a row holding a value the form does not admit (a
  `checked_out` book through `BookRepairDeskForm`) is refused field-keyed with nothing
  written unless the request sends an admitted value, and the error does not quote it.
- **A `MultipleChoiceField` over a single-value column without choices.** A
  `MultipleChoiceField` (or `TypedMultipleChoiceField`) over `Branch.city`, a `TextField`
  listing no choices, joined in `clean_city`: the input types it `[String!]!` on create and
  `[String!]` on update (the field off-column), and a create's and an update's build each log
  a warning naming the form, the field and the column. An update omitting it disables the
  field, so Django cleans the form's initial (named in the update's warning): kept
  when the form splits the stored value into `self.initial`, refused "Enter a list of
  values." with nothing written otherwise. The package binds nothing for the omitted field
  (`django_strawberry_framework/forms/resolvers.py::_disable_omitted`), so the answer is the
  same under a form prefix and over a `QueryDict` a `get_form` override binds, every other
  field keeping its own value. A widget that splits a
  comma string on such a field (e.g. `django_filters.widgets.CSVWidget`) takes a list, not a
  `String`: the field types as a list like the same field off-column. A `JSONField` column
  keeps `JSON`; an `ArrayField` column keeps its list; a relation column keeps its id.
- **A built-in single-value form field over an `ArrayField`.** A `ChoiceField`,
  `TypedChoiceField`, `CharField`, `IntegerField` or `DecimalField` (any of the converter's
  registered scalar form fields) over an `ArrayField` (e.g. "pick one tag", wrapped into a
  one-element list in `clean_tags`) is typed as the same field off-column, a required scalar
  on create and an optional one on update, never the column's list, and a create's and an
  update's build each log a warning naming the list column. A `ChoiceField` over an
  `ArrayField` whose
  `base_field` lists choices takes the element's read enum, or the generated enum of the
  element values its choices admit. A create and an update naming the field store the list
  `clean_<field>` makes; an omitted one cleans the form's initial (its `__init__` or
  `get_form_kwargs`): kept when it presents one stored element, otherwise the stored list is
  cleaned and the update is refused field-keyed with nothing written (`invalid_choice` for a
  choice field, `invalid` for a number field), except through a field that accepts the
  stored list itself (a `CharField` cleans its text, a `BooleanField` its truthiness), whose
  value is then written. A value the form accepts and leaves un-wrapped (no `clean_<field>`)
  reaches Django's list validation inside `is_valid()` as a scalar and fails there with
  Django's own exception (`JSONDecodeError`, `TypeError`): a top-level error, masked under
  the error policy; text that is itself a JSON array is read as the list, and an empty
  value over a `null=False` column is that column's `null` error. The default `ModelForm` field
  (`SimpleArrayField`), a `SplitArrayField`, a `MultipleChoiceField`, a `JSONField` and their
  subclasses read the list and keep the column's list type, and a bare `forms.Field` or a
  consumer field no registered class covers keeps the column's type, since nothing states
  it reads one value.
- **A built-in single-value form field over a `JSONField` listing no choices.** A `CharField`
  (a `Textarea`, a `strip=False` one, a subclass parsing JSON text in `to_python`, one parsed
  in `clean_<field>`), an `EmailField`, a `ChoiceField`, an `IntegerField` or a `BooleanField`
  over the `null=True` `NullableScalarSpecimen.payload` is typed by the field (`String`, `Int`,
  `Boolean`), optional on create and update; a JSON object, list, number or boolean sent to a
  `String` is the variable coercion error with nothing written, and text sent is cleaned by the
  form (a plain `CharField` stores `'{"a": 1}'` as that JSON string, a parsing one the object).
  An explicit `null` stores `NULL`. An update omitting it cleans the field's initial, the
  stored Python value: a plain `CharField` keeps a stored object, list, string or `NULL` (the
  restore), a form whose `__init__` sets `self.initial[name]` to the stored value's JSON
  text, which its `clean_<field>` parses, or a field whose `clean()` reads the stored value as
  given, reads every stored JSON kind back, a field the form's `__init__` drops keeps the
  column, and a hook-bound text is kept; a field parsing its value as JSON text is handed a
  stored object, list or string as the Python value, whose text is no JSON text: its
  `ValidationError` is the `payload` `invalid` `FieldError`, nothing written, while a stored
  number or `NULL` cleans and is kept.
  A `forms.JSONField`, a `MultipleChoiceField`, a bare `forms.Field` and a column subclass
  converting in `to_python` keep `JSON`. A `JSONField` listing choices is a choice column: the
  `TypedChoiceField` Django builds for it, and a declared `ChoiceField` / `TypedChoiceField`,
  keep the column's choice enum (narrowed by the form's choices as any choice column's is), and
  an update omitting it cleans the stored value from the row.
- **A `forms.JSONField` sent a JSON value.** A `forms.JSONField` reading one key parses a
  string as JSON text, so the value its `JSON` or choice-enum input sends is bound as its
  `prepare_value` of it: a JSON string (`"hi"`, one whose text is JSON, `"null"`, `""`, text
  that is no JSON) is stored as that string, never refused nor read as the value its text
  spells, and `{}` / `[]` are stored, not read as empty; numbers, booleans, objects and lists
  as sent; an explicit `null` stores `NULL`. The default `ModelForm` field, a subclass, a
  prefixed form and a plain `Form` alike; the field's decoder reads the presentation as it
  reads an HTML post. An update omitting it cleans the stored value as given (Django's
  `forms.JSONField` returns a disabled field's initial as is) and keeps every stored kind. A `disabled` field, a field an `__init__` rebuilds as a text field
  and a value a hook changes are left as bound; over a text column listing no choices it is
  typed `String` and the text sent is parsed. A consumer `prepare_value` that does not
  round-trip through its `to_python` fails as Django's own edit form does.
- **A form field whose widget reads several keys.** A `SplitArrayField` over an
  `ArrayField` (required or optional, `remove_trailing_nulls` either way, text or integer
  elements, a nullable-element column, a column default, a prefixed form) writes exactly
  the list sent, created or updated (Django's own `required` rule stands: a required one sent a list with no truthy element, `[0]` included, answers "This field is required."): the list is bound one element per
  `<field>_<index>` key, padded to `size` with `None`, so `[]` is a value (the column
  default fills only a create omitting the field) and an update omitting it keeps the
  stored list. A list longer than `size`, sent or the stored list of an omitted field, is
  the field's `max_length` error, with `ArrayMaxLengthValidator`'s message for a list sent
  and "Enter a valid value." for a stored one, nothing written; a shorter one keeps Django's own semantics (`remove_trailing_nulls` drops the
  padding, otherwise each padded `None` is cleaned by the base field). A
  `SplitDateTimeField` over a `DateTimeField` and a consumer `MultiValueField` over a
  `MultiWidget` write the value sent, split by the widget's `decompress` into its
  `<field>_0` / `<field>_1` keys, and keep the stored value when omitted. A
  `get_form_kwargs` / `get_form` hook or a form `__init__` that rebinds the values as
  their text (a `QueryDict` of each value's `str()`, as a browser posts it) hands
  `decompress` text it cannot split: the `AttributeError` it raises propagates before
  `is_valid()`, masked on the wire, nothing written (created or updated); a hook keeps
  the package's
  values (a `QueryDict` built with `setlist`) or binds the parts under the widget's keys,
  and a one-key `DateTimeField` parses the text. A datetime whose wall clock in the
  current time zone leaves years 1..9999, which `SplitDateTimeWidget.decompress` cannot
  convert (`0001-01-01T00:30:00+00:00` under `America/New_York`, which the database
  stores), is that field's `invalid` error "Enter a value the current time zone can
  represent.", nothing written, sent or stored for an update omitting the field. An explicit
  `null` is bound whole beside its parts, so the explicit-`null` check answers it as for
  any field: the column's `null` error on a `null=False` column, `NULL` stored on a
  `null=True` one, while an update omitting the field keeps the stored `NULL`. A
  field whose widget reads one key binds under that key alone. A list a
  `get_form_kwargs` hook binds as a `QueryDict` value list, or under its own prefixed copy
  of the data, is read whole and split the same way; a `disabled` field is bound whole,
  so an omitted update keeps a stored list longer than `size`.
- **A declared field of another kind than its column.** A `ModelChoiceField` over a text
  column would store the `str()` of any row its queryset holds, one the target's
  visibility query hides included, and a file field over a text column reads `files`, so
  it never receives the text the input carries;
  every such pairing, other than a scalar field over a relation column, is a schema-build
  [`ConfigurationError`][glossary-configurationerror], a narrowed-out field included on an
  update ([Decision 7](#decision-7--form-field--strawberry-input-mapping-the-form-is-the-input-source-of-truth)).
  A built-in temporal field over a temporal column whose value it cannot read is refused
  the same way: a `DateField` over a `TimeField` column is handed a `time` it cannot parse.
  A field is a file field by its class (`FileField` / `ImageField`) or by its widget's real
  type (a `forms.FileInput`, `ClearableFileInput` included, read without running consumer
  widget code): a custom field rendered with `ClearableFileInput` agrees with a file
  column, and with no column it takes an `Upload`, since its form reads it from `files`,
  which a `String` input never reaches. `needs_multipart_form` is not read: it only asks
  for a multipart form, and a text widget setting it still reads `data` and stays a
  `String`. A custom widget that reads `files` without subclassing `forms.FileInput` reads
  as a scalar field; subclass `forms.FileInput` for it.
- **Relation visibility is not delegated to the form's queryset.** A
  `ModelChoiceField`'s default queryset is `Category.objects.all()` (not
  request-scoped), so the decode type- and visibility-checks the id through the
  related primary `DjangoType.get_queryset` **before** the form sees it; a hidden /
  unseeable target is a field-keyed `FieldError`, identical to the model-mutation
  path. The form's own queryset remains a secondary guard
  ([Decision 7](#decision-7--form-field--strawberry-input-mapping-the-form-is-the-input-source-of-truth)).
- **A `ModelForm` placed on the plain `DjangoFormMutation` base.** Rejected at
  class creation with a [`ConfigurationError`][glossary-configurationerror] naming
  `DjangoModelFormMutation`. `forms.ModelForm` is **not** a `forms.Form` subclass (a
  sibling under `forms.BaseForm`), so the plain base checks
  `issubclass(form_class, forms.ModelForm)` **first** to emit the targeted message —
  the `forms.Form` gate that follows would refuse it too, but with a generic message, and a
  `ModelForm` let through both would silently write with no object slot / no
  `DjangoModelPermission` default / no optimizer re-fetch
  ([Decision 6](#decision-6--base-class-strategy-djangomodelformmutation-rides-the-djangomutation-base-the-plain-form-is-the-model-less-sibling)).
- **A required extra (non-model) `ModelForm` field on `update`.** It has no
  stored value, so it keeps its `field.required` in the partial
  input (the caller must supply it); an optional extra field may be omitted
  ([Decision 8](#decision-8--resolver-pipeline-instantiate--is_valid--formerrors--save--optimizer-re-fetch--payload)).
- **A relation field with `to_field_name`.** A `ModelChoiceField` /
  `ModelMultipleChoiceField` whose `to_field_name` (or backing `ForeignKey(to_field=…)`)
  looks the object up by a non-pk field: after the visibility query resolves the
  object, the decoder feeds the form `obj.serializable_value(field.to_field_name)`
  (else `obj.pk`), so a valid GraphQL id does not fail form validation
  ([Decision 7](#decision-7--form-field--strawberry-input-mapping-the-form-is-the-input-source-of-truth)).
  A `to_field_name` that is not `pk` or a concrete field of the target unique on its own
  (a lookup path, an annotation, a property, a column two rows may share) is a
  schema-build `ConfigurationError`, on an update even on a field the input leaves out; a
  create never binds such a field and builds. A bound form whose `__init__` or `get_form`
  rebuilt a relation field over another model (a subclass of the target agrees) or another
  key column is a request-time `ConfigurationError` before `is_valid()`, nothing written,
  on a provided relation and on one an update cleans from the stored key alike. A row whose stored `to_field` key is `NULL` is the relation error,
  whatever the field is keyed by, including a field keyed by the stored column itself;
  a key `""` stays the field's `invalid_choice` error (below). An `update` that omits the field cleans the located row's related object's key the same
  way whenever the form's key is not the column the relation stores, including a
  `to_field_name`-less field over a `ForeignKey(to_field=…)`
  ([Decision 8](#decision-8--resolver-pipeline-instantiate--is_valid--formerrors--save--optimizer-re-fetch--payload)).
  An omitted field whose stored key names no row is that field's `invalid_choice` error
  with nothing written, never a lookup by the stored key or a clear. So is a single
  relation, omitted or provided, whose form-key value the field cleans to empty (a
  `to_field_name` or text key holding `""`), whether or not a row carries it; an M2M
  member keyed `""` is looked up like any member and linked. An M2M list element is never
  a clear: a raw-pk element `""` is decoded through the related type's visibility like
  any id, so a hidden or missing row it names is the relation error, never bound.
- **A form whose `__init__` requires constructor kwargs.** Schema-time discovery
  reads `form_class.base_fields` (no instantiation), and runtime construction goes
  through `get_form_kwargs(info, *, data, files, instance=None)` — the consumer
  overrides it to inject `user` / `request` / tenant, or to pass the request-scoped
  queryset a form narrows a `ModelChoiceField` with in its own `__init__` — the hook
  returns constructor kwargs, so the form applies it — without changing the generated
  input shape
  ([Decision 8](#decision-8--resolver-pipeline-instantiate--is_valid--formerrors--save--optimizer-re-fetch--payload)).
- **A narrowing that drops a required form field.** Two guards keyed on one waiver
  ([Decision 7](#decision-7--form-field--strawberry-input-mapping-the-form-is-the-input-source-of-truth)): a **create**
  narrowing that drops any required form field is rejected at bind with a
  [`ConfigurationError`][glossary-configurationerror] naming the missing field(s) — a
  bound form cannot succeed without it and `initial` is no substitute; an **update**
  narrowing that drops a required **column-less** field is rejected at bind for the
  same reason, since only a model-backed field has a stored value to clean. Both are
  waived when `get_form_kwargs` / `get_form` is overridden to supply the values.
- **Write-time `IntegrityError`.** A valid `ModelForm` save (or the plain-form
  `perform_mutate` save) that loses a concurrent-uniqueness race or hits a residual DB
  constraint returns the null-object + `FieldError` envelope via the `036`
  `save_or_field_errors` mapper (`forced_save_or_field_errors` on a `ModelForm`
  update) — never a top-level `GraphQLError`
  ([Decision 8](#decision-8--resolver-pipeline-instantiate--is_valid--formerrors--save--optimizer-re-fetch--payload)).
  On a `ModelForm` update, and a create over a client-assigned key, the form's `save()`
  is called with `commit=False` and the package saves the row it returned and calls
  `save_m2m()`, as Django's admin does, so work an override does only when committing
  does not run there. On the create the model's `save()` receives `force_insert`, and a
  row committed under that key after `is_valid()` is this envelope, never overwritten.
- **Write-time disappearing row.** On a `ModelForm` update the model's `save()`
  receives `force_update` (plus `update_fields` naming every loaded column when the row
  spans multi-table parents), so a located row a concurrent transaction deleted after
  the locate (reachable under `Meta.select_for_update = False` or on a backend without
  `FOR UPDATE`) matches no row on some table and returns the null-object + `conflict`
  `FieldError` envelope on `id` with the transaction rolled back, never a re-inserted
  row reported as updated.
- **Validation-time disappearing row.** A located row removed before the bound form
  validated (deleted, or cascaded away with a row it references) fails the form on data
  rebuilt from a row that no longer exists: an omitted M2M re-read from the database as
  empty (`required`), an omitted relation whose stored key's target vanished with the row
  (`invalid_choice`), a named relation that vanished with it. That failure is the same
  `conflict` envelope on `id`, never `form.errors`: on a step failure over a located row
  the shared skeleton (`django_strawberry_framework/mutations/resolvers.py::run_write_pipeline_sync`)
  probes it (`django_strawberry_framework/utils/write_transaction.py::located_row_vanished`)
  and answers `conflict` when it is gone. A row still present keeps `form.errors`: a
  partial update after the only kept genre was deleted is `genres` `required`, true about
  the row.
- **Write-time unstorable `null=False` column.** A `ModelForm` over a
  `blank=True, null=False` column, or a `blank=False, null=False` column whose form field
  the consumer form declares `required=False`, cleans an explicit `null` (or an omission
  with no column default) to `None` (a foreign key, a plain integer, ...) or, on a choice
  column of any non-text type (e.g. integer, decimal, date) or through an optional
  single-value form field over a non-text column or an `ArrayField`, to `""`, which only
  `save()` or the database (`NOT NULL`, PostgreSQL's malformed array literal) refuses; the
  failure returns the null-object envelope keyed by that column with code `null`,
  nothing written. A consumer `save()` that fills the value in writes, and a column whose
  own preparation sends a value for `None` (django-extensions' `JSONField` sends `"null"`)
  is never named; any other
  `ValueError` or `DataError` out of `save()` propagates and any other `IntegrityError` is the
  `"__all__"` envelope, among them another column's own preparation refusal raised inside
  the save whatever empty value the row holds (an `AutoField` key's `ValueError`
  propagates, a `DecimalField`'s or `BooleanField`'s `ValidationError` maps as raised;
  when the save's own exception is one empty column's refusal, every empty column of the
  row is named; a column whose own refusal message differs from one call to the next is
  not recognized as the save's, and neither is a column's own preparation raising an
  `IntegrityError` told from the database's, which names a `None` column beside it), a refused save whose `update_fields` leaves the `None`
  column out, and a failure another write raises after consumer code swallowed a refused
  save of the instance (another model's `ValueError` then propagates as raised); an
  exception consumer code raises over the instance's own refusal (`from` it, or without
  `from` / `from None` in the handler, a `ValidationError` included, or a database error
  from a helper or a class `__exit__`) keeps that column's `null` error, while a non-database exception a helper
  raises over it without `from`, a fallback write refused through a helper, a delete
  the collector refuses (`ProtectedError`, `RestrictedError`) and a failure the
  instance's own `pre_save` / `post_save` receiver raises, whatever order it was
  connected in (a startup `post_save` receiver's `IntegrityError` is the envelope, its
  `DataError` / `ValueError` propagates, its `ValidationError` maps as raised), do not,
  and a chain that loops back on itself is read up to the first exception it repeats,
  answering as the exceptions read before that repeat answer
  ([Decision 8](#decision-8--resolver-pipeline-instantiate--is_valid--formerrors--save--optimizer-re-fetch--payload)
  step 5).
- **Explicit `null` coerced to a storable value on a `null=False` column.** A
  `BooleanField`'s `CheckboxInput` reads an explicit `null` as `False`, and a
  `blank=True` text or text-choice column's form field, or a consumer `CharField` over a
  `JSONField` column, cleans it to `""`; each is a value the column stores, so the save
  would succeed. The valid form's instance is
  checked before the save, and such a column returns the null-object envelope keyed by
  it with code `null` and the column's `error_messages["null"]`, nothing written, on
  create and update alike, as the model and serializer flavors answer the same input.
  Only the form field's own cleaning of the `null` is refused: a value a `clean_<field>`
  / `clean()` supplies, a `get_form` / `get_form_kwargs` override binding a value in
  place of the `null`, a `disabled` field (its stored value kept, Decision 8 step 4), and
  a declared field `Meta.fields` / `Meta.exclude` keeps out of `construct_instance` all
  write as the form resolves them,
  except a value equal to the form field's own cleaning, which cannot be told from it. A
  `null=True` column (next), an M2M, a file and a form-required field are never refused
  ([Decision 8](#decision-8--resolver-pipeline-instantiate--is_valid--formerrors--save--optimizer-re-fetch--payload)
  step 5).
- **Explicit `null` coerced to a value on a `null=True` column.** The same
  cleaning on a `null=True` non-text column (`empty_strings_allowed` false: a checkbox
  `BooleanField`'s `False`, a consumer `CharField`'s `""` over a `JSONField`,
  `SimpleArrayField`'s `[]`, `SplitArrayField`'s `[]` or, keeping trailing nulls, `size`
  `None` elements, an `HStoreField` form field's `{}`, and a consumer `CharField`'s,
  `ChoiceField`'s or `TypedChoiceField`'s `""` over a numeric, temporal or UUID column,
  which that column cannot store, and a consumer `ModelChoiceField`'s row over a foreign
  key), or on a text column any cleaning
  but `""` (a `CharField(empty_value="n/a")`), of an explicit `null` stores `NULL`, on
  create and update alike, as the model and serializer flavors store it on a
  `blank=True` column and Django's own form field cleans to there, never the column's
  `null` error: the value the form field had for the `None` is replaced on the
  instance before the save. The uniqueness and constraint checks that run before it read a
  `""` the column cannot store as that `NULL`, so a rule a `NULL` breaks refuses it with its
  own message. A column with a `default` stores the `NULL` too, under a `SelectDateWidget`
  included; a `disabled` field reads nothing sent. An update omitting the
  field keeps its stored value, `NULL`
  or another (`update` partial-update preservation, above), a text column's stored
  `NULL` included, and an explicit `[]` is a value (`SplitArrayField` keeping trailing
  nulls cleans it to `size` `None` elements, Django's own answer). A value the consumer
  form resolves instead (above) is written; one a `clean_<field>` or `clean()` returns
  equal to the form field's own cleaning cannot be told from it and stores `NULL`, so a
  consumer `save()`, which runs after and may still write another value, is where such a
  value is written; a model `clean()`'s value the instance holds in place of that
  cleaning is written. A create omitting the field over a column with no `default`, with
  nothing bound under any key the field's widget reads, is read the same way (a
  checkbox's `False`, an `ArrayField`'s `[]`, a consumer `CharField`'s `""` stores
  `NULL`); a value a `get_form_kwargs` hook binds under a multi-key widget's own part
  keys (a `SplitDateTimeWidget`'s `_0` / `_1`, a `SelectDateWidget`'s `_year` / `_month`
  / `_day`) is written, while a column with a `default` keeps Django's
  handling (`construct_instance` skips it, a checkbox excepted, which writes its
  `False`); a `db_default` alone is no `default`, so the column stores `NULL`, as under
  Django's own form field. A `null=True` text column (`empty_strings_allowed`) keeps a
  `""` its form field cleans `None` or the absent key to, Django's empty value for it. A
  `""` consumer code sets on a non-text `null=True` column (a `clean_<field>`, a
  `get_form_kwargs` binding) is refused
  by the save, and answers the column's own `to_python("")` refusal, code `invalid` and
  Django's message, keyed by the column, nothing written; where `to_python` raises no
  `ValidationError` the save's own exception propagates
  ([Decision 8](#decision-8--resolver-pipeline-instantiate--is_valid--formerrors--save--optimizer-re-fetch--payload)
  step 5).
- **A prefixed form.** A form whose prefix comes from its class, a `get_form_kwargs`
  `prefix=`, or a `get_form` passing the package's mapping or a copy of it with a prefix
  reads every value the client sent: each bound `data` / `files` mapping holding bare
  field names and none of the keys the form reads them under is re-keyed under
  `form.add_prefix` (and, in `data`, under a multi-key widget's own keys), and one already
  holding such a key, keyed by a `get_form` override, is left as bound. The explicit-`null` and required-file checks read the bound value under
  the same key, so a prefixed form answers every input as the unprefixed one does
  ([Decision 8](#decision-8--resolver-pipeline-instantiate--is_valid--formerrors--save--optimizer-re-fetch--payload)
  step 4).
- **Write-time consumer `ValidationError`.** A `ValidationError` raised by consumer
  save-time code (a `ModelForm.save()` / `Model.save()` override, a model signal
  receiver, a plain-form `perform_mutate`) after `is_valid()` passed returns the
  null-object / `{ ok: false }` envelope keyed to the GraphQL input names (a bare
  message or a `NON_FIELD_ERRORS` key to `"__all__"`, a key no input exposes kept as
  raised), with whatever the save wrote rolled back
  ([Decision 8](#decision-8--resolver-pipeline-instantiate--is_valid--formerrors--save--optimizer-re-fetch--payload)
  step 5).
- **Two distinct generated form inputs colliding on one GraphQL name.** Two
  **different** form classes with the same `__name__` both emit `<__name__>Input` and
  **always** raise a finalize-time [`ConfigurationError`][glossary-configurationerror]
  (distinct `form_class` identities never dedupe — the reused
  `materialize_generated_input_class` ledger raise); only repeats of the **same**
  `(form_class, operation kind, effective set, basis content)` dedupe to one
  materialized class (its fields in basis order, whichever declaration binds first), and
  two different narrowings of one form get distinct shape-derived names
  ([Decision 7](#decision-7--form-field--strawberry-input-mapping-the-form-is-the-input-source-of-truth)).
- **Plain-form write authorization.** With no model, the
  [`DjangoModelPermission`][glossary-djangomodelpermission] default cannot apply, so an
  unset `Meta.permission_classes` resolves to `(DenyAll,)` — deny by default, with a
  public write the explicit `Meta.permission_classes = []` opt-in. An entry that is a
  [`DjangoModelPermission`][glossary-djangomodelpermission] that does not override
  `has_permission` is **rejected** at class creation, since that hook resolves its
  codename from a model a model-less mutation never supplies ([Decision 11](#decision-11--write-authorization-reuse-the-036-seam-djangomodelpermission-for-the-modelform-explicit-classes-for-the-plain-form)).
- **A value the database cannot store.** A valid `ModelForm` can hold a datetime or time
  the adapter or the server refuses, a duration past 64 bits of microseconds on SQLite or
  MySQL, and on PostgreSQL a decimal past `numeric`'s format that `is_valid()` passes (any
  finite spelling in a `DecimalField` with no `max_digits`, a zero with a huge exponent in
  a bounded one); the save would raise an error no save mapper owns. The form flavor
  answers the field's `invalid` error `"Enter a value the database can represent."` before
  the save instead, with nothing written
  ([Decision 8](#decision-8--resolver-pipeline-instantiate--is_valid--formerrors--save--optimizer-re-fetch--payload)).
  On SQLite, which stores a decimal as an integer or its nearest double, a decimal stored
  as an infinity or rounded past a bounded column's digits would raise `InvalidOperation`
  at the optimizer re-fetch, and is the same error. Inside `is_valid()` Django's model
  validation would convert such a value (a `clean_<field>`, form `clean()` or model
  `clean()` answering an aware datetime for a `DateField` whose date in the default time
  zone leaves years 1..9999 makes `DateField.to_python` raise `OverflowError`) or bind it
  in a uniqueness or constraint query (`unique=True`, `unique_together`, a
  `UniqueConstraint`, a conditional one reading PostgreSQL's `DataError` as a violation);
  the column is the same `invalid` error first, beside the form's other errors. A form
  `clean()` raising its own `OverflowError`, or a plain form's, propagates.
- **A date check whose year the current time zone cannot bound.** A `unique_for_date` /
  `unique_for_year` check bounds its `__year` lookup in the current time zone, which SQLite,
  MySQL and Oracle project onto the connection's: a storable datetime in year 9999 west of
  UTC, or year 1 east of it, overflows building the query inside `is_valid()`. That refusal
  alone is the date field's `invalid` error (the validated field's on an update omitting the
  date field), once per field, with nothing written; a `unique_for_month` check binds no
  year bound
  ([Decision 8](#decision-8--resolver-pipeline-instantiate--is_valid--formerrors--save--optimizer-re-fetch--payload)).
- **Duration text past `timedelta`'s range.** Django's `forms.DurationField` answers it with
  its own `overflow` error ("The number of days must be between -999999999 and
  999999999."), which the form flavor keeps; the model flavor answers the same.
- **No `DjangoType` `Meta` key added.** [`DEFERRED_META_KEYS`][types-base] /
  `ALLOWED_META_KEYS` carry no form key
  ([Decision 13](#decision-13--finalization-seam-reuse-the-mutation-phase-25-bind-no-deferred_meta_keys-change)).
- **An id matched only through the key column's collation.** Under a case-insensitive
  collation an `update` `id`, or a relation id (single or each many-to-many member; by
  pk, `to_field` or a `relay.NodeID` column; Relay or raw), equal to the stored key only
  through the collation names no row: the not-found `FieldError` on `id` or the
  relation's field-keyed `FieldError`, the answer an id no row holds gets, nothing
  written ([Decision 8](#decision-8--resolver-pipeline-instantiate--is_valid--formerrors--save--optimizer-re-fetch--payload)).

## Test plan

Test placement follows the [`AGENTS.md`][agents] mirror rule; the live surface owns
behavior reachable through `/graphql/`, package tests own internals.

- **Live, over `/graphql/`** (Slice 4, [`test_products_api.py`][test-products-api],
  seeded via `seed_data` / `create_users`): `createItemViaForm` / `updateItemViaForm`
  happy paths; the `form.errors` envelope (a `clean_<field>` error keyed to the form
  field's input name, an explicit `null` `categoryId` the form's own `required` error
  on `categoryId`, the `unique_item_per_category` `clean()` error keyed to `"__all__"`);
  **`categoryId` validates and writes through the `ModelForm`'s `category` field**
  (not via model `setattr` — proving the reverse map); **partial-update
  preservation** — a `name`-only `updateItemViaForm` preserves `description` and
  `category` (FK), and `unique_item_per_category` still fires when only `name` changes
  to a value already taken under the unchanged `category` (the partial-update
  contract); a non-colliding partial update whose omitted `category` reads no category (the
  one real `products_category` SELECT is the bound form's choice lookup); write
  authorization (anonymous denied, a
  caller missing the model perm denied, a permitted caller succeeds); the
  visibility-scoped `update` (a caller who cannot see a private `Item` gets
  not-found); **relation visibility** — a permitted writer submitting a **hidden**
  `Category` `GlobalID` as `categoryId` gets the same field-keyed `FieldError` the
  model-driven mutation returns (the `036` relation-visibility invariant, proving the form's
  default `Category.objects.all()` queryset is not the only guard); **a raw
  `django.test.Client` multipart upload** to a form-backed `Upload` field, proving the
  `data=` / `files=` split validates and writes the file (the file-routing
  contract); **an update's explicit `null` file** through an optional `CharField` with a
  `FileInput` or `ClearableFileInput` stores the empty name, never the text `"False"`,
  over a column whose validators would refuse that text too, and beside a temporary
  upload in the `QueryDict` a `get_form_kwargs` binds as `files`, and a `clean_<field>`'s
  value is written
  (`examples/fakeshop/test_query/test_uploads_api.py::test_form_update_clearing_an_upload_stores_the_empty_name_over_http`
  and `examples/fakeshop/test_query/test_uploads_api.py::test_form_update_clearing_an_upload_beside_a_temporary_upload_over_http`);
  **a `get_form_kwargs` override injecting `user`** drives a form whose
  `__init__` requires it (the construction-hook migration case); the plain `Form`
  mutation's **success** (`ok: true`, empty `errors`) **and** validation-failure
  (`ok: false`, field-keyed `errors`) shapes, and the deny-by-default plain form
  (`submitPing`, top-level denial). **Narrowed choice field** — `updateBookAtRepairDeskViaForm`
  publishes only the two `circulationStatus` members `BookRepairDeskForm` admits, `repair`
  writes, and `checked_out` is an enum-coercion error with no write; an input omitting
  `circulationStatus` on a stored `checked_out` book is the form's field-keyed
  `invalid_choice` error, the stored value unquoted, with no `UPDATE`, and on a stored `available` book it saves. **Omitted
  relation over a `to_field` key** — an `updatePatronProfileViaForm` that omits
  `favoriteGenreId` keeps the stored genre name, including when that name is another
  genre's id; an unset genre stays unset, a genre replaces it and `null` clears it. A
  stored name no genre carries (the genre row deleted under disabled constraint checks)
  is the `favoriteGenreId`-keyed `invalid_choice` error with nothing written, including
  when that name is another genre's id, while a supplied genre or `null` still writes;
  over the pk-keyed `updateItemViaForm` a dangling `category` is the form's own
  `categoryId`-keyed `invalid_choice` error. **A relation keyed `""`** — over the
  name-keyed `updatePatronProfileByGenreNameViaForm`, an omitted stored name `""` (no
  genre carrying it, or a genre named `""`) and a supplied genre named `""` are each the
  `favoriteGenreId`-keyed `invalid_choice` error with nothing written, never a clear,
  the stored name refused without reading the genre table, while an omitted genre keeps
  its name, an unset genre stays unset, and a supplied genre or `null` over a stored
  `""` still writes; over `updateShelfViaForm` / `createShelfViaForm`, whose `branch`
  resolves by name over the pk-stored column, an omitted or supplied branch named `""`
  is the `branchId`-keyed `invalid_choice` error; over `updatePrintingViaForm` a stored
  edition ISBN `""` is the `editionId`-keyed `invalid_choice` error decided without
  reading the edition by its key, while a `boundWith` member keyed `""` stays linked,
  omitted or supplied, and a `boundWith` element `""` naming no edition is the
  `boundWith`-keyed relation error with nothing written. **A `to_field` key that may be
  `NULL`** — `createInterlibraryLoanViaForm` / `updateInterlibraryLoanViaForm`, whose
  declared `lender` resolves a branch by id while `InterlibraryLoan.lender` stores
  `Branch.isil`, link a branch with an ISIL and store it, and answer a branch with no ISIL
  like a hidden or missing one: the `lenderId` relation error with nothing written and the
  prior ISIL kept; `null` clears
  (`test_library_api.py::test_loan_lender_that_names_no_linkable_branch_is_the_relation_error`).
  **A list over a single-value column** — under the default-off
  `FAKESHOP_TEST_BRANCH_CITY_PICKS` flag, `createBranchCityPicksViaForm` /
  `updateBranchCityPicksViaForm` / `updateBranchCityPicksSplitViaForm` write `Branch.city`
  through a `MultipleChoiceField` joined in `clean_city`: the inputs type `city` as a list,
  a create stores the joined picks, a provided list replaces them, and an omitted `city`
  keeps them through the form splitting the stored text into its initial (cleaned alike under
  an immutable `QueryDict` hook and the form prefix `p`:
  `updateBranchCityPicksQueryDictViaForm` / `updateBranchCityPicksPrefixedViaForm`) and is refused
  "Enter a list of values." with nothing written through the one that does not, at the
  statements a provided `city` runs
  (`test_library_api.py::test_branch_city_picks_update_cleans_an_omitted_city_from_the_form_initial_over_http`).
  **A prefixed form** — over a class-level prefix (`createItemViaPrefixedForm` /
  `updateItemViaPrefixedForm`), a `get_form_kwargs` `prefix=` over the package's data
  (`...KwargsPrefixedForm`) or `dict(data)` copies (`...CopiedKwargsPrefixedForm`) and
  a re-keying `get_form` (`...RekeyedPrefixedForm`), a create stores every value sent, a
  one-field update writes it and keeps the rest, and an explicit `description: null` /
  `isPrivate: null` on create and update is the column-keyed `null` error with nothing
  written; an explicit `attachment: null` on the required file of
  `updateItemWithRequiredFileViaPrefixedForm` / `...RekeyedPrefixedForm` is its `required`
  error with the file kept, and an update omitting it renames the row and keeps the file
  (`test_products_api.py::test_create_item_via_prefixed_form_explicit_null_is_a_field_error`).
  **Write-time `IntegrityError`** — a valid
  `ModelForm.save()` that hits a constraint the form's validation excluded
  (`createDefaultCategoryItemViaForm`) surfaces the **`FieldError` envelope**, not a
  top-level GraphQL error. The category that mutation's `get_form_kwargs` injects is the
  lowest-pk one `CategoryType.get_queryset` shows the caller, and with none visible the
  create is that same envelope with nothing written.
  **Client-assigned key create** — `createPatronProfileViaForm`
  over `PatronProfileGenreForm` creates a free patron's profile with no `UPDATE` of the
  table, a taken patron is the `unique` error on `patronId`, and a profile a competing
  writer saves after `is_valid()` (a `pre_save` receiver inserting it) is the `"__all__"`
  `constraint` envelope with nothing written
  (`examples/fakeshop/test_query/test_library_api.py::test_create_patron_profile_inserts_a_free_patrons_profile_over_http`,
  `examples/fakeshop/test_query/test_library_api.py::test_create_patron_profile_refuses_a_taken_or_missing_patron_over_http`,
  `examples/fakeshop/test_query/test_library_api.py::test_create_patron_profile_refuses_a_raced_patron_as_a_constraint_over_http`,
  their `form` and `form-taken` rows).
  **Write-time disappearing row** — an `updateBookViaForm` over a full input naming
  `genres` and an `updatePatronProfileViaForm` over the client-assigned `patron` key whose
  located row is deleted after authorization return the `conflict` envelope on `id` with
  no `INSERT` and the stored state rolled back
  (`examples/fakeshop/test_query/test_library_api.py::test_form_update_of_a_row_deleted_after_authorization_is_conflict_over_http`),
  as do `updateItemViaForm` and the multi-table `updateLendingDeskViaForm`, deleted whole
  or only from the desk's own table, whose no-race update names `update_fields`
  (`test_products_api.py`, `test_library_inheritance_api.py`). **Validation-time
  disappearing row** — `updateItemViaForm` / `updateItemWithFileViaForm`
  (`test_products_api.py::test_item_update_whose_category_delete_cascaded_to_the_row_is_conflict_over_http`),
  `updateBookViaForm`, `updatePrintingViaForm`, `updatePatronProfileViaForm` and
  `updateShelfViaForm`
  (`test_library_api.py::test_update_whose_row_vanished_before_validation_failed_is_conflict_over_http`)
  whose located row vanished before the form validated return `conflict` with the probe as
  the last read, rolled back; the row-present control keeps `genres` `required`
  (`test_library_api.py::test_form_partial_update_after_a_kept_genre_was_deleted_keeps_required_over_http`).
  **Write-time consumer `ValidationError`** — `Item.save()`
  refusing `SAVE_REJECTED_ITEM_NAME` on `createItemViaForm` / `updateItemViaForm`
  returns the `name`-keyed envelope with nothing written (the create also over the
  async view), and the kanban `setCardStatus` illegal transition (a `pre_save`
  receiver under `perform_mutate`) returns `{ ok: false }` with one `"__all__"`
  error. **Write-time unstorable `blank=True, null=False` column** — an explicit
  `tier: null` on `createShelfViaForm` (`Shelf.tier` is a `blank=True` integer choice
  column with a default) returns the `tier` / `null` envelope with no row written, while
  a member writes and an omission keeps the default; an omitted or explicit `null`
  `itemId` on `createItemHoldViaForm` (`ItemHold.item` is a `blank=True, null=False`
  foreign key with no default) returns the `itemId` / `null` envelope `createItemHold`
  returns, with no row written (the omission also over the async view).
  **Explicit `null` coerced to a storable value** — `description: null` on
  `createItemViaForm` / `updateItemViaForm` (`Item.description` is a `blank=True,
  null=False` text column) returns the `description` / `null` envelope `createItem` /
  `updateItem` return, with no row written and the stored description unchanged.
  **A decimal the database cannot hold** — on PostgreSQL the auto-built `ModelForm` and
  one declaring `forms.DecimalField(max_digits=None)` answer a decimal past `numeric`'s
  format in a column with no `max_digits`, non-null and nullable, with the field's
  `invalid` error and nothing written, on create and update
  (`examples/fakeshop/test_query/test_decimal_writes_api.py::test_digitless_decimal_past_postgresql_numeric_is_the_field_error`),
  as the declared field answers one a bounded column cannot hold on either database
  (`examples/fakeshop/test_query/test_decimal_writes_api.py::test_bounded_decimal_a_digitless_field_passes_is_the_field_error`);
  a decimal the database holds is written
  (`examples/fakeshop/test_query/test_decimal_writes_api.py::test_digitless_decimal_the_database_holds_is_written`).
- **Package-internal** ([`tests/forms/`][test-forms]):
  - `test_converter.py` — each supported scalar form-field class → annotation +
    required-ness; the relation `kind` of a `ModelChoiceField` /
    `ModelMultipleChoiceField` and the `file` kind of a `forms.FileField` and of a field
    rendered with a `forms.FileInput`. `tests/forms/test_inputs.py` pins what the input
    build makes of them: the id mapping (Relay-`GlobalID` vs raw pk), the
    [`Upload`][glossary-upload-scalar] annotation,
    **the [`utils/inputs.py`][utils-inputs]`::InputFieldSpec` reverse-map record**
    (`category_id` / `categoryId` → `category` / `relation_single`; a `file`-kind flag for an
    `Upload` field) and field discovery from **`form_class.base_fields`** (a form whose
    `__init__` requires kwargs still yields its fields). `test_converter.py` also pins
    **the fail-loud dispatch:
    a bare `forms.Field` → `str`, a known subclass (`EmailField`) maps, but a
    custom `class CustomField(forms.Field)` raises [`ConfigurationError`][glossary-configurationerror]**
    (the catch-all-shadowing regression test); `form_field_kind` classifies by class and
    widget's real type and never raises, a field the converter refuses included, and a
    text widget asking for a multipart form is no file widget.
  - `test_inputs.py` — `ModelChoiceField` / `ModelMultipleChoiceField` id mapping
    (Relay-`GlobalID` vs raw pk); `forms.FileField`, and a field rendered with a
    `forms.FileInput`, → [`Upload`][glossary-upload-scalar];
    **the [`utils/inputs.py`][utils-inputs]`::InputFieldSpec` reverse-map record**
    (`category_id` / `categoryId` → `category` / `relation_single`; a `file`-kind flag for an
    `Upload` field); field discovery from **`form_class.base_fields`** (a form whose
    `__init__` requires kwargs still yields a shape); the **two generated inputs** (`<FormClass>Input` with
    `field.required` requiredness for create; `<FormClass>PartialInput` — model-backed
    fields optional, **a required non-model extra field still required**); fields
    from `form_class.base_fields` (no instantiation; an overridable `get_form_fields()`
    honored), narrowed by `Meta.fields` / `Meta.exclude`; materialization as
    a module global; a form-only (non-model) field included. **Narrowed choice
    fields:** a subset (typed, optional, grouped, declared empty option) publishes the
    admitted values on both inputs, an equal / superset / callable / per-request set keeps
    the read enum, `BLANK` follows `required`, an integer column keeps its `int` values, an
    `ArrayField` narrows its elements, a grouped column binds a narrowed field and refuses
    one admitting every value, and a disjoint field and a `MultipleChoiceField` over a
    single-value choice column are refused, while a `TypedMultipleChoiceField` over a text
    column without choices is typed `list[str]` (optional on update), a
    `MultipleChoiceField` over a `JSONField` keeps `JSON`, and an update build, an
    excluding one included, and a create build binding the field each warn once of the text
    column (the update's naming the initial), a create excluding it or a `JSONField` column
    not at all, and a form serving two creates and an update once per input it builds; a
    `ChoiceField` / `TypedChoiceField` / `CharField` / `IntegerField` /
    `DecimalField` over an `ArrayField` is typed by the field's scalar (optional on update), a
    `ChoiceField` over a `base_field` listing choices by the element enum (narrowed by a
    subset), a `MultipleChoiceField`, a `JSONField`, a bare `forms.Field` and a consumer
    `forms.Field` subclass keep the column's list, and a create build and an update build
    each warn of the list column and a list-reading field not at all (`tests/forms/test_inputs.py`;
    `form_field_reads_list` and `form_field_reads_one_value` in
    `tests/forms/test_converter.py`); a `Textarea` / `EmailField` / `ChoiceField` /
    `IntegerField` / `BooleanField` over a `JSONField` listing no choices is typed by the field
    on create and update, a `forms.JSONField`, a bare `forms.Field` and a `MultipleChoiceField`
    over one keep `JSON`, and the auto `TypedChoiceField` and a declared `ChoiceField` /
    `TypedChoiceField` over a `JSONField` listing choices keep its choice enum
    (`tests/forms/test_inputs.py`); an update omitting such a choice column keeps its stored
    value or `NULL`, and one omitting a JSON-text field whose `__init__` sets
    its initial to the stored value's JSON text keeps a stored object, list, string, number or
    `NULL`, one the form's `__init__` drops keeps the column, and a hook-bound text and an
    `initial=` value are written (`tests/forms/test_resolvers.py`); live, the flag form's
    `CharField` `payload` refuses an object, list, number and boolean as `String` coercion
    errors and stores sent JSON text as a JSON string, and the JSON-text form's `payload`
    (`createNullableScalarSpecimenViaJsonTextForm` / `updateNullableScalarSpecimenViaJsonTextForm`,
    a `CharField` subclass parsing JSON text in `clean` and presenting a value as its JSON
    text in `prepare_value`) stores the JSON value the text sent spells (object, list, string,
    number, boolean, `null`), refuses a raw object or list as the coercion error and text that
    is no JSON as its `invalid` error with nothing written, and on an update omitting it
    keeps a stored number or `NULL` and refuses a stored object, list or string as that
    `invalid` error with nothing written, sync and async
    (`examples/fakeshop/test_query/test_scalars_mutation_api.py`); the default-`forms.JSONField`
    form's `payload` (`createNullableScalarSpecimenViaJsonForm` /
    `updateNullableScalarSpecimenViaJsonForm`) stores each JSON value sent as sent (strings,
    one whose text is JSON or none, `"null"`, `""`, `{}`, `[]`, numbers, booleans, objects,
    lists, `null`) and keeps each stored kind on an update omitting it
    (`examples/fakeshop/test_query/test_scalars_mutation_api.py`), the plain kanban form's
    `paths` reads a JSON string as a string
    (`examples/fakeshop/test_query/test_kanban_mutations_api.py`), and a prefixed form, a
    subclass, a decoder, a `disabled` field, a rebuilt text field, hook-bound text and the
    `String`-typed control are pinned in `tests/forms/test_resolvers.py`;
    on the Postgres tier the default `ModelForm` `SimpleArrayField`, a subclass of it and a
    `MultipleChoiceField` over a real `ArrayField` keep `[String!]!` while a `ChoiceField` is
    `String!`, and a built-in single-value field over an `ArrayField` creates, updates and keeps an
    omitted value through the form's initial, refused field-keyed without one
    (`examples/fakeshop/test_query/test_form_empty_values_api.py::test_an_update_stores_the_list_a_single_value_field_wraps_from_its_initial`,
    `examples/fakeshop/test_query/test_form_empty_values_api.py::test_an_update_omitting_a_single_value_field_over_an_array_is_refused_without_an_initial`). **Column kind agreement:** a relation field over a
    scalar, file or other-cardinality relation column, a file field over a scalar or
    relation column and a scalar field over a file column are refused on both inputs, a
    narrowed-out field on an update but not on a create, while a scalar field over a
    relation column takes the relation's id input and is handed each row's stored key,
    sent or, over an M2M, omitted on an update, never the row
    (`examples/fakeshop/test_query/test_form_relation_binding_api.py::test_a_scalar_field_over_a_relation_is_handed_the_sent_rows_stored_key`,
    `examples/fakeshop/test_query/test_form_relation_binding_api.py::test_an_omitted_multiple_choice_field_over_an_m2m_keeps_the_stored_rows`),
    a required field named by the foreign key's `attname` may be omitted on an update
    (`examples/fakeshop/test_query/test_form_relation_binding_api.py::test_an_omitted_field_named_by_a_foreign_keys_column_cleans_the_stored_key`),
    a custom field with a `FileInput`
    widget builds over a file column, or as an `Upload` with no column, and a text widget
    asking for a multipart form stays a `String`
    (`tests/forms/test_inputs.py::test_field_of_another_kind_than_its_column_is_refused`,
    `tests/forms/test_inputs.py::test_update_input_refuses_a_kind_mismatch_on_a_narrowed_out_field`,
    `tests/forms/test_inputs.py::test_create_input_admits_a_kind_mismatch_on_a_narrowed_out_field`,
    `tests/forms/test_inputs.py::test_scalar_field_over_relation_column_takes_the_relation_id`,
    `tests/forms/test_inputs.py::test_field_with_a_file_widget_over_a_file_column_builds`,
    `tests/forms/test_inputs.py::test_field_with_a_file_widget_maps_to_upload`,
    `tests/forms/test_inputs.py::test_field_with_a_multipart_text_widget_stays_a_string`,
    `tests/forms/test_inputs.py::test_field_with_a_multipart_text_widget_over_a_text_column_builds`).
    **Temporal readers:** a built-in temporal field over a temporal column it cannot read,
    a subclass overriding neither `to_python` nor `clean` included, is refused on both
    inputs, a narrowed-out one on an update but not on a create, a `DateTimeField` over a
    `DateField` included, while the column's own form class, `SplitDateTimeField` over a
    `DateTimeField`, a `CharField` and a subclass overriding `to_python` build, and each
    column's first reader is the class its `formfield()` builds
    (`tests/forms/test_inputs.py::test_temporal_field_over_a_temporal_column_it_cannot_read_is_refused`,
    `tests/forms/test_inputs.py::test_temporal_refusal_names_the_form_the_column_and_the_remedy`,
    `tests/forms/test_inputs.py::test_datetime_over_date_refusal_names_the_zone_shift_and_the_remedy`,
    `tests/forms/test_inputs.py::test_update_input_refuses_an_unreadable_temporal_field_on_a_narrowed_out_field`,
    `tests/forms/test_inputs.py::test_temporal_field_reading_its_column_builds`,
    `tests/forms/test_inputs.py::test_temporal_readers_open_with_the_form_class_django_builds_for_the_column`).
    **Shape identity:** the same form with two different `Meta.fields` narrowings → two
    **distinct** generated names; two repeats of the **same**
    `(form_class, op, effective set)` → **dedupe** (one materialized class, its fields in
    basis order whichever `Meta.fields` order binds first: live in
    `examples/fakeshop/test_query/test_input_shapes_api.py::test_one_field_set_listed_in_two_orders_shares_an_input_in_basis_order_over_http`);
    two **different** form classes with the **same `__name__`** → a finalize-time
    [`ConfigurationError`][glossary-configurationerror] collision **always** (distinct
    `form_class` identities never dedupe, even with matching field shapes); an **empty
    effective field set** → `ConfigurationError`.
  - `test_sets.py` — the `Meta` validation matrix (missing `form_class`; a `ModelForm`
    on **`DjangoFormMutation`** rejected naming `DjangoModelFormMutation`; a
    non-`ModelForm` on `DjangoModelFormMutation` rejected; `ModelForm`-with-no-model;
    `DjangoModelFormMutation` `operation = "delete"` rejected
    (`tests/test_write_mixins.py::test_every_flavor_applies_the_shared_meta_rules`);
    **any `Meta.operation`
    on the plain base rejected**; **a `create` narrowing (`Meta.fields` *or*
    `Meta.exclude`) that drops a required form field → `ConfigurationError` naming the
    missing field(s), waived when `get_form_kwargs` is overridden**;
    **`Meta.fields` unknown-name against `form.base_fields`** (the bare-string and
    duplicate-name refusals are
    `tests/forms/test_inputs.py::test_meta_fields_rejects_bare_string` and
    `tests/forms/test_inputs.py::test_meta_fields_rejects_duplicates`); `fields` + `exclude` both set; unknown key); **plain-form
    input dedupe via the `"form"` sentinel**; a stateful `get_form_fields` hook narrowing a
    choice field differently per class, or giving one class's field a `FileInput` widget → the
    materialize collision (the narrowed values and the decode kind are part of the basis
    content identity); registration; phase-2.5 binding (both
    paths); a `finalize_django_types()` retry after a pass that failed in `bind_mutations()`
    rebuilds the `ModelForm` input against the repaired registry
    (`tests/forms/test_sets.py::test_modelform_retry_after_failed_bind_rebuilds_its_input`);
    the no-registered-primary-type error for `DjangoModelFormMutation`
    (`tests/test_write_mixins.py::test_every_flavor_without_a_registered_primary_type_fails_finalize`);
    an update
    leaving out a field of another kind than its column fails `finalize_django_types()`,
    and a create leaving it out binds without reading its queryset.
  - `test_resolvers.py` — create / update happy paths; `form.is_valid()` failure →
    envelope (null object), incl. a `NON_FIELD_ERRORS` `clean()` error → `"__all__"`;
    **the decode split** — `categoryId` → `{"category": pk}` in `data=`, an `Upload`
    → `files=` (never `data=`); **an uncoercible raw-pk relation id** → `FieldError`, single and in a list
    (`tests/forms/test_resolvers.py::test_decode_form_relation_single_uncoercible_raw_pk_is_field_error`,
    `tests/forms/test_resolvers.py::test_decode_form_relation_multi_never_returns_a_partial_set`);
    live, **relation visibility on EVERY branch** — a hidden target → field-keyed
    `FieldError` before the form, for `ModelChoiceField` and `ModelMultipleChoiceField`
    over a Relay-`GlobalID` primary
    (`examples/fakeshop/test_query/test_products_api.py::test_create_item_via_form_relation_id_for_hidden_category_is_field_error`,
    `examples/fakeshop/test_query/test_form_relation_binding_api.py::test_form_relay_m2m_member_the_target_hook_hides_is_refused`)
    and over a **non-Relay raw-pk** primary
    (`examples/fakeshop/test_query/test_library_api.py::test_create_shelf_via_form_hidden_branch_fk_is_relation_field_error`,
    `examples/fakeshop/test_query/test_library_api.py::test_create_shelf_via_form_hidden_branch_in_alt_branches_is_field_error`)
    — and **a wrong-model relation id** → `FieldError`
    (`examples/fakeshop/test_query/test_products_api.py::test_create_item_via_form_wrong_type_global_id_on_category_id_is_field_error`); **`to_field_name`** — a `ModelChoiceField`
    / `ModelMultipleChoiceField` with `to_field_name` set validates the decoded value
    by the target field, not pk, and a path, annotation, unknown, reverse-relation, M2M
    or non-unique `to_field_name` is refused at build, a narrowed-out field included on an
    update but not on a create, which never binds it, while a column unique alone
    (`unique=True`, a one-field `unique_together`, a total `UniqueConstraint`) is admitted
    (`tests/forms/test_inputs.py::test_require_readable_choice_keys_refuses_a_key_naming_no_one_row`,
    `tests/forms/test_inputs.py::test_require_readable_choice_keys_refuses_a_column_unique_only_with_others`,
    `tests/forms/test_inputs.py::test_require_readable_choice_keys_admits_a_column_unique_on_its_own`,
    `tests/forms/test_inputs.py::test_update_input_refuses_an_unreadable_key_on_a_narrowed_out_field`,
    `tests/forms/test_inputs.py::test_create_input_admits_an_unreadable_key_on_a_narrowed_out_field`);
    a bound form whose `__init__` or `get_form` sets, clears or misnames a relation's key,
    single, M2M or omitted from an update, or swaps its queryset to another model, is a
    request-time `ConfigurationError` with nothing written, while a same-model queryset,
    any pk spelling, a name-for-attname respelling and a subclass queryset bind the
    decoded row, and a bound field whose queryset `get_form` clears is left to the form's
    own validation
    (`examples/fakeshop/test_query/test_form_agreement_api.py::test_a_bound_choice_disagreeing_with_the_decoded_input_is_refused`,
    `examples/fakeshop/test_query/test_form_agreement_api.py::test_a_bound_choice_agreeing_with_the_decoded_input_hands_on_the_row_sent`,
    `examples/fakeshop/test_query/test_form_agreement_api.py::test_a_bound_choice_with_no_queryset_is_left_to_the_forms_validation`);
    a `get_form` form whose instance is no row of the mutation's model (another model on a
    coincident-pk create and update, a plain `Form`, an MTI parent, a concrete base and a
    sibling proxy under a proxy-backed mutation, an unsaved instance whose `__str__` reads
    a relation) is a request-time `ConfigurationError` with no table written, a `save()`
    that swaps `form.instance` rolls its write back, and an MTI child's form, a proxy
    subclass's form and another model's form handed the located row write
    (`examples/fakeshop/test_query/test_form_agreement_api.py::test_a_create_through_a_form_over_another_model_with_a_coincident_pk_is_refused`,
    `examples/fakeshop/test_query/test_form_agreement_api.py::test_a_form_whose_instance_is_no_row_of_the_model_is_refused`,
    `examples/fakeshop/test_query/test_form_agreement_api.py::test_a_save_that_swaps_the_form_instance_rolls_its_write_back`,
    `examples/fakeshop/test_query/test_form_agreement_api.py::test_a_form_whose_instance_is_a_row_of_the_model_writes_it`);
    a row whose stored key is `NULL` is the relation error, single and multi
    (`tests/forms/test_resolvers.py::test_decode_form_relation_refuses_a_row_whose_stored_key_is_null`);
    **write-time `IntegrityError`** — a valid `form.save()` raising `IntegrityError` (and
    the plain-form `perform_mutate` save path) → `FieldError` envelope, not a top-level
    error (via `save_or_field_errors`; `forced_save_or_field_errors` on a `ModelForm`
    update); **write-time consumer `ValidationError`** — a save-time `ValidationError` on
    the `ModelForm` and plain-form paths keys through each flavor's key map (form field
    name, model field name, forward-relation `attname`, `NON_FIELD_ERRORS`, an unexposed
    key kept as raised); **write-time unstorable `null=False` column** — an integer choice
    column omitted with no default, decimal and date choice columns sent `null`, an update
    sent `null`, a plain integer column sent `null`, omitted or updated to `null`, and an
    `ItemHold` update sending `itemId: null` each return the column-keyed `null` envelope
    with nothing written, as does a consumer form's optional `TypedChoiceField` or
    `CharField` over a `blank=False` integer column omitted on a create or sent `null` on
    a create and an update, sync and async
    (`examples/fakeshop/test_query/test_form_empty_values_api.py::test_an_optional_field_left_empty_over_a_required_number_is_its_null_error`),
    and, on PostgreSQL, an optional single-value `ChoiceField`, `TypedChoiceField` or
    `CharField` (also one whose `clean_tags` wraps only a non-empty value) over a
    `blank=True` or `blank=False`, `null=False` `ArrayField` sent `""` or `null` on a
    create, a client-assigned-key create and an update, or omitted on either create, sync
    and async
    (`examples/fakeshop/test_query/test_form_empty_values_api.py::test_a_single_value_field_left_empty_over_an_array_is_its_null_error`);
    a model `save()` filling the value in (`""` or `None`) writes; a consumer `save()`
    `ValueError`, or a `DataError` PostgreSQL raises for it, with no such column
    propagates; a consumer `save()` setting another column a value its own preparation
    refuses while `item` / `occurredOn` holds `None` or `score` holds `""` answers as
    raised (an `AutoField` key's `ValueError` top-level, a `DecimalField`'s or
    `BooleanField`'s `ValidationError` the `"__all__"` error, a `signed_big` PostgreSQL
    refuses with a `DataError` top-level), while `score`'s own `""` names it, create and
    update, sync and async
    (`test_save_time_written_value_api.py::test_another_columns_own_refusal_never_names_an_empty_column`,
    `test_save_time_written_value_api.py::test_another_columns_data_error_never_names_a_null_column`);
    django-extensions' `JSONField` preparation sending `"null"` for an explicit `null` is
    never named (`item` alone is, or the row is written)
    (`test_save_time_written_value_api.py::test_a_json_column_sending_null_text_is_never_named`,
    `test_save_time_written_value_api.py::test_a_json_column_sending_null_text_writes_the_row_with_that_text`);
    a `ValidationError` the `save()` raises over the instance's refusal, `from` it or
    `from None` in its handler, keeps `item`'s `null`
    (`test_save_time_written_value_api.py::test_a_validation_error_raised_over_the_rows_refusal_answers_its_null`);
    a row holding two empty columns, `score`'s `""` beside `occurredOn`'s `None` or
    `price`'s `""`, names both when the save stopped at `score`, sync and async
    (`test_save_time_written_value_api.py::test_every_empty_column_is_named_when_one_of_them_refused_the_save`); a model `save()` narrowing an update's `update_fields` away from a `None`
    column answers the `"__all__"` `constraint` envelope for the other column it refuses
    (`examples/fakeshop/test_query/test_form_empty_values_api.py::test_an_empty_column_outside_update_fields_is_never_named`),
    one naming the cleared foreign key by field name or `attname` keeps its `null` error,
    a consumer `ValidationError` raised before the row saves maps as raised, a refused
    save of a sibling row and a failure after the row saved (`save_m2m()`) name no column
    of the form's row (the `"__all__"` envelope), and a retried save is read at its latest
    attempt
    (`test_save_time_refused_row_api.py::test_another_holds_refused_save_is_named_only_by_a_flavor_reading_any_row`,
    `examples/fakeshop/test_query/test_form_empty_values_api.py::test_a_failure_after_the_row_saved_names_no_empty_column`,
    `examples/fakeshop/test_query/test_form_empty_values_api.py::test_an_empty_column_is_read_from_the_attempt_that_raised`);
    a `save()` override that swallows the instance's refused save (an `IntegrityError`, or
    a `ValueError` before any statement) and then fails another write answers the
    envelope, or lets another model's `ValueError` propagate (a fallback refused through a
    helper and a delete the collector refuses too), and one that raises over the
    instance's refusal (`from` it, without `from` or `from None` in the handler, a helper
    or a class `__exit__`) keeps its `null` error, on create and update, a chain that
    loops back on itself is read once (the instance's refusal raised `from` itself its
    `null`, a re-raised translation whose context points back at its wrapper the
    envelope), and a receiver of the instance failing (a startup `post_save` one after the
    save completed, or a `pre_save` one the `save()` connects) is never its `null`
    (`test_save_time_refused_row_api.py::test_startup_post_save_failure_reads_only_the_attempt_that_failed`,
    `test_save_time_refused_row_api.py::test_a_startup_post_save_receiver_failure_answers_as_raised`,
    `test_save_time_refused_row_api.py::test_a_startup_post_save_receiver_validation_or_integrity_failure_is_its_envelope`,
    `test_save_time_refused_row_api.py::test_a_pre_save_receiver_connected_during_the_write_failing_is_the_envelope`,
    `test_save_time_refused_row_api.py::test_a_cyclic_exception_chain_is_read_once`)
    ([`test_save_time_refused_row_api.py`][test-save-time-refused-row-api]); **explicit
    `null` coerced to a storable value** — `isPrivate: null` on create and on update over
    a `True` row, a `blank=True` text choice column sent `null` on create and update, and
    a consumer `CharField` over a `blank=True` or `blank=False` `JSONField` sent `null` on
    create and update
    (`examples/fakeshop/test_query/test_form_empty_values_api.py::test_a_null_a_text_field_reads_as_empty_over_json_is_its_null_error`),
    each return the column-keyed `null` envelope with nothing written, a model `save()`
    that would fill the column never running
    (`examples/fakeshop/test_query/test_form_empty_values_api.py::test_a_null_a_checkbox_reads_as_false_is_refused_before_a_filling_save`;
    `isPrivate: null` over HTTP through the prefixed item forms,
    `test_products_api.py::test_create_item_via_prefixed_form_explicit_null_is_a_field_error`,
    `test_products_api.py::test_update_item_via_prefixed_form_explicit_null_is_a_field_error`);
    a form-required `name: null` keeps the form's `required` error
    (`test_products_api.py::test_update_item_via_form_explicit_null_name_keeps_the_form_required_error`),
    and a `null=True` column sent `null` stores `NULL`, as an update omitting it over a
    stored `NULL` keeps it: live, a checkbox over `NullableScalarSpecimen.flag` sent
    `null` on create and on update over `true`, `false` and `NULL`, or omitted over
    `NULL`, stores `NULL`, sync and async, while `true` / `false` are written and an
    omission over a value keeps it, a `CharField` over the JSON column `payload` the same
    way (a string sent stored, one stored kept when omitted), a create omitting `flag` or
    `payload` stores `NULL`, a `CharField` over the float column `score` sent `null` on
    create and on update over a value or `NULL`, or omitted on a create, stores `NULL`
    with empty `errors` where the column's `null` error would be false, sync and async (an
    omission over a value kept, a value sent written), and the text column `label` sent
    `null` or omitted on a create keeps `""`
    (`examples/fakeshop/test_query/test_scalars_mutation_api.py::test_checkbox_over_a_nullable_boolean_stores_null_for_null`,
    `examples/fakeshop/test_query/test_scalars_mutation_api.py::test_async_checkbox_over_a_nullable_boolean_stores_null_for_null`,
    `examples/fakeshop/test_query/test_scalars_mutation_api.py::test_char_field_over_a_nullable_json_column_stores_null_for_null`,
    `examples/fakeshop/test_query/test_scalars_mutation_api.py::test_char_field_over_a_nullable_float_column_stores_null_for_null`,
    `examples/fakeshop/test_query/test_scalars_mutation_api.py::test_async_char_field_over_a_nullable_float_column_stores_null_for_null`,
    `examples/fakeshop/test_query/test_scalars_mutation_api.py::test_text_column_under_the_flag_form_keeps_the_empty_string_for_null`);
    a consumer `ModelChoiceField` whose `clean()` returns a row for `None`, over the
    integer-keyed `Edition.publisher_2` and the `to_field` `InterlibraryLoan.lender`,
    stores `NULL` for a `null` sent on create and update, keeps a stored `NULL` through a
    `disabled` or omitted field, writes a sent key and a form `clean()` or model `clean()`
    row, one remapping every key keeps a stored row through a `disabled` or omitted field,
    and an omitted one cleaning a stored `NULL` to an unsaved row keeps the `NULL`
    (`examples/fakeshop/test_query/test_form_relation_binding_api.py::test_a_nullable_fk_field_default_cannot_replace_explicit_null`,
    `examples/fakeshop/test_query/test_form_relation_binding_api.py::test_nullable_fk_cleaning_keeps_distinct_storage_authority`,
    `examples/fakeshop/test_query/test_form_relation_binding_api.py::test_nullable_fk_cleaning_keeps_a_stored_null_and_a_supplied_key`,
    `examples/fakeshop/test_query/test_form_relation_binding_api.py::test_a_remapping_fk_field_keeps_the_stored_row_it_would_rewrite`,
    `examples/fakeshop/test_query/test_form_relation_binding_api.py::test_an_omitted_fk_field_cleaning_a_stored_null_to_an_unsaved_row_keeps_the_null`);
    an update omitting `label` and `payload` keeps a stored `"  padded  "`, `NULL`, JSON
    object and JSON list as stored, sync and async
    (`examples/fakeshop/test_query/test_scalars_mutation_api.py::test_update_omitting_a_column_keeps_its_stored_value`,
    `examples/fakeshop/test_query/test_scalars_mutation_api.py::test_async_update_omitting_a_column_keeps_its_stored_value`);
    a column with a `default` takes an empty value the form sets for it when omitted and a
    `null` sent to its `SelectDateWidget` field, a `disabled` such field and an omitted one
    sharing the widget object keep the default, and an omitted column's uniqueness is
    checked on the `NULL` it stores
    (`examples/fakeshop/test_query/test_form_construction_api.py::test_a_consumer_clear_of_an_omitted_column_with_a_default_is_written`,
    `examples/fakeshop/test_query/test_form_construction_api.py::test_a_null_under_a_select_date_widget_clears_a_column_with_a_default`,
    `examples/fakeshop/test_query/test_form_construction_api.py::test_a_disabled_select_date_field_sent_on_a_create_keeps_the_default`,
    `examples/fakeshop/test_query/test_form_construction_api.py::test_a_null_under_a_widget_two_fields_share_leaves_the_omitted_one_its_default`,
    `examples/fakeshop/test_query/test_form_construction_api.py::test_an_omitted_unique_column_with_a_default_is_checked_as_stored`);
    an empty initial the form sets for an omitted column with a `default` is written only
    where the column can hold it, a value a model `clean()` sets outlasts its own
    `clean_fields()` call, and a widget's own omission rule keeps the default
    (`examples/fakeshop/test_query/test_form_construction_api.py::test_an_empty_initial_a_column_with_a_default_can_hold_is_written`,
    `examples/fakeshop/test_query/test_form_construction_api.py::test_an_empty_initial_a_column_with_a_default_cannot_hold_keeps_the_stored_value`,
    `examples/fakeshop/test_query/test_form_construction_api.py::test_an_empty_text_initial_over_a_foreign_key_with_a_default_keeps_the_stored_key`,
    `examples/fakeshop/test_query/test_form_construction_api.py::test_a_value_a_model_clean_sets_outlasts_its_own_clean_fields_call`,
    `examples/fakeshop/test_query/test_form_construction_api.py::test_a_null_a_widget_reads_as_omitted_keeps_the_column`);
    an update through `ScalarSpecimenLockedStampForm` keeps the disabled `occurred_at`,
    `occurred_time` and `external_id` as stored, microseconds included, omitted or sent,
    sync and async
    (`examples/fakeshop/test_query/test_scalars_mutation_api.py::test_update_through_disabled_fields_keeps_their_stored_values`,
    `examples/fakeshop/test_query/test_scalars_mutation_api.py::test_async_update_through_disabled_fields_keeps_their_stored_values`;
    over module-local forms a `DateField` subclass over a `DateTimeField` keeps the stored
    datetime under `UTC` and, year 1, `Asia/Tokyo`, a `disabled` field and a hook's fresh
    copy of the row keep the stored value, a `disabled` `DateTimeField` or
    `SplitDateTimeField` keeps its stored microseconds, under an `initial=` equal to the
    stored value too, while an `initial=` value or callable and a `get_initial_for_field`
    override are written as the form cleans them
    (`examples/fakeshop/test_query/test_form_omitted_values_api.py::test_a_disabled_datetime_keeps_its_microseconds_unless_the_initial_is_another`;
    a naive one under `USE_TZ = False` too,
    `examples/fakeshop/test_query/test_form_omitted_values_api.py::test_a_disabled_naive_datetime_keeps_its_microseconds`),
    a value sent for a `disabled` `CharField` keeps a stored `"  padded  "` and `NULL`
    (`examples/fakeshop/test_query/test_form_omitted_values_api.py::test_a_value_sent_for_a_disabled_text_field_keeps_the_stored_value`),
    a `disabled` `FileField` and `ImageField` keep their stored file under a sent `null`,
    the storage's `size()` read once per update (no restore check cleans it again)
    (`examples/fakeshop/test_query/test_uploads_api.py::test_form_update_sending_null_for_a_disabled_file_keeps_it_over_http`),
    a hook's bound value (a copy or set in place), a `clean_<field>`, a form `clean()` and
    a model `clean()` other than the form field's own cleaning are written, an empty
    cleaned value a model `clean()` fills is never converted, a stored `{}` / `[]` under
    the default `forms.JSONField` is kept rather than refused as `null`, and a hook's
    rebound instance's own value is written:
    `examples/fakeshop/test_query/test_form_omitted_values_api.py::test_an_omitted_datetime_under_a_lossy_date_field_is_kept`,
    `examples/fakeshop/test_query/test_form_omitted_values_api.py::test_an_omitted_text_column_is_kept_unless_consumer_code_sets_another_value`,
    `examples/fakeshop/test_query/test_form_omitted_values_api.py::test_an_omitted_column_a_model_clean_sets_takes_the_models_value`,
    `examples/fakeshop/test_query/test_form_omitted_values_api.py::test_an_omitted_empty_column_a_model_clean_fills_takes_the_models_value`,
    `examples/fakeshop/test_query/test_form_omitted_values_api.py::test_an_omitted_empty_json_value_is_kept_in_a_not_null_column`,
    `examples/fakeshop/test_query/test_form_omitted_values_api.py::test_an_omitted_column_a_hooks_own_row_holds_takes_that_rows_value`);
    an omitted value a form or model field refuses is never quoted, sync and async, under a
    prefix, a hook's binding or initial, a `disabled` field and one the form's `__init__` adds,
    while a value sent and a consumer's own text are, and the model and serializer flavors
    update the same rows
    (`examples/fakeshop/test_query/test_form_omitted_values_api.py::test_an_omitted_value_the_form_refuses_is_never_quoted`,
    `examples/fakeshop/test_query/test_form_omitted_values_api.py::test_a_refused_choice_the_request_did_not_send_is_never_quoted`,
    `examples/fakeshop/test_query/test_form_omitted_values_api.py::test_a_refused_related_key_the_request_did_not_send_is_never_quoted`,
    `examples/fakeshop/test_query/test_form_omitted_values_api.py::test_a_field_the_forms_init_adds_never_quotes_what_a_hook_binds`,
    `examples/fakeshop/test_query/test_form_omitted_values_api.py::test_an_omitted_value_consumer_code_quotes_is_sent_as_worded`,
    `examples/fakeshop/test_query/test_form_omitted_values_api.py::test_a_refused_value_the_client_sent_is_quoted`,
    `examples/fakeshop/test_query/test_form_omitted_values_api.py::test_the_model_and_serializer_flavors_keep_an_omitted_value_unvalidated`);
    a text column whose form field cleans `null` to a value other than `""` stores `NULL`
    (`examples/fakeshop/test_query/test_form_empty_values_api.py::test_a_null_a_text_field_reads_as_other_text_is_stored_as_null`),
    a `clean_<field>` value written over it unless it equals the checkbox's own `False`
    (`examples/fakeshop/test_query/test_form_empty_values_api.py::test_a_null_a_clean_method_answers_on_a_nullable_checkbox_is_its_answer`),
    and on PostgreSQL a `null=True` `ArrayField` under `SimpleArrayField` (a
    `default=None` column too) and `SplitArrayField` with and without
    `remove_trailing_nulls`, sync and async, a create omitting the column under those and
    a consumer `CharField` too, with `[]` sent and an omission over a list kept as
    controls
    (`examples/fakeshop/test_query/test_form_empty_values_api.py::test_a_null_or_omitted_nullable_array_stores_null`);
    a model `clean()` filling a `null=True` integer column a consumer `CharField` cleaned
    empty (create omitted, create and update `null`) is written, sync and async
    (`examples/fakeshop/test_query/test_form_empty_values_api.py::test_an_empty_value_a_model_clean_fills_in_is_written`);
    a create omitting a `null=True` column keeps a `default=7`, writes a checkbox's
    `False` over a `default=True` or `default=False` column and stores `NULL` under a
    `db_default`, sync and async
    (`examples/fakeshop/test_query/test_form_empty_values_api.py::test_a_create_omitting_a_nullable_column_with_a_default_stores_djangos_answer`);
    a value a `get_form_kwargs` hook binds only under a `SplitDateTimeWidget`'s or
    `SelectDateWidget`'s part keys over such a column with no default is written, sync and
    async
    (`examples/fakeshop/test_query/test_form_empty_values_api.py::test_an_omitted_field_a_hook_binds_under_its_widget_parts_is_written`);
    a `""` a `clean_value` (create and update) or a `get_form_kwargs` binding sets on an
    integer, decimal, date or UUID column is the column's own `to_python` refusal (code
    `invalid`, Django's message) on a `null=True` column and its `null` error on a
    `null=False` twin, nothing written
    (`examples/fakeshop/test_query/test_form_empty_values_api.py::test_empty_text_set_on_a_nullable_column_is_the_columns_own_refusal`,
    `examples/fakeshop/test_query/test_form_empty_values_api.py::test_empty_text_set_on_a_not_null_column_is_its_null_error`),
    while a `to_python` raising another exception names no column and the save's own
    `ValueError` propagates
    (`examples/fakeshop/test_query/test_form_empty_values_api.py::test_empty_text_a_nullable_column_does_not_call_invalid_reaches_the_client_as_raised`);
    a `null` for a `null=False` checkbox the consumer form resolves (a `clean_<field>`, a
    `get_form_kwargs` override, a `disabled` field, a declared field `Meta.fields` /
    `Meta.exclude` leaves out) writes with empty `errors`
    (`examples/fakeshop/test_query/test_form_empty_values_api.py::test_a_null_the_consumer_form_resolves_on_a_not_null_checkbox_is_written`);
    a consumer `add_prefix` override names the key the package binds and reads
    (`examples/fakeshop/test_query/test_form_update_hooks_api.py::test_create_binds_each_field_under_the_forms_own_add_prefix`,
    `examples/fakeshop/test_query/test_form_update_hooks_api.py::test_create_reads_an_explicit_null_under_the_forms_own_add_prefix`),
    and a `get_form_kwargs` binding its own prefixed copy of `data` or of `files` (a plain
    `dict`) keeps it while the package re-keys the other, a bare immutable `QueryDict` and
    `MultiValueDict` are re-keyed into copies, data holding a prefixed key beside a bare
    one is left as bound, a `source` key no field names stays bare for the form's
    `save()`, and a files `dict` the hook keeps a reference to reads unchanged when
    the form saves
    (`examples/fakeshop/test_query/test_form_update_hooks_api.py::test_update_under_a_half_keyed_prefix_refuses_a_null_for_the_required_file`,
    `examples/fakeshop/test_query/test_form_update_hooks_api.py::test_update_under_a_half_keyed_prefix_writes_the_title_and_keeps_the_file`,
    `examples/fakeshop/test_query/test_form_update_hooks_api.py::test_update_under_a_prefix_never_changes_the_files_a_hook_keeps`);
    **a field whose widget reads several keys** (over module-local forms and columns:
    fakeshop declares no such form field) — on PostgreSQL a
    `SplitArrayField` (text and integer elements, required and optional,
    `remove_trailing_nulls` both ways, a nullable-element column, a column default,
    unprefixed and prefixed) writes the list sent on create and update, `[]` included
    (`examples/fakeshop/test_query/test_form_widget_parts_api.py::test_a_split_array_field_writes_the_list_sent`),
    keeps the stored list on an update omitting it
    (`examples/fakeshop/test_query/test_form_widget_parts_api.py::test_an_update_omitting_a_split_array_field_keeps_the_stored_list`)
    and writes the column default on a create omitting it
    (`examples/fakeshop/test_query/test_form_widget_parts_api.py::test_a_create_omitting_a_split_array_field_writes_the_column_default`),
    refuses a list longer than `size`, sent, hook-bound or an omitted field's stored list,
    as `max_length` with nothing written
    (`examples/fakeshop/test_query/test_form_widget_parts_api.py::test_a_split_array_field_list_longer_than_size_is_refused`,
    `examples/fakeshop/test_query/test_form_widget_parts_api.py::test_a_split_array_field_refuses_a_hook_bound_list_longer_than_size`),
    and answers an explicit `null` with the column's `null` error
    (`examples/fakeshop/test_query/test_form_widget_parts_api.py::test_an_explicit_null_for_a_split_array_field_is_the_column_null_error`),
    sync and async, reads the whole list a `doseq` `QueryDict` or a hook's own prefixed
    copy holds
    (`examples/fakeshop/test_query/test_form_widget_parts_api.py::test_a_split_array_field_reads_the_whole_list_a_hook_binds`),
    and a `disabled` one keeps a stored list longer than `size`
    (`examples/fakeshop/test_query/test_form_widget_parts_api.py::test_a_disabled_split_array_field_keeps_a_stored_list_longer_than_size`);
    live, a `SplitDateTimeField` over `ScalarSpecimen.occurred_at` writes the datetime
    sent and keeps it when omitted, unprefixed, under the form's prefix and beside a
    `get_form`'s own prefixed copy
    (`examples/fakeshop/test_query/test_scalars_mutation_api.py::test_split_datetime_form_field_writes_the_datetime_sent`),
    and a `get_form_kwargs` binding each value's text is the masked `AttributeError` with
    nothing written through it on a create and an update sending the datetime
    (`examples/fakeshop/test_query/test_scalars_mutation_api.py::test_posted_text_over_a_split_datetime_widget_is_a_masked_decompress_error`),
    an update omitting it keeps the stored datetime
    (`examples/fakeshop/test_query/test_scalars_mutation_api.py::test_update_omitting_a_split_datetime_under_posted_text_keeps_the_stored_datetime`),
    while the same hook over the one-key `DateTimeField` stores the datetime
    (`examples/fakeshop/test_query/test_scalars_mutation_api.py::test_posted_text_over_a_one_key_datetime_widget_is_parsed_and_stored`);
    a filter form `__init__` doing the same over nested split widgets is the same masked
    error
    (`examples/fakeshop/test_query/test_filter_widget_binding_api.py::test_split_datetime_widgets_bound_to_their_text_are_a_masked_decompress_error`);
    a datetime whose wall clock in the current time zone leaves years 1..9999 is the split
    field's `invalid` error with nothing written on create, update and an update omitting
    it over such a stored value, sync and async
    (`examples/fakeshop/test_query/test_scalars_mutation_api.py::test_split_datetime_the_current_time_zone_cannot_present_is_the_field_error`,
    `examples/fakeshop/test_query/test_scalars_mutation_api.py::test_split_update_omitting_a_stored_datetime_the_zone_cannot_present_is_the_field_error`,
    `examples/fakeshop/test_query/test_scalars_mutation_api.py::test_async_form_write_holds_the_zone_and_hook_refusals`),
    a `clean_occurred_on` answering an aware datetime whose date leaves years 1..9999 is
    the `occurredOn` `invalid` error
    (`examples/fakeshop/test_query/test_scalars_mutation_api.py::test_clean_hook_datetime_the_date_column_cannot_store_is_the_field_error`),
    and a nested split range bound the same is the filter's `FILTER_INVALID`
    (`examples/fakeshop/test_query/test_filter_widget_binding_api.py::test_a_nested_split_range_bound_the_zone_cannot_present_is_filter_invalid`);
    a consumer `MultiValueField` over a text column (no fakeshop form declares one) does
    the same unprefixed, prefixed, from a `MultiValueDict` a `get_form_kwargs` binds and
    beside a hook's own prefixed copy, and keeps its stored value on an update omitting it
    (`examples/fakeshop/test_query/test_form_widget_parts_api.py::test_a_multi_value_field_writes_the_value_its_parts_compress_to`,
    `examples/fakeshop/test_query/test_form_widget_parts_api.py::test_an_update_omitting_a_multi_value_field_keeps_the_stored_value`);
    the padding, the refusal (also from a `MultiValueDict`, a `doseq` `QueryDict` and a
    hook's prefixed copy), a `disabled` field's stored value and an omitted field's
    initial, refused when it passes `size`, under a split widget run on SQLite through a
    driver-free `SplitArrayWidget` double
    (`examples/fakeshop/test_query/test_form_widget_parts_api.py::test_a_split_widget_reads_each_element_padded_to_size`,
    `examples/fakeshop/test_query/test_form_widget_parts_api.py::test_a_list_longer_than_the_split_widgets_size_is_refused`,
    `examples/fakeshop/test_query/test_form_widget_parts_api.py::test_a_disabled_split_widget_field_keeps_a_stored_list_longer_than_size`,
    `examples/fakeshop/test_query/test_form_widget_parts_api.py::test_an_omitted_split_widget_field_cleans_the_forms_own_initial`,
    `examples/fakeshop/test_query/test_form_widget_parts_api.py::test_an_omitted_split_widget_fields_own_initial_longer_than_size_is_refused`),
    and the key and entry walk on its own in `tests/utils/test_widgets.py` (with a
    `decompress` that answers no list, a `decompress` `ValidationError` kept, its
    `OverflowError` the value's `invalid` refusal only when Django's native
    `to_current_timezone` also overflows, otherwise a chained `ConfigurationError`,
    including a naive datetime and `USE_TZ=False`); a consumer signed-32-bit epoch
    widget's overflow on a representable aware datetime is a chained `ConfigurationError`,
    masked over HTTP with nothing written, while an in-range epoch writes the datetime,
    with one widget call in either case
    (`examples/fakeshop/test_query/test_scalars_mutation_api.py::test_a_custom_widget_overflow_on_a_representable_datetime_is_a_configuration_error`,
    `examples/fakeshop/test_query/test_scalars_mutation_api.py::test_a_custom_widget_on_an_in_range_datetime_writes_it`);
    a value refused before model validation inside `is_valid()` converts or binds it: a
    `clean_<field>`'s beside a form error, a bounded decimal the database cannot hold
    under a two-field `UniqueConstraint` and `unique_together`, a model's own
    `clean_fields` / `validate_unique` / `validate_constraints` each run once with the
    refused column excluded, a `validate_unique` a `get_form` hook sets on the instance run and kept, a form
    `clean()` skipping `super().clean()`, a disabled field's kept column sent or omitted
    and a refused column the form declares no field for answered after `is_valid()`
    (`examples/fakeshop/test_query/test_form_update_hooks_api.py::test_an_unstorable_date_a_clean_method_sets_is_refused_beside_the_forms_errors`,
    `examples/fakeshop/test_query/test_form_omitted_values_api.py::test_a_disabled_lossy_date_field_keeps_the_stored_datetime`,
    `examples/fakeshop/test_query/test_form_update_hooks_api.py::test_a_refused_column_without_a_form_field_is_answered_after_is_valid`,
    `examples/fakeshop/test_query/test_decimal_writes_api.py::test_form_decimal_the_database_cannot_hold_is_refused_before_its_uniqueness_check`,
    `examples/fakeshop/test_query/test_form_construction_api.py::test_empty_text_over_a_unique_column_is_stored_as_null`,
    `examples/fakeshop/test_query/test_form_construction_api.py::test_empty_text_beside_a_row_holding_null_fails_the_uniqueness_null_fails`,
    `examples/fakeshop/test_query/test_form_construction_api.py::test_empty_text_fails_the_check_constraint_null_fails`,
    `examples/fakeshop/test_query/test_form_update_hooks_api.py::test_model_validation_overrides_run_once_with_the_refused_column_excluded`,
    `examples/fakeshop/test_query/test_form_update_hooks_api.py::test_a_validate_unique_a_get_form_hook_sets_on_the_instance_runs_and_is_kept`,
    `examples/fakeshop/test_query/test_form_update_hooks_api.py::test_a_form_clean_skipping_super_still_refuses_the_unstorable_value`),
    live over the unique columns of `UniqueScalarSpecimen`, an `amount` SQLite would store
    past its digits included
    (`examples/fakeshop/test_query/test_scalars_mutation_api.py::test_value_a_uniqueness_check_would_bind_is_the_field_error`,
    `examples/fakeshop/test_query/test_scalars_mutation_api.py::test_form_decimal_postgresql_numeric_endpoint_under_a_conditional_constraint`);
    a date check whose year the activated zone (with none activated, `TIME_ZONE`)
    cannot bound answered as the date field's
    `invalid` error, the validated fields' on an update omitting it, and duration text
    past `timedelta`'s range as `forms.DurationField`'s `overflow` error, live, sync and
    async
    (`examples/fakeshop/test_query/test_dated_entry_writes_api.py::test_year_the_current_time_zone_cannot_bound_is_the_field_error`,
    `examples/fakeshop/test_query/test_dated_entry_writes_api.py::test_year_the_default_time_zone_cannot_bound_is_the_field_error`,
    `examples/fakeshop/test_query/test_dated_entry_writes_api.py::test_update_omitting_a_stored_unbounded_year_is_the_validated_fields_error`,
    `examples/fakeshop/test_query/test_dated_entry_writes_api.py::test_span_text_no_timedelta_holds_is_the_field_error`,
    `examples/fakeshop/test_query/test_dated_entry_writes_api.py::test_async_write_answers_the_same_errors`);
    and a form `clean()`'s own `OverflowError`, any other exception and a plain form's
    propagating
    (`examples/fakeshop/test_query/test_form_update_hooks_api.py::test_an_exception_a_form_clean_raises_reaches_the_client_as_raised`,
    `tests/forms/test_resolvers.py::test_an_overflow_inside_a_plain_form_s_is_valid_propagates`);
    **the `get_form_kwargs` / `get_form` hook** — a `get_form_kwargs` override leaves the
    generated input class unchanged
    (`tests/forms/test_resolvers.py::test_construction_hook_does_not_change_the_generated_input_class_identity`);
    one injecting `user` and one scoping a `ModelChoiceField.queryset` are live
    (`examples/fakeshop/test_query/test_products_api.py::test_create_stamped_item_via_form_get_form_kwargs_injects_user`,
    `examples/fakeshop/test_query/test_form_construction_api.py::test_request_scoped_form_queryset_controls_relation_acceptance`); **an omitted
    many-to-many** — what a receiver or the form's `save()` links stays, sync and async, at
    several sizes, by any key and through a custom through model
    (`examples/fakeshop/test_query/test_form_update_hooks_api.py::test_update_omitting_a_many_to_many_keeps_what_a_receiver_adds_to_it`,
    `examples/fakeshop/test_query/test_form_update_hooks_api.py::test_update_omitting_a_many_to_many_leaves_its_through_rows_alone`),
    a value consumer code gives it is written, the stored members included
    (`examples/fakeshop/test_query/test_form_update_hooks_api.py::test_update_writes_a_many_to_many_value_consumer_code_gives_an_omitted_field`),
    and the model and serializer flavors answer alike
    (`examples/fakeshop/test_query/test_library_api.py::test_update_book_keeps_a_genre_a_receiver_adds_only_when_genres_is_omitted_over_http`);
    **partial-update disabled omitted fields at the unit tier** — omitted scalar / FK / M2M
    preserved from the located instance (an omitted FK keyed by the pk over `Book.shelf` cleans its stored
    pk, one keyed by another column than the stored `to_field` cleans the related row's
    key, a dangling one is `invalid_choice`), omitted file preserved via the bound form's
    `initial` and a hook's upload or clear key read, a consumer `initial=`, a hook's
    widget parts, a hook dropping an omitted key (nothing changes), a widget reading
    another key, a `Model.clean()` error keyed to an omitted field, a form `clean()`
    reading an omitted field's stored value, `Meta.error_messages` and a `validate_unique`
    override on a sent-and-omitted collision, two consecutive updates through one
    mutation, a consumer field refusing its Python initial (raises), a
    **required extra non-model field omitted → required error** while an optional one
    may be omitted), and `unique_item_per_category` validating on a one-field
    change; the **plain-form `ok` + `errors` payload** and the `perform_mutate(self,
    form, info)` default (calls `form.save()` if present, else no-op;
    `tests/forms/test_sets.py::test_plain_form_default_perform_mutate_calls_form_save`) + a
    consumer override, live
    (`examples/fakeshop/test_query/test_form_construction_api.py::test_perform_mutate_override_runs_once_after_successful_validation`);
    the visibility-scoped `update` locate (hidden row → not-found), live
    (`examples/fakeshop/test_query/test_products_api.py::test_update_item_via_form_visibility_scoped_hidden_private_row_is_not_found`);
    write-auth denial vs success, live
    (`examples/fakeshop/test_query/test_products_api.py::test_create_item_via_form_missing_model_perm_is_denied_no_write`,
    `examples/fakeshop/test_query/test_products_api.py::test_create_item_via_form_happy_path`);
    sync + async (the async path runs the body in one
    `sync_to_async(thread_sensitive=True)` call); the
    [`SyncMisuseError`][glossary-syncmisuseerror] async-hook-from-sync path; the G2
    re-fetch plan-shape (`select_related` / `prefetch_related` kept, no `.only(...)`
    introduced): `tests/forms/test_resolvers.py::test_modelform_refetch_keeps_select_related_and_introduces_no_projection`.
  - [`tests/mutations/test_fields.py`][test-mutations] — the
    [`DjangoMutationField`][glossary-djangomutationfield] target check accepts a
    `DjangoModelFormMutation` and the plain-form flavor
    ([Decision 5](#decision-5--public-surface-djangoformmutation--djangomodelformmutation-exported-from-the-root)).
- **Exact-value ids (live).**
  `examples/fakeshop/test_query/test_write_id_exact_value_api.py::test_a_collation_only_id_names_no_row_at_a_write_site`
  — the `formUpdate*` `id` and the form relation ids (single, many-to-many, `to_field`,
  `relay.NodeID` column, raw key) equal to a SQLite `NOCASE` key only through the
  collation answer as an absent id does, sync and async.
- **Cross-cutting.** The full suite is green at the 100% coverage gate
  (`fail_under = 100`); the `036` model-driven mutation surface and the read side keep
  their contracts.

## Doc updates

- **GLOSSARY** ([`docs/GLOSSARY.md`][glossary]):
  [`DjangoFormMutation`][glossary-djangoformmutation] /
  [`DjangoModelFormMutation`][glossary-djangomodelformmutation] carry the shipped
  contract — the `Meta.form_class` surface, the form-derived input, the `form.errors`
  → [`FieldError`][glossary-fielderror-envelope] mapping, the `036` reuse. The
  `DjangoFormMutation` entry states the sibling shape
  ([Decision 6](#decision-6--base-class-strategy-djangomodelformmutation-rides-the-djangomutation-base-the-plain-form-is-the-model-less-sibling)):
  only `DjangoModelFormMutation` subclasses `DjangoMutation` (returns the post-save
  object in the uniform `node` / `result` slot), while the plain `DjangoFormMutation`
  is a model-less sibling accepted by the generalized mutation-field family, returning
  the pinned `ok: Boolean!` + `errors: [FieldError!]!` payload (no object slot). Both
  symbols are in **Public exports**, the **Index**, and the **Mutations**
  browse-by-category row.
- **Package docs**: [`docs/README.md`][docs-readme] / [`README.md`][readme] list form
  mutations; [`GOAL.md`][goal] criterion 6 names the `ModelForm` flavor;
  [`TODAY.md`][today] notes the products `ModelForm` write surface;
  [`docs/TREE.md`][tree] carries the `forms/` / [`tests/forms/`][test-forms] summary
  lines (rendered from the module docstrings).

## Risks and open questions

Every question the form flavor raised is answered by a Decision above; the
deliberation, including the `Meta.return_field_name` tension, is in the rationale
companion under [Risks and open questions][rationale-risks].

## Out of scope (explicitly tracked elsewhere)

- **DRF serializer mutations** ([`SerializerMutation`][glossary-serializermutation])
  — the sibling flavor in
  [`django_strawberry_framework/rest_framework/`][rest-framework-package]; it reuses the
  same [`FieldError` envelope][glossary-fielderror-envelope] and a serializer-field
  converter, not the form converter.
- **Auth mutations** ([Auth mutations][glossary-auth-mutations]) — the sibling flavor in
  [`django_strawberry_framework/auth/mutations.py`][auth-mutations].
- **The ergonomic `TestClient` / `AsyncTestClient` helper** —
  [`TestClient`][glossary-testclient] in
  [`django_strawberry_framework/testing/`][testing-package]. File-field correctness is
  the form flavor's own: the `forms.FileField` / `forms.ImageField` →
  [`Upload`][glossary-upload-scalar] typing **and** the runtime `data=` / `files=`
  decode split + `form_class(data=, files=, instance=)` construction, proven by a raw
  `django.test.Client` multipart live test (Slice 4,
  [Decision 8](#decision-8--resolver-pipeline-instantiate--is_valid--formerrors--save--optimizer-re-fetch--payload)).
- **Form `delete`** — not shipped; the model-driven
  [`DjangoMutation`][glossary-djangomutation] (`Meta.operation = "delete"`) covers
  deletion ([Decision 10](#decision-10--operations-create--update-for-the-modelform-no-form-delete)).
- **Field-level read gates** ([`FieldSet`][glossary-fieldset] /
  [Per-field permission hooks][glossary-per-field-permission-hooks]) — composing on top
  of (not replacing) write authorization.
- **A new `DjangoType` `Meta` key or settings key**
  ([Decision 13](#decision-13--finalization-seam-reuse-the-mutation-phase-25-bind-no-deferred_meta_keys-change)).

## Definition of done

The completion contract.

**Spec + companion CSV**

1. `docs/SPECS/spec-038-form_mutations-0_0_12.md` and its companion
   `appx/spec-038-form_mutations-0_0_12-terms.csv` exist;
   `uv run python scripts/check_spec_glossary.py --spec docs/SPECS/spec-038-form_mutations-0_0_12.md`
   reports `OK: <N> terms`.

**Slice 1 — form-field converter + form-derived input**

2. [`forms/converter.py`][forms-converter] ships `convert_form_field` (every
   supported form-field class → its Strawberry annotation + required-ness — including
   `JSONField` → `strawberry.scalars.JSON` on its own row, and the three-case
   `NullBooleanField` requiredness rule single-sited in `form_field_required` — reusing
   the read-side [scalar][glossary-scalar-field-conversion] /
   [choice-enum][glossary-choice-enum-generation] /
   [`Upload`][glossary-upload-scalar] converters where overlapping; a choice field
   admitting fewer of its column's values publishes the generated enum of the values it
   admits, and a field whose input shape disagrees with its column, a `MultipleChoiceField`
   over a single-value column without choices or a built-in single-value field over an
   `ArrayField`,
   is typed as the same field off-column, with a create- and update-build warning, as is a
   built-in single-value field over a `JSONField` listing no choices, without one) with a
   **fail-loud
   dispatch — no base-`forms.Field` catch-all**: a bare `forms.Field` → `str` (exact
   special case), a known subclass maps via MRO, but a custom `forms.Field` subclass
   hits the **raising** default → [`ConfigurationError`][glossary-configurationerror]
   — and imports the four `kind` constants from
   [`utils/inputs.py`][utils-inputs], which defines them.
   [`forms/inputs.py`][forms-inputs] records, per generated input field, the shared
   [`utils/inputs.py`][utils-inputs]`::InputFieldSpec` the resolver consults at decode
   (`category_id` / `categoryId` → `category` / `relation_single`; an `Upload` field
   flagged `file`), and builds **both** the form-derived `<FormClass>Input`
   (create, `field.required` requiredness) and `<FormClass>PartialInput` (update;
   model-backed fields optional, **a required non-model extra field still required**)
   from **`form_class.base_fields`** (no instantiation — kwarg-requiring forms work;
   overridable `get_form_fields()`), under the `036`-parallel **shape identity**
   `(form_class, operation kind, effective field set, basis content identity)` — the
   operation component is the `DjangoModelFormMutation` verb or the plain `"form"`
   sentinel, and the fourth component is
   `forms/inputs.py::_form_basis_content_identity` (each basis field's dispatch type,
   decode kind, requiredness, queryset model when it has one and narrowed choice values) — with canonical /
   shape-derived names, dedupe (fields in basis order), and a finalize-time **collision
   [`ConfigurationError`][glossary-configurationerror]** for two distinct shapes on one
   name (incl. different forms sharing a `__name__`, which always collide);
   `Meta.fields` / `Meta.exclude` are normalized + fail-loud against
   `form_class.base_fields` (bare string / duplicate / unknown name / empty set →
   `ConfigurationError`), and a narrowing that drops a required form field
   **raises** — any required field on `create`, a required **column-less** field on
   `update` — unless `get_form_kwargs` / `get_form` is overridden; a field the operation
   binds whose kind disagrees with its column's, other than a scalar field over a relation
   column, **raises**; all materialized as module
   globals ([Decision 7](#decision-7--form-field--strawberry-input-mapping-the-form-is-the-input-source-of-truth)).

**Slice 2 — the two base classes**

3. [`mutations/sets.py`][mutations-sets] carries the class-creation validation as
   the overridable `DjangoMutation._validate_meta(meta)` beside the
   `build_input` / `input_type_name` / `input_module_path` / `resolve_sync` /
   `resolve_async` seams (each model-defaulted);
   [`forms/sets.py`][forms-sets] ships `DjangoModelFormMutation` (subclasses
   [`DjangoMutation`][glossary-djangomutation], overriding
   [`_resolve_model`][spec-036] → `Meta.form_class._meta.model`, `_validate_meta`,
   `build_input`, `input_type_name` and `input_module_path`, and pointing the inherited
   `resolve_sync` at the form pipeline through `_resolver_module` / `_resolver_entry`) and
   `DjangoFormMutation` (the model-less sibling — the shared metaclass over its own declaration
   registry + `bind_form_mutations()` wired into [`types/finalizer.py`][types-finalizer]'s
   phase-2.5 window, with a `registry.clear()` co-clear). The form-flavor
   `_validate_meta` override enforces the matrix (missing `form_class`; **a
   `ModelForm` on the plain `DjangoFormMutation` base rejected naming
   `DjangoModelFormMutation`**, and a non-`ModelForm` on `DjangoModelFormMutation`
   rejected — validated **before** `_resolve_model`; `ModelForm`-with-no-model;
   **`operation` split by base** — `DjangoModelFormMutation` validates `∈ {"create",
   "update"}` (reject `"delete"`), plain `DjangoFormMutation` **rejects any
   `Meta.operation`** and uses the `"form"` shape sentinel; `form_class` a known
   key; mutually exclusive / normalized / fail-loud `fields` / `exclude`;
   unknown key → [`ConfigurationError`][glossary-configurationerror]); the model
   flavor's seam defaults validate + bind its model-column input;
   [`DEFERRED_META_KEYS`][types-base] / `ALLOWED_META_KEYS` carry no form key; both
   symbols export from [`__init__.py`][init]
   ([Decision 5](#decision-5--public-surface-djangoformmutation--djangomodelformmutation-exported-from-the-root)
   / [Decision 6](#decision-6--base-class-strategy-djangomodelformmutation-rides-the-djangomutation-base-the-plain-form-is-the-model-less-sibling)
   / [Decision 13](#decision-13--finalization-seam-reuse-the-mutation-phase-25-bind-no-deferred_meta_keys-change)).

**Slice 3 — resolver pipeline + field exposure**

4. [`forms/resolvers.py`][forms-resolvers] runs the locate → authorize → decode →
   `is_valid()` → write → re-fetch → payload pipeline (sync + async, one
   `transaction.atomic()` / one `sync_to_async(thread_sensitive=True)`), **authorizing
   before the decode** so an unauthorized caller cannot probe relation visibility.
   Decode produces a **form-field-keyed** `provided_data` over the shared
   `decode_visible_relation` spine (an M2M list over the batched
   `decode_visible_relation_ids`, one visibility query per list): every relation id — `GlobalID`
   *or* **raw pk** — is type-checked, resolved to the **visible** object through the
   related primary `DjangoType.get_queryset` (both branches), and converted by
   `to_field_name`
   (`obj.serializable_value(field.to_field_name)`, or `obj.pk` when the field sets
   none; a field that is no model-choice field takes the key the relation stores) before
   landing under the form field name; a hidden target, a visible one
   whose stored `to_field` key is `NULL`, or one an id matches only through the key
   column's collation (pinned live by
   `examples/fakeshop/test_query/test_write_id_exact_value_api.py::test_a_collation_only_id_names_no_row_at_a_write_site`),
   → field-keyed `FieldError`; a `to_field_name`
   that is not `pk` or a concrete field of the target unique on its own is a schema-build
   `ConfigurationError` on any field the operation binds (every declared field for an
   update) + a **separate `provided_files`** (uploaded `Upload` values, never in
   `data=`); construction goes through the overridable `get_form_kwargs(info, *, data,
   files, instance=None)` hook — `create` builds `form_class(**get_form_kwargs(…,
   data=provided_data, files=provided_files))`, `update` builds
   `form_class(**get_form_kwargs(…, instance=<located row>))` over the same provided
   data (a `forms.JSONField` sent a value binds its `prepare_value` of that value) and
   disables every field of the form's full declared field set the input omitted and
   nothing bound (a file field excepted), so
   Django cleans its initial, the stored value — so omitted scalar / FK / M2M / file
   values are preserved (a scalar as stored, not as the form field cleans it) and
   `unique_item_per_category` validates on a one-field change. The built form's data is
   re-keyed under the keys each field's widget reads (`form.add_prefix`, and a
   `MultiWidget`'s or `SplitArrayWidget`'s own keys, a split list padded to `size`), a list
   longer than a `SplitArrayWidget`'s `size` being that field's `max_length` error before
   `is_valid()` and a `MultiWidget`'s `decompress` answering no list a
   `ConfigurationError` before `is_valid()`, nothing written, while a datetime
   `SplitDateTimeWidget.decompress` cannot convert to the current time zone's wall clock is
   that field's `invalid` error. `form.errors` maps
   onto the [`FieldError` envelope][glossary-fielderror-envelope] (each form field keyed
   to its input name, `NON_FIELD_ERRORS` → `"__all__"`, via the reused
   `validation_error_to_field_errors(ValidationError(form.errors.as_data()), key_map)`); **the write is wrapped by the `036` `save_or_field_errors`
   save-time mapper** (`forced_save_or_field_errors` on a `ModelForm` update) (no top-level error on a save-time race or a consumer save-time
   `ValidationError`), and
   a `ModelForm` save refused over a `null=False` column cleaned to a value
   it cannot store (`None`, or `""` on a column that stores no empty string: a non-text choice column, an `ArrayField`) returns that column's
   field-keyed `null` error, every such column of the row, when the refused save's own
   exception is one of them refusing its value as its preparation sends it (another
   column's own exception raised inside the save propagates or maps as raised), as does, before the save, an explicit `null` its own form
   field cleaned to a value such a `null=False` column stores (`False`, `""`), while the
   same cleaning on a `null=True` column (a text column's `""` kept, a numeric, temporal
   or UUID column's `""` and a consumer `ModelChoiceField`'s row over a foreign key
   included) of an explicit `null`, or of a create's omission of a
   column with no `default` (nothing bound under any key the field's widget reads), stores
   `NULL` (a model `clean()`'s value written), a `""`
   consumer code sets on such a column answering the column's own `to_python` refusal
   (code `invalid`) where it raises one, and an update omitting a column (a foreign key's
   included) keeps its stored value, `NULL` included, where the form field's own cleaning would rewrite it (as does a `disabled`
   field's column, sent or omitted, microseconds included; a consumer hook's,
   `clean_<field>`'s, form `clean()`'s or model `clean()`'s value written, except a
   `clean_<field>`'s, form `clean()`'s or model `clean()`'s value
   equal to that cleaning, which keeps the stored value, and a hook's rebound
   instance's own value written);
   the `ModelForm` payload object is re-fetched through the
   `036` optimizer path (G2: `select_related` / `prefetch_related` kept, no
   [`.only(...)`][glossary-only-projection] introduced); the **plain `DjangoFormMutation`
   returns the pinned `ok: Boolean!` + `errors: [FieldError!]!` payload** with
   `perform_mutate(self, form, info)` (default `form.save()`-if-present else no-op);
   [`mutations/fields.py`][mutations-fields]'s
   [`DjangoMutationField`][glossary-djangomutationfield] is generic along three axes
   (target check, `_resolve` dispatch → `mutation_cls.resolve_sync` /
   `resolve_async`, and the `data:` lazy-ref → `mutation_cls.input_type_name` +
   `input_module_path`), so it exposes both flavors through their own pipelines
   ([Decision 5](#decision-5--public-surface-djangoformmutation--djangomodelformmutation-exported-from-the-root)
   / [Decision 8](#decision-8--resolver-pipeline-instantiate--is_valid--formerrors--save--optimizer-re-fetch--payload)
   / [Decision 9](#decision-9--optimizer-composition-the-modelform-payload-re-fetch-rides-the-spec-036-g2-path)).
   A valid `ModelForm` holding a value the database cannot store, a decimal its column's
   own validators accept that PostgreSQL's `numeric` cannot hold or that SQLite stores as a
   value a bounded column cannot read back included, answers the field's `invalid` error
   before the save, with nothing written, and inside `is_valid()`
   before model validation converts it or a uniqueness or constraint check binds it in a
   query, beside the form's other errors; a date check whose year the current time zone
   cannot bound is the date field's `invalid` error
   ([Decision 8](#decision-8--resolver-pipeline-instantiate--is_valid--formerrors--save--optimizer-re-fetch--payload)).

**Slice 4 — products live form surface**

5. Products exposes `DjangoModelFormMutation`s (create + update over `Item`) and
   plain `DjangoFormMutation`s, and [`test_products_api.py`][test-products-api]
   (seeded via `seed_data` / `create_users`) proves the create / update happy paths,
   `categoryId` validating through the form's `category` field, **a hidden-`Category`
   `GlobalID` → field-keyed `FieldError`** (the relation-visibility invariant),
   **partial-update preservation** (a `name`-only update preserves
   `category` / `description`, and `unique_item_per_category` fires on a one-field
   change), the `form.errors` envelope (field-level + the `unique_item_per_category`
   `"__all__"` case), write authorization, the visibility-scoped `update`, **a raw
   `django.test.Client` multipart upload to a form-backed `Upload` field** (the
   file-routing contract), **a write-time `IntegrityError` returning the
   `FieldError` envelope**, **a `get_form_kwargs` override injecting `user`** for a
   kwarg-requiring form, and the plain `Form` mutation's **success** (`ok: true`),
   validation-failure and deny-by-default shapes
   ([Decision 12](#decision-12--live-coverage-products-grows-a-modelform-and-a-plain-form-mutation)).

**Cross-cutting**

6. The full suite is green at the 100% coverage gate (`fail_under = 100`); the `036`
   model-driven mutation surface and the read side keep their contracts.

**Slice 5 — docs**

7. [`docs/GLOSSARY.md`][glossary] carries
   [`DjangoFormMutation`][glossary-djangoformmutation] /
   [`DjangoModelFormMutation`][glossary-djangomodelformmutation] as shipped (with
   Public-exports + Index + Mutations-category rows); [`docs/README.md`][docs-readme] /
   [`README.md`][readme] list form mutations; [`GOAL.md`][goal] / [`TODAY.md`][today] /
   [`docs/TREE.md`][tree] reflect the flavor. The two public symbols
   (`DjangoFormMutation`, `DjangoModelFormMutation`) are in `__all__` and the export
   pin.

<!-- LINK DEFINITIONS -->

<!-- Root -->
[agents]: ../../AGENTS.md
[contributing]: ../../CONTRIBUTING.md
[goal]: ../../GOAL.md
[kanban]: ../../KANBAN.md
[pyproject]: ../../pyproject.toml
[readme]: ../../README.md
[start]: ../../START.md
[today]: ../../TODAY.md

<!-- docs/ -->
[docs-readme]: ../README.md
[glossary]: ../GLOSSARY.md
[glossary-apply_cascade_permissions]: ../GLOSSARY.md#apply_cascade_permissions
[glossary-auth-mutations]: ../GLOSSARY.md#auth-mutations
[glossary-choice-enum-generation]: ../GLOSSARY.md#choice-enum-generation
[glossary-configurationerror]: ../GLOSSARY.md#configurationerror
[glossary-cross-subsystem-invariants]: ../GLOSSARY.md#cross-subsystem-invariants
[glossary-djangoformmutation]: ../GLOSSARY.md#djangoformmutation
[glossary-djangomodelformmutation]: ../GLOSSARY.md#djangomodelformmutation
[glossary-djangomodelpermission]: ../GLOSSARY.md#djangomodelpermission
[glossary-djangomutation]: ../GLOSSARY.md#djangomutation
[glossary-djangomutationfield]: ../GLOSSARY.md#djangomutationfield
[glossary-djangonodefield]: ../GLOSSARY.md#djangonodefield
[glossary-djangooptimizerextension]: ../GLOSSARY.md#djangooptimizerextension
[glossary-djangoschema]: ../GLOSSARY.md#djangoschema
[glossary-djangotype]: ../GLOSSARY.md#djangotype
[glossary-fielderror-envelope]: ../GLOSSARY.md#fielderror-envelope
[glossary-fieldset]: ../GLOSSARY.md#fieldset
[glossary-filterset]: ../GLOSSARY.md#filterset
[glossary-finalize_django_types]: ../GLOSSARY.md#finalize_django_types
[glossary-get_queryset-visibility-hook]: ../GLOSSARY.md#get_queryset-visibility-hook
[glossary-input-type-generation]: ../GLOSSARY.md#input-type-generation
[glossary-metaexclude]: ../GLOSSARY.md#metaexclude
[glossary-metafields]: ../GLOSSARY.md#metafields
[glossary-metamodel]: ../GLOSSARY.md#metamodel
[glossary-metaprimary]: ../GLOSSARY.md#metaprimary
[glossary-only-projection]: ../GLOSSARY.md#only-projection
[glossary-orderset]: ../GLOSSARY.md#orderset
[glossary-per-field-permission-hooks]: ../GLOSSARY.md#per-field-permission-hooks
[glossary-scalar-field-conversion]: ../GLOSSARY.md#scalar-field-conversion
[glossary-serializermutation]: ../GLOSSARY.md#serializermutation
[glossary-syncmisuseerror]: ../GLOSSARY.md#syncmisuseerror
[glossary-testclient]: ../GLOSSARY.md#testclient
[glossary-upload-scalar]: ../GLOSSARY.md#upload-scalar
[tree]: ../TREE.md

<!-- docs/SPECS/ -->
[rationale-d10]: appx/spec-038-form_mutations-0_0_12-rationale.md#decision-10--operations-create--update-for-the-modelform-no-form-delete
[rationale-d11]: appx/spec-038-form_mutations-0_0_12-rationale.md#decision-11--write-authorization-reuse-the-036-seam-djangomodelpermission-for-the-modelform-explicit-classes-for-the-plain-form
[rationale-d12]: appx/spec-038-form_mutations-0_0_12-rationale.md#decision-12--live-coverage-products-grows-a-modelform-and-a-plain-form-mutation
[rationale-d13]: appx/spec-038-form_mutations-0_0_12-rationale.md#decision-13--finalization-seam-reuse-the-mutation-phase-25-bind-no-deferred_meta_keys-change
[rationale-d14]: appx/spec-038-form_mutations-0_0_12-rationale.md#decision-14--this-card-owns-the-0012-version-bump
[rationale-d1]: appx/spec-038-form_mutations-0_0_12-rationale.md#decision-1--spec-filename-and-canonical-naming
[rationale-d2]: appx/spec-038-form_mutations-0_0_12-rationale.md#decision-2--card-scope-boundary-the-two-form-flavors-ship-serializer--auth-stay-out-the-frozen-036-contracts-are-reused-unchanged
[rationale-d3]: appx/spec-038-form_mutations-0_0_12-rationale.md#decision-3--class-meta-surface-not-graphenes-mutationoptions
[rationale-d4]: appx/spec-038-form_mutations-0_0_12-rationale.md#decision-4--module-and-test-locations-forms-subpackage-mirroring-mutations
[rationale-d5]: appx/spec-038-form_mutations-0_0_12-rationale.md#decision-5--public-surface-djangoformmutation--djangomodelformmutation-exported-from-the-root
[rationale-d6]: appx/spec-038-form_mutations-0_0_12-rationale.md#decision-6--base-class-strategy-djangomodelformmutation-rides-the-djangomutation-base-the-plain-form-is-the-model-less-sibling
[rationale-d7]: appx/spec-038-form_mutations-0_0_12-rationale.md#decision-7--form-field--strawberry-input-mapping-the-form-is-the-input-source-of-truth
[rationale-d8]: appx/spec-038-form_mutations-0_0_12-rationale.md#decision-8--resolver-pipeline-instantiate--is_valid--formerrors--save--optimizer-re-fetch--payload
[rationale-d9]: appx/spec-038-form_mutations-0_0_12-rationale.md#decision-9--optimizer-composition-the-modelform-payload-re-fetch-rides-the-spec-036-g2-path
[rationale-risks]: appx/spec-038-form_mutations-0_0_12-rationale.md#risks-and-open-questions
[spec-010]: spec-010-foundation-0_0_4.md
[spec-027]: spec-027-filters-0_0_8.md
[spec-028]: spec-028-orders-0_0_8.md
[spec-034]: spec-034-permissions-0_0_10.md
[spec-035]: spec-035-optimizer_hardening-0_0_10.md
[spec-036]: spec-036-mutations-0_0_11.md
[spec-037]: spec-037-upload_file_image_mapping-0_0_11.md
[spec-038-rationale]: appx/spec-038-form_mutations-0_0_12-rationale.md
[spec-051]: spec-051-input_field_naming-0_0_15.md

<!-- docs/builder/ -->

<!-- django_strawberry_framework/ -->
[auth-mutations]: ../../django_strawberry_framework/auth/mutations.py
[forms-converter]: ../../django_strawberry_framework/forms/converter.py
[forms-init]: ../../django_strawberry_framework/forms/__init__.py
[forms-inputs]: ../../django_strawberry_framework/forms/inputs.py
[forms-resolvers]: ../../django_strawberry_framework/forms/resolvers.py
[forms-sets]: ../../django_strawberry_framework/forms/sets.py
[init]: ../../django_strawberry_framework/__init__.py
[mutations-fields]: ../../django_strawberry_framework/mutations/fields.py
[mutations-inputs]: ../../django_strawberry_framework/mutations/inputs.py
[mutations-operations]: ../../django_strawberry_framework/mutations/operations.py
[mutations-permissions]: ../../django_strawberry_framework/mutations/permissions.py
[mutations-resolvers]: ../../django_strawberry_framework/mutations/resolvers.py
[mutations-sets]: ../../django_strawberry_framework/mutations/sets.py
[registry]: ../../django_strawberry_framework/registry.py
[rest-framework-package]: ../../django_strawberry_framework/rest_framework/
[testing-package]: ../../django_strawberry_framework/testing/
[types-base]: ../../django_strawberry_framework/types/base.py
[types-converters]: ../../django_strawberry_framework/types/converters.py
[types-finalizer]: ../../django_strawberry_framework/types/finalizer.py
[utils-errors]: ../../django_strawberry_framework/utils/errors.py
[utils-inputs]: ../../django_strawberry_framework/utils/inputs.py
[utils-narrowing]: ../../django_strawberry_framework/utils/_narrowing.py
[utils-write-transaction]: ../../django_strawberry_framework/utils/write_transaction.py
[utils-write-values]: ../../django_strawberry_framework/utils/write_values.py
[write-mixins]: ../../django_strawberry_framework/write_mixins.py

<!-- tests/ -->
[test-forms]: ../../tests/forms/
[test-mutations]: ../../tests/mutations/

<!-- examples/ -->
[products-forms]: ../../examples/fakeshop/apps/products/forms.py
[products-schema]: ../../examples/fakeshop/apps/products/schema.py
[test-products-api]: ../../examples/fakeshop/test_query/test_products_api.py
[test-save-time-refused-row-api]: ../../examples/fakeshop/test_query/test_save_time_refused_row_api.py

<!-- scripts/ -->

<!-- .venv/ -->

<!-- External -->
[upstream-forms-converter]: ../../../django-graphene-filters/.venv/lib/python3.14/site-packages/graphene_django/forms/converter.py
[upstream-forms-mutation]: ../../../django-graphene-filters/.venv/lib/python3.14/site-packages/graphene_django/forms/mutation.py
[upstream-forms-types]: ../../../django-graphene-filters/.venv/lib/python3.14/site-packages/graphene_django/forms/types.py

# Spec: DRF serializer mutations — `SerializerMutation` on the DRF-shaped `class Meta` surface, reusing the shared `FieldError` envelope and the `DjangoMutation` foundation, with `djangorestframework` as a soft dependency

The **serializer-validated** write flavor on top of the model-driven mutation
foundation ([`spec-036`][spec-036]) and beside the form-validated flavor
([`spec-038`][spec-038]): one base — [`SerializerMutation`][glossary-serializermutation]
— declared through a nested `class Meta` (`Meta.serializer_class`, the DRF /
graphene-django shape, **not** graphene's `MutationOptions` /
`__init_subclass_with_meta__` / `ClientIDMutation` pattern). It is a Required
[`graphene-django`][upstream-serializer-mutation] parity item: graphene-django ships
`SerializerMutation` as the dominant write-side abstraction for the DRF migrant who
already encodes write validation in a `ModelSerializer`. [`GOAL.md`][goal] names DRF a
first-class migration source and its success-criterion 6 names the serializer flavor
(`class CreateCategoryFromSerializer(SerializerMutation): class Meta: serializer_class =
CategorySerializer`).

The flavor reuses the contracts [`spec-036`][spec-036] defines and
[`spec-038`][spec-038] also rides: the shared
[`errors: list[FieldError]`][glossary-fielderror-envelope] envelope (populated here
from `serializer.errors`; the envelope is **additive** — it carries the
default-empty `codes` / `path` members every write flavor populates,
[Decision 2](#decision-2--card-scope-boundary-the-serializer-flavor-ships-auth-stays-out-the-frozen-036-contracts-and-the-038-factory-are-reused-unchanged)),
the generated `<Name>Payload` wrapper with its uniform `node` / `result` object slot,
the [`DjangoMutationField`][glossary-djangomutationfield] exposure factory (generic
over the write family — see
[Decision 5](#decision-5--public-surface-serializermutation-exported-from-the-root-the-038-generalized-factory-reused)),
the write-authorization seam ([`DjangoModelPermission`][glossary-djangomodelpermission]
/ `Meta.permission_classes` / `check_permission`), and the overridable
[`_resolve_model`][spec-036] / `_validate_meta` / `build_input` / `input_type_name` /
`input_module_path` / `resolve_sync` / `resolve_async` seams ([`spec-036`][spec-036]
Decision 5, [`spec-038`][spec-038] Decision 6) through which the serializer flavor
supplies its model from `serializer_class.Meta.model` and its input from a
serializer-field converter. The serializer-specific machinery is a
`rest_framework/serializer_converter.py` DRF-field → Strawberry-input mapping, a
serializer pipeline (`is_valid()` → `serializer.errors` → `serializer.save()`) in place
of the model-construct + `full_clean()` heart of the [`spec-036`][spec-036] resolver,
and the **soft `djangorestframework` dependency** that lets the package import without
DRF installed
([Decision 12](#decision-12--soft-djangorestframework-dependency-and-the-100-coverage-strategy)).

Status: **SHIPPED (`0.0.13`)** — card [`DONE-039-0.0.13`][kanban]. The
[Slice checklist](#slice-checklist) stays unticked; the `Status:` line is the
completion source of truth. Slice 0 is the `djangorestframework` dev-dependency gate;
Slice 1 the DRF-field → Strawberry input mapping
([Decision 7](#decision-7--serializer-field--strawberry-input-mapping-the-serializer-is-the-input-source-of-truth));
Slice 2 the `SerializerMutation` base + `Meta` validation + the phase-2.5 bind
([Decision 5](#decision-5--public-surface-serializermutation-exported-from-the-root-the-038-generalized-factory-reused)
/
[Decision 6](#decision-6--base-class-strategy-serializermutation-rides-the-djangomutation-base-modelserializer-driven));
Slice 3 the resolver pipeline together with the products live serializer surface,
whose live `/graphql/` tests are the **primary** coverage harness (the
[`examples/fakeshop/test_query/README.md`][test-query-readme] #"Live-first, both verdicts, and the must-not." /
[`docs/TREE.md`][tree] #"Coverage priority." live-first mandate;
[Decision 8](#decision-8--resolver-pipeline-instantiate--is_valid--serializererrors--save--optimizer-re-fetch--payload)
/
[Decision 9](#decision-9--optimizer-composition-the-modelserializer-payload-re-fetch-rides-the-spec-036-g2-path)
/
[Decision 13](#decision-13--live-coverage-products-grows-a-modelserializer-mutation));
Slice 4 the docs.

Owner: package maintainer.

Related specs: [`spec-038-form_mutations-0_0_12.md`][spec-038] (the **structural
twin** — a write flavor subclassing the `036` base through the seams, with its own
field converter, input generator and resolver pipeline, reusing
[`DjangoMutationField`][glossary-djangomutationfield] — so `rest_framework/` mirrors
`forms/` module-for-module); [`spec-036-mutations-0_0_11.md`][spec-036] (the
foundation: the [`FieldError` envelope][glossary-fielderror-envelope], the
`<Name>Payload` uniform slot, the [`DjangoMutationField`][glossary-djangomutationfield]
factory, the [`DjangoModelPermission`][glossary-djangomodelpermission] write-auth seam,
and the [`_resolve_model`][spec-036] hook);
[`spec-037-upload_file_image_mapping-0_0_11.md`][spec-037] (the precedent for a
**soft dependency met at the test tier** — `pillow` in the dev group so the suite
covers `ImageField`, the posture
[Decision 12](#decision-12--soft-djangorestframework-dependency-and-the-100-coverage-strategy)
takes for `djangorestframework`; its [`Upload`][glossary-upload-scalar] scalar is the
input type a serializer `FileField` / `ImageField` maps to);
[`spec-034-permissions-0_0_10.md`][spec-034] (the [`get_queryset`][glossary-get_queryset-visibility-hook]
visibility hook the `update` locate composes with);
[`spec-027-filters-0_0_8.md`][spec-027] / [`spec-028-orders-0_0_8.md`][spec-028]
(the set-family subpackage layout / phase-2.5 binding / materialize-before-`Schema`
discipline `mutations/`, `forms/` and `rest_framework/` follow).

Each Decision's justification and rejected alternatives live in the rationale companion
[`docs/SPECS/appx/spec-039-serializer_mutations-0_0_13-rationale.md`][spec-039-rationale].

## Key glossary references

Skim these [`docs/GLOSSARY.md`][glossary] entries first — they anchor the
vocabulary used throughout the spec:

- [`SerializerMutation`][glossary-serializermutation] — the subject: a base consuming
  a DRF `ModelSerializer` via `Meta.serializer_class`, an input-type factory deriving
  the Strawberry input from the serializer's fields, a soft `rest_framework`
  dependency, and validation through the shared
  [`FieldError` envelope][glossary-fielderror-envelope]. It uses `Meta.operation`
  rather than graphene's `model_operations`, and the `id:`-decode locate rather than
  `lookup_field` ([Risks](#risks-and-open-questions)).
- [`DjangoMutation`][glossary-djangomutation] /
  [Input type generation][glossary-input-type-generation] /
  [`DjangoMutationField`][glossary-djangomutationfield] — the
  [`spec-036`][spec-036] foundation. The serializer flavor reuses the
  [`DjangoMutationField`][glossary-djangomutationfield] exposure factory (which
  accepts any member of the mutation family a declaration ledger records), the
  generated-payload lifecycle, and the [`DjangoMutation`][glossary-djangomutation]
  base outright; the input *generation*, by contrast, is **serializer-derived here**
  ([Decision 7](#decision-7--serializer-field--strawberry-input-mapping-the-serializer-is-the-input-source-of-truth)).
- [`DjangoFormMutation`][glossary-djangoformmutation] /
  [`DjangoModelFormMutation`][glossary-djangomodelformmutation] — the form flavor the
  serializer flavor is the structural twin of. `SerializerMutation` mirrors
  `DjangoModelFormMutation` almost exactly: both subclass
  [`DjangoMutation`][glossary-djangomutation] via [`_resolve_model`][spec-036], both
  return the post-save object in the uniform `node` / `result` slot, both derive their
  input from the validation object (the form's / serializer's fields) rather than the
  model columns, both compose `create` / `update` only (no `delete`). They share the
  relation-id visibility decode, the `IntegrityError` envelope mapper, and the
  construction-hook pattern
  ([Decision 6](#decision-6--base-class-strategy-serializermutation-rides-the-djangomutation-base-modelserializer-driven) /
  [Decision 8](#decision-8--resolver-pipeline-instantiate--is_valid--serializererrors--save--optimizer-re-fetch--payload)).
- [`FieldError` envelope][glossary-fielderror-envelope] — the shared error contract
  [`spec-036`][spec-036] defines, with the additive `codes` / `path` members. A
  serializer mutation
  maps `serializer.errors` (a `field → [messages]` dict, with DRF's
  `non_field_errors` / `api_settings.NON_FIELD_ERRORS_KEY` bucket) onto that one shared
  envelope, keying serializer-level errors to the same `"__all__"`
  sentinel `036` pinned
  ([Decision 8](#decision-8--resolver-pipeline-instantiate--is_valid--serializererrors--save--optimizer-re-fetch--payload)).
- [`DjangoModelPermission`][glossary-djangomodelpermission] — the default
  write-authorization class the `ModelSerializer` flavor inherits unchanged (the
  serializer's model resolves the `add` / `change` perm through the
  [`_resolve_model`][spec-036] override)
  ([Decision 11](#decision-11--write-authorization-reuse-the-036-seam-djangomodelpermission-for-the-modelserializer)).
- [`get_queryset` visibility hook][glossary-get_queryset-visibility-hook] /
  [`apply_cascade_permissions`][glossary-apply_cascade_permissions] — the visibility
  seam the `update` locate composes with: a `SerializerMutation` `update` binds the
  serializer to a row located through the target type's
  [`get_queryset`][glossary-get_queryset-visibility-hook], so a hidden row is
  not-found, never an existence leak — the same contract `036` / `038` `update` use
  ([Decision 8](#decision-8--resolver-pipeline-instantiate--is_valid--serializererrors--save--optimizer-re-fetch--payload)).
- [`DjangoOptimizerExtension`][glossary-djangooptimizerextension] /
  [`only()` projection][glossary-only-projection] — the post-save re-fetch
  cooperation. The payload's object is re-fetched and optimizer-planned for the
  response selection through the **same** `036` re-fetch path, so the
  [`spec-035`][spec-035] **G2** mutation gate (keep `select_related` /
  `prefetch_related`, introduce no `.only(...)`) comes for free
  ([Decision 9](#decision-9--optimizer-composition-the-modelserializer-payload-re-fetch-rides-the-spec-036-g2-path)).
- [`Meta.primary`][glossary-metaprimary] / [`Meta.model`][glossary-metamodel] /
  [`DjangoType`][glossary-djangotype] — the return-payload type resolves the
  serializer model's **primary** [`DjangoType`][glossary-djangotype] through the
  registry primary lookup, exactly as `036` / `038` do
  ([Decision 6](#decision-6--base-class-strategy-serializermutation-rides-the-djangomutation-base-modelserializer-driven)).
- [Scalar field conversion][glossary-scalar-field-conversion] /
  [Choice enum generation][glossary-choice-enum-generation] /
  [`Upload` scalar][glossary-upload-scalar] — the converters the serializer-field
  mapping reuses where a serializer field's type overlaps a Django column type (so a
  serializer-derived input field resolves to the same scalar / enum / `Upload` the
  read side and the `036` model-driven input use)
  ([Decision 7](#decision-7--serializer-field--strawberry-input-mapping-the-serializer-is-the-input-source-of-truth)).
- [`ConfigurationError`][glossary-configurationerror] /
  [`SyncMisuseError`][glossary-syncmisuseerror] — the validation / misuse exceptions
  the serializer flavor raises: `ConfigurationError` at serializer-mutation-class creation
  (missing `Meta.serializer_class`, a non-`Serializer` value, a `ModelSerializer`
  with no resolvable model) and at finalization (an unsupported serializer field), and
  `SyncMisuseError`
  when a sync serializer pipeline meets an `async def` target
  [`get_queryset`][glossary-get_queryset-visibility-hook] (the discipline `036` /
  `038` route through).
- [Auth mutations][glossary-auth-mutations] — the sibling flavor on the same
  envelope; named here to fix the out-of-scope boundary.
- [Cross-subsystem invariants][glossary-cross-subsystem-invariants] /
  [`FieldSet`][glossary-fieldset] / [Per-field permission hooks][glossary-per-field-permission-hooks]
  — the invariant a serializer mutation keeps (a `DjangoType` `Meta` key is
  promoted only when its subsystem applies it end-to-end). A serializer mutation adds
  **no** `DjangoType` `Meta` key, so [`DEFERRED_META_KEYS`][types-base] is untouched
  ([Decision 6](#decision-6--base-class-strategy-serializermutation-rides-the-djangomutation-base-modelserializer-driven)).
- [Relation handling][glossary-relation-handling] /
  [Relay Node integration][glossary-relay-node-integration] /
  [`DjangoNodeField`][glossary-djangonodefield] — the relation-decode substrate. The
  serializer relation decoder type- and visibility-checks each `PrimaryKeyRelatedField` /
  `ManyRelatedField` id — a `GlobalID` **or** a raw pk — against the relation's target
  model, reusing the same server-side [`DjangoNodeField`][glossary-djangonodefield] decode
  the `id:` `update` locate rides, across the FK / OneToOne / M2M shapes
  [Relation handling][glossary-relation-handling] spans
  ([Decision 8](#decision-8--resolver-pipeline-instantiate--is_valid--serializererrors--save--optimizer-re-fetch--payload)).
- [RELAY_GLOBALID_STRATEGY][glossary-relay_globalid_strategy] /
  [`Meta.globalid_strategy`][glossary-metaglobalid_strategy] — the registry-wide / per-type
  strategy fixing how the type-name slot of a Relay `GlobalID` is encoded, which the decoder
  reads as recorded at finalization; whether a relation id is a `GlobalID` or a raw pk follows
  from the target alone: a `GlobalID` when its primary [`DjangoType`][glossary-djangotype] is
  Relay-Node-shaped, a raw pk otherwise
  ([Decision 7](#decision-7--serializer-field--strawberry-input-mapping-the-serializer-is-the-input-source-of-truth)).
- [Scalar field conversion][glossary-scalar-field-conversion] /
  [Specialized scalar conversions][glossary-specialized-scalar-conversions] /
  [`BigInt` scalar][glossary-bigint-scalar] — the read-side scalar registries the
  serializer-field converter reuses where a serializer field overlaps a model column
  (`DecimalField` → `Decimal`, `UUIDField` → `uuid.UUID`, a `BigIntegerField`-backed
  field → [`BigInt`][glossary-bigint-scalar]) rather than re-deriving the scalar
  ([Decision 7](#decision-7--serializer-field--strawberry-input-mapping-the-serializer-is-the-input-source-of-truth)).
- [Definition-order independence][glossary-definition-order-independence] — the
  finalize-time, materialize-before-`Schema` discipline the serializer-input bind rides:
  `SerializerMutation` registers at class creation and its inputs materialize during
  `bind_mutations()` at [`finalize_django_types`][glossary-finalize_django_types]
  phase 2.5 ([Decision 6](#decision-6--base-class-strategy-serializermutation-rides-the-djangomutation-base-modelserializer-driven)).

Project conventions that shape the flavor:

- [`AGENTS.md`][agents] — the test-placement rule (package-internal serializer-converter
  / base / resolver mechanics under [`tests/rest_framework/`][test-rest-framework]
  mirroring source; live consumer behavior over `/graphql/` when a realistic request
  reaches it —
  [Decision 13](#decision-13--live-coverage-products-grows-a-modelserializer-mutation));
  the settings-keys-only-when-needed rule (the serializer flavor adds no settings key).
- [`START.md`][start] — "Meta classes on every consumer surface": the decisive rule
  for [Decision 3](#decision-3--class-meta-surface-not-graphenes-mutationoptions);
  also the behavior-from-`strawberry-graphql-django`, surface-from-`django-graphene-filters`
  + DRF rule (the serializer mutation is a graphene-django / DRF surface borrow on a
  Strawberry engine).
- [`CONTRIBUTING.md`][contributing] — the 100% coverage target (`fail_under = 100`);
  every converter branch, the `is_valid()` / `serializer.errors` paths, the `save()`
  path, **and the DRF-absent import guard** earn coverage in
  [`tests/rest_framework/`][test-rest-framework] plus the live products suite — which
  is exactly why DRF must be a dev-group dependency
  ([Decision 12](#decision-12--soft-djangorestframework-dependency-and-the-100-coverage-strategy)).
- [`docs/TREE.md`][tree] — the consumer-facing subpackage is
  `django_strawberry_framework/rest_framework/` (tests in
  [`tests/rest_framework/`][test-rest-framework]); the flavor's shared internals live
  where every write flavor reads them — `utils/converters.py`,
  [`utils/inputs.py`][utils-inputs], [`utils/querysets.py`][utils-querysets],
  [`write_mixins.py`][write-mixins], [`mutations/resolvers.py`][mutations-resolvers]
  — and the [Cross-flavor reuse and DRY obligations](#cross-flavor-reuse-and-dry-obligations)
  section lists them.
- [`GOAL.md`][goal] — success-criterion 6 ("Write mutations declaratively from
  `ModelForm`, `ModelSerializer`, or auto-generated `Input` types — one shared
  `errors: [FieldError!]!` envelope across every flavor"); the serializer flavor is
  criterion 6's `ModelSerializer` flavor.

## Slice checklist

**A dependency gate (Slice 0) plus four slices: serializer-field converter + input
generation (Slice 1), the base class (Slice 2), the resolver pipeline **+ the products
live serializer surface, together** (Slice 3), and docs (Slice 4).** Slices 1–2 are
package-internal; **Slice 3 pairs the resolver with its live consumer surface** — the
[`examples/fakeshop/test_query/README.md`][test-query-readme] #"Live-first, both verdicts, and the must-not."
live-first mandate, so the resolver's reachable lines are covered by a real
`/graphql/` request, not a package test.

- [ ] Slice 0 (dependency gate): the verified DRF floor.
  - [ ] **The floor** is a `djangorestframework` release that imports and runs
    **warning-free** across the [`django.yml`][django-workflow] CI matrix under
    [`pytest.ini`][pytest-ini]'s `filterwarnings = error`
    ([Decision 12](#decision-12--soft-djangorestframework-dependency-and-the-100-coverage-strategy)).
    The floor (`>=3.17.0`) is written in **five gated places that must agree**: the CI floor
    cell's pin in [`django.yml`][django-workflow] and the floor policy in
    `docs/builder/BUILD.md` (each held to the `pyproject.toml` pin, by
    `tests/test_ci_governance.py::test_every_floor_literal_in_the_django_workflow_is_its_pyproject_lower_bound`
    and
    `tests/test_workspace.py::test_the_floor_pins_are_the_points_build_md_and_the_ci_floor_cell_state`),
    the `[dependency-groups].dev` `djangorestframework>=3.17.0` pin in
    [`pyproject.toml`][pyproject], `django_strawberry_framework/utils/imports.py::DRF_FLOOR`
    (interpolated into the `rest_framework/` guard's **install hint**), and the
    `_HINT_SUBSTRING` literal re-typed in `tests/rest_framework/test_soft_dependency.py`.
    `tests/test_ci_governance.py::test_each_floor_constant_matches_its_pyproject_dependency_row`
    compares the constant to the pin and the absence tests match the hint against the
    literal.
    [Decision 12](#decision-12--soft-djangorestframework-dependency-and-the-100-coverage-strategy)
    records why the floor is `3.17.0`; it is the rationale, not a gated place.
  - [ ] **The dev dependency:** `djangorestframework` is in `[dependency-groups].dev`
    (NOT `[project].dependencies` — it stays a soft runtime dep) in
    [`pyproject.toml`][pyproject], resolved in `uv.lock`; [`pytest.ini`][pytest-ini]
    carries no DRF-origin `ignore::` line.
- [ ] Slice 1: DRF-field → Strawberry input mapping + the serializer-derived input
  generator (per
  [Decision 7](#decision-7--serializer-field--strawberry-input-mapping-the-serializer-is-the-input-source-of-truth)
  / [Decision 12](#decision-12--soft-djangorestframework-dependency-and-the-100-coverage-strategy))
  - [ ] [`rest_framework/serializer_converter.py`][rf-converter]: a
    `convert_serializer_field(field)` registry (the graphene-django
    [`convert_serializer_field`][upstream-serializer-converter] parity shape)
    returning the Strawberry annotation + required-ness for each supported DRF
    serializer-field class (`CharField` → `str`, `ChoiceField` → `str` *base* —
    a serializer-only `ChoiceField` is upgraded to a generated enum at the build site,
    `IntegerField` → `int`, `BooleanField` → `bool`, `FloatField` → `float`, `DecimalField` →
    `Decimal`, `DateField` / `DateTimeField` / `TimeField` → Python-native,
    `UUIDField` → `uuid.UUID`, `JSONField` → `strawberry.scalars.JSON`, `ListField` →
    `list[<scalar child>]` (scalar `child` only — a relation / nested-serializer `child`
    raises [`ConfigurationError`][glossary-configurationerror]; a single-value `ChoiceField`
    `child` is `str` *base*, upgraded to a list of the generated enum at the build site),
    `PrimaryKeyRelatedField` → the target's id,
    `PrimaryKeyRelatedField(many=True)` / `ManyRelatedField` → `list[<id>]`,
    `FileField` / `ImageField` → [`Upload`][glossary-upload-scalar]). **Fail-loud
    dispatch (mirroring [`forms/converter.py`][forms-converter]):** the registry is an
    MRO-walk over individually-registered classes with a **raising fallthrough** —
    **NOT** `functools.singledispatch` with the graphene-django
    `serializers.Field → String` catch-all, which would shadow the raise so every
    custom field silently became `String`; an unmapped `serializers.Field` subclass
    raises [`ConfigurationError`][glossary-configurationerror] naming the field and
    class. Where a serializer field maps to a Django column type the read side already
    converts (a `ModelSerializer` field over a `choices` column), reuse the
    [Scalar field conversion][glossary-scalar-field-conversion] /
    [Choice enum generation][glossary-choice-enum-generation] registry at the build
    site — keyed on the **backing `models.Field` resolved via the serializer field's
    `source`**, not its declared name — rather than re-deriving the scalar. Record, per
    generated input field, a `utils/inputs.py::InputFieldSpec` reverse-map entry
    (`input_attr` / `graphql_name` / `target_name` / `kind` / `source` / `related_model` /
    `key_attname` / `nested_specs` / `annotation_repr` / `required` / `description`; `kind ∈ {scalar, relation_single,
    relation_multi, file, nested_single, nested_multi}`) the resolver
    needs to build a payload keyed by the declared serializer field name —
    `categoryId` → `category`, a renamed `category_pk` (`source="category"`) → input
    `categoryPk` decoded back to `category_pk` (the record the form flavor uses,
    **plus the `source` axis**,
    [Decision 7](#decision-7--serializer-field--strawberry-input-mapping-the-serializer-is-the-input-source-of-truth)
    **Renamed fields**: omitted / one-segment `source` supported, dotted `source`
    rejected for every input or injected field of a serializer with a `Meta.model`, `source="*"`
    rejected at the root and every opted-in nested level for a field that can reach
    `validated_data`, a relation bound to its
    `attname` or to the `pk` alias of a relation key rejected, a field whose kind
    disagrees with the column it writes rejected). The whole module is
    behind the DRF soft-import guard
    ([Decision 12](#decision-12--soft-djangorestframework-dependency-and-the-100-coverage-strategy)).
  - [ ] [`rest_framework/inputs.py`][rf-inputs]: build **two** `@strawberry.input`
    classes from the **serializer's schema-time field set** — discovered via the
    overridable `get_serializer_for_schema()` classmethod (default: no-arg
    `serializer_class()`, read `.fields`; a serializer requiring constructor context
    overrides it to return a stable, request-independent field shape; a serializer whose
    field set varies per request must override it too, since the default turns only a
    `KeyError` from the `.fields` read into a
    [`ConfigurationError`][glossary-configurationerror], lets any other exception propagate
    and cannot see a variation that raises nothing —
    [Decision 7](#decision-7--serializer-field--strawberry-input-mapping-the-serializer-is-the-input-source-of-truth)) —
    narrowed by [`Meta.fields`][glossary-metafields] / [`Meta.exclude`][glossary-metaexclude], with `read_only` / `HiddenField`
    fields dropped from the input and `Meta.optional_fields` forced optional —
    graphene's `fields_for_serializer(is_input=True)` parity) — `<Serializer>Input`
    (create; each field's requiredness from `field.required` minus the
    `optional_fields` override) and `<Serializer>PartialInput` (update; every field
    optional) — under a **`SerializerInputShape` descriptor identity** (NOT a
    name-only key such as `036`'s): the backing serializer, the operation kind, the ordered
    emitted field specs (each carrying its post-widening annotation text, its required
    state and its emitted description), the post-widening annotations, the normalized
    `optional_fields` set and the type name, so two same-name-set
    inputs that differ in requiredness (`optional_fields`) or hook-returned field specs
    get **distinct** deterministic names, never silent reuse
    ([Decision 7](#decision-7--serializer-field--strawberry-input-mapping-the-serializer-is-the-input-source-of-truth)).
    Canonical `<Serializer>Input` / `<Serializer>PartialInput` for the default full
    shape, descriptor-derived names for any divergent shape, identical descriptors
    dedupe, two distinct descriptors on one generated name → finalize-time
    [`ConfigurationError`][glossary-configurationerror]. **Run the create-required
    narrowing guard (`guard_create_required_serializer_fields`) PER declaration, BEFORE
    the descriptor cache lookup** — raise if `Meta.fields` / `Meta.exclude` drops a
    writable (`read_only` / `HiddenField` exempt) `field.required`-with-no-default
    serializer field, and run it on a create's opted-in nested inputs, where a
    `NestedSerializerConfig.fields` / `exclude` narrowing has no subtraction.
    `Meta.injected_fields` is the only field-level subtraction:
    each name must be writable on the same schema-time basis as input generation,
    narrowed out of the client input, and supplied by `get_serializer_injected_data`.
    Reuse [`utils/inputs.py`][utils-inputs]'s `build_strawberry_input_class`
    + `materialize_generated_input_class` core (the latter's ledger gives the collision
    raise for free) and materialize as module globals of the `rest_framework` input
    namespace for the [`strawberry.lazy`][glossary-djangomutationfield] forward-ref.
    Normalize + fail-loud `Meta.fields` / `Meta.exclude` against the serializer's
    field set (bare string, a lazy translation string or bytes-like value included,
    duplicates, unknown names, empty effective set →
    `ConfigurationError`, through the one shared
    `utils/inputs.py::normalize_field_name_sequence(..., flavor="SerializerMutation")`
    every flavor uses).
  - [ ] Package coverage: [`tests/rest_framework/test_converter.py`][test-rest-framework]
    — each supported serializer-field class → its annotation + required-ness; the
    `PrimaryKeyRelatedField` / `ManyRelatedField` id mapping (Relay-`GlobalID` vs raw
    pk by the target's primary [`DjangoType`][glossary-djangotype]); the serializer
    `FileField` → [`Upload`][glossary-upload-scalar] mapping; **renamed fields** — a
    `source="category"` relation and a `source="name"` scalar derive the GraphQL name
    from the **declared** field name, resolve the backing `models.Field` via `source`,
    and preserve the declared name in the reverse map; **the id-like suffix rule** —
    input attr `category` → `category_id`, `category_id` → `category_id`, `category_pk` →
    `category_pk` (no doubled `…_id_id` / `…_pk_id`), each named by the schema's
    converter (`categoryId` / `categoryPk` by default); a **dotted `source`** / `source="*"` on
    a field of a serializer with a `Meta.model`, a relation bound to its forward relation's
    `attname` or to the `pk` alias of a relation key, and a field whose kind (scalar /
    file / relation) disagrees with the column it writes, raise
    [`ConfigurationError`][glossary-configurationerror]; the unknown serializer-field
    [`ConfigurationError`][glossary-configurationerror]. And
    [`tests/rest_framework/test_inputs.py`][test-rest-framework] — the serializer-derived
    input shape (fields from the schema-time set, required-ness from `field.required`,
    `read_only` dropped, `Meta.fields` / `Meta.exclude` narrowing,
    `Meta.optional_fields` force-optional, `optional_fields = "__all__"` bare-string
    rejected, a lazy translation `Meta.exclude` rejected as a bare string), materialized as a module global; **the schema-time hook** — under the default
    no-arg discovery a serializer whose `__init__` requires kwargs raises its own error
    unchanged, and one whose `get_fields()` reads `self.context` (so it raises at
    **`.fields` access**, not at construction) is a
    [`ConfigurationError`][glossary-configurationerror]; an override of `get_serializer_for_schema()` supplying a stable field
    map generates the input; **`SerializerInputShape` descriptor identity** — two create
    mutations over the **same** serializer + effective fields but **different**
    `Meta.optional_fields` get distinct deterministic names (not silent reuse), and two
    schema hooks returning same-named fields with **different annotations / `source` /
    relation kind** likewise diverge (or raise `ConfigurationError` on a name collision),
    identical descriptors dedupe; **the create-required narrowing guard** — excluding a
    required scalar, a required serializer-only field, or a required relation raises
    [`ConfigurationError`][glossary-configurationerror], while `read_only` /
    `HiddenField` fields are outside the writable basis. The guard runs **per
    declaration**; one declaration's `Meta.injected_fields` never suppresses a later
    declaration's guard on the same cached shape. A create's nested narrowing that drops a
    required child field raises too.
  - [ ] **DRY / reuse** ([Cross-flavor reuse and DRY obligations](#cross-flavor-reuse-and-dry-obligations)):
    `convert_serializer_field` rides the shared fail-loud dispatch **skeleton** in
    `utils/converters.py`. Each flavor supplies ordered prechecks, a scalar registry
    and a miss diagnostic. The dispatcher returns the result of a matched precheck
    or calls the selected registry converter. The DRF flavor also validates the
    registry result. [`forms/converter.py`][forms-converter] shares that dispatch.
    The reverse-map field spec is the
    unified `InputFieldSpec` sited in [`utils/inputs.py`][utils-inputs] (shared with
    the form flavor, plus the `source` axis, with the conversion result a shared
    shape too); the input namespace is the shared `make_input_namespace(...)`
    **one-ledger** trio (the form/mutation clear shape, NOT the heavier
    `make_set_input_namespace` clear); the `SerializerInputShape` cache is a module
    dict whose bound `clear` is registered into `registry.clear()`, the shape the form
    and mutation caches take, read through the shared `get_or_store_shape_build`; and the divergent-shape
    suffix reuses `utils/inputs.py::pascalize_token`.

    **The DoD check is an object-identity ratchet, not a grep**
    ([`tests/rest_framework/test_dry_import_ratchet.py`][test-dry-ratchet]), parametrized
    one node id per row over a manifest of `(consumer module, symbol, owning module)`
    triples; the factory-produced one-ledger closures cannot be object-identical across
    flavors, so their cross-flavor twins are held by `__code__` identity in a second
    manifest. The population is stated explicitly rather than left to a pronoun: the
    two dispatch symbols (`convert_with_mro` and `make_kind_converter`) in the form
    and serializer converters, **both** shared conversion shapes
    (`InputFieldSpec` and the conversion base `FieldConversionBase`), the
    one-ledger namespace trio, the shape-build lookup (`get_or_store_shape_build`),
    the suffix helper (`pascalize_token`), the four
    input-kind constants (`SCALAR` / `FILE` / `RELATION_SINGLE` / `RELATION_MULTI`),
    `build_strawberry_input_class`, `normalize_field_name_sequence`, and
    `predicted_input_field_name` in both consumer modules. One ceiling is stated rather than
    implied: the input-kind constants are interned `str`, so their rows catch a deletion
    and a value drift but not a same-valued re-spelling.
- [ ] Slice 2: the `SerializerMutation` base + `Meta` validation + the phase-2.5 bind
  (per
  [Decision 5](#decision-5--public-surface-serializermutation-exported-from-the-root-the-038-generalized-factory-reused)
  /
  [Decision 6](#decision-6--base-class-strategy-serializermutation-rides-the-djangomutation-base-modelserializer-driven))
  - [ ] [`rest_framework/sets.py`][rf-sets]: `SerializerMutation` (subclasses
    [`DjangoMutation`][glossary-djangomutation], overriding [`_resolve_model`][spec-036]
    → `Meta.serializer_class.Meta.model`, plus the `_validate_meta` / `build_input` /
    `input_type_name` / `input_module_path` seams, with `_resolver_module` /
    `_resolver_entry` pointing the inherited `resolve_sync` at the serializer pipeline —
    the **exact** override set [`DjangoModelFormMutation`][glossary-djangomodelformmutation]
    uses in [`forms/sets.py`][forms-sets]). The serializer-flavor `_validate_meta`
    override: `Meta.serializer_class` is required and must be a DRF
    `serializers.Serializer` subclass; for the `ModelSerializer`-driven contract it
    must be a `serializers.ModelSerializer` with a resolvable `Meta.model`
    (a non-`ModelSerializer` or a `ModelSerializer` with no `Meta.model` raises a
    targeted [`ConfigurationError`][glossary-configurationerror]). The check runs
    **before** `_resolve_model` (so a missing / wrong-type `serializer_class` is a
    clean `ConfigurationError`, never a raw `AttributeError`). **`operation` is
    `create` / `update` only** (a `"delete"` serializer mutation is **rejected** —
    DRF serializers do not delete, [Decision 10](#decision-10--operations-create--update-no-serializer-delete)),
    and its shape-identity operation component is the input kind that value maps to
    (`mutations/operations.py::NON_DELETE_OPERATION_INPUT_KIND`: `CREATE` or `PARTIAL`). The serializer
    allowed-key set is the shared `write_mixins.py::MODEL_BACKED_WRITE_META_KEYS`
    (`fields` / `exclude` / `permission_classes` / `operation` / `select_for_update` — the
    `036` write-auth seam inherited unchanged,
    [Decision 11](#decision-11--write-authorization-reuse-the-036-seam-djangomodelpermission-for-the-modelserializer))
    **plus** `serializer_class` / `optional_fields` / `injected_fields` /
    `nested_fields`; it **drops** the model flavor's `model` / `input_class` /
    `partial_input_class`; `Meta.fields` / `Meta.exclude` are mutually exclusive. The
    whole module is behind the DRF soft-import guard
    ([Decision 12](#decision-12--soft-djangorestframework-dependency-and-the-100-coverage-strategy)).
  - [ ] No change to [`DEFERRED_META_KEYS`][types-base] / `ALLOWED_META_KEYS`: a
    serializer-mutation `Meta` is its own validation namespace
    ([Decision 6](#decision-6--base-class-strategy-serializermutation-rides-the-djangomutation-base-modelserializer-driven)).
  - [ ] [`types/finalizer.py`][types-finalizer] / [`registry.py`][registry]: because
    `SerializerMutation` subclasses [`DjangoMutation`][glossary-djangomutation] it
    **rides `bind_mutations()`** (as
    [`DjangoModelFormMutation`][glossary-djangomodelformmutation] does); its
    `build_input` override materializes into a `rest_framework` input namespace whose
    ledger-clear `clear_serializer_input_namespace()` ([`rest_framework/inputs.py`][rf-inputs])
    runs at **two clear sites**:
    1. **The `finalize_django_types` pre-bind reset**, which drains
       `iter_subsystem_clears(before_bind=True)` immediately before the bind sequence,
       so a finalize that **fails on a later type is retry-idempotent** — the input
       ledgers persist across passes, so no single pass can soundly clear them itself.
    2. **`TypeRegistry.clear()`** — a full registry reset wipes serializer inputs too.

    **The clear is wired through the `register_subsystem_clear` seam**
    ([`registry.py`][registry]`::register_subsystem_clear`,
    `(clear, *, owner, before_bind=False)`), one canonical registry both sites iterate,
    so no clear list is hand-mirrored. A row is a **zero-argument callable plus a stable
    `owner` string**, registered by the module that owns the state — the serializer
    registers `clear_serializer_input_namespace` with `before_bind=True` from
    [`rest_framework/inputs.py`][rf-inputs]'s own module body. The row holds the
    callable itself, never a string path to it (the parameter is typed
    `Callable[[], None]`, with no runtime check), and `owner` is a logical identity rather
    than an import path, so factory-generated callbacks register without colliding and an
    `importlib.reload` replaces the old function object instead of accumulating
    duplicates. `before_bind` selects the subset the finalizer also runs before
    rebuilding generated types; every registered callback runs for the test-only full
    `TypeRegistry.clear()` lifecycle. Two consequences, both load-bearing:
    - **No soft-dep special case.** Laziness comes from the **registration site**: only
      an imported owner can register, and `rest_framework/inputs.py` is imported only
      when DRF is present, so a DRF-absent build registers nothing and clears nothing
      (`finalize_django_types` runs on **every** build, where a direct
      `from ..rest_framework.inputs import …` would raise `ImportError` without DRF).
      DRF absent ⇒ no [`SerializerMutation`][glossary-serializermutation] declared ⇒
      the serializer ledger is empty ⇒ no clear is owed.
    - **No import-timing gap.** A subsystem that has created clearable state has, by
      definition, been imported and registered its clear, so a
      registered-but-not-yet-imported gap cannot leave dirty state. Requiring the
      callable at registration makes a rename fail loudly at the owner's own import.

    A **retry-idempotence test** (materialize serializer input, fail a later type, rerun
    finalization, assert the serializer ledger was cleared) locks it.

    **No separate bind entry point** (no `bind_serializer_mutations()`) — the dividend
    of the `ModelSerializer`-rides-`DjangoMutation` choice
    ([Decision 6](#decision-6--base-class-strategy-serializermutation-rides-the-djangomutation-base-modelserializer-driven)).
  - [ ] [`__init__.py`][init]: the serializer flavor's public surface is exported via a
    **root-level `__getattr__`** (PEP 562) — every name in `_DRF_SOFT_EXPORTS` is
    resolvable by **name** (`from django_strawberry_framework import SerializerMutation`)
    through the
    shared `rest_framework/` guard (DRF absent → `ImportError` with the install hint), but is
    **NOT added to `__all__`** while DRF is soft, so `from django_strawberry_framework
    import *` stays DRF-free and never trips the guard (a star import consults
    `__all__` and would otherwise break for DRF-absent consumers). `import
    django_strawberry_framework` succeeds without DRF (the root never eagerly imports
    `rest_framework/`). Every other root export keeps the eager-import + explicit-`__all__`
    style
    ([Decision 12](#decision-12--soft-djangorestframework-dependency-and-the-100-coverage-strategy)).
  - [ ] Package coverage: [`tests/rest_framework/test_sets.py`][test-rest-framework] —
    the `Meta` validation matrix (missing / wrong-type `serializer_class`, a plain
    `Serializer` with no model rejected, `ModelSerializer`-with-no-model,
    `operation = "delete"` rejected
    (`tests/test_write_mixins.py::test_every_flavor_applies_the_shared_meta_rules`), `serializer_class` accepted as a known key,
    `fields` + `exclude` both set, unknown key), registration, finalizer binding (the
    `bind_mutations()` path), the no-registered-primary-type error
    (`tests/test_write_mixins.py::test_every_flavor_without_a_registered_primary_type_fails_finalize`), and the model-flavor
    seam defaults.
  - [ ] **DRY / reuse** ([Cross-flavor reuse and DRY obligations](#cross-flavor-reuse-and-dry-obligations)):
    `_validate_meta` reuses `write_mixins.py::model_backed_permission_and_lock` (the
    `permission_classes` and `select_for_update` checks every model-backed flavor shares),
    the shared non-delete ops set (`mutations/operations.py::NON_DELETE_WRITE_OPERATIONS`, which
    both flavors pass to `write_mixins.py::require_operation`), and the shared
    `reject_unknown_meta_keys(name, meta, allowed)` typo-guard called with
    `_ALLOWED_SERIALIZER_META_KEYS`, then returns a `_ValidatedMutationMeta`; the
    `Meta.fields` / `Meta.exclude` pair goes through the shared
    `write_mixins.py::normalize_meta_field_selection(..., flavor="SerializerMutation")`
    every flavor calls, and `Meta.optional_fields` / `Meta.injected_fields` through the
    `utils/inputs.py::normalize_field_name_sequence` under it, with no per-flavor
    re-binding wrapper anywhere (the required keyword-only `flavor` arg exists
    for exactly this); `build_input` rides the shared `build_and_stash_input` core
    (materialize-then-stash) — but its per-shape dedupe is keyed on the
    `SerializerInputShape` DESCRIPTOR,
    which is only knowable AFTER the build, so it does NOT key its lookup pre-build as
    `forms/sets.py::_cached_build_form_input` does (a pre-build key lookup the form flavor can use but the
    serializer cannot without building the shape twice); required-field injection is
    explicit through `Meta.injected_fields` + `get_serializer_injected_data`, never inferred
    from constructor-hook overrides; and the input-ledger clear registers
    through `register_subsystem_clear` (the finalizer item above).

    The serializer-specific `_validate_meta` logic is the `serializer_class`
    is-a-`ModelSerializer` (+ resolvable `Meta.model`) check, `optional_fields` normalization,
    `Meta.injected_fields` (normalize, then guard against the writable basis, a name still
    present in the generated input and a nested serializer field), `Meta.nested_fields` including the
    `create()` / `update()`-override requirement, validation of the
    `get_serializer_for_schema()` field map, and the recursive writable-`source`
    ownership walk.
- [ ] Slice 3: the serializer resolver pipeline **+ the products live serializer
  surface** (per
  [Decision 8](#decision-8--resolver-pipeline-instantiate--is_valid--serializererrors--save--optimizer-re-fetch--payload)
  /
  [Decision 9](#decision-9--optimizer-composition-the-modelserializer-payload-re-fetch-rides-the-spec-036-g2-path)
  /
  [Decision 13](#decision-13--live-coverage-products-grows-a-modelserializer-mutation)).
  **The resolver code and its consumer surface go together** so every
  consumer-reachable resolver line is covered by a real `/graphql/` request — the
  [`examples/fakeshop/test_query/README.md`][test-query-readme] #"Live-first, both verdicts, and the must-not."
  live-first mandate.
  - [ ] [`rest_framework/resolvers.py`][rf-resolvers]: the sync + async pipeline, in
    the **locate → authorize → decode → construct → validate → write → re-fetch** order
    (`036` / `038` security invariant — authorize **before** any relation decode) —
    (`update`) **locate** the row through the target type's
    [`get_queryset`][glossary-get_queryset-visibility-hook] (not-found → a `FieldError`
    on `id`, no existence leak, a row the id matches only through the key column's
    collation included; `create` has no locate); **authorize** via the inherited
    `check_permission` / `Meta.permission_classes` against the **raw** input payload
    (`create`: `instance=None`; `update`: the located instance) — denial → top-level
    `GraphQLError`, run **before** decode so an unauthorized caller cannot probe
    relation visibility by id; **decode** the `data:` input via the reverse map into a
    serializer-field-keyed `provided_data`, using a **dedicated serializer relation
    decoder** that mirrors the `038` form decoder (serializer-field-keyed, not the
    model-attr-keyed `036` decoder). **The generated input field exposes
    exactly ONE target-dependent shape** (Decision 7): `ID` (the raw GlobalID string) when the target primary
    [`DjangoType`][glossary-djangotype] is Relay-shaped, else the scalar of the column
    storing the target's primary key (a one-to-one key or parent-link chain followed to the
    column it references) — so
    a live request can only deliver the one shape the annotation admits; the **shared decode
    helper** reads which shape from the **target**, never from the value
    (`django_strawberry_framework/utils/write_values.py::relation_takes_global_id`). Each id the decoder sees
    is type-checked against the relation's **target model** — resolved from the backing FK
    via the serializer field's `source`, **or, for a serializer-only relation or one over a
    `GenericForeignKey`, from the DRF field's `queryset.model`** (Decision 7) —
    resolved to the **visible** object through the related primary
    `DjangoType.get_queryset` — the same per-branch raw-pk visibility check the `036`
    model-path decoder (`utils/write_values.py::decode_visible_relation_ids`) and the
    `038` form decoder enforce, over the shared
    `utils/querysets.py::visible_related_object` — and reduced
    to the pk DRF expects for a `PrimaryKeyRelatedField` before landing under the
    serializer field name; a hidden target, or one the id matches only through the key
    column's collation, → field-keyed `FieldError`; a serializer `FileField` /
    `ImageField` value (an [`Upload`][glossary-upload-scalar]) is routed into the
    serializer's `data` like any other value (DRF serializers read files from `data`,
    unlike Django forms which split `files=`); **construct** the serializer with
    **framework-built `data`** (decoded client input + the
    `Meta.injected_fields` values from
    `get_serializer_injected_data(self, info, *, data, hook_context)`), the
    **constructor-only** `get_serializer_kwargs(self, info, *, data, hook_context)` hook
    merged in for non-reserved kwargs only, and `data` / `instance` / `partial` /
    `context["request"]` / `context["write_alias"]` framework-owned — `partial=True` on
    `update` (DRF's native partial-update, validating only the provided fields, the
    divergence from `038`'s form, which validates every declared field and cleans an
    omitted one from the row) and
    `context["request"] = request_from_info(info, family_label="SerializerMutation")`
    (the package's shared request-extraction helper,
    [`utils/permissions.py`][utils-permissions]) set unconditionally after the merge, so
    the serializer's own validators / `HiddenField(default=CurrentUserDefault())` resolve
    against the same actor the permission seam authorized; hooks receive a frozen
    `SerializerHookContext` plus a shallow copy of the data, never the live located instance
    ([Decision 8](#decision-8--resolver-pipeline-instantiate--is_valid--serializererrors--save--optimizer-re-fetch--payload)
    step 4);
    **validate** via `serializer.is_valid()` — a failure maps the nested
    `serializer.errors` onto the [`FieldError` envelope][glossary-fielderror-envelope]
    via a **dedicated nested-error flattener** (`serializer_errors_to_field_errors`, dotted
    path `items.0.name`, DRF's `non_field_errors` / `NON_FIELD_ERRORS_KEY` bucket → the
    `"__all__"` sentinel `036` defines at every serializer level — NOT the one-level `036`
    `validation_error_to_field_errors`) and returns a null-object payload; **write** via
    `serializer.save()`, **wrapped by the shared `036` `save_or_field_errors` save-time
    mapper** (an `IntegrityError` or a Django `ValidationError` → envelope) over a savepointed
    **value-preserving closure** (the wrapper discards its callable's return, so the resolver captures `saved = serializer.save()` via
    `nonlocal` — called exactly once); **re-fetch** the saved object by `saved.pk`
    + optimizer-plan; **return** the `<Name>Payload` (`node` / `result`). The whole
    pipeline runs inside one `transaction.atomic()`, and the async path runs the sync
    body in one `sync_to_async(thread_sensitive=True)` call — the same boundary
    `036` / `038` set.
  - [ ] [`mutations/fields.py`][mutations-fields]:
    [`DjangoMutationField`][glossary-djangomutationfield] needs nothing serializer-specific
    — it is generic along its three axes (target check via the declaration
    ledgers, `_resolve` dispatch via `mutation_cls.resolve_sync` /
    `resolve_async`, the `data:` lazy-ref via `mutation_cls.input_type_name` +
    `input_module_path`); `tests/mutations/test_fields.py` pins it for
    `SerializerMutation`
    ([Decision 5](#decision-5--public-surface-serializermutation-exported-from-the-root-the-038-generalized-factory-reused)).
  - [ ] **Products live serializer surface.**
    [`examples/fakeshop/apps/products/serializers.py`][products-serializers]: an
    `ItemSerializer` (`serializers.ModelSerializer` over `Item`, with a
    `validate_name` and a cross-field `validate()`) and a `RenamedRelationItemSerializer`
    (`source=`-renamed fields), exposing the runtime branches that are real `/graphql/`
    behavior: the [`Item.attachment`][products-models] `FileField` as an
    [`Upload`][glossary-upload-scalar] input (a real multipart create, the
    [`test_uploads_api.py`][test-uploads-api] `MediaSpecimen` multipart precedent), and an
    **observable request-context path** — an explicit `validate()` /
    `validate_<field>()` that reads `self.context["request"].user`, proving the injected
    `context={"request": …}` lands. **The live proof must be a `validate()` branch, not a
    `HiddenField(default=CurrentUserDefault())`**: DRF hidden-field defaults are
    subtle under `partial=True` (a hidden field's default behavior differs between full and
    partial validation), so they are not a stable way to prove update-time request context.
    `HiddenField` is covered by the input-drop, `Meta.injected_fields`-refusal and
    source-collision tests, never as the request-context proof.
    [`products/schema.py`][products-schema] carries `CreateItemViaSerializer` /
    `UpdateItemViaSerializer` / `CreateItemViaRenamedSerializer`, and an
    `ItemHoldSerializer` (over `ItemHold`, whose `item` is `blank=True, null=False`)
    backs `CreateItemHoldViaSerializer`. The example settings
    deliberately do **not** add `"rest_framework"` to `INSTALLED_APPS` (a flat
    `ModelSerializer` needs no app registry). DRF being a dev-group dependency
    ([Decision 12](#decision-12--soft-djangorestframework-dependency-and-the-100-coverage-strategy))
    keeps it present in the test context (the [`spec-037`][spec-037] `pillow` /
    `MediaSpecimen` precedent).
  - [ ] **Live coverage is the primary harness** ([`test_products_api.py`][test-products-api],
    seeded via `seed_data` / `create_users`): **every consumer-reachable resolver branch
    is earned here over real `/graphql/`** — create / update happy paths;
    field-level (`validate_<field>`) and `"__all__"` (cross-field `validate()` /
    `unique_item_per_category`) `serializer.errors` envelopes; `categoryId` reverse-map
    validate-and-write through the serializer's `category` `PrimaryKeyRelatedField`;
    **partial-update preservation** (`name`-only update preserves `category` /
    `description` via `partial=True`) and the unique-together fire on a one-field change;
    the **visibility-scoped `update`** (hidden row → not-found); **write authorization**
    (anonymous / missing-perm denied, permitted succeeds); **a hidden-`Category`
    `GlobalID` → field-keyed `FieldError`** (relation visibility) and
    **authorize-before-decode** (an unpermitted caller submitting that hidden id gets the
    auth denial, not the relation error); the **multipart `Upload` → `Item.attachment`**
    write; the **request-context** `validate()` path; and the **G2 optimizer re-fetch
    query shape**, which splits across the two tiers because its halves are reachable
    differently: the **behavioral** half is earned live at
    [`test_products_api.py`][test-products-api]`::test_serializer_mutation_response_keeps_relation_with_bounded_query_count`
    (the response keeps the relation, at a bounded absolute query count), while the
    **plan-object** half — that the optimizer's stash carries `select_related` /
    `prefetch_related` and introduces no `.only(...)` — is package-internal at
    [`tests/rest_framework/test_resolvers.py`][test-rest-framework]`::test_serializer_refetch_introduces_no_projection`,
    because the stash is introspection state no `/graphql/` response carries.
  - [ ] A validated value the database cannot store (a datetime, time or duration; a
    decimal its column's own validators accept that PostgreSQL's `numeric` cannot hold
    or that SQLite stores as a value a bounded column cannot read back) is the field's
    `invalid` error before any write, with nothing written, and inside `is_valid()`
    before DRF's uniqueness validators bind it in a query, a `validate_<field>` hook's
    value included; at every level, a nested serializer's included, a value a DRF
    uniqueness validator binds in a query the database refuses is the field's `invalid`
    error at its nested path before the bind
    ([Decision 8](#decision-8--resolver-pipeline-instantiate--is_valid--serializererrors--save--optimizer-re-fetch--payload)).
  - [ ] **Package-internal: genuinely-unreachable internals, plus direct relation-decoder
    calls** ([`tests/rest_framework/test_resolvers.py`][test-rest-framework]) — the **nested-error flattener** shapes no products
    serializer emits (deeply nested `ListField` / dict child errors, `<path>.__all__`
    normalization); **relation-decode internals** on synthetic fixtures (an
    uncoercible raw pk, alone or in a list, that GraphQL validation refuses first, beside
    hidden and visible raw pks and a wrong-model `GlobalID`; raw-pk
    and many-relation decode are also live in the library app); the **call-once save capture** (a save spy);
    the
    [`SyncMisuseError`][glossary-syncmisuseerror] async-hook-from-sync path; and hermetic
    `get_serializer_kwargs` / constructor seams not observable over HTTP. **No
    create/update happy path, envelope, reverse-map, partial-update, visibility, or
    write-auth test is duplicated here** — those are owned by the live suite above
    (the [`examples/fakeshop/test_query/README.md`][test-query-readme] #"Live-first, both verdicts, and the must-not.").
  - [ ] **DRY / reuse** ([Cross-flavor reuse and DRY obligations](#cross-flavor-reuse-and-dry-obligations)):
    the sync pipeline rides the shared `run_write_pipeline_sync(...)` skeleton — the ONE
    write orchestration every flavor rides (model create / update / delete, `ModelForm`,
    serializer, and the model-less plain form) — supplying only its `decode_step` +
    `write_step` callbacks (construct / `is_valid()` / `save()`), so the
    `transaction.atomic()` boundary and the **authorize-before-decode security ordering**
    are single-sited; the relation decoder re-keys over the shared
    `visible_related_object` in [`utils/querysets.py`][utils-querysets] rather than
    forking a third object-returning decoder; and `serializer_errors_to_field_errors`
    (nested-error, serializer-specific) shares the `NON_FIELD_ERROR_KEY` sentinel and the
    `utils/errors.py::field_error` leaf constructor with the flat mapper, so the DRF
    `non_field_errors` → `"__all__"` mapping cannot drift from the flat `036` mapper.
    The `036` leaf helpers are reused by call.
  - [ ] **Config-assessment grep-guard (query-path strategy).** A relation `GlobalID` is
    decoded against the target type's **recorded** `effective_globalid_strategy`
    ([`types/relay.py`][types-relay] / [`types/definition.py`][types-definition], resolved
    once at finalization). A Slice 3 DoD check **greps [`rest_framework/resolvers.py`][rf-resolvers]
    for `conf.settings` and `install_globalid_typename_resolver`**: **neither appears** on
    the query path (no per-request setting re-read / re-validation), backed by the
    post-finalization monkeypatch test in the [Test plan](#test-plan) (fail
    `install_globalid_typename_resolver`, assert serializer relation decode still resolves from
    recorded state).
- [ ] Slice 4: doc updates (per [Doc updates](#doc-updates)).
  - [ ] [`docs/TREE.md`][tree] carries the `rest_framework/` /
    [`tests/rest_framework/`][test-rest-framework] summary lines; [`TODAY.md`][today]
    notes the serializer mutation; [`docs/GLOSSARY.md`][glossary] carries the
    [`SerializerMutation`][glossary-serializermutation] contract (shipped) in **Public
    exports**, the **Index** and the **Mutations** browse-by-category row, with
    `Meta.operation` over `model_operations` and the `id:`-decode locate over
    `lookup_field`; [`GOAL.md`][goal] criterion 6's example uses the `SerializerMutation`
    base; [`docs/README.md`][docs-readme] / [`README.md`][readme] list the flavor.

## Problem statement

The package's write side is the model-driven [`DjangoMutation`][glossary-djangomutation]
base ([`spec-036`][spec-036]: auto-generated
[`Input` / `PartialInput`][glossary-input-type-generation] types, the shared
[`FieldError` envelope][glossary-fielderror-envelope]) and the **form-validated**
flavor ([`spec-038`][spec-038]:
[`DjangoModelFormMutation`][glossary-djangomodelformmutation] /
[`DjangoFormMutation`][glossary-djangoformmutation]) — two of the three write flavors
[`GOAL.md`][goal] success-criterion 6 names. The third is `ModelSerializer`.

A large class of the package's target audience already encodes its write validation in
a DRF `ModelSerializer`: it is the "Coming from DRF"
migrant [`README.md`][readme] courts. graphene-django serves them with
[`SerializerMutation`][upstream-serializer-mutation]: the mutation runs
`serializer.is_valid()`, surfaces `serializer.errors` to the client, and
`serializer.save()`s the object — reusing the consumer's existing serializer,
including its `validate_<field>` / `validate()` validation, its `extra_kwargs`, and
its declared (non-model) fields. Without an equivalent, a DRF migrant must:

- rewrite each serializer's field-level and cross-field validation against the
  model's `full_clean()` (losing the `validate_<field>` / `validate()` logic the
  serializer already carries), and
- re-declare the input shape against the model's editable columns rather than the
  serializer's declared fields (a serializer may declare fields that are *not* model
  columns, or omit / rename / make-read-only columns the write surface must honor).

This is a Required `graphene-django` parity item with a single upstream
(`strawberry-graphql-django` ships no serializer-mutation flavor): graphene-django ships
`SerializerMutation` as a first-class write surface, and [`GOAL.md`][goal] names
`ModelSerializer` explicitly as a target write flavor. The flavor is **small in new
machinery** because [`spec-036`][spec-036] defines the reusable contracts and
[`spec-038`][spec-038] rides the same flavor-on-the-base pattern: the
serializer-specific parts are the serializer-field → input mapping, the `is_valid()` →
`serializer.errors` → `save()` pipeline that replaces the model-construct +
`full_clean()` heart, and the **soft `djangorestframework` dependency** discipline —
DRF is not a runtime dependency, yet the suite gates 100% coverage and a live
`ModelSerializer` test.

This soft-dep posture is also the **deliberate crit-7 exception**. Crit 7's slogan is
"migrate … without bringing the source package along," and for `graphene-django` /
`strawberry-graphql-django` migrants that holds literally — the GraphQL runtime is
dropped. The DRF migrant is the **one** case that *keeps* its source package:
`djangorestframework` stays because the consumer's `ModelSerializer` is the **reused
validation engine** ([`GOAL.md`][goal]'s `CategorySerializer` example), not a GraphQL
runtime to shed — "GraphQL becomes another transport for the same business logic."
That is why DRF is a *soft* dependency the package guards rather than a runtime it
replaces.

## Current state

- **The flavor lives in `django_strawberry_framework/rest_framework/`**, behind the
  soft-import guard in its `__init__.py`:
  [`serializer_converter.py`][rf-converter] (`convert_serializer_field` + the
  serializer-only decode kinds), [`inputs.py`][rf-inputs] (the serializer-derived
  `<Serializer>Input` / `<Serializer>PartialInput` builder, the `SerializerInputShape`
  descriptor, the input namespace), [`sets.py`][rf-sets] (`SerializerMutation`, its
  `Meta` validation and hooks), [`resolvers.py`][rf-resolvers] (the serializer
  pipeline), and [`hook_context.py`][rf-hook-context] (the frozen
  `SerializerHookContext` the consumer hooks receive). The package
  root resolves `SerializerMutation` lazily through `__getattr__` (`_DRF_SOFT_EXPORTS`),
  never through `__all__`.
- **It composes the `036` foundation through the seams** `DjangoModelFormMutation`
  also overrides: [`mutations/sets.py`][mutations-sets] `DjangoMutation`'s
  [`_resolve_model(meta)`][spec-036] / `_validate_meta` / `build_input` /
  `input_type_name` / `input_module_path`, sets the `_resolver_module` /
  `_resolver_entry` its inherited `resolve_sync` dispatches to, and rides
  `bind_mutations()`. [`mutations/fields.py`][mutations-fields]'s
  [`DjangoMutationField`][glossary-djangomutationfield] serves it unchanged (declaration-ledger
  target check, `resolve_sync` / `resolve_async` dispatch,
  `input_type_name` + `input_module_path` lazy ref).
- **`djangorestframework` is a dev-group dependency only.**
  [`pyproject.toml`][pyproject] `[dependency-groups].dev` pins
  `djangorestframework>=3.17.0`; `[project].dependencies` does not carry it
  ([Decision 12](#decision-12--soft-djangorestframework-dependency-and-the-100-coverage-strategy)).
- **The example apps demonstrate it.** `apps/products/serializers.py` +
  `apps/products/schema.py` carry the products serializer mutations; the `Item` model's
  `unique_item_per_category` `UniqueConstraint` surfaces through a `ModelSerializer` as a
  DRF `UniqueTogetherValidator` / `validate()` error, the live `"__all__"`-sentinel
  coverage ([Decision 13](#decision-13--live-coverage-products-grows-a-modelserializer-mutation)).
  `apps/library/schema.py` carries the wider serializer matrix (schema hooks, injected
  fields, save kwargs, row locking, nested fields).

## Goals

1. **Ship `SerializerMutation` on the `class Meta` surface.** Declared as a class with
   a nested `Meta` (`serializer_class` + `operation` + optional `fields` / `exclude` /
   `optional_fields`), not a graphene `MutationOptions` /
   `__init_subclass_with_meta__` / `ClientIDMutation` flow
   ([Decision 3](#decision-3--class-meta-surface-not-graphenes-mutationoptions) /
   [Decision 5](#decision-5--public-surface-serializermutation-exported-from-the-root-the-038-generalized-factory-reused)).
2. **Derive the input from the serializer's declared fields.** A
   `rest_framework/serializer_converter.py` DRF-field → Strawberry-annotation
   registry, reusing the read-side scalar / enum / [`Upload`][glossary-upload-scalar]
   converters where the field types overlap, so the input shape is the serializer's
   contract — including fields a model does not have, and honoring `read_only` /
   `Meta.optional_fields`
   ([Decision 7](#decision-7--serializer-field--strawberry-input-mapping-the-serializer-is-the-input-source-of-truth)).
3. **Reuse the shared `FieldError` envelope.** Map `serializer.errors` (and DRF's
   `non_field_errors` bucket) onto the one
   [`FieldError`][glossary-fielderror-envelope] envelope `036` defines, with the
   additive default-empty `codes` and `path` members every write flavor populates
   because the envelope and its leaf constructor are shared
   ([Decision 8](#decision-8--resolver-pipeline-instantiate--is_valid--serializererrors--save--optimizer-re-fetch--payload)).
4. **Run the write through the serializer.** `serializer.is_valid()` →
   `serializer.save()`, sync and async, inside the one-`transaction.atomic()` boundary
   `036` / `038` use; the payload's object is re-fetched and optimizer-planned for the
   response selection
   ([Decision 8](#decision-8--resolver-pipeline-instantiate--is_valid--serializererrors--save--optimizer-re-fetch--payload)
   / [Decision 9](#decision-9--optimizer-composition-the-modelserializer-payload-re-fetch-rides-the-spec-036-g2-path)).
5. **Compose with the permission + visibility seams.** The flavor inherits
   [`DjangoModelPermission`][glossary-djangomodelpermission] write-auth and the
   visibility-scoped `update` locate
   ([Decision 11](#decision-11--write-authorization-reuse-the-036-seam-djangomodelpermission-for-the-modelserializer)).
6. **Keep DRF a soft dependency.** The package imports without DRF; DRF is a dev-group
   dependency so the suite covers `rest_framework/` and hits 100%, and the DRF-absent
   import guard is itself covered by simulated absence
   ([Decision 12](#decision-12--soft-djangorestframework-dependency-and-the-100-coverage-strategy)).
7. **Ship the products live serializer surface** (Slice 3).

## Non-goals

- **Auth mutations.** [Auth mutations][glossary-auth-mutations] (`login` / `logout` /
  `register` + `current_user`) are a sibling flavor on the same envelope
  ([Out of scope](#out-of-scope-explicitly-tracked-elsewhere)).
- **Changing the `036` model-driven generator or the `038` form generator.** Their
  behavior is reused, and [`mutations/fields.py`][mutations-fields] needs nothing
  serializer-specific. [`FieldError`][glossary-fielderror-envelope] is **additive**: it
  carries the default-empty `codes` and `path` members in
  [`mutations/inputs.py`][mutations-inputs] — the shared envelope and its shared leaf
  constructor are the one home both flatteners use, so all three write flavors carry
  the members. A member may be added; none may be removed or retyped, and a client
  selecting only `field` / `messages` is unaffected
  ([Decision 2](#decision-2--card-scope-boundary-the-serializer-flavor-ships-auth-stays-out-the-frozen-036-contracts-and-the-038-factory-are-reused-unchanged)).
- **A model-less plain `Serializer` flavor.** The flavor is `ModelSerializer`-driven
  (a resolvable model, the uniform `node` / `result` slot); a plain model-less
  `serializers.Serializer` is not supported
  ([Risks and open questions][rationale-risks]; the
  [`DjangoFormMutation`][glossary-djangoformmutation] model-less sibling is the shape a
  model-less flavor would take).
- **Serializer-derived output types.** The mutation **output** is the primary
  [`DjangoType`][glossary-djangotype] in the uniform `node` / `result` slot — **not** a
  serializer-derived output type ([Risks and open questions][rationale-risks]). Nested
  writable serializers are the explicit opt-in `Meta.nested_fields` (the serializer
  owns the nested write; the framework never auto-saves the relation).
- **Serializer `delete`.** DRF serializers do not delete; a `delete` write stays the
  model-driven [`DjangoMutation`][glossary-djangomutation] (`Meta.operation =
  "delete"`) ([Decision 10](#decision-10--operations-create--update-no-serializer-delete)).
- **graphene's `Meta.model_operations` runtime dispatch and `Meta.lookup_field`
  non-pk locate.** Not adopted; the package's per-operation `Meta.operation` and
  `id:`-decode locate take their place
  ([Decision 10](#decision-10--operations-create--update-no-serializer-delete) /
  [Risks and open questions][rationale-risks]).
- **A new `DjangoType` `Meta` key or settings key**
  ([Decision 6](#decision-6--base-class-strategy-serializermutation-rides-the-djangomutation-base-modelserializer-driven)).

## Borrowing posture

Per the [`START.md`][start] "Both provide it = foundational" test,
serializer mutations are **Required `graphene-django` parity** (`strawberry-graphql-django`
ships no serializer-mutation flavor). The
borrowing splits along the package's standing line — *surface-wise* copy
`graphene-django` / DRF (the `class Meta` + `ModelSerializer` shape every DRF
developer already knows), *behaviorally* keep the Strawberry engine and the package's
own optimizer-composed, permission-scoped, async-capable pipeline. The *capabilities*
of graphene-django's `SerializerMutation` (run the serializer's validation, surface
`serializer.errors`, `serializer.save()` the object) are adopted at the **outcome**
level; the graphene `MutationOptions` / `ClientIDMutation` / `__init_subclass_with_meta__`
mechanism is **explicitly rejected** — it is the decorator-adjacent metaclass-options
surface the package replaces with a nested `class Meta`.

### Reference-package parity checkpoint

[`GOAL.md`][goal] elevates the `django-graphene-filters` `recipes` cookbook as the
working reference and names "Cookbook parity" a success measure — but that cookbook (and
the entire `django-graphene-filters` repo) is **query / filter-only: it has no mutation
surface of any kind**. The cookbook is therefore the parity yardstick for the *read-side*
sidecars (filters / orders / aggregates / fieldsets / search) and is **orthogonal to this
flavor**. Reference parity for serializer mutations is measured against **graphene-django's
`rest_framework` subpackage** (the rows below) — there is no cookbook mutation port to
match, so "why doesn't the cookbook port show this?" has a one-line answer: it never had
one.

| Upstream | `django-strawberry-framework` | Status |
| --- | --- | --- |
| [`graphene_django.rest_framework.mutation.SerializerMutation`][upstream-serializer-mutation] (`ClientIDMutation`, `SerializerMutationOptions`) | [`SerializerMutation`][glossary-serializermutation] base subclassing [`DjangoMutation`][glossary-djangomutation] + nested `Meta.serializer_class` ([Decision 3](#decision-3--class-meta-surface-not-graphenes-mutationoptions) / [Decision 6](#decision-6--base-class-strategy-serializermutation-rides-the-djangomutation-base-modelserializer-driven)) | shipped — borrow the capability, reject the `MutationOptions` surface |
| [`fields_for_serializer` + `convert_serializer_field`][upstream-serializer-converter] (DRF field → GraphQL type, `is_input` flag) | [`rest_framework/serializer_converter.py`][rf-converter] `convert_serializer_field` MRO-walk registry, reusing the read-side [scalar][glossary-scalar-field-conversion] / [choice-enum][glossary-choice-enum-generation] / [`Upload`][glossary-upload-scalar] converters where overlapping ([Decision 7](#decision-7--serializer-field--strawberry-input-mapping-the-serializer-is-the-input-source-of-truth)) | shipped — required parity, fail-loud (no `Field → String` catch-all) |
| graphene `convert_serializer_field` `serializers.Field → String` catch-all | a **raising** fallthrough — an unmapped field raises [`ConfigurationError`][glossary-configurationerror] ([Decision 7](#decision-7--serializer-field--strawberry-input-mapping-the-serializer-is-the-input-source-of-truth)) | deliberate divergence — matches [`forms/converter.py`][forms-converter]'s fail-loud discipline |
| [`ErrorType.from_errors(serializer.errors)`][upstream-serializer-mutation] on the payload | `serializer.errors` → the shared [`FieldError` envelope][glossary-fielderror-envelope], `non_field_errors` → the `"__all__"` sentinel ([Decision 8](#decision-8--resolver-pipeline-instantiate--is_valid--serializererrors--save--optimizer-re-fetch--payload)) | shipped — the one `036` envelope, additively carrying `codes` / `path` |
| graphene `SerializerMutation` output fields built from the serializer (`is_input=False`) | the primary [`DjangoType`][glossary-djangotype] in the uniform `node` / `result` slot — **not** a serializer-derived output type ([Decision 6](#decision-6--base-class-strategy-serializermutation-rides-the-djangomutation-base-modelserializer-driven)) | deliberate non-adoption |
| graphene `Meta.model_operations = ["create", "update"]` (runtime-dispatched per mutation) | per-operation `Meta.operation ∈ {"create", "update"}` (one mutation per op, the package convention) ([Decision 10](#decision-10--operations-create--update-no-serializer-delete)) | deliberate non-adoption |
| graphene `Meta.lookup_field` (non-pk update locate) + `get_object_or_404` | the `id:` server-side decode (`GlobalID` for a Relay primary, raw pk otherwise) → target `get_queryset` locate ([Decision 8](#decision-8--resolver-pipeline-instantiate--is_valid--serializererrors--save--optimizer-re-fetch--payload)) | deliberate non-adoption |
| graphene `Meta.optional_fields` (force specific fields optional) | `Meta.optional_fields` adopted as a force-optional override on the serializer-derived input ([Decision 7](#decision-7--serializer-field--strawberry-input-mapping-the-serializer-is-the-input-source-of-truth)) | shipped — adopted (clean semantics) |
| graphene relation visibility (none — serializer's own queryset only) | every relation id (Relay + raw pk) visibility-checked through the related primary `get_queryset` before the serializer ([Decision 8](#decision-8--resolver-pipeline-instantiate--is_valid--serializererrors--save--optimizer-re-fetch--payload)) | package security invariant beyond graphene parity (mirrors the per-branch visibility check `036`'s model path and `038`'s form path already enforce, raw pk included) |
| graphene [`get_serializer_kwargs(cls, root, info, **input)`][upstream-serializer-mutation] (classmethod constructor-kwarg seam) | a **constructor-only** `get_serializer_kwargs(self, info, *, data, hook_context)` hook for NON-RESERVED kwargs; the framework owns `data` / `instance` / `partial` / `context["request"]` / `context["write_alias"]` ([Decision 8](#decision-8--resolver-pipeline-instantiate--is_valid--serializererrors--save--optimizer-re-fetch--payload)) | shipped — **name-borrowed** seam, not signature-compatible (the graphene signature differs, and the reserved kwargs are framework-owned here; an existing graphene override can't carry over verbatim — a crit-7 "Meta mental model carries over" wrinkle, not a drop-in) |
| graphene optional `rest_framework` dependency | DRF a **soft runtime dependency** (out of `[project].dependencies`, in the dev group, guarded import) ([Decision 12](#decision-12--soft-djangorestframework-dependency-and-the-100-coverage-strategy)) | shipped — required parity |
| graphene `MutationOptions` / `ClientIDMutation` / `__init_subclass_with_meta__` / `clientMutationId` | rejected for a nested `class Meta` base ([Decision 3](#decision-3--class-meta-surface-not-graphenes-mutationoptions)) | deliberately not borrowed |

### From `graphene-django` / DRF — borrow the user-facing shape

- **`Serializer` / `ModelSerializer` consumption.** The mutation runs the consumer's
  existing serializer — `serializer_class(data=…, context={"request": …})` (create) /
  `serializer_class(instance=<row>, data=…, partial=True, context=…)` (update),
  `serializer.is_valid()`, `serializer.save()`. The serializer's `validate_<field>` /
  `validate()` validation, `extra_kwargs`, and declared (non-model) fields are honored
  for free.
- **`serializer.errors` → field-keyed envelope.** graphene-django's
  `ErrorType.from_errors(serializer.errors)` is the parity shape; here it maps onto the
  one shared [`FieldError`][glossary-fielderror-envelope] `036` defined.

### From `strawberry-graphql-django` — borrow the runtime composition

- **Optimizer-composed return + permission scoping.** The payload's object rides the
  same `036` optimizer re-fetch + visibility-scoped `update` locate the model-driven
  and form mutations use — Strawberry-native, async-capable. (strawberry-django ships
  no serializer flavor, so there is no surface to borrow — only the runtime posture.)

### Explicitly do not borrow

- **graphene's `MutationOptions` / `__init_subclass_with_meta__` / `ClientIDMutation`
  / `clientMutationId`.** Rejected: the metaclass-options + relay-mutation surface the
  package's nested `class Meta` replaces
  ([Decision 3](#decision-3--class-meta-surface-not-graphenes-mutationoptions)).
- **The `serializers.Field → String` converter catch-all.** Rejected for a fail-loud
  raising fallthrough ([Decision 7](#decision-7--serializer-field--strawberry-input-mapping-the-serializer-is-the-input-source-of-truth)).
- **A second `errors` envelope shape.** Rejected: one shared envelope across
  flavors; the `036` [`FieldError`][glossary-fielderror-envelope] is
  reused rather than forked (extended additively, never duplicated).

## User-facing API

One new base class, no new field factory, no new `DjangoType` `Meta` key. A consumer
wraps a `ModelSerializer` they already have:

```python
import strawberry
from rest_framework import serializers

from django_strawberry_framework import (
    DjangoMutationField,
    SerializerMutation,
)

from . import models


class ItemSerializer(serializers.ModelSerializer):
    class Meta:
        model = models.Item
        fields = ("name", "description", "category", "is_private")

    def validate_name(self, value):
        if value.lower() == "forbidden":
            raise serializers.ValidationError("That name is reserved.")
        return value


class CreateItemViaSerializer(SerializerMutation):
    class Meta:
        # model resolves via serializer_class.Meta.model
        serializer_class = ItemSerializer
        operation = "create"


class UpdateItemViaSerializer(SerializerMutation):
    class Meta:
        serializer_class = ItemSerializer
        operation = "update"


@strawberry.type
class Mutation:
    # Exposed through DjangoMutationField — no
    # class-attribute annotation; the <Name>Payload is materialized at finalization.
    create_item_via_serializer = DjangoMutationField(CreateItemViaSerializer)
    update_item_via_serializer = DjangoMutationField(UpdateItemViaSerializer)
```

generates:

```graphql
type Mutation {
  createItemViaSerializer(data: ItemSerializerInput!): CreateItemViaSerializerPayload!
  updateItemViaSerializer(id: ID!, data: ItemSerializerPartialInput!): UpdateItemViaSerializerPayload!
}

input ItemSerializerInput {
  name: String!
  description: String
  categoryId: ID!
  isPrivate: Boolean
}

type CreateItemViaSerializerPayload {
  node: ItemType
  errors: [FieldError!]!
}
```

The input fields are the **serializer's** declared fields (`ItemSerializer.Meta.fields`,
with `read_only` fields dropped and `Meta.optional_fields` forced optional), not the
model's editable columns — `description` is optional because the serializer field
`required` is `False` (graphene-django parity). The relation input keeps the
cross-flavor `categoryId` GraphQL name, but the resolver decodes it to the **serializer
field** `category` (`{"category": pk}`) so the bound `ModelSerializer` validates it
through its `PrimaryKeyRelatedField` natively — not via a raw model `setattr`
([Decision 7](#decision-7--serializer-field--strawberry-input-mapping-the-serializer-is-the-input-source-of-truth)
reverse map). On success the payload's `node` is the saved object re-fetched and
optimizer-planned for the response selection; on a `serializer.is_valid()` failure
`node` is `null` and `errors` carries one [`FieldError`][glossary-fielderror-envelope]
per offending field, with DRF's `non_field_errors` (cross-field `validate()`,
`UniqueTogetherValidator`) bucket keyed to the `"__all__"` sentinel.

**`update` is a true partial update via DRF `partial=True`.** `updateItemViaSerializer`
takes `ItemSerializerPartialInput` (all-optional); the resolver locates the row through
`ItemType.get_queryset(...)` (a row the caller cannot see is a not-found `FieldError`
on `id`, never an existence leak), then constructs
`ItemSerializer(instance=<row>, data=provided, partial=True, context={"request": …})`.
DRF's `partial=True` is the native partial-update mechanism (the `038` form flavor
disables each omitted non-file field so it cleans its stored value, because a bound Django form
re-validates the whole field set; a DRF serializer with `partial=True` validates only
the provided fields). So changing only `name` preserves `category` / `description` /
`isPrivate`, while a `UniqueTogetherValidator` still validates against the unchanged
`category` (DRF backfills the unchanged member from `serializer.instance` on a partial
update — a DRF behavior pinned to the verified floor, [Decision 12](#decision-12--soft-djangorestframework-dependency-and-the-100-coverage-strategy)). Write authorization is the inherited
[`DjangoModelPermission`][glossary-djangomodelpermission] default (the `add` /
`change` model perm).

### Error shapes

- A `Meta` with no `serializer_class`; a `serializer_class` that is not a
  `serializers.Serializer` subclass, or (for the `ModelSerializer`-driven contract) is
  a non-`ModelSerializer` / a `ModelSerializer` whose `Meta.model` is unresolvable; a
  bare-string / duplicate-name / unknown-name `Meta.fields` / `Meta.exclude` /
  `Meta.optional_fields` (validated against the serializer's field set); a
  `Meta.operation = "delete"`; or an empty effective field set — each raises
  [`ConfigurationError`][glossary-configurationerror] at mutation-class creation /
  finalization, naming the offending key.
- A `serializer.is_valid()` failure populates the
  [`FieldError` envelope][glossary-fielderror-envelope] (a null-object payload),
  **not** a top-level `GraphQLError`. A serializer field error keys to the GraphQL input
  field the client sent (a field the input does not expose keeps its serializer field
  name); a `validate()` / `non_field_errors` error keys to the `"__all__"` sentinel. A
  `ValidationError` raised at **`serializer.save()`** time (a custom `create()` /
  `update()`, or a model-level `full_clean()`) lands in the same envelope under the same
  keys, never a top-level error — a DRF one's `.detail` through the nested-error flattener, a
  Django one through the flat mapper with its model field names re-keyed to the input
  names ([Decision 8](#decision-8--resolver-pipeline-instantiate--is_valid--serializererrors--save--optimizer-re-fetch--payload)
  step 6).
- A write the caller is not authorized to perform
  ([`DjangoModelPermission`][glossary-djangomodelpermission] / `check_permission`
  denial) raises a top-level `GraphQLError`, **not** a `FieldError` entry — the same
  split [`spec-036`][spec-036] Decision 15 set.
- A relation id for a row the caller cannot see (a hidden `Category` `GlobalID` /
  raw pk) is a field-keyed `FieldError`, never a serializer
  `does_not_exist` / existence leak.
- Carrier columns of a forward `ForeignObject` that is not a `ForeignKey` naming a row
  the target type hides, or no row, are the relation `FieldError` on each carrier sent,
  read after `is_valid()` from the validated values (a `Meta.injected_fields` value
  included) and the row's kept or default ones
  (`django_strawberry_framework/utils/write_values.py::hidden_carrier_errors`), before
  `save()`; a `NULL` carrier names no row
  (`examples/fakeshop/test_query/test_relation_key_writes_api.py::test_carriers_naming_a_hidden_parent_answer_exactly_as_a_missing_one`,
  `examples/fakeshop/test_query/test_relation_key_writes_api.py::test_a_partial_carrier_naming_a_visible_parent_is_written`,
  `examples/fakeshop/test_query/test_relation_key_writes_api.py::test_an_update_sending_no_carrier_never_reads_the_stored_link`,
  `examples/fakeshop/test_query/test_relation_key_writes_api.py::test_an_injected_carrier_completing_a_hidden_link_refuses_the_carrier_sent`,
  `examples/fakeshop/test_query/test_relation_key_writes_api.py::test_an_injected_carrier_is_read_over_the_one_the_row_stores`).
- A sync serializer mutation whose target type has an `async def`
  [`get_queryset`][glossary-get_queryset-visibility-hook] raises
  [`SyncMisuseError`][glossary-syncmisuseerror] (coroutine closed first), the standing
  discipline.
- Importing [`SerializerMutation`][glossary-serializermutation] without
  `djangorestframework` installed raises `ImportError` with an install hint
  ([Decision 12](#decision-12--soft-djangorestframework-dependency-and-the-100-coverage-strategy)).

## Architectural decisions

### Decision 1 — Spec filename and canonical naming

The spec stem is the structured `spec-039-serializer_mutations-0_0_13` the
[`docs/SPECS/NEXT.md`][next] convention pins: the card's `039`, the
`serializer_mutations` topic slug, and the `0_0_13` target patch. It lives at
**`docs/SPECS/spec-039-serializer_mutations-0_0_13.md`**, with its `-terms.csv` and
`-rationale.md` companions under **`docs/SPECS/appx/`**.

Rationale companion — this Decision's justification and its two rejected alternatives:
[Decision 1][rationale-d1].

### Decision 2 — Card-scope boundary: the serializer flavor ships; auth stays out; the frozen `036` contracts and the `038` factory are reused unchanged

The serializer flavor covers the **serializer-validated** write path end-to-end: the
[`SerializerMutation`][glossary-serializermutation] base, the serializer-field → input
mapping, the `is_valid()` → `serializer.errors` → `save()` pipeline, and the products
live serializer surface. The adjacent auth flavor
([Auth mutations][glossary-auth-mutations], [`spec-040`][spec-040]) is separate.

It **reuses the contracts [`spec-036`][spec-036] defines and [`spec-038`][spec-038]
also rides**: the [`FieldError` envelope][glossary-fielderror-envelope] (additive, above),
the `<Name>Payload` wrapper (uniform `node` / `result` slot), the
[`DjangoMutationField`][glossary-djangomutationfield] factory (generic over the write
family — nothing serializer-specific), the
[`DjangoModelPermission`][glossary-djangomodelpermission] / `Meta.permission_classes`
/ `check_permission` write-auth seam, and the [`_resolve_model`][spec-036] /
`_validate_meta` / `build_input` / `input_type_name` / `input_module_path` /
`resolve_*` seam set. The serializer input generator is a separate module, so neither the
`036` nor the `038` generator is re-opened. [`FieldError`][glossary-fielderror-envelope] is
**additive**: the default-empty `codes` and `path` members live on the shared envelope in
[`mutations/inputs.py`][mutations-inputs], so every write flavor carries them and a
client selecting only `field` / `messages` sees no change. Additive means a member may be
added; none may be removed or retyped.

Rationale companion — this Decision's justification and its two rejected alternatives:
[Decision 2][rationale-d2].

### Decision 3 — `class Meta` surface, not graphene's `MutationOptions`

A serializer mutation is a **base class with a nested `class Meta`**
(`serializer_class` + `operation` + optional `fields` / `exclude` / `optional_fields`),
declared exactly like every other consumer surface in the package
([`DjangoType`][glossary-djangotype] / [`FilterSet`][glossary-filterset] /
[`OrderSet`][glossary-orderset], and the [`DjangoMutation`][glossary-djangomutation] /
[`DjangoModelFormMutation`][glossary-djangomodelformmutation] write bases). It is **not**
graphene's `SerializerMutationOptions` / `__init_subclass_with_meta__(serializer_class=…,
model_class=…, lookup_field=…)` keyword-options flow, and **not** a `ClientIDMutation`
lineage.

Rationale companion — this Decision's justification and its two rejected alternatives:
[Decision 3][rationale-d3].

### Decision 4 — Module and test locations: `rest_framework/` subpackage mirroring `forms/`

- **Source:** `django_strawberry_framework/rest_framework/`, split in the spirit of the
  [`forms/`][forms-sets] subpackage (its structural twin): `serializer_converter.py`
  (the DRF-field → annotation registry), `inputs.py`
  (the serializer-derived input + the namespace materialization), `sets.py`
  (`SerializerMutation` + `Meta` validation + the seam overrides), `resolvers.py`
  (the serializer pipeline), `__init__.py` (the soft-import guard,
  [Decision 12](#decision-12--soft-djangorestframework-dependency-and-the-100-coverage-strategy)),
  and [`hook_context.py`][rf-hook-context] (the frozen `SerializerHookContext`
  every consumer hook receives). It reuses [`mutations/`][mutations-fields]'s
  [`DjangoMutationField`][glossary-djangomutationfield] and
  [`FieldError`][glossary-fielderror-envelope] rather than re-declaring them.
- **Tests:** [`tests/rest_framework/`][test-rest-framework] mirroring the source
  modules (`test_converter.py` / `test_inputs.py` / `test_sets.py` / `test_resolvers.py`,
  plus `test_soft_dependency.py` and `test_dry_import_ratchet.py`); live coverage in
  [`test_products_api.py`][test-products-api] and the library live suite.

Rationale companion — this Decision's justification and its three rejected alternatives:
[Decision 4][rationale-d4].

**Shared-helper homes (outside `rest_framework/`).** The
[Cross-flavor reuse and DRY obligations](#cross-flavor-reuse-and-dry-obligations) section
single-sites the helpers every write flavor shares, so the serializer flavor imports
rather than re-implements: the **fail-loud converter dispatch skeleton** lives in
`utils/converters.py`; the **relation-decode core**
(`visible_related_object`, with the batched membership reads `pks_present` and
`objects_present`)
lives in [`utils/querysets.py`][utils-querysets] beside the shared decode primitives in
`utils/write_values.py`; the **shape-build lookup** (`get_or_store_shape_build`) in
[`utils/inputs.py`][utils-inputs]; the **build/stash core** (`build_and_stash_input`) in
[`write_mixins.py`][write-mixins]; the
**`reject_unknown_meta_keys`** typo-guard in [`utils/inputs.py`][utils-inputs], which the
set metaclasses share; the **non-delete ops constant** in `mutations/operations.py`
(`NON_DELETE_WRITE_OPERATIONS` / `NON_DELETE_OPERATION_INPUT_KIND`) and its
single-sited reject message in `write_mixins.py::require_operation`, reached
from both flavors; the **sync write-pipeline skeleton**
lives in [`mutations/resolvers.py`][mutations-resolvers]; the unified
**input-namespace trio / field-spec** and the shared conversion base
`FieldConversionBase` in [`utils/inputs.py`][utils-inputs]; the shared **leaf-error
constructors** in `utils/errors.py`; and the **`register_subsystem_clear`** seam
spans [`types/finalizer.py`][types-finalizer] + [`registry.py`][registry].

### Decision 5 — Public surface: `SerializerMutation` exported from the root, the `038`-generalized factory reused

The flavor's public surface is **six names, every one a lazy export via the root
`__getattr__`** under the shared `rest_framework/` guard, and — while DRF is a soft
dependency — every one **deliberately NOT added to `__all__`** (so `from … import *`
stays DRF-free for consumers who never write a serializer mutation; the named
`from django_strawberry_framework import SerializerMutation` still resolves through
`__getattr__`, [Decision 12](#decision-12--soft-djangorestframework-dependency-and-the-100-coverage-strategy)).
[`__init__.py`][init]'s `_DRF_SOFT_EXPORTS` map is the single enumeration:

- `SerializerMutation` — the `ModelSerializer` mutation base.
- `register_serializer_field_converter` and `SerializerFieldConversion` — the public
  converter registry and its conversion result.
- `describe_serializer_input` — the schema-shape debug helper.
- `NestedSerializerConfig` — the opt-in nested-input declaration.
- `SerializerHookContext` — the frozen hook context every consumer hook receives ([Decision 8](#decision-8--resolver-pipeline-instantiate--is_valid--serializererrors--save--optimizer-re-fetch--payload)
  step 4).

`SerializerMutation` is the only one of the six a consumer must name to declare a
mutation; the other five are the surfaces those improvements and the hook contract expose.

No serializer-specific field factory or error type: the flavor is exposed through
[`DjangoMutationField`][glossary-djangomutationfield] and returns the one shared
[`FieldError`][glossary-fielderror-envelope] envelope. The factory is generic over the
write family on three axes:

1. **Target check.** [`mutations/fields.py`][mutations-fields]'s
   `_validate_mutation_target` accepts any member of the mutation family with its
   own `_mutation_meta` that a declaration ledger records, not
   `issubclass(DjangoMutation)`. `SerializerMutation`, a `DjangoMutation` subclass,
   passes trivially.
2. **Resolver dispatch.** `DjangoMutationField._resolve` calls
   `mutation_cls.resolve_sync` / `resolve_async`, so a serializer flavor routes to
   [`rest_framework/resolvers.py`][rf-resolvers] through the entry its
   `_resolver_module` / `_resolver_entry` name, which `resolve_async` reaches by running
   `resolve_sync` in one `sync_to_async` call.
3. **The `data:` input-ref.** `_synthesized_mutation_signature` consults
   `mutation_cls.input_type_name(meta)` + `mutation_cls.input_module_path`, so the
   serializer-derived input resolves through the overrides: the ref names the mutation's
   own `<Mutation>Data` slot in the `rest_framework` input namespace
   (`rest_framework/inputs.py::serializer_input_slot`), and `SerializerMutation.build_input`
   materializes the bound input (e.g. `ItemSerializerInput`) under that slot beside its own
   name. The ref is built when the root `Mutation` class body runs, before finalization,
   and the descriptor-derived name reads finalized registry state (a relation to a
   `Meta.interfaces` Relay target is a `GlobalID` only once finalization makes it a node), so
   the ref never derives that name itself.

[`tests/mutations/test_fields.py`][test-mutations] pins the factory for
`SerializerMutation`.

Rationale companion — this Decision's justification and its two rejected alternatives:
[Decision 5][rationale-d5].

### Decision 6 — Base-class strategy: `SerializerMutation` rides the `DjangoMutation` base, `ModelSerializer`-driven

[`SerializerMutation`][glossary-serializermutation] **subclasses**
[`DjangoMutation`][glossary-djangomutation] — exactly as
[`DjangoModelFormMutation`][glossary-djangomodelformmutation] does — overriding
[`_resolve_model`][spec-036] to return `Meta.serializer_class.Meta.model`, and so
reuses the base value: the primary [`DjangoType`][glossary-djangotype] payload in the
uniform `node` / `result` slot, the [`DjangoModelPermission`][glossary-djangomodelpermission]
default (authorized for free through the model override), the visibility-scoped
`update` locate, and the optimizer re-fetch (the G2 gate keeps `select_related` /
`prefetch_related` and introduces no `.only(...)`). Its input is serializer-derived rather
than model-column derived, and `Meta.operation` is restricted to `"create"` /
`"update"` (no serializer `delete`,
[Decision 10](#decision-10--operations-create--update-no-serializer-delete)).

Because it is a `DjangoMutation` subclass it registers in the mutation declaration
registry and **rides `bind_mutations()`** at
[`finalize_django_types`][glossary-finalize_django_types] phase 2.5 — the same way
[`DjangoModelFormMutation`][glossary-djangomodelformmutation] does (no new
`bind_serializer_mutations()` entry point, the dividend of the
`ModelSerializer`-rides-`DjangoMutation` choice); its `build_input` override
materializes the input into a `rest_framework` input namespace. The flavor adds **no**
`DjangoType` `Meta` key, so [`DEFERRED_META_KEYS`][types-base] / `ALLOWED_META_KEYS`
are untouched.

The contract is **`ModelSerializer`-driven**: `Meta.serializer_class` must be a DRF
`serializers.ModelSerializer` with a resolvable `Meta.model`. A plain model-less
`serializers.Serializer` is not supported — `DjangoMutation`'s base
`_validate_meta` requires a resolvable model (it raises when `_resolve_model` returns
`None`), and a model-less serializer has no object slot to return; the
[`DjangoFormMutation`][glossary-djangoformmutation] model-less sibling
(`{ ok, errors }`, its own declaration ledger + bind) is the shape a plain `Serializer` flavor
would take ([Risks and open questions][rationale-risks]).

Rationale companion — this Decision's justification and its three rejected alternatives:
[Decision 6][rationale-d6].

**Cross-flavor reuse ([DRY obligations](#cross-flavor-reuse-and-dry-obligations)).**
Because this base overrides the **exact** seam set `DjangoModelFormMutation` uses, its
`_validate_meta` and `build_input` overrides ride shared sites rather than copying the
form cluster:
`_validate_meta` reuses `write_mixins.py::model_backed_permission_and_lock` (the
`permission_classes` and `select_for_update` checks), the shared
field-sequence normalize, the shared non-delete ops set, and returns a
`_ValidatedMutationMeta`; the `declared - allowed` typo-guard is the shared
`reject_unknown_meta_keys(name, meta, allowed)` called with the serializer's own
`_ALLOWED_SERIALIZER_META_KEYS`, and the `Meta.fields` / `Meta.exclude` pair goes through
the shared `normalize_meta_field_selection(..., flavor="SerializerMutation")` every
flavor calls, with no per-flavor re-binding wrapper; the
build/stash seam rides the shared `build_and_stash_input` core, but its
descriptor-keyed per-shape dedupe —
the `SerializerInputShape` is only knowable AFTER the build — is a post-build lookup-or-store
(`rest_framework/inputs.py::dedupe_serializer_input_shape`, over the shared
`get_or_store_shape_build`), NOT a pre-build key lookup like `forms/sets.py::_cached_build_form_input` (which would force building the shape twice);
and the
input-namespace clear **registers through the `register_subsystem_clear` seam** — a
zero-argument callable plus a stable `owner` string, registered `before_bind=True` from
the module that owns the ledger — rather than being hand-added to both the finalizer
pre-bind reset and `registry.clear()`. Because only an imported owner can register, a
DRF-absent build needs no import-guarded clear.

The serializer-specific `_validate_meta` logic is the `serializer_class`
is-a-`ModelSerializer` (+ resolvable `Meta.model`) check, `optional_fields` normalization,
`Meta.injected_fields` (normalize, then guard against the writable basis, a name still
present in the generated input and a nested serializer field), `Meta.nested_fields` including the
`create()` / `update()`-override requirement, validation of the
`get_serializer_for_schema()` field map, and the recursive writable-`source`
ownership walk.

### Decision 7 — Serializer-field → Strawberry input mapping: the serializer is the input source of truth

[`rest_framework/serializer_converter.py`][rf-converter] maps each DRF serializer
field to its Strawberry input annotation + required-ness, and
[`rest_framework/inputs.py`][rf-inputs] builds two `@strawberry.input` classes from the
serializer's **schema-time field set** — the graphene-django
`fields_for_serializer(is_input=True)` parity shape.

**Field discovery goes through an overridable schema-time hook, not a bare
`serializer_class()`.** The input is generated at finalization — *before any request
exists* — so the default `get_serializer_for_schema()` classmethod instantiates the
serializer with **no arguments** (`serializer_class()`) and materializes its **`.fields`**.
**The loud-rejection guard wraps the `.fields` materialization, not the constructor
call** — because DRF builds `.fields` **lazily**: DRF's own constructor called with no args
does **not** raise, and a context-requiring serializer (a custom `get_fields()` that reads
`self.context`, or a field whose binding needs request / tenant state) fails only at
**first `.fields` access**, not at construction. Guarding `serializer_class()` alone
would never trigger for the serializers it is meant to catch; the guard surrounds the
`.fields` read alone (per-field conversion runs later, in the input build). Many valid DRF serializers
cannot have their schema-time `.fields` materialized no-arg for this reason. For those,
`get_serializer_for_schema()` is the **explicit contract** — a consumer overrides it to
return a mapping of bound field name to DRF field whose **shape is stable and
request-independent** (it is called at class creation and again at the phase-2.5 bind, never
with a request). Under the
default discovery a `KeyError` from materializing `.fields` (a `get_fields()` reading a
missing `self.context` key) is a [`ConfigurationError`][glossary-configurationerror] naming
the override, any other exception propagates unchanged, and a `get_fields()` that raises
nothing under the empty context supplies the schema-time shape
(`django_strawberry_framework/rest_framework/inputs.py::_schema_time_fields`). A serializer
whose field set genuinely varies per request has **no single GraphQL input shape**, so it
must override the hook too: the schema cannot encode a request-dependent input. This
is the deliberate split the `038` form flavor relies on (class-level form metadata,
never a request-shaped object at schema time); the **runtime**
`get_serializer_kwargs(...)` hook
([Decision 8](#decision-8--resolver-pipeline-instantiate--is_valid--serializererrors--save--optimizer-re-fetch--payload))
is a **distinct** seam — it adds constructor kwargs to the *runtime* serializer (an extra
`context` key, a constructor argument; `data`, `instance` and `partial` are framework-owned) and cannot substitute for schema-time discovery, because finalization
precedes the first request. A field-map key (and a `Meta.nested_fields` key) is read as its
text: a `StrEnum` / `TextChoices` member is re-keyed by the exact `str` it spells, and a
non-string key (`int`, `bytes`, a lazy translation string) is refused with a
`ConfigurationError`.

**The converter is fail-loud (the [`forms/converter.py`][forms-converter] discipline,
diverging from graphene).** Dispatch is a `type(field).__mro__` walk over an
individually-registered registry with a **raising fallthrough** — **not**
`functools.singledispatch` with the graphene-django `serializers.Field → String`
catch-all (which would shadow the raise so every custom serializer field silently
became `String`, losing the `ImproperlyConfigured` parity). An ordered `isinstance`
precheck table runs first, then the scalar registry MRO walk, then a raising default. The
precheck order is itself contract: `BaseSerializer` (`ListSerializer` included) →
`ManyRelatedField` / `RelatedField` → `FileField` → `ListField` → `MultipleChoiceField`.
Two consequences a DRF migrant must know. **The nested-serializer reject runs first**, so a nested serializer
over a reverse-relation column is named as a nested field rather than misrouted as a
relation-id or list input. And **the single-relation precheck matches the broad
`serializers.RelatedField`, then rejects any non-`PrimaryKeyRelatedField`**: a
`SlugRelatedField`, a `HyperlinkedRelatedField`, or a custom writable `RelatedField` is a
[`ConfigurationError`][glossary-configurationerror] naming the field, because the package
types every relation input as an id that decodes to a primary key. Matching the narrow
`PrimaryKeyRelatedField` instead would drop those fields through to the scalar walk and
give them a wire shape the decoder cannot honor. **This fail-loud posture — and the explicit relation / file rows in particular —
is mandated by [`GOAL.md`][goal]'s non-goal**, not merely the package's house style:
[`GOAL.md`][goal] forbids "a system that silently weakens rich relations into generic
placeholders," yet graphene-django's own `convert_serializer_field` has **no** relation
registration, so related fields fall through its `serializers.Field → String` catch-all
and degrade to bare strings. Typing `PrimaryKeyRelatedField` / `ManyRelatedField` to a
target id (and raising on the unmapped) makes the package **strictly more faithful to
GOAL than the upstream it borrows from** — the divergence is required, not optional. The
mapping (graphene's `convert_serializer_field` table is the scalar-row reference, but
graphene degrades relation / file fields to `String` via its base-`Field` catch-all —
the relation / file rows below are package extensions graphene lacks, not parity):

- `CharField` (and `EmailField` / `SlugField` / `URLField` / `RegexField` via MRO,
  `IPAddressField` by its own entry) → `str`. A serializer-only `ChoiceField` → a
  **GENERATED enum** at the build site: the converter's *base* mapping is `str`, upgraded to the enum by
  `resolve_serializer_field` where `type_name` is known (the same finalize-at-the-build-site
  pattern relations / files use). Over a `ModelSerializer` `choices` column an auto-generated
  field reuses the read-side column [enum][glossary-choice-enum-generation]; a
  CONSUMER-DECLARED `ChoiceField` — even `source`-mapped to a plain (non-choice) column —
  emits the serializer-only enum too (declared choices are a schema-affecting
  override, never collapsed back to `String`). `FilePathField` stays `str` (dynamic filesystem
  choices, not a stable enum).
- `IntegerField` → `int`, `FloatField` → `float`, `DecimalField` → `Decimal`,
  `BooleanField` → `bool`, `UUIDField` → `uuid.UUID`.
- `DateField` / `DateTimeField` / `TimeField` → Python-native; `DurationField` → `str` (a
  deliberate wire scalar).
- `DictField` / `HStoreField` → `strawberry.scalars.JSON`; `ModelField` → its wrapped Django
  column's scalar.
- `JSONField` → `strawberry.scalars.JSON`; `ListField` → `list[<scalar child>]` — the
  `child` is converted **recursively through the same scalar registry**
  (`ListField(child=IntegerField())` → `list[int]`), and the element is nullable when the
  child has `allow_null=True` (`ListField(child=CharField(allow_null=True))` →
  `list[str | None]`, SDL `[String]`, the model `ArrayField` `base_field.null` rule); a
  `ListField` whose `child` is a
  **relation field or a (nested) serializer** is **out of scope** →
  [`ConfigurationError`][glossary-configurationerror] naming the field, the outermost one
  for a list nested in a list (a relation list is
  expressed via `ManyRelatedField` / `PrimaryKeyRelatedField(many=True)`, and a list of
  nested objects via a `many=True` nested serializer opted in through
  `Meta.nested_fields`, with the serializer implementing `create()` or `update()` for
  that write. The refusal names both requirements and spells the opt-in under the
  enclosing `NestedSerializerConfig` for a field of a nested serializer; a list of lists of either has
  no input shape, so that refusal names no remedy — a `ListField` must not become a
  back-door to either). A serializer-only `MultipleChoiceField` →
  `list[<generated enum>]`
  (base `list[str]`, upgraded at the build site like `ChoiceField`), and a `ListField` whose
  `child` is a single-value `ChoiceField` → `list[<generated enum>]` the same way: the child's choices are
  the declared choices (`serializer_choice_source`), the enum is named after the `ListField`
  (DRF binds the child under the empty name), the element follows the child's `allow_null`
  like every other `ListField`, and the child's `allow_blank` adds `BLANK`. A `ListField`
  whose child is a `FilePathField` stays `list[str]`, and one whose child is a
  `MultipleChoiceField` (a list per element) stays `list[list[str]]`.
- `PrimaryKeyRelatedField` → the target's id (`relation_single`), `many=True` /
  `ManyRelatedField` → `list[<id>]` (`relation_multi`); the generated field carries
  **exactly one** id annotation, **dependent on the target** — `ID` (the raw
  GlobalID string) when the target primary [`DjangoType`][glossary-djangotype] is
  Relay-Node-shaped, else the
  **scalar of the column storing the target's primary key** (a one-to-one key or
  parent-link chain followed to the column it references) — decided at the build site (a live request can only submit
  the one shape that annotation admits; the shared decode helper reads which shape from the
  target, never from the value,
  [Decision 8](#decision-8--resolver-pipeline-instantiate--is_valid--serializererrors--save--optimizer-re-fetch--payload)
  step 3).
- `FileField` / `ImageField` → [`Upload`][glossary-upload-scalar] (`file`).
- A nested `ModelSerializer` / `ListSerializer` field → **fail-loud by default**, surfaced
  as a `ConfigurationError` — UNLESS the mutation EXPLICITLY opts it in via
  `Meta.nested_fields = {"<field>": NestedSerializerConfig(...)}`, which builds the
  nested input recursively and hands the decoded nested data to the serializer's own
  `create()` / `update()` (the framework never auto-saves the relation). Nesting is opt-in only:
  an un-named nested field still fails loud.

**Where a serializer field overlaps a model column, reuse the read-side converters.**
A `ModelSerializer` field that takes model conversion for a supported `choices` column resolves
to the same generated
enum the read [`DjangoType`][glossary-djangotype] synthesizes (the symmetric wire
contract), via the read-side [scalar][glossary-scalar-field-conversion] /
[choice-enum][glossary-choice-enum-generation] registry keyed on the **backing**
`models.Field` — resolved from the serializer field's `source` (**Renamed fields**
below), not its declared name — exactly the [`forms/inputs.py`][forms-inputs]
discipline. The two key spaces (`serializers.Field` in the converter, `models.Field` on
the read side) stay strictly separate.

**The generated input must describe the same shape the runtime serializer validates, so a
model-backed relation's cardinality must agree with its backing column.** A serializer
relation field whose `many=` shape contradicts the column it is mapped over — a
`PrimaryKeyRelatedField(many=True, ...)` across a forward FK or a reverse one-to-one, or a
single `PrimaryKeyRelatedField` across a reverse FK or a many-to-many — is a
[`ConfigurationError`][glossary-configurationerror]
([`rest_framework/serializer_converter.py`][rf-converter]`::_reject_relation_cardinality_mismatch`). The
column side of that comparison is the shared column classifier
`django_strawberry_framework/mutations/inputs.py::model_column_write_kind`, which answers
`relation_multi` for every collection-valued relation (`many_to_many`, or `one_to_many`: a
reverse FK, a `GenericRelation`); once the two agree the classifier's `kind` is the
emitted one, so a `many=True` field over a reverse FK or a `GenericRelation` emits a
list-of-ids input, which is what DRF will validate.

**A model-backed relation's queryset is over the relation's own target model.** The input
decodes the ids against that model, and the write refuses a field over any other one, so a
class-level or schema-time queryset over a proxy or a subclass of the target, over the concrete
model of a proxy target or over an unrelated model is a
[`ConfigurationError`][glossary-configurationerror] at build
([`rest_framework/serializer_converter.py`][rf-converter]`::_reject_relation_queryset_model`).
This is a limit of the serializer flavor: a `ModelForm` field may look its choices up in a proxy
or a multi-table child. A queryset assigned only for a request is checked on the write
(`rest_framework/resolvers.py::_scope_specs_over_serializer`).

**Renamed fields (`source`) — supported for the simple cases, fail-loud otherwise.** A
DRF serializer field's GraphQL-facing identity is its **declared field name**, but the
model attribute it reads / writes is its `source` (default: the field name). A consumer
can declare `category_pk = PrimaryKeyRelatedField(source="category", queryset=…)` or
`full_name = CharField(source="name")`; DRF migrants rename fields routinely. The
supported `source` scope:

- **Omitted `source`** (the common case, `source == field_name`) and a **simple
  one-segment `source`** (`source="category"`) are supported. The **input attr is
  derived from the declared serializer field name** by the cross-flavor rule
  (`rest_framework/serializer_converter.py::serializer_field_input_attr`), with an
  **id-like-suffix normalization** so the relation convention does not double-suffix:
  the relation `_id` suffix is appended **only when the declared field name is not
  already id-like** (`*_id` / `*_pk`). So a relation field `category` → `category_id`
  (suffix appended, the package convention for FK `category`), `category_id` →
  `category_id` (already id-like, **no** doubled `…_id_id`), and `category_pk` →
  `category_pk` (**no** `…_pk_id`). The field carries no `name=` ([`spec-051`][spec-051]): the executing schema's
  `NameConverter` names it from the attr (`categoryId` / `categoryPk` under the default
  config, `category_id` / `category_pk` under `auto_camel_case=False`). This matters
  because DRF migrants routinely name write-only related-id fields `<name>_id` already
  (`category_id = PrimaryKeyRelatedField(source="category", …)`); appending `_id`
  regardless would emit `categoryIdId`. (A non-relation scalar field keeps its declared
  name as the attr: `full_name`, published `fullName` by default.) The **backing Django
  model field** (for the enum / relation-target resolution above) is looked up by
  **`source`**, not the field name, and a reverse relation by its accessor, the key DRF
  writes it under (`repairticket_set` for a foreign key with no `related_name`). A relation
  bound to a differing query name (`repairticket`) is a
  [`ConfigurationError`][glossary-configurationerror] naming the accessor
  (`rest_framework/serializer_converter.py::_reject_relation_query_name`): Django's model
  constructor takes that name and sets nothing, so the write would drop the relation; a
  scalar field of that name is a serializer-only field. The reverse map **preserves the declared serializer
  field name** as the `provided_data` key — DRF's `to_internal_value` reads by the
  declared key and maps it to `source` internally, so the resolver must **not**
  pre-apply `source`.
- A single relation is bound by the relation's **name**, never its column. A `source`
  spelling a forward relation's `attname` (`cat = PrimaryKeyRelatedField(source="category_id")`,
  or a declared `category_id = PrimaryKeyRelatedField(queryset=…)` whose `source` defaults to
  its name) resolves the `category` relation through `Options.get_field`, but
  `PrimaryKeyRelatedField` validates to the related **instance** and DRF writes it under the
  `source` as spelled: Django cannot insert an instance into `category_id`, so every create
  fails, and an update leaves the instance in the attribute. It is a
  [`ConfigurationError`][glossary-configurationerror] naming the field and the relation
  ([`rest_framework/serializer_converter.py`][rf-converter]`::_reject_relation_column_source`),
  for a foreign key, a one-to-one, a `to_field` key, a generic relation's content-type key and
  a multi-table parent link alike, at every opted-in nesting depth; the remedy
  `source="category"` keeps the declared name, so the GraphQL name does not move. Django's
  `pk` alias spells the same column when the primary key is a relation: `Options.get_field`
  has no `pk`, so `pid = PrimaryKeyRelatedField(source="pk")` over `PatronProfile.patron` (or
  DRF's own auto-built `pk` field there, or one over `LendingDesk`'s parent link) has no
  backing column, yet DRF hands `pk=<Patron>` to the create and Django's `pk` setter assigns
  it to `patron_id`. It is refused by the same guard, which resolves the source through
  [`utils/relations.py`][utils-relations]`::written_model_field` (the field
  a source writes, `pk` included); the remedy is `source="patron"`. A scalar over `pk` keeps
  the model-less scalar path; a relation over the `pk` alias of a scalar primary key
  (`ref = PrimaryKeyRelatedField(source="pk")` over `Item.id`) writes a scalar column, so it
  is refused as a kind mismatch
  ([Model-backed serializer type-override conflict policy](#model-backed-serializer-type-override-conflict-policy)),
  as `source="id"` is, and so is a file field over the `pk` alias of any primary key. A
  `read_only` field is dropped before the converter, so a read-only echo of the attname is
  unaffected.
- A **dotted `source`** (`source="user.email"`) is **rejected** at finalization for every
  input or injected field of a serializer with a `Meta.model`, a plain scalar included, and
  for an opted-in nested serializer field at any level: a
  [`ConfigurationError`][glossary-configurationerror] naming the field, since it maps to no
  single model column or attribute. Any other field of an opted-in nested serializer with no
  `Meta.model` may keep a dotted `source`: it is validated by that serializer and keyed by
  its declared name.
- A writable **`source="*"`** field that can reach `validated_data` (an input or injected
  field, or on a create one with a default) is **rejected** at class creation, at the root
  and at every opted-in nested level
  (`rest_framework/inputs.py::raise_writable_source_ownership_errors`).

**Serializer-only relation fields — supported via `field.queryset.model`.** A real
DRF pattern sits between "serializer-only fields are scalar inputs" and "relation targets
resolve through `source`": a **write-only `PrimaryKeyRelatedField` (or `many=True`) whose
`queryset` is not a model column** and is consumed by a custom `create()` / `update()`.
That field is *both* serializer-only *and* a relation, so the relation **target model is
resolved from the DRF field's `queryset.model`** (not from a backing FK via `source`), and
that target drives the id annotation (`ID` for a Relay target vs a raw-pk scalar, the same
target-dependent rule) and the decode-time visibility check through the target's primary
`DjangoType.get_queryset`. The **declared serializer field name is preserved** in
`provided_data` (DRF hands it to the custom `create()` / `update()`). So a relation field
resolves its target from **either** the backing FK (a `ModelSerializer` mapped relation,
via one-segment `source`) **or** `field.queryset.model` (a serializer-only relation); a
relation field with **neither** a resolvable backing column **nor** a concrete
`queryset.model` (e.g. a relation
field with `queryset=None` outside a `ModelSerializer` mapping) is a
[`ConfigurationError`][glossary-configurationerror] naming the field — there is no target
to type or visibility-check. (`PrimaryKeyRelatedField.queryset.model` is a standard DRF
attribute at the pinned floor, like `ManyRelatedField.child_relation`.) A relation over a
`GenericForeignKey` takes its target the same way: the key names no target model
(`related_model` is `None`), so
`content_object = PrimaryKeyRelatedField(queryset=Book.objects.all())` decodes its id
against `Book` and DRF's own `create()` / `update()` writes the validated book through the
descriptor, which stores its content type and pk. The key holds one object, so `many=True`
over it is a cardinality mismatch and a slug, URL, custom or scalar field over it is
refused like one over any relation column
([`rest_framework/serializer_converter.py`][rf-converter]`::resolve_serializer_field`).

**A relation target with no registered primary `DjangoType` is a build-time
`ConfigurationError`.** Whether the target model comes from the backing FK (via
`source`) or from `field.queryset.model`, the package's relation-decode promise is
**visibility-scoped**: every related id is resolved through the target's primary
[`DjangoType`][glossary-djangotype]'s [`get_queryset`][glossary-get_queryset-visibility-hook].
A target model with **no registered primary `DjangoType`** cannot honor that promise — so a
serializer relation field whose target lacks one is a **finalize-time**
[`ConfigurationError`][glossary-configurationerror] **naming the serializer field and the
target model**, not a silent runtime fallback to `Model._default_manager` (which would write
a hidden / unseeable row, overstating the visibility guarantee). This is **stricter than the
shared [`utils/querysets.py`][utils-querysets]`::visible_related_object`
helper**, which keeps a no-primary-type **default-manager fallback** for the form flavor:
the serializer flavor opts into the stricter contract by **guarding at finalization**
(so the no-primary path is unreachable at decode time), leaving the helper's form
behavior as it is.

**Requiredness, `read_only`, `optional_fields`.** A create-input field's requiredness
is the serializer field's `field.required`, minus the `Meta.optional_fields` override
(graphene's `force_optional`); a `read_only=True` field and a `HiddenField` are
**dropped from the input** (graphene's `fields_for_serializer` `is_input` rule — a
read-only / hidden field is server-supplied, not client input). `<Serializer>PartialInput`
is every input field optional.

**An update input never carries the primary key.** A writable field whose `source`
resolves (through `django_strawberry_framework/rest_framework/inputs.py::write_source_key`)
to the model's primary key or to a member column of a `CompositePrimaryKey`
(`django_strawberry_framework/utils/relations.py::is_row_key_column`) is a create input and is left out of the root
`<Serializer>PartialInput`: DRF's own `ModelSerializer` publishes a
`OneToOneField(primary_key=True)` such as `PatronProfile.patron` as a writable
`PrimaryKeyRelatedField` and a client-assigned text key such as `Edition.isbn_13` as a
writable `CharField`, and `ModelSerializer.update` would assign a sent key so that `save()`
updates or inserts a different row, while the mutation's `id` argument already names the
row. Every spelling counts: the key's own name, a renamed field whose `source` names it,
its `attname`, and the `pk` alias. A nested serializer field sourced on a key relation is
not such a field: its data is a nested mapping the consumer's own `update()` writes, never
a value assigned to the key column, so it stays an update input. A partial serializer skips
the absent field, so the
located row keeps its key. An update `Meta.fields` naming such a field raises
[`ConfigurationError`][glossary-configurationerror] at class creation, an update
`Meta.exclude` naming it is accepted as the no-op it states, and a serializer whose only
writable field is the key has no update input (the empty-input error). The field leaves the
basis before it converts, so a key relation bound to its `attname` or the `pk` alias
builds the update input while the create still refuses that binding. A nested level is
untouched: its rows are written by the consumer's own `create()` / `update()`
(`django_strawberry_framework/rest_framework/inputs.py::resolve_effective_serializer_fields`).

**Nullability and defaults — `allow_null` and `required` are two different axes.**
GraphQL input nullability and DRF requiredness are **orthogonal**, so the converter pins
them separately:

- **The annotation is nullable when the field is `allow_null=True` OR when it is optional
  in the generated input**, and every nullable field carries a `strawberry.UNSET` default
  so the key is omittable; only a `required=True, allow_null=False` field emits the bare
  non-null annotation with no default. Both halves of that disjunction are load-bearing.
  `allow_null=True` must be nullable so a legitimate `null` is accepted: DRF's
  `required=True, allow_null=True` means *"the client must send the key, but may send
  `null`,"* which a plain GraphQL input cannot express as **both** required and nullable,
  so the package makes the annotation nullable and enforces the *must-provide* half at the
  DRF layer — **omission still reaches DRF as "missing"** and `serializer.is_valid()`
  raises the field-`required` error itself. And an *optional* field must be nullable
  because the bullet below forbids fabricating a GraphQL default: a GraphQL input field
  that is neither nullable nor defaulted **is required**, so a non-null annotation on an
  omittable field would make the input un-satisfiable. Nullability and requiredness are
  therefore separate axes on the DRF side and jointly determine the emitted annotation.
- **Omission / default behavior follows `field.required` + the DRF default.** A
  `required=False` field with a serializer `default` (including `CreateOnlyDefault`) is
  **omittable** — leaving it out lets DRF apply the default; the converter does not
  fabricate a GraphQL default that would shadow DRF's.
- **Omitted vs explicit `None` are distinct and both preserved.** An omitted input key is
  **left absent** from `provided_data` (never injected as `None`), so DRF can tell *missing*
  from *explicit `null`* — the difference between "apply the default / treat as not-provided
  under `partial=True`" and "set the value to `None`." An explicitly-supplied `None` is
  **preserved** as `None` in `provided_data`.
- **`allow_blank` and the generated type.** `allow_blank=True` on a `CharField`-family
  field is not reflected in the SDL type: `String` already carries `""`, so a required
  `allow_blank=True` field stays `String!` and the serializer enforces acceptance. On a
  `ChoiceField` / `MultipleChoiceField` / `ListField` choice child it is reflected: the
  generated enum carries the `BLANK` member for `""`, because GraphQL enum coercion would
  otherwise reject the empty string before the serializer runs; a list of members is
  unwrapped element-wise before DRF reads it (`utils/write_values.py::raw_choice_value`),
  since DRF's `ChoiceField.to_internal_value` tests `data == ""` for `allow_blank` before
  it unwraps an enum member, so `[BLANK]` reaches the serializer as `[""]`. Over a model choice column, every value the choice
  field admits (its declared choice values, plus `""` when `allow_blank=True`; never `None`,
  which `allow_null` decides before DRF reads the choices), compared as
  the column reads it back, must be a value the column lists
  (`types/converters.py::choice_column_values`: the column's choice values, which carry
  `""` only when `""` is a declared column choice or the column is `blank=True` on a type
  that stores empty strings, and never the `(None, label)` pair `Choices.__empty__` adds,
  which labels the empty option and gets no member). A field whose choices carry that pair,
  as an auto-generated `ModelSerializer` field over an `__empty__` column does (DRF copies the
  column's choices), is checked on its other values only. The check reads the column's flat
  values, a grouped column's groups flattened in order (Django's `flatchoices`), while grouped
  choices remain rejected for the read enum: a declared flat choice field over a grouped
  column is checked against those values, and a field that would take the column's read enum
  over it is refused, the message offering a declared flat `ChoiceField` (over an `ArrayField`
  whose `base_field` is grouped, a `MultipleChoiceField` or `ListField(child=ChoiceField)`,
  which write the list the array stores). Any other value is a
  [`ConfigurationError`][glossary-configurationerror] at input build: the field would write a
  value the column does not list (over a flat column, one its read enum cannot serialize).
  This holds for a declared field, an auto-generated one given `allow_blank` by
  `Meta.extra_kwargs`, and a field a `get_serializer_for_schema()` / `get_fields()` hook
  returns; the message names the serializer, the field, the offending values, the column and
  the remedy (`blank=True` on the column when only `""` is missing and the column type stores
  it; otherwise remove the values from the field's choices and / or drop `allow_blank`). A
  `MultipleChoiceField` writes a list (DRF's `to_internal_value` returns one), as does a
  `ListField` with a choice child (one value per element), so both are
  checked against the column each element is stored through
  (`rest_framework/serializer_converter.py::_multiple_choice_element_column`): an
  `ArrayField`'s `base_field`, whose listed values (groups flattened) each element must be.
  Over a single-value choice column it is refused outright: the list is stored as its `str`
  (or fails to coerce) and is never one of the column's choices;
  the message names the serializer, the field and the column, and offers a `ChoiceField` for
  one value or an `ArrayField` column for many. A list-of-choices field over a column without
  `choices` (`JSONField`, plain text) is not checked: its read type has no member set, and the
  column stores what the serializer's `save()` writes.

Tests pin all three axes ([Test plan](#test-plan)): `required=True, allow_null=True` (the
annotation is nullable, omission still triggers DRF's required error, explicit `null` is
accepted), `required=False, default=…` (omittable, DRF applies the default), and
`allow_blank=True` (a `CharField` stays `String!` and the serializer enforces acceptance; a
`ChoiceField` enum gains `BLANK`; over a choice column whose read enum lacks a value the
choice field admits, the field is refused, and a `MultipleChoiceField` or a `ListField`
choice child over a single-value choice column is refused).

**Two `Meta` namespaces — the mutation's vs the serializer's.** A
[`SerializerMutation`][glossary-serializermutation]'s `Meta.fields` / `Meta.exclude`
narrows the **GraphQL input surface** (which serializer fields become input arguments) —
it does **not** restrict the serializer's own `Meta.fields` *validation* set. A DRF
migrant must not expect the mutation key to change what `serializer.is_valid()`
validates: the serializer still validates its full declared field set; the mutation key
only removes client-supplied **inputs** (and the create-required guard below rejects a
narrowing that would drop a field the serializer requires). And `Meta.optional_fields` is
a **no-op on `update`** — `<Serializer>PartialInput` is already all-optional, so a consumer
who sets `optional_fields` on an `update` mutation changes nothing; it is meaningful only
on `create`.

**Output direction — not adopted; the uniform slot takes its place.** graphene's
`fields_for_serializer(is_input=False)` builds a serializer-derived *output* type; the
package's mutation **output** is the primary [`DjangoType`][glossary-djangotype] in the
uniform `node` / `result` slot ([`spec-036`][spec-036] Decision 7). So the converter is
**input-directed** (the same way `038` declines `Meta.return_field_name`,
[Risks and open questions][rationale-risks]). `convert_serializer_field` takes the
field alone: graphene's `is_input` flag has no counterpart.

**Reverse map.** Record, per generated input field, a `utils/inputs.py::InputFieldSpec`
(the record the form flavor uses, **plus the `source` axis** Django form fields lack
— see **Renamed fields** above) so [`rest_framework/resolvers.py`][rf-resolvers] builds a
payload keyed by the **declared serializer field name** (`categoryId` → `category`; a
renamed `categoryPk` → `category_pk`), which DRF maps to `source` internally. The spec
carries eleven axes for a serializer field — `input_attr` / `graphql_name` / `target_name` /
`kind` / `source` / `related_model` / `key_attname` / `nested_specs` / `annotation_repr` /
`required` / `description` (`binds_json_text` is form-only) — and `kind` has six
members: `scalar`, `relation_single`, `relation_multi`, `file`, plus `nested_single` /
`nested_multi` for an opted-in nested serializer. `nested_specs` is what lets
the resolver's reverse map recurse, so nested error paths and nested decode key by SDL
name at every depth.

**Shape identity is the generated field specs, not only the field names** — the divergence
from the `036` / `038` generators. A generated model input's identity is
`(model, operation, frozenset(names))`, sufficient because the model column **fixes** each
field's type and requiredness, so a given name-set deterministically yields one shape; a
form input's puts the form class in the model's place and adds the content of the
`get_form_fields()` basis (`forms/inputs.py::_form_basis_content_identity`), since that hook
can vary a same-named field.
A serializer breaks that determinism two ways: (1) `Meta.optional_fields` changes a
create input's requiredness **without changing the name set**; and (2) the schema-time
`get_serializer_for_schema()` hook can return the **same field names** with different
field classes, `source`, child type, `choices`, relation kind, or requiredness. Under a
name-only identity, the first declaration would win the shape cache and silently hand a
later mutation the wrong nullability, annotation, or reverse map. So the serializer
identity is a **`SerializerInputShape` descriptor** carrying the backing serializer
class, the operation kind, the ordered emitted field specs (each with its annotation text,
its required state and its emitted **description**), the emitted **annotations**, the
normalized `optional_fields` set, and the type name. Two axes are easy to under-state and
both are load-bearing: the description is **independent** (DRF field metadata is threaded into the SDL, so a
description-only hook divergence must not share a generated class), and the annotation
axis is the **post-nullable-widening** repr taken after the optional-field widening — which
is exactly what makes a `required=True, allow_null=False` and a
`required=True, allow_null=True` pair diverge rather than collapse onto one shape. The **same descriptor** drives the per-shape **bind/build cache**, the
**generated-name derivation**, and the **materialization collision check** — one source
of truth.

**Naming + dedupe.** The canonical `<Serializer>Input` / `<Serializer>PartialInput` is
granted only when the shape's per-field identity **equals the identity the default,
no-argument schema discovery produces** (`rest_framework/inputs.py::_default_full_shape_identity`,
consumed by `rest_framework/inputs.py::build_serializer_input_class`) — not merely when the
shape happens to look full. A `get_serializer_for_schema()` hook returning a
differently-shaped "full" field set therefore takes a descriptor-derived name; granting it
the canonical name would let two distinct descriptors collide there at materialize. Any
shape that differs (narrowed by `Meta.fields` / `Meta.exclude`, `optional_fields`-modified,
or hook-varied) derives a **deterministic name from the descriptor** (a stable suffix), and
so does one declaring `Meta.fields` / `Meta.exclude` that keeps the whole default set, so
two same-name-set-but-different-shape inputs get **distinct** names rather than silently
colliding. Identical descriptors dedupe; two **distinct** descriptors that would still land
on one generated name → a finalize-time [`ConfigurationError`][glossary-configurationerror]
(the reused `materialize_generated_input_class` ledger raise, keyed by descriptor). The
name ledger is per family; a name another family also derives (a model input, a
`ModelForm` or serializer class whose name meets it, a filter or order input) is the
cross-family type-name claim at
[`utils/inputs.py::claim_generated_type_name`][utils-inputs]: identical fields merge into
one type, and two shapes fail any schema serving both with Strawberry's
`DuplicatedTypeName`, which [`DjangoSchema`][glossary-djangoschema] restates naming both
declarations. `Meta.fields` / `Meta.exclude` / `Meta.optional_fields` are normalized +
fail-loud against the serializer's field set — a **bare string (including `"__all__"`)**, a
duplicate, an unknown name, or an empty effective set raises
[`ConfigurationError`][glossary-configurationerror]. A `set` / `frozenset` `Meta.fields` raises too, since its order is the generated input's field order and folds into the input type name; `Meta.exclude`, `Meta.optional_fields` and `Meta.injected_fields` (and a `NestedSerializerConfig`'s `exclude` / `optional_fields`) accept one, stored sorted by `utils/canonical.py::canonical_sort_key` so the snapshot is the same under every `PYTHONHASHSEED` (`utils/inputs.py::normalize_field_name_sequence`'s `ordered` switch). There is **no `"__all__"`
sentinel** for these keys: the package's `"__all__"` is the non-field-error envelope key
alone, never a field selector, so an all-optional create input is expressed by listing
the fields in `optional_fields`, not by `optional_fields = "__all__"` (rejected as a
bare string, with a message pointing at the explicit list). A lazy translation string (`gettext_lazy("name")`) and a bytes-like value are bare strings here, refused with the same message ([`utils/_narrowing.py::is_text_atom`][utils-narrowing]); every lazy `Promise` counts whatever result class it wraps, so a lazy list is refused too, while a `SimpleLazyObject` is judged as the object it stands for. Every name the effective set
keeps becomes an attribute of the generated input class, so a kept name that is not a
Python identifier, or is a keyword (`"with space"`, `"9lead"`, `"class"`), raises a
class-creation [`ConfigurationError`][glossary-configurationerror] naming it, at the root
and at every opted-in nested level
(`rest_framework/inputs.py::resolve_effective_serializer_fields`); a `read_only` /
`HiddenField` or narrowed-away field never reaches the input and may carry any name.

**Create-required narrowing guard (bind-time, per declaration).** `Meta.fields` /
`Meta.exclude` are validated against the serializer field set, but a *valid* narrowing
can still drop a field `serializer.is_valid()` will require, finalizing a schema that
can never be satisfied (the client has no way to supply the omitted field). The form
flavor guards this ([`forms/inputs.py`][forms-inputs] `guard_required_fields`,
run per declaration by
[`forms/sets.py`][forms-sets] `::_cached_build_form_input` #"required-field guards");
the serializer flavor has the DRF-adapted analog,
`guard_create_required_serializer_fields`: for a **create**
input, raise [`ConfigurationError`][glossary-configurationerror] naming any **writable**
serializer field with `field.required` (and no serializer `default`) that the effective
set drops. `read_only` / `HiddenField` fields are never client inputs, so they do **not**
count as dropped-required. The guard runs **per mutation declaration, before the
shape-cache lookup**. `Meta.injected_fields` is the only subtraction and is declaration
state rather than shape identity, so an injecting mutation that materializes a narrowed
shape first cannot suppress the guard for a later non-injecting mutation reusing the
cached shape. A create's opted-in nested input runs the same guard over its
`NestedSerializerConfig.fields` / `exclude` narrowing, with no subtraction (a nested level has
no injection seam). Update inputs need no such guard — DRF
`partial=True` makes every field optional, so a dropped field is simply un-validated.

Rationale companion — this Decision's justification and its three rejected alternatives:
[Decision 7][rationale-d7].

**Cross-flavor reuse ([DRY obligations](#cross-flavor-reuse-and-dry-obligations)).** The
converter + input generator ride shared sites: the fail-loud dispatch is the shared
`(field, isinstance_prechecks, scalar_registry, fallthrough_error_factory) → conversion`
**skeleton** in `utils/converters.py` — `convert_serializer_field` supplies only its precheck table +
scalar registry, so the **GOAL-mandated no-silent-`String`-catch-all contract is
single-sited** across `forms/converter.py` and the serializer converter; the
reverse-map field spec is the unified `InputFieldSpec` (shared with the form flavor,
plus the `source` axis) sited in [`utils/inputs.py`][utils-inputs]; the
`SerializerInputShape` descriptor identity is serializer-specific, but its **cache +
clear** is a module dict and its bound `clear`, as the form and mutation caches are, and its **stash procedure**
the shared `build_and_stash_input` — though, because the descriptor cache key is only
knowable after the build, the per-shape dedupe is a post-build lookup-or-store
(`rest_framework/inputs.py::dedupe_serializer_input_shape`, over the shared
`get_or_store_shape_build`) rather than
a pre-build key lookup like `forms/sets.py::_cached_build_form_input` (which would force building the shape twice); the
input namespace is the
shared `make_input_namespace(...)` **one-ledger** trio — the form / mutation clear
shape, **not** the heavier `make_set_input_namespace` clear; the
divergent-shape suffix reuses `utils/inputs.py::pascalize_token`.
Required-field injection is declaration-scoped through `Meta.injected_fields`; constructor
hook identity is not part of guard behavior.

### Decision 8 — Resolver pipeline: instantiate → `is_valid()` → `serializer.errors` → `save()` → optimizer re-fetch → payload

[`rest_framework/resolvers.py`][rf-resolvers] runs the sync + async pipeline, reusing
the shared `036` helpers (`locate_instance` / `coerce_lookup_id` /
`authorize_or_raise` / `refetch_optimized` / `not_found_error`) by
call, not re-implementation. The shared decode primitives live in
`utils/write_values.py` (`decode_visible_relation`, `decode_visible_relation_ids`,
`decode_provided_fields`, `decode_field_handlers`, `decoded_into`,
`type_check_relation_id`, `coerce_relation_pk_or_none`, `raw_choice_value`) and the
shared leaf-error constructors in `utils/errors.py` (`field_error`,
`validation_error_to_field_errors`, `integrity_error_field_errors`,
`join_error_path`); the serializer flavor calls both and re-implements neither.

**The transaction boundary is a guarded, phase-separated pipeline, not a bare
`transaction.atomic()`.** Every phase from the permission hook until the pipeline
resolver returns — the permission hook, decode, hooks, validation, write, and re-fetch,
for all three write flavors and delete — runs under an **alias guard**
([`utils/write_transaction.py`][utils-write-transaction]`::pipeline_alias_guard`; the
locate below, which runs the target type's `get_queryset`, precedes it, and GraphQL
completion of the payload follows it): an
`execute_wrapper` on every non-pinned configured connection rejects **every** SQL
statement, with deliberately **no read/write classification** (a lexical keyword test is
bypassable — leading SQL comments, PostgreSQL `EXPLAIN ANALYZE UPDATE`, write-capable
functions invoked through `SELECT`) and **before the query executes**, since post-hoc
detection could not roll back an already-escaped cross-alias write. That covers the
signal-less `QuerySet.update()` / `bulk_create` / raw-cursor paths by construction, and a
`Model.save()`, which is refused at its first statement.
The guard grants exactly **one** narrow, phase-scoped exception: a dedicated
**authorization phase** (`utils/write_transaction.py::authorization_phase`) wraps only the
single permission-evaluation call and permits statements on the explicitly identified
**auth aliases** ([`utils/permissions.py`][utils-permissions]`::resolve_auth_aliases` — the
router's read answer for the user model, `auth.Permission` / `Group`, `contenttypes`, and
`sessions.Session`, which resolving the lazy user reads), so a divergent read/write router
that keeps auth off the write alias can still resolve the user + permission set. The router
is asked once per model, before the phase, so its read answer for these models must be one
alias through the mutation: a router that draws a replica per read can send an auth read to
an alias the phase did not open, which the guard refuses with nothing written. That
boundary is **transactional and database-enforced, never lexical**: each non-pinned auth
alias runs inside a `transaction.atomic` put in a **backend-enforced read-only mode**
(`utils/write_transaction.py::_enforce_read_only_barrier` — PostgreSQL
`SET TRANSACTION READ ONLY`, SQLite `PRAGMA query_only`, the latter read and restored to
its prior value on exit so a pre-existing setting or an enclosing barrier survives —
stack-safe) **and** unconditionally rolled back when the phase ends. Forced rollback alone
is **not** a portable barrier even against ordinary writes (non-transactional tables and
implicitly-committed DDL escape it), so an ordinary write a permission backend attempts
is refused by the database itself and discarded on rollback; a backend that cannot
provide the read-only guarantee **fails closed** — the pipeline raises rather than route
auth there. This is **not** a sandbox against a *hostile* backend: backend read-only mode
still permits side-effecting functions (PostgreSQL `nextval` / `setval` advance a
sequence and are never rolled back; a session-scope advisory lock outlives the
transaction), so the model **trusts permission backends to read only** — the barrier
contains ordinary and accidental writes, not deliberate volatile side effects, and a
deployment that cannot make that assumption must use genuinely capability-restricted
credentials for divergent-router authorization. The exception closes the instant
authorization returns — decode, hooks, and validation cannot reach the auth alias — and
evaluating permissions there fills the per-user cache as a side effect, so no pre-guard
warming step exists. It is gated on the mutation actually declaring permission classes,
so the explicit `permission_classes = []` opt-out grants no auth-alias access and never
resolves the lazy user.

**Phase separation on the pinned connection.** Permission checks, decoding, hooks,
validation, and save-kwargs preparation are **database-read-only**: on the pinned
connection the guard rejects write-shaped SQL outside the flavor's write phase
(`django_strawberry_framework/utils/write_transaction.py::pipeline_write_phase()`, opened
for exactly `serializer.save()` / `Model.save()` + M2M / `form.save()` /
`instance.delete()`). There the conservative comment-stripped allow-list
(`django_strawberry_framework/utils/write_transaction.py::is_read_only_sql`) is
**phase-ordering enforcement, not the atomicity boundary** — a false negative still
executes inside the pinned transaction and rolls back with it. `serializer.save()` runs
inside its own nested-`atomic` **savepoint**, rolled back *before* a caught DRF / Django
`ValidationError` or `IntegrityError` converts into the
[`FieldError`][glossary-fielderror-envelope] envelope, so a custom `save()` that wrote
rows and then raised leaves no partial write. The exceptions are caught **outside** the
atomic block: an `IntegrityError` escaping `save_base`'s savepoint-less inner atomic
flags `needs_rollback`, which only the enclosing atomic's own rollback clears.

The pipeline steps:

1. **Locate** (`update` only): coerce the top-level `id:` (a `GlobalID` for a Relay primary, a raw pk
   otherwise) and resolve the
   row through the target type's [`get_queryset`][glossary-get_queryset-visibility-hook]
   (a miss / hidden row, or one the id matches only through the key column's collation
   (`django_strawberry_framework/utils/querysets.py::names_row`) → a not-found
   `FieldError` on `id`, no existence leak). `create`
   has no instance lookup. This is the **only** decode that precedes authorization, and
   it is a decode of the mutation's *own* `id:` argument — never a relation
   visibility probe. **The pipeline skeleton snapshots the authorized pk immediately after
   the locate** — before the permission hook can touch the mutable located instance —
   and publishes it on the write-pipeline context
   ([`utils/write_transaction.py`][utils-write-transaction]`::WriteAliasContext.authorized_pk`).
   The located row's other field values are not snapshotted: a permission method, hook or
   validator that mutates the instance is trusted application code, and DRF's `update()`
   saves the instance as it finds it. Pk equality everywhere goes through the model pk field's own `to_python`
   canonicalization (`utils/write_transaction.py::pks_match`), never a `str()` comparison —
   a `UUID` pk spells the same row several ways, and a forged pk of the wrong shape must
   read as a mismatch. `Meta.select_for_update` governs whether the locate takes a row
   lock.
2. **Authorize** via the inherited `check_permission` / `Meta.permission_classes`,
   **before any relation decoding** — `create` authorizes the **raw input payload**
   with `instance=None`; `update` authorizes the located instance + the raw payload.
   Denial → top-level `GraphQLError`. **This ordering is a package security invariant,
   not an incidental step:** relation decoding (step 3) issues visibility-scoped
   `get_queryset` queries, so decoding *before* authorization would let an unauthorized
   caller probe related-object visibility by id — observing an auth denial vs a
   relation-specific `FieldError` for a missing / hidden / malformed / wrong-type
   related id (most visible on `create`, which needs no instance lookup at all before
   authorization). The `038` form pipeline pins exactly this
   ([`forms/resolvers.py`][forms-resolvers] #"Authorize runs BEFORE the relation decode":
   *"the decode issues visibility-scoped `get_queryset`
   queries, so running it pre-auth would let an unauthorized caller probe related-object
   visibility by id"*, in the `036` model path's locate → authorize → decode
   order); the serializer pipeline obeys the same **locate → authorize → decode**
   order.
3. **Decode** the (now-authorized) `data:` input via the reverse map into a
   serializer-field-keyed `provided_data`, using a **dedicated serializer relation
   decoder** that mirrors the `038` form decoder (serializer-field-keyed, not the
   model-attr-keyed `036` decoder). **The generated input field carries
   exactly ONE annotation, target-dependent** (Decision 7): a relation whose target
   primary [`DjangoType`][glossary-djangotype] is Relay-shaped exposes `ID` (the raw
   GlobalID string the package decodes server-side); a non-Relay / raw-pk target exposes
   the scalar of the column storing its primary key. The **shared decode helper** reads
   which shape from the **target**, never from the value
   (`django_strawberry_framework/utils/write_values.py::relation_takes_global_id`): every
   id for a Relay target meets the GlobalID decode, a malformed string or a raw integer
   (which `ID` coerces to a string) included, and anything that is not a GlobalID for the target model
   is the field-keyed relation `FieldError` in the payload, never a top-level error
   (verified: products' `test_create_item_malformed_category_id_is_relation_field_error`).
   The raw-pk / non-Relay branch is live wherever the relation target's primary is non-Relay (fakeshop's
   `createShelfViaSerializer` `branchId` into `BranchType`, and `createPrintingViaSerializer` /
   `updatePrintingViaSerializer` `editionId` / `boundWith` into the text-keyed `EditionType`),
   and package tests also drive it by **direct call**. Each id the decoder does see
   is type-checked against the relation's **target model** — resolved from the backing FK
   via the serializer field's `source`, or, for a serializer-only relation or one over a
   `GenericForeignKey`, from the DRF field's `queryset.model`
   ([Decision 7](#decision-7--serializer-field--strawberry-input-mapping-the-serializer-is-the-input-source-of-truth)) —
   resolved to the **visible** object through the related primary
   `DjangoType.get_queryset` — the same per-branch raw-pk visibility check the `036`
   model-path decoder (`decode_visible_relation_ids`) and the `038` form decoder enforce,
   over the shared `visible_related_object` — and reduced to the
   **pk** DRF's `PrimaryKeyRelatedField` expects before landing under the **serializer
   field name** (the public `data` key DRF maps to `source` internally,
   [Decision 7](#decision-7--serializer-field--strawberry-input-mapping-the-serializer-is-the-input-source-of-truth));
   a hidden / wrong-type target, or one the id matches only through the key column's
   collation (`visible_related_object` gates its row with `names_row`), → field-keyed
   [`FieldError`][glossary-fielderror-envelope]. A relation whose column stores a
   `to_field` value (the spec's `key_attname`, recorded at build at every nesting level and
   under a renamed `source`) reads only rows whose key is set
   (`django_strawberry_framework/utils/querysets.py::linkable_rows`): a visible row whose
   key is `NULL` would be stored as an empty relation, so it is the same field-keyed
   error, single and many. **The decode consumes the recorded Relay
   GlobalID strategy, never the live setting:** a `GlobalID` is decoded through the
   existing Relay decode helpers against the target type's recorded
   `effective_globalid_strategy` ([`types/relay.py`][types-relay] /
   [`types/definition.py`][types-definition], resolved once at finalization), and the
   decoder must **not** read `conf.settings.RELAY_GLOBALID_STRATEGY` or call
   `install_globalid_typename_resolver(...)` on the query path — that domain validation belongs to
   finalization, not request handling (no per-request re-read / re-validate). A
   `FileField` / `ImageField` value
   (an [`Upload`][glossary-upload-scalar]) lands in `provided_data` like any other
   value — DRF serializers read files from `data`, the deliberate contrast with the
   `038` form flavor's `data=` / `files=` split (a bound Django form reads files from
   `files=`).
4. **Construct** the serializer. **The framework builds the authoritative `data` itself
   and owns every reserved constructor kwarg**; the overridable
   `get_serializer_kwargs(self, info, *, data, hook_context)` hook is
   **constructor-only** — a seam for *additional* kwargs (an extra `context` key, a
   constructor argument such as `tenant`), never a seam for reshaping the write.
   - **The framework composes `data`** as decoded client input plus the values
     `get_serializer_injected_data(self, info, *, data, hook_context)` supplies for the
     `Meta.injected_fields` declaration, keyed by exactly those names.
   - **Consumer hooks never receive the live located instance.** Every hook
     (`get_serializer_kwargs`, `get_serializer_injected_data`,
     `get_serializer_save_kwargs`) takes a frozen
     `SerializerHookContext(operation, write_alias, instance_pk)`
     ([`rest_framework/hook_context.py`][rf-hook-context]) plus a **shallow copy** of the
     decoded data (`dict(...)`; an upload is the uploaded file itself), which for
     `get_serializer_kwargs` also holds the injected values. Each hook's
     mapping return is read with `dict(...)`; a `str` subclass key (a `TextChoices` or
     `StrEnum` member) is a string to Python's `**` and to DRF.
   - **`data`, `instance`, `partial`, `context["request"]`, and `context["write_alias"]`
     are framework-owned.** The framework sets `data` over whatever the hook returned, and
     on `update` sets `instance` to the authorized row (hooks see only its pk via
     `hook_context.instance_pk`) with `partial=True`; a hook returning `instance` or
     `partial` on `create` is outside the hook's contract. After merging the hook's other kwargs the framework
     sets `context["request"] = request_from_info(info, family_label="SerializerMutation")`
     and `context["write_alias"]` **unconditionally**, overwriting any value the hook
     returned under those keys — the same request object the inherited
     `check_permission` / `permission_classes` seam already authorized against.
     Consumer-specific context belongs under **other** keys.
   - **The runtime serializer is the one `get_serializer_for_schema()` describes**: the
     hook's field map is the contract the schema and the decode are built from, so a
     runtime field set that disagrees with it (a missing, read-only or re-sourced field, a
     relation over another model, a context-dependent `get_fields()` feeding two writable
     fields into one model attribute) is a consumer bug, not a refusal the pipeline makes,
     with two exceptions, each a [`ConfigurationError`][glossary-configurationerror] before
     `is_valid()` (`_scope_specs_over_serializer`): a runtime relation whose queryset is over
     another model than the spec's `related_model`, since scoping it by the recorded model's
     visibility would link a row that visibility never saw, and a runtime relation with no
     `queryset` of its own (`queryset=None` beside a `get_queryset()` override, or a relation
     read-only at runtime), since there is nothing to scope.
   - **Every top-level and nested relation field's queryset is composed as author
     queryset ∩ target visibility** (`_scope_relation_querysets_to_visibility` /
     `_scope_specs_over_serializer`), pinned to the operation's write alias and
     locked when `Meta.select_for_update` locks; a cross-alias author queryset **fails
     closed**. A `to_field` relation's queryset also admits only rows whose key is set
     (`linkable_rows`), the set the decode admits, so DRF's lookup refuses a `NULL`-key
     row for a decoded and a `Meta.injected_fields` value alike.
5. **Validate** via `serializer.is_valid()` — a failure maps the nested
   `serializer.errors` structure onto the
   [`FieldError` envelope][glossary-fielderror-envelope] via a **dedicated nested
   serializer-error flattener** (DRF's `non_field_errors` /
   `api_settings.NON_FIELD_ERRORS_KEY` bucket → the `"__all__"` sentinel `036` defines)
   and returns a null-object payload. `serializer.errors` is **not** the flat
   `field → [messages]` dict the `036` `validation_error_to_field_errors` handles — the
   flattener is spelled out below. Three guards bracket the validation:
   - **A storability check.** Each writable bound field whose `source` is a top-level
     `validated_data` key naming a concrete column
     (`utils/relations.py::written_model_field`;
     `django_strawberry_framework/rest_framework/resolvers.py::_written_columns`) is held to
     `django_strawberry_framework/utils/errors.py::unstorable_value` on the pinned alias,
     the rule the model flavor's decode applies. Each such field's
     `to_internal_value` is wrapped on its request-local instance, failing a converted
     root write the rule refuses before its field validators run
     (`django_strawberry_framework/rest_framework/resolvers.py::_hold_serializer_values`).
     DRF then runs its original serializer validators in their original order, with
     actual uniqueness query operations guarded as described below; a `validate_<field>`
     hook's changed value reaches those actual queries. After `is_valid()`,
     `_unstorable_value_errors` checks the final `validated_data` for root writes changed
     by either hook or later validators. Read-only defaults merged by DRF for validation
     are operands, not root writes. A
     `DecimalField(max_digits=None, decimal_places=None)` (the field a column with no
     `max_digits` needs, since DRF's `ModelSerializer` cannot build one) holds no digits,
     and a field the serializer declares itself runs no model validator (a field
     `ModelSerializer` builds carries them), so on PostgreSQL a decimal past `numeric`'s
     format its column's own validators accept (its `DecimalValidator` passes any finite
     spelling with no `max_digits`, and a zero with a huge exponent in a bounded column) is
     refused (`django_strawberry_framework/utils/errors.py::unstorable_decimal`), and on
     SQLite, which stores a decimal as an integer or its nearest double, one a bounded
     column cannot read back (stored as an infinity, or rounded past its digits) is refused
     too. A temporal or duration column is held to
     `django_strawberry_framework/utils/errors.py::unstorable_temporal`. DRF's own `overflow` answer for an
     aware datetime it cannot project onto the current time zone comes first, inside
     `is_valid()`; what it lets through (an aware time, which SQLite, MySQL and Oracle
     refuse; an aware datetime the connection's own `TIME_ZONE` projects out of years
     1..9999; one PostgreSQL stores but cannot load back; an aware time whose UTC offset
     PostgreSQL refuses, DRF projecting a datetime onto the current time zone first; an
     `ArrayField` element, which psycopg binds as text, held to the text offset rule even
     under server-side binding, and on psycopg 3 an `ArrayField` list the driver cannot dump
     as a whole (one dumper for every element: a naive time beside an aware one); a date or naive datetime a `validate_<field>` hook leaves
     for a `DateTimeField` column, held as the datetime Django stores for it, made aware in
     the default time zone, a date as its midnight; an aware datetime a hook leaves for a
     `DateField` column whose date in the default time zone leaves years 1..9999; a
     duration past 64 bits of microseconds on SQLite or MySQL, which bind it as that
     integer: Django's own save-time preparation on that alias answers for every temporal
     and duration column) is the field's `invalid`
     `ErrorDetail` `"Enter a value the database can represent."`, flattened like any
     `serializer.errors` entry, with nothing written. A nested serializer's values are
     written by the consumer's `create()` / `update()`, so none is held to the save's rule;
     each one a DRF uniqueness validator binds in a query is held to the bind's rule below.
     What DRF itself
     cannot convert never reaches the check: a naive datetime that leaves years 1..9999
     once made aware under a non-UTC `TIME_ZONE`, and an aware datetime whose UTC
     projection leaves them under `USE_TZ = False`, raise a raw `OverflowError` inside
     `is_valid()`, which each `DateTimeField` instance in the validation tree answers as
     DRF's own `overflow` error
     (`django_strawberry_framework/rest_framework/resolvers.py::_translate_datetime_overflow`).
   - **A bind check at every level.** DRF's original `UniqueValidator`,
     `UniqueTogetherValidator` (including `condition_fields`) and `UniqueForDateValidator`
     and kin run in their original order at the root and in every nested serializer.
     Their copied, write-alias-pinned querysets carry a per-instance Django `Query`
     guard (`django_strawberry_framework/utils/query_bind.py::guard_query`).
     Django's own `build_filter` owns source resolution and eager lookup preparation;
     the real compiler owns transforms, annotations, iterable RHS preparation and
     final SQL parameters. An `OverflowError` during eager preparation or compilation
     of a lookup the validator's query builds while it validates, whose path names a
     field the validator checks (that field's source as the validator queries it, alone
     or followed by `__`; a date-family validator's `date_field` year bound included),
     is that field's `invalid` error, whatever supplied the value; one in any other
     lookup, a lookup the validator's queryset already held included, names no field
     and propagates as the query's own error. A compiled bind is refused only when its
     parameter survives into the executable outer SQL and the pinned backend or driver
     would refuse it in a way DRF cannot recover, answered the same way: that field's
     `invalid` error in a lookup the field names, the query's own `OverflowError` in any
     other. SQLite's signed driver width, a PostgreSQL typed server parameter and an
     actual integer-array cast are distinct from a positive column's storage check;
     MySQL and PostgreSQL client numeric literals can compare beyond a column's stored
     range. A psycopg list dump that
     raises `DataError` before sending the statement stays with DRF's ordinary no-match
     handling. `EmptyResultSet` and a discarded predicate bind nothing. The
     source is the actual lookup expression, so an annotation alias and an `in` or
     `range` member receive the correct validator field's path. No trial SQL runs.
     DRF's `__call__` still decides required fields, instance fallback, changed values,
     null behavior and whether an exists query runs; the guard sees normal earlier
     validator mutations and DRF's read-only defaults, each evaluated once. Its
     eager filter construction can fail before a later null/unchanged skip. A value
     that reaches no preparation or compiled bind stays with DRF and the consumer's
     `create()` / `update()`; a root writable value is independently held to the
     save rule using actual writable conversion and final `validated_data`, never a
     validation-only read-only default. The conditional `Q.check` runs the installed
     Django's own `Q.check` body on the same pinned alias; an `against` value it resolves
     on the query that body builds installs the per-query guard there
     (`django_strawberry_framework/rest_framework/validator_guard.py::_GuardInstaller`),
     so that release's nullable-boolean handling and `DatabaseError` reading decide.
     DRF's own `TypeError` / `ValueError` / `DataError` no-match reading remains, while an
     overflowing preparation or an unrecoverable PostgreSQL server/cast refusal is the field's
     `invalid` `"Enter a value the database can represent."` at its dotted path,
     nothing written.
   - **Validator queryset pinning.** `_pin_validator_querysets` walks the serializer's
     validators recursively — per instance, on a copy — and pins each one's queryset to
     the operation's write alias, so a `UniqueTogetherValidator` (or any author validator)
     cannot read through a different connection than the write is pinned to.

   The flattener itself is **iterative and budget-capped**: the error
   structure mirrors client-controlled input nesting,
   so a pathological fan-out (a cyclic structure included) ends in one `"__all__"`-keyed
   `truncated` marker (`_ERROR_FLATTEN_NODE_BUDGET`) instead of unbounded work.
6. **Write** via `serializer.save()`, **wrapped by the `036` `IntegrityError` → envelope
   mapper** (`utils/errors.py::integrity_error_field_errors` — no top-level error on a
   save-time race; a refusal over a `blank=True, null=False` input column the refused
   backing-model row (the model's own, a proxy's or a multi-table child's) holds `None` on
   and its save writes (no `update_fields`, or the column
   named there by field name or `attname`; the refused save is the recorded save the
   caught exception propagated out of, or out of its explicit `raise ... from` cause or
   the refusal consumer code raised it over without `from` (or `from None`): in the
   handler's own frame, or, for a database error, anywhere (a helper, a class context
   manager's `__exit__`), since Django raises every database error it translates `from`
   the driver's error; among the errors a write flavor catches, its own causeless raisers
   are its delete refusals (`ProtectedError`, `RestrictedError`, read as a fallback's own
   failure) and the MySQL / Oracle cursor wrappers, which raise inside the driver error's
   handler (the walk stops at the driver error). So a helper's `IntegrityError("taken")`
   after its own check reads as the row's refusal, and on MySQL / Oracle a fallback's
   failure consumer code re-raises inside the row's handler (`raise err`,
   `async_to_sync`) does too; a non-database exception raised
   outside the handler's frame without `from` is not followed, and each exception is read
   once, so a chain that loops back on itself ends where it repeats. The innermost such save
   wins when saves nest, never a save the exception left through one of its own
   `pre_save` / `post_save` receivers, whatever order it was connected in,
   `django_strawberry_framework/utils/write_values.py::refused_save`), left out of a generated `required=False`
   field or sent `null` through a declared `allow_null=True` field, is that column's
   field-keyed `null` error when its own `get_db_prep_save` sends that `None` as `NULL`
   (`django_strawberry_framework/utils/write_values.py::unstorable_columns`;
   django-extensions' `JSONField`, which sends `"null"`, is never named) and the save's
   `NOT NULL` `IntegrityError` is that column's refusal
   (`django_strawberry_framework/utils/write_values.py::refused_as_prepared`), as in the
   model and `ModelForm` flavors:
   `django_strawberry_framework/rest_framework/resolvers.py::_attempted_row_integrity_errors`); `serializer.save()` runs `create()` / `update()` and handles M2M
   assignment internally (DRF's `ModelSerializer.save()` writes the instance + its
   relations). Three guards bracket the write, in order:
   - **A thread-scoped write witness** (`_write_witness`) records the backing model's
     actual writes through `post_save`, with the pk at the signal, and through a `pre_save`
     arm each backing-model save that started and whose `post_save` it has not received,
     with that save's `update_fields`: the row a refused save leaves for the
     `IntegrityError` diagnosis, and the columns it wrote. A cross-alias save the alias
     guard refuses at its first statement stays recorded; its `ConfigurationError` is no
     `IntegrityError`, so it names no column. Django
     sends `pre_save` / `post_save` with the saved row's own class, so both recorders
     hear a save of the model, a proxy of it or a multi-table child (and their proxies
     and children), the classes the saved-result check accepts a returned row of
     (`django_strawberry_framework/utils/write_values.py::saves_rows_of`); a save of the
     concrete base under a proxy model, of a sibling proxy, of a multi-table parent or of
     an unrelated model is not recorded. A create whose `create()` saves a multi-table
     child over a stored parent row is that child's INSERT (Django's `post_save` reports
     `created=True`).
   - **`get_serializer_save_kwargs` runs inside the same value-preserving, error-mapped
     closure as `save()` itself**; DRF merges its kwargs over `validated_data`.
   - **A flavor-independent pk backstop** rejects an update result whose pk drifted from
     the `authorized_pk` snapshot, and a delete whose instance pk drifts during
     authorization fails the same way. What a custom `create()` / `update()` writes to the
     relations it was handed is trusted application code: DRF's own `.set()` semantics
     apply (an explicit `[]` clears; duplicates collapse).

   **The save result is validated before the re-fetch** (`_checked_saved_result`): a
   persisted row of the backing model (a non-null pk, not `_state.adding`). What a custom
   `create()` returns is the consumer's: it must return the row it inserted. DRF's own
   `ModelSerializer.create` INSERTs (`QuerySet.create`), so the stock create meets a
   concurrent commit under a client-assigned key as the `IntegrityError` envelope. That
   INSERT is forced on the model's own table only: a multi-table parent row already stored
   under the key is updated and adopted, as in plain DRF, and a serializer that must refuse
   it saves with `force_insert=(models.Model,)` in its own `create()`. Before this check,
   an update whose save the witness saw INSERT (`created=True`) into the located row's own
   table (`_meta.concrete_model`) under the `authorized_pk` on the pinned alias returns the
   in-band `conflict` envelope on `id`, rolled back with the inserted row
   (`_guarded_serializer_write`): DRF's `ModelSerializer.update` saves through Django's
   update-else-insert, so a located row a concurrent transaction deleted after the locate
   (whole, or only a multi-table child's own table) is re-inserted, where a present row
   would have refused the INSERT.

   **The wrapper is value-preserving — the saved object is captured, not re-derived.**
   Every flavor's save rides `mutations/resolvers.py::save_or_field_errors`, which
   returns `list[FieldError] | None` and **discards the callable's return value** (it is
   shaped for paths that already hold the instance). The serializer path needs the object
   DRF returns from `serializer.save()` **and** needs the savepoint containment above, so
   it hands that wrapper a closure that opens the savepoint around `_do_save()`, which
   captures the return rather than re-deriving it (no second `serializer.save()`, no
   re-fetch from a stale `serializer.instance`):
   ```python
   saved = None
   def _do_save():
       nonlocal saved
       # called exactly once
       saved = serializer.save(**save_kwargs)
   ```
   The re-fetch (step 7) then keys off `saved.pk`. (`serializer.instance` *is* `saved`
   after a successful DRF `save()`, but pinning the captured return value keeps the
   contract explicit and the call-once guarantee testable.)
   **A save-time `ValidationError` is routed to the envelope, not raised — but DRF and
   Django `ValidationError`s have DIFFERENT shapes and take different paths.** A custom
   `create()` / `update()` / `save()` can raise either a DRF
   `rest_framework.exceptions.ValidationError` (== `serializers.ValidationError`, carrying
   a `.detail` that is the **same** arbitrarily-nested structure as `serializer.errors`)
   **or** a model-level `django.core.exceptions.ValidationError` (from a `full_clean()`
   inside `save()`, carrying Django's `error_dict` / `messages` shape — **no `.detail`**).
   Left unhandled either would escape as a **top-level `GraphQLError`**, contradicting the
   "validation → [`FieldError`][glossary-fielderror-envelope] envelope, not
   `GraphQLError`" contract ([Error shapes](#error-shapes)). So the resolver wraps the
   save closure and routes by **exception class** — they are
   **not** one branch:
   - **DRF `ValidationError`** (`rest_framework.exceptions.ValidationError` /
     `serializers.ValidationError`): route its `.detail` through the
     `serializer_errors_to_field_errors` flattener (the same nested structure
     `serializer.errors` produces).
   - **Django `ValidationError`** (`django.core.exceptions.ValidationError`): mapped by
     the shared `save_or_field_errors` wrapper (the mapping every flavor's save-time
     Django `ValidationError` takes) through the flat `036`
     `utils/errors.py::validation_error_to_field_errors`, which already reads Django's `error_dict` / `messages` shape (verified — it does **not**
     read `.detail`), with the save-time key map that re-keys each model field name
     (the field behind `spec.source or spec.target_name`, and a forward relation's
     `attname`) to its GraphQL input name
     (`django_strawberry_framework/utils/errors.py::save_time_error_key_map`, shared with
     the `ModelForm` flavor; [Decision 8](#decision-8--resolver-pipeline-instantiate--is_valid--serializererrors--save--optimizer-re-fetch--payload)),
     one level and read against the backing model only, since a Django error names no
     nested item;
     pushing a Django error through the DRF `.detail` path would `AttributeError` or
     silently lose structure.
   - **`IntegrityError`** (a concurrent-uniqueness race / residual db constraint): the
     shared `utils/errors.py::integrity_error_field_errors` leaf, mapped by the same
     `036` `save_or_field_errors` wrapper every flavor's save rides.

   The two `ValidationError` classes are caught **separately** (neither subclasses the
   other): the Django one and the `IntegrityError` inside `save_or_field_errors`, the
   DRF one by an `except` around that call, which a DRF error passes through unmapped,
   so a Django error never reaches the `.detail` path and a DRF error never reaches the
   flat mapper. Every catch sits outside the savepoint block. All three stay inside
   the one `transaction.atomic()`; none becomes a top-level error. A constraint the
   database checks only at COMMIT is raised after the save returned, so it is a top-level
   error at the mutation field instead (spec-036 Decision 8). (The non-field bucket
   maps to `"__all__"` in **both** flatteners via the shared `NON_FIELD_ERROR_KEY`, so the
   envelope key convention is uniform regardless of which path fired.)
7. **Re-fetch** the saved object (by `saved.pk`) + optimizer-plan
   ([Decision 9](#decision-9--optimizer-composition-the-modelserializer-payload-re-fetch-rides-the-spec-036-g2-path)),
   and **return** the `<Name>Payload` (`node` / `result`).

The whole pipeline runs inside one `transaction.atomic()`, and the async path runs the
sync body in one `sync_to_async(thread_sensitive=True)` call — the same boundary
`036` / `038` set. A sync path meeting an `async def`
[`get_queryset`][glossary-get_queryset-visibility-hook] raises
[`SyncMisuseError`][glossary-syncmisuseerror] (coroutine closed first).

**`serializer.errors` is a recursive structure — the flattener pins a deterministic
path encoding.** Unlike a Django form's / model's flat `field → [messages]` errors
(which the `036` `validation_error_to_field_errors` handles by reading a one-level
`ValidationError.error_dict` with a `messages` fallback), DRF's `serializer.errors` is
an **arbitrarily nested** structure: `ErrorDetail` strings, lists, `ReturnDict` /
`ReturnList`, the **indexed child errors** a `ListField` /
`ListSerializer` produces (`{"tags": {0: ["…"], 2: ["…"]}}`), the keyed ones a `DictField`
produces, a dict detail a field validator raises, and the `api_settings.NON_FIELD_ERRORS_KEY`
bucket — while the shared
[`FieldError`][glossary-fielderror-envelope] is flat (`field: str`,
`messages: list[str]`). Nesting arises without any opted-in nested serializer
([Decision 7](#decision-7--serializer-field--strawberry-input-mapping-the-serializer-is-the-input-source-of-truth)):
`ListField` and `DictField` are **supported input field kinds**
that produce nested errors. So [`rest_framework/resolvers.py`][rf-resolvers] owns a
**dedicated nested-error flattener** (`serializer_errors_to_field_errors`, **NOT** the
`036` mapper) with a **pinned path convention**: it walks the error tree depth-first,
joining dict keys and list indices with `.` into a dotted path (`items.0.name`,
`tags.2`); it normalizes DRF's `NON_FIELD_ERRORS_KEY` to the package's `"__all__"`
sentinel at **every serializer** level (a top-level `validate()` error → `"__all__"`; a nested
non-field error → `<path>.__all__`), while the keys inside a JSON, dict or list input are the
value's own and keep their spelling, so a `DictField(child=<serializer>)` member's non-field
error stays `<path>.non_field_errors`; and it emits **one
[`FieldError`][glossary-fielderror-envelope] per leaf path** with all leaf
`ErrorDetail` values coerced to `str`. No nested structure is stringified into a single
message, and **no child error is dropped** — the failure mode an ad-hoc `str(errors)`
would hit. The flattener is the serializer-flavor analog of the model/form
`validation_error_to_field_errors`, but walks the nested tree; both terminate in the same shared
envelope.

**Error field names are keyed to the GraphQL input path, not the serializer path.**
This is the rule every flavor follows (`spec-036` Decision 7): a decode error,
`serializer.errors`, and a validator error (`full_clean()`, `form.errors`, a Django
`ValidationError` raised by save-time code, a serializer save included) all key to the GraphQL input field
the client sent. `serializer.errors` keys are **serializer field names** (`category`,
`full_name`), but a client submitted **GraphQL input names** (`categoryId`, `fullName`).
The flattener maps each path segment **through the key map** to the GraphQL input name
when that serializer field has a generated input field — so a validation error on
`category` is reported as `FieldError(field="categoryId")` and `full_name` as
`FieldError(field="fullName")`, **aligning the envelope with the relation-decode errors of
step 3** (which already key by the submitted input name) and with what the client can act
on. The `"__all__"` non-field sentinel is preserved as-is (it has no input field). **If an
error references a field with no input field in the surface** — a field the serializer
still validates but the mutation did not expose (narrowed out, or
read-only-but-still-validated) — **its validator-side name is kept** (the serializer
field name here, the model field name on the save-time Django branch below), because
there is no GraphQL input path to report; a rename onto such a name lets two errors share
one key, which is documented rather than refused. **The re-keying runs at every depth,
not only the root**: the key map is the shared
`django_strawberry_framework/utils/errors.py::build_error_key_map` over the specs named
as the executing schema published them
(`django_strawberry_framework/utils/inputs.py::published_input_specs`), recursive over
`InputFieldSpec.nested_specs`, and each segment re-keys through
`django_strawberry_framework/utils/errors.py::rekey_error_segment` after the flattener
normalizes DRF's `non_field_errors` bucket to `"__all__"`
(`django_strawberry_framework/rest_framework/resolvers.py::_error_node_children`), so a
nested child field, alias, or relation suffix reports its SDL name
(`shelves.0.altBranches`, never `shelves.0.alt_branches`), a failing item's index carrying
its level's map whether DRF lists the items or keys the failing ones by index; numeric
indexes, a
`JSONField`'s own keys, and the `"__all__"` non-field sentinel are preserved as they are.
**A Django `ValidationError` raised during `save()` keys to input names too, top level only:** it names MODEL
fields, so its key map is built from the model field behind `spec.source or spec.target_name`
(its name and, for a forward relation, its `attname`, via
`django_strawberry_framework/utils/errors.py::model_field_error_names`;
`django_strawberry_framework/utils/errors.py::save_time_error_key_map`),
and a model `name` behind `full_name = CharField(source="name")` reports as `fullName`,
a model `category_id` behind the `category` relation as `categoryId`. The map is read
against the backing model only: a Django error names no model or nested item, so a
`name` raised about a nested item lands on the root input backing the root model's `name`
(or stays `name` when no root input backs it), never on `shelves.0.name`. A nested item
fails at save time through a DRF `serializers.ValidationError` in the nested shape
(`{"shelves": [{}, {"code": [...]}]}`), which the nested-error flattener keys to the item's path
(`shelves.1.code`).
Every key map is built on the failure branch only; a successful write builds none. The
choice is locked by a **live renamed-field error test** ([Test plan](#test-plan)), not only
a plain `name` error, so decode errors, validation errors, and renamed-field errors all
agree on the key space.

**`update` is DRF-native partial (the divergence from `038`).**
Where the `038` form flavor keeps every declared field on the bound form and disables
each omitted one so it cleans its stored value (a bound Django form re-validates the
whole field set), a DRF serializer with `partial=True` validates **only the provided
fields** natively — so `update` passes `provided_data` directly with `partial=True`. This
is simpler and is the DRF idiom; a `UniqueTogetherValidator` still validates the
provided field against the instance's unchanged members.

Rationale companion — this Decision's justification and its three rejected alternatives:
[Decision 8][rationale-d8].

**Cross-flavor reuse ([DRY obligations](#cross-flavor-reuse-and-dry-obligations)).** This
pipeline carries the package's load-bearing **security ordering** (authorize → decode), so
its DRY promotions matter most. The whole **sync orchestration** — the
`transaction.atomic()` boundary, the create-vs-update branch, the `coerce_lookup_id →
locate_instance → not_found_error → authorize_or_raise` preamble, and the
`refetch_optimized` → slot-payload tail — rides the shared
`run_write_pipeline_sync(...)` skeleton, which is **the one write skeleton every flavor
rides**: model `DjangoMutation` create / update / **delete**, `DjangoModelFormMutation`,
this serializer flavor, and the **model-less plain form**. The callback contract is what
keeps it small rather than generic: the skeleton owns atomicity, locate, the not-found
payload, **authorization before `decode_step`**, the `conflict` answer for a failed step
over a located row a probe finds gone, the optimizer re-fetch, and payload construction;
each flavor supplies only
`decode_step(instance) -> decoded data | StepFailure`,
`write_step(mutation, instance, decoded) -> saved instance | StepFailure` (a `StepFailure` wraps the
step's `list[FieldError]`, so a product that is itself a list never reads as a failure; the serializer's is
construct / `is_valid()` / `save()`), and — where the default tail does not fit — a
`tail_step(saved)`, which is the delete flavor's snapshot-before-delete payload. A
model-less mutation, having no primary type, takes the `{ ok: true }` tail. Every one of
those variations is a callback, so none of them re-spells the security ordering — the
**authorize-before-decode invariant is single-sited** across every flavor. The relation
decoder re-keys over the shared `visible_related_object` (in
[`utils/querysets.py`][utils-querysets]) instead of forking a third object-returning,
field-keyed decoder. And the `serializer_errors_to_field_errors` flattener —
serializer-specific — shares the `NON_FIELD_ERROR_KEY` sentinel and the
`utils/errors.py::field_error` leaf constructor with the flat mapper, so the DRF
`non_field_errors` → `"__all__"` convention cannot drift between the flat `036` mapper and
this nested-error one (step 5).

### Decision 9 — Optimizer composition: the `ModelSerializer` payload re-fetch rides the `spec-036` G2 path

The payload's object is re-fetched by pk and routed through
[`DjangoOptimizerExtension`][glossary-djangooptimizerextension] for the response
selection through the **same** `036` re-fetch path (`refetch_optimized`) the
model-driven and form mutations use. Because the operation is a **mutation**, the
[`spec-035`][spec-035] **G2** gate keeps `select_related` / `prefetch_related` and
introduces no `.only(...)` column deferral on a queryset that carries none (a projection
the target type's default manager carries is widened to the selection) — so the
re-fetched instance carries no deferred-field set of the optimizer's making. The re-fetch is **by pk, without the visibility
`get_queryset` filter** (the actor just wrote the row — the `036` re-fetch exception to
[`GOAL.md`][goal] crit-4), so the payload row carries none of the hook's annotations either,
and [`spec-036`][spec-036] Decision 9 names where to put one a payload field reads. There is
no serializer-specific optimizer code.

Rationale companion — this Decision's justification and its one rejected alternative:
[Decision 9][rationale-d9].

### Decision 10 — Operations: `create` / `update`, no serializer `delete`

`Meta.operation` is restricted to `"create"` / `"update"` for
[`SerializerMutation`][glossary-serializermutation]; a `"delete"` is **rejected** at
class creation with a [`ConfigurationError`][glossary-configurationerror]. This matches
graphene-django's `model_operations = ["create", "update"]` default and the `038` form
flavor (a `ModelForm` / serializer validates + writes, it does not delete). A `delete`
write stays the model-driven [`DjangoMutation`][glossary-djangomutation]
(`Meta.operation = "delete"`) the consumer already has.

The package's per-operation `Meta.operation` (one mutation per op) is used rather than
graphene's runtime-dispatched `Meta.model_operations` list (one mutation handling both,
dispatched by whether the lookup field is in the input) — the uniform-with-`DjangoMutation`
convention. graphene's `Meta.model_operations` / `Meta.lookup_field` keys are recorded
as deliberate non-adoptions in [Risks and open questions][rationale-risks].

**`Meta.operation` is mandatory** (no default), and [`GOAL.md`][goal]'s crit-6
serializer example declares it. The model-driven base requires an explicit `operation`
too — `DjangoMutation`'s `_validate_meta` rejects a missing key (it must be in
`{"create", "update", "delete"}`, [`spec-036`][spec-036]), and the `038`
`DjangoModelFormMutation` follows suit. Defaulting `operation = "create"` for the
serializer flavor alone would make it the **only** write flavor that infers the
operation — breaking the "Meta mental model carries over" (crit 7) uniformity. The
crit-7 friction this leaves for a `graphene-django` serializer-mutation migrant — who
runs one auto-dispatching `model_operations = ["create", "update"]` mutation — is that
they must (i) add an `operation` key and (ii) split that one mutation into two. That
friction, and the `model_operations`-alias affordance that would soften it, are owned by
the [Risks and open questions][rationale-risks] `model_operations` item.

**Cross-flavor reuse ([DRY obligations](#cross-flavor-reuse-and-dry-obligations)).** The
`{create, update}` set the serializer `_validate_meta` checks against is **byte-identical**
to the form flavor's (both being "a validating write flavor that does not delete"), and
`mutations/operations.py::_VALID_OPERATIONS` is the `{create, update, delete}` superset. One
`NON_DELETE_WRITE_OPERATIONS` constant lives in `mutations/operations.py`. **Both** the form
and serializer `_validate_meta` overrides pass it to `write_mixins.py::require_operation`,
the one read-and-gate the model flavor calls with the superset, which adds the "no
serializer/form delete" message whenever the set it is given has no `"delete"`, so the rule
and the message single-site.

Rationale companion — this Decision's justification and its two rejected alternatives:
[Decision 10][rationale-d10].

### Decision 11 — Write authorization: reuse the `036` seam (`DjangoModelPermission` for the `ModelSerializer`)

The flavor inherits the [`spec-036`][spec-036] Decision 15 write-authorization seam
unchanged: `Meta.permission_classes` defaults to `[DjangoModelPermission]`, which
checks the model the class resolved at declaration through the `_resolve_model`
override (`Meta.serializer_class.Meta.model`) and enforces the Django `add` / `change`
model perm (`create` requires `add`, `update` requires `change`). An anonymous or
under-privileged caller is denied with a top-level `GraphQLError` before any write.
Write authorization stays **separate** from [`get_queryset`][glossary-get_queryset-visibility-hook]
visibility (can-view ≠ can-write) and from the serializer's own validation. The
`check_permission(self, info, operation, data, instance=None)` override point is the
escape hatch, exactly as for the model and form flavors.

Rationale companion — this Decision's justification and its one rejected alternative:
[Decision 11][rationale-d11].

### Decision 12 — Soft `djangorestframework` dependency and the 100%-coverage strategy

`djangorestframework` is a **soft runtime dependency**: the package top-level import
must succeed without DRF installed, and importing
[`SerializerMutation`][glossary-serializermutation] (or any `rest_framework/` module)
without DRF raises `ImportError` with an **install hint**. Because the package root
[`__init__.py`][init] uses **eager imports + an explicit `__all__` tuple**
(`SerializerMutation` cannot be a plain import line — that would make
`import django_strawberry_framework` fail when DRF is absent), the export is **lazy via
a root-level `__getattr__`** (PEP 562). The exact, pinned behavior:

| Import | Behavior |
| --- | --- |
| `import django_strawberry_framework` | **Always succeeds** — DRF absent or present. The root never eagerly imports `rest_framework/`. |
| `from django_strawberry_framework import SerializerMutation` | Triggers the root `__getattr__("SerializerMutation")`, which imports `rest_framework.sets`. DRF present → the class; **DRF absent → `ImportError` with the install hint**. |
| `import django_strawberry_framework.rest_framework` (or any submodule) | The `rest_framework/__init__.py` guard runs first — DRF absent → `ImportError` with the hint. |
| `from django_strawberry_framework import *` | **Always succeeds and omits `SerializerMutation`** — the name is **not** in `__all__` while DRF is soft, so a star import never resolves it through `__getattr__` and never trips the DRF guard. |

The subpackage initializer runs the guard and reaches the same install hint for
direct subpackage imports and named root exports. The guard uses
`utils/imports.py::require_optional_module` to chain the original import failure.

**`SerializerMutation` is a public lazy export but is NOT added to `__all__` while DRF is
a soft dependency.** Star import (`from … import *`) consults `__all__` and accesses
each listed name — so a name in `__all__` that only resolves through a DRF-guarded
`__getattr__` would make `from django_strawberry_framework import *` **raise `ImportError`
for a DRF-absent consumer who never touches serializers** (Python binds every `__all__`
name via `__getattr__`, and every root `__all__` name is eagerly bound). That would break
the soft-dep promise ("a consumer who never writes a serializer mutation never needs DRF"), so
`SerializerMutation` stays **out of `__all__`**: the **named** import
(`from django_strawberry_framework import SerializerMutation`) still works through the root
`__getattr__` — named imports do not consult `__all__` — and `SerializerMutation` is
documented as a public lazy export in the GLOSSARY. (If DRF ever becomes a hard dependency,
it joins `__all__` then; until then, star-import membership is the one thing that would
re-break the soft-dep contract.)

**The root `__getattr__` resolves each lookup through the target submodule.**
Python can reuse an already imported submodule. The guard runs again after eviction
of the framework subpackage. The resolved export is left out of the root module's globals
so an earlier successful lookup cannot satisfy a later lookup after eviction.

The coverage tension is the load-bearing constraint: the package gates **100%
coverage** (`fail_under = 100`, `source = ["django_strawberry_framework"]`), and the
flavor carries package tests **and** a live `ModelSerializer` test — both of which need
DRF *present* to exercise the `rest_framework/` code, while the DRF-absent guard path
needs DRF *absent* to cover its raise. The resolution (points 1–2 are the
[`spec-037`][spec-037] `pillow` posture: kept out of runtime deps, in the dev group so
the suite covers the image path; point 3 is the guard pattern the `rest_framework/`
guard shares with `require_channels()` and the toolbar leaf, each delegating to
`utils/imports.py::require_optional_module`):

1. **DRF stays out of `[project].dependencies`** — it remains a soft runtime dep. A
   consumer who never writes a serializer mutation never needs DRF.
2. **`djangorestframework` is in `[dependency-groups].dev`**, so the test environment
   has it; the suite exercises every `rest_framework/` branch and the live products
   serializer surface, meeting `fail_under = 100`. **The dev-group floor clears the CI
   matrix under `-W error`:** [`django.yml`][django-workflow]'s Python × Django cells
   run under [`pytest.ini`][pytest-ini]'s `filterwarnings = error`, so the pinned DRF
   release must **import and run warning-free** on the newest Python + Django cell —
   DRF's Django support lags Django releases. **The verified floor is
   `djangorestframework>=3.17.0`** — the first release adding Django 6.0 + Python 3.14
   support, warning-free under `-W error` across the matrix with **no** DRF-origin
   `ignore::` line. That floor is written in **five gated places that must agree**: the
   `[dependency-groups].dev` `djangorestframework>=<floor>` pin in
   [`pyproject.toml`][pyproject], `utils/imports.py::DRF_FLOOR` (which the `rest_framework/`
   guard's install hint interpolates), the re-typed `_HINT_SUBSTRING` test literal, the CI
   floor cell's pin in [`django.yml`][django-workflow], and the floor policy in
   `docs/builder/BUILD.md`; tests compare the constant, the floor cell and the policy to the
   pin, and the hint to the literal. This Decision is the floor's
   rationale, not one of the gated places.
3. **The DRF-absent import-guard path is covered by simulated absence** — a package test
   forces the `ImportError` branch through the importlib-native **`sys.modules["rest_framework"]
   = None` sentinel** ([`tests/_soft_dependency.py`][test-soft-dependency]`::simulated_absence`,
   the shared helper every soft-dependency suite uses), never by monkeypatching
   `builtins.__import__`: the guards go through `importlib.import_module`, which consults
   `sys.modules` directly and never calls `__import__`, so an `__import__` patch leaves the
   guard unreached and the test passes without exercising anything. The test asserts the
   install-hint message on **all three** raising entry points (the root `__getattr__("SerializerMutation")`, an
   `import …rest_framework`, and an `…rest_framework.sets` import), while
   `import django_strawberry_framework` itself still succeeds — DRF is actually
   installed in the test env, so this is the only way to cover **both** branches at
   100%. The test must **evict the module caches for both `rest_framework*` AND
   `django_strawberry_framework.rest_framework*`** (`sys.modules` pop / `importlib`
   reload) **and delete the root `django_strawberry_framework.SerializerMutation`
   attribute** (or reload the root package) before forcing the failure — otherwise an
   earlier import in the same test process leaves the submodules cached *or* the root
   symbol bound and **masks** the missing-dependency path (it would pass on a stale
   import, defeating the test). The root `__getattr__` not memoizing the class (above)
   means the root attribute only exists if a test bound it, so the eviction is a clean
   reset. The root-import half additionally runs in a **fresh subprocess**, which is
   strictly stronger than an in-process re-import: it can catch a newly-introduced eager
   `rest_framework` import at the package root, which a re-import inside an already-warm
   process cannot.
4. **The example assumes the dev group** (DRF, like `pillow` / `faker`, is a
   dev / test artifact) — the products schema wires the serializer mutation
   unconditionally and the example settings deliberately do not add `"rest_framework"`
   to `INSTALLED_APPS` (a flat `ModelSerializer` needs no app registry).

Rationale companion — this Decision's justification and its three rejected alternatives:
[Decision 12][rationale-d12].

### Decision 13 — Live coverage: products grows a `ModelSerializer` mutation

Products carries a [`serializers.py`][products-serializers] with an `ItemSerializer`
(`serializers.ModelSerializer` over `Item`, with a `validate_name` / `validate()`) and a
`RenamedRelationItemSerializer`, plus an `ItemHoldSerializer` over `ItemHold`, and
[`products/schema.py`][products-schema] carries `CreateItemViaSerializer` /
`UpdateItemViaSerializer` / `CreateItemViaRenamedSerializer` / `CreateItemHoldViaSerializer`.
The [`examples/fakeshop/test_query/README.md`][test-query-readme] #"Live-first, both verdicts, and the must-not." /
[`docs/TREE.md`][tree] #"Coverage priority." mandate is absolute: a
`django_strawberry_framework/` line reachable by a real fakeshop `/graphql/` request
**must** be covered in [`test_products_api.py`][test-products-api] (or another live
suite). So [`test_products_api.py`][test-products-api]
(seeded via `seed_data` / `create_users`) is the **primary** harness and proves, live,
**every consumer-reachable resolver branch**: create / update happy paths; `categoryId`
reverse-map validate-and-write through the serializer's `category`
`PrimaryKeyRelatedField`; partial-update preservation (a `name`-only update preserves
`category` / `description` via `partial=True`, and a `UniqueTogetherValidator` /
`unique_item_per_category` fires on a one-field change — the fire is DRF's
`UniqueTogetherValidator` backfilling the unchanged `category` from `serializer.instance`,
a **DRF behavior, not a package one**, pinned to the verified DRF floor
([Decision 12](#decision-12--soft-djangorestframework-dependency-and-the-100-coverage-strategy))); the `serializer.errors`
envelope (`validate_<field>` keyed to its field; a cross-field `validate()` error keyed
to `"__all__"`); write authorization; the visibility-scoped `update`; the
hidden-`Category` relation-visibility `FieldError` and **authorize-before-decode**; the
**multipart `Upload` → [`Item.attachment`][products-models]** write (real
`django.test.Client` multipart, the [`test_uploads_api.py`][test-uploads-api]
precedent); the **request-context** `validate()` path (proving the injected
`context={"request": …}` lands); and the **G2 re-fetch query shape**. The
package-internal [`tests/rest_framework/test_resolvers.py`][test-rest-framework] keeps
the residue a live query cannot drive, plus direct calls into the relation decoder
([Test plan](#test-plan)).

Rationale companion — this Decision's justification and its three rejected alternatives:
[Decision 13][rationale-d13].

### Decision 14 — Version bumps are owned by the joint `0.0.13` cut

The serializer flavor first shipped in the `0.0.13` release, alongside the auth
mutations ([`spec-040`][spec-040]). The release is single-sourced in `__version__` in
[`__init__.py`][init]; `uv.lock` resolves the `djangorestframework` dev dependency
([Decision 12](#decision-12--soft-djangorestframework-dependency-and-the-100-coverage-strategy)).

Rationale companion: [Decision 14][rationale-d14].

## Cross-flavor reuse and DRY obligations

The serializer flavor reaches the resolver pipeline through the shared `036` helpers by
call, rides [`DjangoMutationField`][glossary-djangomutationfield] as every flavor does,
and builds inputs through [`utils/inputs.py`][utils-inputs]'s
`build_strawberry_input_class` / `materialize_generated_input_class`. Beyond that, every
helper more than one write flavor needs has **one shared home** — the model, form and
serializer flavors import it rather than each carrying a copy. This section is the
binding list of those homes; each is pinned into its Decision and its Slice DoD line,
and the per-module import manifest at the end is the DoD-checkable "DRY contract."

Field-sequence normalization has one home,
`utils/inputs.py::normalize_field_name_sequence(..., flavor=…)`, which every flavor reaches
through `write_mixins.py::normalize_meta_field_selection` for its `Meta.fields` /
`Meta.exclude` pair; the leaf-error constructor
`utils/errors.py::field_error(path, messages, *, codes=None)` is the shared base case both
flatteners call, alongside the `utils/errors.py::NON_FIELD_ERROR_KEY` sentinel; and
[`registry.py`][registry]`::register_subsystem_clear` is the one clear-registration seam.

### Confirmed reuse — lock as import obligations

Each is a Slice DoD line of the form **"imported from `<module>`, not re-implemented"**,
held by the identity ratchet where a symbol is shared:

- **By call from [`mutations/resolvers.py`][mutations-resolvers]** (Decision 8):
  `run_write_pipeline_sync` and `make_resolver_entry`. The `036` locate / authorize /
  re-fetch / payload helpers (`locate_instance`, `coerce_lookup_id`, `authorize_or_raise`,
  `refetch_optimized`, `not_found_error`, `payload_cls_for`) are reached
  **through** that skeleton rather than called directly — which is the point of the shared
  skeleton: the serializer flavor cannot re-order the security preamble because it does
  not own it.
- **By call from [`utils/`][utils-permissions]:**
  `utils/permissions.py::request_from_info(info, family_label="SerializerMutation")`
  (it accepts a family label); `utils/inputs.py::build_strawberry_input_class`
  (materialization goes through the shared one-ledger namespace trio, not
  `materialize_generated_input_class` directly); the `utils/write_values.py` decode
  primitives `decode_visible_relation`, `decode_visible_relation_ids`, `decode_provided_fields`,
  `decode_field_handlers` and `decoded_into` (which run `raw_choice_value`,
  `coerce_relation_pk_or_none` and `type_check_relation_id` themselves); and the `utils/errors.py` leaf constructors.
- **Conceptual contracts reused:** the [`FieldError`][glossary-fielderror-envelope]
  envelope + the `utils/errors.py::NON_FIELD_ERROR_KEY` (`"__all__"`) sentinel, the
  `<Name>Payload` `node` / `result` slot (`payload_object_slot` / `build_payload_type`),
  the `_resolve_model` / `_validate_meta` / `build_input` / `input_type_name` /
  `input_module_path` / `resolve_sync` / `resolve_async` seams, `bind_mutations()`, and the
  [`DjangoModelPermission`][glossary-djangomodelpermission] write-auth seam.
- **The field factory:**
  [`mutations/fields.py`][mutations-fields]'s [`DjangoMutationField`][glossary-djangomutationfield]
  checks declaration-ledger membership, so the serializer base needs nothing
  serializer-specific there (Decision 5).
- **No bespoke declaration registry.** `write_mixins.py::DeclarationRegistry`
  is a **shared class** the model path itself instantiates (the model-less plain
  `DjangoFormMutation` holds a second instance with its own store), and a
  `DjangoMutation`-subclass serializer rides `register_mutation` / `bind_mutations()` — so
  there is **no** `register_serializer_mutation` / `bind_serializer_mutations`
  (Decision 6). A plain model-less serializer flavor (the only case that would want its own
  store) is not supported.

### Promotions to single-site now (third-copy forks)

| Shared helper | Home | Serializer obligation | Pin |
| --- | --- | --- | --- |
| **Relation-decode core** | `visible_related_object(related_model, pk, info, async_recourse, key_attname=None) -> models.Model \| None` (plus the batched `pks_present(queryset, query_pks, key_attname=None) -> dict[object, object]` over `related_visibility_queryset_or_default(related_model, info, async_recourse)`, which maps each visible pk, keyed by its column value (`utils/querysets.py::identity_key`, so `"3"` and `3`, or a decimal `2.50` and a stored `2.5`, are one pk), to the key the relation stores for that row: the pk itself, or the `key_attname` column; `objects_present` answers the same rows as objects, which the form's M2M decode projects; the single helper gates the row its lookup returned by the same value, `utils/querysets.py::names_row`) in [`utils/querysets.py`][utils-querysets], beside `related_visibility_queryset`, whose composition it uses; the form decoder and the model flavor's `decode_visible_relation_ids` ride the same visibility composition | The serializer relation decoder re-keys over `visible_related_object` / `utils/write_values.py::decode_visible_relation_ids`; it does **not** re-implement the visibility / membership check. The serializer is **stricter on the no-primary-type case** — it guards at finalization (a relation target with no registered primary `DjangoType` is a `ConfigurationError`), so it never reaches the helper's default-manager fallback, which stays the **form flavor's** behavior | [Decision 7](#decision-7--serializer-field--strawberry-input-mapping-the-serializer-is-the-input-source-of-truth) + [Decision 8](#decision-8--resolver-pipeline-instantiate--is_valid--serializererrors--save--optimizer-re-fetch--payload) + Slice 3 resolver checklist |
| **Non-delete operation set** | `NON_DELETE_WRITE_OPERATIONS` in `mutations/operations.py` (the `{create, update, delete}` superset is `_VALID_OPERATIONS` there), with its reject message in `write_mixins.py::require_operation`, reached from both flavors | Call `require_operation(..., allowed=NON_DELETE_WRITE_OPERATIONS)`; the "no serializer/form delete" message is single-sited | [Decision 10](#decision-10--operations-create--update-no-serializer-delete) + Slice 2 `_validate_meta` |
| **Shape-build cache** | a per-flavor module dict whose bound `clear` is registered through `register_subsystem_clear` (the model flavor's `_shape_build_cache`, the form flavor's `_form_shape_build_cache` and the serializer's cache are three instances), read through `utils/inputs.py::get_or_store_shape_build` | The `SerializerInputShape` descriptor identity is serializer-specific; only the dict-plus-clear shape and the lookup are shared | [Decision 7](#decision-7--serializer-field--strawberry-input-mapping-the-serializer-is-the-input-source-of-truth) + Slice 2 finalizer-reset checklist |
| **Converter dispatch skeleton** | `convert_with_mro` and `make_kind_converter` in `utils/converters.py`, with the shared conversion base `FieldConversionBase` and `InputFieldSpec` in [`utils/inputs.py`][utils-inputs]. [`forms/converter.py`][forms-converter] shares the dispatcher. | `convert_serializer_field` validates the selected registry converter's return. The dispatcher raises on a miss in either flavor. | [Decision 7](#decision-7--serializer-field--strawberry-input-mapping-the-serializer-is-the-input-source-of-truth) (converter) + [Decision 4](#decision-4--module-and-test-locations-rest_framework-subpackage-mirroring-forms) (skeleton home) + Slice 1 |
| **Sync write-pipeline skeleton** | `run_write_pipeline_sync(...)` in [`mutations/resolvers.py`][mutations-resolvers] — owning atomicity, the create-vs-update branch, the locate→authorize preamble, **authorization before `decode_step`**, and the `refetch_optimized` → slot-payload tail, with a `tail_step` seam for delete's snapshot payload and a no-primary-type `{ ok: true }` tail for the model-less plain form, so **every** flavor rides it | The serializer supplies only `decode_step(instance) -> decoded \| StepFailure` and `write_step(mutation, instance, decoded) -> saved \| StepFailure` (construct / `is_valid()` / `save()`); it does **not** re-spell the atomic block or the **authorize-before-decode security ordering** (a security invariant, not just a shape) | [Decision 8](#decision-8--resolver-pipeline-instantiate--is_valid--serializererrors--save--optimizer-re-fetch--payload) + Slice 3 resolver checklist |
| **Subsystem-clear registration seam** | `register_subsystem_clear(clear, *, owner, before_bind=False)` in [`registry.py`][registry], feeding **one** canonical registry that **both** the [`finalize_django_types`][types-finalizer] pre-bind reset (`iter_subsystem_clears(before_bind=True)`) and `registry.clear()` iterate | `clear_serializer_input_namespace` is registered as a **zero-argument callable with a stable `owner`**, `before_bind=True`, from the module that owns the ledger (the callable itself, never a string reference); because only an imported owner can register, a DRF-absent build needs no import-guarded clear, and a rename fails loudly at the owner's own import. Invariant: a subsystem with clearable state has by definition been imported + registered | [Decision 6](#decision-6--base-class-strategy-serializermutation-rides-the-djangomutation-base-modelserializer-driven) + Slice 2 finalizer-reset checklist |
| **Build / stash / name seam** | `build_and_stash_input(cls, *, build, materialize, specs_of)` in [`write_mixins.py`][write-mixins], which both form bases ride; the form flavor's per-pass lookup with the **guard-before-lookup** ordering is `forms/sets.py::_cached_build_form_input` | The serializer supplies only its generator, materialize fn, and shape descriptor, and rides `build_and_stash_input` (materialize-then-stash). It does **not** look its key up pre-build as the form flavor does: the serializer's key is the `SerializerInputShape` descriptor, only knowable AFTER the build, so a pre-build lookup would build the shape twice. The descriptor-keyed dedupe is `rest_framework/inputs.py::dedupe_serializer_input_shape`, a lookup-or-store over the shared `get_or_store_shape_build` keyed on the post-build descriptor, while the per-declaration guard-before-dedupe ordering is preserved directly | [Decision 6](#decision-6--base-class-strategy-serializermutation-rides-the-djangomutation-base-modelserializer-driven) / [Decision 7](#decision-7--serializer-field--strawberry-input-mapping-the-serializer-is-the-input-source-of-truth) + Slice 2 `sets.py` checklist |

### Single-siting that prevents drift

- **One field-spec / conversion type.** `utils/inputs.py::InputFieldSpec` is the one
  reverse-map record every write flavor shares (shared core + the optional `source` /
  `related_model` / `key_attname` / `nested_specs` / `annotation_repr` / `required` /
  `description` axes the serializer uses), and `utils/inputs.py::FieldConversionBase` is the shared conversion result
  (`annotation` + `kind` + `required`): `FormFieldConversion` names it and
  `SerializerFieldConversion` extends it. (The set families' `GeneratedInputFieldSpec` is a
  separate filter / order record.) ([Decision 7](#decision-7--serializer-field--strawberry-input-mapping-the-serializer-is-the-input-source-of-truth).)
- **The input-namespace clear is a one-ledger lifecycle.** The per-flavor lifecycle
  (module-path const + `_materialized_names` ledger + `materialize_*_input_class` wrapper
  + `clear_*_input_namespace`) comes from
  `utils/inputs.py::make_input_namespace(module_path, family_label, *, owner=None) -> (ledger, materialize_fn, clear_fn)`.
  **The serializer clear is the one-ledger `_materialized_names.clear()` (the form /
  mutation shape), NOT the heavier `utils/inputs.py::make_set_input_namespace` clear**
  (which also resets factory caches + per-subclass binding state the filter / order
  families have and the mutation / form / serializer flavors do not).
  ([Decision 7](#decision-7--serializer-field--strawberry-input-mapping-the-serializer-is-the-input-source-of-truth) / Slice 2.)
- **One PascalCase token encoder.** The descriptor-derived names for narrowed /
  divergent shapes use the injective single-token encoder
  `utils/inputs.py::pascalize_token`; the canonical `<Serializer>Input` /
  `<Serializer>PartialInput` names need no helper. ([Decision 7](#decision-7--serializer-field--strawberry-input-mapping-the-serializer-is-the-input-source-of-truth).)
- **One error-flattener leaf primitive.** `serializer_errors_to_field_errors`
  walks nested errors iteratively, within a node budget — the flat `036` `utils/errors.py::validation_error_to_field_errors` cannot
  walk DRF's nested tree. Its **base case** — construct a `FieldError(field=<path>,
  messages=[...])` and map DRF's `non_field_errors` bucket to the package's `"__all__"`
  sentinel — is the convention the `036` mapper encodes (`NON_FIELD_ERRORS` →
  `utils/errors.py::NON_FIELD_ERROR_KEY`). Both flatteners share
  `NON_FIELD_ERROR_KEY` (no re-spelling `"__all__"`) and the leaf constructor
  `utils/errors.py::field_error(path, messages, *, codes=None)`, so the sentinel
  convention — and the `codes` and `path` derivation — cannot drift. That module is the
  single home for the whole leaf-error substrate: `field_error`,
  `validation_error_to_field_errors`, `integrity_error_field_errors`,
  `relation_field_error`, `null_field_error`, and `join_error_path`.
  ([Decision 8](#decision-8--resolver-pipeline-instantiate--is_valid--serializererrors--save--optimizer-re-fetch--payload) step 5.)
- **`_validate_meta` reuses the base sub-validators.** It calls
  `write_mixins.py::model_backed_permission_and_lock`, the non-delete ops check, and the
  field-sequence normalize, then returns a `_ValidatedMutationMeta`. All three flavors
  normalize their field sequence through the one
  `utils/inputs.py::normalize_field_name_sequence(..., flavor=…)` entry point. The
  serializer-specific validation is the `serializer_class` is-a-`ModelSerializer`
  (+ resolvable `Meta.model`) check plus the `optional_fields` / `injected_fields` /
  `nested_fields` / schema-field-map /
  writable-`source` work
  [Decision 6](#decision-6--base-class-strategy-serializermutation-rides-the-djangomutation-base-modelserializer-driven)
  enumerates. ([Decision 6](#decision-6--base-class-strategy-serializermutation-rides-the-djangomutation-base-modelserializer-driven) / Slice 2.)
- **Constructor-hook ownership stays narrow.** The `get_serializer_kwargs` default body
  parallels `forms/sets.py::_FormConstructionHooks.get_form_kwargs`, but the serializer hook does not
  participate in required-field guard decisions. The serializer flavor has **only** the
  finer `get_serializer_kwargs` hook — **no** coarse `get_serializer` constructor hook
  (unlike the form flavor's `get_form`): its framework-owned invariants (`partial` and
  the authorized-actor `context["request"]`) are owned by `_serializer_kwargs`
  and cannot be entrusted to a consumer-overridable constructor, so the default body
  sets **neither** `partial` **nor** `context`. Required-field injection is explicit
  through `Meta.injected_fields` + `get_serializer_injected_data`.
  ([Decision 7](#decision-7--serializer-field--strawberry-input-mapping-the-serializer-is-the-input-source-of-truth) / [Decision 8](#decision-8--resolver-pipeline-instantiate--is_valid--serializererrors--save--optimizer-re-fetch--payload).)
- **One `Meta` typo-guard and one normalizer.** Every `_validate_meta` calls
  `utils/inputs.py::reject_unknown_meta_keys(name, meta, allowed)` with its own
  frozenset (the serializer's `_ALLOWED_SERIALIZER_META_KEYS` is
  `MODEL_BACKED_WRITE_META_KEYS` **plus** `serializer_class` / `optional_fields` /
  `injected_fields` / `nested_fields`, and **drops** `model` / `input_class` /
  `partial_input_class`). The serializer calls
  `utils/inputs.py::normalize_field_name_sequence(..., flavor="SerializerMutation")`
  itself for `Meta.optional_fields`, `Meta.injected_fields` and the selectors of a
  `NestedSerializerConfig`, and reaches it through the shared
  `write_mixins.py::normalize_meta_field_selection` for `Meta.fields` and `Meta.exclude`;
  there is exactly one normalizer. ([Decision 6](#decision-6--base-class-strategy-serializermutation-rides-the-djangomutation-base-modelserializer-driven) / Slice 2.)

### Small reuses to pin; deliberately not applicable

Pin as named import obligations (Slice DoD lines): `utils/inputs.py::predicted_input_field_name`
(the bind-time `graphql_name` prediction, Strawberry's default converter — no hand camel-casing);
`utils/inputs.py::normalize_field_name_sequence(flavor="SerializerMutation")`;
`utils/permissions.py::request_from_info(family_label="SerializerMutation")`;
`mutations/inputs.py::{annotate_queryset_relation, model_column_write_annotation,
model_column_write_kind}` (the **backing** model-relation read the converter does via
`source`, not re-derived from DRF's `many` / `source` flags); the
`utils/querysets.py::{related_visibility_queryset, linkable_rows, is_manager,
sync_pipeline_recourse}`
relation-visibility + async-recourse substrate (a re-spell here is a data-leak risk,
not just a DRY nit); and the read-side
[`types/converters.py`][types-converters] (`types/converters.py::convert_scalar`,
`types/converters.py::scalar_for_field`, `types/converters.py::build_enum_from_choices`,
`types/converters.py::choice_enum_name`) keyed on the backing `models.Field` via `source` —
the enum core and the generated-enum name the read side and the serializer converter share
(Decision 7).

**Deliberately NOT applicable** — stated so a future reader does not hunt for a phantom
reuse:

- **`utils/connections.py`** (`derive_connection_window_bounds`,
  `connection_sidecar_inputs_from_kwargs`, …) — read-side pagination windowing. The serializer
  payload's `node` is a single re-fetched object, not a connection.
- **`utils/input_values.py`** (`iter_active_fields`, `SetInputTraversal`, `ActiveField`, …)
  and the active-input permission walk (`invoke_permission_method`, `relation_path_gates`, …
  in [`utils/permissions.py`][utils-permissions]) — the
  FilterSet / OrderSet set-input traversal substrate. The serializer write path has no
  set-input dataclass traversal and no per-field `check_<field>_permission` walk (its
  authorization is the inherited [`DjangoModelPermission`][glossary-djangomodelpermission]
  row gate). `request_from_info` is the **only** member of `utils/permissions.py` the
  serializer flavor consumes.
- **`utils/typing.py::is_async_callable`** — unneeded (async dispatch is owned by
  [`DjangoMutationField`][glossary-djangomutationfield]'s `async_execution()` check, not
  the serializer base).

### Import manifest — the DRY contract per `rest_framework/` module

The DoD-checkable summary, stated at **module** granularity: each `rest_framework/` module
may import at run time from exactly the packages listed for it (an import under `TYPE_CHECKING`
needs no row), and re-implementing anything those
packages own is a finding. Module granularity is deliberate — a per-symbol allow-list goes
stale on every legitimate DRY-driven symbol move *inside* a permitted module, which makes
the manifest a maintenance tax on unrelated cards without catching anything a module list
misses. The per-symbol obligation that genuinely needs a ratchet is the shared substrate
the Slice-1 DRY bullet enumerates, and that one is executable
([`tests/rest_framework/test_dry_import_ratchet.py`][test-dry-ratchet]) rather than prose.

| `rest_framework/` module | May import from | The substrate it must not re-implement |
| --- | --- | --- |
| [`serializer_converter.py`][rf-converter] | `exceptions`, `registry`, `scalars`, `mutations/inputs.py`, `types/converters.py`, `utils/converters.py`, `utils/inputs.py`, `utils/relations.py`, `utils/typing.py`, `utils/introspection.py`, `utils/_narrowing.py`, `utils/_array_field.py`, `.accessors` | the shared fail-loud dispatch skeleton, the shared conversion base + field spec, the four input-kind constants, the read-side scalar / enum core (`convert_scalar`, `scalar_for_field`, `build_enum_from_choices`, `choice_enum_name`), the model-column relation classifiers (`model_column_write_kind`, `model_column_write_annotation`, `annotate_queryset_relation`), the [`Upload`][glossary-upload-scalar] scalar, `predicted_input_field_name`, the `register_subsystem_clear` seam |
| [`inputs.py`][rf-inputs] | `exceptions`, `registry`, `mutations/inputs.py`, `utils/inputs.py`, `utils/relations.py`, `utils/introspection.py`, `utils/_narrowing.py`, `write_mixins.py`, `.accessors`, `.serializer_converter` | the input-namespace one-ledger trio, the shape-build lookup (`get_or_store_shape_build`), `build_strawberry_input_class`, `generated_input_type_name`, `iter_input_field_collisions`, `optional_input_field`, `resolve_effective_fields`, `normalize_field_name_sequence`, `pascalize_token`, `InputFieldSpec`, `predicted_input_field_name`, the `CREATE` / `PARTIAL` kinds, the `register_subsystem_clear` seam |
| [`sets.py`][rf-sets] | `exceptions`, `mutations/inputs.py`, `mutations/operations.py`, `mutations/sets.py`, `utils/inputs.py`, `utils/introspection.py`, `utils/_narrowing.py`, `write_mixins.py`, `.inputs`, `.serializer_converter` | `DjangoMutation`, `_ValidatedMutationMeta`, `model_backed_permission_and_lock`, `reject_unknown_meta_keys`, `MODEL_BACKED_WRITE_META_KEYS`, `NON_DELETE_OPERATION_INPUT_KIND`, `NON_DELETE_WRITE_OPERATIONS` + `require_operation`, `build_and_stash_input`, `normalize_meta_field_selection`, `own_backing_class`, `require_backing_class` / `require_subclass`, `resolve_backed_model_or_raise` (the no-model raise + `require_model_class`) / `resolve_meta_model`, `normalize_field_name_sequence` |
| [`resolvers.py`][rf-resolvers] | `exceptions`, `mutations/resolvers.py`, `utils/errors.py`, `utils/inputs.py`, `utils/introspection.py`, `utils/_narrowing.py`, `utils/permissions.py`, `utils/querysets.py`, `utils/relations.py`, `utils/typing.py`, `utils/write_transaction.py`, `utils/write_values.py`, `write_mixins.py`, `.accessors`, `.hook_context`, `.inputs`, `.serializer_converter`, `.validator_guard` | the shared sync-pipeline skeleton `run_write_pipeline_sync` + `make_resolver_entry`, the shared decode primitives in `utils/write_values.py` — `decode_visible_relation`, `decode_visible_relation_ids`, `decode_provided_fields`, `decode_field_handlers`, `decoded_into` — the shared leaf-error constructors in `utils/errors.py`, the `NON_FIELD_ERROR_KEY` sentinel and `FieldError`, the write-transaction substrate (`require_write_pipeline`, `pipeline_write_phase`, `pin_write_queryset`, `base_locked_queryset`, `pks_match`), `related_visibility_queryset`, `request_from_info` |
| [`__init__.py`][rf-init] | `utils/imports.py` | the shared `require_optional_module` core behind the soft-import guard (Decision 12) |
| [`hook_context.py`][rf-hook-context] | nothing | — (one frozen dataclass, no framework dependency) |
| `accessors.py` | `utils/_narrowing.py` | the narrowing reads (`dict_of`, `read_attr`, `require`) |
| `validator_guard.py` | `utils/errors.py`, `utils/introspection.py`, `utils/_narrowing.py`, `utils/query_bind.py` | the per-query compiler guard `guard_query` and the shared `invalid` message |

**Cross-module (not `rest_framework/`):** the subsystem-clear registration seam touches
[`types/finalizer.py`][types-finalizer]
(the pre-bind reset block) and [`registry.py`][registry] (the `TypeRegistry.clear()`
co-clear block) — `clear_serializer_input_namespace` registers through the
`register_subsystem_clear` seam rather than being hand-added to both lists.

## Implementation plan

| Slice | Files | Tests |
| --- | --- | --- |
| **0 — dependency gate** | [`pyproject.toml`][pyproject] (`djangorestframework>=3.17.0` in `[dependency-groups].dev`, NOT `[project].dependencies`) + `uv.lock` | precondition: the pinned DRF floor imports + runs warning-free across the [`django.yml`][django-workflow] matrix under `-W error` |
| 1 — serializer-field converter + reverse map + the two serializer-derived inputs | [`rest_framework/serializer_converter.py`][rf-converter] (`convert_serializer_field` fail-loud MRO dispatch, the `utils/inputs.py::InputFieldSpec` reverse map, renamed-field `source` resolution + id-like-suffix rule), [`rest_framework/inputs.py`][rf-inputs] (`<Serializer>Input` + `<Serializer>PartialInput` from the `get_serializer_for_schema()` field set, `SerializerInputShape` descriptor identity, `guard_create_required_serializer_fields`, `read_only` / `optional_fields` handling, narrowing fail-loud), [`rest_framework/__init__.py`][rf-init] (DRF soft-import guard), and the shared homes ([DRY obligations](#cross-flavor-reuse-and-dry-obligations)) `utils/converters.py` + [`utils/inputs.py`][utils-inputs] (`InputFieldSpec` / `make_input_namespace` / `get_or_store_shape_build`) | [`tests/rest_framework/test_converter.py`][test-rest-framework] + [`tests/rest_framework/test_inputs.py`][test-rest-framework] — every serializer-field class, id mapping, `Upload`, the reverse-map + `kind` flag, renamed-`source` + id-like-suffix + dotted-`source` raise, custom-field raise, schema-hook (a kwargs-requiring constructor's own error propagating, a `KeyError` from `.fields` rejected, + override), `read_only` dropped, `optional_fields` (+ `"__all__"` reject), descriptor identity (optional_fields / hook-vary → distinct names), create-required guard (explicit-injection subtraction, per-declaration), collision/dedupe, `Meta.fields`/`exclude` fail-loud + empty-set |
| 2 — the base class + `Meta` validation + the bind + the export guard | [`rest_framework/sets.py`][rf-sets] (`SerializerMutation` subclassing `DjangoMutation`, the `_validate_meta` / `_resolve_model` / `build_input` / `input_type_name` / `input_module_path` overrides, the `_resolver_module` / `_resolver_entry` pair, the consumer hooks), [`rest_framework/inputs.py`][rf-inputs] (`clear_serializer_input_namespace()` registered through `register_subsystem_clear`), [`__init__.py`][init] (guarded `SerializerMutation` export via root `__getattr__`), and the shared homes in [`write_mixins.py`][write-mixins] / `mutations/operations.py` / [`utils/inputs.py`][utils-inputs] (`NON_DELETE_WRITE_OPERATIONS` / `build_and_stash_input` / `reject_unknown_meta_keys`) | [`tests/rest_framework/test_sets.py`][test-rest-framework] + `tests/test_write_mixins.py` — `Meta` matrix incl. `delete`-rejected + plain-`Serializer`-rejected + no-model + `permission_classes` kept, bind, retry-idempotence, no-primary error, model-flavor seam defaults; [`tests/rest_framework/test_soft_dependency.py`][test-rest-framework] — the DRF-absent guard |
| 3 — resolver pipeline **+ products live surface** | [`rest_framework/resolvers.py`][rf-resolvers] (visibility-on-every-branch relation decoder, `partial=True` update, value-preserving save, sync/async pipeline over `run_write_pipeline_sync`), [`rest_framework/hook_context.py`][rf-hook-context], [`examples/fakeshop/apps/products/serializers.py`][products-serializers] (`ItemSerializer` + `RenamedRelationItemSerializer`), [`products/schema.py`][products-schema] (serializer mutations), and the shared homes [`mutations/resolvers.py`][mutations-resolvers] (`run_write_pipeline_sync`) + [`utils/querysets.py`][utils-querysets] (`visible_related_object`) | **Primary: [`test_products_api.py`][test-products-api]** (live `/graphql/` — create/update, field + `"__all__"` envelopes, `categoryId` reverse-map write, partial-update + unique-together, hidden update row, write-auth, hidden-relation `FieldError`, authorize-before-decode, multipart `Upload`, request-context, G2 query shape). **Package-internal: [`tests/rest_framework/test_resolvers.py`][test-rest-framework]** (nested-error flattener shapes, direct relation-decoder calls, call-once save, write-time `IntegrityError` + save-time `ValidationError`, `SyncMisuseError`, hermetic kwargs seams) + [`tests/mutations/test_fields.py`][test-mutations] |
| 4 — docs | [`docs/GLOSSARY.md`][glossary], [`docs/README.md`][docs-readme], [`README.md`][readme], [`GOAL.md`][goal], [`TODAY.md`][today], [`docs/TREE.md`][tree] | — |

## Edge cases and constraints

- **DRF not installed.** `import django_strawberry_framework` succeeds (the
  `SerializerMutation` export resolves lazily through the root `__getattr__`, never
  eagerly importing `rest_framework/`); `from django_strawberry_framework import
  SerializerMutation` or any `rest_framework/` import raises `ImportError` with an
  install hint via the shared `rest_framework/` guard
  ([Decision 12](#decision-12--soft-djangorestframework-dependency-and-the-100-coverage-strategy)).
- **An update's new nested row is not checked for required fields.** `partial=True` on
  the root reaches every nested serializer, as in plain DRF, so `notes: [{}]` on an update
  passes and your `update()` receives `{}` for a row it may have to create. Check the
  fields a new row needs there.
- **`context["request"]` is Django's request.** It is not DRF's `Request`, and there is no
  `context["view"]`: a serializer that reads `request.data`, `request.query_params` or
  `context["view"]` must take them another way (`get_serializer_kwargs`).
- **Serializer-only fields (no model column).** A serializer field with no model
  column (a `confirm_password`, a write-only validation field) becomes an input field
  via the converter and is validated by the serializer; `serializer.save()` handles
  what reaches the model. This is why the input derives from the serializer, not the
  model.
- **A choice value the column cannot read back.** DRF accepts a `ChoiceField` over a model
  choice column whose choices differ from the column's (`allow_blank=True` or a declared
  `("", ...)` over a `blank=False` column, or a value the column does not list), and
  `save()` stores what the client sent, but the column's read enum has no member for it, so
  the row could never be read again. The input build refuses the field with a
  [`ConfigurationError`][glossary-configurationerror] naming the values
  ([Decision 7](#decision-7--serializer-field--strawberry-input-mapping-the-serializer-is-the-input-source-of-truth)).
  A choice field over a column without `choices` (read as a scalar) and a serializer-only
  choice field keep every declared value and `BLANK`.
- **A list over a single-value choice column.** DRF accepts a `MultipleChoiceField` or a
  `ListField(child=ChoiceField)` bound (by name or `source`) to a model choice column, and `save()` stores the list it validated
  as one value (`"['a']"` over a text column), which the column's read enum has no member
  for. The input build refuses the field; over an `ArrayField` whose `base_field` declares
  the choices, each element value is checked against the `base_field`'s read enum instead
  ([Decision 7](#decision-7--serializer-field--strawberry-input-mapping-the-serializer-is-the-input-source-of-truth)).
- **Serializer-only RELATION fields.** A write-only `PrimaryKeyRelatedField` (or
  `many=True`) whose `queryset` is **not** a model column — consumed by a custom
  `create()` / `update()` — is both serializer-only and a relation. Its relation **target
  comes from `field.queryset.model`** (driving the id annotation and the decode-time
  visibility check), and the declared serializer field name is preserved in
  `provided_data`. A single `PrimaryKeyRelatedField` over a `GenericForeignKey`, which names
  no target model, takes its target from `field.queryset.model` the same way. A relation
  field with **neither** a resolvable backing column **nor** a concrete `queryset.model` is
  a finalize-time
  [`ConfigurationError`][glossary-configurationerror]
  ([Decision 7](#decision-7--serializer-field--strawberry-input-mapping-the-serializer-is-the-input-source-of-truth)).
- **Relation target with no registered primary `DjangoType`.** A serializer relation
  field whose target model (from the backing FK or `field.queryset.model`) has **no
  registered primary [`DjangoType`][glossary-djangotype]** is a **finalize-time**
  [`ConfigurationError`][glossary-configurationerror] naming the serializer field and the
  target model — **not** a silent runtime fallback to the model's default manager (which
  would write a hidden / unseeable row, breaking the visibility-scoped decode promise). This
  is stricter than the shared `visible_related_object` helper's form fallback; the
  serializer opts in by guarding at finalization
  ([Decision 7](#decision-7--serializer-field--strawberry-input-mapping-the-serializer-is-the-input-source-of-truth)).
- **Renamed serializer fields (`source`).** A field declared as
  `category_pk = PrimaryKeyRelatedField(source="category", …)` or
  `full_name = CharField(source="name")` gets its GraphQL input name from the **declared
  field name** under the id-like-suffix rule (`category_pk` → `categoryPk`,
  `full_name` → `fullName`), its backing-column resolution from **`source`**, and its
  `provided_data` key preserved as the **declared name** (DRF maps it to `source`).
  Omitted and one-segment `source` are supported; a dotted `source` on an
  input or injected field of a serializer with a `Meta.model` is a finalize-time
  [`ConfigurationError`][glossary-configurationerror], and `source="*"` on any field that can
  reach `validated_data` (an input or injected field, or on a create any other
  non-`read_only` field with a default) a class-creation one
  ([Decision 7](#decision-7--serializer-field--strawberry-input-mapping-the-serializer-is-the-input-source-of-truth)).
- **Dynamic / kwargs-requiring serializers (schema-time).** The input shape is
  read at class creation (validation) and again at finalization (the build) via `get_serializer_for_schema()` (default: no-arg
  `serializer_class()`, then **`.fields` materialization** — the guarded step, since DRF
  builds `.fields` lazily and a context-requiring serializer fails at `.fields` access,
  not at construction). A serializer whose schema-time `.fields` cannot be materialized
  no-arg — because its `__init__` raises without kwargs, or its `get_fields()` derives the
  field set from request / tenant state — must override the hook to return a **stable,
  request-independent** field shape; one whose field set genuinely varies per request has
  no single GraphQL input, so it must override the hook too: the default discovery turns only
  a `KeyError` from the `.fields` read into a
  [`ConfigurationError`][glossary-configurationerror], lets any other exception propagate and
  cannot see a variation that raises nothing. The runtime `get_serializer_kwargs(...)`
  hook is a separate seam and does not affect schema shape
  ([Decision 7](#decision-7--serializer-field--strawberry-input-mapping-the-serializer-is-the-input-source-of-truth)).
- **`get_serializer_kwargs` cannot swap the request actor.** A
  `get_serializer_kwargs(...)` override may add or replace NON-RESERVED constructor kwargs
  and merge its own `context` keys — `data`, `instance`, `partial`,
  `context["request"]`, and `context["write_alias"]` are framework-owned — and it
  **cannot change the request actor**: the framework sets
  `context["request"] = request_from_info(info, …)` after merging — the **same** object the
  inherited write-auth seam already authorized — so the serializer's request-aware
  validators see the same user / tenant the permission check saw. An override's
  `context["request"]` is overwritten, so permission and validation cannot disagree about
  the actor. Consumer context belongs under other keys
  ([Decision 8](#decision-8--resolver-pipeline-instantiate--is_valid--serializererrors--save--optimizer-re-fetch--payload)
  step 4).
- **`read_only` / `HiddenField` fields.** Dropped from the input (graphene's
  `fields_for_serializer` `is_input` rule); a `HiddenField(default=CurrentUserDefault())`
  resolves at runtime from the injected `context={"request": …}`, never as client
  input. **`HiddenField` defaults are subtle under `partial=True`** (a hidden default may
  not fire on a partial update the way it does on create), so the **live request-context
  proof is an explicit `validate()` branch, not a `HiddenField`**
  ([Decision 13](#decision-13--live-coverage-products-grows-a-modelserializer-mutation));
  `HiddenField` is exercised for the input-drop rule, the `Meta.injected_fields` refusal and the
  source-collision refusal.
- **Serializer `validate()` / `non_field_errors`.** A cross-field `validate()` error or
  a `UniqueTogetherValidator` error surfaces in `serializer.errors` under DRF's
  `non_field_errors` key (`api_settings.NON_FIELD_ERRORS_KEY`), mapped to the
  `"__all__"` sentinel `036` defines — identical to the form / model flavors.
- **`update` partial preservation via `partial=True`.** A `name`-only update preserves
  the unprovided fields (DRF's `partial=True` validates only provided fields); a hidden
  row is not-found before the serializer runs.
- **File / image serializer fields.** `serializers.FileField` / `ImageField` map to the
  [`Upload`][glossary-upload-scalar] scalar on input, and the value lands in the
  serializer's `data` (DRF reads files from `data`, the contrast with the `038` form
  `files=` split), and is written over a real multipart `/graphql/` request — earned live
  by [`test_products_api.py`][test-products-api]`::test_create_item_via_serializer_multipart_upload_to_attachment`
  against a bare `django.test.Client` multipart post; the ergonomic
  [`TestClient`][glossary-testclient] wrapper is a convenience, not a prerequisite.
- **Relation visibility is not delegated to the serializer's queryset, and it is enforced
  twice.** A `PrimaryKeyRelatedField`'s default queryset is `Model.objects.all()` (not
  request-scoped), so the decode type- and visibility-checks the id through the related
  primary `DjangoType.get_queryset` **before** the serializer sees it; a hidden /
  unseeable target is a field-keyed `FieldError`, identical to the model / form path. The
  decode is not the only gate: before `is_valid()` runs, each runtime relation field's own
  queryset is **composed** with the visibility queryset (author ∩ visibility, pinned to the
  write alias and locked when `Meta.select_for_update` locks), so DRF's own
  re-validation lookup is itself the visibility lookup and can never re-fetch a row the
  decode hid.
- **`many=True` related fields are a `ManyRelatedField` wrapper (DRF realization detail).**
  DRF's `PrimaryKeyRelatedField(many=True)` does **not** subclass `ManyRelatedField`;
  `RelatedField.__new__` / `many_init` returns a `ManyRelatedField` that *wraps* the
  single field as `child_relation`. So the converter's `relation_multi` branch matches
  `serializers.ManyRelatedField` (a type disjoint from `PrimaryKeyRelatedField`), and the
  relation target / id type is read off `field.child_relation`, **not** `field`.
- **A plain `serializers.Serializer` (no model) on `SerializerMutation`.** Rejected at
  class creation with a [`ConfigurationError`][glossary-configurationerror] (the
  `ModelSerializer`-driven contract requires a resolvable model); a model-less plain
  `Serializer` flavor is not supported
  ([Decision 6](#decision-6--base-class-strategy-serializermutation-rides-the-djangomutation-base-modelserializer-driven)).
- **A `Meta.operation = "delete"`.** Rejected at class creation
  ([Decision 10](#decision-10--operations-create--update-no-serializer-delete)).
- **A nested writable serializer field NOT opted in.** A `ModelSerializer` field that is
  itself a serializer (`ListSerializer` / nested `ModelSerializer`) fails loud by default —
  the converter raises [`ConfigurationError`][glossary-configurationerror] naming the field
  and the `Meta.nested_fields` value that opts it in at its own level
  ([Decision 7](#decision-7--serializer-field--strawberry-input-mapping-the-serializer-is-the-input-source-of-truth))
  — UNLESS it is EXPLICITLY opted in via `Meta.nested_fields`, which builds the
  nested input recursively (the serializer owning the nested write via `create()` / `update()`).
- **Write-time `IntegrityError`.** A valid `serializer.save()` that loses a
  concurrent-uniqueness race returns the null-object + `FieldError` envelope via the
  shared `utils/errors.py::integrity_error_field_errors` leaf — never a top-level
  `GraphQLError`. One the database raises over a `blank=True, null=False` column with no
  default (a generated `required=False` field left out, a declared `allow_null=True`
  field sent `null`, and whose own preparation sends that `None` as `NULL`; a column
  whose preparation sends a value for it, as django-extensions' `JSONField` sends
  `"null"`, is never named) is that column's field-keyed `null` error instead, read from the
  backing-model row (the model's own, a proxy's or a multi-table child's) the write
  witness saw attempted on the request's own thread whose save raised the caught
  exception; a `create()` / `update()` that raises without saving a backing-model row,
  one whose failing write is another model's (the concrete base's under a proxy model
  or a multi-table parent's included), raw SQL or
  `QuerySet.update()` (after a refused backing-model save it swallowed or not, or while
  handling one), or a refused save whose `update_fields` leaves the `None` column out,
  stays the `"__all__"` envelope, a fallback refused through a helper the handler calls
  and a delete the collector refuses in the handler (`ProtectedError`,
  `RestrictedError`) included; an exception consumer code raises over the row's own
  refusal (`from` it, or without `from` / `from None` in the handler, or a database error
  from a helper or a class `__exit__`) keeps that column's `null`, and a chain that loops
  back on itself is read up to the first exception it repeats, answering as the
  exceptions read before that repeat answer. A failure the row's
  own `pre_save` / `post_save` receiver raises is never its `null`, whatever order the
  receiver was connected in (a startup `post_save` receiver's `IntegrityError` after the
  save completed is the envelope).
- **Write-time disappearing row.** An update whose located row a concurrent transaction
  deleted after the locate (reachable under `Meta.select_for_update = False` or on a
  backend without `FOR UPDATE`) is re-inserted by DRF's update-else-insert save; the
  write witness's `created=True` of the located row's own table under the
  `authorized_pk` returns the null-object + `conflict` `FieldError` envelope on `id`
  with the transaction rolled back, never a top-level `ConfigurationError`.
- **Validation-time disappearing row.** A located row removed before the decode or
  `serializer.is_valid()` finished (deleted, or cascaded away with a row it references)
  can fail them first: a named relation that vanished with the row is the relation's
  `invalid`, and DRF's `UniqueTogetherValidator` reading the vanished row's relation
  through its descriptor raises `DoesNotExist`. Either is the same `conflict` envelope on
  `id`, never `serializer.errors` or a masked top-level error: on a step failure over a
  located row the shared skeleton
  (`django_strawberry_framework/mutations/resolvers.py::run_write_pipeline_sync`) probes it
  (`django_strawberry_framework/utils/write_transaction.py::located_row_vanished`) and
  answers `conflict` when it is gone; a row still present keeps the step's answer and its
  `DoesNotExist` propagates.
- **Write-time `ValidationError` — DRF and Django shapes take DIFFERENT paths.** A
  `serializer.save()` whose custom `create()` / `update()` raises a validation error returns
  the null-object + `FieldError` envelope, **not** a top-level `GraphQLError` — but the two
  `ValidationError` classes are **routed by exception class**, exactly the split
  [Decision 8](#decision-8--resolver-pipeline-instantiate--is_valid--serializererrors--save--optimizer-re-fetch--payload)
  step 6 pins, **never one branch**: a **DRF**
  `rest_framework.exceptions.ValidationError` (== `serializers.ValidationError`) routes its
  `.detail` (the same nested shape as `serializer.errors`) through the
  `serializer_errors_to_field_errors` flattener; a **Django**
  `django.core.exceptions.ValidationError` (from a model `full_clean()` inside `save()`)
  has **no `.detail`** and routes through the flat `036`
  `utils/errors.py::validation_error_to_field_errors`, which
  reads Django's `error_dict` / `messages` shape (verified — it does **not** read `.detail`;
  pushing a Django error down the `.detail` path would `AttributeError` or lose structure).
  Both terminate in the same envelope, the non-field bucket mapping to `"__all__"` either
  way; an `IntegrityError` stays the `utils/errors.py::integrity_error_field_errors` branch.
  Only the DRF error can name a nested item: a Django error raised about one keys its names
  one level against the backing model (a child `name` lands on the root input over the
  root model's `name`), so `create()` / `update()` fails a nested item by raising the DRF
  error in the nested shape (`shelves.<i>.code`).
- **Two distinct generated serializer inputs colliding on one GraphQL name.** Two
  **different** serializer classes with the same `__name__` both emit
  `<__name__>Input` and **always** raise a finalize-time
  [`ConfigurationError`][glossary-configurationerror] (the reused
  `materialize_generated_input_class` ledger raise); only repeats of the **same**
  `SerializerInputShape` descriptor dedupe.
- **Two serializer fields colliding on one generated input field.** Within **one**
  serializer, two declared fields whose generated input attrs collide — a relation
  `category` that suffixes to `category_id` clashing with a field literally named
  `category_id` (the id-like-suffix rule, Decision 7) — raise a
  [`ConfigurationError`][glossary-configurationerror] **before materialization**, naming both
  offending fields. This is the serializer analog of the form collision guard
  [`utils/inputs.py`][utils-inputs]`::raise_first_input_field_collision`; the serializer reuses
  that guard's shape rather than re-forking it (a silent drop of one field would otherwise
  let `build_strawberry_input_class` collapse the two). Two scalars the executing
  schema's `NameConverter` names alike (`foo_bar` + `fooBar`, both `fooBar` by default)
  are distinct attrs, so the GraphQL-name clash is
  `django_strawberry_framework/schema.py::_refuse_field_name_collisions`'s, per schema:
  refused at `DjangoSchema` build under the default config, two fields under
  `auto_camel_case=False`.
- **Two writable fields sharing one `source`.** A writable serializer `source`
  must be **unique across the whole write surface** — generated input fields,
  `Meta.injected_fields` **and**, on a create, every other non-`read_only` field with a
  default (a `HiddenField` or a narrowed-out defaulted field); the same rule holds at every
  opted-in nested level. Uniqueness is keyed by the model field a `source` writes
  (`Options.get_field`, plus Django's `pk` alias), not by its spelling: a forward
  relation's `attname` (`source="category_id"`) is the relation `category`, and
  `source="pk"` is the primary key field, so `category` beside
  `cat = PrimaryKeyRelatedField(source="category_id")`,
  or a primary key `code` beside `ident = CharField(source="pk")`, is two writers of one
  attribute; a `source` naming no concrete model field (a serializer-only key, a reverse
  accessor, a field of a model-less nested serializer) keys by its spelling. Two distinct
  declared names writing the same model attribute race in DRF last-write-wins, so an
  injected value could silently replace the client's; the package rejects it at class
  creation with a [`ConfigurationError`][glossary-configurationerror] naming the shared
  attribute and the two fields (an owner whose declared `source` differs is shown as
  `'cat' (source 'category_id')`) rather than picking a winner. A field set a serializer
  builds from its request context is outside what schema-time discovery sees, so it must
  keep the same rule itself. A
  `read_only` field sharing a `source` with a writable one is **fine** (read-only fields
  are dropped from the input, Decision 7), so the common DRF read/write-split pattern is
  unaffected.
- **Same serializer, same field names, different shape.** Two create mutations over one
  serializer with the **same** effective field names but **different**
  `Meta.optional_fields` (or a `get_serializer_for_schema()` hook that returns the same
  names with different field classes / `source` / requiredness) produce **different**
  `SerializerInputShape` descriptors → **distinct** deterministic input names, never
  silent reuse of the first declaration's shape
  ([Decision 7](#decision-7--serializer-field--strawberry-input-mapping-the-serializer-is-the-input-source-of-truth)).
- **Create narrowing drops a required serializer field.** `Meta.fields` / `Meta.exclude`
  that omits a writable `field.required`-with-no-default field on a **create** mutation
  is a bind-time [`ConfigurationError`][glossary-configurationerror]
  (`guard_create_required_serializer_fields`, run per declaration) — the schema would
  otherwise finalize but never validate. `read_only` / `HiddenField` are outside the
  writable basis; `Meta.injected_fields` is the only field-level subtraction. A create's
  `NestedSerializerConfig.fields` / `exclude` that omits one from an opted-in nested input
  raises the same way, with no subtraction. Update (`partial=True`) inputs are unaffected.
- **A value the database cannot store.** A valid serializer can hold a datetime or time the
  adapter or the server refuses, a duration past 64 bits of microseconds on SQLite or
  MySQL, and on PostgreSQL a decimal past `numeric`'s format a
  `DecimalField(max_digits=None, decimal_places=None)` passes (any finite spelling over a
  column with no `max_digits`, a zero with a huge exponent over a bounded one); the save
  would raise an error no save mapper owns. The serializer flavor answers the field's
  `invalid` error `"Enter a value the database can represent."` before any write instead,
  with nothing written
  ([Decision 8](#decision-8--resolver-pipeline-instantiate--is_valid--serializererrors--save--optimizer-re-fetch--payload)).
  A unique column's value (`unique=True`, `unique_together`, a `UniqueConstraint`), a
  `validate_<field>` hook's included, is refused before DRF's uniqueness validator binds it
  in a query, where SQLite's `OverflowError` would escape `is_valid()` raw and a swallowed
  PostgreSQL `DataError` would leave the transaction aborted. That bind is held at every
  level, so a nested item's value, a plain nested `Serializer`'s declared `UniqueValidator`'s
  and a root serializer-only field's over another model are refused the same way, at the
  field's nested path, to the bind's own rule (an aware time, which the bind reads as no
  duplicate, passes, as does a decimal SQLite binds but cannot read back), and only where
  DRF's validator reaches its query (a missing field on a create keeps DRF's `required`
  error; an unchanged update and a checked `None` bind nothing). Every other nested value is
  the consumer's `create()` / `update()`'s to write and is not read. On SQLite, which
  stores a decimal as an integer or its nearest double, a decimal stored as an infinity or
  rounded past a bounded column's digits would raise `InvalidOperation` at the optimizer
  re-fetch, and is the same error.
- **No `DjangoType` `Meta` key added.** The serializer flavor adds nothing to
  [`DEFERRED_META_KEYS`][types-base] or `ALLOWED_META_KEYS`, and no settings key.
- **An id matched only through the key column's collation.** Under a case-insensitive
  collation an `update` `id` or a single relation id equal to the stored key only through
  the collation names no row (the not-found `FieldError` on `id`, the relation's
  field-keyed `FieldError`), as a many-relation member is, through the batched
  `identity_key` membership: the answer an id no row holds gets, nothing written.

## Test plan

Test placement obeys the [`examples/fakeshop/test_query/README.md`][test-query-readme]
#"Live-first, both verdicts, and the must-not." / [`docs/TREE.md`][tree] #"Coverage priority." **live-first** mandate,
not just the mirror rule: **any `django_strawberry_framework/` line a real fakeshop
`/graphql/` request can reach is earned in [`test_products_api.py`][test-products-api]
first**, and `tests/rest_framework/` carries the residue a live query cannot
drive, plus direct calls into the relation decoder. The **package-internal boundary** (`tests/rest_framework/`) is narrow and explicit
— it owns exactly:

- **schema / build-time invalid configurations** (the `Meta` matrix, narrowing
  fail-loud, the create-required guard, descriptor-collision raises) — these never reach
  a resolver;
- **converter field-class matrix rows fakeshop does not expose** (every supported DRF
  field → annotation, the custom-field raise, dotted-`source` raise, attname-`source`
  raise);
- **registry / finalizer lifecycle** (binding, retry-idempotence, no-primary error);
- **soft-dependency import simulation** (the DRF-absent guard);
- **pure flattening-helper edge cases** (nested `serializer.errors` shapes no products
  serializer emits);
- **runtime branches impossible to drive through the sync `/graphql/` view**
  (a relation decode called directly with an id GraphQL validation refuses, the call-once save
  spy, `SyncMisuseError`, hermetic constructor seams);
- **direct relation-decoder calls** with hidden and visible raw pks and a wrong-model
  `GlobalID`.

A `tests/rest_framework/test_resolvers.py` case drivable by a real products query
belongs in the live suite — that direction only. **DRF is a
dev-group dependency** so the test env has it
([Decision 12](#decision-12--soft-djangorestframework-dependency-and-the-100-coverage-strategy)).

**"Live" means the one aggregate `/graphql/` schema, not one file.**
[`test_products_api.py`][test-products-api] owns the products serializer lane named below,
but the live tier spans every `examples/fakeshop/test_query/` module, and the fixtures the
[improvement items](#improvements-over-graphene-djangos-drf-integration) need — a non-Relay
`Shelf`, a raw-pk M2M, a nested `Branch` → `shelves` write, a schema-hook serializer — live
in the library app, so those rows and both golden-SDL snapshots (the products one included,
since it introspects the same aggregate schema) sit in `test_query/test_library_api.py`. Same tier,
same transport, different app.

- **Live, over `/graphql/`** (Slice 3, [`test_products_api.py`][test-products-api],
  seeded via `seed_data` / `create_users`) — **the primary harness for every reachable
  resolver branch**: `createItemViaSerializer` / `updateItemViaSerializer` happy paths;
  the `serializer.errors` envelope — a `validate_<field>` error is keyed to the **GraphQL
  input name** (not the serializer field name), the `UniqueTogetherValidator` /
  `validate()` error keyed to `"__all__"`; **a renamed-field error path** — a
  `validate_<field>` error on a `source`-renamed field (or the relation field) is returned
  as `FieldError(field="<graphQLInputName>")` (e.g. `categoryId`, not `category`), locking
  the reverse-map error keying against decode errors and plain-`name` errors; **`categoryId`
  validates and writes through the serializer's `category`
  `PrimaryKeyRelatedField`** (proving the reverse map); **partial-update preservation** —
  a `name`-only `updateItemViaSerializer` preserves `description` and `category`, and the
  unique constraint fires when only `name` changes to a value already taken under the
  unchanged `category` (the `partial=True` contract — but note this fire depends on DRF's
  `UniqueTogetherValidator.filter_queryset` **backfilling the unchanged `category` from
  `serializer.instance`** during a partial update, a **DRF behavior, not a package one**,
  so the assertion is tied to the DRF floor verified in
  [Decision 12](#decision-12--soft-djangorestframework-dependency-and-the-100-coverage-strategy)); a non-colliding partial update;
  write authorization (anonymous denied, a caller missing the model perm denied, a
  permitted caller succeeds); the visibility-scoped `update` (a caller who cannot see a
  private `Item` gets not-found); **relation visibility** — a permitted writer submitting
  a **hidden** `Category` `GlobalID` as `categoryId` gets a field-keyed `FieldError`;
  **authorize-before-decode** — an *un*permitted writer submitting that same hidden
  `categoryId` is denied with a top-level error (the auth failure, not the relation
  `FieldError` — relation visibility is never probed before authorization); **the
  multipart `Upload` write** — a real multipart `/graphql/` request uploads a file to
  [`Item.attachment`][products-models] through the serializer's `Upload` field (the
  [`test_uploads_api.py`][test-uploads-api] transport precedent), proving the
  `Upload`-into-`data` routing; **the request-context path** — a `validate()` that reads
  `self.context["request"].user` observably fires (proving the injected
  `context={"request": …}` reaches the serializer); and **the G2 optimizer re-fetch query
  shape** — asserting the payload re-fetch keeps the relation at a bounded absolute query
  count (`CaptureQueriesContext`). The plan-object half of G2 — `select_related` /
  `prefetch_related` retained and no `.only(...)` introduced by the stashed optimizer plan —
  is package-internal below, because no `/graphql/` response carries the stash. An
  `updateItemViaSerializer` whose located row is deleted after authorization
  (`test_products_api.py::test_update_of_an_item_deleted_after_authorization_is_conflict_over_http`)
  returns the `conflict` envelope after the witnessed re-INSERT, rolled back, as does the
  multi-table `updateLendingDeskViaSerializer` deleted whole or only from the desk's own
  table
  ([`test_library_inheritance_api.py`][test-library-inheritance-api]`::test_lending_desk_update_of_a_row_deleted_after_authorization_is_conflict_over_http`).
  A custom `create()` / `update()` saving a proxy or multi-table child row of the
  serializer's model answers its payload, a child saved over a stored parent row on create
  included, and an INSERT through the concrete base under a proxy model is no re-INSERT
  ([`test_library_inheritance_api.py`][test-library-inheritance-api]`::test_a_serializer_create_saving_a_row_of_its_models_family_answers_the_inserted_row`,
  `test_library_inheritance_api.py::test_a_serializer_update_saving_a_row_of_its_models_family_answers_the_updated_row`,
  `test_library_inheritance_api.py::test_a_create_promoting_a_stored_venue_to_a_child_is_its_insert`,
  `test_library_inheritance_api.py::test_an_update_restoring_its_row_through_a_class_outside_the_family_answers_the_payload`);
  such a row's refused save names its `None` column, a parent-table or a child-table one,
  and a refused save of the concrete base, a multi-table parent or an unrelated model is
  the `"__all__"` envelope
  ([`test_save_time_refused_row_api.py`][test-save-time-refused-row-api]`::test_a_serializer_names_the_null_of_a_refused_row_of_its_models_family`).
  An `updateItemViaSerializer` whose category delete cascaded to the row after
  authorization
  (`test_products_api.py::test_item_update_whose_category_delete_cascaded_to_the_row_is_conflict_over_http`:
  the omitted category and another named category through DRF's `UniqueTogetherValidator`
  `DoesNotExist`, the named one through the relation's `invalid`) and an
  `updatePrintingViaSerializer` naming the edition that vanished with the row
  (`test_library_api.py::test_update_whose_row_vanished_before_validation_failed_is_conflict_over_http`)
  return `conflict`, the located-row probe the last read, rolled back. A
  `createItemHoldViaSerializer` leaving `itemId` out or sending it `null`
  (`test_products_api.py::test_create_item_hold_null_item_is_a_field_error`, the omission
  also over `/graphql-async/`) answers the `itemId` `null` error the model and `ModelForm`
  flavors answer, with no row written; a `create()` / `update()` that swallows the row's
  refused save, or fails another write (directly, through a helper, or a delete the
  collector refuses), answers the envelope, one that raises over the row's refusal (`from`
  it, without `from` or `from
  None` in the handler, a helper or a class `__exit__`) keeps its `null`, a chain that loops
  back on itself is read once (the row's refusal raised `from` itself its `null`, a
  re-raised translation whose context points back at its wrapper the envelope), a second
  hold refused inside the write is named by its own `itemId`, and a receiver of the row
  failing (a startup `post_save` one after the save completed, or a `pre_save` one the
  `create()` / `update()` connects) is never its `null`
  (`test_save_time_refused_row_api.py::test_startup_post_save_failure_reads_only_the_attempt_that_failed`,
  `test_save_time_refused_row_api.py::test_a_startup_post_save_receiver_failure_answers_as_raised`,
  `test_save_time_refused_row_api.py::test_a_startup_post_save_receiver_validation_or_integrity_failure_is_its_envelope`,
  `test_save_time_refused_row_api.py::test_a_pre_save_receiver_connected_during_the_write_failing_is_the_envelope`,
  `test_save_time_refused_row_api.py::test_a_cyclic_exception_chain_is_read_once`)
  ([`test_save_time_refused_row_api.py`][test-save-time-refused-row-api]).
- **Live, the values a save or a uniqueness validator binds** (module-local mounts over
  test-made tables, and `UniqueScalarSpecimen` over `/graphql/`):
  - `examples/fakeshop/test_query/test_serializer_validator_bind_api.py::test_a_span_column_sqlite_cannot_bind_is_its_field_error_under_every_rule`
    — a duration past 64 bits of microseconds under no uniqueness rule, `unique=True`,
    `unique_together` and a conditional `UniqueConstraint` is the field's `invalid` error
    before DRF's uniqueness validator binds it, on create and update, and
    `examples/fakeshop/test_query/test_serializer_validator_bind_api.py::test_a_span_column_the_backend_binds_is_written_under_every_rule`
    writes one the backend binds;
    `examples/fakeshop/test_query/test_serializer_validator_bind_api.py::test_a_hooks_instant_whose_default_zone_date_overflows_is_the_date_fields_error`
    refuses an aware datetime a `validate_<field>` hook leaves for a `DateField` whose
    default-zone date leaves years 1..9999;
    `examples/fakeshop/test_query/test_serializer_validator_bind_api.py::test_a_hooks_date_or_naive_datetime_whose_instant_overflows_is_the_datetime_fields_error`
    refuses a date or naive datetime a hook leaves for a `DateTimeField` whose default-zone
    instant leaves them, and
    `examples/fakeshop/test_query/test_serializer_validator_bind_api.py::test_a_hooks_date_or_naive_datetime_is_stored_as_its_default_zone_instant`
    writes one the backend stores;
    `examples/fakeshop/test_query/test_serializer_validator_bind_api.py::test_an_aware_time_validate_sets_after_the_unique_check_is_refused`
    refuses an aware time `validate()` sets after every validator ran, and
    `examples/fakeshop/test_query/test_serializer_validator_bind_api.py::test_a_to_internal_value_answering_no_mapping_meets_drfs_own_refusal`
    passes a `to_internal_value` override's non-mapping value through untouched. Over
    `UniqueScalarSpecimen`, a `validate_opened_at` instant past year 9999 in UTC under
    `unique_together`, an aware unique time and an `amount` SQLite would store past its
    digits
    (`examples/fakeshop/test_query/test_scalars_mutation_api.py::test_value_a_uniqueness_check_would_bind_is_the_field_error`),
    and on PostgreSQL a digitless `amount` past `numeric`'s server-version boundary, with a
    field hook that changes a fitting input before an explicit `UniqueTogetherValidator`
    queries it
    (`examples/fakeshop/test_query/test_scalars_mutation_api.py::test_serializer_decimal_postgresql_numeric_endpoint_with_a_digitless_field`,
    `examples/fakeshop/test_query/test_scalars_mutation_api.py::test_serializer_decimal_field_hook_operand_is_checked_at_uniqueness_query`).
  - `examples/fakeshop/test_query/test_serializer_validator_bind_api.py::test_a_nested_span_sqlite_cannot_bind_is_the_items_error_under_every_rule`
    — a duration past 64 bits of microseconds in a single, `many=True` and two-deep nested
    item under `unique=True`, `unique_together` and a conditional `UniqueConstraint` is
    the item field's `invalid` error at its dotted path before the bind, on create and
    partial update, and so is one in a conditional constraint's `condition` (a
    `condition_fields` entry) or under `unique_for_date`;
    `examples/fakeshop/test_query/test_serializer_validator_bind_api.py::test_a_nested_span_the_backend_binds_is_written_under_every_rule`
    passes one the backend binds to the consumer's `create()` / `update()`, and
    `examples/fakeshop/test_query/test_serializer_validator_bind_api.py::test_a_nested_span_no_validator_binds_is_the_consumers_to_write`
    leaves a nested duration no validator binds to the consumer's `create()`;
    `examples/fakeshop/test_query/test_serializer_validator_bind_api.py::test_a_declared_unique_validator_over_another_model_holds_what_it_binds`
    holds a declared `UniqueValidator` over another model on a root serializer-only field
    and a plain nested `Serializer`;
    `examples/fakeshop/test_query/test_serializer_validator_bind_api.py::test_eager_date_prep_fails_even_when_null_skips_later_exists`
    writes a duration beside a `null` partner unheld,
    `examples/fakeshop/test_query/test_serializer_validator_bind_api.py::test_nulls_distinct_false_binds_the_nullable_constraint_only_when_supported`
    refuses it under `nulls_distinct=False` where the backend binds a duration as a 64-bit
    integer, and
    `examples/fakeshop/test_query/test_serializer_validator_bind_api.py::test_a_nested_span_sent_without_its_together_partner_keeps_drfs_required_error`
    keeps DRF's `required` error for an omitted partner;
    `examples/fakeshop/test_query/test_serializer_validator_bind_api.py::test_a_together_validator_never_reads_a_read_only_default_twice`
    evaluates a read-only default once;
    `examples/fakeshop/test_query/test_serializer_validator_bind_api.py::test_an_update_drf_checks_holds_a_duration_sqlite_cannot_bind_as_its_field_error`
    follows the installed DRF's changed-field decision, asked by the same write with a
    fitting duration: an update whose constraint fields are unchanged is held only where
    that DRF queries for a changed condition-only field;
    `examples/fakeshop/test_query/test_serializer_validator_bind_api.py::test_a_nested_span_sent_without_its_unique_for_date_day_keeps_drfs_required_error`
    keeps DRF's `required` error for a missing `date_field`;
    `django_strawberry_framework/utils/query_bind.py::guard_query` holds only
    parameters that survive the validator's actual ORM compilation. A nested
    `UniqueScalarSpecimen`
    item's `validate_opened_at` instant past year 9999 in UTC
    (`examples/fakeshop/test_query/test_scalars_mutation_api.py::test_nested_value_a_uniqueness_validator_cannot_bind_is_the_item_field_error`).
    `examples/fakeshop/test_query/test_serializer_validator_bind_api.py` covers
    read-only defaults as bound operands versus validation-only non-writes,
    annotation and iterable lookups, signed integer versus positive storage bounds,
    PostgreSQL scalar/array binding and recoverable list dumping, single/deep nested
    validator paths, a late empty predicate, prior validator mutation, instance fallback,
    eager date preparation, a date-family validator's datetime year bound, a validator
    queryset's own overflowing or unbindable constant at field and serializer level, one
    on the checked column held before validation versus one a `filter` override builds,
    DRF validator decisions, and Django Q.check
    variants through live HTTP. Its sharded sibling
    `examples/fakeshop/test_query/test_serializer_validator_bind_sharded_api.py`
    proves conditional create, update and nested validation use the pinned alias.
    A serializer declaring `DecimalField(max_digits=None, decimal_places=None)` answers a
    decimal past `numeric`'s format over a column with no `max_digits`, non-null and
    nullable, on PostgreSQL
    (`examples/fakeshop/test_query/test_decimal_writes_api.py::test_digitless_decimal_past_postgresql_numeric_is_the_field_error`),
    and one a bounded column cannot hold, on either database
    (`examples/fakeshop/test_query/test_decimal_writes_api.py::test_bounded_decimal_a_digitless_field_passes_is_the_field_error`),
    with the field's `invalid` error and nothing written, on create and update; a decimal
    the database holds is written
    (`examples/fakeshop/test_query/test_decimal_writes_api.py::test_digitless_decimal_the_database_holds_is_written`),
    and so is one the column's `to_python` makes storable
    (`examples/fakeshop/test_query/test_decimal_writes_api.py::test_write_stores_the_decimal_the_columns_to_python_gives`).
- **Package-internal** ([`tests/rest_framework/`][test-rest-framework]):
  - `tests/utils/test_query_bind.py` holds the PostgreSQL integer rules on a
    stand-in alias: a server-bound typed integer to its wrapper's signed width, an
    integer array's explicit cast to its element's signed cast type, and a list parameter
    to the array type psycopg's dumper selects.
  - `test_converter.py` — each supported serializer-field class → annotation +
    required-ness; `PrimaryKeyRelatedField` / `ManyRelatedField` id mapping
    (Relay-`GlobalID` vs raw pk); `FileField` → [`Upload`][glossary-upload-scalar]; the
    `utils/inputs.py::InputFieldSpec` reverse map; **renamed fields**
    — a `source="category"` FK and a `source="name"` scalar derive the GraphQL name from
    the declared field name, resolve the backing column via `source`, and preserve the
    declared name in the reverse map; a **dotted `source`** / `source="*"` on a
    field of a serializer with a `Meta.model`, a relation bound to its `attname` or to the `pk`
    alias of a relation key, and a field whose kind disagrees with the column it writes (a
    relation over a scalar or file column, the scalar key's `pk` alias included, a file
    field over a scalar column or a `pk` alias, any other field over a file column), raise
    [`ConfigurationError`][glossary-configurationerror]; **the fail-loud dispatch — a
    known field maps, but a custom `class CustomField(serializers.Field)` raises
    [`ConfigurationError`][glossary-configurationerror]** (the catch-all-shadowing
    regression test); a `ListField` with a **scalar** child maps to `list[<scalar>]` but a
    `ListField` whose child is a relation / nested serializer raises (a nested child naming
    the field and its `many=True` `Meta.nested_fields` remedy, which `test_sets.py` builds;
    inside a list of lists naming the outermost field and no remedy; inside an opted-in
    nested serializer, both refusals spell the opt-in under the enclosing
    `NestedSerializerConfig`. `test_sets.py` builds the nested list remedy with the
    corresponding write method);
    a nested serializer
    field raises; a **serializer-only relation** and a `PrimaryKeyRelatedField` over a
    `GenericForeignKey` resolve their target from `field.queryset.model`, while a relation
    with no backing column **and** no concrete `queryset.model` raises
    [`ConfigurationError`][glossary-configurationerror]; a
    relation whose **target model has no registered primary `DjangoType`** raises a
    finalize-time [`ConfigurationError`][glossary-configurationerror] naming the field and
    target model rather than falling back to the default manager.
  - `test_inputs.py` (the choice-column cases below are in `test_converter.py`, except the
    `get_fields()` hook one here and those at `finalize_django_types()` in `test_sets.py`) —
    the two generated inputs (`<Serializer>Input` with
    `field.required` requiredness for create; `<Serializer>PartialInput` all-optional);
    fields from the **schema-time field set**, `read_only` / `HiddenField` dropped,
    `Meta.fields` / `Meta.exclude` narrowing, `Meta.optional_fields` force-optional, a
    serializer-only (non-model) field included; **the schema-time hook** — under
    default no-arg discovery a kwargs-requiring serializer raises its own error unchanged and
    one whose `get_fields()` reads `self.context` (failing at **`.fields` access**, not
    construction) is a [`ConfigurationError`][glossary-configurationerror], and a
    `get_serializer_for_schema()`
    override supplying a stable field map generates the input; **`Meta.optional_fields = "__all__"` (bare string) rejected**; **the
    `SerializerInputShape` descriptor identity** — two create mutations over the same
    serializer + effective fields but different `Meta.optional_fields` get **distinct**
    deterministic names (not silent reuse), two schema hooks returning same-named fields
    with different annotations / `source` / relation kind diverge or raise on a name
    collision, identical descriptors dedupe; **the create-required narrowing guard** —
    excluding a required scalar / serializer-only / relation field raises
    [`ConfigurationError`][glossary-configurationerror], `read_only` / `HiddenField`
    exclusions do not, and the guard
    fires **per declaration** (injecting-first does not suppress a later non-injecting
    mutation on the same shape), and on a create's opted-in nested input (a
    `NestedSerializerConfig` narrowing that drops a required child field raises; keeping it,
    or an update, binds); the distinct-shapes-collide
    [`ConfigurationError`][glossary-configurationerror]; an empty effective field set →
    `ConfigurationError`; **nullability and defaults** — `allow_null=True` yields a
    **nullable** annotation while `required=True, allow_null=True` still leaves the key
    **omittable-as-missing** (omission reaches DRF as missing so `is_valid()` raises the
    required error; explicit `null` is accepted; the converter does not force a non-null
    field), `required=False, default=…` is **omittable** and lets DRF apply the default (no
    fabricated GraphQL default), and `allow_blank=True` leaves a `CharField` input
    `String!` (a serializer validation rule, not a GraphQL nullability axis) while a
    `ChoiceField` / `MultipleChoiceField` / `ListField` choice child enum gains the `BLANK`
    member that writes `""` (`createShelfViaMetadataSerializer` `priority: BLANK`, and
    `[BLANK]` on `labels` / `flags` writing `[""]`), while a choice field admitting a
    value its choice column's read enum has no member for (`""` from `allow_blank` or a
    declared `("", ...)` choice, or an unknown declared value, over `Book.circulation_status`;
    `""` over a `blank=True` integer column) raises
    [`ConfigurationError`][glossary-configurationerror] with its full message and remedy
    pinned, declared (`ChoiceField`, `source`-mapped, a `MultipleChoiceField` or a `ListField`
    choice child over an `ArrayField` whose `base_field` declares the choices), auto-generated
    via `Meta.extra_kwargs`, flipped by a `get_fields()` hook, and at
    `finalize_django_types()`; over the `blank=True` `Shelf.condition` it is accepted with
    `BLANK` on both the input and the read enum, and a declared `"1"` over an integer column
    is accepted (it reads back as `1`); a `MultipleChoiceField` or a `ListField` choice child
    over a single-value choice column (declared, `source`-mapped, or every choice field a
    `ModelSerializer` generates under `serializer_choice_field = MultipleChoiceField`) raises with its full message, while
    over an `ArrayField` whose `base_field` carries the column's choices, a `JSONField` and a
    non-choice text column it is accepted; **two declared serializer
    fields colliding on one generated input attr** (`category` relation → `category_id`
    clashing with a literal `category_id`) raise
    [`ConfigurationError`][glossary-configurationerror] **before materialization** (the
    serializer analog of [`utils/inputs.py`][utils-inputs]`::raise_first_input_field_collision`),
    `foo_bar` + `fooBar` is refused at `DjangoSchema` build where the converter names them
    alike,
    two **writable** serializer fields whose sources resolve to **one** model attribute
    (the same spelling, or a `pk` alias of it; a relation's `attname` alias is refused
    first, as a relation bound to its `attname`)
    raise [`ConfigurationError`][glossary-configurationerror] (no double-write of one model
    attr) while a `read_only` field sharing a `source` with a writable one is
    **accepted** (read-only is dropped from the input).
  - `test_sets.py` — the `Meta` validation matrix (missing `serializer_class`; a
    non-`Serializer`; a plain `Serializer` (no model) rejected; a `ModelSerializer`
    with no `Meta.model`; `operation = "delete"` rejected
    (`tests/test_write_mixins.py::test_every_flavor_applies_the_shared_meta_rules`); `serializer_class` a known
    key; `permission_classes` a known key (inherited write-auth seam); `fields` +
    `exclude` both set; unknown key); registration; phase-2.5 binding via
    `bind_mutations()`; **retry-idempotence** — serializer input materialization
    succeeds, a **later type fails finalization**, the missing type is registered, and a
    second `finalize_django_types()` succeeds with no stale serializer-input attributes
    (proving `clear_serializer_input_namespace()` runs in the pre-bind reset block, not
    a per-pass clear); the no-registered-primary-type error
    (`tests/test_write_mixins.py::test_every_flavor_without_a_registered_primary_type_fails_finalize`); a lone relation bound to its
    `attname` failing the bind for create, update, a `Meta.injected_fields` entry and an
    opted-in nested child alike, and a lone key relation bound to the `pk` alias failing it
    for create, a `Meta.injected_fields` entry and an opted-in nested child; the model-flavor
    seam defaults unchanged.
  - `test_resolvers.py` — **genuinely-unreachable internals, plus direct relation-decoder calls** (the create/update
    happy paths, `validate_<field>` / flat `validate()` → `"__all__"` envelopes,
    `categoryId` reverse-map, partial-update, visibility-scoped update, write-auth,
    authorize-before-decode, `Upload`, request-context, and G2 query shape are **owned by
    the live suite above** and are **not** repeated here): **the nested-error
    flattener** — a `ListField` **indexed child error** maps to a
    dotted-path `FieldError` (`tags.2`), a nested dict-shaped error maps to its joined
    path, and a nested non-field error normalizes to `<path>.__all__` (no structure
    stringified, no leaf dropped) — shapes no products serializer emits; **the relation
    decode called directly** — an uncoercible raw pk, alone or in a list, is the field-keyed
    `FieldError` (synthetic fixtures; GraphQL validation refuses that value over HTTP, while
    the raw-pk and many-relation decode over visible and hidden rows is live in
    `examples/fakeshop/test_query/test_library_api.py`);
    **save-time validation — DRF and Django are SEPARATE branches:** a serializer
    whose custom `create()` / `update()` raises a **DRF**
    `serializers.ValidationError` from `save()` routes its `.detail` through the
    `serializer_errors_to_field_errors` flattener; a serializer (or model
    `full_clean()`) raising a **Django** `django.core.exceptions.ValidationError` from
    `save()` routes through the **flat `036` `validation_error_to_field_errors`** (its
    `error_dict` / `messages` shape — **not** `.detail`). Both land in the envelope, never a
    top-level error; two distinct synthetic serializers (products' flat `ItemSerializer`
    has no custom `save()`), asserting a Django error never hits the `.detail` path and a
    DRF error never hits the flat mapper; **write-time `IntegrityError`** → `FieldError`
    envelope (a monkeypatched `save()` race, not deterministically drivable over HTTP) stays
    the third branch, and one over a `blank=True, null=False` column the refused row holds
    `None` on is that column's `null` error (an omitted integer and integer-choice column, a declared `allow_null`
    field's `null` on create and update, a cleared foreign key a custom `update()` saves
    under `update_fields` by field name or `attname`; a model `save()` filling the value in
    writes, and a `create()` raising before any row save, another thread's attempted row
    (all live:
    `test_serializer_runtime_api.py::test_a_create_leaving_a_not_null_column_empty_is_its_null_error`,
    `test_serializer_runtime_api.py::test_a_null_foreign_key_the_refused_save_names_either_way_is_its_null_error`,
    `test_serializer_runtime_api.py::test_a_not_null_column_the_models_save_fills_is_written`,
    `test_serializer_runtime_api.py::test_an_integrity_error_with_no_row_of_this_write_saved_is_the_envelope`),
    a refused save of a class outside the model's family (live:
    [`test_save_time_refused_row_api.py`][test-save-time-refused-row-api]),
    or a `None` column outside the refused save's `update_fields` (live:
    `test_serializer_runtime_api.py::test_a_null_column_outside_the_refused_saves_update_fields_is_never_named`)
    stays the `"__all__"` envelope, and a column whose preparation fills its `None` (a
    `get_db_prep_save` filler, django-extensions' `JSONField`'s `"null"`) is never named when
    another column refuses the row: the answer is the refusing column's own `null` error
    where the row holds its `None`, else the `"__all__"` envelope, live
    (`test_save_time_written_value_api.py::test_another_columns_refusal_never_names_the_filled_column`,
    `test_save_time_written_value_api.py::test_a_json_column_sending_null_text_is_never_named`); the row read is the one whose save raised, found by the call that sent its
    `pre_save` under a receiver-wrapping integration too:
    `tests/utils/test_write_values.py::test_a_refused_save_is_found_under_a_receiver_wrapping_integration`);
    **the value-preserving save** — `serializer.save()` is called **exactly once** (a
    save spy) and the re-fetch uses the returned object (not a second save, not a stale
    `serializer.instance`); **`get_serializer_kwargs` precedence** — an override that
    **adds a kwarg while preserving the request context** constructs correctly; the framework
    sets `partial=True` on `update` and never on `create`; an override `context` dict is
    **merged** (its non-`request` keys win, the framework-owned `request` is always set from
    `request_from_info(...)`, over any `request` the override supplied); plus the
    bare-`HttpRequest` `info.context` fallback of `request_from_info`; **the recorded
    GlobalID strategy is consumed, not the live setting (config assessment)** — monkeypatch
    `types/relay.py::install_globalid_typename_resolver` to fail **after** finalization and assert a
    serializer relation mutation still resolves through the recorded
    `effective_globalid_strategy`; the
    [`SyncMisuseError`][glossary-syncmisuseerror] async-`get_queryset`-from-sync path (the
    async pipeline is live:
    `examples/fakeshop/test_query/test_products_api.py::test_create_item_via_serializer_over_graphql_async`).
  - **The DRF-absent import guard** ([`tests/rest_framework/test_soft_dependency.py`][test-rest-framework]):
    with DRF's import simulated-absent through the
    [`tests/_soft_dependency.py`][test-soft-dependency]`::simulated_absence`
    `sys.modules[…] = None` sentinel (**never** a `builtins.__import__` patch — the guards
    use `importlib.import_module`, which such a patch does not intercept, so the block
    would silently pass), **module caches for both `rest_framework*` and
    `django_strawberry_framework.rest_framework*` evicted first, and the root
    `django_strawberry_framework.SerializerMutation` attribute deleted**, so neither a
    stale submodule import nor a bound root symbol can mask the path: all three raising
    entry points — the root `__getattr__("SerializerMutation")`, an `…rest_framework`
    import, and an `…rest_framework.sets` import — raise `ImportError` with the install
    hint, while `import django_strawberry_framework` still succeeds. **Star-import stays
    DRF-free:** `from django_strawberry_framework import *` under simulated DRF-absence
    **succeeds and binds no `SerializerMutation`** (the name is not in `__all__`, so the
    star import never resolves it through `__getattr__` and never trips the guard) — the
    regression test for the soft-dep promise. A **non-memoization** assertion (a successful
    `SerializerMutation` access does not bind the name into the root module globals)
    ([Decision 12](#decision-12--soft-djangorestframework-dependency-and-the-100-coverage-strategy)).
  - [`tests/mutations/test_fields.py`][test-mutations] — the
    [`DjangoMutationField`][glossary-djangomutationfield] target check + dispatch +
    `data:` ref accept a `SerializerMutation`.
  - [`tests/rest_framework/test_dry_import_ratchet.py`][test-dry-ratchet] — the
    shared-substrate identity ratchet (Slice 1 DRY bullet).
- **Exact-value ids (live).**
  `examples/fakeshop/test_query/test_write_id_exact_value_api.py::test_a_collation_only_id_names_no_row_at_a_write_site`
  — the `serializerUpdate*` `id` and the single relation ids (pk, `relay.NodeID` column,
  raw key) equal to a SQLite `NOCASE` key only through the collation answer as an absent
  id does, sync and async;
  `examples/fakeshop/test_query/test_write_id_exact_value_api.py::test_a_collation_only_relation_id_stays_refused_by_the_set_decode`
  pins the many-relation members.
- **Cross-cutting.** The full suite is green at the 100% coverage gate
  (`fail_under = 100`); the `036` / `038` mutation surfaces and the read side keep their
  contracts over the shared homes the
  [Cross-flavor reuse and DRY obligations](#cross-flavor-reuse-and-dry-obligations)
  section lists.

## Doc updates

- **Soft-dep wiring** ([`pyproject.toml`][pyproject] + `uv.lock`): `djangorestframework`
  in `[dependency-groups].dev` (NOT `[project].dependencies`) at the **verified** floor
  matching the guard's install hint
  ([Decision 12](#decision-12--soft-djangorestframework-dependency-and-the-100-coverage-strategy)).
- **GLOSSARY** ([`docs/GLOSSARY.md`][glossary]):
  [`SerializerMutation`][glossary-serializermutation] carries the shipped contract (the
  `Meta.serializer_class` surface, the serializer-derived input, the `serializer.errors`
  → [`FieldError`][glossary-fielderror-envelope] mapping, the soft DRF dependency, the
  `036` reuse, the frozen hook surface), with `Meta.operation` over graphene's
  `model_operations` and the `id:`-decode locate over `lookup_field` (both deliberate
  non-adoptions), in Public exports, the Index and the Mutations browse-by-category row.
- **Package docs**: [`docs/TREE.md`][tree] carries the `rest_framework/` /
  [`tests/rest_framework/`][test-rest-framework] summary lines; [`TODAY.md`][today] notes
  the serializer mutation; [`docs/README.md`][docs-readme] / [`README.md`][readme] list
  the flavor; [`GOAL.md`][goal] crit-6's example is the `SerializerMutation` declaration
  with `operation = "create"`.

## Risks and open questions

Every question the serializer flavor raised is answered by a Decision above, and the DRF
version floor is recorded in
[Decision 12](#decision-12--soft-djangorestframework-dependency-and-the-100-coverage-strategy).
The deliberation, including the graphene-key non-adoptions, is in the rationale
companion under [Risks and open questions][rationale-risks].

## Out of scope (explicitly tracked elsewhere)

- **Auth mutations** ([Auth mutations][glossary-auth-mutations]) — the sibling flavor
  ([`spec-040`][spec-040]) on the same envelope.
- **A model-less plain `Serializer` flavor** — not supported
  ([Risks and open questions][rationale-risks]; the [`DjangoFormMutation`][glossary-djangoformmutation]
  model-less sibling is the shape one would take).
- **Serializer-derived output types** — the uniform `node` / `result` slot takes their
  place ([Decision 7](#decision-7--serializer-field--strawberry-input-mapping-the-serializer-is-the-input-source-of-truth)).
  Nested writable serializers are the explicit opt-in `Meta.nested_fields`.
- **Serializer `delete`** — not shipped; the model-driven
  [`DjangoMutation`][glossary-djangomutation] (`Meta.operation = "delete"`) covers
  deletion ([Decision 10](#decision-10--operations-create--update-no-serializer-delete)).
- **The ergonomic `TestClient` / `AsyncTestClient` helper** —
  [`TestClient`][glossary-testclient]. The serializer flavor owns its `Upload`-field
  correctness (the `Upload` input typing, the value in `data`, and the live multipart
  write).
- **Field-level read gates** ([`FieldSet`][glossary-fieldset] /
  [Per-field permission hooks][glossary-per-field-permission-hooks]) — composing on top
  of (not replacing) write authorization.
- **A new `DjangoType` `Meta` key or settings key**
  ([Decision 6](#decision-6--base-class-strategy-serializermutation-rides-the-djangomutation-base-modelserializer-driven)).

## Definition of done

The completion contract.

**Spec + companion CSV**

1. `docs/SPECS/spec-039-serializer_mutations-0_0_13.md` (this document) and its companion
   `docs/SPECS/appx/spec-039-serializer_mutations-0_0_13-terms.csv` exist;
   `uv run python scripts/check_spec_glossary.py --spec docs/SPECS/spec-039-serializer_mutations-0_0_13.md`
   reports `OK`.

**Slice 1 — serializer-field converter + serializer-derived input**

2. [`rest_framework/serializer_converter.py`][rf-converter] ships
   `convert_serializer_field` (every supported serializer-field class → its Strawberry
   annotation + required-ness, reusing the read-side
   [scalar][glossary-scalar-field-conversion] /
   [choice-enum][glossary-choice-enum-generation] /
   [`Upload`][glossary-upload-scalar] converters where overlapping) with a **fail-loud
   dispatch — no `serializers.Field → String` catch-all**: a known class maps via MRO,
   but a custom `serializers.Field` subclass hits the **raising** default →
   [`ConfigurationError`][glossary-configurationerror]; **and the `input_attr →
   (serializer_field_name, source, kind)` reverse map** (the `source` axis carries
   renamed fields — declared name → GraphQL name via the **id-like-suffix rule**
   (`category`/`category_id` → `categoryId`, `category_pk` → `categoryPk`, no doubled
   suffix), `source` → backing column, declared name preserved as the DRF write-back
   key; a dotted `source` on an input or injected field of a serializer with a `Meta.model` rejected; a writable
   `source="*"` rejected; a
   relation bound to its `attname` or to the `pk` alias of a relation key rejected; a field
   whose kind disagrees with the column it writes rejected; a choice
   field admitting a value its choice
   column's read enum has no member for rejected; a `MultipleChoiceField` or a `ListField`
   choice child over a single-value choice column rejected).
   [`rest_framework/inputs.py`][rf-inputs] builds both the serializer-derived
   `<Serializer>Input` (create) and `<Serializer>PartialInput` (update) from the
   **schema-time field set** (the overridable `get_serializer_for_schema()` hook, default
   no-arg `serializer_class()`; a serializer whose no-arg construction or `.fields` read raises
   fails loudly unless the hook supplies a stable shape) with `read_only` / `HiddenField`
   dropped and `Meta.optional_fields` forced optional, under a **`SerializerInputShape`
   descriptor identity** (the emitted field specs + normalized `optional_fields`, NOT a
   name-only key — so a requiredness / hook difference yields a distinct name, never
   silent reuse), with canonical / descriptor-derived names, dedupe, and a finalize-time
   collision [`ConfigurationError`][glossary-configurationerror]; the **create-required
   narrowing guard** (`guard_create_required_serializer_fields`) runs per declaration
   before the descriptor cache lookup, and on a create's opted-in nested inputs;
   `Meta.injected_fields` is its only subtraction;
   `Meta.fields` / `Meta.exclude` / `Meta.optional_fields` are normalized + fail-loud (a
   bare string including `"__all__"` rejected); all materialized as module globals
   ([Decision 7](#decision-7--serializer-field--strawberry-input-mapping-the-serializer-is-the-input-source-of-truth)).

**Slice 2 — the base class**

3. [`rest_framework/sets.py`][rf-sets] ships `SerializerMutation` subclassing
   [`DjangoMutation`][glossary-djangomutation] (overriding [`_resolve_model`][spec-036]
   → `Meta.serializer_class.Meta.model` plus the `_validate_meta` / `build_input` /
   `input_type_name` / `input_module_path` seams, with `_resolver_module` /
   `_resolver_entry` pointing the inherited `resolve_sync` at the serializer pipeline). The serializer-flavor
   `_validate_meta` enforces the matrix (missing `serializer_class`; a non-`Serializer`;
   a plain `Serializer` (no model) rejected; `ModelSerializer`-with-no-model;
   `operation = "delete"` rejected; mutually exclusive / normalized / fail-loud
   `fields` / `exclude` / `optional_fields` (bare-string `"__all__"` rejected); the
   inherited `permission_classes` key kept; unknown key →
   [`ConfigurationError`][glossary-configurationerror]) **and the rest of the shipped
   validator**: `Meta.injected_fields` (normalized, then guarded against the writable
   basis, a name still present in the generated input and a nested serializer field),
   `Meta.permission_classes` and `Meta.select_for_update` through the shared
   `model_backed_permission_and_lock`, `Meta.nested_fields` including its `create()` /
   `update()`-override requirement,
   validation of the `get_serializer_for_schema()` field map, and the recursive
   writable-`source` ownership walk
   ([Decision 6](#decision-6--base-class-strategy-serializermutation-rides-the-djangomutation-base-modelserializer-driven));
   [`DEFERRED_META_KEYS`][types-base] / `ALLOWED_META_KEYS` carry no serializer key;
   `SerializerMutation` rides `bind_mutations()` (no separate bind entry) with
   `clear_serializer_input_namespace()` cleared from **both** the
   [`finalize_django_types`][glossary-finalize_django_types] pre-bind reset (retry
   idempotence) **and** `TypeRegistry.clear()`, **wired through the
   `register_subsystem_clear` seam**: one canonical registry of
   `(zero-argument callable, owner)` rows — registered `before_bind=True` by the module
   that owns the ledger, each holding the callable itself, never a string reference — that
   both sites iterate, so DRF is
   never imported while absent (a DRF-absent build registers nothing and owes no clear);
   and `SerializerMutation` exports from [`__init__.py`][init]
   under the DRF soft-import guard
   ([Decision 5](#decision-5--public-surface-serializermutation-exported-from-the-root-the-038-generalized-factory-reused)
   / [Decision 6](#decision-6--base-class-strategy-serializermutation-rides-the-djangomutation-base-modelserializer-driven)
   / [Decision 12](#decision-12--soft-djangorestframework-dependency-and-the-100-coverage-strategy)).

**Slice 3 — resolver pipeline + products live serializer surface**

4. [`rest_framework/resolvers.py`][rf-resolvers] runs the **locate → authorize → decode
   → `is_valid()` → `save()` → re-fetch → payload** pipeline (sync + async, one
   `transaction.atomic()` / one `sync_to_async(thread_sensitive=True)`) — **authorize
   runs before relation decode** (the `036` / `038` security invariant: decode issues
   visibility-scoped queries, so a pre-auth decode would leak relation visibility by id;
   `create` authorizes the raw payload with `instance=None`, `update` authorizes the
   located instance). Decode then produces a serializer-field-keyed `provided_data` via
   the **dedicated serializer relation decoder**: the **generated input field exposes one
   target-dependent shape** (`ID`, the raw GlobalID string, if the target is Relay-shaped, else its raw-pk
   scalar; the shared decode helper reads which shape from the target, never from the value), each id type-checked against the target model (resolved from the backing FK via the
   serializer field's `source`, **or `field.queryset.model` for a serializer-only
   relation or one over a `GenericForeignKey`**), resolved to the **visible** object
   through the related primary `DjangoType.get_queryset` (the same per-branch raw-pk visibility check
   `036`'s model path and `038`'s form path enforce), and reduced to the pk
   before landing under the serializer field name; a hidden target, or one the id
   matches only through the key column's collation (pinned live by
   `examples/fakeshop/test_query/test_write_id_exact_value_api.py::test_a_collation_only_id_names_no_row_at_a_write_site`),
   → field-keyed `FieldError`; an [`Upload`][glossary-upload-scalar] value lands in `data`;
   the framework builds `data` itself (decoded client input + the
   `Meta.injected_fields` values from `get_serializer_injected_data`) and merges the
   **constructor-only** `get_serializer_kwargs(self, info, *, data, hook_context)` hook's
   non-reserved kwargs over the construction, then sets
   `context["request"] = request_from_info(info, …)`, `context["write_alias"]`, and
   `partial=True` on `update` unconditionally; every hook sees a frozen
   `SerializerHookContext` plus a shallow copy of the data, never the live instance.
   `serializer.errors` maps onto the
   [`FieldError` envelope][glossary-fielderror-envelope] via the **dedicated nested-error
   flattener** (`serializer_errors_to_field_errors`; dotted path `items.0.name`;
   `non_field_errors` → `"__all__"` at every serializer level; not the one-level `036` mapper); the
   write is wrapped by the shared `036` `save_or_field_errors` mapper over a savepointed
   **value-preserving closure** (`serializer.save()` called once, its returned object captured for the
   re-fetch); a **save-time `ValidationError` is routed to the envelope by exception
   class** — a DRF `serializers.ValidationError`'s `.detail` through
   `serializer_errors_to_field_errors`, a Django `django.core.exceptions.ValidationError`
   through the flat `036` `validation_error_to_field_errors` (`error_dict` / `messages`, not
   `.detail`) and an `IntegrityError` through `integrity_error_field_errors`, both inside
   `save_or_field_errors` — never a top-level `GraphQLError`; the payload object is re-fetched through the `036` optimizer path (G2:
   `select_related` / `prefetch_related` kept, no [`.only(...)`][glossary-only-projection] introduced),
   pinned across two tiers — the behavioral half live at
   [`test_products_api.py`][test-products-api]`::test_serializer_mutation_response_keeps_relation_with_bounded_query_count`,
   the plan-object half package-internal at
   [`tests/rest_framework/test_resolvers.py`][test-rest-framework]`::test_serializer_refetch_introduces_no_projection`,
   since the optimizer's stash is introspection state no `/graphql/` response carries.
   [`mutations/fields.py`][mutations-fields]'s generic
   [`DjangoMutationField`][glossary-djangomutationfield] exposes the serializer flavor,
   pinned by [`tests/mutations/test_fields.py`][test-mutations]
   ([Decision 5](#decision-5--public-surface-serializermutation-exported-from-the-root-the-038-generalized-factory-reused)
   / [Decision 8](#decision-8--resolver-pipeline-instantiate--is_valid--serializererrors--save--optimizer-re-fetch--payload)
   / [Decision 9](#decision-9--optimizer-composition-the-modelserializer-payload-re-fetch-rides-the-spec-036-g2-path)).
   A validated value the database cannot store, a decimal its column's own validators
   accept that PostgreSQL's `numeric` cannot hold or that SQLite stores as a value a
   bounded column cannot read back included, is the field's `invalid` error before any
   write, with nothing written, and before DRF's uniqueness validators bind it
   inside `is_valid()`; at every level, a nested serializer's included, a value a
   uniqueness validator cannot bind is the field's `invalid` error at its nested path
   ([Decision 8](#decision-8--resolver-pipeline-instantiate--is_valid--serializererrors--save--optimizer-re-fetch--payload)).

5. Products exposes the `SerializerMutation`s (create + update over `Item`) backed by
   an [`ItemSerializer`][products-serializers], and
   [`test_products_api.py`][test-products-api] (seeded via `seed_data` / `create_users`)
   is the **primary coverage harness** — every consumer-reachable resolver branch is
   earned over real `/graphql/`: create / update happy paths, `categoryId` reverse-map
   validate-and-write through the serializer's `category` field, a **hidden-`Category`
   `GlobalID` → field-keyed `FieldError`** and **authorize-before-decode** (an unpermitted
   caller submitting that hidden id gets the auth denial, not the relation error),
   **partial-update preservation** + unique-together on a one-field change, the
   `serializer.errors` envelope (field-level + `"__all__"`), write authorization, the
   visibility-scoped `update`, the **multipart `Upload` → [`Item.attachment`][products-models]**
   write, the **request-context** `validate()` path, and the behavioral half of the
   **G2 re-fetch query shape** (its plan-object half is package-internal, item 4).
   `tests/rest_framework/test_resolvers.py` holds **only** the genuinely-unreachable
   internals (nested-error flattener shapes, relation decode of an id GraphQL validation refuses,
   call-once save, `IntegrityError` + save-time `ValidationError`, `SyncMisuseError`, hermetic kwargs seams), plus direct calls into the relation decoder (raw-pk, many-relation and a wrong-model GlobalID) the
   library and products apps also drive live — **no other reachable behavior is duplicated
   between the package tier and the live tier**, which spans every
   `examples/fakeshop/test_query/` module and not `test_products_api.py` alone (the
   library app hosts the fixtures those improvement rows need)
   ([Decision 13](#decision-13--live-coverage-products-grows-a-modelserializer-mutation),
   the [`test_query/README.md`][test-query-readme] #"Live-first, both verdicts, and the must-not.").

**Cross-cutting**

6. The full suite is green at the 100% coverage gate (`fail_under = 100`) — including
   the **DRF-absent import-guard path covered by simulated absence**; the `036` / `038`
   mutation surfaces and the read side keep their contracts.

**Slice 0 — soft-dep wiring; Slice 4 — docs**

7. [`pyproject.toml`][pyproject] carries `djangorestframework` in
   `[dependency-groups].dev` (NOT `[project].dependencies`), resolved in `uv.lock`.
   [`docs/GLOSSARY.md`][glossary] carries the
   [`SerializerMutation`][glossary-serializermutation] contract (with Public-exports +
   Index + Mutations-category rows; `Meta.operation`, the `id:`-decode locate);
   [`TODAY.md`][today] / [`docs/TREE.md`][tree] / [`docs/README.md`][docs-readme] /
   [`README.md`][readme] reflect the flavor; the [`GOAL.md`][goal] crit-6 example is
   `class CreateCategoryFromSerializer(SerializerMutation):`
   ([Decision 6](#decision-6--base-class-strategy-serializermutation-rides-the-djangomutation-base-modelserializer-driven))
   with an explicit `operation = "create"` (mandatory, not inferred,
   [Decision 10](#decision-10--operations-create--update-no-serializer-delete)) and the
   generated `CategorySerializerInput { name: String! }` (the read-only `id` dropped,
   [Decision 7](#decision-7--serializer-field--strawberry-input-mapping-the-serializer-is-the-input-source-of-truth)).
8. Every name in [`__init__.py`][init]'s `_DRF_SOFT_EXPORTS` — `SerializerMutation`,
   `register_serializer_field_converter`, `SerializerFieldConversion`,
   `describe_serializer_input`, `NestedSerializerConfig`, `SerializerHookContext` — is
   a **named lazy export** resolved via the root `__getattr__`
   under the DRF soft-import guard, and **none is in `__all__`** while DRF is soft (so
   `from … import *` stays DRF-free).

## Improvements over graphene-django's DRF integration

The improvements below make the serializer lane stricter, safer, and more
diagnosable than graphene-django's DRF integration. Each keeps the existing wins
(fail-loud unmapped fields, visibility-checked relations, authorize-before-decode,
framework-owned `context["request"]` / `partial`, nested error flattening,
transaction boundary, descriptor-based input identity, DRF-soft-dep root). The
subsections run in capability order — input and type construction, then schema-time and
runtime diagnostics, then the write-time contracts, then the error envelope, then nested
inputs — and each is addressed by its own title. Each subsection states the contract; the
reasons are in the rationale companion under
[Improvements over graphene-django's DRF integration][rationale-improvements].

### Public serializer-field converter registry

`rest_framework/serializer_converter.py::_SERIALIZER_FIELD_CONVERTERS` is a
`serializers.Field` class → converter-callable registry (each returns a
`SerializerFieldConversion`), seeded from `_BUILTIN_SCALAR_CONVERTERS` and walked by the
shared `utils/converters.py::convert_with_mro` MRO skeleton with NO base-`Field` catch-all.
`register_serializer_field_converter(FieldClass, converter, *, override=False)` is the
public extension (resolved by name through the root `__getattr__` under the DRF guard, like
`SerializerMutation`; `SerializerFieldConversion` is exported the same way): a consumer maps
their OWN DRF field without patching the framework, while an unregistered custom field still
hits the raising fallthrough. A scalar conversion with `annotation=None`
takes the backing column's type. A serializer-only field has no column to take it from, so
unless its declared choices generate an enum it is a
[`ConfigurationError`][glossary-configurationerror] at the bind. Mirrors the read-side `SCALAR_MAP` mutable-module-dict hook
(persists for the process, not reset by `registry.clear()`; a re-registration without
`override=True` fails loud).

### Expanded DRF scalar capability matrix (no catch-all)

Each mapping is an EXPLICIT registry entry, never a base-`Field` catch-all: `DictField` /
`HStoreField` → `strawberry.scalars.JSON` (`HStoreField` via the MRO walk under `DictField`);
`IPAddressField` / `FilePathField` → `str`; `DurationField` → `str` (a DELIBERATE scalar —
DRF renders a duration as Django's duration text (`5 00:00:00`) by default and parses it
back at validation); `ModelField` routes through its wrapped `model_field` via the read-side
`scalar_for_field` (a `ModelField` over an unsupported column, or with no wrapped field,
fails loud). Each has a package converter test; the live matrix is earned by
`createShelfViaMetadataSerializer` (`DictField` → `JSON`).

### Generated enums for serializer-only `ChoiceField`

An automatically generated model-backed choice field reuses the column's read enum when its
choices are supported. A serializer-only or explicitly declared `ChoiceField`,
`MultipleChoiceField`, or `ListField(child=ChoiceField)` emits a serializer-generated enum (the
two list shapes → `list[<enum>]`) via the shared `types/converters.py::build_enum_from_choices`
core over DRF's flattened `choices` (the same value-based sanitization and sanitize-collision
guard the model enum applies).
`allow_blank=True` passes `include_blank` to that core, so the enum carries the `BLANK`
member for the `""` DRF's `ChoiceField.to_internal_value` admits; a list of members is
unwrapped element-wise at decode (`utils/write_values.py::raw_choice_value`), so `[BLANK]`
reaches a `MultipleChoiceField` or a choice child as `[""]`. A `None`-valued pair (the `(None, label)` pair
`Choices.__empty__` adds) is the empty option's label and gets no member, as on the read side:
the empty option travels as `null` where `allow_null=True`, a `MultipleChoiceField` element
stays non-null (its `allow_null` nulls the whole list, never an element), and a `ListField`
choice child's `allow_null` nulls the element. A serializer-only
field has no column, so its `BLANK` member stands; a choice field bound to a model choice
column offers only values the column also lists (a list-of-choices field is checked against the values the `ArrayField` `base_field` each
element is stored through lists, groups flattened; over a single-value choice column it is refused)
(`rest_framework/serializer_converter.py::_reject_choice_values_the_column_does_not_list` refuses
it otherwise, see [Decision 7](#decision-7--serializer-field--strawberry-input-mapping-the-serializer-is-the-input-source-of-truth)). The enum is
cached by its descriptor-derived name (`<TypeName><Field>Enum`) so two inputs referencing one
serializer-only choice field share one enum object; a name reused with a different member set
fails loud. `FilePathField` (a `ChoiceField` subclass with dynamic filesystem-path choices) is
excluded — it stays `str`, as a `ListField` over it stays `list[str]`. Earned live by
`createShelfViaMetadataSerializer` (`priority`; `labels` and `flags` for the two list shapes and
their `BLANK` round trip).

**Declared choices survive on a model-backed scalar too.** A CONSUMER-DECLARED
`ChoiceField` / `MultipleChoiceField` / `ListField(child=ChoiceField)` — even one `source`-mapped
to a plain (non-choice) model column — emits the SAME generated serializer-only enum (via the shared
`_serializer_choice_annotation`), rather than collapsing back to the column's `String` scalar.
The declared choices are part of the public mutation contract, so they are never silently
lost. Package-regression-tested with `ChoiceField(source="name", choices=...)` over a
non-choice column.

### Model-backed serializer type-override conflict policy

An AUTO-generated `ModelSerializer` field routes through the read-side `convert_scalar`
(enum/read-write symmetry). A CONSUMER-DECLARED serializer field (in the serializer's
`_declared_fields`) is an explicit contract: if its base GraphQL scalar DISAGREES with the
backing model column's scalar (e.g. `count = IntegerField(source="a_char_col")` — int vs str)
the framework FAILS LOUD naming the field, its `source`, and both scalars, rather than
silently picking the model column (the graphene-django trap). A benign rename
(`display_name = CharField(source="name")` — str vs str) agrees and resolves to the model
scalar. The comparison also applies to a choice column. It uses the column's base
scalar, and an agreeing override keeps the column's read enum. An eligible
consumer-declared choice field takes the generated serializer-enum path before scalar
comparison.

The policy covers the KIND too, for every model-backed field: a declared one, an
auto-generated one (a `serializer_field_mapping` override can build a file field for a scalar
column) and one `get_fields()` adds. No write through such a field is correct. Over a scalar
column, DRF writes what it validates a relation or file field to (a related instance, an
uploaded file) into the column `source` names, which cannot hold it: depending on the shape
the database rejects it or a text column stores the related row's `str()` or the file's name.
Over a file column, the input is the column's `Upload`,
which anything but a `FileField` cannot validate. A relation (`PrimaryKeyRelatedField`, `many=True`
included) or file field (`FileField` / `ImageField`) over a scalar column, and any field other
than a `FileField` over a file column, FAIL LOUD naming the field, its class, its `source`,
the column, both kinds and the remedy (declare a field of the column's kind, or point
`source` at a column of the field's kind). A file field over `pk`, or a relation over it where
the primary key is a scalar (an integer or a text key), has no backing column but writes one,
so it is refused the same way. The check reads the schema-time field
(`get_serializer_for_schema()`, the input's
source of truth per
[Decision 7](#decision-7--serializer-field--strawberry-input-mapping-the-serializer-is-the-input-source-of-truth)),
so a wrong-kind field there is refused even when the runtime
`serializer_class` declares a matching one. The agreement reading is one check,
`rest_framework/serializer_converter.py::_reject_kind_mismatch`. Over a scalar column a declared field converts first,
so a declared `SlugRelatedField` / `HyperlinkedRelatedField` there keeps the conversion's own
"only PrimaryKeyRelatedField is supported" refusal. This is a bind-time
raise (an invalid configuration), so it is package-tested, not live.

### Thread DRF field metadata into the SDL

`rest_framework/serializer_converter.py::serializer_field_description(field)` builds a
GraphQL input-field description from a DRF field's metadata — `help_text` heads it, then a
constraint summary (`min_length` / `max_length` / `min_value` / `max_value`, plus
`allow_blank` when permitted and `allow_empty` when forbidden; a `ListField`'s `allow_blank`
is read off its choice child through `serializer_choice_source`, so it is described like a
`MultipleChoiceField`'s). `_walk_serializer_fields`
threads it into each triple's `description=` (which `build_strawberry_input_class`
supports) and onto the field's spec (`InputFieldSpec.description`). This is documentation / introspection only — DRF still owns runtime validation,
and the field's TYPE is unchanged. The description is a deterministic function of the field,
so identical descriptors share identical descriptions, and a description-only divergence
is a distinct descriptor through the spec.
Graphene-django threads only `help_text`; this surfaces the DRF validation summary too.
Earned live by `createShelfViaMetadataSerializer`'s `label` field.

### Aggregate schema-time diagnostics

`rest_framework/inputs.py::_walk_serializer_fields` COLLECTS every per-field conversion error
(unsupported field, non-PK relation, a relation bound to its `attname` or `pk` alias, missing
relation-primary, dotted / `source="*"`, the type-override conflict, a kind mismatch)
instead of raising on
the first, folds in generated Python attribute and writable-source collision messages
(`utils/inputs.py::iter_input_field_collisions`), and raises ONE `ConfigurationError`. A SINGLE problem is raised verbatim (so the precise per-field
wording and every `pytest.raises(match=...)` substring hold); TWO OR MORE are grouped under
a `… has N schema-time problem(s):` header with one bullet each, so a consumer with several
bad fields fixes them all in one pass. `DjangoSchema` checks published GraphQL field names
at schema construction using that schema's `NameConverter`. The aggregate is a
`ConfigurationError`, so the
canonical-name gate's `_default_full_shape_identity` swallows it (an unbuildable default
shape simply does not reserve the canonical name).
Package-tested (it is a configuration-time raise).

### Golden SDL coverage for representative serializer inputs

A narrow golden-SDL snapshot (NOT a whole-schema dump) pins the serializer input lane against
cross-field drift: one library serializer mutation (`ShelfMetadataSerializerInput` +
`CreateShelfViaMetadataSerializerPayload` + the shared `FieldError`) and one products serializer
mutation (`ItemSerializerInput` + `CreateItemViaSerializerPayload`)
(`examples/fakeshop/test_query/test_library_api.py::test_golden_sdl_library_schema_hook_serializer_input`
and `examples/fakeshop/test_query/test_library_api.py::test_golden_sdl_products_serializer_input`). Introspecting the ONE aggregate `/graphql/`
schema, the tests assert generated input names, field names, nullability, descriptions, the
serializer-only enum, the JSON / registry-mapped scalars, the file (`Upload`) +
Relay-`GlobalID` (`ID!`) / raw-pk relation id scalars, the payload object slot (`node` for
Relay `Item`, `result` for non-Relay `Shelf`), and the additive `codes` / `path` on
`FieldError`.

### Schema-shape debug/introspection registry

`rest_framework/inputs.py::_SERIALIZER_SHAPE_REGISTRY` maps each generated input class name to
its `SerializerInputShape` (recorded by `build_serializer_input_class`, reset by
`clear_serializer_input_namespace`). `describe_serializer_input(name)` (a public debug helper,
resolved by name through the root `__getattr__`) formats a shape: backing serializer,
operation, per-field (declared name -> GraphQL name, emitted annotation, kind, source,
relation target, description, requiredness, nested child names), and whether the CANONICAL
name was used or a descriptor-derived one. The descriptor-derived names are deliberately
opaque (hash-bearing), so this makes the descriptor-based identity inspectable — and
`materialize_serializer_input_class` ENRICHES its collision `ConfigurationError` with the
registered shape's description, so a name clash is diagnosable rather than cryptic.
Package-tested (describe reports a shape / `None` for unknown; the collision message carries
the shape).

### Row locking for model-backed write mutations (`Meta.select_for_update`)

`Meta.select_for_update` is a **shared model-backed write key, defaulting to `True`**: every
model-backed flavor — model `DjangoMutation`, `DjangoModelFormMutation`, and
`SerializerMutation` — takes a `SELECT ... FOR UPDATE` row lock on the update / delete locate
and every relation-target check unless the mutation opts out with an explicit
`select_for_update = False`. Locked writes are the safe posture, so the key is an
**opt-out**, and one shared validator (`write_mixins.py::validate_select_for_update`, a
non-bool is a class-creation error) owns its contract for all three flavors so it cannot
drift; the validated value is stored on the `_ValidatedMutationMeta` snapshot, and
`utils/write_transaction.py::open_write_pipeline` opens the pipeline's `write_pipeline`
context with it. The lock is a base-manager `FOR UPDATE` constrained by the visibility
queryset reduced to a pk subquery (`utils/write_transaction.py::base_locked_queryset`, used by
`mutations/resolvers.py::locate_instance(target_type, node_id, info, *, alias,
select_for_update=True)` and the relation-target checks) — never `select_for_update()`
attached to the consumer's own queryset, whose joins / unions / annotations a `FOR UPDATE`
cannot legally carry. A hidden row is absent from the subquery (not locked, not found), and
the lock is acquired INSIDE the pipeline's write transaction. On a backend without
`FOR UPDATE` support (e.g. sqlite) Django silently skips the clause, so the key is safe to
declare regardless of backend. Live-tested
(`examples/fakeshop/test_query/test_library_api.py::test_serializer_update_with_select_for_update_over_http`:
`updateBookViaSerializerWithLock` updates a Relay-Node `Book` cleanly under the lock);
package-tested (`Meta` validation in `tests/rest_framework/test_sets.py`; the locate lock and
its opt-out in `tests/mutations/test_resolvers.py`).

### `get_serializer_save_kwargs` (a save-time hook, separate from constructor kwargs)

`SerializerMutation.get_serializer_save_kwargs(self, info, *, data, hook_context) -> dict` is
the DRF-native customization point for request-derived data DRF expects at
`serializer.save(**kwargs)`, distinct from `get_serializer_kwargs` (construction / context).
Like every consumer hook it receives the frozen `SerializerHookContext` plus a shallow copy of
the data, never the live instance. The resolver calls it INSIDE the value-preserving `save()`
closure — `saved = serializer.save(**save_kwargs)` — so the transaction boundary,
`ValidationError` / `IntegrityError` mapping, and optimizer re-fetch all apply (unlike
graphene-django's `perform_mutate`, which bypasses framework-owned behavior). Default `{}`.

DRF merges the save kwargs over `serializer.validated_data` (its documented
`serializer.save(owner=request.user)` idiom). The live fixture stamps a non-model `stamp`
kwarg that the serializer's own `create()` pops and writes into `topic`. Live-tested
(`createShelfWithSaveKwargs`).

### Visibility-scoped + query-efficient relation validation

Two moves keep the security win (authorize-before-decode + visibility-checked ids) while cutting
the query cost. (a) The batched `utils/querysets.py::pks_present(queryset, query_pks, key_attname=None) ->
dict[object, object]`, over `utils/querysets.py::related_visibility_queryset_or_default`, confirms a
MULTI relation's whole set in ONE visibility-scoped `pk__in` query instead of one per id, mapping
each visible pk, keyed by its column value (`utils/querysets.py::identity_key`), to the key the relation stores for that row: the multi decoder (shared with the model FK / M2M set decoder) type-checks +
coerces every id first (`utils/write_values.py::type_check_relation_id`, no DB), then
batch-confirms visibility, preserving the uniform no-existence-leak relation error (a hidden /
missing member is the same field-keyed error). (b) `_scope_relation_querysets_to_visibility`
COMPOSES each runtime relation field's `queryset` (`PrimaryKeyRelatedField`) /
`child_relation.queryset` (`ManyRelatedField`) WITH the visibility-scoped queryset before
`is_valid()` — `original.filter(pk__in=<visibility queryset>)`, an ADDITIONAL constraint (a
`pk__in` subquery, still one lookup), never a REPLACEMENT (a reassignment would erase a
serializer author's own `PrimaryKeyRelatedField(queryset=...)` restriction and could admit a
visible-but-disallowed row). So DRF's own re-validation honors BOTH the author's queryset AND
visibility, and can never re-fetch a row the decode hid. Package-tested with
`CaptureQueriesContext` (the batched multi decode is exactly ONE query), a hidden-member
rejection, and a visible-but-author-disallowed single + many relation (the compose preserves the
author's filter); live-tested by `createShelfViaAltBranchesSerializer` (a raw-pk M2M writes
visible branches in one visibility query, a hidden branch is an `altBranches` relation error
over `/graphql/`).

### Explicit injection contract (`Meta.injected_fields`)

`Meta.injected_fields = (...)` is the auditable, per-field server-data contract (a serializer
`Meta` key, normalized like `optional_fields`, stored on the snapshot): the create-required
guard always runs and subtracts only the declared injected fields, so a dropped required field
not declared injected still raises. Each injected name is validated at class creation against
the same writable schema-time field basis as generated input (typos, `read_only` fields, and
`HiddenField` instances fail loud) and must be narrowed out of the generated input (a name
still exposed there fails loud, so a client value and an injected value never compete for one
key). A nested serializer field fails loud there too, opted in through `Meta.nested_fields` or
not: it takes its data only from the generated input. The schema-time specs are stashed in `_injected_field_specs`.

The framework builds serializer `data` itself from decoded client data plus the values supplied
exclusively by `get_serializer_injected_data(self, info, *, data, hook_context)`, whose keys
are exactly `Meta.injected_fields`. An injected relation's queryset is scoped to visibility
exactly as an input relation's is. Live-tested (`createShelfWithInjectedTopic` narrows away a
required `topic` and injects it); package-tested (subtraction / still-raise / writable class
validation).

### Trust `get_serializer_for_schema()` to return one shape

The schema hook must return a STABLE, request-independent field shape. It runs at class
validation AND again at the phase-2.5 bind, and `build_input` builds the input, its
descriptor-derived name and the decode reverse map from the bind-time read alone. The hook is
application Python (GOAL.md "Trust boundary"), trusted to return the same shape on every call;
the framework does not compare the two reads. graphene-django has no equivalent (no
schema/runtime hook split). Package-tested (an override binds the input from the map it
returns); live-tested by `createShelfViaSchemaHookSerializer`.

### Preserve DRF `ErrorDetail.code` in the error envelope

The shared `FieldError` (`utils/errors.py`) carries an additive, default-empty
`codes: [String!]!` alongside `field` / `messages`. The single leaf ctor
`utils/errors.py::field_error(path, messages, *, codes=None)` (the one both flatteners call)
populates it: the DRF flattener passes each leaf `ErrorDetail.code`
(`rest_framework/resolvers.py::_error_detail_codes`), the Django flat mapper passes each
`ValidationError.code` (read off `error.error_list`), and framework-generated errors pass a
code from the `utils/errors.py` `FIELD_ERROR_CODE_*` vocabulary (`invalid` for a bad relation
id / bad lookup id / text holding a lone surrogate / a datetime or time the database cannot
store, `null` for an explicit null, `not_found`
for a locate miss, `constraint` for the `IntegrityError` fallback, `protected` for a protected delete,
`conflict` for a located row that vanished before the write (a forced update matching no
row, the serializer's witnessed re-INSERT, a failed delete, a decode or validation failure
over a row the probe then finds gone), `truncated` when the DRF error
flattening hits its node budget); text holding an embedded NUL carries Django's own
`null_characters_not_allowed`, the code a form or DRF `CharField` answers for it. A client
branches on `required` / `invalid` / `unique` / … without parsing localized text. Uniform across all three write flavors (the leaf is shared).
Live-tested (`createShelfViaMetadataSerializer`: a `max_length` DRF code).

### Structured error `path` in addition to the dotted `field`

`FieldError` also carries an additive, default-empty `path: [String!]!` — the dotted `field`
string split into SEGMENTS, derived inside `field_error` so it cannot drift from `field`.
`items.0.name` → `["items", "0", "name"]`. ROOT rule: a model-wide / non-field error is
`field="__all__"` with an EMPTY `path` (`[]`) — whether it arrives as an empty path (the
Django mapper) or as the bare `"__all__"` sentinel (the DRF flattener's top-level non-field
bucket), so the two flavors agree; a NESTED non-field error keeps the sentinel as its final
segment (`["items", "0", "__all__"]`). Additive (a client selecting only `field` / `messages`
is unaffected); pairs with the preserved `ErrorDetail.code` above. Live- and package-tested.

### Explicit opt-in nested serializer input support

graphene-django converts a nested `ModelSerializer` / `ListSerializer` field automatically,
caching the generated input by the serializer's CLASS NAME (silently conflating two shapes of
one class) with little write-contract validation. The package's default is the OPPOSITE: a
nested serializer field fails loud. The capability exists as a DRF-first, EXPLICIT, opt-in
contract:

- **Opt-in only, descriptor-keyed.** `Meta.nested_fields = {"items": NestedSerializerConfig(...)}`
  names the nested field(s) that build a nested input RECURSIVELY. A nested field NOT named
  fails loud (`rest_framework/serializer_converter.py::_reject_nested_serializer`, the FIRST
  check in `resolve_serializer_field` so a nested field over a reverse-relation column can never
  be misrouted as a relation-id input). `rest_framework/inputs.py::NestedSerializerConfig` (a
  frozen dataclass, exported from the root by name under the DRF guard like
  `SerializerMutation`) carries `fields` / `exclude` / `optional_fields` (narrow the nested
  input via the SAME machinery the top level uses; under a create, dropping a required field
  raises) and a recursive `nested_fields` map (the
  deeper opt-in — each level names its own children). A nested field with a DRF `source=`
  records the same normalized one-segment source axis scalar / relation fields do; a dotted source
  fails loud in `_resolve_nested_field` (via `require_one_segment_source`, the model-column
  path's detection), and `source="*"` at class creation in the writable-`source` ownership
  walk.
- **Scoped to the writable set, gated on the opt-in tree.** Class validation (the
  writable-`source` ownership walk) and the input build read the EFFECTIVE (writable + narrowed)
  field set and descend only into nested fields `Meta.nested_fields` names, so a read-only or
  narrowed-away nested serializer (e.g. a context-sensitive nested OUTPUT serializer whose
  `.fields` cannot materialize no-arg) is NEVER descended into and cannot break class creation;
  an opted-in nested `get_fields()` that reads a missing context key is wrapped as
  `ConfigurationError`, and any other failure propagates as itself. An UNOPTED nested field is
  never read either: nesting is opt-in only, so it produces no nested input, and the field walk
  raises the canonical `_reject_nested_serializer` opt-in error instead of a misleading
  "opted in via Meta.nested_fields..." materialization error.
- **Depth / cycle guarded.** Recursion is bounded by the finite, immutable `NestedSerializerConfig`
  tree; a serializer class that reappears on the recursion path is a fail-loud cycle, and a
  path at or beyond `_NESTED_MAX_DEPTH` is a fail-loud depth cap (`guard_nested_recursion`).
- **The framework NEVER auto-saves the nested relation.** A NON-EMPTY `Meta.nested_fields`
  REQUIRES the serializer to override `create()` (create op) / `update()` (update op) —
  checked at class creation, because DRF's default `ModelSerializer.create/update` `assert`s
  on writable nested data (a raw `AssertionError` that would escape the envelope). An EMPTY
  declaration (`Meta.nested_fields = {}`) opts nothing in, passes no nested data, and so
  demands no override. The framework decodes + validates the nested data (visibility-checking
  each nested relation, recursively, and scoping the runtime nested serializer's relation
  querysets) and hands it to the serializer's OWN `create()` / `update()`, which owns the
  write, inside the pipeline transaction.
- **Errors route through the structured `path` / `codes` envelope, re-keyed at every depth.** A
  nested DRF validation error flattens through
  `rest_framework/resolvers.py::serializer_errors_to_field_errors`, which RE-KEYS each path
  segment to its GraphQL name as it descends — not only the root — driven by a recursive
  reverse map built from `InputFieldSpec.nested_specs`: a nested child field / alias / relation
  suffix reports its SDL name (`shelves.0.altBranches`, not `shelves.0.alt_branches`), while
  numeric indexes and the `__all__` non-field sentinel are preserved. A nested framework decode
  error (a hidden relation id) is keyed to the same FULL nested path with the `invalid` code
  and rolls the write back. The serializer's own `create()` / `update()` fails a nested item
  the same way, by raising a DRF `serializers.ValidationError` in the nested shape (keyed to
  `shelves.<i>.code`); a Django `ValidationError` it raises names no nested item, so it keys
  one level against the backing model (see the keying rule above).

The nested input dedupes on its `SerializerInputShape` descriptor (folded into the parent
descriptor identity + the per-shape build cache, so two nested shapes never collide on one name)
and materializes through the same ledger. Earned live by `createBranchWithNestedShelves` (a
`Branch` with a nested `shelves` list carrying a raw-pk `altBranches` M2M) — the happy nested
write, the hidden-nested-relation structured-path error + rollback, the nested DRF
validation-error flattening, and a nested item failed by `create()` (a duplicate shelf code)
keyed to `shelves.<i>.code`; the fail-loud / guard / config-validation / source-axis / recursive
re-keying / opt-in-gating branches are package-tested.

<!-- LINK DEFINITIONS -->

<!-- Root -->
[agents]: ../../AGENTS.md
[contributing]: ../../CONTRIBUTING.md
[django-workflow]: ../../.github/workflows/django.yml
[goal]: ../../GOAL.md
[kanban]: ../../KANBAN.md
[pyproject]: ../../pyproject.toml
[pytest-ini]: ../../pytest.ini
[readme]: ../../README.md
[start]: ../../START.md
[today]: ../../TODAY.md

<!-- docs/ -->
[docs-readme]: ../README.md
[glossary]: ../GLOSSARY.md
[glossary-apply_cascade_permissions]: ../GLOSSARY.md#apply_cascade_permissions
[glossary-auth-mutations]: ../GLOSSARY.md#auth-mutations
[glossary-bigint-scalar]: ../GLOSSARY.md#bigint-scalar
[glossary-choice-enum-generation]: ../GLOSSARY.md#choice-enum-generation
[glossary-configurationerror]: ../GLOSSARY.md#configurationerror
[glossary-cross-subsystem-invariants]: ../GLOSSARY.md#cross-subsystem-invariants
[glossary-definition-order-independence]: ../GLOSSARY.md#definition-order-independence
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
[glossary-metaglobalid_strategy]: ../GLOSSARY.md#metaglobalid_strategy
[glossary-metamodel]: ../GLOSSARY.md#metamodel
[glossary-metaprimary]: ../GLOSSARY.md#metaprimary
[glossary-only-projection]: ../GLOSSARY.md#only-projection
[glossary-orderset]: ../GLOSSARY.md#orderset
[glossary-per-field-permission-hooks]: ../GLOSSARY.md#per-field-permission-hooks
[glossary-relation-handling]: ../GLOSSARY.md#relation-handling
[glossary-relay-node-integration]: ../GLOSSARY.md#relay-node-integration
[glossary-relay_globalid_strategy]: ../GLOSSARY.md#relay_globalid_strategy
[glossary-scalar-field-conversion]: ../GLOSSARY.md#scalar-field-conversion
[glossary-serializermutation]: ../GLOSSARY.md#serializermutation
[glossary-specialized-scalar-conversions]: ../GLOSSARY.md#specialized-scalar-conversions
[glossary-syncmisuseerror]: ../GLOSSARY.md#syncmisuseerror
[glossary-testclient]: ../GLOSSARY.md#testclient
[glossary-upload-scalar]: ../GLOSSARY.md#upload-scalar
[tree]: ../TREE.md

<!-- docs/SPECS/ -->
[next]: NEXT.md
[rationale-d10]: appx/spec-039-serializer_mutations-0_0_13-rationale.md#decision-10--operations-create--update-no-serializer-delete
[rationale-d11]: appx/spec-039-serializer_mutations-0_0_13-rationale.md#decision-11--write-authorization-reuse-the-036-seam-djangomodelpermission-for-the-modelserializer
[rationale-d12]: appx/spec-039-serializer_mutations-0_0_13-rationale.md#decision-12--soft-djangorestframework-dependency-and-the-100-coverage-strategy
[rationale-d13]: appx/spec-039-serializer_mutations-0_0_13-rationale.md#decision-13--live-coverage-products-grows-a-modelserializer-mutation
[rationale-d14]: appx/spec-039-serializer_mutations-0_0_13-rationale.md#decision-14--version-bumps-are-owned-by-the-joint-0013-cut
[rationale-d1]: appx/spec-039-serializer_mutations-0_0_13-rationale.md#decision-1--spec-filename-and-canonical-naming
[rationale-d2]: appx/spec-039-serializer_mutations-0_0_13-rationale.md#decision-2--card-scope-boundary-the-serializer-flavor-ships-auth-stays-out-the-frozen-036-contracts-and-the-038-factory-are-reused-unchanged
[rationale-d3]: appx/spec-039-serializer_mutations-0_0_13-rationale.md#decision-3--class-meta-surface-not-graphenes-mutationoptions
[rationale-d4]: appx/spec-039-serializer_mutations-0_0_13-rationale.md#decision-4--module-and-test-locations-rest_framework-subpackage-mirroring-forms
[rationale-d5]: appx/spec-039-serializer_mutations-0_0_13-rationale.md#decision-5--public-surface-serializermutation-exported-from-the-root-the-038-generalized-factory-reused
[rationale-d6]: appx/spec-039-serializer_mutations-0_0_13-rationale.md#decision-6--base-class-strategy-serializermutation-rides-the-djangomutation-base-modelserializer-driven
[rationale-d7]: appx/spec-039-serializer_mutations-0_0_13-rationale.md#decision-7--serializer-field--strawberry-input-mapping-the-serializer-is-the-input-source-of-truth
[rationale-d8]: appx/spec-039-serializer_mutations-0_0_13-rationale.md#decision-8--resolver-pipeline-instantiate--is_valid--serializererrors--save--optimizer-re-fetch--payload
[rationale-d9]: appx/spec-039-serializer_mutations-0_0_13-rationale.md#decision-9--optimizer-composition-the-modelserializer-payload-re-fetch-rides-the-spec-036-g2-path
[rationale-improvements]: appx/spec-039-serializer_mutations-0_0_13-rationale.md#improvements-over-graphene-djangos-drf-integration
[rationale-risks]: appx/spec-039-serializer_mutations-0_0_13-rationale.md#risks-and-open-questions
[spec-027]: spec-027-filters-0_0_8.md
[spec-028]: spec-028-orders-0_0_8.md
[spec-034]: spec-034-permissions-0_0_10.md
[spec-035]: spec-035-optimizer_hardening-0_0_10.md
[spec-036]: spec-036-mutations-0_0_11.md
[spec-037]: spec-037-upload_file_image_mapping-0_0_11.md
[spec-038]: spec-038-form_mutations-0_0_12.md
[spec-039-rationale]: appx/spec-039-serializer_mutations-0_0_13-rationale.md
[spec-040]: spec-040-auth_mutations-0_0_13.md
[spec-051]: spec-051-input_field_naming-0_0_15.md

<!-- docs/builder/ -->

<!-- django_strawberry_framework/ -->
[forms-converter]: ../../django_strawberry_framework/forms/converter.py
[forms-inputs]: ../../django_strawberry_framework/forms/inputs.py
[forms-resolvers]: ../../django_strawberry_framework/forms/resolvers.py
[forms-sets]: ../../django_strawberry_framework/forms/sets.py
[init]: ../../django_strawberry_framework/__init__.py
[mutations-fields]: ../../django_strawberry_framework/mutations/fields.py
[mutations-inputs]: ../../django_strawberry_framework/mutations/inputs.py
[mutations-resolvers]: ../../django_strawberry_framework/mutations/resolvers.py
[mutations-sets]: ../../django_strawberry_framework/mutations/sets.py
[registry]: ../../django_strawberry_framework/registry.py
[rf-converter]: ../../django_strawberry_framework/rest_framework/serializer_converter.py
[rf-hook-context]: ../../django_strawberry_framework/rest_framework/hook_context.py
[rf-init]: ../../django_strawberry_framework/rest_framework/__init__.py
[rf-inputs]: ../../django_strawberry_framework/rest_framework/inputs.py
[rf-resolvers]: ../../django_strawberry_framework/rest_framework/resolvers.py
[rf-sets]: ../../django_strawberry_framework/rest_framework/sets.py
[types-base]: ../../django_strawberry_framework/types/base.py
[types-converters]: ../../django_strawberry_framework/types/converters.py
[types-definition]: ../../django_strawberry_framework/types/definition.py
[types-finalizer]: ../../django_strawberry_framework/types/finalizer.py
[types-relay]: ../../django_strawberry_framework/types/relay.py
[utils-inputs]: ../../django_strawberry_framework/utils/inputs.py
[utils-narrowing]: ../../django_strawberry_framework/utils/_narrowing.py
[utils-permissions]: ../../django_strawberry_framework/utils/permissions.py
[utils-querysets]: ../../django_strawberry_framework/utils/querysets.py
[utils-relations]: ../../django_strawberry_framework/utils/relations.py
[utils-write-transaction]: ../../django_strawberry_framework/utils/write_transaction.py
[write-mixins]: ../../django_strawberry_framework/write_mixins.py

<!-- tests/ -->
[test-dry-ratchet]: ../../tests/rest_framework/test_dry_import_ratchet.py
[test-mutations]: ../../tests/mutations/
[test-rest-framework]: ../../tests/rest_framework/
[test-soft-dependency]: ../../tests/_soft_dependency.py

<!-- examples/ -->
[products-models]: ../../examples/fakeshop/apps/products/models.py
[products-schema]: ../../examples/fakeshop/apps/products/schema.py
[products-serializers]: ../../examples/fakeshop/apps/products/serializers.py
[test-library-inheritance-api]: ../../examples/fakeshop/test_query/test_library_inheritance_api.py
[test-products-api]: ../../examples/fakeshop/test_query/test_products_api.py
[test-query-readme]: ../../examples/fakeshop/test_query/README.md
[test-save-time-refused-row-api]: ../../examples/fakeshop/test_query/test_save_time_refused_row_api.py
[test-uploads-api]: ../../examples/fakeshop/test_query/test_uploads_api.py

<!-- scripts/ -->

<!-- .venv/ -->

<!-- External -->
[upstream-serializer-converter]: ../../../django-graphene-filters/.venv/lib/python3.14/site-packages/graphene_django/rest_framework/serializer_converter.py
[upstream-serializer-mutation]: ../../../django-graphene-filters/.venv/lib/python3.14/site-packages/graphene_django/rest_framework/mutation.py

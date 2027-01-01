# CHANGELOG to-do

Every [`CHANGELOG.md`][changelog] entry still to write, moved here from the trackers that filed them:
[`docs/dry/dry-0_0_15_3.md`][dry-0_0_15_3], [`docs/bug_hunt/bug_hunt-0_0_15_2.md`][bug-hunt-0_0_15_2] and
[`docs/dry/dry-0_0_15.md`][dry-0_0_15]. Each item keeps its number from its source tracker, so "item
N" inside an entry, and a "CHANGELOG: item N" note left in the source, mean that tracker's item N. The
dry-0_0_15 tracker files no entries of its own, so its entries are numbered from 101, clear of its items.
The test-compliance-review entries have no tracker in the repository; they continue from 106, clear of every other
section's numbers. The entries from the 2026-12-03 audit of main continue from 112,
those from the 2026-12-25 spec sweep from 1201, and those from [`docs/bug_hunt/bug_hunt-0_0_15_4.md`][bug-hunt-0_0_15_4]
from 1236. The entries from the 2026-12 elegance run ([`docs/elegance/ELEGANCE.md`][elegance]) continue from 1260. Tick an
entry once it is written into `CHANGELOG.md`.

Progress: 0 done, 344 to do.

## From dry-0_0_15_3

- [ ] 53. CHANGELOG entry for item 3: an unwired `FilterSet` / `OrderSet` subclass of a wired set is unbound like any
  unwired set: as a `RelatedFilter` / `RelatedOrder` target it reads its model's registry type, not its base's owner
  (rows, order positions, own-pk GlobalID vs scalar, relation GlobalID validation), and a target model with no
  registered type now raises at finalize. With items 50 and 83: a wrong-type relation GlobalID through an unwired target
  set, or through a hop no type exposes, is refused ("GlobalID type mismatch"), and a callable / custom-strategy target
  behind such a hop is refused at finalize
- [ ] 57. CHANGELOG entry for item 4: a `Meta.input_class` field declared without `name=` keys its `FieldError`s to
  the name the schema published (`isbn10` by default, `isbn_10` under `auto_camel_case=False`), and the mutation
  resource policy charges it like a generated field (word the second clause per [SECURITY.md][security])
- [ ] 59. CHANGELOG entry for item 35: `DjangoOptimizerExtension.plan_relation` is removed (the optimizer never called
  it, so an override had no effect; `Meta.optimizer_hints` is the per-relation control), and
  `optimizer.walker.plan_relation` no longer takes `info`
- [ ] 64. CHANGELOG entry for item 14: `inspect_django_type`'s converter column names `DjangoFilePathType` /
  `DjangoImagePathType` for a `Meta.filesystem_path_fields` column, matching its type column
- [ ] 60. CHANGELOG entry for item 43: a filter value holding a lone surrogate or an embedded NUL answers
  `FILTER_INVALID` keyed to its form field on every backend, instead of an unexpected error (and, for a NUL in a
  plain-`Field` filter such as a text-pk relation key on SQLite, instead of an empty result); such a request reports
  only the refused fields, and a `ModelChoiceFilter` with `to_field_name` answers with that message instead of
  "Select a valid choice"
- [ ] 62. CHANGELOG entry for item 1: the default `DjangoModelPermission` checks the model the mutation class resolved
  at declaration (a `_resolve_model` override is consulted only then), the same model the write uses (word it per
  [SECURITY.md][security]); with item 39, a model-less auth field given `DjangoModelPermission` is refused at
  declaration
- [ ] 76. CHANGELOG entry for items 7 and 39: `login_mutation`, `logout_mutation` and `current_user` refuse at
  declaration a `DjangoModelPermission` (or a subclass) that does not override `has_permission`, instead of failing
  every request; `DjangoFormMutation` now admits a subclass that overrides it; a bad `permission_classes` names its
  own surface (`DjangoFormMutation`, `SerializerMutation`, the auth factory keyword) instead of `DjangoMutation`
- [ ] 78. CHANGELOG entry for item 63: `inspect_django_type` prints a `(not a GraphQL field)` row for a selected column
  whose annotation Strawberry publishes no field for (`relay.NodeID`, `strawberry.Private`, `ClassVar`) instead of
  raising `StopIteration`, and a Relay type's `relay.NodeID` pk reads as the interface's `id` row
- [ ] 79. CHANGELOG entry for item 66: a GlobalID filter whose target type does not resolve answers `GLOBALID_INVALID`
  for a node id its compared column cannot hold, or for any id over a multi-column link, instead of a raw Django
  `ValueError`; a declared `RelationPkFilter` / `RelationPkMultipleFilter` over a `to_field` or one-column
  `ForeignObject` link types its input from that column and matches by it, and one over a multi-column link raises
  `ConfigurationError` at build
- [ ] 80. CHANGELOG entry for item 61: a `DjangoModelFormMutation` whose `get_form` returns a form over another model, or
  whose `save()` leaves another model's row on the form, raises `ConfigurationError` before writing (or rolls the write
  back) instead of writing that model's table
- [ ] 82. CHANGELOG entry for items 38 and 69: a `Meta.name`'d `DjangoType`'s choice enum is named after its published
  name (`<Meta.name><Field>Enum`) on the read side too, two same-named types split by `Meta.name` no longer collide,
  and an unwired filter set's choice enum is `<SetClass><Field>Enum` instead of `Filter<Field>Enum`. Breaking: a filter
  leaf reaching a choice column of another model that no type's read fields select (`door__status`, a `RelatedFilter`
  branch's flat copy) names the enum after that model's type (`DoorTypeStatusEnum`), else its app label and class name
  (`ShopDoorStatusEnum`), where it carried the filtering type's name (`RoomTypeStatusEnum`); two such columns of one
  name in one filter set now build, where the schema raised `DuplicatedTypeName`
- [ ] 84. CHANGELOG entry for item 40: a write mutation's `Meta.exclude`, and a `SerializerMutation`'s
  `optional_fields` / `injected_fields` (and a `NestedSerializerConfig`'s `exclude` / `optional_fields`), accept a set
  or frozenset, stored in canonical order; so does the `Meta.fields` of a `DjangoMutation` or form mutation, whose
  input follows the model's column order or the form's field order, while a `SerializerMutation`'s (and a
  `NestedSerializerConfig`'s) `fields` still requires a list or tuple
- [ ] 104. CHANGELOG entry for item 101: a `ModelForm` field named by a foreign key's column (`category_id`) may be
  omitted on an update, as its input says: it cleans the row's stored key instead of failing `required`
- [ ] 111. CHANGELOG entry for item 105: a flat `orderBy` term naming a declared relation (`shelfBranch`), or spelling the
  parent links down to a multi-table child, fires the target `OrderSet`'s `check_<field>_permission` its nested form
  fires, instead of ordering by the column unchecked; and a flat `orderBy` term or filter naming a relation into a
  multi-table child fires the gate of every name the child holds its key under (`check_id_permission` and each parent
  link's), where only the nearest parent link's fired; and a flat term or filter naming a key as `pk` (`shelf__pk`) or
  by its column (`shelf_id`) fires the gates of the field it names (`check_id_permission` on the shelf set), where only
  the spelled name's fired, and a filter over `shelf_id`, or over `pk` on a model keyed by a
  one-to-one relation, reads the `queryset=` of the branch declared on that relation; and a flat term or filter naming
  a relation whose target is keyed by another relation (`profile`, keyed by its `patron`) fires the gates behind that
  key too, where only the first target's fired
- [ ] 112. CHANGELOG entry for item 106: a connection whose `get_queryset` annotates an aggregate pages in the model's
  `Meta.ordering` when that ordering ends on a unique column, where it ran with no `ORDER BY`
- [ ] 113. CHANGELOG entry for item 107: a flat copy of a target set's `ListFilter`, `ArrayFilter` or `RangeFilter`
  cleans its values by that set's `Meta.filter_overrides`, as the nested form does, and one over a `FilteredRelation`
  alias compares the alias's key: a matching key answers its rows and an unknown one answers none instead of
  `FILTER_INVALID`
- [ ] 114. CHANGELOG entry for item 109: `inspect_django_type` prints `no (list)` for a required list column
- [ ] 85. CHANGELOG entry for items 51 and 52: a dotted `FilterSet` `Meta.fields` key ending on the set model's pk is
  that row's plain column filter (Int, every lookup) instead of a GlobalID own-pk filter, and a dotted relation key
  whose leaf shares a name with another relation on the set's model takes its own relation's target type
- [ ] 86. CHANGELOG entry for item 65: a generated relation read under `schema.execute_sync()` over a target with an
  `async def get_queryset` raises `SyncMisuseError` naming `await schema.execute()` (or the async view), instead of the
  Relay node defaults' recourse
- [ ] 87. CHANGELOG entry for item 77: a declared `ArrayFilter` / `ListFilter` over a PostgreSQL `ArrayField` column
  builds a list of its element type (`exact`, `contains`, `contained_by`, `overlap`) instead of failing the schema build,
  and any other filter or lookup over the column that runs django-filter's or the package's own code is refused at build
  with a message naming those lookups (a `method=` filter or a class-level `filter` override is typed by the column's
  elements, item 864)
- [ ] 88. CHANGELOG entry for item 72: a `DjangoType` that selects a visible reverse generic relation (a
  `GenericRelation` with `related_query_name`, seen from the generic-key model) is refused at declaration instead of
  publishing a field that failed every query, and a `RelatedFilter` through it no longer matches rows of another
  content type
- [ ] 89. CHANGELOG entry for items 44 and 73: a form or serializer field-map key that is a `StrEnum` / `TextChoices` /
  `(str, Enum)` member is read as its text (the serializer used to refuse it; a `(str, Enum)` form key failed the build),
  and a malformed `FilterSet` `Meta.fields` lookup value is a `ConfigurationError` at class creation
- [ ] 90. CHANGELOG entry for item 37: a GlobalID filter reads a model-label type slot's model name
  case-insensitively (`library.GENRE` filters like `library.genre`, as `node` already decoded it); the app label stays exact
- [ ] 91. CHANGELOG entry for item 45: a `Meta`-less subclass of a concrete `DjangoType` raises `ConfigurationError` at
  class creation (it used to publish as its parent with its own fields dropped); shared hooks go on a `Meta`-less base
  under `DjangoType` or a plain mixin. Reading `resolve_id_attr()` on a class finalize has not stamped raises
  `ConfigurationError` instead of a `TypeError`
- [ ] 95. CHANGELOG entry for items 81 and 92: a filter leaf is typed by the field its lookup compares to. Generated
  `year` / `year__gt` / `year__in` leaves take `Int` / `[Int!]` (they took `DateTime` and refused every value) and `date`
  takes `Date`; a declared filter whose `field_name` or `lookup_expr` goes through a transform (`occurred_at__year`, an
  `ArrayField` index or slice, `len`) takes the transform's output (`Int`, the element type or enum) where its own form
  cleans the output's kind or passes any value through. Past `year`, a `NumberFilter` takes `Int` (with
  `lookup_expr="year"` it took the column's own type, `Date` on a date column and `DateTime` on a datetime column such
  as `occurred_at`; with `field_name="<column>__year"` it took `Decimal`), and so do a bare django-filter `Filter` and
  the package's `TypedFilter` (they took the column's own type with `lookup_expr="year"` and `String` with
  `field_name="<column>__year"`), so a client sending those a date or a text year sends an int. A declared filter whose
  own form cleans another kind publishes what its form cleans: a `CharFilter` takes `String` (it took the column's own
  type with `lookup_expr="year"`; `field_name="<column>__year"` is unchanged), `DateFilter(lookup_expr="year")` and a
  `TypedFilter` subclass whose `field_class` is a `DateField` take `Date` (unchanged on a date column; on a datetime
  column they took `DateTime`), each member of a CSV filter (a `BaseInFilter` + `DateFilter` class on `year__in` takes
  `[Date!]`, unchanged on a date column and `[DateTime!]` before on a datetime column: an `Int` member stays GraphQL's
  coercion error, and a date member, which failed the request with "An unexpected error occurred.", is now
  `FILTER_INVALID`) and each axis of a django-filter range filter
  (`DateFromToRangeFilter(field_name="occurred_on__year")` takes `Date` bounds; it took `String`); a django-filter
  range filter whose two axes clean different kinds (`fields=(forms.DateField(), forms.IntegerField())`) past a
  transform raises `ConfigurationError` when the schema is built instead of publishing `String` bounds one axis cannot
  clean. A `RangeFilter` on `year__range` takes `Int` bounds (it took `DateTime`) and a lone bound applies through the
  transform (a lone `start` added no condition, so every row came back). On an `ArrayField` column,
  `NumberFilter(field_name="<column>__len")` takes `Int` (it took `Decimal`), a `lookup_expr="len"` filter builds, and
  a `lookup_expr` that is no GraphQL name (an index, `lookup_expr="0"`) raises a `ConfigurationError` naming the
  `field_name` spelling to use; both raised `ConfigurationError: Unsupported Django field type 'ArrayField'`
- [ ] 75. CHANGELOG entry for item 55: a generated payload, connection or narrowed merged input whose name carries an
  underscore publishes that name verbatim (`Create_CategoryPayload`, `Cat_NodeConnection`, `ItemIs_uprivateNameInput`)
  instead of Strawberry's re-casing (`CreateCategorypayload`, `CatNodeconnection`, `ItemIsUprivatenameinput`), and two
  narrowed merged inputs that re-cased alike no longer fail the schema build. With item 96: a `DjangoType` with no
  `Meta.name` whose class name carries an underscore (`Cat_Node`, published `CatNode`) names its connection, filter
  inputs and choice enums after `CatNode`, not `Cat_Node`
- [ ] 97. CHANGELOG entry for item 93: a generated lookup through a transform chain is a leaf of its column's head,
  named segment by segment: `Meta.fields = {"occurred_at": ["year__gt", "year__in", "year__isnull"]}` publishes
  `occurredAt: { yearGt, yearIn, yearIsNull }` (it published `occurredAtYearGt: { year_Gt }`, one head per chain), a
  declared filter's chain leaf is camel-cased too (`yearsAmong: { yearIn }`, was `year_In`), and `year__exact` is the
  `year` leaf (it published a second `occurredAtYear { year_Exact }` head). A hand-built mapping passed to `apply_sync`
  / `apply_async` names a chain by its python attr in the column's bag (`{"occurred_at": {"year_gt": 2020}}`); the
  flat `{"occurred_at__year__gt": 2020}` now raises `ConfigurationError` ("is not a filter input field"). Two lookups
  of one head that would publish one name raise `ConfigurationError` at finalize instead of one shadowing the other
- [ ] 98. CHANGELOG entry for item 93's review: a generated lookup whose name is a Python keyword (a transform a project
  registers as `from`, `class` or `is`) publishes under that name over the python attr `from_`; it raised a raw
  `SyntaxError` when the schema was built
- [ ] 99. CHANGELOG entry for item 92's review: a `method=` filter with `lookup_expr="isnull"` whose form cleans its own
  kind takes that kind (`NumberFilter(lookup_expr="isnull", method=...)` takes a number, which its method receives);
  it took `Boolean`, which refused every value the form accepts. One whose form passes any value through (a bare
  `Filter`) still takes `Boolean`
- [ ] 100. CHANGELOG entry for item 94: a filter over a `JSONField` (the column or a key path) is typed by what its own
  form cleans, since the column compares `5` and `"5"` as two values: `CharFilter(field_name="payload__n")` publishes
  `String` (was `JSON`, which accepted `5`, cleaned it to `"5"` and silently matched nothing), a `NumberFilter` subclass
  with `field_class = forms.IntegerField` publishes `Int` and its CSV `in` `[Int!]`, a `has_key` or whole-column
  `CharFilter` `String`, a `MultipleChoiceFilter` `[String!]`, a `NumberFilter` under a text lookup
  (`payload__n__icontains`) and a `method=` `NumberFilter` `Decimal`; a bare `Filter` / `TypedFilter` keeps `JSON` and
  `isnull` stays `Boolean`. A key named like a sibling column (`payload__flag`, `payload__price`) is a key, no longer
  typed by that column (`CharFilter(field_name="payload__price")` was `Decimal`, now `String`). A filter whose form
  cleans a `Decimal`, `date`, `datetime`, `time`, `timedelta` or `UUID` (read off the form field's class, so a
  `DurationFilter` and a `TypedMultipleChoiceFilter(coerce=Decimal)` count, while a subclass defining its own cleaning
  and a `coerce=tuple` do not) over a `JSONField` with no `encoder` raises `ConfigurationError` at schema build where it
  built and raised `TypeError` on every request that sent a value; a declared `encoder` is trusted. A leaf published as
  `JSON` (a bare `Filter` / `TypedFilter`, a `forms.JSONField` `method=` filter) takes an object value, which was
  refused as a malformed operator bag. Under `filter_overrides={JSONField: {"filter_class": CharFilter}}` the generated leaf
  and a package `ListFilter` / `RangeFilter` publish `String` (were `JSON`, cleaned to text). A `method=` filter with no
  column whose form is a `forms.JSONField` publishes `JSON` (was `String`). A `JSONField` subclass that overrides
  `get_prep_value` or `to_python` keeps the column's type, as does every column registered under a scalar other than
  `JSON`.

## From bug_hunt-0_0_15_2

- [ ] 697. CHANGELOG entry for item 668: a `SerializerMutation` save whose model `save()` narrows `update_fields` away
  from a `None` column and hits another constraint answers the `"__all__"` constraint envelope instead of that
  column's field-keyed `null`
- [ ] 698. CHANGELOG entry for item 670 (breaking): a `DjangoModelFormMutation` form declaring `forms.DateTimeField`
  over a `DateField` column is refused at schema build instead of storing a different day when the
  request's time zone differs from the default
- [ ] 694. CHANGELOG entry for items 654 and 657: an out-of-range integer member of an `ArrayField` of integers filter
  is `FILTER_INVALID` instead of a masked database error; a consumer annotation's constant no longer refuses an
  in-range filter value through it; an `IntegerField` subclass whose type the backend states no range for filters
  instead of raising `KeyError`
- [ ] 691. CHANGELOG entry for item 579: on a `FilterSet` used outside the schema (a django-filter view, a direct
  construction), a related child filter whose widget is a `SplitArrayWidget` or a nested `MultiWidget` filters by the
  keys the widget reads instead of being silently dropped
- [ ] 690. CHANGELOG entry for item 663: a lazy translation string (or bytes-like value) given as a mutation flavor's
  `Meta.fields` / `Meta.exclude` / `optional_fields` / `injected_fields`, a field's `directives=`,
  `apply_cascade_permissions(fields=)` or `permission_classes` is refused as a bare string instead of read one name
  per character (a form or serializer `exclude=_("ab")` dropped fields `a` and `b`); a lazy `Promise` wrapping a list
  is refused the same way
- [ ] 689. CHANGELOG entry for item 652: generated `year__in` / `year__range` (and every other integer transform's
  `in` / `range`) filter leaves answer the rows of the values given instead of no rows or a refusal; a member past the
  database's integer range of any integer transform is `FILTER_INVALID`
- [ ] 687. CHANGELOG entry for items 650 and 653: a write of an aware datetime a `DateField` cannot store, or of a
  duration past 64 bits of microseconds on SQLite / MySQL, is the field-keyed "Enter a value the database can
  represent." instead of a masked error
- [ ] 686. CHANGELOG entry for items 596 and 597: a `ProjectedChildFilter` borrowed into a set without its branch is a
  `ConfigurationError` at schema build; a flat filter key or declared filter whose name spells another branch's
  relation no longer fires that branch's permission gates
- [ ] 678. CHANGELOG entry for items 534, 535 and 536 (breaking): a `FilterSet` / `OrderSet` with an unknown `Meta`
  key, a `Meta.exclude` naming no field of the model and no `Meta.fields` entry, or a `Meta.exclude` naming a declared
  filter / `RelatedOrder` raises `ConfigurationError` instead of being ignored
- [ ] 677. CHANGELOG entry for item 531: `node` / `nodes` and model / serializer relation ids find a row whose
  decimal or aware-datetime key they spell differently (trailing zeros, exponent, UTC offset) instead of answering null
  or "Invalid id"
- [ ] 674. CHANGELOG entry for item 529: on PostgreSQL a decimal filter value outside `numeric`'s format is the
  field-keyed `FILTER_INVALID` "Enter a value the database can represent." instead of a masked error
- [ ] 901. CHANGELOG entry for item 645: async generated mutations drain abandoned running field/list siblings and
  their cancellation cleanup inside the atomic; active production masking snapshots the published error list so
  an ordinary awaiting result hook cannot expose late resolver exception text, including the standalone extension
- [ ] 671. CHANGELOG entry for item 523 (breaking): a `DjangoModelFormMutation` form declaring a built-in temporal
  field over a date, date-time or time column it cannot read (a `DateField` over a `TimeField` or `DateTimeField`
  column, a `TimeField` over a date column, ...) is refused at schema build instead of answering a masked error or
  storing midnight
- [ ] 669. CHANGELOG entry for item 577: a `SerializerMutation` save refused over a `blank=True, null=False` column the
  input left out, or a declared `allow_null` field set to `None`, answers that column's field-keyed `null` error
  instead of the `"__all__"` `constraint` error, as the model and `ModelForm` flavors do
- [ ] 667. CHANGELOG entry for item 628: a many-to-many filter leaf (forward or reverse, raw key or Relay GlobalID)
  whose through model's foreign key onto the target has a non-pk `to_field` matches by the target's primary key, as
  its wire type says; it matched the `to_field` column and returned the wrong rows
- [ ] 665. CHANGELOG entry for item 540: a serializer-flavor datetime DRF cannot place in the configured zone (a naive
  value near year 1 or 9999 under a non-UTC `TIME_ZONE`, an aware out-of-range one under `USE_TZ=False`) answers DRF's
  field-keyed `overflow` error instead of the masked top-level error
- [ ] 664. CHANGELOG entry for item 587: a lazy translation string as FilterSet / OrderSet `Meta.exclude` or OrderSet
  `Meta.fields` is refused at class creation like a bare string (it excluded by substring, excluded nothing, or was
  expanded per character); a lazy `"__all__"` stays the shorthand
- [ ] 660. CHANGELOG entry for items 392, 393, 394: the queryset seal admits a `TextChoices` / `StrEnum` where-node
  connector, seals a `QuerySet` as a pending deferred-filter value on Django 6.1 as on 5.2, and refuses a deferred
  filter nested too deeply, or a non-text model `db_table`, as a typed defect instead of a raw `RecursionError` /
  `TypeError`
- [ ] 658. CHANGELOG entry for item 389: on PostgreSQL an `ArrayField` filter element of datetimes or times whose UTC
  offset the server refuses (16:00 or more, or a fraction of a second, per binding mode) is now the coded
  `FILTER_INVALID` instead of a masked error
- [ ] 651. CHANGELOG entry for items 385, 386: a filter `in` / `range` value over a `year` / `iso_year` transform past
  the database's integer range, and a `DurationField` filter value past 64 bits of microseconds (SQLite, MySQL), are
  now the coded `FILTER_INVALID` instead of a masked error
- [ ] 649. CHANGELOG entry for items 384, 388, 398: a declared filter whose value kind differs from its column (a
  `date` on a `DateTimeField`, a `datetime` on a `DateField` or through `__date`) out of the database's range is now the
  coded `FILTER_INVALID`; a class-level `filter()` override is never run to validate a value; a class-level
  `GlobalIDFilter.filter` override's lone-surrogate value is `FILTER_INVALID`
- [ ] 648. CHANGELOG entry for item 462: on a reverse relation declared with its own `related_query_name`, the optimizer
  now keeps a consumer `Prefetch` and a related type's `get_queryset` in charge of the joined row, plans a prefetch
  beneath that relation's JOIN, and accepts a hinted `Prefetch` spelled by accessor beneath a JOIN
- [ ] 647. CHANGELOG entry for item 460: a `Meta.optimizer_hints` `OptimizerHint.prefetch(Prefetch(...))` without
  `to_attr` whose queryset is over another model than the relation's target (or a proxy of it) now fails the type build
  with a `ConfigurationError` instead of serving rows the target type refuses at execution
- [ ] 633. CHANGELOG entry for item 575: a `DjangoModelFormMutation` create whose form binds a single-value field
  over an `ArrayField` (or a `MultipleChoiceField` over a single-value column) logs the shape warning at schema
  build, as an update does, without the update's advice on the omitted field's initial value
- [ ] 632. CHANGELOG entry for item 564: four error messages drop their release number. The `RelatedFilter`
  `lookups=` error names the target FilterSet's `Meta.fields`; `Meta.connection`'s unknown-sub-key error and the
  router's missing-`django_application` hint keep their text without it; `decode_global_id`'s refusal names the
  candidate strategy's own reason (it decodes only a model-label or only a type-name payload, or is encode-only)
  instead of a callable / custom note on every rejection
- [ ] 605. CHANGELOG entry for item 604: a Relay type whose `NodeID` is a non-pk column (`house_code:
  relay.NodeID[str]`) answers an `id` selection from the row the page, join or prefetch loads (one statement
  where it cost one more per row), and the async executor no longer fails that `id` with
  `SynchronousOnlyOperation`
- [ ] 602. CHANGELOG entry for item 598: with `HIDE_FLAT_FILTERS = True` a filter input hides each
  `RelatedFilter` expansion's flat copy under whatever key a `get_filters()` override holds it, and keeps
  every filter the set holds itself, including a `Meta.fields` path spelled under a `RelatedFilter`'s name
  (now published; it had been hidden and, with no nested twin, unreachable); a head mixing the set's own
  lookup with copies keeps only its own lookups
- [ ] 600. CHANGELOG entry for item 599: a FilterSet's `get_filters()` override is now its filter table
  everywhere (own input, direct construction, nested branch, flat copies, cycles): a filter it adds filters
  where it was published and ignored, a key it renames or removes is gone from every spelling, and a cycle
  member's override reshapes what it contributes. A parent `Meta.fields` key that a `RelatedFilter` expansion
  copy also takes is now deferred like every flat copy, so an absent required child filter under that key no
  longer answers `FILTER_INVALID` on an unrelated request
- [ ] 644. CHANGELOG entry for item 374: a declared `django_filters.NumericRangeFilter`, or any one-value filter whose
  widget reads other form-data keys (a `MultiWidget` on a `CharFilter`, a consumer `Filter` over a `MultiValueField`),
  now fails the schema build with a `ConfigurationError` instead of publishing an input whose value was ignored
- [ ] 595. CHANGELOG entry for item 640: a flat filter field copied from a child set's declared filter through
  a `RelatedFilter` whose attribute differs from its `field_name` (`inSeriesHandle` over `in_series =
  RelatedFilter(..., field_name="series")`) now fires the branch gate and the child filter's own gate its
  nested spelling fires; such a query a denying `check_*_permission` refused only when nested is now refused
  flat too
- [ ] 642. CHANGELOG entry for item 515: a declared `MultipleChoiceFilter` / `TypedMultipleChoiceFilter` /
  `AllValuesMultipleFilter` publishes `exact: [<column type>!]` (it published a scalar and answered every wire value
  with `FILTER_INVALID` "Enter a list of values."); `apply_sync` with a non-list for one raises `ConfigurationError`
  where it answered `FILTER_INVALID`
- [ ] 539. CHANGELOG entry for item 519: a served `FilterSet` filter that cannot be deep-copied (a `method=` bound
  to an object holding a lock or a cache handler, such an object in `extra`) fails the schema build with a
  `ConfigurationError` naming the set and attribute; a `ListFilter(method=...)` of that kind built and failed every
  filtered request with a raw `TypeError`
- [ ] 533. CHANGELOG entry for item 558: an `OrderSet` honours `Meta.exclude` (it was accepted and ignored), so a
  set declaring it publishes fewer `orderBy` keys: a model-backed set of `RelatedOrder` branches only with `exclude`
  now also sweeps the model's columns, and a model-less one with `exclude` raises `ConfigurationError`
- [ ] 532. CHANGELOG entry for item 591: on PostgreSQL under Django 6.1, an id or relation filter value for a
  `DecimalField` with no `max_digits` past numeric's format (`"1e1000000"`) names no row instead of a masked error
- [ ] 528. CHANGELOG entry for item 556: on PostgreSQL through psycopg 3 an `ArrayField` write whose list psycopg
  cannot dump as a whole (an `ArrayField(TimeField)` list such as `[naive, aware]`) is the field's `invalid`
  `FieldError` instead of a masked error, on every write flavor
- [ ] 526. CHANGELOG entry for item 512: a declared `ListFilter` / `ArrayFilter` under DRF's `DjangoFilterBackend`
  (or any raw form data) reads `?name=a,b` as a list and `?name=` as no constraint, as the generated `in` does,
  where every value answered a 500; the generated `in`'s raw-form widget also passes a tuple through and
  reads a lazy translation string as text
- [ ] 525. CHANGELOG entry for item 547: a `date` or naive `datetime` a `DateTimeField` column holds (a serializer
  `validate_<field>` hook returning `value.date()` or a naive wall clock, an `ArrayField(DateTimeField)` date
  element) whose default-zone projection the database cannot store is the field's `invalid` `FieldError` instead
  of a masked error
- [ ] 627. CHANGELOG entry for item 511: a raw-key relation filter on a to-many key (forward many-to-many, reverse
  foreign key, reverse many-to-many) whose target type has its own `get_queryset`, or that a `RelatedFilter` walks,
  coerces each key through the target key column: a `Decimal` `NaN` / `Infinity` or an out-of-range aware datetime key
  now matches nothing instead of a masked error, and a target keyed by a one-to-one onto a non-pk `to_field` matches a
  visible key's rows instead of nothing
- [ ] 626. CHANGELOG entry for item 510 (breaking): a declared filter on `pk` or `<relation>__pk` is typed, cleaned
  and range-checked by the column the key stores, as the column's own name is: its leaf moves from `String` to the
  column's scalar, so `pk: {in: ["2"]}` over an integer key is now a GraphQL coercion error, a malformed Decimal or
  UUID value answers `FILTER_INVALID` or a coercion error instead of the masked error, and a `RangeFilter` over a
  multi-table parent link or one-to-one primary key compares its stored column
- [ ] 578. CHANGELOG entry for item 553: a `DjangoModelFormMutation` field whose widget reads several keys is bound
  under them: a `SplitArrayField` over an `ArrayField` and a `SplitDateTimeField` over a `DateTimeField` now write the
  value sent (they answered "This field is required.", or an optional `SplitArrayField` wrote `[]` and an update
  omitting it erased the stored list); a list longer than a `SplitArrayField`'s `size` answers the field's
  `max_length` error instead of being truncated
- [ ] 572. CHANGELOG entry for item 541: on PostgreSQL, a `DjangoModelFormMutation` whose optional single-value form
  field over a `blank=True, null=False` `ArrayField` cleans an empty, `null` or omitted value to `""` now answers that
  column's field-keyed `null` error instead of the masked error (a `null=True` such column answers it too, as a
  nullable non-text choice column already did)
- [ ] 561. CHANGELOG entry for item 399: a flat filter field walking a `RelatedFilter` hop runs its filter body once
  per supplied value (a consumer `method=` or `filter` override ran twice); a supplied value that constrains nothing
  (`""`) now runs the hop target type's `get_queryset` once per request on `apply_sync` too, as on `apply_async`, so
  it raises there what the nested branch and the async path raise (an unregistered hop target or an unresolved
  `RelatedFilter(None, ...)` hop: `ConfigurationError`; an async-only `get_queryset`: the `RuntimeError` naming
  `apply_async`); a projected leaf through an unresolved placeholder hop raises `ConfigurationError` instead of
  `RecursionError`
- [ ] 521. CHANGELOG entry for item 373: a `django_filters.LookupChoiceFilter` on a `FilterSet` the schema serves is
  refused with `ConfigurationError` when the schema is built (no GraphQL input carries its value plus lookup), and
  building the schema no longer writes a cached form field into any class-level declared filter. GOAL.md (the
  `BaseFilterSet` line saying every django-filter primitive carries over unchanged) may want the same qualification.
- [ ] 559. CHANGELOG entry for item 400: a `FilterSet` declaring only `Meta.exclude` now publishes the same sweep as
  `fields = "__all__"`: it gains the primary key filter and loses its forward many-to-many filter keys (declare them in
  a dict `Meta.fields` or through a `RelatedFilter` instead); and a primary key named in `Meta.exclude` is no longer
  added back under `fields = "__all__"`
- [ ] 592. CHANGELOG entry for item 509: a stored row whose value a field validator would refuse (written by
  `objects.create`, `bulk_create`, `QuerySet.update` or before the validator existed) is now found by `node` /
  `nodes`, the GlobalID filter, a generated integer `in` (and its `not`), the raw-pk relation filters and write ids,
  where it answered null, an invalid-id error or no match; a decimal id is read by value (`1.500` names `1.50`), and
  a value the backend cannot bind still names no row.
- [ ] 555. CHANGELOG entry for item 382: on PostgreSQL a filter or write value that is an aware datetime or time whose
  UTC offset the server refuses (16:00 or more; a sub-second offset under client-side binding; a datetime under
  server-side binding never) now answers `FILTER_INVALID` / the field-keyed `FieldError` "Enter a value the database
  can represent." instead of the masked error
- [ ] 513. CHANGELOG entry for item 376: a package `RangeFilter`, `ListFilter` or `ArrayFilter` declared on a plain
  `django_filters.FilterSet` (for example under DRF's `DjangoFilterBackend`) cleans each bound or element with its
  column's comparison form field, so a value the column cannot hold is the form's error (a 400 through the backend)
  instead of a database error.
- [ ] 550. CHANGELOG entry for item 423: a `DjangoModelFormMutation` built-in single-value form field (`ChoiceField`,
  `TypedChoiceField`, `CharField`, `IntegerField`, `DecimalField`, ...) over a PostgreSQL `ArrayField` now takes one
  value (a `ChoiceField` over a choice-listing base field takes the element enum) instead of the column's list, which
  its own `clean` refused, so every write through it failed; the form's `clean_<field>` turns it into the list. An
  update build warns once per such field, and the warning for 305's multiple-choice field over a single-value column is
  reworded; the default `SimpleArrayField` and every list-reading form field keep the column's list
- [ ] 548. CHANGELOG entry for item 383: a per-field `"__all__"` on a date, time, number, Boolean or UUID column no
  longer publishes the text-pattern leaves (`iExact`, `contains`, `startsWith`, `endsWith`, `regex` and their
  case-insensitive forms), so a client sending one gets a GraphQL validation error and django-filter form data naming
  one (a `DjangoFilterBackend` query string such as `price__contains=`) is ignored like any unknown key; a pattern
  lookup listed by name on such a column is now a `String` input matched against the backend's text rendering of the
  column, where it was typed by the column (or its choice enum); a column whose filter `Meta.filter_overrides` or a
  project `FILTER_DEFAULTS` supplies is unchanged
- [ ] 590. CHANGELOG entry for item 503 (breaking): `FILTER_INVALID` `extensions.errors` keys carry the field's path
  from the filter root: a leaf inside a nested `RelatedFilter` branch is `<branch>__<leaf>` (equal to the flat copy's
  key), a leaf inside an `and` / `or` / `not` arm is `and_<i>__<leaf>` / `or_<i>__<leaf>` / `not__<leaf>`, composing
  in request order, and a nested non-field error is `<path>____all__`; root-level and flat-copy keys, the message, the
  code and permission denials are unchanged. A project `apply_sync` / `apply_async` override on a `RelatedFilter`
  target that spells out the private keywords must accept `_branch_path`
- [ ] 589. CHANGELOG entry for item 586 (breaking, composite primary keys only): an update input over a model with a
  `CompositePrimaryKey` no longer offers the key's member columns in the model, ModelForm and serializer flavors, so
  re-sending them (even unchanged) is a GraphQL validation error; an update `Meta.fields` naming a member raises the
  row-identity `ConfigurationError`, and an update over a composite model with no non-key column fails at class
  creation ("narrowed the editable column set to empty"); a create still takes every member
- [ ] 588. CHANGELOG entry for item 401: a model-flavor create that leaves out a `blank=True, null=False` column with
  no default now answers that column's field-keyed `null` error (code `null`, "This field cannot be null.") instead
  of the unattributed `__all__` `constraint` error, nothing written; a `save()` that fills the column still writes
- [ ] 546. CHANGELOG entry for item 381: a write input datetime or time the database cannot store (out of the
  backend's range, an aware time on SQLite, an aware stamp PostgreSQL stores but cannot read back) is now the
  field-keyed `FieldError` "Enter a value the database can represent." code `invalid` in every write flavor, nothing
  written, instead of the masked top-level error; DRF's own `overflow` answers are unchanged
- [ ] 504. CHANGELOG entry for item 319 (breaking): a `RelatedFilter`'s flat copy of a child leaf is applied, and is
  on the parent's form, only when the request names it. A child leaf whose absence acts (`required`, a checkbox,
  `empty_value`, `null_value`, a disabled `initial`, a project `filter` that does not skip the empty value) no longer
  constrains or fails every parent request (`{}`, unrelated leaves, the nested spelling, `or` / `not` arms); it acts
  only at the set that declares it and inside an active nested branch. A project `Meta.form.clean` /
  `filter_queryset` that reads an unnamed copy's key must use `.get`
- [ ] 584. CHANGELOG entry for item 429: under `AsyncDjangoGraphQLView` (or `await schema.execute`) a plain sync resolver
  returning a lazy `QuerySet` or `Manager` to a list field answers instead of raising `SynchronousOnlyOperation` (the
  masked "An unexpected error occurred."), and the optimizer builds a sync root's plan in a `sync_to_async` worker;
  code that evaluates a queryset, or calls `apply_sync`, in a plain `def` resolver still runs on the event loop
- [ ] 582. CHANGELOG entry for item 408: a `SerializerMutation` hook may return a mapping keyed by `TextChoices` or
  `StrEnum` members, each read as its exact text; before, any key that was not exactly `str` was a
  `ConfigurationError`. The non-string-key refusal now says "every key must be a string"
- [ ] 544. CHANGELOG entry for item 424: a `DjangoModelFormMutation` whose form carries a prefix (class-level
  `prefix`, `get_form_kwargs` `prefix=`, or a `get_form` binding the package's data to a prefixed form) is now bound
  under it, so the form reads every value the client sent and an explicit `null` or a required-file clear is answered
  as on an unprefixed form; before, a class-level or `get_form_kwargs` prefix hid every sent value (required fields
  answered `required`, the rest stored defaults with a success payload) and those two checks never fired on any
  prefixed form
- [ ] 581. CHANGELOG entry for item 410: deleting an attribute of a sealed mutation `Meta` snapshot raises a
  `ConfigurationError` that no longer calls the configuration immutable; the existing CHANGELOG bullet saying "the
  sealed authorization record cannot be edited after the schema is built" makes the same absolute claim and may want
  the same narrowing
- [ ] 430. CHANGELOG entry for item 323: inside a `get_queryset` hook, `apply_cascade_permissions` /
  `aapply_cascade_permissions` now return the queryset's own `QuerySet` class (a fresh instance, same model and row
  type), so project methods chain after the cascade; the permission filter is still applied on a framework-owned plain
  rebuild, and attributes set outside Django's constructor arguments are not carried
- [ ] 396. CHANGELOG entry for item 313: a database router answering a `TextChoices` / `StrEnum` alias now routes an
  `orderBy` read instead of raising `ConfigurationError` ("an alias must be a string")
- [ ] 395. CHANGELOG entry for item 312: a `TextChoices` / `StrEnum` member used as SQL text in a hook's or consumer
  `Prefetch` queryset (`RawSQL(...)`, `Func(function=...)`, a combined expression's operator, a `Meta.db_table`, a JSON
  lookup's mapping key) is now served instead of refused with `ConfigurationError` ("cannot be sealed")
- [ ] 391. CHANGELOG entry for item 190: a temporal filter value the queryset's database cannot bind (on SQLite, MySQL
  and Oracle an aware datetime outside years 1..9999 once projected, any aware datetime when `USE_TZ` is false, an aware
  time; on every backend a `year` / `iso_year` bound outside 1..9999) now answers `FILTER_INVALID` keyed to its filter
  instead of the uncoded "An unexpected error occurred."
- [ ] 426. CHANGELOG entry for item 326: a Django `ValidationError` raised at save time on the primary key behind a
  serializer field with `source="pk"` (or a field named `pk`, or a multi-table child's parent link) is now keyed to
  that input's wire name instead of the model's primary-key name
- [ ] 425. CHANGELOG entry for item 305: a ModelForm `MultipleChoiceField` / `TypedMultipleChoiceField` over a
  single-value column that lists no choices now types as a list (`String` -> `[String!]`), so an input that sent a
  comma string (e.g. a `django_filters.widgets.CSVWidget` field) must send a list; an update build warns that an
  omitted such field binds the form's initial, which the form must present as a list
- [ ] 463. CHANGELOG entry for items 379 and 380: a consumer `Prefetch(queryset=...)` (from a `get_queryset` hook or a
  resolver) now owns its path on a forward relation (the optimizer no longer joins over it, so its filter and
  annotations apply) and onto a target type with its own `get_queryset` hook (sealed through that hook in one query
  instead of one query per parent)
- [ ] 352. CHANGELOG entry for item 343: on Django 6.1, a `get_queryset` hook or default manager returning
  `.fetch_mode(FETCH_PEERS)` or `.fetch_mode(FETCH_RAISE)` keeps that mode through the visibility seal (root lists,
  connections, nested relations, prefetch children, `node(id:)` and `nodes(ids:)`, the mutation locate), so lazy loads
  batch or raise as the project set; a fetch mode object other than Django's three is refused as an unsealable queryset
- [ ] 350. CHANGELOG entry for item 340: a `DjangoModelFormMutation` whose `ModelForm` declares a relation field with a
  class-level queryset over another model than its column's (neither the target nor a subclass) is refused at schema
  build with `ConfigurationError`, when the form keeps Django's `__init__` / `order_fields`, the mutation keeps the
  default `get_form`, and every write binds the field (any update, a create whose input requires it), instead of
  failing every such request
- [ ] 344. CHANGELOG entry for item 304: a queryset carrying a selected annotation (`Count`, `Sum`, `F() + 1`,
  `Value`, `Case`, `Subquery`, ...) whose query already fetched rows, itself or through a clone, is served by every
  visibility seal instead of being refused as "binds a function bound value" (a consumer `Prefetch` with an
  annotation, an evaluated project queryset class, a `get_queryset` hook that fetched before returning); an evaluated
  `FilterSet` / `OrderSet` `apply_*` result is refused as evaluated
- [ ] 342. CHANGELOG entry for item 303: a `DjangoMutation` write validates every uniqueness and constraint check a
  provided field joins, including declarations inherited by a proxy or multi-table child, conditional / expression
  `UniqueConstraint`s, `CheckConstraint`s and `unique_for_date` / `_month` / `_year`, answering Django's own error in
  the `FieldError` envelope instead of the generic `constraint` error (or a silent `unique_for_*` duplicate); an
  unprovided column is no longer field-validated; a `ModelForm` `to_field_name` unique through the target's parent
  builds.
- [ ] 341. CHANGELOG entry for item 295: a `ModelForm` field named after a model column but of another kind (a
  `ModelChoiceField` / `ModelMultipleChoiceField` over a non-relation column or a relation of the other cardinality, a
  file field over a non-file column, a scalar field over a file column) is refused at schema build with
  `ConfigurationError` naming both kinds, on every field the operation binds (an update binds every declared field),
  instead of writing the chosen row's `str()`, a row the type hides included, or dropping the value; a field rendered
  with a `forms.FileInput` is a file field, so a column-less one is an `Upload` input; a scalar field over a relation
  column is unchanged
- [ ] 325. CHANGELOG entry for item 163: a `DjangoType.get_queryset` hook receives an instance of the source's own
  `QuerySet` class (the default manager's, e.g. `as_manager()` / `Manager.from_queryset`), so a project `QuerySet`
  method is callable inside the hook; the hook's return is still rebuilt into a plain `QuerySet`
- [ ] 322. CHANGELOG entry for item 276: a `SerializerMutation` field whose kind disagrees with the model column it
  writes (a relation or file field over a scalar column, anything but a `FileField` over a file column, a relation over
  a scalar primary key's `pk` alias) is refused at schema build with `ConfigurationError` naming both kinds, instead of
  building as the column's kind and failing every write with "An unexpected error occurred"; a relation over a text
  primary key's `pk` alias no longer stores the related row's `str()` as the key
- [ ] 320. CHANGELOG entry for item 290: a GlobalID filter into a type whose `relay.NodeID[...]` names a
  non-primary-key column compares that column on the type's own `id` key and through every relation (forward,
  `to_field`, to-many), so the id the server emits matches its row and an id no row carries matches nothing; a node id
  that column cannot hold answers `GLOBALID_INVALID` ("... not a valid <Model> id value"); a `relay.NodeID` over a
  `get_queryset` annotation compares on the type's own rows and through a `RelatedFilter` hop. A flat leaf through a
  `RelatedFilter` onto a filter over a target-type annotation no longer fails with an unexpected error
- [ ] 317. CHANGELOG entry for item 269: a `Filter` subclass that stores its own `filter` on the instance now works
  reached through a `RelatedFilter` (flat, projected and nested) and beside one, runs inside its own filter set, and is
  never negated by the package under `exclude=True`; a GlobalID filter holding its own `filter` refuses unstorable text
  with `FILTER_INVALID` (before: a masked error, or `GLOBALID_INVALID` when its `filter` delegated to the decode)
- [ ] 315. CHANGELOG entry for item 160: a declared `RangeFilter` given only `start` (or only `end`, or the other side
  `null`) filters `>= start` (`<= end`) instead of matching no row, and a range with neither bound filters nothing
  (two bounds: entry 848)
- [ ] 309. CHANGELOG entry for items 291 and 292: a `DjangoModelFormMutation` whose bound relation field disagrees with
  the field the input decodes against (an `__init__` or `get_form` override changing `to_field_name`, or a queryset over
  another model) raises `ConfigurationError` before validation instead of linking whichever row the bound key names; a
  relation `to_field_name` must be `pk` or a column unique on its own, refused at schema build instead of
  `MultipleObjectsReturned` or linking every row sharing the key
- [ ] 311. CHANGELOG entry for item 294: a `get_queryset` hook, manager or raw-list resolver naming a `TextChoices` /
  `StrEnum` member as an annotation or alias name, an `extra(select=)` key, a `FilteredRelation` alias, a `using()`
  alias, a `values()` field or a prefetch lookup / `to_attr` is served like its exact text instead of a visibility-seal
  `ConfigurationError`
- [ ] 310. CHANGELOG entry for items 271 and 272: a `get_queryset` hook using `extra(where=[...])` without `params=`, or
  a `TextChoices` / `StrEnum` member in `order_by` / `distinct`, `extra(order_by=, tables=, where=)` or as a raw-SQL
  parameter, is served as Django serves it instead of a visibility-seal `ConfigurationError`
- [ ] 308. CHANGELOG entry for item 241: under `ResourcePolicy` a document repeating an input-object field name
  (directly, through a fragment spread or in a variable default) is charged for every spelled occurrence, so an
  over-budget one gets the resource rejection (`max_input_nodes` / `max_container_width`) instead of reaching validation
  with the repeated subtrees uncharged; a within-budget one still gets graphql-core's "only one input field" error
- [ ] 293. CHANGELOG entry for item 137: in `DjangoModelFormMutation` and `SerializerMutation` a relation id naming a
  visible row whose `to_field` key is `NULL` is the relation error instead of silently storing `NULL` (required
  relations and many-to-many give that error instead of a field, constraint or raw error); a form `ModelChoiceField`
  whose `to_field_name` is not `pk` or a concrete field of its target is refused at schema build on any field the
  operation binds, instead of linking the row whose pk collides
- [ ] 289. CHANGELOG entry for item 133: write inputs (model, ModelForm, serializer) into a non-Relay or unregistered
  target whose primary key is a one-to-one key or a multi-table-inheritance parent link now build, typed from the column
  that key stores (0.0.14 refused the schema build); an id past that column's range on `node`, an update `id`, a relation
  id or a filter is not-found / invalid instead of an unexpected error; GraphQL type names are unchanged
- [ ] 288. CHANGELOG entry for item 285: an update or delete whose row a concurrent transaction deleted before its
  validation finished (`Meta.select_for_update = False` or no `FOR UPDATE`) is the `conflict` error instead of a field
  error about the vanished data or a masked `DoesNotExist` (serializer); a failed update / delete runs one more query
- [ ] 287. CHANGELOG entry for item 132: a `SerializerMutation` narrowed by `Meta.fields` / `exclude` /
  `optional_fields` / `nested_fields` that keeps a relation to a `Meta.interfaces = (relay.Node,)` type builds (0.0.14
  failed the schema build, or after a rebuild served a stale `Int` relation id), and a serializer relation target may be
  declared after the root `Mutation`; GraphQL type names are unchanged
- [ ] 286. CHANGELOG entry for item 282: an update whose row a concurrent transaction deleted (`Meta.select_for_update =
  False` or no `FOR UPDATE`) is the `conflict` error on every flavor instead of a re-inserted row reported as updated
  (ModelForm; model over a multi-table row) or a masked `ConfigurationError` (serializer); a ModelForm update now calls
  the form's `save(commit=False)` (work an override does only when committing does not run), and the model's `save()`
  receives `force_update` (plus `update_fields` on a multi-table row) and must pass keyword arguments through
- [ ] 283. CHANGELOG entry for item 274: a create naming a client-assigned primary key (model, register, ModelForm)
  saves with `force_insert`, so a row committed concurrently under that key is the `__all__` `constraint` error instead
  of being overwritten; a model `save()` override receives `force_insert` there, and a ModelForm `save()` override is
  called with `commit=False` (work it does only when committing does not run), as under Django's admin
- [ ] 280. CHANGELOG entry for item 111: a `SerializerMutation` field `PrimaryKeyRelatedField(queryset=...)` over a
  `GenericForeignKey` now builds and writes the queryset's model (0.0.14 failed the schema build)
- [ ] 277. CHANGELOG entry for item 109: a `SerializerMutation` relation field bound to the `pk` alias of a relation primary
  key (`PrimaryKeyRelatedField(source="pk")` over a one-to-one or multi-table parent-link key, or DRF's auto-built `pk`
  field there) now raises `ConfigurationError` at schema build for a create input (0.0.14 built it and every create
  answered a masked error); `source="<relation name>"` keeps the GraphQL name
- [ ] 57. CHANGELOG entry for item 11: model, ModelForm, plain-form and register errors, and a `ValidationError` raised
  during a serializer save, now use the input name (`categoryId`, not `category`)
- [ ] 69. CHANGELOG entry for item 1: `Meta.exclude=["parent"]` on a mutation over a `ForeignObject` model now raises
- [ ] 71. CHANGELOG entry for item 59: two `RelatedFilter`s or `RelatedOrder`s naming one relation now raise at class creation, and a
  longer one (`shelf__branch` beside `shelf`) raises at expansion when the shorter branch's target set reaches `branch`
- [ ] 75. CHANGELOG entry for item 72: a `FilterSet` or `OrderSet` shared by an MTI parent and child type now raises at finalize, and
  a concrete type's path through an FK declared to a proxy (`BranchNote.branch`) reads the bound type, not the proxy's type
- [ ] 76. CHANGELOG entry for item 62: a `SerializerMutation` whose serializer declares a flat `ChoiceField` over a grouped-choices
  column binds again (checked against the column's flattened values); a refused value now reads "which does not list it", and a
  serializer field taking a grouped column's read enum is refused with a remedy to declare a flat `ChoiceField` (over an
  `ArrayField` whose `base_field` is grouped, a `MultipleChoiceField` or `ListField(child=ChoiceField)`)
- [ ] 78. CHANGELOG entry for item 65: every single-value lookup on a choice column (`exact`, `iExact`, `contains`, `gt`,
  ...) treats each enum member as a value (`iExact: BLANK`
  matches blank rows only, a `"null"` member matches `"null"`); raw form data and declared `ChoiceFilter`s are unchanged
- [ ] 79. CHANGELOG entry for item 52: connection fields no longer send consumer-source or row-hydration exception text to the
  client; pagination rejections keep their messages and are the new public `PaginationArgumentError`
- [ ] 86. CHANGELOG entry for item 14: an explicit `in: []` on every generated membership lookup matches no rows (integer, text,
  choice, date and every other column type used to return every row); `not: {}` matches every row and `or: [{}, real]` is the real
  arm; a declared `ModelMultipleChoiceFilter` `[]` inside `not` now matches every row; raw `?x__in=` is unchanged
- [ ] 91. CHANGELOG entry for item 43: a serializer `ListField(child=ChoiceField)` publishes a list of the field's generated enum
  (clients send enum names, not strings: `[a]`, `[MEMBER_1]`), and `MultipleChoiceField(allow_blank=True)` accepts `BLANK` as `""`
- [ ] 93. CHANGELOG entry for item 44: a ModelForm mutation over a non-text choice column with `blank=True, null=False` answers
  `null` (or an omitted field with no default) with a field-keyed `null` FieldError instead of "An unexpected error occurred."
- [ ] 96. CHANGELOG entry for item 95: a nested keyset connection over a type whose `get_queryset` or manager orders pages and
  mints cursors under that order, so its cursors now replay on the root connection
- [ ] 98. CHANGELOG entry for item 51: an `OrderSet` over a forward `ForeignObject` orders it by every carrier column (a
  multi-column link no longer errors) and `Meta.fields = "__all__"` publishes the `ForeignObject` leaf
- [ ] 102. CHANGELOG entry for item 99: a connection over a type whose `get_queryset` or manager returns a `.reverse()`d
  queryset pages every row once and its cursors replay, root and nested; the order served is unchanged, an `orderBy:` beside
  such a hook stays inverted (Django `order_by()` semantics)
- [ ] 104. CHANGELOG entry for item 56: a `SerializerMutation` whose serializer has two writable fields writing one model
  field through an alias (`source="category_id"` beside `category`, `source="pk"` beside the pk field) now raises
  `ConfigurationError` at class creation, and again at runtime when `get_fields()` adds the alias
- [ ] 105. CHANGELOG entry for item 80: a connection whose source or model ordering raises (a project `QuerySet` whose `query`
  raises, a related manager on an unusable pk, a non-iterable `Meta.ordering`) is masked with the policy message and a
  `correlationId` instead of a `GraphQLError` naming the exception class
- [ ] 112. CHANGELOG entry for item 103: a `SerializerMutation` whose serializer binds a writable relation field to its
  `attname` (`source="category_id"`, or a `category_id` `PrimaryKeyRelatedField` with no `source`) now raises
  `ConfigurationError` at schema build; bind the relation instead (`source="category"`)
- [ ] 117. CHANGELOG entry for item 116: under `globalid_strategy="type"` with a `NameConverter` that renames object types,
  ids decode by the schema-published type name; `decode_global_id` and `testing.global_id_for` take an optional `schema=`
  (`global_id_for(..., schema=)` emits the published name and raises `ConfigurationError` for a type the schema does not
  publish), and the inherited-closure `type` child emits the published name
- [ ] 118. CHANGELOG entry for item 81: a `DjangoConnection` subclass whose edge class declares its own `CURSOR_PREFIX` pages
  with its own offset cursors and answers a foreign `arrayconnection:` cursor with the cursor error; stock connections are
  unchanged
- [ ] 129. CHANGELOG entry for item 87: a ModelForm mutation whose form declares a choice field narrower than its column
  publishes a generated enum of only the column values the form admits (static choices; callable and `__init__`-assigned
  choices keep the column enum), and a field admitting none of the column's non-empty values, or a `MultipleChoiceField`
  over a single-value choice column, raises `ConfigurationError` at schema build
- [ ] 134. CHANGELOG entry for item 106: a `SerializerMutation` writing a `ForeignKey(to_field=...)` through a declared
  `PrimaryKeyRelatedField` now saves (every non-null create and update was a masked error); a validator, nested write or
  custom `create()` / `update()` that re-points a validated relation's stored key is refused with `ConfigurationError`
- [ ] 136. CHANGELOG entry for item 88: a lone surrogate anywhere in a list or `JSON` input value (an element, a dict key or
  value, any depth) is a field-keyed `invalid` error at decode, keyed to the leaf's dotted path (`tags.1`; a bad dict key to
  the dict); a `JSON` value carrying one is refused on every backend, and a serializer `ListField(child=CharField())` element
  gets the package's message instead of DRF's
- [ ] 138. CHANGELOG entry for item 130: a model `DjangoMutation` or register mutation writing a `ForeignKey(to_field=...)`
  / `OneToOneField(to_field=...)`, or an M2M whose through model keys the target by a `to_field`, stores the key of the row
  its id names (it stored the pk: a wrong row, or a payload error); a visible row whose `to_field` key is `NULL` is the
  relation error
- [ ] 214. CHANGELOG entry for item 131: a `ModelForm` update omitting a declared `ModelChoiceField` without
  `to_field_name` over a `ForeignKey(to_field=...)` / `OneToOneField(to_field=...)` keeps the stored relation (it failed
  "Select a valid choice", or re-linked the row whose pk equals the stored key); an omitted generated relation field no
  longer reads the related row
- [ ] 215. CHANGELOG entry for item 61: through a `RelatedFilter` cycle each filter set publishes the same flat filters
  whichever type is registered first (a flat path ends at the first set it reaches twice); flat filter inputs on cycle
  members grow (fakeshop: +965 flat fields), none is removed
- [ ] 218. CHANGELOG entry for item 63: an offset `after` cursor near `sys.maxsize` serves the empty past-the-end page under
  `first: N`, `last: 0` or no page argument on every source (one index per page size, and on a generator source every
  index past it, raised a masked unexpected error); a page cap of `sys.maxsize` serves its rows with no page argument
- [ ] 223. CHANGELOG entries for items fixed before an entry was filed with each fix (each changes 0.0.14 behaviour;
  confirm each against the tag when writing): 2 (a negative or malformed offset cursor is refused and no longer bypasses
  the page cap), 4 (a filter lookup binds to its own filter when declared and generated names overlap), 5 (a serializer
  list's elements follow the child's `allow_null`), 13 (a consumer `Prefetch` hint over a type whose `get_queryset` hides
  rows is scoped by that hook), 30 and 31 (a flat `RelatedFilter` leaf, and a relation no `RelatedFilter` declares, no
  longer return rows the target type hides), 32 (`orderBy` through a relation no longer sorts by rows the target type
  hides), 34 (a `RelatedFilter` whose target model its relation does not reach raises at expansion), 35 (a serializer
  choice field admitting a value the column's read enum cannot represent raises `ConfigurationError` at build), 36 (a
  serializer `MultipleChoiceField` over a single-value choice column is refused at build), 38 (a `Choices.__empty__` enum
  no longer carries a `_None` member), 58 (a fragment spread is charged against `max_selections`, and only the selected
  operation's walk expands) and 60 (one `OrderSet` on two types is refused when either hides rows)
- [ ] 196. CHANGELOG entries for items 6 (combined querysets served as their pk set), 12 (the deadline message reads
  "before this field reached the database"; login, logout, me and `relay.node()` reject past the deadline; a forward FK
  / one-to-one payload hop past a spent deadline fails and rolls the mutation back, and every later subscription frame's
  relation hop fails once the stream's budget is spent), 50 and 83 (planned `.only()` writers no longer drop selected
  columns), 74 (a consumer `select_related` the selection never reads no longer errors), 15 (a hand-built range filter
  value that is not a `start` / `end` mapping or input object raises `ConfigurationError` instead of filtering nothing),
  16 (a form field basis value whose `__class__` raises is reported as an invalid field in `ConfigurationError`) and 17
  (`register_mutation()` names a protected field declared as a `str` subclass by its value; `DjangoMutationField`
  refuses a class drained by `registry.clear()` even when it compares equal to its redeclaration) and 18
  (`OptimizerHint` prefetch and strategy values, `nested_connection_strategy=`, `NESTED_CONNECTION_STRATEGY` and
  `strictness=` values whose `__class__` raises or claims `str`, and lazy proxies of a strategy or strictness name,
  raise the typed error instead of a raw `RuntimeError` / `TypeError`) and 19 (a kept serializer input field named by a
  non-identifier or a keyword is refused at class creation instead of a raw `SyntaxError` at finalize; serializer hook
  values whose `__class__` raises are typed; lazy proxies and `__class__` spoofs in hook data fail the frozen view
  closed; a non-`str` `context["write_alias"]` is a conflict) and 21-23 (field targets, factory returns, `Meta` values,
  set `Meta.fields`, input and policy helpers whose `__class__` raises or claims a type now raise the typed error
  instead of a raw `RuntimeError` / `TypeError`; `Meta.name` / `Meta.description`, a string-helper input and a
  `SESSION_ENGINE` that is a lazy proxy of a `str` are typed rejections; a lazy proxy of a class as a field target now
  reads "requires a DjangoType class") and 221 (`register_mutation()` refuses a protected field declared as a `str`
  subclass whatever its `__eq__`, and a `REQUIRED_FIELDS` that is not a list or tuple or holds a non-string entry, with
  a `ConfigurationError` naming the model instead of a raw `TypeError` / consumer exception)
- [ ] 232. CHANGELOG entry for item 92: a Django `ValidationError` raised at save time (`Model.save()` / `delete()`,
  signals, `ModelForm.save()`, `perform_mutate`, register's user save) now returns the `FieldError` envelope on the model,
  form and register flavors instead of "An unexpected error occurred." (0.0.14 masked it); whether to mark it BREAKING
  (a client branching on the top-level error sees `errors` instead) is your call
- [ ] 233. CHANGELOG entry for item 66: the nested-connection composite-index advisory (`WARNING` under `DEBUG`) no longer
  recommends an index naming a multi-table-inheritance parent's column (an inherited order or content-type column), now
  advises for orders naming `pk` or a span Django trims to a local column (`shelf__id`), and names an MTI child's
  parent-link column for an `id` order term
- [ ] 238. CHANGELOG entry for item 67: the docs state that a Django `ValidationError` raised at save time is read as naming
  the mutation's own model fields (one level, never a nested path) and that a serializer fails a nested item at save time by
  raising DRF's `ValidationError` in the nested shape (keyed `shelves.<i>.code`); the fakeshop nested-shelves create reports a
  duplicate shelf code at `shelves.<i>.code` instead of the `__all__` constraint error
- [ ] 240. CHANGELOG entry for item 97: `isNull` on a relation key over a forward `ForeignObject` (any link width), its
  reverse or a `GenericRelation` now builds a Boolean null test like a `ForeignKey`'s instead of raising django-filter's
  "unrecognized field type" `AssertionError` at `FilterSet` class creation (0.0.14 raised for every lookup on a
  `ForeignObject` key); under `unknown_field_behavior` WARN / IGNORE the leaf is now built instead of dropped
- [ ] 245. CHANGELOG entry for item 244: a lone surrogate in a text-keyed relation id or update / delete `id` is a
  field-keyed `invalid` error on every mutation flavor (0.0.14 masked it as "An unexpected error occurred.")
- [ ] 251. CHANGELOG entry for item 224: a `str`-subclass `strictness` (a `StrEnum` member) is stored as the plain mode,
  and `FilterSet` / `OrderSet` `Meta.fields` and `FilterSet` `Meta.exclude` accept `str`-subclass names as the fields they
  spell (0.0.14 refused them as "Cannot classify path" / "entries must be field-name strings")
- [ ] 253. CHANGELOG entry for item 100: a nested connection whose target orders at random (`"?"`, `Random()`) is served
  per parent with the optimizer on, as it is without it (0.0.14 raised "Cannot resolve keyword '?'" for `"?"` and
  minted wrong cursors and pageInfo for `Random()`); under `strictness="raise"` it is an unplanned N+1
- [ ] 258. CHANGELOG entry for item 252: a nested connection whose target orders by a relation name pages and mints
  cursors as it does without the optimizer (0.0.14 windowed on the key column while the page was sorted by the related
  model's `Meta.ordering`, and raised for a multi-column `ForeignObject` name); a related `Random()` ordering is served
  per parent; an order naming a one-to-one key whose model declares `Meta.ordering` gains the pk tiebreak
- [ ] 263. CHANGELOG entry for item 259: a flat `RelatedFilter` copy whose form field cleans an absent key to a value that
  filters (a consumer field class, a nonempty `empty_value`) constrains the parent connection as a full copy does (0.0.14
  dropped the constraint when the request did not name the copy); also covers 265 and 268 (a field or `filter` the
  filter's `__init__` set, a child set's own `__init__` at any depth)
- [ ] 264. CHANGELOG entry for item 260: a partial `ModelForm` update omitting a FK whose stored key names no row is that
  field's `invalid_choice` error with nothing written (0.0.14 could link the row whose form key equals the stored key); also covers
  266 and 267 (a stored or supplied single key `""` is that error instead of a clear; an M2M element `""` is decoded
  and visibility-checked)
- [ ] 270. CHANGELOG entry for item 257: a nonzero list-field `offset` over a `Meta.ordering` path ending on a
  many-to-many or generic relation is refused when the target's `Meta.ordering` is random or loops back (0.0.14 served
  the page over a random or erroring order), and served as before when that ordering is stable
- [ ] 273. CHANGELOG entry for item 181: a connection over a `get_queryset` hook or manager `extra(order_by=[...])`
  ordering serves that ordering (made total by the pk tiebreaker, reversed by `.reverse()` and `last:`) on root, keyset
  and nested connections alike (0.0.14 served the pk or `Meta.ordering` order instead, and a keyset hook that also
  called `order_by()` could repeat and skip rows); a keyset target whose extra ordering names no anchorable field gets
  the keyset order error
- [ ] 275. CHANGELOG entry for item 107: a `DjangoModelFormMutation` or `SerializerMutation` update input no longer
  carries a field that writes the primary key (0.0.14 published it and answered a masked error for another row's key),
  update `Meta.fields` naming it raises at class creation, an update whose only field is the key raises "has no fields";
  a `DjangoMutation` create takes a client-assigned key (0.0.14 left it out: a text-key create committed `""`), and a
  `db_default` column is optional on create; input type names move where explicit `fields` now equal or differ from the
  canonical shape (a canonical `<Model>Input` over a client-assigned key gains it); `build_form_inputs` is removed
- [ ] 712. CHANGELOG entry for item 620: a `DjangoModelFormMutation` over a `null=True` column whose form field cleans
  `null` to a value (an `ArrayField`'s `[]`, a checkbox `False`, an `HStoreField`'s `{}`) stores `NULL` for an
  explicit `null` and keeps a stored `NULL` on an update omitting the field, instead of writing that value; a text
  column keeps its `""`
- [ ] 713. CHANGELOG entry for item 621: a `DjangoModelFormMutation` or filter whose `get_form` / `get_form_kwargs`
  hook or form `__init__` rebinds a multi-key widget field's value as text (a `SplitDateTimeField`'s datetime through
  `QueryDict(urlencode(data))`) answers a `ConfigurationError` naming the field's keys before `is_valid()`, with
  nothing written, instead of a raw `AttributeError`; a widget `decompress` answering no list is the same error
  instead of `TypeError`
- [ ] 715. CHANGELOG entry for item 624: a package `RangeFilter` whose `lookup_expr` ends on a transform (`"date"`,
  `"year"`, `"month"`, `"time"`, `"hour"`, a consumer-registered one) applies a lone `start` / `end` through it, so
  an end date keeps that day's later rows and a lone `year` bound filters instead of answering `FILTER_INVALID`; its
  range input type is the shared one for what it compares (`DateRangeInput` for a `"date"` bound, see entry 113), so
  a `range` and a `date` `RangeFilter` over one column no longer collide with a `ConfigurationError`; a lone bound
  under a `lookup_expr` Django cannot walk is refused instead of filtering the column
- [ ] 718. CHANGELOG entry for item 524: a `DjangoModelFormMutation` partial update no longer rewrites a column the
  input omitted with the form field's cleaning of its stored value (a `CharField` stripped stored text, turned a
  stored JSON object or list into its Python text and wrote `""` over a stored `NULL`; a `DateField` subclass over a
  `DateTimeField` wrote midnight); a `blank=True` JSON column storing `{}` or `[]` under the default form field,
  refused with a `null` error, now updates. The form still validates the cleaned value, and a value a hook,
  `clean_<field>`, form `clean()` or model `clean()` sets is still written unless it equals the field's own
  cleaning (write that one in `save()`)
- [ ] 723. CHANGELOG entry for item 527: a declared `ListFilter`, `ArrayFilter` or lone `RangeFilter` bound whose
  `field_name` names a relation cleans each raw value as the target column the relation compares on (its
  `to_field`, else the primary key), as `<relation>__<that column>` does: junk sent through `DjangoFilterBackend` or
  `FilterSet(data=...)` is a form error (400) instead of a 500, and a padded text key matches; a `method=` filter
  still receives its values as sent, and so does a relation whose compared column is an `ArrayField` (Django
  prepares those members when the query compiles). An `ArrayFilter` `in` over an integer column, or a relation compared on one,
  drops overflowing or fractional members as `ListFilter` does
- [ ] 728. CHANGELOG entry for item 530: a decimal PostgreSQL's `numeric` cannot hold (more than 131072 digits before
  the point or 16383 after, or a zero whose written exponent the server refuses) that its column's own validators
  accept is now the field's `invalid` error with nothing written, on every write flavor, instead of a masked
  database error: any such value in a Django 6.1 `DecimalField` without `max_digits`, and a zero with a huge
  exponent in a bounded column. SQLite is unchanged: it stores a decimal as its nearest double
- [ ] 732. CHANGELOG entry for item 537: a `method=` filter whose form field is built only per request
  (`AllValuesMultipleFilter`, or a filter whose `field` reads the bound FilterSet's `model` / `parent`) over a model
  field now builds, typed from that column, instead of being refused at schema build; its form still validates each
  value (`invalid_choice` for a value no row holds) before the method runs. One with no model field is still refused,
  its message now advising a model field
- [ ] 737. CHANGELOG entry for item 538: a declared `ChoiceFilter`, `TypedChoiceFilter`, `MultipleChoiceFilter` or
  `DateRangeFilter` over a choice column whose own choices accept none of the column's (django-filter's date-range
  keys, a disjoint `choices=` list or another column's `Choices` class, no `choices` at all) now raises
  `ConfigurationError` when the schema is built, naming the column, instead of publishing the column's enum and
  answering every value "Select a valid choice". Filter refusal messages name `<FilterSet>.<attr>: <Class> on
  '<field_name>'` instead of the filter object's repr, and the no-`choices` refusal names a transform's output or a
  missing model field where that is what the filter reads
- [ ] 744. CHANGELOG entry for item 673: filtering an integer column with a number past its range (such as
  `-1e1000000` in raw form data or a JSON `where`, or the `Decimal` input of a declared `NumberFilter` over an integer
  annotation) now answers at once from the end the number lies past, where its conversion took seconds of CPU per
  value, or raised `MemoryError` at an exponent like `1e18`. Answers are unchanged; a project's own lookup, a
  `method=` filter and a consumer `filter` override still receive the value as cleaned
- [ ] 747. CHANGELOG entry for item 681: a form or model mutation whose own validation turns a value into one the
  database cannot store (a `clean_<field>`, form or model `clean()` returning an aware datetime for a `DateField`, a
  unique column, a `DurationField` mapped to text) answers that field's "Enter a value the database can represent."
  instead of the masked error. A `SplitDateTimeField` sent (or, on an update omitting it, holding) an aware datetime
  whose wall clock in the current time zone leaves years 1..9999 answers "Enter a value the current time zone can
  represent." on a write and as a filter's `FILTER_INVALID`, instead of the masked `ConfigurationError`. New fakeshop
  mutations: `createScalarSpecimenViaDayInstantForm` / `updateScalarSpecimenViaDayInstantForm`
- [ ] 763. CHANGELOG entry for item 692: a declared `ListFilter` / `ArrayFilter` over an `ArrayField` (reachable by a
  JSON `where` handed to `apply_sync` / `apply_async` or by raw form data) now cleans every member as the innermost
  column, at any depth over an array of arrays under `exact`, `contains`, `contained_by` and `overlap`: a member the
  column cannot hold answers `FILTER_INVALID` with the column's form error, and an integer member past the column's
  range answers `FILTER_INVALID` ("Enter a value the database can represent."), where the database's error surfaced
  before. An `in` over an array column takes each member as one whole array value: a list member is cleaned and applied
  (a flat `[[1, 2]]` was refused), and a member that is no list, `null` and a raw `?name=1,2` included, answers
  `FILTER_INVALID` "Enter a list of values." where the queryset raised `TypeError` or bound the text split into
  characters. Members bind as the cleaned values (an integer leaf as a `Decimal`, a text leaf stripped, a naive datetime
  made aware). The source distribution and wheel now include Django's license (`LICENSE.django`)
- [ ] 765. CHANGELOG entry for item 695: a save-time `IntegrityError` names a `blank=True, null=False` input column's
  `null` error only when the row's own save raised it, or consumer code raised an exception over that refusal: `from`
  it, without `from` (or `from None`) in the handler itself, or a database error raised without `from` by a helper or
  a class context manager's `__exit__` (a consumer's own `IntegrityError` raised over the refusal after its own check
  reads the same way). A non-database exception a helper raises over the refusal without `from` is not read as the
  row's (use `raise ... from`). A refused save consumer code caught and swallowed (the `get_or_create` shape), a
  failure from another model's or row's save, raw SQL or `QuerySet.update()`, a fallback write refused while handling
  the row's refusal (directly or through a helper), and a delete Django's collector refuses there (`ProtectedError`,
  `RestrictedError`) now answer the `"__all__"` `constraint` envelope on the model create, `ModelForm` and serializer
  flavors, where the swallowed row's `null` was answered. On MySQL / Oracle, whose cursor wrappers raise their
  refusals without a cause, a fallback failure consumer code re-raises inside the row's handler (`raise err`,
  `async_to_sync`) still reads as the row's `null`, as before. Through a `ModelForm`, another model's `ValueError` now
  propagates instead of being re-keyed as the row's `null`. A model `save()` that saves a `None` sibling before its
  own save, or writes its own row without sending `pre_save` (`bulk_create([self])`, muted signals), now answers the
  envelope on the model create
- [ ] 769. CHANGELOG entry for item 704: `DjangoModelFormMutation`: an explicit `null`, or a create omitting the
  field, on a `null=True` column whose form field cleans it to a value (a consumer `CharField` / `ChoiceField` /
  `TypedChoiceField` over a numeric, temporal, UUID or JSON column, a checkbox, an `ArrayField`) now stores `NULL`,
  as the model and serializer flavors do, instead of answering "This field cannot be null." or writing the form
  field's empty value; a model `clean()` value is written. On such a create omission a consumer form field's own
  `empty_value` (e.g. `TypedChoiceField(empty_value=0)`) is now replaced by `NULL`; move such a value to the model
  field's `default`. A `""` your own form code sets on such a column now answers that column's `invalid` error
  (Django's message) instead of a `null` error (items 631, 705, 710, 717)
- [ ] 773. CHANGELOG entry for item 708: a declared filter or a `Meta.filter_overrides` selection applied to its
  column with no transform, whose own form and lookup answer no value of that column, now raises `ConfigurationError`
  when the schema is built, where it built before and then failed every request (a masked error or `FILTER_INVALID` on
  every value) or matched every row for every value: a `TimeFilter` on a `DateTimeField` (any lookup), a `UUIDFilter`
  or `DurationFilter` on an integer or decimal column, a `BooleanFilter` on a date, datetime, time or UUID column, a
  temporal filter on an integer or choice column, a consumer CSV or django-filter range filter of those kinds, the
  same through `filter_overrides` or a `RelatedFilter` child. Filter a transform of the column whose output the form
  cleans (`TimeFilter(field_name="occurred_at__time")`), declare a filter class whose form cleans the column's kind
  (`DateTimeFilter`, `NumberFilter`), or read the value in `method=`. Not checked: generated `Meta.fields` leaves,
  `method=` filters, filters overriding `filter`, form fields with their own cleaning, a column converting in its own
  `to_python` / `get_prep_value` (a relation whose target key does), a lookup preparing in its own `get_prep_lookup`;
  validators and a form field's `validate` never run at build
- [ ] 775. CHANGELOG entry for item 709: a `FilterSet` a connection serves (a `DjangoConnectionField`'s `filter:`, a
  Relay type's nested `<relation>Connection`, or any set reached through a `RelatedFilter`) whose leaf resolves to a
  lookup or transform class that is not Django's own (a project `Transform` or `Lookup`, a subclass of a Django
  class, a third-party app's lookup) now raises `ConfigurationError` when the schema is built, naming the set,
  filter, lookup and class, where it built before and every request naming the leaf answered a masked error.
  `Meta.fields` `"__all__"` no longer includes such a lookup class on any set. Remedies: register a Django class
  under the name you want, apply a set no connection serves from your own resolver (`FilterInput[...]` and
  `apply_sync`), or set `Meta.relation_shapes = {"<relation>": "list"}` to drop a nested connection
- [ ] 778. CHANGELOG entry for item 714: a `FilterSet` without `Meta.model` named as a `DjangoType`'s
  `Meta.filterset_class` now raises `ConfigurationError` at `finalize_django_types()`, naming the set, the type and
  its model, where it built a filter input that refused every request. Declare `Meta.model` (with `Meta.fields = []`
  to publish only the declared filters) on the set or a subclass. A model-less set applied from your own resolver
  refuses a leaf filter by naming the missing `Meta.model`, and its `RelatedFilter` branches still apply; a model-less
  related-only `OrderSet` remains a valid `Meta.orderset_class`
- [ ] 781. CHANGELOG entry for items 776 and 774: a declared filter whose `field_name` and `lookup_expr` Django can
  never resolve now raises `ConfigurationError` when its `FilterSet` publishes its filters (at schema build for a set
  a type serves, at first use otherwise), naming the set, the filter, its path and lookup, the part Django refuses and
  the field, where it built before and every request with a value answered "An unexpected error occurred.":
  `NumberFilter(field_name="price__gt")` (a lookup spelled in `field_name`), a `lookup_expr` no field registers
  (`unaccent` without `django.contrib.postgres`), `icontains` on a foreign key or any other relation. Move the lookup to `lookup_expr`, register a project lookup at startup
  (`Field.register_lookup` in `AppConfig.ready`), or read the value in `method=`. `method=` filters, filter
  overrides, queryset annotation and `FilteredRelation` alias paths and names past a relation are unchanged
- [ ] 782. CHANGELOG entry for item 719: a `DjangoModelFormMutation` update through a form with a `disabled` field
  keeps that column's stored value whether the input omits the field or sends a value: a `DateTimeField` /
  `TimeField` under `DateTimeInput`, `TimeInput` or `SplitDateTimeWidget` no longer loses its microseconds, and a sent
  value no longer writes the cleaned initial (stripped text, `""` for a stored `NULL`). An initial your code sets
  (`get_form_kwargs` `initial=`, a form `__init__`, a `get_initial_for_field` override) is still written as the form
  cleans it

- [ ] 785. CHANGELOG entry for item 780: a declared filter on a to-many relation (reverse foreign key, many-to-many,
  `GenericRelation`) with a lookup the relation does not register (`icontains`, `startswith`, `iexact`, `regex`, a
  whole `range`) now raises `ConfigurationError` when its set publishes, where it answered rows matched on the related
  row's key whenever the target type had its own `get_queryset` or a `RelatedFilter` claimed the relation (and a masked
  error otherwise). Spell the related column past the relation instead (`children__id` with `icontains`); the error
  names it. A raw `FilterSet(data=...)` raises Django's own `FieldError` either way, and a model-choice `in` on a
  text-keyed to-many relation raises Django's `TypeError` instead of matching rows by the key's characters
- [ ] 791. CHANGELOG entry for item 784: a `Filter` subclass overriding `filter` on a relation key a flat field walks
  (a reverse foreign key or many-to-many, a key two relations away, a forward key through another relation) now
  receives its declared `field_name`, the value its form cleaned (model instances) and the queryset of its own set, as
  when no hop is walked, and runs once. It received the target key column, primary keys and the related rows, so an
  override reading `value.pk` failed with a masked error, a hardcoded path answered other rows, and a lookup the
  relation refuses (`icontains`) answered rows. A parent it keeps must still reach a visible related row its value
  names, so a row a target type hides still matches nothing; its value names the rows it keeps, and `exclude=True`
  negates. On a forward key, a value naming none of the relation's rows (an empty or absent choice the override reads
  as a default, a value the key's comparison refuses) keeps its earlier answer, as does an `isnull` override; on a
  to-many key such a value runs the override through the relation's visible rows (item 796)
- [ ] 788. CHANGELOG entry for item 720: a `ModelForm` field that reads one value (`CharField`, `ChoiceField`,
  `IntegerField`, `BooleanField`, ...) over a `JSONField` listing no choices is typed by the form field (`String`,
  `Int`, `Boolean`) instead of `JSON`, matching graphene-django and the package's own filters over such a column; a
  decoded object sent to a `CharField` was stored as its Python text (`"{'a': 1}"`), and a form parsing JSON text
  raised `JSONDecodeError`. Clients send text, and a non-string value is GraphQL's coercion error (a wire-type change
  for such inputs). `forms.JSONField`, `MultipleChoiceField`, a bare `forms.Field` and a choice column keep their
  types. An update omitting such a field cleans its initial, the stored Python value, never the text its
  `prepare_value` presents, so the field must clean that Python value
- [ ] 794. CHANGELOG entry for items 721 and 749: a declared filter whose `lookup_expr` continues across a relation
  (`ListFilter(field_name="shelf", lookup_expr="tier__in")`) now answers as `field_name="shelf__tier",
  lookup_expr="in"`: values are typed and cleaned as the crossed column (a raw form answers the form's error, not a
  500), every crossed hop's `get_queryset` scopes the match and its `check_<field>_permission` gates fire (a hidden
  related row no longer matches), a to-many crossing answers valid input, and a GlobalID crossing validates the
  crossed relation's type. Such shapes over a relation key that were refused at schema build now build. The filter's
  own `field_name` / `lookup_expr` and the published input key are unchanged; a class-level `filter` override on a
  column crossing now runs over the crossed hop's visible rows with the walked `field_name` / `lookup_expr`, as it
  does under the joined spelling
- [ ] 798. CHANGELOG entry for item 797: a filter naming a nested `RelatedFilter` branch beside a flat field walking the
  same declared branch, one branch held by several `and` / `or` / `not` arms, or a branch nested two levels deep beside
  its flat spelling (`shelf: { branch: {...} }` with `shelfBranchName`) now runs the branch target type's
  `get_queryset` once per request instead of once per spelling, arm or level, on `apply_sync` and `apply_async`; rows
  and errors are unchanged. A `FilterSet` subclass that overrides `apply_sync` / `apply_async` and is reached as a
  nested branch receives one more private keyword, `_hop_visibility`
- [ ] 802. CHANGELOG entry for item 796: a `Filter` subclass overriding `filter` on a to-many relation key a flat field
  walks (a reverse foreign key or many-to-many, a key two relations away, under a `RelatedFilter` or a target type's
  `get_queryset`) whose value names none of the relation's rows (an empty or absent choice it reads as a default, a
  value the key's comparison skips or refuses) now runs as declared over its own set's queryset, its `field_name` an
  alias of the relation (`<relation>_visible`) joined only to the related rows the request may see (a many-to-many
  through its through rows onto visible targets only) and its `lookup_expr` the lookup its walked path applies. A
  default of model instances, a queryset or one instance, a path continued past the relation (`<field_name>__pk__in`,
  `<field_name>__code`) and a crossing `lookup_expr` (`field_name="shelves", lookup_expr="books"`) answer as unwalked
  where they failed with a masked `TypeError` or `Unsupported lookup`; `<field_name>__isnull=True` answers "no visible
  related row"; a primary key of another model raises Django's own `Must be "Shelf" instance.` where it matched rows by
  coincidence; and an override returning a new queryset for an empty choice keeps every parent, as unwalked. The
  request's visibility reaches the override only through its `field_name`: a relation its own Python names reads every
  related row. A many-to-many whose through key Django names no reverse for (an auto-created self-referential one read
  forward) keeps the earlier key-column fallback
- [ ] 806. CHANGELOG entry for items 724 and 743: raw form data under the package's `FilterSet` (`FilterSet(data=...)`
  `is_valid()` / `errors`, `DjangoFilterBackend`, `FilterView`) now refuses what the GraphQL input refuses, as form
  errors with the same messages, instead of raising the database driver's error: on SQLite and MySQL a duration past 64
  bits of microseconds on every lookup (an `in` member is refused, not dropped), a year comparison past 9999, and a lone
  surrogate or NUL. `DjangoFilterBackend` answers 400 and a strict `FilterView` no rows; a bare `.qs` read of an invalid
  form applies the leaves that cleaned (none once text is refused), as django-filter documents. A GraphQL
  `FILTER_INVALID` payload now carries a form error and a bind refusal together, where it carried only the form error
- [ ] 808. CHANGELOG entry for item 807: a `Filter` subclass overriding `filter` on a to-many relation key a flat field
  walks, on a path starting at a non-null forward key onto a model or a proxy of one (`shelf__alt_branches` on books,
  `branch__shelves` on signage declared against a proxy), whose value names no row of the target, now keeps a parent
  whose first related row is hidden and reads it as having none, as unwalked over the visible rows. It dropped that
  parent: an empty choice read as `<field_name>__isnull=True` missed a book on a hidden shelf. The relation is joined
  round its target when the database enforces the key. A `ForeignObject`, a `db_constraint=False` key, a
  `related_name="+"` key and a key onto a multi-table-inheritance child keep their earlier answers
- [ ] 811. CHANGELOG entry for item 725: a form or serializer mutation writing a value the database cannot store into a
  column under a uniqueness rule (`unique=True`, `unique_together`, a `UniqueConstraint`, conditional and functional
  ones included) now answers the field's `invalid` error ("Enter a value the database can represent.") instead of a
  masked top-level error or a wrong `__all__` constraint violation: on SQLite an aware time, or an aware datetime under
  `USE_TZ = False`, through a `ModelForm`; a duration past 64 bits of microseconds or a `validate_<field>` datetime
  past year 9999 through a `ModelSerializer`; on PostgreSQL a decimal past `numeric`. A serializer's own
  `run_validators` / `validate` no longer runs once a field is refused, as DRF runs none after a field error
- [ ] 812. CHANGELOG entry for item 804: a declared `ListFilter`, `ArrayFilter` or `RangeFilter` over a path only the
  queryset handed to the set resolves (an annotation a resolver or a target type's `get_queryset` adds, a
  `FilteredRelation` alias, a reverse relation's included, or a column past one) now cleans each member and bound as
  that queryset compares it, under the package's `FilterSet` and a plain django-filter one alike. A duration
  annotation's valid values filter instead of raising `'str' object has no attribute 'days'`; junk is the form's own
  error (`Enter a valid duration.`, `Enter a number.`, `Enter a valid date.`; `FILTER_INVALID` over GraphQL) instead of
  a masked `ValueError` or `OverflowError` or the generic bind message; an integer member naming no row drops and an
  integer `range` bound past the column widens or empties the match as the column's does; a `GlobalIDFilter` or key
  primitive naming such a path coerces through the related key. Values now answer as the same column does: a decimal
  member past `1e50` is `FILTER_INVALID` (it was rows `[]`), a text member is stripped, a fractional `year__in` member
  truncates, and a GlobalID node id past the range of a key annotation (`annotate(parent_ref=F("parent"))`) is
  `GLOBALID_INVALID`. The published input stays `String`; a `method=` filter receives values as sent; a set handed no
  queryset still leaves the path to Django
- [ ] 814. CHANGELOG entry for item 726: on SQLite a write whose decimal the database would store as a value the bounded
  `DecimalField` cannot read back (an infinity, such as `1E+309` in `DecimalField(400, 0)`, or a double rounded past
  the column's digits, such as `9999999999999999.9999` in `DecimalField(20, 4)`) is now the field's `invalid` error
  "Enter a value the database can represent." with nothing written, on every mutation flavor, instead of a masked
  server error with the write rolled back; a column with no `max_digits` still stores and reads back `Infinity`
- [ ] 815. CHANGELOG entry for item 810: a serializer mutation now holds every value a DRF uniqueness validator binds in
  a query at every level, a nested writable serializer's items (single, `many=True`, deeper), a plain nested
  `Serializer`'s declared `UniqueValidator`, a constraint's `condition` field and a root serializer-only field validated
  against another model included: a value the database refuses at that bind (on SQLite a duration past 64 bits of
  microseconds or a `validate_<field>` instant past year 9999 in UTC; on PostgreSQL a UTC offset or a decimal past
  `numeric` the server refuses) is the field's `invalid` error ("Enter a value the database can represent.") at its
  nested path, nothing written, instead of a masked top-level error or an aborted transaction. A value the bind survives
  (an aware time, a decimal SQLite stores but cannot read back), a value DRF's validator binds in no query (a missing
  field, an update changing no checked value, a checked `None`) and every nested value no uniqueness validator binds
  stay DRF's and your `create()` / `update()`'s
- [ ] 817. CHANGELOG entry for item 730: a filter declared over a field no `SCALAR_MAP` entry covers (a relation, a
  `GenericForeignKey`, a composite primary key, or a column such as a `DurationField`, a `BinaryField` or a consumer
  field class) is refused at schema build with a message naming the filter as declared and a remedy a `FilterSet` has
  (the relation in `Meta.fields`, a `ModelChoiceFilter` / `ModelMultipleChoiceFilter`, the related column named past it,
  a `RelatedFilter`, the `GenericRelation` or the content type and object id columns, the composite key's own columns,
  or a `SCALAR_MAP` entry for the column's class), instead of the DjangoType advice to add a `SCALAR_MAP` entry or
  exclude the field via `Meta.exclude`. The same declarations are refused as before.
- [ ] 821. CHANGELOG entry for item 734: a filter copied flat from a `RelatedFilter` child set (or a set's own leaf
  walking a relation) now filters bound to the related model it reaches, so one that reads its model while filtering
  (django-filter's `AllValuesMultipleFilter`, a `MultipleChoiceFilter` whose choices read the model field, a custom
  `filter()` re-cleaning its value) answers the nested branch's rows instead of a "Cannot resolve keyword ... into
  field" server error, sync, async and through a raw `FilterSet(...).qs`
- [ ] 825. CHANGELOG entry for item 735: a declared or `Meta.filter_overrides` filter no value of its column can be
  served by is now refused when the schema builds in the remaining shapes: a `DateRangeFilter` inside a CSV `in` (on
  a text column its keys answered a server error) or `range`, a CSV `MultipleChoiceFilter`, a CSV `ChoiceFilter` whose
  keys spell no value of a typed column, and a bare `in` `Filter`, `GenericIPAddressField`, `URLField` or
  `MultipleChoiceField` form on a column it cannot read; before, they built and refused every request. A choice form
  with its own `validate` or `valid_value` is judged as before. Callable, lazy and `QuerySet` `choices`, and
  model-choice forms, are never read when the schema builds, so building runs no query (a choice filter over a choice
  column with `QuerySet` choices no longer queries at build either)
- [ ] 828. CHANGELOG entry for item 738: building the schema no longer evaluates a filter's lazy `choices` (a
  `SimpleLazyObject`, a `QuerySet`, Django's `CallableChoiceIterator`) under a `TypedChoiceFilter`, a
  `TypedMultipleChoiceFilter`, their CSV `in` / `range` forms or a `field_class` naming Django's own choice field, so a
  project whose choices read a table can run `check` and `migrate` on a fresh database again, and each request still
  evaluates them once; a CSV `ChoiceFilter` or `MultipleChoiceFilter` over a column without `choices` whose `choices`
  are a `CallableChoiceIterator` or an iterator no longer raises `TypeError` at schema build
- [ ] 830. CHANGELOG entry for item 739: a list, CSV, typed or choice filter testing `isnull` over an `ArrayField`
  column is still refused when the schema is built, and the error now names `BooleanFilter(lookup_expr="isnull")`,
  which builds a `Boolean` null test; the docs now say that under a `Meta.filter_overrides` list filter a per-field
  `"__all__"` over an `ArrayField` is refused at the first lookup its input cannot type, and that listing `exact`,
  `contains`, `contained_by`, `overlap` (and `isnull`) builds
- [ ] 831. CHANGELOG entry for item 741: a JSON integer literal longer than CPython's integer string conversion
  limit (4300 digits by default) anywhere in a request's JSON (the body, GET `variables` / `extensions`, multipart
  `operations` / `map`) now gets upstream's own 400 "Unable to parse request body as JSON" on both package views
  instead of a server error, and in a WebSocket frame the package consumer's upstream non-JSON refusal (4400 on
  `graphql-transport-ws`, a dropped frame on legacy `graphql-ws`) instead of a 1011 close, whatever
  `APPLY_UPSTREAM_PATCHES` says; `DjangoGraphQLView` and `AsyncDjangoGraphQLView` gain a public `decode_json` override
- [ ] 834. CHANGELOG entry for item 745: a GlobalID filter that a request decodes against a `callable` / `custom`
  strategy type is now refused by `finalize_django_types()` wherever the schema serves it (in a `RelatedFilter` target
  set no type wires, past declared hops, on a re-entry bound to a secondary type), where the schema built and every
  nonempty value answered `GLOBALID_UNVALIDATABLE`; a filter whose value your own code reads (`method=`, a class-level
  `filter` override) is no longer refused, nor a declared re-entry that decodes against a decodable secondary; the
  message names the serving filterset, the request key, the declaring filter and the `RelatedFilter` path; a refused
  leaf's `null` and `[]` requests, which served, go with it
- [ ] 835. CHANGELOG entry for item 746: a filter a `FilterSet.get_filters()` override publishes over the expanded
  `RelatedFilter` surface (added, borrowed, re-keyed or edited in place) is now checked at `finalize_django_types()`
  like a declared one: if a deep copy refuses it (a `method=` bound to an object holding a lock, a lock in `extra`),
  the build raises a `ConfigurationError` naming the set, the published key and the `RelatedFilter` path, where it
  raised an unnamed `TypeError` inside the build or on every filtered request; an in-place edit to a copied
  `RelatedFilter` head or a hidden flat copy is refused too, since django-filter's own constructor copies the whole
  published table; a lock-holding declaration the override removes from the published table now builds
- [ ] 837. CHANGELOG entry for item 750: a `FilterSet` built directly with a request (`DjangoFilterBackend`,
  django-filter's `FilterView`, or your own `FilterSet(data, queryset, request=...)`) now hands each
  `DjangoType.get_queryset` its walked keys, relation keys and logical arms reach an `info` whose `context.request` is
  that request (DRF's `Request` under the backend), so staff and permission holders get the rows they get over GraphQL
  instead of being filtered as anonymous, a hook reading `info.context.request.user` no longer raises, and neither does
  a nested branch inside a logical arm; a set built with no request still passes `None`
- [ ] 842. CHANGELOG entry for items 836 and 793: a `FilterSet` no `DjangoType` names (a plain subclass of a
  served set, or a set used only through `FilterSet(data, queryset, request=...)`, DRF's `DjangoFilterBackend` or
  django-filter's `FilterView`) publishes its filter table at its first construction, so its walked keys
  (`shelf__topic`, `shelf__branch__name`) filter as on the served set instead of being ignored as unknown keys (the
  view answered its unfiltered rows); a declaration the package refuses (an unresolvable lookup, a `GlobalIDFilter`
  over a relation with no identity) now raises `ConfigurationError` at that construction and every later one, where
  a raw set raised Django's own `FieldError` only on requests naming it; an entry assigned to the class's
  `base_filters` before first use is replaced by the published table (override `get_filters()` instead)
- [ ] 845. CHANGELOG entry for items 748 and 751: a `RelatedFilter` head named in raw form data (`DjangoFilterBackend`,
  django-filter's `FilterView`, or your own `FilterSet(data, queryset, request=...)`), such as `shelf=<pk>` or a flat
  copy such as `shelves__books__shelf=<pk>`, now reads its relation through the target type's `get_queryset` and the
  `queryset=` scope of the path above it, as the walked key does, and answers a hidden key with the same "Select a
  valid choice" as a missing one; a `null_label` choice matches a parent with no related row the viewer may see. A
  `RelatedFilter` whose `queryset=` is sliced now answers the rows the slice holds through a walked key or a nested
  branch instead of raising `TypeError`. Narrowings, matching the walked key: built with no request, a named head's
  hooks receive `None`; an async-only target `get_queryset` raises `SyncMisuseError`; a head whose `queryset=` is of
  another model raises `ConfigurationError`
- [ ] 848. CHANGELOG entry for item 316: a `RangeFilter` declared with any lookup other than `range`, including
  django-filter's own spelling `RangeFilter(field_name="price")` with the default `exact`, now compares two bounds as
  a range (`{ exact: { start, end } }`, a declared `gte`, `in` or `iexact` all keep the rows between the bounds), as
  django-filter's `RangeFilter` does; both bounds used to reach the declared lookup as one list, a masked error over
  integer and key columns, `FILTER_INVALID` over decimal, date and datetime, and wrong rows over text and under `in` /
  `iexact`. A `lookup_expr` transform stays on the compared path (`date` compares the day, so an end date keeps a row
  stamped later that day); an integer column applies the bounds as `gte` + `lte`, so a bound past the column widens or
  matches nothing. Raw form data over a relation itself compares the column the relation's values are compared on, so
  a bound past it answers as over `<relation>__id` where it raised an unmasked `OverflowError` or `TypeError`; a raw
  bound past an integer column is held under every declared lookup (`iexact` and `contains` included). The published
  input key is unchanged
- [ ] 850. CHANGELOG entry for item 833: a to-many relation-key `GlobalID` filter (`shelfBooks`, `genresBooks`) on a
  filter set wired to a secondary type now accepts the ids the type registered for the relation's target mints, as it
  does with no scoping hook, instead of refusing every value. This covers a walk that re-enters the set's own table
  through a type's `get_queryset` or a `RelatedFilter` into a set bound to the secondary. A walked `GlobalID` filter
  also reads type names as the executing schema publishes them under a renaming `NameConverter`. A `callable` or
  `custom` secondary on such a set now builds
- [ ] 853. CHANGELOG entry for item 216: a filter set's `RelatedFilter` expansion is capped by
  `DJANGO_STRAWBERRY_FRAMEWORK["MAX_FLAT_FILTERS"]` (default `10_000`, a non-negative int, no off switch; it counts each
  set's net flat-key growth and fails the build with a `ConfigurationError` naming the set, the declaration and the
  path), and `RelatedFilter(..., flat=False)` keeps a declaration's nested branch while copying none of its target's
  filters flat; clients regenerate their schema, a form-data key only the copy registered is ignored, and an own key
  the copy would replace is the set's own filter again, with its own behaviour
- [ ] 856. CHANGELOG entry for item 818: a `RelatedFilter(queryset=...)` branch admits its child rows among the rows
  the queryset holds whatever `distinct()` either side reads: a child filter django-filter runs `distinct()` for
  (`MultipleChoiceFilter`, `AllValuesMultipleFilter`, `ModelMultipleChoiceFilter`, any `distinct=True` filter), a
  target `get_queryset` returning `distinct()` rows, and a `distinct()`, `union()` or `values()` explicit `queryset=`
  used to raise Django's "Cannot combine ..." error, masked over GraphQL and bare from a raw `FilterSet(...).qs`,
  nested, flat, under `not` / `and` / `or` and in raw form. A `queryset=` pinned with `.using()` to an alias the
  request does not read is now refused, as Django refuses a subquery across databases, instead of being read on the
  request's alias
- [ ] 859. CHANGELOG entry for item 849: a flat `GlobalIDFilter` / `GlobalIDMultipleChoiceFilter` declared on a
  re-entry's primary key (`field_name="shelf__books__id"` or `__pk`) on a filter set whose walk a type's
  `get_queryset` scopes now accepts the ids the type registered for the relation's target mints, as the `shelfBooks`
  key and the unscoped spelling do, instead of only the ids of the type the set is bound to. An annotation-held
  `NodeID` there answers `GLOBALID_UNVALIDATABLE`, and a `callable` or `custom` secondary on such a set now builds
- [ ] 861. CHANGELOG entry for item 858: a `GlobalID` relation key into a type whose `relay.NodeID` is an annotation
  its `get_queryset` adds (`series`, `books`, `shelfBooks`; forward or to-many, declared or generated) now compares
  that id over the rows the type answers for, as its trailing-pk spelling (`books__id`) and an `inSeriesId` hop do, in
  the same statement, instead of refusing every value with `GLOBALID_UNVALIDATABLE`; an id of another type now answers
  the type mismatch. A key over rows another type scopes, and one whose class overrides `filter`, still answer
  `GLOBALID_UNVALIDATABLE`
- [ ] 865. CHANGELOG entry for item 716 (and 740): a declared `ListFilter` / `ArrayFilter` whose lookup compares one
  value (django-filter's default `exact`, `gte`, `icontains`, `isnull`, a `year` transform, an array's `len` or index,
  a `Meta.filter_overrides` `ListFilter` for `exact` / `gte`) now raises `ConfigurationError` when its `FilterSet`
  publishes (schema build, or first use of a set no connection serves), naming the Django lookup, instead of answering
  wrong rows or a masked error per request; declare `lookup_expr="in"` / `"range"` / `"<transform>__in"`, or read
  the list in `method=`. `has_keys` / `has_any_keys`, `JSONField`, `RangeField` and `CompositePrimaryKey`
  comparisons, `ArrayField` whole-array lookups and project field classes are unaffected. A `range` `ListFilter` now
  takes exactly two values: one or three answer `FILTER_INVALID` with code `invalid_values`
- [ ] 868. CHANGELOG entry for items 752 and 777: a `RelatedOrder` whose target `OrderSet` is bound to a type of a
  model its relation does not reach (other than a proxy, or a multi-table-inheritance parent or child keyed by the
  same column), or whose `field_name` is not a path of relations, now raises `ConfigurationError` at
  `finalize_django_types()` for every declaration a wired order set reaches, and the target check also runs when a
  resolver applies an unwired set directly. A mismatched target scoped the hop by the wrong type's rows: a related row
  the real type hides could still order its parent, or every term read as missing. An order term ending on a
  `to_field` key whose target set is bound to a multi-table-inheritance parent lacking that column now orders by
  visibility instead of raising `FieldError` on every request
- [ ] 873. CHANGELOG entry for item 860: a `GlobalIDFilter` / `GlobalIDMultipleChoiceFilter` declared as a leaf ending
  on a relation target's primary key (`books__id`, `__pk`), past a declared `RelatedFilter` hop into a filter set no
  `DjangoType` wires, now validates against the type registered for the relation's target and compares the column or
  annotation that type's id carries, as the relation key does, instead of reading the node id alone. An id of another
  type is a type mismatch where it matched rows, an id a column or annotation `NodeID` carries matches where it
  answered `GLOBALID_INVALID`, a right-type id holding the row's primary-key digits over such an id matches nothing,
  and a `callable` / `custom` target behind such a hop is refused at `finalize_django_types()`. A filter set's own
  key, and a hop's flat copy of it, keep reading the node id alone
- [ ] 876. CHANGELOG entry for item 871: a declared `ModelChoiceFilter` / `ModelMultipleChoiceFilter` with a callable
  `queryset=` (`queryset=lambda request: ...`) now builds when its `field_name` ends on a column, as with
  django-filter's `field_name="branch__name", to_field_name="name"`, or on the `pk` alias, typed from the model the
  `field_name` path ends on, where the schema build refused it; `to_field_name="pk"` now means the primary key instead
  of raising `FieldDoesNotExist`; a `to_field_name` naming no column of the model raises `ConfigurationError` naming
  the filter set and filter
- [ ] 878. CHANGELOG entry for item 875: a `ModelChoiceFilter` / `ModelMultipleChoiceFilter` whose `field_name` names
  a `GenericForeignKey` (on the set's model or past a relation, django-filter's CSV wrapper and a
  `Meta.filter_overrides` selection included) is refused with the GlobalID filter's `ConfigurationError` when its set
  publishes its filters (at schema build for a served set, at first use for an unbound one), instead of building and
  answering every request with Django's `FieldError`; a callable or unset `queryset` on such a path is refused in the
  same words. A `method=` filter, a class-level `filter` override and a filter through a `GenericRelation` are
  unchanged
- [ ] 880. CHANGELOG entry for item 756: a `ModelChoiceFilter` / `ModelMultipleChoiceFilter` given no queryset (none
  passed, or a `Meta.filter_overrides` entry with no `extra` returning one) is now refused with `ConfigurationError`
  when its `FilterSet` publishes (at schema build, or at first use for a set no type serves), naming the set, the filter
  and its `field_name`, instead of every request raising Django's `TypeError`. A filter overriding `get_queryset` or
  `field`, a form field class whose own `__init__` supplies the queryset, and a set overriding `__init__`,
  `get_form_class` or `form` are not judged
- [ ] 882. CHANGELOG entry for item 877: a filter running shipped code (`CharFilter`, `NumberFilter`, `BooleanFilter`
  and its `isnull`, list, CSV, range, choice, ...) whose `field_name` ends on a `GenericForeignKey` is refused with a
  `ConfigurationError` when its `FilterSet` publishes its filters, so a set no type serves refuses it at first use (a
  raw construction, `DjangoFilterBackend` and `FilterView` included) instead of failing every request with Django's
  `FieldError`, and a served `isnull` one is refused at schema build. A `method=` filter and a `filter` override are
  unchanged
- [ ] 885. CHANGELOG entry for item 757: root `node(id:)` / `nodes(ids:)` now refuse an id naming a Relay type the
  executing schema does not publish (a registered type no root, relation or `types=` entry reaches, an id another
  schema over the same registry emitted, or a model-label id whose model's primary the schema omits) with
  `GLOBALID_INVALID`, before any query or consumer `resolve_node` / `resolve_nodes` (and before any consumer
  `resolve_id_attr` or `DATABASE_ROUTERS` read routing), where they ran that type's queryset and answered graphql-core's
  uncoded "Abstract type 'Node' must resolve to an Object type at runtime" error for a visible row, or `null`. Such an
  id anywhere in `nodes` fails the whole field; the typed form still reports its wrong-node-type mismatch first
- [ ] 904. CHANGELOG entry for item 883: `node` / `nodes` annotated with a union, a narrower interface or another type
  now refuse an id of a type outside the annotation with `GLOBALID_INVALID` before any query, instead of an uncoded
  engine error after the type's queryset ran (or null for a hidden row); `DjangoSchema` refuses at construction a
  typed `DjangoNodeField(T)` / `DjangoNodesField(T)` whose annotation cannot return `T` or whose `T` it does not
  publish
- [ ] 905. CHANGELOG entry for item 792: a declared filter whose path starts at a `FilteredRelation` alias
  (`vshelf__code`, `ListFilter("vshelf", lookup_expr="in")`) now answers over the rows each relation the alias joins
  lets the viewer see, the alias's condition included, instead of matching through rows the target type's
  `get_queryset` hides; the alias may sit on a type's `get_queryset`, the queryset handed to the set or the set's own
  `filter_queryset`. A condition reading an annotation over a table a filter on the alias joins again (a relation it
  crosses, the alias it starts at, a join Django numbers) is refused with `ConfigurationError` unless every step there
  is a forward key, and so is a `FilteredRelation` whose `relation_name` names no relation, which Django accepts.
  Under `apply_async`, an alias only `filter_queryset` adds raises `SyncMisuseError` at an async-only target hook
- [ ] 907. CHANGELOG entry for item 68 (breaking): filter and order hops, the visibility cascade and single-valued
  relations read a related model's rows as Django's join does: every row, in the class its default manager returns,
  whose own `get_queryset` override contributes only that class there. A filtering or annotating default manager now
  shapes only reads that start at its model (and nested many-side lists and connections); declare what a hop needs,
  row visibility included, in the type's `get_queryset`
- [ ] 908. CHANGELOG entry for item 847: a `ListFilter`, `ArrayFilter` or `RangeFilter` over an annotation a
  `FilterSet.filter_queryset` override adds before calling `super()` now cleans each value as that annotation compares
  it. Junk, a fraction over an integer, an empty range box, an out-of-range decimal or a range list of other than two
  members is now the form's error (`FILTER_INVALID` over GraphQL, a 400 from `DjangoFilterBackend`) instead of an
  unhandled `ValueError`, and a junk list member is no longer silently dropped. `FilterSet.is_valid()` / `errors`
  build `qs` to report it, so a consumer override of either should call `super()`
- [ ] 912. CHANGELOG entry for item 906: a `GlobalIDFilter` / `GlobalIDMultipleChoiceFilter` whose `field_name` starts
  at a `FilteredRelation` alias now decodes against the type registered for the relation the alias joins: an id of
  another type is a type mismatch instead of filtering rows by its number, an encode-only or non-Relay target answers
  `GLOBALID_UNVALIDATABLE` per request, and a bad key under an alias a `filter_queryset` override adds answers
  `GLOBALID_INVALID` instead of a raw error
- [ ] 913. CHANGELOG entry for item 779: a filter path crossing a relation to a name the related type's `get_queryset`
  annotates now answers when the filtered queryset annotates the same name (a self relation such as `parent__twice`
  under an annotating type, a handed annotated queryset, a `filter_queryset` that annotates), where it failed every
  filter of the set with a masked `AttributeError` or cleaned the value as the outer column; undeclared leaves and
  flat copies of declared children answer as their nested spelling
- [ ] 915. CHANGELOG entry for item 866: ordering through a relation keyed by columns other than the related primary
  key (`ForeignKey(to_field=...)`, a forward `ForeignObject`) behind a target type whose `get_queryset` hides rows no
  longer drops rows when the term reads past that relation (`shelf__code`, a second `to_field` hop, a `to_field` onto
  a one-to-one key): a row whose key names no related row stays listed and sorts as missing, as plain `order_by` keeps
  it, and a connection's `totalCount` matches its edges. The fakeshop `ShelfLabelOrderInputType` gains `shelfRow`
- [ ] 917. CHANGELOG entry for item 762: a declared `ListFilter` / `ArrayFilter` `in` over an array of arrays
  (reachable by a JSON `where` handed to `apply_sync` / `apply_async` or by raw form data) holds each member to the
  column's depth: over a numeric leaf a ragged member or one deeper than the column answers `FILTER_INVALID` with the
  leaf's form error ("Enter a number.") where the queryset raised `TypeError`, and a member shallower than the column
  or a leaf beside a row answers `FILTER_INVALID` "Enter a list of values."
- [ ] 918. CHANGELOG entry for item 764: a `SerializerMutation` whose custom `create()` / `update()` saves a proxy or
  multi-table child row of the serializer's model now answers that row's refused `None` column with its field-keyed
  `null` error, where it answered the `"__all__"` constraint envelope, and a returned such row now answers its
  payload, where it was refused as never saved ("never observed being INSERTED/UPDATED"); a `DjangoModelFormMutation`
  whose form `save()` rebinds `form.instance` to such a row answers the same `null`. An update whose `update()` saves
  a multi-table child over the located row is refused as never UPDATED, never answered as `conflict`
- [ ] 919. CHANGELOG entry for item 881: a `FilterSet` filter running shipped code whose `field_name` continues past a
  `GenericForeignKey` (`content_object__name`, `desk__content_object__id`, `tags__content_object__id`, a key a
  multi-table child inherits), or whose `lookup_expr` carries the path onto one, filters by a queryset annotation of
  the path (a type's `get_queryset`, the queryset handed to the set, a `filter_queryset` override); over rows
  annotating none, a request sending a value answers a `ConfigurationError` naming the set, the filter and the key,
  with the annotation as a remedy, where it answered Django's masked `FieldError`. A `MultipleChoiceFilter` whose
  `get_filter_predicate` the consumer overrides, and a `GlobalIDMultipleChoiceFilter` doing so for any lookup but
  `in`, is no longer judged by its path or lookup when its set publishes or applies, and on a key walked through a
  scoped hop it answers rows where it raised `FieldError`; a consumer `get_filter_predicate` or `filter` override on a
  walked relation key decides which rows a value means, a translated choice code included, while each hop's
  visibility still holds, and a to-many predicate that names its relation in its own path reads that relation as
  written
- [ ] 925. CHANGELOG entry for item 795: a `filter` override or `method=` that answers a value with every row it was
  given as a new queryset (`qs.distinct()`, `qs.all()`, `qs.order_by()`, ...) now applies no constraint, as `qs`
  itself and django-filter do. On a leaf walking a relation every parent is kept, a NULL key and a related row the
  target type hides included, with `exclude=True` too and on a forward key two hops long, and a logical arm holding
  only such leaves is the identity (`not` keeps every row, `or` is its other arm)
- [ ] 927. CHANGELOG entry for item 852: a `DjangoConnectionField` or nested `<relation>Connection` over a
  `FilterSet` with a filter of its own flagged `required=True` now answers a request that omits `filter:`, sends
  `filter: null` or leaves its variable unset exactly as it answers `filter: {}`: `FILTER_INVALID` "This field is
  required." where the field refuses an absent value, instead of every row. Such a nested connection is read per
  parent, never from the optimizer's window
- [ ] 931. CHANGELOG entry for item 766: the `ConfigurationError` raised for an active `RelatedFilter` branch, or at
  `finalize_django_types()` for a `RelatedFilter` target with no registered `DjangoType`, cites "spec-027 Decision 8"
  where it cited "spec-027 Decision 8 step 3"
- [ ] 934. CHANGELOG entry for item 783: a package `FilterSet` reads every filter's lazily spelled `field_name` and
  `lookup_expr` (`gettext_lazy`, `SimpleLazyObject`) as the text they render on every path: a lazily named
  `MultipleChoiceFilter`, `ModelMultipleChoiceFilter` or `TypedMultipleChoiceFilter` (or one with a lazy
  `lookup_expr`) answers its plain spelling's rows where it raised `TypeError` (masked over GraphQL) unless a relation
  hop was walked, a `method=` receives the text and a class-level `filter` override reads `self.field_name` as text,
  and a served `RangeFilter` with a lazy `field_name` builds where the schema build raised `TypeError` (item 920); a
  `str` subclass name is kept as declared
- [ ] 936. CHANGELOG entry for item 786: a form mutation's `forms.JSONField` (the default form field of a model
  `JSONField`) stores a JSON string sent as that string, no longer refused or read as the JSON its text spells, stores
  `{}` / `[]` as sent, accepts choice-enum members over a choices `JSONField`, and keeps a stored string on an update
  omitting it; its decoder reads the value as Django's HTML round trip does. A declared filter whose `field_class` is
  `forms.JSONField` (and its CSV `in`, member by member) compares a JSON string as that string, where it was refused,
  read as its text's value or answered with an unexpected error
- [ ] 938. CHANGELOG entry for item 854: a `RelatedFilter(queryset=...)` pinned with `.using()` to a database alias the
  request does not read is refused with a `ConfigurationError` naming the filter and both aliases before the filtered
  queryset is returned, as a target type's `get_queryset` pinned there already was, instead of Django's cross-database
  `ValueError` when the queryset is evaluated; an unpinned or router-routed `queryset=` is unchanged
- [ ] 942. CHANGELOG entry for item 789: a walked `conjoined=True` multiple-choice filter (a `RelatedFilter` hop or a
  target type with its own `get_queryset`) keeps a parent whose visible related rows meet each value, as django-filter
  does, where one related row had to meet them all; with `exclude=True` it drops a parent any value meets; a
  relation-key override receives `conjoined` off with `exclude` when negated
- [ ] 947. CHANGELOG entry for item 832: a flat filter key into a `RelatedFilter` set over a multi-table-inheritance
  child of the relation's target (`venueFaults`, a class-level `filter` override on such a branch, a raw `FilterSet.qs`
  of such a set) answers the child's rows as the nested spelling does, where it raised Django's `FieldError` /
  `FieldDoesNotExist`; the published inputs are unchanged
- [ ] 949. CHANGELOG entry for item 844: a walked declared model-choice or choice filter under `null_label` (forward
  or to-many, by key or `to_field_name`, ending on a related column, a projected copy) answers its null value as the
  relation's or column's null test over the rows the request may see, alone, beside other values, conjoined and under
  `exclude=True`, where it matched nothing, dropped the null half, raised `TypeError` or excluded nothing
- [ ] 952. CHANGELOG entry for item 864: a `method=` filter or a class-level `filter` override over a PostgreSQL
  `ArrayField` column builds an input typed by the column's elements on every filter kind (a list of elements whatever
  its `lookup_expr`, one element, the element choices' enum, element range bounds) instead of being refused by its
  lookup name, and an override's `in` list and a package `RangeFilter`'s bounds are cleaned as elements, so the code
  receives the values the input carries (an override delegating to `super().filter` with `in` over the array now
  builds and sends elements to the lookup)
- [ ] 954. CHANGELOG entry for item 953: `node(id:)` (`DjangoNodeField`) holds a consumer `resolve_nodes` override to
  the return contract `nodes(ids:)` holds it to: a return that is not exactly one row (or `None`) for the id raises the
  named `ConfigurationError` instead of an unknown error (an empty return) or a silently served first row (more than
  one row), and an `async def` override under a synchronous view is refused with a `SyncMisuseError` naming
  `resolve_nodes`, its coroutine closed; a type overriding `resolve_node` keeps it. Documented: a node id names its row
  by the key column's exact value, so an id matching only through a case-insensitive collation (SQLite `NOCASE`, a
  MySQL `_ci` collation, a PostgreSQL nondeterministic collation) is `null` from `node` / `nodes`
- [ ] 958. CHANGELOG entry for item 957: one `DjangoOptimizerExtension` instance installed on several schemas, or
  behind a `DjangoResourcePolicyExtension` factory whose page cap changes per operation, no longer serves a nested
  connection a plan built under another schema's `relay_max_results`, page cap or `NameConverter` ("Unplanned N+1 ...
  planned window unservable" and `data: null` under `strictness="raise"`, per-parent or deferred-column queries
  otherwise): the plan cache keys each plan by the executing schema and the operation's connection cap, so two schemas
  never share a cached plan, even with identical settings
- [ ] 966. CHANGELOG entry for item 964: model and ModelForm mutations answer a `unique_for_date` /
  `unique_for_year` check whose year the active time zone cannot bound (year 9999 west of UTC, year 1 east, on
  backends that store naive datetimes) as the date field's `invalid` error "Enter a date whose whole year the current
  time zone can represent." instead of a masked server error; the bundled `LICENSE.drf` is no longer shipped
- [ ] 967. CHANGELOG entry for item 965: model mutations over a `DurationField` mapped to a text scalar answer text
  past `timedelta`'s range with Django's `overflow` field error, as the form and serializer flavors do, instead of a
  masked server error
- [ ] 980. CHANGELOG entry for item 970: a failure raised by one of a written row's own `pre_save` / `post_save`
  receivers is no longer reported as that row's field-keyed `null` error: a `post_save` receiver connected at startup
  (in `AppConfig.ready()`) that fails after the row's INSERT completed, or a `pre_save` receiver connected during the
  write that fails before it, answers the `"__all__"` `constraint` envelope for an `IntegrityError`, the field-error
  envelope for a `ValidationError`, and propagates any other exception as raised, on `DjangoMutation` creates,
  `DjangoModelFormMutation` and `SerializerMutation`
- [ ] 983. CHANGELOG entry for item 971: `DjangoModelFormMutation`: a nullable foreign key whose form field's own
  cleaning turns `null` into a row now stores `NULL` for an explicit `null` or a create's omission, comparing the row
  by the key the column stores (an integer-keyed target raised a top-level `ValidationError`, a `to_field` target
  stored the fallback row); an update's omitted or `disabled` foreign key keeps its stored value, `NULL` included,
  where the field's own cleaning would rewrite it, so a consumer field that maps every value to one row no longer
  overwrites a stored row through an omitted or disabled field, and one that cleans a stored `NULL` to an unsaved row
  answers ok keeping `NULL` where Django's "save() prohibited" error escaped
- [ ] 986. CHANGELOG entry for item 972: a filter set's name-collision refusal names a change that removes the
  member: a filter a `get_filters()` override publishes names the key to rename or remove in what that override
  returns; a flat copy's lookup names the child set's lookup list however the parent keys it and however deep the
  copy; a generated lookup under a declared head names that head's `Meta.fields` lookup list; a head several sources
  emit (own lookups beside flat copies) names every source's change, and with `HIDE_FLAT_FILTERS` on it no longer
  offers that setting
- [ ] 988. CHANGELOG entry for item 976: a filter form whose `__init__` removes one of the set's filter fields while
  its `clean` (or code after `super().full_clean()`) supplies that name's value now filters as django-filter does, in
  every logical arm and nested set, instead of failing the request with an unexpected error; a value the database
  cannot bind for such a name is refused under `__all__` and leaves `cleaned_data`
- [ ] 990. CHANGELOG entry for item 989: a `get_queryset` hook (or a `FilterSet.apply_*` / `OrderSet.apply_*`
  override, a consumer `resolver=` source, an `apply_cascade_permissions` root, or a hook's `Prefetch` child) that
  keeps rows by comparing a window function now raises `ConfigurationError` on every surface, naming the window and
  the remedy (`queryset.filter(pk__in=<Model.objects ranked>.values("pk"))`). Such hooks were silently wrong on most
  surfaces: `node` / `nodes`, a connection `filter:`, relation keys, related filters, the cascade root, nested
  connections and keyset page 2 exposed hidden rows or dropped visible ones. Answer change: a project whose window
  hook fed only root lists, offset pages, `totalCount`, to-one relations, unoptimized nested lists or default-locked
  mutations, where it answered correctly, now gets the error. A window the hook selects but never compares, and a
  windowed branch of a `union()`, are still served
- [ ] 992. CHANGELOG entry for item 977: a many-to-many whose through model reaches an endpoint by a `ForeignObject`
  is refused with a `ConfigurationError` naming the relation and the through key when a type, a generated filter
  key, a `RelatedFilter` branch or a mutation input over it is declared, and when a filter walk under a target type
  that hides rows correlates a value naming a row; where that walk reads the through rows of visible targets only a
  key of several columns is refused. A through model whose two keys sit on different multi-table-inheritance levels
  is refused with a `ConfigurationError` naming both keys, only where a filter walk under a target type that hides
  rows correlates or joins its through rows in the direction that could not be joined. Each of these was an internal
  `TypeError`, `ValueError` or `FieldError`; everything that answered over either shape answers as before
- [ ] 997. CHANGELOG entry for item 979: a declared `ModelChoiceFilter` / `ModelMultipleChoiceFilter` whose `queryset`
  model does not carry the non-pk field its relation's last join targets (a multi-table-inheritance ancestor of a
  target keyed on a column the child declares) is refused with a `ConfigurationError` when its FilterSet publishes,
  unless its `get_queryset` / `field` or its set's `__init__` / `get_form_class` / `form` supplies the rows. Before, a
  walked request raised an internal `AttributeError` and an unwalked one matched by Django's primary-key fallback
- [ ] 999. CHANGELOG entry for item 974: a generated integer `range` filter over a custom field answering `range` but
  not `gte` or `lte` is refused with `ConfigurationError` when its FilterSet publishes, naming the missing lookup,
  instead of failing every request; the check now asks the `gte` and `lte` the filter applies
- [ ] 1001. CHANGELOG entry for item 996: a `CharFilter` (or other column-valued filter) whose `lookup_expr` crosses a
  relation onto a related column named like its lookup (`CharFilter(field_name="shelf", lookup_expr="exact")` where
  the shelf has a column `exact`) publishes and filters as that column, as Django and django-filter read it, instead
  of being refused at schema build as a relation-key compare. Filters whose value is a related row (GlobalID and
  raw-key relation filters, `ModelChoiceFilter`, `RelatedFilter`) are unchanged
- [ ] 1003. CHANGELOG entry for item 870 (answer change): a walked `ModelMultipleChoiceFilter` on a to-many relation
  key (a `RelatedFilter` on the relation, or a target type whose `get_queryset` hides rows) compares what
  django-filter's own `get_filter_predicate` builds from each cleaned row, its `to_field_name` value against the
  relation's key, as a stock `django_filters.FilterSet` and the unwalked leaf do. Before, it answered the rows whose
  `to_field_name` column equals the sent value: `field_name="issues", to_field_name="number"` now answers the same
  rows walked or not, among the visible ones. A `to_field_name="pk"` on a many-to-many keyed on a `to_field` moves the
  same way, and a column named like a method of the value it holds (`title`) no longer raises when walked. The
  documented column-path idiom (`field_name="branch__name", to_field_name="name"`) is unchanged
- [ ] 1005. CHANGELOG entry for item 1000: beside a related model column literally named `exact` or `isnull`, a
  relation compare read that column instead of the relation. The generated relation key, GlobalID and raw-key
  relation filters, a raw-form `RelatedFilter` head, a framework-generated relation `isNull` (forward, reverse,
  many-to-many, onto a multi-table child or a one-to-one-keyed target, walked or flat, under a `Meta.filter_overrides`
  class running the shipped `filter` too), a walked `null_label` sentinel, a negated `FilteredRelation` alias leaf
  and `apply_cascade_permissions`' nullable-edge disjunct (which leaked rows of a hidden target and dropped unlinked
  rows) now compare the related row or the link columns' null test. A declared `ModelChoiceFilter` still runs
  django-filter's `Filter.filter` and answers what stock django-filter answers, a documented limit
- [ ] 1006. CHANGELOG entry for item 985: when a schema's `NameConverter` names two lookups of one filter operator
  bag alike and one comes from a declaration keyed as the field (`name = CharFilter(...)` beside `Meta.fields =
  {"name": ["icontains"]}`, inherited, or a child set's declaration reached as a flat copy), the `ConfigurationError`
  now says to rename or remove that declaration (on the child set, for a flat copy), where it said to drop the lookup
  from the field's `Meta.fields` lookup list, which removed nothing
- [ ] 1007. CHANGELOG entry for item 956: an update / delete `id` and a relation id name their row by the key
  column's exact value, as `node(id:)` does. Under a case-insensitive collation (SQLite `NOCASE`, a MySQL `_ci`
  collation, a PostgreSQL nondeterministic collation) an id equal to the stored key only through the collation now
  gets the answer an id no row holds: `not_found` on `id` for an update or delete in the model, form and serializer
  flavors, and the relation's `invalid` error for a form's single or many-to-many relation id or a serializer's
  single relation id. Relay ids and raw keys alike, so a hand-typed raw key on a case-insensitive column (`"usd"`
  for a stored `USD`) no longer matches. `GlobalID` filters stay the database's comparison and still match through
  the collation, now documented
- [ ] 1010. CHANGELOG entry for item 993: a many-to-many whose through model inherits (multi-table) from a concrete
  ancestor declaring the through key onto the target, walked in the direction the package serves, no longer fails
  with a raw database error ("ON clause references tables to its right" / "no such column" on SQLite) under a target
  type that hides rows, when a class-level `filter` override reads an empty, null or absent value as `__isnull=True`,
  `=None`, `exclude(__isnull=True)` or `exclude(__pk__in=...)`: the relation view compares the through rows themselves
  with the through rows onto visible targets. Every other through shape builds the same SQL
- [ ] 1012. CHANGELOG entry for item 867: an unresolvable lazy `RelatedOrder` target on an `OrderSet` no type is wired
  to, reached through a wired set, now fails `finalize_django_types()` with the same `ConfigurationError` naming the
  wired set (the import error on `__cause__`) as a direct one, where it raised a bare `ImportError`; a bad target on a
  wired middle set is reported under the first wired set reaching it, as `RelatedFilter` already was
- [ ] 1016. CHANGELOG entry for item 998: a range filter whose field lacks a lookup it applies is refused when its set
  publishes, naming the lookup: the package `RangeFilter` is asked `gte`, `lte` and (unless its bounds compare an
  integer column with no transform) `range` where its bounds compare, plus its declared final lookup; django-filter's
  `RangeFilter` its declared `lookup_expr` and `gte`, `lte`, `range` on its `field_name`. Such a filter built and
  every request failed, and django-filter's leaked Django's `FieldError` from the served schema build; only a custom
  field overriding `get_lookup` (or a relation on several columns) reaches it
- [ ] 1019. CHANGELOG entry for item 994: on PostgreSQL, a nested connection planned under the `lateral` or `auto`
  strategy over a many-to-many whose through model holds one key on a multi-table-inheritance ancestor of the model
  declaring the other pages by the windowed plan, where every request selecting it failed with a "column does not
  exist" database error
- [ ] 1023. CHANGELOG entry for item 1020: optimizer strictness (`"warn"` / `"raise"`) no longer reports an unplanned
  many-to-many or reverse foreign key read that runs no query: a NULL key, and (without a type `get_queryset` hook)
  rows Django serves from a multi-table-inheritance ancestor's prefetch on Django 6.0+; a read whose key column was
  deferred is still reported, before its reload query
- [ ] 1024. CHANGELOG entry for item 1021: a generated model or form mutation input lists its fields in the model's
  column order / the form's field order whatever order `Meta.fields` names them in, so mutations selecting one field
  set share one input with a stable SDL field order (before, the first-imported declaration's order won); the
  generated `RegisterInput` now lists `password` first for the stock `User`. Serializer inputs keep their declared
  order
- [ ] 1026. CHANGELOG entry for item 1022: under the async view or `await schema.execute()`, a generated many-side
  relation whose target type defines `get_queryset` no longer raises `SynchronousOnlyOperation` when building its
  related manager queries (a deferred `to_field` key on a reverse foreign key or many-to-many, a `GenericRelation`
  on an uncached content type), for sync and `async def` hooks alike; optimizer strictness `"raise"` reports a
  many-to-many whose deferred `to_field` key would reload before running any query
- [ ] 1028. CHANGELOG entry for item 1025: under the async view or `await schema.execute()`, a generated
  `<field>Connection` whose parent row deferred the relation's `to_field` key, or whose `GenericRelation` met an
  uncached content type, no longer raises `SynchronousOnlyOperation`: it builds the related manager off the event
  loop, as the list field does; optimizer strictness `"raise"` refuses such an unplanned nested connection before it
  reloads a deferred key, running no query
- [ ] 1030. CHANGELOG entry for item 1027: under the async view or `await schema.execute()`, a `Manager` returned by
  a `DjangoListField` or `DjangoConnectionField` `resolver=`, by a root `DjangoOptimizerExtension` serves, or by a
  `get_queryset` hook is coerced to its queryset off the event loop, so a related manager over a deferred `to_field`
  key, or a project manager whose `get_queryset` queries returned by a resolver or hook, no longer raises
  `SynchronousOnlyOperation` (a model's default manager the package seeds from stays on the loop: docs/README.md
  "Transport")
- [ ] 1032. CHANGELOG entry for item 1031: under `DjangoOptimizerExtension`, a root returning a reverse foreign
  key's related manager (`branch.loans_lent`) or a queryset derived from it no longer runs one extra query per row
  on Django 5.2 and 6.0; on every Django version a selected relation back to the parent is read through its type's
  `get_queryset`, so a parent the hook hides answers `null` instead of being served from the manager's parent
  instance, as `DjangoListField` / `DjangoConnectionField` `resolver=` already answered; under `OptimizerHint.SKIP`
  that relation costs one query per row, and a consumer `prefetch_related` of it runs
- [ ] 1048. CHANGELOG entry for item 1047: a save-time `null` error is named only when the save's own exception is the
  refusal of an empty value the row sent (the database's `NOT NULL`, or a column's own preparation refusing a `""`), and
  every empty column of that row is then named. A column whose own preparation sends a value for `None`
  (django-extensions' `JSONField` sends `"null"`) is never named. On a `ModelForm`, another column's own `ValueError`,
  `ValidationError` or `DataError` raised inside the save propagates or maps as raised instead of naming an empty
  column. A `ValidationError` your `save()` raises over the row's own `IntegrityError` keeps that column's error.
- [ ] 1049. CHANGELOG entry (security, breaking) for item 321: a write refuses a Relay id whose `relay.NodeID` names no
  column (an annotation the type's `get_queryset` adds, or a model property) instead of reading the id's text as a
  primary key, which could update, delete or link the row that key names. An update / delete `id` answers `not_found`, a
  relation id the relation's `invalid` error, on every flavor, before any query; `node(id:)` and the filters are
  unchanged. A property id whose text is the row's own primary key worked on writes before and is refused too
- [ ] 1050. CHANGELOG entry (security) for item 601: a filter added or re-keyed in a `FilterSet.get_filters()` override
  also asks `check_<its own name>_permission`, after the `check_<field_name>_permission` gate it already asked.
  `filters["extra"] = CharFilter(field_name="topic")` asks `check_topic_permission`, then `check_extra_permission`. A
  lookup suffix is not part of the name: `extra__icontains` asks `check_extra_permission`. The own-name gate was never
  called before; a set that defines no such method is unaffected
- [ ] 1051. CHANGELOG entry (breaking) for item 729: a nested filter over a to-many relation takes `some`, `none` or
  `every`, each holding the target's filter input; the branch is typed `<TargetFilterSet>ListRelationInputType`. Wrap each
  nested to-many branch in `some` to keep its rows: `shelves: {code: {exact: "A"}}` becomes `shelves: {some: {code:
  {exact: "A"}}}`. A to-one branch keeps its shape and gains `<relation>IsNull: Boolean`. An empty branch constrains
  nothing: `shelves: {}` is now `shelves: {some: {}}`, `not: {shelves: {}}` is `shelves: {none: {}}` and `branch: {}` is
  `branchIsNull: false`. A to-one query changes meaning with no error: `branch: {}`, or a branch whose filters constrain
  nothing, no longer drops rows without a visible related row. Errors under a to-many branch are keyed with the operator
  (`shelves__some__code`), a set declaring its own `<relation>_is_null` beside that to-one branch fails at schema build,
  each to-many hop spends two levels of `max_depth` / `max_value_depth`, and SQLite refuses a chain of about seven `every`
  hops. The README's "Migrating nested filters" holds the before and after
- [ ] 1055. CHANGELOG entry (breaking) for item 1052: a `get_queryset` hook that adds `distinct("field")` (PostgreSQL's
  `DISTINCT ON`) raises `ConfigurationError` on every surface, naming the fields and the remedy:
  `queryset.filter(pk__in=Model.objects.order_by(...).distinct("field").values("pk"))`. The database picks those rows
  after every filter, so `node` / `nodes`, connection and nested filters, forward relations, keyset pages and nested
  connections could show or match rows the hook hides, and with `Meta.select_for_update = False` a relation-id input could
  link one. A hook that fed only root lists, offset pages, `totalCount`, or updates and deletes answered correctly and now
  gets the error. Plain `distinct()`, a `DISTINCT ON` branch of a `union()`, and one a `resolver=` queryset already carries
  are still served
- [ ] 1056. CHANGELOG entry for item 1053: on PostgreSQL a filter's `not: {...}` or `or: [...]` over an arm of more than
  about 262,000 rows no longer reruns that arm for every row and times out. `not` runs as `NOT EXISTS` and `or` as one
  membership over the arms' union; the rows are unchanged. A `not` over a `method=` filter that slices, ranks, groups,
  combines or uses `DISTINCT ON` still runs as `NOT IN`, and an `or` arm using raw SQL (`extra()`, `RawSQL`) or over a
  composite-key model is still tested on its own. An `or` arm whose raw SQL names the model's table inside a `Func`
  template, a `FilteredRelation` condition or `Meta.ordering` gets slower on a large table: name the column with `F()`
- [ ] 1059. CHANGELOG entry for item 1057: on PostgreSQL `apply_cascade_permissions` over a nullable foreign key no
  longer times out once more than about 262,000 target rows are visible, when the target's hook filters by columns and
  joins alone. The edge runs as an `EXISTS` beside its null test; the rows are unchanged. A hook that cascades, holds
  another query (a permission table's `pk__in`, a correlated or ranked subquery, a `union()`) or returns
  `select_for_update()` rows still runs as an `IN` and keeps the limit. On smaller tables a count can be slower: up to
  about eighteen times where the hook joins other tables (13 to 234 ms), which `jit = off` levels, and up to about six
  times for a filter through a relation into a type whose hook cascades (18 to 110 ms), which it does not; that filter's
  pages are mostly faster, except when nothing matches. A queryset pinned with `.using("default")`, cascaded over such
  `EXISTS` keys alone and then moved with `.using("other")` now answers from `other` instead of raising Django's
  cross-database error

## From dry-0_0_15

- [ ] 101. CHANGELOG entry for item 22: the debug-toolbar middleware and its GraphiQL bridge template are adapted from
  strawberry-graphql-django, itself based on django-graphiql-debug-toolbar; both projects' MIT license texts now ship
  beside the package's (`LICENSE.strawberry-django`, `LICENSE.django-graphiql-debug-toolbar`)
- [ ] 102. CHANGELOG entry for item 5 (spec-052 Slice 2): a Django `GeneratedField` converts, filters, orders, pages
  by cursor and refetches as a `relay.NodeID` like the column its `output_field` describes (nullable when either the
  field or its output field says so; never in a write input), where any type, `FilterSet` or `"__all__"` selecting one
  used to fail to build; a file / image output, an output no conversion publishes and an array output with element
  choices are refused at build, naming the generated field
- [ ] 103. CHANGELOG entry for item 37: under a custom `NameConverter`, form, serializer and `register` mutation
  errors key `field` / `path` to the input field names the executing schema published (the names the client sent),
  nested serializer fields included, as model mutations already did; and on DRF 3.18 a nested list serializer's item
  errors keep their camelCase child keys (`shelves.1.altBranches`, not `shelves.1.alt_branches`) under any converter
- [ ] 104. CHANGELOG entry for item 38: under a custom `NameConverter`, an update / delete mutation's `id` errors
  (`not_found`, `invalid`, `conflict`) key `field` / `path` to the name the schema published for the `id` argument
  (`ID` under an upper-casing converter) instead of the literal `id`, in every model-backed flavor
- [ ] 105. CHANGELOG entry for item 39: under a custom `NameConverter`, a connection's pagination errors (page size,
  offset and keyset cursors, `first` with `last`) and its sliced-source and `filter` / `orderBy` refusals name the
  argument as the schema published it rather than `first` / `last` / `after` / `before`
- [ ] 902. CHANGELOG entry for item 27 (breaking): a choice value spelled `NULL`, `TRUE`, `FALSE` or any other casing
  of `null` / `true` / `false` except all lower case (`Null`, `tRUE`) publishes as that enum member name, where it
  used to publish with a `MEMBER_` prefix (`MEMBER_NULL`); only the exact lower-case `true` / `false` / `null`, which
  GraphQL reserves, keep the prefix, and `True` / `False` / `None` keep their Python-keyword `_` prefix
- [ ] 903. CHANGELOG entry for item 28 (breaking): generated filter, order and mutation input fields are named by the
  schema's naming config, like output fields and arguments, instead of a package camel-casing. Under the default
  config each generated input field now takes the output type's spelling where the package caser differed: an
  underscore before a digit is dropped (`isbn_13` -> `isbn13`, `address_2` -> `address2`, `publisher_2Id` ->
  `publisher2Id`, `editionIsbn_10` -> `editionIsbn10`), the `__x` marker the caser put before a segment following a
  one-letter or upper-case one is gone (`a_b_c` was `aB__xC`, now `aBC`; `URL_name` was `URL__xName`, now
  `URLName`), and a leading underscore is dropped (`_x` was `_x`, now `X`). On fakeshop the derived serializer
  input `PatronProfileSerializerAddress_u2b828be281257a1c0Favorite_ugenre982b97c775a8d68dPartialInput`, whose
  fields include `address_2`, is renamed
  `PatronProfileSerializerAddress_u235621b729422e33eFavorite_ugenre982b97c775a8d68dPartialInput`: a derived
  serializer input type name hashes its fields' names, so it renames with them. Under `auto_camel_case=False` every
  generated input field and lookup is snake case (`i_contains`, `is_null`, `created_date`, `category_id`); a custom
  `NameConverter` names them too. `in`, `and`, `or` and `not` keep those spellings under either `auto_camel_case`
  setting; a converter overriding `get_graphql_name` respells them. Two generated fields the converter names alike
  (`field_2` beside `field2` by default) are refused when the `DjangoSchema` is built, naming the set, model, form or
  serializer and the two members they are generated from and, for a filter or order set, each member's own lever (a
  declaration is renamed or removed, a `Meta.fields` entry dropped, a lookup dropped from its lookup list, a filter a
  `get_filters()` override publishes renamed or removed there, every source of a head that several emit changed); a plain
  `strawberry.Schema` publishes one of the two and drops the other, and a mutation writing through the dropped field
  refuses before any write, naming it. A model column named a Python keyword (`from`) is refused with a
  `ConfigurationError` naming it instead of a raw `SyntaxError`. The helpers `django_strawberry_framework.utils.snake_case` and
  `utils.strings.graphql_camel_name` are removed

## From test-compliance-review

- [ ] 106. CHANGELOG entry: a filter value from the GraphQL input reaches the widgets of the form the `FilterSet`
  actually builds (`Meta.form`, a `get_form_class` override, a consumer widget reading other or several keys such as a
  `SplitDateTimeWidget` range axis), where it used to be written only under the filter's canonical form-data key and
  read as absent; `FilterSet.form` builds that consumer form class and binds the normalized values to its widgets, a
  subclass `__init__` editing or removing a value winning, and a flat copy is named by the keys its widget reads
- [ ] 107. CHANGELOG entry: a `ListConnection` page (the package's offset connections, root and resolved per parent,
  its keyset page, and plain Strawberry `ListConnection` fields) resolves its rows by the Python names `edges` /
  `page_info` were declared under, so a `NameConverter` respelling both, or `auto_camel_case=False` with only
  `page_info { has_next_page }` selected, no longer gets empty `edges` and `hasNextPage: false`; a `__typename`-only
  page reached through a fragment spread named `edges` fetches no rows, and an anonymous inline fragment around `edges`
  no longer raises `AttributeError`
- [ ] 108. CHANGELOG entry: under the async executor a connection selecting only `totalCount`, or only `__typename`, no
  longer fetches its node rows (the package's offset pages and plain Strawberry `ListConnection` fields)
- [ ] 109. CHANGELOG entry: a Strawberry release whose `ListConnection.resolve_connection` signature or source differs
  from the audited ones, or that no longer calls `should_resolve_list_connection_edges`, fails at app load with a
  `RuntimeError` naming the `APPLY_UPSTREAM_PATCHES = {"strawberry": False}` opt-out; that opt-out (decided at app
  load) restores the empty-page and async row-fetch defects of entries 107 and 108 on offset pages
- [ ] 110. CHANGELOG entry: beside entry 101, `FilterSet.form` adapts django-filter's `BaseFilterSet.form` (BSD) and the
  Relay `ListConnection.resolve_connection` replacement adapts Strawberry's (MIT); both license texts now ship beside
  the package's (`LICENSE.django-filter`, `LICENSE.strawberry`)
- [ ] 111. CHANGELOG entry: a `GlobalIDFilter` / `GlobalIDMultipleChoiceFilter` whose `field_name` names a
  `GenericForeignKey` is refused with a `ConfigurationError` naming the set, the filter and the field when the set
  publishes its filters (at schema build for a served set, at first use for one applied unbound), where it used to
  build and then answer every filtered request with the masked error of the `FieldError` Django raises filtering
  through it; a GlobalID filter through a `GenericRelation` is unchanged

## From the 2026-12-03 audit of main

- [ ] 112. CHANGELOG entry: a `DjangoListField` page at `offset > 0` is served over any order that comes from a visible
  source (the active `orderBy` terms or the model's still-effective `Meta.ordering`) and has no random term: a project
  `Func`, a custom transform or lookup, `RawSQL`, raw `extra`, a window, a `Subquery` or an unlisted aggregate, which
  0.0.15 refused as `order_required`; an order Django cannot compile fails with Django's own error, as at offset 0
- [ ] 113. CHANGELOG entry (breaking): a range filter's argument type is a shared `RangeInput[T]` specialisation
  named by its axis (`IntRangeInput`, `DateRangeInput`, `DecimalRangeInput`, ...) instead of a per-set
  `<Set><Stem>RangeInputType`; field, argument and member names are unchanged, a client document naming the old type
  in a variable declaration must use the new one, and a consumer input type of the same name is a duplicate type at
  schema build
- [ ] 114. CHANGELOG entry (breaking): `FilterSet.check_permissions`, `RelatedFilter.bind_filterset`,
  `RelatedOrder.bind_orderset`, `ListFilterMethod` (use `ArrayFilterMethod`) and the `prefix` parameter of
  `OrderSet.get_flat_orders` are removed; the `check_<field>_permission` gates still run, and the metaclass binds each
  related declaration as before

## From the 2026-12-25 spec sweep

- [ ] 1201. CHANGELOG entry: ordering by a to-many path (`orderBy: [{ genres: { name: ASC } }]`) no longer changes the
  rows it orders. Beside a `get_queryset` that counts another relation, rows went missing and counts were wrong; beside
  one that joins the same relation, and in a nested connection back across its own link, the order read only the joined
  row. Each term now reads its `Min` / `Max` in a subquery of its own. A row the hook's own join repeats now stays
  repeated under a to-many order, as under a column order: use `distinct()` or `pk__in` in the hook to return it once.
  Over a link with no database index (a key declared `db_index=False`, the columns of a `ForeignObject`, a generic
  relation's `object_id`) such an order is much slower than before; index the link
- [ ] 1202. CHANGELOG entry: a multi-table child or proxy row answers as its own type under an interface or union. The
  possible type whose model is nearest the row's class now wins; the parent's type won when it was listed first.
  `strawberry.cast` and an interface's own `resolve_type` still decide first. The child type's columns are read off the
  row, so one the resolver deferred with `.only()` now loads per row, and raises under async execution
- [ ] 1203. CHANGELOG entry: a `ModelForm` update no longer rewrites a many-to-many it was not given. An update that
  omitted the field set the members read before the save again, removing any a `post_save` receiver or the form's own
  `save()` had linked. The relation is now written only when the request or the consumer's code gives it a value, as in
  the model and serializer flavors. A declared field over a non-editable many-to-many is no longer emptied by an update
  that omits it, nor is one the form declares `disabled` that Django gives no initial
- [ ] 1204. CHANGELOG entry: overlapping requests that read different databases could be served each other's related
  rows, or fail with a `ValueError`, when they shared a cached optimizer plan or an `OptimizerHint.prefetch(...)`; a
  related queryset read after the prefetch could follow another request's database. With one database, a relation's
  ordered or filtered connection selected beside its list could fail with "changed database routing intent" on a
  threaded server. Each request now runs its own copy of those prefetches
- [ ] 1205. CHANGELOG entry: on Django 5.2 and 6.0, `request.auser()` kept answering the previous user after a
  successful `login` or `logout` mutation when it had been awaited earlier in the request, so an async `get_queryset`
  could filter `login`'s own payload by the wrong user. Both accessors now answer the new actor
- [ ] 1206. CHANGELOG entry (breaking where a relation is annotated with a secondary type): `apply_cascade_permissions`
  asks the type a relation is published as. A relation annotated with a secondary type was narrowed by the primary
  type's `get_queryset`, so a list could fail with "Cannot return null for non-nullable field" or leave out rows whose
  relation is visible. Such a relation now follows the secondary's hook, so a list can hold fewer rows or more than it
  did, with the relation selected or not. That hook now runs inside the cascade and must meet its rules: an `async def`
  one raises `SyncMisuseError`, and one that cascades back raises the cycle error naming it; `fields=` is the way out
  of both. A relation with no such annotation is unchanged
- [ ] 1207. CHANGELOG entry: a one-to-one between a multi-table child and its own parent model (`twin =
  OneToOneField(Place, related_name="twin_of")` on a child of `Place`) answered `twinOf` with the parent row's `id` and
  `name`. The optimizer now prefetches every reverse one-to-one whose JOIN Django misreads, which also ends one query
  per row, and the async error, for a one-to-one onto a sibling child or read off a proxy. A `Prefetch` with a queryset
  of your own on such a relation now decides what is loaded below it, as on any prefetched relation
- [ ] 1208. CHANGELOG entry: an error raised as a generated mutation's transaction commits (a constraint the database
  checks only at commit, an `on_commit` callback) now carries the path of its mutation field, masked or not, and no
  longer drops the errors of the fields before it. A `GraphQLError` such a callback raises keeps its message even when
  it carries an `original_error`, as one raised by a resolver does. The read-only-phase refusal recommends
  `transaction.on_commit(..., using=<alias>, robust=True)`
- [ ] 1209. CHANGELOG entry: the production error policy masks graphql-core's own refusal of a resolved value. A stored
  choice the schema no longer declares, an integer past 32 bits or text for a number was quoted to the client with
  `DEBUG` off
- [ ] 1210. CHANGELOG entry: a relation keeps its rows when its type's `get_queryset` joins the same many-to-many:
  `filter(genres__name="public")` on a book type no longer empties every genre but `public` under the optimizer or
  shows a book under a genre it is not linked to, and a `Count("genres")` in the hook counts every genre, planned or
  per parent, where it counted one. A hook that shows a column of that relation (`annotate(x=F("genres__name"))`)
  repeats a row once per link under a parent, as it does at the root
- [ ] 1211. CHANGELOG entry (breaking for a filter on the `id` of a Relay type over a multi-table child): such a filter
  takes the `GlobalID` the type publishes. It took the parent table's raw key and refused the id the API had just
  returned (with a text key it matched nothing). A client that sends the raw key now gets an error and must send the
  `id` it read; the input type changes to `String`. As on any Relay type, only `exact`, `in` and `isNull` are allowed:
  `gt` or `range` named on that `id` fails `finalize_django_types()`, and so does filtering it on a type whose GlobalID
  strategy is `callable` or `custom`. A filter with `method=`, or one declared on the column
  (`NumberFilter(field_name="id", lookup_expr="gt")` over an integer key), still compares the raw key. A declared
  `GlobalIDFilter` on that `id`, directly or across a relation, keeps working and now refuses another type's id, which
  it used to match by number. A filter set over a parent model, used on a child that has another key, now filters the
  parent's key as a plain column instead of comparing it with the child's id. Types that are not Relay nodes are
  unchanged
- [ ] 1212. CHANGELOG entry: nested connections over rows that repeat (a `get_queryset` join, or a through table
  holding one pair twice) page correctly. A nested `last:` page could lose rows and carry cursors that were too low,
  and a nested keyset page that selects `totalCount` could come back empty with `hasNextPage: true`. Offset pages now
  walk every copy once, and keyset pages serve every distinct row
- [ ] 1213. CHANGELOG entry: a relation with its own resolver and `OptimizerHint.select_related()` lost its join when a
  query selected only the related `id`, so the resolver loaded the relation once per row and failed under async. The
  hint's join now always runs
- [ ] 1214. CHANGELOG entry: a relation declared again with `strawberry.field(...)` options and no resolver (a
  description, permission classes, extensions) skipped the target type's `get_queryset` and the optimizer, failed under
  async, and never answered for a to-many relation. It is now served by the generated resolver with its options kept.
  Such a field may no longer have a `default`
- [ ] 1215. CHANGELOG entry: under a database router that sends reads to a replica and ignores the `instance` hint, a
  mutation whose payload selected a planned relation of a type with no `get_queryset` (a list, a nested connection)
  failed with a `ConfigurationError` and was rolled back. The payload's planned relations are read from the database
  the write runs on, in every write flavor and a delete. A hinted `GenericPrefetch` is read there too
- [ ] 1216. CHANGELOG entry: a `DjangoModelFormMutation` update no longer quotes a stored value the client did not
  send. An omitted field whose stored value the form refuses still blocks the update, with the same field and code, but
  the message reads "The current value" in place of the value ("Select a valid choice. The current value is not one of
  the available choices."), or "Enter a valid value." where it stated the value's length
- [ ] 1217. CHANGELOG entry: a filter over a relation onto the second parent of a multi-table child compares that
  parent's key. It compared the child's own key and kept the wrong rows
- [ ] 1218. CHANGELOG entry: a relation onto a second parent, read off a child of the two-parent model, answers each
  row's own relatives with the optimizer on. Django's prefetch matches it by another key, so it is read once per row;
  select it over the parent link to batch it
- [ ] 1220. CHANGELOG entry: a relation annotated with a type over a proxy of the related model, or over its concrete
  model, serves that type's rows, in the relation's order, and its `get_queryset` runs even where the related model has
  no type. A hooked type over a proxy's concrete model now yields concrete instances
- [ ] 1219. CHANGELOG entry: a nested connection pages the rows of a `Prefetch(..., queryset=...)` your resolver or
  `get_queryset` puts on its relation, as the list beside it and the same connection with `orderBy:` do; it paged every
  row. It is still one query for all parents, started from your queryset. A queryset that is distinct, locking, ordered
  at random, over a proxy, or routed by `.using(...)` onto a type with a `get_queryset` is paged per parent row, and
  `strictness="warn"` or `"raise"` reports it. A plain lookup string and a `Prefetch` with a `to_attr` supply nothing,
  as before
- [ ] 1227. CHANGELOG entry: a default manager that overrides `all()` instead of `get_queryset()` seeds nested rows for
  the request that asked. The plan cache could serve them to a later request
- [ ] 1228. CHANGELOG entry: `apply_cascade_permissions` refuses a `.values()` root with an `annotate(...)` or
  `alias(...)` named like a relation it narrows by. Django read the alias in place of the key, so rows with a hidden
  target could stay
- [ ] 1229. CHANGELOG entry: a typed `DjangoNodeField` that refuses the id of a type the schema does not publish quotes
  the type slot the client sent. For a model-label id it named the unpublished type
- [ ] 1230. CHANGELOG entry (breaking): a serializer relation whose queryset is over another model than the relation's
  target, a proxy or subclass included, is a `ConfigurationError` at schema build. Every write through it was refused
  already
- [ ] 1231. CHANGELOG entry (breaking): a serializer relation bound by a reverse relation's query name is a
  `ConfigurationError` naming the accessor to use; the write dropped it without an error. One bound by a default
  accessor (`repairticket_set`) is checked like any other relation, and a scalar field named like the query name builds
- [ ] 1232. CHANGELOG entry: calling `finalize_django_types()` again is refused for a type whose failed decoration had
  already converted its class; it was published without its resolver-backed fields. Call `registry.clear()` and declare
  the types again
- [ ] 1233. CHANGELOG entry: the docs state three limits. An HTTP subscription keeps its request's user until it ends. A
  serializer create updates a multi-table parent row stored under a client-assigned key, as DRF does. The auth models
  need one fixed read alias
- [ ] 1224. CHANGELOG entry. Breaking: a `DjangoType` that extends another concrete `DjangoType` no longer publishes
  fields its own `Meta` leaves out. A column, relation, connection or key that only the parent's `Meta` generates
  raises `ConfigurationError` at `finalize_django_types()`, naming both types and the field; name the field in the
  child's `Meta.fields`, or move what the types share to a `Meta`-less `DjangoType` base. Fields declared by hand on
  the parent, a base or an interface are still inherited
- [ ] 1221. CHANGELOG entry: a selection along a multi-table parent link reads each row's own columns in a fixed number
  of queries under the optimizer: from the parent to its child (`place { restaurant { ... } }`), a second parent's key
  and the relations read by it were another row's, and a column the two share loaded once per row; from the child to
  its parent (`restaurant { placePtr { ... } }`), the parent loaded once per row
- [ ] 1222. CHANGELOG entry: a column a type publishes without naming it in `Meta.fields`, through an interface or an
  annotation of its own (`branch_id: int`), loads with its row under the optimizer, where it cost one query per row and
  raised `SynchronousOnlyOperation` on the async view
- [ ] 1223. CHANGELOG entry: a `GenericForeignKey` published with an annotation is prefetched (with the optimizer every
  query that selected it failed with `FieldError`, and an update whose payload selected it was rolled back), and its
  row is served through the `get_queryset` of the type it is published as (a row that hook hides was served before and
  resolves as a missing one now)
- [ ] 1225. CHANGELOG entry: a connection with `filter:`, `orderBy:`, or `last:` with `after:`, selected beside the
  same relation as a list, no longer loads the relations on its page once per row, and no longer fails with
  `SynchronousOnlyOperation` under async
- [ ] 1226. CHANGELOG entry: the documents say that a delete payload holds what the optimizer plans, and that a form
  update omitting a `SplitDateTimeField` in a clock change's repeated hour is refused
- [ ] 1234. CHANGELOG entry: the error for two mutations whose generated input or payload classes take one name names
  both mutations and what the name is built from, where it printed one path twice and advised renaming the mutation;
  the documents state that limit for two apps' models of one class name, and that a failing nullable payload field
  leaves the written values in a payload whose write is rolled back
- [ ] 1235. CHANGELOG entry. Breaking: a relation that a `DjangoType` publishes by its own annotation, by
  `strawberry.field(...)` options or through an interface, that `Meta.fields` leaves out and that has no resolver,
  raises `ConfigurationError` at `finalize_django_types()`. It was read straight off the row, so it showed rows the
  target type's `get_queryset` hides, loaded once per row and failed under async. Name the relation in `Meta.fields`,
  or give the field a resolver. An inherited field with permission classes or extensions is unchanged

## From bug_hunt-0_0_15_4

- [ ] 1236. CHANGELOG entry (security, breaking): under the production error policy, the text of a plain exception
  raised in a custom scalar's `parse_value` is masked when the value arrives by variable, as it already was for a
  literal. Raise `GraphQLError` to keep a message. `BigInt` now does, so its reason reaches the client on both routes
- [ ] 1237. CHANGELOG entry (security): a filter's `check_*_permission` gates run before any nested `RelatedFilter`
  branch is read. A caller the gate denies used to get a different error for a nested value that exists and one that
  does not
- [ ] 1238. CHANGELOG entry (security): a nested list or connection whose target model's default manager declares its
  own `get_queryset` is planned for each request. The plan cache could serve the rows an earlier request's tenant or
  clock selected. A manager that always applies the same filter loses plan reuse there; `as_manager()` and
  `from_queryset()` managers keep it
- [ ] 1239. CHANGELOG entry (breaking): a generated create input never holds a multi-table child's parent link. A child
  of two concrete parents, or one with a key of its own, required the link, and an existing parent's id saved that row
  over with the child's values. A serializer that declares the link keeps it, as in DRF
- [ ] 1240. CHANGELOG entry: a create or update that leaves its row outside the model's default manager (archiving a row
  under a manager that lists the live ones) answers that row. It was rolled back with a `conflict` error
- [ ] 1241. CHANGELOG entry: an offset connection page asked with `last:` and no `before:` reads its own rows and one
  count. It read every row after `after:`
- [ ] 1242. CHANGELOG entry: under a union, a relation one branch selects by `id` alone no longer answers another
  branch's further columns with empty values
- [ ] 1243. CHANGELOG entry (breaking): `OptimizerHint.prefetch(...)` on a relation that publishes a connection raises
  `ConfigurationError` at `finalize_django_types()`. The connection ignored the hint and served unfiltered rows and
  `totalCount`. Publish the list alone with `Meta.relation_shapes = {"<field>": "list"}`, or drop the hint
- [ ] 1244. CHANGELOG entry: each queryset of a `GenericPrefetch` on a queryset your resolver or `get_queryset` returns
  is checked and served as a `Prefetch`'s queryset is: one filtering by a window function or routed to another database
  is refused
- [ ] 1245. CHANGELOG entry: an `extensions=` entry that raises as an operation starts answers a masked error under the
  production policy, for queries, mutations and streams. The exception escaped the schema
- [ ] 1246. CHANGELOG entry: `bounded_rows` and `bounded_rows_async` take a model manager and bound it as its queryset.
  They raised `TypeError`
- [ ] 1247. CHANGELOG entry: a task that catches the cancellation of `aapply_cascade_permissions` can cascade again.
  With asgiref before 3.14 the second call was refused as a cycle
- [ ] 1248. CHANGELOG entry: on SQLite, an error while a mutation's permission check ends no longer leaves another
  database's connection read-only for later requests on that thread
- [ ] 1249. CHANGELOG entry (breaking): a class attribute named `<relation>_connection` that is not a GraphQL field
  raises `ConfigurationError` at `finalize_django_types()` where the package generates a connection of that name. The
  connection replaced it silently. Rename the attribute, or set `Meta.relation_shapes` to `"list"` for the relation
- [ ] 1250. CHANGELOG entry: on Python 3.14, a `DjangoType` annotation may name a class defined later in the module
  without quotes. Creating the type raised `NameError`
- [ ] 1251. CHANGELOG entry: `inspect_django_type` takes the dotted path of a type nested in other classes
  (`app.schema.Outer.InnerType`), the path its own ambiguity error tells you to use
- [ ] 1252. CHANGELOG entry: the check for a `RelatedFilter` target with no registered `DjangoType` covers the branches
  the schema serves: a branch a `get_filters()` override drops is no longer refused
- [ ] 1253. CHANGELOG entry (breaking where such a declaration was accepted): these mistakes raise a
  `ConfigurationError` that names the declaration, where they failed with another library's error, failed on a request
  or built a wrong schema: a serializer-only field whose converter gives no annotation; a file field with
  `source="pk"`; a nested serializer field in `Meta.injected_fields`;
  empty `choices` on an `ArrayField` or `HStoreField`; a manager or list as the queryset of an
  `OptimizerHint.prefetch`; a `resolve_nodes` that returns no iterable; a WebSocket consumer class whose `as_asgi` returns
  no application; a `RelatedFilter(None)` placeholder with no `queryset=`, at finalize on a set a type
  serves and when the filter form is built on any other; a `get_filters()` override that adds, renames or replaces a
  `RelatedFilter` branch, or returns a deep copy of one declared with `queryset=`, or an `OrderSet.get_fields()` override
  that adds, renames or replaces a `RelatedOrder` branch (declare the branch in the class body)
- [ ] 1254. CHANGELOG entry: the documents say that the debug toolbar middleware skips an introspection operation only
  when the JSON body names it; a `GET` naming it in the URL still gets the panel
- [ ] 1255. CHANGELOG entry: a form update keeps the members of a many-to-many whose field only the form's `__init__`
  adds or a `get_form_fields()` override leaves out, where it emptied them; a generic key published as an interface
  with an `async def resolve_type` is served under async, where every row was an error; and a filter request naming a
  filter the set's `__init__` removed answers `FILTER_INVALID` naming it, where it raised a bare `KeyError`. Breaking:
  a field `Meta.fields` selects and the type marks `strawberry.Private` or `ClassVar` raises `ConfigurationError` at
  `finalize_django_types()` when a type it extends publishes that field, which was published in spite of the mark
- [ ] 1256. CHANGELOG entry: under the optimizer a generic key is read from the database its row came from, in one
  statement for each content type, also below a nested list or page, in a mutation payload and on a path hinted by
  name through the key, where a router that picks a replica at random, ignores Django's `instance` hint or places rows
  by their parent could make it one statement a row, an error under `strictness="raise"`, or a row of another
  database; a related row whose model defines `__len__` or `__bool__` keeps its type when it is false; the row a
  generic key serves keeps the `strawberry.cast` or
  annotation its type was picked by, where it could be published as another type whose `get_queryset` hides it; in a
  mutation payload an ordered or filtered connection beside its relation's list reads the database the list was read
  from; `placePtr { id }` alone costs one statement, not one per row, when the parent type computes its `id` or the
  link has a resolver; two filtered nested connections over one consumer `Prefetch` no longer fail under async with a
  false routing error; a filter a child filter set's `__init__` swaps in answers the flat spelling too; and a quoted
  `strawberry.Private[...]` relation is no published field. Breaking: a request testing a `RelatedFilter` that
  `__init__` removed answers `FILTER_INVALID`, where the filter still ran; a selected field marked `strawberry.Private`
  or `ClassVar` over one a parent, an interface or a base declares by hand raises `ConfigurationError`, where the value
  was served; and so does a relation whose annotation can publish a row as a type whose own `get_queryset` would not
  be asked: a member of a union or an interface, `strawberry.lazy` spellings and aliases included, or one type over a
  multi-table parent or child of the related model. A union whose every row answers as the type asked is accepted, a
  lazy alias of a type over the related model's table applies that type's hook, and a relation that leads back to a row
  your resolver loaded as a proxy or a multi-table child answers as the type asked, where each could serve a hidden row
- [ ] 1257. CHANGELOG entry: the `id` of a Relay type names its own row where Django serves a multi-table child with a
  primary key of its own as its parent type, where `relay.NodeID` or `resolve_id_attr` names a relation by name, and
  where a relation to a multi-table child is annotated as its parent's type, directly or through a union or an
  interface, and only `id` is selected; such an id could name another row, for a read, a filter, an update or a
  delete, or be missing. Such an annotated relation is now joined and its row loaded whole, also where the id was
  right, and the own `resolve_id` of a secondary type, or of a union or interface member, is handed the loaded row,
  not a blank one. Wrong ids already sent for those shapes change; other saved rows keep theirs. A child instance
  built in memory from its key alone has no parent key until it is saved, so served as its parent type it now has no
  id. An id naming a relation no longer loads the related row, nor fails on the async view
- [ ] 1258. CHANGELOG entry (breaking where the filter holds an object a deep copy refuses): a filter object that a
  `FilterSet` subclass's `__init__` installs on `self.filters` now runs bound to the set, so its `method=` name
  resolves and its callable `queryset=` receives the request; a named `method=` raised `AssertionError` before. Each
  set runs a deep copy, so one object made at import serves every request. One holding an object a deep copy refuses
  (a lock) raises `ConfigurationError`, and state the filter writes on itself no longer outlasts the request
- [ ] 1259. CHANGELOG entry: a forward relation of which only the key is selected is served from the stored key by the
  type it is published as, whatever the model's primary type is, and also where an annotation or an interface
  publishes the key outside `Meta.fields`; each kept a join before, with the same answer. It is joined where code is
  handed the related row: permission classes or extensions on the key, an extension on the relation, a declared
  `is_type_of`, or an interface's `resolve_type`. Under the optimizer that row held only the key, every other column
  at its default, so a check on such a column decided on the wrong value

## From the 2026-12 elegance run

- [ ] 1260. CHANGELOG entry (breaking): a declared `GlobalIDFilter` / `GlobalIDMultipleChoiceFilter` over a relation that
  stores another column than its target's id (a `ForeignKey(to_field=...)` or one-to-one, a many-to-many through one)
  answers the rows of the object the id names. It compared the target's primary key with the stored column, so it
  answered another object's rows or none, and with `exclude=True` dropped the wrong ones; over a `ForeignObject` of
  several columns every request failed. An id into a model no type exposes still stands for the stored column. Breaking:
  where such a filter compares the target's id, a lookup that column does not register (one a project registers on
  `ForeignKey` alone) raises `ConfigurationError`, at `finalize_django_types()` for a set the schema uses, else when the
  set is first used; it compared the stored column, or failed each request. In a set the schema uses, so does the flat
  copy a `RelatedFilter` publishes of such a filter over a to-many relation: the message names the copy, and
  `flat=False` publishes none. A path starting at a `FilteredRelation` alias is judged by each request alone. The
  refusal of a lookup the relation itself lacks now names, for an id into a Relay type, `<relation>__<primary key>`, or
  no column where that key is a one-to-one onto another model. It named the stored column, and over such a relation a
  filter spelled so built and answered wrong rows. For a raw-key filter (`RelationPkFilter`, `RelationPkMultipleFilter`)
  and a model choice it names no column
- [ ] 1261. CHANGELOG entry (breaking): a generated relation key (`Meta.fields = {"genre": ["exact"]}`) whose
  `field_name` the set's `__init__` changes filters by the path it then names, for a GlobalID and a raw key alike. Moved
  onto a relation that stores another column than its target's primary key, it compared the two and answered wrong rows;
  moved off one, onto a column, a `__pk` path or an annotation, it raised `FieldError`. Breaking: over a relation that
  stores another column, a generated raw key taken from another set's `base_filters` and declared again in a class body
  compares that stored column, as any declared raw key does, so an unchanged request answers other rows; it compared the
  target's primary key
- [ ] 1262. CHANGELOG entry: the package's `RangeFilter` with `exclude=True` over an integer column across a to-many
  relation, and an excluded integer `range`, drop a parent only when one related row lies inside both bounds. A parent
  with one related row below the range and another above it was dropped too. An excluded integer `range` over a
  relation's key with a bound past that key's column answers, where it raised `OverflowError`, and one over a year with a
  bound outside 1 to 9999 answers, where the bound was refused as a value the database cannot represent. The two bounds
  are still met by separate rows over a column for which the project registers its own `gte`, `lte` or `range`

<!-- LINK DEFINITIONS -->

<!-- Root -->
[changelog]: CHANGELOG.md
[security]: SECURITY.md

<!-- docs/ -->
[bug-hunt-0_0_15_2]: docs/bug_hunt/bug_hunt-0_0_15_2.md
[bug-hunt-0_0_15_4]: docs/bug_hunt/bug_hunt-0_0_15_4.md
[dry-0_0_15_3]: docs/dry/dry-0_0_15_3.md
[dry-0_0_15]: docs/dry/dry-0_0_15.md
[elegance]: docs/elegance/ELEGANCE.md

<!-- docs/SPECS/ -->

<!-- docs/builder/ -->

<!-- django_strawberry_framework/ -->

<!-- tests/ -->

<!-- examples/ -->

<!-- scripts/ -->

<!-- .venv/ -->

<!-- External -->

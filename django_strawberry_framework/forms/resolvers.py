"""The sync + async form-mutation resolver pipeline.

The form-flavor write runtime, the sibling of ``mutations/resolvers.py`` (the
``036`` model pipeline). The pipeline is (spec-038 Decision 8):

    (update) locate -> authorize -> decode -> construct + validate-once
            -> write -> (ModelForm) re-fetch -> payload

**Authorize runs BEFORE the relation decode** (matching the ``036`` model path):
the decode issues visibility-scoped ``get_queryset`` queries, so running it
pre-auth would let an unauthorized caller probe related-object visibility by id
(a write-auth denial ``GraphQLError`` vs an in-band relation ``FieldError`` is an
observable distinction). For ``update`` the locate must precede authorize (object
-level perms need the instance), exactly as the model path locates first.

and the form-specific invariants this module owns:

- **The decode produces a FORM-field-keyed ``provided_data`` + a separate
  ``provided_files``** (spec-038 Decision 8). A bound Django form is keyed by FORM
  field name (``ItemModelForm(data={"category": pk})``, never ``{"category_id":
  pk}``) and reads uploads from ``files=``, never ``data=``. The reverse
  map (``mutation_cls._input_field_specs``, a list of
  ``utils/inputs.py::InputFieldSpec``, read once per request as the executing schema
  named it, ``utils/inputs.py::published_input_specs``) routes each provided input attr
  to its form field name + decode ``kind`` (``SCALAR`` / ``RELATION_SINGLE`` /
  ``RELATION_MULTI`` / ``FILE``). An update binds an explicit ``null`` file as
  Django's clear sentinel ``False`` (``_file_clears``), and as ``""`` for a bound field
  other than a ``FileField``; a required ``FileField`` cannot clear, so that ``null`` is
  its ``required`` error (``_required_file_clears``).

- **The dedicated form relation decoder visibility-checks EVERY branch**
  (spec-038 Decision 7 / Decision 8, the decode). Every model-choice field the input
  carries is a relation id (the build refuses one over a column that is no relation,
  ``forms/inputs.py::require_column_kind_agreement``). Each relation id - a GlobalID string
  *or* a raw pk, by target - is type-checked (``decode_model_global_id`` for the Relay
  branch, ``coerce_relation_pk_or_none`` for the raw-pk branch), then **resolved
  to the visible object through the related primary ``DjangoType.get_queryset``**
  (``apply_type_visibility_sync(initial_queryset(...))``). A list is one batched
  ``decode_visible_relation_ids`` (one visibility query, as in the model flavor), each
  visible object projected to its form key (``_form_key_of``). A hidden / wrong-model /
  uncoercible id is a field-keyed ``FieldError`` (hidden and missing
  indistinguishable, no existence leak), and so is a visible row whose stored key
  (the column a ``to_field`` relation stores) is ``NULL``, whatever column the form
  field is keyed by. The visible object is converted to the form-key value by
  ``to_field_name`` (``obj.serializable_value(field.to_field_name)``, or ``obj.pk``
  when the field sets none; the input build admits only ``pk`` or a concrete field of
  the target unique on its own, ``forms/inputs.py::require_readable_choice_keys``) so
  the bound form validates by the same key it was built on; a field that is no
  model-choice field (a scalar field over a relation column) gets the key the relation
  stores (``_form_key_of``). The bound form's own field,
  which an ``__init__`` or ``get_form`` override may rebuild, must query the target model
  (or a subclass) by the same key column, or the request is a ``ConfigurationError``
  before ``is_valid()`` (``_assert_bound_choice_agreement``); a class-level field over
  another model, on a form that binds its class-level fields under the default
  ``get_form``, is refused at schema build instead when every write binds it (any update,
  a create whose input makes it required: ``forms/inputs.py::require_class_choice_models``).
  A single relation whose
  form-key value the field cleans to empty is refused as that field's ``invalid_choice``
  error rather than bound as a clear. Only a whole single or list value in the field's
  ``empty_values`` is a clear; an M2M list element never is, so every element, ``""``
  included, is decoded.

- **``update`` disables every declared field its input omitted** (spec-038 Decision 8)
  after ``get_form`` (``_disable_omitted``), unless a hook bound a value for it or it is a
  file field, which stays enabled (``_omitted_unbound``): Django
  then cleans the field's initial, the stored value ``ModelForm`` builds through
  ``model_to_dict`` or a consumer's ``initial`` (under a ``SplitArrayWidget``, the list the
  widget reads back for it, padded to its ``size``), never bound data, and the whole form
  validates in one pass. A ``forms.JSONField`` sent a JSON value binds its
  ``prepare_value`` of it, the JSON text an HTML form posts
  (``_bind_provided_presentations``). An omitted value that no longer satisfies the
  current form blocks the mutation, and its error never quotes that value
  (``_withhold_value``); the framework never silently excludes an untouched field from
  validation.

- **The form is constructed once via the overridable ``get_form`` /
  ``get_form_kwargs`` hooks** (spec-038 Decision 8 / Decision 6); ``form.is_valid()``
  runs once. Each value is bound under the keys the bound form reads it from: a prefixed
  form (a class-level ``prefix``, a ``get_form_kwargs`` ``prefix=``, a ``get_form``
  passing the package's mapping or a copy with a prefix) reads ``form.add_prefix(name)``,
  and a field whose widget reads several keys (a ``MultiWidget``, such as
  ``SplitDateTimeField``'s; PostgreSQL's ``SplitArrayWidget``, ``SplitArrayField``'s)
  reads its parts under that name's ``<key>_0`` .. keys. A bound ``data`` mapping holding
  bare field names and none of those keys is re-keyed: each value whole under
  ``form.add_prefix(name)``, its parts under the widget's keys (a ``MultiWidget`` splits a
  value with its own ``decompress``: one it answers no list or tuple for, or overflows on,
  is a ``ConfigurationError`` before ``is_valid()``, any other exception it raises, such as
  the ``AttributeError`` a hook's text for a ``SplitDateTimeField``'s datetime meets,
  propagates, and an aware datetime whose wall clock in the current time zone leaves years 1..9999 is the
  field's ``invalid`` error there (``UNREPRESENTABLE_IN_ZONE_MESSAGE``), on an update
  omitting the field over such a stored value too; a
  ``SplitArrayWidget`` gets one element per index, padded to its ``size`` with ``None``); a
  bound ``files`` mapping is re-keyed under the prefix; one already holding a key the form
  reads is left as bound (``_bind_under_form_keys``), a multi-key widget field's whole
  value it holds under ``form.add_prefix(name)`` with none of the widget's part keys still
  getting its parts beside it (``_kept_whole_values``). A ``disabled`` field reads no data
  and is bound whole. A list longer than a ``SplitArrayWidget``'s ``size``, which the
  widget would truncate, is that field's ``max_length`` error before ``is_valid()``.
  Every later read or write of the bound values goes through the same keys
  (``_bound_form_value`` / ``_bind_form_values``). A
  failure maps ``form.errors`` onto the ``FieldError`` envelope via
  the reused ``validation_error_to_field_errors(ValidationError(
  form.errors.as_data()), key_map)``: each exposed form field maps to its
  schema-published GraphQL input name (``category`` -> ``categoryId``) through the
  shared ``build_error_key_map``. An unexposed field keeps its form name, and the form's
  ``NON_FIELD_ERRORS`` bucket lands on the ``"__all__"`` sentinel - the same
  keying a model ``full_clean()`` failure gets. A valid ``ModelForm`` whose instance
  holds a date, datetime, time or duration the pinned alias cannot store (or, on
  PostgreSQL, read back), or a decimal past PostgreSQL ``numeric``'s format its column's
  own validators accept, answers that column's ``invalid`` error before the save
  (``_unstorable_value_errors``), whether a form field cleaned it or a ``clean_<field>``,
  form ``clean()`` or model ``clean()`` set it. Inside ``is_valid()`` the same rule holds
  each column before the instance's ``clean_fields()`` converts it and before its
  ``validate_unique()`` / ``validate_constraints()`` bind it in a query, so a refused
  column is the field's ``invalid`` error beside the form's other errors and never reaches
  the conversion's ``OverflowError`` (an aware datetime a hook sets on a ``DateField``) or
  the database's own refusal in a uniqueness query
  (``_unstorable_values_kept_from_checks``).

- **Write via the ``ModelForm``'s save / ``perform_mutate`` (plain), wrapped by
  the reused save-time mappers** (``save_or_field_errors``; a ``ModelForm`` update
  ``forced_save_or_field_errors``) (spec-038 Decision 8), never a top-level
  ``GraphQLError`` at the write: an ``IntegrityError``
  is the ``"__all__"`` envelope, and a Django ``ValidationError`` raised by
  consumer save-time code (a ``save()`` / ``perform_mutate`` override, a model
  ``save()``, a signal receiver) is mapped through the flavor's key map - the
  form field name for the plain form, every name Django keys the backing model
  field by for the ``ModelForm`` (``save_time_error_key_map``). Before the save, an
  explicit ``null`` on a ``null=False`` column that the column's own form field cleaned
  to a storable value instead of ``None`` (a ``BooleanField``'s ``False``, a ``blank=True``
  text or text-choice column's ``""``, a ``JSONField``'s ``""``) is that column's
  field-keyed ``null`` error, as on the model flavor, and nothing is written
  (``_coerced_null_fields``). On a ``null=True`` column, that cleaning (a checkbox
  ``BooleanField``'s ``False``, an ``ArrayField``'s ``[]``, a consumer ``CharField``'s
  ``""`` over a numeric, temporal or UUID column) of an explicit ``null``, or of a create's
  omission of a column with no ``default``, is written as ``NULL``, the value the model
  flavor stores on a ``blank=True`` column and Django's own form field cleans to there; a
  text column (``empty_strings_allowed``) keeps a ``""``, Django's empty value for it, and
  a model ``clean()``'s value is written.
  An update changes a column or relation only when the request or consumer code gave it a
  value: a many-to-many nothing gave one is left to what the save's own code made of it
  (``_save_update``), and a ``disabled`` column keeps its stored value, an omitted field's
  included, sent or omitted: Django cleans the field's initial, the stored value, never a value
  bound for it, and a ``DateTimeInput`` / ``TimeInput`` presents a stored ``datetime`` /
  ``time`` there with its microseconds zeroed. A value a ``get_form`` hook binds, a
  ``clean_<field>`` or form ``clean()`` sets, or a model ``clean()`` sets for the field
  is the consumer's and is written; a ``clean_<field>``, form ``clean()`` or model
  ``clean()`` value equal to the form field's own cleaning of the
  stored value cannot be told from it and keeps the stored value, so a consumer
  ``save()`` is where such a value is written.
  The ``ModelForm`` save adds the one failure a valid ``ModelForm`` reaches on its own: a
  ``null=False`` column cleaned to an empty value no model validation reads and it
  cannot store (``None``, refused by the database's ``NOT NULL`` ``IntegrityError``, or ``""`` on
  a column that stores no empty string: a non-text choice column, refused by
  ``save()`` with a ``ValueError`` / ``ValidationError``, or an ``ArrayField``,
  refused by PostgreSQL with a ``DataError``) and written by the refused save (its
  ``update_fields``) maps to that column's field-keyed ``null`` error
  (``_modelform_save_or_field_errors``), and a ``""`` consumer code sets on a
  ``null=True`` column maps to the column's own ``to_python`` refusal (code ``invalid``)
  where it raises one; any other ``ValueError`` or ``DataError`` propagates, another
  column's own preparation refusal raised inside the save included. On a
  ``ModelForm`` update, and a create over a
  client-assigned key, the form's ``save()`` is called with ``commit=False``, the
  package saves the row it returned and calls ``form.save_m2m()``, as Django's
  admin does, so work a ``ModelForm.save()`` override does only when committing
  does not run there. A create INSERTs it (``mutations/resolvers.py::save_new_row``,
  whose ``force_insert`` the model's ``save()`` receives): a row committed under
  that key between ``is_valid()`` and the save is the ``"__all__"`` ``constraint``
  envelope, never overwritten. An update UPDATEs it
  (``mutations/resolvers.py::save_located_row``, whose ``force_update`` the model's
  ``save()`` receives, inside ``forced_save_or_field_errors``): a located row a
  concurrent transaction deleted after the locate is the ``conflict`` envelope on
  ``id``, never re-INSERTed. A bound form that fails over such a row (an omitted
  M2M's initial read from the now-empty database, an omitted relation's stored key whose
  target cascaded away with it) is the same envelope, not ``form.errors``: the
  shared skeleton probes the located row on a step failure
  (``mutations/resolvers.py::run_write_pipeline_sync``). Every other create is one
  ``form.save()``.

- **The ``ModelForm`` re-fetch rides the ``036`` ``refetch_optimized`` path**
  (Decision 9): by pk WITHOUT the visibility filter, routed through
  ``apply_connection_optimization`` so the plan keeps ``select_related`` /
  ``prefetch_related`` and, under the mutation operation, introduces no
  ``.only(...)`` on a queryset that carries none - no new optimizer code.

- **One ``transaction.atomic()`` boundary; the async path runs the sync body in
  one ``sync_to_async(thread_sensitive=True)`` call** (Decision 8) - both form
  flavors ride ``run_write_pipeline_sync`` for that boundary, the same skeleton
  the model / serializer / delete paths use.

- **``SyncMisuseError`` discipline** is inherited from
  ``apply_type_visibility_sync``: a sync form mutation meeting an ``async def
  get_queryset`` (a relation decode or the update locate) closes the coroutine and
  raises.

Single-sourced: the locate / authorize / id-decode / re-fetch / payload /
validation-mapper / save-mapper are the model flavor's public helpers, CALLED
not re-implemented. The form-specific code is the visibility-on-every-branch
relation decoder, the ``kind``-split decode, and an update's disabling of the
fields its input omitted.
"""

from __future__ import annotations

import copy
from contextlib import contextmanager, suppress
from functools import partial
from operator import attrgetter
from typing import TYPE_CHECKING, Literal

from django import forms
from django.core.exceptions import ObjectDoesNotExist, ValidationError
from django.core.validators import RegexValidator
from django.db import DataError, IntegrityError, models
from django.utils.datastructures import MultiValueDict

from django_strawberry_framework.exceptions import ConfigurationError
from django_strawberry_framework.mutations.resolvers import (
    StepFailure,
    adds_by_update_first,
    forced_save_or_field_errors,
    make_resolver_entry,
    run_write_pipeline_sync,
    save_located_row,
    save_new_row,
    save_or_field_errors,
)
from django_strawberry_framework.types.converters import _HSTORE_FIELD_CLS
from django_strawberry_framework.utils import introspection
from django_strawberry_framework.utils._narrowing import (
    dict_items,
    instance_state,
    is_dict,
    is_instance,
    is_list,
    is_list_or_tuple,
    is_mapping,
    is_real_instance,
    list_of,
    pk_of,
    read_attr,
    require,
    require_instance,
)
from django_strawberry_framework.utils.errors import (
    build_error_key_map,
    field_error,
    save_time_error_key_map,
    unstorable_value_errors,
    validation_error_to_field_errors,
)
from django_strawberry_framework.utils.inputs import FILE, RELATION_SINGLE, published_input_specs
from django_strawberry_framework.utils.query_bind import date_checks_guarded
from django_strawberry_framework.utils.querysets import sync_pipeline_recourse
from django_strawberry_framework.utils.relations import (
    choice_key_field,
    is_forward_many_to_many,
    is_model_class,
    is_single_column_foreign_key,
    non_pk_relation_key_attname,
    written_model_field,
)
from django_strawberry_framework.utils.typing import _FieldAny, call_forwarded, object_result
from django_strawberry_framework.utils.widgets import (
    _json_value_signature,
    reads_json_text,
    split_array_reading,
    widget_entries,
    widget_keys,
)
from django_strawberry_framework.utils.widgets import bound_value as _bound_value
from django_strawberry_framework.utils.write_transaction import (
    pinned_write_alias,
    pipeline_write_phase,
)
from django_strawberry_framework.utils.write_values import (
    attempted_saves,
    column_verdict,
    decode_field_handlers,
    decode_provided_fields,
    decode_visible_relation,
    decode_visible_relation_ids,
    hidden_carrier_errors,
    refused_save,
    unstorable_columns,
)
from django_strawberry_framework.write_mixins import backing_model_of

from .converter import form_field_kind
from .inputs import (
    _MODEL_CHOICE_FIELD,
    backing_column,
    relation_target_model,
)
from .sets import DjangoFormMutation, DjangoModelFormMutation, _is_form_class

if TYPE_CHECKING:
    from collections.abc import (
        Callable,
        Collection,
        Container,
        Generator,
        Iterable,
        Mapping,
        Sequence,
    )
    from typing import Protocol, TypeAlias, TypeVar

    from strawberry.types import Info

    from django_strawberry_framework.mutations.resolvers import _SyncResolverEntry
    from django_strawberry_framework.utils.errors import ErrorKeyMap, FieldError
    from django_strawberry_framework.utils.inputs import InputFieldSpec
    from django_strawberry_framework.utils.typing import ForeignKeyField
    from django_strawberry_framework.utils.write_values import AttemptedSave

    from .inputs import _ModelChoiceFieldAny

    # A form-flavor mutation class: the ``ModelForm`` or the model-less plain base.
    _FormMutationClass: TypeAlias = type[DjangoModelFormMutation | DjangoFormMutation]
    # The form ``decode_step`` product: the form-keyed bound ``(data, files)`` pair and
    # the names of the declared fields an update's input omitted.
    _DecodedForm: TypeAlias = tuple[dict[str, object], dict[str, object], frozenset[str]]
    # Each observed field's cleaning: the value cleaned, a snapshot of the result, the result.
    _FieldCleaning: TypeAlias = dict[str, tuple[object, object, object]]

    _FormT = TypeVar("_FormT", bound=forms.BaseForm)
    _FormT_co = TypeVar("_FormT_co", bound=forms.BaseForm, covariant=True)

    class _FormBuilder(Protocol[_FormT_co]):
        """A form mutation instance, as its ``get_form`` construction hook builds a form."""

        def get_form(
            self,
            info: Info[object, object],
            *,
            data: dict[str, object],
            files: dict[str, object],
            instance: models.Model | None = None,
        ) -> _FormT_co: ...


# The async-pipeline recourse explains that the form pipeline runs synchronously,
# including when the ``resolve_async`` seam calls it through one ``sync_to_async`` worker.
# The pipeline cannot await an ``async def get_queryset``.
_FORM_ASYNC_RECOURSE = sync_pipeline_recourse("form mutation")


if TYPE_CHECKING:
    # Each model parameter is read-only here, so the ``Model`` bound covers every form.
    _ModelFormAny: TypeAlias = forms.ModelForm[models.Model]
else:
    # ``ModelForm`` has no ``__class_getitem__`` at runtime (only the ``django_stubs_ext``
    # patch adds one): the hint stays the bare class.
    _ModelFormAny = forms.ModelForm


def _stored_key_is_form_key(link: ForeignKeyField, form_field: _ModelChoiceFieldAny) -> bool:
    """Return whether a FK column already stores the key ``form_field`` resolves its choice by.

    The column holds the value of ``ForeignKey.target_field``: the related pk, or the
    ``to_field``. The bound ``ModelChoiceField`` looks its choice up by
    ``to_field_name or "pk"`` (``ModelChoiceField.to_python``). The stored value is the
    form key exactly when both name the same related column. A generated field always
    does (``ForeignKey.formfield`` passes the target's name as ``to_field_name``); a
    declared field keyed by another column does not, a ``to_field_name``-less field over
    a ``to_field`` FK included.
    """
    key = form_field.to_field_name or "pk"
    target = link.target_field
    return key == target.name or (key == "pk" and target.primary_key)


def _form_key_of(
    form_field: forms.Field,
    key_attname: str | None,
) -> Callable[[models.Model], object]:
    """Return how ``form_field`` is handed a related row: as the key it reads, never the row.

    A model-choice field's own ``prepare_value``, the key it looks its choice up by
    (``to_field_name``, else the pk). Any other field over a relation column (a scalar field
    resolving the key itself, ``forms/inputs.py::require_column_kind_agreement``) reads the
    key an HTML form posts for the row: the value the relation stores (``key_attname``, the
    column a ``to_field`` relation stores, else the pk), the value ``model_to_dict`` reads
    for a stored foreign key.
    """
    if is_instance(form_field, _MODEL_CHOICE_FIELD):
        return form_field.prepare_value
    return pk_of if key_attname is None else attrgetter(key_attname)


def _unrepresentable_choice(
    form_field: forms.Field,
    form_key: object,
    *,
    value: object,
) -> ValidationError | None:
    """Return the field's ``invalid_choice`` error when ``form_key`` names no row through it.

    The one representability check every single-relation form key passes before a form is
    bound with it. ``ModelChoiceField.to_python`` answers ``None`` for any value in the
    field's ``empty_values`` before it looks a choice up, so a related row whose form-key
    value is one of them (a ``to_field_name`` column holding ``""``, a text key ``""``, a
    nullable column other than the one the relation stores holding ``NULL``) cannot be named
    through the field: binding the key clears an optional relation or reports a required
    one as missing. ``form_key`` is
    ``None`` when no related row resolves (a dangling stored key), which is refused the same
    way. Either is the field's own ``invalid_choice`` error with ``value`` as its parameter,
    never a clear and never a reinterpreted key. Only single relations reach it: a
    ``ModelMultipleChoiceField`` looks every member key up, an empty-valued key included,
    so ``_decode_form_relation_multi`` binds a member keyed ``""`` as is.
    """
    if not is_instance(form_field, _MODEL_CHOICE_FIELD) or form_key not in form_field.empty_values:
        return None
    return ValidationError(
        form_field.error_messages["invalid_choice"],
        code="invalid_choice",
        params={"value": value},
    )


def _decode_form_relation_single(
    value: object,
    *,
    graphql_name: str,
    related_model: type[models.Model],
    key_attname: str | None,
    form_field: forms.Field,
    info: Info[object, object],
) -> tuple[object, FieldError | None]:
    """Decode ONE relation id to its form-key value, visibility-checked.

    The form coloring of the shared
    ``utils/write_values.py::decode_visible_relation`` spine:
    type-check + pk coercion -> visible object (a hidden / missing / wrong-model
    / uncoercible id is the uniform field-keyed ``FieldError``, closing the
    raw-pk visibility gap) -> the form-key projection (``_form_key_of``: a model-choice
    field's ``prepare_value``, any other field the key the relation stores). The
    ``related_model`` is the target the build recorded on the reverse-map spec
    (``InputFieldSpec.related_model``), from the SAME basis the generated id type used (the backing column's
    ``related_model`` for a ``ModelForm`` column, else the form field's
    ``queryset.model``). It is NOT re-derived from ``form_field.queryset.model``
    here: the decode reads the CLASS-level ``base_fields`` field, whose
    ``queryset`` is ``None`` under the request-scoped-choices idiom (a FK declared
    ``ModelChoiceField(queryset=None)`` that assigns the queryset in ``__init__``),
    which would crash with a bare ``AttributeError`` on ``None.model``. The
    ``form_field`` is still consulted for ``empty_values`` (the skip) and for the
    projection, which its class picks (``_form_key_of``), both class-level and
    queryset-independent.

    An explicit ``null`` (or any of the form field's ``empty_values``) as the WHOLE
    single-relation value is NOT an id to decode: it is a clear / no-value, skipped
    through UNCHANGED so the
    bound form's OWN validation decides - a required ``ModelChoiceField`` raises
    its field-keyed required error via ``form.is_valid()``, an optional one clears
    to the empty value (spec-038 Decision 7: the relation decode skips a clear).
    Treating it as a raw pk instead would mis-report a decode-level "Invalid id for
    relation" error and block a legitimate nullable-FK clear.

    A visible row whose stored key (``key_attname``, the column a ``to_field`` relation
    stores) is ``NULL`` names no row, whatever column the form field is keyed by: the
    descriptor would store ``NULL`` and clear the relation. It is the uniform relation
    error the spine answers for a hidden or missing row.

    A visible row whose form-key value the field cleans to empty (a ``to_field_name``
    column holding ``""``) cannot be linked through a single ``ModelChoiceField``: binding
    that key would clear the relation the client named. It is the field's own
    ``invalid_choice`` error keyed to ``graphql_name`` (``_unrepresentable_choice``, the
    check an omitted relation's stored key passes in ``_disable_omitted``), and no
    form is bound.
    """

    def skip(candidate: object) -> bool:
        return candidate in form_field.empty_values

    form_key, error = decode_visible_relation(
        value,
        graphql_name=graphql_name,
        related_model=related_model,
        info=info,
        async_recourse=_FORM_ASYNC_RECOURSE,
        skip=skip,
        project=_form_key_of(form_field, key_attname),
        key_attname=key_attname,
    )
    if error is not None or skip(value):
        return form_key, error
    choice_error = _unrepresentable_choice(form_field, form_key, value=value)
    if choice_error is not None:
        return None, field_error(graphql_name, choice_error.messages, codes=[choice_error.code])
    return form_key, None


def _decode_form_relation_multi(
    values: object,
    *,
    graphql_name: str,
    related_model: type[models.Model],
    key_attname: str | None,
    form_field: forms.Field,
    info: Info[object, object],
) -> tuple[list[object] | None, FieldError | None]:
    """Decode an M2M ``list[<id>]`` to a list of form-key values, visibility-checked.

    Every member is type-checked, visibility-checked and projected to its form key
    (``_form_key_of``) by the shared ``decode_visible_relation_ids``, in one visibility
    query whatever the list's length; the first member in list order that fails answers for
    the list, a text error keyed to its element (``boundWith.1``). An empty list is a valid
    clear.

    **A list element is never a clear.** The ``empty_values`` skip applies to the whole
    value only (below); an element in ``empty_values`` (a raw text pk ``""``) is an id like
    any other and gets the full decode, so a hidden or missing row is the uniform
    relation error. Skipped undecoded, it would be bound as is and the
    ``ModelMultipleChoiceField`` would look it up as a real key: linking a row its
    related type's ``get_queryset`` hides, or reading a pk as the ``to_field_name``
    value of another row. A visible member keyed ``""`` decodes to ``""`` and is
    linked, since the field looks every member key up.

    An explicit ``null`` (or any of the form field's ``empty_values``, including
    the empty list) clears the M2M: return ``[]`` so the bound form decides
    required-ness (required -> a field-keyed error via ``form.is_valid()``;
    optional -> clear) and ``None`` is NEVER iterated - iterating it would raise a
    top-level ``TypeError`` instead of the field-keyed envelope
    (spec-038 Decision 7: the relation decode skips a clear).

    This DIVERGES, deliberately, from the model ``DjangoMutation`` path, which
    rejects an explicit ``null`` M2M with a field-keyed error
    (``mutations/resolvers.py::_decode_relation_id_list`` - "use ``[]`` to clear, not
    ``null``"). A bound ``ModelForm`` follows Django form semantics, where an empty
    value clears an optional M2M (and a required one errors), so the form flavor
    honors the form's own required-ness rather than imposing the model path's
    stricter "null is never a valid replace-set" stance (spec-038 Decision 7).
    """
    if values in form_field.empty_values:
        return [], None
    return decode_visible_relation_ids(
        list_of(values),
        graphql_name=graphql_name,
        related_model=related_model,
        info=info,
        async_recourse=_FORM_ASYNC_RECOURSE,
        key_attname=key_attname,
        project_row=_form_key_of(form_field, key_attname),
    )


def _decode_form_data(
    mutation_cls: _FormMutationClass,
    data: object,
    info: Info[object, object],
    *,
    instance: models.Model | None,
    specs: Sequence[InputFieldSpec],
) -> _DecodedForm | StepFailure:
    """Run the form ``decode_step``: ``(provided_data, provided_files, omitted)``.

    Walks the provided input fields (``UNSET`` stripped) and, using the
    per-field reverse map ``specs`` (``mutation_cls._input_field_specs`` named as
    the executing schema published them, ``utils/inputs.py::published_input_specs``,
    keyed by input attr), routes each value by ``kind`` to the right FORM-keyed
    place:

    - ``SCALAR`` -> ``provided_data[target_name]``, through the shared
      scalar leaf ``decode_scalar_leaf`` (text storability preflight +
      choice-enum unwrap).
    - ``RELATION_SINGLE`` / ``RELATION_MULTI`` -> the visibility-checked,
      form-key relation value(s) (``_form_key_of``) under ``target_name``.
    - ``FILE`` -> ``provided_files[target_name]`` (NEVER ``data=`` - a bound
      Django form reads uploads from ``files=``).

    ``omitted`` names the declared fields an update's input omitted; a create (no
    ``instance``) and a plain form have none. The write step checks those names against the
    actual bound form and disables eligible fields so Django validates their initials. A
    relation decode ``FieldError`` short-circuits as the ``StepFailure`` the shared pipeline
    maps into the error envelope before a form is bound. The reverse-map build + the
    ``UNSET``-strip walk + the kind dispatch are single-sited in
    ``utils/write_values.py::decode_provided_fields``; the SCALAR / RELATION /
    FILE store-into-dest handlers are the shared ``decode_field_handlers``
    factories. Flavor coloring stays in the relation decoders (``empty_values``
    skip + the ``_form_key_of`` projection) and in ``file_dest=provided_files`` (Django
    ``files=``, never ``data=``).
    """
    form_fields = dict(mutation_cls.get_form_fields())

    provided_data: dict[str, object] = {}
    provided_files: dict[str, object] = {}
    handlers, scalar_handler = decode_field_handlers(
        provided_data,
        info=info,
        single=_decode_form_relation_single,
        multi=_decode_form_relation_multi,
        file_dest=provided_files,
        extra=lambda spec: {"form_field": form_fields[spec.target_name]},
    )
    error = decode_provided_fields(
        specs,
        data,
        handlers=handlers,
        scalar_handler=scalar_handler,
    )
    if error is not None:
        return StepFailure([error])
    if instance is None:
        return provided_data, provided_files, frozenset()
    return (
        provided_data,
        provided_files,
        frozenset(form_fields) - provided_data.keys() - provided_files.keys(),
    )


#: The ``ValidationError.params`` keys Django's messages read the refused value, or a part of
#: it, under. Every other key states the rule (``limit_value``, ``max``).
_VALUE_PARAMS = frozenset(
    {
        "value",
        "show_value",
        "pk",
        "extension",
        "keys",
        "datetime",
    },
)


def _withhold_value(error: ValidationError) -> None:
    """Reword an error over a value the request did not send, so its message never quotes it.

    The message keeps its own words and reads "The current value" for each of
    ``_VALUE_PARAMS``. One reading the number a limit compares (``show_value``, a text's
    length), one listing ``keys`` (unknown or missing), and an array's, which Django hands on
    with its item's value already in the text, becomes Django's own generic refusal. One
    handed no such parameter stays as raised, a text its author put the value into included.
    """
    params: dict[str, object] = error.params or {}
    quoted = _VALUE_PARAMS.intersection(params)
    if quoted:
        message = RegexValidator.message
        shown = {**params, **dict.fromkeys(quoted, "The current value")}
        _ = shown.pop("show_value", None)
        if "nth" not in params and "keys" not in params:
            with suppress(KeyError, TypeError):
                message = error.message % shown
        error.message, error.params = message, None


def _form_errors_to_field_errors(
    errors: dict[str, list[ValidationError]],
    specs: Sequence[InputFieldSpec],
    withheld: Iterable[str] = (),
) -> list[FieldError]:
    """Map form-field-keyed errors onto the ``FieldError`` envelope.

    Form validation supplies ``form.errors.as_data()``. Binding errors collected before
    validation use the same shape. Pass either to ``validation_error_to_field_errors``
    as a ``ValidationError(errors)``, so ``NON_FIELD_ERRORS`` maps to ``"__all__"``
    as it does for ``full_clean()`` (spec-038 Decision 8). Each exposed form field maps
    to its schema-published GraphQL input name, whether or not the request supplied
    the field. The map uses published ``specs`` through ``build_error_key_map``. A field
    outside the input keeps its form name. ``withheld`` names the fields whose errors never
    quote the value they refuse (``_withhold_value``).
    """
    for name in withheld:
        for error in errors.get(name, ()):
            _withhold_value(error)
    return validation_error_to_field_errors(ValidationError(errors), build_error_key_map(specs))


def _choice_key_identity(model: type[models.Model], key: str | None) -> object:
    """Return the column a model-choice key resolves its choice by, as a comparable token.

    Every spelling of the primary key (unset, ``""``, ``"pk"``, or the name of a
    ``primary_key`` field, a multi-table child's parent link included) is the one ``"pk"``
    token; any other key is the resolved field, so a name and its attname agree and two
    columns never do. ``None`` when ``model`` has no field of that name.
    """
    field = choice_key_field(model, key)
    if field is not None and field.primary_key:
        return "pk"
    return field


def _choice_key_label(key: object) -> str:
    """Render a ``_choice_key_identity`` token for a diagnostic."""
    if key is None:
        return "a name that is no field of its model"
    if key == "pk":
        return "its primary key"
    return repr(read_attr(key, "name", None))


def _assert_bound_choice_agreement(
    mutation_cls: _FormMutationClass,
    form: forms.BaseForm,
    form_data: Iterable[str],
) -> None:
    """Refuse a bound model-choice field that resolves its key other than the decode did.

    The decode resolves each relation id against the input's target model (the backing
    column's related model, else the class-level field's ``queryset.model``:
    ``forms/inputs.py::relation_target_model``) and binds the value the class-level
    field's ``to_field_name`` reads off that row (``ModelChoiceField.prepare_value``); an update
    cleans an omitted relation's stored key, its initial, the same way (``_disable_omitted``).
    The bound form looks that value up through ITS field, which an ``__init__`` or ``get_form``
    override may have rebuilt. For every bound name whose class-level and bound fields are
    both model-choice fields and whose bound field has a queryset, the bound queryset's model
    must be the target or a subclass of it, and the bound key must resolve to the same
    column (``_choice_key_identity``). Otherwise the form would read the key under another
    column or model and link a row the decode never admitted, a row the target's visibility
    query hides included, so the request is a ``ConfigurationError`` before ``is_valid()``
    and nothing is written. On a form that binds its class-level fields under the default
    ``get_form``, the build already refused such a column-backed field wherever every write
    binds it (``forms/inputs.py::require_class_choice_models``), so the model refusal
    reaches only an optional field a create sends.
    Reassigning the queryset over the same model and key (the
    request-scoped choices idiom) agrees. A bound field that is no longer a model-choice
    field, one whose queryset is ``None``, and a name the bound form does not declare are
    left to the form's own validation. The build names a target for every model-choice field
    an operation binds (``forms/inputs.py::require_column_kind_agreement`` refuses one over a
    column that is no relation, and a column-less one needs a class-level queryset), so the
    target is always a model here.
    """
    form_class = require(mutation_cls._mutation_meta.form_class, _is_form_class)
    basis = dict(mutation_cls.get_form_fields())
    for name in form_data:
        basis_field = basis.get(name)
        bound_field = form.fields.get(name)
        if (
            basis_field is None
            or bound_field is None
            or not is_instance(basis_field, _MODEL_CHOICE_FIELD)
            or not is_instance(bound_field, _MODEL_CHOICE_FIELD)
        ):
            continue
        target = require(relation_target_model(form_class, name, basis_field), is_model_class)
        queryset = bound_field.queryset
        # A queryset-less bound field looks nothing up.
        if queryset is None:
            continue
        bound_model = queryset.model
        if not issubclass(bound_model, target):
            raise ConfigurationError(
                f"{mutation_cls.__name__}: the bound form's field {name!r} looks its "
                f"choice up among {bound_model.__name__} rows, but the input decodes "
                f"{name!r} ids against {introspection.name(target)}. The queryset get_form or the "
                "form's __init__ assigns must be over the model get_form_fields() declares.",
            )
        basis_key = _choice_key_identity(target, basis_field.to_field_name)
        bound_key = _choice_key_identity(bound_model, bound_field.to_field_name)
        if bound_key != basis_key:
            raise ConfigurationError(
                f"{mutation_cls.__name__}: the bound form's field {name!r} resolves its "
                f"choice by {_choice_key_label(bound_key)}, but the input binds "
                f"{introspection.name(target)} rows by {_choice_key_label(basis_key)}. The "
                "to_field_name get_form or the form's __init__ sets must name the column "
                "get_form_fields() declares.",
            )


def _bind_provided_presentations(form: forms.BaseForm, provided: Mapping[str, str | None]) -> None:
    """Present supplied JSON to a field that parses JSON text, leaving consumer changes alone.

    The input specs identify fields accepting typed JSON. Django reads a string as JSON
    text and an empty list or object as empty, so present the original value as the actual
    bound field's ``prepare_value`` returns it. Compare JSON content with the snapshot from
    before ``get_form``: a copy keeps the value, while an edited mapping gives the consumer's
    value directly to the form. An explicit null and fields that read no JSON text stay
    as bound.
    """
    bindings: dict[str, object] = {}
    for name, signature in provided.items():
        form_field = form.fields.get(name)
        if (
            signature is None
            or form_field is None
            or form_field.disabled
            or not reads_json_text(form_field)
        ):
            continue
        value = _bound_form_value(form, name)
        if _json_value_signature(value) == signature:
            bindings[name] = form_field.prepare_value(value)
    _bind_form_values(form, bindings)


#: What ``_bound_form_value`` answers for a field the bound form holds no value for.
_UNBOUND = object()


def _bound_form_value(form: forms.BaseForm, name: str, *, files: bool = False) -> object:
    """Return the value the bound form holds for its field ``name``, else ``_UNBOUND``.

    Read from ``form.files`` when ``files`` is set, else ``form.data``, under
    ``form.add_prefix(name)``: the key the package binds the field's whole value under, so
    a form prefix and a consumer ``add_prefix`` override are both honoured. A widget
    reading that one key reads the value there; one reading other keys (a ``MultiWidget``,
    a ``SplitArrayWidget``) reads its parts from them, bound beside the whole value
    (``_bind_under_form_keys``), so an explicit ``null`` reads as ``None`` here for every
    widget.
    A ``MultiValueDict`` (a ``QueryDict`` a ``get_form`` override binds) answers its last
    value, any other mapping its value.
    """
    bound: Mapping[str, object] = form.files if files else form.data
    key = form.add_prefix(name)
    return bound.get(key, _UNBOUND)


def _widget_parts(
    form: forms.BaseForm,
    name: str,
    value: object,
) -> tuple[str, dict[str, object]] | ValidationError:
    """Return ``(form.add_prefix(name), parts)``: how the bound form's field ``name`` reads ``value``.

    ``parts`` are the form-data entries the field's widget reads ``value`` from under
    ``form.add_prefix(name)`` (``utils/widgets.py::widget_entries``): that one key for a
    widget reading one, each part under its own key for a ``MultiWidget`` /
    ``SplitArrayWidget``. A value the widget cannot read (a list longer than a
    ``SplitArrayWidget``'s ``size``) answers Django's ``ArrayMaxLengthValidator``
    ``ValidationError`` instead, and so does an aware datetime a ``SplitDateTimeWidget``
    cannot split into the current time zone's wall clock (its ``invalid`` error); one a
    ``MultiWidget``'s ``decompress`` answers no list or tuple for, or overflows on, raises
    ``ConfigurationError``, and any other exception ``decompress`` raises (the text a hook
    binds for a datetime) propagates. A ``disabled`` field
    reads no data (Django cleans its initial), so its value is bound whole under that one
    key, never split nor refused.
    """
    key = form.add_prefix(name)
    field = form.fields[name]
    if field.disabled:
        return key, {key: value}
    try:
        return key, widget_entries(read_attr(field, "widget"), key, value)
    except ValidationError as error:
        return error


def _bind_form_values(
    form: forms.BaseForm,
    values: Mapping[str, object],
    *,
    files: bool = False,
) -> None:
    """Bind ``values`` (keyed by field name) whole under ``form.add_prefix(name)``.

    Into ``form.files`` when ``files`` is set, else ``form.data``. Each value is one a
    widget reading that one key reads there, where ``_bound_form_value`` reads it: the
    JSON text presentation of a field reading JSON text (``_bind_provided_presentations``),
    or an update's file clear (``_bound_form_or_field_errors``). The bound mapping is
    replaced, never mutated: a ``MultiValueDict`` (a ``QueryDict`` a ``get_form`` override
    binds, immutable or not) is copied and each value set as its list of values
    (``setlist``), since unpacking it into a ``dict`` would bind every other field's raw
    value list. The copy is shallow, a mutable one of its own type (``QueryDict.copy()``
    deep-copies every value, which a ``TemporaryUploadedFile`` refuses). Any other mapping is
    merged into a ``dict``. No ``values`` leaves the bound mapping as it is.
    """
    if not values:
        return
    keyed = {form.add_prefix(name): value for name, value in values.items()}
    attribute = "files" if files else "data"
    bound = require(read_attr(form, attribute), is_mapping)
    if isinstance(bound, MultiValueDict):
        merged = copy.copy(bound)
        for key, value in keyed.items():
            merged.setlist(key, list(value) if is_list_or_tuple(value) else [value])
        setattr(form, attribute, merged)
    else:
        setattr(form, attribute, {**bound, **keyed})


def _bind_under_form_keys(form: forms.BaseForm) -> dict[str, list[ValidationError]]:
    """Re-key bare field-keyed ``form.data`` / ``form.files`` under the keys the form reads.

    The package binds by bare field name, and a form reads a field from the keys its
    widget reads under ``form.add_prefix(name)``: ``<prefix>-<name>`` for a prefixed form,
    and for a widget reading several keys (a ``MultiWidget``: ``SplitDateTimeWidget``'s
    ``<name>_0`` / ``<name>_1``; PostgreSQL's ``SplitArrayWidget``: ``<name>_0`` ..
    ``<name>_<size - 1>``) each of those keys. A form whose prefix comes from the form
    class, a ``get_form_kwargs`` ``prefix=``, or a ``get_form`` that passes the package's
    mapping (or a copy of it) with a prefix, and a field over such a widget, would read
    none of the client's values: a required field answers ``required``, an optional one
    its empty value. The re-key runs on the built form, before the package or
    ``is_valid()`` reads it, through the bound form's own fields; the form's own
    ``__init__`` sees the field-keyed mapping. The rule is by content, each mapping on
    its own: a mapping holding a form field's bare name that the form reads under other
    keys, and none of those keys, is re-keyed; a mapping already holding one was keyed by
    its builder, wholly or partly, and is left as bound. Only those field names move,
    each bound whole under ``form.add_prefix`` (what ``_bound_form_value`` reads) and in
    parts under the keys its widget reads (``_widget_parts``): any other key (a CSRF
    token, an extra value a consumer ``clean()`` reads) stays as bound, as a prefixed
    Django form leaves it. The bound mapping is never mutated: a re-keyed copy replaces
    it, a ``MultiValueDict`` (a ``QueryDict``, immutable or not) as a copy of its own type
    keeping each moved name's value list under its prefixed name and giving each part its
    one entry (a moved field's value is its one value, or the list of its several:
    ``_bound_value``), other data
    as a ``dict``, and a files ``dict`` as a ``MultiValueDict`` holding each value as its
    one entry, so ``get`` answers it unchanged; ``form.files`` is re-keyed under the prefix
    alone. A ``data`` mapping kept as bound still gets the parts of a multi-key widget
    field whose whole value it holds under ``form.add_prefix(name)`` with none of its part
    keys (``_kept_whole_values``). A ``disabled`` field reads no data, so it is bound whole
    and never split. Nothing Django's form ``__init__`` derives from the bound data changes:
    ``is_bound`` reads only whether either mapping was passed.

    Returns the errors of each field whose value its widget cannot read (a list longer
    than a ``SplitArrayWidget``'s ``size``, a datetime a ``SplitDateTimeWidget`` cannot split
    into the current time zone's wall clock), keyed by field name.
    """
    moved = {
        name: keys
        for name in form.fields
        if (keys := [key for key in _form_keys(form, name) if key != name])
    }
    errors: dict[str, list[ValidationError]] = {}
    if moved and _holds_bare_field_names(form.data, moved):
        _bind_parts(form, {name: name for name in form.data if name in moved}, errors)
    else:
        _bind_parts(form, _kept_whole_values(form), errors)
    renamed = {name: key for name in form.fields if (key := form.add_prefix(name)) != name}
    # ``form.files`` is typed as a ``MultiValueDict``; the package and a ``get_form_kwargs``
    # pass a plain ``dict``, so the bound object is read untyped and narrowed.
    files = read_attr(form, "files")
    if (
        not renamed
        or not isinstance(files, dict)
        or not _holds_bare_field_names(form.files, {name: [key] for name, key in renamed.items()})
    ):
        return errors
    if isinstance(files, MultiValueDict):
        # Shallow, as ``_bind_form_values`` copies it.
        rekeyed = copy.copy(form.files)
        rekeyed.clear()
        for name in form.files:
            rekeyed.setlist(renamed.get(name, name), form.files.getlist(name))
    else:
        # A plain ``dict``'s items read each value as bound, never a value list: each
        # becomes its key's one entry, so ``get`` answers it unchanged.
        rekeyed = MultiValueDict(
            {renamed.get(name, name): [value] for name, value in dict_items(form.files)},
        )
    form.files = rekeyed
    return errors


def _form_keys(form: forms.BaseForm, name: str) -> list[str]:
    """Return every key the bound form reads its field ``name`` from, or holds it whole under.

    ``form.add_prefix(name)``, then every key the field's widget reads under it
    (``_widget_keys``).
    """
    return [form.add_prefix(name), *_widget_keys(form, name)]


def _widget_keys(form: forms.BaseForm, name: str) -> list[str]:
    """Return the keys the bound form's field ``name`` reads under ``form.add_prefix(name)``.

    Every key its widget reads (``utils/widgets.py::widget_keys``). A ``disabled`` field's
    keys are listed too; ``_widget_parts`` binds its value whole under the first of them.
    """
    return widget_keys(read_attr(form.fields[name], "widget"), form.add_prefix(name))


def _kept_whole_values(form: forms.BaseForm) -> dict[str, str]:
    """Name the fields whose whole value a hook keyed itself under a multi-key widget's keys.

    A mapping kept as bound (``_bind_under_form_keys``) may hold a multi-key widget field's
    whole value under ``form.add_prefix(name)`` and none of the keys the widget reads its
    parts from (a ``get_form_kwargs`` binding its own prefixed copy of the package's data):
    those parts are bound beside it (``_bind_parts``), so the widget reads the value
    sent. A field whose widget reads one key, a ``disabled`` field, and one already holding
    any of its part keys are left as bound. Keyed by the key the value is bound under.
    """
    return {
        key: name
        for name in form.fields
        if (key := form.add_prefix(name)) in form.data
        and (part_keys := {*_widget_keys(form, name)} - {key})
        and not any(read in form.data for read in part_keys)
    }


def _bind_parts(
    form: forms.BaseForm,
    names: Mapping[str, str],
    errors: dict[str, list[ValidationError]],
) -> None:
    """Move the value ``form.data`` holds under each key of ``names`` where that field reads it.

    Whole under ``form.add_prefix(name)`` and in parts under its widget's keys
    (``_widget_parts``), in a shallow copy that replaces the bound mapping. A widget reading
    the one key of a ``MultiValueDict`` reads every value there (``get`` its last, ``getlist``
    all of them); a multi-key widget's part overrides that key when the widget reads it. A
    value the widget cannot read records its error in ``errors`` and is not bound.
    """
    if not names:
        return
    bound: Mapping[str, object] = form.data
    merged = copy.copy(bound) if isinstance(bound, MultiValueDict) else dict(bound)
    for bound_key, name in names.items():
        del merged[bound_key]
        found = _widget_parts(form, name, _bound_value(bound, bound_key))
        if isinstance(found, ValidationError):
            errors[name] = [found]
            continue
        key, parts = found
        if isinstance(bound, MultiValueDict) and isinstance(merged, MultiValueDict):
            merged.setlist(key, bound.getlist(bound_key))
            if list(parts) != [key]:
                for part_key, part in parts.items():
                    merged.setlist(part_key, [part])
        else:
            merged.update({key: bound[bound_key], **parts})
    form.data = merged


def _holds_bare_field_names(bound: Container[object], moved: Mapping[str, Iterable[str]]) -> bool:
    """Whether ``bound`` holds a moved field's bare name and none of any field's moved keys."""
    return any(name in bound for name in moved) and not any(
        key in bound for keys in moved.values() for key in keys
    )


def _require_backing_row(
    mutation_cls: _FormMutationClass,
    form: forms.BaseForm,
    *,
    saved: bool,
) -> models.Model:
    """Return the ``ModelForm`` flavor's form instance, refusing one of another model.

    A ``ModelForm`` saves whatever row its ``instance`` holds, so a form ``get_form``
    builds over another model would write that model's table: a coincident pk then
    answers success with another row's data. The instance must be an instance of the
    mutation's backing model by its real class (``is_real_instance``, so a lazy proxy is
    refused unevaluated: an MTI child or a proxy subclass
    passes; a concrete base of a proxy-backed mutation, a sibling proxy and an MTI parent
    do not), the truth the save writes by, never the form class's ``Meta.model`` (a
    ``ModelForm`` over another model handed the located row writes the located row's
    table). Read before ``is_valid()`` (``saved=False``), so a wrong form is a
    ``ConfigurationError`` with nothing written; and after the save (``saved=True``), the
    serializer flavor's post-save model check
    (``rest_framework/resolvers.py::_checked_saved_result``), so a consumer ``save()``
    that swapped ``form.instance`` fails inside the pipeline transaction and its write
    rolls back.
    """
    model = backing_model_of(mutation_cls._mutation_meta)
    instance = read_attr(form, "instance", None)
    if is_real_instance(instance, model):
        return instance
    # The class names the refused instance, never the row: an unsaved row's ``__str__``
    # may read a relation it does not hold yet and raise.
    model_name = model.__name__
    if saved:
        held = (
            "no instance" if instance is None else f"its instance a {introspection.name(instance)}"
        )
        raise ConfigurationError(
            f"{mutation_cls.__name__}: the form's save() left {held}, not a "
            f"{model_name} instance; the save must write the mutation's model (or a "
            "subclass) and leave the written row on form.instance.",
        )
    held = (
        "a form with no instance"
        if instance is None
        else f"a form whose instance is a {introspection.name(instance)}"
    )
    raise ConfigurationError(
        f"{mutation_cls.__name__}: get_form() returned {held}, not a {model_name} "
        f"instance; the form's instance must be a {model_name} row (or a subclass's): a "
        f"ModelForm over {model_name}, given the located row on update, or its save would "
        "write another table.",
    )


def _bound_form_or_field_errors(
    mutation_cls: _FormMutationClass,
    holder: _FormBuilder[_FormT],
    info: Info[object, object],
    decoded: _DecodedForm,
    *,
    instance: models.Model | None,
    specs: Sequence[InputFieldSpec],
    disabled: list[forms.Field] | None = None,
    field_cleaning: _FieldCleaning | None = None,
) -> tuple[_FormT, None] | tuple[None, list[FieldError]]:
    """Construct the bound form and run ``is_valid()`` once (both form flavors).

    Returns ``(form, None)`` on success or ``(None, errors)`` on a validation
    failure, the errors keyed through the request's published ``specs``. A value the bound
    form's widget cannot read (a list longer than a ``SplitArrayWidget``'s ``size``, sent
    or an omitted field's initial, ``_disable_omitted``; a datetime a
    ``SplitDateTimeWidget`` cannot split into the current time zone's wall clock) is that
    field's error before ``is_valid()`` runs (``_bind_under_form_keys``). An update's
    explicit ``null`` file the form still holds as ``False`` is bound ``""`` for a field
    other than a ``FileField`` (``_file_clears``). ``holder``
    is the ``mutation_cls`` instance whose ``get_form`` hook builds the form. On the
    ``ModelForm`` flavor the built form's ``instance`` must be a row of the mutation's
    model (or a subclass), or the request is a ``ConfigurationError`` before any bind or
    ``is_valid()``, nothing written (``_require_backing_row``). A form ``get_form`` returns
    already validated (``cleaned_data`` set: ``is_valid()``, ``errors``, ``add_error()`` or
    rendering a visible field) is a ``ConfigurationError`` before any bind, nothing
    written: a veto belongs in the form's ``clean()``. On an update, a column
    the input omitted, or a ``disabled`` field's, keeps its stored value where the form
    field's cleaning of it is the form field's own (``_keep_disabled_columns``). Each field
    object an update disables is appended to ``disabled``, for the caller to enable again
    once the write is done.

    Django's model validation converts a ``ModelForm``'s cleaned values and binds them in
    queries inside ``is_valid()`` (``_post_clean``: ``construct_instance``, then the
    instance's ``clean_fields()``, ``validate_unique()`` and ``validate_constraints()``), so
    each column the write-side rule refuses is the field's ``invalid`` error, beside the
    errors the form collects, before any of them converts or binds it
    (``_unstorable_values_kept_from_checks``). Any exception ``is_valid()`` raises (a hook's
    own ``OverflowError`` or ``ValueError``, a plain form's) is the application's and
    propagates.

    The persist hook (``form.save`` vs ``perform_mutate``) stays at the caller so
    ModelForm can return ``form.instance`` while a plain ``Form`` has no instance
    slot.
    """
    form_data, provided_files, omitted = decoded
    # Read before ``get_form``: a hook may set a field in the mapping it is handed.
    sent_names = [*form_data, *provided_files]
    # An update's explicit ``null`` files, bound as ``False`` (``_file_clears``).
    cleared = [name for name, value in provided_files.items() if value is False]
    provided_json = {
        spec.target_name: _json_value_signature(value)
        for spec in specs
        if spec.binds_json_text and (value := form_data.get(spec.target_name)) is not None
    }
    form = holder.get_form(info, data=form_data, files=provided_files, instance=instance)
    # Django's ``full_clean()`` sets ``cleaned_data`` on a bound form and caches its result.
    if hasattr(form, "cleaned_data"):
        raise ConfigurationError(
            f"{mutation_cls.__name__}: the form get_form() returned was already validated; "
            "validation and a veto belong in the form's clean() or clean_<field>(), raising "
            "ValidationError.",
        )
    # ``_primary_type is None`` is the plain flavor, whose form has no row to write.
    row_form: _ModelFormAny | None = None
    if mutation_cls._primary_type is not None:
        _ = _require_backing_row(mutation_cls, form, saved=False)
        row_form = require_instance(form, _ModelFormAny)
        if instance is not None:
            # A field only the form's ``__init__`` or ``get_form`` adds is no input: over a
            # relation or column the save writes, it is one the request omitted.
            omitted |= {
                name
                for name in form.fields.keys() - dict(mutation_cls.get_form_fields()).keys()
                if (column := backing_column(type(row_form.instance), name)) is not None
                and _form_writes(row_form, column)
            }
    unbindable = _bind_under_form_keys(form)
    # A field other than a ``FileField`` still bound ``False`` is bound ``""`` (``_file_clears``).
    _bind_form_values(
        form,
        {
            name: ""
            for name in cleared
            if name in form.fields
            and not isinstance(form.fields[name], forms.FileField)
            and _bound_form_value(form, name, files=True) is False
        },
        files=True,
    )
    # The keys the input's own fields are read from: never a hook's value for an omitted one.
    sent_keys = {
        key for name in sent_names if name in form.fields for key in _form_keys(form, name)
    }
    # An omitted file field nothing bound stays enabled; one Django's ``FileField`` does not
    # clean to the stored file keeps it where it cleans empty.
    unbound_files: list[str] = []
    for name in omitted:
        if not _omitted_unbound(form, name, sent_keys):
            continue
        if form_field_kind(form.fields[name]) == FILE:
            # A ``FileField`` cleans the omitted upload to the stored file on its own.
            if not isinstance(form.fields[name], forms.FileField):
                unbound_files.append(name)
            continue
        if disabled is not None:
            disabled.append(form.fields[name])
        unbindable |= _disable_omitted(form, name)
    _bind_provided_presentations(form, provided_json)
    _assert_bound_choice_agreement(mutation_cls, form, [*form_data, *omitted])
    # Every field of an update's form the request sent no value for, whatever a hook binds
    # there, and a ``disabled`` one, whose initial Django cleans in place of a value sent.
    read = {name for name in sent_names if name in form.fields and not form.fields[name].disabled}
    unsent = set[str]() if instance is None else form.fields.keys() - read
    if unbindable:
        return None, _form_errors_to_field_errors(unbindable, specs, unsent)
    stored = _disabled_column_values(
        form,
        updating=instance is not None,
        unbound_files=unbound_files,
    )
    # A ``disabled`` field's column is restored, whether the input sent it.
    kept = omitted.union(field.name for field in stored)
    observed = {} if field_cleaning is None else field_cleaning
    # Django's ``changed_data`` is a ``cached_property``: a list read before the bind and
    # disabling above is dropped, so ``clean()`` reads one computed from the form it validates.
    _ = instance_state(form).pop("changed_data", None)
    if row_form is not None:
        checks = _unstorable_values_kept_from_checks(row_form, kept, stored, observed)
        with checks, _observe_field_cleaning(form, observed, unsent):
            valid = form.is_valid()
        if valid:
            _keep_disabled_columns(row_form, stored, observed)
    else:
        valid = form.is_valid()
    if not valid:
        # A name still in ``observed`` passed both fields' own validation: its error is the
        # consumer's (a ``clean_<field>``, a form or model ``clean()``) and stays as worded.
        refused = unsent - observed.keys()
        return None, _form_errors_to_field_errors(form.errors.as_data(), specs, refused)
    return form, None


def _omitted_unbound(form: forms.BaseForm, name: str, sent_keys: Container[str]) -> bool:
    """Whether the update binds nothing for its omitted field ``name`` on the bound form.

    Such a field is disabled (``_disable_omitted``), except a file field, the schema's upload
    kind (``converter.form_field_kind``: a ``FileField``, or any field whose widget is a
    ``forms.FileInput``): Django cleans a disabled one's initial, the stored ``FieldFile``,
    through ``to_python`` (a storage ``size()`` read, an ``ImageField``'s Pillow open) or hands
    it to a custom field's ``clean()``, so it stays enabled and cleans the omitted upload's
    ``None``. Django's ``FileField`` cleans that to the stored file; any other file field
    keeps its stored file where it cleans empty (``_keep_disabled_columns``).
    Not when the bound form no longer declares it, nor a field the consumer declared
    ``disabled``, and not when a ``get_form`` /
    ``get_form_kwargs`` hook or the form's ``__init__`` bound a value for it under any key
    it reads (``_binds_nothing``): the decode binds nothing for an omitted field, so such a
    key is the consumer's, unless a sent field reads it too (``sent_keys``: a declared
    ``value_year`` beside a ``SelectDateWidget``'s ``value``), whose value the decode put
    there. Key presence decides, never ``value_omitted_from_data``.
    """
    field = form.fields.get(name)
    return (
        field is not None and not field.disabled and _binds_nothing(form, name, ignored=sent_keys)
    )


def _disable_omitted(form: forms.BaseForm, name: str) -> dict[str, list[ValidationError]]:
    """Disable the omitted field ``name`` so Django cleans its initial, the stored value.

    ``form.fields`` is the form's own deep copy, so the class is untouched, and the write step
    enables the field again once the write is done (``_modelform_write_step``), so a field
    object a ``get_form`` hook shares across forms is never left disabled. Django hands a
    disabled field's ``clean()`` its initial as the Python value, never the text
    ``prepare_value`` presents, so the field must clean that value (Django's own fields do:
    ``forms.JSONField`` returns it as is, ``MultiValueField`` splits one that is no list by
    its widget's ``decompress`` and cleans the parts), except under a
    ``SplitArrayWidget``: ``SplitArrayField.clean`` indexes ``size`` elements and never
    pads, so its ``BoundField.initial`` is the list the widget reads back for the initial
    (``utils/widgets.py::split_array_reading``), ``form.initial`` keeping the value. A single
    ``ModelChoiceField`` over a stored foreign key passes the check a sent key passes
    (``_unrepresentable_choice``): its form key is the stored key when the field resolves
    its choice by the column the key is stored in, else the related row's
    ``prepare_value``, set as the initial; one the field cleans to empty, or a dangling key,
    is the field's ``invalid_choice`` error, returned in the ``form.errors.as_data()`` shape.
    An initial its widget could not present (``utils/widgets.py::widget_entries``: a list
    longer than a ``SplitArrayWidget``'s ``size``) is that error instead, as a sent one is.
    A field over an editable column, or over a non-editable M2M the save writes
    (``_form_writes``; ``forms/inputs.py::backing_column``), the
    ``model_to_dict`` initial has no entry for (``Meta.fields`` / ``Meta.exclude`` keep the
    column out, or the field is named by a foreign key's ``attname``), with no initial of its
    own or the consumer's, gets the column's stored value as ``model_to_dict`` reads it;
    over a forward M2M, a field that is no model-choice field gets each related row's stored
    key, never the row (``_form_key_of``). One field object the form holds under another
    name too is a ``ConfigurationError``: disabling it would disable that field as well and
    drop a value sent for it.
    """
    form_field = form.fields[name]
    aliases = [other for other, field in form.fields.items() if field is form_field]
    if len(aliases) > 1:
        other = next(alias for alias in aliases if alias != name)
        raise ConfigurationError(
            f"{introspection.name(form)}: form fields {name!r} and {other!r} hold one field "
            "object, and one field object cannot serve two form fields: disabling the "
            f"omitted {name!r} would disable {other!r} too. Declare a field object for each.",
        )
    form = require_instance(form, _ModelFormAny)
    instance = form.instance
    column = backing_column(type(instance), name)
    # ``model_to_dict`` keys by field name, and only the columns ``Meta`` keeps.
    no_initial = name not in form.initial and read_attr(form_field, "initial") is None
    if column is not None and no_initial and (column.editable or _form_writes(form, column)):
        _put_initial(form, name, object_result(column.value_from_object, instance))
    # ``model_to_dict`` reads an M2M as its related rows; a field that is no model-choice
    # field reads keys, so it gets each row's key, as a sent value decodes to (``_form_key_of``).
    stored = form.initial.get(name)
    if is_forward_many_to_many(column) and is_list_or_tuple(stored):
        members = _member_initial(form_field, column, stored)
        if members is not stored:
            _put_initial(form, name, members)
    # Django validates a disabled field with this same cached BoundField.initial.
    bound = form[name]
    initial = read_attr(bound, "initial")
    widget = read_attr(form_field, "widget")
    try:
        _ = widget_entries(widget, form.add_prefix(name), initial)
    except ValidationError as error:
        return {name: [error]}
    form_field.disabled = True
    instance_state(bound)["initial"] = split_array_reading(widget, form.add_prefix(name), initial)
    if form_field_kind(form_field) != RELATION_SINGLE or not is_instance(
        form_field,
        _MODEL_CHOICE_FIELD,
    ):
        return {}
    link = column if column is not None and is_single_column_foreign_key(column) else None
    stored_key = None if link is None else read_attr(instance, link.attname, None)
    if (
        link is None
        or stored_key is None
        or initial != stored_key
        or form.initial.get(name) != stored_key
    ):
        return {}
    form_key: object = stored_key
    if not _stored_key_is_form_key(link, form_field):
        try:
            related = read_attr(instance, link.name, None)
        except ObjectDoesNotExist:
            related = None
        form_key = None if related is None else form_field.prepare_value(related)
        form.initial[name] = form_key
        instance_state(bound)["initial"] = form_key
    choice_error = _unrepresentable_choice(form_field, form_key, value=stored_key)
    return {} if choice_error is None else {name: [choice_error]}


def _member_initial(
    form_field: forms.Field,
    column: _FieldAny,
    members: Iterable[object],
) -> Iterable[object]:
    """Return an M2M's ``members`` as the initial ``form_field`` cleans: as given, or as keys."""
    if is_instance(form_field, _MODEL_CHOICE_FIELD):
        return members
    key_of = _form_key_of(form_field, non_pk_relation_key_attname(column))
    return [key_of(row) if is_instance(row, models.Model) else row for row in members]


def _put_initial(form: forms.BaseForm, name: str, value: object) -> None:
    """Set ``value`` as the initial of the form's field ``name``, the one its cleaning reads.

    ``BoundField.initial`` is a ``cached_property`` Django's disabled-field cleaning reads
    (``Field._clean_bound_field``), so a value read before (a ``get_form`` hook or the form's
    ``__init__`` reading ``form[name].initial``) is dropped and read again from
    ``form.initial``.
    """
    form.initial[name] = value
    _ = instance_state(form[name]).pop("initial", None)


#: The model methods ``ModelForm._post_clean`` reaches that convert a column's value or bind it
#: in a query. Django 5.2 runs ``validate_constraints()`` inside ``Model.full_clean`` and 6.0
#: through ``ModelForm.validate_constraints``; every supported version calls all three on the
#: instance.
_BINDING_CHECKS = ("clean_fields", "validate_unique", "validate_constraints")


@contextmanager
def _unstorable_values_kept_from_checks(
    form: _ModelFormAny,
    kept: Container[str],
    stored: Mapping[_FieldAny, object],
    observed: _FieldCleaning,
) -> Generator[None]:
    """Fail each column the write alias cannot store before model validation converts or binds it.

    ``clean_fields()`` converts each column's value (``DateField.to_python`` raises
    ``OverflowError`` making an aware datetime a hook answers naive in the default time
    zone) and ``validate_unique()`` / ``validate_constraints()`` bind each checked column's
    value in a query, where a value the database refuses raises its own error (SQLite's
    adapter ``ValueError`` for an aware time, or an aware datetime under ``USE_TZ = False``;
    an ``OverflowError`` projecting one onto the connection's time zone or binding a
    duration past 64 bits of microseconds; PostgreSQL's ``DataError`` for a decimal past
    ``numeric``'s format), which ``ModelForm`` does not catch and a conditional
    ``UniqueConstraint`` swallows as a violation. For the length of ``is_valid()`` each of
    the three methods on ``form.instance`` (a model's own override included) is shadowed on
    the instance: before the original runs, each column outside its ``exclude`` that the
    form cleaned and whose value on the instance the pipeline's pinned alias refuses
    (``_unstorable_value_errors``) is added as the form field's ``invalid`` error
    (``form.add_error``, so ``ModelForm._update_errors`` never swaps in the form field's own
    ``invalid`` message), and every column refused so far joins ``exclude``: the order the
    model flavor keeps (``mutations/resolvers.py::_full_clean_or_field_errors``). A column
    an update keeps (``kept``: one its input omitted, or a ``disabled`` field's, sent or not,
    whose value there is the form field's cleaning of the stored value, put back after
    ``is_valid()`` by ``_keep_disabled_columns`` and held again after it) joins ``exclude``
    without an error, and so does a column the form declares no field for (a form
    ``clean()`` setting it, checked by a ``validate_unique()`` called with no ``exclude``),
    which the check after ``is_valid()`` answers. A ``""`` in a column that stores no empty
    string (``_refuses_blank``: a consumer ``CharField``'s cleaning of a ``null``) reads as
    ``None`` while the two querying checks run, the value the column stores for it, since a
    lookup refuses the ``""`` with an exception of its own. The first check, which
    ``ModelForm`` runs right after ``construct_instance``, first writes the empty values that
    function leaves out (``_write_empty_values``). Each ``unique_for_date`` /
    ``unique_for_year`` date check runs under ``utils/query_bind.py::date_checks_guarded``:
    a year the current time zone cannot bound is added as the date field's ``invalid``
    error (the validated field's, when the input omits the date field), never the query's
    ``OverflowError``. A column ``clean_fields()`` refuses leaves ``observed``, as one its form
    field refused never joins it. The instance's own attributes are put back after ``is_valid()``.
    """
    instance = form.instance
    namespace = instance_state(instance)
    held = {name: namespace[name] for name in _BINDING_CHECKS if name in namespace}
    # Shared by the three checks of one ``is_valid()``: Django 5.2's ``Model.full_clean``
    # passes ``validate_constraints()`` its own ``exclude``, which names no field an earlier
    # check failed through ``form.add_error``.
    refused: set[str] = set()
    constructed = False

    def checked(
        check: Callable[..., object],
        exclude: Collection[str] | None = None,
        *,
        binds: bool,
    ) -> None:
        nonlocal constructed
        if not constructed:
            constructed = True
            _write_empty_values(form, kept, stored, observed)
        excluded = set(exclude or ())
        newly = _unstorable_value_errors(form, skip=excluded | refused)
        for name, errors in newly.items():
            if name not in kept and name in form.fields:
                form.add_error(name, ValidationError(errors))
        refused.update(newly)
        blanks = [
            field.attname
            for field in instance._meta.concrete_fields
            if binds
            and field.name in form.cleaned_data
            and _refuses_blank(field, read_attr(instance, field.attname))
        ]
        try:
            for attname in blanks:
                setattr(instance, attname, None)
            _ = check(exclude=excluded | refused)
        except ValidationError as error:
            for name in () if binds else error.update_error_dict({}):
                _ = observed.pop(name, None)
            raise
        finally:
            for attname in blanks:
                if read_attr(instance, attname) is None:
                    setattr(instance, attname, "")

    for name in _BINDING_CHECKS:
        check = require(read_attr(instance, name), callable)
        namespace[name] = partial(checked, check, binds=name != "clean_fields")

    def answer(key: str, error: ValidationError) -> dict[str, list[ValidationError]]:
        form.add_error(key, error)
        return {}

    try:
        with date_checks_guarded(
            instance,
            provided={name for name in form.fields if name not in kept},
            alias=pinned_write_alias(),
            answer=answer,
        ):
            yield
    finally:
        for name in _BINDING_CHECKS:
            del namespace[name]
        namespace.update(held)


def _disabled_column_values(
    form: forms.BaseForm,
    *,
    updating: bool,
    unbound_files: Container[str],
) -> dict[_FieldAny, object]:
    """Read the value ``form.instance`` holds in each column a kept field writes.

    Read before ``is_valid()``, whose ``construct_instance`` overwrites the instance in
    place: the value the instance held when ``get_form`` built the form (a foreign key's
    stored key). Only a concrete, editable column inside ``Meta.fields`` and outside
    ``Meta.exclude`` on an ``updating`` form, whose form field is ``disabled`` (by the
    consumer, or because an update's input omitted it: ``_disable_omitted``) and no
    ``FileField``, or is a file field other than a ``FileField`` the input omitted and
    nothing bound (``unbound_files``, ``_omitted_unbound``).
    """
    if not updating:
        return {}
    model_form = require_instance(form, _ModelFormAny)
    instance = model_form.instance
    return {
        field: _form_value_snapshot(object_result(field.value_from_object, instance))
        for field in instance._meta.concrete_fields
        if _form_writes(model_form, field)
        and (
            field.name in unbound_files
            or (
                form.fields[field.name].disabled
                and not isinstance(form.fields[field.name], forms.FileField)
            )
        )
    }


def _form_value_snapshot(value: object) -> object:
    """Keep the contents native form cleaning can mutate on a list, JSON object or saved row.

    A row is copied only once saved: ``Model.__eq__`` holds an unsaved row equal to itself
    alone, never to a copy.
    """
    if isinstance(value, models.Model) and read_attr(value, "pk") is not None:
        return copy.copy(value)
    return copy.deepcopy(value) if is_list(value) or is_dict(value) else value


@contextmanager
def _observe_field_cleaning(
    form: forms.BaseForm,
    observed: _FieldCleaning,
    unsent: Container[str],
) -> Generator[None]:
    """Observe the public ``Field.clean()`` calls Django makes during this form's validation.

    Only values whose origin matters later are observed: those an update's request did not send
    (``unsent``), whose column or relation it may keep, and those of columns whose omitted or
    null input may need a null correction. Capture the input before a cleaner mutates it and the
    result before the form's own ``clean_<field>()`` or ``clean()`` can change it. The per-form
    field hooks are restored on every exit.
    """
    names = [
        name
        for name in form.fields
        if name in unsent or (value := _bound_form_value(form, name)) is None or value is _UNBOUND
    ]

    def observe(
        name: str,
        clean: Callable[..., object],
        *args: object,
        **kwargs: object,
    ) -> object:
        if name in observed:
            return call_forwarded(clean, args, kwargs)
        value = _form_value_snapshot(args[0] if args else kwargs.get("value"))
        result = call_forwarded(clean, args, kwargs)
        observed[name] = (value, _form_value_snapshot(result), result)
        return result

    methods: list[tuple[dict[str, object], object]] = []
    try:
        for name in names:
            field = form.fields[name]
            state = instance_state(field)
            methods.append((state, state.get("clean", _UNBOUND)))
            state["clean"] = partial(observe, name, require(read_attr(field, "clean"), callable))
        yield
    finally:
        for state, method in reversed(methods):
            if method is _UNBOUND:
                del state["clean"]
            else:
                state["clean"] = method


def _write_empty_values(
    form: _ModelFormAny,
    kept: Container[str],
    stored: Mapping[_FieldAny, object],
    observed: _FieldCleaning,
) -> None:
    """Write each empty cleaned value ``construct_instance`` leaves out of a column with a default.

    Django keeps what the instance holds there when the field's widget finds nothing posted,
    the rule that gives a create's omitted field its default. It leaves out two values the
    save owes: one bound whole under ``form.add_prefix(name)`` for a widget reading other
    keys (a ``SelectDateWidget`` looks for its year, month and day keys alone), and one
    consumer code sets for a column an update keeps (``kept``): a hook's as given, so one the
    column cannot store is refused, and the cleaning of an initial the consumer set only where
    the column can store it, else the stored value stays. The form field's own cleaning of a
    kept column stays out, so model validation reads the stored value; so does an omitted file
    field's that is no ``FileField`` (``_keep_disabled_columns``). It runs once, before a model
    ``clean()``, whose own value a later ``clean_fields()`` call leaves alone.
    """
    for column in form.instance._meta.concrete_fields:
        name = column.name
        if (
            not column.has_default()
            or not _form_writes(form, column)
            or name not in form.cleaned_data
            or form.cleaned_data[name] not in form.fields[name].empty_values
        ):
            continue
        cleaned: object = form.cleaned_data.get(name)
        field = form.fields[name]
        key = form.add_prefix(name)
        if key in form.data and not field.disabled:
            owed = _widget_keys(form, name) != [key]
        elif name not in kept or (column in stored and not field.disabled):
            owed = False
        else:
            native = observed.get(name)
            owed = native is not None and (
                cleaned != native[1]
                or (
                    column in stored
                    and not _is_stored_initial(form, field, name, stored[column], native[0])
                    and (column.null if cleaned is None else not _refuses_blank(column, cleaned))
                )
            )
        if owed:
            column.save_form_data(form.instance, cleaned)


def _form_writes(form: _ModelFormAny, column: _FieldAny) -> bool:
    """Whether Django may write ``column`` from the form's field of its name.

    A column in ``construct_instance``; a many-to-many in ``_save_m2m``, which writes a
    non-editable one too and reads an empty ``Meta.fields`` as naming every field.
    """
    options = form._meta
    many = is_forward_many_to_many(column)
    named = (options.fields or None) if many else options.fields
    return (
        column.name in form.fields
        and (many or column.editable)
        and (named is None or column.name in named)
        and (options.exclude is None or column.name not in options.exclude)
    )


def _keep_disabled_columns(
    form: _ModelFormAny,
    stored: Mapping[_FieldAny, object],
    observed: _FieldCleaning,
) -> None:
    """Write each kept column's ``stored`` value back where the form field's cleaning made it.

    Django cleans a disabled field's initial, which ``ModelForm`` builds from
    ``form.instance``, and ``construct_instance`` writes the form field's cleaning of it (a
    ``CharField``'s ``strip``, its ``""`` for ``NULL``, a ``DateTimeInput``'s zeroed
    microseconds, a consumer ``ModelChoiceField``'s row for a stored ``NULL``). The instance
    gets the stored value back through ``Field.save_form_data``, a foreign key's non-null
    stored key through its ``attname`` (``ForeignKey.save_form_data`` takes a row); an
    initial consumer code sets is the consumer's value. An omitted file field other than
    a ``FileField``, nothing bound, is enabled and cleans the omitted upload's ``None``:
    where its cleaned value is empty (a ``CharField`` with a ``FileInput`` cleans ``""``,
    which ``FileField.save_form_data`` stores as a clear) and the instance still holds that
    empty value, the instance gets the stored file back as it was read; a non-empty value
    its cleaning, a ``clean_<field>`` or a form ``clean()`` makes, and a value a model
    ``clean()`` sets on the instance, is written. A ``FileField`` is never in ``stored``
    here: it cleans the omitted upload to the stored file, so an empty value is a
    ``clean_<field>``'s and is written.
    """
    instance = form.instance
    for field, value in stored.items():
        form_field = form.fields[field.name]
        if not form_field.disabled:
            empty = form_field.empty_values
            # Still the empty value ``construct_instance`` wrote: no model ``clean()`` set one.
            held: object = field.value_from_object(instance)
            if form.cleaned_data.get(field.name) in empty and held in empty:
                setattr(instance, field.attname, value)
        elif (native := observed.get(field.name)) is not None:
            source, cleaned, _result = native
            if _is_stored_initial(
                form,
                form_field,
                field.name,
                value,
                source,
            ) and _holds_own_cleaning(form, field, cleaned):
                if field.is_relation and value is not None:
                    setattr(instance, field.attname, value)
                else:
                    field.save_form_data(instance, value)


def _is_stored_initial(
    form: forms.BaseForm,
    form_field: forms.Field,
    name: str,
    stored: object,
    bound: object,
) -> bool:
    """Tell whether ``bound``, the value the disabled field cleaned, is how the widget presents ``stored``.

    The stored value itself; under a ``SplitArrayWidget``, the list it reads back for it
    (``utils/widgets.py::split_array_reading``, the presentation ``_disable_omitted``
    cleans); else, when the widget drops microseconds, Django's own presentation of it. A
    consumer initial other than ``stored`` is the consumer's value, never a presentation.
    """
    if bound == stored:
        return True
    widget = require_instance(read_attr(form_field, "widget"), forms.Widget)
    if form.initial.get(name, stored) != stored:
        return False
    if bound == split_array_reading(widget, form.add_prefix(name), stored):
        return True
    return not widget.supports_microseconds and bound == object_result(
        forms.Form(initial={name: stored}).get_initial_for_field,
        form_field,
        name,
    )


def _holds_own_cleaning(form: _ModelFormAny, field: _FieldAny, native: object) -> bool:
    """Tell whether the row still holds only the field's observed cleaning.

    The form's cleaned value still matches what the field returned, and the row
    still holds that value or the conversion Django's model validation made.
    A value the consumer changes at either stage is written as given. A foreign
    key's cleaned row is held as the key the forward descriptor writes for it, its
    ``target_field`` value, read off the row as the field returned it.
    """
    cleaned: object = form.cleaned_data.get(field.name)
    if cleaned != native:
        return False
    if is_single_column_foreign_key(field) and isinstance(native, models.Model):
        cleaned = read_attr(native, field.target_field.attname)
    held: object = field.value_from_object(form.instance)
    if held == cleaned:
        return True
    if cleaned in field.empty_values:
        return False
    return held == object_result(field.to_python, cleaned)


def _unstorable_cleaned_fields(
    form: _ModelFormAny,
    attempted: list[AttemptedSave],
    error: BaseException,
) -> list[_FieldAny]:
    """Return the columns the refused save of ``form.instance`` wrote and cannot store.

    ``attempted`` is the ``utils/write_values.py::attempted_saves`` record of the saves
    of the mutation's model's rows (its own, a proxy's or a multi-table child's) that
    started and whose ``post_save`` it has not received, and ``error`` the caught
    exception; the refused save is the recorded save that raised it
    (``utils/write_values.py::refused_save``), read only when it is a save of
    ``form.instance``, whatever row a consumer ``save()`` bound there before saving it.
    Only a column that save writes
    counts: a save with ``update_fields`` (a model ``save()`` narrowing its write, or a
    deferred-load row's loaded fields) leaves every column outside it untouched, so its
    value cannot be what the database refused, and it is never read (a deferred column is
    never loaded). No such record (a consumer ``save()`` that raised before saving the
    row, a failure after its save completed, a refused save of the row the consumer caught
    before another write raised, a save of another row, or a write that sends no
    ``pre_save``: ``bulk_create``, ``QuerySet.update()``) names no column.

    Reads the instance the save was attempted on, never the database, so it is safe
    after a failed write left the transaction unusable. An optional form field cleans an
    omitted or explicit ``null`` to its empty value, ``ModelForm._post_clean`` writes it
    onto ``form.instance``, and no model validation reads it: ``Model.clean_fields`` skips
    every ``blank=True`` column whose value is an empty value ("the developer is
    responsible for making sure they have a valid value"), and
    ``BaseModelForm._get_validation_exclusions`` leaves a ``blank=False`` column out of
    ``full_clean`` when its form field is optional and cleaned to one of its
    ``empty_values`` (a consumer form declaring the field ``required=False``). Two values
    qualify on a ``null=False`` column, a concrete, editable, non-primary-key one the form
    declares; the row's empty columns are named only when the refused save's own exception
    (``refused_save``) is one of them refusing its value
    (``utils/write_values.py::refused_as_prepared``), and then every one is, so another
    column's own ``ValueError`` / ``ValidationError`` / ``DataError`` raised inside the save
    names none:

    - ``None`` on a ``null=False`` column, from a ``ModelChoiceField``, ``IntegerField``,
      ``DateField``, ...: the database refuses it with a ``NOT NULL`` ``IntegrityError``,
      unless the column's own preparation sends a value for it.
      The column's ``attname`` is read, so a foreign key with no related row reads
      ``None`` instead of raising.
    - ``""`` on a ``null=False`` column that stores no empty string (``_is_unstorable_blank``).
      Django's ``Field.formfield`` keeps ``TypedChoiceField(empty_value="")`` on a
      ``null=False`` choice column whatever the column type, and a ``ChoiceField``,
      ``TypedChoiceField`` or ``CharField`` a consumer form declares cleans to ``""`` too
      (over an ``ArrayField``, with a ``clean_<field>``, if any, that wraps only a
      non-empty value), so a non-text column carries a value only ``save()`` refuses,
      for example the ``ValueError`` of an integer / float column's ``get_prep_value``
      ("expected a number but got ''"), the ``ValidationError`` of a decimal / date /
      UUID / boolean column's ``to_python``, or PostgreSQL's ``DataError`` (malformed
      array literal) on an ``ArrayField``.

    A ``null=True`` column holding ``""`` (consumer code set it: a ``clean_<field>``, a
    ``get_form_kwargs`` binding; the form
    field's own cleaning of a client's ``null`` or create omission is stored as ``NULL``
    before the save, ``_coerced_null_fields``) is named only where the column's own
    ``to_python`` refuses ``""`` with a ``ValidationError`` (``_blank_type_errors``), and
    answered with that error, never ``null``. A column whose ``to_python`` accepts ``""``
    (a ``DurationField``'s zero duration) or raises anything else is not named.

    A column that stores ``""`` is never named: a text column (a legitimate clear), a
    ``JSONField`` (the JSON string) or an ``HStoreField`` (the empty hstore). The walk and
    the ``None`` rule are the model flavor's too (``utils/write_values.py::unstorable_columns``);
    the ``""`` rules are this flavor's, since only a form field cleans to it.
    """
    refused = refused_save(attempted, error)
    if refused is None or refused[0] is not form.instance:
        return []
    return unstorable_columns(
        form.instance,
        form.fields,
        refused[2],
        also=lambda field, value: (
            _is_unstorable_blank(field, value) or bool(_blank_type_errors(field, value))
        ),
        update_fields=refused[1],
    )


def _blank_type_errors(field: _FieldAny, value: object) -> list[ValidationError]:
    """Return the ``ValidationError`` a ``null=True`` column's ``to_python`` raises for ``""``.

    Django's own verdict on the value: ``to_python("")`` of an integer, float, decimal,
    date, datetime, time or UUID column raises the column's ``invalid`` error (its code,
    ``error_messages["invalid"]`` and ``params``, so a custom or translated message is
    sent as is). Empty for any other value, a ``null=False`` column (its ``""`` is the
    ``null`` error, ``_is_unstorable_blank``), a column whose ``to_python`` accepts
    ``""``, and one whose ``to_python`` raises anything else (an ``ArrayField``'s or
    ``HStoreField``'s ``json.loads``), which must not replace the save's own exception.
    """
    if value != "" or not field.null:
        return []
    refusal = column_verdict(lambda: object_result(field.to_python, value))[1]
    return [refusal] if isinstance(refusal, ValidationError) else []


def _refuses_blank(field: _FieldAny, value: object) -> bool:
    """Whether ``value`` is a ``""`` the column stores no empty string for.

    Django's ``empty_strings_allowed`` is that answer for a numeric, temporal, UUID,
    boolean, foreign-key or array column, but a ``JSONField`` and an ``HStoreField`` set
    it ``False`` for their default alone: a ``JSONField`` stores ``""`` as the JSON string
    and an ``HStoreField`` as the empty hstore, so neither refuses it. No upstream seam
    separates them from an ``ArrayField`` (PostgreSQL's ``DataError`` on a malformed array
    literal): ``get_db_prep_save`` accepts ``""`` on all three.
    """
    return (
        value == ""
        and not field.empty_strings_allowed
        and not isinstance(field, models.JSONField)
        and not (_HSTORE_FIELD_CLS is not None and isinstance(field, _HSTORE_FIELD_CLS))
    )


def _is_unstorable_blank(field: _FieldAny, value: object) -> bool:
    """Whether ``value`` is the ``""`` a ``null=False`` column storing no empty string refuses.

    A ``null=True`` column is never named, the ``None`` rule's ``null`` gate
    (``utils/write_values.py::unstorable_columns``): the form field's own empty cleaning of a
    client's ``null`` or create omission is stored as ``NULL`` before the save
    (``_coerced_null_fields``), and a ``""`` consumer code sets there answers the column's own
    ``to_python`` refusal (``_blank_type_errors``).
    """
    return not field.null and _refuses_blank(field, value)


def _binds_nothing(form: forms.BaseForm, name: str, *, ignored: Container[str] = ()) -> bool:
    """Whether the bound form holds nothing, in ``data`` or ``files``, for its field ``name``.

    Every key the field reads counts: ``form.add_prefix(name)`` and each key its widget
    reads (``_widget_keys``), so parts a ``get_form`` / ``get_form_kwargs`` hook binds under
    a multi-key widget's own keys (a ``SplitDateTimeWidget``'s ``_0`` / ``_1``, a
    ``SelectDateWidget``'s ``_year`` / ``_month`` / ``_day``) are a value, and an upload
    bound through ``files=`` is never an omission. Not the widget's
    ``value_omitted_from_data``: ``CheckboxInput`` answers ``False`` for an absent key. A key
    in ``ignored`` does not count.
    """
    return not any(
        key in form.data or key in form.files
        for key in _form_keys(form, name)
        if key not in ignored
    )


def _coerced_null_fields(
    form: _ModelFormAny,
    observed: _FieldCleaning,
    *,
    creating: bool,
) -> list[_FieldAny]:
    """Return the columns whose bound ``None`` or omitted key their form field cleaned to a value.

    ``form.data`` is what ``get_form`` bound (after any override of the hook), read under
    the field's prefixed name (``_bound_form_value``). It holds ``None`` under a column's
    form field for an explicit ``null``; an update's omitted field is ``disabled``
    (``_disable_omitted``), and its stored ``NULL`` is kept by ``_keep_disabled_columns``.
    A ``creating`` form binds nothing under any key the
    field's widget reads for a field the input omitted (``_binds_nothing``); on a
    ``null=True`` column with no ``default`` that absent key
    counts as the ``None``. A value a hook binds under the widget's own part keys, and an
    upload bound through ``files=``, are never an omission. The column's
    form field may clean that ``None`` or absent key to a value instead of ``None``:
    ``CheckboxInput`` reads it as ``False``, a ``CharField`` /
    ``ChoiceField`` / ``TypedChoiceField`` (Django's own on a text column, a consumer's on
    any column) cleans it to its ``empty_value`` ``""``, and PostgreSQL's
    ``SimpleArrayField`` / ``SplitArrayField`` and ``HStoreField`` form fields to an empty
    list or mapping (a ``SplitArrayField`` keeping trailing nulls to a list of ``size``
    ``None`` elements). ``ModelForm._post_clean`` writes that value onto ``form.instance``,
    so the save would store a value the client never sent, or one the column cannot store
    (``""`` on a numeric, temporal or UUID column). Such a column is named here, from the
    instance the save would write: the caller refuses a ``null=False`` one with its
    ``null`` error and stores ``NULL`` in a ``null=True`` one, the ``None`` Django's own
    ``formfield()`` cleans to there.

    Only the form field's own cleaning is named. On a ``null=True`` column the instance must
    still hold it (``_holds_own_cleaning``), so a ``clean_<field>``, form ``clean()`` or model
    ``clean()`` value is the consumer's and is written; one equal to the field's own
    cleaning (a ``clean_<field>`` answering ``[]`` for an array column's ``None``) cannot be
    told from it and is named, so a consumer ``save()``, which runs after, is the place to
    write such a value. On a ``null=False`` column the cleaned data is compared, so an
    explicit ``null`` is refused whatever a model ``clean()`` sets, as the model flavor
    refuses it before any ``clean()``. A ``disabled`` field ignores the bound value; a form
    field that ``Meta.fields`` / ``Meta.exclude`` leaves out of ``construct_instance`` never
    writes the column. A ``None`` on the instance is left to the save-time diagnosis
    (``_unstorable_cleaned_fields``), as is a ``""`` a ``null=False`` column cannot store
    (``_is_unstorable_blank``), whatever the column's ``blank``: a consumer ``save()`` may
    still fill either in (django-trac 13776 / 20205), and the diagnosis answers the same
    ``null`` error. A ``null=True`` text column (``empty_strings_allowed``) keeps a ``""``
    its form field cleaned the ``None`` to, Django's empty value for it; any other value
    there is named. An M2M is not a concrete column (an empty value clears it), so it is
    never named. A form field required by the form never gets here: its own ``required``
    error fails ``is_valid()`` first.
    """
    instance = form.instance
    cleaned_data: Mapping[str, object] = form.cleaned_data
    coerced_fields: list[_FieldAny] = []
    for field in instance._meta.concrete_fields:
        name = field.name
        if field.primary_key or not _form_writes(form, field) or form.fields[name].disabled:
            continue
        bound = _bound_form_value(form, name)
        omitted = (
            creating and _binds_nothing(form, name) and field.null and not field.has_default()
        )
        if bound is not None and not omitted:
            continue
        value = read_attr(instance, field.attname)
        if value is None or _is_unstorable_blank(field, value):
            continue
        if field.null and field.empty_strings_allowed and value == "":
            continue
        native = observed.get(name)
        if native is None:
            continue
        if field.null:
            if _holds_own_cleaning(form, field, native[1]):
                coerced_fields.append(field)
            continue
        if cleaned_data.get(name) == native[1]:
            coerced_fields.append(field)
    return coerced_fields


def _unstorable_value_errors(
    form: _ModelFormAny,
    *,
    skip: Container[str] = (),
) -> dict[str, list[ValidationError]]:
    """Map each column the form writes a value the write alias cannot store to its error.

    Django's ``forms.DateTimeField`` / ``forms.TimeField`` range-check nothing past what
    Python parses, and a ``clean_<field>``, form ``clean()`` or model ``clean()`` may set
    any value (an aware datetime on a ``DateField``, a duration past what the backend's
    integer binds), so a valid form can carry a value the database refuses at
    ``save()`` (the adapter's ``OverflowError`` / ``ValueError``) or, on PostgreSQL,
    stores but cannot load back at the re-fetch; ``forms.DecimalField`` and the model's
    ``DecimalValidator`` hold no digits for a column with no ``max_digits`` (and count none
    for a zero's positive exponent), so it can carry a decimal PostgreSQL's ``numeric``
    refuses at ``save()``, and any bounded column one SQLite stores but the re-fetch cannot
    read back (an infinity, or a double rounded past its digits). Every concrete column
    the cleaned data names is read from ``form.instance``, the value the save writes (what
    ``construct_instance`` set, else the column's stored or default value), and held to
    ``utils/errors.py::unstorable_value`` on the write pipeline's pinned alias (a date
    an ``ArrayField`` of datetimes still holds after ``Model.clean_fields`` is read as the
    midnight Django stores for it). A
    refused column answers the ``invalid`` ``UNBINDABLE_TEMPORAL_MESSAGE`` error under its
    form field name, the form-error shape the envelope maps
    (``_form_errors_to_field_errors``). Inside ``is_valid()`` it answers each column outside
    ``skip`` before model validation converts or binds it
    (``_unstorable_values_kept_from_checks``); after it, a value no check held (a form
    ``clean()`` that skips ``super().clean()`` runs no uniqueness check).
    """
    instance = form.instance
    cleaned_data: Mapping[str, object] = form.cleaned_data
    return unstorable_value_errors(
        ValidationError,
        (
            (field.name, field, read_attr(instance, field.attname))
            for field in instance._meta.concrete_fields
            if field.name in cleaned_data and field.name not in skip
        ),
        pinned_write_alias,
    )


def _file_clears(provided_files: Mapping[str, object]) -> dict[str, object]:
    """Bind an update's explicit ``null`` file as Django's clear sentinel ``False``.

    A Django ``FileField`` reads ``None`` as "no change" (``clean(None, initial)`` returns
    the stored file) and ``False`` as "clear", the value ``ClearableFileInput`` returns for
    its clear checkbox. The input has no checkbox, and an omitted file is never in
    ``provided_files``, so a ``None`` there is the client's explicit ``null``: bound as
    ``False``, an optional ``FileField`` cleans it to ``False`` and the model field's
    ``save_form_data`` stores the empty name. A ``CharField`` with a ``FileInput`` would
    clean ``False`` to the text ``"False"``, stored as the file's name, so once ``get_form``
    built the form, a bound field other than a ``FileField`` still holding the ``False`` is
    bound ``""`` instead (``_bound_form_or_field_errors``) and cleans it its own way: a
    field cleaning it to ``""`` stores the empty name, one cleaning it to ``None`` keeps the
    stored file, and one refusing it answers its own error. A create has no stored file to
    clear and keeps the ``None``.
    """
    return {name: False if value is None else value for name, value in provided_files.items()}


def _required_file_clears(form: forms.BaseForm) -> dict[str, list[ValidationError]]:
    """Map each required file field the bound form was asked to clear to its ``required`` error.

    A required ``FileField`` cannot clear: ``clean(False, initial)`` validates the
    ``False`` as ``None``, which returns the stored file, so ``is_valid()`` passes and the
    save would report success with the file the client asked to remove. ``form.files`` is
    what ``get_form`` bound (after any override of the hook), read under the field's
    prefixed name (``_bound_form_value``); a ``disabled`` field ignores it. The error is
    the form field's own ``error_messages["required"]``, code ``required``, the answer the
    same ``null`` gets on a create.
    """
    errors: dict[str, list[ValidationError]] = {}
    for name, form_field in form.fields.items():
        if _bound_form_value(form, name, files=True) is not False:
            continue
        if form_field.required and not form_field.disabled:
            message = form_field.error_messages["required"]
            errors[name] = [ValidationError(message, code="required")]
    return errors


def _save_update(form: _ModelFormAny, observed: _FieldCleaning) -> None:
    """Save the update's row, then each many-to-many the request or consumer code gave a value.

    The rule ``_keep_disabled_columns`` keeps for a column: a ``disabled`` field (the consumer's,
    or one the input omitted: ``_disable_omitted``) whose initial is the stored members, or that
    has none (Django gives a non-editable relation's field none), and whose cleaned value is still
    the object the field's own cleaning returned, unchanged, gives its relation no value.
    ``form.save_m2m()`` would set the members read before the save again, undoing what the form's
    ``save()``, the model's or a signal receiver did to the relation, so it runs with the relation
    in the ``Meta.exclude`` of this form alone (a copy of the options the form class shares),
    which Django's ``_save_m2m`` leaves out. ``cleaned_data`` keeps the value for an override of
    either method. Any other initial, and any value a ``clean_<field>``, a form ``clean()`` or the
    form's ``save()`` put in ``cleaned_data``, the stored members included, is written.
    """

    def untouched(field: _FieldAny) -> bool:
        native = observed.get(field.name)
        cleaned: object = form.cleaned_data.get(field.name)
        return native is not None and cleaned is native[2] and cleaned == native[1]

    def holds_no_consumer_initial(field: _FieldAny) -> bool:
        form_field, bound = form.fields[field.name], observed[field.name][0]
        if bound is None:
            return True
        members = list_of(object_result(field.value_from_object, form.instance))
        stored = _member_initial(form_field, field, members)
        return _is_stored_initial(form, form_field, field.name, stored, bound)

    kept = [
        field
        for field in form.instance._meta.many_to_many
        if _form_writes(form, field)
        and form.fields[field.name].disabled
        and untouched(field)
        and holds_no_consumer_initial(field)
    ]
    save_located_row(form.save(commit=False))
    options = copy.copy(form._meta)
    options.exclude = [*(options.exclude or ()), *(f.name for f in kept if untouched(f))]
    instance_state(form)["_meta"] = options
    form.save_m2m()


def _modelform_save_or_field_errors(
    form: _ModelFormAny,
    mutation_cls: type[DjangoModelFormMutation],
    *,
    creating: bool,
    specs: Sequence[InputFieldSpec],
    field_cleaning: _FieldCleaning,
) -> list[FieldError] | None:
    """Run the form's save; map a save-time failure to the envelope else ``None``.

    An update, and a create whose row ``Model.save()`` would write UPDATE-then-INSERT
    (``mutations/resolvers.py::adds_by_update_first``: a client-assigned key), split the
    save the way Django's admin does (``ModelAdmin.save_form`` / ``save_model`` /
    ``save_related``): the form's ``save()`` is called with ``commit=False``, the
    package saves the row it returned, then calls ``form.save_m2m()``. A create saves
    it through ``mutations/resolvers.py::save_new_row`` (an INSERT, whose
    ``force_insert`` the model's ``save()`` receives, so a row a concurrent transaction
    committed under that key is the ``constraint`` envelope, never overwritten); an
    update through ``mutations/resolvers.py::save_located_row`` inside
    ``forced_save_or_field_errors`` (an UPDATE of every table the row spans, whose
    ``force_update`` the model's ``save()`` receives, so a located row a concurrent
    transaction deleted is the ``conflict`` envelope, never re-INSERTed). Work a
    consumer ``ModelForm.save()`` override does only when committing does not run
    there; an override that saves the instance itself under ``commit=False`` is
    trusted code and that save is Django's plain ``save()``. Any other create is one
    ``form.save()``.

    The ``IntegrityError`` -> ``"__all__"`` and consumer ``ValidationError`` mappings
    are the shared ``save_or_field_errors`` (``forced_save_or_field_errors`` on an
    update), keyed through
    ``utils/errors.py::save_time_error_key_map`` over the request's published ``specs``
    and the backing model: a
    ``ModelForm`` field is named after its model field, and a model ``save()`` or
    signal receiver keys its error by the model field name or a forward relation's
    ``attname``, so both reach the GraphQL input name. On top, the one failure a
    VALID ``ModelForm`` can reach at ``save()`` on its own: a ``null=False`` column
    the form cleaned to an empty value the column cannot store (an omitted or
    explicitly ``null`` optional field with no default to fall back on), which no
    model validation read (``Model.clean_fields`` skips a ``blank=True`` column's empty
    value, ``_get_validation_exclusions`` excludes a ``blank=False`` column whose
    optional form field cleaned empty). ``None`` reaches the database's
    ``NOT NULL`` ``IntegrityError``; ``""`` on a non-text column is refused by
    the column's ``get_prep_value`` / ``to_python`` with a ``ValueError`` or
    ``ValidationError``, and on an ``ArrayField`` (an optional single-value form
    field's ``empty_value``) by PostgreSQL with a ``DataError``. The exception is the
    trigger, never the diagnosis: the failure is re-raised as that column's
    field-keyed ``ValidationError`` only when
    ``_unstorable_cleaned_fields`` finds such a column on ``form.instance`` when its own
    save raised the exception (``utils/write_values.py::refused_save``), among the
    columns that save writes (its ``update_fields``, recorded at ``pre_save`` by
    ``utils/write_values.py::attempted_saves`` for every row of the mutation's model, a
    proxy of it or a multi-table child, so a consumer ``save()`` that binds
    ``form.instance`` to such a row is read too), so the
    error carries the field, code ``null``, path and message the model flavor gives the
    same input (``mutations/resolvers.py::_explicit_null_error`` for an explicit
    ``null`` scalar, ``mutations/resolvers.py::_decode_single_relation_id``
    for an explicit ``null`` foreign key, ``mutations/resolvers.py::_model_write_step``
    for a column a create omitted): the column's Django ``error_messages["null"]``, so a
    custom or translated message is sent as is. A ``""`` consumer code set on a
    ``null=True`` column (a ``clean_<field>``, a ``get_form_kwargs`` binding) is named
    only where the column's own ``to_python`` refuses it, and answers that
    ``ValidationError`` (code ``invalid``, Django's message), keyed and pathed alike
    (``_blank_type_errors``).
    The diagnosis reads only the in-memory instance, so no query runs on a connection
    the ``IntegrityError`` / ``DataError`` left unusable; the shared mapper's envelope
    then rolls the pipeline transaction back (an update's failed save is already
    contained in ``forced_save_or_field_errors``'s savepoint). An ``IntegrityError`` no
    such column explains (among them a refused save of ``form.instance`` the consumer
    caught before another write raised, a failure of another row's save, and a ``""``
    on a ``null=True`` column whose ``to_python`` refuses it with no ``ValidationError``)
    reaches the shared mapper unchanged (the ``"__all__"`` envelope), such a ``ValueError`` or
    ``DataError`` propagates unchanged, and any other ``ValidationError`` is the
    consumer's own and maps as raised; so does another column's own exception raised
    inside the save, before the database refused anything, whatever empty value the row
    holds. Checking the
    instance AFTER the save attempt, not before, keeps Django's own ``blank=True,
    null=False`` contract (django-trac 13776 / 20205): a consumer ``save()`` that fills
    the value in never sees the guard.
    """

    def save() -> None:
        with attempted_saves(backing_model_of(mutation_cls._mutation_meta)) as attempted:
            try:
                if not creating:
                    _save_update(form, field_cleaning)
                elif adds_by_update_first(form.instance):
                    save_new_row(form.save(commit=False))
                    form.save_m2m()
                else:
                    _ = form.save()
            except (
                IntegrityError,
                DataError,
                ValueError,
                ValidationError,
            ) as exc:
                unstorable_fields = _unstorable_cleaned_fields(form, attempted, exc)
                if not unstorable_fields:
                    raise
                raise ValidationError(
                    {
                        field.name: (
                            _blank_type_errors(field, read_attr(form.instance, field.attname))
                            if field.null
                            else [ValidationError(field.error_messages["null"], code="null")]
                        )
                        for field in unstorable_fields
                    },
                ) from None

    def error_key_map() -> ErrorKeyMap:
        return save_time_error_key_map(specs, backing_model_of(mutation_cls._mutation_meta))

    if creating:
        return save_or_field_errors(save, error_key_map=error_key_map)
    # An update's form is bound to the located row, the target the zero-row
    # disambiguation probes.
    return forced_save_or_field_errors(
        form.instance,
        error_key_map=error_key_map,
        save_callable=save,
    )


def _hidden_carrier_errors(
    form: _ModelFormAny,
    sent_names: Iterable[str],
    info: Info[object, object],
    specs: Sequence[InputFieldSpec],
) -> list[FieldError]:
    """Read every carrier-written link a sent form field belongs to (``hidden_carrier_errors``).

    After ``is_valid()`` the form's ``instance`` holds the cleaned values
    (``construct_instance``), so each carrier reads as ``form.save()`` stores it: the sent
    value, or the one the row keeps.
    """
    row = form.instance
    names = {spec.target_name: spec.graphql_name for spec in specs}
    sent: dict[object, str] = {}
    for name in sent_names:
        column = written_model_field(type(row), name)
        if column is not None and name in names:
            sent[column] = names[name]
    return hidden_carrier_errors(
        type(row),
        sent,
        lambda carrier: read_attr(row, carrier.attname),
        info,
        _FORM_ASYNC_RECOURSE,
    )


def _modelform_write_step(
    mutation: DjangoModelFormMutation,
    info: Info[object, object],
    instance: models.Model | None,
    decoded: _DecodedForm,
    *,
    specs: Sequence[InputFieldSpec],
) -> models.Model | StepFailure:
    """Run the ``ModelForm`` ``write_step``: ``get_form`` -> ``is_valid`` -> ``form.save``.

    Constructs the form via the overridable ``get_form`` hook over the decoded bound
    data (its ``instance`` a row of the mutation's model or a subclass, else a
    ``ConfigurationError``: ``_require_backing_row``), runs ``is_valid()`` once (a failure
    maps ``form.errors`` onto the envelope via the reused
    ``validation_error_to_field_errors``) and, on an update, keeps the stored value of each
    column the input omitted, and of each ``disabled`` field's column, sent or omitted,
    where the form field's own cleaning rewrote it (``_keep_disabled_columns``), answers an
    update's explicit ``null`` on a required file field with its ``required`` error
    (``_required_file_clears``), refuses
    an explicit ``null`` a ``null=False`` column's own form field cleaned to a storable
    value as that column's field-keyed ``null`` error (``_coerced_null_fields``), stores
    ``NULL`` in a ``null=True`` column whose explicit ``null`` or create omission (no
    ``default``) its own form field cleaned to a value (through ``Field.save_form_data``, the call
    ``construct_instance`` made with the cleaned value; a consumer ``save()`` may still
    write another value), refuses a
    date, datetime, time, duration or decimal the write alias cannot store as that column's
    ``invalid`` error (``_unstorable_value_errors``), then writes through
    ``_modelform_save_or_field_errors`` (the form's save, split around
    ``commit=False`` on an update and a client-assigned-key create; the reused
    ``IntegrityError`` / ``ValidationError`` mappers, the update's ``conflict``, plus
    the unstorable ``null=False`` column ``null`` mapping). Returns the saved instance
    (the skeleton's ``refetch_optimized`` re-fetches it by pk under the optimizer plan) or a
    ``StepFailure`` on a validation / write failure. The saved instance is checked again as
    a row of the mutation's model: a ``save()`` that swapped ``form.instance`` is a
    ``ConfigurationError`` raised inside the pipeline transaction, so its write rolls back.
    """
    mutation_cls = type(mutation)
    if instance is not None:
        decoded = (decoded[0], _file_clears(decoded[1]), decoded[2])
    # Enabled again however the write ends: a field object a ``get_form`` hook shares across
    # forms is never left disabled for a later request.
    disabled: list[forms.Field] = []
    field_cleaning: _FieldCleaning = {}
    try:
        bound = _bound_form_or_field_errors(
            mutation_cls,
            mutation,
            info,
            decoded,
            instance=instance,
            specs=specs,
            disabled=disabled,
            field_cleaning=field_cleaning,
        )
        if bound[1] is not None:
            return StepFailure(bound[1])
        form: _ModelFormAny = bound[0]
        coerced_fields = _coerced_null_fields(form, field_cleaning, creating=instance is None)
        errors = _required_file_clears(form) or {
            field.name: [ValidationError(field.error_messages["null"], code="null")]
            for field in coerced_fields
            if not field.null
        }
        if not errors:
            for field in coerced_fields:
                field.save_form_data(form.instance, None)
            errors = _unstorable_value_errors(form)
        if errors:
            return StepFailure(_form_errors_to_field_errors(errors, specs))
        carrier_errors = _hidden_carrier_errors(form, decoded[0], info, specs)
        if carrier_errors:
            return StepFailure(carrier_errors)

        # The pinned-alias WRITE phase opens for exactly the form's save: the form
        # construction + ``is_valid()`` above are database-read-only under the
        # pipeline's phased alias guard.
        with pipeline_write_phase():
            write_error = _modelform_save_or_field_errors(
                form,
                mutation_cls,
                creating=instance is None,
                specs=specs,
                field_cleaning=field_cleaning,
            )
        if write_error is not None:
            return StepFailure(write_error)
        # The form's ``instance`` is the saved row, read again after the save.
        return _require_backing_row(mutation_cls, form, saved=True)
    finally:
        for field in disabled:
            field.disabled = False


def _plain_form_write_step(
    mutation: DjangoFormMutation,
    info: Info[object, object],
    decoded: _DecodedForm,
    *,
    specs: Sequence[InputFieldSpec],
) -> Literal[True] | StepFailure:
    """Run the plain-form ``write_step``: ``get_form`` -> ``is_valid`` -> ``perform_mutate``.

    Same construct/validate helper as ModelForm; the persist hook is
    ``perform_mutate`` (default ``form.save()`` if present, else no-op), whose
    ``IntegrityError`` / ``ValidationError`` maps to the envelope through
    ``save_or_field_errors``; a ``ValidationError`` keys by form field name, the
    same map ``_form_errors_to_field_errors`` uses. Returns ``True`` on success so
    the skeleton's model-less tail builds ``{ ok: true }``.
    """
    bound = _bound_form_or_field_errors(
        type(mutation),
        mutation,
        info,
        decoded,
        instance=None,
        specs=specs,
    )
    if bound[1] is not None:
        return StepFailure(bound[1])
    form = bound[0]

    # ``perform_mutate`` is the only write window (mirrors ``form.save`` /
    # ``serializer.save`` / ``instance.delete`` on the other flavors).
    with pipeline_write_phase():
        write_error = save_or_field_errors(
            lambda: mutation.perform_mutate(form, info),
            error_key_map=lambda: build_error_key_map(specs),
        )
    if write_error is not None:
        return StepFailure(write_error)
    return True


def _run_form_pipeline_sync(
    mutation_cls: _FormMutationClass,
    info: Info[object, object],
    data: object,
    id_: object,
) -> object:
    """Run the form-flavor rider of ``run_write_pipeline_sync`` (both form bases).

    ONE skeleton call serves both bases - the ``transaction.atomic()`` boundary
    + the locate preamble + the authorize-before-decode security ordering + the
    payload tail are single-sited in the skeleton, and the two form flavors
    share the form ``decode_step`` (form decode, naming an update's omitted fields)
    verbatim. The shared pipeline uses the primary type and operation to decide
    whether to locate a row. The primary type also selects the payload shape.

    The ``write_step`` dispatches on the mutation instance:

    - the ``ModelForm`` flavor (a real primary type) runs ``get_form`` ->
      ``is_valid`` -> ``form.save`` and the skeleton's optimizer re-fetch tail;
    - the plain ``DjangoFormMutation`` (``_primary_type is None``) has no row to
      locate, no object slot, and no re-fetch - the skeleton skips the locate
      and builds the ``{ ok, errors }`` payload while this flavor's write step
      runs ``perform_mutate``.

    This is the single sync body the async path wraps in one
    ``sync_to_async(thread_sensitive=True)`` call.
    """
    # Every error of the request is keyed through the names the executing schema published.
    specs = published_input_specs(info, mutation_cls._input_field_specs)

    def write_step(
        mutation: DjangoModelFormMutation | DjangoFormMutation,
        instance: models.Model | None,
        decoded: _DecodedForm,
    ) -> models.Model | Literal[True] | StepFailure:
        if isinstance(mutation, DjangoFormMutation):
            return _plain_form_write_step(mutation, info, decoded, specs=specs)
        return _modelform_write_step(mutation, info, instance, decoded, specs=specs)

    return run_write_pipeline_sync(
        mutation_cls,
        info,
        data,
        id_,
        decode_step=lambda instance: _decode_form_data(
            mutation_cls,
            data,
            info,
            instance=instance,
            specs=specs,
        ),
        write_step=write_step,
    )


# Publish the form entry through the shared ``make_resolver_entry`` factory (spec-038
# Decision 8). ``resolve_form_sync`` normalizes the ``UNSET``-default kwargs to
# ``_run_form_pipeline_sync`` (the plain flavor never passes ``id``, so it defaults to
# ``UNSET`` and the plain body ignores it). Both form bases' ``resolve_sync`` seams
# delegate here by name.
resolve_form_sync: _SyncResolverEntry[_FormMutationClass] = make_resolver_entry(
    _run_form_pipeline_sync,
)

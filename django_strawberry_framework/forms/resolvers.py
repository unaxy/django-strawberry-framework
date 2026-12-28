"""The sync + async form-mutation resolver pipeline.

The form flavor of ``mutations/resolvers.py::run_write_pipeline_sync``. The locate, the
authorization, the transaction, the re-fetch and the payload are that skeleton's; this module
supplies the decode step and the write step (spec-038 Decision 8):

    (update) locate -> authorize -> decode -> construct + validate-once
            -> write -> (ModelForm) re-fetch -> payload

**Authorize runs BEFORE the relation decode**: the decode issues visibility-scoped ``get_queryset``
queries, so running it pre-auth would let an unauthorized caller probe related-object visibility by
id. For ``update`` the locate comes first, since object-level permissions need the instance.

- **Decode** (``_decode_form_data``): form-keyed data, and uploads apart from it. Every relation
  id, a GlobalID or a raw pk, single or in a list, is checked against the rows the related primary
  type's ``get_queryset`` shows the caller, before any form sees it, and a hidden row answers as a
  missing one. The form's own queryset is only a second guard.
- **Construct and validate** (``_bound_form_or_field_errors``): the form is built once and
  ``is_valid()`` runs once, each value bound under the keys the form's widgets read
  (``_bind_under_form_keys``). An update disables each field its input omitted and nothing bound,
  file fields excepted (``_disable_omitted``), so Django validates the whole row from its stored
  values. The column then keeps the stored value where only the field's own cleaning changed it
  (``_keep_disabled_columns``), and Django's refusal of a value the request did not send does not
  quote it (``_withhold_value``); a message a consumer's own ``clean`` hook raises is sent as
  worded. A ``clean_<field>``, form ``clean()`` or model ``clean()`` value equal to the field's
  own cleaning cannot be told from it, so a consumer ``save()`` is where such a value is written.
- **Write** (``_modelform_save_or_field_errors``): an update, and a create over a client-assigned
  key, call the form's ``save()`` with ``commit=False``, so work an override does only when
  committing does not run there. A plain form runs ``perform_mutate``.

The ``ModelForm`` re-fetch is by pk WITHOUT the visibility filter and, under the mutation
operation, introduces no ``.only(...)`` on a queryset that carries none (spec-038 Decision 9).

The async path runs this sync body in one ``sync_to_async(thread_sensitive=True)`` call, so an
``async def get_queryset`` raises ``SyncMisuseError`` on either path.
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
    column_verdict,
    decode_field_handlers,
    decode_provided_fields,
    decode_visible_relation,
    decode_visible_relation_ids,
    hidden_carrier_errors,
    refused_save,
    unstorable_columns,
)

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

    The column holds the value of ``ForeignKey.target_field``, and the bound field looks its choice
    up by ``to_field_name or "pk"``. A generated field always names the same column; a declared one
    keyed by another does not, a ``to_field_name``-less field over a ``to_field`` FK included.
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

    ``ModelChoiceField.to_python`` answers ``None`` for any value in the field's ``empty_values``
    before it looks a choice up, so a related row keyed by one (a ``to_field_name`` column holding
    ``""`` or ``NULL``) cannot be named through the field: binding the key would clear an optional
    relation or report a required one as missing. ``form_key`` is ``None`` when no related row
    resolves (a dangling stored key), which is refused the same way. ``value`` is the error's
    parameter.

    Only single relations reach it: a ``ModelMultipleChoiceField`` looks every member key up, so
    ``_decode_form_relation_multi`` binds a member keyed ``""`` as is.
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

    The form coloring of ``utils/write_values.py::decode_visible_relation``, which owns the type
    check and the visibility read: a hidden, missing, wrong-model or uncoercible id, and a visible
    row whose stored key (``key_attname``) is ``NULL``, are its field-keyed ``FieldError``, and a
    hidden row is not told from a missing one.

    ``related_model`` is the target the build recorded on the reverse-map spec, never
    ``form_field.queryset.model``: ``form_field`` is the class-level field, whose ``queryset`` is
    ``None`` when the form assigns it in ``__init__``.

    A value in the field's ``empty_values`` (``null`` included) is a clear, not an id: it passes
    through unchanged, so the bound form's own validation decides whether the relation is required.

    A visible row whose form key the field cleans to empty is the field's own ``invalid_choice``
    error (``_unrepresentable_choice``), and no form is bound: binding that key would drop the
    relation the client named.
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

    One visibility query whatever the list's length (``decode_visible_relation_ids``). The first
    member in list order that fails answers for the list, a text error keyed to its element
    (``boundWith.1``).

    **A list element is never a clear.** Only the whole value is tested against ``empty_values``.
    An element such as a raw text pk ``""`` gets the full decode: bound undecoded, the
    ``ModelMultipleChoiceField`` would look it up as a real key and could link a row its related
    type's ``get_queryset`` hides.

    An explicit ``null`` and an empty list decode to ``[]``, and the bound form decides whether the
    field is required. This differs on purpose from the model flavor, which refuses a ``null`` M2M
    (``mutations/resolvers.py::_decode_relation_id_list``): in a Django form an empty value clears
    an optional M2M.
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

    Both mappings are keyed by form field name. ``specs`` are the reverse-map records as the
    executing schema published them, and each provided value goes by its ``kind``: an upload to
    ``provided_files``, since a bound Django form reads uploads from ``files=`` and never
    ``data=``, everything else to ``provided_data``.

    ``omitted`` names the declared fields an update's input left out, those ``Meta.fields`` /
    ``Meta.exclude`` keep out of the input included; a create and a plain form have none. The first
    decode ``FieldError`` is returned as the ``StepFailure``, before any form is bound.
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

    ``errors`` has the ``form.errors.as_data()`` shape, binding errors collected before validation
    included. Each name becomes the GraphQL input name ``specs`` publish, whether or not the
    request sent the field; a field outside the input keeps its form name, and ``NON_FIELD_ERRORS``
    is ``"__all__"``. ``withheld`` names the fields whose errors must not quote the value they
    refuse (``_withhold_value``).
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

    The decode reads each relation key off a row of the input's target model through the
    class-level field's ``to_field_name``. The bound form looks that key up through ITS field,
    which an ``__init__`` or ``get_form`` override may have rebuilt. So for every name of
    ``form_data`` (an update's omitted names included) whose two fields are both model-choice
    fields, the bound queryset must be over the target or a subclass of it, and both keys must
    name one column (``_choice_key_identity``).
    Otherwise the form could link a row the decode never admitted, one the target's visibility
    query hides included: the request is a ``ConfigurationError`` before ``is_valid()``, nothing
    written.

    The target is the backing column's related model, else the class-level field's queryset
    model, and the check needs one. Reassigning the queryset over the same model and key
    agrees. With a target known, a bound field with no queryset is left to the form's own
    validation, as are one that is no longer a model-choice field and a name the form does not
    declare.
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
    ``form.add_prefix(name)``, the key the package binds a field's whole value under. The parts a
    multi-key widget reads are bound beside it (``_bind_under_form_keys``), so an explicit ``null``
    reads as ``None`` here for every widget. A ``MultiValueDict`` answers its last value.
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

    ``parts`` are the form-data entries the field's widget reads ``value`` from under that key
    (``utils/widgets.py::widget_entries``). A value the widget cannot read answers its
    ``ValidationError`` instead: a list longer than a ``SplitArrayWidget``'s ``size``, an aware
    datetime a ``SplitDateTimeWidget`` cannot split in the current time zone. Any other exception
    propagates, the ``ConfigurationError`` of a ``decompress`` that answers no list or tuple
    included. A ``disabled`` field reads no data, so its value is bound whole under the one key,
    never split nor refused.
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

    Into ``form.files`` when ``files`` is set, else ``form.data``, where ``_bound_form_value``
    reads them. The bound mapping is replaced, never mutated. A ``MultiValueDict`` is copied and
    each value set as its value list, since unpacking one into a ``dict`` would bind every other
    field's raw value list. The copy is shallow: ``QueryDict.copy()`` deep-copies every value,
    which a ``TemporaryUploadedFile`` refuses.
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

    The package binds by bare field name, but a form reads a field from the keys its widget reads
    under ``form.add_prefix(name)``: a prefixed form, and a widget reading several keys
    (``SplitDateTimeWidget``'s ``<name>_0`` / ``<name>_1``), would otherwise read none of the
    client's values. It runs on the built form, before the package or ``is_valid()`` reads it; the
    form's own ``__init__`` sees the field-keyed mapping.

    The rule is by content, each mapping on its own. One holding the bare name of a field the form
    reads under other keys, and none of those keys, is re-keyed: each such value whole under
    ``form.add_prefix(name)`` and in parts under its widget's keys (``_widget_parts``). One already
    holding such a key was keyed by its builder, wholly or partly, and is left as bound, except
    that a multi-key widget's missing parts are bound beside the whole value
    (``_kept_whole_values``). ``form.files`` is re-keyed under the prefix alone. Any other key (a
    CSRF token, an extra value a consumer ``clean()`` reads) stays. The bound mapping is replaced
    by a copy, never mutated, and ``is_bound`` is unaffected: it reads only whether a mapping was
    passed.

    Returns the errors of each field whose value its widget cannot read, by field name.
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

    Every key its widget reads (``utils/widgets.py::widget_keys``). A ``disabled`` field's keys are
    listed too, though ``_widget_parts`` binds its value whole under ``form.add_prefix(name)``.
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

    A ``ModelForm`` saves the row its ``instance`` holds, so a form over another model would write
    that model's table, and a coincident pk would answer success with another row's data. The check
    is the instance's real class, which a lazy proxy fails unevaluated, never the form class's
    ``Meta.model``: a ``ModelForm`` over another model handed the located row writes the located
    row's table. An MTI child or a proxy subclass passes.

    Read before ``is_valid()`` (``saved=False``), so a wrong form is a ``ConfigurationError`` with
    nothing written, and again after the save (``saved=True``), so a consumer ``save()`` that
    swapped ``form.instance`` fails inside the pipeline transaction and its write rolls back.
    """
    model = mutation_cls._mutation_meta.backing_model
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

    Returns ``(form, None)``, or ``(None, errors)`` keyed through the request's published
    ``specs``. ``holder`` is the mutation instance whose ``get_form`` hook builds the form. A form
    ``get_form`` returns already validated (``cleaned_data`` set) is a ``ConfigurationError``
    before any bind: a veto belongs in the form's ``clean()``. So is a ``ModelForm`` whose
    ``instance`` is no row of the mutation's model (``_require_backing_row``).

    On an update, the omitted fields nothing was bound for are disabled, file fields excepted
    (``_omitted_unbound``, ``_disable_omitted``) and their columns keep the stored value where only
    the field's own cleaning changed it (``_keep_disabled_columns``). Each field object disabled
    here is appended to ``disabled``, for the caller to enable again once the write is done;
    ``field_cleaning`` receives what the fields' own cleaning did (``_observe_field_cleaning``).

    A value its widget cannot read is that field's error before ``is_valid()`` runs. Any exception
    ``is_valid()`` raises is the application's and propagates.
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

    Such a field is disabled (``_disable_omitted``), except a file field
    (``converter.form_field_kind``), which stays enabled and cleans the omitted upload's ``None``:
    Django would clean a disabled one's initial, the stored ``FieldFile``, with a storage
    ``size()`` read, or hand it to a custom field's ``clean()``.

    ``False`` for a field the form no longer declares or the consumer declared ``disabled``, and
    for one a hook or the form's ``__init__`` bound a value for under any key it reads
    (``_binds_nothing``). A key a sent field reads too (``sent_keys``) is not the consumer's: a
    declared ``value_year`` beside a ``SelectDateWidget``'s ``value``. Key presence decides, never
    ``value_omitted_from_data``.
    """
    field = form.fields.get(name)
    return (
        field is not None and not field.disabled and _binds_nothing(form, name, ignored=sent_keys)
    )


def _disable_omitted(form: forms.BaseForm, name: str) -> dict[str, list[ValidationError]]:
    """Disable the omitted field ``name`` so Django cleans its initial, the stored value.

    Returns the field's error, in the ``form.errors.as_data()`` shape, when that initial cannot be
    cleaned: one its widget cannot present (``utils/widgets.py::widget_entries``), or a stored
    foreign key ``_unrepresentable_choice`` refuses.

    The initial is set here where ``ModelForm`` does not leave one the field can clean:

    - A column that is editable, or that the form writes (``_form_writes``), with no initial of its
      own or the consumer's, gets its stored value.
    - A forward M2M under a field that is no model-choice field gets each related row's stored key,
      never the row (``_form_key_of``).
    - Under a ``SplitArrayWidget`` the ``BoundField.initial`` is the list the widget reads back,
      since ``SplitArrayField.clean`` indexes ``size`` elements and never pads; ``form.initial``
      keeps the value.
    - A foreign key whose initial is still the stored key, under a model-choice field that looks
      it up by another column, gets the related row's ``prepare_value``.

    One field object the form holds under another name too is a ``ConfigurationError``: disabling
    it would drop a value sent for the other name. ``form.fields`` is the form's own copy, so the
    class is untouched.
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
    # ``model_to_dict`` reads an M2M as its related rows.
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

    ``clean_fields()`` converts each value and ``validate_unique()`` / ``validate_constraints()``
    bind it in a query, where the refusal is no ``ValidationError`` (an ``OverflowError``, SQLite's
    ``ValueError``, PostgreSQL's ``DataError``): ``ModelForm`` does not catch it, and a conditional
    ``UniqueConstraint`` swallows it as a violation. So for the length of ``is_valid()`` each of
    the three is shadowed on ``form.instance``, a model's own override included, and the instance's
    own attributes are put back after.

    Before the original runs, each cleaned column outside its ``exclude`` whose value
    ``_unstorable_value_errors`` refuses is added as the form field's ``invalid`` error and joins
    ``exclude``. It is added with ``form.add_error``, so ``ModelForm._update_errors`` never swaps
    in the form field's own ``invalid`` message. A column in ``kept``, and one the form declares no
    field for, join without an error: the check after ``is_valid()`` answers them.

    While the two querying checks run, a ``""`` in a column that stores no empty string
    (``_refuses_blank``) reads as ``None``, the value the column stores for it, since a lookup
    refuses the ``""`` with an exception of its own. ``_write_empty_values`` runs before the first
    check, and date checks run under ``utils/query_bind.py::date_checks_guarded``. A column
    ``clean_fields()`` refuses leaves ``observed``, as one its form field refused never joins it.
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

    ``construct_instance`` writes the form field's own cleaning of a disabled field's initial (a
    ``CharField``'s ``strip``, its ``""`` for ``NULL``, a ``DateTimeInput``'s zeroed microseconds),
    which is no value anyone sent. Where the instance still holds that cleaning it gets the stored
    value back, a foreign key's non-null key through its ``attname`` because
    ``ForeignKey.save_form_data`` takes a row. Any other value is consumer code's, one cleaned
    from an initial it set included, and is written.

    A file field other than a ``FileField`` that nothing bound is enabled and cleans ``None``: it
    gets its stored file back only where the cleaned value and the instance's are both empty, so a
    non-empty value a hook or a model ``clean()`` sets is written. A ``FileField`` is never in
    ``stored``: it cleans the omitted upload to the stored file itself, so an empty value there is
    a ``clean_<field>``'s and is written.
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
    model: type[models.Model],
    error: BaseException,
) -> list[_FieldAny]:
    """Return the columns the refused save of ``form.instance`` wrote and cannot store.

    ``model`` is the mutation's model and ``error`` the caught exception. Only the save that raised
    it counts, and only when it saved ``form.instance`` (``utils/write_values.py::refused_save``);
    with no such save the answer is empty. A save with ``update_fields`` leaves every other column
    unread, so a deferred one is never loaded. It reads the instance, never the database, so it is
    safe after a failed write left the transaction unusable.

    An optional form field cleans a ``null`` or an omission to its empty value, and no model
    validation reads it: ``Model.clean_fields`` skips a ``blank=True`` column's empty value, and
    ``BaseModelForm._get_validation_exclusions`` leaves out a ``blank=False`` column whose form
    field is optional. The walk over ``None``, and the rule that columns are named only when the
    save's own exception is one of them refusing its value, are
    ``utils/write_values.py::unstorable_columns``. This flavor adds a ``""``:

    - on a ``null=False`` column that stores no empty string (``_is_unstorable_blank``);
    - on a ``null=True`` column whose ``to_python`` refuses it (``_blank_type_errors``). Only
      consumer code leaves one there: a client's ``null`` is stored as ``NULL``
      (``_coerced_null_fields``).
    """
    refused = refused_save(model, error)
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

    Django's own verdict on the value, so the column's code, message and ``params`` are sent as is,
    a custom or translated message included. Empty for any other value, for a ``null=False`` column
    (its ``""`` is the ``null`` error, ``_is_unstorable_blank``), for a column whose ``to_python``
    accepts ``""``, and for one whose ``to_python`` raises anything else (an ``ArrayField``'s
    ``json.loads``), which must not replace the save's own exception.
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

    A ``null=True`` column is never named: a client's ``null`` or create omission is stored there
    as ``NULL`` before the save (``_coerced_null_fields``), and a ``""`` consumer code sets answers
    the column's own ``to_python`` refusal (``_blank_type_errors``).
    """
    return not field.null and _refuses_blank(field, value)


def _binds_nothing(form: forms.BaseForm, name: str, *, ignored: Container[str] = ()) -> bool:
    """Whether the bound form holds nothing, in ``data`` or ``files``, for its field ``name``.

    Every key the field reads counts (``_form_keys``), so parts a hook binds under a multi-key
    widget's own keys are a value. A key in ``ignored`` does not count. Not the widget's
    ``value_omitted_from_data``: ``CheckboxInput`` answers ``False`` for an absent key.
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

    The form field cleaned an explicit ``null`` to something else (``CheckboxInput``'s ``False``, a
    ``CharField``'s ``""``, an array field's ``[]``), so the save would store a value the client
    never sent. The caller refuses a ``null=False`` column named here with its ``null`` error and
    stores ``NULL`` in a ``null=True`` one. On a ``creating`` form an omitted field counts as the
    ``None`` when nothing is bound under any key it reads (``_binds_nothing``) and its column is
    ``null=True`` with no ``default``.

    Only the form field's own cleaning is named. On a ``null=True`` column the instance must still
    hold it (``_holds_own_cleaning``), so a value a ``clean_<field>``, form ``clean()`` or model
    ``clean()`` sets is written; one equal to the field's own cleaning cannot be told from it and
    is named, so a consumer ``save()`` is the place to write such a value. On a ``null=False``
    column the cleaned data is compared instead, so an explicit ``null`` is refused whatever a
    model ``clean()`` sets, as the model flavor refuses it before any ``clean()``.

    Not named: a ``disabled`` field's column; one ``construct_instance`` never writes; a
    ``null=True`` text column holding ``""``, Django's empty value for it; and a ``None``, or a
    ``""`` a ``null=False`` column cannot store, left to the save-time diagnosis
    (``_unstorable_cleaned_fields``) because a consumer ``save()`` may still fill it in
    (django-trac 13776 / 20205).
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

    Django's form fields do not refuse every value the database does, and a ``clean_<field>``, form
    ``clean()`` or model ``clean()`` may set any value, so a valid form can carry one the database
    refuses at ``save()``, or stores but cannot read back. Every concrete column the cleaned data
    names is read from ``form.instance``, the value the save writes, and held to
    ``utils/errors.py::unstorable_value`` on the write pipeline's pinned alias; a refused column
    answers its ``invalid`` error under its form field name.

    Inside ``is_valid()`` it answers the columns outside ``skip``
    (``_unstorable_values_kept_from_checks``). The call after it answers the columns an update
    keeps and a value no check held, such as one a model ``clean()`` sets under a form
    ``clean()`` that skips ``super().clean()``.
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

    A Django ``FileField`` reads ``None`` as "no change" and ``False`` as "clear". An omitted file
    is never in ``provided_files``, so a ``None`` there is the client's explicit ``null``. Another
    file field would clean the ``False`` its own way (a ``CharField`` with a ``FileInput`` to the
    text ``"False"``, stored as the file's name), so ``_bound_form_or_field_errors`` binds ``""``
    for one still holding it. A create has no stored file to clear and keeps the ``None``.
    """
    return {name: False if value is None else value for name, value in provided_files.items()}


def _required_file_clears(form: forms.BaseForm) -> dict[str, list[ValidationError]]:
    """Map each required file field the bound form was asked to clear to its ``required`` error.

    A required ``FileField`` cannot clear: ``clean(False, initial)`` returns the stored file, so
    ``is_valid()`` passes and the save would report success with the file the client asked to
    remove. The error is the form field's own ``required`` message, the answer the same ``null``
    gets on a create. A ``disabled`` field ignores the bound value.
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

    A ``disabled`` field (the consumer's, or one the input omitted) whose initial is the stored
    members, or that has none (Django gives a non-editable relation's field none), and whose
    cleaned value is still the object the field's own cleaning returned, unchanged, gives its
    relation no value. ``form.save_m2m()`` would set the members read before the save again,
    undoing what the form's ``save()``, the model's or a signal receiver did to the relation, so
    for that call the relation joins the ``Meta.exclude`` of a copy of the form's options, since
    the form class shares the original. ``cleaned_data`` keeps the value for an override of either
    method. Any other value is written, one naming the stored members included.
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

    An update, and a create over a client-assigned key
    (``mutations/resolvers.py::adds_by_update_first``), split the save as Django's admin does: the
    form's ``save()`` runs with ``commit=False``, the package saves the row it returned and calls
    ``form.save_m2m()``. The create is an INSERT, so a row committed under that key meanwhile is
    the ``constraint`` envelope, never overwritten; the update is an UPDATE, so a located row
    deleted meanwhile is the ``conflict`` envelope, never re-INSERTed. Work a ``ModelForm.save()``
    override does only when committing does not run there, and an override that saves the instance
    itself under ``commit=False`` makes Django's plain ``save()``. Any other create is one
    ``form.save()``.

    ``IntegrityError`` and consumer ``ValidationError`` map through the shared save mappers, keyed
    by ``utils/errors.py::save_time_error_key_map``. On top is the one failure a VALID
    ``ModelForm`` reaches by itself: a column the form cleaned to an empty value it cannot store.
    The exception is the trigger, never the diagnosis: only when ``_unstorable_cleaned_fields``
    names such a column does the failure become that column's ``null`` error, in the column's own
    message, or, on a ``null=True`` column, its ``to_python`` refusal. Otherwise an
    ``IntegrityError`` is the ``"__all__"`` envelope and a ``ValueError`` or ``DataError``
    propagates.

    The instance is read AFTER the save attempt, not before, which keeps Django's
    ``blank=True, null=False`` contract (django-trac 13776 / 20205): a consumer ``save()`` that
    fills the value in never sees the guard.
    """

    def save() -> None:
        model = mutation_cls._mutation_meta.backing_model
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
            unstorable_fields = _unstorable_cleaned_fields(form, model, exc)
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
        return save_time_error_key_map(specs, mutation_cls._mutation_meta.backing_model)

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

    Between validation and the save come four refusals, each with nothing written: an update's
    ``null`` on a required file field (``_required_file_clears``), an explicit ``null`` a
    ``null=False`` column's form field cleaned to a storable value (``_coerced_null_fields``), a
    value the write alias cannot store (``_unstorable_value_errors``), and a carrier column naming
    a hidden or missing row (``_hidden_carrier_errors``). A ``null=True`` column
    ``_coerced_null_fields`` names is set to ``NULL``; a consumer ``save()`` may still write
    another value.

    Returns the saved instance, which the skeleton re-fetches by pk, or a ``StepFailure``. The
    instance is checked again after the save, inside the pipeline transaction
    (``_require_backing_row``).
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

    An ``IntegrityError`` / ``ValidationError`` from ``perform_mutate`` maps to the envelope
    through ``save_or_field_errors``, a ``ValidationError`` keyed by form field name. Returns
    ``True`` on success, which the skeleton's model-less tail answers as ``{ ok: true }``.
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

    Both flavors share the decode step, and the mutation instance picks the write step. The
    skeleton reads the primary type: the plain form has none, so it has no locate, no object slot
    and no re-fetch, and answers ``{ ok, errors }``. The ``ModelForm`` re-fetch keeps
    ``select_related`` / ``prefetch_related`` and introduces no ``.only(...)``
    (spec-038 Decision 9).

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


# Both form bases' ``resolve_sync`` seams delegate here by name. The plain flavor never
# passes ``id``, so it defaults to ``UNSET`` and the plain body ignores it.
resolve_form_sync: _SyncResolverEntry[_FormMutationClass] = make_resolver_entry(
    _run_form_pipeline_sync,
)

"""Live HTTP form updates over omitted columns and JSON form fields: what each stores.

An omitted value the form refuses blocks the update, and the error never quotes it: the client
did not send it and may have no other way to read it. The model and serializer flavors never
validate it.
"""

from __future__ import annotations

import datetime
import json
from collections.abc import Callable, Mapping

import pytest
import strawberry
from apps.library import models as library_models
from django import forms
from django.contrib.postgres.utils import prefix_validation_error
from django.contrib.postgres.validators import KeysValidator
from django.core.exceptions import ValidationError
from django.core.validators import (
    FileExtensionValidator,
    MaxLengthValidator,
    MaxValueValidator,
    RegexValidator,
)
from django.db import models
from django.test import override_settings
from form_rows import (
    WRITTEN,
    FormRowMount,
    mutation_schema,
    row_form,
    row_model,
    stored_rows,
)
from graphql_client import JSONObject
from rest_framework import serializers
from typing_extensions import Never, override

from django_strawberry_framework import (
    DjangoModelFormMutation,
    DjangoMutation,
    DjangoMutationField,
    DjangoType,
    finalize_django_types,
)
from django_strawberry_framework.rest_framework.sets import SerializerMutation
from django_strawberry_framework.utils._narrowing import dict_of, pk_of, read_attr
from django_strawberry_framework.utils.typing import call_forwarded, object_result
from tests._idioms import STORED_JSON, model_tables

pytestmark = pytest.mark.usefixtures("private_registry")

_MOUNT = FormRowMount(
    __name__,
    "graphql-form-omitted-values/",
    async_route="graphql-form-omitted-values-async/",
)
urlpatterns = _MOUNT.urlpatterns

#: A ``get_form_kwargs`` as a mutation declares it, by the attribute name it is declared under.
_Hooks = Mapping[str, object]


def _update(
    model_class: type[models.Model],
    form_class: type[forms.BaseForm],
    stored: Mapping[str, object],
    *,
    sent: Mapping[str, object] | None = None,
    hooks: _Hooks | None = None,
) -> JSONObject:
    """Update a row holding ``stored``, sending ``title`` and ``sent``."""
    data = {"title": "New", **(sent or {})}
    return _MOUNT.update_row(
        model_class,
        form_class,
        "sync",
        data,
        stored,
        hooks,
    )


def _form_kwargs_hook(
    edit: Callable[[dict[str, object], models.Model], Mapping[str, object]],
) -> _Hooks:
    """A ``get_form_kwargs`` overriding the package's keywords with ``edit`` of its data and row."""

    def get_form_kwargs(
        self: DjangoModelFormMutation,
        info: strawberry.Info[object, object],
        *,
        data: dict[str, object],
        files: dict[str, object],
        instance: models.Model,
    ) -> dict[str, object]:
        edited = edit(data, instance)
        kwargs = DjangoModelFormMutation.get_form_kwargs(
            self,
            info,
            data=data,
            files=files,
            instance=instance,
        )
        return {**kwargs, **edited}

    return {"get_form_kwargs": get_form_kwargs}


def _binding_a_copy(bound: Mapping[str, object]) -> _Hooks:
    """A hook giving the form a copy of the package's data that also holds ``bound``."""
    return _form_kwargs_hook(lambda data, _row: {"data": {**data, **bound}})


def _binding_in_place(bound: Mapping[str, object]) -> _Hooks:
    """A hook setting ``bound`` in the data mapping it is handed."""

    def edit(data: dict[str, object], _row: models.Model) -> Mapping[str, object]:
        data.update(bound)
        return {}

    return _form_kwargs_hook(edit)


def _passing_initial(initial: Mapping[str, object]) -> _Hooks:
    """A hook passing ``initial`` as the form's own."""
    return _form_kwargs_hook(lambda _data, _row: {"initial": initial})


def _passing_a_fresh_row(**held: object) -> _Hooks:
    """A hook giving the form a fresh copy of the row, holding ``held``."""

    def edit(_data: dict[str, object], row: models.Model) -> Mapping[str, object]:
        fresh = type(row)._base_manager.get(pk=pk_of(row))
        vars(fresh).update(held)
        return {"instance": fresh}

    return _form_kwargs_hook(edit)


# ---------------------------------------------------------------------------
# Text and datetime columns
# ---------------------------------------------------------------------------

_STAMP = datetime.datetime(2020, 1, 2, 3, 4, 5, tzinfo=datetime.timezone.utc)
_PRECISE_STAMP = _STAMP.replace(microsecond=123456)
_OTHER_STAMP = datetime.datetime(2021, 2, 3, 4, 5, 6, 654321, tzinfo=datetime.timezone.utc)
#: A stored datetime whose local midnight under ``Asia/Tokyo`` falls before year 1.
_YEAR_ONE_STAMP = datetime.datetime(1, 1, 1, 3, 4, 5, tzinfo=datetime.timezone.utc)


class _DateOfStamp(forms.DateField):
    """A ``DateField`` that reads a datetime as its date: lossy over a ``DateTimeField``."""

    @override
    def to_python(
        self,
        value: str | datetime.datetime | datetime.date | None,
    ) -> datetime.date | None:
        if isinstance(value, datetime.datetime):
            return value.date()
        return super().to_python(value)


def _stamp_model() -> type[models.Model]:
    """A row with a nullable datetime column ``at``."""
    return row_model(at=models.DateTimeField(null=True, blank=True))


@pytest.mark.filterwarnings("ignore:DateTimeField .* received a naive datetime:RuntimeWarning")
@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize(
    ("time_zone", "stamp"),
    [
        pytest.param("UTC", _STAMP, id="utc"),
        pytest.param("Asia/Tokyo", _YEAR_ONE_STAMP, id="tokyo-year-one"),
    ],
)
def test_an_omitted_datetime_under_a_lossy_date_field_is_kept(
    time_zone: str,
    stamp: datetime.datetime,
) -> None:
    """A ``DateField`` subclass over a ``DateTimeField`` keeps the omitted stored datetime.

    The form field cleans the stored datetime to its date, which ``Model.clean_fields``
    converts to local midnight. The row keeps the stored datetime: never midnight, and
    under ``Asia/Tokyo`` never the ``invalid`` error year 1's local midnight would answer.
    """
    model_class = _stamp_model()
    form_class = row_form(model_class, at=_DateOfStamp())
    with model_tables(model_class), override_settings(TIME_ZONE=time_zone):
        payload = _update(model_class, form_class, {"at": stamp})
        assert payload == WRITTEN
        assert stored_rows(model_class, "title", "at") == [("New", stamp)]


@pytest.mark.filterwarnings("ignore:DateTimeField .* received a naive datetime:RuntimeWarning")
@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize(
    "sent",
    [pytest.param({}, id="omitted"), pytest.param({"at": "2020-01-02"}, id="sent")],
)
def test_a_disabled_lossy_date_field_keeps_the_stored_datetime(sent: dict[str, object]) -> None:
    """A disabled ``DateField`` subclass over a ``DateTimeField`` keeps the stored datetime.

    Django cleans the disabled field's initial and ignores a value sent for it, so the
    column is kept whether the input omits the field or sends one: under ``Asia/Tokyo``
    year 1's local midnight, the date's conversion, is never the ``invalid`` error.
    """
    model_class = _stamp_model()
    form_class = row_form(model_class, at=_DateOfStamp(disabled=True, required=False))
    with model_tables(model_class), override_settings(TIME_ZONE="Asia/Tokyo"):
        payload = _update(model_class, form_class, {"at": _YEAR_ONE_STAMP}, sent=sent)
        assert payload == WRITTEN
        assert stored_rows(model_class, "title", "at") == [("New", _YEAR_ONE_STAMP)]


def _lowered_note(form: forms.BaseForm) -> str:
    """A ``clean_note`` lowering the cleaned note."""
    return str(dict_of(form.cleaned_data)["note"]).lower()


def _note_from_title(form: forms.BaseForm) -> None:
    """A form ``clean()`` deriving ``note`` from ``title``."""
    form.cleaned_data["note"] = f"about {form.cleaned_data['title']}"


_PADDED = "  Padded  "


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize(
    ("form_attrs", "hooks", "note"),
    [
        pytest.param({}, _binding_a_copy({"note": "  bound  "}), "bound", id="hook-binds-note"),
        pytest.param(
            {},
            _binding_in_place({"note": "  bound  "}),
            "bound",
            id="hook-sets-note-in-place",
        ),
        pytest.param({"clean_note": _lowered_note}, {}, "padded", id="clean-note"),
        pytest.param({"clean": _note_from_title}, {}, "about New", id="form-clean"),
        pytest.param(
            {"note": forms.CharField(disabled=True, required=False)},
            _binding_a_copy({"note": "  bound  "}),
            _PADDED,
            id="disabled",
        ),
        pytest.param({}, _passing_a_fresh_row(), _PADDED, id="fresh-row"),
    ],
)
def test_an_omitted_text_column_is_kept_unless_consumer_code_sets_another_value(
    form_attrs: Mapping[str, object],
    hooks: _Hooks,
    note: str,
) -> None:
    """An omitted ``note`` keeps its stored value unless consumer code set another.

    A ``get_form_kwargs`` binding its own ``note`` (in a copy of the data or set in place in
    the mapping it is handed), a ``clean_note`` and a form ``clean()`` setting one are the
    consumer's and are written. A ``disabled`` field ignores the hook's bound value and
    cleans its initial, the stored value, so the stored value is kept; so is it under a hook
    handing the form a fresh copy of the row.
    """
    model_class = row_model(note=models.TextField(blank=True))
    form_class = row_form(model_class, **form_attrs)
    with model_tables(model_class):
        payload = _update(model_class, form_class, {"note": _PADDED}, hooks=hooks)
        assert payload == WRITTEN
        assert stored_rows(model_class, "title", "note") == [("New", note)]


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize(
    "stored",
    [pytest.param(_PADDED, id="padded-text"), pytest.param(None, id="null")],
)
def test_a_value_sent_for_a_disabled_text_field_keeps_the_stored_value(stored: str | None) -> None:
    """A ``disabled`` ``CharField`` ignores the value sent and keeps the column as stored.

    Django cleans the stored value in its place, to its stripped text or, for ``NULL``, to
    ``""``; neither is written, while the ``title`` sent beside it is.
    """
    model_class = row_model(note=models.TextField(null=True, blank=True))
    form_class = row_form(model_class, note=forms.CharField(disabled=True, required=False))
    with model_tables(model_class):
        payload = _update(model_class, form_class, {"note": stored}, sent={"note": "sent"})
        assert payload == WRITTEN
        assert stored_rows(model_class, "title", "note") == [("New", stored)]


def _another_stamp() -> datetime.datetime:
    """An ``initial`` a hook gives as a callable."""
    return _OTHER_STAMP


def _presents_another_stamp(form: forms.BaseForm, field: forms.Field, field_name: str) -> object:
    """A form's own ``get_initial_for_field``, answering another instant for ``at``."""
    if field_name == "at":
        return _OTHER_STAMP
    return object_result(forms.BaseForm.get_initial_for_field, form, field, field_name)


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize(
    (
        "form_field",
        "form_attrs",
        "hooks",
        "at",
    ),
    [
        pytest.param(
            forms.SplitDateTimeField(disabled=True, required=False),
            {},
            {},
            _PRECISE_STAMP,
            id="split-widget",
        ),
        pytest.param(
            forms.DateTimeField(disabled=True, required=False),
            {},
            _passing_initial({"at": _PRECISE_STAMP}),
            _PRECISE_STAMP,
            id="initial-the-stored-value",
        ),
        pytest.param(
            forms.DateTimeField(disabled=True, required=False),
            {},
            _passing_initial({"at": _OTHER_STAMP}),
            _OTHER_STAMP.replace(microsecond=0),
            id="initial-another-value",
        ),
        pytest.param(
            forms.DateTimeField(disabled=True, required=False),
            {},
            _passing_initial({"at": _another_stamp}),
            _OTHER_STAMP.replace(microsecond=0),
            id="initial-a-callable",
        ),
        pytest.param(
            forms.DateTimeField(disabled=True, required=False),
            {"get_initial_for_field": _presents_another_stamp},
            {},
            _OTHER_STAMP,
            id="get-initial-for-field",
        ),
    ],
)
def test_a_disabled_datetime_keeps_its_microseconds_unless_the_initial_is_another(
    form_field: forms.Field,
    form_attrs: Mapping[str, object],
    hooks: _Hooks,
    at: datetime.datetime,
) -> None:
    """A ``disabled`` datetime keeps its stored microseconds unless consumer code set another.

    Django cleans a disabled field's initial, which a ``DateTimeInput`` or
    ``SplitDateTimeWidget`` presents with its microseconds zeroed. The stored value is kept,
    as it is under an ``initial`` equal to it. An ``initial`` the consumer sets (a
    ``get_form_kwargs`` value or callable) is written as the form cleans it, and so is the
    value a ``get_initial_for_field`` override presents.
    """
    model_class = _stamp_model()
    form_class = row_form(model_class, at=form_field, **form_attrs)
    with model_tables(model_class):
        payload = _update(model_class, form_class, {"at": _PRECISE_STAMP}, hooks=hooks)
        assert payload == WRITTEN
        assert stored_rows(model_class, "title", "at") == [("New", at)]


@pytest.mark.django_db(transaction=True)
def test_a_disabled_naive_datetime_keeps_its_microseconds() -> None:
    """Under ``USE_TZ = False`` a ``disabled`` naive datetime keeps its stored microseconds."""
    stamp = _PRECISE_STAMP.replace(tzinfo=None)
    model_class = _stamp_model()
    form_class = row_form(model_class, at=forms.DateTimeField(disabled=True, required=False))
    with model_tables(model_class), override_settings(USE_TZ=False):
        payload = _update(model_class, form_class, {"at": stamp})
        assert payload == WRITTEN
        assert stored_rows(model_class, "title", "at") == [("New", stamp)]


# ---------------------------------------------------------------------------
# A value the model or the hook's own row holds
# ---------------------------------------------------------------------------


def _slug_from_title(row: models.Model) -> None:
    """A model ``clean()`` deriving ``slug`` from ``title``."""
    vars(row)["slug"] = str(read_attr(row, "title")).lower()


@pytest.mark.django_db(transaction=True)
def test_an_omitted_column_a_model_clean_sets_takes_the_models_value() -> None:
    """A model ``clean()`` deriving the omitted ``slug`` is the consumer's and is written."""
    model_class = row_model(slug=models.TextField(), clean=_slug_from_title)
    with model_tables(model_class):
        payload = _update(model_class, row_form(model_class), {"slug": "old"})
        assert payload == WRITTEN
        assert stored_rows(model_class, "title", "slug") == [("New", "new")]


class _HStoreShapedField(models.JSONField):
    """``contrib.postgres``'s ``HStoreField.to_python`` over any database: ``json.loads`` of a str.

    ``""`` is no JSON, so ``to_python("")`` raises ``JSONDecodeError``, not a
    ``ValidationError``.
    """

    @override
    def to_python(self, value: object) -> object:
        return object_result(json.loads, value) if isinstance(value, str) else value


def _fill_empty_tags(row: models.Model) -> None:
    """A model ``clean()`` filling an empty ``tags`` in."""
    if not read_attr(row, "tags"):
        vars(row)["tags"] = {"k": "v"}


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize(
    ("column", "stored"),
    [
        pytest.param(_HStoreShapedField(blank=True, default=dict), {}, id="not-null"),
        pytest.param(_HStoreShapedField(blank=True, null=True), None, id="nullable"),
    ],
)
def test_an_omitted_empty_column_a_model_clean_fills_takes_the_models_value(
    column: models.Field[Never, object],
    stored: object,
) -> None:
    """An omitted empty column a model ``clean()`` fills is written, its form's ``""`` never converted.

    The ``CharField`` cleans the stored ``{}`` / ``NULL`` to ``""``, which a ``blank=True``
    column's ``clean_fields`` skips, and the model ``clean()`` fills ``tags`` in. The column's
    ``to_python`` raises ``JSONDecodeError`` on ``""``, so the write holds only while nothing
    runs that ``""`` through it.
    """
    model_class = row_model(tags=column, clean=_fill_empty_tags)
    form_class = row_form(model_class, tags=forms.CharField(required=False))
    with model_tables(model_class):
        payload = _update(model_class, form_class, {"tags": stored})
        assert payload == WRITTEN
        assert stored_rows(model_class, "title", "tags") == [("New", {"k": "v"})]


class _Kind(models.TextChoices):
    A = "a", "A"
    B = "b", "B"


@pytest.mark.django_db(transaction=True)
def test_an_omitted_column_a_hooks_own_row_holds_takes_that_rows_value() -> None:
    """The value a hook's own row holds for the omitted ``kind`` is the one written.

    The ``get_form_kwargs`` hook hands the form a fresh copy of the row holding ``_Kind.B``
    over the stored ``"a"``.
    """
    model_class = row_model(kind=models.TextField(choices=_Kind.choices, default=_Kind.A))
    with model_tables(model_class):
        payload = _update(
            model_class,
            row_form(model_class),
            {"kind": _Kind.A},
            hooks=_passing_a_fresh_row(kind=_Kind.B),
        )
        assert payload == WRITTEN
        assert stored_rows(model_class, "title", "kind") == [("New", "b")]


# ---------------------------------------------------------------------------
# JSON columns
# ---------------------------------------------------------------------------


def _json_model() -> type[models.Model]:
    """A row with a nullable JSON column ``payload``."""
    return row_model(payload=models.JSONField(null=True, blank=True))


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("stored", [{}, []], ids=["empty-object", "empty-list"])
@pytest.mark.parametrize(
    "column",
    [
        pytest.param(models.JSONField(blank=True), id="no-default"),
        pytest.param(models.JSONField(blank=True, default=dict), id="default"),
    ],
)
def test_an_omitted_empty_json_value_is_kept_in_a_not_null_column(
    column: models.Field[Never, object],
    stored: object,
) -> None:
    """A stored empty JSON value under the default ``forms.JSONField`` is kept when omitted.

    An enabled ``forms.JSONField`` cleans an omitted value to ``None``, which the
    ``null=False`` column cannot store. The update disables the omitted field, which returns
    the stored ``{}`` / ``[]`` as is, so no ``null`` error answers it. Over a column with a
    default Django also leaves an omitted empty value unwritten.
    """
    model_class = row_model(payload=column)
    with model_tables(model_class):
        payload = _update(model_class, row_form(model_class), {"payload": stored})
        assert payload == WRITTEN
        assert stored_rows(model_class, "title", "payload") == [("New", stored)]


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize(
    "stored",
    [pytest.param("south", id="value"), pytest.param(None, id="null")],
)
def test_an_omitted_json_choice_column_is_kept(stored: object) -> None:
    """An update omitting a ``JSONField`` listing choices keeps it, a stored ``NULL`` included."""
    model_class = row_model(
        pick=models.JSONField(
            choices=[("north", "North"), ("south", "South")],
            null=True,
            blank=True,
        ),
    )
    with model_tables(model_class):
        payload = _update(model_class, row_form(model_class), {"pick": stored})
        assert payload == WRITTEN
        assert stored_rows(model_class, "title", "pick") == [("New", stored)]


class _PresentedTextField(forms.CharField):
    """A text field presenting a value as its JSON text and cleaning the text as text."""

    @override
    def prepare_value(self, value: object) -> object:
        return json.dumps(value)


class _JsonTextField(_PresentedTextField):
    """A text field reading JSON text, presenting a value as its JSON text as ``forms.JSONField`` does."""

    @override
    def clean(self, value: object) -> object:
        return _json_of(object_result(super().clean, value))


def _json_of(text: object) -> object:
    """The JSON value ``text`` spells, ``None`` for no text."""
    return object_result(json.loads, text) if isinstance(text, str) and text else None


def _init_form(form: forms.BaseForm, args: tuple[object, ...], kwargs: dict[str, object]) -> None:
    """Run Django's own ``ModelForm.__init__`` on ``form``."""
    _ = call_forwarded(forms.ModelForm[models.Model].__init__, (form, *args), kwargs)


def _init_with_json_text_initial(form: forms.BaseForm, *args: object, **kwargs: object) -> None:
    """An ``__init__`` setting the initial of ``payload`` to the stored value's JSON text."""
    _init_form(form, args, kwargs)
    form.initial["payload"] = json.dumps(read_attr(read_attr(form, "instance"), "payload"))


def _init_dropping_payload(form: forms.BaseForm, *args: object, **kwargs: object) -> None:
    """An ``__init__`` dropping ``payload``, so the bound form declares no such field."""
    _init_form(form, args, kwargs)
    del form.fields["payload"]


def _init_with_a_text_payload(form: forms.BaseForm, *args: object, **kwargs: object) -> None:
    """An ``__init__`` rebuilding ``payload`` as a text field."""
    _init_form(form, args, kwargs)
    form.fields["payload"] = _PresentedTextField(required=False)


def _payload_text_parsed(form: forms.BaseForm) -> object:
    """A ``clean_payload`` parsing the cleaned JSON text."""
    return _json_of(dict_of(form.cleaned_data)["payload"])


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("stored", STORED_JSON)
@pytest.mark.parametrize(
    "form_attrs",
    [
        pytest.param(
            {
                "payload": forms.CharField(required=False),
                "__init__": _init_with_json_text_initial,
                "clean_payload": _payload_text_parsed,
            },
            id="init-initial",
        ),
        pytest.param({"payload": _PresentedTextField(required=False)}, id="presented-text"),
        pytest.param(
            {"payload": _JsonTextField(required=False), "__init__": _init_dropping_payload},
            id="dropped",
        ),
    ],
)
def test_an_omitted_text_field_over_a_json_column_keeps_the_stored_value(
    form_attrs: Mapping[str, object],
    stored: object,
) -> None:
    """An omitted text field over a JSON column keeps the stored value, every JSON kind and ``NULL``.

    An ``__init__`` setting ``self.initial`` to the stored value's JSON text, which
    ``clean_payload`` parses, reads the stored value back. A field cleaning the stored value
    as given makes the value's text of it, which is never written. A field the form's
    ``__init__`` drops leaves the column alone.
    """
    model_class = _json_model()
    with model_tables(model_class):
        payload = _update(model_class, row_form(model_class, **form_attrs), {"payload": stored})
        assert payload == WRITTEN
        assert stored_rows(model_class, "title", "payload") == [("New", stored)]


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize(
    ("hooks", "written"),
    [
        pytest.param(_binding_a_copy({"payload": '{"n": 2}'}), {"n": 2}, id="bound"),
        pytest.param(_binding_a_copy({"payload": "null"}), None, id="bound-null"),
        pytest.param(_binding_in_place({"payload": "[3]"}), [3], id="set-in-place"),
        pytest.param(_passing_initial({"payload": '{"n": 3}'}), {"n": 3}, id="initial-text"),
    ],
)
def test_an_omitted_json_text_field_takes_the_text_a_hook_gives_it(
    hooks: _Hooks,
    written: object,
) -> None:
    """The JSON text a hook binds, or sets as initial, for an omitted field is parsed and written.

    A ``get_form_kwargs`` binding the field's text, in a copy of the mapping it is handed or
    in that mapping in place, keeps it. An ``initial=`` of JSON text is what the omitted
    field cleans, so its parsed value replaces the stored one.
    """
    model_class = _json_model()
    form_class = row_form(model_class, payload=_JsonTextField(required=False))
    with model_tables(model_class):
        payload = _update(model_class, form_class, {"payload": {"k": "v"}}, hooks=hooks)
        assert payload == WRITTEN
        assert stored_rows(model_class, "title", "payload") == [("New", written)]


class _EncodedJsonField(forms.JSONField):
    """A ``forms.JSONField`` subclass, read as one."""


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize(
    "sent",
    [
        pytest.param("hi", id="string"),
        pytest.param('{"a": 1}', id="string-of-json-text"),
        pytest.param("null", id="string-null"),
        pytest.param("", id="empty-string"),
        pytest.param({}, id="empty-object"),
        pytest.param([], id="empty-list"),
    ],
)
@pytest.mark.parametrize(
    "form_attrs",
    [
        pytest.param({"prefix": "row"}, id="prefixed"),
        pytest.param({"payload": _EncodedJsonField(required=False)}, id="subclass"),
    ],
)
def test_a_prefixed_or_subclassed_json_field_stores_the_value_sent(
    form_attrs: Mapping[str, object],
    sent: object,
) -> None:
    """A ``forms.JSONField`` sent a JSON value stores it as sent, under a prefix and subclassed.

    The value is bound as the field's ``prepare_value`` of it, the JSON text an HTML form
    posts, under the key the bound form reads (``row-payload`` for the prefixed form), so a
    JSON string is stored as that string and ``{}`` / ``[]`` as themselves.
    """
    model_class = _json_model()
    with model_tables(model_class):
        payload = _update(
            model_class,
            row_form(model_class, **form_attrs),
            {"payload": {"k": "v"}},
            sent={"payload": sent},
        )
        assert payload == WRITTEN
        assert stored_rows(model_class, "title", "payload") == [("New", sent)]


class _TaggingDecoder(json.JSONDecoder):
    """A JSON decoder marking every object it decodes ``"decoded": true``."""

    def __init__(self, **kwargs: object) -> None:
        super().__init__(object_hook=lambda decoded: {**decoded, "decoded": True})
        del kwargs


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize(
    ("sent", "written"),
    [
        pytest.param({"payload": {"a": 1}}, {"a": 1, "decoded": True}, id="sent"),
        pytest.param({}, {"a": 1}, id="omitted"),
    ],
)
def test_a_json_fields_decoder_reads_only_a_value_sent(
    sent: dict[str, object],
    written: object,
) -> None:
    """The field's decoder reads the JSON text bound for a value sent, as it reads an HTML post.

    The decoded object is written; an update omitting the field cleans the stored object as
    given (a disabled ``forms.JSONField``'s ``to_python``) and keeps it.
    """
    model_class = _json_model()
    form_class = row_form(
        model_class,
        payload=forms.JSONField(required=False, decoder=_TaggingDecoder),
    )
    with model_tables(model_class):
        payload = _update(model_class, form_class, {"payload": {"a": 1}}, sent=sent)
        assert payload == WRITTEN
        assert stored_rows(model_class, "title", "payload") == [("New", written)]


class _UnreadableJsonField(forms.JSONField):
    """A ``forms.JSONField`` presenting every value as text its ``to_python`` cannot read back."""

    @override
    def prepare_value(self, value: object) -> str:
        return "not json"


@pytest.mark.django_db(transaction=True)
def test_a_json_field_that_cannot_read_its_own_presentation_refuses_a_value_sent() -> None:
    """A value sent to a ``forms.JSONField`` is bound as its ``prepare_value`` of it.

    The field cannot parse the text it presents, so the update answers the field's own
    ``invalid`` error and writes nothing.
    """
    model_class = _json_model()
    form_class = row_form(model_class, payload=_UnreadableJsonField(required=False))
    with model_tables(model_class):
        payload = _update(
            model_class,
            form_class,
            {"payload": {"k": "v"}},
            sent={"payload": {"a": 1}},
        )
        error = {
            "field": "payload",
            "messages": ["Enter a valid JSON."],
            "codes": ["invalid"],
            "path": ["payload"],
        }
        assert payload == {"data": {"write": {"result": None, "errors": [error]}}}
        assert stored_rows(model_class, "title", "payload") == [("Old", {"k": "v"})]


@pytest.mark.django_db(transaction=True)
def test_an_omitted_json_field_that_cannot_read_its_own_presentation_is_kept() -> None:
    """An update omitting a ``forms.JSONField`` cleans the stored object, never its presentation."""
    model_class = _json_model()
    form_class = row_form(model_class, payload=_UnreadableJsonField(required=False))
    with model_tables(model_class):
        payload = _update(model_class, form_class, {"payload": {"k": "v"}})
        assert payload == WRITTEN
        assert stored_rows(model_class, "title", "payload") == [("New", {"k": "v"})]


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize(
    ("form_attrs", "hooks", "written"),
    [
        pytest.param(
            {"payload": forms.JSONField(required=False, disabled=True)},
            {},
            "s",
            id="disabled",
        ),
        pytest.param({"__init__": _init_with_a_text_payload}, {}, "y", id="rebuilt-as-text"),
        pytest.param({}, _binding_a_copy({"payload": '"x"'}), "x", id="hook-copy"),
        pytest.param({}, _binding_in_place({"payload": '"x"'}), "x", id="hook-in-place"),
    ],
)
def test_a_value_a_json_field_does_not_read_as_sent_is_left_as_bound(
    form_attrs: Mapping[str, object],
    hooks: _Hooks,
    written: object,
) -> None:
    """A value the bound ``forms.JSONField`` does not read as sent is left as bound.

    A ``disabled`` field reads no data and keeps the stored value; a field an ``__init__``
    rebuilds as a text field (here one presenting values as JSON text) reads the string sent as
    text, never its presentation; and a value a ``get_form_kwargs`` hook binds, in a copy of the
    mapping or in place, is the consumer's JSON text, which the field parses.
    """
    model_class = _json_model()
    with model_tables(model_class):
        payload = _update(
            model_class,
            row_form(model_class, **form_attrs),
            {"payload": "s"},
            sent={"payload": "y"},
            hooks=hooks,
        )
        assert payload == WRITTEN
        assert stored_rows(model_class, "title", "payload") == [("New", written)]


@pytest.mark.django_db(transaction=True)
def test_a_json_field_over_a_text_column_parses_the_text_sent() -> None:
    """A ``forms.JSONField`` over a text column is typed ``String`` and parses the text sent.

    The client sends the text an HTML form posts, so it is bound as sent: ``'"New"'`` is the
    JSON text of the string ``"New"``, which the field parses and the column stores.
    """
    model_class = row_model()
    with model_tables(model_class):
        payload = _update(
            model_class,
            row_form(model_class, title=forms.JSONField()),
            {},
            sent={"title": '"New"'},
        )
        assert payload == WRITTEN
        assert stored_rows(model_class, "title") == [("New",)]


# ---------------------------------------------------------------------------
# An omitted value the form refuses
# ---------------------------------------------------------------------------

#: A stored value no declaration below admits.
_LEGACY = "legacy-internal"
_CHOICES = [("open", "Open"), ("done", "Done")]
_NOT_A_CHOICE = "Select a valid choice. The current value is not one of the available choices."
_CODE_SHAPE = RegexValidator(r"^[a-z]+$", "%(value)s is no code.", "shape")


def _error(field: str, message: str, code: str) -> dict[str, object]:
    """One ``FieldError`` of ``field``."""
    return {
        "field": field,
        "messages": [message],
        "codes": [code],
        "path": [field],
    }


def _refused(*errors: dict[str, object]) -> dict[str, object]:
    """The payload of an update refused with ``errors``."""
    return {"data": {"write": {"result": None, "errors": list(errors)}}}


class _ItemsField(forms.JSONField):
    """A list field refusing an item as Django's ``SimpleArrayField`` does."""

    @override
    def clean(self, value: object) -> object:
        try:
            _CODE_SHAPE(_LEGACY)
        except ValidationError as error:
            raise prefix_validation_error(
                error,
                "Item %(nth)s did not validate:",
                "item_invalid",
                {"nth": 1},
            ) from error
        return value


#: Each refusal of a stored ``extra``: the column, the form field declared over it, if any, the
#: value stored, and the message and code answered.
_REFUSALS = [
    pytest.param(
        models.TextField(choices=_CHOICES),
        None,
        _LEGACY,
        _NOT_A_CHOICE,
        "invalid_choice",
        id="choice",
    ),
    pytest.param(
        models.IntegerField(choices=[(1, "One")]),
        None,
        7707,
        _NOT_A_CHOICE,
        "invalid_choice",
        id="typed-choice",
    ),
    pytest.param(
        models.JSONField(),
        forms.MultipleChoiceField(choices=_CHOICES),
        ["open", _LEGACY],
        _NOT_A_CHOICE,
        "invalid_choice",
        id="multiple-choice",
    ),
    pytest.param(
        models.TextField(choices=_CHOICES),
        forms.CharField(),
        _LEGACY,
        "Value 'The current value' is not a valid choice.",
        "invalid_choice",
        id="model-choice",
    ),
    pytest.param(
        models.TextField(validators=[_CODE_SHAPE]),
        None,
        _LEGACY,
        "The current value is no code.",
        "shape",
        id="model-validator",
    ),
    pytest.param(
        models.TextField(),
        forms.CharField(validators=[_CODE_SHAPE]),
        _LEGACY,
        "The current value is no code.",
        "shape",
        id="form-validator",
    ),
    pytest.param(
        models.TextField(),
        forms.CharField(max_length=5),
        _LEGACY,
        "Enter a valid value.",
        "max_length",
        id="form-length",
    ),
    pytest.param(
        models.TextField(validators=[MaxLengthValidator(5)]),
        None,
        _LEGACY,
        "Enter a valid value.",
        "max_length",
        id="model-length",
    ),
    pytest.param(
        models.IntegerField(validators=[RegexValidator("^1$", "%(value)d is no code.", "shape")]),
        None,
        7707,
        "Enter a valid value.",
        "shape",
        id="value-as-a-number",
    ),
    pytest.param(
        models.IntegerField(validators=[MaxValueValidator(5)]),
        None,
        7707,
        "Ensure this value is less than or equal to 5.",
        "max_value",
        id="limit-without-the-value",
    ),
    pytest.param(
        models.FileField(validators=[FileExtensionValidator(["txt"])]),
        None,
        f"a.{_LEGACY}",
        "File extension \u201cThe current value\u201d is not allowed. Allowed extensions are: txt.",
        "invalid_extension",
        id="file-extension",
    ),
    pytest.param(
        models.JSONField(validators=[KeysValidator(["a"], strict=True)]),
        None,
        {"a": 1, _LEGACY: 2},
        "Enter a valid value.",
        "extra_keys",
        id="unknown-keys",
    ),
    pytest.param(
        models.JSONField(validators=[KeysValidator(["a"])]),
        None,
        {_LEGACY: 2},
        "Enter a valid value.",
        "missing_keys",
        id="missing-keys",
    ),
    pytest.param(
        models.JSONField(),
        _ItemsField(),
        [_LEGACY],
        "Enter a valid value.",
        "item_invalid",
        id="array-item",
    ),
]


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("transport", ["sync", "async"])
@pytest.mark.parametrize(
    (
        "column",
        "form_field",
        "stored",
        "message",
        "code",
    ),
    _REFUSALS,
)
def test_an_omitted_value_the_form_refuses_is_never_quoted(
    transport: str,
    column: models.Field[Never, object],
    form_field: forms.Field | None,
    stored: object,
    message: str,
    code: str,
) -> None:
    """The error names the omitted field, keeps its code and quotes nothing off the row.

    A message that takes the value reads "The current value" in its place, one that reads a
    number off it, lists keys or holds an array item's text is Django's generic refusal, and
    one that states only the rule is unchanged. Nothing is written.
    """
    model_class = row_model(extra=column)
    form_class = row_form(model_class, **({"extra": form_field} if form_field else {}))
    with model_tables(model_class):
        payload = _MOUNT.update_row(
            model_class,
            form_class,
            transport,
            {"title": "New"},
            {"extra": stored},
        )
        assert payload == _refused(_error("extra", message, code))
        assert stored_rows(model_class, "title", "extra") == [("Old", stored)]


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("flavor", ["model", "serializer"])
@pytest.mark.parametrize(
    (
        "column",
        "form_field",
        "stored",
        "message",
        "code",
    ),
    _REFUSALS,
)
def test_the_model_and_serializer_flavors_keep_an_omitted_value_unvalidated(
    flavor: str,
    column: models.Field[Never, object],
    form_field: forms.Field | None,
    stored: object,
    message: str,
    code: str,
) -> None:
    """The same rows update through the other two flavors, which validate only what is sent."""
    del form_field, message, code
    model_class = row_model(extra=column)

    class RowType(DjangoType):
        class Meta:
            model = model_class
            fields = ("title",)

    _ = RowType

    serializer_meta = type("Meta", (), {"model": model_class, "fields": ("title", "extra")})
    row_serializer = type(
        "RowSerializer",
        (serializers.ModelSerializer,),
        {"Meta": serializer_meta},
    )

    class ByModel(DjangoMutation):
        class Meta:
            model = model_class
            operation = "update"
            permission_classes = []

    class BySerializer(SerializerMutation):
        class Meta:
            serializer_class = row_serializer
            operation = "update"
            permission_classes = []

    flavors: dict[str, type] = {"model": ByModel, "serializer": BySerializer}

    @strawberry.type
    class Mutation:
        write = DjangoMutationField(flavors[flavor])

    finalize_django_types()
    with model_tables(model_class):
        row = model_class._base_manager.create(title="Old", extra=stored)
        payload = _MOUNT.payload(
            mutation_schema(Mutation),
            'mutation($id: ID!) { write(id: $id, data: {title: "New"}) '
            "{ result { title } errors { field messages codes path } } }",
            {"id": str(pk_of(row))},
        )
        assert payload == WRITTEN
        assert stored_rows(model_class, "title", "extra") == [("New", stored)]


def _copying_the_row(data: dict[str, object], row: models.Model) -> Mapping[str, object]:
    """A hook's keywords binding the row's own ``extra`` beside the data sent."""
    return {"data": {"extra": read_attr(row, "extra"), **data}}


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize(
    (
        "form_attrs",
        "hooks",
        "sent",
        "message",
    ),
    [
        pytest.param({"prefix": "row"}, {}, {}, _NOT_A_CHOICE, id="form-prefix"),
        pytest.param({}, _form_kwargs_hook(_copying_the_row), {}, _NOT_A_CHOICE, id="hook-data"),
        pytest.param(
            {},
            _form_kwargs_hook(lambda _data, row: {"initial": {"extra": read_attr(row, "extra")}}),
            {},
            _NOT_A_CHOICE,
            id="hook-initial",
        ),
        pytest.param(
            {"extra": forms.ChoiceField(choices=_CHOICES, disabled=True)},
            {},
            {"extra": "open"},
            _NOT_A_CHOICE,
            id="disabled-and-sent",
        ),
        pytest.param(
            {
                "extra": forms.ChoiceField(
                    choices=_CHOICES,
                    error_messages={"invalid_choice": "%(value)s was retired."},
                ),
            },
            {},
            {},
            "The current value was retired.",
            id="consumer-template",
        ),
        pytest.param(
            {
                "extra": forms.CharField(
                    error_messages={"invalid_choice": "%(value)s was retired."},
                ),
            },
            {},
            {},
            "The current value was retired.",
            id="consumer-template-for-the-column",
        ),
        pytest.param(
            {
                "extra": forms.ChoiceField(
                    choices=_CHOICES,
                    error_messages={"invalid_choice": "Pick a new status."},
                ),
            },
            {},
            {},
            "Pick a new status.",
            id="consumer-words",
        ),
    ],
)
def test_a_refused_choice_the_request_did_not_send_is_never_quoted(
    form_attrs: Mapping[str, object],
    hooks: _Hooks,
    sent: Mapping[str, object],
    message: str,
) -> None:
    """A prefix, a hook copying the row and a ``disabled`` field quote the stored choice nowhere.

    A message the form words itself keeps its words, the value it asks for aside.
    """
    model_class = row_model(extra=models.TextField(choices=_CHOICES))
    form_class = row_form(model_class, **form_attrs)
    with model_tables(model_class):
        payload = _update(
            model_class,
            form_class,
            {"extra": _LEGACY},
            sent=sent,
            hooks=hooks,
        )
        assert payload == _refused(_error("extra", message, "invalid_choice"))
        assert stored_rows(model_class, "title", "extra") == [("Old", _LEGACY)]


@pytest.mark.django_db(transaction=True)
def test_a_refused_related_key_the_request_did_not_send_is_never_quoted() -> None:
    """An omitted many-to-many field quotes no key of its initial it cannot read."""
    model_class = row_model()
    genres: forms.ModelMultipleChoiceField[library_models.Genre] = forms.ModelMultipleChoiceField(
        queryset=library_models.Genre.objects.all(),
        required=False,
    )
    form_class = row_form(model_class, genres=genres)
    with model_tables(model_class):
        payload = _update(
            model_class,
            form_class,
            {},
            hooks=_passing_initial({"genres": [_LEGACY]}),
        )
        message = "\u201cThe current value\u201d is not a valid value."
        assert payload == _refused(_error("genres", message, "invalid_pk_value"))


def _init_adding_late(form: forms.BaseForm, *args: object, **kwargs: object) -> None:
    """A form ``__init__`` adding a choice field ``late`` the mutation's input does not carry."""
    _ = call_forwarded(forms.ModelForm[models.Model].__init__, (form, *args), kwargs)
    form.fields["late"] = forms.ChoiceField(choices=_CHOICES)


@pytest.mark.django_db(transaction=True)
def test_a_field_the_forms_init_adds_never_quotes_what_a_hook_binds() -> None:
    """A field outside the input, bound from the row by a hook, quotes no value either."""
    model_class = row_model(extra=models.TextField())
    form_class = row_form(model_class, __init__=_init_adding_late)
    with model_tables(model_class):
        payload = _update(
            model_class,
            form_class,
            {"extra": _LEGACY},
            hooks=_form_kwargs_hook(
                lambda data, row: {"data": {**data, "late": read_attr(row, "extra")}},
            ),
        )
        assert payload == _refused(_error("late", _NOT_A_CHOICE, "invalid_choice"))


def _closed(value: object) -> ValidationError:
    """A consumer's own refusal, quoting ``value`` the way Django's documentation shows."""
    return ValidationError("%(value)s is closed.", "closed", {"value": value})


def _clean_extra_closed(form: forms.BaseForm) -> object:
    """A ``clean_extra`` refusing the stored value."""
    raise _closed(dict_of(form.cleaned_data)["extra"])


def _clean_form_closed(form: forms.BaseForm) -> None:
    """A form ``clean()`` refusing the stored value."""
    form.add_error("extra", _closed(dict_of(form.cleaned_data)["extra"]))


def _clean_row_closed(row: models.Model) -> None:
    """A model ``clean()`` refusing the stored value."""
    raise ValidationError({"extra": _closed(read_attr(row, "extra"))})


def _refuse_in_words(value: object) -> None:
    """A validator whose message already holds the value, handing no parameter over."""
    raise ValidationError(f"{value} is closed.", "closed")


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize(
    ("model_attrs", "form_attrs"),
    [
        pytest.param(
            {"extra": models.TextField(validators=[_refuse_in_words])},
            {},
            id="validator-in-words",
        ),
        pytest.param({}, {"clean_extra": _clean_extra_closed}, id="clean-field"),
        pytest.param({}, {"clean": _clean_form_closed}, id="form-clean"),
        pytest.param({"clean": _clean_row_closed}, {}, id="model-clean"),
    ],
)
def test_an_omitted_value_consumer_code_quotes_is_sent_as_worded(
    model_attrs: Mapping[str, object],
    form_attrs: Mapping[str, object],
) -> None:
    """A refusal the form's or the model's own code words reaches the client as worded.

    A ``clean`` method's, whatever parameters it hands over, and a validator's that already
    holds the value in its text.
    """
    model_class = row_model((), **{"extra": models.TextField(), **model_attrs})
    form_class = row_form(model_class, **form_attrs)
    with model_tables(model_class):
        payload = _update(model_class, form_class, {"extra": _LEGACY})
        assert payload == _refused(_error("extra", f"{_LEGACY} is closed.", "closed"))


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("operation", ["create", "update"])
def test_a_refused_value_the_client_sent_is_quoted(operation: str) -> None:
    """A message quoting the value the request sent is unchanged, on a create and an update."""
    model_class = row_model(extra=models.TextField(validators=[_CODE_SHAPE]))
    with model_tables(model_class):
        payload = _MOUNT.write_row(
            operation,
            model_class,
            row_form(model_class),
            "sync",
            {"title": "New", "extra": "sent-7"},
            {"extra": _LEGACY},
        )
        assert payload == _refused(_error("extra", "sent-7 is no code.", "shape"))

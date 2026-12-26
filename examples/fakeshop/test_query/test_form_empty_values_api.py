"""Live HTTP model-form writes of an empty value: stored, or refused under the column it empties."""

from __future__ import annotations

import copy
import datetime
import decimal
import uuid
from collections.abc import Callable, Mapping
from importlib import import_module

import pytest
import strawberry
from apps.library import models as library_models
from django import forms
from django.core.exceptions import ValidationError
from django.db import IntegrityError, connection, models, transaction
from django.db.backends.base.base import BaseDatabaseWrapper
from form_rows import WRITTEN, FormRowMount, row_form, row_model, stored_rows
from graphql_client import json_at, json_str, read_attr
from typing_extensions import Never, override

from django_strawberry_framework import DjangoModelFormMutation
from django_strawberry_framework.utils._narrowing import (
    dict_of,
    list_of,
    pk_of,
    require_instance,
)
from django_strawberry_framework.utils.errors import NON_FIELD_ERROR_KEY
from django_strawberry_framework.utils.typing import call_forwarded, object_result
from tests._idioms import model_tables, saved_pk, with_null
from tests._postgres_fields import real_array_of

pytestmark = pytest.mark.usefixtures("private_registry")


_MOUNT = FormRowMount(
    __name__,
    "graphql-form-empty-values/",
    async_route="graphql-form-empty-values-async/",
)
urlpatterns = _MOUNT.urlpatterns


# ---------------------------------------------------------------------------
# The answers, and the consumer code the forms and models declare
# ---------------------------------------------------------------------------


def _refused(*errors: Mapping[str, object]) -> dict[str, object]:
    """The payload of a write answered with ``errors`` and no row."""
    return {"data": {"write": {"result": None, "errors": list(errors)}}}


def _error(field: str, message: str, code: str) -> dict[str, object]:
    """The one error entry of the input ``field``."""
    return {
        "field": field,
        "messages": [message],
        "codes": [code],
        "path": [field],
    }


def _null_error(field: str) -> dict[str, object]:
    """Django's ``null`` error under the input ``field``."""
    return _error(field, "This field cannot be null.", "null")


#: The answer of a refused save no column explains.
_CONSTRAINT_REFUSED = _refused(
    {
        "field": NON_FIELD_ERROR_KEY,
        "messages": ["A database constraint was violated."],
        "codes": ["constraint"],
        "path": [],
    },
)


def _raised_on_create(message: str) -> dict[str, object]:
    """The payload of a create whose exception reached the response with ``message``."""
    return {
        "data": None,
        "errors": [
            {"message": message, "locations": [{"line": 1, "column": 34}], "path": ["write"]},
        ],
    }


def _hook(
    edit: Callable[[dict[str, object], models.Model | None], Mapping[str, object]],
) -> dict[str, object]:
    """A ``get_form_kwargs`` replacing the form arguments ``edit`` answers for the data and row."""

    def get_form_kwargs(
        self: DjangoModelFormMutation,
        info: strawberry.Info[object, object],
        *,
        data: dict[str, object],
        files: dict[str, object],
        instance: models.Model | None = None,
    ) -> dict[str, object]:
        kwargs = DjangoModelFormMutation.get_form_kwargs(
            self,
            info,
            data=data,
            files=files,
            instance=instance,
        )
        return {**kwargs, **edit(data, instance)}

    return {"get_form_kwargs": get_form_kwargs}


def _binding(**parts: object) -> dict[str, object]:
    """A ``get_form_kwargs`` binding ``parts`` beside the data sent."""
    return _hook(lambda data, _row: {"data": {**data, **parts}})


def _held(row: models.Model, column: str) -> object:
    """The value ``row`` holds for ``column``, as assigned."""
    return dict_of(vars(row))[column]


def _fill_an_empty_value(row: models.Model) -> None:
    if _held(row, "value") in {None, ""}:
        vars(row)["value"] = 3


def _save_filling_an_empty_value(row: models.Model, *args: object, **kwargs: object) -> None:
    """A model ``save()`` setting ``value`` to ``3`` where the form left it empty."""
    _fill_an_empty_value(row)
    call_forwarded(models.Model.save, (row, *args), kwargs)


def _save_updating_only(column: str) -> Callable[..., None]:
    """A model ``save()`` narrowing every update to ``update_fields=[column]``."""

    def save(row: models.Model, *args: object, **kwargs: object) -> None:
        if not row._state.adding:
            kwargs["update_fields"] = [column]
        call_forwarded(models.Model.save, (row, *args), kwargs)

    return save


def _no_unique_check(_row: models.Model, exclude: object = None) -> None:
    """A model's own ``validate_unique``, leaving a duplicate to the database."""
    del exclude


def _optional_choice() -> forms.TypedChoiceField:
    """An optional choice field cleaning no choice to ``""``."""
    return forms.TypedChoiceField(choices=[(1, "One"), (2, "Two")], coerce=int, required=False)


# ---------------------------------------------------------------------------
# An empty value on a column that stores no NULL
# ---------------------------------------------------------------------------


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize(
    (
        "column",
        "operation",
        "sent",
        "stored",
    ),
    [
        pytest.param(
            models.IntegerField(choices=[(1, "One"), (2, "Two")], blank=True),
            "create",
            {},
            None,
            id="integer-create-omitted",
        ),
        pytest.param(
            models.DecimalField(
                max_digits=4,
                decimal_places=2,
                choices=[(decimal.Decimal("1.50"), "Low"), (decimal.Decimal("2.50"), "High")],
                blank=True,
            ),
            "create",
            {"value": None},
            None,
            id="decimal-create-null",
        ),
        pytest.param(
            models.DateField(choices=[(datetime.date(2026, 1, 1), "New year")], blank=True),
            "create",
            {"value": None},
            None,
            id="date-create-null",
        ),
        pytest.param(
            models.IntegerField(choices=[(1, "One"), (2, "Two")], blank=True),
            "update",
            {"value": None},
            2,
            id="integer-update-null",
        ),
    ],
)
def test_no_choice_on_a_column_that_stores_no_empty_text_is_its_null_error(
    column: models.Field[Never, object],
    operation: str,
    sent: dict[str, object],
    stored: object,
) -> None:
    """A ``blank=True, null=False`` number or date choice cleaned to ``""`` is the ``null`` error.

    Django's choice field cleans no choice to ``""``, model validation skips the blank
    value, and the save refuses it: a ``ValueError`` of an integer column, a
    ``ValidationError`` of a decimal or date one. The omitted ``note`` holds ``""`` too, on
    a text column that stores it, so it is not reported. Nothing is written.
    """
    model_class = row_model(value=column, note=models.TextField(blank=True))
    with model_tables(model_class):
        payload = _MOUNT.write_row(
            operation,
            model_class,
            row_form(model_class),
            "sync",
            {"title": "New", **sent},
            {"value": stored, "note": "kept"},
        )
        assert payload == _refused(_null_error("value"))
        assert stored_rows(model_class, "title", "value", "note") == (
            [] if operation == "create" else [("Old", stored, "kept")]
        )


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("operation", ["create", "update"])
def test_a_null_on_a_text_choice_column_is_its_null_error(operation: str) -> None:
    """A ``null`` sent to a ``blank=True, null=False`` text choice is refused, never stored as ``""``.

    The choice field cleans the ``null`` to ``""``, which the column stores, so the write
    would clear what the client sent ``null`` for. The omitted ``note`` cleans to ``""`` with
    no ``null`` sent, so it is not reported. Nothing is written.
    """
    model_class = row_model(
        value=models.TextField(choices=[("a", "A"), ("b", "B")], blank=True),
        note=models.TextField(blank=True),
    )
    with model_tables(model_class):
        payload = _MOUNT.write_row(
            operation,
            model_class,
            row_form(model_class),
            "sync",
            {"title": "New", "value": None},
            {"value": "a", "note": "kept"},
        )
        assert payload == _refused(_null_error("value"))
        assert stored_rows(model_class, "title", "value", "note") == (
            [] if operation == "create" else [("Old", "a", "kept")]
        )


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("transport", ["sync", "async"])
@pytest.mark.parametrize(
    ("operation", "sent"),
    [
        pytest.param("create", {}, id="create-omitted"),
        pytest.param("create", {"value": None}, id="create-null"),
        pytest.param("update", {"value": None}, id="update-null"),
    ],
)
@pytest.mark.parametrize(
    "form_field",
    [
        pytest.param(_optional_choice(), id="typed-choice"),
        pytest.param(forms.CharField(required=False), id="char"),
    ],
)
def test_an_optional_field_left_empty_over_a_required_number_is_its_null_error(
    form_field: forms.Field,
    operation: str,
    sent: dict[str, object],
    transport: str,
) -> None:
    """A form's optional field cleaning ``""`` onto a ``blank=False`` integer is the ``null`` error.

    Django leaves a column out of model validation when its form field is optional and
    cleaned empty, whatever the column's ``blank``, so only the save refuses the ``""``. The
    omitted ``note`` holds ``""`` on a text column that stores it, so it is not reported.
    Nothing is written.
    """
    model_class = row_model(value=models.IntegerField(), note=models.TextField(blank=True))
    with model_tables(model_class):
        payload = _MOUNT.write_row(
            operation,
            model_class,
            row_form(model_class, value=form_field),
            transport,
            {"title": "New", **sent},
            {"value": 2, "note": "kept"},
        )
        assert payload == _refused(_null_error("value"))
        assert stored_rows(model_class, "title", "value", "note") == (
            [] if operation == "create" else [("Old", 2, "kept")]
        )


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize(
    ("operation", "sent"),
    [
        pytest.param("create", {"value": None}, id="create-null"),
        pytest.param("create", {}, id="create-omitted"),
        pytest.param("update", {"value": None}, id="update-null"),
    ],
)
def test_none_on_a_not_null_number_is_its_null_error(
    operation: str,
    sent: dict[str, object],
) -> None:
    """``None`` on a ``blank=True, null=False`` number is its ``null`` error, never ``constraint``.

    The save reaches the database's ``NOT NULL`` refusal, which is answered under the column
    the row left empty. Nothing is written.
    """
    model_class = row_model(value=models.IntegerField(blank=True))
    with model_tables(model_class):
        payload = _MOUNT.write_row(
            operation,
            model_class,
            row_form(model_class),
            "sync",
            {"title": "New", **sent},
            {"value": 7},
        )
        assert payload == _refused(_null_error("value"))
        assert stored_rows(model_class, "title", "value") == (
            [] if operation == "create" else [("Old", 7)]
        )


def _branch_key(messages: dict[str, str] | None = None) -> models.Field[Never, object]:
    """A ``blank=True, null=False`` key to a branch, its errors worded by ``messages``."""
    return models.ForeignKey(
        library_models.Branch,
        on_delete=models.CASCADE,
        blank=True,
        related_name="+",
        error_messages=messages,
    )


@pytest.mark.django_db(transaction=True)
def test_a_null_on_a_not_null_foreign_key_is_its_null_error() -> None:
    """An update clearing a ``blank=True, null=False`` foreign key answers its ``null`` error.

    The error is keyed to the input's ``branchId`` and worded by the column's own
    ``error_messages``. The stored key is unchanged.
    """
    branch = library_models.Branch.objects.create(name="Held")
    model_class = row_model(branch=_branch_key({"null": "A row needs a branch."}))
    with model_tables(model_class):
        payload = _MOUNT.update_row(
            model_class,
            row_form(model_class),
            "sync",
            {"title": "New", "branchId": None},
            {"branch_id": saved_pk(branch)},
        )
        assert payload == _refused(_error("branchId", "A row needs a branch.", "null"))
        assert stored_rows(model_class, "title", "branch_id") == [("Old", saved_pk(branch))]


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize(
    ("column", "declared", "sent"),
    [
        pytest.param(
            models.IntegerField(choices=[(1, "One"), (2, "Two")], blank=True),
            {},
            {},
            id="blank-choice-omitted",
        ),
        pytest.param(
            models.IntegerField(),
            {"value": _optional_choice()},
            {},
            id="required-column-omitted",
        ),
        pytest.param(
            models.IntegerField(),
            {"value": _optional_choice()},
            {"value": None},
            id="required-column-null",
        ),
        pytest.param(
            models.IntegerField(blank=True),
            {},
            {"value": None},
            id="number-null",
        ),
    ],
)
def test_an_empty_value_a_model_save_fills_in_is_written(
    column: models.Field[Never, object],
    declared: dict[str, forms.Field],
    sent: dict[str, object],
) -> None:
    """A model ``save()`` that fills an empty ``null=False`` column in writes the row.

    Django keeps such a column so ``save()`` can supply the value (django-trac 13776): an
    empty value only the save could refuse, ``""`` or ``None``, reaches ``save()``.
    """
    model_class = row_model(value=column, save=_save_filling_an_empty_value)
    with model_tables(model_class):
        payload = _MOUNT.create_row(
            model_class,
            row_form(model_class, **declared),
            "sync",
            {"title": "New", **sent},
        )
        assert payload == WRITTEN
        assert stored_rows(model_class, "title", "value") == [("New", 3)]


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("operation", ["create", "update"])
def test_a_null_a_checkbox_reads_as_false_is_refused_before_a_filling_save(operation: str) -> None:
    """A ``null`` a checkbox cleans to ``False`` on a ``null=False`` column never reaches ``save()``.

    The model ``save()`` would store ``True``. The refusal runs first, so nothing is written.
    """

    def save_true(row: models.Model, *args: object, **kwargs: object) -> None:
        vars(row)["value"] = True
        call_forwarded(models.Model.save, (row, *args), kwargs)

    model_class = row_model(value=models.BooleanField(default=False), save=save_true)
    with model_tables(model_class):
        payload = _MOUNT.write_row(
            operation,
            model_class,
            row_form(model_class, value=forms.BooleanField(required=False)),
            "sync",
            {"title": "New", "value": None},
            {"value": True},
        )
        assert payload == _refused(_null_error("value"))
        assert stored_rows(model_class, "title", "value") == (
            [] if operation == "create" else [("Old", True)]
        )


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("blank", [True, False], ids=["blank", "not-blank"])
@pytest.mark.parametrize("operation", ["create", "update"])
def test_a_null_a_text_field_reads_as_empty_over_json_is_its_null_error(
    operation: str,
    *,
    blank: bool,
) -> None:
    """A ``null`` a ``CharField`` cleans to ``""`` over a ``null=False`` ``JSONField`` is refused.

    The column stores ``""`` as the JSON string, so the save would write a value the client
    never sent. Two guards hold it in series: the check of a sent ``null`` before the save
    (``_modelform_write_step``'s ``refused_fields``) and, were the ``NULL`` to reach the
    database, the diagnosis of the refused save (``_unstorable_cleaned_fields``).
    """
    model_class = row_model(value=models.JSONField(blank=blank))
    with model_tables(model_class):
        payload = _MOUNT.write_row(
            operation,
            model_class,
            row_form(model_class, value=forms.CharField(required=False)),
            "sync",
            {"title": "New", "value": None},
            {"value": {"a": 1}},
        )
        assert payload == _refused(_null_error("value"))
        assert stored_rows(model_class, "title", "value") == (
            [] if operation == "create" else [("Old", {"a": 1})]
        )


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("blank", [True, False], ids=["blank", "not-blank"])
def test_a_text_field_omitted_over_json_stores_its_empty_text(*, blank: bool) -> None:
    """A create omitting a ``CharField`` over a ``JSONField`` stores the ``""`` it cleans to.

    No ``null`` was sent: the empty text is the form's own answer for the field.
    """
    model_class = row_model(value=models.JSONField(blank=blank))
    with model_tables(model_class):
        payload = _MOUNT.create_row(
            model_class,
            row_form(model_class, value=forms.CharField(required=False)),
            "sync",
            {"title": "New"},
        )
        assert payload == WRITTEN
        assert stored_rows(model_class, "title", "value") == [("New", "")]


# ---------------------------------------------------------------------------
# An empty text consumer code sets
# ---------------------------------------------------------------------------


def _clean_to_empty_text(_form: forms.BaseForm) -> str:
    """A ``clean_value`` answering ``""`` whatever was sent."""
    return ""


#: ``(operation, form attributes, mutation hooks)``: how consumer code sets ``""``.
_EMPTY_TEXT_SETTERS = [
    pytest.param("create", {"clean_value": _clean_to_empty_text}, {}, id="create-clean-value"),
    pytest.param("update", {"clean_value": _clean_to_empty_text}, {}, id="update-clean-value"),
    pytest.param("create", {}, _binding(value=""), id="create-hook"),
]
#: ``(column, value sent, value stored)``: columns that store no ``""``.
_COLUMNS_REFUSING_EMPTY_TEXT = [
    pytest.param(models.IntegerField(blank=True), 5, 3, id="integer"),
    pytest.param(
        models.DecimalField(max_digits=4, decimal_places=2, blank=True),
        "1.50",
        decimal.Decimal("2.50"),
        id="decimal",
    ),
    pytest.param(
        models.DateField(blank=True),
        "2026-01-01",
        datetime.date(2025, 6, 1),
        id="date",
    ),
    pytest.param(
        models.UUIDField(blank=True),
        "12345678-1234-5678-1234-567812345678",
        uuid.UUID(int=7),
        id="uuid",
    ),
]


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize(("operation", "attrs", "hooks"), _EMPTY_TEXT_SETTERS)
@pytest.mark.parametrize(("column", "sent", "stored"), _COLUMNS_REFUSING_EMPTY_TEXT)
def test_empty_text_set_on_a_nullable_column_is_the_columns_own_refusal(
    column: models.Field[Never, object],
    sent: object,
    stored: object,
    operation: str,
    attrs: dict[str, object],
    hooks: dict[str, object],
) -> None:
    """A ``""`` consumer code sets on a ``null=True`` column answers the column's ``invalid`` error.

    A ``clean_value`` answers it, or a ``get_form_kwargs`` binds it, and the save refuses it.
    The column stores ``NULL``, so the answer is never that it cannot be null. Nothing is
    written.
    """
    model_class = row_model(value=with_null(copy.deepcopy(column), null=True))
    form_class = row_form(model_class, value=forms.CharField(required=False), **attrs)
    with model_tables(model_class):
        payload = _MOUNT.write_row(
            operation,
            model_class,
            form_class,
            "sync",
            {"title": "New", "value": sent},
            {"value": stored},
            hooks,
        )
        message = str(column.error_messages["invalid"]) % {"value": ""}
        assert payload == _refused(_error("value", message, "invalid"))
        assert stored_rows(model_class, "title", "value") == (
            [] if operation == "create" else [("Old", stored)]
        )


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize(("operation", "attrs", "hooks"), _EMPTY_TEXT_SETTERS)
@pytest.mark.parametrize(("column", "sent", "stored"), _COLUMNS_REFUSING_EMPTY_TEXT)
def test_empty_text_set_on_a_not_null_column_is_its_null_error(
    column: models.Field[Never, object],
    sent: object,
    stored: object,
    operation: str,
    attrs: dict[str, object],
    hooks: dict[str, object],
) -> None:
    """A ``""`` consumer code sets on a ``null=False`` column answers the column's ``null`` error."""
    model_class = row_model(value=column)
    form_class = row_form(model_class, value=forms.CharField(required=False), **attrs)
    with model_tables(model_class):
        payload = _MOUNT.write_row(
            operation,
            model_class,
            form_class,
            "sync",
            {"title": "New", "value": sent},
            {"value": stored},
            hooks,
        )
        assert payload == _refused(_null_error("value"))
        assert stored_rows(model_class, "title", "value") == (
            [] if operation == "create" else [("Old", stored)]
        )


class _TypeRefusingIntegerField(models.IntegerField[object, object]):
    """An integer column whose ``to_python`` refuses ``""`` with a ``TypeError``."""

    @override
    def to_python(self, value: object) -> object:
        if value == "":
            raise TypeError("no integer in an empty string")
        return object_result(super().to_python, value)


class _EmptyTextReadingIntegerField(models.IntegerField[object, object]):
    """An integer column whose ``to_python`` reads ``""`` as ``None``; its save still refuses it."""

    @override
    def to_python(self, value: object) -> object:
        return None if value == "" else object_result(super().to_python, value)


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize(
    "column",
    [
        pytest.param(_TypeRefusingIntegerField(null=True, blank=True), id="type-error"),
        pytest.param(_EmptyTextReadingIntegerField(null=True, blank=True), id="accepted"),
    ],
)
def test_empty_text_a_nullable_column_does_not_call_invalid_reaches_the_client_as_raised(
    column: models.Field[Never, object],
) -> None:
    """A ``""`` whose column ``to_python`` raises no ``ValidationError`` is answered as raised.

    ``to_python`` raises a ``TypeError`` for it, or accepts it, and the save refuses it with
    its own ``ValueError``: that error reaches the response, never the ``TypeError``, and
    nothing is written.
    """
    model_class = row_model(value=column)
    with model_tables(model_class):
        payload = _MOUNT.create_row(
            model_class,
            row_form(model_class, value=forms.CharField(required=False)),
            "sync",
            {"title": "New", "value": None},
            _binding(value=""),
        )
        assert payload == _raised_on_create("Field 'value' expected a number but got ''.")
        assert stored_rows(model_class, "title") == []


@pytest.mark.django_db(transaction=True)
def test_a_hook_dropping_an_omitted_fields_key_keeps_the_stored_value() -> None:
    """A ``get_form_kwargs`` binding a copy without an omitted field's key keeps its stored value.

    An update cleans an omitted field from its initial, the stored value, so the ``CharField``
    never writes its ``""``.
    """
    model_class = row_model(value=models.IntegerField(null=True, blank=True))
    without_value = _hook(
        lambda data, _row: {
            "data": {name: sent for name, sent in data.items() if name != "value"},
        },
    )
    with model_tables(model_class):
        payload = _MOUNT.update_row(
            model_class,
            row_form(model_class, value=forms.CharField(required=False)),
            "sync",
            {"title": "New"},
            {"value": 3},
            without_value,
        )
        assert payload == WRITTEN
        assert stored_rows(model_class, "title", "value") == [("New", 3)]


# ---------------------------------------------------------------------------
# A refused save names only a column that save wrote empty
# ---------------------------------------------------------------------------


class _TypeErrorPreparingIntegerField(models.IntegerField[object, object]):
    """An integer column whose preparation refuses ``""`` with a ``TypeError``."""

    @override
    def get_db_prep_save(self, value: object, connection: BaseDatabaseWrapper) -> object:
        if value == "":
            raise TypeError("no integer in an empty string")
        return object_result(super().get_db_prep_save, value, connection)


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("transport", ["sync", "async"])
@pytest.mark.parametrize(
    "column_class",
    [
        pytest.param(models.IntegerField, id="value-error"),
        pytest.param(_TypeErrorPreparingIntegerField, id="type-error"),
    ],
)
def test_another_columns_refusal_of_the_same_type_never_names_an_empty_column(
    column_class: type[models.IntegerField[object, object]],
    transport: str,
) -> None:
    """Another column's ``ValueError``, raised before ``value``'s own refusal, reaches the client.

    The model ``save()`` sets ``count``, prepared before ``value``, to text its column
    refuses, while ``value`` holds the ``""`` its own column would refuse with a
    ``ValueError`` too, or a ``TypeError``. Nothing is written.
    """

    def save_a_bad_count(row: models.Model, *args: object, **kwargs: object) -> None:
        vars(row)["count"] = "not-a-count"
        call_forwarded(models.Model.save, (row, *args), kwargs)

    # A save prepares its columns in the order they were built.
    count = models.IntegerField()
    model_class = row_model(count=count, value=column_class(), save=save_a_bad_count)
    with model_tables(model_class):
        payload = _MOUNT.create_row(
            model_class,
            row_form(model_class, value=_optional_choice()),
            transport,
            {"title": "New", "count": 1, "value": None},
        )
        assert payload == _raised_on_create(
            "Field 'count' expected a number but got 'not-a-count'.",
        )
        assert stored_rows(model_class, "title") == []


@pytest.mark.django_db(transaction=True)
def test_a_consumer_save_error_beside_an_empty_text_column_reaches_the_client() -> None:
    """A model ``save()``'s own ``ValueError`` names no column while every column is storable.

    ``note`` holds ``""`` on a text column, which stores it. Nothing is written.
    """

    def refuse(_row: models.Model, *_args: object, **_kwargs: object) -> None:
        raise ValueError("consumer save refused the row")

    model_class = row_model(
        value=models.IntegerField(choices=[(1, "One"), (2, "Two")], blank=True),
        note=models.TextField(blank=True),
        save=refuse,
    )
    with model_tables(model_class):
        payload = _MOUNT.create_row(
            model_class,
            row_form(model_class),
            "sync",
            {"title": "New", "value": "MEMBER_1"},
        )
        assert payload == _raised_on_create("consumer save refused the row")
        assert stored_rows(model_class, "title") == []


@pytest.mark.django_db(transaction=True)
def test_a_consumer_save_refusal_before_the_row_saves_is_answered_as_raised() -> None:
    """A model ``save()``'s own ``ValidationError`` is never replaced by an empty column's error.

    The row's save never started, so the ``None`` the client's ``null`` left on ``value`` is
    not what was refused. Nothing is written.
    """

    def refuse(_row: models.Model, *_args: object, **_kwargs: object) -> None:
        raise ValidationError({"title": ValidationError("Not this title.", code="taken")})

    model_class = row_model(value=models.IntegerField(blank=True), save=refuse)
    with model_tables(model_class):
        payload = _MOUNT.create_row(
            model_class,
            row_form(model_class),
            "sync",
            {"title": "New", "value": None},
        )
        assert payload == _refused(_error("title", "Not this title.", "taken"))
        assert stored_rows(model_class, "title") == []


@pytest.mark.django_db(transaction=True)
def test_an_empty_column_outside_update_fields_is_never_named() -> None:
    """A ``None`` the refused save leaves out of ``update_fields`` is not what was refused.

    The model ``save()`` narrows the update to ``label``, whose duplicate the database
    refuses, so the answer is the ``constraint`` error, not ``value``'s. Nothing is written.
    """
    model_class = row_model(
        value=models.IntegerField(blank=True),
        label=models.TextField(unique=True),
        save=_save_updating_only("label"),
        validate_unique=_no_unique_check,
    )
    with model_tables(model_class):
        _ = model_class._base_manager.create(title="Other", value=7, label="taken")
        payload = _MOUNT.update_row(
            model_class,
            row_form(model_class),
            "sync",
            {"title": "New", "value": None, "label": "taken"},
            {"value": 8, "label": "mine"},
        )
        assert payload == _CONSTRAINT_REFUSED
        assert stored_rows(model_class, "title", "value", "label") == [
            ("Other", 7, "taken"),
            ("Old", 8, "mine"),
        ]


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("update_field", ["branch", "branch_id"])
def test_an_empty_foreign_key_inside_update_fields_is_its_null_error(update_field: str) -> None:
    """A cleared foreign key the refused save names in ``update_fields`` is its ``null`` error.

    Django reads an ``update_fields`` entry as a field name or as its ``attname``. The stored
    key is unchanged.
    """
    branch = library_models.Branch.objects.create(name="Held")
    model_class = row_model(branch=_branch_key(), save=_save_updating_only(update_field))
    with model_tables(model_class):
        payload = _MOUNT.update_row(
            model_class,
            row_form(model_class),
            "sync",
            {"title": "New", "branchId": None},
            {"branch_id": saved_pk(branch)},
        )
        assert payload == _refused(_null_error("branchId"))
        assert stored_rows(model_class, "title", "branch_id") == [("Old", saved_pk(branch))]


@pytest.mark.django_db(transaction=True)
def test_an_empty_column_is_read_from_the_attempt_that_raised() -> None:
    """The refused save an empty column explains is the one that raised, not one swallowed before.

    The model ``save()`` first tries an update of ``label`` alone, which the database refuses
    for a duplicate, then retries the whole row with a free one. Only the retry writes
    ``value``, so its ``null`` error is the answer. Nothing is written.
    """

    def save_twice(row: models.Model, *args: object, **kwargs: object) -> None:
        if not row._state.adding:
            try:
                with transaction.atomic():
                    call_forwarded(
                        models.Model.save,
                        (row, *args),
                        {**kwargs, "update_fields": ["label"]},
                    )
            except IntegrityError:
                vars(row)["label"] = "free"
        call_forwarded(models.Model.save, (row, *args), kwargs)

    model_class = row_model(
        value=models.IntegerField(blank=True),
        label=models.TextField(unique=True),
        save=save_twice,
        validate_unique=_no_unique_check,
    )
    with model_tables(model_class):
        _ = model_class._base_manager.create(title="Other", value=7, label="taken")
        payload = _MOUNT.update_row(
            model_class,
            row_form(model_class),
            "sync",
            {"title": "New", "value": None, "label": "taken"},
            {"value": 8, "label": "mine"},
        )
        assert payload == _refused(_null_error("value"))
        assert stored_rows(model_class, "title", "value", "label") == [
            ("Other", 7, "taken"),
            ("Old", 8, "mine"),
        ]


@pytest.mark.django_db(transaction=True)
def test_a_failure_after_the_row_saved_names_no_empty_column() -> None:
    """A failure after the row's own save completed is the ``constraint`` error.

    The model ``save()`` updates ``label`` alone and completes while ``value`` holds the
    ``None`` sent; the form's many-to-many step then fails. The update rolls back.
    """

    def refuse_m2m(_form: forms.BaseForm) -> None:
        raise IntegrityError("the m2m rows were refused")

    model_class = row_model(
        value=models.IntegerField(blank=True),
        label=models.TextField(),
        save=_save_updating_only("label"),
    )
    with model_tables(model_class):
        payload = _MOUNT.update_row(
            model_class,
            row_form(model_class, _save_m2m=refuse_m2m),
            "sync",
            {"title": "New", "value": None, "label": "other"},
            {"value": 8, "label": "mine"},
        )
        assert payload == _CONSTRAINT_REFUSED
        assert stored_rows(model_class, "title", "value", "label") == [("Old", 8, "mine")]


# ---------------------------------------------------------------------------
# A column that stores NULL
# ---------------------------------------------------------------------------


@pytest.mark.django_db(transaction=True)
def test_a_null_on_a_nullable_number_clears_it() -> None:
    """A ``null`` sent to a ``null=True`` number stores ``NULL`` with no error."""
    model_class = row_model(value=models.IntegerField(null=True, blank=True))
    with model_tables(model_class):
        payload = _MOUNT.update_row(
            model_class,
            row_form(model_class),
            "sync",
            {"title": "New", "value": None},
            {"value": 3},
        )
        assert payload == WRITTEN
        assert stored_rows(model_class, "title", "value") == [("New", None)]


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize(
    (
        "operation",
        "sent",
        "stored",
        "expected",
    ),
    [
        pytest.param(
            "create",
            {"value": None},
            None,
            None,
            id="create-null",
        ),
        pytest.param(
            "update",
            {"value": None},
            "kept",
            None,
            id="update-null",
        ),
        pytest.param(
            "update",
            {"value": None},
            None,
            None,
            id="update-null-over-null",
        ),
        pytest.param(
            "update",
            {},
            None,
            None,
            id="update-omitted-over-null",
        ),
        pytest.param(
            "update",
            {"value": "sent"},
            None,
            "sent",
            id="update-value",
        ),
        pytest.param(
            "update",
            {},
            "kept",
            "kept",
            id="update-omitted-over-value",
        ),
    ],
)
def test_a_null_a_text_field_reads_as_other_text_is_stored_as_null(
    operation: str,
    sent: dict[str, object],
    stored: str | None,
    expected: str | None,
) -> None:
    """A ``CharField(empty_value="n/a")`` never writes its ``"n/a"`` over a ``null=True`` text column.

    Django's own empty value for a text column is ``""``; any other the field reads a ``null``
    as is stored as ``NULL``, and so is an update omitting the field over ``NULL``. A value
    sent is written, and an update omitting the field over a value keeps it.
    """
    model_class = row_model(value=models.TextField(null=True, blank=True))
    form_class = row_form(model_class, value=forms.CharField(required=False, empty_value="n/a"))
    with model_tables(model_class):
        payload = _MOUNT.write_row(
            operation,
            model_class,
            form_class,
            "sync",
            {"title": "New", **sent},
            {"value": stored},
        )
        assert payload == WRITTEN
        assert stored_rows(model_class, "title", "value") == [("New", expected)]


def _clean_to_true(_form: forms.BaseForm) -> bool:
    """A ``clean_value`` answering ``True`` whatever was sent."""
    return True


def _clean_to_false(_form: forms.BaseForm) -> bool:
    """A ``clean_value`` answering ``False``, what a checkbox reads ``None`` as."""
    return False


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize(
    (
        "sent",
        "stored",
        "clean_value",
        "expected",
    ),
    [
        pytest.param({"value": None}, False, _clean_to_true, True, id="null"),
        pytest.param({}, None, _clean_to_true, True, id="omitted-over-null"),
        pytest.param({"value": None}, True, _clean_to_false, None, id="own-cleaning"),
    ],
)
def test_a_null_a_clean_method_answers_on_a_nullable_checkbox_is_its_answer(
    sent: dict[str, object],
    stored: object,
    clean_value: Callable[[forms.BaseForm], bool],
    expected: object,
) -> None:
    """A ``clean_<field>`` value other than the checkbox's own reading of ``None`` is written.

    ``False`` is that reading, so it cannot be told from the field's own cleaning and the
    ``null=True`` column stores ``NULL``.
    """
    model_class = row_model(value=models.BooleanField(null=True, blank=True))
    form_class = row_form(
        model_class,
        value=forms.BooleanField(required=False),
        clean_value=clean_value,
    )
    with model_tables(model_class):
        payload = _MOUNT.update_row(
            model_class,
            form_class,
            "sync",
            {"title": "New", **sent},
            {"value": stored},
        )
        assert payload == WRITTEN
        assert stored_rows(model_class, "title", "value") == [("New", expected)]


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize(
    (
        "form_attrs",
        "options",
        "hooks",
        "stored",
        "written",
    ),
    [
        pytest.param(
            {"clean_value": _clean_to_true},
            {"fields": "__all__"},
            {},
            False,
            True,
            id="clean-value",
        ),
        pytest.param(
            {},
            {"fields": "__all__"},
            _binding(value=True),
            False,
            True,
            id="hook-binds-value",
        ),
        pytest.param(
            {"value": forms.BooleanField(required=False, disabled=True)},
            {"fields": "__all__"},
            {},
            False,
            False,
            id="disabled",
        ),
        pytest.param(
            {"value": forms.BooleanField(required=False)},
            {"fields": ("title",)},
            {},
            True,
            True,
            id="outside-meta-fields",
        ),
        pytest.param(
            {"value": forms.BooleanField(required=False)},
            {"exclude": ("value",)},
            {},
            True,
            True,
            id="in-meta-exclude",
        ),
    ],
)
def test_a_null_the_consumer_form_resolves_on_a_not_null_checkbox_is_written(
    form_attrs: dict[str, object],
    options: dict[str, object],
    hooks: dict[str, object],
    stored: object,
    written: object,
) -> None:
    """An explicit ``null`` the consumer's form resolves is no ``null`` error.

    Only the checkbox's own cleaning of the bound ``None`` is refused. A ``clean_value``
    answering ``True``, a ``get_form_kwargs`` binding ``True`` in place of the ``null``, a
    ``disabled`` field (the stored ``False`` cleaned in its place) and a declared field
    ``Meta.fields`` or ``Meta.exclude`` keeps off the row each write the row, ``value``
    holding what the form resolved.
    """
    model_class = row_model(value=models.BooleanField(default=False))
    form_meta = type("Meta", (), {"model": model_class, **options})
    with model_tables(model_class):
        payload = _MOUNT.update_row(
            model_class,
            row_form(model_class, Meta=form_meta, **form_attrs),
            "sync",
            {"title": "New", "value": None},
            {"value": stored},
            hooks,
        )
        assert payload == WRITTEN
        assert stored_rows(model_class, "title", "value") == [("New", written)]


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("transport", ["sync", "async"])
@pytest.mark.parametrize(
    ("column", "form_field", "expected"),
    [
        pytest.param(
            models.IntegerField(null=True, blank=True, default=7),
            forms.CharField(required=False),
            7,
            id="default",
        ),
        pytest.param(
            models.BooleanField(null=True, blank=True, default=True),
            forms.BooleanField(required=False),
            False,
            id="checkbox-over-true",
        ),
        pytest.param(
            models.BooleanField(null=True, blank=True, default=False),
            forms.BooleanField(required=False),
            False,
            id="checkbox-over-false",
        ),
        pytest.param(
            models.IntegerField(null=True, blank=True, db_default=7),
            forms.CharField(required=False),
            None,
            id="db-default",
        ),
    ],
)
def test_a_create_omitting_a_nullable_column_with_a_default_stores_djangos_answer(
    column: models.Field[Never, object],
    form_field: forms.Field,
    expected: object,
    transport: str,
) -> None:
    """A create omitting a ``null=True`` column that has a default stores what Django's form does.

    A ``default`` is kept, except under a checkbox, which reads an absent key as ``False``.
    A ``db_default`` is no ``default``: the omitted column stores ``NULL``.
    """
    model_class = row_model(value=column)
    with model_tables(model_class):
        payload = _MOUNT.create_row(
            model_class,
            row_form(model_class, value=form_field),
            transport,
            {"title": "New"},
        )
        assert payload == WRITTEN
        assert stored_rows(model_class, "title", "value") == [("New", expected)]


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("transport", ["sync", "async"])
@pytest.mark.parametrize(
    (
        "column",
        "form_field",
        "hooks",
        "expected",
    ),
    [
        pytest.param(
            models.DateTimeField(null=True, blank=True),
            forms.SplitDateTimeField(required=False),
            _binding(value_0="2026-01-02", value_1="03:04:05"),
            datetime.datetime(2026, 1, 2, 3, 4, 5, tzinfo=datetime.timezone.utc),
            id="split-datetime",
        ),
        pytest.param(
            models.DateField(null=True, blank=True),
            forms.DateField(required=False, widget=forms.SelectDateWidget),
            _binding(value_year="2026", value_month="1", value_day="2"),
            datetime.date(2026, 1, 2),
            id="select-date",
        ),
    ],
)
def test_an_omitted_field_a_hook_binds_under_its_widget_parts_is_written(
    column: models.Field[Never, object],
    form_field: forms.Field,
    hooks: dict[str, object],
    expected: object,
    transport: str,
) -> None:
    """A ``get_form_kwargs`` binding the part keys a widget reads supplies a value, not an omission.

    The input omits ``value`` and nothing is bound under that name, yet the ``null=True``
    column stores what the parts clean to, never ``NULL``.
    """
    model_class = row_model(value=column)
    with model_tables(model_class):
        payload = _MOUNT.create_row(
            model_class,
            row_form(model_class, value=form_field),
            transport,
            {"title": "New"},
            hooks,
        )
        assert payload == WRITTEN
        assert stored_rows(model_class, "title", "value") == [("New", expected)]


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("transport", ["sync", "async"])
@pytest.mark.parametrize(
    ("operation", "sent"),
    [
        pytest.param("create", {}, id="create-omitted"),
        pytest.param("create", {"value": None}, id="create-null"),
        pytest.param("update", {"value": None}, id="update-null"),
    ],
)
def test_an_empty_value_a_model_clean_fills_in_is_written(
    operation: str,
    sent: dict[str, object],
    transport: str,
) -> None:
    """A model ``clean()`` filling a ``null=True`` column the form cleaned empty writes its value.

    A ``CharField`` over the integer column cleans the ``null`` or the omission to ``""``; the
    ``3`` the model sets in its place is never replaced by ``NULL``.
    """
    model_class = row_model(
        value=models.IntegerField(null=True, blank=True),
        clean=_fill_an_empty_value,
    )
    with model_tables(model_class):
        payload = _MOUNT.write_row(
            operation,
            model_class,
            row_form(model_class, value=forms.CharField(required=False)),
            transport,
            {"title": "New", **sent},
            {"value": 5},
        )
        assert payload == WRITTEN
        assert stored_rows(model_class, "title", "value") == [("New", 3)]


# ---------------------------------------------------------------------------
# PostgreSQL array columns
# ---------------------------------------------------------------------------


def _array(
    base: models.Field[Never, object],
    *,
    null: bool = False,
    blank: bool = True,
) -> models.Field[Never, object]:
    """An ``ArrayField`` of ``base``."""
    column = with_null(real_array_of(base), null)
    column.blank = blank
    return column


def _split_array_field(**options: object) -> forms.Field:
    """An optional ``SplitArrayField`` of three integers, with ``options``."""
    field_class = read_attr(import_module("django.contrib.postgres.forms"), "SplitArrayField")
    built = object_result(
        require_instance(field_class, type),
        forms.IntegerField(required=False),
        size=3,
        required=False,
        **options,
    )
    return require_instance(built, forms.Field)


def _wrap_a_present_tag(form: forms.BaseForm) -> object:
    """A ``clean_tags`` wrapping a value into the stored list, an empty one left as it is."""
    value = dict_of(form.cleaned_data)["tags"]
    return [value] if value else value


_TAG_CHOICES = [("x", "X"), ("y", "Y")]


@pytest.mark.pg
@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("transport", ["sync", "async"])
@pytest.mark.parametrize(
    "declared",
    [
        pytest.param(
            {"tags": forms.ChoiceField(choices=_TAG_CHOICES, required=False)},
            id="choice",
        ),
        pytest.param(
            {"tags": forms.TypedChoiceField(choices=_TAG_CHOICES, required=False)},
            id="typed-choice",
        ),
        pytest.param({"tags": forms.CharField(required=False)}, id="char"),
        pytest.param(
            {"tags": forms.CharField(required=False), "clean_tags": _wrap_a_present_tag},
            id="char-wrapping",
        ),
    ],
)
@pytest.mark.parametrize(
    ("operation", "key", "sent"),
    [
        pytest.param("create", {}, {"tags": ""}, id="create-empty"),
        pytest.param("create", {}, {"tags": None}, id="create-null"),
        pytest.param("create", {}, {}, id="create-omitted"),
        pytest.param("create", {"code": "K1"}, {"tags": ""}, id="keyed-create-empty"),
        pytest.param("create", {"code": "K1"}, {"tags": None}, id="keyed-create-null"),
        pytest.param("create", {"code": "K1"}, {}, id="keyed-create-omitted"),
        pytest.param("update", {}, {"tags": ""}, id="update-empty"),
        pytest.param("update", {}, {"tags": None}, id="update-null"),
    ],
)
@pytest.mark.parametrize("blank", [True, False], ids=["blank", "not-blank"])
def test_a_single_value_field_left_empty_over_an_array_is_its_null_error(
    operation: str,
    key: dict[str, object],
    sent: dict[str, object],
    declared: dict[str, object],
    transport: str,
    *,
    blank: bool,
) -> None:
    """An optional single-value field cleaning ``""`` onto a ``null=False`` array is ``null``.

    PostgreSQL refuses the ``""`` as a malformed array literal, on a create, a create over a
    key the client assigns and an update. Nothing is written, and the connection still
    answers the read that follows.
    """
    columns: dict[str, object] = {name: models.TextField(primary_key=True) for name in key}
    model_class = row_model((), tags=_array(models.TextField(), blank=blank), **columns)
    with model_tables(model_class):
        payload = _MOUNT.write_row(
            operation,
            model_class,
            row_form(model_class, **declared),
            transport,
            {"title": "New", **key, **sent},
            {"tags": ["x"]},
        )
        assert payload == _refused(_null_error("tags"))
        assert stored_rows(model_class, "title", "tags") == (
            [] if operation == "create" else [("Old", ["x"])]
        )


@pytest.mark.pg
@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("transport", ["sync", "async"])
@pytest.mark.parametrize("operation", ["create", "update"])
def test_a_data_error_beside_a_storable_array_reaches_the_client(
    operation: str,
    transport: str,
) -> None:
    """A ``DataError`` of a cast the model ``save()`` runs is answered as raised.

    Every column holds a value it stores, so none explains the refusal. Nothing is written.
    """

    def save_after_a_bad_cast(row: models.Model, *args: object, **kwargs: object) -> None:
        if _held(row, "title") == "New":
            with connection.cursor() as cursor:
                cursor.execute("SELECT %s::integer", ["not a number"])
        call_forwarded(models.Model.save, (row, *args), kwargs)

    model_class = row_model(tags=_array(models.TextField()), save=save_after_a_bad_cast)
    form_class = row_form(
        model_class,
        tags=forms.CharField(required=False),
        clean_tags=_wrap_a_present_tag,
    )
    with model_tables(model_class):
        payload = _MOUNT.write_row(
            operation,
            model_class,
            form_class,
            transport,
            {"title": "New", "tags": "x"},
            {"tags": ["y"]},
        )
        # PostgreSQL appends the statement it refused below its message.
        message = json_str(payload, "errors", 0, "message").splitlines()[0]
        assert message == 'invalid input syntax for type integer: "not a number"'
        assert json_at(payload, "errors", 0, "path") == ["write"]
        assert payload["data"] is None
        assert stored_rows(model_class, "title", "tags") == (
            [] if operation == "create" else [("Old", ["y"])]
        )


def _wrap_tags(form: forms.BaseForm) -> list[object]:
    """A ``clean_tags`` wrapping the one value into the stored list."""
    return [form.cleaned_data["tags"]]


def _wrap_labels(form: forms.BaseForm) -> list[object]:
    """A ``clean_labels`` wrapping the one value into the stored list."""
    return [form.cleaned_data["labels"]]


def _one_value_model() -> type[models.Model]:
    """A row of two arrays, ``labels`` one of choices."""
    return row_model(
        tags=_array(models.TextField(), blank=False),
        labels=_array(models.TextField(choices=_TAG_CHOICES), blank=False),
    )


def _one_value_form(model_class: type[models.Model]) -> type[forms.BaseForm]:
    """A form reading one ``tags`` and one ``labels`` value, each wrapped into a list."""
    return row_form(
        model_class,
        tags=forms.ChoiceField(choices=_TAG_CHOICES),
        labels=forms.ChoiceField(choices=_TAG_CHOICES),
        clean_tags=_wrap_tags,
        clean_labels=_wrap_labels,
    )


def _first_elements(_data: dict[str, object], row: models.Model | None) -> dict[str, object]:
    """The form ``initial`` of an update: the first element each array stores."""
    if row is None:
        return {}
    return {
        "initial": {name: list_of(read_attr(row, name))[0] for name in ("tags", "labels")},
    }


@pytest.mark.pg
@pytest.mark.django_db(transaction=True)
def test_a_create_stores_the_list_each_single_value_field_wraps() -> None:
    """A create sends one value per field, which ``clean_<field>`` wraps into the stored list."""
    model_class = _one_value_model()
    with model_tables(model_class):
        payload = _MOUNT.create_row(
            model_class,
            _one_value_form(model_class),
            "sync",
            {"title": "New", "tags": "x", "labels": "y"},
        )
        assert payload == WRITTEN
        assert stored_rows(model_class, "title", "tags", "labels") == [("New", ["x"], ["y"])]


@pytest.mark.pg
@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize(
    ("sent", "stored"),
    [
        pytest.param({"tags": "y", "labels": "x"}, (["y"], ["x"]), id="named"),
        pytest.param({}, (["x"], ["y"]), id="omitted"),
    ],
)
def test_an_update_stores_the_list_a_single_value_field_wraps_from_its_initial(
    sent: dict[str, object],
    stored: tuple[list[str], list[str]],
) -> None:
    """An update writes a value sent wrapped, and an omitted one from the form's initial.

    ``get_form_kwargs`` hands the form the one element each stored list holds, so an omitted
    field cleans to the list it already stores.
    """
    model_class = _one_value_model()
    with model_tables(model_class):
        payload = _MOUNT.update_row(
            model_class,
            _one_value_form(model_class),
            "sync",
            {"title": "New", **sent},
            {"tags": ["x"], "labels": ["y"]},
            _hook(_first_elements),
        )
        assert payload == WRITTEN
        assert stored_rows(model_class, "title", "tags", "labels") == [("New", *stored)]


@pytest.mark.pg
@pytest.mark.django_db(transaction=True)
def test_an_update_omitting_a_single_value_field_over_an_array_is_refused_without_an_initial() -> (
    None
):
    """An omitted single-value field with no initial of its own refuses the list it cleans.

    The stored list is no choice of either field, so each answers its ``invalid_choice``
    error and nothing is written.
    """
    model_class = _one_value_model()
    with model_tables(model_class):
        payload = _MOUNT.update_row(
            model_class,
            _one_value_form(model_class),
            "sync",
            {"title": "New"},
            {"tags": ["x"], "labels": ["y"]},
        )
        assert payload == _refused(
            _error(
                "tags",
                "Select a valid choice. The current value is not one of the available choices.",
                "invalid_choice",
            ),
            _error(
                "labels",
                "Select a valid choice. The current value is not one of the available choices.",
                "invalid_choice",
            ),
        )
        assert stored_rows(model_class, "title", "tags", "labels") == [("Old", ["x"], ["y"])]


def _nullable_array_shape(
    shape: str,
) -> tuple[models.Field[Never, object], dict[str, forms.Field]]:
    """The ``null=True`` array column of ``shape`` and the form field declared over it, if any.

    ``simple`` keeps the ``SimpleArrayField`` the column builds.
    """
    column = _array(models.IntegerField(), null=True)
    if shape == "simple-default-none":
        column.default = None
    elif shape == "split-drop-nulls":
        return column, {"value": _split_array_field(remove_trailing_nulls=True)}
    elif shape == "split-keep-nulls":
        column = _array(models.IntegerField(null=True, blank=True), null=True)
        return column, {"value": _split_array_field()}
    elif shape == "char":
        return column, {"value": forms.CharField(required=False)}
    return column, {}


#: ``(shape, operation, sent, stored, expected)`` over a ``null=True`` array column.
_NULLABLE_ARRAY_WRITES = [
    *(
        pytest.param(shape, operation, sent, stored, None, id=f"{shape}-{case}")
        for shape in (
            "simple",
            "split-drop-nulls",
            "split-keep-nulls",
            "simple-default-none",
        )
        for case, operation, sent, stored in (
            (
                "create-null",
                "create",
                {"value": None},
                None,
            ),
            (
                "update-null",
                "update",
                {"value": None},
                [5, 6],
            ),
            (
                "update-null-over-null",
                "update",
                {"value": None},
                None,
            ),
            (
                "update-omitted-over-null",
                "update",
                {},
                None,
            ),
        )
    ),
    *(
        pytest.param(shape, "create", {}, None, None, id=f"{shape}-create-omitted")
        for shape in (
            "simple",
            "split-drop-nulls",
            "split-keep-nulls",
            "char",
        )
    ),
    pytest.param("simple", "update", {}, [5, 6], [5, 6], id="simple-omitted-over-list"),
    pytest.param("simple", "update", {"value": []}, None, [], id="simple-empty-list"),
    pytest.param(
        "split-drop-nulls",
        "update",
        {},
        [5, 6],
        [5, 6],
        id="split-drop-nulls-omitted-over-list",
    ),
    pytest.param(
        "split-drop-nulls",
        "update",
        {"value": []},
        None,
        [],
        id="split-drop-nulls-empty-list",
    ),
    pytest.param(
        "split-keep-nulls",
        "update",
        {"value": []},
        None,
        [None, None, None],
        id="split-keep-nulls-empty-list",
    ),
    pytest.param(
        "split-keep-nulls",
        "update",
        {},
        [5],
        [5],
        id="split-keep-nulls-omitted-over-short-list",
    ),
    pytest.param(
        "split-keep-nulls",
        "update",
        {},
        [],
        [],
        id="split-keep-nulls-omitted-over-empty-list",
    ),
]


@pytest.mark.pg
@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("transport", ["sync", "async"])
@pytest.mark.parametrize(
    (
        "shape",
        "operation",
        "sent",
        "stored",
        "expected",
    ),
    _NULLABLE_ARRAY_WRITES,
)
def test_a_null_or_omitted_nullable_array_stores_null(
    shape: str,
    operation: str,
    sent: dict[str, object],
    stored: list[int] | None,
    expected: list[int | None] | None,
    transport: str,
) -> None:
    """A ``null=True`` array sent ``null``, or omitted with nothing stored, stores ``NULL``.

    The form fields read no value as an empty list, a list of nulls or ``""``, none of which
    is written. An empty list sent is a value (a ``SplitArrayField`` keeping trailing nulls
    cleans it to its ``size`` of them), and an update omitting the field over a list keeps
    the list, one shorter than ``size`` or empty included.
    """
    column, declared = _nullable_array_shape(shape)
    model_class = row_model(value=column)
    with model_tables(model_class):
        payload = _MOUNT.write_row(
            operation,
            model_class,
            row_form(model_class, **declared),
            transport,
            {"title": "New", **sent},
            {"value": stored},
        )
        assert payload == WRITTEN
        assert stored_rows(model_class, "title", "value") == [("New", expected)]


# ---------------------------------------------------------------------------
# The form's own save()
# ---------------------------------------------------------------------------


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize(
    ("key", "note"),
    [
        pytest.param({}, "committed", id="assigned-key"),
        pytest.param({"code": "K1"}, "", id="client-key"),
    ],
)
def test_a_create_over_a_client_key_saves_through_commit_false(
    key: dict[str, object],
    note: str,
) -> None:
    """A form ``save()``'s commit-only work runs on a key Django assigns, not on a client's.

    A create over a key the client assigns calls ``save(commit=False)`` and inserts the row
    itself, as Django's admin does, so the row is written and the note the override stores
    after a committed save is not.
    """

    def save_noting_a_commit(form: forms.BaseForm, **options: object) -> object:
        row = require_instance(
            object_result(forms.ModelForm[models.Model].save, form, **options),
            models.Model,
        )
        if options.get("commit", True):
            _ = type(row)._base_manager.filter(pk=pk_of(row)).update(note="committed")
        return row

    columns: dict[str, object] = {name: models.TextField(primary_key=True) for name in key}
    model_class = row_model((), note=models.TextField(blank=True, default=""), **columns)
    with model_tables(model_class):
        payload = _MOUNT.create_row(
            model_class,
            row_form(model_class, save=save_noting_a_commit),
            "sync",
            {"title": "New", **key},
        )
        assert payload == WRITTEN
        assert stored_rows(model_class, "title", "note") == [("New", note)]

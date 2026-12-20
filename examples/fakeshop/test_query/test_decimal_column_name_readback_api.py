"""Live model, ModelForm and serializer writes through SQLite column-name conversion.

A real ``db_column`` with a bracketed type label asks ``PARSE_COLNAMES`` for a
bytes-to-ASCII-text converter. The write-side decimal trial must select that same name.
An independent ORM read determines whether the supported SQLite engine renders the
near-capacity double with enough text precision for Django's bounded converter.
"""

from __future__ import annotations

import sqlite3
from collections.abc import Generator
from decimal import Decimal, InvalidOperation

import django
import pytest
import strawberry
from django import forms
from django.db import connection, models
from django.db.models.expressions import Combinable
from drf_serializers import ModelSerializerBase
from graphql_client import JSONObject, SchemaMount, graphql_payload
from typing_extensions import override

from django_strawberry_framework import (
    DjangoModelFormMutation,
    DjangoMutation,
    DjangoMutationField,
    DjangoSchema,
    DjangoType,
    SerializerMutation,
    finalize_django_types,
)
from tests._idioms import saved_pk

pytestmark = [
    pytest.mark.skipif(
        connection.vendor != "sqlite" or django.VERSION < (6, 1),
        reason="SQLite column-name text conversion needs Django 6.1's string read-back",
    ),
    pytest.mark.usefixtures("private_registry"),
]
_BOUNDARY = "99999999999999.99"
_FIT = "12.50"
_MESSAGE = "Enter a value the database can represent."


class _NamedDecimal(models.Model):
    label: models.TextField[str | Combinable, str] = models.TextField()
    amount: models.DecimalField[str | float | Decimal | Combinable, Decimal] = models.DecimalField(
        max_digits=16,
        decimal_places=2,
        db_column="amount [decimal_text]",
    )

    class Meta:
        app_label = "scalars"
        managed = False

    @override
    def __str__(self) -> str:
        return self.label


class _NamedDecimalForm(forms.ModelForm[_NamedDecimal]):
    class Meta:
        model = _NamedDecimal
        fields = ("label", "amount")


class _NamedDecimalSerializer(ModelSerializerBase[_NamedDecimal]):
    class Meta:
        model = _NamedDecimal
        fields = ("label", "amount")


_MOUNT = SchemaMount(__name__, "graphql-decimal-column-name/")
urlpatterns = _MOUNT.urlpatterns


@strawberry.type
class _Query:
    ping: int = 1


def _schema(flavor: str, operation: str) -> DjangoSchema:
    class NamedDecimalType(DjangoType):
        class Meta:
            model = _NamedDecimal
            fields = ("id", "label", "amount")

    selected_operation = operation
    if flavor == "model":

        class ModelWrite(DjangoMutation):
            class Meta:
                model = _NamedDecimal
                operation = selected_operation
                permission_classes = []

        write_field = DjangoMutationField(ModelWrite)

    elif flavor == "form":

        class FormWrite(DjangoModelFormMutation):
            class Meta:
                form_class = _NamedDecimalForm
                operation = selected_operation
                permission_classes = []

        write_field = DjangoMutationField(FormWrite)

    else:

        class SerializerWrite(SerializerMutation):
            class Meta:
                serializer_class = _NamedDecimalSerializer
                operation = selected_operation
                permission_classes = []

        write_field = DjangoMutationField(SerializerWrite)

    @strawberry.type
    class Mutation:
        write = write_field

    finalize_django_types()
    return DjangoSchema(query=_Query, mutation=Mutation, types=(NamedDecimalType,))


@pytest.fixture
def named_decimal_table(transactional_db: None) -> Generator[list[bytes], None, None]:
    """Create only a test table; restore the process-wide driver converter exactly."""
    _ = transactional_db
    with connection.schema_editor() as editor:
        editor.create_model(_NamedDecimal)
    seen: list[bytes] = []
    kept = sqlite3.converters.get("DECIMAL_TEXT")

    def _decode(raw: bytes) -> str:
        seen.append(raw)
        return raw.decode("ascii")

    sqlite3.register_converter("decimal_text", _decode)
    try:
        yield seen
    finally:
        if kept is None:
            del sqlite3.converters["DECIMAL_TEXT"]
        else:
            sqlite3.register_converter("decimal_text", kept)
        with connection.schema_editor() as editor:
            editor.delete_model(_NamedDecimal)


def _post(schema: DjangoSchema, amount: str, *, row_id: int | None) -> JSONObject:
    identifier = f'id: "{row_id}", ' if row_id is not None else ""
    document = (
        f'mutation {{ write({identifier}data: {{ label: "written", amount: "{amount}" }}) '
        "{ result { label amount } errors { field messages codes path } } }"
    )
    with _MOUNT.serving(schema):
        return graphql_payload(
            document,
            url="/graphql-decimal-column-name/",
        )


def _probe_read_back(named_decimal_table: list[bytes], amount: str) -> Decimal | None:
    """Django's own read-back of ``amount`` through the labeled column, ``None`` if it refuses.

    The probe is independent of the package guard: Django saves and then reads the actual
    labeled column through its ordinary ORM converter chain; the probe row stays, apart from
    the ``stored`` and ``written`` rows the rows assert on.
    """
    probe = _NamedDecimal.objects.create(label="probe", amount=Decimal(amount))
    try:
        expected = _NamedDecimal.objects.get(pk=saved_pk(probe)).amount
    except InvalidOperation:
        expected = None
    assert named_decimal_table
    named_decimal_table.clear()
    return expected


_OPERATIONS = pytest.mark.parametrize(
    ("operation", "added", "stored_after"),
    [("create", 1, ["stored"]), ("update", 0, [])],
    ids=["create", "update"],
)


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("flavor", ["model", "form", "serializer"])
@_OPERATIONS
@pytest.mark.parametrize("amount", [_FIT, _BOUNDARY], ids=["fitting", "boundary"])
def test_named_decimal_readback_matches_the_real_column_over_http(
    named_decimal_table: list[bytes],
    flavor: str,
    operation: str,
    added: int,
    stored_after: list[str],
    amount: str,
) -> None:
    """A value the named converter reads back is written and answered as read back, in every flavor.

    ``update`` rewrites the stored row; ``create`` adds a row beside it. Whether this
    SQLite engine reads the value back, and as what (the fitting ``12.50`` exactly), is
    Django's own answer, asked first; where it cannot, the row is
    ``test_named_decimal_readback_the_column_cannot_render_is_refused_over_http``.
    """
    assert connection.get_connection_params()["detect_types"] & sqlite3.PARSE_COLNAMES
    expected = _probe_read_back(named_decimal_table, amount)
    if expected is None:
        pytest.skip("this SQLite engine cannot read the boundary back")
    stored = _NamedDecimal.objects.create(label="stored", amount=Decimal(_FIT))
    count_before = _NamedDecimal.objects.count()
    schema = _schema(flavor, operation)
    payload = _post(schema, amount, row_id=saved_pk(stored) if operation == "update" else None)

    assert named_decimal_table
    assert payload == {
        "data": {"write": {"result": {"label": "written", "amount": str(expected)}, "errors": []}},
    }
    assert _NamedDecimal.objects.count() == count_before + added
    written = _NamedDecimal.objects.get(label="written")
    assert written.amount == expected
    assert list(_NamedDecimal.objects.filter(label="stored").values_list("label", flat=True)) == (
        stored_after
    )


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("flavor", ["model", "form", "serializer"])
@pytest.mark.parametrize("operation", ["create", "update"])
def test_named_decimal_readback_the_column_cannot_render_is_refused_over_http(
    named_decimal_table: list[bytes],
    flavor: str,
    operation: str,
) -> None:
    """A boundary the named converter cannot read back is the field's error, writing nothing.

    Whether this SQLite engine reads the boundary back is Django's own answer, asked
    first; where it can, the row is
    ``test_named_decimal_readback_matches_the_real_column_over_http``.
    """
    assert connection.get_connection_params()["detect_types"] & sqlite3.PARSE_COLNAMES
    if _probe_read_back(named_decimal_table, _BOUNDARY) is not None:
        pytest.skip("this SQLite engine reads the boundary back")
    stored = _NamedDecimal.objects.create(label="stored", amount=Decimal(_FIT))
    count_before = _NamedDecimal.objects.count()
    schema = _schema(flavor, operation)
    payload = _post(
        schema,
        _BOUNDARY,
        row_id=saved_pk(stored) if operation == "update" else None,
    )

    assert named_decimal_table
    assert payload == {
        "data": {
            "write": {
                "result": None,
                "errors": [
                    {
                        "field": "amount",
                        "messages": [_MESSAGE],
                        "codes": ["invalid"],
                        "path": ["amount"],
                    },
                ],
            },
        },
    }
    assert _NamedDecimal.objects.count() == count_before
    stored.refresh_from_db()
    assert (stored.label, stored.amount) == ("stored", Decimal(_FIT))

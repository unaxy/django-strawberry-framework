"""Live HTTP tests for a decimal the database cannot hold, sent through every write flavor.

Each write is posted to this module's own mount, over tables the test makes, through a
``DjangoMutation``, a ``DjangoModelFormMutation`` over the ``ModelForm`` Django builds and over
one declaring a digitless ``forms.DecimalField`` per column, and a ``SerializerMutation`` whose
serializer declares a digitless ``DecimalField`` per column.

- PostgreSQL's ``numeric`` refuses a decimal past its format at the bind, a ``DataError`` no
  save mapper owns. In a column with no ``max_digits`` (Django 6.1.1 and later) no validator
  counts its digits, so the write answers the field's ``invalid`` error before the save, with
  nothing written; SQLite binds the same decimal and stores it as a double.
- A bounded column's ``DecimalValidator`` passes one decimal each database cannot hold: a zero
  whose written exponent ``numeric`` refuses, and on SQLite one stored as a double with a digit
  past the column's. Each is the same error, on every supported Django.
  ``test_scalars_mutation_api.py`` holds the model flavor and the form and serializer fields
  built from the column to it.
- The rule reads the value the column's ``to_python`` gives, once every validator of the column
  accepts it: a decimal they refuse keeps their own error, and one ``to_python`` makes storable
  is written.
- A ``ModelForm`` refuses the decimal before its uniqueness check binds it.
"""

from __future__ import annotations

from collections.abc import Mapping
from decimal import ROUND_DOWN, Decimal

import django
import pytest
import strawberry
from django import forms
from django.apps.registry import Apps
from django.core.validators import MaxValueValidator, MinValueValidator
from django.db import connection, models
from django.test.utils import CaptureQueriesContext
from form_rows import mutation_schema, row_form, stored_rows
from graphql_client import JSONObject, SchemaMount, captured_sql
from rest_framework import serializers
from typing_extensions import override

from django_strawberry_framework import (
    DjangoModelFormMutation,
    DjangoMutation,
    DjangoMutationField,
    DjangoType,
    SerializerMutation,
    finalize_django_types,
)
from django_strawberry_framework.utils._narrowing import pk_of
from django_strawberry_framework.utils.typing import object_result
from tests._idioms import ModelSerializerBase, model_tables

pytestmark = [pytest.mark.usefixtures("private_registry"), pytest.mark.django_db(transaction=True)]

_MOUNT = SchemaMount(__name__, "graphql-decimal-writes/")
urlpatterns = _MOUNT.urlpatterns

_FLAVORS = (
    "model",
    "form",
    "declared-form",
    "serializer",
)
_OPERATIONS = ("create", "update")

_SQLITE = pytest.mark.skipif(
    connection.vendor != "sqlite",
    reason="pins how SQLite stores a decimal",
)
_DIGITLESS = pytest.mark.skipif(
    django.VERSION < (6, 1, 1),
    reason="Django below 6.1.1 cannot read back a DecimalField without decimal_places",
)


class _TruncatedDecimalField(models.DecimalField[object, object]):
    """A project ``DecimalField`` whose ``to_python`` cuts to cents: the value its save binds."""

    @override
    def to_python(self, value: object) -> object:
        number = object_result(super().to_python, value)
        return (
            number.quantize(Decimal("0.01"), rounding=ROUND_DOWN)
            if isinstance(number, Decimal)
            else number
        )


class _BandedDecimalField(models.DecimalField[object, object]):
    """A project ``DecimalField`` whose ``default_validators`` hold it between 1 and 100."""

    default_validators = [MinValueValidator(1), MaxValueValidator(100)]


def _model(
    name: str,
    options: Mapping[str, object] | None = None,
    /,
    **columns: object,
) -> type[models.Model]:
    """An unmanaged model of ``columns``, in an app registry of its own.

    No project-wide model check reads it, so a digitless column Django below 6.1 refuses is
    declared on every supported Django.
    """
    meta = {
        "app_label": "products",
        "managed": False,
        "apps": Apps([]),
        **(options or {}),
    }
    namespace = {"__module__": __name__, "Meta": type("Meta", (), meta), **columns}
    return type(name, (models.Model,), namespace)


#: Columns with no ``max_digits``, whose ``DecimalValidator`` counts no digits.
_DIGITLESS_AMOUNT = _model(
    "DigitlessAmount",
    amount=models.DecimalField(max_digits=None, decimal_places=None),
    spare=models.DecimalField(
        max_digits=None,
        decimal_places=None,
        null=True,
        blank=True,
    ),
)

#: A bounded ``amount`` beside columns with validators, or a ``to_python``, of their own.
_BOUNDED_AMOUNT = _model(
    "BoundedAmount",
    amount=models.DecimalField(max_digits=20, decimal_places=4),
    limited=models.DecimalField(
        max_digits=20,
        decimal_places=4,
        null=True,
        blank=True,
        validators=[MinValueValidator(1), MaxValueValidator(100)],
    ),
    banded=_BandedDecimalField(
        max_digits=20,
        decimal_places=4,
        null=True,
        blank=True,
    ),
    truncated=_TruncatedDecimalField(
        max_digits=16,
        decimal_places=4,
        null=True,
        blank=True,
    ),
)

#: A bounded ``amount`` unique together with ``other``, through each uniqueness rule.
_UNIQUE_AMOUNTS = [
    pytest.param(
        _model(
            "ConstraintUniqueAmount",
            {
                "constraints": [
                    models.UniqueConstraint(fields=("amount", "other"), name="unique_amount"),
                ],
            },
            amount=models.DecimalField(max_digits=20, decimal_places=4),
            other=models.IntegerField(default=0),
        ),
        id="two-field-constraint",
    ),
    pytest.param(
        _model(
            "TogetherUniqueAmount",
            {"unique_together": (("amount", "other"),)},
            amount=models.DecimalField(max_digits=20, decimal_places=4),
            other=models.IntegerField(default=0),
        ),
        id="unique-together",
    ),
]

#: A decimal ``DecimalField(20, 4)``'s own validator passes and the database cannot hold: SQLite
#: stores the first as ``10000000000000000``, a digit past the column's, and PostgreSQL's
#: ``numeric`` refuses the zero's written exponent, for which the validator counts no digit.
_PAST_SQLITE = "9999999999999999.9999"
_PAST_NUMERIC = "0E+1073741824"
_UNSTORABLE_BOUNDED = [
    pytest.param(_PAST_SQLITE, id="sqlite-carried-digit", marks=_SQLITE),
    pytest.param(_PAST_NUMERIC, id="postgresql-zero-exponent", marks=pytest.mark.pg),
]


def _columns(model_class: type[models.Model]) -> tuple[str, ...]:
    """Every column of ``model_class`` but its key."""
    return tuple(field.name for field in model_class._meta.concrete_fields[1:])


def _digitless_serializer(
    model_class: type[models.Model],
) -> type[serializers.BaseSerializer[models.Model]]:
    """A serializer declaring a ``DecimalField`` that counts no digits for every column."""
    declared = {
        field.name: serializers.DecimalField(
            max_digits=None,
            decimal_places=None,
            required=not field.null,
            allow_null=field.null,
        )
        for field in model_class._meta.concrete_fields[1:]
    }
    meta = type("Meta", (), {"model": model_class, "fields": _columns(model_class)})
    return type("RowSerializer", (ModelSerializerBase,), {"Meta": meta, **declared})


def _digitless_form(model_class: type[models.Model]) -> type[forms.BaseForm]:
    """A ``ModelForm`` declaring a ``forms.DecimalField`` that counts no digits for every column."""
    declared = {
        field.name: forms.DecimalField(
            max_digits=None,
            decimal_places=None,
            required=not field.null,
        )
        for field in model_class._meta.concrete_fields[1:]
    }
    return row_form(model_class, **declared)


def _mutation(
    flavor: str,
    model_class: type[models.Model],
    operation: str,
) -> type[DjangoMutation]:
    """``flavor``'s mutation running ``operation`` over every column of ``model_class``."""
    bases: dict[str, type[DjangoMutation]] = {
        "model": DjangoMutation,
        "form": DjangoModelFormMutation,
        "declared-form": DjangoModelFormMutation,
        "serializer": SerializerMutation,
    }
    sources: dict[str, dict[str, object]] = {
        "model": {"model": model_class, "fields": _columns(model_class)},
        "form": {"form_class": row_form(model_class)},
        "declared-form": {"form_class": _digitless_form(model_class)},
        "serializer": {"serializer_class": _digitless_serializer(model_class)},
    }
    access: dict[str, object] = {"operation": operation, "permission_classes": []}
    options = {**sources[flavor], **access}
    return type("WriteRow", (bases[flavor],), {"Meta": type("Meta", (), options)})


def _write(
    flavor: str,
    operation: str,
    model_class: type[models.Model],
    data: Mapping[str, object],
) -> JSONObject:
    """Post ``data`` through ``flavor``: a create, or an update of the one stored row."""
    columns = _columns(model_class)
    type_meta = type("Meta", (), {"model": model_class, "fields": columns})
    _ = type("RowType", (DjangoType,), {"Meta": type_meta})
    mutation = _mutation(flavor, model_class, operation)

    @strawberry.type
    class Mutation:
        write = DjangoMutationField(mutation)

    finalize_django_types()
    input_class = mutation._input_class
    assert input_class is not None
    declared, passed, located = (
        ("", "", {})
        if operation == "create"
        else ("$id: ID!, ", "id: $id, ", {"id": str(pk_of(model_class._base_manager.get()))})
    )
    query = (
        f"mutation({declared}$data: {input_class.__name__}!) {{ write({passed}data: $data) "
        f"{{ result {{ {' '.join(columns)} }} errors {{ field messages codes path }} }} }}"
    )
    return _MOUNT.payload(mutation_schema(Mutation), query, {**located, "data": data})


def _seed(
    operation: str,
    model_class: type[models.Model],
    **values: object,
) -> list[tuple[object, ...]]:
    """Store the row an update starts from (``amount`` 3); the rows a refusal must keep."""
    if operation == "update":
        _ = model_class._base_manager.create(amount=Decimal(3), **values)
    return stored_rows(model_class, *_columns(model_class))


def _refused(
    field: str,
    message: str = "Enter a value the database can represent.",
    code: str = "invalid",
) -> dict[str, object]:
    """The payload of a write refused as ``field``'s one error, the storability one by default."""
    error = {
        "field": field,
        "messages": [message],
        "codes": [code],
        "path": [field],
    }
    return {"data": {"write": {"result": None, "errors": [error]}}}


def _written(**result: object) -> dict[str, object]:
    """The payload of a write answering ``result``."""
    return {"data": {"write": {"result": result, "errors": []}}}


# ---------------------------------------------------------------------------
# A column with no ``max_digits``
# ---------------------------------------------------------------------------


@_DIGITLESS
@pytest.mark.pg
@pytest.mark.parametrize("operation", _OPERATIONS)
@pytest.mark.parametrize("flavor", _FLAVORS)
@pytest.mark.parametrize(
    ("column", "wire"),
    [
        pytest.param("amount", "1e1000000", id="huge-exponent"),
        pytest.param("amount", "-1e1000000", id="negative-huge-exponent"),
        pytest.param("amount", "1e-1000000", id="tiny-exponent"),
        pytest.param("amount", "1E+131072", id="131073-integer-digits"),
        pytest.param("amount", "0E-16384", id="zero-16384-fraction-digits"),
        pytest.param("spare", "1e1000000", id="nullable-huge-exponent"),
    ],
)
def test_digitless_decimal_past_postgresql_numeric_is_the_field_error(
    operation: str,
    flavor: str,
    column: str,
    wire: str,
) -> None:
    """A decimal past ``numeric``'s format is the field's error on PostgreSQL, nothing written.

    The flavor's own validation passes it (a column with no ``max_digits`` counts no digits)
    and the server would refuse the save's bind with a ``DataError``, a masked top-level error.
    """
    with model_tables(_DIGITLESS_AMOUNT):
        before = _seed(operation, _DIGITLESS_AMOUNT)
        payload = _write(flavor, operation, _DIGITLESS_AMOUNT, {"amount": "7", column: wire})

        assert payload == _refused(column)
        assert stored_rows(_DIGITLESS_AMOUNT, "amount", "spare") == before


@_DIGITLESS
@_SQLITE
@pytest.mark.parametrize("operation", _OPERATIONS)
@pytest.mark.parametrize("flavor", _FLAVORS)
@pytest.mark.parametrize("wire", ["1e-1000000", "0E-16384"])
def test_digitless_decimal_past_postgresql_numeric_is_stored_as_a_double_on_sqlite(
    operation: str,
    flavor: str,
    wire: str,
) -> None:
    """``numeric``'s format is PostgreSQL's alone: SQLite stores the nearest double, here zero."""
    with model_tables(_DIGITLESS_AMOUNT):
        _ = _seed(operation, _DIGITLESS_AMOUNT)
        payload = _write(flavor, operation, _DIGITLESS_AMOUNT, {"amount": wire})

        assert payload == _written(amount="0", spare=None)
        assert stored_rows(_DIGITLESS_AMOUNT, "amount", "spare") == [(Decimal(0), None)]


@_DIGITLESS
@pytest.mark.parametrize("operation", _OPERATIONS)
@pytest.mark.parametrize("flavor", _FLAVORS)
def test_digitless_decimal_the_database_holds_is_written(operation: str, flavor: str) -> None:
    """A decimal the database holds is written to each column with no ``max_digits``."""
    with model_tables(_DIGITLESS_AMOUNT):
        _ = _seed(operation, _DIGITLESS_AMOUNT)
        payload = _write(
            flavor,
            operation,
            _DIGITLESS_AMOUNT,
            {"amount": "12.5", "spare": "-0.25"},
        )

        assert payload == _written(amount="12.5", spare="-0.25")
        assert stored_rows(_DIGITLESS_AMOUNT, "amount", "spare") == [
            (Decimal("12.5"), Decimal("-0.25")),
        ]


# ---------------------------------------------------------------------------
# A bounded column
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("operation", _OPERATIONS)
@pytest.mark.parametrize("flavor", ["declared-form", "serializer"])
@pytest.mark.parametrize("wire", _UNSTORABLE_BOUNDED)
def test_bounded_decimal_a_digitless_field_passes_is_the_field_error(
    operation: str,
    flavor: str,
    wire: str,
) -> None:
    """A form or serializer field counting no digits hands on what the database cannot hold.

    The column's own ``DecimalValidator`` passes it too, so the write answers ``amount``'s
    error with nothing written, where PostgreSQL would refuse the bind and SQLite would store
    a value the re-fetch cannot read back.
    """
    with model_tables(_BOUNDED_AMOUNT):
        before = _seed(operation, _BOUNDED_AMOUNT)
        payload = _write(flavor, operation, _BOUNDED_AMOUNT, {"amount": wire})

        assert payload == _refused("amount")
        assert stored_rows(_BOUNDED_AMOUNT, *_columns(_BOUNDED_AMOUNT)) == before


@pytest.mark.parametrize("operation", _OPERATIONS)
@pytest.mark.parametrize("flavor", ["declared-form", "serializer"])
def test_bounded_decimal_the_database_holds_is_written_through_a_digitless_field(
    operation: str,
    flavor: str,
) -> None:
    """A decimal the database holds is written through a field counting no digits."""
    with model_tables(_BOUNDED_AMOUNT):
        _ = _seed(operation, _BOUNDED_AMOUNT)
        payload = _write(flavor, operation, _BOUNDED_AMOUNT, {"amount": "12.5"})

        assert payload == _written(amount="12.5000", limited=None, banded=None, truncated=None)
        assert stored_rows(_BOUNDED_AMOUNT, "amount") == [(Decimal("12.5"),)]


_PAST_100 = ("Ensure this value is less than or equal to 100.", "max_value")
_BELOW_1 = ("Ensure this value is greater than or equal to 1.", "min_value")


@pytest.mark.parametrize("operation", _OPERATIONS)
@pytest.mark.parametrize(
    (
        "column",
        "wire",
        "message",
        "code",
    ),
    [
        pytest.param(
            "amount",
            "1e1000000",
            "Ensure that there are no more than 20 digits in total.",
            "max_digits",
            id="decimal-validator",
        ),
        pytest.param(
            "limited",
            _PAST_SQLITE,
            *_PAST_100,
            id="validators-entry-sqlite",
            marks=_SQLITE,
        ),
        pytest.param(
            "limited",
            _PAST_NUMERIC,
            *_BELOW_1,
            id="validators-entry-postgresql",
            marks=pytest.mark.pg,
        ),
        pytest.param(
            "banded",
            _PAST_SQLITE,
            *_PAST_100,
            id="subclass-default-validators-sqlite",
            marks=_SQLITE,
        ),
        pytest.param(
            "banded",
            _PAST_NUMERIC,
            *_BELOW_1,
            id="subclass-default-validators-postgresql",
            marks=pytest.mark.pg,
        ),
    ],
)
def test_model_write_leaves_a_decimal_the_columns_validators_refuse_to_them(
    operation: str,
    column: str,
    wire: str,
    message: str,
    code: str,
) -> None:
    """A decimal the database cannot hold that the column's validators refuse keeps their error.

    The storability rule reads a decimal only once every validator ``full_clean()`` runs for
    the column accepts it: its ``DecimalValidator``, a ``validators=`` entry and a field
    subclass's ``default_validators``.
    """
    with model_tables(_BOUNDED_AMOUNT):
        before = _seed(operation, _BOUNDED_AMOUNT)
        payload = _write("model", operation, _BOUNDED_AMOUNT, {"amount": "7", column: wire})

        assert payload == _refused(column, message, code)
        assert stored_rows(_BOUNDED_AMOUNT, *_columns(_BOUNDED_AMOUNT)) == before


@pytest.mark.parametrize("operation", _OPERATIONS)
@pytest.mark.parametrize("flavor", ["model", "serializer"])
@pytest.mark.parametrize(
    ("wire", "stored"),
    [
        pytest.param(
            "999999999999.9999",
            "999999999999.9900",
            id="sqlite-carried-digit",
            marks=_SQLITE,
        ),
        pytest.param("1e-1000000", "0.0000", id="postgresql-tiny-exponent", marks=pytest.mark.pg),
        pytest.param(
            "0." + "0" * 16383 + "5",
            "0.0000",
            id="postgresql-16384-fraction-digits",
            marks=pytest.mark.pg,
        ),
    ],
)
def test_write_stores_the_decimal_the_columns_to_python_gives(
    operation: str,
    flavor: str,
    wire: str,
    stored: str,
) -> None:
    """A spelling the database cannot hold that the column's ``to_python`` cuts to cents is stored.

    The save binds the value ``to_python`` gives, which the database holds, so the write stores
    it rather than refusing the spelling as sent.
    """
    with model_tables(_BOUNDED_AMOUNT):
        _ = _seed(operation, _BOUNDED_AMOUNT)
        payload = _write(
            flavor,
            operation,
            _BOUNDED_AMOUNT,
            {"amount": "7", "truncated": wire},
        )

        assert payload == _written(amount="7.0000", limited=None, banded=None, truncated=stored)
        assert stored_rows(_BOUNDED_AMOUNT, "truncated") == [(Decimal(stored),)]


# ---------------------------------------------------------------------------
# A bounded column under a uniqueness rule
# ---------------------------------------------------------------------------


def _uniqueness_checks(captured: CaptureQueriesContext) -> list[str]:
    """Every captured query comparing ``amount``."""
    return [
        sql
        for sql in captured_sql(captured)
        if sql.startswith("SELECT") and '"amount" =' in sql.partition(" WHERE ")[2]
    ]


@pytest.mark.parametrize("operation", _OPERATIONS)
@pytest.mark.parametrize("model_class", _UNIQUE_AMOUNTS)
@pytest.mark.parametrize("wire", _UNSTORABLE_BOUNDED)
def test_form_decimal_the_database_cannot_hold_is_refused_before_its_uniqueness_check(
    operation: str,
    model_class: type[models.Model],
    wire: str,
) -> None:
    """A decimal the database cannot hold is ``amount``'s error and reaches no uniqueness query.

    The check runs inside ``is_valid()``, where PostgreSQL's ``DataError`` for the bind would
    escape as a masked top-level error. Two guards in ``_unstorable_values_kept_from_checks``
    hold it in series: the refused column is added as the form's error, which Django's own
    validation exclusions then leave out of the check, and it joins the ``exclude`` each check
    is handed. ``test_scalars_mutation_api.py`` holds a conditional ``UniqueConstraint``.
    """
    with model_tables(model_class):
        before = _seed(operation, model_class, other=1)
        with CaptureQueriesContext(connection) as captured:
            payload = _write("form", operation, model_class, {"amount": wire, "other": 1})

        assert payload == _refused("amount")
        assert _uniqueness_checks(captured) == []
        assert stored_rows(model_class, "amount", "other") == before


@pytest.mark.parametrize("operation", _OPERATIONS)
@pytest.mark.parametrize("model_class", _UNIQUE_AMOUNTS)
def test_form_decimal_the_database_holds_is_written_through_its_uniqueness_check(
    operation: str,
    model_class: type[models.Model],
) -> None:
    """A decimal the database holds is compared by the one uniqueness query and written."""
    with model_tables(model_class):
        _ = _seed(operation, model_class, other=1)
        with CaptureQueriesContext(connection) as captured:
            payload = _write("form", operation, model_class, {"amount": "12.5", "other": 1})

        assert payload == _written(amount="12.5000", other=1)
        assert len(_uniqueness_checks(captured)) == 1
        assert stored_rows(model_class, "amount", "other") == [(Decimal("12.5"), 1)]

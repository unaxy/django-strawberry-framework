"""Live HTTP coverage for the values DRF uniqueness validators actually bind.

A value no validator binds is held where the row's own save would write it: a duration past
64 bits of microseconds, a datetime a ``validate_<field>`` hook leaves for a ``DateField``, a
date or naive datetime one leaves for a ``DateTimeField`` and an aware time ``validate()``
sets after the validators ran. A nested value no validator binds is the consumer's
``create()``'s to write.
"""

from __future__ import annotations

import datetime
import inspect
import itertools
from collections.abc import Callable, Generator, Iterator, Mapping
from contextlib import contextmanager
from decimal import Decimal
from importlib import import_module
from typing import TYPE_CHECKING

import pytest
import strawberry
from django.db import connection, models
from django.db.models import F, Q, Value
from django.db.models.lookups import BuiltinLookup
from django.db.models.sql.query import Query
from django.test import override_settings
from django.test.utils import CaptureQueriesContext, isolate_apps
from graphql_client import JSONObject, SchemaMount, graphql_payload, json_at
from rest_framework import serializers
from rest_framework.validators import (
    UniqueForDateValidator,
    UniqueForYearValidator,
    UniqueTogetherValidator,
    UniqueValidator,
    qs_exists_with_condition,
)
from typing_extensions import override

from django_strawberry_framework import (
    DjangoMutationField,
    DjangoSchema,
    DjangoType,
    NestedSerializerConfig,
    SerializerMutation,
    finalize_django_types,
)
from django_strawberry_framework.registry import registry
from django_strawberry_framework.rest_framework.validator_guard import _GuardInstaller
from django_strawberry_framework.types.converters import SCALAR_MAP
from django_strawberry_framework.utils._narrowing import (
    is_dict,
    is_list,
    read_attr,
    require,
    require_instance,
)
from django_strawberry_framework.utils.typing import object_result
from tests._idioms import ModelSerializerBase, model_tables, saved_pk

if TYPE_CHECKING:
    from django_strawberry_framework.rest_framework.serializer_converter import DRFSerializer
    from django_strawberry_framework.utils.typing import ConcreteField

pytestmark = pytest.mark.usefixtures("private_registry")
_HUGE = "999999999 00:00:00"
_FIT = "1 00:00:00"


class _Parent(models.Model):
    label: models.TextField[str, str] = models.TextField()
    amount: models.IntegerField[float | int | str | None, int | None] = models.IntegerField(
        null=True,
    )
    rank: models.IntegerField[float | int | str | None, int | None] = models.IntegerField(
        null=True,
    )
    occurred_at: models.DateTimeField[
        str | datetime.datetime | datetime.date | None,
        datetime.datetime | None,
    ] = models.DateTimeField(
        null=True,
    )

    class Meta:
        app_label = "scalars"
        managed = False

    @override
    def __str__(self) -> str:
        return self.label


class _Other(models.Model):
    label: models.TextField[str, str] = models.TextField(default="")
    span: models.DurationField[
        str | datetime.timedelta | None,
        datetime.timedelta | None,
    ] = models.DurationField(null=True)
    amount: models.IntegerField[float | int | str | None, int | None] = models.IntegerField(
        null=True,
    )
    positive_amount: models.PositiveIntegerField[
        float | int | str | None,
        int | None,
    ] = models.PositiveIntegerField(null=True)
    rank: models.IntegerField[float | int | str | None, int | None] = models.IntegerField(
        null=True,
    )
    day: models.DateField[str | datetime.date | None, datetime.date | None] = models.DateField(
        null=True,
    )
    occurred_at: models.DateField[
        str | datetime.date | None,
        datetime.date | None,
    ] = models.DateField(null=True)

    class Meta:
        app_label = "scalars"
        managed = False

    @override
    def __str__(self) -> str:
        return "Other"


_MOUNT = SchemaMount(__name__, "graphql-serializer-validator-binds/")
urlpatterns = _MOUNT.urlpatterns


@strawberry.type
class _Query:
    ping: int = 1


def _schema(
    serializer_class: type[DRFSerializer],
    *,
    operation: str = "create",
    nested_fields: Mapping[str, NestedSerializerConfig] | None = None,
    optional_fields: tuple[str, ...] | None = None,
    written_model: type[models.Model] = _Parent,
) -> DjangoSchema:
    registry.clear()

    class ParentType(DjangoType):
        class Meta:
            model = written_model
            fields = (
                "id",
                "label",
                "amount",
                "rank",
            )

    selected_serializer = serializer_class
    selected_operation = operation
    selected_nested = nested_fields
    selected_optional = optional_fields

    class Write(SerializerMutation):
        class Meta:
            serializer_class = selected_serializer
            operation = selected_operation
            nested_fields = selected_nested
            optional_fields = selected_optional
            permission_classes = []

    @strawberry.type
    class Mutation:
        write = DjangoMutationField(Write)

    finalize_django_types()
    return DjangoSchema(query=_Query, mutation=Mutation, types=(ParentType,))


def _post(
    schema: DjangoSchema,
    data: str,
    *,
    row_id: int | None = None,
    include_path: bool = False,
) -> JSONObject:
    identifier = f'id: "{row_id}", ' if row_id is not None else ""
    error_fields = "field messages codes path" if include_path else "field messages codes"
    with _MOUNT.serving(schema):
        return graphql_payload(
            "mutation { write("
            f"{identifier}data: {{ {data} }}"
            f") {{ result {{ label amount rank }} errors {{ {error_fields} }} }} }}",
            url="/graphql-serializer-validator-binds/",
        )


@pytest.fixture
def _tables(transactional_db: None) -> Generator[None]:
    _ = transactional_db
    with model_tables(_Parent, _Other):
        yield


@pytest.fixture
def pg_array_other(transactional_db: None) -> Iterator[type[models.Model]]:
    _ = transactional_db

    def _array_field(base: ConcreteField) -> ConcreteField:
        array_type = read_attr(import_module("django.contrib.postgres.fields"), "ArrayField")
        if not isinstance(array_type, type) or not issubclass(array_type, models.Field):
            raise TypeError("Django's PostgreSQL ArrayField is unavailable")
        field = object_result(array_type, base)
        if not isinstance(field, models.Field):
            raise TypeError("Django's PostgreSQL ArrayField constructor returned no field")
        return field

    with isolate_apps():
        array_other: type[models.Model] = type(
            "ArrayOther",
            (models.Model,),
            {
                "__module__": __name__,
                "label": models.TextField(),
                "positives": _array_field(models.PositiveIntegerField()),
                "integers": _array_field(models.IntegerField()),
                "times": _array_field(models.TimeField()),
                "Meta": type("Meta", (), {"app_label": "scalars", "managed": False}),
            },
        )

        with connection.schema_editor() as editor:
            editor.create_model(array_other)
        try:
            yield array_other
        finally:
            with connection.schema_editor() as editor:
                editor.delete_model(array_other)


@contextmanager
def _database_zone(zone: str) -> Generator[None]:
    old = connection.settings_dict.copy()
    connection.settings_dict["TIME_ZONE"] = zone
    _ = connection.timezone, connection.timezone_name
    del connection.timezone, connection.timezone_name
    try:
        yield
    finally:
        connection.settings_dict.update(old)
        _ = connection.timezone, connection.timezone_name
        del connection.timezone, connection.timezone_name


class _BaseSerializer(ModelSerializerBase[_Parent]):
    @override
    def create(self, validated_data: dict[str, object]) -> _Parent:
        validated_data.pop("value", None)
        validated_data.pop("span", None)
        validated_data.pop("day", None)
        validated_data.pop("values", None)
        validated_data.pop("times", None)
        return _Parent.objects.create(**validated_data)

    @override
    def update(self, instance: _Parent, validated_data: dict[str, object]) -> _Parent:
        validated_data.pop("span", None)
        for name, value in validated_data.items():
            setattr(instance, name, value)
        instance.save()
        return instance


class _ValidationOnlyDefault(_BaseSerializer):
    validation_stamp = serializers.DateTimeField(
        source="occurred_at",
        read_only=True,
        default=datetime.datetime.max.replace(tzinfo=datetime.timezone.utc),
    )

    class Meta:
        model = _Parent
        fields = ("label", "occurred_at", "validation_stamp")
        validators = []


class _ReadOnlyOperand(_BaseSerializer):
    validation_stamp = serializers.DateTimeField(
        source="occurred_at",
        read_only=True,
        default=datetime.datetime.max.replace(tzinfo=datetime.timezone.utc),
    )

    class Meta:
        model = _Parent
        fields = ("label", "validation_stamp")
        validators = [
            UniqueTogetherValidator(
                queryset=_Other.objects.all(),
                fields=("validation_stamp", "label"),
            ),
        ]


class _ReadOnlyOperandFit(_ReadOnlyOperand):
    validation_stamp = serializers.DateTimeField(
        source="occurred_at",
        read_only=True,
        default=datetime.datetime(2021, 1, 1, tzinfo=datetime.timezone.utc),
    )


class _Annotation(_BaseSerializer):
    value = serializers.DurationField(
        write_only=True,
        validators=[UniqueValidator(queryset=_Other.objects.annotate(value=F("span")))],
    )

    class Meta:
        model = _Parent
        fields = ("label", "value")


class _In(_BaseSerializer):
    span = serializers.ListField(
        child=serializers.DurationField(),
        write_only=True,
        validators=[UniqueValidator(queryset=_Other.objects.all(), lookup="in")],
    )

    class Meta:
        model = _Parent
        fields = ("label", "span")


class _Range(_In):
    span = serializers.ListField(
        child=serializers.DurationField(),
        write_only=True,
        validators=[UniqueValidator(queryset=_Other.objects.all(), lookup="range")],
    )


class _PositiveIn(_BaseSerializer):
    values = serializers.ListField(
        child=serializers.IntegerField(),
        write_only=True,
        validators=[
            UniqueValidator(
                queryset=_Other.objects.annotate(values=F("positive_amount")),
                lookup="in",
            ),
        ],
    )

    class Meta:
        model = _Parent
        fields = ("label", "values")


class _WideIn(_BaseSerializer):
    values = serializers.ListField(
        child=serializers.DecimalField(max_digits=None, decimal_places=0),
        write_only=True,
        validators=[
            UniqueValidator(
                queryset=_Other.objects.annotate(values=F("amount")),
                lookup="in",
            ),
        ],
    )

    class Meta:
        model = _Parent
        fields = ("label", "values")


class _Empty(_BaseSerializer):
    span = serializers.DurationField(
        write_only=True,
        validators=[UniqueValidator(queryset=_Other.objects.none())],
    )

    class Meta:
        model = _Parent
        fields = ("label", "span")


class _EmptyAfterQuerySet(models.QuerySet[_Other]):
    """Append an empty predicate after the candidate value has been prepared."""

    @override
    def filter(self, *args: object, **kwargs: object) -> models.QuerySet[_Other]:
        candidate = super().filter(*args, **kwargs)
        return candidate.none()


class _EmptyAfter(_BaseSerializer):
    span = serializers.DurationField(
        write_only=True,
        validators=[UniqueValidator(queryset=_EmptyAfterQuerySet(model=_Other))],
    )

    class Meta:
        model = _Parent
        fields = ("label", "span")


def _normalize_amount(attrs: dict[str, object]) -> None:
    if attrs["amount"] is None:
        attrs["amount"] = 1


class _Normalized(_BaseSerializer):
    span = serializers.DurationField(write_only=True)
    amount = serializers.IntegerField(allow_null=True)

    class Meta:
        model = _Parent
        fields = ("label", "span", "amount")
        validators = [
            _normalize_amount,
            UniqueTogetherValidator(queryset=_Other.objects.all(), fields=("span", "amount")),
        ]


class _EagerDate(_BaseSerializer):
    day = serializers.DateField(write_only=True)
    amount = serializers.IntegerField(allow_null=True)

    class Meta:
        model = _Parent
        fields = ("label", "day", "amount")
        validators = [
            UniqueTogetherValidator(queryset=_Other.objects.all(), fields=("day", "amount")),
        ]

    def validate_day(self, value: datetime.date) -> datetime.datetime:
        return datetime.datetime.combine(
            value,
            datetime.time(0, 30),
            tzinfo=datetime.timezone.utc,
        )


class _DelayedDuration(_BaseSerializer):
    span = serializers.DurationField(write_only=True)
    amount = serializers.IntegerField(allow_null=True)

    class Meta:
        model = _Parent
        fields = ("label", "span", "amount")
        validators = [
            UniqueTogetherValidator(queryset=_Other.objects.all(), fields=("span", "amount")),
        ]


class _FilledFromInstance(_BaseSerializer):
    class Meta:
        model = _Parent
        fields = ("label", "occurred_at")
        validators = [
            UniqueTogetherValidator(
                queryset=_Other.objects.all(),
                fields=("occurred_at", "label"),
            ),
        ]


class _Condition(_BaseSerializer):
    span = serializers.DurationField(write_only=True)

    class Meta:
        model = _Parent
        fields = ("label", "amount", "span")
        validators = [
            UniqueTogetherValidator(
                queryset=_Other.objects.all(),
                fields=("amount",),
                condition_fields=("span",),
                condition=Q(span__gt=datetime.timedelta(0)),
            ),
        ]


class _NullableCondition(_BaseSerializer):
    span = serializers.DurationField(write_only=True)

    class Meta:
        model = _Parent
        fields = (
            "label",
            "amount",
            "rank",
            "span",
        )
        validators = [
            UniqueTogetherValidator(
                queryset=_Other.objects.all(),
                fields=("amount", "rank"),
                condition_fields=("span",),
                condition=Q(span__gt=datetime.timedelta(0)),
            ),
        ]


#: ``_NullableDayCondition``'s condition, which a ``null`` day leaves to DRF's own check.
_DAY_CONDITION = Q(day__gt=datetime.date(2020, 1, 1))


class _NullableDayCondition(_BaseSerializer):
    day = serializers.DateField(allow_null=True, write_only=True)

    class Meta:
        model = _Parent
        fields = ("label", "amount", "day")
        validators = [
            UniqueTogetherValidator(
                queryset=_Other.objects.all(),
                fields=("amount",),
                condition_fields=("day",),
                condition=_DAY_CONDITION,
            ),
        ]


class _NestedTogetherChild(serializers.Serializer[object]):
    span = serializers.DurationField()
    amount = serializers.IntegerField()

    class Meta:
        validators = [
            UniqueTogetherValidator(queryset=_Other.objects.all(), fields=("span", "amount")),
        ]


class _NestedForChild(serializers.Serializer[object]):
    span = serializers.DurationField()
    day = serializers.DateField()

    class Meta:
        validators = [
            UniqueForDateValidator(queryset=_Other.objects.all(), field="span", date_field="day"),
        ]


class _NestedTogetherMid(serializers.Serializer[object]):
    child = _NestedTogetherChild()


class _NestedForMid(serializers.Serializer[object]):
    child = _NestedForChild()


class _NestedBase(_BaseSerializer):
    @override
    def create(self, validated_data: dict[str, object]) -> _Parent:
        child_data = validated_data.pop("child", None)
        mid_data = validated_data.pop("mid", None)
        if is_dict(mid_data):
            child_data = mid_data["child"]
        assert is_dict(child_data)
        parent = _Parent.objects.create(**validated_data)
        stored: dict[str, object] = {str(name): value for name, value in child_data.items()}
        span = stored["span"]
        if isinstance(span, datetime.timedelta):
            stored["span"] = min(span, datetime.timedelta(days=1))
        _ = _Other.objects.create(**stored)
        return parent


class _NestedTogetherSingle(_NestedBase):
    child = _NestedTogetherChild()

    class Meta:
        model = _Parent
        fields = ("label", "child")


class _NestedForSingle(_NestedBase):
    child = _NestedForChild()

    class Meta:
        model = _Parent
        fields = ("label", "child")


class _NestedTogetherDeep(_NestedBase):
    mid = _NestedTogetherMid()

    class Meta:
        model = _Parent
        fields = ("label", "mid")


class _NestedForDeep(_NestedBase):
    mid = _NestedForMid()

    class Meta:
        model = _Parent
        fields = ("label", "mid")


def _assert_invalid(payload: JSONObject, name: str) -> None:
    assert payload == {
        "data": {
            "write": {
                "result": None,
                "errors": [
                    {
                        "field": name,
                        "messages": ["Enter a value the database can represent."],
                        "codes": ["invalid"],
                    },
                ],
            },
        },
    }


_SQLITE = pytest.mark.skipif(
    connection.vendor != "sqlite",
    reason="SQLite binds a duration as 64-bit microseconds and projects onto its own zone",
)
_POSTGRESQL = pytest.mark.skipif(
    connection.vendor != "postgresql",
    reason="PostgreSQL binds the value SQLite refuses",
)

#: A ``2021-01-01T00:00:00Z`` ``occurredAt`` every zone stores.
_SUPPLIED_STAMP = datetime.datetime(2021, 1, 1, tzinfo=datetime.timezone.utc)


def _written(label: str) -> JSONObject:
    """The payload a written row answers through ``_post``."""
    return {
        "data": {
            "write": {"result": {"label": label, "amount": None, "rank": None}, "errors": []},
        },
    }


@_SQLITE
@pytest.mark.django_db(transaction=True)
@pytest.mark.usefixtures("_tables")
@pytest.mark.parametrize(
    ("data", "label", "stored"),
    [
        pytest.param('label: "omitted"', "omitted", None, id="omitted"),
        pytest.param('label: "null", occurredAt: null', "null", None, id="explicit-null"),
        pytest.param(
            'label: "supplied", occurredAt: "2021-01-01T00:00:00Z"',
            "supplied",
            _SUPPLIED_STAMP,
            id="supplied",
        ),
    ],
)
def test_read_only_validation_default_is_not_an_omitted_root_write(
    data: str,
    label: str,
    stored: datetime.datetime | None,
) -> None:
    """A read-only field's validation default over ``occurred_at`` is never written.

    ``validation_stamp`` (``source="occurred_at"``, ``read_only=True``) defaults to
    ``datetime.max``, which the connection's ``Asia/Tokyo`` zone cannot store; DRF hands it
    to validators only, so a create omitting ``occurredAt`` or sending it ``null`` stores
    ``NULL`` and one sending a storable instant stores that instant.
    """
    with _database_zone("Asia/Tokyo"):
        payload = _post(_schema(_ValidationOnlyDefault), data)
        rows = list(_Parent.objects.values_list("label", "occurred_at"))

    assert payload == _written(label), payload
    assert rows == [(label, stored)]


@_SQLITE
@pytest.mark.django_db(transaction=True)
@pytest.mark.usefixtures("_tables")
def test_a_supplied_value_beside_a_read_only_default_the_zone_cannot_store_is_its_error() -> None:
    """An ``occurredAt`` the connection's zone cannot store is that input's ``invalid`` error.

    ``9999-12-31T23:30:00Z`` is year 10000 in ``Asia/Tokyo``: nothing is written.
    """
    with _database_zone("Asia/Tokyo"):
        payload = _post(
            _schema(_ValidationOnlyDefault),
            'label: "unrepresentable", occurredAt: "9999-12-31T23:30:00Z"',
        )

    _assert_invalid(payload, "occurredAt")
    assert not _Parent.objects.exists()


@_SQLITE
@pytest.mark.django_db(transaction=True)
@pytest.mark.usefixtures("_tables")
def test_an_update_omitting_a_read_only_defaults_column_keeps_its_stored_value() -> None:
    """An update omitting ``occurredAt`` writes ``label`` and keeps the stored instant.

    The read-only ``validation_stamp`` default over the same column is never written.
    """
    with _database_zone("Asia/Tokyo"):
        saved = _Parent.objects.create(label="supplied", occurred_at=_SUPPLIED_STAMP)
        payload = _post(
            _schema(_ValidationOnlyDefault, operation="update"),
            'label: "renamed"',
            row_id=saved_pk(saved),
        )
        rows = list(_Parent.objects.values_list("label", "occurred_at"))

    assert payload == _written("renamed"), payload
    assert rows == [("renamed", _SUPPLIED_STAMP)]


@pytest.mark.django_db(transaction=True)
@pytest.mark.usefixtures("_tables")
def test_read_only_default_as_a_bound_operand_keeps_its_validator_side_name() -> None:
    with override_settings(TIME_ZONE="Asia/Tokyo"):
        refused = _post(_schema(_ReadOnlyOperand), 'label: "readonly"')
        admitted = _post(_schema(_ReadOnlyOperandFit), 'label: "fit-readonly"')
    _assert_invalid(refused, "validation_stamp")
    assert json_at(admitted, "data", "write", "errors") == [], admitted
    assert list(_Parent.objects.values_list("label", "occurred_at")) == [
        ("fit-readonly", None),
    ]


#: ``(serializer, members holding one past 64 bits of microseconds, field)`` per lookup.
_HUGE_MEMBERS = [
    pytest.param(_Annotation, f'value: "{_HUGE}"', "value", id="annotation"),
    pytest.param(_In, f'span: ["{_FIT}", "{_HUGE}"]', "span", id="in"),
    pytest.param(_Range, f'span: ["{_FIT}", "{_HUGE}"]', "span", id="range"),
]

#: ``(serializer, members every backend binds)`` per lookup.
_FITTING_MEMBERS = [
    pytest.param(_Annotation, f'value: "{_FIT}"', id="annotation"),
    pytest.param(_In, f'span: ["{_FIT}"]', id="in"),
    pytest.param(_Range, f'span: ["{_FIT}", "2 00:00:00"]', id="range"),
]


@_SQLITE
@pytest.mark.django_db(transaction=True)
@pytest.mark.usefixtures("_tables")
@pytest.mark.parametrize(("serializer", "value", "field"), _HUGE_MEMBERS)
def test_actual_annotation_and_iterable_lookups_hold_the_bound_member(
    serializer: type[DRFSerializer],
    value: str,
    field: str,
) -> None:
    """A member SQLite cannot bind, in an annotation, ``in`` or ``range`` lookup, is the field's error.

    The validator's own query binds each member; the one past 64 bits of microseconds is
    the field's ``invalid`` error with nothing written.
    """
    payload = _post(_schema(serializer), f'label: "probe", {value}')

    _assert_invalid(payload, field)
    assert not _Parent.objects.exists()


@_POSTGRESQL
@pytest.mark.django_db(transaction=True)
@pytest.mark.usefixtures("_tables")
@pytest.mark.parametrize(("serializer", "value", "field"), _HUGE_MEMBERS)
def test_actual_annotation_and_iterable_lookups_bind_the_huge_member_on_postgresql(
    serializer: type[DRFSerializer],
    value: str,
    field: str,
) -> None:
    """PostgreSQL binds the ``field`` member SQLite refuses as an interval: the row is written."""
    payload = _post(_schema(serializer), f'label: "probe", {value}')

    assert payload == _written("probe"), (field, payload)
    assert list(_Parent.objects.values_list("label", flat=True)) == ["probe"]


@pytest.mark.django_db(transaction=True)
@pytest.mark.usefixtures("_tables")
@pytest.mark.parametrize(("serializer", "value"), _FITTING_MEMBERS)
def test_actual_annotation_and_iterable_lookups_write_fitting_members(
    serializer: type[DRFSerializer],
    value: str,
) -> None:
    """Members every backend binds pass the guarded validator query: the row is written."""
    payload = _post(_schema(serializer), f'label: "fit", {value}')

    assert payload == _written("fit"), payload
    assert list(_Parent.objects.values_list("label", flat=True)) == ["fit"]


@pytest.mark.django_db(transaction=True)
@pytest.mark.usefixtures("_tables")
@pytest.mark.parametrize(
    ("serializer", "value", "field"),
    [
        (_Annotation, f'value: "{_FIT}"', "value"),
        (_In, f'span: ["{_FIT}", "2 00:00:00"]', "span"),
        (_Range, f'span: ["{_FIT}", "2 00:00:00"]', "span"),
    ],
)
def test_actual_lookup_keeps_drfs_ordinary_duplicate_answer(
    serializer: type[DRFSerializer],
    value: str,
    field: str,
) -> None:
    _ = _Other.objects.create(label="existing", span=datetime.timedelta(days=1))
    payload = _post(_schema(serializer), f'label: "duplicate", {value}')
    assert json_at(payload, "data", "write", "result") is None, payload
    assert json_at(payload, "data", "write", "errors", 0, "field") == field, payload
    assert json_at(payload, "data", "write", "errors", 0, "codes") == ["unique"], payload
    assert not _Parent.objects.exists()


@pytest.mark.django_db(transaction=True)
@pytest.mark.usefixtures("_tables")
def test_positive_column_in_lookup_binds_a_negative_sqlite_integer() -> None:
    if connection.vendor != "sqlite":
        pytest.skip("the positive column versus signed driver range control uses SQLite")
    schema = _schema(_PositiveIn)
    negative = _post(schema, 'label: "negative-no-match", values: [-1]')
    assert json_at(negative, "data", "write", "errors") == [], negative
    _ = _Other.objects.create(label="positive-row", positive_amount=1)
    fitting = _post(schema, 'label: "positive-no-match", values: [2]')
    duplicate = _post(schema, 'label: "positive-duplicate", values: [1]')
    assert json_at(fitting, "data", "write", "errors") == [], fitting
    assert json_at(duplicate, "data", "write", "result") is None, duplicate
    assert json_at(duplicate, "data", "write", "errors", 0, "codes") == ["unique"]
    assert list(_Parent.objects.order_by("pk").values_list("label", flat=True)) == [
        "negative-no-match",
        "positive-no-match",
    ]


@pytest.mark.django_db(transaction=True)
@pytest.mark.usefixtures("_tables")
def test_postgresql_client_integer_literal_past_column_width_remains_a_no_match() -> None:
    if connection.vendor != "postgresql":
        pytest.skip("PostgreSQL client cursor integer literal control")
    configuration = require(read_attr(connection, "settings_dict"), is_dict)
    options = require(configuration["OPTIONS"], is_dict)
    if options.get("server_side_binding", False):
        pytest.skip("requires PostgreSQL client-side cursor binding")
    schema = _schema(_WideIn)
    wide = _post(schema, 'label: "wide-no-match", values: ["34359738368"]')
    assert json_at(wide, "data", "write", "errors") == [], wide
    _ = _Other.objects.create(label="one", amount=1)
    duplicate = _post(schema, 'label: "one-duplicate", values: ["1"]')
    assert json_at(duplicate, "data", "write", "result") is None, duplicate
    assert json_at(duplicate, "data", "write", "errors", 0, "codes") == ["unique"]
    assert list(_Parent.objects.values_list("label", flat=True)) == ["wide-no-match"]


@pytest.mark.pg
@pytest.mark.django_db(transaction=True)
@pytest.mark.usefixtures("_tables")
def test_postgresql_server_binding_distinguishes_typed_and_raw_integer_params(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    class RawEquals(BuiltinLookup):
        lookup_name = "raw_equals"

        @override
        def get_rhs_op(self, connection: object, rhs: str) -> str:
            return f"= {rhs}"

    amount_field = _Other._meta.get_field("amount")
    assert isinstance(amount_field, models.IntegerField)
    amount_field.register_lookup(RawEquals)

    class RawWide(_BaseSerializer):
        value = serializers.DecimalField(
            max_digits=None,
            decimal_places=0,
            write_only=True,
            validators=[
                UniqueValidator(
                    queryset=_Other.objects.annotate(value=F("amount")),
                    lookup="raw_equals",
                ),
            ],
        )

        class Meta:
            model = _Parent
            fields = ("label", "value")

    settings = require(read_attr(connection, "settings_dict"), is_dict)
    options = require(settings.get("OPTIONS"), is_dict)
    connection.close()
    try:
        with monkeypatch.context() as configured:
            configured.setitem(options, "server_side_binding", value=True)
            raw = _post(_schema(RawWide), 'label: "raw-wide", value: "34359738368"')
            typed = _post(_schema(_WideIn), 'label: "typed-wide", values: ["34359738368"]')
            assert json_at(raw, "data", "write", "errors") == [], raw
            _assert_invalid(typed, "values")
    finally:
        connection.close()
        lookups = require(read_attr(amount_field, "instance_lookups"), is_dict)
        lookups.pop("raw_equals", None)
    assert list(_Parent.objects.values_list("label", flat=True)) == ["raw-wide"]


@pytest.mark.pg
@pytest.mark.django_db(transaction=True)
@pytest.mark.usefixtures("_tables")
def test_postgresql_positive_array_uses_its_signed_cast_width(
    pg_array_other: type[models.Model],
) -> None:
    array_other = pg_array_other

    class PositiveArray(_BaseSerializer):
        values = serializers.ListField(
            child=serializers.DecimalField(max_digits=None, decimal_places=0),
            write_only=True,
            validators=[
                UniqueValidator(
                    queryset=array_other._default_manager.annotate(values=F("positives")),
                ),
            ],
        )

        class Meta:
            model = _Parent
            fields = ("label", "values")

    _ = array_other._default_manager.create(
        label="existing",
        positives=[1],
        integers=[4],
        times=[datetime.time(9), datetime.time(10)],
    )
    schema = _schema(PositiveArray)
    negative = _post(schema, 'label: "negative-no-match", values: ["-1"]')
    fitting = _post(schema, 'label: "fitting-no-match", values: ["2"]')
    duplicate = _post(schema, 'label: "duplicate", values: ["1"]')
    overflow = _post(schema, 'label: "cast-overflow", values: ["34359738368"]')
    assert [json_at(payload, "data", "write", "errors") for payload in (negative, fitting)] == [
        [],
        [],
    ], (negative, fitting)
    assert json_at(duplicate, "data", "write", "result") is None, duplicate
    assert json_at(duplicate, "data", "write", "errors", 0, "codes") == ["unique"]
    _assert_invalid(overflow, "values")
    assert list(_Parent.objects.order_by("pk").values_list("label", flat=True)) == [
        "negative-no-match",
        "fitting-no-match",
    ]


@pytest.mark.pg
@pytest.mark.django_db(transaction=True)
@pytest.mark.usefixtures("_tables")
def test_postgresql_integer_array_gt_uses_the_selected_driver_oid(
    pg_array_other: type[models.Model],
) -> None:
    if read_attr(read_attr(read_attr(connection, "Database"), "adapt"), "Transformer") is None:
        pytest.skip("the selected array OID path requires psycopg 3")
    array_other = pg_array_other

    class IntegerArrayGT(_BaseSerializer):
        values = serializers.ListField(
            child=serializers.DecimalField(max_digits=None, decimal_places=0),
            write_only=True,
            validators=[
                UniqueValidator(
                    queryset=array_other._default_manager.annotate(values=F("integers")),
                    lookup="gt",
                ),
            ],
        )

        class Meta:
            model = _Parent
            fields = ("label", "values")

    _ = array_other._default_manager.create(
        label="higher-array",
        positives=[1],
        integers=[4],
        times=[datetime.time(9), datetime.time(10)],
    )
    schema = _schema(IntegerArrayGT)
    overflow = _post(schema, 'label: "oid-overflow", values: ["34359738368"]')
    _assert_invalid(overflow, "values")
    assert not _Parent.objects.exists()
    fitting = _post(schema, 'label: "oid-no-match", values: ["5"]')
    assert json_at(fitting, "data", "write", "errors") == [], fitting
    matched = _post(schema, 'label: "oid-match", values: ["2"]')
    assert json_at(matched, "data", "write", "result") is None, matched
    assert json_at(matched, "data", "write", "errors", 0, "codes") == ["unique"]
    assert list(_Parent.objects.values_list("label", flat=True)) == ["oid-no-match"]


@pytest.mark.pg
@pytest.mark.django_db(transaction=True)
@pytest.mark.usefixtures("_tables")
def test_postgresql_recoverable_list_dump_stays_with_drfs_no_match(
    pg_array_other: type[models.Model],
) -> None:
    array_other = pg_array_other

    class TimeArray(_BaseSerializer):
        times = serializers.ListField(
            child=serializers.TimeField(),
            write_only=True,
            validators=[UniqueValidator(queryset=array_other._default_manager.all(), lookup="gt")],
        )

        class Meta:
            model = _Parent
            fields = ("label", "times")

    _ = array_other._default_manager.create(
        label="later",
        positives=[1],
        integers=[4],
        times=[datetime.time(11), datetime.time(12)],
    )
    schema = _schema(TimeArray)
    mixed = _post(schema, 'label: "mixed", times: ["09:00:00", "10:00:00+02:00"]')
    assert json_at(mixed, "data", "write", "errors") == [], mixed
    duplicate = _post(schema, 'label: "duplicate", times: ["09:00:00", "10:00:00"]')
    assert json_at(duplicate, "data", "write", "result") is None, duplicate
    assert json_at(duplicate, "data", "write", "errors", 0, "codes") == ["unique"]
    assert list(_Parent.objects.values_list("label", flat=True)) == ["mixed"]


@pytest.mark.django_db(transaction=True)
@pytest.mark.usefixtures("_tables")
def test_empty_queryset_does_not_bind_the_serializer_only_duration() -> None:
    schema = _schema(_Empty)
    payload = _post(schema, f'label: "empty", span: "{_HUGE}"')
    assert json_at(payload, "data", "write", "errors") == [], payload
    assert _Parent.objects.filter(label="empty").exists()


@pytest.mark.django_db(transaction=True)
@pytest.mark.usefixtures("_tables")
def test_later_empty_predicate_drops_prepared_params_before_execution() -> None:
    payload = _post(_schema(_EmptyAfter), f'label: "later-empty", span: "{_HUGE}"')
    assert json_at(payload, "data", "write", "errors") == [], payload
    assert _Parent.objects.filter(label="later-empty").exists()


@_SQLITE
@pytest.mark.django_db(transaction=True)
@pytest.mark.usefixtures("_tables")
def test_prior_validator_normalization_is_seen_by_the_actual_together_query() -> None:
    """A ``null`` amount an earlier validator normalizes reaches the together query, which binds the span.

    ``_normalize_amount`` turns ``amount: null`` into ``1``, so DRF's
    ``UniqueTogetherValidator`` queries and binds the duration past 64 bits of
    microseconds: ``span``'s ``invalid`` error on SQLite, nothing written.
    """
    payload = _post(_schema(_Normalized), f'label: "normalized", span: "{_HUGE}", amount: null')

    _assert_invalid(payload, "span")
    assert not _Parent.objects.exists()


@_POSTGRESQL
@pytest.mark.django_db(transaction=True)
@pytest.mark.usefixtures("_tables")
def test_prior_validator_normalization_binds_the_huge_span_on_postgresql() -> None:
    """PostgreSQL binds the normalized together query's duration: the row is written."""
    payload = _post(_schema(_Normalized), f'label: "normalized", span: "{_HUGE}", amount: null')

    assert json_at(payload, "data", "write", "errors") == [], payload
    assert list(_Parent.objects.values_list("label", flat=True)) == ["normalized"]


@pytest.mark.django_db(transaction=True)
@pytest.mark.usefixtures("_tables")
def test_eager_date_prep_fails_even_when_null_skips_later_exists() -> None:
    schema = _schema(_EagerDate)
    with override_settings(TIME_ZONE="America/New_York"):
        refused = _post(schema, 'label: "early", day: "0001-01-01", amount: null')
        admitted = _post(schema, 'label: "fit", day: "2021-01-01", amount: null')
    _assert_invalid(refused, "day")
    assert json_at(admitted, "data", "write", "errors") == [], admitted
    delayed = _post(_schema(_DelayedDuration), f'label: "delayed", span: "{_HUGE}", amount: null')
    assert json_at(delayed, "data", "write", "errors") == [], delayed
    assert list(_Parent.objects.order_by("pk").values_list("label", flat=True)) == [
        "fit",
        "delayed",
    ]


@pytest.mark.skipif(
    connection.vendor != "sqlite",
    reason="SQLite duration binding provides the signed-64 refusal",
)
@pytest.mark.django_db(transaction=True)
@pytest.mark.usefixtures("_tables")
@pytest.mark.parametrize(
    ("serializer", "level", "kind"),
    [
        (_NestedTogetherSingle, "single", "together"),
        (_NestedForSingle, "single", "for-date"),
        (_NestedTogetherDeep, "deep", "together"),
        (_NestedForDeep, "deep", "for-date"),
    ],
)
def test_nested_serializer_owns_its_bind_error_at_each_depth(
    serializer: type[DRFSerializer],
    level: str,
    kind: str,
) -> None:
    nested = (
        {"child": NestedSerializerConfig()}
        if level == "single"
        else {"mid": NestedSerializerConfig(nested_fields={"child": NestedSerializerConfig()})}
    )
    schema = _schema(serializer, nested_fields=nested)
    partner = "amount: 8" if kind == "together" else 'day: "2022-01-01"'
    duplicate_partner = "amount: 7" if kind == "together" else 'day: "2021-01-01"'
    _ = _Other.objects.create(
        label="duplicate-source",
        span=datetime.timedelta(days=2),
        amount=7,
        day=datetime.date(2021, 1, 1),
    )

    def _nested(span: str, other: str) -> str:
        child = f'child: {{ span: "{span}", {other} }}'
        return child if level == "single" else f"mid: {{ {child} }}"

    refused = _post(schema, f'label: "refused", {_nested(_HUGE, partner)}', include_path=True)
    path = ["child", "span"] if level == "single" else ["mid", "child", "span"]
    assert json_at(refused, "data", "write", "result") is None, refused
    assert json_at(refused, "data", "write", "errors") == [
        {
            "field": ".".join(path),
            "path": path,
            "messages": ["Enter a value the database can represent."],
            "codes": ["invalid"],
        },
    ], refused
    assert not _Parent.objects.exists()
    assert _Other.objects.count() == 1

    fitting = _post(schema, f'label: "fitting", {_nested("3 00:00:00", partner)}')
    assert json_at(fitting, "data", "write", "errors") == [], fitting
    duplicate = _post(
        schema,
        f'label: "duplicate", {_nested("2 00:00:00", duplicate_partner)}',
        include_path=True,
    )
    assert json_at(duplicate, "data", "write", "result") is None, duplicate
    assert json_at(duplicate, "data", "write", "errors", 0, "codes") == ["unique"], duplicate
    assert list(_Parent.objects.values_list("label", flat=True)) == ["fitting"]
    assert _Other.objects.count() == 2


@pytest.mark.django_db(transaction=True)
@pytest.mark.usefixtures("_tables")
def test_update_instance_value_is_prepared_by_the_other_models_date_field() -> None:
    row = _Parent.objects.create(
        label="before",
        occurred_at=datetime.datetime(1, 1, 1, 0, 30, tzinfo=datetime.timezone.utc),
    )
    schema = _schema(_FilledFromInstance, operation="update")
    with override_settings(TIME_ZONE="America/New_York"):
        payload = _post(schema, 'label: "after"', row_id=saved_pk(row))
    _assert_invalid(payload, "occurredAt")
    row.refresh_from_db()
    assert row.label == "before"
    fit = _Parent.objects.create(
        label="fit-before",
        occurred_at=datetime.datetime(2021, 1, 1, 0, 30, tzinfo=datetime.timezone.utc),
    )
    with override_settings(TIME_ZONE="America/New_York"):
        admitted = _post(schema, 'label: "fit-after"', row_id=saved_pk(fit))
    assert json_at(admitted, "data", "write", "errors") == [], admitted
    fit.refresh_from_db()
    assert fit.label == "fit-after"


#: ``(TIME_ZONE, occurredAt)``: an edge instant whose year's bound SQLite projects past 1..9999.
_YEAR_EDGES = [
    pytest.param("America/New_York", "9999-12-31T12:00:00Z", id="last-year-behind-utc"),
    pytest.param("Asia/Tokyo", "0001-01-01T00:30:00Z", id="first-year-ahead-of-utc"),
]


class _UniqueLabelPerYear(_BaseSerializer):
    class Meta:
        model = _Parent
        fields = ("label", "occurred_at")
        validators = [
            UniqueForYearValidator(
                queryset=_Parent.objects.all(),
                field="label",
                date_field="occurred_at",
            ),
        ]


def _post_year_edge_then_fitting(
    zone: str,
    edge: str,
) -> tuple[JSONObject, JSONObject, JSONObject]:
    """Post the edge year, a fitting year, then the fitting label again in its year, under ``zone``."""
    schema = _schema(_UniqueLabelPerYear)
    with override_settings(TIME_ZONE=zone):
        return (
            _post(schema, f'label: "edge", occurredAt: "{edge}"'),
            _post(schema, 'label: "fit", occurredAt: "2021-06-01T12:00:00Z"'),
            _post(schema, 'label: "fit", occurredAt: "2021-09-01T12:00:00Z"'),
        )


def _assert_repeated_label_is_drfs_unique_error(repeated: JSONObject) -> None:
    """A second ``fit`` in 2021 is DRF's own ``unique`` error on ``label``."""
    assert repeated == {
        "data": {
            "write": {
                "result": None,
                "errors": [
                    {
                        "field": "label",
                        "messages": ['This field must be unique for the "occurred_at" year.'],
                        "codes": ["unique"],
                    },
                ],
            },
        },
    }, repeated


@_SQLITE
@pytest.mark.django_db(transaction=True)
@pytest.mark.usefixtures("_tables")
@pytest.mark.parametrize(("zone", "edge"), _YEAR_EDGES)
def test_unique_for_year_datetime_bound_is_the_date_fields_error(zone: str, edge: str) -> None:
    """A ``date_field`` datetime whose year bound the backend cannot bind is that field's error.

    DRF's ``UniqueForYearValidator`` filters ``occurred_at__year``; over a datetime column
    Django binds the year's first and last instants in the current time zone, and on
    SQLite projects them onto UTC, which leaves years 1..9999 at either end of the range.
    The stored value itself binds, so the year bound alone is refused, as ``occurredAt``'s
    ``invalid`` error with nothing written. A fitting year is written, and a repeat of its
    label is DRF's own ``unique`` error.
    """
    edge_payload, fitting, repeated = _post_year_edge_then_fitting(zone, edge)

    _assert_invalid(edge_payload, "occurredAt")
    assert fitting == _written("fit"), fitting
    _assert_repeated_label_is_drfs_unique_error(repeated)
    assert list(_Parent.objects.order_by("pk").values_list("label", flat=True)) == ["fit"]


@_POSTGRESQL
@pytest.mark.django_db(transaction=True)
@pytest.mark.usefixtures("_tables")
@pytest.mark.parametrize(("zone", "edge"), _YEAR_EDGES)
def test_unique_for_year_datetime_bound_binds_on_postgresql(zone: str, edge: str) -> None:
    """PostgreSQL binds the aware year bounds SQLite refuses: the edge year is written.

    A fitting year is written too, and a repeat of its label is DRF's own ``unique`` error.
    """
    edge_payload, fitting, repeated = _post_year_edge_then_fitting(zone, edge)

    assert edge_payload == _written("edge"), edge_payload
    assert fitting == _written("fit"), fitting
    _assert_repeated_label_is_drfs_unique_error(repeated)
    assert list(_Parent.objects.order_by("pk").values_list("label", flat=True)) == ["edge", "fit"]


#: An aware instant whose date in New York is in year 0: ``DateField`` cannot prepare it.
_BEFORE_YEAR_ONE = datetime.datetime(1, 1, 1, 0, 30, tzinfo=datetime.timezone.utc)


class _OtherBeforeYearOneQuerySet(models.QuerySet[_Other]):
    """A consumer queryset whose ``filter`` adds its own ``day`` constant to every filter."""

    @override
    def filter(self, *args: object, **kwargs: object) -> models.QuerySet[_Other]:
        return super().filter(*args, day__gt=_BEFORE_YEAR_ONE, **kwargs)


class _ParentLastYearQuerySet(models.QuerySet[_Parent]):
    """A consumer queryset whose ``filter`` adds its own ``occurred_at`` year to every filter."""

    @override
    def filter(self, *args: object, **kwargs: object) -> models.QuerySet[_Parent]:
        return super().filter(*args, occurred_at__year=9999, **kwargs)


@pytest.mark.django_db(transaction=True)
@pytest.mark.usefixtures("_tables")
@pytest.mark.parametrize("level", ["field", "serializer"])
@pytest.mark.parametrize(
    "queryset",
    [
        pytest.param(_OtherBeforeYearOneQuerySet(model=_Other), id="prepared-constant"),
        pytest.param(
            _ParentLastYearQuerySet(model=_Parent),
            id="compiled-constant",
            marks=_SQLITE,
        ),
        pytest.param(
            _Other.objects.filter(span__lt=datetime.timedelta.max),
            id="bound-constant",
            marks=_SQLITE,
        ),
    ],
)
def test_a_validator_querysets_own_overflowing_constant_is_no_field_error(
    queryset: models.QuerySet[models.Model],
    level: str,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """An ``OverflowError`` a validator queryset's own constant raises is not the client's.

    The consumer's queryset holds a constant in a lookup on a column the validator does
    not check: an aware date ``DateField`` preparation cannot make naive in New York, a
    year whose last instant SQLite cannot project onto UTC, or a duration past 64 bits of
    microseconds, which SQLite's driver cannot bind. The guard names no field for that
    lookup, so the error is the query's own:
    the mutation fails as an unexpected error (the ``OverflowError`` logged), nothing
    written, never as a field's ``invalid`` error, for a field ``UniqueValidator`` and a
    serializer-level ``UniqueTogetherValidator`` alike. PostgreSQL binds the compiled year
    bound and the duration, so those rows are SQLite's.
    """

    class UniqueLabel(_BaseSerializer):
        class Meta:
            model = _Parent
            fields = ("label", "amount")
            extra_kwargs = {"label": {"validators": [UniqueValidator(queryset=queryset)]}}

    class UniqueLabelAmount(_BaseSerializer):
        class Meta:
            model = _Parent
            fields = ("label", "amount")
            validators = [UniqueTogetherValidator(queryset=queryset, fields=("label", "amount"))]

    serializer_class = UniqueLabel if level == "field" else UniqueLabelAmount
    with override_settings(TIME_ZONE="America/New_York"):
        payload = _post(_schema(serializer_class), 'label: "constant", amount: 3')
    assert json_at(payload, "data") is None, payload
    assert json_at(payload, "errors", 0, "message") == "An unexpected error occurred.", payload
    assert {record.exc_info[0] for record in caplog.records if record.exc_info} == {OverflowError}
    assert not _Parent.objects.exists()


class _OtherSpanBoundQuerySet(models.QuerySet[_Other]):
    """A consumer queryset whose ``filter`` adds its own ``span`` bound to every filter."""

    @override
    def filter(self, *args: object, **kwargs: object) -> models.QuerySet[_Other]:
        return super().filter(*args, span__lt=datetime.timedelta.max, **kwargs)


def _unique_span_schema(queryset: models.QuerySet[_Other]) -> DjangoSchema:
    """A create whose write-only ``span`` carries a ``UniqueValidator`` over ``queryset``."""

    class UniqueSpan(_BaseSerializer):
        span = serializers.DurationField(
            write_only=True,
            validators=[UniqueValidator(queryset=queryset)],
        )

        class Meta:
            model = _Parent
            fields = ("label", "span")

    return _schema(UniqueSpan)


@_SQLITE
@pytest.mark.django_db(transaction=True)
@pytest.mark.usefixtures("_tables")
def test_a_constant_built_while_validating_on_the_checked_column_is_the_field_error(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """A ``filter`` override's ``span`` bound SQLite cannot bind is ``span``'s ``invalid`` error.

    The validator's query builds the lookup while it validates, so the guard names the
    checked field whatever supplied the value: nothing written, nothing logged. Its twin
    over the same bound the queryset already held is
    ``test_a_constant_the_queryset_held_on_the_checked_column_stays_the_query_error``.
    """
    payload = _post(
        _unique_span_schema(_OtherSpanBoundQuerySet(model=_Other)),
        f'label: "constant", span: "{_FIT}"',
    )

    _assert_invalid(payload, "span")
    assert [record.exc_info for record in caplog.records if record.exc_info] == []
    assert not _Parent.objects.exists()


@_SQLITE
@pytest.mark.django_db(transaction=True)
@pytest.mark.usefixtures("_tables")
def test_a_constant_the_queryset_held_on_the_checked_column_stays_the_query_error(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """The same ``span`` bound held by the queryset before validation names no field.

    It is the query's own ``OverflowError``, logged, and the mutation an unexpected error
    with nothing written.
    """
    payload = _post(
        _unique_span_schema(_Other.objects.filter(span__lt=datetime.timedelta.max)),
        f'label: "constant", span: "{_FIT}"',
    )

    # The correlation id is minted per request; every other key is pinned.
    correlation = json_at(payload, "errors", 0, "extensions", "correlationId")
    assert payload == {
        "data": None,
        "errors": [
            {
                "message": "An unexpected error occurred.",
                "locations": [{"line": 1, "column": 12}],
                "path": ["write"],
                "extensions": {"correlationId": correlation},
            },
        ],
    }, payload
    assert {record.exc_info[0] for record in caplog.records if record.exc_info} == {OverflowError}
    assert not _Parent.objects.exists()


def _drf_queries_other(schema: DjangoSchema, data: str, *, row_id: int) -> bool:
    """Whether the update ``data`` on ``row_id`` runs a statement reading ``_Other``'s table.

    Sent with a duration every backend binds, the write leaves the guard nothing to hold,
    so whether a uniqueness statement runs is the installed DRF validator's own decision.
    """
    table = connection.ops.quote_name(_Other._meta.db_table)
    with CaptureQueriesContext(connection) as queries:
        payload = _post(schema, data, row_id=row_id)
    assert json_at(payload, "data", "write", "errors") == [], payload
    return any(table in query["sql"] for query in queries.captured_queries)


#: ``(serializer, stored row values, update input over a duration, values it writes)``.
_DRF_DECISIONS = [
    pytest.param(_Condition, {"amount": 1}, 'span: "{}"', {}, id="condition-only-change"),
    pytest.param(
        _Condition,
        {"amount": 1},
        'amount: 1, span: "{}"',
        {},
        id="constraint-value-sent-as-stored",
    ),
    pytest.param(
        _Condition,
        {"amount": 1},
        'amount: 2, span: "{}"',
        {"amount": 2},
        id="constraint-value-changed",
    ),
    pytest.param(
        _NullableCondition,
        {"amount": None, "rank": 1},
        'rank: 2, span: "{}"',
        {"rank": 2},
        id="omitted-null-partner",
    ),
]
#: ``_DRF_DECISIONS`` without the written values, for the rows that refuse the update.
_DRF_REFUSALS = [pytest.param(*case.values[:3], id=case.id) for case in _DRF_DECISIONS]


def _update_past_64_bits(
    serializer_class: type[DRFSerializer],
    stored: dict[str, int | None],
    data: str,
) -> tuple[bool, JSONObject, int]:
    """Ask DRF on a twin row whether the update queries, then send it past 64 bits on a row.

    Returns whether DRF queried, the payload of the update sending a duration past 64 bits
    of microseconds, and the updated row's pk.
    """
    schema = _schema(serializer_class, operation="update")
    twin = _Parent.objects.create(label="twin", **stored)
    row = _Parent.objects.create(label="row", **stored)
    queried = _drf_queries_other(schema, data.format(_FIT), row_id=saved_pk(twin))
    return queried, _post(schema, data.format(_HUGE), row_id=saved_pk(row)), saved_pk(row)


@_SQLITE
@pytest.mark.django_db(transaction=True)
@pytest.mark.usefixtures("_tables")
@pytest.mark.parametrize(("serializer_class", "stored", "data"), _DRF_REFUSALS)
def test_an_update_drf_checks_holds_a_duration_sqlite_cannot_bind_as_its_field_error(
    serializer_class: type[DRFSerializer],
    stored: dict[str, int | None],
    data: str,
) -> None:
    """Where the installed DRF queries for the update, the guard holds the duration it binds.

    The installed DRF decides whether a changed ``condition_fields`` value or a constraint
    value sent as stored counts as a change, and whether a null one skips the check; the
    update sent with a fitting duration on a twin row asks it. Where it queries, the same
    update with a duration past 64 bits of microseconds is ``span``'s ``invalid`` error on
    SQLite, the row kept. Where it does not,
    ``test_an_update_drf_skips_writes_a_duration_sqlite_cannot_bind`` runs.
    """
    queried, payload, row = _update_past_64_bits(serializer_class, stored, data)
    if not queried:
        pytest.skip("the installed DRF runs no uniqueness query for this update")

    _assert_invalid(payload, "span")
    assert _Parent.objects.filter(pk=row, **stored).exists()


@_SQLITE
@pytest.mark.django_db(transaction=True)
@pytest.mark.usefixtures("_tables")
@pytest.mark.parametrize(
    (
        "serializer_class",
        "stored",
        "data",
        "written",
    ),
    _DRF_DECISIONS,
)
def test_an_update_drf_skips_writes_a_duration_sqlite_cannot_bind(
    serializer_class: type[DRFSerializer],
    stored: dict[str, int | None],
    data: str,
    written: dict[str, int],
) -> None:
    """Where the installed DRF runs no uniqueness query, the duration past 64 bits is written.

    The guard holds only the query DRF runs; the complementary case is
    ``test_an_update_drf_checks_holds_a_duration_sqlite_cannot_bind_as_its_field_error``.
    """
    queried, payload, row = _update_past_64_bits(serializer_class, stored, data)
    if queried:
        pytest.skip("the installed DRF queries for this update")

    assert json_at(payload, "data", "write", "errors") == [], payload
    assert _Parent.objects.filter(pk=row, **(stored | written)).exists()


@_POSTGRESQL
@pytest.mark.django_db(transaction=True)
@pytest.mark.usefixtures("_tables")
@pytest.mark.parametrize(
    (
        "serializer_class",
        "stored",
        "data",
        "written",
    ),
    _DRF_DECISIONS,
)
def test_an_update_over_a_uniqueness_condition_writes_the_huge_duration_on_postgresql(
    serializer_class: type[DRFSerializer],
    stored: dict[str, int | None],
    data: str,
    written: dict[str, int],
) -> None:
    """PostgreSQL binds the duration past 64 bits of microseconds whatever DRF decides."""
    _queried, payload, row = _update_past_64_bits(serializer_class, stored, data)

    assert json_at(payload, "data", "write", "errors") == [], payload
    assert _Parent.objects.filter(pk=row, **(stored | written)).exists()


#: DRF 3.18 gives ``UniqueTogetherValidator`` a ``nulls_distinct`` argument 3.17 does not take.
_NULLS_DISTINCT = pytest.mark.skipif(
    "nulls_distinct" not in inspect.signature(UniqueTogetherValidator).parameters,
    reason="this DRF release has no nulls_distinct constructor argument",
)


def _null_bound_schema() -> DjangoSchema:
    """A create whose together validator queries beside a ``null`` ``amount`` too."""

    class NullBound(_BaseSerializer):
        span = serializers.DurationField(write_only=True)
        amount = serializers.IntegerField(allow_null=True)

        class Meta:
            model = _Parent
            fields = ("label", "span", "amount")
            validators = [
                UniqueTogetherValidator(
                    queryset=_Other.objects.all(),
                    fields=("span", "amount"),
                    nulls_distinct=False,
                ),
            ]

    return _schema(NullBound)


@_NULLS_DISTINCT
@_SQLITE
@pytest.mark.django_db(transaction=True)
@pytest.mark.usefixtures("_tables")
def test_nulls_distinct_false_binds_the_nullable_constraint_only_when_supported() -> None:
    schema = _null_bound_schema()
    refused = _post(schema, f'label: "refused-null", span: "{_HUGE}", amount: null')
    fitting = _post(schema, f'label: "fitting-null", span: "{_FIT}", amount: null')
    _assert_invalid(refused, "span")
    assert json_at(fitting, "data", "write", "errors") == [], fitting
    assert list(_Parent.objects.values_list("label", flat=True)) == ["fitting-null"]


@_NULLS_DISTINCT
@_POSTGRESQL
@pytest.mark.django_db(transaction=True)
@pytest.mark.usefixtures("_tables")
def test_nulls_distinct_false_binds_the_huge_span_on_postgresql() -> None:
    """PostgreSQL binds the duration DRF queries beside a ``null`` ``amount``: the row is written."""
    payload = _post(_null_bound_schema(), f'label: "null", span: "{_HUGE}", amount: null')

    assert payload == _written("null"), payload
    assert list(_Parent.objects.values_list("label", flat=True)) == ["null"]


@pytest.mark.django_db(transaction=True)
@pytest.mark.usefixtures("_tables")
def test_condition_sources_leave_an_unused_first_annotation_for_the_guard() -> None:
    _ = _Other.objects.create(label="existing", amount=29, rank=2, positive_amount=3)
    observed: list[tuple[dict[str, object], str, bool]] = []

    class ObservedCondition(Q):
        @override
        def check(self, against: dict[str, object], using: str = "default") -> bool:
            checked = super().check(against, using=using)
            observed.append((dict(against), using, checked))
            return checked

    class ConditionSources(_BaseSerializer):
        condition_rank = serializers.IntegerField(source="_dsf_validator_guard", write_only=True)
        condition_amount = serializers.IntegerField(
            source="_dsf_validator_guard_1",
            write_only=True,
        )

        class Meta:
            model = _Parent
            fields = (
                "label",
                "amount",
                "condition_rank",
                "condition_amount",
            )
            validators = [
                UniqueTogetherValidator(
                    queryset=_Other.objects.annotate(
                        _dsf_validator_guard=F("rank"),
                        _dsf_validator_guard_1=F("positive_amount"),
                    ),
                    fields=("amount",),
                    condition_fields=("condition_rank", "condition_amount"),
                    condition=ObservedCondition(
                        _dsf_validator_guard__gt=0,
                        _dsf_validator_guard_1__gt=0,
                    ),
                ),
            ]

        @override
        def create(self, validated_data: dict[str, object]) -> _Parent:
            _ = validated_data.pop("_dsf_validator_guard")
            _ = validated_data.pop("_dsf_validator_guard_1")
            return super().create(validated_data)

    payload = _post(
        _schema(ConditionSources),
        'label: "unique-condition", amount: 31, conditionRank: 2, conditionAmount: 3',
    )
    assert json_at(payload, "data", "write", "errors") == [], payload
    assert _Parent.objects.filter(label="unique-condition", amount=31).exists()
    assert len(observed) == 1
    against, alias, checked = observed[0]
    assert list(against) == [
        "_dsf_validator_guard_2",
        "_dsf_validator_guard",
        "_dsf_validator_guard_1",
    ]
    installer = against.pop("_dsf_validator_guard_2")
    assert isinstance(installer, _GuardInstaller)
    assert isinstance(installer.query, Query)
    assert against == {"_dsf_validator_guard": 2, "_dsf_validator_guard_1": 3}
    assert alias == connection.alias
    assert checked is False


@pytest.mark.django_db(transaction=True)
@pytest.mark.usefixtures("_tables")
def test_a_null_condition_value_drfs_check_does_not_match_is_written() -> None:
    """A ``null`` condition value DRF's own check leaves unmatched is written by the guarded one.

    Beside an ``_Other`` sharing ``amount`` whose ``day`` meets ``_DAY_CONDITION``, DRF's
    ``qs_exists_with_condition`` answers no duplicate for ``day: null``: ``Q.check`` cannot
    type the bare ``None`` it annotates and DRF reads that ``FieldError`` as no match, on every
    supported Django. The guarded condition check answers the same, so the row is written.
    """
    _ = _Other.objects.create(
        label="matched-other",
        amount=1,
        day=datetime.date(2021, 1, 1),
    )
    duplicate = qs_exists_with_condition(
        _Other.objects.filter(amount=1),
        _DAY_CONDITION,
        {"day": None},
    )

    payload = _post(
        _schema(_NullableDayCondition),
        'label: "nullable-condition", amount: 1, day: null',
    )

    assert duplicate is False
    assert payload == {
        "data": {
            "write": {
                "result": {"label": "nullable-condition", "amount": 1, "rank": None},
                "errors": [],
            },
        },
    }, payload
    assert list(_Parent.objects.values_list("label", flat=True)) == ["nullable-condition"]


_DECIMAL_OPERAND = Decimal(86399999913600000000)


def _decimal_operand_serializer(*, short_circuit: str) -> type[DRFSerializer]:
    """A ``UniqueValidator`` over a queryset whose duration predicate SQLite's shortcut drops.

    ``full`` ORs the duration predicate with an always-true one, ``empty`` ANDs it with an
    always-false one beside ``label="kept"``; either way Django discards the duration's
    parameter, while the annotated decimal, equal to that duration's microseconds, survives.
    """
    duration = datetime.timedelta(days=999999999)
    predicate = (
        Q(span=duration) | ~Q(pk__in=[])
        if short_circuit == "full"
        else (Q(span=duration) & Q(pk__in=[])) | Q(label="kept")
    )
    decimal_field: ConcreteField = models.DecimalField(max_digits=24, decimal_places=0)
    candidates = _Other.objects.filter(predicate).annotate(
        value=Value(_DECIMAL_OPERAND, output_field=decimal_field),
    )

    class DecimalOperand(_BaseSerializer):
        value = serializers.DecimalField(
            max_digits=24,
            decimal_places=0,
            write_only=True,
            validators=[UniqueValidator(queryset=candidates)],
        )

        class Meta:
            model = _Parent
            fields = ("label", "value")

    return DecimalOperand


@pytest.mark.skipif(connection.vendor != "sqlite", reason="SQLite duration integer binding")
@pytest.mark.django_db(transaction=True)
@pytest.mark.usefixtures("_tables")
@pytest.mark.parametrize("short_circuit", ["full", "empty"])
def test_discarded_predicate_with_an_equal_surviving_decimal_writes_what_drf_finds_available(
    short_circuit: str,
) -> None:
    """Native result-set shortcuts drop the duration, despite an equal decimal surviving.

    With no row to match, DRF's own validator admits the value and so does the guarded one:
    the row is written.
    """
    serializer_class = _decimal_operand_serializer(short_circuit=short_circuit)
    native = serializer_class(data={"label": "native", "value": str(_DECIMAL_OPERAND)})
    assert native.is_valid(), read_attr(native, "errors")

    payload = _post(_schema(serializer_class), f'label: "written", value: "{_DECIMAL_OPERAND}"')

    assert payload == _written("written"), payload
    assert list(_Parent.objects.values_list("label", flat=True)) == ["written"]


@pytest.mark.skipif(connection.vendor != "sqlite", reason="SQLite duration integer binding")
@pytest.mark.django_db(transaction=True)
@pytest.mark.usefixtures("_tables")
@pytest.mark.parametrize("short_circuit", ["full", "empty"])
def test_discarded_predicate_with_an_equal_surviving_decimal_refuses_what_drf_finds_duplicate(
    short_circuit: str,
) -> None:
    """Native result-set shortcuts drop the duration, despite an equal decimal surviving.

    With a ``kept`` row matching, DRF's own validator refuses the value as ``unique`` and so
    does the guarded one: DRF's ``unique`` error on ``value``, nothing written.
    """
    _ = _Other.objects.create(label="kept")
    serializer_class = _decimal_operand_serializer(short_circuit=short_circuit)
    native = serializer_class(data={"label": "native", "value": str(_DECIMAL_OPERAND)})
    assert not native.is_valid()
    native_errors = require(read_attr(native, "errors"), is_dict)
    assert read_attr(json_at(native_errors, "value", 0), "code") == "unique"

    payload = _post(_schema(serializer_class), f'label: "written", value: "{_DECIMAL_OPERAND}"')

    assert payload == {
        "data": {
            "write": {
                "result": None,
                "errors": [
                    {
                        "field": "value",
                        "messages": ["This field must be unique."],
                        "codes": ["unique"],
                    },
                ],
            },
        },
    }, payload
    assert not _Parent.objects.exists()


@pytest.mark.django_db(transaction=True)
@pytest.mark.usefixtures("_tables")
@pytest.mark.parametrize("family", ["field", "for_date"])
def test_plain_nested_dotted_scalar_uses_the_validators_native_source_leaf(
    family: str,
) -> None:
    """A supported serializer-only dotted scalar keeps its declared nested error path."""
    field_validators = (
        [UniqueValidator(queryset=_Other.objects.all())] if family == "field" else []
    )

    def _normalize_stamp(attrs: dict[str, object]) -> None:
        attrs["stamp"] = require(attrs["payload"], is_dict)["day"]

    class Payload(serializers.Serializer[object]):
        stamp = serializers.DateTimeField(
            source="payload.day",
            default_timezone=datetime.timezone.utc,
            validators=field_validators,
        )
        day = serializers.DateField()

        class Meta:
            validators = (
                [
                    _normalize_stamp,
                    UniqueForDateValidator(
                        queryset=_Other.objects.all(),
                        field="stamp",
                        date_field="day",
                    ),
                ]
                if family == "for_date"
                else []
            )

    class NestedPayload(_BaseSerializer):
        child = Payload()

        class Meta:
            model = _Parent
            fields = ("label", "child")

        @override
        def create(self, validated_data: dict[str, object]) -> _Parent:
            _ = validated_data.pop("child")
            return _Parent.objects.create(**validated_data)

    schema = _schema(NestedPayload, nested_fields={"child": NestedSerializerConfig()})
    with override_settings(TIME_ZONE="America/New_York"):
        native = Payload(data={"stamp": "2021-01-01T12:00:00Z", "day": "2021-01-01"})
        assert native.is_valid()
        refused = _post(
            schema,
            'label: "refused", child: { stamp: "0001-01-01T00:30:00Z", day: "2021-01-01" }',
            include_path=True,
        )
        assert json_at(refused, "data", "write", "result") is None, refused
        assert json_at(refused, "data", "write", "errors") == [
            {
                "field": "child.stamp",
                "path": ["child", "stamp"],
                "messages": ["Enter a value the database can represent."],
                "codes": ["invalid"],
            },
        ], refused
        assert not _Parent.objects.exists()
        fitting = _post(
            schema,
            'label: "fitting", child: { stamp: "2021-01-01T12:00:00Z", day: "2021-01-01" }',
        )
        assert json_at(fitting, "data", "write", "errors") == [], fitting
        _ = _Other.objects.create(label="duplicate", day=datetime.date(2021, 1, 1))
        duplicate = _post(
            schema,
            'label: "duplicate", child: { stamp: "2021-01-01T12:00:00Z", day: "2021-01-01" }',
        )
        assert json_at(duplicate, "data", "write", "result") is None, duplicate
        assert json_at(duplicate, "data", "write", "errors", 0, "field") == "child.stamp", (
            duplicate
        )
        assert json_at(duplicate, "data", "write", "errors", 0, "codes") == ["unique"], duplicate
    assert list(_Parent.objects.values_list("label", flat=True)) == ["fitting"]


@pytest.mark.django_db(transaction=True)
@pytest.mark.usefixtures("_tables")
@pytest.mark.parametrize("optional_owner", ["root", "child"])
def test_nested_input_uses_its_own_model_and_optional_field_context(
    optional_owner: str,
) -> None:
    """Equal field names at different levels keep each level's model and optionality."""

    class Child(serializers.Serializer[object]):
        amount = serializers.CharField()

    class NestedLabel(_BaseSerializer):
        child = Child()

        class Meta:
            model = _Parent
            fields = ("label", "amount", "child")

        @override
        def create(self, validated_data: dict[str, object]) -> _Parent:
            child = require(validated_data.pop("child"), is_dict)
            validated_data["amount"] = child["amount"]
            return _Parent.objects.create(**validated_data)

    schema = _schema(
        NestedLabel,
        optional_fields=("amount",) if optional_owner == "root" else None,
        nested_fields={
            "child": NestedSerializerConfig(
                optional_fields=("amount",) if optional_owner == "child" else None,
            ),
        },
    )
    payload = _post(schema, 'label: "written", child: { amount: "7" }')
    assert json_at(payload, "data", "write", "errors") == [], payload
    assert json_at(payload, "data", "write", "result", "amount") == 7, payload
    assert list(_Parent.objects.values_list("label", "amount")) == [("written", 7)]


def _condition_create(sent: str) -> tuple[bool, JSONObject]:
    """Create a ``_Parent`` whose condition reads ``sent``; whether DRF queried, and the payload."""
    table = connection.ops.quote_name(_Other._meta.db_table)
    with CaptureQueriesContext(connection) as queries:
        payload = _post(_schema(_Condition), f'label: "made", amount: 1, span: "{sent}"')
    return any(table in query["sql"] for query in queries.captured_queries), payload


#: The payload of a written ``_condition_create``.
_CONDITION_WRITTEN: JSONObject = {
    "data": {"write": {"result": {"label": "made", "amount": 1, "rank": None}, "errors": []}},
}


@_SQLITE
@pytest.mark.django_db(transaction=True)
@pytest.mark.usefixtures("_tables")
def test_a_create_holds_the_condition_duration_sqlite_cannot_bind() -> None:
    """A create always runs the conditional check: the duration it cannot bind is ``span``'s error."""
    _queried, payload = _condition_create(_HUGE)

    _assert_invalid(payload, "span")
    assert not _Parent.objects.exists()


@pytest.mark.django_db(transaction=True)
@pytest.mark.usefixtures("_tables")
@pytest.mark.parametrize(
    "sent",
    [pytest.param(_FIT, id="fits"), pytest.param(_HUGE, id="past-64-bits", marks=_POSTGRESQL)],
)
def test_a_create_writes_the_condition_duration_the_backend_binds(sent: str) -> None:
    """A create's conditional check queries with a duration the backend binds, then writes the row."""
    queried, payload = _condition_create(sent)

    assert queried is True
    assert payload == _CONDITION_WRITTEN, payload
    assert list(_Parent.objects.values_list("label", "amount")) == [("made", 1)]


class _SpanRow(models.Model):
    """A row holding a ``span`` beside the columns a uniqueness rule can read with it."""

    label: models.TextField[str, str] = models.TextField(default="")
    span: models.DurationField[
        str | datetime.timedelta,
        datetime.timedelta,
    ] = models.DurationField()
    amount: models.IntegerField[float | int | str, int] = models.IntegerField(default=1)
    rank: models.IntegerField[float | int | str, int] = models.IntegerField(default=1)
    day: models.DateField[str | datetime.date | None, datetime.date | None] = models.DateField(
        null=True,
    )

    class Meta:
        abstract = True
        app_label = "scalars"
        managed = False

    @override
    def __str__(self) -> str:
        return self.label


class _PlainSpan(_SpanRow):
    """A ``span`` no uniqueness rule reads."""

    class Meta(_SpanRow.Meta):
        pass


class _UniqueSpan(_SpanRow):
    """A ``span`` unique on its own."""

    span: models.DurationField[
        str | datetime.timedelta,
        datetime.timedelta,
    ] = models.DurationField(unique=True)

    class Meta(_SpanRow.Meta):
        verbose_name = "span row"


class _TogetherSpan(_SpanRow):
    """A ``span`` unique together with ``amount``."""

    class Meta(_SpanRow.Meta):
        unique_together = (("span", "amount"),)


class _ConditionalSpan(_SpanRow):
    """A ``span`` unique among the rows of positive ``amount``."""

    class Meta(_SpanRow.Meta):
        constraints = (
            models.UniqueConstraint(
                fields=("span",),
                condition=Q(amount__gt=0),
                name="bind_conditional_span_key",
            ),
        )


class _SpanCondition(_SpanRow):
    """``amount`` and ``rank`` unique among the rows of positive ``span``."""

    class Meta(_SpanRow.Meta):
        constraints = (
            models.UniqueConstraint(
                fields=("amount", "rank"),
                condition=Q(span__gt=datetime.timedelta(0)),
                name="bind_span_condition_key",
            ),
        )


class _SpanPerDay(_SpanRow):
    """A ``span`` unique for its ``day``."""

    span: models.DurationField[
        str | datetime.timedelta,
        datetime.timedelta,
    ] = models.DurationField(unique_for_date="day")

    class Meta(_SpanRow.Meta):
        pass


class _UniqueStamp(models.Model):
    """A row holding a unique time."""

    label: models.TextField[str, str] = models.TextField(default="")
    stamp: models.TimeField[
        str | datetime.time | datetime.datetime,
        datetime.time,
    ] = models.TimeField(unique=True)
    amount: models.IntegerField[float | int | str, int] = models.IntegerField(default=1)
    rank: models.IntegerField[float | int | str, int] = models.IntegerField(default=1)

    class Meta:
        app_label = "scalars"
        managed = False

    @override
    def __str__(self) -> str:
        return self.label


@pytest.fixture
def _duration_text(monkeypatch: pytest.MonkeyPatch) -> None:
    """Publish a ``DurationField`` column as its text, a consumer's ``SCALAR_MAP`` entry."""
    monkeypatch.setitem(SCALAR_MAP, models.DurationField, str)


def _serializer_over(
    row_model: type[models.Model],
    fields: tuple[str, ...],
    attrs: Mapping[str, object] | None = None,
    *,
    validators: list[object] | None = None,
) -> type[DRFSerializer]:
    """A ``ModelSerializer`` over ``row_model`` declaring ``attrs``.

    ``validators`` replaces the serializer-level validators DRF builds from the model.
    """
    meta: dict[str, object] = {"model": row_model, "fields": fields}
    if validators is not None:
        meta["validators"] = validators
    return type(
        "RowSerializer",
        (serializers.ModelSerializer,),
        {**(attrs or {}), "Meta": type("Meta", (), meta)},
    )


def _row_written(label: str) -> JSONObject:
    """The payload of a written row whose ``amount`` and ``rank`` are ``1``."""
    return {
        "data": {"write": {"result": {"label": label, "amount": 1, "rank": 1}, "errors": []}},
    }


def _stored_spans(row_model: type[models.Model]) -> list[object]:
    """Every stored ``span`` of ``row_model``, oldest first."""
    return list(row_model._default_manager.order_by("pk").values_list("span", flat=True))


#: What each uniqueness rule makes DRF bind ``span`` in; ``plain`` binds it in no query.
_ROOT_RULES = [
    pytest.param(_PlainSpan, id="plain"),
    pytest.param(_UniqueSpan, id="unique"),
    pytest.param(_TogetherSpan, id="together"),
    pytest.param(_ConditionalSpan, id="conditional"),
]
#: Durations one day past 64 bits of microseconds, at either end.
_PAST_64_BITS = [
    pytest.param("106751992 00:00:00", 106_751_992, id="past-64-bits"),
    pytest.param("-106751992 00:00:00", -106_751_992, id="past-64-bits-negative"),
]
#: The span a row holds before an update.
_STORED_SPAN = datetime.timedelta(days=2)


def _write_span(row_model: type[models.Model], operation: str, sent: str) -> JSONObject:
    """Create a ``row_model`` row of ``span`` ``sent``, or update one holding ``_STORED_SPAN``."""
    row_id = (
        saved_pk(row_model._default_manager.create(label="stored", span=_STORED_SPAN))
        if operation == "update"
        else None
    )
    schema = _schema(
        _serializer_over(row_model, ("label", "span", "amount")),
        operation=operation,
        written_model=row_model,
    )
    return _post(schema, f'label: "sent", span: "{sent}", amount: 1', row_id=row_id)


@_SQLITE
@pytest.mark.django_db(transaction=True)
@pytest.mark.usefixtures("_duration_text")
@pytest.mark.parametrize(
    ("operation", "kept"),
    [("create", []), ("update", [("stored", _STORED_SPAN)])],
    ids=["create", "update"],
)
@pytest.mark.parametrize("row_model", _ROOT_RULES)
@pytest.mark.parametrize(("sent", "_days"), _PAST_64_BITS)
def test_a_span_column_sqlite_cannot_bind_is_its_field_error_under_every_rule(
    operation: str,
    kept: list[tuple[str, datetime.timedelta]],
    row_model: type[models.Model],
    sent: str,
    _days: int,
) -> None:
    """A duration past 64 bits of microseconds is ``span``'s ``invalid`` error, nothing written.

    SQLite binds a duration as its microsecond count and raises ``OverflowError`` past 64
    bits, at the save or in the query DRF's ``UniqueValidator`` (``unique=True``, a
    conditional ``UniqueConstraint``) or ``UniqueTogetherValidator`` runs inside
    ``is_valid()``, where DRF does not catch it. Three holds refuse it in series, each
    enough alone: the conversion hold
    (django_strawberry_framework/rest_framework/resolvers.py::_storability_failing), the
    validator query's bind guard
    (django_strawberry_framework/utils/query_bind.py::guard_query) and the check after
    ``is_valid()``
    (django_strawberry_framework/rest_framework/resolvers.py::_unstorable_value_errors).
    """
    with model_tables(row_model):
        payload = _write_span(row_model, operation, sent)
        rows = list(row_model._default_manager.values_list("label", "span"))

    _assert_invalid(payload, "span")
    assert rows == kept


@pytest.mark.django_db(transaction=True)
@pytest.mark.usefixtures("_duration_text")
@pytest.mark.parametrize("operation", ["create", "update"])
@pytest.mark.parametrize("row_model", _ROOT_RULES)
@pytest.mark.parametrize(
    ("sent", "days"),
    [
        pytest.param("106751991 00:00:00", 106_751_991, id="fits-64-bits"),
        *(pytest.param(*case.values, id=case.id, marks=_POSTGRESQL) for case in _PAST_64_BITS),
    ],
)
def test_a_span_column_the_backend_binds_is_written_under_every_rule(
    operation: str,
    row_model: type[models.Model],
    sent: str,
    days: int,
) -> None:
    """A duration the backend binds passes its uniqueness check and is stored as sent.

    One fitting 64 bits of microseconds is written on every backend; PostgreSQL binds an
    ``interval``, so the durations SQLite refuses are written there too.
    """
    with model_tables(row_model):
        payload = _write_span(row_model, operation, sent)
        rows = list(row_model._default_manager.values_list("label", "span"))

    assert payload == _row_written("sent"), payload
    assert rows == [("sent", datetime.timedelta(days=days))]


def _evening_utc(_serializer: object, value: datetime.date) -> datetime.datetime:
    """A ``validate_day`` hook answering the validated date's 20:00 UTC instant."""
    return datetime.datetime.combine(value, datetime.time(20), tzinfo=datetime.timezone.utc)


def _write_hooked_day(day: str) -> tuple[JSONObject, list[object]]:
    """Create an ``_Other`` whose ``validate_day`` leaves an instant, with Tokyo the default zone.

    Returns the payload and every stored ``day``.
    """
    serializer_class = _serializer_over(_Other, ("label", "day"), {"validate_day": _evening_utc})
    with override_settings(TIME_ZONE="Asia/Tokyo"):
        payload = _post(
            _schema(serializer_class, written_model=_Other),
            f'label: "hooked", day: "{day}"',
        )
        return payload, list(_Other.objects.values_list("day", flat=True))


@pytest.mark.django_db(transaction=True)
@pytest.mark.usefixtures("_tables")
def test_a_hooks_instant_whose_default_zone_date_overflows_is_the_date_fields_error() -> None:
    """An aware datetime a hook leaves for a ``DateField`` is refused where Django cannot cast it.

    Django casts it to a date in the default time zone at the save; 9999-12-31 20:00 UTC is
    in year 10000 in ``Asia/Tokyo``: ``day``'s ``invalid`` error, nothing written.
    """
    payload, stored = _write_hooked_day("9999-12-31")

    _assert_invalid(payload, "day")
    assert stored == []


@pytest.mark.django_db(transaction=True)
@pytest.mark.usefixtures("_tables")
def test_a_hooks_instant_for_a_date_field_is_stored_as_its_default_zone_date() -> None:
    """The hook's 2021-06-15 20:00 UTC instant is stored as 2021-06-16, its ``Asia/Tokyo`` date."""
    payload, stored = _write_hooked_day("2021-06-15")

    assert payload == _written("hooked"), payload
    assert stored == [datetime.date(2021, 6, 16)]


def _day_kept(_serializer: object, value: datetime.datetime) -> datetime.date:
    """A ``validate_occurred_at`` hook answering the validated datetime's date alone."""
    return value.date()


def _utc_wall_clock_kept(_serializer: object, value: datetime.datetime) -> datetime.datetime:
    """A ``validate_occurred_at`` hook answering the validated datetime's UTC wall clock, naive."""
    return value.astimezone(datetime.timezone.utc).replace(tzinfo=None)


def _write_kept_stamp(
    zone: str,
    sent: str,
    keep: Callable[[object, datetime.datetime], datetime.date],
) -> tuple[JSONObject, list[object]]:
    """Create a ``_Parent`` whose ``validate_occurred_at`` is ``keep``, with ``zone`` the default.

    Returns the payload and every stored ``occurred_at``.
    """
    serializer_class = _serializer_over(
        _Parent,
        ("label", "occurred_at"),
        {"validate_occurred_at": keep},
    )
    with override_settings(TIME_ZONE=zone):
        payload = _post(_schema(serializer_class), f'label: "kept", occurredAt: "{sent}"')
        return payload, list(_Parent.objects.values_list("occurred_at", flat=True))


@pytest.mark.django_db(transaction=True)
@pytest.mark.usefixtures("_tables")
@pytest.mark.parametrize(
    ("zone", "keep"),
    [
        pytest.param("Asia/Tokyo", _day_kept, id="tokyo-date"),
        pytest.param("Etc/GMT-14", _day_kept, id="utc-plus-14-date"),
        pytest.param("Asia/Tokyo", _utc_wall_clock_kept, id="tokyo-naive-datetime"),
    ],
)
def test_a_hooks_date_or_naive_datetime_whose_instant_overflows_is_the_datetime_fields_error(
    zone: str,
    keep: Callable[[object, datetime.datetime], datetime.date],
) -> None:
    """A date or naive datetime a hook leaves for a ``DateTimeField`` is refused before year 1.

    Django stores a date there as its midnight and a naive datetime as it is, each made aware
    in the default time zone; ahead of UTC, midnight of 0001-01-01 is an instant in year 0:
    ``occurredAt``'s ``invalid`` error, nothing written.
    """
    payload, stored = _write_kept_stamp(zone, "0001-01-01T00:00:00Z", keep)

    _assert_invalid(payload, "occurredAt")
    assert stored == []


@pytest.mark.django_db(transaction=True)
@pytest.mark.usefixtures("_tables")
@pytest.mark.parametrize(
    (
        "zone",
        "keep",
        "left",
        "instant",
    ),
    [
        pytest.param(
            "UTC",
            _day_kept,
            "2021-06-15 00:00:00",
            datetime.datetime(2021, 6, 15, tzinfo=datetime.timezone.utc),
            id="utc-date",
        ),
        pytest.param(
            "America/Chicago",
            _day_kept,
            "2021-06-15 00:00:00",
            datetime.datetime(2021, 6, 15, 5, tzinfo=datetime.timezone.utc),
            id="chicago-date",
        ),
        pytest.param(
            "America/Chicago",
            _utc_wall_clock_kept,
            "2021-06-15 09:30:00",
            datetime.datetime(2021, 6, 15, 14, 30, tzinfo=datetime.timezone.utc),
            id="chicago-naive-datetime",
        ),
    ],
)
def test_a_hooks_date_or_naive_datetime_is_stored_as_its_default_zone_instant(
    zone: str,
    keep: Callable[[object, datetime.datetime], datetime.date],
    left: str,
    instant: datetime.datetime,
) -> None:
    """A date the backend can store is written as its default-zone midnight, a naive datetime as is.

    Django warns once, as the save makes the value aware; the hold reads the same instant
    beforehand without a warning of its own.
    """
    with pytest.warns(RuntimeWarning, match="received a naive datetime") as warned:
        payload, stored = _write_kept_stamp(zone, "2021-06-15T09:30:00Z", keep)

    assert payload == _written("kept"), payload
    assert stored == [instant]
    (warning,) = warned
    assert str(warning.message) == (
        f"DateTimeField _Parent.occurred_at received a naive datetime ({left}) "
        "while time zone support is active."
    )


def _aware_stamp(_serializer: object, attrs: dict[str, object]) -> dict[str, object]:
    """A ``validate()`` hook setting ``stamp`` to an aware time."""
    return {**attrs, "stamp": datetime.time(9, 30, tzinfo=datetime.timezone.utc)}


def _write_stamp(hooks: Mapping[str, object]) -> tuple[JSONObject, list[object]]:
    """Create a ``_UniqueStamp`` sending ``08:00:00`` through a serializer declaring ``hooks``.

    Returns the payload and every stored ``stamp``.
    """
    serializer_class = _serializer_over(_UniqueStamp, ("label", "stamp"), hooks)
    with model_tables(_UniqueStamp):
        payload = _post(
            _schema(serializer_class, written_model=_UniqueStamp),
            'label: "stamped", stamp: "08:00:00"',
        )
        return payload, list(_UniqueStamp._default_manager.values_list("stamp", flat=True))


@_SQLITE
@pytest.mark.django_db(transaction=True)
def test_an_aware_time_validate_sets_after_the_unique_check_is_refused() -> None:
    """A value ``validate()`` sets, after every uniqueness validator ran, is still refused.

    The ``UniqueValidator`` on ``stamp`` bound the naive time sent; SQLite cannot store the
    aware time the hook sets, which is ``stamp``'s ``invalid`` error, nothing written.
    """
    payload, stored = _write_stamp({"validate": _aware_stamp})

    _assert_invalid(payload, "stamp")
    assert stored == []


@_POSTGRESQL
@pytest.mark.django_db(transaction=True)
def test_an_aware_time_validate_sets_after_the_unique_check_is_written_on_postgresql() -> None:
    """PostgreSQL stores the aware time the hook sets, as the wall clock it carries."""
    payload, stored = _write_stamp({"validate": _aware_stamp})

    assert payload == _row_written("stamped"), payload
    assert stored == [datetime.time(9, 30)]


def _keys_only(_serializer: object, data: object) -> object:
    """A ``to_internal_value`` override answering the list of the keys sent, no mapping."""
    return list(data) if is_dict(data) else data


@pytest.mark.django_db(transaction=True)
def test_a_to_internal_value_answering_no_mapping_meets_drfs_own_refusal(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """The storability hold reads no column from a non-mapping value and passes it on to DRF.

    DRF's ``save()`` refuses a ``validated_data`` that is a list with a ``TypeError``, so the
    request is the masked error and that ``TypeError`` is logged, never one the hold raises
    indexing the list by a field name. Nothing is written.
    """
    payload, stored = _write_stamp({"to_internal_value": _keys_only})

    # The correlation id is minted per request; every other key is pinned.
    correlation = json_at(payload, "errors", 0, "extensions", "correlationId")
    assert payload == {
        "data": None,
        "errors": [
            {
                "message": "An unexpected error occurred.",
                "locations": [{"line": 1, "column": 12}],
                "path": ["write"],
                "extensions": {"correlationId": correlation},
            },
        ],
    }, payload
    logged = {str(record.exc_info[1]) for record in caplog.records if record.exc_info}
    assert logged == {"'list' object is not a mapping"}
    assert stored == []


#: The field nesting the items at each level, and the error path of the checked item's ``span``.
_LEVELS = {
    "single": ("child", ["child", "span"]),
    "many": ("children", ["children", "1", "span"]),
    "deep": ("mid", ["mid", "child", "span"]),
}


def _nested_data(level: str, item: str) -> str:
    """The input nesting ``item`` at ``level``, a fitting one-day item before it in a list."""
    if level == "many":
        first = 'span: "1 00:00:00", amount: 1, rank: 1, day: "2021-06-15"'
        return f"children: [{{ {first} }}, {{ {item} }}]"
    child = f"child: {{ {item} }}"
    return child if level == "single" else f"mid: {{ {child} }}"


class _NestingSerializer(_BaseSerializer):
    """A ``_Parent`` serializer storing each item nested at ``level`` as a ``stored_in`` row.

    ``clamp`` caps each ``span`` at one day before writing it.
    """

    level: str
    stored_in: type[models.Model]
    clamp: bool

    def _write_items(self, items: object) -> None:
        nested = items if self.level == "many" else [items]
        for item in require(nested, is_list):
            sent = require(item, is_dict)
            if self.level == "deep":
                sent = require(sent["child"], is_dict)
            row = {str(name): value for name, value in sent.items()}
            if self.clamp:
                span = require_instance(row["span"], datetime.timedelta)
                row["span"] = min(span, datetime.timedelta(days=1))
            _ = self.stored_in._default_manager.create(**row)

    @override
    def create(self, validated_data: dict[str, object]) -> _Parent:
        items = validated_data.pop(_LEVELS[self.level][0])
        parent = super().create(validated_data)
        self._write_items(items)
        return parent

    @override
    def update(self, instance: _Parent, validated_data: dict[str, object]) -> _Parent:
        items = validated_data.pop(_LEVELS[self.level][0])
        parent = super().update(instance, validated_data)
        self._write_items(items)
        return parent


def _nesting_schema(
    child: type[DRFSerializer],
    stored_in: type[models.Model],
    *,
    level: str = "single",
    operation: str = "create",
    clamp: bool = False,
) -> DjangoSchema:
    """A ``_Parent`` write nesting ``child`` at ``level``, whose items it stores in ``stored_in``."""
    field, _path = _LEVELS[level]
    nested = {field: NestedSerializerConfig()}
    declared: object = child(many=True) if level == "many" else child()
    if level == "deep":
        declared = type("MidSerializer", (serializers.Serializer,), {"child": declared})()
        nested = {field: NestedSerializerConfig(nested_fields={"child": NestedSerializerConfig()})}
    nesting: type[DRFSerializer] = type(
        "ParentSerializer",
        (_NestingSerializer,),
        {
            field: declared,
            "level": level,
            "stored_in": stored_in,
            "clamp": clamp,
            "Meta": type("Meta", (), {"model": _Parent, "fields": ("label", field)}),
        },
    )
    return _schema(nesting, operation=operation, nested_fields=nested)


def _refused_at(path: list[str], message: str, code: str) -> JSONObject:
    """The payload of a write refused as one error at ``path``, its path selected."""
    return {
        "data": {
            "write": {
                "result": None,
                "errors": [
                    {
                        "field": ".".join(path),
                        "path": path,
                        "messages": [message],
                        "codes": [code],
                    },
                ],
            },
        },
    }


_UNREPRESENTABLE = "Enter a value the database can represent."

#: ``(child model, level, operation)``: the rule DRF binds the nested ``span`` under, and where.
_NESTED_WRITES = [
    *(
        pytest.param(
            row_model,
            level,
            operation,
            id=f"{rule}-{level}-{operation}",
        )
        for rule, row_model in {
            "unique": _UniqueSpan,
            "together": _TogetherSpan,
            "conditional": _ConditionalSpan,
        }.items()
        for level in _LEVELS
        for operation in ("create", "update")
    ),
    pytest.param(_SpanCondition, "single", "create", id="in-the-condition"),
    pytest.param(_SpanPerDay, "single", "create", id="for-date"),
]


def _write_nested_span(
    row_model: type[models.Model],
    level: str,
    operation: str,
    sent: str,
) -> JSONObject:
    """Nest an item of ``span`` ``sent`` at ``level`` in a ``_Parent`` create or update."""
    row_id = saved_pk(_Parent.objects.create(label="stored")) if operation == "update" else None
    child = _serializer_over(
        row_model,
        (
            "id",
            "span",
            "amount",
            "rank",
            "day",
        ),
    )
    item = f'span: "{sent}", amount: 1, rank: 1, day: "2021-06-15"'
    return _post(
        _nesting_schema(child, row_model, level=level, operation=operation),
        f'label: "sent", {_nested_data(level, item)}',
        row_id=row_id,
        include_path=True,
    )


@_SQLITE
@pytest.mark.django_db(transaction=True)
@pytest.mark.usefixtures("_tables", "_duration_text")
@pytest.mark.parametrize(("row_model", "level", "operation"), _NESTED_WRITES)
def test_a_nested_span_sqlite_cannot_bind_is_the_items_error_under_every_rule(
    row_model: type[models.Model],
    level: str,
    operation: str,
) -> None:
    """A nested duration its own validator cannot bind is the item's ``invalid`` error at its path.

    The child ``ModelSerializer``'s validator binds ``span`` in a query inside ``is_valid()``
    at the item's own level: as the checked column (``unique=True``, ``unique_together``, a
    conditional ``UniqueConstraint``, ``unique_for_date``) or in a constraint's
    ``condition``; in a single item, the second item of a list, or an item under a plain
    nested ``Serializer``. Nothing is written, on a create and on a partial update.
    """
    with model_tables(row_model):
        payload = _write_nested_span(row_model, level, operation, _HUGE)
        spans = _stored_spans(row_model)

    assert payload == _refused_at(_LEVELS[level][1], _UNREPRESENTABLE, "invalid"), payload
    assert spans == []
    assert not _Parent.objects.filter(label="sent").exists()


@pytest.mark.django_db(transaction=True)
@pytest.mark.usefixtures("_tables", "_duration_text")
@pytest.mark.parametrize(("row_model", "level", "operation"), _NESTED_WRITES)
@pytest.mark.parametrize(
    ("sent", "days"),
    [
        pytest.param("5 00:00:00", 5, id="fits"),
        pytest.param(_HUGE, 999_999_999, id="past-64-bits", marks=_POSTGRESQL),
    ],
)
def test_a_nested_span_the_backend_binds_is_written_under_every_rule(
    row_model: type[models.Model],
    level: str,
    operation: str,
    sent: str,
    days: int,
) -> None:
    """A nested duration its validator binds reaches the consumer's write, which stores it.

    One fitting 64 bits of microseconds is written on every backend; PostgreSQL binds an
    ``interval``, so every duration is written there.
    """
    first = [datetime.timedelta(days=1)] if level == "many" else []
    with model_tables(row_model):
        payload = _write_nested_span(row_model, level, operation, sent)
        spans = _stored_spans(row_model)

    assert payload == _written("sent"), payload
    assert spans == [*first, datetime.timedelta(days=days)]
    assert list(_Parent.objects.values_list("label", flat=True)) == ["sent"]


def _accept_every_item(_attrs: object) -> None:
    """A serializer-level validator of the consumer's own, binding nothing."""


@pytest.mark.django_db(transaction=True)
@pytest.mark.usefixtures("_tables", "_duration_text")
@pytest.mark.parametrize(
    ("sent", "stored"),
    [
        pytest.param("12:00:00", datetime.timedelta(hours=12), id="fits"),
        pytest.param(_HUGE, datetime.timedelta(days=1), id="past-64-bits"),
    ],
)
def test_a_nested_span_no_validator_binds_is_the_consumers_to_write(
    sent: str,
    stored: datetime.timedelta,
) -> None:
    """A nested duration only a consumer's own validator reads is the consumer's to write.

    The consumer's ``create()`` caps it at one day, so a duration past 64 bits of
    microseconds is stored capped, with no error, on every backend.
    """
    child = _serializer_over(_Other, ("span", "day"), validators=[_accept_every_item])
    payload = _post(
        _nesting_schema(child, _Other, clamp=True),
        f'label: "sent", child: {{ span: "{sent}", day: "2021-06-15" }}',
    )

    assert payload == _written("sent"), payload
    assert _stored_spans(_Other) == [stored]


@pytest.mark.django_db(transaction=True)
@pytest.mark.usefixtures("_tables", "_duration_text")
def test_a_nested_span_sent_without_its_unique_for_date_day_keeps_drfs_required_error() -> None:
    """DRF refuses the omitted ``day`` before any query, so the unbindable ``span`` is not held.

    ``unique_for_date`` needs both columns: the one error is DRF's own ``required`` on
    ``child.day``, nothing written.
    """
    child = _serializer_over(
        _SpanPerDay,
        ("span", "day"),
        {"day": serializers.DateField(required=False)},
    )
    with model_tables(_SpanPerDay):
        payload = _post(
            _nesting_schema(child, _SpanPerDay),
            f'label: "sent", child: {{ span: "{_HUGE}" }}',
            include_path=True,
        )
        spans = _stored_spans(_SpanPerDay)

    assert payload == _refused_at(["child", "day"], "This field is required.", "required"), payload
    assert spans == []
    assert not _Parent.objects.exists()


def _together_child(amount: serializers.IntegerField) -> type[DRFSerializer]:
    """An ``_Other`` item declaring ``amount``, its ``span`` unique together with it."""
    return _serializer_over(
        _Other,
        ("span", "amount"),
        {"amount": amount},
        validators=[
            UniqueTogetherValidator(queryset=_Other.objects.all(), fields=("span", "amount")),
        ],
    )


@pytest.mark.django_db(transaction=True)
@pytest.mark.usefixtures("_tables", "_duration_text")
def test_a_nested_span_sent_without_its_together_partner_keeps_drfs_required_error() -> None:
    """DRF refuses the omitted ``amount`` before any query, so the unbindable ``span`` is not held.

    The one error is DRF's own ``required`` on ``child.amount``, nothing written.
    """
    schema = _nesting_schema(_together_child(serializers.IntegerField(required=False)), _Other)
    payload = _post(schema, f'label: "sent", child: {{ span: "{_HUGE}" }}', include_path=True)

    assert payload == _refused_at(["child", "amount"], "This field is required.", "required"), (
        payload
    )
    assert not _Other.objects.exists()
    assert not _Parent.objects.exists()


def _counted_default_write(sent: str, taken: int) -> tuple[JSONObject, list[object]]:
    """Nest ``sent`` beside a read-only ``amount`` defaulting to 1, then 2, ... per evaluation.

    An ``_Other`` of five days holds ``amount`` ``taken``. Returns the payload, its error path
    selected, and the spans stored.
    """
    _ = _Other.objects.create(span=datetime.timedelta(days=5), amount=taken)
    evaluations = itertools.count(1)
    amount = serializers.IntegerField(read_only=True, default=lambda: next(evaluations))
    schema = _nesting_schema(_together_child(amount), _Other)
    # Building the schema may read the default too: the request starts the count again.
    evaluations = itertools.count(1)
    payload = _post(schema, f'label: "sent", child: {{ span: "{sent}" }}', include_path=True)
    return payload, _stored_spans(_Other)


@pytest.mark.django_db(transaction=True)
@pytest.mark.usefixtures("_tables", "_duration_text")
def test_a_together_validator_reads_the_first_value_of_a_read_only_default() -> None:
    """The validator queries the default's first value, so the row holding it is a duplicate.

    A second evaluation before the query would answer ``2``, which no row holds.
    """
    payload, spans = _counted_default_write("5 00:00:00", taken=1)

    assert payload == _refused_at(
        ["child", "__all__"],
        "The fields span, amount must make a unique set.",
        "unique",
    ), payload
    assert spans == [datetime.timedelta(days=5)]
    assert not _Parent.objects.exists()


@pytest.mark.django_db(transaction=True)
@pytest.mark.usefixtures("_tables", "_duration_text")
def test_a_together_validator_never_reads_a_read_only_default_twice() -> None:
    """A row holding the default's second value is no duplicate: the item is written.

    A second evaluation before the query would answer ``2`` and refuse the item.
    """
    payload, spans = _counted_default_write("5 00:00:00", taken=2)

    assert payload == _written("sent"), payload
    assert spans == [datetime.timedelta(days=5), datetime.timedelta(days=5)]


@_SQLITE
@pytest.mark.django_db(transaction=True)
@pytest.mark.usefixtures("_tables", "_duration_text")
def test_a_span_bound_beside_a_read_only_default_is_the_items_error() -> None:
    """The duration SQLite cannot bind beside the default is ``child.span``'s ``invalid`` error."""
    payload, spans = _counted_default_write(_HUGE, taken=1)

    assert payload == _refused_at(["child", "span"], _UNREPRESENTABLE, "invalid"), payload
    assert spans == [datetime.timedelta(days=5)]
    assert not _Parent.objects.exists()


@_POSTGRESQL
@pytest.mark.django_db(transaction=True)
@pytest.mark.usefixtures("_tables", "_duration_text")
def test_a_huge_span_beside_a_read_only_default_is_written_on_postgresql() -> None:
    """PostgreSQL binds the duration beside the default as an ``interval``: the item is written."""
    payload, spans = _counted_default_write(_HUGE, taken=1)

    assert payload == _written("sent"), payload
    assert spans == [datetime.timedelta(days=5), datetime.timedelta(days=999_999_999)]


class _UniqueOtherSpan(serializers.Serializer[object]):
    """A plain nested item whose declared ``UniqueValidator`` reads ``_Other``'s spans."""

    span = serializers.DurationField(validators=[UniqueValidator(queryset=_Other.objects.all())])


class _StoresOtherSpan(_BaseSerializer):
    """A ``_Parent`` whose serializer-only ``span`` is stored as an ``_Other``."""

    span = serializers.DurationField(
        write_only=True,
        validators=[UniqueValidator(queryset=_Other.objects.all())],
    )

    class Meta:
        model = _Parent
        fields = ("label", "span")

    @override
    def create(self, validated_data: dict[str, object]) -> _Parent:
        span = require_instance(validated_data["span"], datetime.timedelta)
        _ = _Other.objects.create(span=span)
        return super().create(validated_data)


#: ``(schema of the write, its input over a duration, the error path of the duration)``.
_DECLARED_VALIDATORS = [
    pytest.param(
        lambda: _schema(_StoresOtherSpan),
        'label: "sent", span: "{}"',
        ["span"],
        id="root",
    ),
    pytest.param(
        lambda: _nesting_schema(_UniqueOtherSpan, _Other),
        'label: "sent", child: {{ span: "{}" }}',
        ["child", "span"],
        id="nested",
    ),
]


@_SQLITE
@pytest.mark.django_db(transaction=True)
@pytest.mark.usefixtures("_tables")
@pytest.mark.parametrize(("schema", "data", "path"), _DECLARED_VALIDATORS)
def test_a_declared_unique_validator_over_another_model_holds_what_it_binds(
    schema: Callable[[], DjangoSchema],
    data: str,
    path: list[str],
) -> None:
    """A ``UniqueValidator`` over another model's rows holds a duration SQLite cannot bind.

    The ``span`` writes no column of the mutation's model: a serializer-only field at the
    root, a field of a plain nested ``Serializer``. The column is read from the validator's
    own queryset, so the duration is ``span``'s ``invalid`` error at its path, nothing written.
    """
    payload = _post(schema(), data.format(_HUGE), include_path=True)

    assert payload == _refused_at(path, _UNREPRESENTABLE, "invalid"), payload
    assert not _Other.objects.exists()
    assert not _Parent.objects.exists()


@pytest.mark.django_db(transaction=True)
@pytest.mark.usefixtures("_tables")
@pytest.mark.parametrize(("schema", "data", "_path"), _DECLARED_VALIDATORS)
@pytest.mark.parametrize(
    ("sent", "days"),
    [
        pytest.param("5 00:00:00", 5, id="fits"),
        pytest.param(_HUGE, 999_999_999, id="past-64-bits", marks=_POSTGRESQL),
    ],
)
def test_a_declared_unique_validator_over_another_model_passes_on_what_it_binds(
    schema: Callable[[], DjangoSchema],
    data: str,
    _path: list[str],
    sent: str,
    days: int,
) -> None:
    """A duration the declared validator binds reaches ``create()``, which stores it."""
    payload = _post(schema(), data.format(sent))

    assert payload == _written("sent"), payload
    assert _stored_spans(_Other) == [datetime.timedelta(days=days)]


def _unpatched_write(
    monkeypatch: pytest.MonkeyPatch,
    operation: str,
    days: int,
) -> tuple[JSONObject, list[object]]:
    """Write a ``span`` of ``days`` beside rows of one and two days, ``Field`` unsubscriptable.

    An update rewrites the one-day row. Fakeshop enables django-stubs' runtime patch, which
    gives ``Field`` a ``__class_getitem__``; an ordinary project has none. Returns the
    payload and the spans stored.
    """
    schema = _schema(
        _serializer_over(_UniqueSpan, ("label", "span")),
        operation=operation,
        written_model=_UniqueSpan,
    )
    with model_tables(_UniqueSpan):
        row = _UniqueSpan._default_manager.create(span=datetime.timedelta(days=1))
        _ = _UniqueSpan._default_manager.create(span=datetime.timedelta(days=2))
        monkeypatch.delattr(models.Field, "__class_getitem__")
        payload = _post(
            schema,
            f'label: "sent", span: "{days} 00:00:00"',
            row_id=saved_pk(row) if operation == "update" else None,
        )
        return payload, _stored_spans(_UniqueSpan)


@pytest.mark.django_db(transaction=True)
@pytest.mark.usefixtures("_duration_text")
@pytest.mark.parametrize("operation", ["create", "update"])
def test_a_duplicate_is_drfs_unique_error_without_django_stubs_runtime_patch(
    monkeypatch: pytest.MonkeyPatch,
    operation: str,
) -> None:
    """With ``Field`` unsubscriptable, as in an ordinary project, a duplicate is DRF's ``unique``."""
    payload, spans = _unpatched_write(monkeypatch, operation, 2)

    assert payload == {
        "data": {
            "write": {
                "result": None,
                "errors": [
                    {
                        "field": "span",
                        "messages": ["span row with this span already exists."],
                        "codes": ["unique"],
                    },
                ],
            },
        },
    }, payload
    assert spans == [datetime.timedelta(days=1), datetime.timedelta(days=2)]


@pytest.mark.django_db(transaction=True)
@pytest.mark.usefixtures("_duration_text")
@pytest.mark.parametrize(
    ("operation", "days", "stored"),
    [
        pytest.param("create", 3, [1, 2, 3], id="create"),
        pytest.param("update", 1, [1, 2], id="update-to-its-own"),
    ],
)
def test_an_available_value_is_written_without_django_stubs_runtime_patch(
    monkeypatch: pytest.MonkeyPatch,
    operation: str,
    days: int,
    stored: list[int],
) -> None:
    """With ``Field`` unsubscriptable, a free ``span`` or the row's own is written."""
    payload, spans = _unpatched_write(monkeypatch, operation, days)

    assert payload == _row_written("sent"), payload
    assert spans == [datetime.timedelta(days=count) for count in stored]

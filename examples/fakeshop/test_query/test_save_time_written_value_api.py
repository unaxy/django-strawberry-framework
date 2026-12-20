"""Live HTTP: a save-time failure names a column only for the value its save sent and had refused.

Every flavor that writes a model answers a refused save's ``None`` on a ``blank=True,
null=False`` input column as that column's field-keyed ``null`` error
(``django_strawberry_framework/utils/write_values.py::unstorable_columns``) only when the
column's own preparation (``Field.get_db_prep_save``) sends that ``None`` as ``NULL`` and
the exception the refused save raised
(``django_strawberry_framework/utils/write_values.py::refused_save``) is an
``IntegrityError``. The ``ModelForm``'s ``""`` on a column that stores no empty string is
named only when that exception is an empty column's own preparation refusal
(``django_strawberry_framework/utils/write_values.py::refused_as_prepared``); the row's
other empty columns are then named beside it.

The subject is the shipped ``ItemHold`` (``item`` is ``blank=True, null=False``, its
``null`` message "A hold needs an item.") and ``ScalarSpecimen`` behind a test-local
schema. Consumer field classes stand in for an ``ItemHold`` column: a ``ForeignKey``
whose ``pre_save`` supplies a stored item and writes it back onto the row, as Django's
custom-field documentation requires of a ``pre_save`` that changes the value, one whose
``get_db_prep_save`` prepares ``None`` as a stored item, a ``TextField`` whose
``get_db_prep_save`` prepares a marker text as ``NULL``, and django-extensions'
``JSONField`` preparation, which sends ``None`` on a ``null=False`` column as the JSON text
``"null"``. Consumer ``ModelForm`` ``save()`` overrides set another column a value
Django's own field refuses while preparing the row (an ``AutoField`` key's
``ValueError``, a ``DecimalField``'s or ``BooleanField``'s ``ValidationError``, a
``BigIntegerField`` value PostgreSQL refuses with a ``DataError``), or translate the
row's own refusal into a ``ValidationError``.
"""

from __future__ import annotations

import datetime
import json
import uuid
from collections.abc import Generator, Mapping
from typing import TYPE_CHECKING

import pytest
import strawberry
from apps.products import models as product_models
from apps.products.forms import ItemHoldModelForm
from apps.products.serializers import ItemHoldSerializer
from apps.products.services import seed_data
from apps.scalars.models import ScalarSpecimen
from asgiref.sync import sync_to_async
from django import forms
from django.core.exceptions import ValidationError
from django.db import IntegrityError, models
from graphql_client import (
    JSONObject,
    SchemaMount,
    graphql_payload,
    is_json_object,
    json_at,
    json_list,
    response_json,
)
from rest_framework import serializers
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
from django_strawberry_framework.testing import AsyncTestClient
from django_strawberry_framework.utils.typing import object_result

if TYPE_CHECKING:
    from django.db.backends.base.base import BaseDatabaseWrapper

pytestmark = pytest.mark.usefixtures("private_registry")

#: The request's scenario: the stored item a filler supplies (``default_item``), how a
#: consumer ``save()`` sets another column (``other``) and how it translates the row's
#: refusal (``translate``).
_SCENARIO: dict[str, object] = {}

_NULL_ITEM = [{"field": "itemId", "messages": ["A hold needs an item."], "codes": ["null"]}]
_ENVELOPE = [
    {
        "field": "__all__",
        "messages": ["A database constraint was violated."],
        "codes": ["constraint"],
    },
]


class WritingBackItemField(models.ForeignKey[object, object]):
    """A ``ForeignKey`` whose ``pre_save`` supplies a stored item and writes it back."""

    @override
    def pre_save(self, model_instance: models.Model, add: bool) -> object:
        value = vars(model_instance).get(self.attname)
        if value is None:
            value = _SCENARIO["default_item"]
            vars(model_instance)[self.attname] = value
        return value


class PreppingItemField(models.ForeignKey[object, object]):
    """A ``ForeignKey`` whose ``get_db_prep_save`` prepares ``None`` as a stored item."""

    @override
    def get_db_prep_save(self, value: object, connection: BaseDatabaseWrapper) -> object:
        return object_result(
            super().get_db_prep_save,
            _SCENARIO["default_item"] if value is None else value,
            connection,
        )


class NullingReasonField(models.TextField[object, object]):
    """A ``TextField`` whose ``get_db_prep_save`` prepares ``"store-null"`` as ``NULL``."""

    @override
    def get_db_prep_save(self, value: object, connection: BaseDatabaseWrapper) -> object:
        if value == "store-null":
            return None
        return object_result(super().get_db_prep_save, value, connection)


class ExtensionsJSONReasonField(models.TextField[object, object]):
    """django-extensions' ``JSONField`` preparation over a text column.

    ``get_db_prep_save`` is ``django_extensions/db/fields/json.py``'s
    ``JSONField.get_db_prep_save`` (django-extensions, MIT): ``None`` on a ``null=True``
    column is sent as ``NULL``, any other value that is not a string as its JSON text, so
    ``None`` on a ``null=False`` column is stored as ``"null"`` while the row's attribute
    keeps ``None``. Reproduced here because django-extensions is not a dependency.
    """

    @override
    def get_db_prep_save(self, value: object, connection: BaseDatabaseWrapper) -> object:
        if value is None and self.null:
            return None
        if not isinstance(value, str):
            value = json.dumps(value)
        return object_result(super().get_db_prep_save, value, connection)


_FILLERS: dict[str, type[models.Field[object, object]]] = {
    "pre-save-writes-back": WritingBackItemField,
    "prep": PreppingItemField,
}


@pytest.fixture
def swap_field(monkeypatch: pytest.MonkeyPatch) -> object:
    """Make an ``ItemHold`` column an instance of a consumer field class for the test."""

    def swap(name: str, field_class: type[models.Field[object, object]]) -> None:
        monkeypatch.setattr(
            product_models.ItemHold._meta.get_field(name),
            "__class__",
            field_class,
        )

    return swap


@pytest.fixture(autouse=True)
def _clear_scenario() -> Generator[None, None, None]:
    """Clear the scenario after each test."""
    try:
        yield
    finally:
        _SCENARIO.clear()


def _fill_item(swap: object, filler: str) -> None:
    assert callable(swap)
    swap("item", _FILLERS[filler])
    _SCENARIO["default_item"] = product_models.Item.objects.earliest("pk").pk


class JSONReasonHoldSerializer(ItemHoldSerializer):
    """``ItemHoldSerializer`` whose declared ``reason`` accepts ``null``, as a JSON column's does."""

    reason = serializers.CharField(allow_null=True)


class JSONReasonHoldForm(ItemHoldModelForm):
    """``ItemHoldModelForm`` reading ``reason`` through an optional ``forms.JSONField``."""

    reason = forms.JSONField(required=False)


class SubstituteRefusedHoldForm(ItemHoldModelForm):
    """``ItemHoldModelForm`` whose ``save()`` sets a ``substitute`` key ``AutoField`` refuses."""

    @override
    def save(self, commit: bool = True) -> product_models.ItemHold:
        vars(self.instance)["substitute_id"] = "not-a-key"
        return super().save(commit=commit)


class TranslatingHoldForm(ItemHoldModelForm):
    """``ItemHoldModelForm`` whose ``save()`` translates the row's refusal.

    A ``ValidationError`` raised ``from`` the refusal, or ``from None`` in its handler.
    """

    @override
    def save(self, commit: bool = True) -> product_models.ItemHold:
        try:
            return super().save(commit=commit)
        except IntegrityError as exc:
            msg = "Hold refused."
            if _SCENARIO["translate"] == "from":
                raise ValidationError(msg) from exc
            raise ValidationError(msg) from None


class OtherColumnSpecimenForm(forms.ModelForm[ScalarSpecimen]):
    """``ScalarSpecimen`` form: ``occurred_on`` optional over its ``null=False`` column.

    ``save()`` sets the column ``_SCENARIO["other"]`` names to a value Django's own field
    refuses while preparing the row, before the database sees it, or (``signed_big``) one
    PostgreSQL refuses.
    """

    occurred_on = forms.DateField(required=False)

    class Meta:
        model = ScalarSpecimen
        fields = (
            "label",
            "occurred_on",
            "occurred_at",
            "occurred_time",
            "external_id",
        )

    @override
    def save(self, commit: bool = True) -> ScalarSpecimen:
        other = _SCENARIO.get("other")
        if other == "price":
            vars(self.instance)["price"] = "not-a-decimal"
        elif other == "signed_big":
            self.instance.signed_big = 2**70
        return super().save(commit=commit)


class BlankScoreSpecimenForm(forms.ModelForm[ScalarSpecimen]):
    """``ScalarSpecimen`` form: an optional choice field cleans the float ``score`` to ``""``.

    With ``_SCENARIO["other"]`` set, ``save()`` also sets ``flag``, prepared before
    ``score``, to a value its ``BooleanField`` refuses.
    """

    score = forms.TypedChoiceField(
        choices=[(1.0, "one")],
        coerce=float,
        required=False,
        empty_value="",
    )

    class Meta:
        model = ScalarSpecimen
        fields = (
            "label",
            "score",
            "occurred_on",
            "occurred_at",
            "occurred_time",
            "external_id",
        )

    @override
    def save(self, commit: bool = True) -> ScalarSpecimen:
        if _SCENARIO.get("other") == "flag":
            vars(self.instance)["flag"] = "maybe"
        return super().save(commit=commit)


class BlankScoreNullDateSpecimenForm(BlankScoreSpecimenForm):
    """``BlankScoreSpecimenForm`` with ``occurred_on`` optional over its ``null=False`` column."""

    occurred_on = forms.DateField(required=False)


class TwoBlankSpecimenForm(forms.ModelForm[ScalarSpecimen]):
    """``ScalarSpecimen`` form: optional choice fields clean ``score`` and ``price`` to ``""``."""

    score = forms.TypedChoiceField(
        choices=[(1.0, "one")],
        coerce=float,
        required=False,
        empty_value="",
    )
    price = forms.TypedChoiceField(
        choices=[("1.00", "one")],
        required=False,
        empty_value="",
    )

    class Meta:
        model = ScalarSpecimen
        fields = (
            "label",
            "score",
            "price",
            "occurred_on",
            "occurred_at",
            "occurred_time",
            "external_id",
        )


_MOUNT = SchemaMount(
    __name__,
    "graphql-written-value/",
    async_route="graphql-written-value-async/",
)
urlpatterns = _MOUNT.urlpatterns


def _mutation(base: type, name: str, **meta: object) -> type:
    """A write-flavor mutation class ``name`` over ``base`` with ``meta``, open to every request."""
    meta_class = type("Meta", (), {"permission_classes": [], **meta})
    return type(name, (base,), {"Meta": meta_class})


def _schema() -> DjangoSchema:
    """Build the test-local schema: every flavor's ``ItemHold`` writes and the specimen forms."""

    class ItemNode(DjangoType):
        class Meta:
            model = product_models.Item
            fields = ("id", "name")

    class ItemHoldNode(DjangoType):
        class Meta:
            model = product_models.ItemHold
            fields = ("id", "reason")

    class SpecimenNode(DjangoType):
        class Meta:
            model = ScalarSpecimen
            fields = ("id", "label")

    form = DjangoModelFormMutation
    serializer = SerializerMutation
    fields = {
        "create_hold": (
            DjangoMutation,
            {"model": product_models.ItemHold, "fields": ("reason", "item")},
        ),
        "create_hold_via_form": (form, {"form_class": ItemHoldModelForm}),
        "update_hold_via_form": (form, {"form_class": ItemHoldModelForm}),
        "create_hold_via_serializer": (serializer, {"serializer_class": ItemHoldSerializer}),
        "update_hold_via_serializer": (serializer, {"serializer_class": ItemHoldSerializer}),
        "create_json_hold_via_form": (form, {"form_class": JSONReasonHoldForm}),
        "update_json_hold_via_form": (form, {"form_class": JSONReasonHoldForm}),
        "create_json_hold_via_serializer": (
            serializer,
            {"serializer_class": JSONReasonHoldSerializer},
        ),
        "update_json_hold_via_serializer": (
            serializer,
            {"serializer_class": JSONReasonHoldSerializer},
        ),
        "create_substitute_hold": (form, {"form_class": SubstituteRefusedHoldForm}),
        "update_substitute_hold": (form, {"form_class": SubstituteRefusedHoldForm}),
        "create_translated_hold": (form, {"form_class": TranslatingHoldForm}),
        "create_specimen": (form, {"form_class": OtherColumnSpecimenForm}),
        "update_specimen": (form, {"form_class": OtherColumnSpecimenForm}),
        "create_blank_score": (form, {"form_class": BlankScoreSpecimenForm}),
        "create_blank_score_null_date": (form, {"form_class": BlankScoreNullDateSpecimenForm}),
        "create_two_blank": (form, {"form_class": TwoBlankSpecimenForm}),
    }
    mutation_fields = {
        name: DjangoMutationField(
            _mutation(
                base,
                "".join(part.title() for part in name.split("_")),
                operation=name.split("_")[0],
                **meta,
            ),
        )
        for name, (base, meta) in fields.items()
    }

    @strawberry.type
    class Query:
        @strawberry.field
        def ping(self) -> int:
            return 1

    mutation = strawberry.type(type("Mutation", (), mutation_fields))
    del ItemNode, ItemHoldNode, SpecimenNode
    finalize_django_types()
    return DjangoSchema(query=Query, mutation=mutation, error_policy={"enabled": False})


_RESULT = "result { id } errors { field messages codes }"


def _document(root: str, input_type: str, *, update: bool) -> tuple[str, str]:
    """The ``root`` mutation's document over ``input_type``; an update also reads ``$id``."""
    if update:
        return root, (
            f"mutation($id: ID!, $d: {input_type}PartialInput!) "
            f"{{ {root}(id: $id, data: $d) {{ {_RESULT} }} }}"
        )
    return root, f"mutation($d: {input_type}Input!) {{ {root}(data: $d) {{ {_RESULT} }} }}"


#: (root field, document) per hold flavor and operation.
_DOCUMENTS: dict[str, tuple[str, str]] = {
    "model-create": _document("createHold", "ItemHoldItemReason", update=False),
    "modelform-create": _document("createHoldViaForm", "ItemHoldModelForm", update=False),
    "modelform-update": _document("updateHoldViaForm", "ItemHoldModelForm", update=True),
    "serializer-create": _document("createHoldViaSerializer", "ItemHoldSerializer", update=False),
    "serializer-update": _document("updateHoldViaSerializer", "ItemHoldSerializer", update=True),
}
_FLAVORS = list(_DOCUMENTS)
_CREATES = [flavor for flavor in _FLAVORS if flavor.endswith("-create")]
#: The flavors a filled ``item`` saves through: the serializer update refuses a saved
#: relation other than the validated one, the consumer field's fill included.
_FILLED_FLAVORS = [flavor for flavor in _FLAVORS if flavor != "serializer-update"]

#: (root field, document) per JSON-``reason`` flavor and operation.
_JSON_DOCUMENTS: dict[str, tuple[str, str]] = {
    "modelform-create": _document("createJsonHoldViaForm", "JSONReasonHoldForm", update=False),
    "modelform-update": _document("updateJsonHoldViaForm", "JSONReasonHoldForm", update=True),
    "serializer-create": _document(
        "createJsonHoldViaSerializer",
        "JSONReasonHoldSerializer",
        update=False,
    ),
    "serializer-update": _document(
        "updateJsonHoldViaSerializer",
        "JSONReasonHoldSerializer",
        update=True,
    ),
}


def _hold_variables(
    flavor: str,
    *,
    item: object = None,
    reason: str | None = "reserved",
) -> JSONObject:
    """The request's variables: ``itemId`` is ``item``.

    ``None`` omits it on a create and sends ``null`` on an update.
    """
    data: JSONObject = {"reason": reason}
    if item is not None or flavor.endswith("-update"):
        data["itemId"] = item
    if flavor.endswith("-update"):
        held = product_models.ItemHold.objects.create(
            reason="held",
            item=product_models.Item.objects.earliest("pk"),
        )
        return {"id": str(held.pk), "d": data}
    return {"d": data}


def _answer(payload: JSONObject, root: str) -> object:
    """The payload's root, or ``{"top_level": [messages]}``."""
    if payload.get("errors"):
        return {"top_level": [json_at(error, "message") for error in json_list(payload, "errors")]}
    return json_at(payload, "data", root)


def _post(document: tuple[str, str], variables: Mapping[str, object]) -> object:
    """POST ``document`` over the sync view; ``_answer`` of its payload."""
    root, text = document
    with _MOUNT.serving(_schema()):
        payload = graphql_payload(text, variables=variables, url="/graphql-written-value/")
    return _answer(payload, root)


async def _post_over(
    view: str,
    document: tuple[str, str],
    variables: Mapping[str, object],
) -> object:
    """POST ``document`` over the ``sync`` or ``async`` view; ``_answer`` of its payload."""
    if view == "sync":
        return await sync_to_async(_post)(document, variables)
    root, text = document
    with _MOUNT.serving(await sync_to_async(_schema)()):
        result = await AsyncTestClient().query(
            text,
            variables=variables,
            assert_no_errors=False,
            url="/graphql-written-value-async/",
        )
    return _answer(response_json(result.response), root)


def _holds() -> list[tuple[object, ...]]:
    return sorted(product_models.ItemHold.objects.values_list("pk", "reason", "item_id"))


@pytest.mark.django_db
@pytest.mark.parametrize("filler", list(_FILLERS))
@pytest.mark.parametrize("flavor", _FILLED_FLAVORS)
def test_a_column_its_pre_save_or_preparation_fills_is_written(
    flavor: str,
    filler: str,
    swap_field: object,
) -> None:
    """Control: with nothing else failing, the row the consumer field fills is written."""
    seed_data(1)
    _fill_item(swap_field, filler)
    answer = _post(_DOCUMENTS[flavor], _hold_variables(flavor))
    assert answer == {"result": {"id": json_at(answer, "result", "id")}, "errors": []}
    filled = product_models.Item.objects.earliest("pk").pk
    assert product_models.ItemHold.objects.filter(reason="reserved", item_id=filled).count() == 1


@pytest.mark.django_db
@pytest.mark.parametrize("filler", list(_FILLERS))
@pytest.mark.parametrize("flavor", _CREATES)
def test_another_columns_refusal_never_names_the_filled_column(
    flavor: str,
    filler: str,
    swap_field: object,
) -> None:
    """The ``INSERT`` is refused for ``reason``'s ``NULL``: ``item`` was sent filled.

    ``reason`` holds the client's text in memory, so it is not named either: the
    envelope, and nothing is written.
    """
    seed_data(1)
    _fill_item(swap_field, filler)
    assert callable(swap_field)
    swap_field("reason", NullingReasonField)
    before = _holds()
    answer = _post(_DOCUMENTS[flavor], _hold_variables(flavor, reason="store-null"))
    assert answer == {"result": None, "errors": _ENVELOPE}
    assert _holds() == before


@pytest.mark.django_db
@pytest.mark.parametrize("flavor", _CREATES)
def test_a_column_the_save_writes_null_is_named_whatever_else_the_database_refuses(
    flavor: str,
    swap_field: object,
) -> None:
    """Opposite: a plain ``item`` holding ``None`` is sent as ``NULL``, so it is named.

    ``reason`` is prepared as ``NULL`` too; ``item``'s own ``NULL`` is refused whatever
    column the database reports first, so naming it is never wrong.
    """
    seed_data(1)
    assert callable(swap_field)
    swap_field("reason", NullingReasonField)
    answer = _post(_DOCUMENTS[flavor], _hold_variables(flavor, reason="store-null"))
    assert answer == {"result": None, "errors": _NULL_ITEM}


def _json_null_variables(flavor: str, swap_field: object, item: int | None) -> JSONObject:
    """``flavor``'s hold variables, ``reason`` ``null`` over django-extensions' ``JSONField``."""
    assert callable(swap_field)
    swap_field("reason", ExtensionsJSONReasonField)
    return _hold_variables(flavor, item=item, reason=None)


@pytest.mark.django_db
@pytest.mark.parametrize("flavor", list(_JSON_DOCUMENTS))
def test_a_json_column_sending_null_text_is_never_named(flavor: str, swap_field: object) -> None:
    """An explicit ``null`` on django-extensions' ``null=False`` ``JSONField`` is stored as ``"null"``.

    Its preparation sends the JSON text, so the column is never named: an ``item`` the
    database refuses is named alone, and nothing is written. With an item the row is
    written (``test_a_json_column_sending_null_text_writes_the_row_with_that_text``).
    """
    seed_data(1)
    variables = _json_null_variables(flavor, swap_field, None)
    before = _holds()
    answer = _post(_JSON_DOCUMENTS[flavor], variables)
    assert answer == {"result": None, "errors": _NULL_ITEM}
    assert _holds() == before


@pytest.mark.django_db
@pytest.mark.parametrize("flavor", list(_JSON_DOCUMENTS))
def test_a_json_column_sending_null_text_writes_the_row_with_that_text(
    flavor: str,
    swap_field: object,
) -> None:
    """With an item, the explicit ``null`` on that ``JSONField`` is written as ``"null"``."""
    seed_data(1)
    pk = product_models.Item.objects.earliest("pk").pk
    answer = _post(_JSON_DOCUMENTS[flavor], _json_null_variables(flavor, swap_field, pk))
    assert answer == {"result": {"id": json_at(answer, "result", "id")}, "errors": []}
    written = product_models.ItemHold.objects.filter(pk=json_at(answer, "result", "id"))
    assert list(written.values_list("reason", "item_id")) == [("null", pk)]


def _specimen_variables(case: str, operation: str) -> JSONObject:
    """The specimen form's variables: ``occurredOn`` ``null`` (``score`` ``null`` for ``blank``)."""
    data: JSONObject = {
        "label": "written-value",
        "occurredOn": None,
        "occurredAt": "2024-01-01T00:00:00+00:00",
        "occurredTime": "10:00:00",
        "externalId": "6f9619ff-8b86-d011-b42d-00cf4fc964ff",
    }
    if case.startswith("blank"):
        data.update(score=None, occurredOn="2024-01-01")
    if operation == "create":
        return {"d": data}
    row = ScalarSpecimen.objects.create(
        label="written-value-row",
        occurred_on=datetime.date(2024, 1, 1),
        occurred_at=datetime.datetime(2024, 1, 1, tzinfo=datetime.timezone.utc),
        occurred_time=datetime.time(10),
        external_id=uuid.uuid4(),
    )
    return {"id": str(row.pk), "d": {"occurredOn": None}}


def _specimens() -> list[tuple[object, ...]]:
    return sorted(ScalarSpecimen.objects.values_list("pk", "label", "occurred_on"))


_AUTO_KEY_REFUSED = {"top_level": ["Field 'id' expected a number but got 'not-a-key'."]}
_DECIMAL_REFUSED = [
    {
        "field": "__all__",
        "messages": ["\u201cnot-a-decimal\u201d value must be a decimal number."],
        "codes": ["invalid"],
    },
]
_BOOLEAN_REFUSED = [
    {
        "field": "__all__",
        "messages": ["\u201cmaybe\u201d value must be either True or False."],
        "codes": ["invalid"],
    },
]
_NULL_SCORE = [{"field": "score", "messages": ["This field cannot be null."], "codes": ["null"]}]


def _refused(errors: object) -> dict[str, object]:
    """The answer of a write refused in band with ``errors``, the result ``null``."""
    return {"result": None, "errors": errors}


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("view", ["sync", "async"])
@pytest.mark.parametrize(
    ("case", "expected"),
    [
        pytest.param("auto-key-create", _AUTO_KEY_REFUSED, id="auto-key-create"),
        pytest.param("auto-key-update", _AUTO_KEY_REFUSED, id="auto-key-update"),
        pytest.param("decimal-create", _refused(_DECIMAL_REFUSED), id="decimal-create"),
        pytest.param("decimal-update", _refused(_DECIMAL_REFUSED), id="decimal-update"),
        pytest.param("blank-boolean", _refused(_BOOLEAN_REFUSED), id="blank-boolean"),
        pytest.param("blank-own", _refused(_NULL_SCORE), id="blank-own"),
    ],
)
async def test_another_columns_own_refusal_never_names_an_empty_column(
    case: str,
    expected: object,
    view: str,
) -> None:
    """Another column's own preparation refuses the ``ModelForm``'s row before it is sent.

    The consumer's ``save()`` sets ``substitute``'s key, ``price`` or ``flag`` to a value
    Django's ``AutoField`` refuses with a ``ValueError`` or its ``DecimalField`` /
    ``BooleanField`` with a ``ValidationError``, while ``item`` / ``occurredOn`` holds
    ``None`` or ``score`` holds ``""``: the database never refused those, so the
    ``ValueError`` propagates as raised and the ``ValidationError`` maps as raised.
    ``blank-own`` is the control: ``score``'s own ``""`` refusal names it. Nothing is
    written.
    """
    await sync_to_async(seed_data)(1)
    operation = case.rsplit("-", 1)[1] if case.startswith(("auto", "decimal")) else "create"
    if case.startswith("auto-key"):
        document = _document(
            f"{operation}SubstituteHold",
            "SubstituteRefusedHoldForm",
            update=operation == "update",
        )
        variables = await sync_to_async(_hold_variables)(f"modelform-{operation}")
    elif case.startswith("decimal"):
        _SCENARIO["other"] = "price"
        document = _document(
            f"{operation}Specimen",
            "OtherColumnSpecimenForm",
            update=operation == "update",
        )
        variables = await sync_to_async(_specimen_variables)(case, operation)
    else:
        _SCENARIO["other"] = "flag" if case == "blank-boolean" else None
        document = _document("createBlankScore", "BlankScoreSpecimenForm", update=False)
        variables = await sync_to_async(_specimen_variables)(case, operation)
    holds, specimens = await sync_to_async(_holds)(), await sync_to_async(_specimens)()
    answer = await _post_over(view, document, variables)
    assert answer == expected
    assert await sync_to_async(_holds)() == holds
    assert await sync_to_async(_specimens)() == specimens


@pytest.mark.pg
@pytest.mark.django_db
@pytest.mark.parametrize("operation", ["create", "update"])
def test_another_columns_data_error_never_names_a_null_column(operation: str) -> None:
    """PostgreSQL refuses ``signed_big`` with a ``DataError`` while ``occurredOn`` holds ``None``.

    The database refused the out-of-range value, never ``occurredOn``'s ``NULL``: the
    ``DataError`` propagates as raised, and nothing is written.
    """
    _SCENARIO["other"] = "signed_big"
    document = _document(
        f"{operation}Specimen",
        "OtherColumnSpecimenForm",
        update=operation == "update",
    )
    variables = _specimen_variables("data-error", operation)
    before = _specimens()
    answer = _post(document, variables)
    assert is_json_object(answer)
    assert list(answer) == ["top_level"]
    assert _specimens() == before


@pytest.mark.django_db
@pytest.mark.parametrize("translate", ["from", "from-none"])
def test_a_validation_error_raised_over_the_rows_refusal_answers_its_null(translate: str) -> None:
    """A ``ValidationError`` the consumer's ``save()`` raises over the row's refusal is that refusal.

    ``from`` the ``IntegrityError``, or ``from None`` in its handler: the save's own
    exception is the ``NOT NULL`` refusal of ``item``'s ``None``, so ``item`` is named.
    Nothing is written.
    """
    seed_data(1)
    _SCENARIO["translate"] = translate
    before = _holds()
    document = _document("createTranslatedHold", "TranslatingHoldForm", update=False)
    answer = _post(document, _hold_variables("modelform-create"))
    assert answer == {"result": None, "errors": _NULL_ITEM}
    assert _holds() == before


_NULL_PRICE = [{"field": "price", "messages": ["This field cannot be null."], "codes": ["null"]}]
_NULL_OCCURRED_ON = [
    {"field": "occurredOn", "messages": ["This field cannot be null."], "codes": ["null"]},
]


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("view", ["sync", "async"])
@pytest.mark.parametrize(
    (
        "root",
        "form",
        "emptied",
        "expected",
    ),
    [
        pytest.param(
            "createBlankScoreNullDate",
            "BlankScoreNullDateSpecimenForm",
            "occurredOn",
            _NULL_SCORE + _NULL_OCCURRED_ON,
            id="blank-plus-null",
        ),
        pytest.param(
            "createTwoBlank",
            "TwoBlankSpecimenForm",
            "price",
            _NULL_SCORE + _NULL_PRICE,
            id="two-blank",
        ),
    ],
)
async def test_every_empty_column_is_named_when_one_of_them_refused_the_save(
    root: str,
    form: str,
    emptied: str,
    expected: list[dict[str, object]],
    view: str,
) -> None:
    """The ``ModelForm`` row holds two empty columns; the save stopped at the first.

    ``score``'s ``""`` is refused by its own preparation before ``occurredOn``'s ``None``
    or ``price``'s ``""`` is prepared: that refusal is the save's own, so every empty
    column the row holds is named, in column order, and nothing is written.
    """
    document = _document(root, form, update=False)
    variables = await sync_to_async(_specimen_variables)("blank", "create")
    data = variables["d"]
    assert is_json_object(data)
    data[emptied] = None
    specimens = await sync_to_async(_specimens)()
    answer = await _post_over(view, document, variables)
    assert answer == {"result": None, "errors": expected}
    assert await sync_to_async(_specimens)() == specimens

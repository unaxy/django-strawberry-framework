"""Consumer filters over a JSON column publish and compare the kind their own form cleans.

Rung 3: the subject is consumer filter classes no fakeshop app would ship (an integer-cleaning
``Filter`` and its CSV ``in``, ``method=`` filters, two cleaning a JSON document, a form field
validating a date and cleaning its ISO text, a ``TypedMultipleChoiceFilter`` coercing to a
``tuple``), declared over ``ScalarSpecimen.payload`` and its key paths. The ``forms.JSONField``
filters (two ``method=`` ones, a declared one over ``payload``, its CSV ``in`` and a ``String``
one over ``label``) receive each JSON value, and each CSV member, as sent, a JSON string as that
string. The shipped filter
classes over the same column are declared on fakeshop's ``ScalarSpecimenFilter`` and live in
``test_scalars_filter_api.py``. All requests go over HTTP.
"""

from collections.abc import Mapping
from copy import deepcopy

import pytest
import strawberry
from apps.scalars import models
from django import forms
from django.db.models import QuerySet
from django.utils import timezone
from django_filters import BaseInFilter, Filter, NumberFilter, TypedMultipleChoiceFilter
from graphql_client import JSONObject, SchemaMount, graphql_payload, json_list, json_str
from strawberry import relay
from strawberry.types import Info
from typing_extensions import override

from django_strawberry_framework import (
    DjangoConnection,
    DjangoConnectionField,
    DjangoSchema,
    DjangoType,
    finalize_django_types,
    strawberry_config,
)
from django_strawberry_framework.filters import FilterSet
from django_strawberry_framework.testing.relay import global_id_for
from django_strawberry_framework.utils._narrowing import dict_of, is_list, read_attr
from tests._idioms import leaf_type_name, published_where, rows_filter_input, saved_pk

pytestmark = pytest.mark.usefixtures("private_registry")


class IntFilter(Filter):
    """A consumer filter whose form cleans an integer, as no shipped filter does."""

    field_class = forms.IntegerField


class IntsInFilter(BaseInFilter, IntFilter):
    """A consumer CSV filter whose form cleans each member as an integer."""


class JSONFormFilter(Filter):
    """A consumer filter whose form cleans a JSON document."""

    field_class = forms.JSONField


class JSONsInFilter(BaseInFilter, JSONFormFilter):
    """A consumer CSV filter whose form cleans each member as a JSON document."""


class BoundJSONFormFilter(JSONFormFilter):
    """A consumer JSON field built only after django-filter supplies its model."""

    @property
    @override
    def field(self) -> forms.Field:
        _ = read_attr(self, "model")
        return super().field


class BoundJSONsInFilter(BaseInFilter, BoundJSONFormFilter):
    """A bound-only consumer CSV field cleaning each member as JSON."""


class IsoDateField(forms.DateField):
    """A consumer form field validating a date and cleaning it to its ISO text."""

    @override
    def clean(self, value: str | None) -> str | None:
        day = self.to_python(value)
        self.validate(day)
        self.run_validators(day)
        return None if day is None else day.isoformat()


class IsoDateFilter(Filter):
    """A consumer filter comparing a date as the ISO text its form cleans."""

    field_class = IsoDateField


class IsoDatesInFilter(BaseInFilter, IsoDateFilter):
    """A consumer CSV filter cleaning each member as the ISO text of a date."""


_MOUNT = SchemaMount(__name__, "graphql-json-filter-typing/")
urlpatterns = _MOUNT.urlpatterns


def _holder(
    form_class: type[forms.Form] = forms.Form,
    *,
    plain_form: bool = False,
) -> tuple[DjangoSchema, type[DjangoType]]:
    """Declare the JSON filters a consumer would, served by a connection over ``ScalarSpecimen``."""

    class JSONPayloadFilter(FilterSet):
        int_n = IntFilter(field_name="payload__n")
        ints_n = IntsInFilter(field_name="payload__n", lookup_expr="in")
        own_number = NumberFilter(field_name="payload", method="own_filter")
        own_json = JSONFormFilter(method="own_json_filter")
        own_json_label = JSONFormFilter(method="own_json_label_filter")
        own_payload = JSONFormFilter(field_name="payload")
        own_payloads = JSONsInFilter(field_name="payload", lookup_expr="in")
        own_label = JSONFormFilter(field_name="label")
        bound_payload = BoundJSONFormFilter(field_name="payload")
        bound_payloads = BoundJSONsInFilter(field_name="payload", lookup_expr="in")
        bound_label = BoundJSONFormFilter(field_name="label")
        iso_day = IsoDateFilter(field_name="payload__day")
        iso_days = IsoDatesInFilter(field_name="payload__day", lookup_expr="in")
        letters = TypedMultipleChoiceFilter(
            field_name="payload__letters",
            coerce=tuple,
            choices=[("abc", "letters")],
        )

        class Meta:
            model = models.ScalarSpecimen
            fields = []
            form = form_class

        @property
        @override
        def form(self) -> forms.Form:
            if not plain_form:
                return super().form
            if not hasattr(self, "_plain_form"):
                self._plain_form = self.get_form_class()(self.data, prefix=self.form_prefix)
            return self._plain_form

        def own_filter(
            self,
            queryset: QuerySet[models.ScalarSpecimen],
            _name: str,
            _value: object,
        ) -> QuerySet[models.ScalarSpecimen]:
            return queryset

        def own_json_filter(
            self,
            queryset: QuerySet[models.ScalarSpecimen],
            _name: str,
            value: object,
        ) -> QuerySet[models.ScalarSpecimen]:
            return queryset.filter(payload__n=value)

        def own_json_label_filter(
            self,
            queryset: QuerySet[models.ScalarSpecimen],
            _name: str,
            value: object,
        ) -> QuerySet[models.ScalarSpecimen]:
            return queryset.filter(label=value) if isinstance(value, str) else queryset.none()

    class JSONPayloadSpecimen(DjangoType):
        class Meta:
            model = models.ScalarSpecimen
            fields = ("label",)
            interfaces = (relay.Node,)
            filterset_class = JSONPayloadFilter

    finalize_django_types()

    @strawberry.type
    class Query:
        def _rows(self, _info: Info) -> QuerySet[models.ScalarSpecimen]:
            return models.ScalarSpecimen.objects.order_by("pk")

        rows: DjangoConnection[JSONPayloadSpecimen] = DjangoConnectionField(
            JSONPayloadSpecimen,
            resolver=_rows,
        )

    return DjangoSchema(query=Query, config=strawberry_config()), JSONPayloadSpecimen


def _post(schema: DjangoSchema, where: JSONObject) -> JSONObject:
    document = (
        f"query($where: {rows_filter_input(schema).name}!) {{ rows(filter: $where) "
        "{ edges { node { id label } } } }"
    )
    with _MOUNT.serving(schema):
        return graphql_payload(
            document,
            variables={"where": where},
            url="/graphql-json-filter-typing/",
        )


def _seed() -> dict[str, models.ScalarSpecimen]:
    """A number key, the same key as text, another number, an object and a string; a day, letters."""
    moment = timezone.now()
    return {
        label: models.ScalarSpecimen.objects.create(
            label=label,
            flag=False,
            payload=payload,
            occurred_on=moment.date(),
            occurred_at=moment,
            occurred_time=moment.time(),
            external_id=f"00000000-0000-0000-0000-00000000000{index}",
        )
        for index, (label, payload) in enumerate(
            (
                ("number", {"n": 5, "day": "2026-11-01", "letters": ["a", "b", "c"]}),
                ("text", {"n": "5", "day": "2026-11-02", "letters": ["x"]}),
                ("other", {"n": 6}),
                ("object", {"n": {"k": 1}}),
                ("word", "hi"),
            ),
            start=1,
        )
    }


def _expected(
    row_type: type[DjangoType],
    rows: dict[str, models.ScalarSpecimen],
    labels: tuple[str, ...],
) -> JSONObject:
    edges = [
        {"node": {"id": global_id_for(row_type, saved_pk(rows[label])), "label": label}}
        for label in labels
    ]
    return {"data": {"rows": {"edges": edges}}}


def _scalar(name: str) -> JSONObject:
    return {"kind": "SCALAR", "name": name, "ofType": None}


def _list_of(name: str) -> JSONObject:
    member = {"kind": "SCALAR", "name": name}
    return {"kind": "LIST", "name": None, "ofType": {"kind": "NON_NULL", "ofType": member}}


@pytest.mark.django_db
@pytest.mark.parametrize(
    ("key", "lookup", "published"),
    [
        pytest.param("intN", "exact", _scalar("Int"), id="consumer-integer-on-a-key"),
        pytest.param("intsN", "in", _list_of("Int"), id="consumer-integer-csv-member"),
        pytest.param("ownNumber", "exact", _scalar("Decimal"), id="decimal-method"),
        pytest.param("ownJson", "exact", _scalar("JSON"), id="json-document-method"),
        pytest.param("isoDay", "exact", _scalar("Date"), id="date-validated-iso-text"),
        pytest.param("isoDays", "in", _list_of("Date"), id="date-validated-iso-text-csv-member"),
        pytest.param("letters", "exact", _list_of("String"), id="tuple-coerced-choice"),
    ],
)
def test_a_consumer_json_filter_publishes_the_scalar_its_own_form_cleans(
    key: str,
    lookup: str,
    published: JSONObject,
) -> None:
    """The JSON column converts nothing, so a consumer form's kind is the published one.

    A consumer ``IntegerField`` form publishes ``Int`` (each CSV member too), and a ``method=``
    filter publishes its form's scalar (a ``NumberFilter``'s ``Decimal``, a ``forms.JSONField``'s
    ``JSON``): the method owns what its value means. A ``DateField`` subclass publishes ``Date``
    (each CSV member too: django-filter's CSV field cleans each through it) and a
    ``TypedMultipleChoiceFilter`` its choices' ``String``; neither is refused, since one cleans
    ISO text and the other a ``tuple``, both kinds ``json.dumps`` encodes.
    """
    schema, _row_type = _holder()

    payload = _MOUNT.payload(
        schema,
        "query($name: String!) { __type(name: $name) { inputFields { name type { inputFields { "
        "name type { kind name ofType { kind ofType { kind name } } } } } } } }",
        {"name": rows_filter_input(schema).name},
    )

    fields = json_list(payload, "data", "__type", "inputFields")
    assert [field for field in fields if json_str(field, "name") == key] == [
        {"name": key, "type": {"inputFields": [{"name": lookup, "type": published}]}},
    ], payload


@pytest.mark.django_db
@pytest.mark.parametrize(
    ("python_path", "value", "labels"),
    [
        pytest.param(("int_n", "exact"), 5, ("number",), id="integer-matches-the-number"),
        pytest.param(("ints_n", "in_"), [5, 6], ("number", "other"), id="integer-csv"),
        pytest.param(("own_json", "exact"), {"k": 1}, ("object",), id="json-document-method"),
        pytest.param(("iso_day", "exact"), "2026-11-01", ("number",), id="iso-text-of-a-date"),
        pytest.param(
            ("iso_days", "in_"),
            ["2026-11-01", "2026-11-02"],
            ("number", "text"),
            id="iso-text-of-each-date",
        ),
        pytest.param(("letters", "exact"), ["abc"], ("number",), id="tuple-as-a-json-array"),
    ],
)
def test_a_consumer_json_filter_compares_the_kind_its_form_cleans(
    python_path: tuple[str, str],
    value: object,
    labels: tuple[str, ...],
) -> None:
    """Each value reaches the column as the kind its form cleans.

    The cleaned integer ``5`` matches the JSON number, never the text ``"5"``: those two rows
    are deliberate controls, matching the same rows before the rule, which a ``JSON`` leaf
    accepting ``5`` reached as well; the rule's proof is the published ``Int``. The object binds
    under the method filter's one form-data key, each date reaches the key as its ISO text, and
    the coerced ``("a", "b", "c")`` is compared as the JSON array ``["a", "b", "c"]``.
    """
    rows = _seed()
    schema, row_type = _holder()
    payload = _post(schema, published_where(schema, python_path, value))

    assert payload == _expected(row_type, rows, labels), payload


@pytest.mark.django_db
@pytest.mark.parametrize(
    ("sent", "labels"),
    [
        pytest.param("text", ("text",), id="string"),
        pytest.param('"text"', (), id="string-of-json-text"),
        pytest.param("null", (), id="string-null"),
        pytest.param(
            "",
            (
                "number",
                "text",
                "other",
                "object",
                "word",
            ),
            id="empty-string",
        ),
        pytest.param({"k": 1}, (), id="object"),
    ],
)
def test_a_json_method_filter_receives_a_json_string_as_that_string(
    sent: object,
    labels: tuple[str, ...],
) -> None:
    """A JSON string sent to a ``method=`` filter whose form is a ``forms.JSONField`` is a string.

    The field's ``to_python`` parses a string as JSON text, so the value is bound as the field's
    presentation of it, its JSON text, and the method (matching the label it is handed as a
    string, no row for any other kind) receives the value sent, a Django ``JSONString`` the
    sealed queryset binds as its text: ``"text"`` matches its row
    rather than being refused, and the strings ``'"text"'`` and ``"null"`` match no row rather
    than the label their text spells or no filter at all. ``""`` is the empty value
    django-filter's method filter skips, so every row matches; an object stays an object.
    """
    rows = _seed()
    schema, row_type = _holder()
    payload = _post(schema, published_where(schema, ("own_json_label", "exact"), sent))

    assert payload == _expected(row_type, rows, labels), payload


@pytest.mark.django_db
@pytest.mark.parametrize(
    ("python_path", "sent", "labels"),
    [
        pytest.param(("own_payload", "exact"), "hi", ("word",), id="declared-string"),
        pytest.param(("own_payload", "exact"), '"hi"', (), id="declared-string-of-json-text"),
        pytest.param(("own_payload", "exact"), {"n": 6}, ("other",), id="declared-object"),
        pytest.param(
            ("own_payloads", "in_"),
            ["hi", {"n": 6}],
            ("other", "word"),
            id="csv-members",
        ),
        pytest.param(("own_payloads", "in_"), ['"hi"'], (), id="csv-string-of-json-text"),
        pytest.param(("own_label", "exact"), '"text"', ("text",), id="string-typed-text"),
    ],
)
def test_a_declared_json_filter_compares_each_json_value_as_sent(
    python_path: tuple[str, str],
    sent: object,
    labels: tuple[str, ...],
) -> None:
    """A declared ``forms.JSONField`` filter compares the JSON value sent, each CSV member too.

    Over the JSON ``payload`` the leaf publishes ``JSON`` (its ``in``, ``[JSON!]``), so each value,
    and each member, is bound as the field's presentation of it: the string ``"hi"`` matches the
    row holding that JSON string, the string ``'"hi"'`` matches none, never the string its text
    spells, and an object matches the row holding it. Over the text column ``label`` the leaf
    publishes ``String``, so the client sends the text a form posts: ``'"text"'`` is the JSON
    text of ``"text"``, which the field parses and the column compares.
    """
    rows = _seed()
    schema, row_type = _holder()
    payload = _post(schema, published_where(schema, python_path, sent))

    assert payload == _expected(row_type, rows, labels), payload


@pytest.mark.django_db
@pytest.mark.parametrize(
    ("python_path", "sent", "labels"),
    [
        pytest.param(("bound_payload", "exact"), "hi", ("word",), id="string"),
        pytest.param(("bound_payload", "exact"), {"n": 6}, ("other",), id="object"),
        pytest.param(
            ("bound_payloads", "in_"),
            ["hi", {"n": 6}],
            ("other", "word"),
            id="csv-members",
        ),
        pytest.param(("bound_label", "exact"), '"text"', ("text",), id="text-publication"),
    ],
)
@pytest.mark.parametrize("plain_form", [False, True], ids=["native-form", "plain-form"])
def test_a_bound_only_json_filter_compares_each_published_value_as_sent(
    python_path: tuple[str, str],
    sent: object,
    labels: tuple[str, ...],
    *,
    plain_form: bool,
) -> None:
    """The actual bound field presents semantic JSON; a String leaf still reads posted text."""
    rows = _seed()
    schema, row_type = _holder(plain_form=plain_form)
    assert leaf_type_name(schema, python_path) == (
        "String" if python_path[0] == "bound_label" else "JSON"
    )
    payload = _post(schema, published_where(schema, python_path, sent))

    assert payload == _expected(row_type, rows, labels), payload


@pytest.mark.django_db
@pytest.mark.parametrize(
    "style",
    [
        "copy",
        "edit",
        "physical",
        "disabled",
        "remove",
        "replace",
    ],
)
@pytest.mark.parametrize("plain_form", [False, True], ids=["native-form", "plain-form"])
def test_bound_only_json_presentation_uses_the_current_actual_form(
    style: str,
    *,
    plain_form: bool,
) -> None:
    """Constructor edits, physical prefix data and disabled fields keep their native owners."""
    rows = _seed()
    cleaned: list[object] = []

    class PayloadForm(forms.Form):
        prefix = "search"

        def __init__(
            self,
            data: Mapping[str, object] | None = None,
            *,
            prefix: str | None = None,
        ) -> None:
            super().__init__(data=data, prefix=prefix)
            current = self.data
            assert isinstance(current, Mapping)
            self.data = dict(current)
            if style == "edit":
                self.data["bound_payload"] = '{"n": 6}'
            elif style == "physical":
                self.data["search-bound_payload"] = '"hi"'
            elif style == "disabled":
                self.fields["bound_payload"].disabled = True
                self.fields["bound_payload"].initial = "hi"
            elif style == "remove":
                self.data.pop("bound_payload")
            elif style == "replace":
                self.fields["bound_payload"] = forms.JSONField(required=False)

        def clean_bound_payload(self) -> object:
            value = dict_of(self.cleaned_data)["bound_payload"]
            cleaned.append(value)
            return value

    schema, row_type = _holder(PayloadForm, plain_form=plain_form)
    sent = {"n": 6} if style in {"physical", "disabled"} else "hi"
    payload = _post(schema, published_where(schema, ("bound_payload", "exact"), sent))
    expected = ("other",) if style == "edit" else tuple(rows) if style == "remove" else ("word",)
    assert payload == _expected(row_type, rows, expected), payload
    assert cleaned == ([None] if style == "remove" else [{"n": 6}] if style == "edit" else ["hi"])


@pytest.mark.django_db
@pytest.mark.parametrize("plain_form", [False, True], ids=["native-form", "plain-form"])
@pytest.mark.parametrize(
    ("edit", "labels"),
    [(False, ("other", "word")), (True, ("other",))],
    ids=["deep-copy", "in-place-edit"],
)
def test_bound_only_json_members_keep_the_form_constructors_edits(
    *,
    plain_form: bool,
    edit: bool,
    labels: tuple[str, ...],
) -> None:
    rows = _seed()

    class PayloadForm(forms.Form):
        def __init__(
            self,
            data: Mapping[str, object] | None = None,
            *,
            prefix: str | None = None,
        ) -> None:
            super().__init__(data=data, prefix=prefix)
            current = self.data
            if edit:
                members = dict_of(current)["bound_payloads"]
                assert is_list(members)
                members[:] = ['{"n": 6}']
            else:
                self.data = deepcopy(dict(current))

    schema, row_type = _holder(PayloadForm, plain_form=plain_form)
    where = published_where(schema, ("bound_payloads", "in_"), ["hi", {"n": 6}])
    payload = _post(schema, where)
    assert payload == _expected(row_type, rows, labels), payload

"""Ordinary JSON consumers retain each list normalizer arm's refusals and admitted forms.

The holder reuses the existing native public FilterSet apply root. No generated input
factory is bound to these declarations, so JSON can carry invalid containers while the
actual django-filter classes still clean and execute their admitted list forms.
"""

from collections.abc import Callable

import django_filters
import pytest
from apps.library import models
from apps.products import models as product_models
from apps.products.services import seed_data
from django.db import models as django_models
from django_filters import (
    AllValuesMultipleFilter,
    BaseInFilter,
    BaseRangeFilter,
    CharFilter,
    NumberFilter,
)
from django_filters.filters import Filter
from graphql_client import JSONObject, json_list, json_object
from strawberry import relay
from test_filter_apply_arguments_api import _post, _refused, _schema

from django_strawberry_framework import DjangoType
from django_strawberry_framework.filters import FilterSet, GlobalIDMultipleChoiceFilter
from django_strawberry_framework.testing.relay import global_id_for
from tests._idioms import saved_pk

pytestmark = pytest.mark.usefixtures("private_registry")


class CharInFilter(BaseInFilter, CharFilter):
    """The original CSV membership class inherits django-filter's real form."""


class IntRange(BaseRangeFilter, NumberFilter):
    """The original CSV range class inherits django-filter's real form."""


def _multiple_choice_in_filter(choices: list[tuple[str, str]]) -> Filter:
    """Use the original dynamic wrapper django-filter builds around a multiple-choice filter."""
    wrapped: type[Filter] = type(
        "MultipleChoiceInFilter",
        (BaseInFilter, django_filters.MultipleChoiceFilter),
        {},
    )
    return wrapped(field_name="code", lookup_expr="in", choices=choices)


def _declaration(kind: str) -> Filter:
    choices = [("1", "1"), ("9", "9")]
    return {
        "csv-in": CharInFilter(field_name="code", lookup_expr="in"),
        "csv-range": IntRange(field_name="code", lookup_expr="range"),
        "typed-multiple": django_filters.TypedMultipleChoiceFilter(
            field_name="code",
            choices=choices,
        ),
        "all-values-multiple": AllValuesMultipleFilter(field_name="code"),
        "in-multiple": _multiple_choice_in_filter(choices),
        "globalid-multiple": GlobalIDMultipleChoiceFilter(field_name="pk", lookup_expr="in"),
    }[kind]


# Stands in an admitted list for the first shelf's GlobalID, minted once the schema is built.
_MINTED_FIRST = "minted-first-shelf-global-id"


def _list_normalizer_payload(kind: str, operator: str, value: object) -> tuple[JSONObject, Filter]:
    """Post ``probe: {operator: value}`` to a holder whose ``probe`` is ``kind``'s real filter.

    Seeds shelves ``1`` and ``9``; the GlobalID kind alone publishes a Relay shelf node,
    and its ``[_MINTED_FIRST]`` value is replaced by the first shelf's minted GlobalID.
    Returns the payload and the declared filter.
    """
    branch = models.Branch.objects.create(name="Normalizer forms")
    first = models.Shelf.objects.create(branch=branch, code="1")
    models.Shelf.objects.create(branch=branch, code="9")
    declared = _declaration(kind)

    class ConsumerFilter(FilterSet):
        probe = declared

        class Meta:
            model = models.Shelf
            fields = []

    ConsumerFilter.get_filters()
    targets: tuple[type[DjangoType], ...] = ()
    node_type: type[DjangoType] | None = None
    if kind == "globalid-multiple":

        class PrimitiveShelfNode(DjangoType):
            class Meta:
                model = models.Shelf
                fields = ("code",)
                interfaces = (relay.Node,)
                primary = True

        node_type = PrimitiveShelfNode
        targets = (PrimitiveShelfNode,)
    schema = _schema(
        ConsumerFilter,
        models.Shelf,
        transport="sync",
        fields=("code",),
        targets=targets,
    )
    if node_type is not None and value == [_MINTED_FIRST]:
        value = [global_id_for(node_type, saved_pk(first), schema=schema)]
    payload = _post(schema, {"probe": {operator: value}}, transport="sync", selection="code")
    return payload, declared


@pytest.mark.django_db
@pytest.mark.parametrize(
    (
        "kind",
        "operator",
        "value",
        "codes",
    ),
    [
        pytest.param("csv-in", "in_", ["1"], ["1"], id="csv-in"),
        pytest.param("csv-range", "range", [1, 5], ["1"], id="csv-range"),
        pytest.param("typed-multiple", "exact", ["1"], ["1"], id="typed-multiple"),
        pytest.param("all-values-multiple", "exact", ["1"], ["1"], id="all-values-multiple"),
        pytest.param("in-multiple", "in_", [], ["1", "9"], id="in-multiple"),
        pytest.param("globalid-multiple", "in_", [_MINTED_FIRST], ["1"], id="globalid-multiple"),
    ],
)
def test_each_original_list_normalizer_arm_admits_its_list_result(
    kind: str,
    operator: str,
    value: object,
    codes: list[str],
) -> None:
    """Each real filter cleans and applies the list it admits; an empty membership filters nothing.

    The malformed containers are
    ``test_each_original_list_normalizer_arm_refuses_a_non_list_container``.
    """
    payload, _declared = _list_normalizer_payload(kind, operator, value)
    assert payload == {"data": {"rows": [{"code": code} for code in codes]}}, payload


@pytest.mark.django_db
@pytest.mark.parametrize(
    (
        "kind",
        "operator",
        "value",
        "display",
        "shape",
    ),
    [
        pytest.param(
            "csv-in",
            "in_",
            {"start": 1, "end": 5},
            "dict {'start': 1, 'end': 5}",
            "CSV membership list",
            id="csv-in",
        ),
        pytest.param(
            "csv-range",
            "range",
            {"start": 1, "end": 5},
            "dict {'start': 1, 'end': 5}",
            "CSV membership list",
            id="csv-range",
        ),
        pytest.param(
            "typed-multiple",
            "exact",
            "abc",
            "str 'abc'",
            "multiple-choice list",
            id="typed-multiple",
        ),
        pytest.param(
            "all-values-multiple",
            "exact",
            "abc",
            "str 'abc'",
            "multiple-choice list",
            id="all-values-multiple",
        ),
        pytest.param(
            "in-multiple",
            "in_",
            "abc",
            "str 'abc'",
            "CSV membership list",
            id="in-multiple",
        ),
        pytest.param(
            "globalid-multiple",
            "in_",
            42,
            "int 42",
            "GlobalID list",
            id="globalid-multiple",
        ),
    ],
)
def test_each_original_list_normalizer_arm_refuses_a_non_list_container(
    kind: str,
    operator: str,
    value: object,
    display: str,
    shape: str,
) -> None:
    """Each real filter refuses a non-list container, naming its class, input and list shape."""
    payload, declared = _list_normalizer_payload(kind, operator, value)
    _refused(
        payload,
        f"{type(declared).__name__} consumes a list of values for its {declared.field_name!r} input, "
        f"but received a non-list container ({display}) for the {shape}; send a list "
        "(generated filter inputs deliver a list after GraphQL coercion).",
    )


def _required_globalid_list_payload(*, supplied: bool) -> JSONObject:
    """Post ``code: "1"`` to a set whose required ``probe`` list is omitted or names shelf ``1``."""
    branch = models.Branch.objects.create(name="Required global identifiers")
    first = models.Shelf.objects.create(branch=branch, code="1")
    models.Shelf.objects.create(branch=branch, code="9")

    class RequiredGlobalIdentifiers(FilterSet):
        probe = GlobalIDMultipleChoiceFilter(field_name="pk", lookup_expr="in", required=True)

        class Meta:
            model = models.Shelf
            fields = {"code": ["exact"]}

    class RequiredShelfNode(DjangoType):
        class Meta:
            model = models.Shelf
            fields = ("code",)
            interfaces = (relay.Node,)
            primary = True

    schema = _schema(
        RequiredGlobalIdentifiers,
        models.Shelf,
        transport="sync",
        fields=("code",),
        targets=(RequiredShelfNode,),
    )
    where: JSONObject = {"code": {"exact": "1"}}
    if supplied:
        where["probe"] = {
            "in_": [global_id_for(RequiredShelfNode, saved_pk(first), schema=schema)],
        }
    return _post(schema, where, transport="sync", selection="code")


@pytest.mark.django_db
def test_a_required_globalid_list_cleans_omission_as_a_required_field_error() -> None:
    """An absent required list fails the form before filtering, keyed on the list's own input.

    Its minted-list control is ``test_a_required_globalid_list_selects_the_row_a_minted_list_names``.
    """
    payload = _required_globalid_list_payload(supplied=False)
    assert payload["data"] is None, payload
    assert len(json_list(payload, "errors")) == 1, payload
    error = json_object(payload, "errors", 0)
    assert error["path"] == ["rows"], payload
    assert error["extensions"] == {
        "code": "FILTER_INVALID",
        "errors": {"probe": [{"message": "This field is required.", "code": "required"}]},
    }, payload


@pytest.mark.django_db
def test_a_required_globalid_list_selects_the_row_a_minted_list_names() -> None:
    """A supplied minted list satisfies the required list and selects its row."""
    payload = _required_globalid_list_payload(supplied=True)
    assert payload == {"data": {"rows": [{"code": "1"}]}}, payload


def _model_choice_membership_payload(
    value_of: Callable[[object], object],
) -> tuple[JSONObject, list[str], object, type[FilterSet]]:
    """Post ``category: {in_: value_of(key)}`` to an override-built model-choice ``in`` filter.

    Returns the payload, the names of the first category's items, its saved key and
    the set.
    """
    seed_data(1)
    categories = list(product_models.Category.objects.order_by("pk")[:2])
    assert len(categories) == 2
    category, other = categories

    def category_queryset(_field: object) -> dict[str, object]:
        return {"queryset": product_models.Category.objects.all()}

    class ItemChoiceFilter(FilterSet):
        class Meta:
            model = product_models.Item
            fields = {"category": ["exact", "in"]}
            filter_overrides = {
                django_models.ForeignKey: {
                    "filter_class": django_filters.ModelChoiceFilter,
                    "extra": category_queryset,
                },
            }

    expected = [
        item.name for item in product_models.Item.objects.filter(category=category).order_by("pk")
    ]
    assert expected
    assert product_models.Item.objects.filter(category=other).exists()
    key = saved_pk(category)
    schema = _schema(ItemChoiceFilter, product_models.Item, transport="sync", fields=("name",))
    payload = _post(schema, {"category": {"in_": value_of(key)}}, transport="sync")
    return payload, expected, key, ItemChoiceFilter


@pytest.mark.django_db
def test_a_model_choice_membership_override_cleans_a_list_of_saved_keys() -> None:
    """The generated model-choice wrapper cleans a list of saved keys into the category's items.

    The scalar refusal is
    ``test_a_model_choice_membership_override_refuses_a_scalar_before_form_binding``.
    """
    payload, expected, _key, _set = _model_choice_membership_payload(lambda key: [key])
    assert payload == {"data": {"rows": [{"name": name} for name in expected]}}, payload


@pytest.mark.django_db
def test_a_model_choice_membership_override_refuses_a_scalar_before_form_binding() -> None:
    """The generated model-choice wrapper refuses a bare saved key as a non-list container."""
    payload, _expected, key, item_choice_filter = _model_choice_membership_payload(lambda key: key)
    leaf = item_choice_filter.get_filters()["category__in"]
    _refused(
        payload,
        f"{type(leaf).__name__} consumes a list of values for its 'category' input, "
        f"but received a non-list container (int {key}) for the model-choice list; send a list "
        "(generated filter inputs deliver a list after GraphQL coercion).",
    )

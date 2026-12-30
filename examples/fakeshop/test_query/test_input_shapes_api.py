"""Live GraphQL HTTP tests for generated mutation input shapes and payload slots.

Each row introspects a generated ``DjangoMutation`` input or payload over
``/graphql`` and reads one shape the input generator decides from the related
model's primary ``DjangoType``:

- a forward key to a Relay-Node primary is a ``GlobalID`` (``ItemInput.categoryId``),
  to a plain primary the target's raw pk scalar (``BookInput.shelfId``);
- a forward many-to-many to a Relay-Node primary is a list of ``GlobalID``
  (``BookInput.genres``), to a plain primary a list of raw pks
  (``createShelf``'s ``altBranches``), and is optional either way;
- a payload over a Relay-Node primary carries the row in a nullable ``node``
  slot (``CreateBookViaCustomInputPayload``), over a plain primary in a
  nullable ``result`` slot (``createShelf``'s payload), beside the
  ``errors: [FieldError!]!`` list either way.

Holder schemas mounted beside fakeshop publish the shapes no shipped mutation writes: an
authored ``token`` override over a column with no automatic scalar beside the generated
``label``, an authored or Relay relation input whose target key has no automatic scalar,
a forward one-to-one to a Relay-Node primary (``MembershipCard.patron``), two columns
differing only by an underscore before a digit (``field_2`` / ``field2``), a plain
``strawberry.Schema`` publishing one refusing a write through the other and both written
under ``auto_camel_case=False``,
with narrowings over them, two merged narrowed inputs Strawberry would re-case to one
name, and two form or model mutations listing one ``Meta.fields`` set in two orders, or
one as a ``set``, which share one input in the form's field order or the model's column
order whichever declaration binds first. A form choice field over a relation column that
lists choices keeps the key scalar.
"""

from typing import TYPE_CHECKING

import pytest
import strawberry
from apps.library import models as library_models
from apps.scalars import models as scalar_models
from django import forms
from django.db import connection, models
from django.test.utils import isolate_apps
from graphql_client import (
    JSONObject,
    SchemaMount,
    assert_graphql_success,
    json_at,
    json_list,
    json_object,
    json_str,
    post_graphql,
    response_json,
)
from strawberry import relay
from strawberry.schema.config import StrawberryConfig
from typing_extensions import override

from django_strawberry_framework import (
    DjangoFormMutation,
    DjangoModelFormMutation,
    DjangoMutation,
    DjangoMutationField,
    DjangoSchema,
    DjangoType,
    finalize_django_types,
    strawberry_config,
)
from django_strawberry_framework.types.converters import SCALAR_MAP
from django_strawberry_framework.utils._narrowing import dict_of
from tests._idioms import PingQuery

if TYPE_CHECKING:
    from collections.abc import Collection
    from typing import TypeAlias

    _IntColumn: TypeAlias = models.IntegerField[float | int | str, int]

_MOUNT = SchemaMount(__name__, "graphql-input/")
urlpatterns = _MOUNT.urlpatterns

_TYPE_REF = "kind name ofType { kind name ofType { kind name ofType { kind name } } }"


def _named_type(type_ref: JSONObject) -> str:
    """Return a type reference's own name, else (a wrapper's ``null`` name) its ``ofType`` name."""
    name = json_at(type_ref, "name") or json_at(type_ref, "ofType", "name")
    assert isinstance(name, str), type_ref
    return name


def _input_fields(type_name: str) -> dict[str, dict[str, object]]:
    """Return ``{field name: type tree}`` for the input object ``type_name`` over HTTP."""
    data = assert_graphql_success(
        f'{{ __type(name: "{type_name}") {{ inputFields {{ name type {{ {_TYPE_REF} }} }} }} }}',
    )
    return {
        json_str(field, "name"): json_object(field, "type")
        for field in json_list(data, "__type", "inputFields")
    }


def _mutation_data_input_name(field_name: str) -> str:
    """Return the named input type of mutation ``field_name``'s ``data`` argument."""
    data = assert_graphql_success(
        '{ __type(name: "Mutation") { fields { name args { name type { kind name '
        "ofType { kind name } } } } } }",
    )
    field = next(
        f for f in json_list(data, "__type", "fields") if json_at(f, "name") == field_name
    )
    arg = next(arg for arg in json_list(field, "args") if json_at(arg, "name") == "data")
    return _named_type(json_object(arg, "type"))


def _non_null(inner: dict[str, object]) -> dict[str, object]:
    return {"kind": "NON_NULL", "name": None, "ofType": inner}


def _scalar(name: str) -> dict[str, object]:
    return {"kind": "SCALAR", "name": name, "ofType": None}


def _list_of_non_null(name: str) -> dict[str, object]:
    return {
        "kind": "LIST",
        "name": None,
        "ofType": {
            "kind": "NON_NULL",
            "name": None,
            "ofType": {"kind": "SCALAR", "name": name, "ofType": None},
        },
    }


def test_forward_key_to_a_relay_primary_is_a_required_global_id() -> None:
    """``ItemInput.categoryId`` is ``ID!``: ``CategoryType`` is a Relay node."""
    fields = _input_fields("ItemInput")

    assert fields["categoryId"] == _non_null(_scalar("ID")), fields


def test_forward_key_to_a_plain_primary_is_the_raw_pk_scalar() -> None:
    """``BookInput.shelfId`` is ``Int!``: ``ShelfType`` is not a Relay node.

    ``shelf`` is a required key, so the raw pk scalar is non-null; the
    ``<field>_id`` spelling is what a key maps to on a generated input.
    """
    fields = _input_fields("BookInput")

    assert fields["shelfId"] == _non_null(_scalar("Int")), fields
    assert "shelf" not in fields, fields


def test_many_to_many_to_a_relay_primary_is_an_optional_global_id_list() -> None:
    """``BookInput.genres`` is ``[ID!]``: ``GenreType`` is a Relay node through ``Meta.interfaces``.

    The outer list is nullable: a many-to-many is optional on create whatever
    its column says.
    """
    fields = _input_fields("BookInput")

    assert fields["genres"] == _list_of_non_null("ID"), fields


def test_many_to_many_to_a_plain_primary_is_an_optional_raw_pk_list() -> None:
    """``createShelf``'s ``altBranches`` is ``[Int!]``: ``BranchType`` is not a Relay node."""
    fields = _input_fields(_mutation_data_input_name("createShelf"))

    assert fields["altBranches"] == _list_of_non_null("Int"), fields


def _payload_fields(type_name: str) -> dict[str, dict[str, object]]:
    """Return ``{field name: type tree}`` for the payload object ``type_name`` over HTTP."""
    data = assert_graphql_success(
        f'{{ __type(name: "{type_name}") {{ fields {{ name type {{ {_TYPE_REF} }} }} }} }}',
    )
    return {
        json_str(field, "name"): json_object(field, "type")
        for field in json_list(data, "__type", "fields")
    }


def _mutation_payload_name(field_name: str) -> str:
    """Return the named payload type mutation ``field_name`` returns."""
    data = assert_graphql_success(
        '{ __type(name: "Mutation") { fields { name type { kind name ofType { kind name } } } } }',
    )
    field = next(
        f for f in json_list(data, "__type", "fields") if json_at(f, "name") == field_name
    )
    return _named_type(json_object(field, "type"))


_FIELD_ERRORS = _non_null(
    {
        "kind": "LIST",
        "name": None,
        "ofType": {
            "kind": "NON_NULL",
            "name": None,
            "ofType": {"kind": "OBJECT", "name": "FieldError"},
        },
    },
)


def test_payload_of_a_relay_primary_carries_a_nullable_node_slot() -> None:
    """``CreateBookViaCustomInputPayload`` exposes a nullable ``node`` and no ``result``.

    ``BookType`` is a Relay node, so ``payload_object_slot`` names the object
    slot ``node``; the slot is nullable because a refused write returns no row.
    """
    fields = _payload_fields("CreateBookViaCustomInputPayload")

    assert fields["node"] == {"kind": "OBJECT", "name": "BookType", "ofType": None}, fields
    assert fields["errors"] == _FIELD_ERRORS, fields
    assert "result" not in fields, fields


def test_payload_of_a_plain_primary_carries_a_nullable_result_slot() -> None:
    """``createShelf``'s payload exposes a nullable ``result`` and no ``node``.

    ``ShelfType`` is not a Relay node, so the object slot is the uniform
    ``result``, never ``node`` and never a model-derived name.
    """
    fields = _payload_fields(_mutation_payload_name("createShelf"))

    assert fields["result"] == {"kind": "OBJECT", "name": "ShelfType", "ofType": None}, fields
    assert fields["errors"] == _FIELD_ERRORS, fields
    assert "node" not in fields, fields
    assert "shelf" not in fields, fields


def _post_required_flag(input_literal: str, called: list[object]) -> JSONObject:
    """Post ``submitRequired`` over a validating ``NullBooleanField`` subclass; record cleaned flags.

    ``perform_mutate`` appends the form's cleaned ``flag`` to ``called``.
    """

    class RequiredNullableBoolean(forms.NullBooleanField):
        validate = forms.Field.validate

    class RequiredFlagForm(forms.Form):
        flag = RequiredNullableBoolean(required=True)

    class SubmitRequired(DjangoFormMutation):
        class Meta:
            form_class = RequiredFlagForm
            permission_classes = []

        @override
        def perform_mutate(
            self,
            form: forms.BaseForm,
            info: strawberry.Info[object, object],
        ) -> None:
            del info
            called.append(dict_of(form.cleaned_data)["flag"])

    @strawberry.type
    class InputMutation:
        submit_required = DjangoMutationField(SubmitRequired)

    finalize_django_types()
    with _MOUNT.serving(DjangoSchema(query=PingQuery, mutation=InputMutation)):
        response = post_graphql(
            f"mutation {{ submitRequired(data: {input_literal}) {{ ok errors {{ field }} }} }}",
            url="/graphql-input/",
        )
    assert response.status_code == 200
    return response_json(response)


@pytest.mark.django_db
@pytest.mark.usefixtures("private_registry")
@pytest.mark.parametrize(
    ("input_literal", "flag"),
    [
        pytest.param("{flag: true}", True, id="true"),
        pytest.param("{flag: false}", False, id="false"),
    ],
)
def test_a_validating_nullable_boolean_form_field_accepts_either_boolean_over_http(
    input_literal: str,
    *,
    flag: bool,
) -> None:
    """A validating NullBooleanField subclass is a required ``Boolean!``: either boolean is cleaned.

    Absence and ``null`` are refused by
    ``test_a_validating_nullable_boolean_form_field_requires_a_boolean_over_http``.
    """
    called: list[object] = []

    payload = _post_required_flag(input_literal, called)

    assert payload == {"data": {"submitRequired": {"ok": True, "errors": []}}}
    assert called == [flag]


@pytest.mark.django_db
@pytest.mark.usefixtures("private_registry")
@pytest.mark.parametrize(
    ("input_literal", "message", "column"),
    [
        pytest.param(
            "{}",
            "Expected value of type 'RequiredFlagFormInput' to include required field 'flag', "
            "found: {  }.",
            33,
            id="omitted",
        ),
        pytest.param(
            "{flag: null}",
            "Expected value of non-null type 'Boolean!' not to be None.",
            40,
            id="null",
        ),
    ],
)
def test_a_validating_nullable_boolean_form_field_requires_a_boolean_over_http(
    input_literal: str,
    message: str,
    column: int,
) -> None:
    """A validating NullBooleanField subclass refuses absence or ``null`` before the form runs.

    The input publishes ``flag: Boolean!``, so validation refuses the document: ``data`` is
    ``null`` and ``perform_mutate`` never runs.
    """
    called: list[object] = []

    payload = _post_required_flag(input_literal, called)

    assert payload == {
        "data": None,
        "errors": [{"message": message, "locations": [{"line": 1, "column": column}]}],
    }, payload
    assert called == []


def _holder_payload(schema: strawberry.Schema, document: str) -> JSONObject:
    """Return the payload of ``document`` posted to the holder ``schema`` over HTTP."""
    with _MOUNT.serving(schema):
        response = post_graphql(document, url="/graphql-input/")
    assert response.status_code == 200
    return response_json(response)


def _holder_input_fields(
    schema: strawberry.Schema,
    type_name: str,
) -> dict[str, dict[str, object]]:
    """Return ``{field name: type tree}`` for ``type_name`` as the holder ``schema`` serves it."""
    payload = _holder_payload(
        schema,
        f'{{ __type(name: "{type_name}") {{ inputFields {{ name type {{ {_TYPE_REF} }} }} }} }}',
    )
    assert "errors" not in payload, payload
    return {
        json_str(field, "name"): json_object(field, "type")
        for field in json_list(payload, "data", "__type", "inputFields")
    }


@pytest.mark.usefixtures("private_registry")
def test_consumer_scalar_override_skips_default_conversion_over_http() -> None:
    """Publish an authored token over an unmapped column beside the generated label."""

    class OverrideSpecimenType(DjangoType):
        class Meta:
            model = scalar_models.OverrideSpecimen
            fields = ("label",)

    @strawberry.input
    class TokenInput:
        token: str

    class CreateOverrideSpecimen(DjangoMutation):
        class Meta:
            model = scalar_models.OverrideSpecimen
            operation = "create"
            fields = ("label", "token")
            input_class = TokenInput

    @strawberry.type
    class Mutation:
        create_override_specimen = DjangoMutationField(CreateOverrideSpecimen)

    del OverrideSpecimenType
    finalize_django_types()
    fields = _holder_input_fields(
        DjangoSchema(query=PingQuery, mutation=Mutation),
        "OverrideSpecimenLabelTokenInput",
    )

    assert fields == {"label": _non_null(_scalar("String")), "token": _non_null(_scalar("String"))}


@pytest.mark.usefixtures("private_registry")
@pytest.mark.parametrize(
    ("target_is_relay", "expected"),
    [
        pytest.param(
            False,
            {
                "label": (None, _non_null(_scalar("String"))),
                "targetId": ("Authored key", _non_null(_scalar("String"))),
            },
            id="authored",
        ),
        pytest.param(
            True,
            {
                "label": ("Authored label", _non_null(_scalar("String"))),
                "targetId": (None, _non_null(_scalar("ID"))),
            },
            id="relay",
        ),
    ],
)
@isolate_apps("apps.scalars")
def test_relation_input_naming_does_not_require_a_raw_key_scalar_over_http(
    expected: dict[str, tuple[str | None, dict[str, object]]],
    *,
    target_is_relay: bool,
) -> None:
    """Publish an authored relation or a generated Relay ID without raw key conversion."""
    assert scalar_models.Base36Field not in SCALAR_MAP

    class TokenTarget(models.Model):
        token = scalar_models.Base36Field(primary_key=True)
        title: "models.TextField[str, str]" = models.TextField()

        class Meta:
            app_label = "scalars"
            managed = False

        @override
        def __str__(self) -> str:
            return self.token

    class TokenHolder(models.Model):
        target: "models.ForeignKey[TokenTarget, TokenTarget]" = models.ForeignKey(
            TokenTarget,
            on_delete=models.CASCADE,
        )
        label: "models.TextField[str, str]" = models.TextField()

        class Meta:
            app_label = "scalars"
            managed = False

        @override
        def __str__(self) -> str:
            return self.label

    if target_is_relay:

        class RelayTarget(DjangoType):
            token: relay.NodeID[str]

            class Meta:
                model = TokenTarget
                fields = ("title",)
                interfaces = (relay.Node,)

        @strawberry.input
        class LabelInput:
            label: str = strawberry.field(description="Authored label")

        del RelayTarget
        authored_input = LabelInput
    else:

        class PlainTarget(DjangoType):
            class Meta:
                model = TokenTarget
                fields = ("title",)

        @strawberry.input
        class KeyInput:
            target_id: str = strawberry.field(description="Authored key")

        del PlainTarget
        authored_input = KeyInput

    class HolderType(DjangoType):
        class Meta:
            model = TokenHolder
            fields = ("label",)

    class CreateHolder(DjangoMutation):
        class Meta:
            model = TokenHolder
            operation = "create"
            fields = ("target", "label")
            input_class = authored_input

    @strawberry.type
    class Mutation:
        create_holder = DjangoMutationField(CreateHolder)

    del HolderType
    finalize_django_types()
    schema = DjangoSchema(query=PingQuery, mutation=Mutation)
    payload = _holder_payload(
        schema,
        '{ __type(name: "TokenHolderInput") { inputFields '
        f"{{ name description type {{ {_TYPE_REF} }} }} }} }}",
    )
    assert "errors" not in payload, payload
    fields = {
        json_str(field, "name"): (json_at(field, "description"), json_object(field, "type"))
        for field in json_list(payload, "data", "__type", "inputFields")
    }
    assert fields == expected


@pytest.mark.django_db
@pytest.mark.usefixtures("private_registry")
def test_one_to_one_to_a_relay_primary_is_a_global_id_over_http() -> None:
    """``MembershipCardInput.patronId`` is ``ID!``: a forward one-to-one keys like a forward key.

    ``PatronNode`` is a Relay node, so the generated input takes the patron's ``GlobalID``
    under the ``<field>_id`` spelling. No fakeshop mutation writes a membership card.
    """

    class PatronNode(DjangoType):
        class Meta:
            model = library_models.Patron
            fields = ("id", "name")
            interfaces = (relay.Node,)

    class MembershipCardNode(DjangoType):
        class Meta:
            model = library_models.MembershipCard
            fields = ("id",)
            interfaces = (relay.Node,)

    class CreateMembershipCard(DjangoMutation):
        class Meta:
            model = library_models.MembershipCard
            operation = "create"
            permission_classes = []

    @strawberry.type
    class Mutation:
        create_membership_card = DjangoMutationField(CreateMembershipCard)

    del PatronNode, MembershipCardNode
    finalize_django_types()
    fields = _holder_input_fields(
        DjangoSchema(query=PingQuery, mutation=Mutation),
        "MembershipCardInput",
    )

    assert fields == {
        "patronId": _non_null(_scalar("ID")),
        "barcode": _non_null(_scalar("String")),
    }


@pytest.mark.usefixtures("private_registry")
@isolate_apps("apps.library")
def test_a_choice_field_over_a_relation_listing_choices_keeps_the_key_scalar_over_http() -> None:
    """``PlacementFormInput.placeId`` is ``Int!``, never an enum of the relation's choices.

    A form ``ChoiceField`` over a scalar column narrows that column's choices to an enum. A
    relation column listing ``choices`` keeps its id input instead, since the decode reads the
    value as a key. No fakeshop relation lists choices.
    """

    class Placement(models.Model):
        place: "models.ForeignKey[library_models.Branch, library_models.Branch]" = (
            models.ForeignKey(
                library_models.Branch,
                on_delete=models.CASCADE,
                related_name="+",
                choices=[(1, "One"), (2, "Two")],
            )
        )

        class Meta:
            app_label = "library"
            managed = False

        @override
        def __str__(self) -> str:
            return "placement"

    class PlacementNode(DjangoType):
        class Meta:
            model = Placement
            fields = ("id",)

    class PlacementForm(forms.ModelForm[Placement]):
        place = forms.ChoiceField(choices=[("1", "One")])

        class Meta:
            model = Placement
            fields = ("place",)

    class CreatePlacement(DjangoModelFormMutation):
        class Meta:
            form_class = PlacementForm
            operation = "create"

    @strawberry.type
    class Mutation:
        create_placement = DjangoMutationField(CreatePlacement)

    del PlacementNode
    finalize_django_types()

    assert _holder_input_fields(
        DjangoSchema(query=PingQuery, mutation=Mutation),
        "PlacementFormInput",
    ) == {"placeId": _non_null(_scalar("Int"))}


def _digit_boundary_schema(
    config: StrawberryConfig | None = None,
    *,
    plain: bool = False,
) -> tuple[strawberry.Schema, type[models.Model]]:
    """Serve a full create and one narrowed create per column over ``field_2`` beside ``field2``.

    ``field_2`` beside ``field2`` is legal Django but a naming no fakeshop domain model carries.
    Returns the schema built under ``config`` (a plain ``strawberry.Schema`` when ``plain``)
    and the model, whose table no migration creates.
    """

    class DigitBoundary(models.Model):
        field_2: "_IntColumn" = models.IntegerField()
        field2: "_IntColumn" = models.IntegerField()

        class Meta:
            app_label = "library"
            managed = False

        @override
        def __str__(self) -> str:
            return f"{self.field_2}/{self.field2}"

    class DigitBoundaryNode(DjangoType):
        class Meta:
            model = DigitBoundary
            fields = ("id",)
            interfaces = (relay.Node,)

    class CreateDigitBoundary(DjangoMutation):
        class Meta:
            model = DigitBoundary
            operation = "create"
            permission_classes = []

    class CreateDigitBoundaryUnderscored(DjangoMutation):
        class Meta:
            model = DigitBoundary
            operation = "create"
            fields = ("field_2",)
            permission_classes = []

    class CreateDigitBoundaryJoined(DjangoMutation):
        class Meta:
            model = DigitBoundary
            operation = "create"
            fields = ("field2",)
            permission_classes = []

    @strawberry.type
    class Mutation:
        create_digit_boundary = DjangoMutationField(CreateDigitBoundary)
        create_digit_boundary_underscored = DjangoMutationField(CreateDigitBoundaryUnderscored)
        create_digit_boundary_joined = DjangoMutationField(CreateDigitBoundaryJoined)

    del DigitBoundaryNode
    finalize_django_types()
    schema_cls = strawberry.Schema if plain else DjangoSchema
    return schema_cls(query=PingQuery, mutation=Mutation, config=config), DigitBoundary


@pytest.mark.django_db(transaction=True)
@pytest.mark.usefixtures("private_registry")
def test_a_plain_schema_refuses_a_write_through_the_field_its_converter_dropped_over_http() -> (
    None
):
    """A plain ``strawberry.Schema`` keeps one of ``field_2`` / ``field2`` and refuses the create.

    A plain schema runs no collision check, so it publishes ``field2`` alone; the create
    refuses before any write, naming the column the schema dropped and ``DjangoSchema``.
    """
    schema, digit_boundary = _digit_boundary_schema(plain=True)

    assert _holder_input_fields(schema, "DigitBoundaryInput") == {
        "field2": _non_null(_scalar("Int")),
    }
    with connection.schema_editor() as editor:
        editor.create_model(digit_boundary)
    try:
        payload = _holder_payload(
            schema,
            "mutation { createDigitBoundary(data: {field2: 3}) { errors { field } } }",
        )
        stored = list(digit_boundary._default_manager.values_list("field_2", "field2"))
    finally:
        with connection.schema_editor() as editor:
            editor.delete_model(digit_boundary)

    assert json_at(payload, "errors", 0, "message") == (
        "DigitBoundaryInput: the executing schema publishes no field for 'field_2' (input "
        "attribute 'field_2'): its name converter names it like another field of the type, "
        "and a plain strawberry.Schema keeps only one of the two, so the mutation refuses to "
        "write. Build the schema as DjangoSchema(...), which refuses the pair at construction "
        "and names what to change."
    ), payload
    assert stored == []


@pytest.mark.django_db(transaction=True)
@pytest.mark.usefixtures("private_registry")
def test_digit_boundary_columns_publish_and_write_both_without_auto_camel_case_over_http() -> None:
    """Under ``auto_camel_case=False`` the input carries both columns and a create writes both."""
    schema, digit_boundary = _digit_boundary_schema(strawberry_config(auto_camel_case=False))

    assert _holder_input_fields(schema, "DigitBoundaryInput") == {
        "field_2": _non_null(_scalar("Int")),
        "field2": _non_null(_scalar("Int")),
    }
    with connection.schema_editor() as editor:
        editor.create_model(digit_boundary)
    try:
        payload = _holder_payload(
            schema,
            "mutation { create_digit_boundary(data: {field_2: 2, field2: 3}) "
            "{ node { __typename } errors { field } } }",
        )
        stored = list(digit_boundary._default_manager.values_list("field_2", "field2"))
    finally:
        with connection.schema_editor() as editor:
            editor.delete_model(digit_boundary)

    assert payload == {
        "data": {
            "create_digit_boundary": {"node": {"__typename": "DigitBoundaryNode"}, "errors": []},
        },
    }
    assert stored == [(2, 3)]


@pytest.mark.django_db
@pytest.mark.usefixtures("private_registry")
@pytest.mark.parametrize(
    ("type_name", "field"),
    [("DigitBoundaryField_u2Input", "field_2"), ("DigitBoundaryField2Input", "field2")],
    ids=["field_2", "field2"],
)
def test_digit_boundary_narrowings_publish_distinct_input_types_over_http(
    type_name: str,
    field: str,
) -> None:
    """A ``Meta.fields`` narrowing to ``field_2`` and one to ``field2`` mint two input types.

    The narrowed name's token keeps an underscore before a digit
    (``django_strawberry_framework/utils/inputs.py::pascalize_token``), so the two shapes
    never claim one GraphQL type name; each type carries its one column. The schema
    serves the full create too, so it is built under ``auto_camel_case=False``, the
    config that names its two columns apart.
    """
    schema, _ = _digit_boundary_schema(strawberry_config(auto_camel_case=False))
    fields = _holder_input_fields(schema, type_name)

    assert fields == {field: _non_null(_scalar("Int"))}


@pytest.mark.django_db
@pytest.mark.usefixtures("private_registry")
@pytest.mark.parametrize(
    ("type_name", "fields"),
    [
        ("CollA_ubCInput", {"aB": _non_null(_scalar("Int")), "c": _non_null(_scalar("Int"))}),
        ("CollA_ubcInput", {"aBc": _non_null(_scalar("Int"))}),
    ],
    ids=["a_b-and-c", "a_bc"],
)
def test_merged_narrowed_inputs_recased_alike_publish_both_names_over_http(
    type_name: str,
    fields: dict[str, dict[str, object]],
) -> None:
    """Two merged narrowed inputs Strawberry would re-case alike publish both canonical names.

    Columns ``a_b`` + ``c`` and ``a_bc`` name the distinct shapes ``CollA_ubCInput`` and
    ``CollA_ubcInput``; ``to_camel_case`` maps both class names to ``CollAUbcinput``, so the
    merge with a consumer ``input_class`` pins the shape's name
    (``django_strawberry_framework/mutations/sets.py::DjangoMutation.build_input``) and both
    types build.
    """

    class Coll(models.Model):
        a_b: "_IntColumn" = models.IntegerField()
        c: "_IntColumn" = models.IntegerField()
        a_bc: "_IntColumn" = models.IntegerField()

        class Meta:
            app_label = "library"
            managed = False

        @override
        def __str__(self) -> str:
            return f"{self.a_b}/{self.c}/{self.a_bc}"

    class CollNode(DjangoType):
        class Meta:
            model = Coll
            fields = ("id",)
            interfaces = (relay.Node,)

    @strawberry.input
    class CustomCInput:
        c: int = strawberry.field(description="custom")

    @strawberry.input
    class CustomABCInput:
        a_bc: int = strawberry.field(description="custom")

    class CreateCollPair(DjangoMutation):
        class Meta:
            model = Coll
            operation = "create"
            fields = ("a_b", "c")
            input_class = CustomCInput
            permission_classes = []

    class CreateCollJoined(DjangoMutation):
        class Meta:
            model = Coll
            operation = "create"
            fields = ("a_bc",)
            input_class = CustomABCInput
            permission_classes = []

    @strawberry.type
    class Mutation:
        create_coll_pair = DjangoMutationField(CreateCollPair)
        create_coll_joined = DjangoMutationField(CreateCollJoined)

    del CollNode
    finalize_django_types()

    assert _holder_input_fields(
        DjangoSchema(query=PingQuery, mutation=Mutation),
        type_name,
    ) == (fields)


def _same_selection_mutations(
    flavor: str,
    first: "Collection[str]",
    second: "Collection[str]",
) -> tuple[type[DjangoFormMutation | DjangoMutation], type[DjangoFormMutation | DjangoMutation]]:
    """Declare two ``flavor`` mutations whose ``Meta.fields`` are ``first``, then ``second``."""
    if flavor == "form":

        class LetterForm(forms.Form):
            subject = forms.CharField()
            body = forms.CharField()
            signature = forms.CharField(required=False)

        class SendFirst(DjangoFormMutation):
            class Meta:
                form_class = LetterForm
                fields = first
                permission_classes = []

        class SendSecond(DjangoFormMutation):
            class Meta:
                form_class = LetterForm
                fields = second
                permission_classes = []

        return SendFirst, SendSecond

    class BranchNode(DjangoType):
        class Meta:
            model = library_models.Branch
            fields = ("id",)
            interfaces = (relay.Node,)

    class CreateFirst(DjangoMutation):
        class Meta:
            model = library_models.Branch
            operation = "create"
            fields = first
            permission_classes = []

    class CreateSecond(DjangoMutation):
        class Meta:
            model = library_models.Branch
            operation = "create"
            fields = second
            permission_classes = []

    del BranchNode
    return CreateFirst, CreateSecond


@pytest.mark.usefixtures("private_registry")
@pytest.mark.parametrize(
    (
        "flavor",
        "first",
        "type_name",
        "basis_order",
    ),
    [
        pytest.param(
            "form",
            ("subject", "body"),
            "LetterFormBodySubjectInput",
            ["subject", "body"],
            id="form-basis-first",
        ),
        pytest.param(
            "form",
            ("body", "subject"),
            "LetterFormBodySubjectInput",
            ["subject", "body"],
            id="form-reversed-first",
        ),
        pytest.param(
            "model",
            ("name", "city"),
            "BranchCityNameInput",
            ["name", "city"],
            id="model-basis-first",
        ),
        pytest.param(
            "model",
            ("city", "name"),
            "BranchCityNameInput",
            ["name", "city"],
            id="model-reversed-first",
        ),
        pytest.param(
            "form",
            {"subject", "body"},
            "LetterFormBodySubjectInput",
            ["subject", "body"],
            id="form-set-first",
        ),
        pytest.param(
            "model",
            frozenset({"name", "city"}),
            "BranchCityNameInput",
            ["name", "city"],
            id="model-frozenset-first",
        ),
    ],
)
def test_one_field_set_listed_in_two_orders_shares_an_input_in_basis_order_over_http(
    flavor: str,
    first: "Collection[str]",
    type_name: str,
    basis_order: list[str],
) -> None:
    """Two mutations listing one field set in two orders share one input in basis order.

    ``Meta.fields`` selects and the basis orders (``utils/inputs.py::in_basis_order``): the form
    input follows the form's declared fields, the model input the model's columns, whichever
    declaration binds first. A set names the same selection; the declaration paired with one
    lists the names out of basis order.
    """
    second = first[::-1] if isinstance(first, tuple) else basis_order[::-1]
    first_mutation, second_mutation = _same_selection_mutations(flavor, first, second)

    @strawberry.type
    class Mutation:
        first = DjangoMutationField(first_mutation)
        second = DjangoMutationField(second_mutation)

    finalize_django_types()

    assert first_mutation._input_class is second_mutation._input_class
    assert (
        list(
            _holder_input_fields(DjangoSchema(query=PingQuery, mutation=Mutation), type_name),
        )
        == basis_order
    )

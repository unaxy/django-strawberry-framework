"""Native HTTP converter verdicts requiring consumer scalar or column declarations.

Shipped scalar and library suites own ordinary scalar values, nullable outputs,
choice blanks and the non-null Shelf condition enum. These holders add nullable
choice columns with empty-option labels, reserved choice spellings, nullability
overrides on a non-null and a nullable choice enum, nullable BigInt arguments,
every outbound BigInt verdict on a resolver value (bool, float, str, Decimal,
objects, int subclasses), both path-bearing file and image output objects, and
real PostgreSQL container fields.

Container rows are unsaved model instances, so the HTTP serialization and SDL
checks work on SQLite too. Only importing Django's real ArrayField/HStoreField
needs the optional PostgreSQL driver. These requests exercise the published scalar
types and their serialized values.
"""

from collections.abc import Mapping, Sequence
from decimal import Decimal
from types import ModuleType
from typing import TYPE_CHECKING, Annotated

import pytest
import strawberry
from apps.library import models as library_models
from apps.scalars import models as scalar_models
from django.db import models
from graphql import GraphQLEnumType, GraphQLInputObjectType, get_named_type
from graphql_client import (
    JSONObject,
    RecordCompiledSql,
    SchemaMount,
    json_at,
    json_list,
    json_str,
    read_attr,
)
from strategy_schemas import make_django_type
from typing_extensions import override

from django_strawberry_framework import (
    BigInt,
    DjangoMutation,
    DjangoMutationField,
    DjangoSchema,
    DjangoType,
    finalize_django_types,
    strawberry_config,
)
from django_strawberry_framework.filters import FilterInput, FilterSet
from django_strawberry_framework.registry import registry
from django_strawberry_framework.utils._narrowing import (
    is_concrete_field,
    require,
    require_instance,
)
from django_strawberry_framework.utils.typing import (
    graphql_fields,
    graphql_input_fields,
    graphql_type_of,
    object_result,
)
from tests._idioms import PingQuery, model_tables

if TYPE_CHECKING:
    from django.db.models.expressions import Combinable

pytestmark = pytest.mark.usefixtures("private_registry")


_MOUNT = SchemaMount(__name__, "graphql-converter/")
urlpatterns = _MOUNT.urlpatterns


_post = _MOUNT.payload


_EMPTY_LABEL_CHOICES: list[tuple[str | None, str]] = [
    (None, "Unassessed"),
    ("good", "Good"),
    ("worn", "Worn"),
]


def _choice_model(
    choices: list[tuple[str | None, str]],
    *,
    blank: bool = False,
) -> type[models.Model]:
    class ChoiceCarrier(models.Model):
        status: "models.TextField[str | Combinable | None, str | None]" = models.TextField(  # noqa: DJ001 - NULL is the fixture input
            choices=choices,
            blank=blank,
            null=True,
        )

        class Meta:
            app_label = "scalars"
            managed = False
            db_table = "converter_choice_carrier"

        @override
        def __str__(self) -> str:
            return str(self.status)

    return ChoiceCarrier


def _choice_schema(model: type[models.Model], values: list[str | None]) -> DjangoSchema:
    type_cls = make_django_type("FixtureType", model, ("status",), node=False)

    def _owners() -> list[models.Model]:
        return [model(status=value) for value in values]

    @strawberry.type
    class Query:
        owners: list[models.Model] = strawberry.field(
            resolver=_owners,
            graphql_type=list[type_cls],
        )

    finalize_django_types()
    return DjangoSchema(query=Query, config=strawberry_config())


@pytest.mark.parametrize(
    ("wire", "echoed"),
    [("null", "null"), ("0", "1")],
    ids=["explicit-null", "present-zero"],
)
def test_a_nullable_bigint_argument_distinguishes_null_from_a_present_integer(
    wire: str,
    echoed: str,
) -> None:
    """A nullable argument delivers None for null and still parses a present zero as an integer.

    The resolver answers ``"null"`` for ``None`` and the successor of an integer, so a
    zero read as ``None`` answers ``"null"`` and a null read as zero answers ``"1"``.
    ``present-zero`` is the package's verdict: ``BigInt``'s parser hands the resolver a
    plain ``0``. No package line decides ``explicit-null``: graphql-core coerces a
    ``null`` literal to ``None`` before any scalar parser runs, and Strawberry publishes
    ``BigInt | None`` as a nullable argument; that row is the contrast ``present-zero``
    must not collapse into.
    """

    @strawberry.type
    class Query:
        @strawberry.field
        def echo(self, val: BigInt | None = None) -> str:
            return "null" if val is None else str(val + 1)

    schema = DjangoSchema(query=Query, config=strawberry_config())
    payload = _post(schema, "{ echo(val: " + wire + ") }")
    assert payload == {"data": {"echo": echoed}}


def _outbound_bigint_payload(raw_value: int) -> JSONObject:
    """Serve ``BigInt(raw_value)`` from a root field with the error policy off; return the payload."""

    @strawberry.type
    class Query:
        @strawberry.field
        def value(self) -> BigInt:
            return BigInt(raw_value)

    schema = DjangoSchema(query=Query, config=strawberry_config(), error_policy={"enabled": False})
    return _post(schema, "{ value }")


@pytest.mark.parametrize("raw_value", [True, False], ids=["refuse-true", "refuse-false"])
def test_an_outbound_bigint_rejects_bool(*, raw_value: bool) -> None:
    """Bool never serializes as a BigInt even though Python admits it to the int-shaped NewType.

    Its integer control is ``test_an_outbound_bigint_serializes_a_plain_integer``.
    """
    assert _outbound_bigint_payload(raw_value) == {
        "data": None,
        "errors": [
            {
                "message": f"BigInt cannot serialize bool value {raw_value!r}",
                "locations": [{"line": 1, "column": 3}],
                "path": ["value"],
            },
        ],
    }


def test_an_outbound_bigint_serializes_a_plain_integer() -> None:
    """A plain ``int`` resolver value serializes as its decimal string."""
    assert _outbound_bigint_payload(7) == {"data": {"value": "7"}}


class _NotAnInt:
    """A resolver value that is no kind of ``int``."""


class _HostileStr(str):
    """A ``str`` subclass whose ``__int__`` raises: still a ``str`` to the serializer."""

    __slots__ = ()

    def __int__(self) -> int:
        raise RuntimeError("int exploded")


def _bigint_refusal(raw_value: object) -> list[tuple[object, object]]:
    """Serve ``raw_value`` from a ``BigInt`` resolver; return its errors' ``(path, message)``.

    The caller asserts, so a failing row's traceback never renders ``raw_value``.
    """

    def resolve_value() -> object:
        return raw_value

    @strawberry.type
    class Query:
        value: object = strawberry.field(resolver=resolve_value, graphql_type=BigInt)

    schema = DjangoSchema(query=Query, config=strawberry_config(), error_policy={"enabled": False})
    payload = _post(schema, "{ value }")
    assert payload["data"] is None, payload
    return [
        (json_at(error, "path"), json_at(error, "message"))
        for error in json_list(payload, "errors")
    ]


@pytest.mark.parametrize(
    ("raw_value", "kind"),
    [
        (1.9, "float"),
        (0.0, "float"),
        ("123", "str"),
        (Decimal(123), "Decimal"),
        (_HostileStr("7"), "_HostileStr"),
        (_NotAnInt(), "_NotAnInt"),
    ],
    ids=[
        "float",
        "zero-float",
        "str",
        "decimal",
        "str-subclass",
        "object",
    ],
)
def test_an_outbound_bigint_refuses_a_non_int_resolver_value(raw_value: object, kind: str) -> None:
    """A resolver value that is no ``int`` is refused, never truncated or coerced to a decimal string.

    The serializer reads the value's real class, so a float is not truncated through
    ``str(float)`` and a numeric ``str`` (or a ``str`` subclass) is not passed through.
    """
    assert _bigint_refusal(raw_value) == [(["value"], f"BigInt cannot serialize {kind}")]


class _HostileInt(int):
    """An ``int`` subclass whose conversion dunders raise or forge a value."""

    __slots__ = ()

    @override
    def __int__(self) -> int:
        raise RuntimeError("int exploded")

    @override
    def __repr__(self) -> str:
        raise RuntimeError("repr exploded")

    @override
    def __str__(self) -> str:
        return "forged"


class _HexInt(int):
    """An ``int`` subclass that renders itself in hexadecimal."""

    __slots__ = ()

    @override
    def __repr__(self) -> str:
        return hex(self)

    @override
    def __str__(self) -> str:
        return hex(self)


@pytest.mark.parametrize(
    ("raw_value", "wire"),
    [(_HostileInt(7), "7"), (_HexInt(255), "255")],
    ids=["hostile-dunders", "hex-repr"],
)
def test_an_outbound_bigint_int_subclass_serializes_its_canonical_decimal(
    raw_value: int,
    wire: str,
) -> None:
    """An ``int`` subclass's dunders can neither forge nor break the canonical decimal wire value."""

    @strawberry.type
    class Query:
        @strawberry.field
        def value(self) -> BigInt:
            return BigInt(raw_value)

    schema = DjangoSchema(query=Query, config=strawberry_config())
    assert _post(schema, "{ value }") == {"data": {"value": wire}}


def test_a_consumer_can_publish_both_path_bearing_output_shapes() -> None:
    """Both opt-in output objects publish their full fields and the same security warning."""

    class PathSpecimen(DjangoType):
        class Meta:
            model = scalar_models.MediaSpecimen
            fields = ("attachment", "image")
            filesystem_path_fields = ("attachment", "image")

    @strawberry.type
    class Query:
        @strawberry.field
        def specimen(self) -> PathSpecimen | None:
            return None

    finalize_django_types()
    schema = DjangoSchema(query=Query, config=strawberry_config())
    payload = _post(
        schema,
        """
        {
          file: __type(name: "DjangoFilePathType") { fields { name description } }
          image: __type(name: "DjangoImagePathType") { fields { name description } }
        }
        """,
    )
    assert "errors" not in payload, payload
    file_fields = {
        json_str(field, "name"): field for field in json_list(payload, "data", "file", "fields")
    }
    image_fields = {
        json_str(field, "name"): field for field in json_list(payload, "data", "image", "fields")
    }
    assert set(file_fields) == {
        "name",
        "size",
        "url",
        "path",
    }
    assert set(image_fields) == {
        "name",
        "size",
        "url",
        "path",
        "width",
        "height",
    }
    description = json_str(file_fields["path"], "description")
    assert description == json_str(image_fields["path"], "description")
    assert "SECURITY" in description
    assert "filesystem_path_fields" in description


def test_a_nullable_empty_label_choice_reads_null_blank_and_a_declared_member() -> None:
    """The empty-option label is not an enum value; null, BLANK and good stay distinct on the wire."""
    model = _choice_model(_EMPTY_LABEL_CHOICES, blank=True)
    schema = _choice_schema(model, [None, "", "good"])
    payload = _post(
        schema,
        '{ owners { status } __type(name: "FixtureTypeStatusEnum") { enumValues { name } } }',
    )
    assert payload == {
        "data": {
            "owners": [{"status": None}, {"status": "BLANK"}, {"status": "good"}],
            "__type": {"enumValues": [{"name": "BLANK"}, {"name": "good"}, {"name": "worn"}]},
        },
    }


def _post_nullable_choice_write(wire: str | None) -> tuple[JSONObject, list[object]]:
    """Create one row through a nullable empty-label choice column; return payload and stored values."""
    owner_model = _choice_model(_EMPTY_LABEL_CHOICES, blank=True)

    class NullableChoiceType(DjangoType):
        class Meta:
            model = owner_model
            fields = ("id", "status")
            primary = True

    class CreateNullableChoice(DjangoMutation):
        class Meta:
            model = owner_model
            operation = "create"
            fields = ("status",)
            permission_classes = []

    @strawberry.type
    class Mutation:
        create_owner = DjangoMutationField(CreateNullableChoice)

    finalize_django_types()
    assert registry.get(owner_model) is NullableChoiceType
    schema = DjangoSchema(query=PingQuery, mutation=Mutation, config=strawberry_config())
    document = """
    mutation ($status: NullableChoiceTypeStatusEnum) {
      createOwner(data: { status: $status }) {
        result { status }
        errors { field messages }
      }
    }
    """
    with model_tables(owner_model):
        payload = _post(schema, document, variables={"status": wire})
        stored = [read_attr(row, "status") for row in owner_model._default_manager.all()]
    return payload, stored


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize(
    ("wire", "stored"),
    [(None, None), ("BLANK", ""), ("good", "good")],
    ids=["null", "blank", "declared-member"],
)
def test_a_nullable_empty_label_choice_write_preserves_the_three_stored_values(
    wire: str | None,
    stored: str | None,
) -> None:
    """Valid nullable, blank and member values each persist exactly one row holding that value.

    The ``null`` row is the explicit ``null`` that
    ``django_strawberry_framework/mutations/resolvers.py::_explicit_null_error`` leaves
    alone on a ``null=True`` column and stores. The empty-option spelling is refused by
    ``test_a_nullable_empty_label_choice_write_refuses_the_empty_option_spelling``.
    """
    payload, rows = _post_nullable_choice_write(wire)
    assert payload == {"data": {"createOwner": {"result": {"status": wire}, "errors": []}}}
    assert rows == [stored]


@pytest.mark.django_db(transaction=True)
def test_a_nullable_empty_label_choice_write_refuses_the_empty_option_spelling() -> None:
    """``_None`` names no enum member: variable coercion refuses it and no row is stored."""
    payload, rows = _post_nullable_choice_write("_None")
    assert payload == {
        "data": None,
        "errors": [
            {
                "message": (
                    "Variable '$status' has invalid value: Value '_None' does not exist in "
                    "'NullableChoiceTypeStatusEnum' enum."
                ),
                "locations": [{"line": 2, "column": 15}],
            },
        ],
    }, payload
    assert rows == []


_CHOICE_CASES: dict[str, tuple[list[tuple[str | None, str]], list[str]]] = {
    "graphql-reserved": (
        [
            ("true", "True"),
            ("false", "False"),
            ("null", "Null"),
            ("caf\u00e9", "Cafe"),
            ("__private", "Private"),
            ("active", "Active"),
        ],
        [
            "MEMBER_true",
            "MEMBER_false",
            "MEMBER_null",
            "caf_",
            "MEMBER___private",
            "active",
        ],
    ),
    "graphql-literal-case": (
        [
            ("NULL", "Upper null"),
            ("TRUE", "Upper true"),
            ("FALSE", "Upper false"),
            ("Null", "Title null"),
            ("True", "Python keyword"),
            ("false", "Literal false"),
        ],
        [
            "NULL",
            "TRUE",
            "FALSE",
            "Null",
            "_True",
            "MEMBER_false",
        ],
    ),
    "python-reserved": (
        [
            ("-x-", "Dash X"),
            ("mro", "Method Resolution Order"),
            ("_ignore_", "Ignore Directive"),
            ("_FixtureTypeStatusEnum__hidden", "Private Namespace"),
            ("active", "Active"),
        ],
        [
            "MEMBER__x_",
            "MEMBER_mro",
            "MEMBER__ignore_",
            "MEMBER__FixtureTypeStatusEnum__hidden",
            "active",
        ],
    ),
}


@pytest.mark.parametrize("case", ["graphql-reserved", "graphql-literal-case", "python-reserved"])
def test_reserved_choice_values_publish_and_serialize_all_members(case: str) -> None:
    """Reserved values survive as safe distinct members, while an ordinary value stays unchanged.

    Only the exact lower-case ``true`` / ``false`` / ``null`` are reserved by GraphQL;
    another casing publishes bare beside them, and ``True`` keeps the Python-keyword ``_``.
    """
    choices, names = _CHOICE_CASES[case]
    model = _choice_model(choices)
    schema = _choice_schema(model, [value for value, _label in choices])
    payload = _post(
        schema,
        '{ owners { status } __type(name: "FixtureTypeStatusEnum") { enumValues { name } } }',
    )
    assert payload == {
        "data": {
            "owners": [{"status": name} for name in names],
            "__type": {"enumValues": [{"name": name} for name in names]},
        },
    }


def _no_rows() -> list[models.Model]:
    """An empty root list: the override rows read only the published types."""
    return []


_OVERRIDE_FIELD_TYPES = """
{
  shelf: __type(name: "ShelfConditionHolder") {
    fields { name type { kind name ofType { kind name } } }
  }
  carrier: __type(name: "FixtureType") {
    fields { name type { kind name ofType { kind name } } }
  }
  shelfEnum: __type(name: "ShelfConditionHolderConditionEnum") { enumValues { name } }
  carrierEnum: __type(name: "FixtureTypeStatusEnum") { enumValues { name } }
}
"""


def _override_field_types(
    carrier_model: type[models.Model],
    *,
    shelf_meta: Mapping[str, object],
    carrier_meta: Mapping[str, object],
) -> JSONObject:
    """Publish a non-null and a nullable choice column under ``Meta`` overrides; read both back.

    ``Shelf.condition`` is fakeshop's non-null choice column; the carrier's ``status``
    is the nullable one. Returns each field's introspected type and each enum's members.
    """
    registry.clear()
    shelf_type = make_django_type(
        "ShelfConditionHolder",
        library_models.Shelf,
        ("condition",),
        node=False,
        meta_extra=shelf_meta,
    )
    carrier_type = make_django_type(
        "FixtureType",
        carrier_model,
        ("status",),
        node=False,
        meta_extra=carrier_meta,
    )

    @strawberry.type
    class Query:
        shelves: list[models.Model] = strawberry.field(
            resolver=_no_rows,
            graphql_type=list[shelf_type],
        )
        carriers: list[models.Model] = strawberry.field(
            resolver=_no_rows,
            graphql_type=list[carrier_type],
        )

    finalize_django_types()
    payload = _post(DjangoSchema(query=Query, config=strawberry_config()), _OVERRIDE_FIELD_TYPES)
    assert "errors" not in payload, payload
    (condition,) = json_list(payload, "data", "shelf", "fields")
    (status,) = json_list(payload, "data", "carrier", "fields")
    return {
        "condition": json_at(condition, "type"),
        "status": json_at(status, "type"),
        "shelfEnum": json_at(payload, "data", "shelfEnum"),
        "carrierEnum": json_at(payload, "data", "carrierEnum"),
    }


_SHELF_CONDITION_ENUM = {"kind": "ENUM", "name": "ShelfConditionHolderConditionEnum"}
_CARRIER_STATUS_ENUM = {"kind": "ENUM", "name": "FixtureTypeStatusEnum"}
_OVERRIDE_ENUM_MEMBERS = {
    "shelfEnum": {
        "enumValues": [
            {"name": "BLANK"},
            {"name": "good"},
            {"name": "worn"},
            {"name": "damaged"},
        ],
    },
    "carrierEnum": {"enumValues": [{"name": "BLANK"}, {"name": "good"}, {"name": "worn"}]},
}


@pytest.mark.parametrize(
    ("shelf_meta", "carrier_meta", "expected"),
    [
        pytest.param(
            {"nullable_overrides": ("condition",)},
            {},
            {
                "condition": {**_SHELF_CONDITION_ENUM, "ofType": None},
                "status": {**_CARRIER_STATUS_ENUM, "ofType": None},
            },
            id="nullable-widens-the-non-null-choice",
        ),
        pytest.param(
            {},
            {"required_overrides": ("status",)},
            {
                "condition": {"kind": "NON_NULL", "name": None, "ofType": _SHELF_CONDITION_ENUM},
                "status": {"kind": "NON_NULL", "name": None, "ofType": _CARRIER_STATUS_ENUM},
            },
            id="required-narrows-the-nullable-choice",
        ),
    ],
)
def test_a_nullability_override_flips_only_the_choice_enums_wrapper(
    shelf_meta: Mapping[str, object],
    carrier_meta: Mapping[str, object],
    expected: JSONObject,
) -> None:
    """``Meta.nullable_overrides`` / ``required_overrides`` flip a choice field's enum nullability.

    Widening runs after choice substitution, so the overridden field keeps the same
    generated enum, with its members untouched, and only the ``NON_NULL`` wrapper moves.
    """
    published = _override_field_types(
        _choice_model(_EMPTY_LABEL_CHOICES, blank=True),
        shelf_meta=shelf_meta,
        carrier_meta=carrier_meta,
    )
    assert published == {**expected, **_OVERRIDE_ENUM_MEMBERS}


def test_redundant_nullability_overrides_leave_choice_fields_unchanged() -> None:
    """An override already in its target direction is accepted and publishes the undeclared shape."""
    carrier_model = _choice_model(_EMPTY_LABEL_CHOICES, blank=True)
    undeclared = _override_field_types(carrier_model, shelf_meta={}, carrier_meta={})
    assert undeclared == {
        "condition": {"kind": "NON_NULL", "name": None, "ofType": _SHELF_CONDITION_ENUM},
        "status": {**_CARRIER_STATUS_ENUM, "ofType": None},
        **_OVERRIDE_ENUM_MEMBERS,
    }
    redundant = _override_field_types(
        carrier_model,
        shelf_meta={"required_overrides": ("condition",)},
        carrier_meta={"nullable_overrides": ("status",)},
    )
    assert redundant == undeclared


def _post_literal_choice_write(literal: str) -> tuple[JSONObject, list[object]]:
    """Create one row through the literal-cased choice column; return payload and stored values."""
    owner_model = _choice_model(_CHOICE_CASES["graphql-literal-case"][0])

    class LiteralChoiceType(DjangoType):
        class Meta:
            model = owner_model
            fields = ("id", "status")
            primary = True

    class CreateLiteralChoice(DjangoMutation):
        class Meta:
            model = owner_model
            operation = "create"
            fields = ("status",)
            permission_classes = []

    @strawberry.type
    class Mutation:
        create_owner = DjangoMutationField(CreateLiteralChoice)

    finalize_django_types()
    assert registry.get(owner_model) is LiteralChoiceType
    schema = DjangoSchema(query=PingQuery, mutation=Mutation, config=strawberry_config())
    document = (
        "mutation { createOwner(data: { status: "
        + literal
        + " }) { result { status } errors { field messages } } }"
    )
    with model_tables(owner_model):
        payload = _post(schema, document)
        stored = [read_attr(row, "status") for row in owner_model._default_manager.all()]
    return payload, stored


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize(
    ("literal", "stored"),
    [("NULL", "NULL"), ("Null", "Null"), ("MEMBER_false", "false")],
    ids=["upper-case-literal", "title-case-literal", "prefixed-reserved-literal"],
)
def test_a_literal_cased_choice_member_writes_its_stored_value(literal: str, stored: str) -> None:
    """A bare ``NULL`` / ``Null`` enum literal parses as its member and stores that value.

    Only the lower-case reserved value keeps the ``MEMBER_`` spelling on input; the
    prefixed ordinary spelling is refused by
    ``test_a_prefixed_ordinary_choice_literal_names_no_member_and_writes_nothing``.
    """
    payload, rows = _post_literal_choice_write(literal)
    assert payload == {
        "data": {"createOwner": {"result": {"status": literal}, "errors": []}},
    }, payload
    assert rows == [stored]


@pytest.mark.django_db(transaction=True)
def test_a_prefixed_ordinary_choice_literal_names_no_member_and_writes_nothing() -> None:
    """``MEMBER_NULL`` names no member, so the request fails validation and writes nothing."""
    payload, rows = _post_literal_choice_write("MEMBER_NULL")
    assert payload == {
        "data": None,
        "errors": [
            {
                "message": (
                    "Value 'MEMBER_NULL' does not exist in 'LiteralChoiceTypeStatusEnum' enum. "
                    "Did you mean the enum value 'MEMBER_false'?"
                ),
                "locations": [{"line": 1, "column": 40}],
            },
        ],
    }, payload
    assert rows == []


def _container_field(kind: str, *, nullable: bool) -> models.Field[object, object]:
    module = require_instance(
        object_result(pytest.importorskip, "django.contrib.postgres.fields", exc_type=ImportError),
        ModuleType,
    )
    constructor = read_attr(module, "ArrayField" if kind == "array" else "HStoreField")
    assert callable(constructor)
    if kind == "array":
        integer_field: models.IntegerField[float | int | str | Combinable, int] = (
            models.IntegerField()
        )
        field = object_result(constructor, integer_field, null=nullable)
    else:
        field = object_result(constructor, null=nullable)
    return require(field, is_concrete_field)


def _container_model(field: models.Field[object, object]) -> type[models.Model]:
    class ContainerCarrier(models.Model):
        value = field

        class Meta:
            app_label = "scalars"
            managed = False

        @override
        def __str__(self) -> str:
            return "container"

    return ContainerCarrier


def _container_schema(model: type[models.Model], payload: object) -> DjangoSchema:
    type_cls = make_django_type("ContainerType", model, ("value",), node=False)

    def _owner() -> models.Model:
        return model(value=payload)

    @strawberry.type
    class Query:
        owner: models.Model = strawberry.field(resolver=_owner, graphql_type=type_cls)

    finalize_django_types()
    return DjangoSchema(query=Query, config=strawberry_config())


_CONTAINER_QUERY = """
{
  owner { value }
  __type(name: "ContainerType") {
    fields {
      name
      type {
        kind name
        ofType {
          kind name
          ofType {
            kind name
            ofType {
              kind name
              ofType { kind name }
            }
          }
        }
      }
    }
  }
}
"""


_INT_ARRAY: JSONObject = {
    "kind": "LIST",
    "name": None,
    "ofType": {
        "kind": "NON_NULL",
        "name": None,
        "ofType": {"kind": "SCALAR", "name": "Int", "ofType": None},
    },
}
_JSON_SCALAR: JSONObject = {"kind": "SCALAR", "name": "JSON", "ofType": None}


def _non_null(of_type: JSONObject) -> JSONObject:
    return {"kind": "NON_NULL", "name": None, "ofType": of_type}


@pytest.mark.parametrize(
    ("nullable", "payload", "expected_type"),
    [
        (False, [1, 2, 3], _non_null(_INT_ARRAY)),
        (False, [], _non_null(_INT_ARRAY)),
        (True, None, _INT_ARRAY),
    ],
    ids=["integer-members", "empty-list", "nullable-outer"],
)
def test_real_array_field_publishes_and_serializes_its_integer_element_type(
    *,
    nullable: bool,
    payload: list[int] | None,
    expected_type: JSONObject,
) -> None:
    """Real ArrayField publishes each wrapper and preserves integer members, [] and outer null."""
    model = _container_model(_container_field("array", nullable=nullable))
    schema = _container_schema(model, payload)
    result = _post(schema, _CONTAINER_QUERY)
    assert result == {
        "data": {
            "owner": {"value": payload},
            "__type": {"fields": [{"name": "value", "type": expected_type}]},
        },
    }


@pytest.mark.parametrize(
    ("nullable", "payload", "expected_type"),
    [
        (False, {"k1": "v1"}, _non_null(_JSON_SCALAR)),
        (False, {"k1": "v", "k2": None}, _non_null(_JSON_SCALAR)),
        (False, {}, _non_null(_JSON_SCALAR)),
        (True, None, _JSON_SCALAR),
    ],
    ids=[
        "string-values",
        "null-member",
        "empty-map",
        "nullable-outer",
    ],
)
def test_real_hstore_field_publishes_json_and_preserves_each_member(
    *,
    nullable: bool,
    payload: dict[str, str | None] | None,
    expected_type: JSONObject,
) -> None:
    """Real HStoreField publishes JSON and preserves string/null members, empty maps and outer null."""
    model = _container_model(_container_field("hstore", nullable=nullable))
    schema = _container_schema(model, payload)
    result = _post(schema, _CONTAINER_QUERY)
    assert result == {
        "data": {
            "owner": {"value": payload},
            "__type": {"fields": [{"name": "value", "type": expected_type}]},
        },
    }


_CHOICE_FILTER_LOOKUPS = (
    ("exact", "exact", ("",)),
    ("iexact", "iExact", ("",)),
    ("lte", "lte", ("",)),
    ("lt", "lt", ()),
    ("gt", "gt", ("good", "worn")),
    ("gte", "gte", ("", "good", "worn")),
    ("contains", "contains", ("", "good", "worn")),
    ("icontains", "iContains", ("", "good", "worn")),
    ("startswith", "startsWith", ("", "good", "worn")),
    ("istartswith", "iStartsWith", ("", "good", "worn")),
    ("endswith", "endsWith", ("", "good", "worn")),
    ("iendswith", "iEndsWith", ("", "good", "worn")),
    ("regex", "regex", ("", "good", "worn")),
    ("iregex", "iRegex", ("", "good", "worn")),
)


def _filtered_choice_schema(owner_model: type[models.Model], lookups: list[str]) -> DjangoSchema:
    class ChoiceOwnerFilter(FilterSet):
        class Meta:
            model = owner_model
            fields = {"status": lookups}

    owner_type = make_django_type(
        "FilteredChoiceOwner",
        owner_model,
        ("status",),
        node=False,
        meta_extra={"filterset_class": ChoiceOwnerFilter},
    )

    @strawberry.type
    class Query:
        def _owners(
            self,
            info: strawberry.Info[object, object],
            where: Annotated[
                FilterInput[ChoiceOwnerFilter] | None,
                strawberry.argument(name="filter"),
            ] = None,
        ) -> models.QuerySet[models.Model]:
            return ChoiceOwnerFilter.apply_sync(
                where,
                owner_model._default_manager.order_by("pk"),
                info,
            )

        owners: models.QuerySet[models.Model] = strawberry.field(
            resolver=_owners,
            graphql_type=list[owner_type],
        )

        def _raw_owners(self, value: str) -> models.QuerySet[models.Model]:
            form_key = ChoiceOwnerFilter.get_filter_name("status", lookups[0])
            return ChoiceOwnerFilter(
                data={form_key: value},
                queryset=owner_model._default_manager.order_by("pk"),
            ).qs

        raw_owners: models.QuerySet[models.Model] = strawberry.field(
            resolver=_raw_owners,
            graphql_type=list[owner_type],
        )

    finalize_django_types()
    return DjangoSchema(query=Query, config=strawberry_config())


def _choice_filter_types(
    schema: DjangoSchema,
    wire_lookup: str,
    *,
    head: str = "status",
) -> tuple[str, GraphQLEnumType]:
    query = schema._schema.query_type
    assert query is not None
    where = get_named_type(graphql_type_of(graphql_fields(query)["owners"].args["filter"]))
    assert isinstance(where, GraphQLInputObjectType)
    status = get_named_type(graphql_type_of(graphql_input_fields(where)[head]))
    assert isinstance(status, GraphQLInputObjectType)
    member = get_named_type(graphql_type_of(graphql_input_fields(status)[wire_lookup]))
    assert isinstance(member, GraphQLEnumType)
    return where.name, member


def _filter_choices(schema: DjangoSchema, where_type: str, where: JSONObject) -> JSONObject:
    return _post(
        schema,
        f"query($where: {where_type}!) {{ owners(filter: $where) {{ status }} }}",
        variables={"where": where},
    )


def _choice_members_payload(
    enum_type: GraphQLEnumType,
    values: Sequence[object],
    *,
    root: str = "owners",
) -> JSONObject:
    return {
        "data": {
            root: [
                {"status": None if value is None else enum_type.serialize(value)}
                for value in values
            ],
        },
    }


def _store_choice_values(owner_model: type[models.Model], values: Sequence[object]) -> None:
    for value in values:
        owner_model._default_manager.create(status=value)


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize(
    ("lookup", "wire_lookup", "expected"),
    _CHOICE_FILTER_LOOKUPS,
    ids=[case[0] for case in _CHOICE_FILTER_LOOKUPS],
)
def test_a_blank_enum_member_applies_its_predicate_and_excludes_null_on_every_text_lookup(
    lookup: str,
    wire_lookup: str,
    expected: tuple[str, ...],
) -> None:
    """BLANK applies the chosen lookup to an empty string; the NULL row distinguishes it from omission."""
    model = _choice_model(_EMPTY_LABEL_CHOICES, blank=True)
    schema = _filtered_choice_schema(model, [lookup])
    where_type, enum_type = _choice_filter_types(schema, wire_lookup)
    with model_tables(model):
        _store_choice_values(
            model,
            [
                "",
                "good",
                "worn",
                None,
            ],
        )
        assert _filter_choices(schema, where_type, {}) == _choice_members_payload(
            enum_type,
            [
                "",
                "good",
                "worn",
                None,
            ],
        )
        assert _filter_choices(
            schema,
            where_type,
            {"status": {wire_lookup: enum_type.serialize("")}},
        ) == _choice_members_payload(enum_type, list(expected))


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize(
    ("lookup", "wire_lookup"),
    [("exact", "exact"), ("iexact", "iExact")],
    ids=["exact", "i-exact"],
)
def test_a_null_spelled_enum_member_selects_the_literal_value_instead_of_sql_null(
    lookup: str,
    wire_lookup: str,
) -> None:
    """The enum's literal null spelling selects that stored text while the SQL NULL row stays out."""
    model = _choice_model([("null", "Null"), ("other", "Other")])
    schema = _filtered_choice_schema(model, [lookup])
    where_type, enum_type = _choice_filter_types(schema, wire_lookup)
    with model_tables(model):
        _store_choice_values(model, [None, "null", "other"])
        assert _filter_choices(schema, where_type, {}) == _choice_members_payload(
            enum_type,
            [None, "null", "other"],
        )
        assert _filter_choices(
            schema,
            where_type,
            {"status": {wire_lookup: enum_type.serialize("null")}},
        ) == _choice_members_payload(enum_type, ["null"])


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize(
    ("lookup", "wire_lookup"),
    [("exact", "exact"), ("iexact", "iExact")],
    ids=["exact", "i-exact"],
)
def test_a_padded_enum_member_selects_its_untrimmed_value_over_the_trimmed_decoy(
    lookup: str,
    wire_lookup: str,
) -> None:
    """A whitespace-bearing enum member selects its complete stored value, never its stripped decoy."""
    model = _choice_model([(" padded ", "Padded"), ("padded", "Trimmed")])
    schema = _filtered_choice_schema(model, [lookup])
    where_type, enum_type = _choice_filter_types(schema, wire_lookup)
    with model_tables(model):
        _store_choice_values(model, [None, " padded ", "padded"])
        assert _filter_choices(schema, where_type, {}) == _choice_members_payload(
            enum_type,
            [None, " padded ", "padded"],
        )
        assert _filter_choices(
            schema,
            where_type,
            {"status": {wire_lookup: enum_type.serialize(" padded ")}},
        ) == _choice_members_payload(enum_type, [" padded "])


def _raw_filter_choices(schema: DjangoSchema, value: str) -> JSONObject:
    return _post(
        schema,
        "query($value: String!) { rawOwners(value: $value) { status } }",
        variables={"value": value},
    )


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize(
    ("lookup", "wire_lookup"),
    [(lookup, wire) for lookup, wire, _expected in _CHOICE_FILTER_LOOKUPS],
    ids=[case[0] for case in _CHOICE_FILTER_LOOKUPS],
)
def test_a_raw_empty_form_string_keeps_the_upstream_skip_on_every_text_choice_lookup(
    lookup: str,
    wire_lookup: str,
) -> None:
    """A consumer String argument keeps raw empty form data distinct from the BLANK enum member."""
    model = _choice_model(_EMPTY_LABEL_CHOICES, blank=True)
    schema = _filtered_choice_schema(model, [lookup])
    _where_type, enum_type = _choice_filter_types(schema, wire_lookup)
    with model_tables(model):
        _store_choice_values(
            model,
            [
                "",
                "good",
                "worn",
                None,
            ],
        )
        assert _raw_filter_choices(schema, "") == _choice_members_payload(
            enum_type,
            [
                "",
                "good",
                "worn",
                None,
            ],
            root="rawOwners",
        )


@pytest.mark.django_db(transaction=True)
def test_a_raw_null_form_string_keeps_the_upstream_null_choice_meaning() -> None:
    """A consumer's raw null sentinel selects SQL NULL while the literal text remains a decoy."""
    model = _choice_model([("null", "Null"), ("other", "Other")])
    schema = _filtered_choice_schema(model, ["exact"])
    _where_type, enum_type = _choice_filter_types(schema, "exact")
    with model_tables(model):
        _store_choice_values(model, [None, "null", "other"])
        assert _raw_filter_choices(schema, "other") == _choice_members_payload(
            enum_type,
            ["other"],
            root="rawOwners",
        )
        assert _raw_filter_choices(schema, "null") == _choice_members_payload(
            enum_type,
            [None],
            root="rawOwners",
        )


@pytest.mark.django_db(transaction=True)
def test_a_raw_text_choice_pattern_accepts_text_outside_the_enum_members() -> None:
    """A consumer String argument can search a choice column by a partial raw form value."""
    model = _choice_model(_EMPTY_LABEL_CHOICES, blank=True)
    schema = _filtered_choice_schema(model, ["icontains"])
    _where_type, enum_type = _choice_filter_types(schema, "iContains")
    with model_tables(model):
        _store_choice_values(model, [None, "good", "worn"])
        assert _raw_filter_choices(schema, "wo") == _choice_members_payload(
            enum_type,
            ["worn"],
            root="rawOwners",
        )


@pytest.mark.django_db(transaction=True)
def test_a_raw_empty_integer_choice_argument_keeps_the_unfiltered_rows() -> None:
    """An empty raw String skips an integer-choice predicate instead of binding an empty integer."""

    class IntegerChoiceCarrier(models.Model):
        status: "models.IntegerField[float | int | str | Combinable | None, int | None]" = (
            models.IntegerField(
                choices=[(1, "Low"), (2, "High")],
                blank=True,
                null=True,
            )
        )

        class Meta:
            app_label = "scalars"
            managed = False
            db_table = "converter_integer_choice_carrier"

        @override
        def __str__(self) -> str:
            return str(self.status)

    schema = _filtered_choice_schema(IntegerChoiceCarrier, ["exact"])
    _where_type, enum_type = _choice_filter_types(schema, "exact")
    with model_tables(IntegerChoiceCarrier):
        _store_choice_values(IntegerChoiceCarrier, [1, 2, None])
        assert _raw_filter_choices(schema, "1") == _choice_members_payload(
            enum_type,
            [1],
            root="rawOwners",
        )
        assert _raw_filter_choices(schema, "") == _choice_members_payload(
            enum_type,
            [1, 2, None],
            root="rawOwners",
        )


@pytest.mark.django_db
def test_a_to_many_blank_choice_search_uses_exists_without_duplicating_its_parent(
    record_compiled_sql: RecordCompiledSql,
) -> None:
    """The generated choice leaf constrains the parent through one EXISTS and keeps its multiplicity."""
    blank = library_models.Branch.objects.create(name="blank")
    graded = library_models.Branch.objects.create(name="graded")
    library_models.Branch.objects.create(name="empty")
    library_models.Shelf.objects.create(code="b1", branch=blank)
    library_models.Shelf.objects.create(code="b2", branch=blank)
    library_models.Shelf.objects.create(code="g", branch=graded, condition="good")

    class BranchConditionFilter(FilterSet):
        class Meta:
            model = library_models.Branch
            fields = {"shelves__condition": ["iexact"]}

    class BranchChoiceOwner(DjangoType):
        class Meta:
            model = library_models.Branch
            fields = ("name",)
            filterset_class = BranchConditionFilter

    @strawberry.type
    class Query:
        def _owners(
            self,
            info: strawberry.Info[object, object],
            where: Annotated[
                FilterInput[BranchConditionFilter],
                strawberry.argument(name="filter"),
            ],
        ) -> models.QuerySet[library_models.Branch]:
            return BranchConditionFilter.apply_sync(
                where,
                library_models.Branch.objects.order_by("pk"),
                info,
            )

        owners: models.QuerySet[library_models.Branch] = strawberry.field(
            resolver=_owners,
            graphql_type=list[BranchChoiceOwner],
        )

    finalize_django_types()
    schema = DjangoSchema(query=Query, config=strawberry_config())
    where_type, enum_type = _choice_filter_types(schema, "iExact", head="shelvesCondition")
    sql = record_compiled_sql()
    assert _post(
        schema,
        f"query($where: {where_type}!) {{ owners(filter: $where) {{ name }} }}",
        variables={"where": {"shelvesCondition": {"iExact": enum_type.serialize("")}}},
    ) == {"data": {"owners": [{"name": "blank"}]}}
    roots = [statement for statement in sql if 'FROM "library_branch"' in statement]
    assert len(roots) == 1, sql
    assert roots[0].upper().count("EXISTS") == 1, roots
    assert "DISTINCT" not in roots[0].upper(), roots

"""Live HTTP serializer tests for save errors, runtime-only fields and post-save conflicts.

The save errors include the database's ``NOT NULL`` refusal of a ``blank=True, null=False``
column: named as its input field where the refused save wrote the column, the ``"__all__"``
envelope otherwise. A many-to-many id names its row by the key's value, however it is spelled.
"""

from __future__ import annotations

import datetime
import decimal
import threading
from collections.abc import Callable, Iterator, Mapping
from typing import TYPE_CHECKING, NewType, NoReturn

import django
import pytest
import strawberry
from apps.library.models import Genre
from apps.products import models as product_models
from apps.products.services import seed_data
from django.core.exceptions import ValidationError as DjangoValidationError
from django.db import IntegrityError, connection, models
from django.db.models import Model
from django.db.models.signals import pre_save
from django.test.utils import CaptureQueriesContext
from graphql_client import (
    JSONObject,
    SchemaMount,
    json_list,
    json_object,
    json_str,
)
from rest_framework import serializers
from strawberry import relay
from typing_extensions import override

from django_strawberry_framework import (
    DjangoMutationField,
    DjangoOptimizerExtension,
    DjangoSchema,
    DjangoType,
    ErrorPolicy,
    NestedSerializerConfig,
    SerializerMutation,
    finalize_django_types,
    strawberry_config,
)
from django_strawberry_framework.rest_framework import serializer_converter
from django_strawberry_framework.rest_framework.accessors import (
    base_fields,
    bound_fields,
    validated_data_of,
)
from django_strawberry_framework.rest_framework.serializer_converter import (
    SerializerFieldConversion,
    register_serializer_field_converter,
)
from django_strawberry_framework.testing.relay import global_id_for
from django_strawberry_framework.utils._narrowing import dict_of
from django_strawberry_framework.utils.typing import call_forwarded
from tests._catalog_data import categories_from_seed, items_from_seed
from tests._idioms import (
    ModelSerializerBase,
    PingQuery,
    declare_django_type,
    is_object_dict,
    is_object_list,
    model_tables,
    run_capturing,
    saved_pk,
)

if TYPE_CHECKING:
    from typing import TypeAlias

    from django_strawberry_framework.rest_framework.serializer_converter import (
        DRFField,
        DRFSerializer,
    )

    _PkRelation: TypeAlias = (
        serializers.RelatedField[product_models.Category, product_models.Category, object]
        | serializers.ManyRelatedField
    )

pytestmark = pytest.mark.usefixtures("private_registry")


_MOUNT = SchemaMount(__name__, "graphql-serializer-runtime/")
urlpatterns = _MOUNT.urlpatterns


def _schema(
    serializer_class: type[DRFSerializer],
    *,
    operation: str = "create",
    nested_fields: Mapping[str, NestedSerializerConfig] | None = None,
    expose_errors: bool = False,
) -> tuple[DjangoSchema, type[DjangoType], type[DjangoType]]:
    class CategoryNode(DjangoType):
        class Meta:
            model = product_models.Category
            fields = ("id", "name")
            interfaces = (relay.Node,)

    class ItemNode(DjangoType):
        class Meta:
            model = product_models.Item
            fields = ("id", "name", "category")
            interfaces = (relay.Node,)

    selected_serializer = serializer_class
    selected_operation = operation
    selected_nested = nested_fields

    class Write(SerializerMutation):
        class Meta:
            serializer_class = selected_serializer
            operation = selected_operation
            nested_fields = selected_nested
            permission_classes = []

    @strawberry.type
    class Mutation:
        write = DjangoMutationField(Write)

    finalize_django_types()
    optimizer = DjangoOptimizerExtension()
    schema = DjangoSchema(
        query=PingQuery,
        mutation=Mutation,
        extensions=[lambda: optimizer],
        error_policy=ErrorPolicy(enabled=False) if expose_errors else None,
    )
    return schema, CategoryNode, ItemNode


_post = _MOUNT.payload


def _document(schema: DjangoSchema, *, update: bool = False) -> str:
    """Read the public argument's actual input name before the SQL-observed write request."""
    described = _post(
        schema,
        """
        { __type(name: "Mutation") {
          fields { name args { name type { kind name ofType { kind name } } } }
        } }
    """,
    )
    assert set(described) == {"data"}, described
    (write,) = json_list(described, "data", "__type", "fields")
    assert json_str(write, "name") == "write"
    data_argument = next(
        arg for arg in json_list(write, "args") if json_str(arg, "name") == "data"
    )
    input_name = json_str(data_argument, "type", "ofType", "name")
    definitions = f"$d: {input_name}!" + (", $id: ID!" if update else "")
    arguments = "data: $d" + (", id: $id" if update else "")
    return (
        f"mutation({definitions}){{ write({arguments}){{ node{{ name }} "
        "errors{ field messages codes path } } }"
    )


def _writes(captured: CaptureQueriesContext, model: type[Model]) -> list[str]:
    """Keep only DML on this exact model table, independently of transaction/auth statements."""
    table = connection.ops.quote_name(model._meta.db_table)
    positions = {"INSERT": 2, "UPDATE": 1, "DELETE": 2}
    writes: list[str] = []
    for row in captured.captured_queries:
        words = row["sql"].split()
        table_position = positions.get(words[0])
        if table_position is not None and words[table_position] == table:
            writes.append(row["sql"])
    return writes


def _field_error(field: str, message: str, *, drf: bool = False) -> JSONObject:
    return {
        "field": field,
        "messages": [message],
        "codes": ["invalid"] if drf else [],
        "path": [field],
    }


def _save_serializer(case: str) -> type[ModelSerializerBase[product_models.Item]]:
    if case == "drf":

        class DRFRaisingSerializer(ModelSerializerBase[product_models.Item]):
            class Meta:
                model = product_models.Item
                fields = ("name", "category")

            @override
            def save(self, **kwargs: object) -> NoReturn:
                raise serializers.ValidationError({"name": ["drf save-time"]})

        return DRFRaisingSerializer
    if case == "django":

        class DjangoRaisingSerializer(ModelSerializerBase[product_models.Item]):
            class Meta:
                model = product_models.Item
                fields = ("name", "category")

            @override
            def save(self, **kwargs: object) -> NoReturn:
                raise DjangoValidationError({"name": ["django save-time"]})

        return DjangoRaisingSerializer
    if case == "source-name":

        class RenamedRaisingSerializer(ModelSerializerBase[product_models.Item]):
            full_name = serializers.CharField(source="name")

            class Meta:
                model = product_models.Item
                fields = ("full_name", "category")

            @override
            def save(self, **kwargs: object) -> NoReturn:
                raise DjangoValidationError(
                    {"name": ["bad name"], "description": ["bad description"]},
                )

        return RenamedRaisingSerializer
    if case == "source-relation":

        class RenamedRefRaisingSerializer(ModelSerializerBase[product_models.Item]):
            category_ref: _PkRelation = serializers.PrimaryKeyRelatedField(
                source="category",
                queryset=product_models.Category.objects.all(),
            )

            class Meta:
                model = product_models.Item
                fields = ("name", "category_ref")

            @override
            def save(self, **kwargs: object) -> NoReturn:
                raise DjangoValidationError(
                    {"category": ["on the FK"], "category_id": ["on the column"]},
                )

        return RenamedRefRaisingSerializer
    assert case == "valid"

    class PlainSerializer(ModelSerializerBase[product_models.Item]):
        class Meta:
            model = product_models.Item
            fields = ("name", "category")

    return PlainSerializer


@pytest.mark.django_db
@pytest.mark.parametrize(
    "case",
    [
        "drf",
        "django",
        "source-name",
        "source-relation",
        "valid",
    ],
)
def test_serializer_save_errors_keep_their_family_and_all_source_names(case: str) -> None:
    """Each save exception preserves its messages, codes and source mapping; an ordinary save writes."""
    seed_data(0)
    (category,) = categories_from_seed(("Runtime category", False))
    schema, category_type, _item_type = _schema(_save_serializer(case))
    document = _document(schema)
    name_field = "fullName" if case == "source-name" else "name"
    relation_field = "categoryRefId" if case == "source-relation" else "categoryId"
    with CaptureQueriesContext(connection) as captured:
        payload = _post(
            schema,
            document,
            {
                "d": {
                    name_field: "Written item",
                    relation_field: global_id_for(category_type, category.pk, schema=schema),
                },
            },
        )
    errors: list[JSONObject] = {
        "drf": [_field_error("name", "drf save-time", drf=True)],
        "django": [_field_error("name", "django save-time")],
        "source-name": [
            _field_error("fullName", "bad name"),
            _field_error("description", "bad description"),
        ],
        "source-relation": [
            _field_error("categoryRefId", "on the FK"),
            _field_error("categoryRefId", "on the column"),
        ],
        "valid": [],
    }[case]
    assert payload == {
        "data": {
            "write": {
                "node": {"name": "Written item"} if case == "valid" else None,
                "errors": errors,
            },
        },
    }
    assert list(product_models.Item.objects.values_list("name", "category_id")) == (
        [("Written item", category.pk)] if case == "valid" else []
    )
    assert len(_writes(captured, product_models.Item)) == int(case == "valid")
    assert list(product_models.Category.objects.values_list("name", flat=True)) == [category.name]


@pytest.mark.django_db
@pytest.mark.parametrize("outcome", ["refused", "saved"])
def test_serializer_error_after_a_real_partial_insert_leaves_no_partial_row(outcome: str) -> None:
    """A post-INSERT validation failure rolls back its row; the same consumer can commit a valid save."""
    seed_data(0)
    categories_from_seed()

    class PartialWriteSerializer(ModelSerializerBase[product_models.Category]):
        class Meta:
            model = product_models.Category
            fields = ("name",)

        @override
        def save(self, **kwargs: object) -> product_models.Category:
            if dict_of(validated_data_of(self))["name"] == "Refused category":
                product_models.Category.objects.create(name="Partial side effect")
                raise serializers.ValidationError({"name": ["rejected after a partial write"]})
            return super().save(**kwargs)

    schema, _category_type, _item_type = _schema(PartialWriteSerializer)
    document = _document(schema)
    name = "Refused category" if outcome == "refused" else "Complete category"
    with CaptureQueriesContext(connection) as captured:
        payload = _post(schema, document, {"d": {"name": name}})
    expected: JSONObject = (
        {
            "node": None,
            "errors": [_field_error("name", "rejected after a partial write", drf=True)],
        }
        if outcome == "refused"
        else {"node": {"name": name}, "errors": []}
    )
    assert payload == {"data": {"write": expected}}
    writes = _writes(captured, product_models.Category)
    assert len(writes) == 1, writes
    assert writes[0].lstrip().startswith("INSERT INTO")
    assert ("Partial side effect" in writes[0]) is (outcome == "refused")
    assert list(product_models.Category.objects.values_list("name", flat=True)) == (
        [] if outcome == "refused" else [name]
    )


def _runtime_serializer(
    shape: str,
) -> type[ModelSerializerBase[product_models.Item] | ModelSerializerBase[product_models.Category]]:
    class ContextualAttnameSerializer(ModelSerializerBase[product_models.Item]):
        class Meta:
            model = product_models.Item
            fields = ("name", "category")

        @override
        def get_fields(self) -> dict[str, DRFField]:
            fields = base_fields(super())
            if self.context.get("request") is not None:
                fields["cat"] = serializers.PrimaryKeyRelatedField(
                    source="category_id",
                    read_only=True,
                )
            return fields

    if shape == "root":
        return ContextualAttnameSerializer
    assert shape == "nested"

    class CategoryWithContextualItems(ModelSerializerBase[product_models.Category]):
        items = ContextualAttnameSerializer(many=True)

        class Meta:
            model = product_models.Category
            fields = ("name", "items")

        @override
        def create(self, validated_data: dict[str, object]) -> product_models.Category:
            children = validated_data.pop("items")
            name = validated_data["name"]
            assert isinstance(name, str)
            assert is_object_list(children)
            category = product_models.Category.objects.create(name=name)
            for child in children:
                assert is_object_dict(child)
                child_name = child["name"]
                target = child["category"]
                assert isinstance(child_name, str)
                assert isinstance(target, product_models.Category)
                product_models.Item.objects.create(name=child_name, category=target)
            return category

    return CategoryWithContextualItems


@pytest.mark.django_db
@pytest.mark.parametrize("shape", ["root", "nested"])
def test_runtime_read_only_fk_attname_alias_permits_the_write(shape: str) -> None:
    """A runtime read-only field over the relation's own column leaves the real write alone."""
    seed_data(0)
    (category,) = categories_from_seed(("Existing category", False))
    schema, category_type, _item_type = _schema(
        _runtime_serializer(shape),
        nested_fields={"items": NestedSerializerConfig()} if shape == "nested" else None,
        expose_errors=True,
    )
    document = _document(schema)
    item_data = {
        "name": "Client item",
        "categoryId": global_id_for(category_type, category.pk, schema=schema),
    }
    data = {"name": "Runtime parent", "items": [item_data]} if shape == "nested" else item_data
    with CaptureQueriesContext(connection) as captured:
        payload = _post(schema, document, {"d": data})
    assert payload == {
        "data": {
            "write": {
                "node": {"name": "Runtime parent" if shape == "nested" else "Client item"},
                "errors": [],
            },
        },
    }
    assert list(product_models.Item.objects.values_list("name", "category_id")) == [
        ("Client item", category.pk),
    ]
    assert list(product_models.Category.objects.order_by("pk").values_list("name", flat=True)) == (
        [category.name] if shape == "root" else [category.name, "Runtime parent"]
    )
    assert len(_writes(captured, product_models.Item)) == 1
    assert len(_writes(captured, product_models.Category)) == int(shape == "nested")


@pytest.mark.django_db
@pytest.mark.parametrize("vanishes", [False, True], ids=["kept", "vanished"])
def test_serializer_post_save_disappearance_returns_conflict_and_restores_the_prior_row(
    *,
    vanishes: bool,
) -> None:
    """A vanished saved row produces conflict and rolls back both UPDATE and DELETE; a kept row commits."""
    seed_data(1)
    old, new = categories_from_seed(("Previous category", False), ("Selected category", False))
    (item,) = items_from_seed(old, ("Original item", False))
    product_models.Item.objects.exclude(pk=item.pk).delete()
    product_models.Entry.objects.filter(item=item).delete()

    class DeletingItemSerializer(ModelSerializerBase[product_models.Item]):
        class Meta:
            model = product_models.Item
            fields = ("name", "category")

        @override
        def update(
            self,
            instance: product_models.Item,
            validated_data: dict[str, object],
        ) -> product_models.Item:
            updated = super().update(instance, validated_data)
            if vanishes:
                product_models.Item._base_manager.filter(pk=updated.pk).delete()
            return updated

    schema, category_type, item_type = _schema(DeletingItemSerializer, operation="update")
    document = _document(schema, update=True)
    with CaptureQueriesContext(connection) as captured:
        payload = _post(
            schema,
            document,
            {
                "id": global_id_for(item_type, item.pk, schema=schema),
                "d": {
                    "name": "Changed item",
                    "categoryId": global_id_for(category_type, new.pk, schema=schema),
                },
            },
        )
    expected: JSONObject = (
        {
            "node": None,
            "errors": [
                {
                    "field": "id",
                    "messages": [
                        "The row was changed or removed by a concurrent operation; retry.",
                    ],
                    "codes": ["conflict"],
                    "path": ["id"],
                },
            ],
        }
        if vanishes
        else {"node": {"name": "Changed item"}, "errors": []}
    )
    assert payload == {"data": {"write": expected}}
    item.refresh_from_db()
    assert (item.name, item.category_id) == (
        ("Original item", old.pk) if vanishes else ("Changed item", new.pk)
    )
    assert product_models.Item.objects.count() == 1
    writes = _writes(captured, product_models.Item)
    assert sum(sql.lstrip().startswith("UPDATE") for sql in writes) == 1, writes
    assert sum(sql.lstrip().startswith("DELETE") for sql in writes) == int(vanishes), writes


@pytest.mark.django_db
@pytest.mark.parametrize(
    ("extra", "meta_fields"),
    [
        pytest.param(
            lambda: {"with space": serializers.CharField(source="name", read_only=True)},
            None,
            id="read-only",
        ),
        pytest.param(
            lambda: {"a-b": serializers.CharField(required=False, write_only=True)},
            ("name",),
            id="narrowed-away",
        ),
    ],
)
def test_serializer_field_outside_the_input_may_carry_any_name(
    extra: Callable[[], dict[str, DRFField]],
    meta_fields: tuple[str, ...] | None,
) -> None:
    """Only the kept input set is name-checked: a read-only or narrowed-away field keeps any name.

    Neither ``"with space"`` nor ``"a-b"`` is a Python identifier, yet neither reaches the
    generated input, so the declaration builds, the input publishes ``name`` alone, and a
    real create writes the row.
    """

    class CategoryExtra(ModelSerializerBase[product_models.Category]):
        class Meta:
            model = product_models.Category
            fields = ("name",)

        @override
        def get_fields(self) -> dict[str, DRFField]:
            return {**base_fields(super()), **extra()}

    class CategoryNode(DjangoType):
        class Meta:
            model = product_models.Category
            fields = ("id", "name")
            interfaces = (relay.Node,)

    selected_fields = meta_fields

    class AnyNameOutsideInput(SerializerMutation):
        class Meta:
            serializer_class = CategoryExtra
            operation = "create"
            fields = selected_fields
            permission_classes = []

    @strawberry.type
    class Mutation:
        write = DjangoMutationField(AnyNameOutsideInput)

    del CategoryNode
    finalize_django_types()
    schema = DjangoSchema(query=PingQuery, mutation=Mutation)
    document = _document(schema)
    input_name = document.split("$d: ", 1)[1].split("!", 1)[0]
    described = _post(schema, f'{{ __type(name: "{input_name}") {{ inputFields {{ name }} }} }}')
    assert described == {"data": {"__type": {"inputFields": [{"name": "name"}]}}}

    payload = _post(schema, document, {"d": {"name": "AnyName"}})

    assert payload == {"data": {"write": {"node": {"name": "AnyName"}, "errors": []}}}
    assert list(product_models.Category.objects.values_list("name", flat=True)) == ["AnyName"]


@pytest.fixture
def restore_field_converters() -> Iterator[None]:
    """Restore only this test's converter registrations after public registration calls."""
    snapshot = dict(serializer_converter._SERIALIZER_FIELD_CONVERTERS)
    yield
    serializer_converter._SERIALIZER_FIELD_CONVERTERS.clear()
    serializer_converter._SERIALIZER_FIELD_CONVERTERS.update(snapshot)


@pytest.mark.django_db
@pytest.mark.usefixtures("restore_field_converters")
def test_registered_callable_conversion_publishes_its_return_value_over_http() -> None:
    """A registered callable can also be an instance of the conversion result class."""
    calls: list[DRFField] = []
    validated_codes: list[int] = []

    class CodeField(serializers.IntegerField):
        pass

    class CodeConverter(SerializerFieldConversion):
        def __call__(self, field: DRFField) -> SerializerFieldConversion:
            calls.append(field)
            return SerializerFieldConversion(annotation=int, required=field.required)

    register_serializer_field_converter(CodeField, CodeConverter(annotation=str, required=True))

    class GenreType(DjangoType):
        class Meta:
            model = Genre
            fields = ("name",)

    class GenreSerializer(ModelSerializerBase[Genre]):
        name = serializers.CharField(max_length=1, validators=[])
        code = CodeField(validators=[validated_codes.append])

        class Meta:
            model = Genre
            fields = ("name", "code")

    class Write(SerializerMutation):
        class Meta:
            serializer_class = GenreSerializer
            operation = "create"
            permission_classes = []

    @strawberry.type
    class Mutation:
        write = DjangoMutationField(Write)

    finalize_django_types()
    schema = DjangoSchema(query=PingQuery, mutation=Mutation, types=[GenreType])

    integer = _post(
        schema,
        """
        mutation { write(data: {name: "Invalid", code: 3}) { errors { field } } }
    """,
    )
    assert integer == {"data": {"write": {"errors": [{"field": "name"}]}}}, integer
    assert validated_codes == [3]
    assert calls
    assert all(type(field) is CodeField and field.field_name == "code" for field in calls)


def _code_annotation() -> object:
    """Each call creates a distinct supported scalar annotation with identical printable text."""
    return NewType("Code", str)


def _code_schema(scalar_mode: str, *, narrowed: bool) -> DjangoSchema:
    """Bind two public mutations over one serializer with controlled scalar annotation identity."""
    first_code = _code_annotation()
    OtherCode = NewType("OtherCode", str)
    second_code = {
        "same": first_code,
        "same_name": _code_annotation(),
        "different_name": OtherCode,
    }[scalar_mode]
    assert (repr(first_code) == repr(second_code)) is (scalar_mode != "different_name")
    assert (first_code is second_code) is (scalar_mode == "same")

    class FirstField(serializers.CharField):
        pass

    class SecondField(serializers.CharField):
        pass

    def first_converter(field: DRFField) -> SerializerFieldConversion:
        return SerializerFieldConversion(annotation=first_code, required=field.required)

    def second_converter(field: DRFField) -> SerializerFieldConversion:
        return SerializerFieldConversion(annotation=second_code, required=field.required)

    register_serializer_field_converter(FirstField, first_converter)
    register_serializer_field_converter(SecondField, second_converter)

    class CodeGenreType(DjangoType):
        class Meta:
            model = Genre
            fields = ("id", "name")

    class CodeSerializer(ModelSerializerBase[Genre]):
        code = FirstField()

        class Meta:
            model = Genre
            fields = ("name", "code")

    selected_fields = ("name", "code") if narrowed else None

    class FirstMutation(SerializerMutation):
        class Meta:
            serializer_class = CodeSerializer
            operation = "create"
            fields = selected_fields
            permission_classes = []

    class SecondMutation(SerializerMutation):
        @classmethod
        @override
        def get_serializer_for_schema(cls) -> dict[str, DRFField]:
            class HookSerializer(ModelSerializerBase[Genre]):
                code = SecondField()

                class Meta:
                    model = Genre
                    fields = ("name", "code")

            return dict(bound_fields(HookSerializer()))

        class Meta:
            serializer_class = CodeSerializer
            operation = "create"
            fields = selected_fields
            permission_classes = []

    @strawberry.type
    class Mutation:
        first = DjangoMutationField(FirstMutation)
        second = DjangoMutationField(SecondMutation)

    finalize_django_types()
    scalars = {first_code: strawberry.scalar(name="FirstCode")}
    if second_code is not first_code:
        scalars[second_code] = strawberry.scalar(name="SecondCode")
    return DjangoSchema(
        query=PingQuery,
        mutation=Mutation,
        types=[CodeGenreType],
        config=strawberry_config(extra_scalar_map=scalars),
    )


def _published_code_inputs(payload: JSONObject) -> dict[str, tuple[str, str]]:
    """Each mutation's ``data`` input name and the scalar its ``code`` field publishes."""
    assert "errors" not in payload, payload
    data = json_object(payload, "data")
    inputs: dict[str, tuple[str, str]] = {}
    for mutation in json_list(data, "__schema", "mutationType", "fields"):
        argument = next(
            arg for arg in json_list(mutation, "args") if json_str(arg, "name") == "data"
        )
        input_type = json_object(argument, "type", "ofType")
        code = next(
            f for f in json_list(input_type, "inputFields") if json_str(f, "name") == "code"
        )
        inputs[json_str(mutation, "name")] = (
            json_str(input_type, "name"),
            json_str(code, "type", "ofType", "name"),
        )
    return inputs


@pytest.mark.usefixtures("restore_field_converters")
@pytest.mark.parametrize(
    (
        "scalar_mode",
        "narrowed",
        "second_scalar",
        "shared",
    ),
    [
        pytest.param("same", False, "FirstCode", True, id="same-full"),
        pytest.param("same", True, "FirstCode", True, id="same-narrowed"),
        pytest.param("same_name", False, "SecondCode", False, id="same_name-full"),
        pytest.param("different_name", False, "SecondCode", False, id="different_name-full"),
        pytest.param("different_name", True, "SecondCode", False, id="different_name-narrowed"),
    ],
)
def test_a_serializer_hook_reuses_the_first_input_only_for_the_same_annotation_over_http(
    scalar_mode: str,
    *,
    narrowed: bool,
    second_scalar: str,
    shared: bool,
) -> None:
    """A second mutation reuses the first's input only when its ``code`` annotation is the same.

    A hook converting ``code`` to another annotation, even one printing alike, publishes an
    input of its own carrying its own scalar; the full serializer's input keeps the canonical
    ``CodeSerializerInput`` name and a narrowed one a name of its own.
    """
    schema = _code_schema(scalar_mode, narrowed=narrowed)

    payload = _post(
        schema,
        """
            { __schema { mutationType {
              fields { name args { name type { ofType {
                name inputFields { name type { name ofType { name } } }
              } } } }
            } } }
            """,
    )

    inputs = _published_code_inputs(payload)
    assert (
        inputs["first"][1],
        inputs["second"][1],
        inputs["second"][0] == inputs["first"][0],
        inputs["first"][0] == "CodeSerializerInput",
    ) == (
        "FirstCode",
        second_scalar,
        shared,
        not narrowed,
    ), inputs


class _BlankColumns(Model):
    """Two ``blank=True, null=False`` columns with no default: DRF requires neither field."""

    amount: models.IntegerField[float | int | str, int] = models.IntegerField(blank=True)
    pick: models.IntegerField[float | int | str, int] = models.IntegerField(
        choices=[(1, "One"), (2, "Two")],
        blank=True,
    )

    class Meta:
        app_label = "products"
        managed = False

    @override
    def __str__(self) -> str:
        return "Blank columns"


class _FilledAmount(Model):
    """A row whose ``save()`` stores ``5`` for a missing ``amount``."""

    amount: models.IntegerField[float | int | str, int] = models.IntegerField(blank=True)

    class Meta:
        app_label = "products"
        managed = False

    @override
    def __str__(self) -> str:
        return "Filled amount"

    @override
    def save(self, *args: object, **kwargs: object) -> None:
        if vars(self)["amount"] is None:
            self.amount = 5
        call_forwarded(super().save, args, kwargs)


class _NarrowedSave(Model):
    """A row whose ``save()`` narrows every update to ``update_fields=["label"]``."""

    amount: models.IntegerField[float | int | str, int] = models.IntegerField(blank=True)
    label: models.TextField[str, str] = models.TextField(unique=True)

    class Meta:
        app_label = "products"
        managed = False

    @override
    def __str__(self) -> str:
        return self.label

    @override
    def save(self, *args: object, **kwargs: object) -> None:
        if not self._state.adding:
            kwargs["update_fields"] = ["label"]
        call_forwarded(super().save, args, kwargs)


def _row_serializer(
    row_model: type[Model],
    fields: tuple[str, ...],
    **attrs: object,
) -> type[DRFSerializer]:
    """A ``ModelSerializer`` named ``RowSerializer`` over ``row_model``, declaring ``attrs``."""
    meta = type("Meta", (), {"model": row_model, "fields": fields})
    return type("RowSerializer", (serializers.ModelSerializer,), {**attrs, "Meta": meta})


def _write_row(
    row_model: type[Model],
    serializer: type[DRFSerializer],
    shown: str,
    data: Mapping[str, object],
    row: Model | None = None,
) -> JSONObject:
    """Create a ``row_model`` row from ``data``, or update ``row``, answering its ``shown`` column."""
    selected_operation = "create" if row is None else "update"

    class RowType(DjangoType):
        class Meta:
            model = row_model
            fields = (shown,)

    class Write(SerializerMutation):
        class Meta:
            serializer_class = serializer
            operation = selected_operation
            permission_classes = []

    @strawberry.type
    class Mutation:
        write = DjangoMutationField(Write)

    del RowType
    finalize_django_types()
    selection = f"{{ result {{ {shown} }} errors {{ field messages codes path }} }}"
    schema = DjangoSchema(query=PingQuery, mutation=Mutation)
    if row is None:
        return _post(
            schema,
            f"mutation($d: RowSerializerInput!) {{ write(data: $d) {selection} }}",
            {"d": data},
        )
    return _post(
        schema,
        "mutation($id: ID!, $d: RowSerializerPartialInput!) "
        f"{{ write(id: $id, data: $d) {selection} }}",
        {"id": str(saved_pk(row)), "d": data},
    )


def _row_refused(*errors: JSONObject) -> JSONObject:
    """The payload of a refused ``_write_row``."""
    return {"data": {"write": {"result": None, "errors": list(errors)}}}


def _null_error(field: str) -> JSONObject:
    """The ``null`` error of a column the database refused ``NULL`` in."""
    return {
        "field": field,
        "messages": ["This field cannot be null."],
        "codes": ["null"],
        "path": [field],
    }


#: A database refusal no input field is named for.
_ENVELOPE: JSONObject = {
    "field": "__all__",
    "messages": ["A database constraint was violated."],
    "codes": ["constraint"],
    "path": [],
}


def _nullable_amount() -> serializers.IntegerField:
    """A declared ``amount`` field sending an explicit ``null`` through to the row."""
    return serializers.IntegerField(required=False, allow_null=True)


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize(
    ("serializer", "data", "refused"),
    [
        pytest.param(
            lambda: _row_serializer(_BlankColumns, ("amount", "pick")),
            {},
            ["amount", "pick"],
            id="omitted",
        ),
        pytest.param(
            lambda: _row_serializer(_BlankColumns, ("amount", "pick")),
            {"amount": 3},
            ["pick"],
            id="omitted-choice",
        ),
        pytest.param(
            lambda: _row_serializer(_BlankColumns, ("amount",), amount=_nullable_amount()),
            {"amount": None},
            ["amount"],
            id="explicit-null",
        ),
    ],
)
def test_a_create_leaving_a_not_null_column_empty_is_its_null_error(
    serializer: Callable[[], type[DRFSerializer]],
    data: dict[str, object],
    refused: list[str],
) -> None:
    """Each input column a refused INSERT held ``None`` in answers its own ``null`` error.

    DRF generates ``required=False`` over a ``blank=True`` column, so an omitted value leaves
    ``None`` on the row, and a declared ``allow_null=True`` field sends ``null`` through;
    ``Model.clean_fields`` skips both. The database's ``NOT NULL`` is the first refusal, and
    the diagnosis reads the row whose save it refused. Nothing is written.
    """
    with model_tables(_BlankColumns):
        payload = _write_row(_BlankColumns, serializer(), "amount", data)
        rows = _BlankColumns._default_manager.count()

    assert payload == _row_refused(*map(_null_error, refused))
    assert rows == 0


@pytest.mark.django_db(transaction=True)
def test_an_update_nulling_a_not_null_column_is_its_null_error() -> None:
    """An explicit ``null`` the UPDATE is refused for is ``amount``'s ``null`` error, the row kept."""
    serializer = _row_serializer(_BlankColumns, ("amount",), amount=_nullable_amount())
    with model_tables(_BlankColumns):
        row = _BlankColumns._default_manager.create(amount=7, pick=1)
        payload = _write_row(_BlankColumns, serializer, "amount", {"amount": None}, row)
        rows = list(_BlankColumns._default_manager.values_list("amount", "pick"))

    assert payload == _row_refused(_null_error("amount"))
    assert rows == [(7, 1)]


@pytest.mark.django_db(transaction=True)
def test_a_not_null_column_the_models_save_fills_is_written() -> None:
    """An omitted column the model's own ``save()`` fills is written, never refused beforehand.

    The diagnosis reads the row only after its save failed (django-trac 13776).
    """
    with model_tables(_FilledAmount):
        payload = _write_row(
            _FilledAmount,
            _row_serializer(_FilledAmount, ("amount",)),
            "amount",
            {},
        )
        rows = list(_FilledAmount._default_manager.values_list("amount", flat=True))

    assert payload == {"data": {"write": {"result": {"amount": 5}, "errors": []}}}
    assert rows == [5]


def _refuse(_serializer: object, _validated_data: object) -> NoReturn:
    """A ``create()`` raising ``IntegrityError`` with no row of the model saved."""
    raise IntegrityError("refused before any row was saved")


def _refuse_while_another_thread_saves(serializer: object, validated_data: object) -> NoReturn:
    """``_refuse`` after another thread started saving a row holding ``None`` in ``amount``."""

    def _other_request_save() -> None:
        pre_save.send(
            sender=_BlankColumns,
            instance=_BlankColumns(pick=1),
            raw=False,
            using="default",
            update_fields=None,
        )

    errors: list[BaseException] = []
    thread = threading.Thread(target=run_capturing, args=(errors, _other_request_save))
    thread.start()
    thread.join()
    assert errors == []
    _refuse(serializer, validated_data)


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize(
    "create",
    [
        pytest.param(_refuse, id="no-row-saved"),
        pytest.param(_refuse_while_another_thread_saves, id="another-threads-row"),
    ],
)
def test_an_integrity_error_with_no_row_of_this_write_saved_is_the_envelope(
    create: Callable[[object, object], NoReturn],
) -> None:
    """A failure no save of this write raised names no column, whatever the input left out.

    The omitted ``amount`` would be ``None`` on a row built from the input, and is on the row
    another thread saves at the same time; the write records its own thread's saves alone.
    """
    serializer = _row_serializer(_BlankColumns, ("amount", "pick"), create=create)
    with model_tables(_BlankColumns):
        payload = _write_row(_BlankColumns, serializer, "amount", {})
        rows = _BlankColumns._default_manager.count()

    assert payload == _row_refused(_ENVELOPE)
    assert rows == 0


@pytest.mark.django_db(transaction=True)
def test_a_null_column_outside_the_refused_saves_update_fields_is_never_named() -> None:
    """A ``None`` column the refused UPDATE leaves out is not what the database refused.

    The model's ``save()`` writes ``label`` alone, whose duplicate the database refuses (the
    declared field carries no ``UniqueValidator``), so the ``null`` sent for ``amount`` is
    not named: the ``"__all__"`` envelope, both rows kept.
    """
    serializer = _row_serializer(
        _NarrowedSave,
        ("amount", "label"),
        amount=_nullable_amount(),
        label=serializers.CharField(),
    )
    with model_tables(_NarrowedSave):
        _ = _NarrowedSave._default_manager.create(amount=7, label="taken")
        row = _NarrowedSave._default_manager.create(amount=8, label="mine")
        payload = _write_row(
            _NarrowedSave,
            serializer,
            "label",
            {"amount": None, "label": "taken"},
            row,
        )
        rows = list(_NarrowedSave._default_manager.order_by("pk").values_list("amount", "label"))

    assert payload == _row_refused(_ENVELOPE)
    assert rows == [(7, "taken"), (8, "mine")]


@pytest.mark.django_db
@pytest.mark.parametrize("saved_as", ["category", "category_id"])
def test_a_null_foreign_key_the_refused_save_names_either_way_is_its_null_error(
    saved_as: str,
) -> None:
    """A cleared foreign key in the refused save's ``update_fields`` is the relation's ``null`` error.

    Django accepts an ``update_fields`` entry by field name or by ``attname``. The custom
    ``update()`` saves the cleared ``category`` under either spelling, so the database's
    ``NOT NULL`` refused that column: ``categoryId``'s error, the row kept.
    """

    class NarrowedUpdateSerializer(ModelSerializerBase[product_models.Item]):
        category: _PkRelation = serializers.PrimaryKeyRelatedField(
            queryset=product_models.Category.objects.all(),
            allow_null=True,
        )

        class Meta:
            model = product_models.Item
            fields = ("category",)

        @override
        def update(
            self,
            instance: product_models.Item,
            validated_data: dict[str, object],
        ) -> product_models.Item:
            for name, value in validated_data.items():
                setattr(instance, name, value)
            instance.save(update_fields=[saved_as])
            return instance

    seed_data(0)
    (category,) = categories_from_seed(("Kept category", False))
    item = product_models.Item.objects.create(name="Kept item", category=category)
    schema, _category_type, item_type = _schema(NarrowedUpdateSerializer, operation="update")

    payload = _post(
        schema,
        _document(schema, update=True),
        {"d": {"categoryId": None}, "id": global_id_for(item_type, item.pk, schema=schema)},
    )

    assert payload == {"data": {"write": {"node": None, "errors": [_null_error("categoryId")]}}}
    assert list(product_models.Item.objects.values_list("name", "category_id")) == [
        ("Kept item", category.pk),
    ]


class SpelledDecimalKey(Model):
    """A many-to-many target keyed by a ``DecimalField`` without ``max_digits``."""

    code: models.DecimalField[str | float | decimal.Decimal, decimal.Decimal] = (
        models.DecimalField(primary_key=True, max_digits=None, decimal_places=None)
    )

    class Meta:
        app_label = "products"
        managed = False

    @override
    def __str__(self) -> str:
        return str(self.code)


class SpelledStampKey(Model):
    """A many-to-many target keyed by an aware ``DateTimeField``."""

    stamp: models.DateTimeField[
        str | datetime.datetime | datetime.date,
        datetime.datetime,
    ] = models.DateTimeField(primary_key=True)

    class Meta:
        app_label = "products"
        managed = False

    @override
    def __str__(self) -> str:
        return str(self.stamp)


class SpelledDecimalOwner(Model):
    """A row relating to the decimal-keyed target."""

    name: models.TextField[str, str] = models.TextField()
    targets: models.ManyToManyField[SpelledDecimalKey, Model] = models.ManyToManyField(
        SpelledDecimalKey,
        related_name="+",
        blank=True,
    )

    class Meta:
        app_label = "products"
        managed = False

    @override
    def __str__(self) -> str:
        return self.name


class SpelledStampOwner(Model):
    """A row relating to the datetime-keyed target.

    Django reads a ``DecimalField`` without ``decimal_places`` only from 6.1; a model of its
    own keeps the datetime row running on every supported Django.
    """

    name: models.TextField[str, str] = models.TextField()
    targets: models.ManyToManyField[SpelledStampKey, Model] = models.ManyToManyField(
        SpelledStampKey,
        related_name="+",
        blank=True,
    )

    class Meta:
        app_label = "products"
        managed = False

    @override
    def __str__(self) -> str:
        return self.name


_READS_A_BARE_DECIMAL = pytest.mark.skipif(
    connection.vendor != "sqlite" or django.VERSION < (6, 1),
    reason="SQLite stores the value it is bound, read back from Django 6.1",
)


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize(
    (
        "target",
        "owner",
        "stored",
        "spelled",
    ),
    [
        *(
            pytest.param(
                SpelledDecimalKey,
                SpelledDecimalOwner,
                decimal.Decimal(stored),
                spelled,
                id=case_id,
                marks=_READS_A_BARE_DECIMAL,
            )
            for stored, spelled, case_id in (
                ("2.5", "2.50", "trailing-zero"),
                ("7", "7.0", "one-fractional-zero"),
                ("7", "7.00", "two-fractional-zeros"),
                ("70", "7E+1", "exponent"),
                ("0", "0.00", "zero"),
            )
        ),
        pytest.param(
            SpelledStampKey,
            SpelledStampOwner,
            datetime.datetime(2024, 1, 1, 8, tzinfo=datetime.timezone.utc),
            "2024-01-01T10:00:00+02:00",
            id="aware-datetime-in-another-offset",
        ),
    ],
)
def test_a_many_to_many_id_spelled_another_way_links_the_row_its_value_names(
    target: type[Model],
    owner: type[Model],
    stored: object,
    spelled: str,
) -> None:
    """The membership check keys ids and rows by the key's value, as ``pk__in`` finds them.

    ``2.50`` names the stored ``2.5`` and an instant written at ``+02:00`` the row stored in
    UTC: the write links that row, never the "Invalid id" error.
    """
    declare_django_type(
        "TargetType",
        {"Meta": type("Meta", (), {"model": target, "fields": "__all__"})},
    )
    serializer = _row_serializer(owner, ("name", "targets"))
    with model_tables(target, owner):
        _ = target._default_manager.create(pk=stored)
        payload = _write_row(owner, serializer, "name", {"name": "owner", "targets": [spelled]})
        linked = list(owner._default_manager.values_list("name", "targets"))

    assert payload == {"data": {"write": {"result": {"name": "owner"}, "errors": []}}}
    assert linked == [("owner", stored)]


@pytest.mark.django_db
def test_serializer_relation_field_dropped_at_runtime_refuses_loudly_over_http() -> None:
    """A relation the runtime serializer dropped refuses as a configuration error, nothing written.

    ``get_fields()`` reading ``self.context`` drops ``category`` once the framework sets the
    request context the schema-time discovery never sees, so the schema map still records
    it. Scoping has no runtime field to pin and refuses before validation; with the drop
    disabled the same create links its category.
    """
    seed_data(0)
    (category,) = categories_from_seed(("Dropping category", False))

    class DroppingCategorySerializer(ModelSerializerBase[product_models.Item]):
        drop_category = [True]

        class Meta:
            model = product_models.Item
            fields = ("name", "category")

        @override
        def get_fields(self) -> dict[str, DRFField]:
            fields: dict[str, DRFField] = base_fields(super())
            if type(self).drop_category[0] and self.context.get("request") is not None:
                fields.pop("category", None)
            return fields

    schema, category_type, _item_type = _schema(DroppingCategorySerializer, expose_errors=True)
    document = _document(schema)
    variables: JSONObject = {
        "d": {
            "name": "Dropped item",
            "categoryId": global_id_for(category_type, category.pk, schema=schema),
        },
    }
    refused = _post(schema, document, variables)
    (error,) = json_list(refused, "errors")
    message = json_str(error, "message")
    assert "has no such field at runtime" in message
    assert "get_serializer_for_schema()" in message
    assert list(product_models.Item.objects.values_list("name", flat=True)) == []

    DroppingCategorySerializer.drop_category[0] = False
    written = _post(schema, document, variables)
    assert written == {
        "data": {
            "write": {"node": {"name": "Dropped item"}, "errors": []},
        },
    }
    assert list(product_models.Item.objects.values_list("name", "category_id")) == [
        ("Dropped item", category.pk),
    ]

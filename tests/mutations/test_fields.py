"""``DjangoMutationField`` factory tests.

Construction-time factory: annotation-less field typing, lazy payload bind,
target guards, metadata passthrough, and flavor dispatch identity. The shipped
create/update/delete argument map is live in
``examples/fakeshop/test_query/test_products_api.py::test_create_update_delete_item_argument_signatures_over_http``;
async colour of the same field is
``examples/fakeshop/test_query/test_products_api.py::test_create_item_over_graphql_async``.
A request cannot observe ``CreateItemPayload!`` bind identity or a
``ConfigurationError`` raised at ``DjangoMutationField(...)`` construction.
"""

from __future__ import annotations

import asyncio
import importlib
import inspect
import sys
from collections.abc import Awaitable, Callable, Iterator

import pytest
import strawberry
from apps.products import models as product_models
from django import forms
from graphql import GraphQLField
from strawberry.schema_directive import Location, schema_directive
from strawberry.types.base import StrawberryObjectDefinition
from typing_extensions import override

from django_strawberry_framework import (
    DjangoFormMutation,
    DjangoModelFormMutation,
    DjangoMutation,
    DjangoMutationField,
    DjangoSchema,
    SerializerMutation,
    finalize_django_types,
)
from django_strawberry_framework.exceptions import ConfigurationError
from django_strawberry_framework.forms import resolvers as form_resolvers
from django_strawberry_framework.forms.sets import iter_form_mutations
from django_strawberry_framework.mutations import resolvers as mutation_resolvers
from django_strawberry_framework.mutations.inputs import INPUTS_MODULE_PATH
from django_strawberry_framework.mutations.sets import iter_mutations
from django_strawberry_framework.registry import registry
from django_strawberry_framework.rest_framework import resolvers as serializer_resolvers
from django_strawberry_framework.rest_framework.inputs import SERIALIZER_INPUTS_MODULE_PATH
from django_strawberry_framework.utils._narrowing import read_attr, require, require_instance
from django_strawberry_framework.write_mixins import DjangoMutationMetaclass
from tests._idioms import (
    AllowAll,
    ModelSerializerBase,
    PingQuery,
    is_object_dict,
    item_category_primaries,
)
from tests._info import unread_info

pytestmark = pytest.mark.usefixtures("isolate_global_registry")


def _sync_entry(mutation_cls: type[DjangoMutation]) -> object:
    """Return the resolver entry ``mutation_cls.resolve_sync`` dispatches to."""
    module, _, entry = mutation_cls._resolver_entry.rpartition(".")
    return read_attr(importlib.import_module(module), entry)


async def _awaited(awaitable: Awaitable[object]) -> object:
    """Await ``awaitable`` (an async seam's return) and return its result."""
    return await awaitable


def _operation_mutations() -> tuple[type[DjangoMutation], ...]:
    class CreateItem(DjangoMutation):
        class Meta:
            model = product_models.Item
            operation = "create"
            permission_classes = [AllowAll]

    class UpdateItem(DjangoMutation):
        class Meta:
            model = product_models.Item
            operation = "update"
            permission_classes = [AllowAll]

    class DeleteItem(DjangoMutation):
        class Meta:
            model = product_models.Item
            operation = "delete"
            permission_classes = [AllowAll]

    return CreateItem, UpdateItem, DeleteItem


def _mutation_field(schema: strawberry.Schema, field_name: str) -> GraphQLField:
    """Return the built schema's ``Mutation.<field_name>`` field.

    graphql-core declares ``GraphQLObjectType.fields`` through its own ``cached_property``,
    which the checker reads as ``Any``; the read is narrowed to the field map it is.
    """
    mutation_type = schema._schema.mutation_type
    assert mutation_type is not None
    fields = require(read_attr(mutation_type, "fields"), is_object_dict)
    return require_instance(fields[field_name], GraphQLField)


def _field_arg_map(schema: strawberry.Schema, field_name: str) -> dict[str, str]:
    """Return ``{arg_name: type_str}`` for a Mutation field from the built schema."""
    field = _mutation_field(schema, field_name)
    # graphql-core's wrapping types are generic over an unparameterized base, so ``.type``
    # reads partially Unknown; ``str()`` needs only the object.
    return {arg_name: str(read_attr(arg, "type")) for arg_name, arg in field.args.items()}


def test_no_class_attribute_annotation_builds_and_types_payload() -> None:
    """A field assigned with NO annotation builds a schema and types to ``<Name>Payload!``.

    The no-annotation ``create_item = DjangoMutationField(CreateItem)`` form (spec-036
    Decision 5) must build a schema after finalize and the field must type to the
    generated payload via the lazy ref.
    """
    item_category_primaries()
    CreateItem, _UpdateItem, _DeleteItem = _operation_mutations()

    @strawberry.type
    class Mutation:
        create_item = DjangoMutationField(CreateItem)

    finalize_django_types()
    schema = DjangoSchema(query=PingQuery, mutation=Mutation)
    assert str(read_attr(_mutation_field(schema, "createItem"), "type")) == "CreateItemPayload!"


def test_payload_lazy_ref_resolves_to_materialized_payload_after_bind() -> None:
    """The field's return type resolves to the payload materialized at finalize phase 2.5."""
    item_category_primaries()
    CreateItem, _UpdateItem, _DeleteItem = _operation_mutations()

    @strawberry.type
    class Mutation:
        create_item = DjangoMutationField(CreateItem)

    finalize_django_types()
    # The bind materialized ``CreateItemPayload`` as a module global of
    # ``mutations.inputs``; building the schema resolves the lazy ref to it.
    inputs_module = sys.modules[INPUTS_MODULE_PATH]
    assert hasattr(inputs_module, "CreateItemPayload")
    schema = DjangoSchema(query=PingQuery, mutation=Mutation)
    # The schema's CreateItemPayload type is the one bound to the materialized class.
    payload_definition = schema.get_type_by_name("CreateItemPayload")
    assert isinstance(payload_definition, StrawberryObjectDefinition)
    assert payload_definition.origin is read_attr(inputs_module, "CreateItemPayload")


# ---------------------------------------------------------------------------
# Construction-time target guard
# ---------------------------------------------------------------------------


def test_non_mutation_target_raises_at_construction() -> None:
    """``DjangoMutationField`` over a non-``DjangoMutation`` raises naming the factory."""

    class NotAMutation:
        pass

    with pytest.raises(ConfigurationError, match="DjangoMutationField"):
        # basedpyright: the non-mutation class is the hostile input under test; DjangoMutationField
        # types the parameter as WriteMutationClass
        DjangoMutationField(NotAMutation)  # pyright: ignore[reportArgumentType]


def test_non_class_target_raises_at_construction() -> None:
    """A non-class value raises at the construction line."""
    with pytest.raises(ConfigurationError, match=r"DjangoMutationField.*SerializerMutation"):
        # basedpyright: the non-class value is the hostile input under test; DjangoMutationField
        # types the parameter as WriteMutationClass
        DjangoMutationField(object())  # pyright: ignore[reportArgumentType]


def test_abstract_base_target_raises_at_construction() -> None:
    """The abstract ``DjangoMutation`` base (no ``Meta`` -> no ``_mutation_meta``) is rejected."""
    with pytest.raises(ConfigurationError, match="abstract base"):
        DjangoMutationField(DjangoMutation)


def _create_item_parent() -> type[DjangoMutation]:
    """A registered model ``create`` mutation over products ``Item``."""

    class CreateItem(DjangoMutation):
        class Meta:
            model = product_models.Item
            operation = "create"
            permission_classes = [AllowAll]

    return CreateItem


def _inherited_child(
    flavor: str,
) -> tuple[type[DjangoMutation | DjangoFormMutation], type[DjangoMutation | DjangoFormMutation]]:
    """A registered ``flavor`` mutation and a subclass inheriting it without its own ``Meta``."""
    if flavor == "model":
        create_item = _create_item_parent()

        class CreateItemSubclass(create_item):
            pass

        return create_item, CreateItemSubclass

    class ContactForm(forms.Form):
        message = forms.CharField()

    class Submit(DjangoFormMutation):
        class Meta:
            form_class = ContactForm
            permission_classes = [AllowAll]

    class SubmitSubclass(Submit):
        pass

    return Submit, SubmitSubclass


@pytest.mark.parametrize(
    ("flavor", "declarations", "child_name"),
    [
        pytest.param("model", iter_mutations, "CreateItemSubclass", id="model"),
        pytest.param("form", iter_form_mutations, "SubmitSubclass", id="form"),
    ],
)
def test_inherited_meta_target_rejected_at_construction(
    flavor: str,
    declarations: Callable[[], Iterator[type[object]]],
    child_name: str,
) -> None:
    """An inherited snapshot cannot make an unregistered child a concrete mutation."""
    parent, child = _inherited_child(flavor)
    assert child._mutation_meta is parent._mutation_meta
    assert "_mutation_meta" not in child.__dict__
    assert child not in declarations()

    with pytest.raises(ConfigurationError) as excinfo:
        DjangoMutationField(child)

    assert excinfo.type is ConfigurationError
    assert str(excinfo.value) == (
        "DjangoMutationField requires a concrete mutation subclass with its own nested Meta; "
        f"{child_name} is not a mutation, is an abstract base, or only inherits Meta, and is "
        f"not registered for finalization. Declare Meta on {child_name}."
    )


def _redeclared_create_item() -> type[DjangoMutation]:
    """A subclass of a registered ``create`` mutation declaring its own ``Meta``."""
    declared = type(
        "CreateItemRedeclared",
        (_create_item_parent(),),
        {
            "Meta": type(
                "Meta",
                (),
                {
                    "model": product_models.Item,
                    "operation": "create",
                    "permission_classes": [AllowAll],
                },
            ),
        },
    )
    assert issubclass(declared, DjangoMutation)
    return declared


def test_a_redeclared_meta_target_is_a_concrete_mutation() -> None:
    """A subclass declaring its own ``Meta`` is registered and constructs a mutation field."""
    redeclared = _redeclared_create_item()

    assert "_mutation_meta" in redeclared.__dict__
    assert redeclared in iter_mutations()
    assert DjangoMutationField(redeclared) is not None


def test_a_redeclared_meta_target_drained_by_registry_clear_is_refused() -> None:
    """A concrete mutation ``registry.clear()`` drained keeps its snapshot yet is refused.

    The drained class still carries ``_mutation_meta`` but is no longer a declaration of
    the current registry lifecycle, so the field refuses it by name.
    """
    redeclared = _redeclared_create_item()
    registry.clear()

    assert redeclared._mutation_meta is not None
    assert redeclared not in iter_mutations()
    with pytest.raises(ConfigurationError) as excinfo:
        DjangoMutationField(redeclared)
    assert excinfo.type is ConfigurationError
    assert str(excinfo.value) == (
        "DjangoMutationField target CreateItemRedeclared is not registered for finalization "
        "in the current registry lifecycle. Declare the mutation after the most recent "
        "registry.clear()."
    )


class _ByNameMutationMetaclass(DjangoMutationMetaclass):
    """Equates two mutation classes by qualified name, as a reload-tolerant metaclass might."""

    @override
    def __eq__(self, other: object) -> bool:
        return isinstance(other, type) and other.__qualname__ == self.__qualname__

    __hash__ = DjangoMutationMetaclass.__hash__


def _declare_by_name_mutation(flavor: str) -> type[DjangoMutation | DjangoFormMutation]:
    """Declare one fresh class per call, every call under the same qualified name."""
    if flavor == "model":

        class CreateItem(DjangoMutation, metaclass=_ByNameMutationMetaclass):
            class Meta:
                model = product_models.Item
                operation = "create"
                permission_classes = [AllowAll]

        return CreateItem

    class ContactForm(forms.Form):
        message = forms.CharField()

    class Submit(DjangoFormMutation, metaclass=_ByNameMutationMetaclass):
        class Meta:
            form_class = ContactForm
            permission_classes = [AllowAll]

    return Submit


@pytest.mark.parametrize(("flavor", "name"), [("model", "CreateItem"), ("form", "Submit")])
def test_stale_target_equal_to_its_redeclaration_rejected_at_construction(
    flavor: str,
    name: str,
) -> None:
    """Ledger membership is identity, so a metaclass ``__eq__`` cannot pass a drained target.

    The class ``registry.clear()`` drained compares equal to its redeclaration in
    the current ledger, yet finalization binds only the redeclaration.
    """
    stale = _declare_by_name_mutation(flavor)
    registry.clear()
    current = _declare_by_name_mutation(flavor)
    assert stale == current
    assert stale is not current
    with pytest.raises(ConfigurationError) as exc:
        DjangoMutationField(stale)
    assert str(exc.value) == (
        f"DjangoMutationField target {name} is not registered for finalization "
        "in the current registry lifecycle. Declare the mutation after the most recent "
        "registry.clear()."
    )
    assert DjangoMutationField(current) is not None


class _RaisingEqMutationMetaclass(DjangoMutationMetaclass):
    """A mutation metaclass whose ``__eq__`` raises."""

    @override
    def __eq__(self, other: object) -> bool:
        raise RuntimeError("eq boom")

    __hash__ = DjangoMutationMetaclass.__hash__


def test_registered_target_with_raising_metaclass_eq_constructs() -> None:
    """The ledger check never compares a target with another declaration."""

    class CreateItem(DjangoMutation):
        class Meta:
            model = product_models.Item
            operation = "create"
            permission_classes = [AllowAll]

    class UpdateItem(DjangoMutation, metaclass=_RaisingEqMutationMetaclass):
        class Meta:
            model = product_models.Item
            operation = "update"
            permission_classes = [AllowAll]

    assert DjangoMutationField(CreateItem) is not None
    assert DjangoMutationField(UpdateItem) is not None


# ---------------------------------------------------------------------------
# Three-axis generalization (spec-038)
# ---------------------------------------------------------------------------


def test_generalized_target_accepts_modelform_and_plain_form_family() -> None:
    """``DjangoMutationField`` accepts both form-mutation flavors (the ledger-based target check).

    The generalization recognizes the mutation / form family by an own
    ``_mutation_meta`` and declaration-ledger membership, NOT
    ``issubclass(DjangoMutation)`` - so a ``DjangoModelFormMutation`` (a
    ``DjangoMutation`` subclass) AND a plain ``DjangoFormMutation`` (NOT a
    ``DjangoMutation`` subclass) both construct without raising.
    """

    class ItemModelForm(forms.ModelForm[product_models.Item]):
        class Meta:
            model = product_models.Item
            fields = ("name", "category")

    class ContactForm(forms.Form):
        message = forms.CharField()

    class CreateItemForm(DjangoModelFormMutation):
        class Meta:
            form_class = ItemModelForm
            operation = "create"
            permission_classes = [AllowAll]

    class Submit(DjangoFormMutation):
        class Meta:
            form_class = ContactForm
            permission_classes = []

    # Neither construction raises (the family is accepted).
    assert DjangoMutationField(CreateItemForm) is not None
    assert DjangoMutationField(Submit) is not None


def test_model_flavor_names_mutations_inputs_and_model_arguments() -> None:
    """A ``DjangoMutation`` target names ``mutations.inputs`` for ``data:`` + routes the model pipeline.

    The generalized ``data:`` lazy-ref consults the model base's
    ``input_module_path`` default (``mutations.inputs``), the synthesized
    signature is the model one per operation, and the seam dispatch
    (``resolve_sync`` / ``resolve_async``) delegates to the model pipeline.
    """
    item_category_primaries()
    CreateItem, UpdateItem, DeleteItem = _operation_mutations()

    @strawberry.type
    class Mutation:
        create_item = DjangoMutationField(CreateItem)
        update_item = DjangoMutationField(UpdateItem)
        delete_item = DjangoMutationField(DeleteItem)

    finalize_django_types()
    schema = DjangoSchema(query=PingQuery, mutation=Mutation)

    # The model ``data:`` input materializes in ``mutations.inputs`` (NOT
    # ``forms.inputs``); the field args are the per-operation shape.
    inputs_module = sys.modules[INPUTS_MODULE_PATH]
    assert hasattr(inputs_module, "ItemInput")
    assert _field_arg_map(schema, "createItem") == {"data": "ItemInput!"}
    assert _field_arg_map(schema, "updateItem") == {"id": "ID!", "data": "ItemPartialInput!"}
    assert _field_arg_map(schema, "deleteItem") == {"id": "ID!"}
    # The model seam default routes to the model resolver pipeline.

    assert _sync_entry(CreateItem) is mutation_resolvers.resolve_mutation_sync


@pytest.mark.django_db
def test_django_mutation_field_generalizes_to_serializer_mutation() -> None:
    """`DjangoMutationField` accepts a `SerializerMutation` and routes its resolver seam (Decision 5).

    The spec-038-generalized factory serves the serializer flavor through the same
    `mutations/fields.py` path: a create
    `SerializerMutation` over the products `ItemSerializer`, wrapped with
    `DjangoMutationField`, finalizes and exposes the `data: ItemSerializerInput!`
    argument (the lazy ref resolves the serializer-derived input in
    `rest_framework.inputs`), and the class routes `resolve_sync` to
    `rest_framework.resolvers`.

    `SerializerMutation` is imported BY NAME from the package root (NOT via the root
    `__all__` / star import, which stays DRF-free while DRF is soft).
    """
    item_category_primaries()

    class ItemSerializer(ModelSerializerBase[product_models.Item]):
        class Meta:
            model = product_models.Item
            fields = ("name", "category")

    class CreateItemViaSerializer(SerializerMutation):
        class Meta:
            serializer_class = ItemSerializer
            operation = "create"
            permission_classes = [AllowAll]

    @strawberry.type
    class Mutation:
        create_item_via_serializer = DjangoMutationField(CreateItemViaSerializer)

    finalize_django_types()
    schema = DjangoSchema(query=PingQuery, mutation=Mutation)

    # The serializer `data:` input materializes in `rest_framework.inputs` (NOT
    # `mutations.inputs`); the generated create argument is the serializer input.

    serializer_inputs_module = sys.modules[SERIALIZER_INPUTS_MODULE_PATH]
    assert hasattr(serializer_inputs_module, "ItemSerializerInput")
    assert _field_arg_map(schema, "createItemViaSerializer") == {"data": "ItemSerializerInput!"}

    # The serializer seam routes to the serializer resolver pipeline (NOT the model
    # default), and the resolver module exposes the entry the seam delegates to.

    assert _sync_entry(CreateItemViaSerializer) is serializer_resolvers.resolve_serializer_sync


@pytest.mark.parametrize("mode", [0, 1], ids=["sync", "async"])
@pytest.mark.parametrize(
    ("base", "module", "entry"),
    [
        pytest.param(
            DjangoMutation,
            "django_strawberry_framework.mutations.resolvers",
            "resolve_mutation_sync",
            id="model",
        ),
        pytest.param(
            DjangoModelFormMutation,
            "django_strawberry_framework.forms.resolvers",
            "resolve_form_sync",
            id="model-form",
        ),
        pytest.param(
            SerializerMutation,
            "django_strawberry_framework.rest_framework.resolvers",
            "resolve_serializer_sync",
            id="serializer",
        ),
    ],
)
def test_seam_override_super_dispatches_the_flavor_entry(
    monkeypatch: pytest.MonkeyPatch,
    base: type[DjangoMutation],
    module: str,
    entry: str,
    mode: int,
) -> None:
    """A consumer seam override runs, and its ``super()`` reaches its flavor's own entry.

    The async seam's ``super()`` runs the ``resolve_sync`` seam, its override included,
    in one ``sync_to_async`` call.
    """
    calls: list[object] = []

    def dispatch(
        cls: type[object],
        info: object,
        *,
        data: object,
        id_: object,
    ) -> object:
        del info
        calls.append((cls, {"data": data, "id_": id_}))
        return "dispatched"

    monkeypatch.setattr(importlib.import_module(module), entry, dispatch)

    class Consumer(base):
        @classmethod
        @override
        def resolve_sync(
            cls,
            info: strawberry.Info,
            *,
            data: object,
            id: object,
        ) -> object:
            calls.append("override")
            return super().resolve_sync(info, data=data, id=id)

        @classmethod
        @override
        def resolve_async(
            cls,
            info: strawberry.Info,
            *,
            data: object,
            id: object,
        ) -> object:
            calls.append("override")
            return super().resolve_async(info, data=data, id=id)

    seam = (Consumer.resolve_sync, Consumer.resolve_async)[mode]
    result = seam(unread_info(), data="d", id="i")
    if mode:
        result = asyncio.run(_awaited(require(result, inspect.isawaitable)))
    assert result == "dispatched"
    assert calls == [*["override"] * (mode + 1), (Consumer, {"data": "d", "id_": "i"})]


def test_plain_form_seam_override_super_dispatches_the_form_entry(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A plain form's seam has no row id, so its ``super()`` hands the form entry none."""
    calls: list[object] = []

    def dispatch(cls: type[object], info: object, **kwargs: object) -> object:
        del info
        calls.append((cls, kwargs))
        return "dispatched"

    monkeypatch.setattr(form_resolvers, "resolve_form_sync", dispatch)

    class Consumer(DjangoFormMutation):
        @classmethod
        @override
        def resolve_sync(cls, info: strawberry.Info, *, data: object) -> object:
            calls.append("override")
            return super().resolve_sync(info, data=data)

    assert Consumer.resolve_sync(unread_info(), data="d") == "dispatched"
    assert calls == ["override", (Consumer, {"data": "d"})]


def test_mutation_field_metadata_passthrough() -> None:
    """`DjangoMutationField` forwards description and deprecation_reason to Strawberry."""
    item_category_primaries()
    CreateItem, _, _ = _operation_mutations()

    @strawberry.type
    class Mutation:
        create_item = DjangoMutationField(
            CreateItem,
            description="Create a new item entity",
            deprecation_reason="Use createItemV2 instead",
        )

    finalize_django_types()
    schema = DjangoSchema(query=PingQuery, mutation=Mutation)
    field = _mutation_field(schema, "createItem")
    assert field.description == "Create a new item entity"
    assert field.deprecation_reason == "Use createItemV2 instead"


# ---------------------------------------------------------------------------
# Hostile directives containment
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("bare", ["@deprecated", b"@deprecated"])
def test_bare_string_or_bytes_directives_raise_at_construction(bare: str | bytes) -> None:
    """A bare str / bytes `directives` is rejected at the construction line.

    Unvalidated, the value fails far from the assignment line: a bare `str` is
    iterated character-wise and a `bytes` into ints, the schema builds, and printing
    its SDL raises a raw
    `AttributeError: 'str' object has no attribute '__strawberry_directive__'`
    (`'int'` for the bytes). The factory must fail loud as
    `ConfigurationError` naming `DjangoMutationField` at the assignment line -
    the same fail-loud posture the auth fixed-field factories carry (the
    containment is single-sited in
    `utils/directives.py::validated_field_directives` and shared with them).
    """
    item_category_primaries()
    CreateItem, _, _ = _operation_mutations()

    with pytest.raises(ConfigurationError, match="directives must be a sequence"):
        DjangoMutationField(CreateItem, directives=bare)


def test_non_iterable_directives_raise_configuration_error() -> None:
    """A non-iterable `directives` value fails loud instead of a raw TypeError."""
    item_category_primaries()
    CreateItem, _, _ = _operation_mutations()

    with pytest.raises(ConfigurationError, match="directives could not be read") as exc:
        # basedpyright: the non-iterable directives value is the hostile input under test;
        # DjangoMutationField types the parameter as Sequence[object]
        DjangoMutationField(CreateItem, directives=42)  # pyright: ignore[reportArgumentType]
    assert isinstance(exc.value.__cause__, TypeError)


def test_valid_directives_reach_the_built_field() -> None:
    """A real directive sequence survives the containment and lands on the field.

    The happy-path pin over the containment: the tuple conversion must forward a
    genuine directive sequence unchanged, and the built schema renders it on the
    field's SDL - the containment rejects hostile shapes without swallowing the
    supported one.
    """

    @schema_directive(locations=[Location.FIELD_DEFINITION], name="tagged")
    class Tagged:
        value: str

    item_category_primaries()
    CreateItem, _, _ = _operation_mutations()

    @strawberry.type
    class Mutation:
        create_item = DjangoMutationField(CreateItem, directives=[Tagged(value="x")])

    finalize_django_types()
    schema = DjangoSchema(query=PingQuery, mutation=Mutation)
    sdl = str(schema)
    assert '@tagged(value: "x")' in sdl

"""Live HTTP writes key each validator error to the GraphQL input field the client sent.

One matrix over the flavors that run a validator ({model ``DjangoMutation``,
``DjangoModelFormMutation``, plain ``DjangoFormMutation``, serializer
``is_valid()``, auth ``register``}, each also at save time: a Django
``ValidationError`` out of a model ``save()``, ``perform_mutate`` or a serializer
``create()``; the model flavor's update save too, which runs a forced update) x the
key shapes a validator name can take against its input
({multi-word, forward-key suffix, forward-key column name, rename, primary key written
through the ``pk`` alias, unexposed field, a name no field answers to, dotted name,
non-field}). Each cell raises one error from the flavor's own validator seam under the
validator-side name and asserts the whole error entry, with nothing written: ``field``
and ``path`` hold the GraphQL input name for an exposed field, the validator-side name
verbatim for a field the input does not expose or a name no field answers to (a dotted
one's ``path`` split at its dots), and ``"__all__"`` with an empty ``path`` for a
non-field error. The shared key map is
``django_strawberry_framework/utils/errors.py::build_error_key_map``; a new flavor joins
this matrix rather than growing its own keying.

Cells a flavor cannot express are absent, not skipped: forms and ``register``
have no ``Meta.input_class`` rename, and a form's validation error names the form
field, never a forward key's column name (a ``ModelForm``'s save-time error comes
from model code, so it can). A plain form has no model, so its save-time error is read
against its form fields alone: a forward key's column name and a model column name that
is no form field are kept verbatim.

``register`` x forward-key needs a user model whose ``REQUIRED_FIELDS`` names a forward
key; the stock user has none and ``get_user_model()`` cannot be swapped per test, so that
cell is left to the model flavor's forward-key cells, which run the same tail
``register`` delegates to.
Consumer-declared validators and input renames run on a holder HTTP mount; stock
kanban, products and library mutation surfaces have their own live suites.
"""

from __future__ import annotations

from collections.abc import Callable, Iterator
from functools import partial
from typing import TYPE_CHECKING, Literal, NoReturn

import pytest
import strawberry
from apps.products import models as product_models
from apps.products.services import seed_data
from django import forms
from django.contrib.auth.models import User
from django.core.exceptions import ValidationError as DjangoValidationError
from django.db.models import Model, UniqueConstraint
from graphql_client import SchemaMount, assert_graphql_success
from rest_framework import serializers
from strawberry import relay
from typing_extensions import override

from django_strawberry_framework import (
    DjangoFormMutation,
    DjangoModelFormMutation,
    DjangoMutation,
    DjangoMutationField,
    DjangoSchema,
    DjangoType,
    SerializerMutation,
    finalize_django_types,
)
from django_strawberry_framework.auth import register_mutation
from django_strawberry_framework.registry import registry
from django_strawberry_framework.testing.relay import global_id_for
from django_strawberry_framework.utils.errors import NON_FIELD_ERROR_KEY
from tests._idioms import (
    AllowAll,
    ModelSerializerBase,
    PingQuery,
    is_object_dict,
    is_object_list,
    item_category_primaries,
    saved_pk,
)

if TYPE_CHECKING:
    from django_strawberry_framework.rest_framework.serializer_converter import DRFSerializer

#: The error a cell's validator raises: ``(validator-side name, message)``, or
#: ``(None, message)`` for a non-field error.
_Raised = tuple[str | None, str]
#: A flavor runner: ``(shape, raised) -> errors``, the payload's error entries.
_Runner = Callable[[str, _Raised, pytest.MonkeyPatch], list[object]]

pytestmark = pytest.mark.usefixtures("private_registry")


_MOUNT = SchemaMount(__name__, "graphql-keyed-write/")
urlpatterns = _MOUNT.urlpatterns


@pytest.fixture(autouse=True)
def _isolate_registry() -> Iterator[None]:
    """Reset the registry (co-clears the mutation ledger + declaration registry) per test."""
    registry.clear()
    yield
    registry.clear()


#: Where a cell's validator raises: the flavor's validation hook, or consumer save-time
#: code (a model ``save()``, a ``perform_mutate``) after validation passed.
_Seam = Literal["clean", "save"]


def _raise_at(
    model: type[Model],
    seam: _Seam,
    raised: _Raised,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Make ``model.clean`` or ``model.save`` raise the cell's Django ``ValidationError``."""

    # A monkeypatched Model.clean / Model.save stand-in; the arguments are unused.
    def raising(_self: Model, *_args: object, **_kwargs: object) -> NoReturn:
        raise _django_error(raised)

    monkeypatch.setattr(model, seam, raising)


def _django_error(raised: _Raised) -> DjangoValidationError:
    """The Django ``ValidationError`` for ``raised``, coded ``keyed``: field-keyed, or non-field."""
    name, message = raised
    error = DjangoValidationError(message, code="keyed")
    return error if name is None else DjangoValidationError({name: error})


def _keyed(field: str, message: str, code: str = "keyed") -> dict[str, object]:
    """One error's whole entry under ``field``, coded as :func:`_django_error` codes it."""
    path = [] if field == NON_FIELD_ERROR_KEY else field.split(".")
    return {
        "field": field,
        "messages": [message],
        "codes": [code],
        "path": path,
    }


def _execute(
    mutation_field: object,
    data_literal: Callable[[], str],
    *,
    id_literal: Callable[[], str] | None = None,
) -> list[object]:
    """Finalize a one-field ``write`` schema, send ``data_literal()``, return its error entries.

    ``data_literal`` (and ``id_literal``, the located row's ``id`` for an update) runs
    after finalization, so it can mint GlobalIDs.
    """

    @strawberry.type
    class Mutation:
        write = mutation_field

    finalize_django_types()
    schema = DjangoSchema(query=PingQuery, mutation=Mutation, error_policy={"enabled": False})
    id_argument = "" if id_literal is None else f'id: "{id_literal()}", '
    query = (
        f"mutation {{ write({id_argument}data: {{ {data_literal()} }}) "
        "{ errors { field messages codes path } } }"
    )
    with _MOUNT.serving(schema):
        data = assert_graphql_success(query, url="/graphql-keyed-write/")
    write = data["write"]
    assert is_object_dict(write)
    errors = write["errors"]
    assert is_object_list(errors)
    return errors


def _stored_names() -> tuple[list[str], list[str]]:
    """The name of every stored ``Item`` and of every stored ``User``."""
    return (
        list(product_models.Item.objects.order_by("pk").values_list("name", flat=True)),
        list(User.objects.order_by("pk").values_list("username", flat=True)),
    )


def _category_gid(category_type: type[DjangoType]) -> str:
    category = product_models.Category.objects.order_by("pk").first()
    assert category is not None
    return global_id_for(category_type, saved_pk(category))


# --------------------------------------------------------------------------- model


def _run_model(
    shape: str,
    raised: _Raised,
    monkeypatch: pytest.MonkeyPatch,
    *,
    seam: _Seam = "clean",
) -> list[object]:
    """``DjangoMutation`` over ``Item``; ``Item.clean`` or ``Item.save`` raises."""
    category_type, _item_type = item_category_primaries()
    meta: dict[str, object] = {
        "model": product_models.Item,
        "operation": "create",
        "permission_classes": [AllowAll],
    }
    name_input = "name"
    if shape == "rename":

        @strawberry.input
        class ItemTitle:
            name: str = strawberry.field(name="title")

        meta["input_class"] = ItemTitle
        name_input = "title"
    if shape == "unexposed":
        meta["fields"] = ("name", "category")
    create_item = type("CreateItem", (DjangoMutation,), {"Meta": type("Meta", (), meta)})
    _raise_at(product_models.Item, seam, raised, monkeypatch)
    return _execute(
        DjangoMutationField(create_item),
        lambda: f'{name_input}: "keyed", categoryId: "{_category_gid(category_type)}"',
    )


def _run_model_update_save(
    shape: str,
    raised: _Raised,
    monkeypatch: pytest.MonkeyPatch,
) -> list[object]:
    """``DjangoMutation`` UPDATE over ``Item``; the forced-update ``Item.save`` raises.

    The update saves through ``forced_save_or_field_errors``, whose save-time
    ``ValidationError`` keys through the same model map the create path uses.
    """
    del shape
    category_type, item_type = item_category_primaries()
    item = product_models.Item.objects.order_by("pk").first()
    assert item is not None
    update_item = type(
        "UpdateItem",
        (DjangoMutation,),
        {
            "Meta": type(
                "Meta",
                (),
                {
                    "model": product_models.Item,
                    "operation": "update",
                    "permission_classes": [AllowAll],
                },
            ),
        },
    )
    _raise_at(product_models.Item, "save", raised, monkeypatch)
    return _execute(
        DjangoMutationField(update_item),
        lambda: f'name: "keyed", categoryId: "{_category_gid(category_type)}"',
        id_literal=lambda: global_id_for(item_type, saved_pk(item)),
    )


# --------------------------------------------------------------------------- forms


def _run_modelform(
    shape: str,
    raised: _Raised,
    monkeypatch: pytest.MonkeyPatch,
    *,
    seam: _Seam = "clean",
) -> list[object]:
    """``DjangoModelFormMutation`` over an ``Item`` form whose ``clean()`` or model save raises."""
    category_type, _item_type = item_category_primaries()

    class KeyedItemForm(forms.ModelForm[product_models.Item]):
        class Meta:
            model = product_models.Item
            fields = ("name", "category", "is_private")

        @override
        def clean(self) -> dict[str, object] | None:
            if seam == "clean":
                raise _django_error(raised)
            return super().clean()

    if seam == "save":
        _raise_at(product_models.Item, seam, raised, monkeypatch)

    meta: dict[str, object] = {
        "form_class": KeyedItemForm,
        "operation": "create",
        "permission_classes": [AllowAll],
    }
    if shape == "unexposed":
        meta["fields"] = ("name", "category")
    create_item = type(
        "CreateItemViaForm",
        (DjangoModelFormMutation,),
        {"Meta": type("Meta", (), meta)},
    )
    return _execute(
        DjangoMutationField(create_item),
        lambda: f'name: "keyed", categoryId: "{_category_gid(category_type)}"',
    )


def _run_plain_form(
    shape: str,
    raised: _Raised,
    monkeypatch: pytest.MonkeyPatch,
    *,
    seam: _Seam = "clean",
) -> list[object]:
    """Plain ``DjangoFormMutation`` over a form whose ``clean()`` or ``perform_mutate`` raises."""
    del monkeypatch
    category_type, _item_type = item_category_primaries()

    class KeyedContactForm(forms.Form):
        full_name = forms.CharField()
        category = forms.ModelChoiceField(queryset=product_models.Category.objects.all())
        note = forms.CharField(required=False)

        @override
        def clean(self) -> dict[str, object] | None:
            if seam == "clean":
                raise _django_error(raised)
            return super().clean()

    def perform_mutate(_self: object, _form: forms.Form, _info: object) -> NoReturn:
        raise _django_error(raised)

    meta: dict[str, object] = {"form_class": KeyedContactForm, "permission_classes": [AllowAll]}
    if shape == "unexposed":
        meta["fields"] = ("full_name", "category")
    namespace: dict[str, object] = {"Meta": type("Meta", (), meta)}
    if seam == "save":
        namespace["perform_mutate"] = perform_mutate
    submit = type("SubmitKeyedContact", (DjangoFormMutation,), namespace)
    return _execute(
        DjangoMutationField(submit),
        lambda: f'fullName: "keyed", categoryId: "{_category_gid(category_type)}"',
    )


# --------------------------------------------------------------------------- serializer


def _serializer_mutation(serializer_class: type[DRFSerializer]) -> type[SerializerMutation]:
    return type(
        "WriteKeyedItem",
        (SerializerMutation,),
        {
            "Meta": type(
                "Meta",
                (),
                {
                    "serializer_class": serializer_class,
                    "operation": "create",
                    "permission_classes": [AllowAll],
                },
            ),
        },
    )


def _run_serializer(
    *,
    save_time: bool,
) -> Callable[[str, _Raised, pytest.MonkeyPatch], list[object]]:
    """A serializer runner raising from ``validate()`` or, ``save_time``, from ``create()``."""

    def run(shape: str, raised: _Raised, monkeypatch: pytest.MonkeyPatch) -> list[object]:
        del shape, monkeypatch
        category_type, _item_type = item_category_primaries()
        name, message = raised

        class KeyedItemSerializer(ModelSerializerBase[product_models.Item]):
            full_name = serializers.CharField(source="name")
            key = serializers.IntegerField(source="pk", required=False)

            class Meta:
                model = product_models.Item
                fields = (
                    "full_name",
                    "key",
                    "category",
                    "is_private",
                )

            @override
            def validate(self, attrs: dict[str, object]) -> dict[str, object]:
                if not save_time:
                    raise serializers.ValidationError(
                        message if name is None else {name: [message]},
                        code="keyed",
                    )
                return attrs

            @override
            def create(self, validated_data: dict[str, object]) -> product_models.Item:
                raise _django_error(raised)

        return _execute(
            DjangoMutationField(_serializer_mutation(KeyedItemSerializer)),
            lambda: f'fullName: "keyed", categoryId: "{_category_gid(category_type)}"',
        )

    return run


# --------------------------------------------------------------------------- register


def _run_register(
    shape: str,
    raised: _Raised,
    monkeypatch: pytest.MonkeyPatch,
    *,
    seam: _Seam = "clean",
) -> list[object]:
    """``register_mutation()`` over a user model requiring ``first_name``; ``clean`` raises."""
    del shape

    class UserT(DjangoType, relay.Node):
        class Meta:
            model = User
            fields = ("id", "username")
            primary = True

    assert registry.get(User) is UserT
    monkeypatch.setattr(User, "REQUIRED_FIELDS", ["email", "first_name"])
    _raise_at(User, seam, raised, monkeypatch)
    return _execute(
        register_mutation(permission_classes=[AllowAll]),
        lambda: (
            'username: "keyed", email: "keyed@example.com", firstName: "Keyed", '
            'password: "S0me-long-pass-phrase-9"'
        ),
    )


_RUNNERS: dict[str, _Runner] = {
    "model": _run_model,
    "model_save": partial(_run_model, seam="save"),
    "model_update_save": _run_model_update_save,
    "modelform": _run_modelform,
    "modelform_save": partial(_run_modelform, seam="save"),
    "plain_form": _run_plain_form,
    "plain_form_save": partial(_run_plain_form, seam="save"),
    "serializer": _run_serializer(save_time=False),
    "serializer_save": _run_serializer(save_time=True),
    "register": _run_register,
    "register_save": partial(_run_register, seam="save"),
}

#: ``(flavor, shape, raised validator-side name, expected key)``; ``None`` name = non-field.
_CELLS: list[tuple[str, str, str | None, str]] = [
    (
        "model",
        "multi_word",
        "is_private",
        "isPrivate",
    ),
    (
        "model",
        "fk_suffix",
        "category",
        "categoryId",
    ),
    (
        "model",
        "fk_attname",
        "category_id",
        "categoryId",
    ),
    (
        "model",
        "rename",
        "name",
        "title",
    ),
    (
        "model",
        "unexposed",
        "is_private",
        "is_private",
    ),
    (
        "model",
        "non_field",
        None,
        NON_FIELD_ERROR_KEY,
    ),
    (
        "modelform",
        "multi_word",
        "is_private",
        "isPrivate",
    ),
    (
        "modelform",
        "fk_suffix",
        "category",
        "categoryId",
    ),
    (
        "modelform",
        "unexposed",
        "is_private",
        "is_private",
    ),
    (
        "modelform",
        "non_field",
        None,
        NON_FIELD_ERROR_KEY,
    ),
    (
        "plain_form",
        "multi_word",
        "full_name",
        "fullName",
    ),
    (
        "plain_form",
        "fk_suffix",
        "category",
        "categoryId",
    ),
    (
        "plain_form",
        "unexposed",
        "note",
        "note",
    ),
    (
        "plain_form",
        "non_field",
        None,
        NON_FIELD_ERROR_KEY,
    ),
    (
        "serializer",
        "multi_word",
        "is_private",
        "isPrivate",
    ),
    (
        "serializer",
        "fk_suffix",
        "category",
        "categoryId",
    ),
    (
        "serializer",
        "rename",
        "full_name",
        "fullName",
    ),
    (
        "serializer",
        "unexposed",
        "description",
        "description",
    ),
    (
        "serializer",
        "non_field",
        None,
        NON_FIELD_ERROR_KEY,
    ),
    (
        "serializer_save",
        "multi_word",
        "is_private",
        "isPrivate",
    ),
    (
        "serializer_save",
        "fk_suffix",
        "category",
        "categoryId",
    ),
    (
        "serializer_save",
        "fk_attname",
        "category_id",
        "categoryId",
    ),
    (
        "serializer_save",
        "rename",
        "name",
        "fullName",
    ),
    (
        "serializer_save",
        "pk_alias",
        "id",
        "key",
    ),
    (
        "serializer_save",
        "unexposed",
        "description",
        "description",
    ),
    (
        "serializer_save",
        "non_field",
        None,
        NON_FIELD_ERROR_KEY,
    ),
    (
        "register",
        "multi_word",
        "first_name",
        "firstName",
    ),
    (
        "register",
        "unexposed",
        "last_name",
        "last_name",
    ),
    (
        "register",
        "non_field",
        None,
        NON_FIELD_ERROR_KEY,
    ),
    (
        "model_save",
        "multi_word",
        "is_private",
        "isPrivate",
    ),
    (
        "model_save",
        "fk_suffix",
        "category",
        "categoryId",
    ),
    (
        "model_save",
        "fk_attname",
        "category_id",
        "categoryId",
    ),
    (
        "model_save",
        "rename",
        "name",
        "title",
    ),
    (
        "model_save",
        "unexposed",
        "is_private",
        "is_private",
    ),
    (
        "model_save",
        "non_field",
        None,
        NON_FIELD_ERROR_KEY,
    ),
    (
        "model_update_save",
        "multi_word",
        "is_private",
        "isPrivate",
    ),
    (
        "model_update_save",
        "fk_attname",
        "category_id",
        "categoryId",
    ),
    (
        "modelform_save",
        "multi_word",
        "is_private",
        "isPrivate",
    ),
    (
        "modelform_save",
        "fk_suffix",
        "category",
        "categoryId",
    ),
    (
        "modelform_save",
        "fk_attname",
        "category_id",
        "categoryId",
    ),
    (
        "modelform_save",
        "unexposed",
        "is_private",
        "is_private",
    ),
    (
        "modelform_save",
        "no_such_field",
        "code",
        "code",
    ),
    (
        "modelform_save",
        "dotted",
        "shelves.1.code",
        "shelves.1.code",
    ),
    (
        "modelform_save",
        "non_field",
        None,
        NON_FIELD_ERROR_KEY,
    ),
    (
        "plain_form_save",
        "multi_word",
        "full_name",
        "fullName",
    ),
    (
        "plain_form_save",
        "fk_suffix",
        "category",
        "categoryId",
    ),
    (
        "plain_form_save",
        "fk_attname",
        "category_id",
        "category_id",
    ),
    (
        "plain_form_save",
        "no_such_field",
        "name",
        "name",
    ),
    (
        "plain_form_save",
        "dotted",
        "shelves.1.code",
        "shelves.1.code",
    ),
    (
        "plain_form_save",
        "unexposed",
        "note",
        "note",
    ),
    (
        "plain_form_save",
        "non_field",
        None,
        NON_FIELD_ERROR_KEY,
    ),
    (
        "register_save",
        "multi_word",
        "first_name",
        "firstName",
    ),
    (
        "register_save",
        "unexposed",
        "last_name",
        "last_name",
    ),
    (
        "register_save",
        "non_field",
        None,
        NON_FIELD_ERROR_KEY,
    ),
]


@pytest.mark.django_db
@pytest.mark.parametrize(
    (
        "flavor",
        "shape",
        "raised_name",
        "expected",
    ),
    _CELLS,
    ids=[f"{flavor}-{shape}" for flavor, shape, _name, _expected in _CELLS],
)
def test_validator_error_keys_to_the_input_field_sent(
    flavor: str,
    shape: str,
    raised_name: str | None,
    expected: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The flavor's validator error comes back whole under the input name, nothing written."""
    seed_data(1)
    before = _stored_names()
    errors = _RUNNERS[flavor](shape, (raised_name, "keyed failure"), monkeypatch)

    assert errors == [_keyed(expected, "keyed failure")]
    assert _stored_names() == before


@pytest.mark.django_db
def test_rename_onto_an_unexposed_model_name_shares_one_key(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A rename onto an unexposed field's model name makes two errors share one key.

    ``Meta.input_class`` exposes ``Item.name`` as ``category`` while the FK ``category``
    stays out of the input. An error on each comes back under ``category``: the renamed
    ``name`` because ``category`` is its input name, the FK because an unexposed field
    keeps its model field name. Both entries are kept; nothing refuses the shape.
    """
    seed_data(1)
    item_category_primaries()

    @strawberry.input
    class ItemNameAsCategory:
        name: str = strawberry.field(name="category")

    class CreateItem(DjangoMutation):
        class Meta:
            model = product_models.Item
            operation = "create"
            input_class = ItemNameAsCategory
            fields = ("name", "description")
            permission_classes = [AllowAll]

    def clean(_self: product_models.Item) -> None:
        raise DjangoValidationError(
            {
                "name": DjangoValidationError("on name", code="keyed"),
                "category": DjangoValidationError("on category", code="keyed"),
            },
        )

    monkeypatch.setattr(product_models.Item, "clean", clean)
    errors = _execute(
        DjangoMutationField(CreateItem),
        lambda: 'category: "keyed"',
    )
    assert errors == [_keyed("category", "on name"), _keyed("category", "on category")]


@pytest.mark.django_db
def test_decode_error_keeps_its_input_name_under_a_swapped_rename(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A decode error already names the input field and never passes through the key map.

    ``Meta.input_class`` swaps ``name`` and ``description`` (``name`` is sent as
    ``description`` and vice versa). An explicit ``null`` on input ``description`` (model
    ``name``, ``null=False``) is a decode error keyed ``description``; re-keying it as if
    it were a model name would report ``name``, the other field. A ``full_clean()`` error
    on model ``name`` in the same shape keys to ``description`` through the map.
    """
    seed_data(1)
    category_type, _item_type = item_category_primaries()

    @strawberry.input
    class ItemSwap:
        name: str | None = strawberry.field(name="description", default=None)
        description: str | None = strawberry.field(name="name", default=None)

    class CreateItem(DjangoMutation):
        class Meta:
            model = product_models.Item
            operation = "create"
            input_class = ItemSwap
            permission_classes = [AllowAll]

    decoded = _execute(
        DjangoMutationField(CreateItem),
        lambda: f'description: null, categoryId: "{_category_gid(category_type)}"',
    )
    assert decoded == [_keyed("description", "This field cannot be null.", "null")]

    registry.clear()
    category_type, _item_type = item_category_primaries()

    @strawberry.input
    class ItemSwapAgain:
        name: str | None = strawberry.field(name="description", default=None)
        description: str | None = strawberry.field(name="name", default=None)

    class CreateItemAgain(DjangoMutation):
        class Meta:
            model = product_models.Item
            operation = "create"
            input_class = ItemSwapAgain
            permission_classes = [AllowAll]

    def clean(_self: product_models.Item) -> None:
        raise _django_error(("name", "on name"))

    monkeypatch.setattr(product_models.Item, "clean", clean)
    validated = _execute(
        DjangoMutationField(CreateItemAgain),
        lambda: (
            f'description: "keyed", name: "sent", categoryId: "{_category_gid(category_type)}"'
        ),
    )
    assert validated == [_keyed("description", "on name")]


@pytest.mark.django_db
def test_constraint_listing_a_forward_key_column_keys_to_its_input(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A constraint naming a forward key by its column (``category_id``) reports ``categoryId``.

    ``Model.validate_constraints()`` keys a single-field unique error by the name the
    constraint lists, so a ``UniqueConstraint(fields=["category_id"])`` duplicate arrives
    under ``category_id``; the model key map answers that column name as well as
    ``category``.
    """
    seed_data(1)
    category_type, _item_type = item_category_primaries()
    constraint = UniqueConstraint(fields=["category_id"], name="one_item_per_keyed_category")

    # ``get_constraints`` is the seam ``validate_constraints`` reads; patching it leaves
    # ``Options``' cached constraint views (``total_unique_constraints``) untouched.
    def get_constraints(_self: product_models.Item) -> list[tuple[type[Model], list[object]]]:
        return [(product_models.Item, [constraint])]

    monkeypatch.setattr(product_models.Item, "get_constraints", get_constraints)

    class CreateItem(DjangoMutation):
        class Meta:
            model = product_models.Item
            operation = "create"
            permission_classes = [AllowAll]

    errors = _execute(
        DjangoMutationField(CreateItem),
        lambda: f'name: "second", categoryId: "{_category_gid(category_type)}"',
    )
    assert errors == [
        _keyed("categoryId", "Item with this Category already exists.", "unique"),
    ]

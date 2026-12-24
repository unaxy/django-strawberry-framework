"""Live HTTP form construction, validation and narrowed-update contracts."""

from __future__ import annotations

import asyncio
import copy
import datetime
from collections.abc import Callable, Mapping
from typing import TYPE_CHECKING, ClassVar

import pytest
import strawberry
from apps.library import models as library_models
from apps.products import models as product_models
from apps.products.services import seed_data
from apps.scalars import models as scalar_models
from apps.scalars.forms import NullableScalarSpecimenJsonForm, ScalarSpecimenSplitStampForm
from django import forms
from django.core.files.uploadedfile import SimpleUploadedFile
from django.db import connection, models
from django.http import QueryDict
from django.test.utils import CaptureQueriesContext
from django.urls import path
from django.utils.datastructures import MultiValueDict
from graphql_client import (
    JSONObject,
    SchemaMount,
    captured_sql,
    json_at,
    json_list,
    json_object,
    json_str,
    read_attr,
    response_json,
    schema_view,
    table_reads,
)
from rest_framework import serializers
from strawberry import relay
from typing_extensions import Never, override

from django_strawberry_framework import (
    DjangoFormMutation,
    DjangoModelFormMutation,
    DjangoMutationField,
    DjangoOptimizerExtension,
    DjangoSchema,
    DjangoType,
    ResourcePolicy,
    SerializerMutation,
    finalize_django_types,
)
from django_strawberry_framework.registry import registry
from django_strawberry_framework.testing import AsyncTestClient, TestClient
from django_strawberry_framework.testing.relay import global_id_for
from django_strawberry_framework.utils._narrowing import dict_of, is_dict
from django_strawberry_framework.utils.errors import NON_FIELD_ERROR_KEY
from django_strawberry_framework.utils.typing import call_forwarded, object_result
from tests._catalog_data import categories_from_seed, items_from_seed
from tests._idioms import (
    ModelSerializerBase,
    PingQuery,
    model_tables,
    saved_pk,
    with_null,
)

if TYPE_CHECKING:
    from django.forms.utils import _FilesT

pytestmark = pytest.mark.usefixtures("private_registry")


_ASYNC_ROUTE = "graphql-form-construction-async/"
_MOUNT = SchemaMount(__name__, "graphql-form-construction/", async_route=_ASYNC_ROUTE)
#: The mount's schema behind a view reading GraphQL multipart uploads.
_UPLOAD_ROUTE = "graphql-form-construction-uploads/"


def _mounted_schema() -> strawberry.Schema:
    assert _MOUNT.schema is not None
    return _MOUNT.schema


urlpatterns = [
    *_MOUNT.urlpatterns,
    path(_UPLOAD_ROUTE, schema_view(_mounted_schema, multipart_uploads_enabled=True)),
]


def _schema(mutation: type) -> DjangoSchema:
    optimizer = DjangoOptimizerExtension()
    return DjangoSchema(
        query=PingQuery,
        mutation=mutation,
        extensions=[lambda: optimizer],
        error_policy={"enabled": False},
    )


_post = _MOUNT.payload


_BRANCH_NAME_DESCRIPTION = "The library branch name."


def _shared_input_roots(description: str | None) -> dict[str, type]:
    """Mutation roots over a form and a serializer both named ``Shared``, each alone and both.

    The serializer's ``name`` carries ``description`` as its ``help_text``; the form's carries
    none, so the two generated ``SharedInput`` classes agree only when ``description`` is
    ``None``.
    """

    class BranchType(DjangoType):
        class Meta:
            model = library_models.Branch
            fields = ("name",)

    _ = BranchType

    class Shared(forms.Form):
        name = forms.CharField()

    class LibrarySerializers:
        class Shared(ModelSerializerBase[library_models.Branch]):
            name = serializers.CharField(help_text=description)

            class Meta:
                model = library_models.Branch
                fields = ("name",)

    class Submit(DjangoFormMutation):
        class Meta:
            form_class = Shared

    class Save(SerializerMutation):
        class Meta:
            serializer_class = LibrarySerializers.Shared
            operation = "create"

    @strawberry.type
    class FormOnly:
        submit = DjangoMutationField(Submit)

    @strawberry.type
    class SerializerOnly:
        save = DjangoMutationField(Save)

    @strawberry.type
    class FormFirst:
        submit = DjangoMutationField(Submit)
        save = DjangoMutationField(Save)

    @strawberry.type
    class SerializerFirst:
        save = DjangoMutationField(Save)
        submit = DjangoMutationField(Submit)

    finalize_django_types()
    return {
        "form-only": FormOnly,
        "serializer-only": SerializerOnly,
        "form-first": FormFirst,
        "serializer-first": SerializerFirst,
    }


def _published_name_descriptions(root: type) -> dict[str, object]:
    """Each mutation's ``data`` input ``name`` field description, read by introspection.

    Asserts every ``data`` argument is the one ``SharedInput`` with the one ``name`` field.
    """
    payload = _post(
        _schema(root),
        """
        {
          __schema {
            mutationType {
              fields {
                name
                args {
                  name
                  type { ofType { name inputFields { name description } } }
                }
              }
            }
          }
        }
        """,
    )
    result: dict[str, object] = {}
    for field in json_list(payload, "data", "__schema", "mutationType", "fields"):
        argument = next(arg for arg in json_list(field, "args") if json_at(arg, "name") == "data")
        input_type = json_object(argument, "type", "ofType")
        assert input_type["name"] == "SharedInput"
        (name_field,) = json_list(input_type, "inputFields")
        assert json_at(name_field, "name") == "name"
        result[json_str(field, "name")] = json_at(name_field, "description")
    return result


@pytest.mark.parametrize(
    ("root", "description", "expected"),
    [
        pytest.param("form-only", None, {"submit": None}, id="form-only"),
        pytest.param(
            "form-only",
            _BRANCH_NAME_DESCRIPTION,
            {"submit": None},
            id="form-only-beside-a-described-serializer",
        ),
        pytest.param("serializer-only", None, {"save": None}, id="serializer-only"),
        pytest.param(
            "serializer-only",
            _BRANCH_NAME_DESCRIPTION,
            {"save": _BRANCH_NAME_DESCRIPTION},
            id="serializer-only-described",
        ),
        pytest.param("form-first", None, {"submit": None, "save": None}, id="form-first"),
        pytest.param(
            "serializer-first",
            None,
            {"submit": None, "save": None},
            id="serializer-first",
        ),
    ],
)
def test_same_named_form_and_serializer_inputs_whose_fields_agree_share_one_input(
    root: str,
    description: str | None,
    expected: dict[str, object],
) -> None:
    """Same-named form and serializer inputs share one ``SharedInput`` when their fields agree.

    Each mount alone publishes its own field's description; a mount serving both, in either
    order, publishes the one input both mutations take when neither field is described.
    """
    roots = _shared_input_roots(description)

    assert _published_name_descriptions(roots[root]) == expected


def _book_status_root(basis_choices: tuple[str, str], *, include_status: bool) -> type:
    """A mutation root over two ``Book`` updates sharing one ``ModelForm``, one per basis.

    Each mutation's ``get_form_fields`` hook returns ``circulation_status`` as a
    ``ChoiceField`` over the column's own choices (``"full"``) or over a ``retired`` choice
    the column never lists (``"disjoint"``); ``include_status`` keeps the field in
    ``Meta.fields`` or narrows it out.
    """

    class BookStatusType(DjangoType):
        class Meta:
            model = library_models.Book
            fields = ("id", "title", "circulation_status")
            primary = True

    class BookStatusForm(forms.ModelForm[library_models.Book]):
        class Meta:
            model = library_models.Book
            fields = ("title", "circulation_status")

    selected = ("title", "circulation_status") if include_status else ("title",)
    choices = {
        "full": library_models.Book.CirculationStatus.choices,
        "disjoint": [("retired", "Retired")],
    }

    class UpdateBookStatusBase(DjangoModelFormMutation):
        choice_mode: ClassVar[str]

        @classmethod
        @override
        def get_form_fields(cls) -> dict[str, forms.Field]:
            return {
                "title": forms.CharField(),
                "circulation_status": forms.ChoiceField(choices=choices[cls.choice_mode]),
            }

    meta = type(
        "Meta",
        (),
        {"form_class": BookStatusForm, "operation": "update", "fields": selected},
    )
    first = type(
        "FirstUpdateBookStatus",
        (UpdateBookStatusBase,),
        {"choice_mode": basis_choices[0], "Meta": meta},
    )
    sibling = type(
        "SiblingUpdateBookStatus",
        (UpdateBookStatusBase,),
        {"choice_mode": basis_choices[1], "Meta": meta},
    )
    _ = BookStatusType

    @strawberry.type
    class Mutation:
        first_update = DjangoMutationField(first)
        sibling_update = DjangoMutationField(sibling)

    return Mutation


@pytest.mark.parametrize(
    ("basis_choices", "include_status", "slots"),
    [
        pytest.param(("full", "full"), True, ["title", "circulationStatus"], id="same-full-basis"),
        pytest.param(("full", "disjoint"), False, ["title"], id="disjoint-excluded"),
    ],
)
def test_update_mutations_whose_choice_bases_bind_share_one_published_input(
    basis_choices: tuple[str, str],
    *,
    include_status: bool,
    slots: list[str],
) -> None:
    """Two updates whose ``get_form_fields`` choice bases bind publish one ``data`` input.

    One shared full basis binds both mutations to one input carrying ``circulationStatus``;
    a disjoint basis narrowed out of ``Meta.fields`` never reaches the build, so both still
    take the one input, without the field.
    """
    mutation = _book_status_root(basis_choices, include_status=include_status)
    finalize_django_types()

    payload = _post(
        _schema(mutation),
        """
        {
          __schema {
            mutationType {
              fields { name args { name type { ofType { name inputFields { name } } } } }
            }
          }
        }
        """,
    )

    assert "errors" not in payload, payload
    published = {
        json_str(field, "name"): json_object(
            next(arg for arg in json_list(field, "args") if json_at(arg, "name") == "data"),
            "type",
            "ofType",
        )
        for field in json_list(payload, "data", "__schema", "mutationType", "fields")
    }
    assert sorted(published) == ["firstUpdate", "siblingUpdate"], payload
    assert published["siblingUpdate"] == published["firstUpdate"], payload
    fields = json_list(published["firstUpdate"], "inputFields")
    assert [json_str(field, "name") for field in fields] == slots, payload


@pytest.mark.django_db
@pytest.mark.parametrize(
    ("sent", "expected"),
    [({}, None), ({"flag": True}, True)],
    ids=["omitted", "provided-true"],
)
def test_null_boolean_field_omitted_in_mutation_uses_unset_default(
    *,
    sent: dict[str, object],
    expected: bool | None,
) -> None:
    """Omitting a ``NullBooleanField`` in the input succeeds at RUNTIME (the UNSET default).

    Baking ``bool | None`` while leaving the input field required would produce
    SDL that lets GraphQL validation accept the omit, then Strawberry would raise
    ``TypeError: missing 1 required keyword-only argument`` when constructing the
    input object. With the field
    widened to ``| None`` + ``UNSET`` the omit reaches the bound form as an
    absent value, and ``NullBooleanField`` resolves it to ``None``. A pure-SDL
    test cannot catch this - only executing the mutation with the field omitted.
    """
    captured = {}

    class NullFlagForm(forms.Form):
        flag = forms.NullBooleanField()  # Django default required=True
        name = forms.CharField()

    class Submit(DjangoFormMutation):
        class Meta:
            form_class = NullFlagForm
            permission_classes = []

        @override
        def perform_mutate(
            self,
            form: forms.BaseForm,
            info: strawberry.Info[object, object],
        ) -> None:
            captured["flag"] = form.cleaned_data["flag"]

    @strawberry.type
    class Mutation:
        submit = DjangoMutationField(Submit)

    finalize_django_types()
    schema = _schema(Mutation)
    # ``flag`` is OMITTED entirely - only ``name`` is supplied.
    res = _post(
        schema,
        "mutation($d: NullFlagFormInput!){ submit(data:$d){ ok errors{ field messages } } }",
        variables={"d": {"name": "hi", **sent}},
    )
    assert res == {"data": {"submit": {"ok": True, "errors": []}}}
    assert captured["flag"] is expected


@pytest.mark.django_db
def test_get_form_kwargs_override_waives_create_required_guard() -> None:
    """Overriding ``get_form_kwargs`` waives the create-required-narrowing guard.

    A ``Meta.fields`` narrowing dropping a still-required form field would normally
    raise at bind; the override is trusted to inject it, so the bind succeeds.
    """

    class TwoFieldForm(forms.Form):
        keep = forms.CharField()
        injected = forms.CharField()  # required, but dropped by Meta.fields

    class Submit(DjangoFormMutation):
        class Meta:
            form_class = TwoFieldForm
            fields = ("keep",)
            permission_classes = []

        @override
        def get_form_kwargs(
            self,
            info: strawberry.Info[object, object],
            *,
            data: dict[str, object],
            files: dict[str, object],
            instance: models.Model | None = None,
        ) -> dict[str, object]:
            merged = dict(data)
            merged["injected"] = "supplied"
            return {"data": merged, "files": files}

    @strawberry.type
    class Mutation:
        submit = DjangoMutationField(Submit)

    # Must NOT raise at finalize (the guard is waived).
    finalize_django_types()
    schema = _schema(Mutation)
    res = _post(
        schema,
        "mutation($d: TwoFieldFormKeepInput!){ submit(data:$d){ ok errors{ field } } }",
        variables={"d": {"keep": "k"}},
    )
    assert res == {"data": {"submit": {"ok": True, "errors": []}}}


@pytest.mark.django_db
def test_get_form_only_override_builds_the_form_and_waives_the_required_guard() -> None:
    """A ``get_form``-ONLY override is honored at bind AND at construction.

    The coarser construction hook, exercised without ``get_form_kwargs`` in the
    picture: the mutation narrows a still-required form field away, which the
    create-required-narrowing guard rejects unless a construction hook is
    overridden - so ``finalize_django_types()`` succeeding is itself the assertion
    that the ``get_form`` override is what waived the guard. The pipeline must then
    validate the very form object the override returned (not a reconstructed
    default), pinned by the sentinel the override injects reaching
    ``cleaned_data`` and the successful HTTP response.
    """

    class TwoFieldForm(forms.Form):
        keep = forms.CharField()
        injected = forms.CharField()  # required, but dropped by Meta.fields below

    captured = {}

    class Submit(DjangoFormMutation):
        class Meta:
            form_class = TwoFieldForm
            fields = ("keep",)
            permission_classes = []

        @override
        def get_form(
            self,
            info: strawberry.Info[object, object],
            *,
            data: dict[str, object],
            files: dict[str, object],
            instance: models.Model | None = None,
        ) -> forms.BaseForm:
            merged = dict(data)
            merged["injected"] = "from-get-form"
            assert not files
            return TwoFieldForm(data=merged)

        @override
        def perform_mutate(
            self,
            form: forms.BaseForm,
            info: strawberry.Info[object, object],
        ) -> None:
            captured["injected"] = form.cleaned_data["injected"]

    @strawberry.type
    class Mutation:
        submit = DjangoMutationField(Submit)

    # Must NOT raise: the narrowing dropped the required ``injected`` and only
    # ``get_form`` is overridden, so the waiver has to reach through that operand.
    finalize_django_types()
    schema = _schema(Mutation)
    res = _post(
        schema,
        "mutation($d: TwoFieldFormKeepInput!){ submit(data:$d){ ok errors{ field messages } } }",
        variables={"d": {"keep": "k"}},
    )
    assert res == {"data": {"submit": {"ok": True, "errors": []}}}
    assert captured["injected"] == "from-get-form"


def _category_pick_schema() -> tuple[DjangoSchema, type[DjangoType]]:
    """``pickAny`` over every category and ``pickScoped`` over ``Inside`` alone.

    Stores the categories ``Inside`` and ``Outside``; ``pickScoped``'s ``get_form_kwargs``
    hands the form a queryset of ``Inside``. Returns the schema and the category type.
    """
    catalog_categories = categories_from_seed(
        ("__fixture_category_0__", False),
        ("__fixture_category_1__", False),
    )

    class CategoryT(DjangoType):
        class Meta:
            model = product_models.Category
            fields = ("id", "name")
            interfaces = (relay.Node,)
            primary = True

    class CategoryPickForm(forms.Form):
        category = forms.ModelChoiceField(queryset=product_models.Category.objects.all())

        # basedpyright: the verbatim forward to forms.Form.__init__ runs through call_forwarded,
        # which the checker does not read as a super() call
        def __init__(  # pyright: ignore[reportMissingSuperCall]
            self,
            *args: object,
            allowed_categories: models.QuerySet[product_models.Category] | None = None,
            **kwargs: object,
        ) -> None:
            call_forwarded(super().__init__, args, kwargs)
            if allowed_categories is not None:
                assert isinstance(self.fields["category"], forms.ModelChoiceField)
                self.fields["category"].queryset = allowed_categories

    allowed = {}

    class PickAnyCategory(DjangoFormMutation):
        class Meta:
            form_class = CategoryPickForm
            permission_classes = []

    class PickScopedCategory(DjangoFormMutation):
        class Meta:
            form_class = CategoryPickForm
            permission_classes = []

        @override
        def get_form_kwargs(
            self,
            info: strawberry.Info[object, object],
            *,
            data: dict[str, object],
            files: dict[str, object],
            instance: models.Model | None = None,
        ) -> dict[str, object]:
            kwargs = super().get_form_kwargs(info, data=data, files=files, instance=instance)
            kwargs["allowed_categories"] = allowed["queryset"]
            return kwargs

    @strawberry.type
    class Mutation:
        pick_any = DjangoMutationField(PickAnyCategory)
        pick_scoped = DjangoMutationField(PickScopedCategory)

    finalize_django_types()
    schema = _schema(Mutation)

    allowed_category = catalog_categories[0]
    product_models.Category.objects.filter(pk=allowed_category.pk).update(
        description="",
        is_private=False,
        name="Inside",
    )
    allowed_category.refresh_from_db()
    outside = catalog_categories[1]
    product_models.Category.objects.filter(pk=outside.pk).update(
        description="",
        is_private=False,
        name="Outside",
    )
    outside.refresh_from_db()
    allowed["queryset"] = product_models.Category.objects.filter(pk=saved_pk(allowed_category))
    return schema, CategoryT


def _pick(
    schema: DjangoSchema,
    category_type: type[DjangoType],
    field_name: str,
    name: str,
) -> dict[str, object]:
    """Send the Relay id of the category ``name`` through the ``field_name`` pick mutation."""
    category = product_models.Category.objects.get(name=name)
    return _post(
        schema,
        f"mutation($d: CategoryPickFormInput!){{ {field_name}(data:$d){{ "
        "ok errors{ field messages codes } } }",
        variables={"d": {"categoryId": global_id_for(category_type, saved_pk(category))}},
    )


@pytest.mark.django_db
@pytest.mark.parametrize(
    ("field_name", "picked"),
    [("pickScoped", "Inside"), ("pickAny", "Outside")],
    ids=["scoped-inside", "unscoped-outside"],
)
def test_request_scoped_form_queryset_controls_relation_acceptance(
    *,
    field_name: str,
    picked: str,
) -> None:
    """The bound form's queryset accepts its members; an unscoped form accepts any category.

    The scoped form refuses the excluded category
    (``test_request_scoped_form_queryset_refuses_a_relation_outside_it``).
    """
    seed_data(0)
    schema, category_type = _category_pick_schema()

    result = _pick(schema, category_type, field_name, picked)

    assert result == {"data": {field_name: {"ok": True, "errors": []}}}


@pytest.mark.django_db
def test_request_scoped_form_queryset_refuses_a_relation_outside_it() -> None:
    """A category the request-scoped form queryset excludes is the field's ``invalid_choice``."""
    seed_data(0)
    schema, category_type = _category_pick_schema()

    result = _pick(schema, category_type, "pickScoped", "Outside")

    assert result == {
        "data": {
            "pickScoped": {
                "ok": False,
                "errors": [
                    {
                        "field": "categoryId",
                        "messages": [
                            "Select a valid choice. That choice is not one of the available choices.",
                        ],
                        "codes": ["invalid_choice"],
                    },
                ],
            },
        },
    }


def _confirm_update(
    data: dict[str, object],
) -> tuple[dict[str, object], product_models.Item, product_models.Category]:
    """Update item ``X`` of category ``Cat`` through a ``ModelForm`` with a required ``confirm``.

    Sends ``data``; returns the payload, the refreshed item and its category.
    """
    catalog_categories = categories_from_seed(("__fixture_category_0__", False))
    catalog_items = items_from_seed(catalog_categories[0], ("__fixture_item_0__", False))
    product_models.Entry.objects.filter(item__in=catalog_items).delete()

    class ConfirmForm(forms.ModelForm[product_models.Item]):
        confirm = forms.CharField()  # required non-model extra field

        class Meta:
            model = product_models.Item
            fields = ("name", "category")

    class CategoryT(DjangoType):
        class Meta:
            model = product_models.Category
            fields = ("id", "name")
            interfaces = (relay.Node,)
            primary = True

    assert registry.get(product_models.Category) is CategoryT

    class ItemT(DjangoType):
        class Meta:
            model = product_models.Item
            fields = ("id", "name")
            interfaces = (relay.Node,)
            primary = True

    class UpdateItem(DjangoModelFormMutation):
        class Meta:
            form_class = ConfirmForm
            operation = "update"
            permission_classes = []

    @strawberry.type
    class Mutation:
        update_item = DjangoMutationField(UpdateItem)

    finalize_django_types()
    schema = _schema(Mutation)
    cat = catalog_categories[0]
    product_models.Category.objects.filter(pk=cat.pk).update(
        description="",
        is_private=False,
        name="Cat",
    )
    cat.refresh_from_db()
    item = catalog_items[0]
    product_models.Item.objects.filter(pk=item.pk).update(
        description="",
        is_private=False,
        attachment="",
        name="X",
        category=cat,
    )
    item.refresh_from_db()
    res = _post(
        schema,
        "mutation($id: ID!, $d: ConfirmFormPartialInput!){ updateItem(id:$id, data:$d){ "
        "node{ name } errors{ field messages } } }",
        variables={"id": global_id_for(ItemT, saved_pk(item)), "d": data},
    )
    item.refresh_from_db()
    return res, item, cat


@pytest.mark.django_db
def test_required_extra_field_provided_on_update_is_written() -> None:
    """A partial update sending its required non-model extra field writes the change."""
    seed_data(1)
    res, item, cat = _confirm_update({"name": "Y", "confirm": "yes"})
    assert res == {"data": {"updateItem": {"node": {"name": "Y"}, "errors": []}}}
    assert (item.name, item.category_id) == ("Y", saved_pk(cat))


@pytest.mark.django_db
def test_required_extra_field_omitted_on_update_is_coercion_error() -> None:
    """A required non-model extra field stays required in the partial input.

    Omitting it is a GraphQL coercion error BEFORE the resolver.

    The partial input keeps a required non-model extra field required (it
    is not a model-backed field forced optional). Because a required generated
    field carries NO class default, an omitted required field is rejected at
    variable coercion rather than silently arriving as ``None`` at the resolver and
    surfacing as an in-band ``FieldError`` (which would mask the missing-input error).
    """
    seed_data(1)
    res, item, cat = _confirm_update({"name": "Y"})
    assert res == {
        "data": None,
        "errors": [
            {
                "message": (
                    "Variable '$d' has invalid value: Expected value of type "
                    "'ConfirmFormPartialInput' to include required field 'confirm', found: "
                    "{'name': 'Y'}."
                ),
                "locations": [{"line": 1, "column": 20}],
            },
        ],
    }
    assert (item.name, item.category_id) == ("X", saved_pk(cat))


def _submit_contact(message: str) -> tuple[dict[str, object], list[object]]:
    """Submit ``message`` through a plain form whose ``clean_message`` refuses ``fail``.

    Returns the payload and the messages ``perform_mutate`` received.
    """
    calls: list[object] = []

    class ContactForm(forms.Form):
        message = forms.CharField()

        def clean_message(self) -> object:
            value = dict_of(self.cleaned_data)["message"]
            if value == "fail":
                raise forms.ValidationError("nope")
            return value

    class Submit(DjangoFormMutation):
        class Meta:
            form_class = ContactForm
            permission_classes = []

        @override
        def perform_mutate(
            self,
            form: forms.BaseForm,
            info: strawberry.Info[object, object],
        ) -> None:
            calls.append(dict_of(form.cleaned_data).get("message"))

    @strawberry.type
    class Mutation:
        submit = DjangoMutationField(Submit)

    finalize_django_types()
    schema = _schema(Mutation)
    q = "mutation($d: ContactFormInput!){ submit(data:$d){ ok errors{ field messages codes } } }"
    return _post(schema, q, variables={"d": {"message": message}}), calls


@pytest.mark.django_db
def test_perform_mutate_override_runs_once_after_successful_validation() -> None:
    """A consumer's ``perform_mutate`` hook runs exactly once on a valid form."""
    result, calls = _submit_contact("go")
    assert result == {"data": {"submit": {"ok": True, "errors": []}}}
    assert calls == ["go"]


@pytest.mark.django_db
def test_perform_mutate_override_never_runs_on_a_refused_form() -> None:
    """A form its own validation refuses answers ``ok: false`` and never runs ``perform_mutate``."""
    result, calls = _submit_contact("fail")
    assert result == {
        "data": {
            "submit": {
                "ok": False,
                "errors": [{"field": "message", "messages": ["nope"], "codes": []}],
            },
        },
    }
    assert calls == []


@pytest.mark.django_db
def test_plain_form_clean_issuing_write_sql_fails_closed_before_perform_mutate() -> None:
    """A plain-form ``clean_*`` that writes is a loud refusal, never a committed side effect.

    The model-less flavor rides the write pipeline's phased alias guard: validation is
    database-read-only, so the ORM create inside ``clean_message`` raises a top-level
    ``ConfigurationError`` and the category is never stored.
    """
    seed_data(0)
    leaked = "PhaseLeak"

    class SideEffectForm(forms.Form):
        message = forms.CharField()

        def clean_message(self) -> object:
            _ = product_models.Category.objects.create(name=leaked)
            return dict_of(self.cleaned_data)["message"]

    class Submit(DjangoFormMutation):
        class Meta:
            form_class = SideEffectForm
            permission_classes = []

    @strawberry.type
    class Mutation:
        submit = DjangoMutationField(Submit)

    finalize_django_types()
    result = _post(
        _schema(Mutation),
        "mutation($d: SideEffectFormInput!){ submit(data:$d){ ok errors{ field } } }",
        variables={"d": {"message": "hi"}},
    )

    assert result["data"] is None, result
    assert [json_object(error)["message"] for error in json_list(result, "errors")] == [
        (
            "Submit: write SQL was issued on the pinned database alias 'default' OUTSIDE the "
            "mutation's write phase. Permission checks, decoding, hooks, and validation are "
            "database-read-only; writes happen only inside the flavor's save step. Move the "
            "side effect out of the read-only phase (or schedule it with "
            "transaction.on_commit)."
        ),
    ], result
    assert not product_models.Category.objects.filter(name=leaked).exists()


@pytest.mark.django_db(transaction=True)
def test_plain_form_passed_deadline_stops_before_perform_mutate_or_any_read() -> None:
    """An expired deadline stops the model-less write before ``perform_mutate`` or any SQL.

    The rejection is the typed resource-limit error on ``submit``; the hook that would store
    a category never runs, and only the schema's completion transaction opens and rolls back.
    """
    seed_data(0)
    created: list[str] = []

    class ContactForm(forms.Form):
        message = forms.CharField()

    class Submit(DjangoFormMutation):
        class Meta:
            form_class = ContactForm
            permission_classes = []

        @override
        def perform_mutate(
            self,
            form: forms.BaseForm,
            info: strawberry.Info[object, object],
        ) -> None:
            del form, info
            _ = product_models.Category.objects.create(name="ExpiredPlainForm")
            created.append("ExpiredPlainForm")

    @strawberry.type
    class Mutation:
        submit = DjangoMutationField(Submit)

    finalize_django_types()
    schema = DjangoSchema(
        query=PingQuery,
        mutation=Mutation,
        resource_policy=ResourcePolicy(execution_deadline_seconds=0.000000000001),
        error_policy={"enabled": False},
    )
    with CaptureQueriesContext(connection) as captured:
        result = _post(
            schema,
            "mutation($d: ContactFormInput!){ submit(data:$d){ ok errors{ field } } }",
            variables={"d": {"message": "hi"}},
        )

    assert result["data"] is None, result
    (error,) = json_list(result, "errors")
    assert json_object(error)["path"] == ["submit"], result
    extensions = json_object(error, "extensions")
    assert (extensions["code"], extensions["bound"]) == (
        "RESOURCE_LIMIT_EXCEEDED",
        "execution_deadline_seconds",
    ), result
    assert created == []
    assert [query["sql"].upper() for query in captured.captured_queries] == ["BEGIN", "ROLLBACK"]
    assert not product_models.Category.objects.filter(name="ExpiredPlainForm").exists()


def _update_branch_reading_changed_data(
    *,
    read: bool,
    data: dict[str, object],
) -> tuple[dict[str, object], library_models.Branch]:
    """Update ``Stable branch`` with ``data`` through a form refusing a changed ``name``.

    The form's ``clean()`` refuses a rename when ``"name"`` is in ``changed_data``; with
    ``read`` its ``get_form`` reads ``form.changed_data`` first. Returns the payload and the
    refreshed branch.
    """
    branch = library_models.Branch.objects.create(name="Stable branch", city="Before")

    class BranchForm(forms.ModelForm[library_models.Branch]):
        class Meta:
            model = library_models.Branch
            fields = ("name", "city")

        @override
        def clean(self) -> dict[str, object] | None:
            if "name" in self.changed_data:
                self.add_error(
                    "name",
                    forms.ValidationError("A branch keeps its name.", code="rename_blocked"),
                )
            return super().clean()

    class BranchNode(DjangoType):
        class Meta:
            model = library_models.Branch
            fields = ("id", "name", "city")
            interfaces = (relay.Node,)

    class UpdateBranch(DjangoModelFormMutation):
        class Meta:
            form_class = BranchForm
            operation = "update"
            permission_classes = []

        @override
        def get_form(
            self,
            info: strawberry.Info[object, object],
            *,
            data: dict[str, object],
            files: dict[str, object],
            instance: models.Model | None = None,
        ) -> forms.ModelForm[library_models.Branch]:
            form = super().get_form(info, data=data, files=files, instance=instance)
            if read:
                # Django caches ``changed_data`` on this first read: every field unbound here.
                assert form.changed_data == ["name", "city"]
            return form

    @strawberry.type
    class Mutation:
        update_branch = DjangoMutationField(UpdateBranch)

    finalize_django_types()
    result = _post(
        _schema(Mutation),
        "mutation($id: ID!, $d: BranchFormPartialInput!){ updateBranch(id:$id, data:$d){ "
        "node{ name city } errors{ field codes } } }",
        variables={"id": global_id_for(BranchNode, saved_pk(branch)), "d": data},
    )
    branch.refresh_from_db()
    return result, branch


@pytest.mark.django_db
@pytest.mark.parametrize("read", [False, True], ids=["unread-city", "read-city"])
def test_update_omitting_a_field_after_a_changed_data_read_never_reports_it_changed(
    *,
    read: bool,
) -> None:
    """``changed_data`` in ``clean()`` never names an omitted field, read early or not.

    The form's ``clean()`` refuses a rename when ``"name"`` is in ``changed_data``.
    Reading ``form.changed_data`` on the built form caches a list computed while the
    omitted ``name`` was still enabled and unbound; a city-only update still saves. The
    unread row is the control for the read; the guard itself refuses a sent new name
    (``test_a_changed_data_read_still_names_a_sent_field_changed``).
    """
    result, branch = _update_branch_reading_changed_data(read=read, data={"city": "After"})
    assert result == {
        "data": {
            "updateBranch": {"node": {"name": "Stable branch", "city": "After"}, "errors": []},
        },
    }
    assert (branch.name, branch.city) == ("Stable branch", "After")


@pytest.mark.django_db
def test_a_changed_data_read_still_names_a_sent_field_changed() -> None:
    """A sent new ``name`` is in ``changed_data`` after an early read: the guard refuses it."""
    result, branch = _update_branch_reading_changed_data(read=True, data={"name": "Renamed"})
    assert result == {
        "data": {
            "updateBranch": {
                "node": None,
                "errors": [{"field": "name", "codes": ["rename_blocked"]}],
            },
        },
    }
    assert (branch.name, branch.city) == ("Stable branch", "Before")


def _narrowed_rename(
    desired_name: str,
) -> tuple[dict[str, object], product_models.Item, product_models.Category]:
    """Rename item ``Before`` of ``Cat`` (beside ``Taken``) through a name-only update.

    The ``ModelForm`` declares ``('name', 'category')`` while the update mutation narrows the
    GraphQL input to ``('name',)``. Returns the payload, the refreshed item and its category.
    """
    catalog_categories = categories_from_seed(("__fixture_category_0__", False))
    catalog_items = items_from_seed(
        catalog_categories[0],
        ("__fixture_item_0__", False),
        ("__fixture_item_1__", False),
    )
    product_models.Entry.objects.filter(item__in=catalog_items).delete()

    class NameCategoryForm(forms.ModelForm[product_models.Item]):
        class Meta:
            model = product_models.Item
            fields = ("name", "category")

    class CategoryT(DjangoType):
        class Meta:
            model = product_models.Category
            fields = ("id", "name")
            interfaces = (relay.Node,)
            primary = True

    assert registry.get(product_models.Category) is CategoryT

    class ItemT(DjangoType):
        class Meta:
            model = product_models.Item
            fields = ("id", "name", "category")
            interfaces = (relay.Node,)
            primary = True

    class UpdateItem(DjangoModelFormMutation):
        class Meta:
            form_class = NameCategoryForm
            operation = "update"
            fields = ("name",)  # narrow the GraphQL input to name only
            permission_classes = []

    @strawberry.type
    class Mutation:
        update_item = DjangoMutationField(UpdateItem)

    finalize_django_types()
    schema = _schema(Mutation)
    # The narrowed shape gets a shape-derived input name; read it off the bound class.
    assert UpdateItem._input_class is not None
    input_name = UpdateItem._input_class.__name__
    query = (
        f"mutation($id: ID!, $d: {input_name}!){{ updateItem(id:$id, data:$d){{ "
        "node{ name category{ name } } errors{ field messages } } }"
    )
    cat = catalog_categories[0]
    product_models.Category.objects.filter(pk=cat.pk).update(
        description="",
        is_private=False,
        name="Cat",
    )
    cat.refresh_from_db()
    item = catalog_items[0]
    product_models.Item.objects.filter(pk=item.pk).update(
        description="",
        is_private=False,
        attachment="",
        name="Before",
        category=cat,
    )
    item.refresh_from_db()

    product_models.Item.objects.filter(pk=catalog_items[1].pk).update(name="Taken", category=cat)
    result = _post(
        schema,
        query,
        variables={"id": global_id_for(ItemT, saved_pk(item)), "d": {"name": desired_name}},
    )
    item.refresh_from_db()
    return result, item, cat


@pytest.mark.django_db
def test_narrowed_update_preserves_an_excluded_required_fk() -> None:
    """A ``Meta.fields``-narrowed update cleans an EXCLUDED required FK from the row.

    The ``ModelForm`` declares ``('name', 'category')`` while the update mutation narrows the
    GraphQL input to ``('name',)``. A name-only update preserves the located row's
    ``category``: the bound ``ModelForm`` validates ``category`` though it is off the wire.
    """
    seed_data(2)
    result, item, cat = _narrowed_rename("After")
    assert result == {
        "data": {
            "updateItem": {
                "node": {"name": "After", "category": {"name": cat.name}},
                "errors": [],
            },
        },
    }
    assert (item.name, item.category_id) == ("After", saved_pk(cat))


@pytest.mark.django_db
def test_narrowed_update_validates_the_constraint_against_the_preserved_fk() -> None:
    """The ``unique_item_per_category`` constraint validates against the preserved FK.

    Renaming to the name a sibling in the same category holds is the non-field error with the
    row kept, though ``category`` is off the narrowed input.
    """
    seed_data(2)
    result, item, cat = _narrowed_rename("Taken")
    assert result == {
        "data": {
            "updateItem": {
                "node": None,
                "errors": [
                    {
                        "field": NON_FIELD_ERROR_KEY,
                        "messages": ["Item with this Category and Name already exists."],
                    },
                ],
            },
        },
    }
    assert (item.name, item.category_id) == ("Before", saved_pk(cat))


def _validate_early(form: forms.BaseForm, how: str | None) -> None:
    """Validate or render ``form`` the way a ``get_form`` hook could before returning it."""
    if how == "is_valid":
        _ = form.is_valid()
    elif how == "errors":
        _ = form.errors
    elif how == "add_error":
        form.add_error(None, "Vetoed in the hook.")
    elif how == "render":
        _ = str(form["city"])


def _early_validation_refusal(mutation: str) -> str:
    """The refusal of a form ``mutation``'s ``get_form`` returned already validated."""
    return (
        f"{mutation}: the form get_form() returned was already validated; validation and a "
        "veto belong in the form's clean() or clean_<field>(), raising ValidationError."
    )


def _post_through_get_form(
    shape: str,
    form_prefix: str | None,
    how: str | None,
) -> tuple[dict[str, object], library_models.Branch, bool, list[object]]:
    """Write ``shape`` through a ``get_form`` that validates or renders its form ``how``.

    ``Kept branch`` (city ``Before``) is stored first. Returns the payload, the refreshed
    branch, whether an ``Early`` row was stored and the data ``perform_mutate`` received.
    """
    performed: list[object] = []
    branch = library_models.Branch.objects.create(name="Kept branch", city="Before")

    class BranchForm(forms.ModelForm[library_models.Branch]):
        prefix = form_prefix

        class Meta:
            model = library_models.Branch
            fields = ("name", "city")

    class NoteForm(forms.Form):
        prefix = form_prefix
        city = forms.CharField()

    class PayloadForm(forms.Form):
        payload = forms.JSONField()

    class DocumentForm(forms.Form):
        prefix = form_prefix
        document = forms.FileField()

    class BranchNode(DjangoType):
        class Meta:
            model = library_models.Branch
            fields = ("id", "name", "city")
            interfaces = (relay.Node,)

    class SpecimenNode(DjangoType):
        class Meta:
            model = scalar_models.ScalarSpecimen
            fields = ("id", "label")
            interfaces = (relay.Node,)

    assert registry.get(library_models.Branch) is BranchNode
    assert registry.get(scalar_models.ScalarSpecimen) is SpecimenNode
    create_form = ScalarSpecimenSplitStampForm if shape == "create-split" else BranchForm
    plain_form = {"plain-json": PayloadForm, "plain-file": DocumentForm}.get(shape, NoteForm)

    class CreateRow(DjangoModelFormMutation):
        class Meta:
            form_class = create_form
            operation = "create"
            permission_classes = []

        @override
        def get_form(
            self,
            info: strawberry.Info[object, object],
            *,
            data: dict[str, object],
            files: dict[str, object],
            instance: models.Model | None = None,
        ) -> forms.ModelForm[models.Model]:
            form = super().get_form(info, data=data, files=files, instance=instance)
            _validate_early(form, how)
            return form

    class UpdateRow(DjangoModelFormMutation):
        class Meta:
            form_class = BranchForm
            operation = "update"
            permission_classes = []

        @override
        def get_form(
            self,
            info: strawberry.Info[object, object],
            *,
            data: dict[str, object],
            files: dict[str, object],
            instance: models.Model | None = None,
        ) -> forms.ModelForm[models.Model]:
            form = super().get_form(info, data=data, files=files, instance=instance)
            _validate_early(form, how)
            return form

    class SubmitNote(DjangoFormMutation):
        class Meta:
            form_class = plain_form
            permission_classes = []

        @override
        def get_form(
            self,
            info: strawberry.Info[object, object],
            *,
            data: dict[str, object],
            files: dict[str, object],
            instance: models.Model | None = None,
        ) -> forms.BaseForm:
            form = super().get_form(info, data=data, files=files, instance=instance)
            _validate_early(form, how)
            return form

        @override
        def perform_mutate(
            self,
            form: forms.BaseForm,
            info: strawberry.Info[object, object],
        ) -> None:
            performed.append(dict_of(form.cleaned_data))

    @strawberry.type
    class Mutation:
        create_row = DjangoMutationField(CreateRow)
        update_row = DjangoMutationField(UpdateRow)
        submit_note = DjangoMutationField(SubmitNote)

    finalize_django_types()
    schema = _schema(Mutation)
    field, selection = {
        "create": ("createRow", "node{ __typename }"),
        "update": ("updateRow", "node{ name city }"),
        "plain": ("submitNote", "ok"),
    }[shape.split("-", maxsplit=1)[0]]
    data = {
        "create": '{name:"Early", city:"Town"}',
        "create-split": (
            '{label:"Early", occurredOn:"2024-01-02", occurredAt:"2024-01-02T03:04:05+00:00", '
            'occurredTime:"03:04:05", externalId:"7f3c8a52-1c1e-4c55-9d3e-2b6f0f1d5e01"}'
        ),
        "update": '{city:"After"}',
        "update-all": '{name:"Renamed", city:"After"}',
        "plain": '{city:"Town"}',
        "plain-json": "{payload:{a:1}}",
        "plain-file": "{document:$f}",
    }[shape]
    located = (
        f'id:"{global_id_for(BranchNode, saved_pk(branch))}", ' if field == "updateRow" else ""
    )
    document = (
        f"mutation{'($f: Upload!)' if shape == 'plain-file' else ''}{{ {field}({located}"
        f"data:{data}){{ {selection} errors{{ field codes }} }} }}"
    )
    if shape == "plain-file":
        with _MOUNT.serving(schema):
            result = TestClient().query(
                document,
                variables={"f": None},
                files={"f": SimpleUploadedFile("early.txt", b"early", content_type="text/plain")},
                assert_no_errors=False,
                url=f"/{_UPLOAD_ROUTE}",
            )
        payload = response_json(result.response)
    else:
        payload = _post(schema, document)
    branch.refresh_from_db()
    stored = (
        library_models.Branch.objects.filter(name="Early").exists()
        or scalar_models.ScalarSpecimen.objects.filter(label="Early").exists()
    )
    return payload, branch, stored, performed


@pytest.mark.django_db
@pytest.mark.parametrize(
    ("shape", "form_prefix", "how"),
    [
        pytest.param("update", None, "is_valid", id="update-is-valid"),
        pytest.param("update", None, "errors", id="update-errors-read"),
        pytest.param("update", None, "add_error", id="update-add-error"),
        pytest.param("update", None, "render", id="update-render"),
        pytest.param("update-all", None, "errors", id="update-every-field-errors-read"),
        pytest.param("create", None, "errors", id="create-errors-read"),
        pytest.param("create", "b", "errors", id="create-prefixed-errors-read"),
        pytest.param("create-split", None, "errors", id="create-split-errors-read"),
        pytest.param("plain", None, "add_error", id="plain-add-error"),
        pytest.param("plain", "n", "errors", id="plain-prefixed-errors-read"),
        pytest.param("plain-json", None, "errors", id="plain-json-errors-read"),
        pytest.param("plain-file", "n", "errors", id="plain-prefixed-file-errors-read"),
    ],
)
def test_a_form_its_get_form_hook_validated_is_refused(
    *,
    shape: str,
    form_prefix: str | None,
    how: str,
) -> None:
    """A form ``get_form`` returns already validated is refused on every write flavor.

    Each early call (``is_valid()``, ``errors``, ``add_error()``, rendering a field) on an
    update, a create and a plain form, prefixed or not, over one-key, split date-time, JSON
    and upload fields, is a top-level ``ConfigurationError`` with no row written or changed
    and no ``perform_mutate``. The same ``get_form`` override returning its form unvalidated
    saves (``test_a_form_its_get_form_hook_returns_unvalidated_is_written``).
    """
    payload, branch, stored, performed = _post_through_get_form(shape, form_prefix, how)
    mutation = {"create": "CreateRow", "update": "UpdateRow", "plain": "SubmitNote"}[
        shape.split("-", maxsplit=1)[0]
    ]
    assert payload["data"] is None, payload
    assert [json_object(error)["message"] for error in json_list(payload, "errors")] == [
        _early_validation_refusal(mutation),
    ], payload
    assert (stored, performed) == (False, [])
    assert (branch.name, branch.city) == ("Kept branch", "Before")


@pytest.mark.django_db
def test_a_form_its_get_form_hook_returns_unvalidated_is_written() -> None:
    """A ``get_form`` override returning its form unvalidated saves the update it builds."""
    payload, branch, _, _ = _post_through_get_form("update", None, None)
    assert payload == {
        "data": {"updateRow": {"node": {"name": "Kept branch", "city": "After"}, "errors": []}},
    }
    assert (branch.name, branch.city) == ("Kept branch", "After")


@pytest.mark.django_db
@pytest.mark.parametrize(
    "case",
    [
        "object",
        "list",
        "string",
        "consumer-value",
        "consumer-python-value",
        "consumer-dropped",
    ],
)
def test_json_input_survives_a_copied_form_mapping(case: str) -> None:
    """A form may copy data without changing how a typed JSON value is presented.

    A value the hook binds that JSON cannot encode (a ``date``), or a key it drops, is
    the consumer's and reaches the form as bound.
    """
    seen: list[object] = []

    class PayloadForm(forms.Form):
        payload = forms.JSONField(required=False)

    class Submit(DjangoFormMutation):
        class Meta:
            form_class = PayloadForm
            permission_classes = []

        @override
        def get_form_kwargs(
            self,
            info: strawberry.Info[object, object],
            *,
            data: dict[str, object],
            files: dict[str, object],
            instance: models.Model | None = None,
        ) -> dict[str, object]:
            copied = copy.deepcopy(data)
            if case == "consumer-value":
                copied["payload"] = '{"source":"consumer"}'
            elif case == "consumer-python-value":
                copied["payload"] = {"on": datetime.date(2026, 1, 2)}
            elif case == "consumer-dropped":
                del copied["payload"]
            return super().get_form_kwargs(info, data=copied, files=files, instance=instance)

        @override
        def perform_mutate(
            self,
            form: forms.BaseForm,
            info: strawberry.Info[object, object],
        ) -> None:
            del info
            seen.append(dict_of(form.cleaned_data)["payload"])

    @strawberry.type
    class Mutation:
        submit = DjangoMutationField(Submit)

    finalize_django_types()
    values: dict[str, object] = {
        "object": {},
        "list": [],
        "string": "unquoted",
        "consumer-value": {},
        "consumer-python-value": {},
        "consumer-dropped": {},
    }
    value = values[case]
    payload = _post(
        _schema(Mutation),
        "mutation($value: JSON) { submit(data:{payload:$value}){ ok errors{ field } } }",
        {"value": value},
    )
    assert payload == {"data": {"submit": {"ok": True, "errors": []}}}
    expected: dict[str, object] = {
        "consumer-value": {"source": "consumer"},
        "consumer-python-value": {"on": datetime.date(2026, 1, 2)},
        "consumer-dropped": None,
    }
    assert seen == [expected.get(case, value)]


def _sibling_json_declarations(
    seen: dict[bool, list[object]],
) -> dict[str, Callable[[], type[DjangoFormMutation]]]:
    """Declarers of two mutations over ``SiblingJsonForm``, text and two-part ``payload`` widgets.

    Each records its cleaned ``payload`` in ``seen`` under whether it uses the parts widget.
    """

    class TwoTextParts(forms.MultiWidget):
        def __init__(self) -> None:
            super().__init__((forms.TextInput(), forms.TextInput()))

        @override
        def decompress(self, value: object) -> list[None]:
            return [None, None]

    class SiblingJsonForm(forms.Form):
        payload = forms.JSONField(required=False)

    class Submit(DjangoFormMutation):
        use_parts: ClassVar[bool]

        @classmethod
        def _payload_field(cls) -> forms.JSONField:
            widget = TwoTextParts() if cls.use_parts else forms.Textarea()
            return forms.JSONField(required=False, widget=widget)

        @classmethod
        @override
        def get_form_fields(cls) -> dict[str, forms.Field]:
            return {"payload": cls._payload_field()}

        @override
        def get_form(
            self,
            info: strawberry.Info[object, object],
            *,
            data: dict[str, object],
            files: dict[str, object],
            instance: models.Model | None = None,
        ) -> forms.BaseForm:
            form = super().get_form(info, data=data, files=files, instance=instance)
            form.fields["payload"] = type(self)._payload_field()
            return form

        @override
        def perform_mutate(
            self,
            form: forms.BaseForm,
            info: strawberry.Info[object, object],
        ) -> None:
            seen[self.use_parts].append(dict_of(form.cleaned_data)["payload"])

    def declare_text() -> type[DjangoFormMutation]:
        class WriteJsonText(Submit):
            use_parts = False

            class Meta:
                form_class = SiblingJsonForm
                permission_classes = []

        return WriteJsonText

    def declare_parts() -> type[DjangoFormMutation]:
        class SplitJsonParts(Submit):
            use_parts = True

            class Meta:
                form_class = SiblingJsonForm
                permission_classes = []

        return SplitJsonParts

    return {"text": declare_text, "parts": declare_parts}


_WRITE_JSON_TEXT = "mutation($value: JSON) { write(data:{payload:$value}){ ok errors{ field } } }"


@pytest.mark.django_db
def test_a_lone_json_text_declaration_cleans_the_json_text_sent() -> None:
    """A text-widget JSON mutation declared alone cleans the JSON string ``"null"`` as sent."""
    seen: dict[bool, list[object]] = {False: [], True: []}
    text = _sibling_json_declarations(seen)["text"]()

    @strawberry.type
    class TextOnly:
        write = DjangoMutationField(text)

    finalize_django_types()
    payload = _post(_schema(TextOnly), _WRITE_JSON_TEXT, {"value": "null"})

    assert payload == {"data": {"write": {"ok": True, "errors": []}}}
    assert seen == {False: ["null"], True: []}


@pytest.mark.django_db
@pytest.mark.parametrize(
    "order",
    [
        pytest.param(("text", "parts"), id="text-first"),
        pytest.param(("parts", "text"), id="parts-first"),
    ],
)
def test_json_presentation_is_stable_across_sibling_declarations(order: tuple[str, ...]) -> None:
    """Sibling mutations share an input shape and clean JSON with their own widgets.

    Declared in either order, the two-part sibling cleans the list sent through its parts
    widget and the text sibling still cleans the JSON string ``"null"`` as sent, both over one
    published ``SiblingJsonFormInput``.
    """
    seen: dict[bool, list[object]] = {False: [], True: []}
    declare = _sibling_json_declarations(seen)
    mutations = {name: declare[name]() for name in order}

    @strawberry.type
    class WithParts:
        write = DjangoMutationField(mutations["text"])
        split = DjangoMutationField(mutations["parts"])

    finalize_django_types()
    schema = _schema(WithParts)
    parts = _post(
        schema,
        "mutation($value: JSON) { split(data:{payload:$value}){ ok errors{ field } } }",
        {"value": ["north", "south"]},
    )
    payload = _post(schema, _WRITE_JSON_TEXT, {"value": "null"})

    assert parts == {"data": {"split": {"ok": True, "errors": []}}}
    assert payload == {"data": {"write": {"ok": True, "errors": []}}}
    assert seen == {False: ["null"], True: [["north", "south"]]}
    sdl = schema.as_str()
    assert sdl.count("input SiblingJsonFormInput {") == 1
    assert sdl.count("data: SiblingJsonFormInput!") == 2


@pytest.mark.django_db
@pytest.mark.parametrize("write_operation", ["create", "update"])
@pytest.mark.parametrize(
    "sent",
    [
        pytest.param({"a": ["x", {"b": "y"}]}, id="object"),
        pytest.param([1, "two"], id="list"),
        pytest.param("hi", id="string"),
    ],
)
def test_json_input_survives_a_query_dict_form_mapping(write_operation: str, sent: object) -> None:
    """A ``get_form`` binding the package's values as a ``QueryDict`` stores the JSON value sent.

    The hook keeps each value as its key's one entry (``setlist``, never its text), so the
    ``forms.JSONField`` over the JSON ``payload`` is handed its JSON text on a copy of the
    ``QueryDict`` and stores the value as sent, while ``label`` keeps its one value rather
    than being read as the key's value list. On create, and on update over a stored object.
    """

    class SpecimenNode(DjangoType):
        class Meta:
            model = scalar_models.NullableScalarSpecimen
            fields = ("id", "label", "payload")
            interfaces = (relay.Node,)

    class WriteSpecimen(DjangoModelFormMutation):
        class Meta:
            form_class = NullableScalarSpecimenJsonForm
            operation = write_operation
            permission_classes = []

        @override
        def get_form(
            self,
            info: strawberry.Info[object, object],
            *,
            data: dict[str, object],
            files: dict[str, object],
            instance: models.Model | None = None,
        ) -> NullableScalarSpecimenJsonForm:
            posted = QueryDict(mutable=True)
            for key, value in data.items():
                _ = object_result(posted.setlist, key, [value])
            specimen = (
                instance if isinstance(instance, scalar_models.NullableScalarSpecimen) else None
            )
            return NullableScalarSpecimenJsonForm(posted, instance=specimen)

    @strawberry.type
    class Mutation:
        write_specimen = DjangoMutationField(WriteSpecimen)

    finalize_django_types()
    label = "written" if write_operation == "create" else "renamed"
    located = ""
    if write_operation == "update":
        stored = scalar_models.NullableScalarSpecimen.objects.create(
            label="stored",
            payload={"k": "v"},
        )
        located = f'id:"{global_id_for(SpecimenNode, saved_pk(stored))}", '
    payload = _post(
        _schema(Mutation),
        f'mutation($value: JSON) {{ writeSpecimen({located}data:{{label:"{label}", '
        "payload:$value}){ node{ label payload } errors{ field codes } } }",
        {"value": sent},
    )
    assert payload == {
        "data": {"writeSpecimen": {"node": {"label": label, "payload": sent}, "errors": []}},
    }
    rows = list(scalar_models.NullableScalarSpecimen.objects.values_list("label", "payload"))
    assert rows == [(label, sent)], rows


@pytest.mark.django_db
def test_omitted_relation_uses_the_value_from_djangos_initial_hook() -> None:
    """The actual initial can name a replacement even if the stored choice key is empty."""
    old = library_models.Branch.objects.create(name="")
    replacement = library_models.Branch.objects.create(name="Replacement")
    shelf = library_models.Shelf.objects.create(code="Before", branch=old)
    reads: list[str] = []

    class ShelfType(DjangoType):
        class Meta:
            model = library_models.Shelf
            fields = ("code",)

    class ShelfForm(forms.ModelForm[library_models.Shelf]):
        branch = forms.ModelChoiceField(
            queryset=library_models.Branch.objects.all(),
            to_field_name="name",
        )

        class Meta:
            model = library_models.Shelf
            fields = ("code", "branch")

        @override
        def get_initial_for_field(self, field: forms.Field, field_name: str) -> object:
            if field_name == "branch":
                reads.append(field_name)
                return replacement.name
            return object_result(super().get_initial_for_field, field, field_name)

    class UpdateShelf(DjangoModelFormMutation):
        class Meta:
            form_class = ShelfForm
            operation = "update"
            permission_classes = []

    @strawberry.type
    class Mutation:
        update_shelf = DjangoMutationField(UpdateShelf)

    finalize_django_types()
    assert registry.get(library_models.Shelf) is ShelfType
    result = _post(
        _schema(Mutation),
        'mutation($id: ID!) { updateShelf(id:$id,data:{code:"After"}) '
        "{ result{ code } errors{ field codes } } }",
        {"id": str(shelf.pk)},
    )
    assert result == {"data": {"updateShelf": {"result": {"code": "After"}, "errors": []}}}
    shelf.refresh_from_db()
    assert shelf.branch_id == replacement.pk
    assert reads == ["branch"]


@pytest.mark.django_db
def test_omitted_callable_initial_is_resolved_once() -> None:
    """The widget check and Django's disabled field see the same resolved initial."""
    branch = library_models.Branch.objects.create(name="Before", city="Old")
    reads: list[str] = []

    def initial() -> str:
        name = f"Initial {len(reads) + 1}"
        reads.append(name)
        return name

    class BranchType(DjangoType):
        class Meta:
            model = library_models.Branch
            fields = ("name", "city")

    class BranchForm(forms.ModelForm[library_models.Branch]):
        class Meta:
            model = library_models.Branch
            fields = ("name", "city")

    class UpdateBranch(DjangoModelFormMutation):
        class Meta:
            form_class = BranchForm
            operation = "update"
            permission_classes = []

        @override
        def get_form_kwargs(
            self,
            info: strawberry.Info[object, object],
            *,
            data: dict[str, object],
            files: dict[str, object],
            instance: models.Model | None = None,
        ) -> dict[str, object]:
            kwargs = super().get_form_kwargs(info, data=data, files=files, instance=instance)
            return {**kwargs, "initial": {"name": initial}}

    @strawberry.type
    class Mutation:
        update_branch = DjangoMutationField(UpdateBranch)

    finalize_django_types()
    assert registry.get(library_models.Branch) is BranchType
    result = _post(
        _schema(Mutation),
        'mutation($id: ID!) { updateBranch(id:$id,data:{city:"New"}) '
        "{ result{ name city } errors{ field codes } } }",
        {"id": str(branch.pk)},
    )
    assert result == {
        "data": {"updateBranch": {"result": {"name": "Initial 1", "city": "New"}, "errors": []}},
    }
    branch.refresh_from_db()
    assert (branch.name, branch.city) == ("Initial 1", "New")
    assert reads == ["Initial 1"]


@pytest.mark.django_db
@pytest.mark.parametrize(
    (
        "source",
        "sent",
        "cleaned",
        "stored",
    ),
    [
        pytest.param(
            "omitted",
            {},
            {"flag": "original"},
            {"flag": "original"},
            id="omitted",
        ),
        pytest.param(
            "consumer-edit",
            {},
            {"flag": "original"},
            {"flag": "original", "normalized": True, "consumer": True},
            id="consumer-edit",
        ),
        pytest.param(
            "provided",
            {"payload": {"flag": "replacement"}},
            {"flag": "replacement"},
            {"flag": "replacement", "normalized": True},
            id="provided",
        ),
    ],
)
def test_json_field_cleaning_runs_once_and_preserves_an_omitted_value(
    source: str,
    sent: dict[str, object],
    cleaned: dict[str, object],
    stored: dict[str, object],
) -> None:
    """Field normalization alone keeps stored JSON; an explicit hook edit is saved.

    The field's ``clean()`` runs once, on the stored value when ``payload`` is omitted.
    """
    row = scalar_models.NullableScalarSpecimen.objects.create(
        label="Before",
        payload={"flag": "original"},
    )
    cleaned_inputs: list[dict[object, object]] = []

    class NormalizingJson(forms.JSONField):
        @override
        def clean(self, value: object) -> object:
            cleaned = object_result(super().clean, value)
            if is_dict(cleaned):
                cleaned_inputs.append(dict(cleaned))
                cleaned["normalized"] = True
            return cleaned

    class SpecimenType(DjangoType):
        class Meta:
            model = scalar_models.NullableScalarSpecimen
            fields = ("label",)

    class SpecimenForm(forms.ModelForm[scalar_models.NullableScalarSpecimen]):
        payload = NormalizingJson(required=False)

        class Meta:
            model = scalar_models.NullableScalarSpecimen
            fields = ("label", "payload")

        def clean_payload(self) -> object:
            payload = dict_of(self.cleaned_data)["payload"]
            if source == "consumer-edit" and is_dict(payload):
                payload["consumer"] = True
            return payload

    class Update(DjangoModelFormMutation):
        class Meta:
            form_class = SpecimenForm
            operation = "update"
            permission_classes = []

    @strawberry.type
    class Mutation:
        update = DjangoMutationField(Update)

    finalize_django_types()
    assert registry.get(scalar_models.NullableScalarSpecimen) is SpecimenType
    payload = _post(
        _schema(Mutation),
        "mutation($id:ID!, $input:SpecimenFormPartialInput!) { update(id:$id,data:$input) "
        "{ result{ label } errors{ field } } }",
        {"id": str(row.pk), "input": {"label": "After", **sent}},
    )
    assert payload == {"data": {"update": {"result": {"label": "After"}, "errors": []}}}
    row.refresh_from_db()
    assert row.label == "After"
    assert cleaned_inputs == [cleaned]
    assert row.payload == stored


@pytest.mark.django_db
@pytest.mark.parametrize(
    ("source", "stored"),
    [
        ("field-clean", ""),
        ("form-clean", ""),
        ("initial", ""),
        ("nothing", "  Kept  "),
    ],
)
def test_a_consumer_clear_of_an_omitted_column_with_a_default_is_written(
    source: str,
    stored: str,
) -> None:
    """An empty value the form sets for an omitted column is written over the column's default.

    Django keeps a defaulted column whose field cleaned empty with nothing posted, which on
    an update would keep the stored value and drop the form's own. A form that sets nothing
    keeps the stored value as stored.
    """
    branch = library_models.Branch.objects.create(name="Before", city="  Kept  ")

    class BranchType(DjangoType):
        class Meta:
            model = library_models.Branch
            fields = ("name", "city")

    class BranchForm(forms.ModelForm[library_models.Branch]):
        class Meta:
            model = library_models.Branch
            fields = ("name", "city")

        def clean_city(self) -> object:
            return "" if source == "field-clean" else dict_of(self.cleaned_data)["city"]

        @override
        def clean(self) -> None:
            if source == "form-clean":
                self.cleaned_data["city"] = ""

        @override
        def get_initial_for_field(self, field: forms.Field, field_name: str) -> object:
            if source == "initial" and field_name == "city":
                return ""
            return object_result(super().get_initial_for_field, field, field_name)

    class UpdateBranch(DjangoModelFormMutation):
        class Meta:
            form_class = BranchForm
            operation = "update"
            permission_classes = []

    @strawberry.type
    class Mutation:
        update_branch = DjangoMutationField(UpdateBranch)

    finalize_django_types()
    assert registry.get(library_models.Branch) is BranchType
    result = _post(
        _schema(Mutation),
        'mutation($id: ID!) { updateBranch(id:$id,data:{name:"After"}) '
        "{ result{ name city } errors{ field codes } } }",
        {"id": str(branch.pk)},
    )
    assert result == {
        "data": {"updateBranch": {"result": {"name": "After", "city": stored}, "errors": []}},
    }
    branch.refresh_from_db()
    assert (branch.name, branch.city) == ("After", stored)


@pytest.mark.django_db
def test_a_hook_cleaning_another_value_with_the_field_keeps_the_omitted_value() -> None:
    """A ``clean_<field>`` running the field's ``clean()`` on another value keeps the stored one.

    Django's own cleaning of the omitted column is what is compared with the stored value;
    the hook's second ``clean()`` call cleans a value of its own.
    """
    row = scalar_models.NullableScalarSpecimen.objects.create(
        label="Before",
        payload={"flag": "original"},
    )
    cleaned_inputs: list[dict[object, object]] = []

    class NormalizingJson(forms.JSONField):
        @override
        def clean(self, value: object) -> object:
            cleaned = object_result(super().clean, value)
            if is_dict(cleaned):
                cleaned_inputs.append(dict(cleaned))
                cleaned["normalized"] = True
            return cleaned

    class SpecimenType(DjangoType):
        class Meta:
            model = scalar_models.NullableScalarSpecimen
            fields = ("label",)

    class SpecimenForm(forms.ModelForm[scalar_models.NullableScalarSpecimen]):
        payload = NormalizingJson(required=False)

        class Meta:
            model = scalar_models.NullableScalarSpecimen
            fields = ("label", "payload")

        def clean_payload(self) -> object:
            _ = object_result(self.fields["payload"].clean, {"probe": True})
            return dict_of(self.cleaned_data)["payload"]

    class Update(DjangoModelFormMutation):
        class Meta:
            form_class = SpecimenForm
            operation = "update"
            permission_classes = []

    @strawberry.type
    class Mutation:
        update = DjangoMutationField(Update)

    finalize_django_types()
    assert registry.get(scalar_models.NullableScalarSpecimen) is SpecimenType
    payload = _post(
        _schema(Mutation),
        "mutation($id:ID!, $input:SpecimenFormPartialInput!) { update(id:$id,data:$input) "
        "{ result{ label } errors{ field } } }",
        {"id": str(row.pk), "input": {"label": "After"}},
    )
    assert payload == {"data": {"update": {"result": {"label": "After"}, "errors": []}}}
    row.refresh_from_db()
    assert (row.label, row.payload) == ("After", {"flag": "original"})
    assert cleaned_inputs == [{"flag": "original"}, {"probe": True}]


@pytest.mark.django_db
def test_a_clean_the_form_sets_on_its_field_is_the_fields_clean_after_the_request() -> None:
    """A ``clean`` consumer code sets on a form's field object is that field's ``clean`` again.

    The package observes the omitted column's cleaning through the field object and
    leaves the form's own ``clean`` in place once validation ends. The ``get_form`` hook
    sets it here as a form ``__init__`` would, on the built form's field.
    """
    row = scalar_models.NullableScalarSpecimen.objects.create(
        label="Before",
        payload={"flag": "original"},
    )
    cleaned: list[object] = []
    built: list[forms.ModelForm[scalar_models.NullableScalarSpecimen]] = []

    def consumer_clean(value: object) -> object:
        cleaned.append(value)
        return object_result(forms.JSONField.clean, built[0].fields["payload"], value)

    class SpecimenType(DjangoType):
        class Meta:
            model = scalar_models.NullableScalarSpecimen
            fields = ("label",)

    class SpecimenForm(forms.ModelForm[scalar_models.NullableScalarSpecimen]):
        class Meta:
            model = scalar_models.NullableScalarSpecimen
            fields = ("label", "payload")

    class Update(DjangoModelFormMutation):
        class Meta:
            form_class = SpecimenForm
            operation = "update"
            permission_classes = []

        @override
        def get_form(
            self,
            info: strawberry.Info[object, object],
            *,
            data: dict[str, object],
            files: dict[str, object],
            instance: models.Model | None = None,
        ) -> forms.ModelForm[scalar_models.NullableScalarSpecimen]:
            form = super().get_form(info, data=data, files=files, instance=instance)
            form.fields["payload"].clean = consumer_clean
            built.append(form)
            return form

    @strawberry.type
    class Mutation:
        update = DjangoMutationField(Update)

    finalize_django_types()
    assert registry.get(scalar_models.NullableScalarSpecimen) is SpecimenType
    payload = _post(
        _schema(Mutation),
        "mutation($id:ID!, $input:SpecimenFormPartialInput!) { update(id:$id,data:$input) "
        "{ result{ label } errors{ field } } }",
        {"id": str(row.pk), "input": {"label": "After"}},
    )
    assert payload == {"data": {"update": {"result": {"label": "After"}, "errors": []}}}
    row.refresh_from_db()
    assert (row.label, row.payload) == ("After", {"flag": "original"})
    assert cleaned == [{"flag": "original"}]
    assert len(built) == 1
    assert vars(built[0].fields["payload"])["clean"] is consumer_clean


@pytest.mark.django_db
def test_an_unchanged_empty_permitted_form_leaves_an_explicit_null_column_stored() -> None:
    """An ``empty_permitted`` form whose data matches its initial cleans no field.

    Django's ``full_clean`` returns before any field cleaning, so an explicit ``null``
    the hook's ``initial`` already matches writes nothing: the row keeps its value.
    """
    row = scalar_models.NullableScalarSpecimen.objects.create(label="Kept", score=1.5)

    class SpecimenType(DjangoType):
        class Meta:
            model = scalar_models.NullableScalarSpecimen
            fields = ("label",)

    class SpecimenForm(forms.ModelForm[scalar_models.NullableScalarSpecimen]):
        class Meta:
            model = scalar_models.NullableScalarSpecimen
            fields = ("label", "score")

    class Update(DjangoModelFormMutation):
        class Meta:
            form_class = SpecimenForm
            operation = "update"
            permission_classes = []

        @override
        def get_form_kwargs(
            self,
            info: strawberry.Info[object, object],
            *,
            data: dict[str, object],
            files: dict[str, object],
            instance: models.Model | None = None,
        ) -> dict[str, object]:
            kwargs = super().get_form_kwargs(info, data=data, files=files, instance=instance)
            kwargs.update(
                empty_permitted=True,
                use_required_attribute=False,
                initial={"score": None},
            )
            return kwargs

    @strawberry.type
    class Mutation:
        update = DjangoMutationField(Update)

    finalize_django_types()
    assert registry.get(scalar_models.NullableScalarSpecimen) is SpecimenType
    with CaptureQueriesContext(connection) as captured:
        payload = _post(
            _schema(Mutation),
            "mutation($id:ID!, $input:SpecimenFormPartialInput!) { update(id:$id,data:$input) "
            "{ result{ label } errors{ field } } }",
            {"id": str(row.pk), "input": {"score": None}},
        )
    assert payload == {"data": {"update": {"result": {"label": "Kept"}, "errors": []}}}
    row.refresh_from_db()
    assert (row.label, row.score) == ("Kept", 1.5)
    # The statement itself, never the ``SELECT ... FOR UPDATE`` row lock PostgreSQL takes first.
    updates = [sql for sql in captured_sql(captured) if sql.lstrip().startswith("UPDATE")]
    # The one row write stores the score the row held.
    assert table_reads(updates, "scalars_nullablescalarspecimen") == {
        "scalars_nullablescalarspecimen": 1,
    }, updates
    assert '"score" = 1.5,' in updates[0]


# ---------------------------------------------------------------------------
# An empty value over a column with a default, a uniqueness rule or a check
# ---------------------------------------------------------------------------

_DEFAULT_DAY = datetime.date(2001, 1, 1)
_STORED_DAY = datetime.date(2020, 2, 3)
_WRITTEN: dict[str, object] = {"data": {"write": {"result": {"title": "New"}, "errors": []}}}


def _row_model(
    constraints: tuple[models.BaseConstraint, ...] = (),
    **attrs: object,
) -> type[models.Model]:
    """An unmanaged model of a ``title`` beside ``attrs``: its other columns and methods.

    Each column is a copy, so one a ``parametrize`` row holds joins a fresh model per test.
    """
    meta = {"app_label": "products", "managed": False, "constraints": list(constraints)}
    return type(
        "FormRow",
        (models.Model,),
        {
            "__module__": __name__,
            "title": models.TextField(),
            "Meta": type("Meta", (), meta),
            **{name: copy.deepcopy(value) for name, value in attrs.items()},
        },
    )


def _row_form(model_class: type[models.Model], **attrs: object) -> type[forms.BaseForm]:
    """A ``ModelForm`` named ``RowForm`` over every column, declaring ``attrs``."""
    meta = type("Meta", (), {"model": model_class, "fields": "__all__"})
    return type("RowForm", (forms.ModelForm,), {"Meta": meta, **attrs})


def _no_initial(_form: forms.BaseForm, _field: forms.Field, _name: str) -> None:
    """A form's own ``get_initial_for_field``, answering ``None`` for every field."""


def _multivalue_form_kwargs(
    self: DjangoModelFormMutation,
    info: strawberry.Info[object, object],
    *,
    data: dict[str, object],
    files: dict[str, object],
    instance: models.Model | None = None,
) -> dict[str, object]:
    """A ``get_form_kwargs`` binding each value as the one entry of a ``MultiValueDict``."""
    kwargs = DjangoModelFormMutation.get_form_kwargs(
        self,
        info,
        data=data,
        files=files,
        instance=instance,
    )
    kwargs["data"] = MultiValueDict({name: [value] for name, value in data.items()})
    return kwargs


def _row_schema(
    model_class: type[models.Model],
    form_class: type[forms.BaseForm],
    operation: str,
    hooks: Mapping[str, object],
) -> DjangoSchema:
    """A ``write`` mutation running ``operation`` through ``form_class``, declaring ``hooks``."""

    class RowType(DjangoType):
        class Meta:
            model = model_class
            fields = ("title",)

    _ = RowType
    meta: dict[str, object] = {
        "form_class": form_class,
        "operation": operation,
        "permission_classes": [],
    }
    write_row = type(
        "WriteRow",
        (DjangoModelFormMutation,),
        {"Meta": type("Meta", (), meta), **hooks},
    )

    @strawberry.type
    class Mutation:
        write = DjangoMutationField(write_row)

    finalize_django_types()
    return _schema(Mutation)


def _post_over(
    transport: str,
    schema: DjangoSchema,
    query: str,
    variables: Mapping[str, object],
) -> JSONObject:
    """POST ``query`` to the mount's ``transport`` route (``sync`` or ``async``)."""
    if transport == "sync":
        return _post(schema, query, variables)

    async def send() -> JSONObject:
        result = await AsyncTestClient(path=f"/{_ASYNC_ROUTE}").query(
            query,
            variables=variables,
            assert_no_errors=False,
        )
        return response_json(result.response)

    with _MOUNT.serving(schema):
        return asyncio.run(send())


def _create_row(
    model_class: type[models.Model],
    form_class: type[forms.BaseForm],
    transport: str,
    data: Mapping[str, object],
    hooks: Mapping[str, object] | None = None,
) -> JSONObject:
    """Create a row from ``data`` over ``transport``."""
    return _post_over(
        transport,
        _row_schema(model_class, form_class, "create", hooks or {}),
        "mutation($data: RowFormInput!) { write(data:$data) "
        "{ result{ title } errors{ field messages codes path } } }",
        {"data": data},
    )


def _update_row(
    model_class: type[models.Model],
    form_class: type[forms.BaseForm],
    transport: str,
    data: Mapping[str, object],
    stored: Mapping[str, object],
    hooks: Mapping[str, object] | None = None,
) -> JSONObject:
    """Update a row titled ``Old`` and holding ``stored`` from ``data`` over ``transport``."""
    row = model_class._base_manager.create(title="Old", **stored)
    return _post_over(
        transport,
        _row_schema(model_class, form_class, "update", hooks or {}),
        "mutation($id: ID!, $data: RowFormPartialInput!) { write(id:$id,data:$data) "
        "{ result{ title } errors{ field messages codes path } } }",
        {"id": str(saved_pk(row)), "data": data},
    )


def _write_row(
    operation: str,
    model_class: type[models.Model],
    form_class: type[forms.BaseForm],
    transport: str,
    data: Mapping[str, object],
    stored: Mapping[str, object],
    hooks: Mapping[str, object] | None = None,
) -> JSONObject:
    """Create a row, or update one holding ``stored``, as ``operation`` names."""
    if operation == "create":
        return _create_row(model_class, form_class, transport, data, hooks)
    return _update_row(model_class, form_class, transport, data, stored, hooks)


def _rows(model_class: type[models.Model], *columns: str) -> list[tuple[object, ...]]:
    """Every stored row's ``columns``, oldest first."""
    return list(model_class._base_manager.order_by("pk").values_list(*columns))


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("transport", ["sync", "async"])
@pytest.mark.parametrize(("operation", "kept"), [("create", 7), ("update", 9)])
@pytest.mark.parametrize(
    "hooks",
    [
        pytest.param({}, id="package-mapping"),
        pytest.param({"get_form_kwargs": _multivalue_form_kwargs}, id="multivalue-hook"),
    ],
)
@pytest.mark.parametrize("prefix", [None, "pfx"])
def test_a_null_under_a_select_date_widget_clears_a_column_with_a_default(
    prefix: str | None,
    hooks: Mapping[str, object],
    operation: str,
    kept: int,
    transport: str,
) -> None:
    """A ``null`` sent to a ``SelectDateWidget`` field stores ``NULL``, never the default.

    The widget reads its date under ``value`` but looks for ``value_year``, ``value_month``
    and ``value_day`` alone to tell whether one was posted, and Django keeps a defaulted
    column whose field cleaned empty with nothing posted. The form also declares
    ``value_year``, the key of one of those parts, over a column of its own: the omitted
    sibling keeps its default on a create and its stored value on an update.
    """
    model_class = _row_model(
        value=models.DateField(null=True, blank=True, default=_DEFAULT_DAY),
        value_year=models.IntegerField(null=True, blank=True, default=7),
    )
    form_class = _row_form(
        model_class,
        value=forms.DateField(required=False, widget=forms.SelectDateWidget),
        prefix=prefix,
    )
    with model_tables(model_class):
        payload = _write_row(
            operation,
            model_class,
            form_class,
            transport,
            {"title": "New", "value": None},
            {"value": _STORED_DAY, "value_year": 9},
            hooks,
        )
        assert payload == _WRITTEN
        assert _rows(model_class, "title", "value", "value_year") == [("New", None, kept)]


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("transport", ["sync", "async"])
@pytest.mark.parametrize("operation", ["create", "update"])
@pytest.mark.parametrize(
    "sent",
    [pytest.param({}, id="omitted"), pytest.param({"value": None}, id="null")],
)
@pytest.mark.parametrize("column_class", [models.IntegerField, models.DateField])
def test_empty_text_over_a_unique_column_is_stored_as_null(
    column_class: type[models.Field[Never, object]],
    sent: dict[str, object],
    operation: str,
    transport: str,
) -> None:
    """A ``""`` a ``CharField`` cleans for no value is stored as ``NULL``, unique or not.

    The column stores no ``""``, so its uniqueness query would raise ``ValueError`` (an
    integer) or refuse the row with a form-wide error (a date).
    """
    model_class = _row_model(value=column_class(null=True, blank=True, unique=True))
    form_class = _row_form(model_class, value=forms.CharField(required=False))
    with model_tables(model_class):
        payload = _write_row(
            operation,
            model_class,
            form_class,
            transport,
            {"title": "New", **sent},
            {"value": None},
        )
        assert payload == _WRITTEN
        assert _rows(model_class, "title", "value") == [("New", None)]


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("transport", ["sync", "async"])
def test_a_null_under_a_widget_two_fields_share_leaves_the_omitted_one_its_default(
    transport: str,
) -> None:
    """A ``null`` sent to one of two fields over one widget object clears that column alone.

    The form's ``__init__`` gives both fields one ``SelectDateWidget``: the create sends
    ``value`` a ``null`` and omits ``other``, whose column takes its default.
    """
    model_class = _row_model(
        value=models.DateField(null=True, blank=True, default=_DEFAULT_DAY),
        other=models.DateField(null=True, blank=True, default=_DEFAULT_DAY),
    )
    widget = forms.SelectDateWidget()

    def share_widget(self: forms.BaseForm, *args: object, **kwargs: object) -> None:
        _ = call_forwarded(forms.ModelForm[models.Model].__init__, (self, *args), kwargs)
        self.fields["value"].widget = self.fields["other"].widget = widget

    form_class = _row_form(model_class, __init__=share_widget)
    with model_tables(model_class):
        payload = _create_row(
            model_class,
            form_class,
            transport,
            {"title": "New", "value": None},
        )
        assert payload == _WRITTEN
        assert _rows(model_class, "title", "value", "other") == [("New", None, _DEFAULT_DAY)]


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("transport", ["sync", "async"])
@pytest.mark.parametrize("sent", [None, "2022-03-04"])
@pytest.mark.parametrize(
    "null",
    [pytest.param(True, id="nullable"), pytest.param(False, id="not-null")],
)
def test_a_disabled_select_date_field_sent_on_a_create_keeps_the_default(
    sent: str | None,
    transport: str,
    *,
    null: bool,
) -> None:
    """A create's ``disabled`` field reads nothing sent, so its column takes the default.

    The form's own initial is empty, so the default never reaches the disabled field.
    """
    column = with_null(models.DateField(blank=True, default=_DEFAULT_DAY), null)
    model_class = _row_model(value=column)
    form_class = _row_form(
        model_class,
        value=forms.DateField(required=False, disabled=True, widget=forms.SelectDateWidget),
        get_initial_for_field=_no_initial,
    )
    with model_tables(model_class):
        payload = _create_row(
            model_class,
            form_class,
            transport,
            {"title": "New", "value": sent},
        )
        assert payload == _WRITTEN
        assert _rows(model_class, "title", "value") == [("New", _DEFAULT_DAY)]


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("transport", ["sync", "async"])
def test_an_omitted_unique_column_with_a_default_is_checked_as_stored(transport: str) -> None:
    """Uniqueness reads the ``NULL`` an omitted column stores, never the ``""`` its field cleans.

    Another row holds the ``""``: the update changes ``title`` alone, so the two rows never
    collide.
    """
    model_class = _row_model(
        value=models.TextField(null=True, blank=True, unique=True, default="default"),
    )
    form_class = _row_form(model_class, value=forms.CharField(required=False))
    with model_tables(model_class):
        _ = model_class._base_manager.create(title="Other", value="")
        payload = _update_row(
            model_class,
            form_class,
            transport,
            {"title": "New"},
            {"value": None},
        )
        assert payload == _WRITTEN
        assert _rows(model_class, "title", "value") == [("Other", ""), ("New", None)]


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("transport", ["sync", "async"])
@pytest.mark.parametrize(
    (
        "column",
        "form_field",
        "held",
        "written",
    ),
    [
        pytest.param(
            models.DateField(null=True, blank=True, default=_DEFAULT_DAY),
            forms.DateField(required=False),
            _STORED_DAY,
            None,
            id="none-over-a-nullable-date",
        ),
        pytest.param(
            models.TextField(blank=True, default="default"),
            forms.CharField(required=False),
            "held",
            "",
            id="empty-text-over-text",
        ),
    ],
)
def test_an_empty_initial_a_column_with_a_default_can_hold_is_written(
    column: models.Field[Never, object],
    form_field: forms.Field,
    held: object,
    written: object,
    transport: str,
) -> None:
    """An omitted column whose form initial is empty takes the empty value, the consumer's own."""
    model_class = _row_model(value=column)
    form_class = _row_form(model_class, value=form_field, get_initial_for_field=_no_initial)
    with model_tables(model_class):
        payload = _update_row(
            model_class,
            form_class,
            transport,
            {"title": "New"},
            {"value": held},
        )
        assert payload == _WRITTEN
        assert _rows(model_class, "title", "value") == [("New", written)]


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("transport", ["sync", "async"])
@pytest.mark.parametrize(
    ("column", "form_field", "held"),
    [
        pytest.param(
            models.IntegerField(blank=True, default=7),
            forms.IntegerField(required=False),
            5,
            id="none-over-a-not-null-number",
        ),
        pytest.param(
            models.DateField(null=True, blank=True, default=_DEFAULT_DAY),
            forms.CharField(required=False),
            _STORED_DAY,
            id="empty-text-over-a-nullable-date",
        ),
    ],
)
def test_an_empty_initial_a_column_with_a_default_cannot_hold_keeps_the_stored_value(
    column: models.Field[Never, object],
    form_field: forms.Field,
    held: object,
    transport: str,
) -> None:
    """An omitted column whose form initial is an empty value it cannot store is left alone."""
    model_class = _row_model(value=column)
    form_class = _row_form(model_class, value=form_field, get_initial_for_field=_no_initial)
    with model_tables(model_class):
        payload = _update_row(
            model_class,
            form_class,
            transport,
            {"title": "New"},
            {"value": held},
        )
        assert payload == _WRITTEN
        assert _rows(model_class, "title", "value") == [("New", held)]


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("transport", ["sync", "async"])
def test_an_empty_text_initial_over_a_foreign_key_with_a_default_keeps_the_stored_key(
    transport: str,
) -> None:
    """An omitted foreign key whose ``CharField`` initial cleans to ``""`` keeps its stored key."""
    default = library_models.Branch.objects.create(name="Default")
    held = library_models.Branch.objects.create(name="Held")
    model_class = _row_model(
        value=models.ForeignKey(
            library_models.Branch,
            on_delete=models.CASCADE,
            null=True,
            blank=True,
            default=saved_pk(default),
            related_name="+",
        ),
    )
    form_class = _row_form(
        model_class,
        value=forms.CharField(required=False),
        get_initial_for_field=_no_initial,
    )
    with model_tables(model_class):
        payload = _update_row(
            model_class,
            form_class,
            transport,
            {"title": "New"},
            {"value_id": saved_pk(held)},
        )
        assert payload == _WRITTEN
        assert _rows(model_class, "title", "value_id") == [("New", saved_pk(held))]


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("transport", ["sync", "async"])
@pytest.mark.parametrize("widget", [forms.DateInput, forms.SelectDateWidget])
def test_a_value_a_model_clean_sets_outlasts_its_own_clean_fields_call(
    widget: type[forms.Widget],
    transport: str,
) -> None:
    """A model ``clean()`` filling a sent ``null`` keeps its value when it runs ``clean_fields()``."""

    def fill_then_clean_fields(row: models.Model) -> None:
        if read_attr(row, "value") is None:
            vars(row)["value"] = _STORED_DAY
        row.clean_fields()

    model_class = _row_model(
        value=models.DateField(null=True, blank=True, default=_DEFAULT_DAY),
        clean=fill_then_clean_fields,
    )
    form_class = _row_form(model_class, value=forms.DateField(required=False, widget=widget))
    with model_tables(model_class):
        payload = _create_row(
            model_class,
            form_class,
            transport,
            {"title": "New", "value": None},
        )
        assert payload == _WRITTEN
        assert _rows(model_class, "title", "value") == [("New", _STORED_DAY)]


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("transport", ["sync", "async"])
@pytest.mark.parametrize(("operation", "kept"), [("create", "default"), ("update", "held")])
def test_a_null_a_widget_reads_as_omitted_keeps_the_column(
    operation: str,
    kept: str,
    transport: str,
) -> None:
    """A widget whose ``value_omitted_from_data`` calls an empty value omitted has the say."""

    class BlankIsOmitted(forms.TextInput):
        @override
        def value_omitted_from_data(
            self,
            data: Mapping[str, object],
            files: _FilesT,
            name: str,
        ) -> bool:
            return not data.get(name)

    model_class = _row_model(
        value=models.TextField(null=True, blank=True, default="default"),
    )
    form_class = _row_form(
        model_class,
        value=forms.CharField(required=False, widget=BlankIsOmitted),
    )
    with model_tables(model_class):
        payload = _write_row(
            operation,
            model_class,
            form_class,
            transport,
            {"title": "New", "value": None},
            {"value": "held"},
        )
        assert payload == _WRITTEN
        assert _rows(model_class, "title", "value") == [("New", kept)]


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("transport", ["sync", "async"])
@pytest.mark.parametrize(
    ("column", "constraints", "error"),
    [
        pytest.param(
            models.IntegerField(null=True, blank=True, unique_for_date="day"),
            (),
            {
                "field": "value",
                "messages": ["Value must be unique for Day date."],
                "codes": ["unique_for_date"],
                "path": ["value"],
            },
            id="unique-for-date",
        ),
        pytest.param(
            models.IntegerField(null=True, blank=True),
            (
                models.UniqueConstraint(
                    fields=["title"],
                    condition=models.Q(value__isnull=True),
                    name="one_untyped",
                    violation_error_code="one_untyped",
                    violation_error_message="One untyped row per title.",
                ),
            ),
            {
                "field": NON_FIELD_ERROR_KEY,
                "messages": ["One untyped row per title."],
                "codes": ["one_untyped"],
                "path": [],
            },
            id="conditional-unique",
        ),
    ],
)
def test_empty_text_beside_a_row_holding_null_fails_the_uniqueness_null_fails(
    column: models.Field[Never, object],
    constraints: tuple[models.BaseConstraint, ...],
    error: dict[str, object],
    transport: str,
) -> None:
    """A ``""`` a ``CharField`` cleans over an integer column is checked as the ``NULL`` it stores.

    Another row holds the same title and day and a ``NULL``. Each rule refuses a second one
    with its own message, and nothing is written.
    """
    model_class = _row_model(constraints, value=column, day=models.DateField())
    form_class = _row_form(model_class, value=forms.CharField(required=False))
    with model_tables(model_class):
        _ = model_class._base_manager.create(title="New", value=None, day=_STORED_DAY)
        payload = _create_row(
            model_class,
            form_class,
            transport,
            {"title": "New", "value": None, "day": _STORED_DAY.isoformat()},
        )
        assert payload == {"data": {"write": {"result": None, "errors": [error]}}}
        assert _rows(model_class, "title", "value", "day") == [("New", None, _STORED_DAY)]


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("transport", ["sync", "async"])
def test_empty_text_fails_the_check_constraint_null_fails(transport: str) -> None:
    """A ``""`` a ``CharField`` cleans over an integer column fails a check refusing ``NULL``.

    The constraint answers with its own message, and nothing is written.
    """
    needs_value = models.CheckConstraint(
        condition=models.Q(value__isnull=False) | models.Q(day__lt=_STORED_DAY),
        name="needs_value",
        violation_error_code="needs_value",
        violation_error_message="A value is needed.",
    )
    model_class = _row_model(
        (needs_value,),
        value=models.IntegerField(null=True, blank=True),
        day=models.DateField(),
    )
    form_class = _row_form(model_class, value=forms.CharField(required=False))
    with model_tables(model_class):
        payload = _create_row(
            model_class,
            form_class,
            transport,
            {"title": "New", "value": None, "day": _STORED_DAY.isoformat()},
        )
        assert payload == {
            "data": {
                "write": {
                    "result": None,
                    "errors": [
                        {
                            "field": NON_FIELD_ERROR_KEY,
                            "messages": ["A value is needed."],
                            "codes": ["needs_value"],
                            "path": [],
                        },
                    ],
                },
            },
        }
        assert _rows(model_class, "title", "value", "day") == []

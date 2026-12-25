"""Form-mutation construction, omitted-field, binding and save-time seam tests.

Package-side contracts include generated input and returned-form identities, private
data/file mappings, original exception details and optimizer-plan state. Consumer-visible
construction hooks, scoped choices, narrowed updates, an empty value over a column with a
default or a uniqueness or check rule, and the plain form's write-phase guard and expired
deadline live in ``examples/fakeshop/test_query/test_form_construction_api.py``; a blank,
``null`` or omitted value a save refuses or stores lives in
``test_form_empty_values_api.py`` beside it, a field whose widget reads several form-data
keys in ``test_form_widget_parts_api.py``, and what an update stores for an omitted column
or a JSON form field in ``test_form_omitted_values_api.py``; omitted relation keys,
replacement and decode refusals (a hidden Relay many-to-many member and an ``async def
get_queryset`` relation target included) live in
``examples/fakeshop/test_query/test_form_relation_binding_api.py``, and a bound form's
choices and instance disagreeing with its mutation in ``test_form_agreement_api.py`` beside
it. An explicit ``null`` the form coerces to a storable value is answered over HTTP by the
shipped prefixed item forms and ``updateItemViaForm`` in ``test_products_api.py``, and on a
required image by a holder form in ``test_uploads_api.py``, where file clears and disabled
file fields live too.

The shipped form surfaces are exercised by ``test_products_api.py``,
``test_library_api.py``, ``test_scalars_mutation_api.py`` and
``test_uploads_api.py`` under ``examples/fakeshop/test_query/``.

A decimal the database cannot hold lives in
``examples/fakeshop/test_query/test_decimal_writes_api.py``. What a consumer's validation
overrides and form hooks do to a write lives in
``examples/fakeshop/test_query/test_form_update_hooks_api.py``. An ``OverflowError`` a plain
form's ``is_valid()`` raises propagates.
"""

from __future__ import annotations

import itertools
from collections.abc import Callable, Iterator
from enum import Enum
from types import SimpleNamespace
from typing import TYPE_CHECKING, TypeAlias

import pytest
import strawberry
from apps.library import models as library_models
from apps.products import models as product_models
from apps.products.services import seed_data
from apps.scalars import models as scalars_models
from django import forms
from django.core.files.uploadedfile import SimpleUploadedFile
from django.db import connection, models
from django.test.utils import CaptureQueriesContext
from strawberry import relay
from strawberry.types.base import get_object_definition
from strawberry.types.enum import StrawberryEnumDefinition
from typing_extensions import Never, override

from django_strawberry_framework import (
    DjangoFormMutation,
    DjangoModelFormMutation,
    DjangoMutationField,
    DjangoOptimizerExtension,
    DjangoSchema,
    DjangoType,
    finalize_django_types,
)
from django_strawberry_framework.exceptions import ConfigurationError
from django_strawberry_framework.forms import resolvers as form_resolvers
from django_strawberry_framework.forms.resolvers import (
    _decode_form_relation_multi,
)
from django_strawberry_framework.mutations.resolvers import StepFailure
from django_strawberry_framework.optimizer.plans import OptimizationPlan
from django_strawberry_framework.registry import registry
from django_strawberry_framework.testing.relay import global_id_for
from django_strawberry_framework.utils._narrowing import (
    enum_value,
    read_attr,
    require_instance,
)
from django_strawberry_framework.utils.errors import (
    FieldError,
)
from django_strawberry_framework.utils.input_values import UNSET
from django_strawberry_framework.utils.querysets import SyncMisuseError, visible_related_object
from tests._catalog_data import categories_from_seed
from tests._generated_inputs import keyword_constructor as _keyword_constructor
from tests._idioms import (
    TEST_ASYNC_RECOURSE,
    AllowAll,
    PingQuery,
    async_identity_hook,
    model_tables,
    saved_pk,
)
from tests._info import make_info, unread_info

if TYPE_CHECKING:
    # Each field's descriptor types as django-stubs declares them (set type, get type), spelled
    # out because the checker runs without the django-stubs mypy plugin that would infer them.
    _Text: TypeAlias = models.TextField[str, str]


pytestmark = pytest.mark.usefixtures("isolate_global_registry")


_name_counter = itertools.count(1)


def _uniq(prefix: str) -> str:
    return f"{prefix}-{next(_name_counter)}"


def _schema(mutation_type: type) -> strawberry.Schema:
    """A probe schema over ``mutation_type``, with response-boundary masking OFF.

    This file's subject is the FORM mutation pipeline. Two rows prove it fails
    closed by reading the message the pipeline itself raised - the write-phase
    ``ConfigurationError`` and the relation-hook ``SyncMisuseError`` - and the
    spec-048 error policy would replace both with its stable production message.
    These schemas therefore opt out (``error_policy={"enabled": False}``) instead of
    pretending an in-process probe is a debug deployment; the masking contract is
    pinned in ``tests/test_error_policy.py`` and the live tier.
    """
    optimizer = DjangoOptimizerExtension()
    return DjangoSchema(
        query=PingQuery,
        mutation=mutation_type,
        extensions=[lambda: optimizer],
        error_policy={"enabled": False},
    )


# ---------------------------------------------------------------------------
# Products Item/Category ModelForm fixtures (FK + unique_item_per_category)
# ---------------------------------------------------------------------------


def _item_model_form() -> type[forms.ModelForm[product_models.Item]]:
    class ItemModelForm(forms.ModelForm[product_models.Item]):
        class Meta:
            model = product_models.Item
            fields = ("name", "category", "is_private")

    return ItemModelForm


def _build_item_form_schema(
    *,
    category_get_queryset: object = None,
    item_get_queryset: object = None,
    permission_classes: list[type] | None = None,
) -> tuple[
    strawberry.Schema,
    tuple[
        type[DjangoType],
        type[DjangoType],
        type[DjangoModelFormMutation],
        type[DjangoModelFormMutation],
    ],
]:
    """Declare Item/Category Relay primaries + a create/update ModelForm mutation."""
    perms = permission_classes if permission_classes is not None else [AllowAll]

    category_body: dict[str, object] = {
        "Meta": type(
            "Meta",
            (),
            {"model": product_models.Category, "fields": ("id", "name"), "primary": True},
        ),
    }
    if category_get_queryset is not None:
        category_body["get_queryset"] = category_get_queryset
    CategoryT = type("CategoryT", (DjangoType, relay.Node), category_body)

    item_body: dict[str, object] = {
        "Meta": type(
            "Meta",
            (),
            {"model": product_models.Item, "fields": ("id", "name", "category"), "primary": True},
        ),
    }
    if item_get_queryset is not None:
        item_body["get_queryset"] = item_get_queryset
    ItemT = type("ItemT", (DjangoType, relay.Node), item_body)

    form_cls = _item_model_form()
    # Build via ``type(...)`` so the ``Meta`` body can carry the parameterized
    # ``permission_classes`` (a nested ``class Meta:`` body cannot read the
    # enclosing function's parameter name).
    create_meta = {"form_class": form_cls, "operation": "create", "permission_classes": perms}
    update_meta = {"form_class": form_cls, "operation": "update", "permission_classes": perms}
    CreateItem = type(
        "CreateItem",
        (DjangoModelFormMutation,),
        {"Meta": type("Meta", (), create_meta)},
    )
    UpdateItem = type(
        "UpdateItem",
        (DjangoModelFormMutation,),
        {"Meta": type("Meta", (), update_meta)},
    )

    @strawberry.type
    class Mutation:
        create_item = DjangoMutationField(CreateItem)
        update_item = DjangoMutationField(UpdateItem)

    finalize_django_types()
    return _schema(Mutation), (
        CategoryT,
        ItemT,
        CreateItem,
        UpdateItem,
    )


_CREATE = (
    "mutation($d: ItemModelFormInput!){ createItem(data:$d){ "
    "node{ id name category{ name } } errors{ field messages } } }"
)

# ---------------------------------------------------------------------------
# decode split: form-key / choice-enum unwrap (unit tier)
# ---------------------------------------------------------------------------


@pytest.mark.django_db
def test_decode_split_relation_lands_under_form_key_not_id_attr() -> None:
    """``categoryId`` decodes to ``{"category": pk}`` in ``provided_data``.

    Wire write-through is
    ``test_products_api.py::test_create_item_via_form_category_id_writes_through_form_category_field``;
    this pins the internal form-key (not ``category_id``).
    """
    seed_data(0)
    catalog_categories = categories_from_seed(("__fixture_category_0__", False))
    (
        _schema,
        (
            CategoryT,
            _ItemT,
            CreateItem,
            _U,
        ),
    ) = _build_item_form_schema()
    cat = catalog_categories[0]
    product_models.Category.objects.filter(pk=cat.pk).update(
        description="",
        is_private=False,
        name=_uniq("Cat"),
    )
    cat.refresh_from_db()
    input_cls = CreateItem._input_class
    assert input_cls is not None
    data = _keyword_constructor(input_cls)(
        name="X",
        category_id=global_id_for(CategoryT, saved_pk(cat)),
    )
    info = make_info(context=SimpleNamespace())
    decoded = form_resolvers._decode_form_data(
        CreateItem,
        data,
        info,
        instance=None,
        specs=CreateItem._input_field_specs,
    )
    assert not isinstance(decoded, StepFailure)
    provided_data, provided_files, omitted = decoded
    assert omitted == frozenset()
    # The form key is "category" (the form field name), NOT "category_id".
    assert provided_data["category"] == saved_pk(cat)
    assert "category_id" not in provided_data
    assert provided_files == {}


@pytest.mark.django_db
def test_decode_split_upload_lands_in_files_never_data() -> None:
    """An ``Upload`` field lands in ``provided_files``, never ``provided_data``."""

    class MediaForm(forms.ModelForm[scalars_models.MediaSpecimen]):
        class Meta:
            model = scalars_models.MediaSpecimen
            fields = ("label", "attachment", "image")

    class MediaT(DjangoType):
        class Meta:
            model = scalars_models.MediaSpecimen
            fields = ("id", "label")
            primary = True

    assert registry.get(scalars_models.MediaSpecimen) is MediaT

    class CreateMedia(DjangoModelFormMutation):
        class Meta:
            form_class = MediaForm
            operation = "create"
            permission_classes = [AllowAll]

    @strawberry.type
    class Mutation:
        create_media = DjangoMutationField(CreateMedia)

    finalize_django_types()
    _schema(Mutation)
    upload = SimpleUploadedFile("a.txt", b"hello")
    image = SimpleUploadedFile("a.png", b"\x89PNG\r\n")
    input_cls = CreateMedia._input_class
    assert input_cls is not None
    data = _keyword_constructor(input_cls)(label="L", attachment=upload, image=image)
    info = make_info(context=SimpleNamespace())
    decoded = form_resolvers._decode_form_data(
        CreateMedia,
        data,
        info,
        instance=None,
        specs=CreateMedia._input_field_specs,
    )
    assert not isinstance(decoded, StepFailure)
    provided_data, provided_files, omitted = decoded
    assert omitted == frozenset()
    assert set(provided_files) == {"attachment", "image"}
    assert "attachment" not in provided_data
    assert "image" not in provided_data
    assert provided_data == {"label": "L"}


@pytest.mark.django_db
def test_decode_unwraps_choice_enum_to_raw_value() -> None:
    """A scalar choice-enum member is unwrapped to its raw Django value in ``provided_data``."""

    class BookForm(forms.ModelForm[library_models.Book]):
        class Meta:
            model = library_models.Book
            fields = ("title", "circulation_status", "shelf")

    class ShelfT(DjangoType, relay.Node):
        class Meta:
            model = library_models.Shelf
            fields = ("id", "code")
            primary = True

    assert registry.get(library_models.Shelf) is ShelfT

    class BookT(DjangoType, relay.Node):
        class Meta:
            model = library_models.Book
            fields = ("id", "title")
            primary = True

    assert registry.get(library_models.Book) is BookT

    class CreateBook(DjangoModelFormMutation):
        class Meta:
            form_class = BookForm
            operation = "create"
            permission_classes = [AllowAll]

    @strawberry.type
    class Mutation:
        create_book = DjangoMutationField(CreateBook)

    finalize_django_types()
    _schema(Mutation)
    input_cls = CreateBook._input_class
    assert input_cls is not None
    # The circulation_status field resolves to a generated enum; grab the member.
    status_attr = next(
        f.python_name
        for f in get_object_definition(input_cls, strict=True).fields
        if f.python_name.startswith("circulation")
    )
    enum_def = next(
        f.type
        for f in get_object_definition(input_cls, strict=True).fields
        if f.python_name == status_attr
    )
    # Strawberry wraps a choice enum in a ``StrawberryEnumDefinition``; the python
    # enum is ``.wrapped_cls``. Resolve the member whose value is "available".
    assert isinstance(enum_def, StrawberryEnumDefinition)
    enum_cls = enum_def.wrapped_cls
    assert issubclass(enum_cls, Enum)
    member = next(m for m in enum_cls if enum_value(m) == "available")
    data = input_cls(**{status_attr: member, "title": "T", "shelf_id": UNSET})
    info = make_info(context=SimpleNamespace())
    decoded = form_resolvers._decode_form_data(
        CreateBook,
        data,
        info,
        instance=None,
        specs=CreateBook._input_field_specs,
    )
    assert not isinstance(decoded, StepFailure)
    provided_data, _files, omitted = decoded
    assert omitted == frozenset()
    assert provided_data["circulation_status"] == "available"


# ---------------------------------------------------------------------------
# get_form_kwargs / get_form hooks
# ---------------------------------------------------------------------------


def test_construction_hook_does_not_change_the_generated_input_class_identity() -> None:
    """Identical form field bases share one input class across construction-hook overrides.

    Input class identity is private; runtime scoped-choice acceptance lives in
    examples/fakeshop/test_query/test_form_construction_api.py::
    test_request_scoped_form_queryset_controls_relation_acceptance and its refusal in
    examples/fakeshop/test_query/test_form_construction_api.py::
    test_request_scoped_form_queryset_refuses_a_relation_outside_it.
    """

    class CategoryT(DjangoType):
        class Meta:
            model = product_models.Category
            fields = ("id", "name")
            interfaces = (relay.Node,)
            primary = True

    class CategoryPickForm(forms.Form):
        category = forms.ModelChoiceField(queryset=product_models.Category.objects.all())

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
            kwargs["prefix"] = "scoped"
            return kwargs

    @strawberry.type
    class Mutation:
        pick_any = DjangoMutationField(PickAnyCategory)
        pick_scoped = DjangoMutationField(PickScopedCategory)

    assert registry.get(product_models.Category) is CategoryT
    finalize_django_types()
    _schema(Mutation)
    assert PickAnyCategory._input_class is not None
    assert PickAnyCategory._input_class is PickScopedCategory._input_class
    definition = get_object_definition(PickAnyCategory._input_class, strict=True)
    assert definition.name == "CategoryPickFormInput"
    assert {field.python_name for field in definition.fields} == {"category_id"}


def test_bound_form_validation_preserves_the_construction_hooks_returned_object() -> None:
    """The internal bound-form result retains the exact object returned by get_form.

    HTTP publishes the injected cleaned value; a response has no form identity.
    """

    class TwoFieldForm(forms.Form):
        keep = forms.CharField()
        injected = forms.CharField()

    returned_form = TwoFieldForm(data={"keep": "k", "injected": "from-get-form"})

    class Submit(DjangoFormMutation):
        class Meta:
            form_class = TwoFieldForm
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
            return returned_form

    finalize_django_types()
    bound, errors = form_resolvers._bound_form_or_field_errors(
        Submit,
        Submit(),
        unread_info(),
        ({"keep": "k"}, {}, frozenset()),
        instance=None,
        specs=Submit._input_field_specs,
    )
    assert errors is None
    assert bound is not None
    assert bound is returned_form
    assert bound.cleaned_data == {"keep": "k", "injected": "from-get-form"}


# ---------------------------------------------------------------------------
# plain-form ok + errors payload + perform_mutate default / override
# ---------------------------------------------------------------------------


def test_plain_form_pipeline_rides_shared_write_skeleton(monkeypatch: pytest.MonkeyPatch) -> None:
    """Plain form is a decode/write rider of ``run_write_pipeline_sync``, not a second orchestration."""
    seen: dict[str, object] = {}

    def fake_pipeline(
        _mutation_cls: object,
        _info: object,
        _data: object,
        id_: object,
        *,
        decode_step: object,
        write_step: object,
        tail_step: object = None,
    ) -> str:
        seen["id"] = id_
        seen["decode_step"] = decode_step
        seen["write_step"] = write_step
        seen["tail_step"] = tail_step
        return "ridden"

    class PlainForm(forms.Form):
        name = forms.CharField()

    class Submit(DjangoFormMutation):
        class Meta:
            form_class = PlainForm
            permission_classes = []

    monkeypatch.setattr(form_resolvers, "run_write_pipeline_sync", fake_pipeline)
    # The dispatcher reads the executing schema's input names once, for both steps.
    result = form_resolvers._run_form_pipeline_sync(
        Submit,
        info=make_info(),
        data="data",
        id_="unset-id",
    )
    assert result == "ridden"
    assert seen["id"] == "unset-id"
    assert callable(seen["decode_step"])
    assert callable(seen["write_step"])
    assert seen["tail_step"] is None


@pytest.mark.django_db
def test_sync_create_meeting_async_get_queryset_raises_the_sync_misuse_class() -> None:
    """The refused async ``get_queryset`` coroutine surfaces as a ``SyncMisuseError``.

    The message, the nulled ``data`` and the unwritten row live in
    ``examples/fakeshop/test_query/test_form_relation_binding_api.py::test_sync_form_create_meeting_an_async_relation_hook_is_a_sync_misuse_error``;
    the exception class rides only ``original_error``, which no response carries.
    """
    seed_data(0)
    catalog_categories = categories_from_seed(("__fixture_category_0__", False))

    CategoryT = type(
        "CategoryT",
        (DjangoType, relay.Node),
        {
            "Meta": type(
                "Meta",
                (),
                {"model": product_models.Category, "fields": ("id", "name"), "primary": True},
            ),
            "get_queryset": classmethod(async_identity_hook),
        },
    )

    class ItemT(DjangoType, relay.Node):
        class Meta:
            model = product_models.Item
            fields = ("id", "name")
            primary = True

    assert registry.get(product_models.Item) is ItemT

    form_cls = _item_model_form()

    class CreateItem(DjangoModelFormMutation):
        class Meta:
            form_class = form_cls
            operation = "create"
            permission_classes = [AllowAll]

    @strawberry.type
    class Mutation:
        create_item = DjangoMutationField(CreateItem)

    finalize_django_types()
    schema = _schema(Mutation)
    cat = catalog_categories[0]
    product_models.Category.objects.filter(pk=cat.pk).update(
        description="",
        is_private=False,
        name=_uniq("Cat"),
    )
    cat.refresh_from_db()
    res = schema.execute_sync(
        "mutation($d: ItemModelFormInput!){ createItem(data:$d){ node{ name } errors{ field } } }",
        variable_values={
            "d": {"name": "X", "categoryId": global_id_for(CategoryT, saved_pk(cat))},
        },
    )
    assert res.errors is not None
    assert any(isinstance(e.original_error, SyncMisuseError) for e in res.errors)


# ---------------------------------------------------------------------------
# Re-fetch plan shape (the ModelForm re-fetch rides the 036 re-fetch path) - load-bearing
# ---------------------------------------------------------------------------


@pytest.mark.django_db
def test_modelform_refetch_keeps_select_related_and_introduces_no_projection() -> None:
    """The ModelForm re-fetch plan KEEPS ``select_related`` and introduces no ``.only(...)``.

    ``dst_optimizer_plan`` is not a wire field. Nested ``category { name }`` on
    live ``createItemViaForm`` proves the relation came back; this pins the plan the
    mutation operation builds: the selection's columns recorded, the projection
    flag off.
    """
    seed_data(0)
    catalog_categories = categories_from_seed(("__fixture_category_0__", False))
    (
        schema,
        (
            CategoryT,
            _ItemT,
            _C,
            _U,
        ),
    ) = _build_item_form_schema()
    cat = catalog_categories[0]
    product_models.Category.objects.filter(pk=cat.pk).update(
        description="",
        is_private=False,
        name=_uniq("Cat"),
    )
    cat.refresh_from_db()
    ctx = SimpleNamespace()
    res = schema.execute_sync(
        _CREATE,
        variable_values={
            "d": {"name": "G", "categoryId": global_id_for(CategoryT, saved_pk(cat))},
        },
        context_value=ctx,
    )
    assert res.errors is None, res.errors
    plan = require_instance(read_attr(ctx, "dst_optimizer_plan"), OptimizationPlan)
    # The relation selection (`category { name }`) is planned via select_related.
    assert plan.select_related == ("category",)
    # The columns are recorded; a MUTATION plan never introduces a projection.
    assert plan.introduce_projection is False
    assert plan.only_fields == (
        "id",
        "name",
        "category_id",
        "category__name",
    )


# ---------------------------------------------------------------------------
# ``spec-038-form_mutations-0_0_12`` edge contracts
# ---------------------------------------------------------------------------


@pytest.mark.django_db
def test_decode_relation_single_empty_value_passes_through() -> None:
    """An explicit ``null`` single-relation value passes through unchanged.

    The decode does NOT decide required-ness or report a bogus 'Invalid id' for an
    empty value; it hands the empty value to the bound form, which clears (optional)
    or raises its own field-keyed required error (required).
    """
    field = forms.ModelChoiceField(queryset=product_models.Category.objects.all())
    assert field.queryset is not None
    decoded, error = form_resolvers._decode_form_relation_single(
        None,
        graphql_name="categoryId",
        related_model=field.queryset.model,
        key_attname=None,
        form_field=field,
        info=unread_info(),
    )
    assert error is None
    assert decoded is None


@pytest.mark.django_db
@pytest.mark.parametrize("empty", [None, []], ids=["null", "empty-list"])
def test_decode_relation_multi_empty_values_return_empty_list(empty: object) -> None:
    """An explicit ``null`` or empty list on an M2M returns ``[]`` and never iterates ``None``."""
    field = forms.ModelMultipleChoiceField(queryset=library_models.Genre.objects.all())
    assert field.queryset is not None
    decoded, error = form_resolvers._decode_form_relation_multi(
        empty,
        graphql_name="genres",
        related_model=field.queryset.model,
        key_attname=None,
        form_field=field,
        info=unread_info(),
    )
    assert error is None
    assert decoded == []


# ---------------------------------------------------------------------------
# Relation-decode edge branches (no-primary fallback / uncoercible raw pk /
# multi short-circuit) + plain-form decode error + plain async seam
# ---------------------------------------------------------------------------


@pytest.mark.django_db
def test_visible_related_object_no_primary_uses_default_manager() -> None:
    """With no registered primary type, ``visible_related_object`` scopes via the default manager.

    A relation whose related model has no primary ``DjangoType`` carries no
    visibility contract, so existence is checked against the default manager.
    Driven directly (the module's registry fixture leaves the registry empty). The helper
    lives in ``utils/querysets.py`` so the form +
    serializer relation decoders share one object-returning visibility query.
    """
    genre = library_models.Genre.objects.create(name=_uniq("G"))
    assert (
        visible_related_object(
            library_models.Genre,
            saved_pk(genre),
            None,
            async_recourse=TEST_ASYNC_RECOURSE,
        )
        == genre
    )
    assert (
        visible_related_object(
            library_models.Genre,
            saved_pk(genre) + 9999,
            None,
            async_recourse=TEST_ASYNC_RECOURSE,
        )
        is None
    )


@pytest.mark.django_db
def test_decode_form_relation_single_uncoercible_raw_pk_is_field_error() -> None:
    """A raw-pk relation value that does not coerce to the target pk is a field-keyed error.

    The raw-pk branch coerces through the target pk field; an uncoercible value
    (``"abc"`` for an integer pk) is the field-keyed ``FieldError`` BEFORE any
    visibility query.
    """
    field = forms.ModelChoiceField(queryset=library_models.Genre.objects.all())
    assert field.queryset is not None
    value, error = form_resolvers._decode_form_relation_single(
        "abc",
        graphql_name="genre",
        related_model=field.queryset.model,
        key_attname=None,
        form_field=field,
        info=unread_info(),
    )
    assert value is None
    assert error is not None
    assert error.field == "genre"


@pytest.mark.django_db
def test_decode_form_relation_multi_returns_the_keys_of_a_valid_list() -> None:
    """A list of visible members decodes to their keys in list order, a repeat included."""
    first = saved_pk(library_models.Genre.objects.create(name=_uniq("G")))
    second = saved_pk(library_models.Genre.objects.create(name=_uniq("G")))
    field = forms.ModelMultipleChoiceField(queryset=library_models.Genre.objects.all())
    keys, error = form_resolvers._decode_form_relation_multi(
        [second, first, second],
        graphql_name="genres",
        related_model=library_models.Genre,
        key_attname=None,
        form_field=field,
        info=unread_info(),
    )
    assert (keys, error) == ([second, first, second], None)


@pytest.mark.django_db
def test_decode_form_relation_multi_never_returns_a_partial_set() -> None:
    """A bad member after a valid one refuses the whole list: no keys, the relation error."""
    genre = library_models.Genre.objects.create(name=_uniq("G"))
    field = forms.ModelMultipleChoiceField(queryset=library_models.Genre.objects.all())
    keys, error = form_resolvers._decode_form_relation_multi(
        [saved_pk(genre), "abc"],
        graphql_name="genres",
        related_model=library_models.Genre,
        key_attname=None,
        form_field=field,
        info=unread_info(),
    )
    assert keys is None
    assert isinstance(error, FieldError)
    assert (error.field, error.messages, error.codes) == (
        "genres",
        ["Invalid id for relation 'genres'."],
        ["invalid"],
    )


def _as_single(value: object) -> object:
    """A single relation's wire value: the value itself."""
    return value


def _as_list(value: object) -> object:
    """A many relation's wire value: a one-member list."""
    return [value]


#: ``(field class, decode, wrap)`` per relation kind: ``wrap`` spells one value as the kind's
#: wire value and its decoded keys.
_NULL_KEY_RELATION_KINDS = [
    pytest.param(
        forms.ModelChoiceField,
        form_resolvers._decode_form_relation_single,
        _as_single,
        id="single",
    ),
    pytest.param(
        forms.ModelMultipleChoiceField,
        form_resolvers._decode_form_relation_multi,
        _as_list,
        id="multi",
    ),
]


def _stored_label(row: models.Model) -> object:
    """The ``label`` a ``to_field_name="label"`` field resolves ``row`` by."""
    return read_attr(row, "label")


#: ``(to_field_name, form key of a row)``: the field resolves a row by its pk or its ``label``.
_NULL_KEY_FIELD_KEYS = [
    pytest.param(None, saved_pk, id="pk-keyed"),
    pytest.param("label", _stored_label, id="key-keyed"),
]


@pytest.mark.django_db
@pytest.mark.parametrize(("field_class", "decode", "wrap"), _NULL_KEY_RELATION_KINDS)
@pytest.mark.parametrize(("to_field_name", "form_key"), _NULL_KEY_FIELD_KEYS)
def test_decode_form_relation_binds_a_rows_form_key_beside_its_stored_key(
    field_class: Callable[..., forms.Field],
    decode: Callable[..., tuple[object, object]],
    wrap: Callable[[object], object],
    to_field_name: str | None,
    form_key: Callable[[models.Model], object],
) -> None:
    """A visible row whose stored ``to_field`` key is set decodes to the field's own key.

    The relation stores ``label`` (``NullableScalarSpecimen.label`` stands in for that
    column), which the row holds, so the decode answers the key the field resolves a row by:
    its pk for a pk-keyed field, its ``label`` for one keyed by the stored column.
    """
    keyed = scalars_models.NullableScalarSpecimen.objects.create(label=_uniq("K"))
    queryset = scalars_models.NullableScalarSpecimen.objects.all()
    field = field_class(queryset=queryset, required=False, to_field_name=to_field_name)
    decoded = decode(
        wrap(saved_pk(keyed)),
        graphql_name="partner",
        related_model=scalars_models.NullableScalarSpecimen,
        key_attname="label",
        form_field=field,
        info=unread_info(),
    )
    assert decoded == (wrap(form_key(keyed)), None)


@pytest.mark.django_db
@pytest.mark.parametrize(("field_class", "decode", "wrap"), _NULL_KEY_RELATION_KINDS)
@pytest.mark.parametrize("to_field_name", [None, "label"], ids=["pk-keyed", "key-keyed"])
def test_decode_form_relation_refuses_a_row_whose_stored_key_is_null(
    field_class: Callable[..., forms.Field],
    decode: Callable[..., tuple[object, object]],
    wrap: Callable[[object], object],
    to_field_name: str | None,
) -> None:
    """A visible row whose stored ``to_field`` key is ``NULL`` is the relation error.

    The relation stores ``label`` (``NullableScalarSpecimen.label`` stands in for that
    column), which is ``NULL`` on the row, so binding it would store an empty relation.
    That holds whatever the field is keyed by: a pk-keyed field would accept the row, and a
    field keyed by the stored column itself would answer its own ``invalid_choice``; both
    answer the relation error. A row with a label binds its form key
    (``test_decode_form_relation_binds_a_rows_form_key_beside_its_stored_key``).
    """
    unkeyed = scalars_models.NullableScalarSpecimen.objects.create(label=None)
    queryset = scalars_models.NullableScalarSpecimen.objects.all()
    field = field_class(queryset=queryset, required=False, to_field_name=to_field_name)
    value, error = decode(
        wrap(saved_pk(unkeyed)),
        graphql_name="partner",
        related_model=scalars_models.NullableScalarSpecimen,
        key_attname="label",
        form_field=field,
        info=unread_info(),
    )
    assert value is None
    assert isinstance(error, FieldError)
    assert (error.field, error.messages, error.codes) == (
        "partner",
        ["Invalid id for relation 'partner'."],
        ["invalid"],
    )


@pytest.mark.django_db
def test_decode_form_relation_multi_keeps_a_member_whose_to_field_name_value_is_empty() -> None:
    """A raw-pk M2M member whose ``to_field_name`` value is ``""`` decodes to ``""``, unrefused.

    The member is read once by pk and projected to its name; a ``ModelMultipleChoiceField``
    looks ``""`` up like any member key, so the decode keeps it instead of reporting the
    ``invalid_choice`` a single ``ModelChoiceField`` gives that key.
    """
    empty = library_models.Genre.objects.create(name="")
    field = forms.ModelMultipleChoiceField(
        queryset=library_models.Genre.objects.all(),
        to_field_name="name",
    )
    with CaptureQueriesContext(connection) as captured:
        keys, error = _decode_form_relation_multi(
            [saved_pk(empty)],
            graphql_name="genres",
            related_model=library_models.Genre,
            key_attname=None,
            form_field=field,
            info=unread_info(),
        )
    assert (keys, error) == ([""], None)
    assert len(captured.captured_queries) == 1


@pytest.mark.django_db
def test_decode_form_relation_multi_one_shot_generator_fully_decoded() -> None:
    """A one-shot M2M container is materialized once, then decoded elementwise.

    The decoder consumes the container exactly once (no re-iteration of a
    one-shot iterator) and every member is type-checked + visibility-checked on
    its own branch.
    """
    first = library_models.Genre.objects.create(name=_uniq("G1"))
    second = library_models.Genre.objects.create(name=_uniq("G2"))
    field = forms.ModelMultipleChoiceField(queryset=library_models.Genre.objects.all())
    keys, error = form_resolvers._decode_form_relation_multi(
        iter([saved_pk(first), saved_pk(second)]),
        graphql_name="genres",
        related_model=library_models.Genre,
        key_attname=None,
        form_field=field,
        info=unread_info(),
    )
    assert error is None
    assert keys == [saved_pk(first), saved_pk(second)]


@pytest.mark.django_db
def test_decode_form_relation_multi_materializes_before_any_visibility_query() -> None:
    """A partially-consumed M2M container never reaches a visibility query.

    The container is materialized BEFORE any member is decoded, so an iterator
    that raises after its first id propagates its own exception with ZERO
    database queries - a half-consumed id set can never be partially confirmed
    against (or leaked into) the visibility check.
    """
    genre = library_models.Genre.objects.create(name=_uniq("G"))
    field = forms.ModelMultipleChoiceField(queryset=library_models.Genre.objects.all())

    def _container() -> Iterator[int]:
        yield saved_pk(genre)
        raise RuntimeError("second pull")

    with (
        CaptureQueriesContext(connection) as ctx,
        pytest.raises(RuntimeError, match="second pull"),
    ):
        form_resolvers._decode_form_relation_multi(
            _container(),
            graphql_name="genres",
            related_model=library_models.Genre,
            key_attname=None,
            form_field=field,
            info=unread_info(),
        )
    assert ctx.captured_queries == []


# ---------------------------------------------------------------------------
# Save-time unstorable ``blank=True, null=False`` column: ``""`` on a non-text choice column
# (``_modelform_save_or_field_errors``)
# ---------------------------------------------------------------------------


def _blank_choice_schema(
    model_class: type[models.Model],
    fields: tuple[str, ...],
) -> tuple[strawberry.Schema, str]:
    """A non-Relay primary and a create ModelForm mutation over ``model_class``.

    Returns the schema and the create input type name.
    """
    form_class = type(
        f"{model_class.__name__}Form",
        (forms.ModelForm,),
        {"Meta": type("Meta", (), {"model": model_class, "fields": fields})},
    )
    type(
        f"{model_class.__name__}T",
        (DjangoType,),
        {"Meta": type("Meta", (), {"model": model_class, "fields": ("id", *fields)})},
    )
    create = type(
        "CreateRow",
        (DjangoModelFormMutation,),
        {
            "Meta": type(
                "Meta",
                (),
                {"form_class": form_class, "operation": "create", "permission_classes": []},
            ),
        },
    )

    @strawberry.type
    class Mutation:
        create_row = DjangoMutationField(create)

    finalize_django_types()
    assert create._input_class is not None
    return _schema(Mutation), create._input_class.__name__


#: The one exception instance the consumer ``save()`` raises, so the test can prove the
#: pipeline re-raised it rather than a replacement carrying the same message.
_CONSUMER_SAVE_ERROR = ValueError("consumer save refused the row")


@pytest.mark.django_db(transaction=True)
def test_a_consumer_save_error_is_the_instance_the_response_error_carries() -> None:
    """The very ``ValueError`` a consumer ``save()`` raised is the response error's original.

    A response carries an exception's message, never which instance it was, so no request
    shows this. The message and the unwritten row are read over HTTP by
    ``examples/fakeshop/test_query/test_form_empty_values_api.py::test_a_consumer_save_error_beside_an_empty_text_column_reaches_the_client``.
    """

    class FailingRow(models.Model):
        note: _Text = models.TextField()

        class Meta:
            app_label = "products"
            managed = False

        @override
        def save(self, *args: object, **kwargs: object) -> None:
            raise _CONSUMER_SAVE_ERROR

    with model_tables(FailingRow):
        schema, create_input = _blank_choice_schema(FailingRow, ("note",))
        res = schema.execute_sync(
            f"mutation($d: {create_input}!){{ createRow(data:$d){{ "
            "result{ id } errors{ field messages codes } } }",
            variable_values={"d": {"note": "x"}},
        )
        assert res.errors is not None
        [error] = res.errors
        assert error.original_error is _CONSUMER_SAVE_ERROR


_UNSTORABLE_BLANK_COLUMNS: list[tuple[models.Field[Never, object], bool]] = [
    (models.IntegerField(), True),
    (models.DecimalField(max_digits=4, decimal_places=2), True),
    (models.DateField(), True),
    (models.UUIDField(), True),
    (models.BooleanField(), True),
    (models.TextField(), False),
    (models.JSONField(), False),
    (models.IntegerField(null=True), False),
    (models.DecimalField(max_digits=4, decimal_places=2, null=True), False),
    (models.DateField(null=True), False),
    (models.UUIDField(null=True), False),
    (models.BooleanField(null=True), False),
]


@pytest.mark.parametrize(
    ("column", "refused"),
    _UNSTORABLE_BLANK_COLUMNS,
    ids=[
        "integer",
        "decimal",
        "date",
        "uuid",
        "boolean",
        "text",
        "json",
        "integer-null",
        "decimal-null",
        "date-null",
        "uuid-null",
        "boolean-null",
    ],
)
def test_is_unstorable_blank_names_only_a_column_that_stores_no_empty_string(
    *,
    column: models.Field[Never, object],
    refused: bool,
) -> None:
    """Only the ``""`` a ``null=False`` column cannot store is an unstorable blank.

    Any other value is not, nor is a ``""`` on a ``null=True`` column, whose form field's
    own cleaning stores ``NULL`` before the save.
    """
    assert form_resolvers._is_unstorable_blank(column, "") is refused
    assert form_resolvers._is_unstorable_blank(column, None) is False
    assert form_resolvers._is_unstorable_blank(column, 0) is False


@pytest.mark.pg
def test_is_unstorable_blank_on_postgres_columns() -> None:
    """An ``ArrayField`` refuses ``""`` (malformed array literal); an ``HStoreField`` stores it.

    PostgreSQL reads the empty string as the empty hstore, so neither the pre-save check
    nor the save-time diagnosis names an ``HStoreField`` column.
    """
    from django.contrib.postgres import fields as postgres_fields  # noqa: PLC0415 - needs the Postgres driver

    array: models.Field[Never, object] = postgres_fields.ArrayField(models.TextField())
    hstore: models.Field[Never, object] = postgres_fields.HStoreField()
    assert form_resolvers._is_unstorable_blank(array, "") is True
    assert form_resolvers._is_unstorable_blank(hstore, "") is False


# ---------------------------------------------------------------------------
# A class-level model-choice field over a model its relation column never names
# ---------------------------------------------------------------------------

#: ``ModelChoiceField`` with its model parameter solved, for a typed ``require_instance``.
_MODEL_CHOICE_FIELD: type[forms.ModelChoiceField[models.Model]] = forms.ModelChoiceField

#: Applied to the bound form at the end of its ``__init__`` (or by a ``get_form`` override).
_Retune: TypeAlias = "Callable[[forms.BaseForm], None]"


def _model_choice(form: forms.BaseForm, name: str) -> forms.ModelChoiceField[models.Model]:
    """The bound form's model-choice field ``name``."""
    return require_instance(form.fields[name], _MODEL_CHOICE_FIELD)


def _set_queryset(name: str, queryset: models.QuerySet[models.Model]) -> _Retune:
    """A retune that assigns the bound field ``name`` the queryset ``queryset``."""

    def retune(form: forms.BaseForm) -> None:
        _model_choice(form, name).queryset = queryset

    return retune


def _register_primaries(*targets: type[models.Model]) -> None:
    """Register a raw-pk primary ``DjangoType`` exposing ``id`` for each of ``targets``."""
    for target in targets:
        meta = type("Meta", (), {"model": target, "fields": ("id",), "primary": True})
        _ = type(f"{target.__name__}T", (DjangoType,), {"Meta": meta})
        assert registry.get(target) is not None


def _relation_form(
    model: type[models.Model],
    name: str,
    field: forms.Field,
    *others: str,
) -> type[forms.ModelForm[models.Model]]:
    """A ``<Model>Form`` declaring the ``name`` column's field as ``field``, plus ``others``."""
    meta = type("Meta", (), {"model": model, "fields": (*others, name)})
    return type(f"{model.__name__}Form", (forms.ModelForm,), {name: field, "Meta": meta})


def _declare_write(
    form_class: type[forms.ModelForm[models.Model]],
    *,
    operation: str = "create",
    fields: tuple[str, ...] | None = None,
) -> type[DjangoModelFormMutation]:
    """Declare a default-``get_form`` ``ModelForm`` mutation ``Write`` over ``form_class``."""
    meta: dict[str, object] = {
        "form_class": form_class,
        "operation": operation,
        "permission_classes": [AllowAll],
    }
    if fields is not None:
        meta["fields"] = fields

    class Write(DjangoModelFormMutation):
        Meta = type("Meta", (), meta)

    return Write


def _venue_choice() -> forms.ModelChoiceField[models.Model]:
    """A ``venue`` choice field whose class-level queryset is over ``Patron``, not ``Venue``."""
    return forms.ModelChoiceField(queryset=library_models.Patron.objects.all())


def _class_choice_message(
    form: str,
    name: str,
    queryset_model: str,
    target: str,
) -> str:
    return (
        f"Form {form} field {name!r} looks its choice up among {queryset_model} rows, but the "
        f"input decodes {name!r} ids against {target}, the model its column relates to, so "
        f"every write that binds {name!r} would be refused. Declare the field's queryset over "
        f"{target} or a subclass of it, or assign it in the form's __init__ or the mutation's "
        "get_form."
    )


def _refuse_unrelated_model() -> str:
    _register_primaries(library_models.RepairTicket, library_models.Venue)
    _ = _declare_write(
        _relation_form(library_models.RepairTicket, "venue", _venue_choice(), "code"),
    )
    return _class_choice_message("RepairTicketForm", "venue", "Patron", "Venue")


def _refuse_kiosk_from(queryset: models.QuerySet[models.Model], label: str) -> Callable[[], str]:
    def declare() -> str:
        _register_primaries(library_models.KioskFault, library_models.SelfServeDesk)
        field = forms.ModelChoiceField(queryset=queryset)
        _ = _declare_write(_relation_form(library_models.KioskFault, "kiosk", field, "note"))
        return _class_choice_message("KioskFaultForm", "kiosk", label, "SelfServeDesk")

    return declare


def _refuse_branch_note_from(
    queryset: models.QuerySet[models.Model],
    label: str,
) -> Callable[[], str]:
    def declare() -> str:
        _register_primaries(library_models.BranchNote, library_models.ProxyBranch)
        field = forms.ModelChoiceField(queryset=queryset)
        _ = _declare_write(_relation_form(library_models.BranchNote, "branch", field, "body"))
        return _class_choice_message("BranchNoteForm", "branch", label, "ProxyBranch")

    return declare


def _refuse_many_to_many() -> str:
    _register_primaries(library_models.VenueSponsor, library_models.Venue)
    field = forms.ModelMultipleChoiceField(queryset=library_models.Patron.objects.all())
    _ = _declare_write(_relation_form(library_models.VenueSponsor, "venues", field, "name"))
    return _class_choice_message("VenueSponsorForm", "venues", "Patron", "Venue")


def _refuse_one_to_one() -> str:
    _register_primaries(library_models.VenueBadge, library_models.Venue)
    _ = _declare_write(_relation_form(library_models.VenueBadge, "venue", _venue_choice(), "code"))
    return _class_choice_message("VenueBadgeForm", "venue", "Patron", "Venue")


def _lead_ticket_form() -> type[forms.ModelForm[models.Model]]:
    """A ``Venue`` form whose optional ``lead_ticket`` looks its choice up among patrons."""
    field = forms.ModelChoiceField(queryset=library_models.Patron.objects.all(), required=False)
    return _relation_form(library_models.Venue, "lead_ticket", field, "name")


def _refuse_update_narrowed_out() -> str:
    _register_primaries(library_models.Venue, library_models.RepairTicket)
    _ = _declare_write(_lead_ticket_form(), operation="update", fields=("name",))
    return _class_choice_message("VenueForm", "lead_ticket", "Patron", "RepairTicket")


def _refuse_get_form_kwargs_override() -> str:
    """A ``get_form_kwargs`` override keeps Django's construction, so the field is still copied."""
    _register_primaries(library_models.RepairTicket, library_models.Venue)
    ticket_form = _relation_form(library_models.RepairTicket, "venue", _venue_choice(), "code")

    class Write(DjangoModelFormMutation):
        class Meta:
            form_class = ticket_form
            operation = "create"
            permission_classes = [AllowAll]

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
            return {**kwargs, "label_suffix": ""}

    _ = Write
    return _class_choice_message("RepairTicketForm", "venue", "Patron", "Venue")


def _declare_rebuilding_write(
    ticket_form: type[forms.ModelForm[models.Model]],
) -> type[DjangoModelFormMutation]:
    """Declare ``RebuildingWrite``, whose ``get_form`` assigns ``venue`` a ``Venue`` queryset."""

    class RebuildingWrite(DjangoModelFormMutation):
        class Meta:
            form_class = ticket_form
            operation = "create"
            permission_classes = [AllowAll]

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
            _set_queryset("venue", library_models.Venue.objects.all())(form)
            return form

    return RebuildingWrite


def _refuse_after_a_rebuilding_declaration() -> str:
    """A ``get_form`` override builds the shared input shape first; the default one refuses."""
    _register_primaries(library_models.RepairTicket, library_models.Venue)
    ticket_form = _relation_form(library_models.RepairTicket, "venue", _venue_choice(), "code")
    _ = _declare_rebuilding_write(ticket_form)
    _ = _declare_write(ticket_form)
    return _class_choice_message("RepairTicketForm", "venue", "Patron", "Venue")


def _refuse_model_choice_over_a_scalar_column() -> str:
    """A model-choice field over a column that is no relation is the kind refusal's."""
    _register_primaries(library_models.RepairTicket, library_models.Venue)
    field = forms.ModelChoiceField(queryset=library_models.Venue.objects.all())
    _ = _declare_write(_relation_form(library_models.RepairTicket, "code", field, "venue"))
    return (
        "Form RepairTicketForm field 'code' (ModelChoiceField) is a single-relation field over "
        "the scalar column RepairTicket.code: the input carries the column's value and the form "
        "reads the field's. Declare a form field of the column's kind, or name the field after "
        "no model column; an update binds every declared field, including those Meta.fields / "
        "Meta.exclude leave out of its input."
    )


@pytest.mark.django_db
@pytest.mark.parametrize(
    "declare",
    [
        _refuse_unrelated_model,
        _refuse_kiosk_from(library_models.LendingDesk.objects.all(), "LendingDesk"),
        _refuse_kiosk_from(library_models.Venue.objects.all(), "Venue"),
        _refuse_branch_note_from(library_models.Branch.objects.all(), "Branch"),
        _refuse_branch_note_from(library_models.VisibleBranch.objects.all(), "VisibleBranch"),
        _refuse_many_to_many,
        _refuse_one_to_one,
        _refuse_update_narrowed_out,
        _refuse_get_form_kwargs_override,
        _refuse_after_a_rebuilding_declaration,
        _refuse_model_choice_over_a_scalar_column,
    ],
    ids=[
        "unrelated-model",
        "multi-table-parent",
        "multi-table-grandparent",
        "proxy-targets-concrete-model",
        "sibling-proxy",
        "many-to-many",
        "one-to-one",
        "update-binds-a-narrowed-out-field",
        "get-form-kwargs-override",
        "default-declaration-after-a-rebuilding-one",
        "scalar-column-kind-refusal",
    ],
)
def test_class_choice_over_a_model_the_column_never_names_is_refused_at_build(
    declare: Callable[[], str],
) -> None:
    """A class-level choice field the request would always refuse fails ``finalize_django_types()``.

    The form binds its class-level fields as declared (no ``__init__`` or ``order_fields``
    override) and the mutation keeps the default ``get_form``, so every write binding the
    field would hit the request-time refusal: the queryset's model is neither the column's
    related model nor a subclass of it (a multi-table parent or grandparent, a proxy
    target's concrete model, a sibling proxy, an unrelated model, single, one-to-one or
    many-to-many). A create refuses a field its input makes required, which every create
    sends; an update refuses every declared field, since its bound form validates them all,
    so a field its ``Meta.fields`` leaves out of the input is refused too.
    A ``get_form_kwargs`` override keeps Django's construction; a ``get_form`` override on
    another declaration that built the same input shape first does not exempt this one.
    A model-choice field over a scalar column is left to the kind refusal. No request is
    served once the build fails; the fields that build are written through live in
    ``examples/fakeshop/test_query/test_form_agreement_api.py``.
    """
    message = declare()
    with pytest.raises(ConfigurationError) as raised:
        finalize_django_types()
    assert str(raised.value) == message


def _write_schema(mutation: type[DjangoModelFormMutation]) -> strawberry.Schema:
    """A probe schema exposing ``mutation`` as ``write``, after ``finalize_django_types()``."""

    @strawberry.type
    class Mutation:
        write = DjangoMutationField(mutation)

    finalize_django_types()
    return _schema(Mutation)


@pytest.mark.django_db
def test_queryset_less_class_choice_builds() -> None:
    """A class-level choice field with no queryset names no model, so the build leaves it alone.

    The form decides what a queryset assigned per request admits; the build has no model to
    compare against the column's.
    """
    _register_primaries(library_models.RepairTicket, library_models.Venue)
    field: forms.ModelChoiceField[models.Model] = forms.ModelChoiceField(queryset=None)
    write = _declare_write(_relation_form(library_models.RepairTicket, "venue", field, "code"))
    _ = _write_schema(write)
    assert write._input_class is not None


# ---------------------------------------------------------------------------
# An exception a plain form's ``is_valid()`` raises
# ---------------------------------------------------------------------------


@pytest.mark.django_db
def test_an_overflow_inside_a_plain_form_s_is_valid_propagates() -> None:
    """A plain form holds no row: its ``OverflowError`` is the application's own and propagates."""

    class TotalForm(forms.Form):
        total = forms.IntegerField()

        @override
        def clean(self) -> dict[str, object] | None:
            raise OverflowError("the hook's own arithmetic")

    class Submit(DjangoFormMutation):
        class Meta:
            form_class = TotalForm
            permission_classes = []

    finalize_django_types()
    with pytest.raises(OverflowError):
        _ = form_resolvers._bound_form_or_field_errors(
            Submit,
            Submit(),
            unread_info(),
            ({"total": 1}, {}, frozenset()),
            instance=None,
            specs=Submit._input_field_specs,
        )
